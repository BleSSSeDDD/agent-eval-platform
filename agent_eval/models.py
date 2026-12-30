from datetime import datetime
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    TypeAdapter,
    model_serializer,
    model_validator,
)

Key = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}$")]
Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
]
Rate = Annotated[float, Field(ge=0, le=1)]
# Stay within the dashboard's safe numeric range for individual measurements.
MAX_MEASUREMENT = 2**53 - 1
Milliseconds = Annotated[float, Field(ge=0, le=MAX_MEASUREMENT)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Call(Model):
    name: Name
    arguments: dict[str, JsonValue]


class Span(Model):
    """Offsets share a monotonic clock within a single prediction."""

    id: Key
    parent_id: Key | None = None
    kind: Literal["agent", "step", "llm", "tool"]
    name: Name
    start_ms: Milliseconds
    end_ms: Milliseconds
    call_index: int | None = Field(default=None, ge=0)
    model: Name | None = None
    input_tokens: int | None = Field(default=None, ge=0, le=MAX_MEASUREMENT)
    output_tokens: int | None = Field(default=None, ge=0, le=MAX_MEASUREMENT)
    cost_usd: float | None = Field(default=None, ge=0, le=MAX_MEASUREMENT)
    error: Literal["failed", "timeout", "cancelled"] | None = None
    input: JsonValue = None
    output: JsonValue = None

    @model_serializer(mode="wrap")
    def omit_uncaptured(self, serialize):
        # A captured JSON null must survive an export/import round trip.
        data = serialize(self)
        for key in ("input", "output"):
            if key not in self.model_fields_set:
                data.pop(key, None)
        return data

    @model_validator(mode="after")
    def check_span(self):
        if self.end_ms < self.start_ms:
            raise ValueError("span ends before it starts")
        if (self.kind == "tool") != (self.call_index is not None):
            raise ValueError("only tool spans require a call index")
        if self.kind == "tool" and "input" in self.model_fields_set:
            raise ValueError("tool input comes from call arguments")
        return self


class Vacancy(Model):
    company_name: Name
    position_name: Name
    tech_stack: list[Name]
    min_salary: int = Field(ge=0)
    location: str
    application_deadline: str = ""


vacancies = TypeAdapter(list[Vacancy])


class Case(Model):
    id: Key
    input: JsonValue
    expected: JsonValue
    category: Name | None = Field(default=None, exclude_if=lambda value: value is None)
    match: Literal["exact", "vacancies", "judge"] = "exact"
    calls: list[Call] | None = None
    ordered: bool = True

    @model_validator(mode="after")
    def check_expected(self):
        if self.match == "vacancies":
            vacancies.validate_python(self.expected)
        if not self.ordered and self.calls is None:
            raise ValueError("unordered check requires calls")
        return self


class Prediction(Model):
    id: Key
    output: JsonValue = None
    calls: list[Call] = Field(default_factory=list)
    spans: list[Span] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    call_latencies_ms: list[Milliseconds | None] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    latency_ms: float | None = Field(default=None, ge=0, le=MAX_MEASUREMENT)
    cost_usd: float | None = Field(default=None, ge=0, le=MAX_MEASUREMENT)
    input_tokens: int | None = Field(default=None, ge=0, le=MAX_MEASUREMENT)
    output_tokens: int | None = Field(default=None, ge=0, le=MAX_MEASUREMENT)
    error: Name | None = None

    @model_validator(mode="after")
    def require_output(self):
        if self.call_latencies_ms is not None and len(self.call_latencies_ms) != len(
            self.calls
        ):
            raise ValueError("provide one latency per tool call")
        if self.error is None and "output" not in self.model_fields_set:
            raise ValueError("prediction requires output or error")
        if self.spans:
            self.check_tree()
        return self

    def check_tree(self):
        nodes = {item.id: item for item in self.spans}
        if len(nodes) != len(self.spans):
            raise ValueError("duplicate span id")
        bound = set()
        visited = set()
        for item in self.spans:
            # Imported clocks can be rounded to whole milliseconds.
            if self.latency_ms is not None and item.end_ms > self.latency_ms + 1:
                raise ValueError("span ends after prediction")
            index = item.call_index
            if index is not None:
                if (
                    index in bound
                    or index >= len(self.calls)
                    or self.calls[index].name != item.name
                ):
                    raise ValueError("tool span must identify a unique matching call")
                bound.add(index)
                if self.call_latencies_ms is not None:
                    measured = self.call_latencies_ms[index]
                    duration = item.end_ms - item.start_ms
                    if measured is not None and abs(measured - duration) > 1:
                        raise ValueError("tool span and call latency disagree")
            # Parents can arrive after their children. Walk each edge once,
            # including trees too deep for Python's recursion limit.
            path = set()
            while item.id not in visited:
                if item.id in path:
                    raise ValueError("cycle in span tree")
                path.add(item.id)
                if item.parent_id is None:
                    break
                parent = nodes.get(item.parent_id)
                if parent is None:
                    raise ValueError("unknown span parent")
                if item.start_ms < parent.start_ms or item.end_ms > parent.end_ms:
                    raise ValueError("span outside parent interval")
                item = parent
            visited.update(path)


class DatasetInput(Model):
    name: Name
    cases: list[Case] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_ids(self):
        if len({case.id for case in self.cases}) != len(self.cases):
            raise ValueError("duplicate case id")
        return self


class Dataset(DatasetInput):
    id: Key


class RunInput(Model):
    dataset_id: Key
    version: Name
    predictions: list[Prediction] | None = None
    min_pass: Rate = 1.0
    judge: bool = False
    evaluator_id: Key | None = None
    baseline_id: Key | None = None


class Label(Model):
    human_ok: bool | None


class Result(Model):
    case: Case
    prediction: Prediction
    error: str | None
    passed: bool
    output_ok: bool | None
    calls_ok: bool | None
    judge_ok: bool | None
    judge_error: str | None = None
    evaluator_id: Key | None = Field(default=None, exclude_if=lambda x: x is None)
    metric_score: Rate | None = Field(default=None, exclude_if=lambda x: x is None)
    reason: str | None
    human_ok: bool | None = None


class Calibration(Model):
    tp: int = Field(ge=0)
    fp: int = Field(ge=0)
    tn: int = Field(ge=0)
    fn: int = Field(ge=0)
    precision: Rate | None
    recall: Rate | None
    f1: Rate | None
    tpr: Rate | None = None
    tnr: Rate | None = None

    @model_validator(mode="after")
    def class_rates(self):
        # Older report files have no per-class rates. Do not treat an absent
        # class as zero correct decisions, or trust conflicting imported rates.
        for field, hits, misses in (("tpr", self.tp, self.fn), ("tnr", self.tn, self.fp)):
            rate = hits / (hits + misses) if hits + misses else None
            if field in self.model_fields_set and getattr(self, field) != rate:
                raise ValueError(f"{field} disagrees with the confusion matrix")
            setattr(self, field, rate)
        return self


class Comparison(Model):
    regressions: list[Key]
    improvements: list[Key]
    excluded: list[Key] = Field(default_factory=list, exclude_if=lambda ids: not ids)


class Summary(Model):
    id: Key
    dataset_id: Key
    version: Name
    created_at: datetime
    total: int
    passed: int
    scored: int | None = None
    pass_rate: Rate
    gate_passed: bool
    judge_model: str | None
    evaluator_id: Key | None = Field(default=None, exclude_if=lambda x: x is None)
    evaluator_name: Name | None = Field(default=None, exclude_if=lambda x: x is None)
    evaluator_version: int | None = Field(
        default=None, ge=1, exclude_if=lambda x: x is None
    )
    evaluator_threshold: Rate | None = Field(
        default=None, exclude_if=lambda x: x is None
    )
    errors: int
    avg_latency_ms: float | None
    p95_latency_ms: float | None
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: float | None
    export_status: Literal["disabled", "pending", "sent", "failed"] = "disabled"
    export_error: str | None = None


class Report(Summary, Comparison):
    min_pass: Rate
    baseline_id: Key | None
    results: list[Result]
    calibration: Calibration
