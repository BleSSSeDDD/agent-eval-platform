"""Verify aggregate measurements on imported baseline reports."""

from .models import Report


def validate_usage(baseline: Report) -> None:
    from .core import usage

    expected = usage([r.prediction for r in baseline.results])
    if any(getattr(baseline, key) != value for key, value in expected.items()):
        raise ValueError("inconsistent baseline measurements")
