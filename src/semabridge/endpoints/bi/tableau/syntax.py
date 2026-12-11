"""Tableau calculation syntax -> the DAX-style text the shared formula compiler parses.

Handles Tableau's statement forms (``IF … THEN … ELSEIF … ELSE … END``, ``CASE … WHEN … END``,
``IIF``), single-quoted strings, ``==`` / ``!=``, ``ZN`` and ``COUNTD``. Anything else Tableau-only
(``%``, ``^``, ``#date#`` literals, nested LODs) raises ``ValueError`` so the calculation is surfaced
as unresolved instead of being guessed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, FrozenSet, List, Optional, Set, Tuple

AGGREGATE_FUNCS = frozenset({
    "SUM", "AVG", "MIN", "MAX", "COUNT", "COUNTD", "MEDIAN", "ATTR", "STDEV", "STDEVP", "VAR", "VARP", "PERCENTILE",
})
_TABLE_CALCS = frozenset({
    "RANK", "RANK_DENSE", "RANK_MODIFIED", "RANK_PERCENTILE", "RANK_UNIQUE", "LOOKUP", "TOTAL", "INDEX", "SIZE",
    "FIRST", "LAST", "PREVIOUS_VALUE",
})
_STATEMENT_WORDS = frozenset({"THEN", "ELSE", "ELSEIF", "END", "WHEN"})
_TWO_CHAR_OPS = {"==": "=", "!=": "<>", "<>": "<>", "<=": "<=", ">=": ">="}
_ONE_CHAR_OPS = frozenset("+-*/=<>&")

FieldResolver = Callable[[str], str]


@dataclass(frozen=True)
class Tok:
    kind: str  # STR | FIELD | IDENT | NUM | OP | LP | RP | COMMA | LOD
    val: str


def _quoted(text: str, i: int, quote: str) -> Tuple[str, int]:
    buf: List[str] = []
    j = i + 1
    while j < len(text):
        if text[j] == quote and text[j + 1 : j + 2] == quote:
            buf.append(quote)
            j += 2
        elif text[j] == quote:
            return "".join(buf), j + 1
        else:
            buf.append(text[j])
            j += 1
    raise ValueError("Unterminated string or field reference in Tableau formula.")


def tokenize(formula: str) -> List[Tok]:
    text, toks, i = formula or "", [], 0
    while i < len(text):
        ch = text[i]
        if ch.isspace():
            i += 1
        elif text.startswith("//", i):
            nl = text.find("\n", i)
            i = len(text) if nl < 0 else nl + 1
        elif ch in "'\"":
            val, i = _quoted(text, i, ch)
            toks.append(Tok("STR", val))
        elif ch == "[":
            end = text.find("]", i + 1)
            while end >= 0 and text[end + 1 : end + 2] == "]":
                end = text.find("]", end + 2)
            if end < 0:
                raise ValueError("Unterminated [field] reference in Tableau formula.")
            toks.append(Tok("FIELD", text[i + 1 : end].replace("]]", "]")))
            i = end + 1
        elif ch.isdigit() or (ch == "." and text[i + 1 : i + 2].isdigit()):
            j = i
            while j < len(text) and (text[j].isdigit() or text[j] == "."):
                j += 1
            toks.append(Tok("NUM", text[i:j]))
            i = j
        elif ch.isalpha() or ch == "_":
            j = i
            while j < len(text) and (text[j].isalnum() or text[j] == "_"):
                j += 1
            toks.append(Tok("IDENT", text[i:j]))
            i = j
        elif text[i : i + 2] in _TWO_CHAR_OPS:
            toks.append(Tok("OP", _TWO_CHAR_OPS[text[i : i + 2]]))
            i += 2
        elif ch in _ONE_CHAR_OPS:
            toks.append(Tok("OP", ch))
            i += 1
        elif ch in "(),{}:":
            toks.append(Tok({"(": "LP", ")": "RP", ",": "COMMA"}.get(ch, "LOD"), ch))
            i += 1
        else:
            raise ValueError(f"Tableau operator or literal {ch!r} has no SIR equivalent.")
    return toks


def field_references(formula: str) -> Set[str]:
    return {t.val for t in tokenize(formula) if t.kind == "FIELD"}


def has_aggregation(formula: str) -> bool:
    """True when the calculation aggregates (aggregate/table-calc function or LOD), i.e. is not row-level."""
    toks = tokenize(formula)
    for idx, tok in enumerate(toks):
        if tok.kind == "LOD":
            return True
        nxt = toks[idx + 1] if idx + 1 < len(toks) else None
        name = tok.val.upper()
        if tok.kind == "IDENT" and nxt is not None and nxt.kind == "LP" and (
            name in AGGREGATE_FUNCS or name in _TABLE_CALCS or name.startswith(("WINDOW_", "RUNNING_"))
        ):
            return True
    return False


class _Translator:
    def __init__(self, toks: List[Tok], resolve_field: FieldResolver) -> None:
        self.toks, self.pos, self.resolve_field = toks, 0, resolve_field

    def _peek(self) -> Optional[Tok]:
        return self.toks[self.pos] if self.pos < len(self.toks) else None

    def _is_word(self, words: FrozenSet[str]) -> bool:
        tok = self._peek()
        return tok is not None and tok.kind == "IDENT" and tok.val.upper() in words

    def _expect(self, word: str) -> None:
        if not self._is_word(frozenset({word})):
            raise ValueError(f"Tableau formula: expected {word}.")
        self.pos += 1

    def _args(self) -> List[str]:
        self.pos += 1  # the LP after the function name
        args = [self.seq(frozenset(), stop_at_comma=True)]
        while (tok := self._peek()) is not None and tok.kind == "COMMA":
            self.pos += 1
            args.append(self.seq(frozenset(), stop_at_comma=True))
        if (tok := self._peek()) is None or tok.kind != "RP":
            raise ValueError("Tableau formula: unbalanced parentheses.")
        self.pos += 1
        return args

    def _if(self) -> str:
        branches: List[Tuple[str, str]] = []
        while True:
            self.pos += 1  # IF / ELSEIF
            cond = self.seq(frozenset({"THEN"}))
            self._expect("THEN")
            branches.append((cond, self.seq(frozenset({"ELSEIF", "ELSE", "END"}))))
            if not self._is_word(frozenset({"ELSEIF"})):
                break
        return self._nest(branches)

    def _case(self) -> str:
        self.pos += 1
        subject = self.seq(frozenset({"WHEN"}))
        branches: List[Tuple[str, str]] = []
        while self._is_word(frozenset({"WHEN"})):
            self.pos += 1
            value = self.seq(frozenset({"THEN"}))
            self._expect("THEN")
            branches.append((f"({subject}) = ({value})", self.seq(frozenset({"WHEN", "ELSE", "END"}))))
        if not branches:
            raise ValueError("Tableau CASE without WHEN branches.")
        return self._nest(branches)

    def _nest(self, branches: List[Tuple[str, str]]) -> str:
        otherwise: Optional[str] = None
        if self._is_word(frozenset({"ELSE"})):
            self.pos += 1
            otherwise = self.seq(frozenset({"END"}))
        self._expect("END")
        for cond, result in reversed(branches):
            otherwise = f"IF({cond}, {result}" + (f", {otherwise})" if otherwise is not None else ")")
        return otherwise or ""

    def _word(self, tok: Tok) -> str:
        upper = tok.val.upper()
        nxt = self.toks[self.pos + 1] if self.pos + 1 < len(self.toks) else None
        is_call = nxt is not None and nxt.kind == "LP"
        if upper == "IF":
            return self._if()
        if upper == "CASE":
            return self._case()
        if upper in _STATEMENT_WORDS:
            raise ValueError(f"Tableau formula: unexpected {upper}.")
        self.pos += 1
        if upper == "ZN" and is_call:
            args = self._args()
            if len(args) != 1:
                raise ValueError("ZN takes exactly one argument.")
            return f"COALESCE({args[0]}, 0)"
        if upper == "IIF" and is_call:
            args = self._args()
            if len(args) != 3:
                raise ValueError("IIF with an 'unknown' (4th) branch has no SIR equivalent.")
            return f"IF({', '.join(args)})"
        if upper == "NULL" and not is_call:
            return "BLANK()"
        # Tableau COUNTD ignores NULLs, unlike DAX DISTINCTCOUNT (which counts BLANK as a value).
        return "DISTINCTCOUNTNOBLANK" if upper == "COUNTD" and is_call else tok.val

    def seq(self, stops: FrozenSet[str], *, stop_at_comma: bool = False) -> str:
        parts: List[str] = []
        while (tok := self._peek()) is not None:
            if tok.kind == "RP" or (stop_at_comma and tok.kind == "COMMA") or self._is_word(stops):
                break
            if tok.kind == "IDENT":
                parts.append(self._word(tok))
                continue
            self.pos += 1
            if tok.kind == "LOD":
                raise ValueError("Level-of-Detail expressions nested inside a larger calculation are not supported.")
            if tok.kind == "STR":
                parts.append('"' + tok.val.replace('"', '""') + '"')
            elif tok.kind == "FIELD":
                parts.append(self.resolve_field(tok.val))
            elif tok.kind == "LP":
                inner = self.seq(frozenset())
                if (close := self._peek()) is None or close.kind != "RP":
                    raise ValueError("Tableau formula: unbalanced parentheses.")
                self.pos += 1
                parts.append(f"({inner})")
            else:
                parts.append(tok.val)
        return " ".join(parts)


def tableau_to_dax(formula: str, resolve_field: FieldResolver) -> str:
    """Translate a Tableau calculation into equivalent compiler (DAX-style) text."""
    translator = _Translator(tokenize(formula), resolve_field)
    text = translator.seq(frozenset())
    if translator.pos != len(translator.toks):
        raise ValueError(f"Tableau formula: unexpected {translator.toks[translator.pos].val!r}.")
    return text
