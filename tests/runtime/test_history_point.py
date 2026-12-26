"""Private, disposable, synthetic history. No production archive or server."""
from io import BytesIO
from pathlib import Path
from statistics import NormalDist
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile, ZIP_DEFLATED

from desktop import refresh_release as rr
from trading_system import history_fit, history_sample, minute_replay, replay_beta as beta
from trading_system import stock_scale_replay as stock
from trading_system.core import canonical, digest
from trading_system.runtime import history_point as point, history_point_source as src
from trading_system.shadow_exchange import store_new

START = "2025-02-01T09:00:00-05:00"
CHECKED = "2025-02-02T09:00:00-05:00"
AT = "2025-02-03T12:00:00-05:00"
EXPIRES = "2025-02-04T09:00:00-05:00"
SYMBOLS = ("ABC", "DEF", "IDX", "XYZ")
MARKET = 2
PIN = "1" * 64


def put(path, data):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    return store_new(path, canonical(data) if type(data) is dict else data)


def tape(session, missing):
    header = ",".join(["timestamp", *history_sample._COLUMNS, "session"])
    rows = [header]
    for i in range(390):
        if i == missing:
            continue
        t = 570 + i
        p = 10000 + i + i % 7
        fields = [p - 1, p + 4, p - 5, p, 100 + i] + ["forbidden"] * (len(history_sample._COLUMNS) - 5)
        rows.append(
            f'{session["session_date"]} {t//60:02}:{t%60:02}:00,' + ",".join(map(str, fields)) + ",reg"
        )
    return ("\n".join(rows) + "\n").encode()


def sample_archive(path, session, missing):
    data = BytesIO()
    entries, bars = [], {}
    with ZipFile(data, "w", ZIP_DEFLATED) as z:
        for symbol in SYMBOLS:
            raw = tape(session, missing if symbol == "ABC" else None)
            bars[symbol] = list(src._bars(BytesIO(raw), session))
            for kind in ("day", "minute"):
                name = f"{kind}_by_symbol/{symbol}_{kind}.csv"
                content = raw if kind == "minute" else b"unused"
                z.writestr(name, content)
                entries.append(dict(name=name, bytes=len(content), sha256=digest(content)))
        for name in history_sample._EXTRA - {"manifest.json"}:
            z.writestr(name, b"never used")
        z.writestr(
            "manifest.json",
            canonical(
                dict(
                    product="stock_sample_2022H2",
                    trading_days_missing=[],
                    first_day="2022-07-01",
                    last_day="2022-12-31",
                    files_count=8,
                    files=entries,
                    bytes_total=sum(e["bytes"] for e in entries),
                )
            ),
        )
    return put(path, data.getvalue()), bars


def state(day, n, intercept, parent=None):
    model = dict(
        features=list(history_fit._NAMES),
        means=[0.0] * 4,
        scales=[1.0] * 4,
        weights_bps=[0.1] * 4,
        intercept_bps=intercept,
        ridge=0.1,
        sigma_bps=8.0,
        zero_sigma_bps=6.0,
    )
    return dict(model=model, through=day, fit_rows=n, version=digest(canonical(model)), parent=parent)


def identity(day, model):
    return dict(day=day, phase="development", **{k: model[k] for k in ("version", "through", "fit_rows")})


