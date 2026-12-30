"""
Pure-Python Best Practice Analyzer (BPA) - Focused 14-Rule Engine for Power BI & Fabric Models.

Design rules:
- Strictly 14 high-signal rules (7 P1 visible, 7 P2 collapsed by default).
- P0 remains reserved for existing security & broken-reference findings in `analyzer.py`.
- Zero duplication with existing `analyzer.py` rules (bidirectional relationships, Auto Date/Time,
  RLS bypass, hidden filters, stale bookmarks, implicit measures, overloaded pages, unused audit).
- Partial TMDL awareness: on `.pbix` imports where properties like `dataCategory`, `summarizeBy`,
  `isAvailableInMdx`, or visibility are not emitted, rules return `not_evaluated` rather than false
  pass/fail alerts.
- Strictly O(n) single-pass string/regex scanning (ReDoS-safe).
- Categorical verdict only (`Healthy` / `Needs attention` / `Action required`), no numeric 0-100 score.
"""

from __future__ import annotations

import collections
import re
from typing import Any

_TIME_INTEL_RE = re.compile(
    r"\b(?:TOTALYTD|TOTALQTD|TOTALMTD|SAMEPERIODLASTYEAR|DATEADD|DATESYTD|DATESQTD|DATESMTD|"
    r"PARALLELPERIOD|PREVIOUSYEAR|PREVIOUSQUARTER|PREVIOUSMONTH|NEXTYEAR|NEXTQUARTER|NEXTMONTH|"
    r"OPENINGBALANCEYEAR|CLOSINGBALANCEYEAR|DATESBETWEEN|DATESINPERIOD)\s*\(",
    re.I,
)
_USERELATIONSHIP_RE = re.compile(r"\bUSERELATIONSHIP\s*\(([^)]*)\)", re.I)
_EVALUATEANDLOG_RE = re.compile(r"\bEVALUATEANDLOG\s*\(", re.I)
_IFERROR_RE = re.compile(r"\bIFERROR\s*\(", re.I)
_CALCULATE_RE = re.compile(r"\bCALCULATE(?:TABLE)?\s*\(", re.I)
_FILTER_CALL_RE = re.compile(r"\bFILTER\s*\(", re.I)
_ALL_WRAPPER_RE = re.compile(r"^(?:ALL|ALLSELECTED|ALLEXCEPT|ALLNOBLANKROW)\s*\(\s*([^,)]+)\s*\)$", re.I)


