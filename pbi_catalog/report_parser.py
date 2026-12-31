"""
Unified Power BI Report Layout, PBIR Visual Binding, Filter/Slicer Inspector, and Thin-Report DAX Parser.

Supports:
1. Power BI Service / Fabric `getDefinition` report payloads (both PBIR `definition/pages/*` and legacy `report.json`).
2. Local `.pbix` archives (`Report/Layout` UTF-16LE/UTF-8 JSON and modern PBIR-in-PBIX `Report/definition/pages/*`).
3. Local `.pbip` / `.Report` project folders (`definition/pages/*`, `definition/reportExtensions.json`, or `report.json`).
4. Privacy-first literal redaction (`redact_report_layout_literals`) so `anonymous=True` never leaks business filter values.
"""

from __future__ import annotations

import copy
import json
import math
import re
import zipfile
from pathlib import Path
from typing import Any

from .report_style import (
    MAX_THEME_JSON_BYTES,
    extract_page_style,
    extract_visual_style,
    is_theme_resource_path,
    public_theme,
    redact_style_literals,
    resolve_theme_context,
)
from .security import mask_secrets

LAYOUT_VERSION = 5

NON_DATA_VISUAL_ROLES: frozenset[str] = frozenset({"sort by", "conditional formatting"})


def field_binding_kind(fld: dict[str, Any] | None) -> str:
    """Return canonical visual field binding kind: 'data', 'sort', or 'formatting'."""
    if not isinstance(fld, dict):
        return "data"
    bk = str(fld.get("binding_kind") or "").strip().lower()
    if bk in ("data", "sort", "formatting"):
        return bk
    role_l = str(fld.get("role") or "").strip().lower()
    if role_l == "sort by":
        return "sort"
    if role_l == "conditional formatting":
        return "formatting"
    return "data"

VISUAL_TYPE_LABELS: dict[str, str] = {
    "barChart": "Bar Chart",
    "columnChart": "Column Chart",
    "lineChart": "Line Chart",
    "areaChart": "Area Chart",
    "clusteredBarChart": "Clustered Bar",
    "clusteredColumnChart": "Clustered Column",
    "stackedBarChart": "Stacked Bar",
    "stackedColumnChart": "Stacked Column",
    "hundredPercentStackedBarChart": "100% Stacked Bar",
    "hundredPercentStackedColumnChart": "100% Stacked Column",
    "lineClusteredColumnComboChart": "Line & Column Combo",
    "lineStackedColumnComboChart": "Line & Stacked Column",
    "ribbonChart": "Ribbon Chart",
    "waterfallChart": "Waterfall",
    "funnelChart": "Funnel",
    "scatterChart": "Scatter",
    "pieChart": "Pie Chart",
    "donutChart": "Donut Chart",
    "treemap": "Treemap",
    "map": "Map",
    "filledMap": "Filled Map",
    "azureMap": "Azure Map",
    "shapeMap": "Shape Map",
    "gauge": "Gauge",
    "kpi": "KPI Card",
    "card": "Card",
    "cardVisual": "New Card",
    "multiRowCard": "Multi-Row Card",
    "tableEx": "Table",
    "pivotTable": "Matrix",
    "matrix": "Matrix",
    "slicer": "Slicer",
    "advancedSlicerVisual": "Button Slicer",
    "textbox": "Text Box",
    "image": "Image",
    "actionButton": "Action Button",
    "basicShape": "Shape",
    "shape": "Shape",
    "group": "Visual Group",
    "pageNavigator": "Page Navigator",
    "bookmarkNavigator": "Bookmark Navigator",
    "decompositionTreeVisual": "Decomposition Tree",
    "keyDriversVisual": "Key Influencers",
}

DECORATIVE_VISUAL_TYPES = {
    "textbox",
    "image",
    "basicShape",
    "shape",
    "group",
    "actionButton",
    "pageNavigator",
    "bookmarkNavigator",
}

BUILTIN_VISUAL_TYPES: set[str] = (
    set(VISUAL_TYPE_LABELS.keys())
    | set(DECORATIVE_VISUAL_TYPES)
    | {
        "stackedAreaChart",
        "hundredPercentStackedAreaChart",
        "listSlicer",
        "textSlicer",
        "qnaVisual",
        "scriptVisual",
        "pythonVisual",
        "aiNarratives",
        "paginatedReport",
        "powerApps",
        "powerAutomate",
        "scorecard",
        "metrics",
        "visual",
    }
)
_BUILTIN_VISUAL_TYPES_LOWER: set[str] = {v.lower() for v in BUILTIN_VISUAL_TYPES}

_AGG_LABELS = {
    0: "Sum",
    1: "Average",
    2: "Distinct count",
    3: "Min",
    4: "Max",
    5: "Count",
    6: "Median",
    7: "Std dev",
    8: "Variance",
}
_CMP_OPS = {0: "=", 1: ">", 2: ">=", 3: "<", 4: "<="}


def is_custom_visual_type(vtype: str) -> bool:
    """Return True when `vtype` is non-empty, not 'visual', and not in BUILTIN_VISUAL_TYPES."""
    clean = (vtype or "").strip()
    if not clean:
        return False
    low = clean.lower()
    if low == "visual":
        return False
    return low not in _BUILTIN_VISUAL_TYPES_LOWER


def readable_visual_type(vtype: str) -> str:
    if not vtype:
        return "Visual"
    return VISUAL_TYPE_LABELS.get(vtype, vtype)


def _make_field_entry(
    f_info: dict[str, Any],
    role: str,
    display: str,
    binding_kind: str = "data",
) -> dict[str, Any]:
    """Create a visual field binding dict and flag implicit column aggregations."""
    bk = binding_kind if binding_kind in ("data", "sort", "formatting") else "data"
    entry: dict[str, Any] = {**f_info, "role": role, "display": display, "binding_kind": bk}
    if bk == "data" and (f_info.get("kind") or "").lower() == "column" and bool(f_info.get("agg")):
        entry["is_implicit_measure"] = True
    return entry


def _loads(val: Any, default: Any = None) -> Any:
    if isinstance(val, (dict, list)):
        return val
    if isinstance(val, str) and val.strip():
        try:
            return json.loads(val.lstrip("\ufeff"))
        except ValueError:
            return default
    return default


def _fnum(val: Any, default: float) -> float:
    """Position or size as a finite number; `1e999` is valid JSON but would write `Infinity` in the portal."""
    try:
        num = float(val or default)
    except (TypeError, ValueError):
        return float(default)
    return num if math.isfinite(num) else float(default)


def _resolve_source_entity(expr_node: Any, alias_map: dict[str, str]) -> str:
    if not isinstance(expr_node, dict):
        return ""
    sref = expr_node.get("SourceRef")
    if isinstance(sref, dict):
        if sref.get("Entity"):
            return str(sref["Entity"])
        src_alias = str(sref.get("Source") or "")
        if src_alias and src_alias in alias_map:
            return alias_map[src_alias]
        return src_alias
    for sub in expr_node.values():
        if isinstance(sub, dict):
            found = _resolve_source_entity(sub, alias_map)
            if found:
                return found
    return ""


