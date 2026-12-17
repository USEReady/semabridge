"""Recursive-Descent DAX Tokenizer & AST Parser."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional, Tuple, Union


@dataclass(frozen=True)
class DaxLit:
    value: Union[str, int, float, bool, None]


@dataclass(frozen=True)
class DaxColRef:
    table: Optional[str]
    column: str


@dataclass(frozen=True)
class DaxCall:
    func: str
    args: Tuple["DaxAst", ...]


@dataclass(frozen=True)
class DaxBinOp:
    op: str
    left: "DaxAst"
    right: "DaxAst"


@dataclass(frozen=True)
class DaxUnOp:
    op: str
    operand: "DaxAst"


@dataclass(frozen=True)
class DaxVarBlock:
    bindings: Tuple[Tuple[str, "DaxAst"], ...]
    body: "DaxAst"


@dataclass(frozen=True)
class DaxIdent:
    name: str


@dataclass(frozen=True)
class DaxTableCtor:
    """Single-column table constructor ``{v1, v2, ..}``; DAX's right-hand side of ``IN``."""

    values: Tuple["DaxAst", ...]


DaxAst = Union[DaxLit, DaxColRef, DaxCall, DaxBinOp, DaxUnOp, DaxVarBlock, DaxIdent, DaxTableCtor]


@dataclass(frozen=True)
class _Tok:
    kind: str  # "IDENT" | "STR" | "NUM" | "TABLE" | "BRACKET" | "OP" | "LP" | "RP" | "LB" | "RB" | "COMMA" | "EOF"
    val: str


def tokenize_dax(text: str) -> List[_Tok]:
    tokens: List[_Tok] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        if text[i : i + 2] in {"//", "--"}:
            nl = text.find("\n", i)
            i = n if nl < 0 else nl + 1
            continue
        if text[i : i + 2] == "/*":
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
            continue
        if ch == "'":
            j = i + 1
            buf: List[str] = []
            while j < n:
                if text[j] == "'" and j + 1 < n and text[j + 1] == "'":
                    buf.append("'")
                    j += 2
                elif text[j] == "'":
                    j += 1
                    break
                else:
                    buf.append(text[j])
                    j += 1
            tokens.append(_Tok("TABLE", "".join(buf)))
            i = j
            continue
        if ch == '"':
            j = i + 1
            buf = []
            while j < n:
                if text[j] == '"' and j + 1 < n and text[j + 1] == '"':
                    buf.append('"')
                    j += 2
                elif text[j] == '"':
                    j += 1
                    break
                else:
                    buf.append(text[j])
                    j += 1
            tokens.append(_Tok("STR", "".join(buf)))
            i = j
            continue
        if ch == "[":
            # Inside [..] a literal "]" is written "]]" (e.g. [Population 2019[2]]] names "Population 2019[2]").
            j = i + 1
            buf = []
            while j < n:
                if text[j] == "]" and j + 1 < n and text[j + 1] == "]":
                    buf.append("]")
                    j += 2
                elif text[j] == "]":
                    break
                else:
                    buf.append(text[j])
                    j += 1
            tokens.append(_Tok("BRACKET", "".join(buf).strip()))
            i = j + 1
            continue
        if ch.isdigit() or (ch == "." and i + 1 < n and text[i + 1].isdigit()):
            j = i
            while j < n and (text[j].isdigit() or text[j] == "."):
                j += 1
            exp = re.match(r"[eE][+-]?\d+", text[j:])  # scientific notation: 1E6, 2.5e-3
            if exp:
                j += exp.end()
            tokens.append(_Tok("NUM", text[i:j]))
            i = j
            continue
        if ch.isalpha() or ch == "_":
            j = i
            while j < n and (text[j].isalnum() or text[j] in {"_", "."}):
                j += 1
            tokens.append(_Tok("IDENT", text[i:j]))
            i = j
            continue
        if text[i : i + 2] in {"<>", "<=", ">=", "&&", "||", "=="}:
            tokens.append(_Tok("OP", text[i : i + 2]))
            i += 2
            continue
        if ch == "(":
            tokens.append(_Tok("LP", ch))
            i += 1
        elif ch == ")":
            tokens.append(_Tok("RP", ch))
            i += 1
        elif ch == ",":
            tokens.append(_Tok("COMMA", ch))
            i += 1
        elif ch in "{}":
            tokens.append(_Tok("LB" if ch == "{" else "RB", ch))
            i += 1
        elif ch in "+-*/^=&<>":
            tokens.append(_Tok("OP", ch))
            i += 1
        else:
            raise DaxSyntaxError(f"Unrecognized character {ch!r} at position {i}")
    tokens.append(_Tok("EOF", ""))
    return tokens


