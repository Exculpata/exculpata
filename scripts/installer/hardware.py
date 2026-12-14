"""Validated GPU inventory, placement constraints and model staging."""
from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from case_intelligence.legacy_names import LEGACY_ENV_PREFIX, LEGACY_STEM
from case_intelligence.hardware_profile import parse_vram_bytes


class GpuInventoryError(RuntimeError):
    """The reported GPU inventory cannot safely support an installation plan."""


@dataclass(frozen=True, slots=True)
class GpuDevice:
    index: str
    name: str
    total_mib: int
    free_mib: int
    compute_capability: float | None = None


@dataclass(frozen=True, slots=True)
class GpuPlan:
    layout: str
    generator_gpus: tuple[str, ...]
    transcription_gpu: str
    retrieval_device: str
    retrieval_gpu: str

    def environment(self) -> dict[str, str]:
        return {
            f"{LEGACY_ENV_PREFIX}GPU_LAYOUT": self.layout,
            f"{LEGACY_ENV_PREFIX}GENERATOR_GPU": ",".join(self.generator_gpus),
            f"{LEGACY_ENV_PREFIX}GENERATOR_TENSOR_PARALLEL": str(
                max(len(self.generator_gpus), 1)
            ),
            f"{LEGACY_ENV_PREFIX}TRANSCRIPTION_GPU": self.transcription_gpu,
            f"{LEGACY_ENV_PREFIX}RETRIEVAL_DEVICE": self.retrieval_device,
            f"{LEGACY_ENV_PREFIX}RETRIEVAL_GPU": self.retrieval_gpu,
        }


@dataclass(frozen=True, slots=True)
class ReviewModelPlan:
    profile: str
    model_id: str
    revision: str
    served_name: str
    dtype: str
    gpu_utilization: float
    max_sequences: int
    generation_concurrency: int
    transcription_min_free_vram_mib: int

    def environment(self) -> dict[str, str]:
        return {
            f"{LEGACY_ENV_PREFIX}GENERATOR_MODEL_ID": self.model_id,
            f"{LEGACY_ENV_PREFIX}GENERATOR_REVISION": self.revision,
            f"{LEGACY_ENV_PREFIX}GENERATOR_SERVED_NAME": self.served_name,
            f"{LEGACY_ENV_PREFIX}GENERATOR_DTYPE": self.dtype,
            f"{LEGACY_ENV_PREFIX}GENERATOR_GPU_UTILIZATION": (
                f"{self.gpu_utilization:.2f}"
            ),
            f"{LEGACY_ENV_PREFIX}GENERATOR_SEQUENCES": str(self.max_sequences),
        }


def _required_gpu_count(models: str) -> int:
    if models == "none":
        return 0
    if models in {"review", "transcription"}:
        return 1
    if models == "all":
        return 1
    raise RuntimeError("model profile is invalid")


def _parse_gpu_inventory(value: str) -> tuple[GpuDevice, ...]:
    devices: list[GpuDevice] = []
    for row in csv.reader(value.splitlines()):
        if not row:
            continue
        if len(row) not in {4, 5}:
            raise GpuInventoryError("nvidia-smi returned an unreadable GPU inventory row")
        try:
            if parse_vram_bytes(row[2].strip(), 1024 ** 2) is None:
                raise GpuInventoryError("nvidia-smi returned an unreadable GPU inventory row")
            compute_capability = (
                float(row[4].strip()) if len(row) == 5 else None
            )
            device = GpuDevice(
                index=row[0].strip(),
                name=row[1].strip(),
                total_mib=int(row[2].strip()),
                free_mib=int(row[3].strip()),
                compute_capability=compute_capability,
            )
        except (ValueError, OverflowError) as error:
            raise GpuInventoryError("nvidia-smi returned an unreadable GPU inventory row") from error
        if (
            not device.index
            or device.total_mib <= 0
            or device.free_mib < 0
            or (
                device.compute_capability is not None
                and device.compute_capability <= 0
            )
        ):
            raise GpuInventoryError("nvidia-smi returned an unreadable GPU inventory row")
        devices.append(device)
    if len({device.index for device in devices}) != len(devices):
        raise RuntimeError("nvidia-smi returned duplicate GPU indices")
    return tuple(devices)