def _extract_field_ref(expr: Any, alias_map: dict[str, str] | None = None) -> dict[str, str] | None:
    """Extract `{entity, property, kind, ref, agg?, level?}` from a Power BI query AST expression."""
    amap = alias_map or {}
    if not isinstance(expr, dict):
        return None

    if "Measure" in expr and isinstance(expr["Measure"], dict):
        m = expr["Measure"]
        ent = _resolve_source_entity(m.get("Expression"), amap)
        prop = str(m.get("Property") or "").strip()
        if prop:
            return {
                "entity": ent,
                "property": prop,
                "kind": "measure",
                "ref": f"{ent}[{prop}]" if ent else f"[{prop}]",
            }

    if "Column" in expr and isinstance(expr["Column"], dict):
        c = expr["Column"]
        ent = _resolve_source_entity(c.get("Expression"), amap)
        prop = str(c.get("Property") or "").strip()
        if prop:
            return {
                "entity": ent,
                "property": prop,
                "kind": "column",
                "ref": f"{ent}[{prop}]" if ent else prop,
            }

    if "Aggregation" in expr and isinstance(expr["Aggregation"], dict):
        agg_node = expr["Aggregation"]
        inner = _extract_field_ref(agg_node.get("Expression"), amap)
        if inner:
            out = dict(inner)
            fn_id = agg_node.get("Function")
            if fn_id is not None:
                out["agg"] = _AGG_LABELS.get(fn_id, f"Agg({fn_id})")
            return out

    if "SparklineData" in expr and isinstance(expr["SparklineData"], dict):
        return _extract_field_ref(expr["SparklineData"].get("Measure"), amap)

    if "HierarchyLevel" in expr and isinstance(expr["HierarchyLevel"], dict):
        hl = expr["HierarchyLevel"]
        lvl = str(hl.get("Level") or "").strip()
        h_expr = hl.get("Expression")
        if isinstance(h_expr, dict) and "Hierarchy" in h_expr and isinstance(h_expr["Hierarchy"], dict):
            h_obj = h_expr["Hierarchy"]
            he = h_obj.get("Expression") or {}
            if isinstance(he, dict) and "PropertyVariationSource" in he and isinstance(he["PropertyVariationSource"], dict):
                pv = he["PropertyVariationSource"]
                ent = _resolve_source_entity(pv.get("Expression"), amap)
                prop = str(pv.get("Property") or "").strip()
                if prop:
                    return {
                        "entity": ent,
                        "property": prop,
                        "kind": "column",
                        "level": lvl,
                        "ref": f"{ent}[{prop}]" if ent else prop,
                    }
            ent = _resolve_source_entity(he, amap)
            h_prop = str(h_obj.get("Hierarchy") or "").strip()
            target = lvl or h_prop
            if target:
                return {
                    "entity": ent,
                    "property": target,
                    "kind": "hierarchy",
                    "level": lvl,
                    "ref": f"{ent}[{target}]" if ent else target,
                }
        ent = _resolve_source_entity(h_expr, amap)
        if lvl:
            return {
                "entity": ent,
                "property": lvl,
                "kind": "hierarchy",
                "level": lvl,
                "ref": f"{ent}[{lvl}]" if ent else lvl,
            }

    for k in ("field", "expr", "Expression"):
        if k in expr and isinstance(expr[k], dict):
            res = _extract_field_ref(expr[k], amap)
            if res:
                return res

    return None


def _walk_ast_field_refs(node: Any, alias_map: dict[str, str] | None = None) -> list[dict[str, str]]:
    """Recursively collect deduplicated Power BI query AST field references across filters, sorts, and fx objects."""
    found: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()

    def _visit(cur: Any, amap: dict[str, str]) -> None:
        if isinstance(cur, list):
            for elem in cur:
                _visit(elem, amap)
            return
        if not isinstance(cur, dict):
            return
        local_map = amap
        from_arr = cur.get("From")
        if isinstance(from_arr, list):
            local_map = dict(amap)
            for fr in from_arr:
                if isinstance(fr, dict) and fr.get("Name") and fr.get("Entity"):
                    local_map[str(fr["Name"])] = str(fr["Entity"])

        if any(k in cur for k in ("Measure", "Column", "Aggregation", "SparklineData", "HierarchyLevel")):
            ref_info = _extract_field_ref(cur, local_map)
            if ref_info and ref_info.get("property"):
                sig = (
                    ref_info.get("kind", "").lower(),
                    ref_info.get("entity", "").lower(),
                    ref_info.get("property", "").lower(),
                )
                if sig not in seen:
                    seen.add(sig)
                    found.append(ref_info)
                return

        for k, sub in cur.items():
            if k == "From":
                continue
            if isinstance(sub, (dict, list)):
                _visit(sub, local_map)

    _visit(node, alias_map or {})
    return found


def _literal_val(v: Any) -> str:
    s = str(v)
    if s == "null":
        return "(blank)"
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return mask_secrets(s[1:-1].replace("''", "'"))
    if re.fullmatch(r"-?\d+(\.\d+)?[LDM]", s):
        return s[:-1]
    m = re.fullmatch(r"datetime'([^']+)'", s)
    return m.group(1) if m else mask_secrets(s)


def _lit_node(node: Any) -> str:
    if not isinstance(node, dict):
        return ""
    return _literal_val((node.get("Literal") or {}).get("Value", ""))


def _fname(f: dict[str, str] | None) -> str:
    if not f:
        return "?"
    base = f.get("ref") or f"{f.get('entity', '')}[{f.get('property', '')}]"
    if f.get("agg"):
        base = f"{f['agg']}({base})"
    if f.get("level") and f.get("kind") == "column":
        base = f"{base} ({f['level']})"
    return base


def _cond_text(cond: Any, aliases: dict[str, str]) -> tuple[str, list[str]]:
    """Return `(readable_condition, literal_values)` for a Power BI filter AST condition."""
    if not isinstance(cond, dict):
        return "", []
    if "In" in cond and isinstance(cond["In"], dict):
        i = cond["In"]
        flds = [_fname(_extract_field_ref(e, aliases)) for e in (i.get("Expressions") or [])]
        vals = [" / ".join(_lit_node(x) for x in row) for row in (i.get("Values") or []) if isinstance(row, list)]
        if not vals and i.get("Table"):
            return f"{', '.join(flds)} in (table)", []
        return f"{', '.join(flds)} in ({', '.join(vals)})", vals
    if "Not" in cond and isinstance(cond["Not"], dict):
        inner = cond["Not"].get("Expression")
        t, v = _cond_text(inner, aliases)
        # Decide on the tree, not on the text: a value may hold " in (" itself and must stay exactly as it is in `v`
        return (t.replace(" in (", " not in (", 1) if isinstance(inner, dict) and "In" in inner else f"not ({t})"), v
    if "Comparison" in cond and isinstance(cond["Comparison"], dict):
        c = cond["Comparison"]
        right = c.get("Right") or {}
        if isinstance(right, dict) and "Literal" in right:
            val = _lit_node(right)
            return f"{_fname(_extract_field_ref(c.get('Left'), aliases))} {_CMP_OPS.get(c.get('ComparisonKind'), '?')} {val}", [val]
        rhs_f = _fname(_extract_field_ref(right, aliases))
        return f"{_fname(_extract_field_ref(c.get('Left'), aliases))} {_CMP_OPS.get(c.get('ComparisonKind'), '?')} {rhs_f}", []
    for op, word in (("And", "and"), ("Or", "or")):
        if op in cond and isinstance(cond[op], dict):
            a, va = _cond_text(cond[op].get("Left"), aliases)
            b, vb = _cond_text(cond[op].get("Right"), aliases)
            return f"({a} {word} {b})", va + vb
    for op, word in (("Contains", "contains"), ("StartsWith", "starts with"), ("EndsWith", "ends with")):
        if op in cond and isinstance(cond[op], dict):
            c = cond[op]
            val = _lit_node(c.get("Right"))
            return f"{_fname(_extract_field_ref(c.get('Left'), aliases))} {word} {val}", [val]
    if "Between" in cond and isinstance(cond["Between"], dict):
        c = cond["Between"]
        lo, hi = _lit_node(c.get("LowerBound")), _lit_node(c.get("UpperBound"))
        return f"{_fname(_extract_field_ref(c.get('Expression'), aliases))} between {lo} and {hi}", [lo, hi]
    return "", []


def _parse_filter_def(flt: Any) -> tuple[str, list[str]]:
    flt_obj = _loads(flt, {}) or {}
    if not isinstance(flt_obj, dict):
        return "", []
    aliases = {
        str(f.get("Name") or ""): str(f.get("Entity") or "")
        for f in (flt_obj.get("From") or [])
        if isinstance(f, dict)
    }
    texts: list[str] = []
    values: list[str] = []
    for w in flt_obj.get("Where") or []:
        if isinstance(w, dict):
            t, v = _cond_text(w.get("Condition"), aliases)
            if t:
                texts.append(t)
                values.extend(v)
    return " and ".join(texts), values


