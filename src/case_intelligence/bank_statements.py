"""Reconcile only printed balances, with an explicit gap at each unverified premise."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Context, Decimal, localcontext
from itertools import groupby
import re

from .source_tables import Row, records

_HEADINGS = {
    "date": ("date", "value date", "transaction date", "posting date", "posted", "post date"),
    "description": ("description", "narrative", "details", "transaction details", "particulars", "memo"),
    "debit": ("debit", "debits", "dr", "withdrawal", "withdrawals", "paid out"),
    "credit": ("credit", "credits", "cr", "deposit", "deposits", "paid in"),
    "amount": ("amount", "transaction amount"),
    "direction": ("cr/dr", "dr/cr", "type"),
    "balance": ("balance", "running balance", "account balance"),
    "currency": ("currency", "ccy", "iso currency", "currency code"),
    "traced": ("traced", "marked deposit"),
}
_COLUMN = {text: key for key, options in _HEADINGS.items() for text in options}
_OPEN = {"opening balance", "beginning balance", "balance brought forward", "balance b/f", "previous balance"}
_CLOSE = {"closing balance", "ending balance", "balance carried forward", "balance c/f", "final balance"}
_PAGE = re.compile(r"(?i)\bpage\s+([0-9]{1,6})\s*(?:of|/)\s*([0-9]{1,6})\b")
_CASH = re.compile(r"([+-]?)([0-9]{1,24}|[0-9]{1,3}(?:,[0-9]{3}){1,7})(\.[0-9]{1,8})?")


def _key(text):
    return " ".join(text.casefold().strip(" :").split())


def _heading(row):
    names = [_COLUMN.get(_key(item)) for item in row.cells]
    if "balance" not in names or not {"debit", "credit", "amount"}.intersection(names):
        return None
    return names


def _cash(raw, direction=""):
    """Never strip an unrecognized character or guess the side of a damaged entry."""
    value = raw.upper().strip()
    explicit = set()
    if value.endswith(("DR", "CR")):
        explicit.add(value[-2:])
        value = value[:-2].strip()
    if value.startswith("(") and value.endswith(")"):
        explicit.add("DR")
        value = value[1:-1].strip()
        if value.startswith(("-", "+")):
            raise ValueError("ambiguous double sign")
    match = _CASH.fullmatch(value)
    if not match:
        raise ValueError("missing or damaged monetary value")
    if match[1]:
        explicit.add("DR" if match[1] == "-" else "CR")
    if direction:
        explicit.add(direction)
    if len(explicit) > 1 or not explicit <= {"DR", "CR"}:
        raise ValueError("conflicting debit and credit direction")
    number = Decimal(match[2].replace(",", "") + (match[3] or ""))
    return -number if "DR" in explicit else number


def _amount(values):
    money = [(name, values.get(name)) for name in ("debit", "credit", "amount") if values.get(name)]
    if len(money) != 1:
        raise ValueError("transaction requires exactly one amount")
    name, amount = money[0]
    side = {"debit": "DR", "credit": "CR"}.get(name, "")
    if "direction" in values:
        printed = values["direction"].upper()
        if printed not in ("DR", "CR") or side and side != printed:
            raise ValueError("unresolved debit or credit marker")
        side = printed
    return _cash(amount, side)


def _calendar(text):
    if not re.fullmatch(r"[0-9]{4}[-/][0-9]{2}[-/][0-9]{2}", text):
        raise ValueError("missing or ambiguous transaction date")
    try:
        return date.fromisoformat(text.replace("/", "-"))
    except ValueError as exc:
        raise ValueError("invalid transaction date") from exc


def _marked(values):
    if "traced" not in values:
        return None
    marker = {"yes": True, "no": False, "1": True, "0": False}.get(_key(values["traced"]))
    if marker is None:
        raise ValueError("unresolved deposit marking")
    return marker


def _sheets(rows):
    """CSV page breaks require a printed marker or another headed statement after closing."""
    number = 1
    for _, physical in groupby(rows, lambda row: row.page):
        block, closed = [], False
        for row in physical:
            text = " ".join(row.cells)
            marker = _PAGE.search(text)
            if not row.sheet and not row.box and block and closed:
                if _heading(row) or marker and (int(marker[1]) != number or sum(map(bool, row.cells)) > 1):
                    yield block
                    number += 1
                    block, closed = [], False
            block.append(row)
            if any(_key(cell) in _CLOSE for cell in row.cells):
                closed = True
        if block:
            yield block


def _money(value):
    return format(value, "f") if value is not None else None


@dataclass
class _Book:
    digest: str
    entries: list = field(default_factory=list)
    gaps: list = field(default_factory=list)
    pages: list = field(default_factory=list)
    currency: str = ""
    last_day: date | None = None
    printed_total: int | None = None

    def gap(self, row, reason, **details):
        self.gaps.append(dict(kind="accounting_discontinuity", reason=reason,
                              **row.locator(self.digest, page=len(self.pages) + 1), **details))

    def _compare(self, row, reason, expected, observed):
        if expected != observed:
            self.gap(row, reason, expected=_money(expected), observed=_money(observed))

    def _currency(self, values):
        currency = values.get("currency", "")
        if not re.fullmatch(r"[A-Z]{3}", currency):
            raise ValueError("missing or damaged currency")
        if self.currency and self.currency != currency:
            raise ValueError("currency differs from the preceding balance")
        self.currency = currency

    def _page_label(self, row, marker):
        page, total = int(marker[1]), int(marker[2])
        if (page != len(self.pages) + 1 or page > total
                or self.printed_total is not None and self.printed_total != total):
            self.gap(row, "page order or printed page count differs")
        if self.printed_total is None:
            self.printed_total = total

    def read(self, rows):
        page = len(self.pages) + 1
        columns = None
        opening = closing = prior = None
        opening_at = closing_at = continuation = None
        start = end = opening_traced = None
        credits = debits = Decimal(0)
        printed = False
        for row in rows:
            if row.issue:
                self.gap(row, row.issue)
                continuation = None
                continue
            if not any(row.cells):
                continue
            location = row.locator(self.digest, page=page)
            names = _heading(row)
            if names is not None:
                active = [key for key in names if key]
                if (len(set(active)) != len(active) or not {"date", "description", "currency"} <= set(active)
                        or "amount" not in active and not {"debit", "credit"} <= set(active)):
                    self.gap(row, "missing or duplicate statement columns")
                    columns = None
                else:
                    if columns and names != columns:
                        self.gap(row, "columns changed within the page")
                    columns = names
                continuation = None
                continue
            marker = _PAGE.search(" ".join(row.cells))
            if marker and (not columns or closing is not None or sum(map(bool, row.cells)) == 1):
                self._page_label(row, marker)
                printed = True
                continuation = None
                continue
            if not columns:
                if any(_key(cell) in _OPEN | _CLOSE or re.match(r"^\d{4}[-/]\d", cell) for cell in row.cells):
                    self.gap(row, "statement row before readable headings")
                continue
            values = {name: row.cells[i] if i < len(row.cells) else "" for i, name in enumerate(columns) if name}
            description = values["description"]
            label = _key(description)
            try:
                if any(row.cells[len(columns):]):
                    raise ValueError("extra cells outside statement columns")
                if closing is not None:
                    raise ValueError("unexpected content after closing balance")
                if description and sum(map(bool, row.cells)) == 1 and label not in _OPEN | _CLOSE:
                    if continuation is None:
                        raise ValueError("unattached continuation")
                    continuation["description"] += " " + description
                    continuation["continuations"].append(location)
                    continue
                continuation = None
                self._currency(values)
                reported = _cash(values["balance"])
                if label in _OPEN | _CLOSE:
                    if any(values.get(key) for key in ("debit", "credit", "amount", "direction")):
                        raise ValueError("amount present on a balance marker")
                    day = _calendar(values["date"]) if values["date"] else None
                    if label in _OPEN:
                        if opening is not None or prior is not None:
                            raise ValueError("duplicate or late opening balance")
                        opening, opening_at = reported, location
                        start, opening_traced = day, _marked(values)
                        if day and self.last_day and day < self.last_day:
                            self.gap(row, "page opens before preceding transaction")
                        if self.pages:
                            previous = self.pages[-1]
                            if previous["closing"] is None:
                                raise ValueError("preceding page has no reliable closing balance")
                            self._compare(row, "page boundary mismatch", Decimal(previous["closing"]), reported)
                    else:
                        closing, closing_at = reported, location
                        end = day
                        if day and ((start and day < start) or (self.last_day and self.last_day > day)):
                            self.gap(row, "page closes before a reported date")
                        if opening is None:
                            raise ValueError("missing opening balance")
                        self._compare(row, "page does not conserve funds", opening + credits - debits, closing)
                        self._compare(row, "closing differs from last printed balance", prior, closing)
                else:
                    if opening is None:
                        raise ValueError("transaction before opening balance")
                    day = _calendar(values["date"])
                    if (self.last_day and day < self.last_day) or (start and day < start):
                        self.gap(row, "transaction dates out of sequence")
                    self.last_day = day
                    amount = _amount(values)
                    traced = _marked(values)
                    if traced and amount <= 0:
                        raise ValueError("only a deposit may be marked")
                    if amount < 0:
                        debits -= amount
                    else:
                        credits += amount
                    if prior is not None:
                        self._compare(row, "running balance mismatch", prior + amount, reported)
                    continuation = dict(**location, amount=_money(amount), currency=values["currency"],
                                        date=day.isoformat(), description=description, balance=_money(reported),
                                        traced=traced, continuations=[])
                    self.entries.append(continuation)
                prior = reported
            except ValueError as exc:
                self.gap(row, str(exc))
                continuation = prior = None
        if not columns:
            self.gap(rows[0], "no readable headings on statement page")
        if opening is None:
            self.gap(rows[0], "opening balance not verified")
        if closing is None:
            self.gap(rows[-1], "closing balance not verified")
        if self.printed_total and not printed:
            self.gap(rows[0], "printed page number missing")
        self.pages.append(dict(page=page, sha256=self.digest, opening=_money(opening), closing=_money(closing),
                               opening_traced=opening_traced, period_start=start.isoformat() if start else None,
                               period_end=end.isoformat() if end else None,
                               opening_at=opening_at, closing_at=closing_at, debits=_money(debits),
                               credits=_money(credits), currency=self.currency, numbered=printed))

    def result(self):
        if self.printed_total is not None and (len(self.pages) != self.printed_total
                                               or not all(p["numbered"] for p in self.pages)):
            last = self.pages[-1]
            where = last["closing_at"] or {"page": last["page"], "row": 1, "sha256": self.digest}
            self.gaps.append(dict(kind="accounting_discontinuity", reason="incomplete page inventory", **where))
        return dict(sha256=self.digest, balanced=not self.gaps, gaps=self.gaps, entries=self.entries,
                    period_start=self.pages[0]["period_start"], period_end=self.pages[-1]["period_end"],
                    pages=self.pages, currency=self.currency, opening=self.pages[0]["opening"],
                    closing=self.pages[-1]["closing"])


def statement(rows: list[Row], digest: str):
    if not any(_heading(row) for row in rows):
        return None
    with localcontext(Context(prec=64)):
        book = _Book(digest)
        for page in _sheets(rows):
            book.read(page)
        return book.result()


def interests(rows, digest):
    """One explicitly ordered chain, with an outstanding share count per issuer."""
    required = {"owner", "issuer", "shares", "outstanding"}
    parsed = records(rows, digest, required=required, aliases={
        "convertibles": "convertible", "new_shares": "issued", "outstanding_shares": "outstanding",
        "third_party_rights": "other_rights", "other_options": "other_rights", "dilutive_rights": "other_rights",
    })
    if parsed is None:
        return None
    data, gaps = parsed
    supported = required | {"issued", "split", "unknown_pool", "options", "convertible", "other_rights"}
    holdings = [dict(**{k: record[k] for k in supported.intersection(record)}, **where)
                for record, where in data]
    return dict(sha256=digest, holdings=holdings, gaps=gaps)