def _strip_dax_comments_and_strings(expr: str) -> str:
    """Single-pass O(n) stripper removing DAX strings and comments (`//`, `--`, `/* */`) so regex checks never hit comments."""
    out: list[str] = []
    i = 0
    n = len(expr)
    while i < n:
        ch = expr[i]
        nxt = expr[i + 1] if i + 1 < n else ""
        if ch == '"':
            out.append(" ")
            i += 1
            while i < n:
                if expr[i] == '"':
                    if i + 1 < n and expr[i + 1] == '"':
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        if (ch == "/" and nxt == "/") or (ch == "-" and nxt == "-"):
            out.append(" ")
            i += 2
            while i < n and expr[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            out.append(" ")
            i += 2
            end = expr.find("*/", i)
            i = (end + 2) if end != -1 else n
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _has_filter_whole_table_in_calculate(cleaned_dax: str, table_names_low: set[str]) -> bool:
    """Detect `FILTER(Table, ...)` or `FILTER(ALL(Table), ...)` passed as a filter argument inside `CALCULATE(...)`."""
    if not cleaned_dax or not table_names_low:
        return False
    if "calculate" not in cleaned_dax.lower() or "filter" not in cleaned_dax.lower():
        return False

    n = len(cleaned_dax)
    for cm in _CALCULATE_RE.finditer(cleaned_dax):
        # Walk balanced parens of CALCULATE(...)
        start = cm.end()
        depth = 1
        i = start
        first_comma = -1
        while i < n and depth > 0:
            c = cleaned_dax[i]
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
            elif c == "," and depth == 1 and first_comma == -1:
                first_comma = i
            i += 1
        if first_comma == -1:
            continue
        filter_args_slice = cleaned_dax[first_comma + 1 : max(first_comma + 1, i - 1)]
        for fm in _FILTER_CALL_RE.finditer(filter_args_slice):
            # Extract first argument of FILTER(...)
            fstart = fm.end()
            fdepth = 1
            j = fstart
            while j < len(filter_args_slice) and fdepth > 0:
                fc = filter_args_slice[j]
                if fc == "(":
                    fdepth += 1
                elif fc == ")":
                    fdepth -= 1
                elif fc == "," and fdepth == 1:
                    break
                j += 1
            first_arg = filter_args_slice[fstart:j].strip()
            if not first_arg:
                continue
            am = _ALL_WRAPPER_RE.match(first_arg)
            if am:
                first_arg = am.group(1).strip()
            # If argument contains `[` it's a column reference (e.g. ALL(Sales[Color])), not a whole table
            if "[" in first_arg:
                continue
            unquoted = first_arg.strip("'").replace("''", "'").strip().lower()
            if unquoted in table_names_low:
                return True
    return False


def _has_raw_division(cleaned_dax: str) -> bool:
    """Return True if cleaned DAX (strings & comments stripped) contains a binary `/` division operator."""
    return "/" in cleaned_dax


def _norm_dax_for_dupe(cleaned_dax: str) -> str:
    return re.sub(r"\s+", " ", cleaned_dax).strip().lower()


def _unquote_col_ref(raw: str) -> tuple[str, str]:
    s = raw.strip()
    idx = s.rfind("[")
    if idx <= 0 or not s.endswith("]"):
        return "", ""
    t = s[:idx].strip().strip("'").replace("''", "'").lower()
    c = s[idx + 1 : -1].strip().lower()
    return t, c


def run_bpa_rules(
    parsed: dict[str, Any],
    *,
    vpax_metrics: dict[str, Any] | None = None,
    is_partial_tmdl: bool = False,
    existing_critical_count: int = 0,
    existing_warn_count: int = 0,
) -> dict[str, Any]:
    """Evaluate the focused 14-rule BPA set on one semantic model."""
    tables = [t for t in (parsed.get("tables") or []) if not t.get("auto_date")]
    relationships = list(parsed.get("relationships") or [])
    table_names_low = {(t.get("name") or "").strip().lower() for t in tables if t.get("name")}

    col_dtype_by_low: dict[tuple[str, str], str] = {}
    col_obj_by_low: dict[tuple[str, str], dict[str, Any]] = {}
    for tbl in tables:
        tl = (tbl.get("name") or "").strip().lower()
        for col in tbl.get("columns") or []:
            cl = (col.get("name") or "").strip().lower()
            if tl and cl:
                col_dtype_by_low[(tl, cl)] = (col.get("data_type") or "").strip().lower()
                col_obj_by_low[(tl, cl)] = {"table": tbl["name"], **col}

    vpax_cols_low: dict[tuple[str, str], dict[str, Any]] = {}
    if isinstance(vpax_metrics, dict):
        for c in (vpax_metrics.get("columns") or {}).values():
            if isinstance(c, dict):
                tl = (c.get("table") or "").strip().lower()
                cl = (c.get("column") or "").strip().lower()
                if tl and cl:
                    vpax_cols_low[(tl, cl)] = c

    # Collect all DAX expressions (measures, calc cols, calc items, UDFs)
    all_measures: list[tuple[str, dict[str, Any], str]] = []
    all_dax_blobs: list[tuple[str, str]] = []
    for tbl in tables:
        tname = tbl["name"]
        for m in tbl.get("measures") or []:
            cleaned = _strip_dax_comments_and_strings(m.get("expr") or "")
            all_measures.append((tname, m, cleaned))
            all_dax_blobs.append((f"{tname}[{m['name']}]", cleaned))
        for c in tbl.get("columns") or []:
            if c.get("expr"):
                all_dax_blobs.append((f"{tname}[{c['name']}]", _strip_dax_comments_and_strings(c["expr"])))
        for ci in tbl.get("calculation_items") or []:
            if ci.get("expr"):
                all_dax_blobs.append((f"{tname}.{ci.get('name', '')}", _strip_dax_comments_and_strings(ci["expr"])))
    for fn in parsed.get("functions") or []:
        if fn.get("expr"):
            all_dax_blobs.append((f"Function {fn.get('name', '')}", _strip_dax_comments_and_strings(fn["expr"])))

    rules_out: list[dict[str, Any]] = []
    not_evaluated: list[dict[str, str]] = []

    def _add_rule(
        rule_id: str,
        tier: str,
        category: str,
        title: str,
        why: str,
        fix_hint: str,
        objects: list[str],
    ) -> None:
        if not objects:
            return
        deduped = list(dict.fromkeys(objects))
        rules_out.append(
            {
                "rule_id": rule_id,
                "tier": tier,
                "severity": "warn" if tier == "P1" else "info",
                "category": category,
                "title": title,
                "why": why,
                "fix_hint": fix_hint,
                "hit_count": len(deduped),
                "objects": deduped,
            }
        )

    # ================= P1 RULES (7) =================

    # 1. BPA-DAX-001: FILTER() over whole table inside CALCULATE
    p1_filter_tbl = [ref for ref, cd in all_dax_blobs if _has_filter_whole_table_in_calculate(cd, table_names_low)]
    _add_rule(
        "BPA-DAX-001",
        "P1",
        "bpa_dax",
        "Avoid FILTER() over whole tables inside CALCULATE()",
        "Iterating a full table inside CALCULATE materializes all columns and prevents Storage Engine optimization.",
        "Replace FILTER(Table, Table[Col] = val) with a direct column predicate Table[Col] = val or FILTER(VALUES(Table[Col]), ...).",
        p1_filter_tbl,
    )

    # 2. BPA-MOD-001: Relationship From/To column data type mismatch
    p1_rel_dtype: list[str] = []
    for r in relationships:
        fk = ((r.get("from_table") or "").lower(), (r.get("from_column") or "").lower())
        tk = ((r.get("to_table") or "").lower(), (r.get("to_column") or "").lower())
        fdt = col_dtype_by_low.get(fk, "")
        tdt = col_dtype_by_low.get(tk, "")
        if fdt and tdt and fdt != tdt:
            p1_rel_dtype.append(f"{r['from_table']}[{r['from_column']}] ({fdt}) -> {r['to_table']}[{r['to_column']}] ({tdt})")
    _add_rule(
        "BPA-MOD-001",
        "P1",
        "bpa_model",
        "Relationship columns have mismatched data types",
        "Joining columns of different data types forces runtime casts and can break query folding or relationship joins.",
        "Align both relationship columns to the exact same data type (prefer int64 integer surrogate keys) in Power Query.",
        p1_rel_dtype,
    )

    # 3. BPA-MOD-002: Inactive relationship never activated by USERELATIONSHIP()
    used_rel_pairs: set[frozenset[tuple[str, str]]] = set()
    for _, cd in all_dax_blobs:
        for um in _USERELATIONSHIP_RE.finditer(cd):
            parts = [p.strip() for p in um.group(1).split(",")]
            if len(parts) == 2:
                p1 = _unquote_col_ref(parts[0])
                p2 = _unquote_col_ref(parts[1])
                if p1[0] and p2[0]:
                    used_rel_pairs.add(frozenset((p1, p2)))
    p1_dead_inactive: list[str] = []
    for r in relationships:
        if r.get("active", True):
            continue
        fk = ((r.get("from_table") or "").lower(), (r.get("from_column") or "").lower())
        tk = ((r.get("to_table") or "").lower(), (r.get("to_column") or "").lower())
        if frozenset((fk, tk)) not in used_rel_pairs:
            p1_dead_inactive.append(f"{r['from_table']}[{r['from_column']}] -> {r['to_table']}[{r['to_column']}]")
    _add_rule(
        "BPA-MOD-002",
        "P1",
        "bpa_model",
        "Inactive relationship never activated by USERELATIONSHIP()",
        "Unused inactive relationships add metadata clutter and relationship index overhead without serving any DAX calculation.",
        "Remove the unused inactive relationship or verify whether a measure was meant to activate it via USERELATIONSHIP().",
        p1_dead_inactive,
    )

    # 4. BPA-SEC-001: Relationship securityFilteringBehavior: bothDirections
    p1_sec_bidi = [
        f"{r['from_table']}[{r['from_column']}] -> {r['to_table']}[{r['to_column']}]"
        for r in relationships
        if (r.get("security_filtering_behavior") or "").lower() == "bothdirections"
    ]
    _add_rule(
        "BPA-SEC-001",
        "P1",
        "bpa_security",
        "Relationship enables bidirectional RLS security filtering",
        "Setting securityFilteringBehavior to bothDirections propagates Row-Level Security filters in both directions, creating performance overhead and unintended access side effects.",
        "Review whether single-direction RLS filtering or a dedicated security bridge table achieves the same policy cleanly.",
        p1_sec_bidi,
    )

    # 5. BPA-MOD-003: Time Intelligence without a marked Date table
    ti_measures = [f"{tname}[{m['name']}]" for tname, m, cd in all_measures if _TIME_INTEL_RE.search(cd)]
    if ti_measures:
        has_marked_date = any((t.get("data_category") or "").lower() == "time" for t in tables)
        if is_partial_tmdl and not has_marked_date:
            not_evaluated.append({"rule_id": "BPA-MOD-003", "reason": "dataCategory metadata not available in partial .pbix TMDL"})
        elif not has_marked_date:
            _add_rule(
                "BPA-MOD-003",
                "P1",
                "bpa_model",
                "Time Intelligence DAX used without a marked Date table",
                "Power BI Time Intelligence functions require a contiguous Date table marked with dataCategory: Time to avoid broken date filter removal.",
                "Mark your primary Date dimension via 'Mark as date table' (sets dataCategory: Time in TMDL).",
                ti_measures,
            )

    # 6. BPA-DAX-002: EVALUATEANDLOG left in production DAX
    p1_eval_log = [ref for ref, cd in all_dax_blobs if _EVALUATEANDLOG_RE.search(cd)]
    _add_rule(
        "BPA-DAX-002",
        "P1",
        "bpa_dax",
        "Debug function EVALUATEANDLOG() left in DAX",
        "EVALUATEANDLOG() emits diagnostic trace payloads on every query evaluation and should not remain in production models.",
        "Remove EVALUATEANDLOG() wrappers after debugging is complete.",
        p1_eval_log,
    )

    # 7. BPA-DAX-003: Duplicate identical normalized DAX expression within one model
    expr_groups: dict[str, list[str]] = collections.defaultdict(list)
    for tname, m, cd in all_measures:
        norm = _norm_dax_for_dupe(cd)
        if len(norm) >= 12:
            expr_groups[norm].append(f"{tname}[{m['name']}]")
    p1_dupes: list[str] = []
    for refs in expr_groups.values():
        if len(refs) >= 2:
            p1_dupes.append(" == ".join(refs))
    _add_rule(
        "BPA-DAX-003",
        "P1",
        "bpa_dax",
        "Duplicate identical DAX measure expressions",
        "Multiple measures with identical DAX formulas create maintenance drift when business rules change.",
        "Consolidate duplicate measures or have secondary measures reference the canonical base measure.",
        p1_dupes,
    )

    # ================= P2 RULES (7, collapsed by default) =================

    # 8. BPA-DAX-004: IFERROR() usage
    p2_iferror = [ref for ref, cd in all_dax_blobs if _IFERROR_RE.search(cd)]
    _add_rule(
        "BPA-DAX-004",
        "P2",
        "bpa_dax",
        "Avoid IFERROR() in DAX expressions",
        "IFERROR() forces row-by-row Formula Engine exception handling and can hide genuine data-quality errors.",
        "Use DIVIDE() for safe division and explicit BLANK()/ISBLANK() checks instead of IFERROR().",
        p2_iferror,
    )

    # 9. BPA-DAX-005: Direct `/` division instead of DIVIDE()
    p2_raw_div = [f"{tname}[{m['name']}]" for tname, m, cd in all_measures if _has_raw_division(cd)]
    _add_rule(
        "BPA-DAX-005",
        "P2",
        "bpa_dax",
        "Use DIVIDE() instead of the '/' division operator",
        "Direct '/' division returns Infinity/NaN on zero denominators unless manually guarded and can degrade Storage Engine fusion.",
        "Replace `a / b` with `DIVIDE(a, b)` for clean zero-safe handling.",
        p2_raw_div,
    )

    # 10. BPA-MOD-004: Floating-point `double` data type
    p2_double = [
        f"{tbl['name']}[{col['name']}]"
        for tbl in tables
        for col in (tbl.get("columns") or [])
        if (col.get("data_type") or "").strip().lower() == "double"
    ]
    _add_rule(
        "BPA-MOD-004",
        "P2",
        "bpa_model",
        "Avoid floating-point (double) data types",
        "Floating-point columns introduce binary rounding inaccuracies on currency/totals and often compress worse than fixed decimal.",
        "Switch monetary and exact numeric columns to Fixed Decimal (`decimal`) or Whole Number (`int64`) where appropriate.",
        p2_double,
    )

    # Active relationship many-side foreign keys
    active_fk_pairs: set[tuple[str, str]] = set()
    for r in relationships:
        if r.get("active", True) and r.get("from_table") and r.get("from_column"):
            active_fk_pairs.add((r["from_table"].lower(), r["from_column"].lower()))

    # 11. BPA-MOD-005: Visible foreign-key columns on many-side of active relationships
    if is_partial_tmdl:
        not_evaluated.append({"rule_id": "BPA-MOD-005", "reason": "isHidden visibility metadata not available in partial .pbix TMDL"})
    else:
        p2_vis_fk = []
        for pair in sorted(active_fk_pairs):
            co = col_obj_by_low.get(pair)
            if co and not co.get("hidden"):
                p2_vis_fk.append(f"{co['table']}[{co['name']}]")
        _add_rule(
            "BPA-MOD-005",
            "P2",
            "bpa_model",
            "Hide foreign-key columns on the many-side of relationships",
            "Exposing fact foreign keys confuses report authors who should slice by the dimension table instead.",
            "Set isHidden on many-side foreign-key columns so users filter from dimension tables.",
            p2_vis_fk,
        )

    # 12. BPA-MOD-006: `summarizeBy` not `none` on numeric key / FK columns
    has_summarize_meta = any(col.get("summarize_by") for tbl in tables for col in (tbl.get("columns") or []))
    if is_partial_tmdl and not has_summarize_meta:
        not_evaluated.append({"rule_id": "BPA-MOD-006", "reason": "summarizeBy metadata not available in partial .pbix TMDL"})
    else:
        key_like_pairs = set(active_fk_pairs)
        for r in relationships:
            if r.get("to_table") and r.get("to_column"):
                key_like_pairs.add((r["to_table"].lower(), r["to_column"].lower()))
        p2_sum_key = []
        for pair in sorted(key_like_pairs):
            co = col_obj_by_low.get(pair)
            if not co:
                continue
            dt = (co.get("data_type") or "").lower()
            sb = (co.get("summarize_by") or "").lower()
            if dt in ("int64", "double", "decimal") and sb and sb != "none":
                p2_sum_key.append(f"{co['table']}[{co['name']}] (summarizeBy: {sb})")
        _add_rule(
            "BPA-MOD-006",
            "P2",
            "bpa_model",
            "Set summarizeBy = none on numeric key columns",
            "Default numeric aggregation on ID/key columns causes accidental SUM(CustomerKey) visuals in reports.",
            "Set summarizeBy to 'none' on all key and foreign-key columns.",
            p2_sum_key,
        )

    # 13. BPA-MOD-007: `isAvailableInMdx` enabled on hidden non-attribute columns
    has_mdx_tmdl = any(col.get("is_available_in_mdx") is not None for tbl in tables for col in (tbl.get("columns") or []))
    has_mdx_metrics = any("is_available_in_mdx" in vc for vc in vpax_cols_low.values())
    if is_partial_tmdl and not has_mdx_tmdl and not has_mdx_metrics:
        not_evaluated.append({"rule_id": "BPA-MOD-007", "reason": "isAvailableInMdx metadata not available in this model source"})
    else:
        p2_mdx_bloat: list[str] = []
        for tbl in tables:
            tl = tbl["name"].lower()
            for col in tbl.get("columns") or []:
                cl = col["name"].lower()
                vc = vpax_cols_low.get((tl, cl))
                is_hidden = bool(col.get("hidden")) or bool(vc and vc.get("is_hidden"))
                if not is_hidden:
                    continue
                if vc is not None and "is_available_in_mdx" in vc:
                    avail_mdx = bool(vc.get("is_available_in_mdx", False))
                elif col.get("is_available_in_mdx") is not None:
                    avail_mdx = bool(col.get("is_available_in_mdx"))
                elif not is_partial_tmdl:
                    # In full TMDL, omitted isAvailableInMdx defaults to True in Analysis Services
                    avail_mdx = True
                else:
                    continue
                if avail_mdx:
                    p2_mdx_bloat.append(f"{tbl['name']}[{col['name']}]")
        _add_rule(
            "BPA-MOD-007",
            "P2",
            "bpa_model",
            "Disable IsAvailableInMDX on hidden columns",
            "Keeping IsAvailableInMDX enabled builds unnecessary attribute hierarchy structures in VertiPaq RAM for hidden columns.",
            "Set isAvailableInMdx: false on hidden columns that are not used by SortBy or MDX/Excel PivotTables.",
            p2_mdx_bloat,
        )

    # 14. BPA-FMT-001: Visible DAX measures missing formatString
    p2_no_fmt = [
        f"{tname}[{m['name']}]"
        for tname, m, _ in all_measures
        if not m.get("hidden") and not (m.get("format") or "").strip() and not (m.get("format_expr") or "").strip()
    ]
    _add_rule(
        "BPA-FMT-001",
        "P2",
        "bpa_formatting",
        "Provide formatString on visible DAX measures",
        "Unformatted measures display inconsistent decimals and lack currency or percentage symbols across visuals.",
        "Assign an explicit formatString (or dynamic formatStringDefinition) to every visible measure.",
        p2_no_fmt,
    )

    p1_rules = [r for r in rules_out if r["tier"] == "P1"]
    p2_rules = [r for r in rules_out if r["tier"] == "P2"]

    if existing_critical_count > 0:
        verdict = "Action required"
    elif existing_warn_count > 0 or len(p1_rules) > 0:
        verdict = "Needs attention"
    else:
        verdict = "Healthy"

    # Build flat rule-grouped findings for Governance / MCP (1 finding per triggered rule, never 50 identical rows)
    bpa_findings: list[dict[str, Any]] = []
    for r in rules_out:
        sample = ", ".join(r["objects"][:5])
        more = f" (+{r['hit_count'] - 5} more)" if r["hit_count"] > 5 else ""
        bpa_findings.append(
            {
                "severity": r["severity"],
                "category": "bpa",
                "bpa_tier": r["tier"],
                "rule_id": r["rule_id"],
                "source": "bpa",
                "title": f"[{r['rule_id']}] {r['title']} ({r['hit_count']})",
                "detail": f"{r['why']} Fix: {r['fix_hint']} Affected: {sample}{more}.",
            }
        )

    return {
        "verdict": verdict,
        "p1_count": len(p1_rules),
        "p2_count": len(p2_rules),
        "p1_hits": sum(r["hit_count"] for r in p1_rules),
        "p2_hits": sum(r["hit_count"] for r in p2_rules),
        "not_evaluated_rules": not_evaluated,
        "rules": rules_out,
        "findings": bpa_findings,
    }


BPA_RULE_CATALOG: tuple[dict[str, str], ...] = (
    {
        "rule_id": "BPA-DAX-001",
        "tier": "P1",
        "severity": "Warning",
        "category": "DAX",
        "title": "Avoid FILTER() over whole tables inside CALCULATE()",
        "fix_hint": "Replace FILTER(Table, Table[Col] = val) with a direct column predicate or FILTER(VALUES(Table[Col]), ...).",
    },
    {
        "rule_id": "BPA-MOD-001",
        "tier": "P1",
        "severity": "Warning",
        "category": "Model",
        "title": "Relationship columns have mismatched data types",
        "fix_hint": "Align both relationship columns to the same data type (prefer integer keys) in Power Query.",
    },
    {
        "rule_id": "BPA-MOD-002",
        "tier": "P1",
        "severity": "Warning",
        "category": "Model",
        "title": "Inactive relationship never activated by USERELATIONSHIP()",
        "fix_hint": "Remove the unused inactive relationship or verify whether a measure should activate it.",
    },
    {
        "rule_id": "BPA-SEC-001",
        "tier": "P1",
        "severity": "Warning",
        "category": "Security",
        "title": "Relationship enables bidirectional RLS security filtering",
        "fix_hint": "Review whether single-direction RLS filtering or a security bridge table achieves the same policy cleanly.",
    },
    {
        "rule_id": "BPA-MOD-003",
        "tier": "P1",
        "severity": "Warning",
        "category": "Model",
        "title": "Time Intelligence DAX used without a marked Date table",
        "fix_hint": "Mark your primary Date dimension via 'Mark as date table' (sets dataCategory: Time).",
    },
    {
        "rule_id": "BPA-DAX-002",
        "tier": "P1",
        "severity": "Warning",
        "category": "DAX",
        "title": "Debug function EVALUATEANDLOG() left in DAX",
        "fix_hint": "Remove EVALUATEANDLOG() wrappers after debugging is complete.",
    },
    {
        "rule_id": "BPA-DAX-003",
        "tier": "P1",
        "severity": "Warning",
        "category": "DAX",
        "title": "Duplicate identical DAX measure expressions",
        "fix_hint": "Consolidate duplicate measures or have secondary measures reference the canonical base measure.",
    },
    {
        "rule_id": "BPA-DAX-004",
        "tier": "P2",
        "severity": "Advice",
        "category": "DAX",
        "title": "Avoid IFERROR() in DAX expressions",
        "fix_hint": "Use DIVIDE() for safe division and explicit BLANK()/ISBLANK() checks instead of IFERROR().",
    },
    {
        "rule_id": "BPA-DAX-005",
        "tier": "P2",
        "severity": "Advice",
        "category": "DAX",
        "title": "Use DIVIDE() instead of the '/' division operator",
        "fix_hint": "Replace a / b with DIVIDE(a, b) for clean zero-safe handling.",
    },
    {
        "rule_id": "BPA-MOD-004",
        "tier": "P2",
        "severity": "Advice",
        "category": "Model",
        "title": "Avoid floating-point (double) data types",
        "fix_hint": "Switch monetary and exact numeric columns to Fixed Decimal (decimal) or Whole Number (int64).",
    },
    {
        "rule_id": "BPA-MOD-005",
        "tier": "P2",
        "severity": "Advice",
        "category": "Model",
        "title": "Hide foreign-key columns on the many-side of relationships",
        "fix_hint": "Set isHidden on many-side foreign-key columns so report authors filter from dimension tables.",
    },
    {
        "rule_id": "BPA-MOD-006",
        "tier": "P2",
        "severity": "Advice",
        "category": "Model",
        "title": "Set summarizeBy = none on numeric key columns",
        "fix_hint": "Set summarizeBy to 'none' on key and foreign-key columns to prevent accidental SUM(Key) visuals.",
    },
    {
        "rule_id": "BPA-MOD-007",
        "tier": "P2",
        "severity": "Advice",
        "category": "Model",
        "title": "Disable IsAvailableInMDX on hidden columns",
        "fix_hint": "Set isAvailableInMdx: false on hidden columns not used by SortBy or Excel PivotTables.",
    },
    {
        "rule_id": "BPA-FMT-001",
        "tier": "P2",
        "severity": "Advice",
        "category": "Formatting",
        "title": "Provide formatString on visible DAX measures",
        "fix_hint": "Assign an explicit formatString (or dynamic formatStringDefinition) to every visible measure.",
    },
)


def get_bpa_rule_catalog() -> list[dict[str, str]]:
    """Return the canonical 14-rule BPA catalog for generated help and guide pages."""
    return [dict(r) for r in BPA_RULE_CATALOG]
