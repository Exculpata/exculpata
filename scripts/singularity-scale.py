"""Exercise durable intake, abrupt process exit, digest recovery and both case search paths."""
from collections import Counter
from contextlib import closing
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import argparse
import json
import math
import multiprocessing
import os
import resource
import time

from case_intelligence.pilot_uploads import PilotStore, _ALLOWED
from case_intelligence.workbench import create_workbench_app
from case_intelligence.workbench_assistant import WorkbenchToolBackend
from tests.singularity_case import productions
from tests.singularity_media import wave_record
from tests.test_review_tools import CleanScanner


_CHECKPOINT = Path('checkpoint').with_suffix('.json')


def corpus(count):
    for i, production in enumerate(productions()):
        for name, raw in production.items():
            if name.endswith('.mkv'):
                # Intake supports WAV. Preserve each camera's PCM without a lossy transcode.
                camera = Path(name)
                name, raw = camera.with_suffix('.wav').as_posix(), wave_record(camera.stem == 'camera-a')
            yield f'P{i}/{name}', raw
    for i in range(count):
        key = f"CrestlineParcel{i:06d}"
        if i % 503 == 0:
            from tests.test_visual_evidence_studio import _text_pdf_bytes
            yield f'gate-{i}.pdf', _text_pdf_bytes(f"Loading dock entry {key}")
        elif i % 71 == 0:
            yield f'gate-{i}.eml', f'Subject: Dock record\n\nManifest entry {key}'.encode()
        elif i % 19 == 0:
            yield f'gate-{i}.csv', f'batch,parcel\n{i},{key}\n'.encode()
        else:
            yield f'gate-{i}.txt', f'Gate receipt for {key} lists batch {i} at dock {i%7}.'.encode()


def worker(root, count, cut):
    with closing(PilotStore(root, malware_scanner=CleanScanner())) as store:
        prior = {d.relative_path: d for d in store.documents.values()}
        if not cut and len(prior) != count // 2:
            raise RuntimeError(f'Unexpected recovered count: {len(prior)}')
        digest = sha256()
        manifest = root.parent / _CHECKPOINT
        units = sha256()
        n_units = 0
        for i, (name, raw) in enumerate(corpus(count)):
            if i == count:
                break
            digest.update(name.encode() + b'\0' + sha256(raw).digest())
            if name in prior:
                doc = prior[name]
            else:
                doc, _ = store.store_stream(Path(name).name, _ALLOWED[Path(name).suffix], BytesIO(raw),
                                            relative_path=name, retain_extraction_failure=True)
            if doc.digest != sha256(raw).hexdigest():
                raise RuntimeError(f'Changed bytes at {i}')
            store.source_path(doc.document_id, verify_digest=True)
            for unit in doc.iter_parsed_units():
                units.update(doc.document_id.encode() + unit.excerpt_digest.encode())
                n_units += 1
            if i + 1 == count // 2:
                state = dict(files=i+1, units=n_units, digest=units.hexdigest())
                if cut:
                    manifest.write_text(json.dumps(state))
                    os._exit(75)
                if state != json.loads(manifest.read_text()):
                    raise RuntimeError("Committed units changed during recovery")
                print('Verified prior checkpoint', state, flush=True)
            if i % 1000 == 0:
                print(f"Checked {i+1}/{count}", flush=True)
        print('Corpus SHA-256', digest.hexdigest(), 'units', n_units, flush=True)
        manifest.write_text(json.dumps(dict(units=n_units)))


def run(folder, count):
    def bench():
        return create_workbench_app(folder, auth_mode='preview', background_ingestion=False,
            learned_retrieval=False, malware_scanner=CleanScanner()).state.workbench
    with closing(bench()) as app:
        actor = app.workspace.upsert_principal("preview", "alpha", "Alpha", "alpha").principal_id
        matter = app.workspace.create_matter("Synthetic scale", "Crestline", actor)
        root = app.source_store(matter).root
    start = time.perf_counter()
    for cut, code in [(True, 75), (False, 0)]:
        process = multiprocessing.get_context("spawn").Process(target=worker, args=(root, count, cut))
        process.start()
        process.join()
        if process.exitcode != code:
            raise RuntimeError(f'Unexpected worker exit {process.exitcode}')
    result = dict(intake_s=round(time.perf_counter()-start, 3), recovered=count//2)
    with closing(bench()) as app:
        store = app.source_store(matter)
        docs = list(store.documents.values())
        if len(docs) != count or len({d.relative_path for d in docs}) != count:
            raise RuntimeError("Incomplete or duplicate inventory")
        result.update(states=Counter(d.state for d in docs), media=Counter(d.media_type for d in docs),
                      units=sum(1 for doc in docs for _ in doc.iter_parsed_units()),
                      with_catalog_s=round(time.perf_counter()-start, 3))
        if result['units'] != json.loads((root.parent / _CHECKPOINT).read_text())['units']:
            raise RuntimeError("Catalog lost extracted units")
        print(result, flush=True)
        tool = WorkbenchToolBackend(app, actor)
        picks = [0, 19, 71, *range(7, count-25, max(1, (count-25)//17))]
        for mode in ('exact', 'hybrid'):
            times = []
            found = 0
            for index in picks:
                key = f"CrestlineParcel{index:06d}"
                then = time.perf_counter()
                hits = tool.search_discovery(matter.matter_id, key, mode=mode).hits
                times.append(round((time.perf_counter()-then)*1000, 2))
                found += int(any(key in hit.excerpt and hit.source_name.startswith(f'gate-{index}.') for hit in hits))
            result[mode] = dict(queries=len(times), found=found, first_ms=times[0],
                p50_ms=sorted(times)[math.ceil(len(times)*.5)-1], p95_ms=sorted(times)[math.ceil(len(times)*.95)-1])
        result['peak_kib'] = max(resource.getrusage(who).ru_maxrss for who in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN))
        print(json.dumps(result, sort_keys=True))
        if any(result[k]['found'] != len(picks) for k in ('exact', 'hybrid')):
            raise RuntimeError("A planted search target was missed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=10_000)
    args = parser.parse_args()
    if not 100 <= args.count <= 10_000:
        parser.error("Choose 100 to 10,000 items.")
    os.environ.update(CASE_INTELLIGENCE_TEST_MODE='1', CASE_INTELLIGENCE_STORAGE_RESERVE_GIB='0')
    with TemporaryDirectory() as temp:
        run(Path(temp), args.count)
