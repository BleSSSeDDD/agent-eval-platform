"""Validate exact JSON inputs before binary floating-point conversion."""

import json
import math
from decimal import Decimal


def _number(text: str):
    value = float(text)
    if (
        not math.isfinite(value)
        or Decimal(text) != Decimal(str(value))
        or (value.is_integer() and abs(value) >= 2**53)
    ):
        raise ValueError(
            "JSON number loses precision. Use an integer or a string for exact identifiers."
        )
    return value


def checked_json(data: bytes | bytearray):
    json.loads(data, parse_float=_number, parse_constant=_number)
    return data
