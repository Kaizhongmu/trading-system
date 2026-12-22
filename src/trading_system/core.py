"""Shared checks. No downloads, implicit local time or dynamic schema paths."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo


ET = ZoneInfo("America/New_York")
_CONTRACTS = Path(__file__).resolve().parents[2] / "contracts"
_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid arguments. See --help.\n")


def check(condition, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def instant(value: str) -> datetime:
    """Compare UTC instants, accepting UTC and actual ET offsets including both folds."""
    check(isinstance(value, str) and _TIMESTAMP.fullmatch(value), "TIMESTAMP")
    check(not value.endswith("-00:00"), "UNKNOWN_OFFSET")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        utc = parsed.astimezone(timezone.utc)
        check(utc == parsed and (not parsed.utcoffset()
              or parsed.utcoffset() == utc.astimezone(ET).utcoffset()), "OFFSET")
        return utc
    except (ValueError, OverflowError) as exc:
        raise ValueError("INVALID_INSTANT") from exc


def digest(raw: bytes) -> str:
    check(isinstance(raw, bytes), "BYTES_REQUIRED")
    return hashlib.sha256(raw).hexdigest()


def canonical(obj) -> bytes:
    """Internal comparison only. Envelope hashes always cover original bytes."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _unique(pairs):
    result = {}
    for key, value in pairs:
        check(key not in result, "DUPLICATE_FIELD")
        result[key] = value
    return result


def _number(value):
    result = float(value)
    check(math.isfinite(result), "NONFINITE")
    return result


def decode(raw: bytes) -> dict:
    check(isinstance(raw, bytes), "BYTES_REQUIRED")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique,
                          parse_float=_number, parse_constant=_number)
    except (ValueError, RecursionError) as exc:
        raise ValueError("INVALID_JSON") from exc
    check(type(data) is dict, "OBJECT_REQUIRED")
    return data


@lru_cache(maxsize=None)
def _validator(kind: str):
    # The plan and match commands never process a business payload.
    try:
        from jsonschema import Draft202012Validator, FormatChecker
    except ImportError:
        raise ValueError("VALIDATOR_REQUIRED") from None
    check(re.fullmatch(r"(?:news|communicate|markets|predictions)\.[a-z_]+", kind), "UNKNOWN_SCHEMA")
    domain, name = kind.split(".")
    path = _CONTRACTS / domain / (name + ".schema.json")
    check(path.is_file(), "UNKNOWN_SCHEMA")
    schema = decode(path.read_bytes())
    Draft202012Validator.check_schema(schema)
    formats = FormatChecker()
    check({"date", "date-time", "uri"} <= formats.checkers.keys(), "FORMAT_CHECKERS")
    return Draft202012Validator(schema, format_checker=formats)


def validate(kind: str, payload: dict) -> None:
    check(type(payload) is dict, "OBJECT_REQUIRED")
    # JSON Schema alone can treat NaN as a number. Check direct callers too.
    canonical(payload)
    error = next(_validator(kind).iter_errors(payload), None)
    # No source text, paths, values or identifiers in error messages.
    check(error is None, "SCHEMA_" + kind)
