"""Versioned exact-search grammar and document-level reference semantics.

This is independent of ranked answer retrieval. Callers must authorize and scope
documents before evaluating them; a query does not grant access to a population.
"""


from __future__ import annotations

from case_intelligence.legacy_names import (
    LEGACY_STEM,
)

from collections import deque
from dataclasses import dataclass, field
import re
import unicodedata
from typing import Callable, Iterable, Mapping

from .exact_terms import ASCII_WORDS, Field, canonical as _normalize_text, glob, words as indexed_words

GRAMMAR_VERSION = f"{LEGACY_STEM}-exact-v2"
INDEXED_GRAMMAR = "exact-v3"
SUPPORTED_GRAMMAR_VERSIONS = {f"{LEGACY_STEM}-exact-v1", GRAMMAR_VERSION, INDEXED_GRAMMAR}
TOKENIZER_VERSION = f"{LEGACY_STEM}-words-v1"
MAX_PROXIMITY_GAP = 100
MAX_QUERY_CHARS = 512
MAX_QUERY_TOKENS = 128
MAX_QUERY_DEPTH = 16
_PROXIMITY = re.compile(r"^(NEAR|BEFORE)/([0-9]+)$", re.I)
_ORDERED = re.compile(r"^(ONEAR)/([0-9]+)$", re.I)
_UNSUPPORTED_V1 = re.compile(r"^(?:NEAR|WITHIN|ADJ|W/\d+|PRE/\d+)(?:/\d+)?$", re.I)
_UNSUPPORTED = re.compile(r"^(?:NEAR|BEFORE|WITHIN|ADJ|W|PRE)(?:/.*)?$", re.I)


class QuerySyntaxError(ValueError):
    """Safe, content-free explanation with a zero-based source position."""

    def __init__(self, message: str, position: int) -> None:
        self.message = message
        self.position = position
        super().__init__(f"{message} (character {position + 1}).")


def tokenize_text(text: str, *, budget_check: Callable[[], None] | None = None) -> tuple[str, ...]:
    """NFC/casefold words; retain internal apostrophes and ASCII hyphens.

    Other punctuation separates words. No stemming or stop-word removal occurs.
    A phrase is consecutive tokens within one extracted unit, never across units.
    """
    normalized = _normalize_text(text)
    if normalized.isascii():
        if not normalized:
            return ()
        if budget_check is None or len(normalized) <= 4096:
            if budget_check is not None:
                budget_check()
            return tuple(ASCII_WORDS.findall(normalized))
        budget_check()
        result: list[str] = []
        for ordinal, match in enumerate(ASCII_WORDS.finditer(normalized), 1):
            result.append(match.group(0))
            if ordinal % 1024 == 0:
                budget_check()
        return tuple(result)
    words: list[str] = []
    word: list[str] = []
    for index, char in enumerate(normalized):
        if budget_check is not None and index % 4096 == 0:
            budget_check()
        attached_mark = bool(word) and unicodedata.category(char).startswith("M")
        internal_joiner = (bool(word) and char in "'-" and index + 1 < len(normalized)
                           and normalized[index + 1].isalnum())
        if char.isalnum() or attached_mark or internal_joiner:
            word.append(char)
        elif word:
            words.append("".join(word))
            word = []
    if word:
        words.append("".join(word))
    return tuple(words)


@dataclass(frozen=True)
class Literal:
    words: tuple[str, ...]
    phrase: bool = False


@dataclass(frozen=True)
class Proximity:
    left: Literal
    right: Literal
    gap: int
    ordered: bool = False


@dataclass(frozen=True)
class Not:
    operand: Expression


@dataclass(frozen=True)
class And:
    operands: tuple[Expression, ...]
    # Syntax provenance only: explicit and implicit AND have identical semantics.
    explicit: bool = field(default=False, compare=False)


@dataclass(frozen=True)
class Or:
    operands: tuple[Expression, ...]


Expression = Literal | Proximity | Not | And | Or | Field
Positional = Literal | Proximity


