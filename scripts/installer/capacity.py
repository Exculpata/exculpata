"""Disk budgets, saved profile validation and storage transitions."""
from __future__ import annotations

import argparse
import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence
from installer import hardware, node_paths, private_files


_PRODUCTION_RESERVE_GIB = 100
_PRODUCTION_MIN_FREE_DISK_BYTES = 107374182400
_EVALUATION_DEFAULT_RESERVE_GIB = 10
_PRODUCTION_CAPACITY_TARGET_GIB = {"none": 150, "review": 200, "transcription": 300, "all": 300}
# Pinned model bytes measured 2026-10-15. Hugging Face tree sizes use the
# revisions in config/models.json. Alignment and punkt sizes are Content-Length
# of the catalog URLs. Nemotron counts only its staged allow_patterns files.
# Community-1 counts the four catalog models for that backend. Image sizes are
# Docker image-list virtual sizes recorded in docs/INSTALL.md.
_EVALUATION_MODEL_BYTES = {
    "generator-portable": 9_342_907_469,
    "generator-quality": 19_329_393_661,
    "embedding": 599_707_529,
    "reranker": 2_535_494_661,
    "asr": 3_090_839_273,
    "alignment-en": 377_664_473,
    "alignment-es": 377_686_809,
    "punkt": 4_319_076,
    "diarization-nemotron": 396_999_309,
    "diarization-community-1": 77_255_406,
}
# Virtual sizes from the Docker engine image list API for the images
# `./install --models none` built on 2026-10-15. The four CPU images do not
# share layers with each other. retrieval, vllm, and transcription images stay
# at 0 until the same measurement is recorded; those profiles still add their
# pinned model bytes. See docs/INSTALL.md.
_EVALUATION_IMAGE_BYTES = {
    "app": 1_072_085_818,
    "gateway": 106_216_980,
    "postgres": 638_421_012,
    "clamav": 406_589_383,
    # Shares the application's pinned Python base; incremental relay layers
    # remain unmeasured until controlled image-build acceptance.
    "egress-proxy": 0,
    "retrieval": 0,
    "vllm": 0,
    "transcription-api": 0,
    "transcription-worker": 0,
}


@dataclass(frozen=True, slots=True)
class StoragePlan:
    profile: str
    reserve_gib: int
    min_free_disk_bytes: int
    capacity_target_gib: int
    transition: str
    refusal: str


def _ceil_gib(amount: int) -> int:
    return (int(amount) + 1024**3 - 1) // 1024**3


def _evaluation_payload_bytes(models: str, args: argparse.Namespace | None) -> int:
    """Bytes of images and pinned models the selected profile actually stages."""
    total = sum(_EVALUATION_IMAGE_BYTES[name] for name in ("app", "gateway", "postgres", "clamav", "egress-proxy"))
    review_profile = getattr(args, "review_model_profile", "auto") if args is not None else "auto"
    languages: tuple[str, ...] = ("en",)
    if args is not None:
        try:
            languages = hardware._transcription_languages(getattr(args, "transcription_languages", "en"))
        except RuntimeError:
            languages = ("en",)
    diarization = bool(getattr(args, "enable_diarization", False)) if args is not None else False
    backend = getattr(args, "diarization_backend", "nemotron") if args is not None else "nemotron"
    if models in {"review", "all"}:
        total += _EVALUATION_IMAGE_BYTES["retrieval"] + _EVALUATION_IMAGE_BYTES["vllm"]
        total += _EVALUATION_MODEL_BYTES["embedding"] + _EVALUATION_MODEL_BYTES["reranker"]
        # auto tries the quality generator first, so the advisory target covers it.
        generator = "generator-portable" if review_profile == "portable" else "generator-quality"
        total += _EVALUATION_MODEL_BYTES[generator]
    if models in {"transcription", "all"}:
        total += _EVALUATION_IMAGE_BYTES["transcription-api"] + _EVALUATION_IMAGE_BYTES["transcription-worker"]
        total += _EVALUATION_MODEL_BYTES["asr"] + _EVALUATION_MODEL_BYTES["punkt"]
        for language in languages:
            total += _EVALUATION_MODEL_BYTES[f"alignment-{language}"]
        if diarization:
            key = "diarization-community-1" if backend == "community-1" else "diarization-nemotron"
            total += _EVALUATION_MODEL_BYTES[key]
    return total


