"""Source text, generated pages and controlled speech transport for synthetic cross-modal tests."""
import io
from tests.test_matter_media_workflow import ImmediateMediaProcessor

QUESTION = (
    "Compare supported agreements, conflicts, and unresolved questions across "
    "the documents and recording about Pump Cedar."
)
DOCUMENTS = {
    "Inspection note.txt": (
        "During a training exercise, Pump Cedar showed an 18 psi reading while "
        "a reference gauge showed 12 psi. The operator paused the exercise. "
        "The reason for the difference was not yet established."
    ),
    "Maintenance entry.txt": (
        "A technician replaced Pump Cedar's sensor after the exercise. The entry "
        "does not record a follow-up comparison against the reference gauge."
    ),
    "Calibration comparison.txt": (
        "The exercise display exceeded the reference gauge by 6 psi. "
        "The maintenance entry lacks a documented verification measurement."
    ),
    "Break-room inventory.txt": "The inventory lists four cups and two chairs.",
}
TRANSCRIPT = (
    "I saw the operator stop the exercise after comparing two readings.",
    "I did not watch the sensor replacement",
    "or any later measurement.",
)


class CedarGenerator:
    """Return a close, independently supported sentence per selected passage."""

    available = True

    def generate(self, **kwargs):
        claims = []
        for source in kwargs["evidence"][:8]:
            text = source.excerpt.split(". ", 1)[0]
            if source.evidence_kind == "transcript":
                text = "The machine transcript appears to say that " + text
            claims.append({"text": text, "evidence_ids": [source.evidence_id]})
        return {"answerable": bool(claims), "claims": claims,
                "limitation": None, "missing_information": ""}


class CedarMediaProcessor(ImmediateMediaProcessor):
    """Controlled transcription transport; the generated WAV does not test ASR."""

    def __init__(self, segments=None):
        super().__init__()
        self.segments = segments or [dict(text=text, model_text=text, start=i * 4.0,
            end=(i + 1) * 4.0, overlap=False) for i, text in enumerate(TRANSCRIPT)]

    def transcript(self, owner, external_job_id):
        value = super().transcript(owner, external_job_id)
        for segment, spoken in zip(value["segments"], self.segments, strict=True):
            segment.update(**spoken, speaker={"cluster_id": "SPEAKER_00",
                           "display_name": "SPEAKER_00", "identity_state": "cluster"})
        return value


def pdf_bytes(pages):
    """Create a fresh searchable synthetic PDF with no inherited metadata."""
    import textwrap
    from pypdf import PdfWriter
    from pypdf.generic import (DecodedStreamObject, DictionaryObject, NameObject)
    writer = PdfWriter()
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica"),
        NameObject("/Encoding"): NameObject("/WinAnsiEncoding")})
    for text in pages:
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"):
            DictionaryObject({NameObject("/F1"): writer._add_object(font)})})
        content = DecodedStreamObject()
        lines = [line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
                 for line in textwrap.wrap(text, 82)]
        content.set_data(("BT /F1 11 Tf 40 740 Td 15 TL " +
            " ".join(f"({line}) Tj T*" for line in lines) + " ET").encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(content)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()