def _gpu_selection(value: str | None) -> tuple[str, ...]:
    if value is None:
        return ()
    selected = tuple(item.strip() for item in value.split(",") if item.strip())
    if not selected or len(set(selected)) != len(selected):
        raise RuntimeError("GPU selection contains an empty or duplicate index")
    return selected


def _gpu_plan(
    models: str,
    devices: tuple[GpuDevice, ...],
    *,
    layout: str = "auto",
    generator_gpus: str | None = None,
    transcription_gpu: str | None = None,
    retrieval_device: str = "auto",
    retrieval_gpu: str | None = None,
) -> GpuPlan:
    required = _required_gpu_count(models)
    if layout not in {"auto", "shared", "split"}:
        raise RuntimeError("GPU layout is invalid")
    if retrieval_device not in {"auto", "cpu", "cuda"}:
        raise RuntimeError("retrieval device is invalid")
    eligible_devices = tuple(
        device
        for device in devices
        if device.compute_capability is None or device.compute_capability >= 7.5
    )
    if required and len(eligible_devices) < required:
        raise RuntimeError(
            f"the {models} profile requires at least {required} visible NVIDIA "
            "GPU(s) with compute capability 7.5 or newer"
        )
    ranked_devices = tuple(
        sorted(
            eligible_devices,
            key=lambda device: (
                -device.free_mib,
                -device.total_mib,
                (
                    (0, int(device.index))
                    if device.index.isdigit()
                    else (1, device.index)
                ),
            ),
        )
    )
    indices = tuple(device.index for device in ranked_devices)
    available = set(indices)
    if not indices:
        indices = ("0",)
    selected_generator = _gpu_selection(generator_gpus)
    if not selected_generator:
        selected_generator = (indices[0],)
    generator_set = set(selected_generator)
    if transcription_gpu:
        selected_transcription = transcription_gpu
    elif models == "all" and layout != "shared":
        selected_transcription = next(
            (index for index in indices if index not in generator_set),
            selected_generator[0],
        )
    elif models == "all":
        selected_transcription = selected_generator[0]
    else:
        selected_transcription = indices[0]

    if (
        layout == "split"
        and models == "all"
        and selected_transcription in generator_set
    ):
        raise RuntimeError(
            "the split full profile requires distinct generator and transcription GPUs"
        )
    if (
        layout == "shared"
        and models == "all"
        and selected_transcription not in generator_set
    ):
        raise RuntimeError(
            "the shared full profile requires transcription on a generator GPU"
        )

    selected_retrieval_device = retrieval_device
    occupied = set(selected_generator) if models in {"review", "all"} else set()
    if models in {"transcription", "all"}:
        occupied.add(selected_transcription)
    remaining = tuple(index for index in indices if index not in occupied)
    if selected_retrieval_device == "auto":
        selected_retrieval_device = (
            "cuda"
            if retrieval_gpu
            or (models in {"review", "all"} and remaining and layout != "shared")
            else "cpu"
        )
    if retrieval_gpu and selected_retrieval_device == "cpu":
        raise RuntimeError("--retrieval-gpu requires --retrieval-device cuda or auto")
    if retrieval_gpu:
        selected_retrieval = retrieval_gpu
    elif selected_retrieval_device == "cuda":
        selected_retrieval = remaining[0] if remaining else selected_generator[0]
    else:
        selected_retrieval = indices[0]

    if (
        layout == "split"
        and selected_retrieval_device == "cuda"
        and selected_retrieval in occupied
    ):
        raise RuntimeError(
            "the split profile requires a distinct retrieval GPU or CPU retrieval"
        )

    used = {*selected_generator}
    if models in {"transcription", "all"}:
        used.add(selected_transcription)
    if models in {"review", "all"} and selected_retrieval_device == "cuda":
        used.add(selected_retrieval)
    if devices and not used.issubset(available):
        missing = ",".join(sorted(used - available))
        raise RuntimeError(f"GPU selection is not visible to nvidia-smi: {missing}")

    effective_layout = layout
    if layout == "auto":
        separated_transcription = bool(
            models == "all" and selected_transcription not in generator_set
        )
        separated_retrieval = bool(
            models in {"review", "all"}
            and selected_retrieval_device == "cuda"
            and selected_retrieval not in generator_set
        )
        effective_layout = (
            "split" if separated_transcription or separated_retrieval else "shared"
        )
    return GpuPlan(
        layout=effective_layout,
        generator_gpus=selected_generator,
        transcription_gpu=selected_transcription,
        retrieval_device=selected_retrieval_device,
        retrieval_gpu=selected_retrieval,
    )


