"""Shared checks. No downloads, implicit local time or dynamic schema paths."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from contextlib import contextmanager
from contextvars import ContextVar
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
    check(isinstance(value, str), "TIMESTAMP")
    if type(value) is str and len(value) <= 40:
        return _parsed_timestamp(value)
    return _read_timestamp(value)


# A session repeats a few thousand ISO literals for every stock and model.
# Cache only their immutable UTC translation, never a cutoff or permissions.
@lru_cache(maxsize=4096)
def _parsed_timestamp(value: str) -> datetime:
    return _read_timestamp(value)


def _read_timestamp(value: str) -> datetime:
    check(_TIMESTAMP.fullmatch(value), "TIMESTAMP")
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


# Single sweep only. Never retain payloads between calls or cache a caller's dict.
_ACTIVE = ContextVar("desk_schema_check", default=None)
_ELIGIBLE = frozenset({"markets.session","markets.bar","communicate.envelope"})
_ENTRY_LIMIT = 4096
_BYTE_LIMIT = 8192


def _json_tree(x):
    """JSON canonicalization alone loses tuple/list and integer/text key differences."""
    t = type(x)
    if t is dict:
        return all(type(k) is str and _json_tree(v) for k,v in x.items())
    if t is list:
        return all(_json_tree(v) for v in x)
    return x is None or t is bool or t is int or t is str or t is float


@contextmanager
def _desk_validation():
    """Reuse successful shape checks only on the invoking foreground thread."""
    from os import getpid
    from threading import current_thread
    check(_ACTIVE.get() is None,"VALIDATION_NESTED")
    known = {}
    owner = (getpid(), current_thread())
    active = True
    def permitted():
        return active and owner == (getpid(), current_thread())
    token = _ACTIVE.set((permitted, known))
    try:
        yield
    finally:
        active = False
        known.clear()
        _ACTIVE.reset(token)


def _slot_validation(key):
    """Two phases of one slot, with no active schema cache between callbacks."""
    from os import getpid
    from threading import current_thread
    owner = (getpid(), current_thread())
    shapes = {}

    @contextmanager
    def phase(slot, *, final=False):
        check(key == slot, "SLOT_VALIDATION_SCOPE")
        with _desk_validation():
            seen = _ACTIVE.get()[1]
            same = owner == (getpid(), current_thread())
            if same:
                seen.update(shapes)
                shapes.clear()
            yield
            if same and not final:
                shapes.update(seen)

    return phase


def validate(kind: str, payload: dict) -> None:
    check(type(payload) is dict, "OBJECT_REQUIRED")
    # JSON Schema alone can treat NaN as a number. Check direct callers too.
    raw = canonical(payload)
    validator = _validator(kind)
    cache = _ACTIVE.get()
    key = None
    if (cache is not None and type(kind) is str and kind in _ELIGIBLE and
            len(raw) <= _BYTE_LIMIT and cache[0]() and _json_tree(payload)):
        key = (kind, raw)
        if cache[1].get(key) is validator:
            return
    error = next(validator.iter_errors(payload), None)
    # No source text, paths, values or identifiers in error messages.
    check(error is None, "SCHEMA_" + kind)
    if key is not None and len(cache[1]) < _ENTRY_LIMIT:
        cache[1][key] = validator
