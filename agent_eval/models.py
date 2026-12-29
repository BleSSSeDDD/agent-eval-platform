from datetime import datetime
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    TypeAdapter,
    model_validator,
)

Key = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}$")]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Rate = Annotated[float, Field(ge=0, le=1)]
# Stay within the dashboard's safe numeric range for individual measurements.
MAX_MEASUREMENT = 2**53 - 1


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Call(Model):
    name: Name
    arguments: dict[str, JsonValue]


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
    call_latencies_ms: list[Annotated[float, Field(ge=0, le=MAX_MEASUREMENT)] | None] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    latency_ms: float | None = Field(default=None, ge=0, le=MAX_MEASUREMENT)
    cost_usd: float | None = Field(default=None, ge=0, le=MAX_MEASUREMENT)
    input_tokens: int | None = Field(default=None, ge=0, le=MAX_MEASUREMENT)
    output_tokens: int | None = Field(default=None, ge=0, le=MAX_MEASUREMENT)
    error: Name | None = None

    @model_validator(mode="after")
    def require_output(self):
        if self.call_latencies_ms is not None and len(self.call_latencies_ms) != len(self.calls):
            raise ValueError("provide one latency per tool call")
        if self.error is None and "output" not in self.model_fields_set:
            raise ValueError("prediction requires output or error")
        return self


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
    tp: int
    fp: int
    tn: int
    fn: int
    precision: Rate | None
    recall: Rate | None
    f1: Rate | None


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
    evaluator_version: int | None = Field(default=None, ge=1, exclude_if=lambda x: x is None)
    evaluator_threshold: Rate | None = Field(default=None, exclude_if=lambda x: x is None)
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
