"""Source selection and presentation boundaries for synthetic review material."""
import csv
import io
from types import SimpleNamespace

import pytest

from case_intelligence.production_delta import fact_pack
from case_intelligence.trial_dossier import _delta
from tests.test_trial_review import get_review, linked as linked


def _production(tmp_path, rows, *, changed=False):
    original = "CH0001.pdf"
    manifest = tmp_path / "load.csv"
    manifest.write_bytes(b"path,begin_bates,end_bates\n" + rows)
    store = SimpleNamespace(source_path=lambda key, verify_digest: manifest)
    checked = set()

    def verify(mid, key):
        if changed and key == "b" and key in checked:
            raise OSError("Original unavailable")
        checked.add(key)

    backend = SimpleNamespace(verify_original=verify)
    docs = {key: SimpleNamespace(relative_path=name, display_name=name, digest=key * 64,
                                 version_id=key, size=manifest.stat().st_size)
            for key, name in (("a", original), ("b", manifest.name))}
    return _delta(backend, "synthetic", store, docs, {key: ("2026", "delivery") for key in docs})


@pytest.mark.parametrize("rows", [
    b"CH0001.pdf,X001,X010\n",
    b"CH0001.pdf,X001,X010\nCH0001.pdf,X001,X001\n",
    b"CH0001.pdf,unknown,\n",
    "CH0001.pdf,X\u202e001,\n".encode(),
])
def test_unresolved_load_file_cannot_be_replaced_by_filename(tmp_path, rows):
    result = _production(tmp_path, rows)
    assert not result["occurrences"]
    assert result["gaps"]


def test_malformed_csv_is_a_gap_instead_of_aborting_dossier(tmp_path):
    result = _production(tmp_path, b'"CH0001.pdf,X001,X010\n')
    assert any("Could not verify" in gap for gap in result["gaps"])


def test_changed_manifest_contributes_no_labels(tmp_path):
    result = _production(tmp_path, b"CH0001.pdf,X001,X001\n", changed=True)
    assert result["gaps"] and not result["occurrences"]


def test_single_unambiguous_label_takes_precedence(tmp_path):
    result = _production(tmp_path, b"CH0001.pdf,X001,X001\n")
    row, = result["occurrences"]
    assert row["label"] == "X001" and row["load_sha256"] == "b" * 64


def test_edited_question_is_inert_in_browser_and_absent_from_appendix(linked):
    client, _, matter, _ = linked
    chapter, = get_review(client, matter)["chapters"]
    path = f"/matters/{matter.slug}/trial-review"
    hostile = '</textarea><script>alert("synthetic")</script>'
    saved = client.post(path + "/chapters/" + chapter["chapter_id"],
                        data=dict(expected_revision=chapter["revision"], index=1, question=hostile))
    assert saved.status_code == 200 and "&lt;script&gt;" in saved.text and hostile not in saved.text
    dossier = f"/matters/{matter.slug}/dossier"
    page = client.get(dossier)
    assert page.status_code == 200 and hostile not in page.text
    candidates = client.get(dossier, headers={"Accept": "application/json"}).json()["candidates"]
    assert candidates and hostile not in str(candidates)


@pytest.mark.parametrize("prefix", "=+-@")
def test_appendix_neutralizes_formula_after_format_controls(prefix):
    value = "\u202e\t" + prefix + "10<script>"
    files = fact_pack([dict(section=value, fact=value, locator=value, sha256="f" * 64, approved=True)])
    _, row = csv.reader(io.StringIO(files["csv"].decode()))
    assert all(cell.startswith("'") and "\u202e" not in cell for cell in row[:3])
    assert b"<script>" not in files["md"]
