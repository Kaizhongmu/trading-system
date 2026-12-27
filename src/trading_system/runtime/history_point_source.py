"""Read a pinned development forecast without reopening the mixed holdout report."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from .. import history_sample as sample, replay_beta as beta, replay_candidate, replay_terminal
from .. import stock_scale_replay as stock
from ..core import ET, canonical, check, decode, digest, instant
from ..shadow_exchange import private_dir, private_read
from ..slots import MINUTE


def _read(path, pin):
    return decode(private_read(path, stock._pin(pin)))


def _release(root, clock):
    from desktop import refresh_release as rr

    cfg = root / "网页版" / "配置.json"
    raw = private_read(cfg)
    settings = decode(raw)
    folder = Path(settings["release"])
    check(root in folder.parents, "POINT_RELEASE_PATH")
    private_dir(folder)
    manifest = _read(folder / "manifest.json", settings["manifest"])
    replay_terminal.limits(
        manifest, dict(schema=1, mode="shadow", run_id=folder.name, app=rr.APP, effective_sessions=0)
    )
    replay_terminal.limits(manifest["replay"], dict(day_credit=0))
    began = instant(clock())
    check(
        max(instant(manifest[k]) for k in ("as_of", "runtime_as_of"))
        <= began
        < instant(manifest["valid_until"]),
        "POINT_EXPIRED",
    )
    review = rr.build.read_pin(canonical(manifest["review"]))
    private_read(folder / "review.json", review["sha256"])
    # The point is anchored directly by the stock proof in this manifest.
    # No aggregate metric or decoded UI value is an input to this estimate.
    rr._verify_app(folder / rr.APP, review, manifest["files"])

    def finish():
        check(private_read(cfg) == raw, "POINT_CHANGED")
        private_read(folder / "manifest.json", settings["manifest"])
        at = clock()
        check(began <= instant(at) < instant(manifest["valid_until"]), "POINT_EXPIRED")
        return dict(checked_at=at, valid_until=manifest["valid_until"], as_of=manifest["as_of"])

    return manifest["replay"], began, finish


def _witness(root, pins, began):
    folder = root / "个股时段验证-01"
    locked = folder / "事前登记-01.json"
    key = stock._pin(pins["stock_plan_sha256"])
    anchor = replay_candidate.read_locked(locked, key)
    paths = dict(
        factors=root / "系统逐日回放-01" / "因子",
        minute=root / "历史回放-01" / "分钟",
        output=root / "同格市场基准-01" / "配对",
        plan_path=root / "同格市场基准-01" / "运行前约束.json",
        pin=anchor["protocol"],
        archive=root / "分钟历史验收" / "2022H2.zip",
    )
    output = private_dir(folder / "时序-01")
    plan, dates = stock._bind(locked, key, paths, output)
    proof = _read(folder / "复演-02.json", pins["stock_receipt_sha256"])
    check(instant(plan["registered_at"]) <= instant(proof["checked"]) <= began, "POINT_EXPIRED")
    code = {
        m.__name__: digest(Path(m.__file__).read_bytes())
        for m in (stock, stock.scale, stock.metrics, beta)
    }
    replay_terminal.limits(
        proof,
        dict(
            plan=key,
            scope=stock.LIMITS,
            dates=dates[61:],
            days_prior_to_labels=39,
            restricted_files=119,
            code=code,
            summary=pins["stock_sha256"],
            state=pins["stock_state_sha256"],
        ),
    )
    state = _read(output / "state.json", proof["state"])
    summary = _read(output / "summary.json", proof["summary"])
    replay_terminal.limits(
        state,
        dict(
            version=proof["model_version"],
            as_of=dates[-1],
            requires_verified_history=True,
            **stock.LIMITS,
        ),
    )
    replay_terminal.limits(
        summary,
        dict(
            schema="HIST-25-v1",
            plan=key,
            state=proof["state"],
            parent=plan["parent"],
            head=state["head"],
            **stock.LIMITS,
        ),
    )
    return plan, dates, paths, proof["checked"]


def _members(data, market):
    with ZipFile(BytesIO(data)) as archive:
        files = {
            sample._NAME.fullmatch(entry["name"])[2]: entry["name"]
            for entry in sample._members(archive)
            if entry["name"].startswith("minute_by_symbol/")
        }
    check(len(files) == 4 and market in files, "POINT_MEMBERS")
    return files


def _bars(stream, session):
    """Stream one regular session, reading only the next date before stopping."""
    columns = ["timestamp", *sample._COLUMNS, "session"]
    check(stream.readline().rstrip() == ",".join(columns).encode(), "POINT_HEADER")
    day = session["session_date"]
    target = day.encode()
    opening = instant(session["open_at"]).astimezone(ET)
    previous = -1
    while True:
        date = stream.read(10)
        if not date or date > target:
            return
        line = stream.readline()
        if date < target:
            continue
        row = line.rstrip().split(b",")
        wall = row[0]
        check(
            len(row) == len(columns)
            and len(wall) == 9
            and wall[:1] == b" "
            and wall[3:4] == b":"
            and wall[6:] == b":00"
            and wall[1:3].isdigit()
            and wall[4:6].isdigit()
            and int(wall[4:6]) < 60,
            "POINT_MINUTE",
        )
        offset = 60 * int(wall[1:3]) + int(wall[4:6])
        check(
            previous < offset
            and row[-1] == (b"pre" if offset < 570 else b"reg" if offset < 960 else b"post"),
            "POINT_ORDER",
        )
        previous = offset
        if row[-1] == b"reg":
            start = opening + (offset - 570) * MINUTE
            raw = sample._bar(day, [sample._prices(row[1:6])], False)
            yield dict(raw, start_at=start.isoformat(), end_at=(start + MINUTE).isoformat())


class Ledger:
    """A fresh, private, request-local view. Only pinned development days are addressable."""

    def __init__(self, archive, clock, *, stack=None):
        from . import archived_history

        root = private_dir(Path(archive))
        self.pins, began, self.finish = _release(root, clock)
        source = stack.enter_context(archived_history.inputs(root)) if stack is not None else root
        plan, dates, self.paths, self.reviewed_at = _witness(source, self.pins, began)
        ref = _read(self.paths["plan_path"], plan["protocol"])
        check(self.pins["minute_sha256"] == ref["minute_pin"], "POINT_PARENT")
        self.parent = _read(self.paths["output"] / "summary.json", plan["parent"])
        replay_terminal.limits(
            self.parent,
            dict(
                schema=beta._SCHEMA,
                protocol=plan["protocol"],
                point_in_time=False,
                eligible=False,
                released=False,
                day_credit=0,
                effective_sessions=0,
                frozen_evaluated=False,
                production_changed=False,
            ),
        )
        sessions = [s for s in beta.evaluation_sessions(available_at=ref["created_at"]) if s["open_at"]][
            :100
        ]
        self.entries = beta._inputs(ref, self.paths["factors"], sessions)
        self.sessions = sessions[61:]
        self.days = dates[61:]
        self.cutoffs = dates[59:98]
        self.archive_pin = plan["archive"]
        self.data = sample._read_private(self.paths["archive"], self.archive_pin)
        self.files = _members(self.data, ref["market"])
        self.members = sorted(self.files)
        self.market = self.members.index(ref["market"])
        self.symbols = [s for s in self.members if s != ref["market"]]

    def bars(self, index, symbol):
        with ZipFile(BytesIO(self.data)) as archive, archive.open(self.files[symbol]) as stream:
            yield from _bars(stream, self.sessions[index])

    def forecast(self, index):
        previous = self.entries[index - 1]["review_sha256"] if index else None
        return beta._source(
            self.paths["factors"],
            self.paths["minute"],
            self.entries[index],
            self.days[index],
            self.cutoffs[index],
            previous,
        )

    def review(self, index, original):
        day, entry = self.days[index], self.entries[index]
        pin = entry["source_review_sha256"]
        data = _read(self.paths["minute"] / (day + ".review.json"), pin)
        replay_terminal.limits(
            data,
            dict(
                forecast_sha256=original,
                **{k: entry[k] for k in ("day", "phase", "version", "through", "fit_rows", "added_rows")},
            ),
        )
        return data, pin

    def model(self, index, issued):
        # Day T uses the state sealed at T-2. The mixed summary stays opaque.
        minute = self.paths["minute"]
        summary = private_read(minute / "summary.json", self.pins["minute_sha256"])
        if index < 2:
            kind = ("initial", "preparation")[index]
            raw = private_read(minute / (kind + ".json"))
            check(summary.count(canonical({kind + "_sha256": digest(raw)})[1:-1]) == 1, "POINT_STATE_PIN")
            state = decode(raw)["state"]
        else:
            previous, pin = self.forecast(index - 2)
            state = self.review(index - 2, pin)[0]["update"]
            check(previous["day"] == self.cutoffs[index], "POINT_CUTOFF")
        replay_terminal.limits(state, {k: issued[k] for k in ("through", "fit_rows", "version")})
        check(digest(canonical(state["model"])) == issued["version"], "POINT_VERSION")
        return state["model"]

    def benchmark(self, index, issued, pin):
        """Replay the contemporaneous market-only control, without any market outcome."""
        day = self.days[index]
        month = day[:7]
        folder = self.paths["output"]
        ledger = _read(folder / (month + ".month.json"), self.parent["months"][month])
        (row,) = [r for r in ledger["rows"] if r["day"] == day]
        receipt = _read(folder / (day + ".forecast.json"), row["forecast"])
        for item in (row, receipt):
            replay_terminal.limits(
                item,
                dict(
                    day=day,
                    version=issued["version"],
                    through=issued["through"],
                    cutoff=self.cutoffs[index],
                    original=pin,
                ),
            )
        estimates = {r["member"]: r for r in receipt["estimates"]}
        records, counts = beta._before(self.sessions[index], issued["records"], estimates, self.market)
        replay_terminal.limits(receipt, dict(rows=records, counts=counts, estimates=row["estimates"]))
        return records, estimates, row

    def verify_pairs(self, row, review_pin, records, review):
        path = self.paths["output"] / (row["day"] + ".review.json")
        closed = _read(path, row["review"])
        scores, _ = beta._after(records, review["results"], self.market)
        replay_terminal.limits(
            closed,
            dict(day=row["day"], forecast=row["forecast"], source_review=review_pin, results=scores),
        )
        return scores
