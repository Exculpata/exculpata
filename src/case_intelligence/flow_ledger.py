"""Dated issuer holdings and ordered, same-currency transfers with replayable arithmetic."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass, replace
from datetime import date
from decimal import Decimal, localcontext
from hashlib import sha256
import json
import re
from typing import Mapping, Sequence

from .case_assistant_calculations import (
    AssistantToolError,
    CalculationInput,
    CalculationReceipt,
    SourceRef,
    collect_calc_premise_refs,
    run_calculation,
)
from .case_assistant_table_ops import format_exact_decimal_value
from .funds_models import ownership_bounds, reconcile_statements, trace_funds
from .solver_spans import checked_pages, table_rows

__all__ = [
    "disclosure_calculations", "graph_with_receipts", "ownership_bounds",
    "reconcile_flows", "reconcile_statements", "trace_funds",
]


def _quantity(raw):
    if not re.fullmatch(r"[0-9]{1,18}(?:\.[0-9]{1,18})?", raw):
        raise ValueError("Missing or redacted quantity.")
    return format_exact_decimal_value(Decimal(raw))


class _Receipts:
    def __init__(self, namespace):
        self.nodes: dict[str, CalculationReceipt] = {}
        self.namespace = namespace

    def compute(self, operation, *items):
        raw = [asdict(item) for item in items]
        precision = 12 if operation == "percent" else -1
        key = sha256(
            json.dumps(
                [operation, raw, precision], separators=(",", ":"), sort_keys=True
            ).encode()
        ).hexdigest()
        name = f"{self.namespace}flow-{key}"
        if name not in self.nodes:
            self.nodes[name] = run_calculation(
                operation, inputs=raw, receipt_id=name, precision=precision
            )
        return CalculationInput("derived", self.nodes[name].result, receipt_id=name)


@dataclass(frozen=True)
class _Ratio:
    """Keep exact numerator and denominator receipts until the final display division."""

    numerator: CalculationInput
    denominator: CalculationInput

    def product(self, other, dag):
        return _Ratio(
            dag.compute("multiply", self.numerator, other.numerator),
            dag.compute("multiply", self.denominator, other.denominator),
        )

    def add(self, other, dag):
        if self.denominator == other.denominator:
            return _Ratio(
                dag.compute("sum", self.numerator, other.numerator), self.denominator
            )
        cross_a = dag.compute("multiply", self.numerator, other.denominator)
        cross_b = dag.compute("multiply", other.numerator, self.denominator)
        return _Ratio(
            dag.compute("sum", cross_a, cross_b),
            dag.compute("multiply", self.denominator, other.denominator),
        )

    def percent(self, dag):
        if Decimal(self.numerator.value) > Decimal(self.denominator.value):
            raise AssistantToolError("Inspected positions exceed outstanding shares.")
        return dag.compute("percent", self.numerator, self.denominator)


def _date(value):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Expected ISO calendar date.")
    return date.fromisoformat(value)


def _transfers(rows, dag, gaps):
    seen, invalid = defaultdict(list), set()
    for row, ref in rows:
        key = row.get("transaction_id", "")
        try:
            sender, receiver = row.get("from_account"), row.get("to_account")
            currency = row.get("currency", "")
            if (
                not key
                or not sender
                or not receiver
                or ("currency" in row and not re.fullmatch("[A-Z]{3}", currency))
            ):
                raise ValueError("Incomplete key or currency.")
            amount = _quantity(row.get("amount", ""))
            if not Decimal(amount):
                raise ValueError("Not a positive transfer.")
            seen[key].append(
                ((_date(row.get("date", "")), sender, receiver, amount, currency), ref)
            )
        except ValueError:
            invalid.add(key)
            gaps.append(
                f"{ref.document_id} at {ref.location}: incomplete wire. Verify ID, date, amount and currency."
            )
    transfers = []
    for key, group in sorted(seen.items()):
        variants = {row for row, _ in group}
        if key in invalid or len(variants) != 1:
            invalid.add(key)
            gaps.append(
                f"Conflicting transfer confirmations in {group[0][1].document_id}. All variants excluded."
            )
            continue
        ((day, sender, receiver, amount, currency),) = variants
        if not currency:
            gaps.append("No currency column. Check the unlabeled cash entries separately.")
            continue
        refs = tuple(dict.fromkeys(ref for _, ref in group))
        token = sha256(key.encode()).hexdigest()
        receipt = dag.compute("sum", CalculationInput(f"wire {token}", amount, refs))
        transfers.append(
            dict(
                date=day.isoformat(),
                from_account=sender,
                to_account=receiver,
                amount=amount,
                currency=currency,
                transaction_id=key,
                receipt_id=receipt.receipt_id,
                refs=[asdict(ref) for ref in refs],
            )
        )
    transfers.sort(key=lambda t: (t["date"], t["transaction_id"]))
    return transfers, invalid - {""}


def _round_trips(transfers):
    """Find one dated witness for each closing wire. Same-day ordering is unknown."""
    outgoing = defaultdict(list)
    found = []
    for t in transfers:
        label = t["currency"], t["amount"]
        origin, target = t["to_account"], t["from_account"]
        # Traverse backward using strictly earlier dates. Reaching an account
        # at a later date dominates all earlier arrivals at that same account.
        stack = [(target, [t])]
        latest = {target: t["date"]}
        while stack:
            end, path = stack.pop()
            if end == origin and len(path) > 1:
                found.append(
                    dict(
                        currency=label[0],
                        amount=label[1],
                        transaction_ids=[w["transaction_id"] for w in path],
                        refs=[r for w in path for r in w["refs"]],
                    )
                )
                break
            for prior in outgoing[label, end]:
                start = prior["from_account"]
                if latest.get(start, "") < prior["date"] < path[0]["date"]:
                    latest[start] = prior["date"]
                    stack.append((start, [prior, *path]))
        outgoing[label, origin].append(t)
    return found


def _snapshot(rows, field, gaps, *, positive=False):
    present = [(row[field], ref) for row, ref in rows if row.get(field)]
    if not present:
        return False, None
    try:
        values = {_quantity(value) for value, _ in present}
        if len(values) != 1 or positive and "0" in values:
            raise ValueError("Inconsistent snapshot.")
    except ValueError:
        ref = present[0][1]
        gaps.append(
            f"{ref.document_id} at {ref.location}: redacted, invalid or conflicting {field}."
        )
        return True, None
    refs = tuple(dict.fromkeys(ref for _, ref in present))
    # Two owners can report equal amounts in the same source passage.
    # Bind the receipt to the dated stake without interpolating raw labels.
    keys = ["date", "issuer", "share_class"]
    if field in ("position", "unknown_pool"):
        keys.append("owner")
    identity = [rows[0][0][k] for k in keys]
    token = sha256(json.dumps(identity).encode()).hexdigest()
    return True, CalculationInput(f"{field} {token}", next(iter(values)), refs)


@dataclass(frozen=True)
class _Stake:
    position: CalculationInput | None
    pool: CalculationInput | None
    refs: tuple[SourceRef, ...]

    def bounds(self, outstanding, dag):
        lower = self.position.value if self.position else "0"
        cap = outstanding.value if outstanding else None
        if self.pool:
            limit = (
                dag.compute("sum", self.position, self.pool).value
                if self.position
                else self.pool.value
            )
        elif self.position:
            limit = lower
        else:
            limit = cap
        if cap and limit and Decimal(limit) > Decimal(cap):
            limit = cap
        return lower, limit


def _class_history(issuer, kind, dates, dag, gaps):
    members: dict[str, _Stake] = {}
    history = []
    latest = {}
    outstanding = prior_day = None
    for day, rows in sorted(dates.items()):
        if (
            prior_day
            and (day.year - prior_day.year) * 12 + day.month - prior_day.month > 1
        ):
            gaps.append(
                f"No monthly coverage between {prior_day} and {day}. New snapshots required."
            )
            members = {name: _Stake(None, None, s.refs) for name, s in members.items()}
            outstanding = None
        prior_day = day
        split, factor = _snapshot(rows, "split", gaps, positive=True)
        if split:
            if not members or not outstanding:
                gaps.append(f"{day}: no complete prior snapshot to validate a split.")

            def adjust(value, factor=factor):
                return (
                    dag.compute("multiply", value, factor) if value and factor else None
                )

            members = {
                name: replace(
                    s,
                    position=adjust(s.position),
                    pool=adjust(s.pool),
                    refs=tuple(dict.fromkeys([*s.refs, *(ref for _, ref in rows)])),
                )
                for name, s in members.items()
            }
            outstanding = adjust(outstanding)
        changed, denominator = _snapshot(rows, "outstanding", gaps, positive=True)
        if changed:
            outstanding = denominator
        denominator_refs = ()
        if outstanding:
            denominator_refs = outstanding.source_refs or collect_calc_premise_refs(
                [outstanding.receipt_id], dag.nodes
            )
        owners = defaultdict(list)
        for row, ref in rows:
            owners[row["owner"]].append((row, ref))
        for owner, entries in owners.items():
            stated, position = _snapshot(entries, "position", gaps)
            supplied, pool = _snapshot(entries, "unknown_pool", gaps)
            prior = members.get(owner, _Stake(None, None, ()))
            if not stated:
                position = prior.position
                if not supplied:
                    pool = prior.pool
            if supplied and pool is None:
                position = None
            refs = tuple(
                dict.fromkeys(
                    [*(prior.refs if not stated else ()), *(ref for _, ref in entries)]
                )
            )
            members[owner] = _Stake(position, pool, refs)
        total = sum(Decimal(s.position.value) for s in members.values() if s.position)
        excess = outstanding and total > Decimal(outstanding.value)
        if excess:
            gaps.append(
                f"{day}: class positions exceed outstanding shares. Verify all owners."
            )
        for owner, s in sorted(members.items()):
            lower, upper = s.bounds(outstanding, dag)
            ratio = display = None
            if not excess and s.position and outstanding and lower == upper:
                ratio = _Ratio(s.position, outstanding)
                display = ratio.percent(dag)
            else:
                gaps.append(
                    f"{day}: ownership unresolved. Inspect class figures and missing periods."
                )
            latest[owner] = ratio
            refs = tuple(dict.fromkeys([*s.refs, *denominator_refs, *(ref for _, ref in rows)]))
            history.append(
                dict(
                    date=day.isoformat(),
                    owner=owner,
                    issuer=issuer,
                    share_class=kind,
                    position=s.position.value if s.position else None,
                    outstanding=outstanding.value if outstanding else None,
                    min_possible=None if excess else lower,
                    max_possible=None if excess else upper,
                    percent=display.value if display else None,
                    receipt_id=display.receipt_id if display else "",
                    refs=[asdict(ref) for ref in refs],
                )
            )
    return history, latest


def _ownership(edges, classes, dag, gaps):
    # Dynamic programming avoids enumerating exponentially many holding paths.
    indegree = defaultdict(int)
    outgoing = defaultdict(list)
    for owner, issuer, kind in edges:
        outgoing[owner].append((issuer, kind))
        indegree[issuer] += 1
        indegree.setdefault(owner, 0)
    ready = sorted(k for k, v in indegree.items() if not v)
    ordered = []
    while ready:
        owner = ready.pop()
        ordered.append(owner)
        for issuer, _ in outgoing[owner]:
            indegree[issuer] -= 1
            if not indegree[issuer]:
                ready.append(issuer)
    if len(ordered) != len(indegree):
        gaps.append(
            "Ownership cycle. No transitive totals for the cycle or dependent issuers."
        )
    paths = defaultdict(dict)
    for owner in ordered:
        for issuer, kind in outgoing[owner]:
            if indegree[issuer]:
                continue
            direct = edges[owner, issuer, kind]
            sources = {owner: None, **paths[owner]}
            for root, prior in sources.items():
                try:
                    if root == owner:
                        via = direct
                    else:
                        via = prior.product(direct, dag) if prior and direct else None
                    if root in paths[issuer]:
                        existing = paths[issuer][root]
                        via = existing.add(via, dag) if existing and via else None
                    if len(classes[issuer]) != 1:
                        gaps.append(
                            "Multiple share classes. No issuer-wide percentage or pass-through assumed."
                        )
                        via = None
                    paths[issuer][root] = via
                except AssistantToolError:
                    gaps.append(
                        "Path arithmetic exceeds supported numeric precision. Verify the class positions."
                    )
                    paths[issuer][root] = None
    ownership = []
    for issuer, roots in sorted(paths.items()):
        for root, value in sorted(roots.items()):
            try:
                display = value.percent(dag) if value else None
            except AssistantToolError:
                gaps.append(
                    "Inconsistent or out-of-range aggregate. No total inferred."
                )
                display = None
            ownership.append(
                dict(
                    owner=root,
                    issuer=issuer,
                    percent=display.value if display else None,
                    receipt_id=display.receipt_id if display else "",
                )
            )
    return ownership


def graph_with_receipts(spans, *, namespace=""):
    pages = checked_pages(spans)
    dag = _Receipts(namespace)
    gaps, wires, groups = [], [], defaultdict(lambda: defaultdict(list))
    classes = defaultdict(set)
    for row, ref in table_rows(pages, {"date"}, gaps, alternative={"transaction_id"}):
        # A partial confirmation can still contradict a complete one by ID.
        if "transaction_id" in row and ("from_account" in row or "to_account" in row):
            wires.append((row, ref))
        if not {"date", "owner", "issuer", "share_class"}.issubset(row):
            continue
        try:
            day = _date(row["date"])
            issuer, kind = row["issuer"], row["share_class"]
            if not issuer or not kind or not row["owner"]:
                raise ValueError("No owner or class.")
        except ValueError:
            gaps.append(
                f"{ref.document_id} at {ref.location}: invalid issuer, class, owner or calendar date."
            )
            continue
        groups[issuer, kind][day].append((row, ref))
        classes[issuer].add(kind)
    transfers, invalid = _transfers(wires, dag, gaps)
    history, edges = [], {}
    with localcontext() as ctx:
        ctx.prec = 80
        for (issuer, kind), dates in sorted(groups.items()):
            entries, latest = _class_history(issuer, kind, dates, dag, gaps)
            history.extend(entries)
            edges.update(
                {(owner, issuer, kind): ratio for owner, ratio in latest.items()}
            )
        ownership = _ownership(edges, classes, dag, gaps)
    graph = dict(
        label="Cited working draft. Latest recorded class positions. Verify dates, identity and omissions.",
        transfers=transfers,
        cycles=_round_trips(transfers),
        holdings=history,
        ownership=ownership,
        gaps=list(dict.fromkeys(gaps)),
        receipts=[asdict(r) for r in dag.nodes.values()],
    )
    return graph, list(dag.nodes.values()), invalid


def reconcile_flows(spans: Sequence[Mapping[str, str]], *, compiled=False) -> dict:
    graph, _, _ = graph_with_receipts(spans)
    if not compiled and not graph["holdings"] and not graph["transfers"]:
        graph["gaps"].append("No complete issuer or wire table. Check source columns.")
    return graph


def disclosure_calculations(graph: Mapping) -> list[dict]:
    """Project only recomputed typed arithmetic and source dependencies for proof v2."""
    nodes = []
    for r in graph["receipts"]:
        inputs = []
        for item in r["inputs"]:
            source_ids = list(
                dict.fromkeys(ref["document_id"] for ref in item["source_refs"])
            )
            upstream = item["receipt_id"]
            if bool(upstream) == bool(source_ids):
                raise ValueError(
                    "Each input must link to originals or a prior receipt."
                )
            public = dict(id=upstream or source_ids[0], value=item["value"])
            if len(source_ids) > 1:
                public["refs"] = source_ids[1:]
            inputs.append(public)
        nodes.append(
            dict(
                kind="calculation",
                id=r["receipt_id"],
                operation=r["operation"],
                inputs=inputs,
                precision=r["precision"],
                result=r["result"],
            )
        )
    return nodes
