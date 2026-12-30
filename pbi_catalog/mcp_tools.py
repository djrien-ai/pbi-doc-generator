"""
Reusable Pure-Python Semantic Model Inspection, Unused Field Audit,
Tabular Editor (.csx) Cleanup Script Generator, and Model Diff Engine.

Shared by the MCP server (`pbi_catalog.mcp_server`), CLI (`pbi_catalog.cli`),
Web Studio, and offline Documentation Portal.
"""

from __future__ import annotations

import collections
import re
from typing import Any

from .analyzer import analyze_m_partition, filter_field_has_condition, parse_filter_string_refs
from .portal import extract_m_steps, format_dax_pretty
from .report_parser import field_binding_kind
from .security import mask_secrets, slugify

DEPRECATED_TAG = "[Deprecated by pbi-doc-generator audit]"

UNUSED_SCOPE_CAVEAT = (
    "Unused detection covers intra-model references (DAX, relationships, SortBy, "
    "Field Parameters, Hierarchies, RLS/OLS, Incremental Refresh, Derived M) and "
    "bound report layouts scanned into this local catalog. Analyze in Excel, live "
    "Excel PivotTables, Paginated Reports (.rdl), external XMLA clients, and "
    "downstream composite models that connect to this model cannot be observed statically."
)

_DAX_TBL_COL_RE = re.compile(r"('(?:[^']|'')+'|[^\W\d]\w*)\s*\[((?:[^\]]|\]\])+)\]")
_DAX_BARE_RE = re.compile(r"(?<![\w'\]])\[((?:[^\]]|\]\])+)\]")


def _unquote(name: str) -> str:
    return (name or "").strip().strip("'").replace("''", "'")


_LINE_BREAK_CHARS = frozenset({"\r", "\n", "\u0085", "\u2028", "\u2029"})


def _cs_comment_sanitize(value: str) -> str:
    """Sanitize a string for single-line C# // comments (eliminates all newline/control code injection vectors)."""
    out: list[str] = []
    for ch in str(value or ""):
        code = ord(ch)
        if ch in _LINE_BREAK_CHARS or code < 0x20 or code == 0x7F:
            out.append(" ")
        else:
            out.append(ch)
    return "".join(out)


def _cs_escape(value: str) -> str:
    """Escape a Python string for safe embedding inside a C# double-quoted literal (identical to JS _csEscapeJs)."""
    out: list[str] = []
    for ch in str(value or ""):
        code = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\0":
            out.append("\\0")
        elif ch in _LINE_BREAK_CHARS or code < 0x20 or code == 0x7F:
            out.append(f"\\u{code:04x}")
        else:
            out.append(ch)
    return "".join(out)


_TOKEN_SPLIT_RE = re.compile(r'("(?:[^"]|"")*"|\'(?:[^\']|\'\')*\')')


def _norm_code(text: str, ignore_formatting_only: bool) -> str:
    cleaned = mask_secrets(text or "").strip()
    if not ignore_formatting_only:
        return cleaned.replace("\r\n", "\n")
    parts = _TOKEN_SPLIT_RE.split(cleaned)
    out: list[str] = []
    for idx, part in enumerate(parts):
        if idx % 2 == 1:
            # Preserve double-quoted strings and single-quoted table names verbatim
            out.append(part)
        else:
            collapsed = re.sub(r"\s+", " ", part)
            collapsed = re.sub(r"\s*([(),])\s*", r"\1", collapsed)
            out.append(collapsed)
    return "".join(out).strip()


def _strip_dax_comments_and_strings(expr: str) -> str:
    s = re.sub(r"//[^\n]*|--[^\n]*", " ", expr or "")
    s = re.sub(r"/\*.*?\*/", " ", s, flags=re.S)
    return re.sub(r'"(?:[^"]|"")*"', '""', s)


def _table_matches_filter(table_name: str, table_query: str, exact_tables_low: set[str]) -> bool:
    if not table_query:
        return True
    q = table_query.strip().lower()
    if not q:
        return True
    tl = table_name.lower()
    if q in exact_tables_low:
        return tl == q
    return q in tl


def inspect_table_detail(
    analysis: dict[str, Any],
    table_query: str,
    column_filter: str = "all",
    include_measures: bool = True,
    include_m_code: bool = True,
) -> dict[str, Any]:
    """Return full table-level columns, hosted DAX measures, unclipped M partitions, and relationships."""
    parsed = analysis.get("parsed") or {}
    all_tables = parsed.get("tables") or []
    data_tables = [t for t in all_tables if not t.get("auto_date")]
    q = (table_query or "").strip().lower()

    matched_tbl: dict[str, Any] | None = None
    if q:
        # 1. Exact case-insensitive match (non-auto-date first, then auto-date)
        for tbl in data_tables:
            if (tbl.get("name") or "").lower() == q:
                matched_tbl = tbl
                break
        if matched_tbl is None:
            for tbl in all_tables:
                if (tbl.get("name") or "").lower() == q:
                    matched_tbl = tbl
                    break
        # 2. Substring match (non-auto-date first, then auto-date)
        if matched_tbl is None:
            for tbl in data_tables:
                if q in (tbl.get("name") or "").lower():
                    matched_tbl = tbl
                    break
        if matched_tbl is None:
            for tbl in all_tables:
                if q in (tbl.get("name") or "").lower():
                    matched_tbl = tbl
                    break

    if matched_tbl is None:
        return {
            "error": f"Table matching '{table_query}' not found in model '{analysis.get('name', '')}'.",
            "model": analysis.get("name", ""),
            "workspace": analysis.get("workspace", ""),
            "available_tables": [t.get("name", "") for t in data_tables],
        }

    tname = matched_tbl.get("name", "")
    tname_low = tname.lower()
    cf = (column_filter or "all").strip().lower()
    if cf not in ("all", "used", "unused", "calculated", "hidden"):
        cf = "all"

    raw_cols = matched_tbl.get("columns") or []
    filtered_cols: list[dict[str, Any]] = []
    for c in raw_cols:
        usage = c.get("usage") or {}
        is_calc = bool(c.get("expr"))
        is_hid = bool(c.get("hidden"))
        if cf == "used" and usage.get("status") != "used":
            continue
        if cf == "unused" and usage.get("status") != "unused":
            continue
        if cf == "calculated" and not is_calc:
            continue
        if cf == "hidden" and not is_hid:
            continue
        filtered_cols.append(
            {
                "name": c.get("name", ""),
                "type": c.get("type", ""),
                "source": c.get("source", ""),
                "format": c.get("format", ""),
                "folder": c.get("folder", ""),
                "sort_by": c.get("sort_by", ""),
                "is_key": bool(c.get("is_key")),
                "group_by_columns": list(c.get("group_by_columns") or []),
                "hidden": is_hid,
                "description": c.get("description", ""),
                "is_calculated": is_calc,
                "expr": mask_secrets(format_dax_pretty(c["expr"])) if is_calc else "",
                "usage": usage,
                **({"vpax": c["vpax"]} if isinstance(c.get("vpax"), dict) else {}),
            }
        )

    lineage = analysis.get("lineage") or {}
    raw_measures = matched_tbl.get("measures") or []
    measures_out: list[dict[str, Any]] = []
    if include_measures:
        for m in raw_measures:
            m_name = m.get("name", "")
            m_key = f"{tname}[{m_name}]"
            lin = lineage.get(m_key) or {}
            fmt_expr = m.get("format_expr", "")
            measures_out.append(
                {
                    "name": m_name,
                    "key": m_key,
                    "expression": mask_secrets(format_dax_pretty(m.get("expr", ""))),
                    "format": m.get("format", ""),
                    "format_expr": mask_secrets(format_dax_pretty(fmt_expr)) if fmt_expr else "",
                    "folder": m.get("folder", ""),
                    "hidden": bool(m.get("hidden")),
                    "description": m.get("description", ""),
                    "is_used_direct": bool(lin.get("is_used_direct")),
                    "is_used_any": bool(lin.get("is_used_any")),
                    "used_in_reports": lin.get("used_in_reports", []),
                    "upstream_columns": lin.get("upstream_columns", []),
                    "upstream_measures": lin.get("upstream_measures", []),
                    "downstream_measures": lin.get("downstream_measures", []),
                }
            )

    # Prepare parameter & peer query context for M partition analysis
    expressions = parsed.get("expressions") or []
    params = {
        x["name"]: x["default_value"]
        for x in expressions
        if x.get("kind") == "parameter" and x.get("default_value")
    }
    shared_names = [x["name"] for x in expressions if x.get("kind") != "parameter"]
    m_table_names = [
        t["name"]
        for t in data_tables
        if any(p.get("kind") == "m" for p in (t.get("partitions") or []))
    ]
    peer_queries = shared_names + [n for n in m_table_names if n != tname]

    partitions_out: list[dict[str, Any]] = []
    for part in matched_tbl.get("partitions") or []:
        p_kind = part.get("kind", "")
        raw_code = part.get("code") or ""
        safe_code = mask_secrets(raw_code)
        p_entry: dict[str, Any] = {
            "name": part.get("name", ""),
            "kind": p_kind,
            "mode": part.get("mode", ""),
            "entity_name": part.get("entity_name", ""),
            "schema_name": part.get("schema_name", ""),
            "expression_source": part.get("expression_source", ""),
        }
        if include_m_code:
            p_entry["m_code"] = safe_code
        if p_kind == "m" and raw_code:
            minfo = analyze_m_partition(raw_code, params, peer_queries)
            p_entry["source_types"] = minfo.get("source_types", [])
            p_entry["sources"] = minfo.get("sources", [])
            p_entry["objects"] = minfo.get("objects", [])
            p_entry["step_count"] = minfo.get("step_count", 0)
            p_entry["pq_steps"] = extract_m_steps(safe_code)
            p_entry["step_items"] = minfo.get("step_items", [])
            p_entry["native_sql"] = minfo.get("native_sql", [])
        partitions_out.append(p_entry)

    calc_items_out = [
        {
            "name": ci.get("name", ""),
            "expr": mask_secrets(format_dax_pretty(ci.get("expr", ""))),
            "format_expr": mask_secrets(format_dax_pretty(ci["format_expr"])) if ci.get("format_expr") else "",
            "description": ci.get("description", ""),
        }
        for ci in (matched_tbl.get("calculation_items") or [])
    ]

    all_rels = parsed.get("relationships") or []
    outbound_rels = [r for r in all_rels if (r.get("from_table") or "").lower() == tname_low]
    inbound_rels = [r for r in all_rels if (r.get("to_table") or "").lower() == tname_low]

    ts_match = next(
        (ts for ts in (analysis.get("table_summaries") or []) if (ts.get("name") or "").lower() == tname_low),
        {},
    )
    rp_code = matched_tbl.get("refresh_policy_code") or ""

    return {
        "model": analysis.get("name", ""),
        "workspace": analysis.get("workspace", ""),
        "dataset_id": analysis.get("dataset_id", ""),
        "table": tname,
        "description": matched_tbl.get("description", ""),
        "hidden": bool(matched_tbl.get("hidden")),
        "auto_date": bool(matched_tbl.get("auto_date")),
        "mode": ts_match.get("mode", "") or (partitions_out[0]["mode"] if partitions_out else ""),
        "source_types": ts_match.get("source_types", []),
        "has_parsed_layouts": bool(analysis.get("has_parsed_layouts")),
        "column_filter": cf,
        "total_columns": len(raw_cols),
        "returned_columns": len(filtered_cols),
        "columns": filtered_cols,
        "measures_included": bool(include_measures),
        "total_measures": len(raw_measures),
        "measures": measures_out,
        "partitions": partitions_out,
        "hierarchies": matched_tbl.get("hierarchies") or [],
        "calculation_items": calc_items_out,
        "refresh_policy_code": mask_secrets(rp_code) if include_m_code else "",
        "has_refresh_policy": bool(rp_code),
        **({"vpax": ts_match["vpax"]} if isinstance(ts_match.get("vpax"), dict) else {}),
        "relationships": {
            "inbound": inbound_rels,
            "outbound": outbound_rels,
        },
    }