def _review_model_plan(
    models: str,
    devices: tuple[GpuDevice, ...],
    gpu_plan: GpuPlan,
    *,
    requested_profile: str = "auto",
    requested_dtype: str | None = None,
    gpu_utilization: float | None = None,
    transcription_min_free_vram_mib: int | None = None,
) -> ReviewModelPlan:
    if requested_profile not in {"auto", "portable", "quality"}:
        raise RuntimeError("review model profile is invalid")
    device_map = {device.index: device for device in devices}
    generator_devices = [
        device_map[index]
        for index in gpu_plan.generator_gpus
        if index in device_map
    ]
    minimum_total_mib = min(
        (device.total_mib for device in generator_devices), default=0
    )
    tensor_parallel_size = max(len(generator_devices), 1)
    shared_with_transcription = bool(
        models == "all"
        and gpu_plan.transcription_gpu in set(gpu_plan.generator_gpus)
    )
    profile = requested_profile
    if profile == "auto":
        profile = "quality" if minimum_total_mib >= 40_000 else "portable"

    definitions = {
        "portable": (
            "Qwen/Qwen3.5-4B",
            "851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a",
            "exculpata-qwen35-4b",
        ),
        "quality": (
            "Qwen/Qwen3.5-9B",
            "c202236235762e1c871ad0ccb60c8ee5ba337b9a",
            f"{LEGACY_STEM}-qwen35-9b",
        ),
    }
    model_id, revision, served_name = definitions[profile]
    if models in {"review", "all"} and devices:
        if profile == "portable":
            if tensor_parallel_size == 1:
                threshold = 20_000 if shared_with_transcription else 16_000
            else:
                threshold = 16_000 if shared_with_transcription else 12_000
        elif tensor_parallel_size == 1:
            threshold = 40_000 if shared_with_transcription else 32_000
        elif tensor_parallel_size == 2:
            threshold = 28_000 if shared_with_transcription else 20_000
        else:
            threshold = 24_000 if shared_with_transcription else 16_000
        if minimum_total_mib < threshold:
            raise RuntimeError(
                f"the {profile} review profile needs at least {threshold} MiB "
                "on each selected generator GPU for this topology"
            )

    utilization = gpu_utilization
    if utilization is None:
        if profile == "portable":
            utilization = 0.50 if shared_with_transcription else 0.60
        else:
            utilization = 0.50 if shared_with_transcription else 0.72
    if not 0.20 <= utilization <= 0.95:
        raise RuntimeError("generator GPU utilization must be between 0.20 and 0.95")
    minimum_free = transcription_min_free_vram_mib
    if minimum_free is None:
        minimum_free = 7_000 if shared_with_transcription else 12_000
    if minimum_free < 1_000:
        raise RuntimeError("transcription minimum free VRAM must be at least 1000 MiB")
    if models in {"review", "all"}:
        for device in generator_devices:
            required_free = int(device.total_mib * utilization) + 1_024
            if device.free_mib < required_free:
                raise RuntimeError(
                    f"generator GPU {device.index} currently has "
                    f"{device.free_mib} MiB free; this plan reserves "
                    f"approximately {required_free} MiB. Stop competing "
                    "workloads or select another device."
                )
    if models in {"transcription", "all"} and devices:
        transcription_device = device_map.get(gpu_plan.transcription_gpu)
        if transcription_device is not None:
            required_free = minimum_free + 1_024
            if gpu_plan.transcription_gpu in set(gpu_plan.generator_gpus):
                required_free += int(
                    transcription_device.total_mib * utilization
                )
            if transcription_device.free_mib < required_free:
                raise RuntimeError(
                    f"transcription GPU {transcription_device.index} currently "
                    f"has {transcription_device.free_mib} MiB free; this plan "
                    f"needs approximately {required_free} MiB before startup. "
                    "Stop competing workloads or select another device."
                )
    max_sequences = (
        4 if profile == "portable" or shared_with_transcription else 8
    )
    generation_concurrency = (
        2 if profile == "portable" or shared_with_transcription else 4
    )
    dtype = (
        "bfloat16"
        if generator_devices
        and all(
            device.compute_capability is not None
            and device.compute_capability >= 8.0
            for device in generator_devices
        )
        else "half"
    )
    if requested_dtype is not None and models in {"review", "all"}:
        if requested_dtype not in {"half", "bfloat16"}:
            raise RuntimeError("saved generator dtype must be half or bfloat16")
        if requested_dtype == "bfloat16" and dtype != "bfloat16":
            raise RuntimeError(
                "saved bfloat16 generator dtype requires compute capability "
                "8.0 or newer on every selected generator GPU; restore compatible "
                "hardware or explicitly reconfigure the saved runtime precision"
            )
        dtype = requested_dtype
    return ReviewModelPlan(
        profile=profile,
        model_id=model_id,
        revision=revision,
        served_name=served_name,
        dtype=dtype,
        gpu_utilization=utilization,
        max_sequences=max_sequences,
        generation_concurrency=generation_concurrency,
        transcription_min_free_vram_mib=minimum_free,
    )


