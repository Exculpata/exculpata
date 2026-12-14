"""Process-isolated synthetic admission, indexing and recovery measurements."""

from __future__ import annotations

from collections import Counter
from contextlib import closing
import hashlib
from itertools import islice
from pathlib import Path
import json
import math
import multiprocessing
import os
import resource
import signal
import time

from case_intelligence.exact_index import INDEX_FILENAME, ExactIndex
from case_intelligence.hybrid_retrieval import (
    DeterministicEmbeddingAdapter, DeterministicReranker, HybridRetriever, InMemoryHybridBackend,
)
from case_intelligence.retrieval_candidates import Candidate
from case_intelligence.source_admission import is_stored_load_file
from scripts.omega_scale_corpus import MATTER, PROBES, admit, open_sources, probes, projection, resolve


def _rss():
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 2)


def _ms(start):
    return (time.perf_counter() - start) * 1000


def _timings(samples):
    ordered = sorted(samples)
    return {"n": len(ordered), **{
        f"p{q}_ms": round(ordered[math.ceil(len(ordered) * q / 100) - 1], 3) for q in (50, 95, 99, 100)
    }}


def _receipt_path(folder, label):
    return folder / f"{label}.json"


def _receipt(folder, label, **values):
    data = dict(stage=label, rss_mib=_rss(), **values)
    with _receipt_path(folder, label).open("x") as output:
        json.dump(data, output, sort_keys=True)
        output.flush()
        os.fsync(output.fileno())
    print(json.dumps(data, sort_keys=True), flush=True)


def _checkpoint(digest, doc):
    digest.update(doc.document_id.encode())
    digest.update(doc.version_id.encode())
    digest.update(doc.digest.encode())
    units = 0
    for unit in doc.iter_parsed_units():
        if unit.excerpt_digest != hashlib.sha256(unit.text.encode()).hexdigest():
            raise AssertionError("Invalid unit digest")
        digest.update(unit.excerpt_digest.encode())
        units += 1
    return units


def _integrity(store):
    with closing(store._registry.execute("PRAGMA integrity_check")) as rows:
        if tuple(rows) != (("ok",),):
            raise AssertionError("Source registry integrity failed")
    with closing(store._registry.execute("PRAGMA foreign_key_check")) as rows:
        if next(rows, None) is not None:
            raise AssertionError("Source registry foreign keys failed")
    for folder, attribute in ((store.files, "stored_name"), (store.derived, "units_file")):
        # All fixtures are owned uploads. A crash must not leave an
        # uncommitted original or extraction masquerading as a second copy.
        names = {name for doc in store.documents.values() if (name := getattr(doc, attribute))}
        with os.scandir(folder) as entries:
            for entry in entries:
                if not entry.is_file(follow_symlinks=False) or entry.name not in names:
                    raise AssertionError("Uncommitted source artifact")
                names.remove(entry.name)
        if names:
            raise AssertionError("Missing committed source artifact")


def _admission(folder, count, supplement, *, crash):
    with closing(open_sources(folder)) as store:
        if crash:
            def kill_on_commit(statement):
                if statement.strip().upper() == "COMMIT" and len(store.documents) == count // 2 + 1:
                    os.kill(os.getpid(), signal.SIGKILL)

            store._registry.set_trace_callback(kill_on_commit)
        elif len(store.documents) != count // 2:
            raise AssertionError("Admission did not recover the exact committed prefix")
        digest = hashlib.sha256()
        corpus = hashlib.sha256()
        units = 0
        prior = tuple(store.documents.values())
        for number in range(count):
            doc = prior[number] if number < len(prior) else admit(store, number, count)
            if Path(doc.display_name).stem != f"JG{number:06d}":
                raise AssertionError("Source order changed during recovery")
            corpus.update(doc.display_name.encode() + b"\0" + bytes.fromhex(doc.digest))
            units += _checkpoint(digest, doc)
            if number + 1 == count // 2:
                prefix = dict(digest=digest.hexdigest(), committed=number + 1, units=units)
                if crash:
                    _receipt(folder, "admission_before_kill", **prefix)
                else:
                    before = json.loads(_receipt_path(folder, "admission_before_kill").read_text())
                    if any(before[key] != value for key, value in prefix.items()):
                        raise AssertionError("A previously committed source or unit changed")
                    _receipt(folder, "admission_after_kill", **prefix)
            if (number + 1) % 10_000 == 0:
                print("admitted", number + 1, "RSS MiB", _rss(), flush=True)
        _integrity(store)
        if crash or units < 5 * count or len(store.documents) != count:
            raise AssertionError("Missing admission crash or insufficient units")
        _receipt(folder, "admitted", count=count, units=units, lost_committed_units=0,
                 source_sha256=corpus.hexdigest(), media=Counter(d.media_type for d in store.documents.values()),
                 formats=Counter(Path(d.display_name).suffix for d in store.documents.values()))