def _parse_filters_full(raw_filters: Any, level: str) -> tuple[list[str], list[dict[str, Any]], list[dict[str, Any]]]:
    """Return `(ref_strings, rich_filter_items, structured_filter_fields)`."""
    arr = _loads(raw_filters, [])
    if not isinstance(arr, list):
        return [], [], []
    refs: list[str] = []
    seen_refs: set[str] = set()
    field_refs: list[dict[str, Any]] = []
    field_ref_by_sig: dict[tuple[str, str, str], dict[str, Any]] = {}
    items: list[dict[str, Any]] = []

    def _add_fref(fr: dict[str, Any], has_cond: bool, cond_txt: str) -> None:
        if not fr or not fr.get("property"):
            return
        r_str = fr.get("ref") or ""
        if r_str and r_str not in seen_refs:
            seen_refs.add(r_str)
            refs.append(r_str)
        sig = (str(fr.get("kind", "")).lower(), str(fr.get("entity", "")).lower(), str(fr.get("property", "")).lower())
        existing = field_ref_by_sig.get(sig)
        if existing is None:
            rec: dict[str, Any] = {
                **fr,
                "has_condition": bool(has_cond),
                "filter_level": level,
                "origin": "filter",
            }
            if cond_txt:
                rec["condition"] = cond_txt
            field_ref_by_sig[sig] = rec
            field_refs.append(rec)
        elif has_cond:
            existing["has_condition"] = True
            if cond_txt and not existing.get("condition"):
                existing["condition"] = cond_txt

    for f in arr:
        if not isinstance(f, dict):
            continue
        fld = _extract_field_ref(f.get("field") or f.get("expression"))
        raw_flt_obj = _loads(f.get("filter"), {}) or {}
        ast_refs = _walk_ast_field_refs([f.get("field") or f.get("expression"), raw_flt_obj])
        cond, values = _parse_filter_def(raw_flt_obj)
        raw_where = raw_flt_obj.get("Where") if isinstance(raw_flt_obj, dict) else None
        has_condition = bool(cond or values or (isinstance(raw_where, list) and len(raw_where) > 0))
        if fld:
            _add_fref(fld, has_condition, cond)
        for ar in ast_refs:
            _add_fref(ar, has_condition, cond)
        if level == "visual" and not has_condition:
            continue
        if not fld and not has_condition:
            continue
        is_hidden = bool(f.get("isHiddenInViewMode"))
        is_locked = bool(f.get("isLockedInViewMode"))
        how_created = str(f.get("howCreated") or "").strip()
        has_hardcoded_literals = bool(values)
        is_hidden_or_locked_hardcoded = bool((is_hidden or is_locked) and has_hardcoded_literals)
        item_dict: dict[str, Any] = {
            "level": level,
            "name": str(f.get("name") or ""),
            "field": fld,
            "field_refs": ast_refs,
            "ref": fld["ref"] if fld else "",
            "type": str(f.get("type") or ""),
            "condition": cond,
            "has_condition": has_condition,
            "values": values,
            "hidden": is_hidden,
            "locked": is_locked,
            "has_hardcoded_literals": has_hardcoded_literals,
            "is_hidden_or_locked_hardcoded": is_hidden_or_locked_hardcoded,
        }
        if how_created:
            item_dict["how_created"] = how_created
        items.append(item_dict)
    return refs, items, field_refs


def _decode_embedded_json(node: Any) -> Any:
    """Recursively decode JSON-encoded object/array strings inside legacy bookmark payloads."""
    if isinstance(node, str):
        s = node.strip()
        if s.startswith(("{", "[")):
            parsed = _loads(s)
            if isinstance(parsed, (dict, list)):
                return _decode_embedded_json(parsed)
        return node
    if isinstance(node, list):
        return [_decode_embedded_json(x) for x in node]
    if isinstance(node, dict):
        return {k: _decode_embedded_json(v) for k, v in node.items()}
    return node


def _extract_bookmark_filters(node: Any) -> tuple[list[str], list[str]]:
    """Recursively collect deduplicated `(filter_conditions, filter_values)` from bookmark explorationState."""
    conditions: list[str] = []
    seen_conds: set[str] = set()
    values: list[str] = []
    seen_vals: set[str] = set()

    def _visit(cur: Any) -> None:
        if isinstance(cur, list):
            for elem in cur:
                _visit(elem)
            return
        if not isinstance(cur, dict):
            return
        if "Where" in cur and isinstance(cur.get("Where"), list):
            cond, vals = _parse_filter_def(cur)
            if cond and cond not in seen_conds:
                seen_conds.add(cond)
                conditions.append(cond)
            for v in vals:
                if v and v not in seen_vals:
                    seen_vals.add(v)
                    values.append(v)
            return
        for sub in cur.values():
            if isinstance(sub, (dict, list)):
                _visit(sub)

    _visit(node)
    return conditions, values


def _parse_bookmark_entry(raw_bm: Any, fallback_name: str = "") -> list[dict[str, Any]]:
    """Normalize a single PBIR or PBIR-Legacy bookmark object (flattening bookmark groups if present)."""
    bm_obj = _loads(raw_bm, {})
    if not isinstance(bm_obj, dict):
        return []
    out: list[dict[str, Any]] = []
    children = bm_obj.get("children")
    if isinstance(children, list) and children:
        for ch in children:
            if isinstance(ch, dict):
                out.extend(_parse_bookmark_entry(ch))
        if "explorationState" not in bm_obj:
            return out

    decoded = _decode_embedded_json(bm_obj)
    if not isinstance(decoded, dict):
        return out
    name = str(decoded.get("name") or fallback_name or "").strip()
    display_name = mask_secrets(str(decoded.get("displayName") or name or "Bookmark").strip())
    options = decoded.get("options") if isinstance(decoded.get("options"), dict) else {}
    captures_data = not bool(options.get("suppressData"))
    exp_state = decoded.get("explorationState") if isinstance(decoded.get("explorationState"), dict) else {}
    active_section = str(exp_state.get("activeSection") or "").strip()
    filter_conditions, filter_values = _extract_bookmark_filters(exp_state)
    referenced_fields = _walk_ast_field_refs(decoded)
    has_hardcoded_filters = bool(captures_data and (bool(filter_conditions) or bool(filter_values)))

    out.append(
        {
            "name": name,
            "display_name": display_name,
            "captures_data": captures_data,
            "active_section": active_section,
            "filter_conditions": filter_conditions,
            "filter_values": filter_values,
            "referenced_fields": referenced_fields,
            "has_hardcoded_filters": has_hardcoded_filters,
        }
    )
    return out


def _parse_filters_rich(raw_filters: Any, level: str) -> tuple[list[str], list[dict[str, Any]]]:
    """Return `(ref_strings, rich_filter_items)`."""
    refs, items, _ = _parse_filters_full(raw_filters, level)
    return refs, items


def _extract_text_runs(objs: Any) -> str:
    if not isinstance(objs, dict):
        return ""
    out: list[str] = []
    for g in objs.get("general") or []:
        if not isinstance(g, dict):
            continue
        for para in ((g.get("properties") or {}).get("paragraphs") or []):
            if isinstance(para, dict):
                out.append("".join(str(r.get("value") or "") for r in (para.get("textRuns") or []) if isinstance(r, dict)))
    return mask_secrets("\n".join(x for x in out if x)[:1500])


def _extract_slicer_selection(objs: Any) -> dict[str, Any] | None:
    if not isinstance(objs, dict):
        return None
    for g in objs.get("general") or []:
        if isinstance(g, dict):
            flt = ((g.get("properties") or {}).get("filter") or {}).get("filter")
            if flt:
                cond, vals = _parse_filter_def(flt)
                if cond:
                    return {"condition": cond, "values": vals}
    return None


def _extract_model_extensions_measures(ext_list: Any) -> list[dict[str, Any]]:
    """Extract report-level DAX measures from `modelExtensions` or `reportExtensions.json` entities."""
    if not isinstance(ext_list, list):
        return []
    measures: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for ext in ext_list:
        if not isinstance(ext, dict):
            continue
        for ent in ext.get("entities") or []:
            if not isinstance(ent, dict):
                continue
            tname = str(ent.get("name") or ent.get("extends") or "Report Measures").strip()
            for m in ent.get("measures") or []:
                if not isinstance(m, dict):
                    continue
                mname = str(m.get("name") or "").strip()
                raw_expr = m.get("expression") or ""
                expr_txt = raw_expr if isinstance(raw_expr, str) else "\n".join(str(x) for x in raw_expr)
                expr = mask_secrets(expr_txt.strip())
                if not mname or (tname.lower(), mname.lower()) in seen:
                    continue
                seen.add((tname.lower(), mname.lower()))
                fmt = (
                    m.get("formatString")
                    or ((m.get("formatInformation") or {}).get("formatString") if isinstance(m.get("formatInformation"), dict) else "")
                    or ""
                )
                measures.append(
                    {
                        "table": tname,
                        "name": mname,
                        "expr": expr,
                        "format": str(fmt).strip(),
                        "folder": str(m.get("displayFolder") or "").strip(),
                        "description": str(m.get("description") or "").strip(),
                        "data_type": str(m.get("dataType") or ""),
                        "hidden": bool(m.get("hidden")),
                    }
                )
    return measures