def _plan(node: Expression) -> dict[str, object]:
    if isinstance(node, Field):
        return {"operator": "field", "field": node.name, "value": node.value}
    if isinstance(node, Literal):
        return {"operator": "phrase" if node.phrase else "term", "words": list(node.words)}
    if isinstance(node, Proximity):
        return {"operator": "before" if node.ordered else "near", "max_intervening_words": node.gap,
                "left": _plan(node.left), "right": _plan(node.right), "boundary": "unit"}
    if isinstance(node, Not):
        return {"operator": "not", "operand": _plan(node.operand)}
    return {
        "operator": "and" if isinstance(node, And) else "or",
        "operands": [_plan(item) for item in node.operands],
    }


def _normalized(node: Expression, parent_precedence: int = 0) -> str:
    if isinstance(node, Field):
        value = node.value.replace("\\", "\\\\").replace('"', '\\"')
        return f'{node.name}:"{value}"'
    if isinstance(node, Literal):
        value = " ".join(node.words)
        return f'"{value}"' if node.phrase else value
    if isinstance(node, Proximity):
        return f"{_normalized(node.left)} {'BEFORE' if node.ordered else 'NEAR'}/{node.gap} {_normalized(node.right)}"
    if isinstance(node, Not):
        precedence = 3
        value = f"NOT {_normalized(node.operand, precedence)}"
    else:
        precedence = 2 if isinstance(node, And) else 1
        operator = " " if isinstance(node, And) else " OR "
        value = operator.join(_normalized(item, precedence) for item in node.operands)
    return f"({value})" if precedence < parent_precedence else value


@dataclass(frozen=True)
class ParsedQuery:
    original: str
    expression: Expression
    grammar_version: str = GRAMMAR_VERSION
    case_sensitive: bool = False

    @property
    def normalized(self) -> str:
        return _normalized(self.expression)

    def to_dict(self) -> dict[str, object]:
        """Serializable backend contract; this is not SQL or an executable query."""
        return {
            "grammar_version": self.grammar_version,
            "tokenizer_version": "words-v3" if self.grammar_version == INDEXED_GRAMMAR else TOKENIZER_VERSION,
            **({"case_sensitive": self.case_sensitive} if self.grammar_version == INDEXED_GRAMMAR else {}),
            "original": self.original,
            "normalized": self.normalized,
            "expression": _plan(self.expression),
        }

    def tokenize(self, value: str, *, budget_check=None) -> tuple[str, ...]:
        if self.grammar_version == INDEXED_GRAMMAR:
            return indexed_words(value, self.case_sensitive, budget_check=budget_check)
        return tokenize_text(value, budget_check=budget_check)

    def matches_units(self, units: Iterable[str], *, fields: Mapping | None = None, budget_check=None) -> bool:
        return self.explain_units(units, fields=fields, budget_check=budget_check) is not None

    def explain_units(self, units: Iterable[str], *, fields: Mapping | None = None,
                      budget_check=None) -> tuple[Positional, ...] | None:
        """Reference matching for one eligible, already-authorized document.

        AND/OR/NOT apply to the entire document. Positive term/phrase occurrences
        may be in different units, but an individual phrase cannot span units.
        Empty/unextracted documents never count as matches, including under NOT.
        """
        literals = set(self.positionals())
        found: set[Positional] = set()
        has_text = False
        for unit in units:
            tokens = self.tokenize(unit, budget_check=budget_check)
            if not tokens:
                continue
            has_text = True
            found.update(match_positionals(tokens, literals - found, budget_check=budget_check))

        return self.proof(found, fields or {}) if has_text else None

    def positionals(self) -> tuple[Positional, ...]:
        return tuple(node for node in self._leaves() if not isinstance(node, Field))

    def field_names(self) -> frozenset[str]:
        return frozenset(node.name for node in self._leaves() if isinstance(node, Field))

    def _leaves(self):
        def collect(node):
            if isinstance(node, (Literal, Proximity, Field)):
                yield node
            elif isinstance(node, Not):
                yield from collect(node.operand)
            elif isinstance(node, (And, Or)):
                for child in node.operands:
                    yield from collect(child)

        return tuple(dict.fromkeys(collect(self.expression)))

    def proof(self, found, fields: Mapping, *, all_branches=False) -> tuple[Positional, ...] | None:
        """Collect positive witnesses from satisfying Boolean branches only."""
        def witness(node: Expression, desired: bool = True) -> tuple[Positional, ...] | None:
            if isinstance(node, (Literal, Proximity)):
                return ((node,) if desired else ()) if (node in found) == desired else None
            if isinstance(node, Field):
                return () if node.matches(fields, self.case_sensitive) == desired else None
            if isinstance(node, Not):
                return witness(node.operand, not desired)
            # An AND is true only through every child; an OR is false only
            # through every child. The opposite cases need one satisfied branch.
            require_all = isinstance(node, And) == desired
            selected = []
            satisfied = False
            for child in node.operands:
                proof = witness(child, desired)
                if proof is None:
                    if require_all:
                        return None
                elif not require_all and not all_branches:
                    return proof
                else:
                    satisfied = True
                    selected.extend(proof)
            return tuple(dict.fromkeys(selected)) if require_all or satisfied else None

        return witness(self.expression)