def _index(folder):
    return ExactIndex(folder / INDEX_FILENAME)


def _build(folder, count, supplement, *, crash):
    with closing(open_sources(folder)) as store, closing(_index(folder)) as index:
        cut = count // 2
        if len(store.documents) != count:
            raise AssertionError("Incomplete source catalog")
        keys = iter(store.documents)
        if crash:
            committed = 0
            while committed < cut:
                batch = tuple(islice(keys, min(128, cut - committed)))
                committed += index.put_many(MATTER, (resolve(store, key) for key in batch))
            _receipt(folder, "index_before_kill", committed=committed)

            def interrupted_delta():
                for key in islice(keys, 16):
                    yield resolve(store, key)
                os.kill(os.getpid(), signal.SIGKILL)

            index.put_many(MATTER, interrupted_delta())
            raise AssertionError("Missed projection kill point")
        recovered = index.audit(MATTER)
        if recovered["documents"] != cut or recovered["corrupt"] or recovered["orphans"]:
            raise AssertionError(recovered)
        addresses = index.bindings(MATTER)
        if set(addresses) != set(islice(keys, cut)):
            raise AssertionError("Posting recovery skipped or published the wrong source")
        del addresses
        built = cut
        while batch := tuple(islice(keys, 128)):
            built += index.put_many(MATTER, (resolve(store, key) for key in batch))
            if built % 10240 < 128:
                print("indexed", built, "RSS MiB", _rss(), flush=True)
        if built != count:
            raise AssertionError("Unexpected rebuild size")
        _receipt(folder, "indexed", recovered=cut, rebuilt=count - cut, all_sources=built)


def _search(index, store, query, *, sensitive=False):
    return index.search(MATTER, query, authorize=lambda: True, resolve=lambda key: resolve(store, key),
                        case_sensitive=sensitive)


def _hybrid(index, store, question):
    # The deterministic fallback requires lexical overlap on *both* lanes.
    # Ask for the union of all its terms over the full matter. A truncation
    # invalidates the drill instead of silently restricting the hybrid pool.
    pool = _search(index, store, " OR ".join(question.split()))
    if pool["next"] or len(pool["hits"]) < 9:
        raise AssertionError("Missing hybrid distractors or incomplete candidate set")
    candidates = []
    for hit in pool["hits"]:
        key = hit["document_id"]
        doc = store.get(key)
        for position, unit in enumerate(doc.iter_parsed_units(), 1):
            candidates.append(Candidate(MATTER, key, f"{key}-{position}", doc.display_name,
                                        position, unit.text, source_version_id=doc.version_id,
                                        excerpt_digest=unit.excerpt_digest))
    backend = InMemoryHybridBackend(candidates)
    ranked = HybridRetriever(backend, DeterministicEmbeddingAdapter(), DeterministicReranker())
    result = ranked.search(MATTER, question)
    if backend.calls != [("lexical", MATTER), ("dense", MATTER)]:
        raise AssertionError("Both hybrid lanes must execute")
    return result


def _require_target(result, key):
    if result["total"] != 1 or result["hits"][0]["document_id"] != key or result["next"]:
        raise AssertionError(("Missed exact target", result["total"]))


