"""Public load-file parsers and cross-checks of explicitly declared DAT families."""
from __future__ import annotations

from collections import Counter, defaultdict
from hashlib import sha256
from itertools import pairwise
import os
from pathlib import Path
import re
import stat
import unicodedata

from .source_admission import LoadFileAdmissionError, validate_load_file
from .source_image_load_files.delimited import (
    DAT_INTAKE_ROLES, DAT_TEXT_HEADER_KEYS, DatRow, FieldProfile, Finding, LoadFileError, LoadFileLine,
    OptPage, RecordEvent, _encoding as _encoding, iter_load_file_lines, parse_dat, parse_opt, propose_field_map,
    resolve_volume_path,
)
from .source_image_load_files.dii import parse_dii
from .source_image_load_files.lfp import parse_lfp
from .source_load_file_qc import family_diagnostics, family_order_key, family_pair_diagnostics, family_record

__all__ = [
    "DAT_INTAKE_ROLES", "DAT_TEXT_HEADER_KEYS", "DatRow", "FieldProfile", "Finding", "LoadFileError",
    "LoadFileLine", "OptPage", "RecordEvent", "iter_load_file_lines", "parse_dat", "parse_opt",
    "production_families", "propose_field_map", "resolve_volume_path", "unverified_family_rows",
]

_MAX_LOAD = 16 * 1024**2
_MAX_ROWS = 25_000


def _bounded_digest(source):
    digest, size = sha256(), 0
    while block := source.read(min(1024 * 1024, _MAX_LOAD + 1 - size)):
        size += len(block)
        if size > _MAX_LOAD:
            raise ValueError("load_size_or_type")
        digest.update(block)
    return digest.hexdigest()