def parse_legacy_report_json(
    data: dict[str, Any],
    fmt_label: str = "PBIR-Legacy",
    theme_files: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Parse classic `Report/Layout` or `report.json` payload (`theme_files`: theme JSON text by resource path)."""
    cfg_obj = _loads(data.get("config"), {}) or {}
    theme_ctx = resolve_theme_context(
        cfg_obj.get("themeCollection") if isinstance(cfg_obj, dict) else None,
        data.get("resourcePackages"),
        theme_files,
    )
    report_measures: list[dict[str, Any]] = []
    if isinstance(cfg_obj, dict) and "modelExtensions" in cfg_obj:
        report_measures.extend(_extract_model_extensions_measures(cfg_obj.get("modelExtensions")))

    report_filters, report_filter_items, report_filter_fields = _parse_filters_full(data.get("filters"), "report")
    bookmarks: list[dict[str, Any]] = []
    if isinstance(cfg_obj, dict) and cfg_obj.get("bookmarks"):
        raw_bms = _loads(cfg_obj.get("bookmarks"), [])
        if isinstance(raw_bms, list):
            for bm_item in raw_bms:
                if isinstance(bm_item, dict):
                    bookmarks.extend(_parse_bookmark_entry(bm_item))
        for bm in bookmarks:
            for b_ref in bm.get("referenced_fields") or []:
                if not any(
                    (x.get("kind", "").lower(), x.get("entity", "").lower(), x.get("property", "").lower())
                    == (b_ref.get("kind", "").lower(), b_ref.get("entity", "").lower(), b_ref.get("property", "").lower())
                    for x in report_filter_fields
                ):
                    report_filter_fields.append({**b_ref, "origin": "bookmark", "has_condition": False})
        for b_ref in _walk_ast_field_refs(cfg_obj.get("bookmarks")):
            if not any(
                (x.get("kind", "").lower(), x.get("entity", "").lower(), x.get("property", "").lower())
                == (b_ref.get("kind", "").lower(), b_ref.get("entity", "").lower(), b_ref.get("property", "").lower())
                for x in report_filter_fields
            ):
                report_filter_fields.append({**b_ref, "origin": "bookmark", "has_condition": False})
    pages: list[dict[str, Any]] = []

    sections = sorted(data.get("sections") or [], key=lambda s: s.get("ordinal", 0))
    for s_idx, sec in enumerate(sections, 1):
        if not isinstance(sec, dict):
            continue
        p_name = str(sec.get("displayName") or sec.get("name") or f"Page {s_idx}")
        pw = _fnum(sec.get("width"), 1280)
        ph = _fnum(sec.get("height"), 720)
        sec_cfg = _loads(sec.get("config"), {}) or {}
        p_hidden = int((sec_cfg if isinstance(sec_cfg, dict) else {}).get("visibility", 0) or 0) == 1
        p_filters, p_filter_items, p_filter_fields = _parse_filters_full(sec.get("filters"), "page")
        if isinstance(sec_cfg, dict):
            for pb_ref in _walk_ast_field_refs(sec_cfg):
                if not any(
                    (x.get("kind", "").lower(), x.get("entity", "").lower(), x.get("property", "").lower())
                    == (pb_ref.get("kind", "").lower(), pb_ref.get("entity", "").lower(), pb_ref.get("property", "").lower())
                    for x in p_filter_fields
                ):
                    p_filter_fields.append({**pb_ref, "origin": "drillthrough", "has_condition": False})

        visuals: list[dict[str, Any]] = []
        for v_idx, vc in enumerate(sec.get("visualContainers") or [], 1):
            if not isinstance(vc, dict):
                continue
            vc_cfg = _loads(vc.get("config"), {}) or {}
            if not isinstance(vc_cfg, dict):
                vc_cfg = {}
            vid = str(vc_cfg.get("name") or f"v{s_idx}_{v_idx}")
            vx = round(_fnum(vc.get("x"), 0), 1)
            vy = round(_fnum(vc.get("y"), 0), 1)
            vz = _fnum(vc.get("z"), 0)
            vw = round(_fnum(vc.get("width"), 160), 1)
            vh = round(_fnum(vc.get("height"), 100), 1)
            parent_grp = str(vc_cfg.get("parentGroupName") or "")

            if "singleVisualGroup" in vc_cfg and "singleVisual" not in vc_cfg:
                grp = vc_cfg.get("singleVisualGroup") or {}
                visuals.append(
                    {
                        "id": vid,
                        "type": "group",
                        "type_label": "Visual Group",
                        "decorative": True,
                        "is_custom_visual": False,
                        "implicit_measures_count": 0,
                        "title": mask_secrets(str(grp.get("displayName") or "")),
                        "x": vx,
                        "y": vy,
                        "z": vz,
                        "width": vw,
                        "height": vh,
                        "parent": parent_grp,
                        "hidden": bool(grp.get("isHidden")),
                        "fields": [],
                        "filters": [],
                        "filter_items": [],
                        "filter_fields": [],
                    }
                )
                continue

            sv = vc_cfg.get("singleVisual") or {}
            vtype = str(sv.get("visualType") or "visual")
            layouts_arr = vc_cfg.get("layouts") or []
            disp_mode = ((layouts_arr[0].get("display") or {}).get("mode") if layouts_arr and isinstance(layouts_arr[0], dict) else "")
            v_hidden = disp_mode == "hidden" or '"visibility":1' in json.dumps(vc_cfg).replace(" ", "")

            title = ""
            try:
                t_arr = (sv.get("vcObjects") or {}).get("title") or []
                if t_arr and isinstance(t_arr[0], dict):
                    val = (((t_arr[0].get("properties") or {}).get("text") or {}).get("expr") or {}).get("Literal", {}).get("Value", "")
                    title = _literal_val(val) if val else ""
            except Exception:
                title = ""

            alias_map: dict[str, str] = {}
            pq = sv.get("prototypeQuery") or {}
            for fr in pq.get("From") or []:
                if isinstance(fr, dict) and fr.get("Name") and fr.get("Entity"):
                    alias_map[str(fr["Name"])] = str(fr["Entity"])

            fields: list[dict[str, Any]] = []
            seen_refs: set[tuple[str, str]] = set()
            seen_field_sigs: set[tuple[str, str, str]] = set()
            dt = _loads(vc.get("dataTransforms"), {}) or {}
            objs = sv.get("objects") or {}
            vc_objs = sv.get("vcObjects") or {}
            order_by_refs = _walk_ast_field_refs([pq.get("OrderBy"), dt.get("orderBy") if isinstance(dt, dict) else None], alias_map)
            fx_refs = _walk_ast_field_refs([objs, vc_objs], alias_map)
            order_by_sigs = {
                (r.get("kind", "").lower(), r.get("entity", "").lower(), r.get("property", "").lower())
                for r in order_by_refs
            }
            fx_sigs = {
                (r.get("kind", "").lower(), r.get("entity", "").lower(), r.get("property", "").lower())
                for r in fx_refs
            }

            if isinstance(dt, dict):
                for sel in dt.get("selects") or []:
                    if not isinstance(sel, dict):
                        continue
                    f_info = _extract_field_ref(sel.get("expr"), alias_map)
                    if not f_info:
                        continue
                    roles = sel.get("roles") or {}
                    active_roles = [k for k, v in roles.items() if v] if isinstance(roles, dict) else []
                    sig = (f_info.get("kind", "").lower(), f_info.get("entity", "").lower(), f_info.get("property", "").lower())
                    if active_roles:
                        role = active_roles[0]
                        b_kind = "data"
                    elif sig in order_by_sigs:
                        role = "Sort By"
                        b_kind = "sort"
                    elif sig in fx_sigs:
                        role = "Conditional Formatting"
                        b_kind = "formatting"
                    else:
                        role = next(iter(roles.keys()), "Values") if isinstance(roles, dict) else "Values"
                        b_kind = "data"
                    disp = str(sel.get("displayName") or f_info["property"]).strip()
                    rk = (role, f_info["ref"])
                    if rk not in seen_refs:
                        seen_refs.add(rk)
                        seen_field_sigs.add(sig)
                        fields.append(_make_field_entry(f_info, role, disp, binding_kind=b_kind))

            proj_role: dict[str, str] = {}
            for r_name, r_items in (sv.get("projections") or {}).items():
                if isinstance(r_items, list):
                    for it in r_items:
                        if isinstance(it, dict) and it.get("queryRef"):
                            proj_role[str(it["queryRef"])] = str(r_name)
            for sel in pq.get("Select") or []:
                if not isinstance(sel, dict):
                    continue
                f_info = _extract_field_ref(sel, alias_map)
                if not f_info:
                    continue
                qname = str(sel.get("Name") or "")
                disp = str(sel.get("NativeReferenceName") or f_info["property"]).strip()
                sig = (f_info.get("kind", "").lower(), f_info.get("entity", "").lower(), f_info.get("property", "").lower())
                if qname in proj_role:
                    role = proj_role[qname]
                    b_kind = "data"
                elif proj_role and sig in order_by_sigs:
                    role = "Sort By"
                    b_kind = "sort"
                elif proj_role and sig in fx_sigs:
                    role = "Conditional Formatting"
                    b_kind = "formatting"
                else:
                    role = "Values"
                    b_kind = "data"
                rk = (role, f_info["ref"])
                if rk not in seen_refs and sig not in seen_field_sigs:
                    seen_refs.add(rk)
                    seen_field_sigs.add(sig)
                    fields.append(_make_field_entry(f_info, role, disp, binding_kind=b_kind))

            for s_ref in order_by_refs:
                sig = (s_ref.get("kind", "").lower(), s_ref.get("entity", "").lower(), s_ref.get("property", "").lower())
                if sig not in seen_field_sigs:
                    seen_field_sigs.add(sig)
                    fields.append(_make_field_entry(s_ref, "Sort By", s_ref["property"], binding_kind="sort"))
            for fx_ref in fx_refs:
                sig = (fx_ref.get("kind", "").lower(), fx_ref.get("entity", "").lower(), fx_ref.get("property", "").lower())
                if sig not in seen_field_sigs:
                    seen_field_sigs.add(sig)
                    fields.append(_make_field_entry(fx_ref, "Conditional Formatting", fx_ref["property"], binding_kind="formatting"))

            v_filters, v_filter_items, v_filter_fields = _parse_filters_full(vc.get("filters"), "visual")
            v_item: dict[str, Any] = {
                "id": vid,
                "type": vtype,
                "type_label": readable_visual_type(vtype),
                "decorative": vtype in DECORATIVE_VISUAL_TYPES and not fields,
                "is_custom_visual": is_custom_visual_type(vtype),
                "implicit_measures_count": sum(1 for fld in fields if fld.get("is_implicit_measure")),
                "title": title,
                "x": vx,
                "y": vy,
                "z": vz,
                "width": vw,
                "height": vh,
                "parent": parent_grp,
                "hidden": v_hidden,
                "fields": fields,
                "filters": v_filters,
                "filter_items": v_filter_items,
                "filter_fields": v_filter_fields,
            }
            v_style, shape_text = extract_visual_style(vtype, objs, vc_objs, theme_ctx)
            if v_style:
                v_item["style"] = v_style
            if shape_text:
                v_item["text"] = shape_text
            if vtype == "textbox":
                txt = _extract_text_runs(objs)
                if txt:
                    v_item["text"] = txt
            if "slicer" in vtype.lower():
                sel_info = _extract_slicer_selection(objs)
                if sel_info:
                    v_item["selection"] = sel_info
            visuals.append(v_item)

        sec_cfg = _loads(sec.get("config"), {})
        p_page_type = "Default"
        if isinstance(sec_cfg, dict):
            raw_pt = str(sec_cfg.get("type") or (sec_cfg.get("pageBinding") or {}).get("type") or "").strip().lower()
            if "tooltip" in raw_pt or sec_cfg.get("type") == 1:
                p_page_type = "Tooltip"
            elif "drillthrough" in raw_pt or sec_cfg.get("type") == 2:
                p_page_type = "Drillthrough"
        pages.append(
            {
                "id": str(sec.get("name") or f"page_{s_idx}"),
                "name": p_name,
                "hidden": p_hidden,
                "page_type": p_page_type,
                "width": pw,
                "height": ph,
                "filters": p_filters,
                "filter_items": p_filter_items,
                "filter_fields": p_filter_fields,
                "visuals": visuals,
            }
        )
        p_style = extract_page_style(sec_cfg.get("objects") if isinstance(sec_cfg, dict) else None, theme_ctx)
        if p_style:
            pages[-1]["style"] = p_style

    return {
        "version": LAYOUT_VERSION,
        "format": fmt_label,
        "dataset_ref": "",
        "theme": public_theme(theme_ctx),
        "report_filters": report_filters,
        "report_filter_items": report_filter_items,
        "report_filter_fields": report_filter_fields,
        "report_measures": report_measures,
        "bookmarks": bookmarks,
        "pages": pages,
    }


def parse_pbir_dataset_binding(pbir_text: str) -> dict[str, str]:
    """Parse `definition.pbir` datasetReference (supports byPath, byConnection Schema 1 `pbiModelDatabaseName`, and Schema 2 `semanticModelId`)."""
    out = {"by_path": "", "by_connection_id": "", "by_connection_name": "", "dataset_ref": ""}
    if not (pbir_text or "").strip():
        return out
    data = _loads(pbir_text, {})
    if isinstance(data, dict):
        ds_ref = data.get("datasetReference")
        if isinstance(ds_ref, dict):
            bp = ds_ref.get("byPath")
            if isinstance(bp, dict) and bp.get("path"):
                out["by_path"] = str(bp.get("path") or "").strip()
            bc = ds_ref.get("byConnection")
            if isinstance(bc, dict):
                conn_str = str(bc.get("connectionString") or "")
                db_name = str(bc.get("pbiModelDatabaseName") or "").strip()
                m_sm = re.search(r"semanticmodelid\s*=\s*([0-9a-fA-F-]{36})", conn_str, re.I)
                m_cat = re.search(r"initial\s+catalog\s*=\s*([^;\"']+)", conn_str, re.I)
                if m_sm:
                    out["by_connection_id"] = m_sm.group(1).strip()
                elif db_name and re.fullmatch(r"[0-9a-fA-F-]{36}", db_name):
                    out["by_connection_id"] = db_name
                if m_cat:
                    out["by_connection_name"] = m_cat.group(1).strip().strip('"').strip("'")
                elif db_name and not re.fullmatch(r"[0-9a-fA-F-]{36}", db_name):
                    out["by_connection_name"] = db_name
    # Regex fallback for malformed/partial JSON
    if not out["by_connection_id"]:
        m_ds = re.search(r"semanticModelId\s*=\s*([0-9a-fA-F-]{36})", pbir_text, re.I)
        if not m_ds:
            m_ds = re.search(r'"semanticModelId"\s*:\s*"([0-9a-fA-F-]{36})"', pbir_text, re.I)
        if m_ds:
            out["by_connection_id"] = m_ds.group(1)
    out["dataset_ref"] = out["by_connection_id"] or out["by_path"] or out["by_connection_name"]
    return out


def parse_pbir_files_map(files: dict[str, str]) -> dict[str, Any]:
    """Parse modern PBIR file map (`definition/pages/*/page.json`, `visuals/*/visual.json`, `reportExtensions.json`, `definition.pbir`)."""
    norm: dict[str, str] = {}
    lower_to_norm: dict[str, str] = {}
    for k, v in files.items():
        clean_k = k.replace("\\", "/").lstrip("/")
        if clean_k.startswith("Report/definition/"):
            clean_k = clean_k[len("Report/") :]
        norm[clean_k] = v
        lower_to_norm[clean_k.lower()] = clean_k
    theme_files = {k: v for k, v in norm.items() if is_theme_resource_path(k)}

    dataset_ref = ""
    dataset_binding = {"by_path": "", "by_connection_id": "", "by_connection_name": "", "dataset_ref": ""}
    pbir_key = lower_to_norm.get("definition.pbir") or lower_to_norm.get("report/definition.pbir")
    if pbir_key:
        dataset_binding = parse_pbir_dataset_binding(norm[pbir_key])
        dataset_ref = dataset_binding["by_connection_id"]

    if "report.json" in lower_to_norm and not any(p.startswith("definition/pages/") for p in lower_to_norm):
        raw_rep = _loads(norm[lower_to_norm["report.json"]], {})
        if isinstance(raw_rep, dict):
            out = parse_legacy_report_json(raw_rep, fmt_label="PBIR-Legacy", theme_files=theme_files)
            out["dataset_ref"] = dataset_ref
            out["dataset_binding"] = dataset_binding
            return out
        return {
            "version": LAYOUT_VERSION,
            "format": "PBIR-Legacy",
            "dataset_ref": dataset_ref,
            "dataset_binding": dataset_binding,
            "report_filters": [],
            "report_filter_items": [],
            "report_measures": [],
            "bookmarks": [],
            "pages": [],
        }

    report_measures: list[dict[str, Any]] = []
    ext_key = lower_to_norm.get("definition/reportextensions.json")
    if ext_key:
        ext_data = _loads(norm[ext_key], {})
        if isinstance(ext_data, dict):
            report_measures.extend(_extract_model_extensions_measures([ext_data]))

    report_filters: list[str] = []
    report_filter_items: list[dict[str, Any]] = []
    report_filter_fields: list[dict[str, str]] = []
    theme_collection: Any = None
    resource_packages: Any = None
    rep_key = lower_to_norm.get("definition/report.json")
    if rep_key:
        rep_root = _loads(norm[rep_key], {})
        if isinstance(rep_root, dict):
            theme_collection = rep_root.get("themeCollection")
            resource_packages = rep_root.get("resourcePackages")
            report_filters, report_filter_items, report_filter_fields = _parse_filters_full(
                (rep_root.get("filterConfig") or {}).get("filters") or rep_root.get("filters"),
                "report",
            )
    theme_ctx = resolve_theme_context(theme_collection, resource_packages, theme_files)
    bookmarks: list[dict[str, Any]] = []
    for b_path, b_txt in sorted(norm.items()):
        if re.match(r"(?i)^definition/bookmarks/.*\.json$", b_path):
            b_obj = _loads(b_txt, {})
            if not isinstance(b_obj, dict):
                continue
            b_fname = b_path.rsplit("/", 1)[-1].lower()
            if b_fname == "bookmarks.json" and "explorationState" not in b_obj:
                continue
            fallback_bm_name = b_path.rsplit("/", 1)[-1].split(".")[0]
            parsed_bms = _parse_bookmark_entry(b_obj, fallback_name=fallback_bm_name)
            bookmarks.extend(parsed_bms)
            for b_ref in _walk_ast_field_refs(b_obj):
                if not any(
                    (x.get("kind", "").lower(), x.get("entity", "").lower(), x.get("property", "").lower())
                    == (b_ref.get("kind", "").lower(), b_ref.get("entity", "").lower(), b_ref.get("property", "").lower())
                    for x in report_filter_fields
                ):
                    report_filter_fields.append({**b_ref, "origin": "bookmark", "has_condition": False})

    page_order: list[str] = []
    pages_meta_key = lower_to_norm.get("definition/pages/pages.json")
    if pages_meta_key:
        pmeta = _loads(norm[pages_meta_key], {})
        if isinstance(pmeta, dict):
            page_order = [str(x) for x in (pmeta.get("pageOrder") or [])]

    pages_by_id: dict[str, dict[str, Any]] = {}
    for path, txt in sorted(norm.items()):
        m = re.match(r"(?i)^definition/pages/([^/]+)/page\.json$", path)
        if not m:
            continue
        pid = m.group(1)
        pdata = _loads(txt, {})
        if not isinstance(pdata, dict):
            continue
        pw = _fnum(pdata.get("width") or (pdata.get("displayOption") or {}).get("width"), 1280)
        ph = _fnum(pdata.get("height") or (pdata.get("displayOption") or {}).get("height"), 720)
        vis_flag = pdata.get("visibility")
        p_hidden = vis_flag in (1, "HiddenInViewMode", True)
        pb_obj = pdata.get("pageBinding") if isinstance(pdata.get("pageBinding"), dict) else {}
        raw_pt = str(pdata.get("type") or pb_obj.get("type") or "").strip().lower()
        if "tooltip" in raw_pt:
            p_page_type = "Tooltip"
        elif "drillthrough" in raw_pt:
            p_page_type = "Drillthrough"
        else:
            p_page_type = "Default"
        p_filters, p_filter_items, p_filter_fields = _parse_filters_full(
            (pdata.get("filterConfig") or {}).get("filters") or pdata.get("filters"),
            "page",
        )
        if pdata.get("pageBinding"):
            for pb_ref in _walk_ast_field_refs(pdata.get("pageBinding")):
                if not any(
                    (x.get("kind", "").lower(), x.get("entity", "").lower(), x.get("property", "").lower())
                    == (pb_ref.get("kind", "").lower(), pb_ref.get("entity", "").lower(), pb_ref.get("property", "").lower())
                    for x in p_filter_fields
                ):
                    p_filter_fields.append({**pb_ref, "origin": "drillthrough", "has_condition": False})
        pages_by_id[pid] = {
            "id": pid,
            "name": str(pdata.get("displayName") or pid),
            "hidden": p_hidden,
            "page_type": p_page_type,
            "width": pw,
            "height": ph,
            "filters": p_filters,
            "filter_items": p_filter_items,
            "filter_fields": p_filter_fields,
            "visuals": [],
        }
        p_style = extract_page_style(pdata.get("objects"), theme_ctx)
        if p_style:
            pages_by_id[pid]["style"] = p_style

    for path, txt in sorted(norm.items()):
        m = re.match(r"(?i)^definition/pages/([^/]+)/visuals/([^/]+)/visual\.json$", path)
        if not m:
            continue
        pid, vid = m.group(1), m.group(2)
        if pid not in pages_by_id:
            continue
        vdata = _loads(txt, {})
        if not isinstance(vdata, dict):
            continue
        pos = vdata.get("position") or {}
        vx = round(_fnum(pos.get("x"), 0), 1)
        vy = round(_fnum(pos.get("y"), 0), 1)
        vz = _fnum(pos.get("z"), 0)
        vw = round(_fnum(pos.get("width"), 160), 1)
        vh = round(_fnum(pos.get("height"), 100), 1)
        parent_grp = str(vdata.get("parentGroupName") or "")
        v_hidden = bool(vdata.get("isHidden") or vdata.get("visibility") in (1, "HiddenInViewMode"))

        if "visualGroup" in vdata and "visual" not in vdata:
            grp = vdata.get("visualGroup") or {}
            pages_by_id[pid]["visuals"].append(
                {
                    "id": str(vdata.get("name") or vid),
                    "type": "group",
                    "type_label": "Visual Group",
                    "decorative": True,
                    "is_custom_visual": False,
                    "implicit_measures_count": 0,
                    "title": mask_secrets(str(grp.get("displayName") or "")),
                    "x": vx,
                    "y": vy,
                    "z": vz,
                    "width": vw,
                    "height": vh,
                    "parent": parent_grp,
                    "hidden": v_hidden,
                    "fields": [],
                    "filters": [],
                    "filter_items": [],
                    "filter_fields": [],
                }
            )
            continue

        vis = vdata.get("visual") or {}
        vtype = str(vis.get("visualType") or "visual")
        title = ""
        try:
            t_arr = (vis.get("visualContainerObjects") or vis.get("vcObjects") or {}).get("title") or []
            if t_arr and isinstance(t_arr[0], dict):
                val = (((t_arr[0].get("properties") or {}).get("text") or {}).get("expr") or {}).get("Literal", {}).get("Value", "")
                title = _literal_val(val) if val else ""
        except Exception:
            title = ""

        fields: list[dict[str, Any]] = []
        seen_refs: set[tuple[str, str]] = set()
        seen_field_sigs: set[tuple[str, str, str]] = set()
        qstate = (vis.get("query") or {}).get("queryState") or {}
        if isinstance(qstate, dict):
            for role, role_obj in qstate.items():
                projs = (
                    role_obj.get("projections")
                    if isinstance(role_obj, dict)
                    else (role_obj if isinstance(role_obj, list) else [])
                )
                if not isinstance(projs, list):
                    continue
                for prj in projs:
                    if not isinstance(prj, dict):
                        continue
                    f_info = _extract_field_ref(prj.get("field") or prj)
                    if not f_info:
                        continue
                    disp = str(prj.get("displayName") or prj.get("nativeQueryRef") or f_info["property"]).strip()
                    rk = (str(role), f_info["ref"])
                    if rk not in seen_refs:
                        seen_refs.add(rk)
                        seen_field_sigs.add((f_info.get("kind", "").lower(), f_info.get("entity", "").lower(), f_info.get("property", "").lower()))
                        fields.append(_make_field_entry(f_info, str(role), disp, binding_kind="data"))

        objs = vis.get("objects") or {}
        vc_objs = vis.get("visualContainerObjects") or vis.get("vcObjects") or {}
        sort_def = (vis.get("query") or {}).get("sortDefinition")
        for s_ref in _walk_ast_field_refs(sort_def):
            sig = (s_ref.get("kind", "").lower(), s_ref.get("entity", "").lower(), s_ref.get("property", "").lower())
            if sig not in seen_field_sigs:
                seen_field_sigs.add(sig)
                fields.append(_make_field_entry(s_ref, "Sort By", s_ref["property"], binding_kind="sort"))
        for fx_ref in _walk_ast_field_refs([objs, vc_objs]):
            sig = (fx_ref.get("kind", "").lower(), fx_ref.get("entity", "").lower(), fx_ref.get("property", "").lower())
            if sig not in seen_field_sigs:
                seen_field_sigs.add(sig)
                fields.append(_make_field_entry(fx_ref, "Conditional Formatting", fx_ref["property"], binding_kind="formatting"))

        v_filters, v_filter_items, v_filter_fields = _parse_filters_full(
            (vdata.get("filterConfig") or {}).get("filters") or vdata.get("filters"),
            "visual",
        )
        v_item: dict[str, Any] = {
            "id": str(vdata.get("name") or vid),
            "type": vtype,
            "type_label": readable_visual_type(vtype),
            "decorative": vtype in DECORATIVE_VISUAL_TYPES and not fields,
            "is_custom_visual": is_custom_visual_type(vtype),
            "implicit_measures_count": sum(1 for fld in fields if fld.get("is_implicit_measure")),
            "title": title,
            "x": vx,
            "y": vy,
            "z": vz,
            "width": vw,
            "height": vh,
            "parent": parent_grp,
            "hidden": v_hidden,
            "fields": fields,
            "filters": v_filters,
            "filter_items": v_filter_items,
            "filter_fields": v_filter_fields,
        }
        v_style, shape_text = extract_visual_style(vtype, objs, vc_objs, theme_ctx)
        if v_style:
            v_item["style"] = v_style
        if shape_text:
            v_item["text"] = shape_text
        if vtype == "textbox":
            txt = _extract_text_runs(objs)
            if txt:
                v_item["text"] = txt
        if "slicer" in vtype.lower():
            sel_info = _extract_slicer_selection(objs)
            if sel_info:
                v_item["selection"] = sel_info
        pages_by_id[pid]["visuals"].append(v_item)

    ordered_ids = [pid for pid in page_order if pid in pages_by_id] + [pid for pid in pages_by_id if pid not in page_order]
    return {
        "version": LAYOUT_VERSION,
        "format": "PBIR",
        "dataset_ref": dataset_ref,
        "theme": public_theme(theme_ctx),
        "report_filters": report_filters,
        "report_filter_items": report_filter_items,
        "report_filter_fields": report_filter_fields,
        "report_measures": report_measures,
        "bookmarks": bookmarks,
        "pages": [pages_by_id[pid] for pid in ordered_ids],
    }


def redact_report_layout_literals(layout: dict[str, Any] | None) -> dict[str, Any]:
    """Return a copy of `layout` with all business filter/slicer literal values, custom theme names, and authored visual text redacted."""
    if not isinstance(layout, dict):
        return {}
    out = copy.deepcopy(layout)

    def _scrub_str(s: str) -> str:
        # Preserve quoted table names before `[Column]`, scrub any other quoted or comparison RHS literals
        def _repl_quote(m: re.Match[str]) -> str:
            after = s[m.end() :]
            if after.lstrip().startswith("["):
                return m.group(0)
            return "'\0'"

        # Placeholders are held as one NUL mark until the end, so the "<" and ">" in "<redacted>" are never read as operators
        s = str(s or "").replace("<redacted>", "\0")
        cleaned = re.sub(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"", _repl_quote, s)
        # Values that start with an apostrophe ('s-Gravenhage) leave a tail behind the closing quote
        cleaned = re.sub(r"'\0'[^\s,)]+", "'\0'", cleaned)
        cleaned = re.sub(
            r"(\bin\s*\()([^)]+)(\))",
            lambda m: m.group(1)
            + ", ".join("table" if p.strip().lower() == "table" else "\0" for p in m.group(2).split(","))
            + m.group(3),
            cleaned,
            flags=re.I,
        )
        cleaned = re.sub(
            r"(\bbetween\s+)(?!'\0')[^\s,)]+(\s+and\s+)(?!'\0')[^\s,)]+",
            "\\1\0\\2\0",
            cleaned,
            flags=re.I,
        )
        cleaned = re.sub(
            r"((?:<>|!=|>=|<=|=|>(?!=)|<(?![>=])|\bin\b|\bcontains\b|\bstarts with\b|\bends with\b)\s*)(?!'\0'|\()[^\s,)]+",
            "\\1\0",
            cleaned,
            flags=re.I,
        )
        return cleaned.replace("\0", "<redacted>")

    def _scrub_cond(cond: str, vals: list[Any], refs: list[str]) -> str:
        """Replace every known literal, but never inside a field name (`Dim Level1[IsCredit]` with value 1)."""
        lits = [str(v) for v in vals or [] if v and v != "(blank)"]
        refs = [r for r in dict.fromkeys(refs) if r and "[" in r and r not in lits]
        if any(v not in cond for v in lits):
            # The text was changed after the values were read (older cached layouts): keep only the field
            return f"{refs[0] if refs else ''} <redacted>".strip()
        for text in sorted([*lits, *refs], key=len, reverse=True):
            cond = cond.replace(text, chr(0xE000 + refs.index(text)) if text in refs else "<redacted>")
        cond = _scrub_str(cond)
        for i, r in enumerate(refs):
            cond = cond.replace(chr(0xE000 + i), r)
        return cond

    def _scrub_items(items: list[dict[str, Any]]) -> None:
        for it in items or []:
            vals = it.get("values") or []
            cond = str(it.get("condition") or "")
            if cond and "values" not in it:
                # No list of literals to replace exactly, and free text can hold spaces: keep only the field
                ref = str(it.get("ref") or "").strip()
                it["condition"] = f"{ref} <redacted>".strip()
                continue
            refs = [str(it.get("ref") or "")] + [str(r.get("ref") or "") for r in it.get("field_refs") or [] if isinstance(r, dict)]
            it["condition"] = _scrub_cond(cond, vals, refs) if cond else ""
            if vals:
                it["values"] = ["<redacted>" for _ in vals]

    def _scrub_str_list(strs: list[Any]) -> list[str]:
        return [_scrub_str(str(x)) for x in (strs or [])]

    _scrub_items(out.get("report_filter_items") or [])
    _scrub_items(out.get("report_filter_fields") or [])
    _scrub_items(out.get("filter_items") or [])
    _scrub_items(out.get("hidden_hardcoded_filters") or [])
    _scrub_items(out.get("broken_active_filters") or [])
    if "report_filters" in out:
        out["report_filters"] = _scrub_str_list(out.get("report_filters") or [])

    for bm in out.get("bookmarks") or []:
        if not isinstance(bm, dict):
            continue
        b_vals = bm.get("filter_values") or []
        if "filter_conditions" in bm:
            scrubbed_conds: list[str] = []
            b_all = "\n".join(str(c or "") for c in bm.get("filter_conditions") or [])
            b_known = all(str(v) in b_all for v in b_vals if v and v != "(blank)")
            for cond in bm.get("filter_conditions") or []:
                c_str = str(cond or "")
                # `filter_values` holds the values of all conditions together
                own = [v for v in b_vals if str(v) in c_str] if b_known else b_vals
                scrubbed_conds.append(_scrub_cond(c_str, own, []) if c_str else "")
            bm["filter_conditions"] = scrubbed_conds
        if b_vals:
            bm["filter_values"] = ["<redacted>" for _ in b_vals]

    for pg in out.get("pages") or []:
        _scrub_items(pg.get("filter_items") or [])
        _scrub_items(pg.get("filter_fields") or [])
        _scrub_items(pg.get("hidden_hardcoded_filters") or [])
        if "filters" in pg:
            pg["filters"] = _scrub_str_list(pg.get("filters") or [])
        for vis in pg.get("visuals") or []:
            _scrub_items(vis.get("filter_items") or [])
            _scrub_items(vis.get("filter_fields") or [])
            _scrub_items(vis.get("hidden_hardcoded_filters") or [])
            _scrub_items(vis.get("broken_active_filters") or [])
            if "filters" in vis:
                vis["filters"] = _scrub_str_list(vis.get("filters") or [])
            if "selection" in vis:
                if isinstance(vis["selection"], dict):
                    s_vals = vis["selection"].get("values") or []
                    s_cond = str(vis["selection"].get("condition") or "")
                    s_refs = [str(f.get("ref") or "") for f in vis.get("fields") or [] if isinstance(f, dict)]
                    vis["selection"] = {"condition": _scrub_cond(s_cond, s_vals, s_refs), "values": ["<redacted>" for _ in s_vals]}
                elif isinstance(vis["selection"], list):
                    vis["selection"] = ["<redacted>" for _ in vis["selection"]]
                elif vis["selection"]:
                    vis["selection"] = "<redacted>"
            if vis.get("text"):
                vis["text"] = "<redacted in anonymous export>"
    redact_style_literals(out)
    return out


def _collect_pbix_theme_jsons(z: zipfile.ZipFile, names: set[str]) -> dict[str, str]:
    """Read the theme JSON files of a `.pbix`, skipping oversized entries before they are decompressed."""
    out: dict[str, str] = {}
    for name in sorted(names):
        if not is_theme_resource_path(name) or z.getinfo(name).file_size > MAX_THEME_JSON_BYTES:
            continue
        try:
            with z.open(name) as fh:  # bounded read: the declared size can be wrong
                raw = fh.read(MAX_THEME_JSON_BYTES + 1)
        except Exception:
            continue
        if len(raw) <= MAX_THEME_JSON_BYTES:
            out[name] = raw.decode("utf-8-sig", errors="ignore")
    return out


def _collect_dir_theme_jsons(report_dir: Path) -> dict[str, str]:
    """Read the theme JSON files of a `.Report` folder, skipping oversized files before they are read."""
    out: dict[str, str] = {}
    try:
        found = sorted((report_dir / "StaticResources").rglob("*.json"))
    except OSError:
        return out
    for jf in found:
        rel = jf.relative_to(report_dir).as_posix()
        try:
            if is_theme_resource_path(rel) and jf.stat().st_size <= MAX_THEME_JSON_BYTES:
                out[rel] = jf.read_text(encoding="utf-8-sig", errors="ignore")
        except OSError:
            continue
    return out


def parse_report_definition_files(files: dict[str, str]) -> dict[str, Any]:
    """Entry point for Fabric `getDefinition` report file payloads."""
    if not files:
        return {
            "version": LAYOUT_VERSION,
            "format": "Unknown",
            "dataset_ref": "",
            "report_filters": [],
            "report_filter_items": [],
            "report_measures": [],
            "bookmarks": [],
            "pages": [],
        }
    return parse_pbir_files_map(files)


def parse_pbix_report(pbix_path: str | Path) -> dict[str, Any]:
    """Extract report pages, visuals, filters, and report-level DAX measures from a `.pbix` file."""
    p = Path(pbix_path)
    if not p.is_file():
        return {"version": LAYOUT_VERSION, "format": "PBIX", "dataset_ref": "", "report_filters": [], "report_filter_items": [], "report_measures": [], "bookmarks": [], "pages": []}
    try:
        with zipfile.ZipFile(p, "r") as z:
            names = set(z.namelist())
            if "Report/Layout" in names:
                raw = z.read("Report/Layout")
                txt = raw.decode("utf-16-le", errors="ignore").lstrip("\ufeff")
                if not txt.startswith("{"):
                    txt = raw.decode("utf-8", errors="ignore").lstrip("\ufeff")
                data = json.loads(txt)
                return parse_legacy_report_json(data, fmt_label="PBIX", theme_files=_collect_pbix_theme_jsons(z, names))

            pbir_files: dict[str, str] = {}
            for name in names:
                if name.startswith("Report/") and name.lower().endswith((".json", ".pbir")) and "resources/" not in name.lower():
                    pbir_files[name] = z.read(name).decode("utf-8-sig", errors="ignore")
            if pbir_files:
                pbir_files.update(_collect_pbix_theme_jsons(z, names))
                return parse_pbir_files_map(pbir_files)
    except Exception:
        pass
    return {"version": LAYOUT_VERSION, "format": "PBIX", "dataset_ref": "", "report_filters": [], "report_filter_items": [], "report_measures": [], "bookmarks": [], "pages": []}


def parse_pbip_report_dir(report_dir: str | Path) -> dict[str, Any]:
    """Extract report pages, visuals, filters, and report-level DAX measures from a `.Report` folder."""
    rdir = Path(report_dir)
    if not rdir.is_dir():
        return {"version": LAYOUT_VERSION, "format": "PBIP", "dataset_ref": "", "report_filters": [], "report_filter_items": [], "report_measures": [], "bookmarks": [], "pages": []}
    files_map: dict[str, str] = {}
    pbir_ptr = rdir / "definition.pbir"
    if pbir_ptr.is_file():
        try:
            files_map["definition.pbir"] = pbir_ptr.read_text(encoding="utf-8-sig", errors="ignore")
        except Exception:
            pass
    def_dir = rdir / "definition"
    if def_dir.is_dir():
        for jf in def_dir.rglob("*.json"):
            rel = jf.relative_to(rdir).as_posix()
            if "resources/" in rel.lower():
                continue
            try:
                files_map[rel] = jf.read_text(encoding="utf-8-sig", errors="ignore")
            except Exception:
                pass
        if files_map:
            files_map.update(_collect_dir_theme_jsons(rdir))
            return parse_pbir_files_map(files_map)

    legacy_json = rdir / "report.json"
    if legacy_json.is_file():
        try:
            data = json.loads(legacy_json.read_text(encoding="utf-8-sig", errors="ignore"))
            out = parse_legacy_report_json(data, fmt_label="PBIR-Legacy", theme_files=_collect_dir_theme_jsons(rdir))
            if "definition.pbir" in files_map:
                m_ds = re.search(r"semanticModelId\s*=\s*([0-9a-fA-F-]{36})", files_map["definition.pbir"], re.I)
                if m_ds:
                    out["dataset_ref"] = m_ds.group(1)
            return out
        except Exception:
            pass
    return {"version": LAYOUT_VERSION, "format": "PBIP", "dataset_ref": "", "report_filters": [], "report_filter_items": [], "report_measures": [], "bookmarks": [], "pages": []}


def parse_dataflow_model_json(data: dict[str, Any]) -> dict[str, Any]:
    """Compatibility wrapper delegating Gen1/Gen2 dataflow parsing to `dataflows.parse_dataflow_definition`."""
    from .dataflows import parse_dataflow_definition

    parsed = parse_dataflow_definition({}, data if isinstance(data, dict) else {})
    return {
        "description": parsed.get("description", ""),
        "entities": parsed.get("entities", []),
        "queries": parsed.get("queries", []),
        "source_types": parsed.get("source_types", []),
    }
