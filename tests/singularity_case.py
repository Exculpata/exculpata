"""Reproducible State v. Crestline & Harbor Logistics discovery, generated in memory."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO

from PIL import Image, ImageDraw

from tests.test_visual_evidence_studio import _text_pdf_bytes


def productions(*, multimedia=True):
    charging = (
        b"State v. Crestline & Harbor Logistics\n"
        b"Count 1 | Presence | A red van arrived.\n"
        b"Count 1 | Identity | Rowan drove the van.\n"
        b"Count 2 | Transfer | Harbor received 250 dollars.\n"
        b"Count 2 | Direction | Rowan authorized the transfer.\n"
        b"Affidavit relies solely on River. See missing Exhibit C.\n"
    )
    scan = Image.new("L", (1000, 110), "white")
    ImageDraw.Draw(scan).text((18, 22), "Wire Q17  Harbor to Crestline  USD 250.00", fill=0, font_size=36)
    output = BytesIO()
    scan.save(output, format="TIFF")
    first = {
        "CH0001.pdf": _text_pdf_bytes("River said a red van arrived. See attached map."),
        "CH0006.pdf": _text_pdf_bytes("Wire Q17  Harbor to Crestline  USD 250.00"),
        "manifest.csv": b"path,begin_bates,end_bates\nCH0001.pdf,CH0001,CH0001\nCH0006.pdf,CH0006,CH0006\n",
        "positions.csv": (
            b"date,owner,issuer,share_class,position,outstanding,split,unknown_pool\n"
            b"2025-10-01,Rowan,Crestline,A,40,100,,0\n2025-10-01,Crestline,Harbor,A,50,100,,0\n"
            b"2025-10-02,Rowan,Crestline,A,80,200,2,0\n"
            b"2025-10-03,Rowan,Crestline,A,REDACTED,200,,200\n"
            b"2025-10-04,Rowan,Crestline,A,80,400,,50\n"
        ),
        "wires.csv": (
            b"date,from_account,to_account,amount,currency,transaction_id\n"
            b"2025-10-01,Harbor,Crestline,250.00,USD,Q17\n"
            b"2025-10-02,Crestline,North,250.00,USD,Q18\n"
            b"2025-10-03,North,Harbor,250.00,USD,Q19\n"
        ),
    }
    second = {
        "receipt.tif": output.getvalue(),
        "confirmation.csv": first["wires.csv"].splitlines(keepends=True)[0] + first["wires.csv"].splitlines(keepends=True)[1],
        "movement.csv": (
            b"event_id,channel,subject,timestamp,zone,skew_s,lat,lon,radius_m,max_kph,sequence,handle\n"
            b"A,gps,Rowan,2025-11-02T05:56:00Z,,1,41,-73,10,100,1,r\n"
            b"B,atm,Rowan,2025-11-02T05:57:00Z,,1,41,-74,10,100,2,r\n"
            b"C,cdr,Lee,2025-11-02T01:15:00,America/New_York,5,41,-73,2500,120,1,l\n"
            b"D,sms,Lee,2025-11-02T06:15:00Z,,0,41,-73,0,120,3,l\n"
            b"E,chat,Lee,2025-11-02T01:16:00,,0,41,-74,50,100,4,l\n"
        ),
    }
    if multimedia:
        from tests.singularity_media import media_production
        second.update(media_production())
    third = {
        "CH0001.pdf": _text_pdf_bytes("River said a blue van arrived. See attached map."),
        "CH0002.txt": b"River now reports a blue van after viewing footage.",
        "CH0003.txt": b"Harbor dock was dark. Visibility limited.",
        "friday.csv": b"path,begin_bates,end_bates\nCH0001.pdf,CH0001,CH0001\nCH0002.txt,CH0002,CH0002\nCH0003.txt,CH0003,CH0003\n",
    }
    return {"charge.txt": charging}, first, second, third


def occurrences(production, items):
    return [dict(production=production, label=name.split(".")[0], document_id=f"{production}/{name}",
                 sha256=sha256(raw).hexdigest(), name=name)
            for name, raw in items.items() if name.startswith("CH")]