def _resolve_gpu_plans(
    args: argparse.Namespace,
    models: str,
    devices: tuple[GpuDevice, ...],
) -> tuple[GpuPlan, ReviewModelPlan]:
    explicit_topology = bool(
        args.gpu_layout != "auto"
        or args.generator_gpus
        or args.transcription_gpu
        or args.retrieval_gpu
        or args.retrieval_device != "auto"
    )
    layouts = [args.gpu_layout]
    if not explicit_topology and models == "all" and len(devices) > 1:
        layouts.append("shared")
    if args.review_model_profile == "auto" and models in {"review", "all"}:
        profiles = ("quality", "portable")
    else:
        profiles = (
            "portable"
            if args.review_model_profile == "auto"
            else args.review_model_profile,
        )
    failures: list[str] = []
    for profile in profiles:
        for layout in {layout: None for layout in layouts}:
            try:
                gpu_plan = _gpu_plan(
                    models,
                    devices,
                    layout=layout,
                    generator_gpus=args.generator_gpus,
                    transcription_gpu=args.transcription_gpu,
                    retrieval_device=args.retrieval_device,
                    retrieval_gpu=args.retrieval_gpu,
                )
                review_model = _review_model_plan(
                    models,
                    devices,
                    gpu_plan,
                    requested_profile=profile,
                    requested_dtype=getattr(args, "generator_dtype", None),
                    gpu_utilization=args.generator_gpu_utilization,
                    transcription_min_free_vram_mib=(
                        args.transcription_min_free_vram_mib
                    ),
                )
                return gpu_plan, review_model
            except RuntimeError as exc:
                failures.append(str(exc))
                if explicit_topology and args.review_model_profile != "auto":
                    raise
    detail = failures[-1] if failures else "no compatible GPU lane was found"
    raise RuntimeError(f"automatic GPU planning failed: {detail}")


def _transcription_languages(value: str) -> tuple[str, ...]:
    languages = tuple(
        sorted({item.strip().casefold() for item in value.split(",") if item.strip()})
    )
    if not languages or not set(languages).issubset({"en", "es"}):
        raise RuntimeError("transcription languages must select en and/or es")
    return languages


def _model_stage_groups(
    models: str,
    *,
    transcription_languages: tuple[str, ...],
    diarization: bool,
) -> tuple[str, ...]:
    _required_gpu_count(models)
    groups: list[str] = []
    if models in {"review", "all"}:
        groups.append("review")
    if models in {"transcription", "all"}:
        groups.append("transcription-asr")
        groups.extend(
            f"transcription-alignment-{language}"
            for language in transcription_languages
        )
        if diarization:
            groups.append("transcription-diarization")
    elif diarization:
        raise RuntimeError("diarization requires a transcription capability profile")
    return tuple(groups)