def _reader(folder, targets, lane, started, finished, publication, report):
    """An independent interpreter and connection, with no inherited writer."""
    times, conflicts = [], 0
    first = last = None

    def fence():
        nonlocal conflicts
        conflicts += 1
        return publication

    try:
        with (closing(open_sources(folder, read_only=True)) as store, closing(_index(folder)) as index,
              store.source_changes.committed_reader() as source):
            started.wait()
            while not finished.is_set() or not times:
                probe, key = targets[(lane + len(times)) % len(targets)]
                start = time.perf_counter()
                result = index.search_stable(MATTER, probe.query, authorize=lambda: True, mutation_guard=fence,
                                             resolve=lambda k: projection(source(k)), case_sensitive=probe.exact_case)
                _require_target(result, key)
                if first is None:
                    first = result["generation"]
                last = result["generation"]
                times.append(_ms(start))
        report.send((times, conflicts, _rss(), (first, last)))
    except BaseException:
        started.abort()
        finished.set()
        raise
    finally:
        report.close()


def _delta(folder, store, writer, targets, count, supplement):
    context = multiprocessing.get_context("spawn")
    started = context.Barrier(3, timeout=300)
    finished = context.Event()
    publication = context.Lock()
    readers = []
    latencies, admission, verification, waiting, writing = [], [], [], [], []
    try:
        for lane in (0, 7):
            receive, send = context.Pipe(duplex=False)
            child = context.Process(target=_reader, args=(folder, targets, lane, started, finished, publication, send))
            child.start()
            send.close()
            readers.append((child, receive))
        started.wait()
        for number in range(count, count + supplement):
            if finished.is_set():
                raise AssertionError("Concurrent reader stopped")
            with store.mutation_guard():
                before = time.perf_counter()
                doc = admit(store, number, count)
                start = time.perf_counter()
                row = resolve(store, doc.document_id)
                ready = time.perf_counter()
                with publication:
                    acquired = time.perf_counter()
                    if not writer.put(MATTER, row):
                        raise AssertionError("Supplement was not indexed")
                end = time.perf_counter()
                latencies.append((end - start) * 1000)
                admission.append((start - before) * 1000)
                verification.append((ready - start) * 1000)
                waiting.append((acquired - ready) * 1000)
                writing.append((end - acquired) * 1000)
        finished.set()
        observed = [receive.recv() for _, receive in readers]
    finally:
        finished.set()
        for child, receive in readers:
            receive.close()
            child.join(60)
            if child.is_alive():
                child.kill()
                child.join()
    if any(child.exitcode != 0 for child, _ in readers):
        raise AssertionError("Concurrent reader failed")
    samples = [t for times, *_ in observed for t in times]
    generations = [interval for _, _, _, interval in observed]
    if supplement >= 1000 and any(first >= last for first, last in generations):
        raise AssertionError("A reader did not observe more than one committed generation")
    return dict(update=_timings(latencies), concurrent=_timings(samples),
                admission=_timings(admission), verification=_timings(verification),
                publication_wait=_timings(waiting), write_and_commit=_timings(writing),
                reader_counts=[len(times) for times, *_ in observed], reader_generations=generations,
                reader_rss_mib=[peak for _, _, peak, _ in observed],
                generation_retries=sum(n for _, n, _, _ in observed), timeouts=sum(t >= 5000 for t in samples))


