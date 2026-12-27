"""Inspect the dated Skill1 and Skill2 handoff. Never promote a Q02 message."""
from __future__ import annotations

from pathlib import Path
import re

from ..core import ET, canonical, check, decode, digest, instant, validate
from ..replay_news import available
from ..shadow_exchange import private_dir, private_read
from .research_archive import _batch_pins, _pinned, archive_item, checked_archives
from .research_sources import reference


def _clock(row):
    return instant(row["available_at"])


def _pair(folder, index, pins, watch):
    name = index["versions"]["data"]
    check(re.fullmatch(r"[a-zA-Z0-9_-]+@[1-9][0-9]*", name), "HANDOFF_NAME")

    def original(subgroup, field, digest_field):
        relative = f"{subgroup}/{name}.json"
        check(
            index[field] == f"{folder.name}/{relative}" and pins[relative] == index[digest_field],
            "HANDOFF_PIN",
        )
        return _pinned(watch(folder / relative), index[digest_field])

    env = decode(original("communicate", "envelope_path", "envelope_sha256"))
    payload = original("records", "record_path", "source_sha256")
    validate("communicate.envelope", env)
    obj = decode(payload)
    validate(env["message_type"], obj)
    check(
        env["snapshot_hash"] == digest(payload)
        and env["payload_ref"] == f"records/{name}.json"
        and env["message_id"] == env["run_id"] + "/" + name
        and env["versions"]["data"] == name
        and env["available_at"] == index["envelope_available_at"]
        and all(
            env[k] == index[k]
            for k in (
                "producer",
                "consumer",
                "message_id",
                "message_type",
                "as_of",
                "ingested_at",
                "generated_at",
                "effective_from",
                "valid_until",
                "status",
                "reason_codes",
                "missing_fields",
                "versions",
            )
        )
        and env["status"] == "REVIEW_REQUIRED"
        and not env["missing_fields"]
        and all(env[k] is index[k] is None for k in ("review_ref", "approval_ref"))
        and all(env[k] is index[k] is False for k in ("is_shadow", "is_backfill"))
        and all(
            index[k] is False
            for k in ("actual_skill2_eligible", "approved_for_prediction", "event_eligible")
        ),
        "HANDOFF_SCOPE",
    )
    check(
        instant(env["as_of"])
        <= instant(env["ingested_at"])
        <= instant(env["generated_at"])
        <= instant(env["available_at"])
        <= instant(env["effective_from"])
        == available(index)
        and (env["valid_until"] is None or available(index) < instant(env["valid_until"])),
        "HANDOFF_CLOCK",
    )
    return env, obj


def _direction(envelope, trend, articles):
    stop = instant(trend["analysis_as_of"])
    refs = trend["article_refs"]
    parent = envelope["run_id"]
    check(
        (envelope["producer"], envelope["consumer"]) == ("skill2", "manual_selection")
        and envelope["parent_run_id"] is None
        and instant(envelope["as_of"]) == stop
        and envelope["versions"]["data"] == f'{trend["trend_id"]}@{trend["revision"]}'
        and trend["window_start"] <= trend["window_end"] <= stop.astimezone(ET).date().isoformat()
        and sorted(refs) == sorted(envelope["input_snapshot_refs"])
        and sorted(parent + "/" + r for r in refs) == sorted(envelope["depends_on"]),
        "DIRECTION_LINK",
    )
    sources = []
    for key in refs:
        item = articles[parent + "/" + key]
        check(
            item["consumer"] == "skill2"
            and instant(item["registered_at"]) <= stop
            and (item["valid_until"] is None or stop < instant(item["valid_until"]))
            and trend["window_start"]
            <= instant(item["published_at"]).astimezone(ET).date().isoformat()
            <= trend["window_end"],
            "DIRECTION_SOURCE",
        )
        sources.append(item["ref"])
    return dict(
        trend,
        category=trend["subsector"],
        ref=envelope["snapshot_hash"],
        message_id=envelope["message_id"],
        available_at=envelope["effective_from"],
        first_knowable_at=envelope["effective_from"],
        valid_until=envelope["valid_until"],
        source_refs=sources,
        selected=False,
        selected_at=None,
        selection_available_at=None,
        selection_ref=None,
        scope="research_only",
        archive_only=True,
        usable=False,
        probability_calibrated=False,
        approved_for_prediction=False,
    )


