"""Validate exact JSON inputs before binary floating-point conversion."""

import json
import math
from decimal import Decimal, InvalidOperation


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


def _unique_keys(pairs):
    seen = set()
    for key, _ in pairs:
        if key in seen:
            raise ValueError("Duplicate JSON object key")
        seen.add(key)


def checked_json(data: bytes | bytearray):
    try:
        json.loads(
            data,
            parse_float=_number,
            parse_constant=_number,
            object_pairs_hook=_unique_keys,
        )
    except InvalidOperation:
        raise ValueError("JSON number exceeds supported precision") from None
    except RecursionError:
        raise ValueError("JSON nesting exceeds allowed limits") from None
    return data