def match_positionals(tokens: tuple[str, ...], nodes: Iterable[Positional], *, budget_check=None):
    """Match simple terms with one shared set; scan positions only when needed."""
    nodes = tuple(nodes)
    words = set(tokens) if any(isinstance(node, Literal) and len(node.words) == 1 for node in nodes) else None
    for node in nodes:
        if budget_check is not None:
            budget_check()
        if isinstance(node, Literal) and len(node.words) == 1 and not _wild(node):
            if node.words[0] in words:
                yield node
        elif next(matching_spans(tokens, node, budget_check=budget_check), None) is not None:
            yield node


def _wild(literal: Literal) -> bool:
    return any("*" in word or "?" in word for word in literal.words)


def _matches(literal: Literal, values: tuple[str, ...], wild: bool) -> bool:
    if not wild:
        return values == literal.words
    return all(glob(key, value) for key, value in zip(literal.words, values, strict=True))


def matching_spans(tokens: tuple[str, ...], node: Positional, *, budget_check=None, all_pairs=False):
    """Yield half-open token spans; proximity operands never overlap.

    A gap is the number of tokenizer words between the two full operand spans.
    Pairing uses sorted positions, avoiding a Cartesian product for repetition.
    """
    if isinstance(node, Literal):
        width = len(node.words)
        wild = _wild(node)
        for index in range(len(tokens) - width + 1):
            if budget_check is not None and index % 4096 == 0:
                budget_check()
            if _matches(node, tokens[index:index + width], wild):
                yield index, index + width
        return
    # Discover both orientations together. Advancing a separate occurrence
    # iterator can exhaust a large tail before an early reverse match is tried.
    # Only recent completed occurrences can qualify, keeping memory bounded by
    # the query's maximum operand width and gap rather than source length.
    widths = (len(node.left.words), len(node.right.words))
    wilds = (_wild(node.left), _wild(node.right))
    recent = (deque(), deque())
    for end in range(1, len(tokens) + 1):
        if budget_check is not None and (end - 1) % 4096 == 0:
            budget_check()
        found = tuple(end >= width and _matches(literal, tokens[end - width:end], wild)
                      for width, literal, wild in zip(widths, (node.left, node.right), wilds, strict=True))
        for spans in recent:
            while spans and spans[0][1] < end - max(widths) - node.gap:
                spans.popleft()
        for side in (1,) if node.ordered else (0, 1):
            if not found[side]:
                continue
            start = end - widths[side]
            for earlier in reversed(recent[1 - side]):
                if earlier[1] > start:
                    continue
                if start - earlier[1] > node.gap:
                    break
                yield earlier[0], end
                if not all_pairs:
                    break
        for side in (0, 1):
            if found[side]:
                recent[side].append((end - widths[side], end))



@dataclass(frozen=True)
class _Token:
    kind: str
    position: int
    literal: Literal | Field | None = None
    gap: int = 0
    ordered: bool = False
    raw_field: tuple[str, str] | None = None

    def compile_indexed(self, sensitive: bool):
        """Lex first, then interpret the preserved spelling under one case policy."""
        if self.raw_field is not None:
            try:
                predicate = Field.parse(*self.raw_field, sensitive)
            except ValueError as exc:
                raise QuerySyntaxError(str(exc), self.position) from None
            return _Token("literal", self.position, predicate)
        if not sensitive and isinstance(self.literal, Literal):
            folded = tuple(_normalize_text(word) for word in self.literal.words)
            return _Token("literal", self.position, Literal(folded, self.literal.phrase))
        return self