def collect_unused_fields(
    analysis: dict[str, Any],
    field_type: str = "all",
    table: str = "",
    include_hidden: bool = True,
    include_calculated: bool = True,
) -> dict[str, Any]:
    """Collect unused columns and DAX measures with mandatory has_parsed_layouts safety guard."""
    ft = (field_type or "all").strip().lower()
    if ft not in ("all", "columns", "measures"):
        ft = "all"

    reports = analysis.get("reports") or []
    scanned_reports_count = sum(
        1 for r in reports if isinstance(r.get("layout"), dict) and bool(r["layout"].get("pages"))
    )
    has_layouts = bool(analysis.get("has_parsed_layouts"))

    if not has_layouts:
        return {
            "model": analysis.get("name", ""),
            "workspace": analysis.get("workspace", ""),
            "dataset_id": analysis.get("dataset_id", ""),
            "has_parsed_layouts": False,
            "scanned_reports_count": 0,
            "total_reports_count": len(reports),
            "field_type": ft,
            "table_filter": table,
            "warning": (
                "Safety guard active: no bound report layouts were scanned for this semantic model "
                "(has_parsed_layouts=False). Unused field detection is disabled to avoid false positives. "
                "Scan bound reports first before auditing or cleaning up unused fields."
            ),
            "scope_caveat": UNUSED_SCOPE_CAVEAT,
            "unused_columns_count": 0,
            "unused_measures_count": 0,
            "unused_columns": [],
            "unused_measures": [],
        }

    parsed = analysis.get("parsed") or {}
    lineage = analysis.get("lineage") or {}
    data_tables = [t for t in (parsed.get("tables") or []) if not t.get("auto_date")]
    exact_tables_low = {(t.get("name") or "").lower() for t in data_tables}

    unused_columns: list[dict[str, Any]] = []
    unused_measures: list[dict[str, Any]] = []

    for tbl in data_tables:
        tname = tbl.get("name", "")
        if not _table_matches_filter(tname, table, exact_tables_low):
            continue

        if ft in ("all", "columns"):
            for c in tbl.get("columns") or []:
                usage = c.get("usage") or {}
                if usage.get("status") != "unused":
                    continue
                is_hid = bool(c.get("hidden"))
                is_calc = bool(c.get("expr"))
                if not include_hidden and is_hid:
                    continue
                if not include_calculated and is_calc:
                    continue
                unused_columns.append(
                    {
                        "ref": f"{tname}[{c['name']}]",
                        "table": tname,
                        "name": c["name"],
                        "type": c.get("type", ""),
                        "is_calculated": is_calc,
                        "hidden": is_hid,
                        "folder": c.get("folder", ""),
                        "description": c.get("description", ""),
                    }
                )

        if ft in ("all", "measures"):
            for m in tbl.get("measures") or []:
                m_key = f"{tname}[{m['name']}]"
                lin = lineage.get(m_key) or {}
                if lin.get("is_used_any"):
                    continue
                is_hid = bool(m.get("hidden"))
                if not include_hidden and is_hid:
                    continue
                unused_measures.append(
                    {
                        "ref": m_key,
                        "table": tname,
                        "name": m["name"],
                        "hidden": is_hid,
                        "folder": m.get("folder", ""),
                        "format": m.get("format", ""),
                        "description": m.get("description", ""),
                        "upstream_measures": list(lin.get("upstream_measures") or []),
                        "downstream_measures": list(lin.get("downstream_measures") or []),
                        "expression": mask_secrets(format_dax_pretty(m.get("expr", ""))),
                    }
                )

    vpax_info = analysis.get("vpax") or {}
    out_unused: dict[str, Any] = {
        "model": analysis.get("name", ""),
        "workspace": analysis.get("workspace", ""),
        "dataset_id": analysis.get("dataset_id", ""),
        "has_parsed_layouts": True,
        "scanned_reports_count": scanned_reports_count,
        "total_reports_count": len(reports),
        "field_type": ft,
        "table_filter": table,
        "scope_caveat": UNUSED_SCOPE_CAVEAT,
        "unused_audit_caveats": list(analysis.get("unused_audit_caveats") or [UNUSED_SCOPE_CAVEAT]),
        "unused_columns_count": len(unused_columns),
        "unused_measures_count": len(unused_measures),
        "unused_columns": unused_columns,
        "unused_measures": unused_measures,
    }
    if isinstance(vpax_info, dict) and vpax_info.get("ram_savings_applicable"):
        out_unused["reclaimable_ram_mb"] = vpax_info.get("reclaimable_ram_mb")
        out_unused["reclaimable_ram_pct"] = vpax_info.get("reclaimable_ram_pct")
        out_unused["reclaimable_ram_note"] = (
            f"Potential savings: up to {vpax_info.get('reclaimable_ram_mb')} MB (Import VertiPaq RAM; "
            "removing columns can alter dictionary/RLE compression of remaining columns)."
        )
    return out_unused