def _selection(folder, env, choice, pins, trends, watch):
    name = "方向确认.json"
    raw = _pinned(watch(folder / name), pins[name])
    decision = decode(raw)
    source = trends[decision["selected"]]
    recorded = instant(decision["recorded_at"])
    check(
        (env["producer"], env["consumer"]) == ("manual_selection", "coordinator")
        and env["parent_run_id"] == source["message_id"].split("/")[0]
        and env["versions"]["data"] == choice["change_id"] + "@" + choice["version"]
        and choice["kind"] == "direction"
        and choice["decision"] == "preview"
        and choice["requested_by"] == decision["selection_by"] == "Mu"
        and choice["previous_ref"] is choice["effective_session"] is choice["mu_approval_ref"] is None
        and choice["impact"] == ["skill3_research_only"]
        and choice["proposed_ref"] == name + "#sha256=" + digest(raw)
        and decision["scope"] == "research_only"
        and decision["future_selector"] == "professional_supervisor"
        and all(
            decision[k] is False for k in ("company_approved", "score_approved", "milestone_approved")
        )
        and source["rank"] == 1
        and source["ref"] == decision["snapshot_hash"]
        and all(decision[k] == source[k] for k in ("category_id", "subsector"))
        and env["depends_on"] == [decision["selected"]]
        and env["input_snapshot_refs"] == [decision["selected"].split("/")[1]]
        and not any(t["selected"] for t in trends.values()),
        "DIRECTION_SCOPE",
    )
    check(
        _clock(source) <= recorded <= instant(choice["submitted_at"]) == instant(env["as_of"])
        and (source["valid_until"] is None or recorded < instant(source["valid_until"])),
        "SELECTION_CLOCK",
    )
    source.update(
        selected=True,
        selected_at=decision["recorded_at"],
        selection_available_at=env["effective_from"],
        selection_ref=env["snapshot_hash"],
    )