class DaxSyntaxError(ValueError):
    """Raised when a DAX formula cannot be parsed."""


class _Parser:
    def __init__(self, tokens: List[_Tok]) -> None:
        self.toks = tokens
        self.pos = 0

    def peek(self, offset: int = 0) -> _Tok:
        idx = min(self.pos + offset, len(self.toks) - 1)
        return self.toks[idx]

    def eat(self, kind: Optional[str] = None) -> _Tok:
        tok = self.peek()
        if kind and tok.kind != kind:
            raise DaxSyntaxError(f"Expected {kind}, got {tok.kind} ({tok.val!r})")
        self.pos += 1
        return tok

    def parse(self) -> DaxAst:
        if self.peek().kind == "OP" and self.peek().val == "=":
            self.eat()
        node = self._parse_var_or_expr()
        if self.peek().kind != "EOF":
            raise DaxSyntaxError(f"Unexpected trailing token: {self.peek().val!r}")
        return node

    def _parse_var_or_expr(self) -> DaxAst:
        bindings: List[Tuple[str, DaxAst]] = []
        while self.peek().kind == "IDENT" and self.peek().val.upper() == "VAR":
            self.eat("IDENT")
            var_name = self.eat("IDENT").val
            op_tok = self.eat("OP")
            if op_tok.val != "=":
                raise DaxSyntaxError("Expected '=' in VAR declaration")
            val_expr = self._parse_or()
            bindings.append((var_name, val_expr))
        if bindings:
            ret = self.eat("IDENT")
            if ret.val.upper() != "RETURN":
                raise DaxSyntaxError("Expected RETURN after VAR bindings")
            body = self._parse_var_or_expr()
            return DaxVarBlock(bindings=tuple(bindings), body=body)
        return self._parse_or()

    def _parse_or(self) -> DaxAst:
        left = self._parse_and()
        while (self.peek().kind == "OP" and self.peek().val == "||") or (
            self.peek().kind == "IDENT" and self.peek().val.upper() == "OR" and self.peek(1).kind != "LP"
        ):
            self.eat()
            left = DaxBinOp("OR", left, self._parse_and())
        return left

    def _parse_and(self) -> DaxAst:
        left = self._parse_cmp()
        while (self.peek().kind == "OP" and self.peek().val == "&&") or (
            self.peek().kind == "IDENT" and self.peek().val.upper() == "AND" and self.peek(1).kind != "LP"
        ):
            self.eat()
            left = DaxBinOp("AND", left, self._parse_cmp())
        return left

    def _parse_cmp(self) -> DaxAst:
        left = self._parse_concat()
        while True:
            tok = self.peek()
            if tok.kind == "OP" and tok.val in {"=", "==", "<>", "<", "<=", ">", ">="}:
                op = self.eat().val
                norm_op = "!=" if op == "<>" else op  # "==" stays distinct: DAX strict equality
                left = DaxBinOp(norm_op, left, self._parse_concat())
            elif tok.kind == "IDENT" and tok.val.upper() == "IN":
                self.eat()
                left = DaxBinOp("IN", left, self._parse_concat())
            else:
                return left

    def _parse_concat(self) -> DaxAst:
        left = self._parse_add()
        while self.peek().kind == "OP" and self.peek().val == "&":
            self.eat()
            left = DaxBinOp("&", left, self._parse_add())
        return left

    def _parse_add(self) -> DaxAst:
        left = self._parse_mul()
        while self.peek().kind == "OP" and self.peek().val in {"+", "-"}:
            op = self.eat().val
            left = DaxBinOp(op, left, self._parse_mul())
        return left

    def _parse_mul(self) -> DaxAst:
        left = self._parse_unary()
        while self.peek().kind == "OP" and self.peek().val in {"*", "/"}:
            op = self.eat().val
            left = DaxBinOp(op, left, self._parse_unary())
        return left

    def _parse_unary(self) -> DaxAst:
        tok = self.peek()
        if tok.kind == "OP" and tok.val in {"-", "+"}:
            self.eat()
            operand = self._parse_unary()
            return operand if tok.val == "+" else DaxUnOp("-", operand)
        if tok.kind == "IDENT" and tok.val.upper() == "NOT" and self.peek(1).kind != "LP":
            # DAX binds NOT looser than comparisons: NOT a = b and NOT a IN {..} negate the whole comparison.
            self.eat()
            return DaxUnOp("NOT", self._parse_cmp())
        return self._parse_power()

    def _parse_power(self) -> DaxAst:
        """DAX ``^`` binds tighter than the sign (``-2^2`` is -4) and chains left to right (``2^3^2`` is 64)."""
        left = self._parse_primary()
        while self.peek().kind == "OP" and self.peek().val == "^":
            self.eat()
            left = DaxBinOp("^", left, self._parse_exponent())
        return left

    def _parse_exponent(self) -> DaxAst:
        tok = self.peek()
        if tok.kind == "OP" and tok.val in {"-", "+"}:  # 2^-1: a sign may lead the exponent
            self.eat()
            operand = self._parse_exponent()
            return operand if tok.val == "+" else DaxUnOp("-", operand)
        return self._parse_primary()

    def _parse_primary(self) -> DaxAst:
        tok = self.peek()
        if tok.kind == "LP":
            self.eat("LP")
            inner = self._parse_var_or_expr()
            self.eat("RP")
            return inner
        if tok.kind == "LB":
            return self._parse_table_ctor()
        if tok.kind == "NUM":
            raw = self.eat().val
            return DaxLit(float(raw) if any(c in raw for c in ".eE") else int(raw))
        if tok.kind == "STR":
            return DaxLit(self.eat().val)
        if tok.kind == "BRACKET":
            return DaxColRef(table=None, column=self.eat().val)
        if tok.kind == "TABLE":
            tbl = self.eat().val
            if self.peek().kind == "BRACKET":
                return DaxColRef(table=tbl, column=self.eat().val)
            return DaxIdent(tbl)
        if tok.kind == "IDENT":
            ident = self.eat().val
            upper = ident.upper()
            if upper == "TRUE" and self.peek().kind != "LP":
                return DaxLit(True)
            if upper == "FALSE" and self.peek().kind != "LP":
                return DaxLit(False)
            if self.peek().kind == "BRACKET":
                return DaxColRef(table=ident, column=self.eat().val)
            if self.peek().kind == "LP":
                self.eat("LP")
                args: List[DaxAst] = []
                if self.peek().kind != "RP":
                    args.append(self._parse_var_or_expr())
                    while self.peek().kind == "COMMA":
                        self.eat("COMMA")
                        args.append(self._parse_var_or_expr())
                self.eat("RP")
                if upper == "BLANK" and not args:
                    return DaxLit(None)
                if upper == "TRUE" and not args:
                    return DaxLit(True)
                if upper == "FALSE" and not args:
                    return DaxLit(False)
                return DaxCall(func=upper, args=tuple(args))
            return DaxIdent(ident)
        raise DaxSyntaxError(f"Unexpected token {tok.kind} ({tok.val!r})")

    def _parse_table_ctor(self) -> DaxTableCtor:
        self.eat("LB")
        values: List[DaxAst] = []
        if self.peek().kind != "RB":
            values.append(self._parse_or())
            while self.peek().kind == "COMMA":
                self.eat("COMMA")
                values.append(self._parse_or())
        self.eat("RB")
        return DaxTableCtor(values=tuple(values))


def parse_dax_formula(formula: str) -> DaxAst:
    return _Parser(tokenize_dax(formula)).parse()
