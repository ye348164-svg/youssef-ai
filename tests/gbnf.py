"""A small GBNF interpreter, used by the tests to check a grammar without a model.

The grammar tests need to ask two questions: does this grammar admit this text,
and does it refuse that one. A model cannot answer either reliably (it can only
show what it happened to sample), so the answer is computed here: the grammar is
parsed into rules and the text is matched against them exactly.

The subset covered is the subset ``app.agent.grammar`` emits, which is also the
subset llama.cpp documents: literals, character classes with ranges and
negation, groups, alternation, the ``*`` ``+`` ``?`` postfixes, and rule
references. Anything else raises, rather than being silently treated as
permissive: a matcher that says "yes" to what it does not understand would make
every test that uses it worthless.
"""

from __future__ import annotations

import sys

# Matching a long string recurses through nested rules; the plans here are small
# but a deeply nested value should fail as a mismatch, not as a RecursionError.
if sys.getrecursionlimit() < 20000:
    sys.setrecursionlimit(20000)


class GrammarSyntaxError(ValueError):
    """The grammar is not in the subset this interpreter understands."""


# ------------------------------------------------------------------- tokenizing
_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", '"': '"', "[": "[", "]": "]", "-": "-"}


def _read_escape(text: str, index: int) -> tuple[str, int]:
    """Decode one escape sequence starting at ``index`` (the character after the backslash)."""
    if index >= len(text):
        raise GrammarSyntaxError("a backslash at the end of the grammar")
    character = text[index]
    if character in _ESCAPES:
        return _ESCAPES[character], index + 1
    if character == "x":
        return chr(int(text[index + 1 : index + 3], 16)), index + 3
    if character == "u":
        return chr(int(text[index + 1 : index + 5], 16)), index + 5
    raise GrammarSyntaxError(f"unknown escape \\{character}")


def _read_literal(text: str, index: int) -> tuple[str, int]:
    """Read a ``"..."`` literal. ``index`` points at the opening quote."""
    index += 1
    out = []
    while index < len(text):
        character = text[index]
        if character == '"':
            return "".join(out), index + 1
        if character == "\\":
            decoded, index = _read_escape(text, index + 1)
            out.append(decoded)
            continue
        out.append(character)
        index += 1
    raise GrammarSyntaxError("unterminated literal")


def _read_class(text: str, index: int) -> tuple[tuple[bool, tuple], int]:
    """Read a ``[...]`` character class. ``index`` points at the opening bracket."""
    index += 1
    negated = False
    if index < len(text) and text[index] == "^":
        negated = True
        index += 1
    ranges: list[tuple[str, str]] = []
    while index < len(text):
        character = text[index]
        if character == "]":
            return (negated, tuple(ranges)), index + 1
        if character == "\\":
            low, index = _read_escape(text, index + 1)
        else:
            low = character
            index += 1
        if index + 1 < len(text) and text[index] == "-" and text[index + 1] != "]":
            index += 1
            if text[index] == "\\":
                high, index = _read_escape(text, index + 1)
            else:
                high = text[index]
                index += 1
            ranges.append((low, high))
        else:
            ranges.append((low, low))
    raise GrammarSyntaxError("unterminated character class")


def _tokenize(text: str) -> list[tuple[str, object]]:
    tokens: list[tuple[str, object]] = []
    index = 0
    while index < len(text):
        character = text[index]
        if character in " \t\r\n":
            index += 1
            continue
        if character == "#":
            while index < len(text) and text[index] != "\n":
                index += 1
            continue
        if text.startswith("::=", index):
            tokens.append(("ASSIGN", "::="))
            index += 3
            continue
        if character == '"':
            value, index = _read_literal(text, index)
            tokens.append(("LITERAL", value))
            continue
        if character == "[":
            value, index = _read_class(text, index)
            tokens.append(("CLASS", value))
            continue
        if character in "|()*+?":
            tokens.append((character, character))
            index += 1
            continue
        if character.isalnum() or character in "-_":
            start = index
            while index < len(text) and (text[index].isalnum() or text[index] in "-_"):
                index += 1
            tokens.append(("NAME", text[start:index]))
            continue
        raise GrammarSyntaxError(f"unexpected character {character!r} at {index}")
    return tokens


# --------------------------------------------------------------------- parsing
# An item is one of:
#   ("literal", text) | ("class", (negated, ranges)) | ("ref", name)
#   ("group", [alternatives]) | ("repeat", item, minimum, maximum)
# An alternative is a list of items; a rule body is a list of alternatives.