def archive(root, watch, cutoff):
    proof = private_dir(root / "上游时间取证-01")
    origins = private_dir(root.parent / "上游研究")
    manifest = decode(private_read(watch(proof / "manifest.json")))
    check(manifest["root"] == str(origins), "ARCHIVE_SCOPE")
    verified = manifest["verified_at"]
    end = instant(verified)
    if end > cutoff:
        return None
    watch(origins)
    watch(proof / "articles.jsonl")

    def inventory(file, count):
        lines = _pinned(watch(proof / file), manifest["files"][file]).splitlines()
        check(len(set(lines)) == len(lines) == manifest["counts"][count], "ARCHIVE_SIZE")
        return list(map(decode, lines))

    registered = inventory("evidence.jsonl", "evidence")
    messages = inventory("nonarticle.jsonl", "nonarticle")
    messages = [r for r in messages if r["message_type"] in ("news.trend", "communicate.change")]
    batches = {r["batch"]: r["manifest_sha256"] for r in manifest["batches"]}
    originals = {}
    for row in registered + messages:
        batch = row["batch"]
        check(
            re.fullmatch(r"\d{4}-\d{2}-\d{2}-R[1-9][0-9]*", batch)
            and batches[batch] == row["batch_manifest_sha256"]
            and available(row) <= end,
            "ARCHIVE_BATCH",
        )
        if batch not in originals:
            base = private_dir(origins / batch)
            watch(base / "SHA256SUMS")
            originals[batch] = _batch_pins(origins, batch, batches[batch])
        for key, sub in (("record_path", "records"), ("envelope_path", "communicate")):
            file = row[key]
            check(
                file.startswith(f"{batch}/{sub}/")
                and re.fullmatch(r"[A-Za-z0-9_.-]+@[1-9][0-9]*\.json", file[len(batch) + len(sub) + 2 :]),
                "ARCHIVE_PATH",
            )
            watch(origins / file)

    # Reuse the original registration check, including all clocks, status,
    # publisher, exact article version, channel, route and archive index subset.
    records = checked_archives(root, at=verified)
    entries = {(r["article_id"], r["revision"]): r for r in registered}
    check(len(records) == len(entries) == len(registered), "ARCHIVE_UNIVERSE")
    articles = {}
    for original in records:
        item = archive_item(original)
        row = entries[original["article_id"], original["revision"]]
        key = row["message_id"]
        check(
            key not in articles
            and original["source_sha256"] == row["source_sha256"]
            and row["is_shadow"] is row["is_backfill"] is False,
            "ARCHIVE_SOURCE",
        )
        item.update(
            article_ref=f'{item["article_id"]}@{item["revision"]}',
            message_id=key,
            first_knowable_at=item["registered_at"],
            valid_until=row["valid_until"],
            evidence_level=original["evidence_level"],
            version=original["source_sha256"],
        )
        # The original reviewer permitted only Skill2's registered facts and
        # attributed views. No prose from the QA-only branch, no raw article.
        if item["consumer"] == "skill2":
            article = decode(_pinned(origins / row["record_path"], row["source_sha256"]))
            item.update(
                facts=article["facts"],
                attributed_opinions=article["attributed_opinions"],
                claim_type=article["claim_type"],
                reference=reference(article["source_url"], item["channel"]),
            )
        articles[key] = item
    rows = sorted(messages, key=lambda r: (r["message_type"] != "news.trend", _clock(r)))
    trends = {}
    for row in rows:
        base = origins / row["batch"]
        pins = originals[base.name]
        env, obj = _pair(base, row, pins, watch)
        if env["message_type"] == "news.trend":
            check(env["message_id"] not in trends, "DIRECTION_DUPLICATE")
            trends[env["message_id"]] = _direction(env, obj, articles)
        else:
            _selection(base, env, obj, pins, trends, watch)
    directions = sorted(trends.values(), key=lambda t: t["rank"])
    check([t["rank"] for t in directions] == list(range(1, len(directions) + 1)), "DIRECTION_ORDER")
    items = sorted(articles.values(), key=lambda r: (instant(r["registered_at"]), r["ref"]), reverse=True)
    return dict(
        items=items,
        directions=directions,
        verified_at=verified,
        gaps=[] if directions else ["NO_HISTORICAL_DIRECTION"],
    )


def original_updates(root, watch, at):
    """Rebuild the historical Agent 3 link from the signed-off display files.

    The old full journal audit takes a live lock and opens its database. Only
    the immutable message archive and its original local projection are inputs
    here. No attempt to reopen the journal or create a receipt.
    """
    release = pinned_release(root, watch, at)
    if not release:
        return None
    cfg, folder, manifest, delivery, receipt = release
    return _observations(root, watch, cfg, folder, manifest, delivery, receipt)


def pinned_release(root, watch, at):
    """Resolve the same local display release and its immutable collection receipt."""
    cfg = decode(private_read(watch(root / "网页版" / "配置.json")))
    folder = Path(cfg["release"])
    check(root in folder.parents and re.fullmatch("run-[a-f0-9]{32}", folder.name), "RELEASE_DIRECTORY")
    private_dir(folder)
    manifest = decode(_pinned(watch(folder / "manifest.json"), cfg["manifest"]))
    check(
        manifest["mode"] == "shadow"
        and type(manifest["schema"]) is int
        and manifest["schema"] == 1
        and manifest["run_id"] == folder.name
        and type(manifest["effective_sessions"]) is int
        and manifest["effective_sessions"] == 0,
        "RELEASE_PROJECTION",
    )
    if not instant(manifest["runtime_as_of"]) <= at < instant(manifest["valid_until"]):
        return None
    delivery = private_dir(root / "影子运行" / folder.name)
    receipt = decode(_pinned(watch(delivery / "receipt.json"), manifest["receipt_sha256"]))
    check(
        receipt["run_id"] == folder.name
        and instant(manifest["as_of"])
        <= instant(receipt["started"])
        <= instant(manifest["runtime_as_of"])
        <= instant(receipt["sealed"])
        <= at
        and receipt["projection"] == manifest["review"]["sha256"],
        "RELEASE_CLOCK",
    )
    return cfg, folder, manifest, delivery, receipt


