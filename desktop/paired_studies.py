"""Mount two pre-verified research runs without exposing messages or market tapes."""
from trading_system import (early_archive, flow_archive, flow_factor, flow_replay, flow_reports,
                            late_archive, late_factor, late_reports, late_state,
                            replay_candidate, transfer_study)
from trading_system.core import canonical, check, decode, digest
from trading_system.shadow_exchange import private_read

from . import paired_projection as evidence
from .replay_projection import _snapshot


def _sums(result, base=False):
    n = result["n"]
    if base:
        values = result["side"]
        x, old = values["joint"], values["current"]
        bands = result["bands"]["joint"]
        return dict(n=n, log=x["log_sum"], control=old["log_sum"], matched=values["matched"]["log_sum"],
                    zero=values["zero"]["log_sum"], absolute=x["abs_sum"], square=x["square_sum"],
                    votes=x["votes"], hits=x["hits"], g80=x["g80"], g90=x["g90"],
                    intervals=bands["n"], h80=bands["h80"], h90=bands["h90"])
    values = result["sides"]
    x = values["with"]
    return dict(n=n, log=x["log"], control=values["without"]["log"], matched=values["matched"]["log"],
                zero=values["zero"]["log"], absolute=x["absolute"], square=x["square"],
                votes=x["votes"], hits=x["hits"], g80=x["gaussian80"], g90=x["gaussian90"],
                intervals=x["intervals"], h80=x["h80"], h90=x["h90"])


def _model(row, issue, prior, days, i, flow):
    """Prove the daily labels on the screen agree with the bound issue."""
    model = issue["model"]
    study = flow_factor if flow else late_factor
    n, active, slope = model["n"], model["active"], model["slope"]
    check(evidence._count(n) and n <= min(study.METHOD["lookback"], max(0, i-1))
          and type(active) is bool and late_factor.finite(model["xx"]) and model["xx"] >= 0
          and late_factor.finite(model["xy"]) and active == (n >= study.METHOD["minimum"] and model["xx"] > 0)
          and model["rule"] == study.idea(), "PAIR_MODEL_SCOPE")
    if n:
        allowed = days[max(0, i-1-study.METHOD["lookback"]):i-1]
        check(model["training_start"] in allowed and model["through"] in allowed and
              allowed.index(model["through"])-allowed.index(model["training_start"])+1 >= n, "PAIR_AS_OF")
    else:
        check(model["training_start"] is model["through"] is None, "PAIR_BLANK")
    version = digest(canonical({k:v for k,v in model.items() if k!="version"})) if active else None
    refit = active and version != (prior and prior["version"])
    change = bool(refit and prior and prior["version"] and slope != prior["slope"])
    expected = (min(study.METHOD["slope_limit"],
                    max(0., n/(n+study.METHOD["prior_days"])*model["xy"]/model["xx"])) if active else None)
    evidence._eq([model["version"], row["version"], row["refit"], row["change"],
                  row["train_days"], slope, row["slope"]],
                 [version, version, refit, change, n, expected, expected], "PAIR_FIT")
    if flow:
        values = issue["x"]
        check(type(values) is dict and all(k in _STEPS and late_factor.finite(x) and abs(x)<=1
              for k,x in values.items()), "PAIR_INPUT")
        keys = [k for k in study.SLOTS[:row["base_issued"]] if str(k) in values] if active else []
        evidence._eq([f["step"] for f in issue["forecasts"]], keys, "PAIR_GRID")
        for item in issue["forecasts"]:
            mu,sigma = item["sides"]["without"]
            check(item["sides"]["with"][0] == mu+sigma*slope*values[str(item["step"])], "PAIR_FLOW")


_STEPS = frozenset(map(str,flow_factor.SLOTS))


def _project(row, issue, graded):
    data = {k:row[k] for k in ("day","cutoff","regular","reason","train_days","slope","base_refit",
                               "refit","change","base_issued","issued","missing")}
    for key,pin in (("base_version",issue["version"]),("version",row["version"])):
        data[key] = evidence._pin(pin)[:12] if pin is not None else None
    return dict(data, base=_sums(graded,True), all=_sums(row["all"]), six=_sums(row["six"]))


def _study(ref, prices, manifest, *, flow):
    root,pin,frozen,plan_pin,review,review_pin = ref
    book,price_pin = prices
    schema = "HIST-19" if flow else "HIST-18"
    witness = decode(private_read(review,review_pin))
    check(witness["price" if flow else "compact_archive"]==evidence._pin(price_pin),"PAIR_WITNESS")
    plan = replay_candidate.read_locked(frozen,plan_pin)
    if flow:
        days = flow_archive.dates()
        loader = flow_replay
        _,packs = late_reports._verified(root,pin,days,flow_factor,schema,flow_reports.GAPS)
    else:
        days = transfer_study.dates()+late_archive.dates()+early_archive.dates()
        check(plan["previous_plans"] == [manifest[k+"_plan_sha256"] for k in
                                        ("transfer","tuning","early")], "PAIR_ANCESTRY")
        loader = late_state
        _,packs = late_reports._load(root,pin)
    status = loader.load(root,protocol=frozen,plan_pin=plan_pin,summary_pin=pin,
                         review=review,review_pin=review_pin)
    check(status["as_of"]==days[-1], "PAIR_TERMINAL")
    result = []
    prior = None
    rows = evidence.verified_days(source=root,price_root=book,report_pin=pin,price_pin=price_pin,
                                  market=days,schema=schema)
    links = [r["receipt"] for month in sorted(packs) for r in packs[month]["rows"]]
    for i,(row,issue,_,graded) in enumerate(rows):
        check(row["receipt"]==links[i], "PAIR_PACKET")
        _model(row,issue,prior,days,i,flow)
        result.append(_project(row,issue,graded))
        prior = row
    check(len(result)==len(days)==len(links), "PAIR_DATES")
    return witness["checked"], result


def overlay(page,manifest,late,late_price,flow,flow_price):
    value = _snapshot(page,manifest["projection_sha256"],has_risk=True)
    check(manifest["schema"]==value["schema"] and late_state.no_credit(value)
          and late_state.no_credit(manifest) and {"tuning","transfer","issuer"} <= value.keys()
          and not {"flow","late","flow_at","late_at"}.intersection(value), "PAIR_PARENT")
    value["flow_at"],value["flow"] = _study(flow,flow_price,manifest,flow=True)
    value["late_at"],value["late"] = _study(late,late_price,manifest,flow=False)
    check(value["flow"][-1]["day"] < value["late"][0]["day"], "PAIR_OVERLAP")
    return canonical(value)


def lineage(base, refs):
    late,late_price,flow,flow_price,expected = refs
    result = dict(base,projection_sha256=expected,study_projection=base["projection_sha256"])
    for name,ref,book in (("flow",flow,flow_price),("late",late,late_price)):
        for label,i in (("",1),("_plan",3),("_receipt",5)):
            result[name+label+"_sha256"] = ref[i]
        result[name+"_price_sha256"] = book[1]
    return result
