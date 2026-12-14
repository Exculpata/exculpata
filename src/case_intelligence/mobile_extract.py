"""Read bounded exported event tables without opening attachment paths or running markup."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from hashlib import sha256
from html.parser import HTMLParser
import json
import re
import sqlite3

from .archive_parts import bounded_xml
from .carrier_records import quantity
from .evidence_clock_values import epoch_seconds
from .extended_extract import ExtractedSection, MAX_EXTRACTED_CHARS

_MAX_ROWS = 25_000
_MAX_INPUT = 16 * 1024**2
_COLUMNS = ("id", "kind", "timestamp", "sender", "participants", "body", "deleted",
            "edited", "unsent", "attachment", "latitude", "longitude")
_KINDS = {"sms": "sms", "mms": "mms", "chat": "chat", "instantmessage": "chat",
          "call": "call", "calllog": "call", "location": "location", "devicelocation": "location"}
_FLAGS = {"1": True, "0": False, "true": True, "false": False, "yes": True, "no": False}
_ALIASES = {"type": "kind", "eventid": "id", "event_id": "id", "time": "timestamp",
            "from": "sender", "text": "body", "timezone": "zone", "threadid": "thread",
            "isdeleted": "deleted", "isedited": "edited", "isunsent": "unsent",
            "lat": "latitude", "lon": "longitude"}


def _name(key):
    key = key.rsplit("}", 1)[-1].strip().casefold()
    return _ALIASES.get(key, key)


def _fields(entries):
    row = {}
    for key, value in entries:
        key = _name(key)
        if key in row or not key or not isinstance(value, str) or len(value) > 100_000:
            raise ValueError("Ambiguous mobile export column")
        row[key] = value
    return row


def _xml(raw):
    root = bounded_xml(raw, nodes=300_000)
    if _name(root.tag) not in ("extraction", "events", "report", "project"):
        raise ValueError("Unrecognized mobile report")
    for index, node in enumerate(root.iter(), 1):
        if _name(node.tag) not in ("event", "model"):
            continue
        fields = list(node.attrib.items())
        for child in node:
            key = child.get("name") if _name(child.tag) == "field" else child.tag
            if not key or (len(child) and (len(child) > 1 or _name(child[0].tag) != "value" or len(child[0]))):
                raise ValueError("Unsupported nested extraction field")
            fields.append((key, (child[0].text if len(child) else child.text) or ""))
        yield _fields(fields), f"XML element {index}"


class _ExportTable(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.table = False
        self.current = self.cell = self.heading = None
        self.rows = []
        self.number = 0

    def handle_starttag(self, tag, attrs):
        if (tag in {"script", "style", "object", "iframe", "template", "svg", "img", "link", "form"}
                or any(k in {"hidden", "style", "aria-hidden", "colspan", "rowspan", "src", "href"}
                       or k.startswith("on") for k, _ in attrs)):
            raise ValueError("Unsupported active or hidden HTML")
        if tag == "table":
            if self.table or self.current is not None:
                raise ValueError("Nested export table")
            self.table, self.heading = True, None
            self.number += 1
        if tag == "tr":
            if not self.table or self.current is not None:
                raise ValueError("Unexpected row")
            self.current = []
        if tag in {"th", "td"}:
            if self.current is None or self.cell is not None:
                raise ValueError("Unexpected column")
            self.cell = []
        if tag == "br" and self.cell is not None:
            self.cell.append("\n")

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in {"th", "td"}:
            if self.cell is None or self.current is None or len(self.current) >= 64:
                raise ValueError("Malformed export column")
            self.current.append("".join(self.cell))
            self.cell = None
        if tag == "tr":
            if self.current is None or self.cell is not None:
                raise ValueError("Malformed export row")
            if self.heading is None:
                self.heading = self.current
                self.index = 1
            else:
                self.index += 1
                row = _fields(zip(self.heading, self.current, strict=True))
                self.rows.append((row, f"HTML table {self.number} row {self.index}"))
                if len(self.rows) > _MAX_ROWS:
                    raise ValueError("Oversized export table")
            self.current = None
        if tag == "table":
            if not self.table or self.current is not None:
                raise ValueError("Malformed export table")
            self.table = False


def _html(raw):
    parser = _ExportTable()
    parser.feed(raw.decode("utf-8-sig"))
    parser.close()
    if parser.table or parser.current is not None:
        raise ValueError("Incomplete HTML export")
    return parser.rows


def _sqlite(raw):
    """Deserialize only a self-contained database. No input is interpreted as a path or query."""
    if (len(raw) < 100 or raw[:16] != b"SQLite format 3\x00" or raw[18:20] != b"\1\1"
            or (int.from_bytes(raw[16:18], "big") if raw[16:18] != b"\0\1" else 65536)
            * int.from_bytes(raw[28:32], "big") != len(raw)):
        raise ValueError("Incomplete SQLite snapshot or unresolved journal")
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(raw)
        db.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
        db.setconfig(sqlite3.SQLITE_DBCONFIG_TRUSTED_SCHEMA, False)
        db.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False)
        db.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_VIEW, False)
        for limit, cap in ((sqlite3.SQLITE_LIMIT_LENGTH, 512_000), (sqlite3.SQLITE_LIMIT_SQL_LENGTH, 65536),
                           (sqlite3.SQLITE_LIMIT_COLUMN, 64), (sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 32),
                           (sqlite3.SQLITE_LIMIT_ATTACHED, 0)):
            db.setlimit(limit, cap)
        steps = 0

        def interrupted():
            nonlocal steps
            steps += 1
            return steps > 10_000

        db.set_progress_handler(interrupted, 1000)
        db.execute("PRAGMA query_only=ON").close()
        db.execute("PRAGMA temp_store=MEMORY").close()
        with closing(db.execute("SELECT type,name,sql FROM sqlite_schema LIMIT 257")) as schema:
            definitions = list(schema)
        if len(definitions) > 256 or any(kind not in {"table", "index"}
                                         or re.search(r"(?i)\bVIRTUAL\b", sql or "")
                                         for kind, _, sql in definitions):
            raise ValueError("Unsupported database objects")
        with closing(db.execute("PRAGMA table_xinfo('events')")) as cols:
            columns = tuple(str(item[1]).casefold() for item in cols if not item[6])
        if not set(_COLUMNS) <= set(columns) or set(columns) & {"rowid", "oid", "_rowid_"}:
            raise ValueError("No unambiguous export table")
        with closing(db.execute("PRAGMA quick_check(1)")) as check:
            if check.fetchone() != ("ok",):
                raise ValueError("Inconsistent SQLite snapshot")
        db.set_authorizer(lambda action, name, *_: sqlite3.SQLITE_OK if (
            action == sqlite3.SQLITE_SELECT or action == sqlite3.SQLITE_READ and name == "events"
        ) else sqlite3.SQLITE_DENY)
        with closing(db.execute("SELECT rowid,* FROM events NOT INDEXED ORDER BY rowid LIMIT 25001")) as cursor:
            for record in cursor:
                values = ("" if item is None else str(item) if type(item) in (int, float) else item
                          for item in record[1:])
                yield _fields(zip(columns, values, strict=True)), f"SQLite events rowid {record[0]}"


def _clock(value, zone):
    match = re.fullmatch(r"(.{19})(?:\.([0-9]{1,3}))?(Z|[+-][0-9]{2}:?[0-9]{2})?", value)
    if not match:
        raise ValueError("unresolved timestamp or precision")
    instant = epoch_seconds(match[1] + (match[3] or ""), zone)
    ms = int((match[2] or "0").ljust(3, "0"))
    return instant if not ms else None, instant * 1000 + ms


def mobile_records(suffix, raw, digest):
    if len(raw) > _MAX_INPUT:
        raise ValueError("Oversized mobile export")
    events, gaps = [], []

    def gap(reason, where):
        gaps.append(dict(**where, reason=reason))

    try:
        rows = {".xml": _xml, ".sqlite": _sqlite, ".html": _html}[suffix](raw)
        for index, (item, locator) in enumerate(rows, 1):
            if index > _MAX_ROWS:
                raise ValueError("Mobile event limit exceeded")
            key = item.get("id", "")
            source = dict(sha256=digest, row=index, id=key, locator=locator)
            kind = _KINDS.get(item.get("kind", "").casefold())
            if not kind or not key or len(key) > 200:
                gap("unsupported or unidentified extraction record", source)
                continue
            event = {field: item.get(field, "") for field in ("sender", "timestamp", "thread", "body",
                                                             "latitude", "longitude", "attachment", "zone")}
            event.update(source, kind=kind, participants=list(filter(None, item.get("participants", "").split("|"))),
                         attachment_verified=False, epoch=None, epoch_ms=None)
            event["reported_flags"] = {k: item.get(k) for k in ("deleted", "edited", "unsent")}
            for flag in ("deleted", "edited", "unsent"):
                event[flag] = _FLAGS.get(item.get(flag, "").casefold())
                if event[flag] is None:
                    gap(f"{flag} status unknown", source)
            if event["attachment"]:
                gap("attachment reference only, original not verified", source)
            try:
                event["epoch"], event["epoch_ms"] = _clock(event["timestamp"], event["zone"])
            except (ValueError, OverflowError) as exc:
                gap(str(exc), source)
            if kind == "location":
                try:
                    quantity(event["latitude"], 90, signed=True)
                    quantity(event["longitude"], 180, signed=True)
                    radius = quantity(item.get("accuracy_m"), 20_000_000)
                    if not radius:
                        raise ValueError("unknown accuracy")
                    event["accuracy_m"] = item["accuracy_m"]
                except ValueError:
                    gap("device coordinates or uncertainty unresolved", source)
            events.append(event)
    except (sqlite3.Error, AssertionError, RecursionError) as exc:
        raise ValueError("Malformed extraction") from exc
    if not events and not gaps:
        raise ValueError("No extraction records")
    counts = Counter(event["id"] for event in events)
    for event in events:
        if counts[event["id"]] > 1:
            event.update(epoch=None, epoch_ms=None)
            gap("duplicate event identifier", {k: event[k] for k in ("id", "sha256", "row", "locator")})
    return dict(sha256=digest, events=events, gaps=gaps, scope="Exported observations only. Identity unverified.")


def mobile_sections(path, suffix):
    """Use one deterministic, inert rendering for the review unit and original replay."""
    with path.open("rb") as stream:
        raw = stream.read(_MAX_INPUT + 1)
    report = mobile_records(suffix, raw, sha256(raw).hexdigest())
    sections, used = [], 0
    for number, event in enumerate(report["events"], 1):
        data = {k: event[k] for k in ("id", "kind", "timestamp", "zone", "sender", "thread", "participants",
                                      "body", "attachment", "latitude", "longitude")}
        text = json.dumps({**data, **event["reported_flags"]}, ensure_ascii=False, separators=(", ", ": "))
        used += len(text)
        if used > MAX_EXTRACTED_CHARS:
            raise ValueError("Mobile text exceeds the review limit")
        sections.append(ExtractedSection(number, event["locator"], text))
    if not sections:
        raise ValueError("No readable exported events")
    return sections, len(report["gaps"])