def _order_measures_leaf_first(measures: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order unused measures so downstream leaf measures come before the base measures they reference."""
    by_ref = {m["ref"]: m for m in measures}
    remaining = set(by_ref.keys())
    ordered: list[dict[str, Any]] = []

    while remaining:
        # Count downstream dependents still inside the remaining set
        dep_counts: dict[str, int] = {}
        for ref in remaining:
            d_list = by_ref[ref].get("downstream_measures") or []
            dep_counts[ref] = sum(1 for d in d_list if d in remaining and d != ref)

        leaves = [r for r, cnt in dep_counts.items() if cnt == 0]
        if leaves:
            leaves.sort(key=lambda r: (by_ref[r]["table"].lower(), by_ref[r]["name"].lower()))
            for r in leaves:
                ordered.append(by_ref[r])
                remaining.remove(r)
        else:
            # Break any cycle deterministically by fewest remaining dependents, then name
            pick = min(
                remaining,
                key=lambda r: (dep_counts[r], by_ref[r]["table"].lower(), by_ref[r]["name"].lower()),
            )
            ordered.append(by_ref[pick])
            remaining.remove(pick)

    return ordered


def compute_unused_dependents(
    analysis: dict[str, Any],
    unused_columns: list[dict[str, Any]],
    unused_measures: list[dict[str, Any]],
) -> dict[str, list[str]]:
    """Compute transitive downstream dependent unused field refs for every unused column & measure.

    Example: if unused measure ZBase is read by unused measure ZDerived, and ZDerived is read by ZTop,
    then ZBase -> [ZDerived, ZTop] and ZDerived -> [ZTop].
    """
    lineage = analysis.get("lineage") or {}
    all_unused_refs: set[str] = {c["ref"] for c in unused_columns if c.get("ref")} | {
        m["ref"] for m in unused_measures if m.get("ref")
    }
    direct_deps: dict[str, set[str]] = collections.defaultdict(set)

    # Measure -> downstream measure dependencies (direct from lineage graph)
    for m in unused_measures:
        m_ref = m.get("ref") or ""
        if not m_ref:
            continue
        li = lineage.get(m_ref) or {}
        for d_ref in li.get("downstream_measures") or []:
            if d_ref and d_ref != m_ref:
                direct_deps[m_ref].add(d_ref)
        for u_ref in li.get("upstream_measures") or []:
            if u_ref and u_ref != m_ref:
                direct_deps[u_ref].add(m_ref)
        for u_col in li.get("upstream_columns") or []:
            if u_col and u_col in all_unused_refs:
                direct_deps[u_col].add(m_ref)

    # Transitive closure (BFS) per unused field
    out: dict[str, list[str]] = {}
    for start_ref in all_unused_refs:
        visited: set[str] = set()
        queue = list(direct_deps.get(start_ref, ()))
        while queue:
            cur = queue.pop(0)
            if cur == start_ref or cur in visited:
                continue
            visited.add(cur)
            for nxt in direct_deps.get(cur, ()):
                if nxt != start_ref and nxt not in visited:
                    queue.append(nxt)
        out[start_ref] = sorted(visited, key=lambda s: s.lower())
    return out


def _matches_field_set(item: dict[str, Any], needle_set: set[str]) -> bool:
    ref_low = (item.get("ref") or "").lower()
    name_low = (item.get("name") or "").lower()
    return ref_low in needle_set or name_low in needle_set or f"[{name_low}]" in needle_set


def generate_cleanup_csx(
    analysis: dict[str, Any],
    action: str = "hide",
    field_type: str = "all",
    table: str = "",
    include_fields: list[str] | None = None,
    exclude_fields: list[str] | None = None,
    dry_run_comment: bool = False,
) -> dict[str, Any]:
    """Generate a safe, reviewable Tabular Editor 2/3 C# (.csx) cleanup script for unused fields."""
    act = (action or "hide").strip().lower()
    if act not in ("hide", "delete"):
        raise ValueError(f"Unsupported cleanup action '{action}'. Use 'hide' or 'delete'.")

    model_name = analysis.get("name", "Model")
    workspace_name = analysis.get("workspace", "")
    filename_suggestion = f"cleanup_{slugify(model_name)}_{act}.csx"

    unused = collect_unused_fields(
        analysis,
        field_type=field_type,
        table=table,
        include_hidden=True,
        include_calculated=True,
    )

    if not unused.get("has_parsed_layouts"):
        warn = unused.get("warning", "No bound report layouts were scanned.")
        lines = [
            "// ============================================================================",
            f"// pbi-doc-generator Cleanup Script (BLOCKED BY SAFETY GUARD)",
            f"// Model:     {_cs_comment_sanitize(model_name)}",
            f"// Workspace: {_cs_comment_sanitize(workspace_name)}",
            f"// Action:    {act}",
            "// ============================================================================",
            f"// {_cs_comment_sanitize(warn)}",
            f"// {_cs_comment_sanitize(UNUSED_SCOPE_CAVEAT)}",
            "// No mutations were emitted. Scan bound report layouts first and re-run.",
            f'Warning("Cleanup blocked: no bound report layouts were scanned for {_cs_escape(model_name)}.");',
        ]
        return {
            "model": model_name,
            "workspace": workspace_name,
            "action": act,
            "dry_run_comment": bool(dry_run_comment),
            "has_parsed_layouts": False,
            "scanned_reports_count": 0,
            "targeted_columns_count": 0,
            "targeted_measures_count": 0,
            "targeted_fields": [],
            "warning": warn,
            "caveats": [warn, UNUSED_SCOPE_CAVEAT],
            "filename_suggestion": filename_suggestion,
            "script_csx": "\n".join(lines) + "\n",
        }

    cols = list(unused.get("unused_columns") or [])
    measures = list(unused.get("unused_measures") or [])

    inc_set = {s.strip().lower() for s in (include_fields or []) if str(s).strip()}
    exc_set = {s.strip().lower() for s in (exclude_fields or []) if str(s).strip()}

    if inc_set:
        cols = [c for c in cols if _matches_field_set(c, inc_set)]
        measures = [m for m in measures if _matches_field_set(m, inc_set)]
    if exc_set:
        cols = [c for c in cols if not _matches_field_set(c, exc_set)]
        measures = [m for m in measures if not _matches_field_set(m, exc_set)]

    # Dependency safety guard on DELETE: never emit a delete script that leaves dependent fields broken!
    if act == "delete" and (cols or measures):
        all_unused = collect_unused_fields(
            analysis, field_type="all", table="", include_hidden=True, include_calculated=True
        )
        deps_map = compute_unused_dependents(
            analysis,
            list(all_unused.get("unused_columns") or []),
            list(all_unused.get("unused_measures") or []),
        )
        selected_refs = {m["ref"] for m in measures} | {c["ref"] for c in cols}
        missing_deps: set[str] = set()
        blocking_pairs: list[dict[str, Any]] = []
        for sref in sorted(selected_refs, key=lambda s: s.lower()):
            miss_for_ref = [d for d in deps_map.get(sref, []) if d not in selected_refs]
            if miss_for_ref:
                missing_deps.update(miss_for_ref)
                blocking_pairs.append({"field": sref, "missing_dependents": miss_for_ref})
        if missing_deps:
            miss_sorted = sorted(missing_deps, key=lambda s: s.lower())
            msg = (
                "Delete blocked: selected field(s) have dependent field(s) that would break if left in the model: "
                + ", ".join(miss_sorted)
                + ". Also include those dependent field(s), or use action='hide'."
            )
            return {
                "model": model_name,
                "workspace": workspace_name,
                "action": act,
                "dry_run_comment": bool(dry_run_comment),
                "has_parsed_layouts": True,
                "blocked": True,
                "error": msg,
                "missing_dependents": miss_sorted,
                "blocking_dependencies": blocking_pairs,
                "scanned_reports_count": unused.get("scanned_reports_count", 0),
                "targeted_columns_count": 0,
                "targeted_measures_count": 0,
                "targeted_fields": [],
                "caveats": list(analysis.get("unused_audit_caveats") or [UNUSED_SCOPE_CAVEAT]),
                "filename_suggestion": filename_suggestion,
                "script_csx": "",
            }

    measures = _order_measures_leaf_first(measures)
    cols.sort(key=lambda c: (c["table"].lower(), c["name"].lower()))

    targeted_fields: list[dict[str, str]] = [
        {"kind": "measure", "ref": m["ref"], "table": m["table"], "name": m["name"]} for m in measures
    ] + [
        {"kind": "column", "ref": c["ref"], "table": c["table"], "name": c["name"]} for c in cols
    ]

    caveats = list(analysis.get("unused_audit_caveats") or [UNUSED_SCOPE_CAVEAT])
    caveats.append(
        "Back up your .bim / .pbip model definition or commit to Git before running this script in Tabular Editor."
    )
    if act == "delete":
        caveats.insert(
            0,
            "DESTRUCTIVE ACTION SELECTED ('delete'): Consider running action='hide' for one release cycle first so users can report hidden dependencies.",
        )

    lines = [
        "// ============================================================================",
        "// pbi-doc-generator Tabular Editor 2/3 Cleanup Script (.csx)",
        f"// Model:           {_cs_comment_sanitize(model_name)}",
        f"// Workspace:       {_cs_comment_sanitize(workspace_name)}",
        f"// Action:          {act.upper()}" + (" (DRY RUN PREVIEW - MUTATIONS COMMENTED OUT)" if dry_run_comment else ""),
        f"// Scanned Reports: {unused.get('scanned_reports_count', 0)} of {unused.get('total_reports_count', 0)} bound report(s)",
        f"// Target Measures: {len(measures)} (ordered leaf-first for dependency safety)",
        f"// Target Columns:  {len(cols)}",
        "// ============================================================================",
        "// SAFETY CHECKLIST BEFORE EXECUTION:",
        "// 1. Verify unscanned workspaces, Analyze in Excel workbooks, and Paginated Reports.",
        "// 2. Back up your semantic model (.bim / .pbip) or commit to Git first.",
        "// 3. Prefer action='hide' before permanently deleting fields.",
        "// ============================================================================",
        "",
        "int affectedMeasures = 0;",
        "int affectedColumns = 0;",
        f'string deprecationTag = "{_cs_escape(DEPRECATED_TAG)}";',
        "",
    ]

    if measures:
        lines.append("// --- Unused DAX Measures (leaf-first dependency order) ---")
        for m in measures:
            t_esc = _cs_escape(m["table"])
            n_esc = _cs_escape(m["name"])
            ref_esc = _cs_escape(m["ref"])
            lines.append(
                f'if (Model.Tables.Contains("{t_esc}") && Model.Tables["{t_esc}"].Measures.Contains("{n_esc}"))'
            )
            lines.append("{")
            lines.append(f'    var m = Model.Tables["{t_esc}"].Measures["{n_esc}"];')
            if act == "hide":
                if dry_run_comment:
                    lines.append("    // m.IsHidden = true;")
                    lines.append("    // if (string.IsNullOrEmpty(m.Description) || !m.Description.Contains(deprecationTag))")
                    lines.append('    //     m.Description = string.IsNullOrEmpty(m.Description) ? deprecationTag : m.Description + "\\n" + deprecationTag;')
                    lines.append(f'    Info("[DRY RUN] Would hide measure: {ref_esc}");')
                else:
                    lines.append("    m.IsHidden = true;")
                    lines.append("    if (string.IsNullOrEmpty(m.Description) || !m.Description.Contains(deprecationTag))")
                    lines.append("    {")
                    lines.append('        m.Description = string.IsNullOrEmpty(m.Description) ? deprecationTag : m.Description + "\\n" + deprecationTag;')
                    lines.append("    }")
            else:
                if dry_run_comment:
                    lines.append("    // m.Delete();")
                    lines.append(f'    Info("[DRY RUN] Would delete measure: {ref_esc}");')
                else:
                    lines.append("    m.Delete();")
            lines.append("    affectedMeasures++;")
            lines.append("}")
            lines.append("")

    if cols:
        lines.append("// --- Unused Columns ---")
        for c in cols:
            t_esc = _cs_escape(c["table"])
            n_esc = _cs_escape(c["name"])
            ref_esc = _cs_escape(c["ref"])
            lines.append(
                f'if (Model.Tables.Contains("{t_esc}") && Model.Tables["{t_esc}"].Columns.Contains("{n_esc}"))'
            )
            lines.append("{")
            lines.append(f'    var c = Model.Tables["{t_esc}"].Columns["{n_esc}"];')
            if act == "hide":
                if dry_run_comment:
                    lines.append("    // c.IsHidden = true;")
                    lines.append("    // if (string.IsNullOrEmpty(c.Description) || !c.Description.Contains(deprecationTag))")
                    lines.append('    //     c.Description = string.IsNullOrEmpty(c.Description) ? deprecationTag : c.Description + "\\n" + deprecationTag;')
                    lines.append(f'    Info("[DRY RUN] Would hide column: {ref_esc}");')
                else:
                    lines.append("    c.IsHidden = true;")
                    lines.append("    if (string.IsNullOrEmpty(c.Description) || !c.Description.Contains(deprecationTag))")
                    lines.append("    {")
                    lines.append('        c.Description = string.IsNullOrEmpty(c.Description) ? deprecationTag : c.Description + "\\n" + deprecationTag;')
                    lines.append("    }")
            else:
                if dry_run_comment:
                    lines.append("    // c.Delete();")
                    lines.append(f'    Info("[DRY RUN] Would delete column: {ref_esc}");')
                else:
                    lines.append("    c.Delete();")
            lines.append("    affectedColumns++;")
            lines.append("}")
            lines.append("")

    if not measures and not cols:
        lines.append('// No matching unused fields found for the selected filters.')
        lines.append('Info("pbi-doc-generator cleanup: 0 matching unused fields.");')
    else:
        verb = "previewed" if dry_run_comment else ("hidden" if act == "hide" else "deleted")
        lines.append(
            f'Info("pbi-doc-generator cleanup complete ({verb}): " + affectedMeasures + " measure(s), " + affectedColumns + " column(s).");'
        )

    return {
        "model": model_name,
        "workspace": workspace_name,
        "action": act,
        "dry_run_comment": bool(dry_run_comment),
        "has_parsed_layouts": True,
        "scanned_reports_count": unused.get("scanned_reports_count", 0),
        "targeted_columns_count": len(cols),
        "targeted_measures_count": len(measures),
        "targeted_fields": targeted_fields,
        "caveats": caveats,
        "filename_suggestion": filename_suggestion,
        "script_csx": "\n".join(lines) + "\n",
    }


def _rel_key(rel: dict[str, Any]) -> tuple[str, str, str, str]:
    return (
        (rel.get("from_table") or "").lower(),
        (rel.get("from_column") or "").lower(),
        (rel.get("to_table") or "").lower(),
        (rel.get("to_column") or "").lower(),
    )


def _rel_label(rel: dict[str, Any]) -> str:
    return f"{rel.get('from_table', '')}[{rel.get('from_column', '')}] -> {rel.get('to_table', '')}[{rel.get('to_column', '')}]"


def _collect_impacted_base_reports(
    base_analysis: dict[str, Any],
    removed_tables_low: set[str],
    removed_cols_low: set[tuple[str, str]],
    removed_measures_low: set[tuple[str, str]],
    target_measure_names_low: set[str],
    removed_measure_names_low: set[str],
) -> list[dict[str, str]]:
    """Cross-reference removed tables/columns/measures against base model bound reports."""
    if not (removed_tables_low or removed_cols_low or removed_measures_low):
        return []

    impacts: list[dict[str, str]] = []
    seen: set[tuple[str, str, str, str, str]] = set()

    def _add(
        rep_name: str,
        rep_ws: str,
        page: str,
        visual: str,
        field_ref: str,
        reason: str,
        impact_kind: str = "broken_visual",
        severity: str = "high",
    ) -> None:
        sig = (rep_name, page, visual, field_ref, reason, impact_kind)
        if sig not in seen:
            seen.add(sig)
            impacts.append(
                {
                    "report": rep_name,
                    "workspace": rep_ws,
                    "page": page,
                    "visual": visual,
                    "broken_field": field_ref,
                    "reason": reason,
                    "impact_kind": impact_kind,
                    "severity": severity,
                }
            )

    def _check_field(
        rep_name: str,
        rep_ws: str,
        page: str,
        visual: str,
        entity: str,
        prop: str,
        kind: str,
        impact_kind: str = "broken_visual",
        severity: str = "high",
    ) -> None:
        ent = (entity or "").strip()
        pr = (prop or "").strip()
        if not pr:
            return
        el = ent.lower()
        pl = pr.lower()
        ref = f"{ent}[{pr}]" if ent else f"[{pr}]"
        if el and el in removed_tables_low:
            _add(rep_name, rep_ws, page, visual, ref, f"Table '{ent}' removed in target model", impact_kind=impact_kind, severity=severity)
            return
        if kind == "measure":
            if (el, pl) in removed_measures_low or (not el and pl in removed_measure_names_low and pl not in target_measure_names_low):
                _add(rep_name, rep_ws, page, visual, ref, "Measure removed in target model", impact_kind=impact_kind, severity=severity)
            return
        if (el, pl) in removed_cols_low:
            _add(rep_name, rep_ws, page, visual, ref, "Column removed in target model", impact_kind=impact_kind, severity=severity)
            return
        if (el, pl) in removed_measures_low:
            _add(rep_name, rep_ws, page, visual, ref, "Measure removed in target model", impact_kind=impact_kind, severity=severity)

    base_tables_low = {
        str(t.get("name") or "").lower(): str(t.get("name") or "")
        for t in ((base_analysis.get("parsed") or {}).get("tables") or [])
        if isinstance(t, dict) and t.get("name")
    }
    for t_low in removed_tables_low:
        base_tables_low.setdefault(t_low, t_low)

    def _check_filters(
        rep_name: str,
        rep_ws: str,
        page: str,
        visual: str,
        structured: list[dict] | None,
        raw_strs: list[str] | None,
        level: str = "",
        filter_items: list[dict] | None = None,
        has_filter_items_key: bool = False,
    ) -> None:
        has_structured = False
        for sf in structured or []:
            if isinstance(sf, dict) and (sf.get("property") or sf.get("name")):
                has_structured = True
                if str(sf.get("origin") or "").strip().lower() == "bookmark":
                    continue
                has_cond = filter_field_has_condition(
                    sf,
                    filter_items=filter_items,
                    has_filter_items_key=has_filter_items_key,
                    level=level,
                )
                ik = "active_filter" if has_cond else "leftover"
                sev = "medium" if has_cond else "low"
                _check_field(
                    rep_name,
                    rep_ws,
                    page,
                    visual,
                    sf.get("entity") or sf.get("table") or "",
                    sf.get("property") or sf.get("name") or "",
                    (sf.get("kind") or "column").lower(),
                    impact_kind=ik,
                    severity=sev,
                )
        if has_structured:
            return
        for rs in raw_strs or []:
            for ent_nm, prop_nm in parse_filter_string_refs(str(rs or ""), known_tables_low=base_tables_low):
                _check_field(rep_name, rep_ws, page, visual, ent_nm, prop_nm, "column", impact_kind="active_filter", severity="medium")

    for rep in base_analysis.get("reports") or []:
        rep_name = rep.get("name", "Report")
        rep_ws = rep.get("workspace", "")
        layout = rep.get("layout")
        if not isinstance(layout, dict):
            continue

        _check_filters(
            rep_name,
            rep_ws,
            "Report Filters",
            "Report Filter",
            layout.get("report_filter_fields"),
            layout.get("report_filters"),
            level="report",
            filter_items=layout.get("report_filter_items"),
            has_filter_items_key="report_filter_items" in layout,
        )

        # Track which report-level DAX measures are projected into visual data roles
        data_role_rep_meas: set[str] = set()
        for pg in layout.get("pages") or []:
            for vis in pg.get("visuals") or []:
                for fld in vis.get("fields") or []:
                    if field_binding_kind(fld) == "data":
                        p_nm = str(fld.get("property") or fld.get("name") or "").strip().lower()
                        if p_nm:
                            data_role_rep_meas.add(p_nm)

        # Report-level thin DAX measures
        for rm in layout.get("report_measures") or []:
            rm_name = rm.get("name", "Report Measure")
            in_data_role = rm_name.lower() in data_role_rep_meas
            rm_ik = "broken_visual" if in_data_role else "report_dax"
            rm_sev = "high" if in_data_role else "medium"
            dax = _strip_dax_comments_and_strings(rm.get("expr") or "")
            spans: list[tuple[int, int]] = []
            for tm in _DAX_TBL_COL_RE.finditer(dax):
                spans.append(tm.span())
                ent = _unquote(tm.group(1))
                pr = tm.group(2).replace("]]", "]").strip()
                _check_field(rep_name, rep_ws, "Report Measures", f"Report DAX [{rm_name}]", ent, pr, "column", impact_kind=rm_ik, severity=rm_sev)
            if spans:
                chars = list(dax)
                for s_i, e_i in spans:
                    for idx_c in range(s_i, e_i):
                        chars[idx_c] = " "
                rem = "".join(chars)
            else:
                rem = dax
            for bm in _DAX_BARE_RE.finditer(rem):
                pr = bm.group(1).replace("]]", "]").strip()
                pl = pr.lower()
                if pl in removed_measure_names_low and pl not in target_measure_names_low:
                    _add(
                        rep_name,
                        rep_ws,
                        "Report Measures",
                        f"Report DAX [{rm_name}]",
                        f"[{pr}]",
                        "Referenced measure removed in target model",
                        impact_kind=rm_ik,
                        severity=rm_sev,
                    )

        for pg in layout.get("pages") or []:
            pg_name = pg.get("name", "Page")
            _check_filters(
                rep_name,
                rep_ws,
                pg_name,
                "Page Filter",
                pg.get("filter_fields"),
                pg.get("filters"),
                level="page",
                filter_items=pg.get("filter_items"),
                has_filter_items_key="filter_items" in pg,
            )
            for vis in pg.get("visuals") or []:
                vis_label = vis.get("title") or vis.get("type_label") or vis.get("type") or "Visual"
                for fld in vis.get("fields") or []:
                    bk = field_binding_kind(fld)
                    ik = "broken_visual" if bk == "data" else "leftover"
                    sev = "high" if bk == "data" else "low"
                    _check_field(
                        rep_name,
                        rep_ws,
                        pg_name,
                        vis_label,
                        fld.get("entity") or fld.get("table") or "",
                        fld.get("property") or fld.get("name") or "",
                        (fld.get("kind") or "column").lower(),
                        impact_kind=ik,
                        severity=sev,
                    )
                _check_filters(
                    rep_name,
                    rep_ws,
                    pg_name,
                    vis_label,
                    vis.get("filter_fields"),
                    vis.get("filters"),
                    level="visual",
                    filter_items=vis.get("filter_items"),
                    has_filter_items_key="filter_items" in vis,
                )

    return impacts


def diff_semantic_models(
    base_analysis: dict[str, Any],
    target_analysis: dict[str, Any],
    check_report_impact: bool = True,
    ignore_formatting_only: bool = True,
) -> dict[str, Any]:
    """Compare two analyzed semantic models (base vs target) across schema, DAX, M, relationships, and RLS."""
    b_parsed = base_analysis.get("parsed") or {}
    t_parsed = target_analysis.get("parsed") or {}

    b_tables = {(t["name"].lower()): t for t in (b_parsed.get("tables") or []) if not t.get("auto_date")}
    t_tables = {(t["name"].lower()): t for t in (t_parsed.get("tables") or []) if not t.get("auto_date")}

    tables_added: list[dict[str, Any]] = []
    tables_removed: list[dict[str, Any]] = []
    for k in sorted(set(t_tables) - set(b_tables)):
        tbl = t_tables[k]
        tables_added.append(
            {
                "name": tbl["name"],
                "columns_count": len(tbl.get("columns") or []),
                "measures_count": len(tbl.get("measures") or []),
            }
        )
    for k in sorted(set(b_tables) - set(t_tables)):
        tbl = b_tables[k]
        tables_removed.append(
            {
                "name": tbl["name"],
                "columns_count": len(tbl.get("columns") or []),
                "measures_count": len(tbl.get("measures") or []),
            }
        )

    # Columns (across common tables)
    cols_added: list[dict[str, Any]] = []
    cols_removed: list[dict[str, Any]] = []
    cols_modified: list[dict[str, Any]] = []
    common_table_keys = sorted(set(b_tables) & set(t_tables))

    for tk in common_table_keys:
        bt = b_tables[tk]
        tt = t_tables[tk]
        b_cols = {(c["name"].lower()): c for c in (bt.get("columns") or [])}
        t_cols = {(c["name"].lower()): c for c in (tt.get("columns") or [])}

        for ck in sorted(set(t_cols) - set(b_cols)):
            c = t_cols[ck]
            cols_added.append(
                {
                    "ref": f"{tt['name']}[{c['name']}]",
                    "table": tt["name"],
                    "name": c["name"],
                    "type": c.get("type", ""),
                    "is_calculated": bool(c.get("expr")),
                }
            )
        for ck in sorted(set(b_cols) - set(t_cols)):
            c = b_cols[ck]
            cols_removed.append(
                {
                    "ref": f"{bt['name']}[{c['name']}]",
                    "table": bt["name"],
                    "name": c["name"],
                    "type": c.get("type", ""),
                    "is_calculated": bool(c.get("expr")),
                }
            )
        for ck in sorted(set(b_cols) & set(t_cols)):
            bc = b_cols[ck]
            tc = t_cols[ck]
            changes: dict[str, dict[str, Any]] = {}
            for fld in ("type", "hidden", "sort_by", "folder", "format"):
                bv = bc.get(fld)
                tv = tc.get(fld)
                if bv != tv:
                    changes[fld] = {"base": bv, "target": tv}
            b_expr = bc.get("expr") or ""
            t_expr = tc.get("expr") or ""
            if _norm_code(b_expr, ignore_formatting_only) != _norm_code(t_expr, ignore_formatting_only):
                changes["expr"] = {
                    "base": mask_secrets(format_dax_pretty(b_expr)) if b_expr else "",
                    "target": mask_secrets(format_dax_pretty(t_expr)) if t_expr else "",
                }
            if changes:
                cols_modified.append(
                    {
                        "ref": f"{tt['name']}[{tc['name']}]",
                        "table": tt["name"],
                        "name": tc["name"],
                        "changes": changes,
                    }
                )

    # Measures (across all non-auto-date tables, keyed by (table_low, measure_low))
    b_measures: dict[tuple[str, str], tuple[str, dict[str, Any]]] = {}
    t_measures: dict[tuple[str, str], tuple[str, dict[str, Any]]] = {}
    for tk, tbl in b_tables.items():
        for m in tbl.get("measures") or []:
            b_measures[(tk, m["name"].lower())] = (tbl["name"], m)
    for tk, tbl in t_tables.items():
        for m in tbl.get("measures") or []:
            t_measures[(tk, m["name"].lower())] = (tbl["name"], m)

    measures_added: list[dict[str, Any]] = []
    measures_removed: list[dict[str, Any]] = []
    measures_modified: list[dict[str, Any]] = []

    for mk in sorted(set(t_measures) - set(b_measures)):
        tnm, m = t_measures[mk]
        measures_added.append(
            {
                "ref": f"{tnm}[{m['name']}]",
                "table": tnm,
                "name": m["name"],
                "format": m.get("format", ""),
                "folder": m.get("folder", ""),
                "expression": mask_secrets(format_dax_pretty(m.get("expr", ""))),
            }
        )
    for mk in sorted(set(b_measures) - set(t_measures)):
        tnm, m = b_measures[mk]
        measures_removed.append(
            {
                "ref": f"{tnm}[{m['name']}]",
                "table": tnm,
                "name": m["name"],
                "format": m.get("format", ""),
                "folder": m.get("folder", ""),
                "expression": mask_secrets(format_dax_pretty(m.get("expr", ""))),
            }
        )
    for mk in sorted(set(b_measures) & set(t_measures)):
        _, bm = b_measures[mk]
        tnm, tm = t_measures[mk]
        changes = {}
        b_expr = bm.get("expr") or ""
        t_expr = tm.get("expr") or ""
        if _norm_code(b_expr, ignore_formatting_only) != _norm_code(t_expr, ignore_formatting_only):
            changes["expr"] = {
                "base": mask_secrets(format_dax_pretty(b_expr)),
                "target": mask_secrets(format_dax_pretty(t_expr)),
            }
        for fld in ("format", "folder", "hidden", "description"):
            bv = bm.get(fld)
            tv = tm.get(fld)
            if bv != tv:
                changes[fld] = {"base": bv, "target": tv}
        if changes:
            measures_modified.append(
                {
                    "ref": f"{tnm}[{tm['name']}]",
                    "table": tnm,
                    "name": tm["name"],
                    "changes": changes,
                }
            )

    # Relationships (keyed canonically by from/to table+column)
    b_rels = {_rel_key(r): r for r in (b_parsed.get("relationships") or [])}
    t_rels = {_rel_key(r): r for r in (t_parsed.get("relationships") or [])}

    rels_added = [t_rels[k] for k in sorted(set(t_rels) - set(b_rels))]
    rels_removed = [b_rels[k] for k in sorted(set(b_rels) - set(t_rels))]
    rels_modified: list[dict[str, Any]] = []
    for k in sorted(set(b_rels) & set(t_rels)):
        br = b_rels[k]
        tr = t_rels[k]
        changes = {}
        for fld in ("cardinality", "bidirectional", "active"):
            if br.get(fld) != tr.get(fld):
                changes[fld] = {"base": br.get(fld), "target": tr.get(fld)}
        if changes:
            rels_modified.append(
                {
                    "relationship": _rel_label(tr),
                    "from_table": tr.get("from_table", ""),
                    "from_column": tr.get("from_column", ""),
                    "to_table": tr.get("to_table", ""),
                    "to_column": tr.get("to_column", ""),
                    "changes": changes,
                }
            )

    # Partitions (across common tables)
    parts_added: list[dict[str, Any]] = []
    parts_removed: list[dict[str, Any]] = []
    parts_modified: list[dict[str, Any]] = []
    for tk in common_table_keys:
        bt = b_tables[tk]
        tt = t_tables[tk]
        b_parts = {(p["name"].lower()): p for p in (bt.get("partitions") or [])}
        t_parts = {(p["name"].lower()): p for p in (tt.get("partitions") or [])}
        for pk in sorted(set(t_parts) - set(b_parts)):
            p = t_parts[pk]
            parts_added.append({"table": tt["name"], "name": p["name"], "kind": p.get("kind", ""), "mode": p.get("mode", "")})
        for pk in sorted(set(b_parts) - set(t_parts)):
            p = b_parts[pk]
            parts_removed.append({"table": bt["name"], "name": p["name"], "kind": p.get("kind", ""), "mode": p.get("mode", "")})
        for pk in sorted(set(b_parts) & set(t_parts)):
            bp = b_parts[pk]
            tp = t_parts[pk]
            changes = {}
            for fld in ("kind", "mode"):
                if bp.get(fld) != tp.get(fld):
                    changes[fld] = {"base": bp.get(fld), "target": tp.get(fld)}
            b_code = bp.get("code") or ""
            t_code = tp.get("code") or ""
            if _norm_code(b_code, ignore_formatting_only) != _norm_code(t_code, ignore_formatting_only):
                changes["code"] = {"base": mask_secrets(b_code), "target": mask_secrets(t_code)}
            if changes:
                parts_modified.append({"table": tt["name"], "name": tp["name"], "changes": changes})

    # Shared Expressions / Parameters
    b_exprs = {(e["name"].lower()): e for e in (b_parsed.get("expressions") or [])}
    t_exprs = {(e["name"].lower()): e for e in (t_parsed.get("expressions") or [])}
    exprs_added = [
        {"name": t_exprs[k]["name"], "kind": t_exprs[k].get("kind", ""), "default_value": mask_secrets(t_exprs[k].get("default_value", ""))}
        for k in sorted(set(t_exprs) - set(b_exprs))
    ]
    exprs_removed = [
        {"name": b_exprs[k]["name"], "kind": b_exprs[k].get("kind", ""), "default_value": mask_secrets(b_exprs[k].get("default_value", ""))}
        for k in sorted(set(b_exprs) - set(t_exprs))
    ]
    exprs_modified: list[dict[str, Any]] = []
    for k in sorted(set(b_exprs) & set(t_exprs)):
        be = b_exprs[k]
        te = t_exprs[k]
        changes = {}
        if be.get("kind") != te.get("kind"):
            changes["kind"] = {"base": be.get("kind"), "target": te.get("kind")}
        b_def = mask_secrets(be.get("default_value") or "")
        t_def = mask_secrets(te.get("default_value") or "")
        if b_def != t_def:
            changes["default_value"] = {"base": b_def, "target": t_def}
        b_c = be.get("code") or ""
        t_c = te.get("code") or ""
        if _norm_code(b_c, ignore_formatting_only) != _norm_code(t_c, ignore_formatting_only):
            changes["code"] = {"base": mask_secrets(b_c), "target": mask_secrets(t_c)}
        if changes:
            exprs_modified.append({"name": te["name"], "changes": changes})

    # RLS / OLS Roles
    b_roles = {(r["name"].lower()): r for r in (b_parsed.get("roles") or [])}
    t_roles = {(r["name"].lower()): r for r in (t_parsed.get("roles") or [])}
    roles_added = [
        {
            "name": t_roles[k]["name"],
            "permission": t_roles[k].get("permission", ""),
            "filters_count": len(t_roles[k].get("filters") or []),
            "ols_columns_count": len(t_roles[k].get("ols_columns") or []),
        }
        for k in sorted(set(t_roles) - set(b_roles))
    ]
    roles_removed = [
        {
            "name": b_roles[k]["name"],
            "permission": b_roles[k].get("permission", ""),
            "filters_count": len(b_roles[k].get("filters") or []),
            "ols_columns_count": len(b_roles[k].get("ols_columns") or []),
        }
        for k in sorted(set(b_roles) - set(t_roles))
    ]
    roles_modified: list[dict[str, Any]] = []
    for k in sorted(set(b_roles) & set(t_roles)):
        br = b_roles[k]
        tr = t_roles[k]
        changes = {}
        if br.get("permission") != tr.get("permission"):
            changes["permission"] = {"base": br.get("permission"), "target": tr.get("permission")}
        b_flt = {(f.get("table") or "").lower(): mask_secrets(f.get("filter_dax") or "") for f in (br.get("filters") or [])}
        t_flt = {(f.get("table") or "").lower(): mask_secrets(f.get("filter_dax") or "") for f in (tr.get("filters") or [])}
        b_flt_norm = {tbl: _norm_code(expr, ignore_formatting_only) for tbl, expr in b_flt.items()}
        t_flt_norm = {tbl: _norm_code(expr, ignore_formatting_only) for tbl, expr in t_flt.items()}
        if b_flt_norm != t_flt_norm:
            changes["table_filters"] = {"base": b_flt, "target": t_flt}
        b_ols = sorted(
            f"{o.get('table', '')}[{o.get('column', '')}]={o.get('permission', '')}"
            for o in (br.get("ols_columns") or [])
        )
        t_ols = sorted(
            f"{o.get('table', '')}[{o.get('column', '')}]={o.get('permission', '')}"
            for o in (tr.get("ols_columns") or [])
        )
        if b_ols != t_ols:
            changes["ols_columns"] = {"base": b_ols, "target": t_ols}
        if changes:
            roles_modified.append({"name": tr["name"], "changes": changes})

    # DAX User-Defined Functions (`definition/functions.tmdl`)
    b_funcs = {(f["name"].lower()): f for f in (b_parsed.get("functions") or [])}
    t_funcs = {(f["name"].lower()): f for f in (t_parsed.get("functions") or [])}
    funcs_added = [
        {"name": t_funcs[k]["name"], "description": t_funcs[k].get("description", "")}
        for k in sorted(set(t_funcs) - set(b_funcs))
    ]
    funcs_removed = [
        {"name": b_funcs[k]["name"], "description": b_funcs[k].get("description", "")}
        for k in sorted(set(b_funcs) - set(t_funcs))
    ]
    funcs_modified: list[dict[str, Any]] = []
    for k in sorted(set(b_funcs) & set(t_funcs)):
        bf = b_funcs[k]
        tf = t_funcs[k]
        b_ex = bf.get("expr") or ""
        t_ex = tf.get("expr") or ""
        if _norm_code(b_ex, ignore_formatting_only) != _norm_code(t_ex, ignore_formatting_only):
            funcs_modified.append(
                {
                    "name": tf["name"],
                    "changes": {"expression": {"base": mask_secrets(b_ex), "target": mask_secrets(t_ex)}},
                }
            )

    # Classify Breaking Changes & Silent Logic Risks (weighted by actual report/model usage)
    has_base_layouts = bool(base_analysis.get("has_parsed_layouts"))
    base_lineage = base_analysis.get("lineage") or {}
    base_lineage_low = {k.lower(): v for k, v in base_lineage.items()}

    def _col_usage_info(tbl_name: str, col_name: str) -> tuple[bool, bool, list[str]]:
        """Return (usage_known, is_used, report_names) for a base model column."""
        tbl_obj = b_tables.get(tbl_name.lower()) or {}
        for col_obj in tbl_obj.get("columns") or []:
            if (col_obj.get("name") or "").lower() == col_name.lower():
                u = col_obj.get("usage")
                if isinstance(u, dict) and u.get("status") in {"used", "unused"}:
                    return True, bool(u.get("is_referenced")), list(u.get("reports") or [])
                if isinstance(u, dict) and u.get("model_used"):
                    return True, True, list(u.get("reports") or [])
                break
        return False, True, []

    def _measure_usage_info(tbl_name: str, meas_name: str) -> tuple[bool, bool, list[str]]:
        """Return (usage_known, is_used, report_names) for a base model measure."""
        m_key = f"{tbl_name}[{meas_name}]".lower()
        info = base_lineage_low.get(m_key)
        if not isinstance(info, dict):
            return False, True, []
        rep_refs = info.get("used_in_reports") or []
        rep_names: list[str] = []
        for rr in rep_refs:
            if isinstance(rr, dict):
                rn = str(rr.get("report_name") or rr.get("report") or rr.get("name") or "").strip()
                if rn and rn not in rep_names:
                    rep_names.append(rn)
            elif isinstance(rr, str) and rr.strip() and rr.strip() not in rep_names:
                rep_names.append(rr.strip())
        if has_base_layouts and "is_used_any" in info:
            return True, bool(info.get("is_used_any")), rep_names
        if rep_names or info.get("downstream_measures"):
            return True, True, rep_names
        return False, True, rep_names

    breaking_changes: list[dict[str, Any]] = []
    silent_logic_changes = 0
    for t in tables_removed:
        breaking_changes.append(
            {"severity": "high", "category": "table_removed", "object": t["name"], "detail": f"Table '{t['name']}' was removed."}
        )
    for c in cols_removed:
        known, is_used, rep_names = _col_usage_info(c["table"], c["name"])
        if known and not is_used:
            breaking_changes.append(
                {
                    "severity": "low",
                    "category": "column_removed",
                    "object": c["ref"],
                    "unused": True,
                    "detail": f"Unused column '{c['ref']}' was removed (0 scanned report/model references).",
                }
            )
        else:
            rep_note = f" (bound in {len(rep_names)} report(s): {', '.join(rep_names[:3])})" if rep_names else ""
            breaking_changes.append(
                {
                    "severity": "high",
                    "category": "column_removed",
                    "object": c["ref"],
                    "detail": f"Column '{c['ref']}' was removed{rep_note}.",
                }
            )
    for c in cols_modified:
        if "type" in c["changes"]:
            ch = c["changes"]["type"]
            breaking_changes.append(
                {
                    "severity": "high",
                    "category": "column_type_changed",
                    "object": c["ref"],
                    "detail": f"Column '{c['ref']}' dataType changed from '{ch['base']}' to '{ch['target']}'.",
                }
            )
    for m in measures_removed:
        known, is_used, rep_names = _measure_usage_info(m["table"], m["name"])
        if known and not is_used:
            breaking_changes.append(
                {
                    "severity": "low",
                    "category": "measure_removed",
                    "object": m["ref"],
                    "unused": True,
                    "detail": f"Unused measure '{m['ref']}' was removed (0 scanned report/model references).",
                }
            )
        else:
            rep_note = f" (bound in {len(rep_names)} report(s): {', '.join(rep_names[:3])})" if rep_names else ""
            breaking_changes.append(
                {
                    "severity": "high",
                    "category": "measure_removed",
                    "object": m["ref"],
                    "detail": f"Measure '{m['ref']}' was removed{rep_note}.",
                }
            )
    for m in measures_modified:
        if "expr" in m.get("changes", {}):
            silent_logic_changes += 1
            _, _, rep_names = _measure_usage_info(m["table"], m["name"])
            if rep_names:
                breaking_changes.append(
                    {
                        "severity": "high",
                        "category": "measure_logic_changed",
                        "object": m["ref"],
                        "detail": (
                            f"Silent metric change: DAX expression of report-bound measure '{m['ref']}' changed "
                            f"(used in {len(rep_names)} report(s): {', '.join(rep_names[:3])})."
                        ),
                    }
                )
            else:
                breaking_changes.append(
                    {
                        "severity": "medium",
                        "category": "measure_logic_changed",
                        "object": m["ref"],
                        "detail": f"Silent logic change: DAX expression of measure '{m['ref']}' changed under the same name.",
                    }
                )
    for r in rels_removed:
        lbl = _rel_label(r)
        breaking_changes.append(
            {"severity": "high", "category": "relationship_removed", "object": lbl, "detail": f"Relationship '{lbl}' was removed."}
        )
    for r in rels_modified:
        lbl = r["relationship"]
        ch = r["changes"]
        if ch.get("active", {}).get("target") is False:
            breaking_changes.append(
                {"severity": "high", "category": "relationship_deactivated", "object": lbl, "detail": f"Relationship '{lbl}' was deactivated."}
            )
        if "cardinality" in ch:
            breaking_changes.append(
                {
                    "severity": "high",
                    "category": "relationship_cardinality_changed",
                    "object": lbl,
                    "detail": f"Relationship '{lbl}' cardinality changed from '{ch['cardinality']['base']}' to '{ch['cardinality']['target']}'.",
                }
            )
        if "bidirectional" in ch:
            breaking_changes.append(
                {
                    "severity": "medium",
                    "category": "relationship_direction_changed",
                    "object": lbl,
                    "detail": f"Relationship '{lbl}' bidirectional cross-filtering changed from {ch['bidirectional']['base']} to {ch['bidirectional']['target']}.",
                }
            )
    for role in roles_removed:
        breaking_changes.append(
            {
                "severity": "high",
                "category": "rls_role_removed",
                "object": role["name"],
                "detail": f"RLS role '{role['name']}' was removed.",
            }
        )
    for role in roles_modified:
        breaking_changes.append(
            {
                "severity": "medium",
                "category": "rls_role_modified",
                "object": role["name"],
                "detail": f"RLS role '{role['name']}' security definition changed ({', '.join(sorted(role['changes']))}).",
            }
        )
    for fn in funcs_removed:
        breaking_changes.append(
            {
                "severity": "high",
                "category": "function_removed",
                "object": fn["name"],
                "detail": f"DAX user-defined function '{fn['name']}' was removed.",
            }
        )
    for fn in funcs_modified:
        silent_logic_changes += 1
        breaking_changes.append(
            {
                "severity": "medium",
                "category": "function_expression_changed",
                "object": fn["name"],
                "detail": f"DAX user-defined function '{fn['name']}' expression changed (silent logic risk for dependent measures).",
            }
        )

    impacted_base_reports: list[dict[str, str]] = []
    if check_report_impact:
        removed_tables_low = {t["name"].lower() for t in tables_removed}
        removed_cols_low = {(c["table"].lower(), c["name"].lower()) for c in cols_removed}
        removed_measures_low = {(m["table"].lower(), m["name"].lower()) for m in measures_removed}
        removed_measure_names_low = {m["name"].lower() for m in measures_removed}
        target_measure_names_low = {m["name"].lower() for _, m in t_measures.values()}
        impacted_base_reports = _collect_impacted_base_reports(
            base_analysis,
            removed_tables_low,
            removed_cols_low,
            removed_measures_low,
            target_measure_names_low,
            removed_measure_names_low,
        )

    summary = {
        "tables": {"added": len(tables_added), "removed": len(tables_removed)},
        "columns": {"added": len(cols_added), "removed": len(cols_removed), "modified": len(cols_modified)},
        "measures": {"added": len(measures_added), "removed": len(measures_removed), "modified": len(measures_modified)},
        "relationships": {"added": len(rels_added), "removed": len(rels_removed), "modified": len(rels_modified)},
        "partitions": {"added": len(parts_added), "removed": len(parts_removed), "modified": len(parts_modified)},
        "expressions": {"added": len(exprs_added), "removed": len(exprs_removed), "modified": len(exprs_modified)},
        "rls_roles": {"added": len(roles_added), "removed": len(roles_removed), "modified": len(roles_modified)},
        "functions": {"added": len(funcs_added), "removed": len(funcs_removed), "modified": len(funcs_modified)},
        "breaking_changes": len(breaking_changes),
        "silent_logic_changes": silent_logic_changes,
        "impacted_base_reports": len(impacted_base_reports),
        "impacted_broken_visuals": len(
            {(imp.get("report"), imp.get("page"), imp.get("visual")) for imp in impacted_base_reports if imp.get("impact_kind") == "broken_visual"}
        ),
    }

    return {
        "base": {
            "dataset_id": base_analysis.get("dataset_id", ""),
            "name": base_analysis.get("name", ""),
            "workspace": base_analysis.get("workspace", ""),
        },
        "target": {
            "dataset_id": target_analysis.get("dataset_id", ""),
            "name": target_analysis.get("name", ""),
            "workspace": target_analysis.get("workspace", ""),
        },
        "options": {
            "check_report_impact": bool(check_report_impact),
            "ignore_formatting_only": bool(ignore_formatting_only),
        },
        "summary": summary,
        "breaking_changes": breaking_changes,
        "impacted_base_reports": impacted_base_reports,
        "tables": {"added": tables_added, "removed": tables_removed},
        "columns": {"added": cols_added, "removed": cols_removed, "modified": cols_modified},
        "measures": {"added": measures_added, "removed": measures_removed, "modified": measures_modified},
        "relationships": {"added": rels_added, "removed": rels_removed, "modified": rels_modified},
        "partitions": {"added": parts_added, "removed": parts_removed, "modified": parts_modified},
        "expressions": {"added": exprs_added, "removed": exprs_removed, "modified": exprs_modified},
        "rls_roles": {"added": roles_added, "removed": roles_removed, "modified": roles_modified},
        "functions": {"added": funcs_added, "removed": funcs_removed, "modified": funcs_modified},
    }


def render_diff_markdown(diff_payload: dict[str, Any]) -> str:
    """Format a diff_semantic_models() payload into clean GitHub-flavored Markdown."""
    base = diff_payload.get("base") or {}
    target = diff_payload.get("target") or {}
    summary = diff_payload.get("summary") or {}

    lines = [
        f"# Semantic Model Diff: {base.get('name', 'Base')} -> {target.get('name', 'Target')}",
        "",
        f"- **Base Model:** `{base.get('name', '')}` (Workspace: `{base.get('workspace', '')}`)",
        f"- **Target Model:** `{target.get('name', '')}` (Workspace: `{target.get('workspace', '')}`)",
        f"- **Breaking Changes & Risk Signals:** {summary.get('breaking_changes', 0)} (Silent DAX Logic Changes: {summary.get('silent_logic_changes', 0)})",
        f"- **Impacted Base Report Bindings:** {summary.get('impacted_base_reports', 0)}",
        "",
        "## Summary",
        "",
        "| Object Type | Added | Removed | Modified |",
        "| --- | ---: | ---: | ---: |",
        f"| Tables | {summary.get('tables', {}).get('added', 0)} | {summary.get('tables', {}).get('removed', 0)} | - |",
        f"| Columns | {summary.get('columns', {}).get('added', 0)} | {summary.get('columns', {}).get('removed', 0)} | {summary.get('columns', {}).get('modified', 0)} |",
        f"| DAX Measures | {summary.get('measures', {}).get('added', 0)} | {summary.get('measures', {}).get('removed', 0)} | {summary.get('measures', {}).get('modified', 0)} |",
        f"| Relationships | {summary.get('relationships', {}).get('added', 0)} | {summary.get('relationships', {}).get('removed', 0)} | {summary.get('relationships', {}).get('modified', 0)} |",
        f"| Partitions | {summary.get('partitions', {}).get('added', 0)} | {summary.get('partitions', {}).get('removed', 0)} | {summary.get('partitions', {}).get('modified', 0)} |",
        f"| Shared Expressions | {summary.get('expressions', {}).get('added', 0)} | {summary.get('expressions', {}).get('removed', 0)} | {summary.get('expressions', {}).get('modified', 0)} |",
        f"| RLS Roles | {summary.get('rls_roles', {}).get('added', 0)} | {summary.get('rls_roles', {}).get('removed', 0)} | {summary.get('rls_roles', {}).get('modified', 0)} |",
        f"| DAX Functions | {summary.get('functions', {}).get('added', 0)} | {summary.get('functions', {}).get('removed', 0)} | {summary.get('functions', {}).get('modified', 0)} |",
        "",
    ]

    breaking = diff_payload.get("breaking_changes") or []
    lines.append("## Breaking Changes")
    lines.append("")
    if not breaking:
        lines.append("No breaking changes detected.")
    else:
        for b in breaking:
            lines.append(f"- **[{b.get('severity', 'high').upper()}] {b.get('category', '')}:** `{b.get('object', '')}` - {b.get('detail', '')}")
    lines.append("")

    impacts = diff_payload.get("impacted_base_reports") or []
    if impacts:
        lines.append("## Impacted Base Reports")
        lines.append("")
        lines.append("| Report | Workspace | Page | Visual | Broken Field | Reason |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for imp in impacts:
            lines.append(
                f"| {imp.get('report', '')} | {imp.get('workspace', '')} | {imp.get('page', '')} | "
                f"{imp.get('visual', '')} | `{imp.get('broken_field', '')}` | {imp.get('reason', '')} |"
            )
        lines.append("")

    tbls = diff_payload.get("tables") or {}
    if tbls.get("added") or tbls.get("removed"):
        lines.append("## Tables")
        lines.append("")
        for t in tbls.get("added") or []:
            lines.append(f"- **Added:** `{t['name']}` ({t.get('columns_count', 0)} columns, {t.get('measures_count', 0)} measures)")
        for t in tbls.get("removed") or []:
            lines.append(f"- **Removed:** `{t['name']}` ({t.get('columns_count', 0)} columns, {t.get('measures_count', 0)} measures)")
        lines.append("")

    cols = diff_payload.get("columns") or {}
    if cols.get("added") or cols.get("removed") or cols.get("modified"):
        lines.append("## Columns")
        lines.append("")
        for c in cols.get("added") or []:
            lines.append(f"- **Added:** `{c['ref']}` ({c.get('type', '')})")
        for c in cols.get("removed") or []:
            lines.append(f"- **Removed:** `{c['ref']}` ({c.get('type', '')})")
        for c in cols.get("modified") or []:
            ch_keys = ", ".join(sorted((c.get("changes") or {}).keys()))
            lines.append(f"- **Modified:** `{c['ref']}` (changed: {ch_keys})")
        lines.append("")

    meas = diff_payload.get("measures") or {}
    if meas.get("added") or meas.get("removed") or meas.get("modified"):
        lines.append("## DAX Measures")
        lines.append("")
        for m in meas.get("added") or []:
            lines.append(f"- **Added:** `{m['ref']}`")
        for m in meas.get("removed") or []:
            lines.append(f"- **Removed:** `{m['ref']}`")
        for m in meas.get("modified") or []:
            ch_keys = ", ".join(sorted((m.get("changes") or {}).keys()))
            lines.append(f"- **Modified:** `{m['ref']}` (changed: {ch_keys})")
        lines.append("")

    rels = diff_payload.get("relationships") or {}
    if rels.get("added") or rels.get("removed") or rels.get("modified"):
        lines.append("## Relationships")
        lines.append("")
        for r in rels.get("added") or []:
            lines.append(f"- **Added:** `{_rel_label(r)}` ({r.get('cardinality', '')})")
        for r in rels.get("removed") or []:
            lines.append(f"- **Removed:** `{_rel_label(r)}` ({r.get('cardinality', '')})")
        for r in rels.get("modified") or []:
            ch_keys = ", ".join(sorted((r.get("changes") or {}).keys()))
            lines.append(f"- **Modified:** `{r.get('relationship', '')}` (changed: {ch_keys})")
        lines.append("")

    parts = diff_payload.get("partitions") or {}
    if parts.get("added") or parts.get("removed") or parts.get("modified"):
        lines.append("## Partitions")
        lines.append("")
        for p in parts.get("added") or []:
            lines.append(f"- **Added:** `{p['table']}` / `{p['name']}` ({p.get('kind', '')}, {p.get('mode', '')})")
        for p in parts.get("removed") or []:
            lines.append(f"- **Removed:** `{p['table']}` / `{p['name']}` ({p.get('kind', '')}, {p.get('mode', '')})")
        for p in parts.get("modified") or []:
            ch_keys = ", ".join(sorted((p.get("changes") or {}).keys()))
            lines.append(f"- **Modified:** `{p['table']}` / `{p['name']}` (changed: {ch_keys})")
        lines.append("")

    exprs = diff_payload.get("expressions") or {}
    if exprs.get("added") or exprs.get("removed") or exprs.get("modified"):
        lines.append("## Shared Expressions")
        lines.append("")
        for e in exprs.get("added") or []:
            lines.append(f"- **Added:** `{e['name']}` ({e.get('kind', '')})")
        for e in exprs.get("removed") or []:
            lines.append(f"- **Removed:** `{e['name']}` ({e.get('kind', '')})")
        for e in exprs.get("modified") or []:
            ch_keys = ", ".join(sorted((e.get("changes") or {}).keys()))
            lines.append(f"- **Modified:** `{e['name']}` (changed: {ch_keys})")
        lines.append("")

    roles = diff_payload.get("rls_roles") or {}
    if roles.get("added") or roles.get("removed") or roles.get("modified"):
        lines.append("## RLS Roles")
        lines.append("")
        for r in roles.get("added") or []:
            lines.append(f"- **Added:** `{r['name']}` ({r.get('permission', '')})")
        for r in roles.get("removed") or []:
            lines.append(f"- **Removed:** `{r['name']}` ({r.get('permission', '')})")
        for r in roles.get("modified") or []:
            ch_keys = ", ".join(sorted((r.get("changes") or {}).keys()))
            lines.append(f"- **Modified:** `{r['name']}` (changed: {ch_keys})")
        lines.append("")

    return mask_secrets("\n".join(lines).rstrip() + "\n")