class _Parser:
    def __init__(self, tokens: list[tuple[str, object]]):
        self.tokens = tokens
        self.position = 0

    def peek(self):
        return self.tokens[self.position] if self.position < len(self.tokens) else (None, None)

    def take(self, kind: str):
        token = self.peek()
        if token[0] != kind:
            raise GrammarSyntaxError(f"expected {kind}, found {token[0]!r}")
        self.position += 1
        return token[1]

    def rules(self) -> dict[str, list[list]]:
        rules: dict[str, list[list]] = {}
        while self.position < len(self.tokens):
            name = self.take("NAME")
            self.take("ASSIGN")
            rules[name] = self.alternatives(top_level=True)
        return rules

    def alternatives(self, *, top_level: bool = False) -> list[list]:
        branches = [self.sequence(top_level=top_level)]
        while self.peek()[0] == "|":
            self.position += 1
            branches.append(self.sequence(top_level=top_level))
        return branches

    def sequence(self, *, top_level: bool = False) -> list:
        items: list = []
        while True:
            kind = self.peek()[0]
            if kind is None or kind in ("|", ")"):
                break
            if top_level and kind == "NAME" and self.tokens[self.position + 1 : self.position + 2] == [("ASSIGN", "::=")]:
                break
            items.append(self.item())
        return items

    def item(self):
        kind, value = self.peek()
        if kind == "LITERAL":
            self.position += 1
            item = ("literal", value)
        elif kind == "CLASS":
            self.position += 1
            item = ("class", value)
        elif kind == "NAME":
            self.position += 1
            item = ("ref", value)
        elif kind == "(":
            self.position += 1
            branches = self.alternatives()
            self.take(")")
            item = ("group", branches)
        else:
            raise GrammarSyntaxError(f"unexpected token {kind!r}")
        if self.peek()[0] in ("*", "+", "?"):
            postfix = self.take(self.peek()[0])
            item = ("repeat", item, {"*": 0, "+": 1, "?": 0}[postfix], {"*": None, "+": None, "?": 1}[postfix])
        return item


class Grammar:
    """One parsed grammar. ``accepts`` answers whether a whole string is in it."""

    def __init__(self, text: str, root: str = "root"):
        self.rules = _Parser(_tokenize(text)).rules()
        if root not in self.rules:
            raise GrammarSyntaxError(f"the grammar has no {root!r} rule")
        self.root = root
        self._memo: dict[tuple[str, int], frozenset[int]] = {}

    # ------------------------------------------------------------------ matching
    def accepts(self, text: str) -> bool:
        self._memo = {}
        return len(text) in self._rule(self.root, 0, text)

    def _rule(self, name: str, position: int, text: str) -> frozenset[int]:
        key = (name, position)
        remembered = self._memo.get(key)
        if remembered is not None:
            return remembered
        # A rule that refers to itself at the same position would loop forever;
        # seeding the memo with the empty set breaks the cycle, and a grammar
        # written that way simply matches nothing there.
        self._memo[key] = frozenset()
        body = self.rules.get(name)
        if body is None:
            raise GrammarSyntaxError(f"the grammar refers to an undefined rule {name!r}")
        result = self._alternatives(body, position, text)
        self._memo[key] = result
        return result

    def _alternatives(self, branches: list[list], position: int, text: str) -> frozenset[int]:
        ends: set[int] = set()
        for branch in branches:
            ends |= self._sequence(branch, position, text)
        return frozenset(ends)

    def _sequence(self, items: list, position: int, text: str) -> frozenset[int]:
        positions: set[int] = {position}
        for item in items:
            following: set[int] = set()
            for current in positions:
                following |= self._item(item, current, text)
            positions = following
            if not positions:
                break
        return frozenset(positions)

    def _item(self, item, position: int, text: str) -> frozenset[int]:
        kind = item[0]
        if kind == "literal":
            literal = item[1]
            if text.startswith(literal, position):
                return frozenset({position + len(literal)})
            return frozenset()
        if kind == "class":
            if position >= len(text):
                return frozenset()
            return frozenset({position + 1}) if _class_matches(item[1], text[position]) else frozenset()
        if kind == "ref":
            return self._rule(item[1], position, text)
        if kind == "group":
            return self._alternatives(item[1], position, text)
        if kind == "repeat":
            inner, minimum, maximum = item[1], item[2], item[3]
            ends: set[int] = set()
            frontier: set[int] = {position}
            count = 0
            while frontier:
                if count >= minimum:
                    ends |= frontier
                if maximum is not None and count >= maximum:
                    break
                following: set[int] = set()
                for current in frontier:
                    following |= {end for end in self._item(inner, current, text) if end != current}
                frontier = following
                count += 1
            return frozenset(ends)
        raise GrammarSyntaxError(f"unknown item {kind!r}")


def _class_matches(spec, character: str) -> bool:
    negated, ranges = spec
    inside = any(low <= character <= high for low, high in ranges)
    return inside != negated


def accepts(grammar_text: str, text: str, root: str = "root") -> bool:
    """Does ``grammar_text`` admit exactly ``text``?"""
    return Grammar(grammar_text, root).accepts(text)