def _evaluation_capacity_target_gib(models: str, reserve_gib: int, args: argparse.Namespace | None) -> int:
    return reserve_gib + _ceil_gib(_evaluation_payload_bytes(models, args))


def _parse_evaluation_reserve(args: argparse.Namespace | None) -> tuple[int | None, str]:
    flagged = args is not None and getattr(args, "evaluation_reserve_gib", None) is not None
    if flagged:
        value = args.evaluation_reserve_gib
        source = "--evaluation-reserve-gib"
    else:
        text = os.environ.get("EXCULPATA_EVALUATION_RESERVE_GIB", "").strip()
        if not text:
            return _EVALUATION_DEFAULT_RESERVE_GIB, ""
        if not text.isdecimal():
            return None, "EXCULPATA_EVALUATION_RESERVE_GIB must be a whole number of GiB from 1 through 100"
        value = int(text)
        source = "EXCULPATA_EVALUATION_RESERVE_GIB"
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 100:
        return None, f"{source} must be a whole number of GiB from 1 through 100"
    return value, ""


def _read_saved_storage(root: Path | None) -> tuple[str, int] | None:
    """Return the persisted profile. None means this directory is not a node yet."""
    if root is None:
        return None
    path = Path(root) / "installation.json"
    try:
        if path.is_symlink() or not path.is_file():
            return None
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return ("invalid", -1)
    if not isinstance(record, dict):
        return ("invalid", -1)
    profile = record.get("storage_profile", "production")
    if not isinstance(profile, str) or profile not in {"production", "evaluation"}:
        return ("invalid", -1)
    if profile == "production":
        if "storage_reserve_gib" in record and record.get("storage_reserve_gib") != _PRODUCTION_RESERVE_GIB:
            return ("invalid", -1)
        return ("production", _PRODUCTION_RESERVE_GIB)
    reserve = record.get("storage_reserve_gib")
    if isinstance(reserve, bool) or not isinstance(reserve, int) or not 1 <= reserve <= 100:
        return ("invalid", -1)
    return ("evaluation", reserve)


def _production_storage_plan(models: str, transition: str, refusal: str = "") -> StoragePlan:
    return StoragePlan(
        "production",
        _PRODUCTION_RESERVE_GIB,
        _PRODUCTION_MIN_FREE_DISK_BYTES,
        _PRODUCTION_CAPACITY_TARGET_GIB[models],
        transition,
        refusal,
    )


def _evaluation_storage_plan(
    models: str,
    args: argparse.Namespace | None,
    reserve_gib: int,
    transition: str,
    refusal: str = "",
) -> StoragePlan:
    return StoragePlan(
        "evaluation",
        reserve_gib,
        reserve_gib * 1024**3,
        _evaluation_capacity_target_gib(models, reserve_gib, args),
        transition,
        refusal,
    )


