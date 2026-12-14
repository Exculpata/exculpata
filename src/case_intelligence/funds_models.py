"""Conditional accounting models over ordered, cited premises. No inference of legal title."""
from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from datetime import date
from decimal import Context, Decimal, localcontext
from fractions import Fraction
from itertools import pairwise
import math
import re
import unicodedata


def _decimal(value, *, signed=False):
    pattern = r"[0-9]{1,24}(?:\.[0-9]{1,8})?"
    if not isinstance(value, str) or not re.fullmatch(("-?" if signed else "") + pattern, value):
        raise ValueError("An exact, bounded decimal string is required.")
    return Decimal(value)


def _digest(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("Missing original digest.")
    return value


def _location(row):
    if not isinstance(row, Mapping) or row.get("gaps") or row.get("gap"):
        raise ValueError("An unresolved source cannot supply a premise.")
    result = dict(sha256=_digest(row.get("sha256")), page=row.get("page", 1), row=row.get("row"))
    for key in ("page", "row"):
        if type(result[key]) is not int or not 1 <= result[key] <= 2**31 - 1:
            raise ValueError("Invalid source locator.")
    if "sheet" in row:
        result["sheet"] = _label(row["sheet"])
    if "bbox" in row:
        box = row["bbox"]
        if (not isinstance(box, (tuple, list)) or len(box) != 4
                or not all(type(n) in (float, int) and 0 <= n <= 1_000_000 and math.isfinite(n) for n in box)
                or box[0] >= box[2] or box[1] >= box[3]):
            raise ValueError("Invalid page region.")
        result["bbox"] = list(box)
    return result


def _sources(rows, maximum):
    seen = set()
    for index, item in enumerate(rows, 1):
        if index > maximum:
            raise ValueError("Split this analysis into smaller supported sets.")
        location = _location(item)
        key = (location["sha256"], location["page"], location.get("sheet"), location["row"])
        if key in seen:
            raise ValueError("A source row cannot be counted twice.")
        seen.add(key)
        yield item, location


def _text(number):
    return format(number, "f")


def trace_funds(events, *, model: str) -> dict:
    """Remove money from actual lots or apply the lowest intermediate balance rule."""
    choices = {
        "FIFO": "Withdrawals consume the earliest remaining deposits first.",
        "LIFO": "Withdrawals consume the most recent remaining deposits first.",
        "LIBR": "Withdrawals use unmarked funds first. Later unmarked deposits cannot replenish marked funds.",
    }
    if not isinstance(model, str) or model not in choices:
        raise ValueError("Unknown tracing rule.")
    balance = remaining = contributed = Decimal(0)
    lots, steps = deque(), []
    currency = None
    with localcontext(Context(prec=64)):
        for event, source in _sources(events, 100_000):
            unit = event.get("currency")
            if not isinstance(unit, str) or not re.fullmatch("[A-Z]{3}", unit) or currency and currency != unit:
                raise ValueError("One explicit currency is required.")
            currency = unit
            amount = _decimal(event.get("amount"), signed=True)
            marked = event.get("traced")
            if type(marked) is not bool or marked and amount <= 0:
                raise ValueError("Explicitly identify the marked deposits.")
            balance += amount
            if balance < 0 or "balance" in event and balance != _decimal(event["balance"], signed=True):
                raise ValueError("Overdraft or inconsistent running balance.")
            allocations = []
            if amount > 0:
                if marked:
                    remaining += amount
                    contributed += amount
                if model != "LIBR":
                    lots.append([len(steps) + 1, amount, marked])
            elif model == "LIBR":
                remaining = min(remaining, balance)
            else:
                need = -amount
                while need > 0:
                    lot = lots[0 if model == "FIFO" else -1]
                    used = min(lot[1], need)
                    need -= used
                    lot[1] -= used
                    if lot[2]:
                        remaining -= used
                    allocations.append(dict(deposit_step=lot[0], amount=_text(used)))
                    if not lot[1]:
                        if model == "FIFO":
                            lots.popleft()
                        else:
                            lots.pop()
            steps.append(dict(**source, amount=_text(amount), traced=marked, balance=_text(balance),
                              remaining=_text(remaining), spent_traced=_text(contributed - remaining),
                              allocations=allocations))
    if not steps:
        raise ValueError("An ordered ledger is required.")
    return dict(model=model, conditional=True, currency=currency, balance=_text(balance),
                remaining=_text(remaining), spent_traced=steps[-1]["spent_traced"], steps=steps,
                assumptions=["Supplied order, markings and complete ledger starting at zero, including opening funds.",
                             choices[model], "Conditional accounting only. Legal ownership is unresolved."])


def _label(value):
    if (not isinstance(value, str) or not 0 < len(value) <= 256 or value != value.strip()
            or any(unicodedata.category(c).startswith("C") for c in value)):
        raise ValueError("Unresolved label.")
    return value


def _outward(number, *, upper):
    scale = 10**12
    numerator = number.numerator * scale
    units = -(-numerator // number.denominator) if upper else numerator // number.denominator
    return f"{units // scale}.{units % scale:012d}"


def ownership_bounds(rows) -> dict:
    """Compute one directed chain. Keep rational endpoints until outward display rounding."""
    lower = upper = Fraction(1)
    path, sources, steps = set(), [], []
    previous = None
    for row, source in _sources(rows, 64):
        owner, issuer = _label(row.get("owner")), _label(row.get("issuer"))
        if previous is not None and previous != owner:
            raise ValueError("No explicit link between these positions.")
        path.add(unicodedata.normalize("NFKC", owner).casefold())
        if unicodedata.normalize("NFKC", issuer).casefold() in path:
            raise ValueError("Cyclic or ambiguous holding.")
        previous = issuer
        inputs = {key: row.get(key, "1" if key == "split" else "0")
                  for key in ("split", "issued", "options", "convertible", "other_rights", "unknown_pool")}
        redacted = row.get("shares") == "REDACTED"
        if redacted and "unknown_pool" not in row:
            raise ValueError("A redacted position requires an explicit ceiling.")
        owned = Fraction(_decimal("0" if redacted else row.get("shares")))
        base = Fraction(_decimal(row.get("outstanding")))
        split, issued, options, convert, other_rights, pool = (Fraction(_decimal(value)) for value in inputs.values())
        after = base * split + issued
        held = owned * split
        rights = options + convert
        if base <= 0 or split <= 0 or owned > base or held + pool > after:
            raise ValueError("Inconsistent outstanding shares or redaction ceiling.")
        low = held / (after + other_rights)
        high = (held + pool + rights) / (after + rights)
        lower *= low
        upper *= high
        steps.append(dict(owner=owner, issuer=issuer, shares=row["shares"], outstanding=row["outstanding"],
                          **inputs, source=source, lower=str(low), upper=str(high)))
        sources.append(source)
    if not sources:
        raise ValueError("A cited chain is required.")
    lower *= 100
    upper *= 100
    return dict(conditional=True, steps=steps, sources=sources, lower_percent=_outward(lower, upper=False),
                upper_percent=_outward(upper, upper=True), exact_lower_percent=str(lower),
                exact_upper_percent=str(upper), assumptions=[
                    "One explicit, acyclic ownership chain. No other classes, attribution or voting assumptions.",
                    "Split applies to existing shares. New issuance goes to others. The pool is already outstanding.",
                    "Stated options and convertibles are attributed to this holder; unstated third-party exercises would dilute below lower_percent.",
                    "The upper bound assigns the pool to this holder and exercises holder rights only; the lower bound assigns none and exercises all stated other_rights.",
                ])


def _boundary(book, side):
    marker = book["pages"][0 if side == "opening" else -1][side + "_at"]
    if not marker or _digest(marker.get("sha256")) != _digest(book.get("sha256")):
        raise ValueError("Unverified balance location.")
    return _location(marker)


def reconcile_statements(statements) -> dict:
    """Keep internal discontinuities and compare successive periods in supplied order."""
    books = list(statements)
    if not books:
        raise ValueError("Supply at least one statement.")
    gaps, boundaries = [], []
    for book in books:
        if not isinstance(book, Mapping) or not isinstance(book.get("gaps"), list):
            raise ValueError("A compiled statement is required.")
        _digest(book.get("sha256"))
        gaps.extend(book["gaps"])
        if book.get("balanced") is not True and not book["gaps"]:
            raise ValueError("Unverified statement without an explanation.")
    for left, right in pairwise(books):
        sources = [left["sha256"], right["sha256"]]
        issues = []
        if left["gaps"] or right["gaps"]:
            issues.append("unreconciled statement")
        if left["sha256"] == right["sha256"]:
            issues.append("duplicate statement")
        if not left.get("currency") or left.get("currency") != right.get("currency"):
            issues.append("currency differs")
        if not issues:
            previous, following = _boundary(left, "closing"), _boundary(right, "opening")
            boundary = dict(sources=sources, closing=left["closing"], opening=right["opening"],
                            closing_at=previous, opening_at=following)
            boundaries.append(boundary)
            if _decimal(left["closing"], signed=True) != _decimal(right["opening"], signed=True):
                issues.append("closing and opening differ")
            if left["entries"] and right["entries"]:
                if date.fromisoformat(left["entries"][-1]["date"]) > date.fromisoformat(right["entries"][0]["date"]):
                    issues.append("transaction dates out of sequence")
            if left.get("period_end") and right.get("period_start"):
                if (date.fromisoformat(right["period_start"]) - date.fromisoformat(left["period_end"])).days != 1:
                    issues.append("unverified period continuity")
        else:
            boundary = dict(sources=sources)
        if issues:
            gaps.append(dict(kind="accounting_discontinuity", reason=", ".join(issues), **boundary))
    return dict(balanced=not gaps, gaps=gaps, boundaries=boundaries, conditional=True,
                assumptions=["Same account in the supplied order. Unprinted period endpoints remain unknown."])