class Point(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.minute = self.root / "历史回放-01" / "分钟"
        self.factors = self.root / "系统逐日回放-01" / "因子"
        self.beta = self.root / "同格市场基准-01"
        self.beta.mkdir(mode=0o700)
        self.stock = self.root / "个股时段验证-01"
        self.archive = self.root / "分钟历史验收" / "2022H2.zip"
        self.out = self.beta / "配对"
        self.release = self.root / "build"
        self.config = self.root / "网页版" / "配置.json"
        self.sessions = [s for s in beta.evaluation_sessions(available_at=START) if s["open_at"]][:100]
        self.dates = [s["session_date"] for s in self.sessions]
        self.day = self.dates[61]
        self.session = self.sessions[61]
        mock = patch.object(rr, "_verify_app")
        self.app = mock.start()
        self.addCleanup(mock.stop)

    def install(self, missing=None):
        archive_pin, bars = sample_archive(self.archive, self.session, missing)
        initial = state(self.dates[59], 300, 1.0)
        prep = state(self.dates[60], 400, 2.0, initial["version"])
        first = put(self.minute / "initial.json", dict(state=initial))
        second = put(self.minute / "preparation.json", dict(state=prep))
        self.minute_pin = put(
            self.minute / "summary.json", dict(initial_sha256=first, preparation_sha256=second)
        )

        def read(sym, *_, **kwargs):
            return dict(bars=bars[sym], complete=len(bars[sym]) == 390, missing=[])

        raw, frame = minute_replay._freeze(
            SimpleNamespace(symbols=SYMBOLS, minutes=read), self.session, initial
        )
        rows, labels, _ = minute_replay._reveal(self.session, raw, frame, train=True, score=True)
        self.post = state(self.day, 400 + len(rows), 3.0, prep["version"])
        self.forecast = self.minute / (self.day + ".forecast.json")
        old = identity(self.day, initial)
        pin = put(self.forecast, dict(old, records=frame))
        self.review = self.minute / (self.day + ".review.json")
        closed = put(
            self.review,
            dict(
                old,
                forecast_sha256=pin,
                results=labels,
                added_rows=len(rows),
                updated_version=self.post["version"],
                update=self.post,
            ),
        )
        entries = [dict(day=day) for day in self.dates[61:]]
        for i, s in enumerate((initial, prep, self.post)):
            day = entries[i]["day"]
            record = identity(day, s)
            origin = (
                pin if i == 0 else put(self.minute / (day + ".forecast.json"), dict(record, records=[]))
            )
            link = put(
                self.factors / (day + ".forecast.json"),
                dict(record, original_sha256=origin, previous_review_sha256=PIN if i else None),
            )
            entries[i].update(
                record,
                source_review_sha256=closed,
                added_rows=len(rows),
                forecast_sha256=link,
                review_sha256=PIN,
            )
        protocol = put(
            self.factors / "protocol.json",
            dict(period="development", minute_summary_sha256=self.minute_pin, archive_pin=archive_pin),
        )
        development = put(
            self.factors / "summary.json",
            dict(
                protocol_sha256=protocol,
                schema="REPLAY-FACTORS-1",
                scope="SAMPLE_ONLY",
                eligible=False,
                frozen_evaluated=False,
                day_credit=0,
                days=entries,
            ),
        )
        market_pin = self.market(frame, labels, pin, closed, initial)
        self.authorize(development, archive_pin, market_pin)

    def market(self, frame, labels, origin, closed, initial):
        estimates = {i: dict(member=i, common=60, beta=1.2, reason=None) for i in (0, 1, 3)}
        records, counts = beta._before(self.session, frame, estimates, MARKET)
        scores, _ = beta._after(records, labels, MARKET)
        ident = dict(
            day=self.day,
            version=initial["version"],
            through=initial["through"],
            cutoff=self.dates[59],
            original=origin,
            estimates=list(estimates.values()),
        )
        forecast = put(self.out / (self.day + ".forecast.json"), dict(ident, rows=records, counts=counts))
        review = put(
            self.out / (self.day + ".review.json"),
            dict(day=self.day, forecast=forecast, source_review=closed, results=scores),
        )
        month = self.day[:7]
        return put(
            self.out / (month + ".month.json"),
            dict(rows=[dict(ident, forecast=forecast, review=review)]),
        )

    def authorize(self, development, archive_pin, month):
        rules = dict(
            schema=beta._SCHEMA,
            first_day=62,
            last_day=100,
            last_price_day=98,
            horizon=6,
            slots=2,
            window=60,
            last_lag=2,
            regular_minutes=390,
            common_minimum=30,
            sensitivity_minimum=60,
            return_minutes=5,
            period="development",
            shrink="(2*raw+1)/3",
            reports=list(beta._CONTROLS),
            adjustment="BY",
            alternative="greater",
            center=False,
            include_overnight=False,
            first_leg="open_to_first_close",
            sensitivity="raw beta coefficient only",
            scope="target members except market, all available frames",
            same_slot_market="frozen market prediction only",
            scale="same candidate sigma for each of three, prior zero separately",
            intervals="gaussian central 80/90",
            weights="daily average slot then equal day",
            metric="gaussian log score gain nats",
            frozen_evaluated=False,
            promotion=False,
            effective_sessions=0,
            expected_start=self.day,
            expected_end=self.dates[-1],
            calendar=self.session["calendar_version"],
            market=SYMBOLS[MARKET],
            development_pin=development,
            archive_pin=archive_pin,
            minute_pin=self.minute_pin,
            created_at=START,
        )
        protocol = put(self.beta / "运行前约束.json", rules)
        parent = put(
            self.out / "summary.json",
            dict(
                schema=beta._SCHEMA,
                protocol=protocol,
                point_in_time=False,
                eligible=False,
                released=False,
                day_credit=0,
                effective_sessions=0,
                frozen_evaluated=False,
                production_changed=False,
                months={self.day[:7]: month},
            ),
        )
        locked = self.stock / "事前登记-01.json"
        plan = put(
            locked,
            dict(
                schema="HIST-25-v1",
                registered_at=START,
                method=stock.METHOD,
                protocol=protocol,
                parent=parent,
                development=development,
                archive=archive_pin,
            ),
        )
        locked.chmod(0o400)
        state_pin = put(
            self.stock / "时序-01" / "state.json",
            dict(
                version=PIN,
                head=PIN,
                as_of=self.dates[-1],
                requires_verified_history=True,
                **stock.LIMITS,
            ),
        )
        summary = put(
            self.stock / "时序-01" / "summary.json",
            dict(
                schema="HIST-25-v1", plan=plan, state=state_pin, parent=parent, head=PIN, **stock.LIMITS
            ),
        )
        modules = (stock, stock.scale, stock.metrics, beta)
        proof = put(
            self.stock / "复演-02.json",
            dict(
                plan=plan,
                scope=stock.LIMITS,
                dates=self.dates[61:],
                days_prior_to_labels=39,
                restricted_files=119,
                model_version=PIN,
                checked=CHECKED,
                summary=summary,
                state=state_pin,
                code={m.__name__: digest(Path(m.__file__).read_bytes()) for m in modules},
            ),
        )
        approval = put(self.release / "review.json", dict(note="SYNTHETIC PRIVATE NOTE"))
        replay = dict(
            stock_plan_sha256=plan,
            stock_receipt_sha256=proof,
            stock_sha256=summary,
            stock_state_sha256=state_pin,
            day_credit=0,
            minute_sha256=self.minute_pin,
        )
        manifest = put(
            self.release / "manifest.json",
            dict(
                replay=replay,
                mode="shadow",
                schema=1,
                files={},
                app=rr.APP,
                run_id=self.release.name,
                effective_sessions=0,
                as_of=START,
                runtime_as_of=START,
                valid_until=EXPIRES,
                review=dict(sha256=approval, batch="fixture"),
            ),
        )
        put(self.config, dict(release=str(self.release), manifest=manifest))

    def get(self, **kwargs):
        return point.project(self.root, lambda: AT, **kwargs)

    def test_end_to_end_issued_point_and_delayed_training(self):
        self.install()
        result = self.get()
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["symbols"], ["ABC", "DEF", "XYZ"])
        self.assertEqual(result["days"], self.dates[61:])
        self.assertEqual(result["slot"], 14)
        self.assertEqual(len(result["slots"]), 192)
        self.assertEqual(result["reviewed_at"], CHECKED)
        p = result["point"]
        self.assertEqual(p["p_up_source"], "DERIVED_NORMAL")
        self.assertAlmostEqual(p["p_up"], 1 - NormalDist(p["mean_bps"], p["sigma_bps"]).cdf(0))
        self.assertEqual(p["error_bps"], p["actual_bps"] - p["mean_bps"])
        self.assertEqual(p["market_beta_bps"], p["market_beta"] * p["market_mean_bps"])
        self.assertAlmostEqual(
            p["mean_bps"], p["intercept_bps"] + sum(i["contribution_bps"] for i in p["inputs"])
        )
        follow = result["follow_up"]
        self.assertEqual(
            [
                p["through"],
                follow["next_through"],
                follow["updated_through"],
                follow["next_day"],
                follow["effective_day"],
            ],
            self.dates[59:64],
        )
        self.assertTrue(follow["included_in_update"])
        self.assertEqual(follow["updated_version"], self.post["version"])
        self.assertNotEqual(follow["next_version"], follow["updated_version"])
        self.assertFalse(result["orders"] or result["production"] or result["day_credit"])
        for token in (b"SYNTHETIC PRIVATE NOTE", b'"close"', b'"open"', str(self.root).encode()):
            self.assertNotIn(token, canonical(result))
        last = self.get(symbol="XYZ", day=self.day, slot="191")
        self.assertEqual(last["point"]["horizon_end"], self.session["close_at"])
        self.assertEqual(last["symbol"], "XYZ")

    def test_selection_never_substitutes_another_member_day_or_slot(self):
        self.install()
        for key, value in (
            ("slot", True),
            ("slot", 192),
            ("slot", "-1"),
            ("symbol", "IDX"),
            ("symbol", "../"),
            ("day", "2022-11-22"),
            ("day", "../forbidden"),
        ):
            with self.subTest(key=key, value=value):
                result = self.get(**{key: value})
                self.assertEqual(result["status"], "out_of_scope")
                self.assertEqual(result["reason"], key.upper() + "_OUT_OF_SCOPE")
                self.assertIsNone(result["point"])
        self.assertEqual(self.get(slot=13)["reason"], "SHORT_WINDOW")

    def test_gap_after_issue_preserves_forecast_and_never_supplies_a_score(self):
        self.install(missing=34)
        result = self.get(slot=14)
        self.assertEqual(result["reason"], "MISSING_SIX_MINUTES")
        self.assertIsNotNone(result["point"]["mean_bps"])
        self.assertIsNone(result["point"]["actual_bps"])
        self.assertIsNone(result["point"]["error_bps"])
        self.assertFalse(result["follow_up"]["included_in_update"])
        self.assertEqual(self.get(slot=17)["reason"], "GAP_SLOTS")
        self.assertEqual(self.get(slot=17, symbol="DEF")["status"], "verified")

    def test_no_cached_answer_after_change_or_clock_expiry(self):
        self.install()
        self.assertEqual(self.get()["status"], "verified")
        for times in ((START,), (EXPIRES,), (AT, EXPIRES), (AT, CHECKED)):
            answer = point.project(self.root, iter(times).__next__)
            self.assertEqual(answer["status"], "expired")
            self.assertFalse(answer["symbols"] or answer["point"])
        for path in (
            self.archive,
            self.review,
            self.forecast,
            self.minute / "initial.json",
            self.out / (self.day + ".review.json"),
            self.stock / "复演-02.json",
        ):
            raw = path.read_bytes()
            path.write_bytes(raw + b" ")
            self.assertEqual(self.get()["status"], "unverified")
            path.write_bytes(raw)
        self.review.chmod(0o644)
        self.assertEqual(self.get()["status"], "unverified")
        self.review.unlink()
        self.assertEqual(self.get()["status"], "missing")

    def test_loading_limits_and_no_holdout_tape(self):
        self.install()
        raw = tape(self.session, None)
        stream = BytesIO(raw + b"9999-12-31\xff")
        self.assertEqual(len(list(src._bars(stream, self.session))), 390)
        self.assertEqual(stream.tell(), len(raw) + 10)
        view = point.Ledger(self.root, lambda: AT)
        issued, pin = view.forecast(0)
        closed, _ = view.review(0, pin)
        result = point._follow_up(SimpleNamespace(days=[self.day]), 0, closed, True)
        self.assertEqual(result["next_reason"], "END_OF_DEVELOPMENT")
        self.assertEqual(result["effective_reason"], "END_OF_DEVELOPMENT")
        delayed, _ = view.forecast(1)
        early = dict(delayed, through=self.day)
        with patch.object(view, "forecast", return_value=(early, None)), self.assertRaisesRegex(
            ValueError, "POINT_EMBARGO"
        ):
            point._follow_up(view, 0, closed, True)
        frame = issued["records"][14 * 4]
        prefix = list(view.bars(0, "ABC"))[:30]
        model = view.model(0, issued)
        with self.assertRaisesRegex(ValueError, "HISTORY_FLAGS"):
            point._issue(
                self.session,
                prefix,
                [r["slot_end"] for r in issued["records"][:60:4]],
                dict(frame, mean_bps=999.0),
                model,
            )