def _quoted(query: str, start: int) -> tuple[str, int]:
    index = start + 1
    value = []
    while index < len(query) and query[index] != '"':
        if query[index] == "\\":
            index += 1
            if index >= len(query) or query[index] not in {'"', "\\"}:
                raise QuerySyntaxError('Escape only a quote or backslash inside a phrase', index - 1)
        value.append(query[index])
        index += 1
    if index == len(query):
        raise QuerySyntaxError("Close the quoted phrase", start)
    index += 1
    if index < len(query) and not query[index].isspace() and query[index] not in "()":
        raise QuerySyntaxError("Separate the phrase from the next term", index)
    return "".join(value), index


def _lex(query: str, grammar_version: str) -> tuple[_Token, ...]:
    indexed = grammar_version == INDEXED_GRAMMAR
    first = grammar_version not in {GRAMMAR_VERSION, INDEXED_GRAMMAR}
    result: list[_Token] = []
    index = 0
    while index < len(query):
        if query[index].isspace():
            index += 1
            continue
        start = index
        char = query[index]
        if char in "()":
            result.append(_Token(char, start))
            index += 1
        elif char == '"':
            value, index = _quoted(query, start)
            words = indexed_words(value, True, patterns=True) if indexed else tokenize_text(value)
            if not words:
                raise QuerySyntaxError("A phrase needs at least one word", start)
            result.append(_Token("literal", start, Literal(words, phrase=True)))
        else:
            while index < len(query) and not query[index].isspace() and query[index] not in '()"':
                index += 1
            value = query[start:index]
            quoted = index < len(query) and query[index] == '"'
            if indexed and ":" in value:
                name, _, item = value.partition(":")
                if quoted and not item:
                    item, index = _quoted(query, index)
                elif quoted or ":" in item:
                    raise QuerySyntaxError("Use one field name followed by its value", start)
                result.append(_Token("literal", start, raw_field=(name, item)))
            elif quoted:
                raise QuerySyntaxError("Separate the term from the quoted phrase", index)
            elif value.upper() in {"AND", "OR", "NOT"}:
                result.append(_Token(value.upper(), start))
            elif proximity := _PROXIMITY.fullmatch(value) or (indexed and _ORDERED.fullmatch(value)):
                if first:
                    raise QuerySyntaxError(f"Proximity requires the {LEGACY_STEM}-exact-v2 grammar", start)
                gap = int(proximity[2])
                if gap > MAX_PROXIMITY_GAP:
                    raise QuerySyntaxError("Use a proximity distance from 0 to 100 intervening words", start)
                result.append(_Token("proximity", start, gap=gap, ordered=proximity[1].upper() != "NEAR"))
            else:
                unsupported = _UNSUPPORTED_V1 if first else _UNSUPPORTED
                if (unsupported.fullmatch(value) and not (indexed and value.lower() == "w")) or (
                        indexed and value.upper().split("/")[0] == "ONEAR"):
                    raise QuerySyntaxError("Use NEAR/n or BEFORE/n with 0 to 100 intervening words", start)
                if not indexed and any(mark in value for mark in "*?~:"):
                    raise QuerySyntaxError("Wildcards, fuzzy search, and field operators are not supported yet", start)
                normalized = _normalize_text(value, True) if indexed else _normalize_text(value)
                words = indexed_words(value, True, patterns=True) if indexed else tokenize_text(normalized)
                if words != (normalized,):
                    raise QuerySyntaxError("Use a word, a quoted phrase, or AND, OR, NOT and parentheses", start)
                result.append(_Token("literal", start, Literal(words)))
        if len(result) > MAX_QUERY_TOKENS:
            raise QuerySyntaxError("Use fewer terms and operators", start)
    return tuple(result)


