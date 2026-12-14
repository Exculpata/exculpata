"""Compile necessary conditions only. A predicate can admit extra rows.

Complements of approximate sets are unsafe. Negate only complete, padded,
folded literals. Leave other negative branches to byte verification.
Only parameters contain user input.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re

from .exact_search import And, Literal, Not, Or, Proximity
from .exact_terms import Field, canonical

# This padding contains no possible word character, including after case
# folding. It lets FTS compute a literal complement over its own row IDs.
UNIVERSE = "~^~"


def lookup(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Condition:
    sql: str
    args: tuple[str, ...]
    indexed: bool = False
    selector: str = ""

    @classmethod
    def by_rowid(cls, select, args):
        return cls("d.id IN (" + select + ")", args, True, select)


def _combine(parts, *, either=False, probe=None) -> Condition | None:
    children = list(dict.fromkeys(parts))
    if either and None in children:
        return None
    children = [part for part in children if part is not None]
    if not children:
        return None
    if len(children) == 1:
        return children[0]
    if probe is not None and not either:
        # For a conjunction, every hit must satisfy each operand. A rare
        # operand alone is sufficient for candidate selection. Evaluate
        # the entire plan on the verified source even when a key is unique.
        best = None
        count = 65
        for child in children:
            if child.selector and (size := probe(child, count)) < count:
                best, count = child, size
                if not count:
                    return child
        if best is not None:
            return best
    op = " OR " if either else " AND "
    return Condition("(" + op.join(item.sql for item in children) + ")",
                     tuple(arg for item in children for arg in item.args),
                     (all if either else any)(item.indexed for item in children))


def _field(node: Field) -> Condition | None:
    select = "SELECT doc FROM review_exact_field WHERE name=? AND "
    if node.bounds is not None:
        prefix, low, high = node.bounds
        select += "prefix_hash=? AND ordinal BETWEEN ? AND ?"
        args = (node.name, lookup(canonical(prefix)), str(low).zfill(64), str(high).zfill(64))
    elif "*" in node.value or "?" in node.value:
        return None
    else:
        select += "value_hash=?"
        args = (node.name, lookup(canonical(node.value)))
    if node.name == "bates":
        select += " UNION ALL SELECT doc FROM review_exact_field WHERE ordinal='interval'"
    return Condition.by_rowid(select, args)


def _fragments(node: Literal, sensitive: bool):
    phrase = " " + " ".join(node.words) + " "
    if sensitive and ("*" in phrase or "?" in phrase):
        # At a wildcard boundary NFC can combine a preceding letter with a
        # following mark. An ASCII fragment remains safe only on ASCII text.
        return ()
    return tuple(dict.fromkeys(part for part in re.split(r"[*?]+", canonical(phrase)) if len(part) >= 3))


def _fts(expression):
    return Condition.by_rowid("SELECT rowid FROM review_exact_grams WHERE review_exact_grams MATCH ?",
                              (expression,))


def condition(node, *, postgres: bool, sensitive: bool, attributes=None, probe=None) -> Condition | None:
    if isinstance(node, Not):
        inner = node.operand
        if isinstance(inner, Not):
            return condition(inner.operand, postgres=postgres, sensitive=sensitive, attributes=attributes, probe=probe)
        if not sensitive and isinstance(inner, Literal) and all(
                "*" not in word and "?" not in word for word in inner.words):
            part = condition(inner, postgres=postgres, sensitive=False)
            if part is not None:
                if not postgres:
                    return _fts('"' + UNIVERSE + '" NOT ' + part.args[0])
                return Condition("NOT (" + part.sql + ")", part.args)
        return None
    if isinstance(node, Field):
        if attributes and node.name in attributes:
            # Workspace roles, collections and produced Bates ranges change
            # without changing source bytes. Use the current authorized view.
            matched = [key for key, value in attributes[node.name].items()
                       if node.matches({node.name: value}, sensitive)]
            if not matched:
                return Condition("1=0", ())
            select = "SELECT json_array_elements_text(?::json)" if postgres else "SELECT value FROM json_each(?)"
            return Condition(f"d.document_id IN ({select})", (json.dumps(matched),))
        return _field(node)
    if isinstance(node, Literal):
        fragments = _fragments(node, sensitive)
        if not fragments:
            return None
        if postgres:
            return _combine(Condition("d.body LIKE ? ESCAPE '!'",
                                      ("%" + part.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%",))
                            for part in fragments)
        return _fts(" AND ".join('"' + fragment.replace('"', '""') + '"' for fragment in fragments))
    if isinstance(node, Proximity):
        children = (node.left, node.right)
    elif isinstance(node, (Or, And)):
        children = node.operands
    else:
        raise TypeError("Unknown exact-search expression")
    return _combine((condition(item, postgres=postgres, sensitive=sensitive, attributes=attributes, probe=probe)
                     for item in children),
                    either=isinstance(node, Or), probe=probe)