def _storage_plan(models: str, args: argparse.Namespace | None) -> StoragePlan:
    """Resolve the profile to enforce. A missing choice keeps production, or the saved profile."""
    requested = getattr(args, "storage_profile", None) if args is not None else None
    flag_reserve = getattr(args, "evaluation_reserve_gib", None) if args is not None else None
    allow_downgrade = bool(getattr(args, "allow_evaluation_downgrade", False)) if args is not None else False
    saved = _read_saved_storage(getattr(args, "root", None) if args is not None else None)
    if saved is not None and saved[0] == "invalid":
        return _production_storage_plan(
            models,
            "unchanged",
            "Saved storage profile is invalid. Restore installation.json before changing it.",
        )
    if saved is None:
        if (requested or "production") == "production":
            refusal = "--evaluation-reserve-gib applies only with --storage-profile evaluation" if flag_reserve is not None else ""
            return _production_storage_plan(models, "fresh", refusal)
        reserve, error = _parse_evaluation_reserve(args)
        if error or reserve is None:
            return _production_storage_plan(models, "fresh", error or "evaluation storage reserve is invalid")
        return _evaluation_storage_plan(models, args, reserve, "fresh")
    saved_profile, saved_reserve = saved
    target = requested or saved_profile
    if target == saved_profile == "production":
        refusal = "--evaluation-reserve-gib applies only with --storage-profile evaluation" if flag_reserve is not None else ""
        return _production_storage_plan(models, "unchanged", refusal)
    if target == saved_profile == "evaluation":
        if flag_reserve is None:
            return _evaluation_storage_plan(models, args, saved_reserve, "unchanged")
        reserve, error = _parse_evaluation_reserve(args)
        if error or reserve is None:
            return _evaluation_storage_plan(
                models, args, saved_reserve, "unchanged", error or "evaluation storage reserve is invalid"
            )
        transition = "retune" if reserve != saved_reserve else "unchanged"
        return _evaluation_storage_plan(models, args, reserve, transition)
    if saved_profile == "production" and target == "evaluation":
        if not allow_downgrade:
            return _production_storage_plan(
                models,
                "downgrade",
                "Refusing to lower an existing production node's storage reserve. "
                "Pass --allow-evaluation-downgrade with --storage-profile evaluation only when this node will not hold real case data.",
            )
        reserve, error = _parse_evaluation_reserve(args)
        if error or reserve is None:
            return _production_storage_plan(models, "downgrade", error or "evaluation storage reserve is invalid")
        return _evaluation_storage_plan(models, args, reserve, "downgrade")
    if saved_profile == "evaluation" and target == "production":
        return _production_storage_plan(models, "promote")
    return _production_storage_plan(models, "unchanged", "storage profile transition is invalid")


def _reserve_messages(plan: StoragePlan) -> tuple[str, str]:
    if plan.profile == "production":
        return (
            "Admit sources above the configured 100 GiB storage reserve",
            "Provide more than 100 GiB free on this filesystem, plus capacity for images, models and matter data. See profile targets in docs/INSTALL.md.",
        )
    return (
        f"Admit synthetic or sample sources above the configured {plan.reserve_gib} GiB evaluation reserve",
        "This is an evaluation node, not for real case data. "
        f"Provide more than {plan.reserve_gib} GiB free on this filesystem. "
        "The default evaluation reserve is 10 GiB; pass --evaluation-reserve-gib or set "
        "EXCULPATA_EVALUATION_RESERVE_GIB to a whole number from 1 through 100.",
    )


def _capacity_messages(plan: StoragePlan) -> tuple[str, str, str]:
    if plan.profile == "production":
        return (
            f"Alpha evaluation target: {plan.capacity_target_gib} GiB before matter data",
            "Leave headroom for images and selected models",
            "Plan additional SSD capacity for the selected profile. These evaluation targets are not validated minimums.",
        )
    return (
        f"Evaluation capacity target: {plan.capacity_target_gib} GiB before matter data",
        "Leave headroom for the selected profile's measured image and model footprint",
        "The target adds that measured footprint to the evaluation reserve. It is planning guidance for synthetic or sample data, not a validated collection minimum.",
    )


def _free_gib(path: Path) -> float | None:
    try:
        _resolved, ancestor, safe = node_paths._storage_path_status(path)
        if not safe:
            return None
        return shutil.disk_usage(ancestor).free / (1024**3)
    except (OSError, RuntimeError):
        return None


def _require_free_above(paths: Sequence[Path], reserve_gib: int, *, purpose: str) -> None:
    for path in paths:
        free = _free_gib(path)
        if free is None or free <= reserve_gib:
            raise RuntimeError(f"{purpose} requires more than {reserve_gib} GiB free on node and matter storage")