def _digest(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(descriptor, "rb") as source:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= _MAX_LOAD:
            raise ValueError("load_size_or_type")
        digest = _bounded_digest(source)
        after = os.fstat(descriptor)
        if (info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (
                after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError("changed_file")
        return digest


def _reference(value):
    return bool(value and len(value) <= 2048 and ":" not in value
                and not any(unicodedata.category(c) in ("Cc", "Cf") for c in value)
                and all(part not in ("", ".", "..") and part.rstrip(" .") == part
                        for part in re.split(r"[/\\]", value)))


def _roles(headers, field_map):
    result = {}
    for i, header in enumerate(headers):
        normalized = re.sub("[ _-]", "", header.upper())
        role = (field_map.get(header) if field_map is not None
                else propose_field_map([normalized]).get(normalized))
        if role in DAT_INTAKE_ROLES:
            if role in result:
                raise ValueError("ambiguous_header")
            result[role] = i
    required = {"begin_bates", "end_bates", "begin_attachment", "end_attachment"}
    if not required.issubset(result):
        raise ValueError("family_columns_missing")
    return result


def _dat_members(path, gap, field_map):
    members, roles = [], None
    for row in parse_dat(path):
        if len(members) >= _MAX_ROWS:
            raise ValueError("dat_row_budget")
        if roles is None:
            roles = _roles(row.headers, field_map)
        fields = {role: row.values[index] for role, index in roles.items()}
        invalid = any(fields.get(k) and not _reference(fields[k]) for k in ("native_path", "text_path"))
        record = family_record(fields)
        reasons = list(record.diagnostics)
        if invalid:
            reasons.append("unsafe_member_reference")
        if not record.bounds:
            reasons.append("unresolved_document_range")
        for reason in reasons:
            gap(reason, row.line)
        members.append((record, dict(row=row.line, begin_bates=record.begin_bates, end_bates=record.end_bates,
                                      native_path=fields.get("native_path", ""), text_path=fields.get("text_path", "")),
                        bool(reasons)))
    return members


def _index_groups(path, kind, gap):
    groups = defaultdict(list)
    records = 0
    if kind == "dii":
        references = defaultdict(list)

        def observe(ordinal, directory, name):
            nonlocal records
            records += 1
            if records > _MAX_ROWS:
                raise ValueError("image_row_budget")
            references[ordinal].append((directory + "/" if directory else "") + name)

        for item in parse_dii(path, findings=[], on_image_name=observe):
            if item.ordinal > _MAX_ROWS:
                raise ValueError("index_row_budget")
            for issue in item.diagnostics:
                gap(issue, item.line)
            groups[item.begin_bates].append(dict(index_rows=[item.line], page_labels=[],
                paths=references.pop(item.ordinal, []), declared=item.page_count,
                image_count=item.observed_image_entries, invalid=bool(item.diagnostics)))
        return groups

    parser = parse_opt if kind == "opt" else parse_lfp
    group = None
    for item in parser(path):
        records += 1
        if records > _MAX_ROWS:
            raise ValueError("image_row_budget")
        key, _, reference, start, _, _, count = item.values
        if start == "Y":
            group = dict(index_rows=[], page_labels=[], paths=[], declared=count, image_count=0, invalid=False)
            groups[key].append(group)
        elif start or count or group is None:
            gap("invalid_document_boundary", item.line)
            if group is not None:
                group["invalid"] = True
            group = None
            continue
        group["index_rows"].append(item.line)
        group["page_labels"].append(key)
        group["paths"].append(reference)
        group["image_count"] += 1
    return groups


def _check_index(record, member, matches, dat_gap, index_gap):
    if len(matches) != 1 or not record.bounds:
        dat_gap("missing_or_ambiguous_index_document", member["row"])
        return False
    index = matches[0]
    first = index["index_rows"][0]
    _, begin, end = record.bounds
    issue = index["invalid"]
    count = index["image_count"]
    declared = index["declared"]
    if (not count or count != end - begin + 1 or len(index["paths"]) != count
            or declared and (not re.fullmatch("[0-9]{1,9}", declared) or int(declared) != count)):
        index_gap("page_count_mismatch", first)
        issue = True
    if any(not _reference(path) for path in index["paths"]):
        index_gap("unsafe_image_reference", first)
        issue = True
    for n, label in enumerate(index["page_labels"]):
        actual = family_record({"begin_bates": label, "end_bates": label})
        if (actual.bounds != (record.bounds[0], begin + n, begin + n)
                or n == count - 1 and label != record.end_bates):
            index_gap("inconsistent_page_label", index["index_rows"][n])
            issue = True
    member.update(index_rows=index["index_rows"], page_labels=index["page_labels"], image_count=count,
                  image_paths=index["paths"])
    return not issue


def _join(rows, index, dat_gap, index_gap, identity):
    starts = Counter(record.begin_bates for record, _, _ in rows)
    for label, matches in index.items():
        if starts[label] != 1:
            for match in matches:
                index_gap("index_document_not_unique_in_dat", match["index_rows"][0])
    grouped = defaultdict(list)
    invalid = set()
    for record, member, bad in rows:
        if not record.declared:
            continue
        key = record.begin_attachment, record.end_attachment
        grouped[key].append((record, member))
        if bad or not _check_index(record, member, index[record.begin_bates], dat_gap, index_gap):
            invalid.add(key)
        if starts[record.begin_bates] != 1:
            dat_gap("duplicate_begin_document", member["row"])
            invalid.add(key)

    # A blank attachment field does not give a separate document permission
    # to reuse a page inside a declared member. Track the rightmost end of
    # every document, including rows without any relationship.
    active = None
    for record, member, _ in sorted((row for row in rows if row[0].bounds), key=lambda row: row[0].bounds):
        bounds = record.bounds
        if active and active[0].bounds[0] == bounds[0] and active[0].bounds[2] >= bounds[1]:
            for item, reference in (active, (record, member)):
                dat_gap("document_range_overlap", reference["row"])
                if item.declared:
                    key = item.begin_attachment, item.end_attachment
                    invalid.add(key)
                    if reference["row"] != grouped[key][0][1]["row"]:
                        dat_gap("family_overlap", grouped[key][0][1]["row"])
        if active is None or active[0].bounds[0] != bounds[0] or active[0].bounds[2] < bounds[2]:
            active = record, member

    # A sorted interval sweep detects overlap without expanding a Bates span.
    intervals = [(r.attachment_bounds, key, r, m) for key, group in grouped.items()
                 for r, m in group[:1] if r.attachment_bounds]
    active = None
    for bounds, key, record, member in sorted(intervals):
        if active is not None and family_pair_diagnostics(record, active[2]):
            invalid.update((key, active[1]))
            dat_gap("family_overlap", member["row"])
            dat_gap("family_overlap", active[3]["row"])
        if active is None or active[0][0] != bounds[0] or active[0][2] < bounds[2]:
            active = bounds, key, record, member

    families = []
    for key, group in grouped.items():
        if key in invalid:
            continue
        first, last = key
        group.sort(key=lambda item: family_order_key(item[0], ordinal=item[1]["row"]))
        members = [m for _, m in group]
        reasons = family_diagnostics(group[0][0],
            parent_count=sum(r.begin_bates == first for r, _ in group),
            terminal_count=sum(r.end_bates == last for r, _ in group))
        if any(left[0].bounds[2] + 1 != right[0].bounds[1] for left, right in pairwise(group)):
            reasons += ("nonconsecutive_or_overlapping_members",)
        if reasons:
            for reason in reasons:
                dat_gap(reason, members[0]["row"])
            continue
        families.append(dict(parent=first, end_attachment=last,
            children=[m["begin_bates"] for m in members[1:]], rows=[m["row"] for m in members],
            members=members, **identity))
    return families


def unverified_family_rows(path, *, field_map=None):
    """Identify explicit declarations even when a unique companion is missing."""
    def read(bound, suffix):
        records, roles = [], None
        for row in parse_dat(bound):
            if roles is None:
                try:
                    roles = _roles(row.headers, field_map)
                except ValueError as exc:
                    if str(exc) == "family_columns_missing":
                        return []
                    raise
            if row.values[roles["begin_attachment"]] or row.values[roles["end_attachment"]]:
                records.append(row.line)
            if len(records) > _MAX_ROWS:
                raise ValueError("dat_row_budget")
        return records

    return validate_load_file(path, suffix=".dat", read_validated=read)


def production_families(dat, index, *, index_format=None, field_map=None):
    """Reconcile two descriptor-bound originals. Member paths are inert data."""
    dat, index = Path(dat), Path(index)
    kind = (index_format or index.suffix).lower().lstrip(".")
    if kind not in ("opt", "lfp", "dii"):
        raise ValueError("Unsupported image index")
    gaps, families = [], []
    identity = dict(index_format=kind)

    def read(path, fmt, parser):
        digest = _digest(path)
        identity["dat_sha256" if fmt == "dat" else "index_sha256"] = digest

        def gap(reason, row):
            gaps.append(dict(reason=reason, row=row or 1, sha256=digest, format=fmt))

        def parse(bound, suffix):
            with bound.open("rb") as file:
                if _bounded_digest(file) != digest:
                    raise ValueError("changed_file")
            return parser(bound, gap)

        try:
            records = validate_load_file(path, suffix="." + fmt, read_validated=parse)
        except (LoadFileAdmissionError, LoadFileError) as exc:
            gap(exc.code, exc.line)
            records = None
        except ValueError as exc:
            gap(str(exc), 1)
            records = None
        return records, gap

    rows, dat_gap = read(dat, "dat", lambda path, gap: _dat_members(path, gap, field_map))
    images, index_gap = read(index, kind, lambda path, gap: _index_groups(path, kind, gap))
    if rows is not None and images is not None:
        families = _join(rows, images, dat_gap, index_gap, identity)
    if identity["dat_sha256"] != _digest(dat) or identity["index_sha256"] != _digest(index):
        raise ValueError("Production changed during family review")
    return dict(families=families, gaps=gaps, **identity,
                status="partial" if gaps else "verified" if families else "not_declared")
