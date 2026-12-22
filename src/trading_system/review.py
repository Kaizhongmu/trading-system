"""Local read-only engineering checks. No saved state, dispatch, transmission or release."""
from __future__ import annotations

import json
from pathlib import Path
import sys

from .core import SafeParser, check, decode
from .operations import account_usage, fault_state, latency_summary, plan_night
from .recovery import audit_backup, audit_restore

_COMMANDS = ("status", "schedule", "usage", "faults", "latency", "shadow", "backup", "restore", "safety", "change")
_ROOT = Path(__file__).resolve().parents[2]


def status():
    """Validate the checked-out review-only registry. Never infer operations from a branch."""
    registry = decode((_ROOT / "config/parameters/registry.json").read_bytes())
    check(registry["mode"] == "review_only" and registry["production_enabled"] is False, "NOT_OFFLINE")
    rows = registry["parameters"]
    reserved = [f"R{i:02d}" for i in range(1, 6)]
    check(registry["mu_reserved"] == reserved and len(rows) == 73
          and {r["id"] for r in rows} == {f"S{i:02d}" for i in range(1, 74)}
          and all(r["production_value"] is None and r["status"] in
                  ("validation_start", "pending", "conflict") for r in rows), "REGISTRY")
    return dict(mode="review_only", reserved=reserved,
                validation_start=sum(r["status"] == "validation_start" for r in rows),
                conflicts=[r["id"] for r in rows if r["status"] == "conflict"],
                pending=[r["id"] for r in rows if r["status"] == "pending"],
                production_enabled=False, shadow_evidence="NOT_SUPPLIED")


def _project(cmd, args):
    if cmd == "schedule":
        result = plan_night(**args)
        return dict(checks_only_from=result["checks_only_from"], gaps=result["gaps"],
                    first_deferred=result["first_deferred"], dispatched=False)
    if cmd == "usage":
        result = account_usage(**args)
        return dict(attempts=result["attempts"], nights=len(result["nights"]),
                    milestone={k:v for k,v in result["milestone"].items() if k != "usage_by_window"},
                    limits_pending=result["limits_pending"],
                    nights_at_cpu_limit=sum(r["cpu_limit_reached"] is True for r in result["nights"].values()),
                    nights_unverified=sum(r["cpu_limit_reached"] is None for r in result["nights"].values()))
    if cmd == "faults":
        result = fault_state(**args)
        return {key: len(result[key]) for key in ("active", "blocking", "notify")}
    if cmd == "latency":
        return latency_summary(**args)
    if cmd == "shadow":
        from .shadow import assess

        result = assess(**args)
        return dict(effective_sessions=result["effective_sessions"],
                    missing_sessions=len(result["missing_sessions"]),
                    missing_true_ofi=len(result["missing_true_ofi"]),
                    duration_met=result["duration_met"], shadow_alert=result["shadow_alert"],
                    controls={key: dict(days=report["effective_sessions"],
                              measured="t" in report["paired_scores"])
                              for key, report in result["reports"].items()})
    if cmd in ("backup", "restore"):
        audit = audit_backup if cmd == "backup" else audit_restore
        raw = {key: text.encode("utf-8") for key, text in args["records"].items()}
        return audit(**{**args, "records": raw})
    if cmd == "change":
        from .change_review import preflight

        result = preflight(**args)
        check(result["released"] is False and result["production_changed"] is False, "CHANGE")
        return dict(scope="EVIDENCE_ONLY")
    if cmd == "safety":
        from .safety import diagnose

        result = diagnose(**args)
        check(result["production_changed"] is False, "SAFETY")
        def counts(rows):
            states = [r["would_alert"] for r in rows]
            return dict(flagged=states.count(True), undecided=states.count(None),
                        measured=sum(v is not None for v in states))
        return dict(scope="DIAGNOSTIC_ONLY", trial_supplied=args["candidate"] is not None,
                    T16=result["T16"],
                    T17={k: dict(counts(v["windows"]), pending_sessions=len(v["pending_sessions"]),
                                 missing_sessions=len(v["missing_sessions"]))
                         for k, v in result["T17"].items()},
                    T18=counts(result["T18"]))
    raise ValueError("COMMAND")


def inspect(cmd, raw):
    # Pins supplied on stdin cannot authenticate the person or approve a release.
    config = status()
    result = config if cmd == "status" else _project(cmd, decode(raw))
    return dict(check=cmd, summary=result, production_changed=False, released=False)


def main():
    parser = SafeParser(description=__doc__)
    parser.add_argument("command", nargs="?", choices=_COMMANDS, default="status")
    args = parser.parse_args()
    try:
        raw = b"" if args.command == "status" else sys.stdin.buffer.read()
        result = inspect(args.command, raw)
        print(json.dumps(result, sort_keys=True, allow_nan=False))
        if result["summary"].get("alarm"):
            raise SystemExit(1)
    except (ValueError, TypeError, ArithmeticError, LookupError, AttributeError,
            OSError, RecursionError, ImportError):
        # An unreadable archive manifest must still be actionable on the same day.
        reason = {"backup":"BACKUP_FAILED", "restore":"RESTORE_FAILED"}.get(args.command, "CHECK_FAILED")
        parser.exit(1, reason + "\n")


if __name__ == "__main__":
    main()
