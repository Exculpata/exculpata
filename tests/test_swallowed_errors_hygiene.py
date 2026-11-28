"""Guard against silent `except Exception: pass` blocks in production sources (#452)."""
from __future__ import annotations

import ast
import logging
from pathlib import Path
from types import SimpleNamespace

from case_intelligence.answer_jobs import AnswerCoordinator


ROOT = Path(__file__).resolve().parents[1]
PRODUCTION_TREES = (ROOT / "src", ROOT / "services" / "transcription" / "src")


def _swallowed_exception_handlers(paths: tuple[Path, ...]) -> list[str]:
    findings: list[str] = []
    for base in paths:
        for path in sorted(base.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.ExceptHandler)
                    and isinstance(node.type, ast.Name)
                    and node.type.id == "Exception"
                    and len(node.body) == 1
                    and isinstance(node.body[0], ast.Pass)
                ):
                    findings.append(f"{path.relative_to(ROOT).as_posix()}:{node.lineno}")
    return findings


def test_no_silent_except_exception_pass_in_production_sources() -> None:
    findings = _swallowed_exception_handlers(PRODUCTION_TREES)
    assert findings == [], (
        "Silent `except Exception: pass` blocks swallow operational failures; "
        "log a content-free exception class via LOGGER.debug/warning instead: "
        + ", ".join(findings)
    )


def test_answer_job_failure_cleanup_logs_content_free_exception_class(caplog) -> None:
    secret_marker = "SYNTHETIC_CASE_SECRET_DO_NOT_LOG"

    class FailingWorkspace:
        def fail_answer_job(self, *_args, **_kwargs):
            raise RuntimeError(secret_marker)

    coordinator = AnswerCoordinator.__new__(AnswerCoordinator)
    coordinator.workspace = FailingWorkspace()
    job = SimpleNamespace(job_id="job-1", attempts=1)

    with caplog.at_level(logging.DEBUG, logger="case_intelligence.answer_jobs"):
        coordinator._finish_failure(job, "synthetic failure")

    messages = [record.getMessage() for record in caplog.records]
    assert any("RuntimeError" in msg for msg in messages)
    assert all(secret_marker not in msg for msg in messages)