def _measure(folder, count, supplement, *, crash):
    with closing(open_sources(folder)) as store, closing(_index(folder)) as index:
        keys = tuple(store.documents)
        targets = [(probe, keys[probe.number]) for probe in probes(count)]
        latencies = []
        initial = json.loads(_receipt_path(folder, "admitted").read_text())
        stored_only = {d.document_id: "unextracted" for d in store.documents.values()
                       if is_stored_load_file(d.origin, d.media_type, d.display_name)}
        if len(stored_only) != initial["formats"][".dat"]:
            raise AssertionError("Load-file accounting changed on restart")
        hybrid = 0
        for probe, key in targets:
            start = time.perf_counter()
            result = _search(index, store, probe.query, sensitive=probe.exact_case)
            latencies.append(_ms(start))
            _require_target(result, key)
            gaps = {gap["document_id"]: gap["reason"] for gap in result["gaps"]}
            if result["population"] != count or gaps != stored_only:
                raise AssertionError("Incomplete search coverage")
            ranked = _hybrid(index, store, probe.hybrid)
            if not ranked or ranked[0].document_id != key:
                raise AssertionError(("Missed hybrid target", probe.number))
            hybrid += 1
        _receipt(folder, "queries", exact=_timings(latencies), exact_recall=len(latencies), hybrid_top_1=hybrid,
                 samples_ms=[round(t, 3) for t in latencies])
        delta = _delta(folder, store, index, targets, count, supplement)
        _receipt(folder, "supplement", **delta)
        _integrity(store)
        audit = index.audit(MATTER, resolve=lambda key: resolve(store, key))
        admitted_units = sum(1 for d in store.documents.values() for _ in d.iter_parsed_units())
        if (audit["corrupt"] or audit["orphans"] or audit["documents"] != count + supplement
                or audit["units"] != admitted_units or admitted_units < initial["units"]):
            raise AssertionError(audit)
        for probe, key in targets:
            _require_target(_search(index, store, probe.query, sensitive=probe.exact_case), key)
        _receipt(folder, "audit", **audit, lost_units=0)


def run_drill(folder, *, count=100_000, delta=1_000):
    """Return observed integrity and performance in a fresh caller-owned directory.

    Any incomplete or corrupt rehearsal raises. Record every performance
    miss as failed, including on small machines and small rehearsals.
    """
    if count < PROBES * 5 or delta < 1 or any(folder.iterdir()):
        raise ValueError("Provide at least five records per query, a supplement, and a fresh directory")
    supplement = delta
    kills = {}
    start = time.perf_counter()
    context = multiprocessing.get_context("spawn")
    for action, crash in ((_admission, True), (_admission, False), (_build, True), (_build, False), (_measure, False)):
        child = context.Process(target=action, args=(folder, count, supplement), kwargs={"crash": crash})
        child.start()
        child.join()
        if child.exitcode != (-signal.SIGKILL if crash else 0):
            raise RuntimeError(f"{action.__name__} returned {child.exitcode}")
        if crash:
            kills["admission" if action is _admission else "index"] = child.exitcode
        child.close()
    records = {p.stem: json.loads(p.read_text()) for p in folder.glob("*.json")}
    peak = max(_rss(), round(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024, 2))
    q, updates = records["queries"], records["supplement"]
    peak = max(peak, *updates["reader_rss_mib"])
    passed = (q["exact"]["p95_ms"] < 100 and updates["concurrent"]["p95_ms"] < 100
              and updates["update"]["p95_ms"] < 25 and peak < 512
              and updates["concurrent"]["p100_ms"] < 5000 and q["exact"]["p100_ms"] < 5000
              and q["exact_recall"] == q["hybrid_top_1"] == PROBES)
    audit = records["audit"]
    summary = dict(kills=kills, documents=audit["documents"], units=audit["units"],
                   lost=audit["lost_units"], orphans=audit["orphans"], corrupt=audit["corrupt"],
                   exact_recall=q["exact_recall"], hybrid_recall=q["hybrid_top_1"],
                   concurrent_reads=updates["concurrent"]["n"], passed=passed,
                   peak_process_mib=peak, seconds=round(time.perf_counter() - start, 2),
                   exact_p95_ms=q["exact"]["p95_ms"], concurrent_p95_ms=updates["concurrent"]["p95_ms"],
                   update_p95_ms=updates["update"]["p95_ms"],
                   sigkill=len(kills), timeouts=updates["timeouts"] + sum(t >= 5000 for t in q["samples_ms"]),
                   synthetic=True, full_scale=count >= 100_000 and supplement >= 1000)
    _receipt(folder, "result", **summary)
    return summary