def _observations(root, watch, cfg, folder, manifest, delivery, receipt):
    from ..projection_audit import verify_projection
    from ..shadow_exchange import inspect_packet

    raw = _pinned(watch(folder / "review.json"), receipt["projection"])
    _pinned(watch(delivery / "review.json"), receipt["projection"])
    review = decode(raw)
    run = review.pop("runtime")
    check(
        canonical(review) == canonical(decode(private_read(watch(root / "预检" / "review.json"))))
        and run["run_id"] == folder.name
        and run["as_of"] == manifest["runtime_as_of"]
        and review["as_of"] == manifest["as_of"]
        and review["valid_until"] == manifest["valid_until"]
        and review["batch"] == manifest["review"]["batch"],
        "RELEASE_WRONG_TRIAL",
    )
    basis = private_read(watch(root / "评分依据-v2.json"))
    lines = private_read(watch(root / "本期新闻" / "articles.jsonl")).splitlines()
    originals = {digest(line): line for line in lines}
    server = decode(_pinned(watch(delivery / "messages.json"), receipt["archive"]))
    check(server["run_id"] == folder.name and len(originals) == len(lines), "RELEASE_ORIGINALS")
    seen, articles, observers = set(), {}, {}
    for packet in server["messages"]:
        env, payload = packet["envelope"], packet["payload"]
        kind = inspect_packet(
            env, payload, role=env["consumer"], run_id=folder.name, now=receipt["sealed"]
        )
        key = env["message_id"]
        check(
            key not in seen and set(env["depends_on"]) <= seen and env["versions"] == receipt["versions"],
            "RELEASE_BINDING",
        )
        seen.add(key)
        if kind == "news.article":
            (pin,) = env["input_snapshot_refs"]
            check(
                canonical(payload) == canonical(decode(originals[pin]))
                and payload["admission"] == "pending"
                and payload["coverage"] == "partial"
                and env["reason_codes"] == ["NEWS_NOT_SCORED"],
                "RELEASE_NEWS",
            )
            articles[key] = (env, payload, pin)
        elif kind == "news.observation":
            observers[payload["instrument_id"]] = packet
        elif kind == "news.score":
            check(env["input_snapshot_refs"][1] == digest(basis), "RELEASE_SCORE")
    verify_projection(server, dict(review, runtime=run), receipt)
    rows = []
    for symbol, packet in observers.items():
        for link in packet["payload"]["news"]:
            env, payload, pin = articles[link["article_ref"]]
            checked = packet["envelope"]["effective_from"]
            check(
                instant(env["effective_from"]) <= instant(checked) <= instant(run["as_of"]),
                "RELEASE_OBSERVATION",
            )
            rows.append(
                dict(
                    symbol=symbol,
                    kind="news_observation",
                    status="pending",
                    coverage=payload["coverage"],
                    title=payload["translated_title"] or payload["title"],
                    publisher=payload["publisher"],
                    reference=reference(payload["source_url"]),
                    published_at=payload["published_at"],
                    observed_at=payload["first_seen_at"],
                    article_available_at=payload["available_at"],
                    transport_at=env["effective_from"],
                    observation_at=checked,
                    available_at=run["as_of"],
                    valid_until=review["valid_until"],
                    version=pin,
                    observation_ref=packet["envelope"]["snapshot_hash"],
                    receiver_ref=env["message_id"],
                    preview_only=True,
                    usable=False,
                )
            )
    return dict(
        rows=rows,
        version=decode(basis)["checksum"],
        sealed_at=receipt["sealed"],
        valid_until=review["valid_until"],
        release_ref=cfg["manifest"],
    )
