"""Draft BI-Truth questions from a model's DEPLOYED, VERIFIED metric views.

Everything comes from the verified deploy bundle (manifest + the exact view
definitions that were deployed), not from the latest plan on disk, so cases
always match what is live:

* expected SQL uses the target names: ``SELECT MEASURE(`revenue_won`) ...``;
* expected DAX uses the Power BI names: the measure's original label and the
  field's original table and column label (labels are kept as the first
  synonym when a display name was qualified);
* a case names the exact view and measure it tests;
* approximate measures (their comment carries "approximate: ...") get a case
  sliced by the column their filter reads, where one is visible.

The expected ANSWER is never produced here: Power BI computes it at run time.
"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from semabridge.ai.bi_truth.base import TableRef, TruthCaseSource, TruthContext

PREFERRED_DIMS = ("region", "status", "category", "type", "country", "segment", "territory", "industry",
                  "severity", "origin", "channel", "stage", "gender", "department", "state", "city", "product")
_PART = re.compile(r"`((?:[^`]|``)+)`|\b(source)\b")
_GENERATED = re.compile(r"^(SUM|AVG|AVERAGE|MIN|MAX|COUNT|DISTINCTCOUNT|DISTINCT_COUNT)_OF_", re.I)
_AGG_EXPR = re.compile(r"^\s*(SUM|AVG|MIN|MAX|COUNT)\s*\(\s*(DISTINCT\s+)?(?:(`(?:[^`]|``)+`)|(source))\.`((?:[^`]|``)+)`"
                       r"(?:\s*::\s*[A-Za-z_]+(?:\(\s*\d+(?:\s*,\s*\d+)?\s*\))?)?\s*\)\s*$", re.I)
_DAX_AGG = {"SUM": "SUM", "AVG": "AVERAGE", "MIN": "MIN", "MAX": "MAX", "COUNT": "COUNT"}
_FILTER = re.compile(r"WHEN\s*\(*\s*(source|`(?:[^`]|``)+`)\.`((?:[^`]|``)+)`\s*(?:=|<>|!=|\bIN\b)", re.I)


# --- quoting ------------------------------------------------------------------------------------

def sql_name(fqn: str) -> str:
    return ".".join("`" + p.replace("`", "``") + "`" for p in str(fqn).split("."))


def _ident(name: str) -> str:
    return "`" + str(name).replace("`", "``") + "`"


def dax_table(name: str) -> str:
    return "'" + str(name).replace("'", "''") + "'"


def dax_bracket(name: str) -> str:
    return "[" + str(name).replace("]", "]]") + "]"


def dax_string(text: str) -> str:
    return '"' + str(text).replace('"', '""') + '"'


def dax_count(dataset: str) -> str:
    return f'EVALUATE ROW("value", COUNTROWS({dax_table(dataset)}))'


def sql_count(location: str) -> str:
    return f"SELECT COUNT(*) AS `value` FROM {sql_name(location)}"


# --- reading the deployed bundle ------------------------------------------------------------------

def _parts(expr: str) -> List[str]:
    return [a.replace("``", "`") if a else b for a, b in _PART.findall(str(expr or ""))]


def _first_label(item: Mapping[str, Any]) -> str:
    syn = item.get("synonyms") or []
    return str(syn[0]) if syn else str(item.get("display_name") or item.get("name") or "")


def _join_sources(doc: Mapping[str, Any]) -> Dict[str, str]:
    """{alias: table} for every join (nested too), plus source."""
    out = {"source": str(doc.get("source") or "")}

    def walk(joins: Any) -> None:
        for j in joins or []:
            out[str(j.get("name"))] = str(j.get("source") or "")
            walk(j.get("joins"))

    walk(doc.get("joins"))
    return out


class DeployedViewsCaseSource(TruthCaseSource):
    def __init__(self, store: Any, *, space_locator: Optional[Callable[[str, str], Optional[str]]] = None,
                 fingerprint_for: Optional[Callable[[str, str], Optional[str]]] = None,
                 model_label_for: Optional[Callable[[str, str], str]] = None, base: Path = Path(".")) -> None:
        self.store = store
        self.space_locator = space_locator
        self.fingerprint_for = fingerprint_for
        self.model_label_for = model_label_for
        self.base = Path(base)
        self._views: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}

    # -- context ---------------------------------------------------------------------------------

    def context(self, project_id: str, model_key: str) -> TruthContext:
        from semabridge.target_backends.databricks.deployed_views import deployed_model
        from semabridge.target_backends.databricks.genie.space_sync import latest_record
        from semabridge.target_backends.databricks.guard import normalize_name

        model = deployed_model(project_id, model_key, store=self.store, base=self.base)
        ctx = TruthContext(project_id=str(project_id), model_key=str(model_key or ""),
                           model_label=(self.model_label_for(project_id, model_key) if self.model_label_for
                                        else str(model_key or "")) or "Model")
        ctx.problems = [f"{x['fqn']}: {x['reason']}" for x in model.left_out]
        folders = self.store.bundle_dirs(project_id, model_key)
        views: List[Dict[str, Any]] = []
        tables: Dict[str, TableRef] = {}
        security = set()
        revisions = set()
        for dv in model.views:
            folder = folders.get(int(dv.plan_revision))
            bundle = self.base / folder / "views" / str(int(dv.plan_revision))
            try:
                manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
                item = next(v for v in manifest.get("views") or [] if normalize_name(v.get("fqn") or "") == dv.fqn)
                import yaml

                doc = yaml.safe_load((bundle / str(item["file"])).read_text(encoding="utf-8")) or {}
            except Exception as exc:
                ctx.problems.append(f"{dv.fqn}: its deployed definition could not be read ({type(exc).__name__})")
                continue
            revisions.add(int(dv.plan_revision))
            by_location: Dict[str, Dict[str, Any]] = {}
            for t in manifest.get("tables") or []:
                if t.get("catalog") and t.get("schema") and t.get("name"):
                    loc = f"{t['catalog']}.{t['schema']}.{t['name']}".lower()
                    by_location[loc] = t
            for code in (b.get("code") for b in manifest.get("blockers") or []):
                if code in ("security_roles_present", "security_roles_unknown"):
                    security.add(code)
            aliases = {a: normalize_name(src) for a, src in _join_sources(doc).items() if src}
            for loc in set(aliases.values()):
                t = by_location.get(loc)
                if t is not None:
                    tables[loc] = TableRef(dataset=str(t["dataset"]), location=loc,
                                           kind="real" if t.get("status") == "bound" else "placeholder")
            views.append({"view": dv.view, "fqn": dv.fqn, "doc": doc, "aliases": aliases,
                          "by_location": by_location})
        self._views[(str(project_id), str(model_key or ""))] = views
        ctx.tables = sorted(tables.values(), key=lambda t: t.dataset)
        ctx.plan_revision = max(revisions) if revisions else None
        if len(revisions) > 1:
            ctx.problems.append(f"views come from different deployed revisions: {sorted(revisions)}")
        ctx.security = ("present" if "security_roles_present" in security
                        else "unknown" if "security_roles_unknown" in security else "none")
        measures = [m for v in views for m in (v["doc"].get("measures") or [])]
        ctx.measures_total = len(measures)
        ctx.approximate_total = sum(1 for m in measures if "approximate" in str(m.get("comment") or "").lower())
        rec = latest_record(self.store, project_id, model_key)
        ctx.ai_space_id = (self.space_locator(project_id, model_key) if self.space_locator
                           else (rec.space_id if rec else None))
        if rec is not None and rec.space_id == ctx.ai_space_id:
            ctx.ai_config_hash = rec.sent or None
            included = rec.details.get("included")
            ctx.ai_views = tuple(normalize_name(x) for x in included) if isinstance(included, list) else None
        ctx.source_fingerprint = self.fingerprint_for(project_id, model_key) if self.fingerprint_for else None
        return ctx

    # -- cases -----------------------------------------------------------------------------------

    def build_cases(self, ctx: TruthContext, limit: int = 60) -> List[Dict[str, Any]]:
        views = self._views.get((ctx.project_id, ctx.model_key))
        if views is None:
            self.context(ctx.project_id, ctx.model_key)
            views = self._views.get((ctx.project_id, ctx.model_key)) or []
        candidates: List[Tuple[int, Dict[str, Any]]] = []
        for v in views:
            fields = [f for f in (self._field(v, f) for f in v["doc"].get("fields") or []) if f]
            default_dim = self._default_dim(fields)
            for m in v["doc"].get("measures") or []:
                candidates += self._measure_cases(ctx, v, m, fields, default_dim)
        candidates.sort(key=lambda pc: pc[0])
        chosen = [c for _p, c in candidates[:max(0, int(limit))]]
        chosen.sort(key=lambda c: (c["view"], c["measure"], c["kind"] != "total", c["kind"]))
        return chosen

    def _field(self, v: Dict[str, Any], f: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
        parts = _parts(f.get("expr") or "")
        if len(parts) < 2:
            return None                                  # a computed field: not used as a breakdown
        alias, column = parts[-2], parts[-1]
        loc = v["aliases"].get(alias)
        table = v["by_location"].get(loc or "")
        if table is None:
            return None
        ctype = next((str(c.get("type") or "") for c in table.get("columns") or [] if c.get("name") == column), "")
        return {"field": str(f.get("name")), "alias": alias, "column": column, "type": ctype.upper(),
                "dataset": str(table["dataset"]), "label": _first_label(f)}

    @staticmethod
    def _default_dim(fields: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        strings = [f for f in fields if f["type"] == "STRING"
                   and not re.search(r"(^|_)(id|seq|key|code|guid|number)$", f["field"])]
        for word in PREFERRED_DIMS:
            hit = next((f for f in strings if f["field"] == word or f["field"].endswith("_" + word)), None)
            if hit:
                return hit
        return sorted(strings, key=lambda f: f["field"])[0] if strings else None

    def _head(self, ctx: TruthContext, v: Dict[str, Any], m: Mapping[str, Any], source: str = "deployed_views") -> Dict:
        name, label = str(m.get("name")), _first_label(m)
        comment = str(m.get("comment") or "")
        notes = []
        if "current date" in comment.lower():
            notes.append("date-relative: Power BI and Databricks must agree on today's date and have data for it")
        head = {"model_key": ctx.model_key, "plan_revision": ctx.plan_revision,
                "view": v["view"], "view_fqn": v["fqn"], "measure": name, "measure_label": label,
                "metric_name": label, "domain": ctx.model_label, "approximate": "approximate" in comment.lower(),
                "approx_reason": comment.split("approximate:", 1)[1].strip() if "approximate:" in comment else "",
                "notes": notes, "source": source, "dax_value": dax_bracket(label)}
        agg = self._column_aggregation(v, m, label)
        if agg is not None:
            # Not a Power BI measure: SemaBridge made it from a column's default summarization
            # (SUM_OF_VALUE ...). Power BI's answer is the same aggregation of that column.
            head["column_aggregation"] = agg
            if agg.get("dax"):
                head["dax_value"] = agg["dax"]
                notes.append(f"not a Power BI measure: the {agg['function']} of {agg['dataset']}[{agg['column']}] "
                             "(the column's default summarization)")
            else:
                head["dax_value"] = ""
                notes.append("not a Power BI measure (a column's default summarization) and the column's Power BI "
                             "name is not known: enter its Power BI value, or use a baseline")
        return head

    def _column_aggregation(self, v: Dict[str, Any], m: Mapping[str, Any], label: str) -> Optional[Dict[str, Any]]:
        """{function, dataset, column, dax} for a generated column-aggregation measure, else None."""
        if not _GENERATED.match(label):
            return None
        hit = _AGG_EXPR.match(str(m.get("expr") or ""))
        if not hit:
            return None
        func, distinct = hit.group(1).upper(), bool(hit.group(2))
        alias = (hit.group(3) or hit.group(4) or "source").strip("`").replace("``", "`")
        column = hit.group(5).replace("``", "`")
        dax_func = "DISTINCTCOUNTNOBLANK" if distinct else _DAX_AGG.get(func)
        table = v["by_location"].get(v["aliases"].get(alias) or "")
        field = next((f for f in (self._field(v, f) for f in v["doc"].get("fields") or [])
                      if f and f["alias"] == alias and f["column"] == column), None)
        out = {"function": dax_func or func, "dataset": str(table["dataset"]) if table else "",
               "column": field["label"] if field else "", "dax": ""}
        if dax_func and table is not None and field is not None:
            out["dax"] = f"{dax_func}({dax_table(out['dataset'])}{dax_bracket(out['column'])})"
        return out

    def _measure_cases(self, ctx: TruthContext, v: Dict[str, Any], m: Mapping[str, Any],
                       fields: List[Dict[str, Any]], default_dim: Optional[Dict[str, Any]]) -> List[Tuple[int, Dict]]:
        head = self._head(ctx, v, m)
        approx = head["approximate"]
        out: List[Tuple[int, Dict]] = []
        rank = 0 if approx else 1
        out.append((rank, self._total(head, v)))
        if default_dim:
            out.append((rank + 2, self._slice(head, v, default_dim, "slice")))
        if approx:
            hit = _FILTER.search(str(m.get("expr") or ""))
            if hit:
                alias = hit.group(1).strip("`").replace("``", "`")
                col = hit.group(2).replace("``", "`")
                fdim = next((f for f in fields if f["alias"] == alias and f["column"] == col), None)
                if fdim and (not default_dim or fdim["field"] != default_dim["field"]):
                    case = self._slice(head, v, fdim, "filter_slice")
                    case["notes"] = head["notes"] + [f"sliced by the column its filter reads ({fdim['label']}): "
                                                     "where a different outside filter applies, CALCULATE may differ"]
                    out.append((0, case))
        return out

    # -- one question from a spec (added by hand, or re-built after a re-deploy) ------------------

    def catalog(self, ctx: TruthContext) -> List[Dict[str, Any]]:
        """The deployed views' measures and fields, in Power BI terms, for building questions by hand."""
        out = []
        for v in self._views_for(ctx):
            fields = [f for f in (self._field(v, f) for f in v["doc"].get("fields") or []) if f]
            out.append({"view": v["view"], "view_fqn": v["fqn"],
                        "measures": [{"name": str(m.get("name")), "label": _first_label(m),
                                      "approximate": "approximate" in str(m.get("comment") or "").lower()}
                                     for m in v["doc"].get("measures") or []],
                        "fields": [{"field": f["field"], "dataset": f["dataset"], "column": f["label"],
                                    "type": f["type"], "date": f["type"] in ("DATE", "TIMESTAMP", "TIMESTAMP_NTZ")}
                                   for f in fields]})
        return out

    def build_case(self, ctx: TruthContext, spec: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
        """A case from {measure_label, kind: total|slice, dimension: {dataset, column},
        period: {dataset, column, start, end}, question?, view_fqn?}, in Power BI terms,
        against what is deployed now. None when the measure, breakdown or period
        field is not in a deployed view."""
        label = str(spec.get("measure_label") or "").strip().casefold()
        kind = "slice" if spec.get("kind") in ("slice", "filter_slice") else "total"
        found = []
        for v in self._views_for(ctx):
            for m in v["doc"].get("measures") or []:
                if _first_label(m).strip().casefold() == label:
                    found.append((v, m))
        if not found:
            return None
        found.sort(key=lambda vm: vm[0]["fqn"] != spec.get("view_fqn"))     # the named view first
        for v, m in found:
            fields = [f for f in (self._field(v, f) for f in v["doc"].get("fields") or []) if f]
            dim = _match_field(fields, spec.get("dimension")) if kind == "slice" else None
            if kind == "slice" and dim is None:
                continue
            period = None
            if spec.get("period"):
                p = spec["period"]
                pf = _match_field(fields, p)
                if pf is None or pf["type"] not in ("DATE", "TIMESTAMP", "TIMESTAMP_NTZ"):
                    continue
                period = {"field": pf["field"], "dataset": pf["dataset"], "column": pf["label"],
                          "start": str(p.get("start")), "end": str(p.get("end"))}
            head = self._head(ctx, v, m, source=str(spec.get("source") or "manual_spec"))
            case = self._total(head, v, period) if kind == "total" else self._slice(head, v, dim, "slice", period)
            if spec.get("question"):
                case["question"] = str(spec["question"])
            return case
        return None

    def _views_for(self, ctx: TruthContext) -> List[Dict[str, Any]]:
        views = self._views.get((ctx.project_id, ctx.model_key))
        if views is None:
            self.context(ctx.project_id, ctx.model_key)
            views = self._views.get((ctx.project_id, ctx.model_key)) or []
        return views

    # -- the SQL and DAX of one question ------------------------------------------------------------

    @staticmethod
    def _total(head: Dict[str, Any], v: Dict[str, Any], period: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        name, label, value = head["measure"], head["measure_label"], head.get("dax_value", dax_bracket(head["measure_label"]))
        sql_where, dax_filter, words, notes = _period_parts(period, head)
        dax = (f"EVALUATE ROW(\"value\", CALCULATE({value}, {dax_filter}))" if period
               else f"EVALUATE ROW(\"value\", {value})") if value else ""
        return dict(head, kind="total", dimension=None, period=period, notes=notes,
                    question=f"What is the total {label}{words}?",
                    expected_sql=f"SELECT MEASURE({_ident(name)}) AS `value` FROM {sql_name(v['fqn'])}{sql_where}",
                    expected_dax=dax)

    @staticmethod
    def _slice(head: Dict[str, Any], v: Dict[str, Any], dim: Dict[str, Any], kind: str,
               period: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        name, label, value = head["measure"], head["measure_label"], head.get("dax_value", dax_bracket(head["measure_label"]))
        col = f"{dax_table(dim['dataset'])}{dax_bracket(dim['label'])}"
        sql_where, dax_filter, words, notes = _period_parts(period, head)
        filter_arg = f"{dax_filter}, " if period else ""
        return dict(head, kind=kind, period=period, notes=notes,
                    dimension={"field": dim["field"], "dataset": dim["dataset"], "column": dim["label"],
                               "label": dim["label"], "type": dim.get("type") or ""},
                    question=f"What is {label} by {dim['label']}{words}?",
                    expected_sql=(f"SELECT {_ident(dim['field'])} AS `dim`, MEASURE({_ident(name)}) AS `value` "
                                  f"FROM {sql_name(v['fqn'])}{sql_where} GROUP BY ALL"),
                    expected_dax=(f"EVALUATE SELECTCOLUMNS(SUMMARIZECOLUMNS({col}, {filter_arg}\"value\", "
                                  f"{value}), \"dim\", {col}, \"value\", [value])") if value else "")


def _match_field(fields: List[Dict[str, Any]], want: Any) -> Optional[Dict[str, Any]]:
    """The view field for a Power BI column {dataset, column} (case-insensitive)."""
    if not isinstance(want, Mapping):
        return None
    ds, col = str(want.get("dataset") or "").casefold(), str(want.get("column") or "").casefold()
    return next((f for f in fields if f["dataset"].casefold() == ds and f["label"].casefold() == col), None)


def _period_parts(period: Optional[Dict[str, Any]], head: Dict[str, Any]) -> Tuple[str, str, str, List[str]]:
    """(SQL WHERE, DAX filter, question words, notes) for a fixed period: from the start
    date to the end date, both included (a timestamp counts for its whole day)."""
    notes = list(head.get("notes") or [])
    if not period:
        return "", "", "", notes
    start, end = date.fromisoformat(period["start"]), date.fromisoformat(period["end"])
    after = end + timedelta(days=1)
    col = f"{dax_table(period['dataset'])}{dax_bracket(period['column'])}"
    f = _ident(period["field"])
    sql = f" WHERE {f} >= DATE'{start.isoformat()}' AND {f} < DATE'{after.isoformat()}'"
    dax = (f"FILTER(ALL({col}), {col} >= DATE({start.year}, {start.month}, {start.day}) && "
           f"{col} < DATE({after.year}, {after.month}, {after.day}))")
    words = f" from {start.isoformat()} to {end.isoformat()} ({period['column']})"
    if any(n.startswith("date-relative") for n in notes):
        notes.append("fixed period: this measure also uses today's date in Databricks, which a period filter "
                     "does not pin; a difference may come from that")
    return sql, dax, words, notes
