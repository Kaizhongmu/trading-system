"""Private offline split-adjusted evaluation. No calendar or execution inference."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import io
from pathlib import Path
import re
import stat
import struct
import zipfile
import zlib

from .core import ET, check, decode, digest, instant
from .history_sample import _read_private

_FIELDS = ("open", "high", "low", "close", "volume")
_FRAMES = ("1day", "1hour", "30min", "5min", "1min")
_STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:00")
_NUMBER = re.compile(r"[0-9]{1,16}(?:\.[0-9]{1,16})?")
_MB = 1024 * 1024


def _receipt(raw, ticker):
    check(len(raw) <= 4096, "RECEIPT_SIZE")
    meta = decode(raw)
    kind = meta["kind"]
    check(kind in ("stock", "etf"), "KIND")
    fixed = dict(ticker=ticker, permission="private_evaluation", adjustment="split_adjusted",
                 source=f"https://x01.frd-data.com/frd_sample_{kind}_{ticker}.zip",
                 source_page="https://firstratedata.com/free-intraday-data",
                 terms="https://firstratedata.com/about/license")
    check(meta.keys() == fixed.keys() | {"kind", "sha256", "started_at", "received_at", "stored_at"}
          and all(meta[key] == value for key, value in fixed.items()), "RECEIPT")
    check(instant(meta["started_at"]) <= instant(meta["received_at"])
          <= instant(meta["stored_at"]) <= datetime.now(timezone.utc), "CLOCK")
    return meta


def _contents(raw, ticker):
    # The supported format is a single flat ZIP32 with no extras or data descriptors.
    names = {f"{ticker}_{frame}_sample.csv" for frame in _FRAMES} | {"_readme_documentation.txt"}
    check(22 <= len(raw) <= 2 * _MB, "ZIP_SIZE")
    directory_size = sum(46 + len(name) for name in names)
    start = len(raw) - 22 - directory_size
    check(start > 0 and struct.unpack("<4s4H2IH", raw[-22:]) ==
          (b"PK\x05\x06", 0, 0, 6, 6, directory_size, start, 0), "ZIP_DIRECTORY")
    files = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        items = archive.infolist()
        check(len(items) == 6 and {i.orig_filename for i in items} == names, "MEMBERS")
        check(sum(i.file_size for i in items) <= 4 * _MB, "EXPANSION")
        offset = 0
        for item in sorted(items, key=lambda i: i.header_offset):
            name = item.filename
            check(name == item.orig_filename and not (item.extra or item.flag_bits or item.comment)
                  and item.compress_type == zipfile.ZIP_DEFLATED
                  and stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG), "MEMBER_TYPE")
            check(0 < item.file_size <= min(2 * _MB, item.compress_size * 40), "MEMBER_SIZE")
            header = struct.unpack_from("<4s5H3I2H", raw, offset)
            data = offset + 30 + len(name)
            check(item.header_offset == offset and header[0] == b"PK\x03\x04"
                  and header[2:4] == (0, item.compress_type)
                  and header[6:] == (item.CRC, item.compress_size, item.file_size, len(name), 0)
                  and raw[offset + 30:data] == name.encode("ascii"), "ZIP_LOCAL")
            offset = data + item.compress_size
            check(offset <= start, "ZIP_BOUNDS")
            stream = zlib.decompressobj(-15)
            payload = stream.decompress(raw[data:offset], item.file_size + 1)
            check(stream.eof and not stream.unused_data and len(payload) == item.file_size
                  and zlib.crc32(payload) == item.CRC, "ZIP_BYTES")
            files[name] = payload
        check(offset == start, "ZIP_END")
    return files


def _series(raw, interval, received):
    # Strict unquoted ASCII profile. Preserve the supplier's date even before dawn.
    lines = raw.decode("ascii").replace("\r\n", "\n").removesuffix("\n").split("\n")
    check(lines[0] == "timestamp,open,high,low,close,volume" and len(lines) > 1, "HEADER")
    bars = {}
    outside = 0
    previous = None
    for line in lines[1:]:
        stamp, *fields = line.split(",")
        check(_STAMP.fullmatch(stamp) and len(fields) == 5, "ROW")
        point = datetime.fromisoformat(stamp).replace(tzinfo=ET)
        check(point.utcoffset() == point.replace(fold=1).utcoffset()
              and point.minute % interval == 0 and (previous is None or point > previous)
              and point.astimezone(timezone.utc) + timedelta(minutes=interval) <= received, "BAR_CLOCK")
        check(all(_NUMBER.fullmatch(field) for field in fields), "NUMBER")
        values = tuple(map(Decimal, fields))
        opening, high, low, close, volume = values
        check(0 < low <= opening <= high and low <= close <= high and volume > 0, "OHLCV")
        bars[point] = dict(zip(_FIELDS, values))
        outside += not (570 <= point.hour * 60 + point.minute < 960)
        previous = point
    return bars, dict(rows=len(bars), first_at=next(iter(bars)).isoformat(),
                      last_at=previous.isoformat(), outside_wall=outside)


def read_sample(root: Path, ticker: str, pin: str) -> dict:
    """Read all rows keyed by ET bar start. Pin covers the exact receipt bytes."""
    try:
        check(isinstance(ticker, str) and re.fullmatch("[A-Z]{1,5}", ticker), "TICKER")
        meta = _receipt(_read_private(root / f"{ticker}.json", pin), ticker)
        files = _contents(_read_private(root / f"{ticker}.zip", meta["sha256"]), ticker)
        members = {name: dict(bytes=len(data), sha256=digest(data)) for name, data in files.items()}
        result = dict(meta=meta, members=members, coverage={})
        for interval in (1, 5):
            frame = f"{interval}min"
            result[frame], result["coverage"][frame] = _series(
                files[f"{ticker}_{frame}_sample.csv"], interval, instant(meta["received_at"]))
        return result
    except (OSError, TypeError, KeyError, RuntimeError, AttributeError, ValueError, OverflowError,
            EOFError, struct.error, zipfile.BadZipFile, zlib.error):
        raise ValueError("INVALID_SPLIT_SAMPLE") from None
