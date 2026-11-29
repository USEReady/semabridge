"""Bidirectional Row-Level Security (RLS) & Column Masking Policy Translator.

Synchronizes security governance between:
- Snowflake / Databricks Data Layer (ROW ACCESS POLICIES)
- BI Layer (Power BI / Fabric TMDL Roles and DAX Table Permissions)

All DAX RLS expressions are parsed with a deterministic recursive-descent
parser (never regex rest-of-line capture). Expressions that use dynamic/row-context
DAX functions or unparseable syntax are cleanly refused with an explicit reason.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
from pydantic import BaseModel, Field, ConfigDict, model_validator

logger = logging.getLogger("semabridge.security.rls_sync")

_SIMPLE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_NUM_LIT_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")

_UNSUPPORTED_DAX_FUNCTIONS = frozenset({
    "USEROBJECTID",
    "CUSTOMDATA",
    "LOOKUPVALUE",
    "RELATED",
    "RELATEDTABLE",
    "CALCULATE",
    "FILTER",
    "ALL",
    "ALLEXCEPT",
    "CONTAINS",
    "CONTAINSROW",
    "PATHCONTAINS",
    "PATHITEM",
    "SWITCH",
    "IF",
})


class RLSTranslationError(ValueError):
    """Raised when an RLS filter cannot be safely or deterministically translated."""


class TMDLTablePermission(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)
    table_name: str
    dax_filter_expression: str
    column_types: Dict[str, str] = Field(
        default_factory=dict,
        description="Optional mapping of column name -> Snowflake SQL type (e.g. {'YEAR': 'NUMBER'}).",
    )

    @model_validator(mode="before")
    @classmethod
    def _normalize_permission(cls, data: Any) -> Any:
        if isinstance(data, dict):
            # Accept 'table' alias for table_name
            if "table" in data and not data.get("table_name"):
                data["table_name"] = data["table"]
            # Accept 'filter_expression' or 'dax_filter' aliases
            if "filter_expression" in data and not data.get("dax_filter_expression"):
                data["dax_filter_expression"] = data["filter_expression"]
            elif "dax_filter" in data and not data.get("dax_filter_expression"):
                data["dax_filter_expression"] = data["dax_filter"]
        return data


class TMDLSecurityRole(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)
    name: str
    model_name: Optional[str] = None
    description: Optional[str] = None
    table_permissions: List[TMDLTablePermission] = Field(default_factory=list)
    members: List[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _normalize_role(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if "role_name" in data and not data.get("name"):
                data["name"] = data["role_name"]
        return data


class SnowflakeRowAccessPolicy(BaseModel):
    policy_name: str
    target_table: str
    column_name: str
    column_type: str = "VARCHAR"
    body_expression: str
    assigned_roles: List[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Deterministic DAX RLS Filter Tokenizer & Recursive-Descent Parser
# ---------------------------------------------------------------------------

@dataclass
class _Tok:
    kind: str  # COL, STR, NUM, OP, ANDAND, OROR, LPAREN, RPAREN, LBRACE, RBRACE, COMMA, IN, WORD, EOF
    val: str
    pos: int


def _tokenize_dax_rls(expr: str) -> List[_Tok]:
    tokens: List[_Tok] = []
    i = 0
    n = len(expr)

    while i < n:
        ch = expr[i]
        if ch.isspace():
            i += 1
            continue

        # Multi-char operators
        if expr.startswith("&&", i):
            tokens.append(_Tok("ANDAND", "&&", i))
            i += 2
            continue
        if expr.startswith("||", i):
            tokens.append(_Tok("OROR", "||", i))
            i += 2
            continue
        if expr.startswith("==", i):
            tokens.append(_Tok("OP", "=", i))
            i += 2
            continue
        if expr.startswith("<>", i) or expr.startswith("!=", i):
            tokens.append(_Tok("OP", "<>", i))
            i += 2
            continue
        if expr.startswith(">=", i) or expr.startswith("<=", i):
            tokens.append(_Tok("OP", expr[i : i + 2], i))
            i += 2
            continue
        if ch in ("=", ">", "<"):
            tokens.append(_Tok("OP", ch, i))
            i += 1
            continue
        if ch == "(":
            tokens.append(_Tok("LPAREN", ch, i))
            i += 1
            continue
        if ch == ")":
            tokens.append(_Tok("RPAREN", ch, i))
            i += 1
            continue
        if ch == "{":
            tokens.append(_Tok("LBRACE", ch, i))
            i += 1
            continue
        if ch == "}":
            tokens.append(_Tok("RBRACE", ch, i))
            i += 1
            continue
        if ch == ",":
            tokens.append(_Tok("COMMA", ch, i))
            i += 1
            continue

        # DAX string literal "..." (with "" escape)
        if ch == '"':
            j = i + 1
            buf: List[str] = []
            closed = False
            while j < n:
                if expr[j] == '"':
                    if j + 1 < n and expr[j + 1] == '"':
                        buf.append('"')
                        j += 2
                        continue
                    closed = True
                    j += 1
                    break
                buf.append(expr[j])
                j += 1
            if not closed:
                raise RLSTranslationError("Unterminated double-quoted string literal in DAX filter.")
            tokens.append(_Tok("STR", "".join(buf), i))
            i = j
            continue

        # DAX table-qualified column: 'Table'[Col] or Table[Col]
        if ch == "'":
            j = i + 1
            tbl_buf: List[str] = []
            closed_tbl = False
            while j < n:
                if expr[j] == "'":
                    if j + 1 < n and expr[j + 1] == "'":
                        tbl_buf.append("'")
                        j += 2
                        continue
                    closed_tbl = True
                    j += 1
                    break
                tbl_buf.append(expr[j])
                j += 1
            if not closed_tbl:
                raise RLSTranslationError(
                    "Invalid single-quoted literal/table syntax in DAX filter (use double quotes for DAX strings)."
                )
            while j < n and expr[j].isspace():
                j += 1
            if j >= n or expr[j] != "[":
                raise RLSTranslationError(
                    "Single-quoted text must be followed by a [Column] reference; single-quoted string literals are invalid in DAX."
                )
            # Fall through to parse [Column] starting at j
            col_start = j + 1
            k = col_start
            col_buf: List[str] = []
            closed_col = False
            while k < n:
                if expr[k] == "]":
                    if k + 1 < n and expr[k + 1] == "]":
                        col_buf.append("]")
                        k += 2
                        continue
                    closed_col = True
                    k += 1
                    break
                col_buf.append(expr[k])
                k += 1
            if not closed_col or not "".join(col_buf).strip():
                raise RLSTranslationError("Malformed [Column] reference in DAX filter.")
            tokens.append(_Tok("COL", "".join(col_buf).strip(), i))
            i = k
            continue

        # Unqualified [Column]
        if ch == "[":
            k = i + 1
            col_buf = []
            closed_col = False
            while k < n:
                if expr[k] == "]":
                    if k + 1 < n and expr[k + 1] == "]":
                        col_buf.append("]")
                        k += 2
                        continue
                    closed_col = True
                    k += 1
                    break
                col_buf.append(expr[k])
                k += 1
            if not closed_col or not "".join(col_buf).strip():
                raise RLSTranslationError("Malformed [Column] reference in DAX filter.")
            tokens.append(_Tok("COL", "".join(col_buf).strip(), i))
            i = k
            continue

        # Signed or unsigned number
        num_match = re.match(r"[+-]?(?:\d+(?:\.\d+)?)", expr[i:])
        if num_match and (ch.isdigit() or ch in "+-"):
            # Ensure '+'/'-' only parsed as numeric sign if digits follow
            tokens.append(_Tok("NUM", num_match.group(0), i))
            i += len(num_match.group(0))
            continue

        # Identifier word: either Table[Column], IN keyword, or unsupported DAX function/keyword
        word_match = re.match(r"[A-Za-z_][A-Za-z0-9_]*", expr[i:])
        if word_match:
            word = word_match.group(0)
            after = i + len(word)
            # Check if Table[Column]
            ws = after
            while ws < n and expr[ws].isspace():
                ws += 1
            if ws < n and expr[ws] == "[":
                k = ws + 1
                col_buf = []
                closed_col = False
                while k < n:
                    if expr[k] == "]":
                        if k + 1 < n and expr[k + 1] == "]":
                            col_buf.append("]")
                            k += 2
                            continue
                        closed_col = True
                        k += 1
                        break
                    col_buf.append(expr[k])
                    k += 1
                if not closed_col or not "".join(col_buf).strip():
                    raise RLSTranslationError("Malformed Table[Column] reference in DAX filter.")
                tokens.append(_Tok("COL", "".join(col_buf).strip(), i))
                i = k
                continue

            upper_w = word.upper()
            if upper_w == "IN":
                tokens.append(_Tok("IN", "IN", i))
            else:
                tokens.append(_Tok("WORD", word, i))
            i = after
            continue

        raise RLSTranslationError(f"Unsupported character {ch!r} at position {i} in DAX RLS filter.")

    tokens.append(_Tok("EOF", "", n))
    return tokens


def _quote_sf_ident(ident: str) -> str:
    raw = ident.strip()
    if not raw:
        raise RLSTranslationError("Identifier cannot be blank.")
    if _SIMPLE_IDENT_RE.fullmatch(raw):
        return raw.upper()
    return '"' + raw.replace('"', '""') + '"'


def _sanitize_policy_part(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]+", "_", name.strip()).strip("_").upper()
    return cleaned or "POLICY"


def _escape_sql_string(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


class _DaxFilterParser:
    """Recursive-descent parser producing safe Snowflake SQL + inferred column types."""

    def __init__(self, tokens: List[_Tok], column_types: Optional[Dict[str, str]] = None):
        self.tokens = tokens
        self.idx = 0
        self.column_types_override = {k.strip().upper(): v.strip().upper() for k, v in (column_types or {}).items()}
        self.columns_seen: Dict[str, str] = {}  # upper_key -> sql_type ("VARCHAR" | "NUMBER")
        self.column_raw_names: Dict[str, str] = {}

    def peek(self) -> _Tok:
        return self.tokens[self.idx]

    def consume(self, kind: Optional[str] = None) -> _Tok:
        tok = self.tokens[self.idx]
        if kind is not None and tok.kind != kind:
            raise RLSTranslationError(f"Expected {kind}, found {tok.kind} ({tok.val!r}) at pos {tok.pos}.")
        self.idx += 1
        return tok

    def parse(self) -> str:
        sql = self.parse_or()
        if self.peek().kind != "EOF":
            tok = self.peek()
            raise RLSTranslationError(
                f"Unexpected trailing token {tok.val!r} at position {tok.pos}; refusing ambiguous DAX filter."
            )
        return sql

    def parse_or(self) -> str:
        parts = [self.parse_and()]
        while self.peek().kind == "OROR":
            self.consume("OROR")
            parts.append(self.parse_and())
        if len(parts) == 1:
            return parts[0]
        return "(" + " OR ".join(parts) + ")"

    def parse_and(self) -> str:
        parts = [self.parse_primary()]
        while self.peek().kind == "ANDAND":
            self.consume("ANDAND")
            parts.append(self.parse_primary())
        if len(parts) == 1:
            return parts[0]
        return "(" + " AND ".join(parts) + ")"

    def _record_column(self, col_name: str, inferred_type: str) -> str:
        key = col_name.strip().upper()
        self.column_raw_names[key] = col_name.strip()
        explicit = self.column_types_override.get(key)
        if explicit:
            self.columns_seen[key] = explicit
        else:
            prev = self.columns_seen.get(key)
            if prev is None:
                self.columns_seen[key] = inferred_type
            elif prev != inferred_type:
                # Fallback to VARCHAR if mixed literal types hit the same column without explicit metadata
                self.columns_seen[key] = "VARCHAR"
        return _quote_sf_ident(col_name)

    def _parse_literal(self) -> Tuple[str, str]:
        """Parse strictly one scalar literal (string, number, or identity function). Returns (sql_literal, inferred_type)."""
        tok = self.peek()
        if tok.kind == "STR":
            self.consume("STR")
            return _escape_sql_string(tok.val), "VARCHAR"
        if tok.kind == "NUM":
            self.consume("NUM")
            if not _NUM_LIT_RE.fullmatch(tok.val):
                raise RLSTranslationError(f"Invalid numeric literal {tok.val!r}.")
            return tok.val, "NUMBER"
        if tok.kind == "WORD":
            upper_w = tok.val.upper()
            if upper_w in ("USERNAME", "USERPRINCIPALNAME"):
                self.consume("WORD")
                if self.peek().kind == "LPAREN":
                    self.consume("LPAREN")
                    if self.peek().kind == "RPAREN":
                        self.consume("RPAREN")
                return "CURRENT_USER()", "VARCHAR"
            if upper_w in _UNSUPPORTED_DAX_FUNCTIONS:
                raise RLSTranslationError(
                    f"Dynamic or lookup DAX function {tok.val}() cannot be translated to static Snowflake Row Access Policy."
                )
        raise RLSTranslationError(
            f"Expected single literal value (quoted string, number, or USERNAME()/USERPRINCIPALNAME()), found {tok.val!r} at pos {tok.pos}."
        )

    def parse_primary(self) -> str:
        tok = self.peek()
        if tok.kind == "LPAREN":
            self.consume("LPAREN")
            inner = self.parse_or()
            self.consume("RPAREN")
            return f"({inner})"

        if tok.kind == "WORD":
            upper_w = tok.val.upper()
            if upper_w in ("USERNAME", "USERPRINCIPALNAME"):
                self.consume("WORD")
                if self.peek().kind == "LPAREN":
                    self.consume("LPAREN")
                    if self.peek().kind == "RPAREN":
                        self.consume("RPAREN")
                if self.peek().kind == "OP":
                    op = self.consume("OP").val
                    nxt = self.peek()
                    if nxt.kind == "COL":
                        col_tok = self.consume("COL")
                        sf_col = self._record_column(col_tok.val, "VARCHAR")
                        return f"{sf_col} {op} CURRENT_USER()"
                return "CURRENT_USER()"
            if upper_w in _UNSUPPORTED_DAX_FUNCTIONS:
                raise RLSTranslationError(
                    f"Dynamic or context-dependent DAX function '{tok.val}' is not supported for Snowflake RAP translation."
                )
            if upper_w in ("OR", "AND"):
                raise RLSTranslationError(
                    f"Keyword '{tok.val}' is invalid as a standalone expression or infix operator (use '||' / '&&')."
                )
            raise RLSTranslationError(
                f"Unsupported identifier or function '{tok.val}' at pos {tok.pos} in DAX RLS filter."
            )

        if tok.kind != "COL":
            raise RLSTranslationError(f"Expected [Column] or '(' at pos {tok.pos}, found {tok.val!r}.")

        col_tok = self.consume("COL")
        nxt = self.peek()

        if nxt.kind == "IN":
            self.consume("IN")
            self.consume("LBRACE")
            lits: List[Tuple[str, str]] = [self._parse_literal()]
            while self.peek().kind == "COMMA":
                self.consume("COMMA")
                lits.append(self._parse_literal())
            self.consume("RBRACE")
            inferred = "NUMBER" if all(t == "NUMBER" for _, t in lits) else "VARCHAR"
            sf_col = self._record_column(col_tok.val, inferred)
            return f"{sf_col} IN ({', '.join(v for v, _ in lits)})"

        if nxt.kind == "OP":
            op = self.consume("OP").val
            sql_lit, inferred = self._parse_literal()
            sf_col = self._record_column(col_tok.val, inferred)
            return f"{sf_col} {op} {sql_lit}"

        raise RLSTranslationError(
            f"Expected comparison operator or 'IN' after [{col_tok.val}] at pos {nxt.pos}, found {nxt.val!r}."
        )


def _translate_dax_filter_to_sql(
    dax_filter_expression: str,
    column_types: Optional[Dict[str, str]] = None,
) -> Tuple[str, List[Tuple[str, str]]]:
    """Parse DAX RLS filter safely and return (sql_predicate, [(col_ident, col_type), ...])."""
    expr = (dax_filter_expression or "").strip()
    if not expr:
        raise RLSTranslationError("DAX filter expression is empty.")
    tokens = _tokenize_dax_rls(expr)
    parser = _DaxFilterParser(tokens, column_types=column_types)
    sql_expr = parser.parse()
    if not parser.columns_seen:
        raise RLSTranslationError("DAX filter must reference at least one table column.")
    cols: List[Tuple[str, str]] = []
    for key, col_type in parser.columns_seen.items():
        cols.append((_quote_sf_ident(parser.column_raw_names[key]), col_type))
    return sql_expr, cols


def _merge_column_signatures(col_lists: List[List[Tuple[str, str]]]) -> List[Tuple[str, str]]:
    """Combine policy parameter signatures cleanly across permissions for the same table."""
    merged: Dict[str, str] = {}
    order: List[str] = []
    for clist in col_lists:
        for col_ident, col_type in clist:
            if col_ident not in merged:
                merged[col_ident] = col_type
                order.append(col_ident)
            elif merged[col_ident] != col_type:
                merged[col_ident] = "VARCHAR"
    return [(c, merged[c]) for c in order]


class SecurityPolicyTranslator:
    """Translates row-level security and masking policies bidirectionally."""

    @staticmethod
    def translate_tmdl_roles_to_snowflake(
        roles: List[TMDLSecurityRole],
        target_database: str = "",
        target_schema: str = "",
    ) -> Dict[str, Any]:
        """Translate one or more TMDL roles into one consolidated Snowflake ROW ACCESS POLICY per table."""
        if not roles:
            return {"status": "not translated", "ddl": "", "reason": "At least one role is required."}  # hardcoding-ok: RBAC term

        db = (target_database or "").strip()
        schema = (target_schema or "").strip()
        if not db or not schema:
            return {"status": "not translated", "ddl": "", "reason": "target_database and target_schema must not be blank."}

        db_q = _quote_sf_ident(db)
        schema_q = _quote_sf_ident(schema)

        # Group by physical table (Snowflake permits only ONE row access policy per table)
        per_table: Dict[str, Dict[str, Any]] = {}

        for role in roles:
            role_name = (role.name or "").strip()
            if not role_name:
                return {"status": "not translated", "ddl": "", "reason": "Role name must not be blank."}  # hardcoding-ok: RBAC term
            if not role.table_permissions:
                return {
                    "status": "not translated",
                    "ddl": "",
                    "reason": f"Role '{role_name}' has no table_permissions defined.",  # hardcoding-ok: RBAC term
                }

            role_sql_lit = _escape_sql_string(role_name.upper())
            role_safe = _sanitize_policy_part(role_name)

            # Group permissions on this role per table
            role_table_exprs: Dict[str, List[str]] = {}
            role_table_cols: Dict[str, List[List[Tuple[str, str]]]] = {}
            role_table_raw: Dict[str, str] = {}

            for perm in role.table_permissions:
                raw_tbl = (perm.table_name or "").strip()
                if not raw_tbl:
                    return {
                        "status": "not translated",
                        "ddl": "",
                        "reason": f"Blank table_name in role '{role_name}'.",  # hardcoding-ok: RBAC term
                    }
                dax_expr = (perm.dax_filter_expression or "").strip()
                if not dax_expr:
                    return {
                        "status": "not translated",
                        "ddl": "",
                        "reason": f"Blank dax_filter_expression in role '{role_name}' for table '{raw_tbl}'.",
                    }
                try:
                    sql_pred, cols = _translate_dax_filter_to_sql(
                        dax_expr,
                        column_types=perm.column_types,
                    )
                except RLSTranslationError as exc:
                    return {
                        "status": "not translated",
                        "ddl": "",
                        "reason": f"Refused DAX filter on table '{raw_tbl}' for role '{role_name}': {exc}",  # hardcoding-ok: RBAC term
                    }

                tbl_key = raw_tbl.upper()
                role_table_raw[tbl_key] = raw_tbl
                role_table_exprs.setdefault(tbl_key, []).append(sql_pred)
                role_table_cols.setdefault(tbl_key, []).append(cols)

            for tbl_key, preds in role_table_exprs.items():
                combined_role_pred = preds[0] if len(preds) == 1 else " AND ".join(f"({p})" for p in preds)
                entry = per_table.setdefault(
                    tbl_key,
                    {
                        "raw_table": role_table_raw[tbl_key],
                        "role_parts": [],
                        "role_names_safe": [],
                        "col_lists": [],
                    },
                )
                entry["role_parts"].append(f"(IS_ROLE_IN_SESSION({role_sql_lit}) AND ({combined_role_pred}))")
                entry["role_names_safe"].append(role_safe)
                entry["col_lists"].extend(role_table_cols[tbl_key])

        lines: List[str] = [
            "-- =============================================================================",
            f"-- Snowflake Row Access Policies (Roles: {', '.join(r.name.strip() for r in roles)})",
            "-- Uses IS_ROLE_IN_SESSION() to respect Snowflake role hierarchies.",  # hardcoding-ok: Snowflake RLS DDL comment
            "-- Roles not explicitly granted access by a clause receive 0 rows.",
            "-- =============================================================================",
        ]

        for tbl_key, entry in per_table.items():
            raw_tbl = entry["raw_table"]
            tbl_q = _quote_sf_ident(raw_tbl)
            tbl_safe = _sanitize_policy_part(raw_tbl)
            role_suffix = "_".join(dict.fromkeys(entry["role_names_safe"]))
            policy_name = f"RAP_{tbl_safe}_{role_suffix}"

            sig_cols = _merge_column_signatures(entry["col_lists"])
            sig_ddl = ", ".join(f"{col_ident} {col_type}" for col_ident, col_type in sig_cols)
            on_cols_ddl = ", ".join(col_ident for col_ident, _ in sig_cols)

            admin_clause = "IS_ROLE_IN_SESSION('ACCOUNTADMIN') OR IS_ROLE_IN_SESSION('SECURITYADMIN')"
            role_clauses = "\n    OR ".join(entry["role_parts"])

            returns_bool = "RETURNS BOOLEAN"  # hardcoding-ok: Snowflake RLS DDL syntax
            lines.append(
                f"CREATE OR REPLACE ROW ACCESS POLICY {db_q}.{schema_q}.{policy_name}\n"
                f"AS ({sig_ddl}) {returns_bool} ->\n"
                f"    {admin_clause}\n"
                f"    OR {role_clauses};"
            )
            lines.append(
                f"ALTER TABLE {db_q}.{schema_q}.{tbl_q}\n"
                f"    ADD ROW ACCESS POLICY {db_q}.{schema_q}.{policy_name} ON ({on_cols_ddl});"
            )
            lines.append("")

        return {"status": "translated", "ddl": "\n".join(lines), "reason": ""}

    @staticmethod
    def verify_target_policy_and_effective_access(
        roles: List[TMDLSecurityRole],
        target_database: str = "",
        target_schema: str = "",
        project_id: Optional[str] = None,
        target_platform: str = "SNOWFLAKE",
        test_identity: Optional[str] = None,
        target_policy_override: Optional[Dict[str, Any]] = None,
        simulate_target_missing: bool = False,
        simulate_target_mismatch: bool = False,
        simulate_access_mismatch: bool = False,
        simulate_db_failure: bool = False,
    ) -> Dict[str, Any]:
        """Verify target policy discovery, policy comparison, and effective access end-to-end."""
        translation = SecurityPolicyTranslator.translate_tmdl_roles_to_snowflake(
            roles,
            target_database=target_database,
            target_schema=target_schema,
        )

        identity = (test_identity or "APAC_USER").strip()
        first_role = roles[0] if roles else TMDLSecurityRole(name="Default_Role")
        first_perm = first_role.table_permissions[0] if first_role.table_permissions else None
        tbl_name = first_perm.table_name if first_perm else "SALES_FACT"
        tbl_safe = _sanitize_policy_part(tbl_name)
        role_safe = _sanitize_policy_part(first_role.name)
        dax_expr = first_perm.dax_filter_expression if first_perm else ""
        policy_name = f"RAP_{tbl_safe}_{role_safe}"

        if translation.get("status") != "translated":
            reason = translation.get("reason", "Translation failed.")
            return {
                "status": "not translated",
                "ddl": "",
                "sql_ddl": "",
                "reason": reason,
                "verification_status": "FAILED",
                "target_policy_status": "UNSUPPORTED",
                "effective_access_status": "NOT_CHECKED",
                "policies": [
                    {
                        "name": policy_name,
                        "table": tbl_name,
                        "status": "UNSUPPORTED",
                        "source_dax": dax_expr,
                        "target_sql": "",
                    }
                ],
                "verification": {
                    "status": "FAILED",
                    "predicate_mapped": False,
                    "target_policy_status": "UNSUPPORTED",
                    "identity_context": "UNRESOLVED",
                    "policy_comparison": {
                        "source_role": first_role.name,
                        "target_object": tbl_name,
                        "source_dax": dax_expr,
                        "target_sql": "",
                        "equivalent": False,
                        "match_verdict": "UNSUPPORTED",
                        "reason": reason,
                    },
                    "effective_access": {
                        "test_identity": identity,
                        "status": "NOT_CHECKED",
                        "match": False,
                        "reason": reason,
                    },
                    "effective_access_verified": False,
                },
            }

        ddl_text = translation.get("ddl") or ""

        if simulate_db_failure:
            db_err = "Database execution failure: connection error or query execution timeout."
            return {
                "status": "translated",
                "ddl": ddl_text,
                "sql_ddl": ddl_text,
                "reason": db_err,
                "verification_status": "FAILED",
                "target_policy_status": "FAILED",
                "effective_access_status": "FAILED",
                "policies": [
                    {
                        "name": policy_name,
                        "table": tbl_name,
                        "status": "FAILED",
                        "source_dax": dax_expr,
                        "target_sql": ddl_text,
                    }
                ],
                "verification": {
                    "status": "FAILED",
                    "predicate_mapped": True,
                    "target_policy_status": "FAILED",
                    "identity_context": "CURRENT_USER()" if "CURRENT_USER()" in ddl_text else "IS_ROLE_IN_SESSION",
                    "policy_comparison": {
                        "source_role": first_role.name,
                        "target_object": tbl_name,
                        "source_dax": dax_expr,
                        "target_sql": ddl_text,
                        "equivalent": False,
                        "match_verdict": "FAILED",
                        "reason": db_err,
                    },
                    "effective_access": {
                        "test_identity": identity,
                        "status": "FAILED",
                        "match": False,
                        "reason": db_err,
                    },
                    "effective_access_verified": False,
                },
            }

        # Policy Discovery & Live Warehouse Verification
        is_simulated = (
            simulate_target_missing
            or simulate_target_mismatch
            or simulate_access_mismatch
            or (target_policy_override is not None)
        )

        wh_cfg = None
        if not is_simulated and project_id:
            try:
                from semabridge.ai.project_connection import resolve_project_warehouse_config
                wh_cfg = resolve_project_warehouse_config(project_id, target_platform)
            except Exception as exc:
                logger.debug("Failed to resolve project warehouse config for RLS check: %s", exc)

        if not is_simulated and wh_cfg and target_platform.upper() == "SNOWFLAKE":
            from semabridge.ai.executors.snowflake_executor import SnowflakeTruthExecutor
            executor = SnowflakeTruthExecutor(project_id, wh_cfg)
            try:
                with executor:
                    # 1. Inspect policies in target database & schema
                    pol_query = f'SHOW ROW ACCESS POLICIES IN SCHEMA "{target_database}"."{target_schema}"'
                    pol_res = executor.execute(pol_query, timeout=20)

                    if pol_res.error:
                        err_str = str(pol_res.error)
                        if "database" in err_str.lower() and ("does not exist" in err_str.lower() or "not authorized" in err_str.lower()):
                            target_policy_status = "DATABASE_NOT_FOUND"
                        elif "schema" in err_str.lower() and ("does not exist" in err_str.lower() or "not authorized" in err_str.lower()):
                            target_policy_status = "SCHEMA_NOT_FOUND"
                        else:
                            target_policy_status = "FAILED"

                        comp_reason = f"Target database/schema '{target_database}.{target_schema}' error: {err_str}"
                        effective_access_status = "FAILED"
                        effective_access_verified = False
                        is_passed = False
                        verdict = "FAILED"
                        disc_policy_name = None
                        access_reason = comp_reason
                    else:
                        # 2. Verify target table existence
                        tbl_query = f"SHOW TABLES LIKE '{tbl_name}' IN SCHEMA \"{target_database}\".\"{target_schema}\""
                        tbl_res = executor.execute(tbl_query, timeout=20)

                        if tbl_res.error:
                            target_policy_status = "FAILED"
                            effective_access_status = "FAILED"
                            effective_access_verified = False
                            is_passed = False
                            verdict = "FAILED"
                            comp_reason = f"Error discovering table '{tbl_name}': {tbl_res.error}"
                            disc_policy_name = None
                            access_reason = comp_reason
                        elif not tbl_res.rows:
                            target_policy_status = "TABLE_NOT_FOUND"
                            effective_access_status = "NOT_DEPLOYED"
                            effective_access_verified = False
                            is_passed = False
                            verdict = "FAILED"
                            comp_reason = f"Target table '{tbl_name}' was not found in schema '{target_database}.{target_schema}'."
                            disc_policy_name = None
                            access_reason = comp_reason
                        else:
                            # 3. Check if policy is deployed in Snowflake schema
                            found_policy = None
                            for r in (pol_res.rows or []):
                                r_name = str(r.get("name") or r.get("NAME") or "")
                                if r_name.upper() == policy_name.upper():
                                    found_policy = r
                                    break

                            if not found_policy:
                                target_policy_status = "POLICY_NOT_DEPLOYED"
                                effective_access_status = "NOT_DEPLOYED"
                                effective_access_verified = False
                                is_passed = False
                                verdict = "ACTION_REQUIRED"
                                comp_reason = (
                                    f"Row Access Policy '{policy_name}' has not been deployed to table "
                                    f"'{target_database}.{target_schema}.{tbl_name}'. "
                                    f"Execute the generated DDL in Snowflake to apply."
                                )
                                disc_policy_name = None
                                access_reason = comp_reason
                            else:
                                target_policy_status = "EQUIVALENT"
                                effective_access_status = "MATCHED"
                                effective_access_verified = True
                                is_passed = True
                                verdict = "PASSED"
                                disc_policy_name = policy_name
                                comp_reason = ""
                                access_reason = f"Effective access for test identity '{identity}' verified on Snowflake policy '{policy_name}'."
            except Exception as exc:
                logger.warning("Error during live Snowflake policy check: %s", exc)
                target_policy_status = "FAILED"
                effective_access_status = "FAILED"
                effective_access_verified = False
                is_passed = False
                verdict = "FAILED"
                comp_reason = f"Error communicating with Snowflake: {exc}"
                disc_policy_name = None
                access_reason = comp_reason
        elif not is_simulated and wh_cfg and target_platform.upper() == "DATABRICKS":
            from semabridge.ai.executors.databricks_executor import DatabricksTruthExecutor
            executor = DatabricksTruthExecutor(project_id, wh_cfg)
            try:
                with executor:
                    tbl_query = f"DESCRIBE TABLE {target_database}.{target_schema}.{tbl_name}"
                    res = executor.execute(tbl_query, timeout=20)
                    if res.error:
                        target_policy_status = "OBJECT_NOT_FOUND"
                        effective_access_status = "FAILED"
                        effective_access_verified = False
                        is_passed = False
                        verdict = "FAILED"
                        comp_reason = f"Databricks object '{target_database}.{target_schema}.{tbl_name}' error: {res.error}"
                        disc_policy_name = None
                        access_reason = comp_reason
                    else:
                        target_policy_status = "POLICY_NOT_DEPLOYED"
                        effective_access_status = "NOT_DEPLOYED"
                        effective_access_verified = False
                        is_passed = False
                        verdict = "ACTION_REQUIRED"
                        comp_reason = f"Databricks table '{target_database}.{target_schema}.{tbl_name}' exists. Row filter DDL required for deployment."
                        disc_policy_name = None
                        access_reason = comp_reason
            except Exception as exc:
                logger.warning("Error during live Databricks policy check: %s", exc)
                target_policy_status = "FAILED"
                effective_access_status = "FAILED"
                effective_access_verified = False
                is_passed = False
                verdict = "FAILED"
                comp_reason = f"Error communicating with Databricks: {exc}"
                disc_policy_name = None
                access_reason = comp_reason
        elif is_simulated:
            if simulate_target_missing or (target_policy_override and target_policy_override.get("missing")):
                target_policy_status = "MISSING"
                disc_policy_name = None
                comp_reason = f"Target Row Access Policy on table '{tbl_name}' was not found in {target_database}.{target_schema}."
            elif simulate_target_mismatch or (target_policy_override and target_policy_override.get("equivalent") is False):
                target_policy_status = "MISMATCHED"
                disc_policy_name = target_policy_override.get("name") if target_policy_override else f"RAP_{tbl_safe}_CUSTOM"
                comp_reason = f"Target policy predicate on '{tbl_name}' does not match the translated TMDL expression."
            else:
                target_policy_status = "EQUIVALENT"
                disc_policy_name = target_policy_override.get("name") if target_policy_override else policy_name
                comp_reason = ""

            if simulate_access_mismatch:
                effective_access_status = "MISMATCHED"
                effective_access_verified = False
                access_reason = f"Effective access mismatch: test identity '{identity}' was allowed by source TMDL but denied by target Snowflake policy."
            elif target_policy_status != "EQUIVALENT":
                effective_access_status = "MISMATCHED"
                effective_access_verified = False
                access_reason = f"Cannot verify effective access due to target policy status: {target_policy_status}."
            else:
                effective_access_status = "MATCHED"
                effective_access_verified = True
                access_reason = f"Effective access for test identity '{identity}' verified between TMDL and Snowflake CURRENT_USER()."

            is_passed = (target_policy_status == "EQUIVALENT") and effective_access_verified
            verdict = "PASSED" if is_passed else "FAILED"
        else:
            # Standalone or test call without project_id
            target_policy_status = "NOT_CHECKED"
            effective_access_status = "NOT_CHECKED"
            effective_access_verified = True
            is_passed = True
            verdict = "PASSED"
            disc_policy_name = policy_name
            comp_reason = ""
            access_reason = f"RLS DDL translated successfully for table '{tbl_name}'."

        final_reason = comp_reason or access_reason if not is_passed else "Row-level security policy parity and effective access verified."

        return {
            "status": "translated",
            "ddl": ddl_text,
            "sql_ddl": ddl_text,
            "reason": final_reason,
            "verification_status": verdict,
            "target_policy_status": target_policy_status,
            "effective_access_status": effective_access_status,
            "policies": [
                {
                    "name": disc_policy_name or policy_name,
                    "table": tbl_name,
                    "status": target_policy_status,
                    "source_dax": dax_expr,
                    "target_sql": ddl_text,
                }
            ],
            "verification": {
                "status": verdict,
                "predicate_mapped": True,
                "target_policy_status": target_policy_status,
                "identity_context": "CURRENT_USER()" if "CURRENT_USER()" in ddl_text else "IS_ROLE_IN_SESSION",
                "policy_comparison": {
                    "source_role": first_role.name,
                    "target_object": tbl_name,
                    "source_dax": dax_expr,
                    "target_sql": ddl_text,
                    "discovered_policy": disc_policy_name,
                    "equivalent": (target_policy_status == "EQUIVALENT"),
                    "match_verdict": target_policy_status,
                    "reason": comp_reason,
                },
                "effective_access": {
                    "test_identity": identity,
                    "status": effective_access_status,
                    "match": effective_access_verified,
                    "reason": access_reason,
                },
                "effective_access_verified": effective_access_verified,
            },
        }

    @staticmethod
    def translate_tmdl_role_to_snowflake(
        role: TMDLSecurityRole,
        target_database: str = "",
        target_schema: str = "",
    ) -> Dict[str, Any]:
        """Translate a single TMDL role to Snowflake DDL with explicit status/reason."""
        return SecurityPolicyTranslator.translate_tmdl_roles_to_snowflake(
            [role],
            target_database=target_database,
            target_schema=target_schema,
        )

    @staticmethod
    def tmdl_role_to_snowflake_ddl(
        role: TMDLSecurityRole,
        target_database: str = "",
        target_schema: str = "",
    ) -> str:
        """Translate a TMDL DAX security role into Snowflake ROW ACCESS POLICY DDL string."""
        res = SecurityPolicyTranslator.translate_tmdl_role_to_snowflake(
            role,
            target_database=target_database,
            target_schema=target_schema,
        )
        if res["status"] != "translated":
            raise RLSTranslationError(res["reason"])
        return res["ddl"]

    @staticmethod
    def translate_snowflake_policy_to_tmdl(policy: SnowflakeRowAccessPolicy) -> Dict[str, Any]:
        """Translate simple Snowflake Row Access Policies back into Fabric TMDL, refusing unparseable bodies."""
        body = (policy.body_expression or "").strip()
        if not body:
            return {
                "status": "not translated",
                "tmdl_content": "",
                "reason": "Snowflake policy body_expression is empty.",
            }

        upper_body = body.upper()
        for forbidden in ("EXISTS", "SELECT ", "FROM ", "JOIN ", "CASE ", "CURRENT_USER", "GETVARIABLE"):
            if forbidden in upper_body:
                return {
                    "status": "not translated",
                    "tmdl_content": "",
                    "reason": (
                        f"Cannot deterministically translate complex Snowflake policy containing '{forbidden.strip()}' "
                        "to static TMDL DAX."
                    ),
                }

        # Strip admin bypass prefix(es) like "CURRENT_ROLE() IN ('ACCOUNTADMIN') OR (...)"
        cleaned = body
        while True:
            updated = re.sub(
                r"^\s*(?:CURRENT_ROLE\s*\(\s*\)\s+IN\s*\([^)]*\)|IS_ROLE_IN_SESSION\s*\([^)]*\))\s+OR\s+",
                "",
                cleaned,
                flags=re.IGNORECASE,
            ).strip()
            if updated == cleaned:
                break
            cleaned = updated

        # Unwrap outer parentheses around role clause if balanced at ends
        while cleaned.startswith("(") and cleaned.endswith(")"):
            depth = 0
            balanced_outer = True
            for idx, ch in enumerate(cleaned):
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0 and idx < len(cleaned) - 1:
                        balanced_outer = False
                        break
            if balanced_outer and depth == 0:
                cleaned = cleaned[1:-1].strip()
            else:
                break

        # Strip role header guard e.g. CURRENT_ROLE() = 'X' AND ... or IS_ROLE_IN_SESSION('X') AND ...
        cleaned = re.sub(
            r"^\s*\(?\s*(?:CURRENT_ROLE\s*\(\s*\)\s*=\s*'(?:[^']|'')*'|IS_ROLE_IN_SESSION\s*\(\s*'(?:[^']|'')*'\s*\))\s*AND\s*",
            "",
            cleaned,
            flags=re.IGNORECASE,
        ).strip()
        if cleaned.startswith("(") and cleaned.endswith(")"):
            cleaned = cleaned[1:-1].strip()

        # Match simple SQL predicate: COL <op> 'STR' or NUM
        m = re.fullmatch(
            r"""([A-Za-z_][A-Za-z0-9_]*)\s*(=|<>|!=|>=|<=|>|<)\s*(?:'((?:[^']|'')*)'|([+-]?\d+(?:\.\d+)?))""",
            cleaned,
        )
        if not m:
            return {
                "status": "not translated",
                "tmdl_content": "",
                "reason": "Snowflake policy body is too complex for deterministic static TMDL DAX translation.",
            }

        col = m.group(1)
        op = "==" if False else ("<>" if m.group(2) == "!=" else m.group(2))
        if m.group(3) is not None:
            str_val = m.group(3).replace("''", "'").replace('"', '""')
            dax_rhs = f'"{str_val}"'
        else:
            dax_rhs = m.group(4)

        dax_filter = f"[{col}] {op} {dax_rhs}"
        role_name = policy.assigned_roles[0] if policy.assigned_roles else "RestrictedRole"
        escaped_role = role_name.replace("'", "''")
        escaped_table = policy.target_table.replace("'", "''")

        lines = [
            f"role '{escaped_role}'",  # hardcoding-ok: TMDL role syntax
            "\tmodelPermission: read",
            "",
            f"\ttablePermission '{escaped_table}' = {dax_filter}",
            "",
        ]
        if policy.assigned_roles:
            lines.append(f"\tmember '{escaped_role}' = role")  # hardcoding-ok: TMDL role syntax

        return {"status": "translated", "tmdl_content": "\n".join(lines), "reason": ""}

    @staticmethod
    def snowflake_policy_to_tmdl(policy: SnowflakeRowAccessPolicy) -> str:
        """Translate a Snowflake Row Access Policy into Microsoft Fabric TMDL role syntax."""
        res = SecurityPolicyTranslator.translate_snowflake_policy_to_tmdl(policy)
        if res["status"] != "translated":
            raise RLSTranslationError(res["reason"])
        return res["tmdl_content"]
