"""The synthetic Juniper Gate case. Two deliveries and a later replacement."""
from __future__ import annotations

import csv
import io
import sqlite3
from xml.sax.saxutils import quoteattr

from tests import omega_crucible_media as media

HEADER = ["Date", "Description", "Debit", "Credit", "Balance", "Currency"]
PAGES = [
    [["Juniper account", "Page 1 of 2"], HEADER,
     ["", "Opening balance", "", "", "100.00", "USD"],
     ["2031-04-01", "Gate receipt", "", "1,250.00 CR", "1,350.00", "USD"],
     ["", "reference T31"], ["2031-04-02", "Dock", "50.01 DR", "", "1299.99", "USD"],
     ["", "Closing balance", "", "", "1299.99", "USD"]],
    [["Juniper account", "Page 2 of 2"], HEADER,
     ["", "Opening balance", "", "", "1299.99", "USD"],
     ["2031-04-03", "Transfer", "(1,250.00)", "", "49.99", "USD"],
     ["2031-04-04", "Fee refund", "", "0.01", "50.00", "USD"],
     ["", "Closing balance", "", "", "50.00", "USD"]],
]


def csv_bytes(rows):
    stream = io.StringIO()
    csv.writer(stream, lineterminator="\n").writerows(rows)
    return stream.getvalue().encode()


def bank(kind="csv", pages=PAGES):
    if kind == "xlsx":
        return media.workbook(pages)
    if kind == "pdf":
        return media.document([[" | ".join(row) for row in page] for page in pages])
    return b"".join(csv_bytes(page) for page in pages)


FIELDS = ("id", "kind", "timestamp", "sender", "participants", "body", "deleted",
          "edited", "unsent", "attachment", "latitude", "longitude")
ROWS = [
    ("j1", "sms", "2031-04-07T11:00:00Z", "Finch", "Reed", "Gate log", "1", "0", "0", "", "", ""),
    ("j2", "mms", "2031-04-07T11:02:00+00:00", "Reed", "Finch|Elm", "Photo", "0", "1", "0", "cart.jpg", "", ""),
    ("j3", "chat", "2031-04-07T11:03:00", "Elm", "Reed|Finch", "Recall", "0", "0", "1", "", "", ""),
    ("j4", "call", "2031-04-07T11:04:00Z", "Reed", "Elm", "", "0", "0", "0", "", "", ""),
    ("j5", "location", "2031-04-07T11:05:00Z", "unit-a", "", "", "0", "0", "0", "", "14.10", "-21.32"),
]


def mobile(kind, rows=ROWS):
    if kind == "sqlite":
        db = sqlite3.connect(":memory:")
        try:
            db.execute("CREATE TABLE events (id,kind,timestamp,sender,participants,body,deleted,edited,unsent,attachment,latitude,longitude)")
            db.executemany("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            db.commit()
            return db.serialize()
        finally:
            db.close()
    if kind == "html":
        head = "".join(f"<th>{name}</th>" for name in FIELDS)
        body = "".join("<tr>" + "".join(f"<td>{v}</td>" for v in row) + "</tr>" for row in rows)
        return f"<html><body><table><tr>{head}</tr>{body}</table></body></html>".encode()
    items = [" ".join(f"{k}={quoteattr(v)}" for k, v in zip(FIELDS, row, strict=True)) for row in rows]
    return ("<extraction>" + "".join(f"<event {item}/>" for item in items) + "</extraction>").encode()


CDR = ["Event ID", "Line", "Local time", "Switch zone", "Tower lat", "Tower lon",
       "Azimuth", "Beamwidth", "Max range m"]


def towers(*, lon="6", azimuth="90", beam="60", radius="3000", zone="UTC", second="11:01:00"):
    return [["Synthetic carrier records"], CDR,
            ["S1", "Line A", "2031-04-07T11:00:00", zone, "0", "0", azimuth, beam, radius],
            ["S2", "Line A", f"2031-04-07T{second}", zone, "0", lon, "270", "60", "3000"]]


def source(key, *units, version="v1", state="ready", **fields):
    return dict(document_id=key, source_version_id=version, units=units, state=state,
                original_sha256=media.digest("\n".join(units).encode()), fields=fields)


def population():
    return {
        "a": source("a", "A café at Québec, Straße. Red iron cart.", "Invoice PL-17 for 1.23",
                    kind="email", role="discovery_production", bates="JG0009", collection="first",
                    date="2031-04-01", **{"from": "finch@example.test", "to": "reed@example.test"}),
        "b": source("b", "CAFE\u0301 blue cart. Iron red. red!", "Reed’s cart left.",
                    kind="transcript", role="discovery_production", bates="JG0010",
                    collection="first", date="2031-04-02", speaker="Elm"),
        "c": source("c", "Cart by the gate", "A lone X", kind="pdf", role="defense_background",
                    bates="JG0011", collection="second", date="2031-04-03"),
        "d": source("d", "red", "cart", kind="pdf", role="discovery_production", bates="DD0010"),
        "e": source("e", "가 हिंदी İ β猫, x-ray 42 7", kind="text", collection="second"),
        "f": source("f", state="pending"),
        "g": source("g", state="unextracted"),
        "h": source("h", state="unsearchable"),
        "i": source("i", "red", state="excluded"),
    }


def productions():
    previous = media.document([["A red cart crossed the gate."]])
    replacement = media.document([["A blue cart crossed the gate."]], previous=previous)
    return (
        {"charge.txt": b"Count 1 | Presence | A red cart crossed the gate.\nCount 2 | Payment | A payment was made.\n"},
        {"JG0009.pdf": previous, "statement.pdf": bank("pdf"), "notes.docx": media.word(),
         "chat.xml": mobile("xml"), "field.mbox": media.mailbox()},
        {"tower.xlsx": media.workbook([towers()]), "slides.pptx": media.slides(),
         "camera.mkv": media.tracks(), "scan.tiff": media.stack(2)},
        {"JG0009.pdf": replacement, "JG0010.txt": b"Check the side gate.",
         "ledger.xlsx": bank("xlsx"), "clock.csv": b"stream,local_ms,master_ms,uncertainty_ms\ncam,0,40,1\ncam,1000000,1000140,1\n"},
    )
