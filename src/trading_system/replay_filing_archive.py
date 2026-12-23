"""Optional local provenance check before approval of a filing overlay.

The independent reviewer supplies a private index of the exact immutable
public versions. The caller grants no network access or writes. PyArrow is
needed only to re-read the publisher's historical Parquet partitions.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from .core import canonical, check, decode, digest
from .shadow_exchange import private_read


def _read(root, ref, accessions):
    import pyarrow as pa
    from pyarrow.parquet import ParquetFile

    name = ref["file"]
    check(name and Path(name).name == name and name not in (".", "..")
          and isinstance(ref["sha256"], str), "ARCHIVE_PART")
    raw = private_read(root / name, ref["sha256"])
    reader = ParquetFile(pa.BufferReader(raw))
    for batch in reader.iter_batches(batch_size=256):
        keys = batch.column(batch.schema.get_field_index("accession_no")).to_pylist()
        for i, a in enumerate(keys):
            if a in accessions:
                row = batch.slice(i, 1).to_pylist()[0]
                yield {k: v.isoformat() if isinstance(v, datetime) else v for k,v in row.items()}


def verify(root, manifest, *, manifest_pin, packet, packet_pin):
    """Rebuild only the archive side. Wire and archive visibility need separate review."""
    check(digest(manifest) == manifest_pin and digest(packet) == packet_pin, "ARCHIVE_INPUT")
    groups = decode(manifest)["groups"]
    data = decode(packet)
    check(data["mode"] == "ARCHIVE_PROXY_ONLY" and groups and data["rows"], "ARCHIVE_SCOPE")
    registered = {}
    for row in data["rows"]:
        key = row["primary"]["accession_no"]
        check(key not in registered, "DUPLICATE_PARENT")
        registered[key] = row
    seen = set()
    for group in groups:
        selected = set(group["accessions"])
        check(selected and not seen & selected and selected <= registered.keys()
              and len(selected) == len(group["accessions"]), "ARCHIVE_ASSIGNMENT")
        batch = list(_read(root, group["batch"], selected))
        documents = list(_read(root, group["primary"], selected))
        attached = group["exhibits"]
        exhibits = list(_read(root, attached, selected)) if attached else []
        for rows in (documents, batch):
            check(len(rows) == len(selected) and {x["accession_no"] for x in rows} == selected,
                  "ARCHIVE_COUNT")
        for a in selected:
            row = registered[a]
            linked = [x for x in exhibits if x["accession_no"] == a]
            proof = [group["primary"]["sha256"], group["batch"]["sha256"]]
            if linked:
                proof.append(attached["sha256"])
            check(row["snapshot"] == group["snapshot"] and row["snapshot_at"] == group["at"]
                  and row["snapshot_proof"] == digest(canonical(proof)), "ARCHIVE_EDITION")
            check(canonical(next(x for x in batch if x["accession_no"] == a)) == canonical(row["batch"])
                  and canonical(next(x for x in documents if x["accession_no"] == a))
                  == canonical(row["primary"]) and canonical(linked) == canonical(row["linked"]),
                  "ARCHIVE_RECONSTRUCTION")
        seen.update(selected)
    check(seen == registered.keys(), "INCOMPLETE_ARCHIVE")
    return dict(verified=len(seen), release=False, day_credit=0)
