"""Read-only restoration of a research version. No working credentials or live sinks."""
from __future__ import annotations

from . import history_fit
from .core import canonical, check, decode, digest
from .shadow_exchange import private_dir, private_read


def restore(*, root, summary_pin):
    """Bind the archived model to its parents and latest simulated outcome.

    The caller verifies raw archives and the quality plan separately before
    reproduction. Restoring coefficients alone cannot advance the training run.
    """
    data = decode(private_read(private_dir(root)/"summary.json", summary_pin))
    check(not data["eligible"] and not data["released"] and
          not data["point_in_time"] and data["day_credit"] == data["effective_sessions"] == 0,
          "RESEARCH_ONLY")
    scope = data["scope"]
    days = data["days"]
    check([r["day"] for r in days] == sorted({r["day"] for r in days}), "RESTORE_DATE_ORDER")
    if scope == "MARKET_MIDQUOTE_ONLY":
        check(data["quality_revision"] == "S57" and data["independent_test"] is False
              and len(days) == 225, "REPAIR_REQUIRED")
        private_read(root/"protocol.json", data["protocol"])
        parent, latest = None, None
        for row in days:
            day = row["day"]
            review = decode(private_read(root/(day+".review.json"), row["review_sha256"]))
            forecast = decode(private_read(root/(day+".forecast.json"), row["forecast_sha256"]))
            check(review["day"] == forecast["day"] == day and
                  review["forecast_sha256"] == row["forecast_sha256"] and
                  forecast["previous_review_sha256"] == parent and
                  row["version"] == forecast["version"] == review["version"] and
                  row["checkpoint_sha256"] == review["checkpoint_sha256"], "RESTORE_LINEAGE")
            if row["factors_sha256"]:
                private_read(root/(day+".factors.json"), row["factors_sha256"])
            if row["updated"]:
                checkpoint = decode(private_read(root/(day+".checkpoint.json"), row["checkpoint_sha256"]))
                state = checkpoint["state"]
                check(row["phase"] != "frozen" and row["complete"] and day == state["through"] and
                      row["updated"] == state["version"] == digest(canonical(state["model"])) and
                      state["parent"] == (latest["version"] if latest else None) and
                      checkpoint["forecast_sha256"] == row["forecast_sha256"], "RESTORE_PARENT")
                latest = state
            parent = row["review_sha256"]
        check(latest and all(r["phase"] == "frozen" and r["version"] == latest["version"]
                            and not r["updated"] for r in days[-60:]), "RESTORE_FREEZE")
        state = latest
    else:
        check(scope == "INDEX_PRICE_ONLY" and data["schema"] == "ORDINAL-REPLAY-1"
              and len(days) == 390, "RESTORE_SCOPE")
        last = days[-1]
        review = decode(private_read(root/(last["day"]+".review.json"), last["review_sha256"]))
        private_read(root/(last["day"]+".forecast.json"), last["forecast_sha256"])
        state = review["update"]
        check(state["through"] == last["day"] and state["version"] == last["updated_version"]
              and digest(canonical(state["model"])) == state["version"] and all(
                  not r["updated_version"] and r["version"] == state["version"]
                  for r in data["frozen_evaluation"]["days"]), "RESTORE_ORDINAL")
    check(data["final_version"] == state["version"] and state["fit_rows"] > 0, "RESTORE_FINAL")
    model = state["model"]
    check(len(model["features"]) == len(model["weights_bps"]) == len(model["means"])
          == len(model["scales"]) == 4 and model["sigma_bps"] > 0
          and history_fit._predict(model, model["means"]) == model["intercept_bps"],
          "RESTORE_COEFFICIENTS")
    return dict(scope=scope, through=state["through"], model=model, fit_rows=state["fit_rows"],
                version=state["version"], source_pin=summary_pin, eligible=False, orders=False, day_credit=0)
