"""Private sweep receipt verification. An external copy is still required for disaster recovery."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re

from .core import canonical, check, decode, digest, instant
from .projection_audit import verify_projection
from .shadow_exchange import inspect_packet, private_dir, private_read, timestamp
from .shadow_journal import Journal


def _receipt(folder, expected=None):
    check(re.fullmatch(r"run-[a-f0-9]{32}", folder.name), "RUN_FOLDER")
    note = decode(private_read(folder / "receipt.json", expected))
    check(note["run_id"] == folder.name and
          instant(note["started"]) <= instant(note["sealed"]) <= instant(timestamp())
          and note["journal"]["effective_sessions"] == 0, "BAD_RECEIPT")
    return note


def anchored(output):
    """Do not initialize a fresh ledger if any run has already left a receipt."""
    private_dir(output)
    anchors = {}
    folders = sorted(output.glob("run-*"))
    folder = output / "journal"
    if folders:
        check((folder / "initialized").is_file() and (folder / "journal.sqlite3").is_file(),
              "LEDGER_MISSING")
    for run in folders:
        item = _receipt(run)
        head = item["journal"]["head"]
        check(head not in anchors, "SHARED_HEAD")
        anchors[head] = item["run_id"]
    journal = Journal(folder)
    journal.verify(anchors=anchors)
    return journal


@contextmanager
def exclusive(output):
    private_dir(output)
    fd = os.open(output, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        check(os.path.samestat(os.fstat(fd), output.lstat()), "RUN_DIRECTORY_CHANGED")
        yield anchored(output)
    finally:
        os.close(fd)


def audit(folder: Path, pin: str):
    """Offline sealed-run check. Does not feed a replay into a live route."""
    check(type(pin) is str and re.fullmatch("[0-9a-f]{64}", pin), "RECEIPT_PIN")
    receipt = _receipt(folder, pin)
    server = decode(private_read(folder / "messages.json", receipt["archive"]))
    projection = decode(private_read(folder / "review.json", receipt["projection"]))
    run = projection["runtime"]
    check(server["run_id"] == run["run_id"] == receipt["run_id"] and run["mode"] == "shadow"
          and not run["effective_sessions"] and instant(receipt["started"]) <= instant(run["as_of"])
          <= instant(receipt["sealed"]) < instant(projection["valid_until"]), "RUN_SCOPE")
    messages, counts, refs = set(), {}, set()
    for packet in server["messages"]:
        e, p = packet["envelope"], packet["payload"]
        k = inspect_packet(e, p, role=e["consumer"], run_id=folder.name, now=receipt["sealed"])
        mid = e["message_id"]
        check(mid not in messages and set(e["depends_on"]) <= messages
              and e["versions"] == receipt["versions"] and
              instant(receipt["started"]) <= instant(e["as_of"]), "PACKET_CHAIN")
        if k == "communicate.view":
            check(p["published_at"] == run["as_of"] and set(p["bindings"]) <= messages
                  and p["quality_ref"] in messages, "VIEW_CHAIN")
            refs.update(p["notice_refs"])
        messages.add(mid)
        counts[k] = 1 + counts.get(k, 0)
    check(counts.get("communicate.view") == 1 and refs == server["notices"].keys()
          and all(ref == "review-" + digest(canonical(n)) for ref, n in server["notices"].items()),
          "REVIEW_BINDING")
    check(counts.get("predictions.forecast", 0) == receipt["withheld_now"], "STOP_COUNT")
    try:
        verify_projection(server, projection, receipt)
    except (KeyError, IndexError, TypeError, AttributeError, OverflowError) as exc:
        raise ValueError("PROJECTION_SHAPE") from exc
    with exclusive(folder.parent) as journal:
        # anchored() has verified the chain. Compare its actual persisted bytes too.
        expected = [canonical(packet) for packet in server["messages"]
                    if packet["envelope"]["message_type"] in (
                        "communicate.fault", "communicate.quality", "predictions.forecast", "communicate.view")]
        with journal._open() as db:
            actual = [body for body, in db.execute("SELECT body FROM receipts ORDER BY seq")
                      if decode(body)["envelope"]["run_id"] == folder.name]
        check(actual == expected, "JOURNAL_ARCHIVE")
    return dict(counts=counts, messages=len(messages), notices=len(refs), effective_sessions=0,
                backup_verified=False)