def _remove_env_keys(path: Path, keys: set[str]) -> None:
    original = path.read_text(encoding="utf-8")
    kept = []
    for line in original.splitlines(keepends=True):
        if line.strip().partition("=")[0] in keys:
            continue
        kept.append(line)
    updated = "".join(kept)
    if updated != original:
        private_files._private_write(path, updated, replace=True)


def _apply_storage_profile(args: argparse.Namespace, root: Path, *, dry_run: bool) -> None:
    """Persist an explicit profile change. Unchanged nodes are left byte-for-byte alone."""
    plan = _storage_plan(args.models or "none", args)
    if plan.refusal:
        raise RuntimeError(plan.refusal)
    if plan.transition not in {"downgrade", "promote", "retune"}:
        return
    storage_root = args.storage_root or root / "matter-storage"
    purpose = (
        "switching an evaluation node to production"
        if plan.transition == "promote"
        else "the selected evaluation storage reserve"
    )
    _require_free_above((root, storage_root), plan.reserve_gib, purpose=purpose)
    if dry_run:
        return
    record_path = root / "installation.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    if not isinstance(record, dict):
        raise RuntimeError("installed node metadata is invalid")
    app_env = node_paths._app_env(root)
    transcription_env = root / "config" / "transcription.env"
    if plan.profile == "evaluation":
        record["storage_profile"] = "evaluation"
        record["storage_reserve_gib"] = plan.reserve_gib
        private_files._replace_env(app_env, "CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", str(plan.reserve_gib))
        private_files._replace_env(app_env, "CASE_INTELLIGENCE_STORAGE_PROFILE", "evaluation")
        private_files._replace_env(transcription_env, "TRANSCRIPTION_V2_MIN_FREE_DISK_BYTES", str(plan.min_free_disk_bytes))
    else:
        record.pop("storage_profile", None)
        record.pop("storage_reserve_gib", None)
        private_files._replace_env(app_env, "CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "100")
        _remove_env_keys(app_env, {"CASE_INTELLIGENCE_STORAGE_PROFILE"})
        private_files._replace_env(transcription_env, "TRANSCRIPTION_V2_MIN_FREE_DISK_BYTES", "107374182400")
    private_files._atomic_private_write(record_path, json.dumps(record, indent=2) + "\n")


def _assert_saved_storage_consistent(root: Path, installation: Mapping[str, object]) -> tuple[str, int]:
    profile = installation.get("storage_profile", "production")
    if not isinstance(profile, str) or profile not in {"production", "evaluation"}:
        raise RuntimeError("saved storage profile is invalid")
    if profile == "production":
        if "storage_reserve_gib" in installation and installation.get("storage_reserve_gib") != _PRODUCTION_RESERVE_GIB:
            raise RuntimeError("saved storage reserve disagrees with the production profile")
        expected = _PRODUCTION_RESERVE_GIB
    else:
        expected = installation.get("storage_reserve_gib")
        if isinstance(expected, bool) or not isinstance(expected, int) or not 1 <= expected <= 100:
            raise RuntimeError("saved evaluation storage reserve is unavailable")
    app_env = private_files._dotenv(node_paths._app_env(root))
    if app_env.get("CASE_INTELLIGENCE_STORAGE_PROFILE", "production") != profile:
        raise RuntimeError("saved storage profile disagrees with application configuration")
    try:
        reserve = int(app_env["CASE_INTELLIGENCE_STORAGE_RESERVE_GIB"])
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("saved storage reserve is unavailable") from exc
    if reserve != expected:
        raise RuntimeError("saved storage reserve disagrees with the storage profile")
    try:
        minimum = int(private_files._dotenv(root / "config" / "transcription.env")["TRANSCRIPTION_V2_MIN_FREE_DISK_BYTES"])
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("saved transcription disk minimum is unavailable") from exc
    if minimum != expected * 1024**3:
        raise RuntimeError("transcription free-disk minimum disagrees with the storage reserve")
    return profile, expected