class _Parser:
    def __init__(self, tokens: tuple[_Token, ...], end: int, indexed_case: bool | None = None) -> None:
        self.tokens = tokens if indexed_case is None else tuple(
            token.compile_indexed(indexed_case) for token in tokens)
        self.index = 0
        self.end = end

    @property
    def kind(self) -> str:
        return self.tokens[self.index].kind if self.index < len(self.tokens) else "end"

    @property
    def position(self) -> int:
        return self.tokens[self.index].position if self.index < len(self.tokens) else self.end

    def disjunction(self, depth: int = 0) -> Expression:
        nodes = [self.conjunction(depth)]
        while self.kind == "OR":
            self.index += 1
            nodes.append(self.conjunction(depth))
        return nodes[0] if len(nodes) == 1 else Or(tuple(nodes))

    def conjunction(self, depth: int) -> Expression:
        nodes = [self.unary(depth)]
        explicit = False
        while self.kind in {"AND", "NOT", "literal", "("}:
            if self.kind == "AND":
                explicit = True
                self.index += 1
            nodes.append(self.unary(depth))
        return nodes[0] if len(nodes) == 1 else And(tuple(nodes), explicit=explicit)

    def unary(self, depth: int) -> Expression:
        if depth > MAX_QUERY_DEPTH:
            raise QuerySyntaxError("Use fewer nested parentheses or NOT operators", self.position)
        if self.kind == "NOT":
            self.index += 1
            return Not(self.unary(depth + 1))
        if self.kind == "(":
            start = self.position
            self.index += 1
            node = self.disjunction(depth + 1)
            if self.kind != ")":
                raise QuerySyntaxError("Close the parenthesized expression", start)
            self.index += 1
            return node
        if self.kind == "literal":
            token = self.tokens[self.index]
            self.index += 1
            assert token.literal is not None
            if self.kind == "proximity":
                proximity = self.tokens[self.index]
                self.index += 1
                if self.kind != "literal":
                    raise QuerySyntaxError("Put a word or quoted phrase after the proximity operator", self.position)
                right = self.tokens[self.index].literal
                self.index += 1
                assert right is not None
                if self.kind == "proximity":
                    raise QuerySyntaxError("Use separate proximity pairs joined with AND or OR", self.position)
                if not isinstance(token.literal, Literal) or not isinstance(right, Literal):
                    raise QuerySyntaxError("Proximity requires two text terms or phrases", proximity.position)
                return Proximity(token.literal, right, proximity.gap, proximity.ordered)
            return token.literal
        raise QuerySyntaxError("Add a search term or phrase here", self.position)


def parse_indexed_query(query: str, *, case_sensitive: bool = False) -> ParsedQuery:
    return parse_query(query, grammar_version=INDEXED_GRAMMAR, case_sensitive=case_sensitive)


def parse_query(query: str, *, grammar_version: str = GRAMMAR_VERSION, case_sensitive=False) -> ParsedQuery:
    if type(case_sensitive) is not bool or (case_sensitive and grammar_version != INDEXED_GRAMMAR):
        raise QuerySyntaxError("Case matching requires a Boolean choice with exact-v3", 0)
    if grammar_version not in SUPPORTED_GRAMMAR_VERSIONS:
        raise QuerySyntaxError("Choose a supported exact-search grammar version", 0)
    if not isinstance(query, str):
        raise QuerySyntaxError("Enter a text query", 0)
    if len(query) > MAX_QUERY_CHARS:
        raise QuerySyntaxError(f"Keep the query within {MAX_QUERY_CHARS} characters", MAX_QUERY_CHARS)
    for index, char in enumerate(query):
        if unicodedata.category(char).startswith("C"):
            raise QuerySyntaxError("Remove control or hidden formatting characters", index)
    tokens = _lex(query, grammar_version)
    if not tokens:
        raise QuerySyntaxError("Enter a search term or phrase", 0)
    parser = _Parser(tokens, len(query), case_sensitive if grammar_version == INDEXED_GRAMMAR else None)
    expression = parser.disjunction()
    if parser.kind == "proximity":
        raise QuerySyntaxError("Proximity requires two words or quoted phrases", parser.position)
    if parser.kind != "end":
        raise QuerySyntaxError("Remove the unmatched closing parenthesis", parser.position)
    parsed = ParsedQuery(query, expression, grammar_version, case_sensitive)
    if len(parsed.normalized) > MAX_QUERY_CHARS:
        raise QuerySyntaxError(
            f"Keep the normalized query within {MAX_QUERY_CHARS} characters", len(query)
        )
    return parsed
