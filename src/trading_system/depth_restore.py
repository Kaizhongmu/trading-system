"""Verify the pre-registered depth replay before loading any of its research state.

Verification here is about identity and ordering. Use depth_replay.run(verify=True)
with the external source pins to recompute all prices and statistics.
"""
from fractions import Fraction

from . import depth_archive, depth_pair, replay_candidate
from .core import canonical, check, decode, digest
from .shadow_exchange import private_dir, private_read


def _check_state(state, active, dates):
    check(state["models"] == active and state["eligible"] is state["orders"] is False
          and state["requires_verified_history"] is True and state["day_credit"] == 0
          and len(state["flags"]) == 20 and sorted(state["pending"]) == dates[-2:],
          "QUEUE_STATE")
    errors = state["calibration"]
    check(set(errors) == set(depth_pair.SIDES), "QUEUE_SIDES")
    for name in depth_pair.SIDES:
        for item in errors[name].values():
            check(len(item["errors"]) <= 120 and set(item["rates"]) == {"80", "90"}
                  and all(0 < Fraction(v) < 1 for v in item["rates"].values()), "QUEUE_ERRORS")
    return state


def restore(folder, pin, protocol, plan_pin):
    """The returned state has no delivery rights and cannot be used without its source history."""
    root = private_dir(folder)
    trial = decode(private_read(root/"summary.json", pin))
    plan = replay_candidate.read_locked(protocol, plan_pin)
    dates = plan["dates"]
    check(trial["schema"] == "HIST-07" and trial["day_credit"] == 0
          and trial["point_in_time"] is trial["eligible"] is False
          and dates == sorted(set(dates)) and dates[-1] == trial["through"] < plan["exclude_from"]
          and len(dates) == trial["nightly_checks"] and plan["policy"] == depth_archive.POLICY
          and plan["eligible"] is plan["orders"] is False and plan["study"] == trial["schema"],
          "QUEUE_RESTORE")
    depth_archive._idea(plan)
    files = {"summary.json", "bindings.json", "final.json"}
    head = trial["protocol"]
    binding = decode(private_read(root/"bindings.json", head))
    check(binding["protocol"] == plan_pin and binding["calendar"] == plan["calendar"]
          and binding["news"] == plan["news_link"] and binding["original"] == plan["predecessor_raw"],
          "QUEUE_BINDINGS")
    rows, active, last_pin = [], None, None
    for month, proof in sorted(trial["months"].items()):
        filename = month+".month.json"
        files.add(filename)
        report = decode(private_read(root/filename, proof))
        check(report["month"] == month and report["rows"][-1]["receipt"] == report["head"],
              "QUEUE_MONTH_RECEIPT")
        for r in report["rows"]:
            i, d = len(rows), r["day"]
            check(d == dates[i] and d[:7] == month and r["previous"] == head and r["day_credit"] == 0,
                  "QUEUE_ORDER")
            refs = [("forecast",r["forecast"]),("results",r["results"]),("review",r["receipt"])]
            files.update(d+"."+k+".json" for k,_ in refs)
            forecast, result, review = [decode(private_read(root/(d+"."+k+".json"),key))
                                        for k,key in refs]
            check(review["summary"] == {k:v for k,v in r.items() if k != "receipt"}
                  and forecast["day"] == result["day"] == d and result["forecast"] == r["forecast"]
                  and review["nightly"]["learning"]["previous_review_sha256"] == head
                  and review["nightly"]["learning"]["rule_key"] == plan["learning_key"]
                  and not review["nightly"]["eligible"], "QUEUE_LINEAGE")
            if r["refit"]:
                files.add(d+".fit.json")
                model = decode(private_read(root/(d+".fit.json"),r["model_pin"]))
                check(i >= 2 and model["first_use"] == d and model["embargo"] == dates[i-1]
                      and model["through"] <= dates[i-2] and model["fit_days"] >= 60
                      and model["parent"] == (active["version"] if active else None)
                      and digest(canonical(model["models"])) == model["version"]
                      and model["models"]["model"]["scales"][-1] == 1, "QUEUE_FIT")
                active, last_pin = model, r["model_pin"]
            elif r["version"] is None:
                active, last_pin = None, None
            check(forecast["version"] == r["version"] == (active["version"] if active else None)
                  and forecast["checkpoint"] == r["model_pin"] == last_pin
                  and r["through"] == (active["through"] if active else None)
                  and r["paired"] == r["scored"]+r["unscored"]
                  == sum(x["status"] == "PAIRED" for x in forecast["records"])
                  and len(result["scores"]) == r["scored"] and (active or not r["paired"]),
                  "QUEUE_LEDGER")
            check(pair_metrics(result["scores"]) == r["daily"], "QUEUE_METRICS")
            rows.append(r)
            head = r["receipt"]
    check(len(rows) == len(dates) and trial["head"] == head
          and {f.name for f in root.iterdir()} == files and active
          and trial["latest_version"] == active["version"], "QUEUE_FOOTER")
    state = _check_state(decode(private_read(root/"final.json",trial["state"])),active,dates)
    return dict(rows=rows, state=state, registered_at=plan["registered_at"], day_credit=0, eligible=False)


def pair_metrics(scores):
    # Canonical serialization sorts step strings lexically. Restore time order.
    ordered = {k:scores[k] for k in sorted(scores,key=int)}
    return depth_pair.metrics([ordered]) if ordered else None
