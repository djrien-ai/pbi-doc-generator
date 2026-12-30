"""
Universal TMDL, Power Query (M), DAX Lineage, and Governance Health Analyzer.
100% Pure Python, vendor-neutral, and tested against complex real-world enterprise models.
"""

from __future__ import annotations

import collections
import datetime
import re
from pathlib import Path

from .report_parser import field_binding_kind, is_custom_visual_type
from .security import mask_secrets


def filter_field_has_condition(
    fcand: dict,
    filter_items: list[dict] | None = None,
    has_filter_items_key: bool = False,
    level: str = "",
) -> bool:
    """Central check whether a parsed report/page/visual filter field carries an active condition."""
    if not isinstance(fcand, dict):
        return False
    if str(fcand.get("origin") or "").strip().lower() in ("bookmark", "drillthrough"):
        return False
    if "has_condition" in fcand:
        return bool(fcand.get("has_condition"))
    if str(fcand.get("condition") or "").strip():
        return True
    ent_l = (fcand.get("entity") or "").strip().lower()
    prop_l = (fcand.get("property") or "").strip().lower()
    if filter_items:
        matched_any = False
        for fi in filter_items:
            if not isinstance(fi, dict):
                continue
            fi_has_cond = bool(fi.get("has_condition") or fi.get("condition") or fi.get("values"))
            cand_refs: list[dict] = []
            if isinstance(fi.get("field"), dict):
                cand_refs.append(fi["field"])
            for fr in fi.get("field_refs") or []:
                if isinstance(fr, dict):
                    cand_refs.append(fr)
            for cr in cand_refs:
                if (cr.get("entity") or "").strip().lower() == ent_l and (cr.get("property") or "").strip().lower() == prop_l:
                    matched_any = True
                    if fi_has_cond:
                        return True
        if matched_any:
            return False
    # Cached v3 visual layouts omitted empty visual filters from filter_items:
    if has_filter_items_key and level == "visual":
        return False
    # Synthetic minimal fixtures without filter_items or explicit has_condition default to active filter.
    return not has_filter_items_key


def summarize_report_broken_state(rep: dict) -> dict:
    """Single source of truth for report broken visuals, active broken filters, report DAX, and leftover refs.

    Shared by portal cards/tables/scope bar, Report X-Ray, CSV, MCP, diff/CI, and Studio.
    """
    broken_visuals = int(rep.get("broken_visuals_count") or 0)
    broken_active_filters = int(rep.get("broken_active_filters_count") or len(rep.get("broken_active_filters") or []))
    broken_report_dax = int(rep.get("broken_report_dax_count") or len(rep.get("broken_report_dax") or []))
    leftover_refs = int(rep.get("leftover_refs_count") or len(rep.get("leftover_refs") or []))
    broken_other = broken_active_filters + broken_report_dax
    return {
        "broken_visuals": broken_visuals,
        "broken_active_filters": broken_active_filters,
        "broken_report_dax": broken_report_dax,
        "broken_other": broken_other,
        "leftover_refs": leftover_refs,
        "is_broken_report": broken_visuals > 0,
        "has_broken_reference_warning": broken_other > 0,
        "action_label": (
            "Inspect broken visual"
            if broken_visuals > 0
            else ("Inspect broken reference" if broken_other > 0 else "")
        ),
    }

AUTO_DATE_RE = re.compile(r"^'?(LocalDateTable|DateTableTemplate)_[0-9a-fA-F-]{36}'?$")
NON_PROD_STRONG_RE = re.compile(r"(?i)(?:^|[-_./\s])(dev|tst|uat|qa|sandbox|staging)(?:$|[-_./\s0-9])")
NON_PROD_AMBIGUOUS_RE = re.compile(r"(?i)(?:^|[-_./\s])(acc|test)(?:$|[-_./\s0-9])")
NON_PROD_ENV_RE = re.compile(r"(?i)(?:^|[-_./\s])(dev|tst|test|uat|acc|qa|sandbox|staging)(?:$|[-_./\s0-9])")

SOURCE_PATTERNS: list[tuple[str, str]] = [
    (r"SapHana\.Database", "SAP HANA"),
    (r"SapBusinessWarehouse\.\w+", "SAP BW"),
    (r"Sql\.Databases?|AzureSql\.Database", "SQL Server / Azure SQL"),
    (r"Snowflake\.Databases", "Snowflake"),
    (r"Databricks\.(?:Catalogs|Contents)", "Databricks"),
    (r"GoogleBigQuery\.Database", "BigQuery"),
    (r"AmazonRedshift\.Database", "Amazon Redshift"),
    (r"Lakehouse\.Contents|Fabric\.Warehouse|Sql\.Endpoint", "Microsoft Fabric"),
    (r"PostgreSQL\.Database", "PostgreSQL"),
    (r"Oracle\.Database", "Oracle"),
    (r"MySQL\.Database", "MySQL"),
    (r"Teradata\.Database", "Teradata"),
    (r"AnalysisServices\.Databases?", "Analysis Services / Semantic Model"),
    (r"PowerPlatform\.Dataflows|PowerBI\.Dataflows", "Power BI Dataflow"),
    (r"CommonDataService\.Database|Dataverse\.Contents|Cds\.Entities", "Dataverse / Dynamics 365"),
    (r"SharePoint\.(?:Tables|Files|Contents)", "SharePoint"),
    (r"Excel\.Workbook", "Excel"),
    (r"Csv\.Document", "CSV"),
    (r"Json\.Document", "JSON"),
    (r"Xml\.(?:Tables|Document)", "XML"),
    (r"Parquet\.Document", "Parquet"),
    (r"Folder\.(?:Files|Contents)", "Folder"),
    (r"File\.Contents", "File"),
    (r"AzureStorage\.\w+|AzureDataExplorer\.Contents", "Azure Storage / ADX"),
    (r"OData\.Feed", "OData"),
    (r"Web\.(?:Contents|Page|BrowserContents)", "Web API"),
    (r"Odbc\.(?:DataSource|Query)", "ODBC"),
    (r"OleDb\.(?:DataSource|Query)", "OLE DB"),
    (r"Salesforce\.\w+", "Salesforce"),
    (r"ActiveDirectory\.Domains", "Active Directory"),
    (r"Exchange\.Contents", "Exchange"),
    (r"Table\.FromRows\(\s*Json\.Document\(\s*Binary\.Decompress", "Entered Data (Manual Table)"),
]

STEP_PATTERNS: list[tuple[str, str]] = [
    ("Merges", r"Table\.(?:NestedJoin|Join|FuzzyNestedJoin)\("),
    ("Appends", r"Table\.Combine\("),
    ("GroupBy", r"Table\.Group\("),
    ("PivotUnpivot", r"Table\.(?:Pivot|Unpivot|UnpivotOtherColumns)\("),
    ("CustomColumns", r"Table\.AddColumn\("),
    ("Filters", r"Table\.SelectRows\("),
    ("TypeChanges", r"Table\.TransformColumnTypes\("),
    ("Buffers", r"(?:Table|List|Binary)\.Buffer\("),
]


def _unquote(name: str) -> str:
    return (name or "").strip().strip("'").replace("''", "'")


_FILTER_COND_OP_RE = re.compile(
    r"(?:\s(?:in|not\s+in|between|contains|starts\s+with|ends\s+with|and|or)\s|(?:!=|<>|>=|<=|[=<>]|,))",
    re.I,
)
_FILTER_STR_RE = re.compile(
    r"('(?:[^']|'')+'|"
    r"(?:(?:\[[^\[\]]+\]|\([^()[\]=<>]+\))\s*)*[A-Za-z0-9_#%$][^\[\]=<>,'\"()]*?(?<!\s)|"
    r"(?:\[[^\[\]]+\]|\([^()[\]=<>]+\)))\[([^\]]+)\]"
)


def split_qualified_ref(ref: str) -> tuple[str, str]:
    """Split a qualified `Table[Field]` string on the last `[` so table names like `[D] Customer` stay intact."""
    s = (ref or "").strip()
    if not s or "[" not in s:
        return "", s
    if s.endswith("]"):
        tbl_part, prop_part = s[:-1].rsplit("[", 1)
        return _unquote(tbl_part), prop_part.strip()
    tbl_part, prop_part = s.rsplit("[", 1)
    return _unquote(tbl_part), prop_part.rstrip("]").strip()


def parse_filter_string_refs(
    raw_str: str,
    known_tables_low: dict[str, str] | set[str] | None = None,
) -> list[tuple[str, str]]:
    """Extract `(entity, property)` pairs from a legacy/plain-text filter string.

    Handles table names with bracketed or parenthesized prefixes (e.g. `[D] Customer`, `(F) Sales`),
    single-quoted table names, and compound filter condition strings.
    """
    s = str(raw_str or "").strip()
    if not s or "[" not in s or "]" not in s:
        return []

    known_set: set[str] = set()
    known_list: list[str] = []
    if isinstance(known_tables_low, dict):
        known_set = {k.lower() for k in known_tables_low}
        known_list = sorted(known_tables_low.values(), key=len, reverse=True)
    elif known_tables_low:
        known_set = {str(k).lower() for k in known_tables_low}
        known_list = sorted((str(k) for k in known_tables_low), key=len, reverse=True)

    # 1. Exact plain-ref fast path (`Entity[Property]` as emitted by report_parser)
    if s.endswith("]"):
        cand_ent, cand_prop = split_qualified_ref(s)
        if cand_ent and cand_prop:
            if cand_ent.lower() in known_set:
                return [(cand_ent, cand_prop)]
            if not _FILTER_COND_OP_RE.search(cand_ent):
                return [(cand_ent, cand_prop)]

    out: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    spans_to_blank: list[tuple[int, int]] = []

    def _record(ent_raw: str, prop_raw: str) -> None:
        ent_nm = _unquote(ent_raw)
        prop_nm = (prop_raw or "").strip()
        if not ent_nm or not prop_nm:
            return
        sig = (ent_nm.lower(), prop_nm.lower())
        if sig not in seen:
            seen.add(sig)
            out.append((ent_nm, prop_nm))

    # Mask standalone quoted string literals (not followed by `[`) in a single pass so quoted
    # table names like `'[D] Customer'[Col] = 'Acme'` are preserved intact while `'A[B]'` is ignored.
    cleaned = re.sub(
        r"'(?:[^']|'')+'(\s*\[)?",
        lambda m: m.group(0) if m.group(1) else " '' ",
        s,
    )

    # 2. Match known model table names (longest-first) inside compound filter conditions.
    if known_list:
        known_pat = re.compile(
            r"(?:'("
            + "|".join(re.escape(t.replace("'", "''")) for t in known_list)
            + r")'|(?<![\w\]'])("
            + "|".join(re.escape(t) for t in known_list)
            + r"))\[([^\]]+)\]",
            re.I,
        )
        for km in known_pat.finditer(cleaned):
            ent_hit = km.group(1) or km.group(2) or ""
            _record(ent_hit, km.group(3))
            spans_to_blank.append(km.span())

    if spans_to_blank:
        chars = list(cleaned)
        for s_i, e_i in spans_to_blank:
            for idx_c in range(s_i, e_i):
                chars[idx_c] = " "
        rem = "".join(chars)
    else:
        rem = cleaned

    # 3. General fallback regex for quoted or unknown/deleted table names
    for fm in _FILTER_STR_RE.finditer(rem):
        raw_ent = fm.group(1).strip()
        if not raw_ent.startswith("'"):
            raw_ent = re.sub(r"^(?:and|or|not)\s+", "", raw_ent, flags=re.I).strip()
        _record(raw_ent, fm.group(2))

    return out


def _dedent(lines: list[str]) -> str:
    items = list(lines)
    while items and not items[-1].strip():
        items.pop()
    while items and not items[0].strip():
        items.pop(0)
    tabs = min((len(line) - len(line.lstrip("\t")) for line in items if line.strip()), default=0)
    return "\n".join(line[tabs:].replace("\t", "    ") if line.strip() else "" for line in items)


def _objects(lines: list[str], level: int) -> list[list]:
    """Extract TMDL objects at a given tab-indentation level, preserving /// doc comments."""
    out: list[list] = []
    cur: list | None = None
    desc: list[str] = []
    prefix = "\t" * level
    for line in lines:
        if line.startswith(prefix) and not line.startswith(prefix + "\t") and line.strip():
            stripped = line.strip()
            if stripped.startswith("///"):
                desc.append(stripped[3:].strip())
                continue
            cur = [stripped, [], " ".join(d for d in desc if d)]
            desc = []
            out.append(cur)
        elif cur is not None:
            cur[1].append(line)
    return out


def _expression(rest: str, body: list[str], level: int) -> str:
    rest = rest.strip()
    if rest.startswith("```"):
        code = []
        for line in body:
            if line.strip().startswith("```"):
                break
            code.append(line)
        return _dedent(code)
    code = [rest] if rest else []
    for line in body:
        if line.strip() and (len(line) - len(line.lstrip("\t"))) <= level + 1:
            break
        code.append(line)
    return _dedent(code) if len(code) > 1 or not rest else rest


def _props(body: list[str], level: int) -> dict:
    props: dict = {}
    for line in body:
        if (len(line) - len(line.lstrip("\t"))) != level + 1 or not line.strip():
            continue
        m = re.match(r"^\s*(\w+)\s*:\s*(.*)$", line)
        if m:
            props[m.group(1)] = m.group(2).strip()
        elif re.match(r"^\s*\w+\s*$", line):
            props[line.strip()] = True
    return props


def bundle_from_local_tmdl_dir(folder: str | Path) -> tuple[str, str]:
    """Read a local `.pbip`, `.SemanticModel`, or project directory and pack its `.tmdl` files into a bundle string."""
    p = Path(folder).resolve()
    if p.is_file() and p.suffix.lower() == ".pbip":
        exact_sm = p.parent / f"{p.stem}.SemanticModel"
        if exact_sm.is_dir():
            p = exact_sm
        else:
            candidates = sorted(p.parent.glob("*.SemanticModel"))
            if not candidates:
                raise FileNotFoundError(f"No .SemanticModel folder found next to {p}")
            p = candidates[0]
    elif p.is_dir() and not (p / "definition").is_dir() and not p.name.endswith(".SemanticModel"):
        sm_dirs = sorted(p.glob("*.SemanticModel"))
        if sm_dirs:
            p = sm_dirs[0]

    def_dir = p / "definition" if (p / "definition").is_dir() else p
    tmdl_files = sorted(def_dir.rglob("*.tmdl"))
    if not tmdl_files:
        raise FileNotFoundError(f"No .tmdl files found inside {p}")

    model_name = p.name.replace(".SemanticModel", "")
    blocks = []
    for tf in tmdl_files:
        rel = tf.relative_to(def_dir.parent if def_dir.name == "definition" else def_dir).as_posix()
        if not rel.startswith("definition/"):
            rel = "definition/" + rel
        blocks.append(f"// ===== {rel}\n{tf.read_text(encoding='utf-8-sig', errors='replace')}")
    return model_name, "\n\n".join(blocks)


def parse_tmdl_bundle(tmdl: str | dict[str, str]) -> dict:
    """Losslessly parse a bundled TMDL definition into structured tables, expressions, relationships, and RLS roles."""
    tables: list[dict] = []
    expressions: list[dict] = []
    relationships: list[dict] = []
    roles: list[dict] = []
    functions: list[dict] = []

    if isinstance(tmdl, dict):
        tmdl_str = "\n".join(f"// ===== {k}\n{v}" for k, v in tmdl.items())
    else:
        tmdl_str = tmdl or ""

    for block in re.split(r"(?m)^// ===== ", tmdl_str):
        if not block.strip():
            continue
        path, _, text = block.partition("\n")
        path = path.strip()
        lines = text.splitlines()

        if path.startswith("definition/tables/"):
            head = _objects(lines, 0)
            if not head:
                continue
            tname = _unquote(re.sub(r"^table\s+", "", head[0][0]))
            t_props = _props(head[0][1], 0)
            tbl = {
                "name": tname,
                "description": head[0][2],
                "hidden": bool(t_props.get("isHidden")),
                "data_category": str(t_props.get("dataCategory") or ""),
                "auto_date": bool(AUTO_DATE_RE.fullmatch(tname)),
                "refresh_policy_code": "",
                "columns": [],
                "measures": [],
                "partitions": [],
                "hierarchies": [],
                "calculation_items": [],
            }
            for hdr, body, desc in _objects(head[0][1], 1):
                if hdr == "refreshPolicy" or hdr.startswith("refreshPolicy "):
                    tbl["refresh_policy_code"] = mask_secrets(_dedent(body))
                    continue
                if hdr == "calculationGroup":
                    for chdr, cbody, cdesc in _objects(body, 2):
                        cm = re.match(r"^calculationItem\s+('(?:[^']|'')+'|[^=]+?)\s*=\s*(.*)$", chdr)
                        if cm:
                            ci_fmt_expr = ""
                            for fhdr, fbody, _ in _objects(cbody, 3):
                                fm = re.match(r"^formatStringDefinition\s*=\s*(.*)$", fhdr)
                                if fm:
                                    ci_fmt_expr = mask_secrets(_expression(fm.group(1), fbody, 3))
                            tbl["calculation_items"].append(
                                {
                                    "name": _unquote(cm.group(1)),
                                    "expr": mask_secrets(_expression(cm.group(2), cbody, 2)),
                                    "format_expr": ci_fmt_expr,
                                    "description": cdesc,
                                }
                            )
                    continue
                kind, _, rest = hdr.partition(" ")
                hm = re.match(r"^('(?:[^']|'')+'|[^=]+?)\s*(?:(=)\s*(.*))?$", rest) if rest else None
                nm, eq, expr = hm.groups() if hm else (rest.partition("=")[0], "=" if "=" in rest else "", rest.partition("=")[2])
                eq, expr = eq or "", expr or ""
                pr = _props(body, 1)
                if kind == "column":
                    group_by_cols = [
                        _unquote(m_gb.group(1))
                        for ln in body
                        if (m_gb := re.match(r"^\s*groupByColumn\s*:\s*(.+)$", ln))
                    ]
                    mdx_val: bool | None = None
                    if "isAvailableInMdx" in pr:
                        mdx_val = str(pr["isAvailableInMdx"]).strip().lower() != "false"
                    tbl["columns"].append(
                        {
                            "name": _unquote(nm),
                            "type": pr.get("dataType", ""),
                            "data_type": pr.get("dataType", ""),
                            "source": _unquote(pr.get("sourceColumn", "")),
                            "format": pr.get("formatString", ""),
                            "folder": pr.get("displayFolder", ""),
                            "sort_by": _unquote(pr.get("sortByColumn", "")),
                            "summarize_by": str(pr.get("summarizeBy") or ""),
                            "is_available_in_mdx": mdx_val,
                            "is_key": bool(pr.get("isKey")),
                            "group_by_columns": group_by_cols,
                            "hidden": bool(pr.get("isHidden")),
                            "description": desc,
                            "expr": mask_secrets(_expression(expr, body, 1)) if eq else "",
                        }
                    )
                elif kind == "measure":
                    m_fmt_expr = ""
                    for fhdr, fbody, _ in _objects(body, 2):
                        fm = re.match(r"^formatStringDefinition\s*=\s*(.*)$", fhdr)
                        if fm:
                            m_fmt_expr = mask_secrets(_expression(fm.group(1), fbody, 2))
                    tbl["measures"].append(
                        {
                            "name": _unquote(nm),
                            "expr": mask_secrets(_expression(expr, body, 1)),
                            "format": pr.get("formatString", ""),
                            "format_expr": m_fmt_expr,
                            "folder": pr.get("displayFolder", ""),
                            "hidden": bool(pr.get("isHidden")),
                            "description": desc,
                        }
                    )
                elif kind == "partition":
                    src_idx = next((i for i, l in enumerate(body) if re.match(r"^\t\tsource\s*(=|$)", l)), None)
                    if src_idx is None:
                        code = ""
                    elif "=" in body[src_idx]:
                        code = _expression(body[src_idx].split("=", 1)[1], body[src_idx + 1 :], 1)
                    else:
                        blk = []
                        for l in body[src_idx + 1 :]:
                            if l.strip() and (len(l) - len(l.lstrip("\t"))) <= 2:
                                break
                            blk.append(l)
                        code = _dedent(blk)
                    code = "\n".join(l for l in code.splitlines() if l.strip() != "```")
                    p_kind = expr.strip()
                    ent_name = ""
                    ent_schema = ""
                    ent_source = ""
                    if p_kind == "entity":
                        m_en = re.search(r"(?m)^\s*entityName\s*:\s*(.+)$", code)
                        m_sc = re.search(r"(?m)^\s*schemaName\s*:\s*(.+)$", code)
                        m_es = re.search(r"(?m)^\s*expressionSource\s*:\s*(.+)$", code)
                        ent_name = _unquote(m_en.group(1)) if m_en else ""
                        ent_schema = _unquote(m_sc.group(1)) if m_sc else ""
                        ent_source = _unquote(m_es.group(1)) if m_es else ""
                    tbl["partitions"].append(
                        {
                            "name": _unquote(nm),
                            "kind": p_kind,
                            "mode": pr.get("mode", ""),
                            "code": mask_secrets(code),
                            "entity_name": ent_name,
                            "schema_name": ent_schema,
                            "expression_source": ent_source,
                        }
                    )
                elif kind == "hierarchy":
                    levels: list[str] = []
                    level_aliases: list[str] = []
                    for lh, lb, _ in _objects(body, 2):
                        if lh.startswith("level "):
                            lvl_nm = _unquote(lh.partition(" ")[2])
                            col_nm = _unquote(_props(lb, 2).get("column") or lvl_nm)
                            levels.append(col_nm)
                            if lvl_nm and lvl_nm.lower() != col_nm.lower():
                                level_aliases.append(lvl_nm)
                    tbl["hierarchies"].append({"name": _unquote(rest), "levels": levels, "level_aliases": level_aliases})
            tables.append(tbl)

        elif path.startswith("definition/expressions.tmdl"):
            for hdr, body, desc in _objects(lines, 0):
                m = re.match(r"^expression\s+('(?:[^']|'')+'|[^=]+?)\s*=\s*(.*)$", hdr)
                if not m:
                    continue
                raw_code = _expression(m.group(2), body, 0)
                pr = _props(body, 0)
                compact = raw_code.replace(" ", "")
                if "IsParameterQuery=true" in compact:
                    kind = "parameter"
                elif re.search(r"^\s*(let\s+)?\w+\s*=\s*\([^)]*\)\s*=>|^\s*\([^)]*\)\s*=>", raw_code, re.M):
                    kind = "function"
                else:
                    kind = "query"
                pm = re.search(r'=\s*"((?:[^"]|"")*)"\s+meta\s*\[[^\]]*IsParameterQuery\s*=\s*true', raw_code)
                param_val = pm.group(1).replace('""', '"') if pm else ""
                expressions.append(
                    {
                        "name": _unquote(m.group(1)),
                        "kind": kind,
                        "group": pr.get("queryGroup", ""),
                        "description": desc,
                        "default_value": mask_secrets(param_val),
                        "code": mask_secrets(raw_code),
                    }
                )

        elif path.startswith("definition/relationships.tmdl"):
            for hdr, body, _ in _objects(lines, 0):
                if not hdr.startswith("relationship "):
                    continue
                pr = _props(body, 0)
                fc = pr.get("fromColumn", "")
                tc = pr.get("toColumn", "")
                if not fc or not tc:
                    continue

                def _split_col(ref: str) -> tuple[str, str]:
                    mm = re.match(r"^('(?:[^']|'')+'|[^.]+)\.(.+)$", ref.strip())
                    return (_unquote(mm.group(1)), _unquote(mm.group(2))) if mm else (ref, "")

                ft, fcol = _split_col(fc)
                tt, tcol = _split_col(tc)
                if AUTO_DATE_RE.fullmatch(ft) or AUTO_DATE_RE.fullmatch(tt):
                    continue
                fcard = pr.get("fromCardinality", "many")
                tcard = pr.get("toCardinality", "one")
                card_map = {
                    ("many", "one"): "many-to-one",
                    ("one", "one"): "one-to-one",
                    ("many", "many"): "many-to-many",
                    ("one", "many"): "one-to-many",
                }
                relationships.append(
                    {
                        "name": _unquote(hdr.partition(" ")[2]),
                        "from_table": ft,
                        "from_column": fcol,
                        "to_table": tt,
                        "to_column": tcol,
                        "cardinality": card_map.get((fcard, tcard), f"{fcard}-to-{tcard}"),
                        "bidirectional": pr.get("crossFilteringBehavior", "").lower() == "bothdirections",
                        "security_filtering_behavior": str(pr.get("securityFilteringBehavior") or ""),
                        "active": pr.get("isActive", "true").lower() != "false",
                    }
                )

        elif path.startswith("definition/roles/"):
            head = _objects(lines, 0)
            if not head:
                continue
            pr = _props(head[0][1], 0)
            filters = []
            ols_columns = []
            for hdr, body, _ in _objects(head[0][1], 1):
                m = re.match(r"^tablePermission\s+('(?:[^']|'')+'|[^=]+?)(?:\s*=\s*(.*))?$", hdr)
                if m:
                    tp_tbl = _unquote(m.group(1))
                    if m.group(2) is not None:
                        filters.append({"table": tp_tbl, "filter_dax": mask_secrets(_expression(m.group(2), body, 1))})
                    for chdr, _, _ in _objects(body, 2):
                        cm = re.match(r"^columnPermission\s+('(?:[^']|'')+'|[^=]+?)\s*=\s*(.*)$", chdr)
                        if cm:
                            ols_columns.append({"table": tp_tbl, "column": _unquote(cm.group(1)), "permission": cm.group(2).strip()})
            roles.append(
                {
                    "name": _unquote(re.sub(r"^role\s+", "", head[0][0])),
                    "permission": pr.get("modelPermission", "read"),
                    "filters": filters,
                    "ols_columns": ols_columns,
                }
            )

        elif path.lower() == "definition/functions.tmdl" or path.lower().startswith("definition/functions/"):
            fn_entries: list[tuple[str, list[str], str, int]] = []
            for hdr, body, desc in _objects(lines, 0):
                if hdr.strip().lower() == "createorreplace":
                    for shdr, sbody, sdesc in _objects(body, 1):
                        fn_entries.append((shdr, sbody, sdesc, 1))
                else:
                    fn_entries.append((hdr, body, desc, 0))
            for hdr, body, desc, lvl in fn_entries:
                fm = re.match(r"^function\s+('(?:[^']|'')+'|[^=]+?)\s*=\s*(.*)$", hdr, re.I)
                if not fm:
                    continue
                pr = _props(body, lvl)
                functions.append(
                    {
                        "name": _unquote(fm.group(1)),
                        "expr": mask_secrets(_expression(fm.group(2), body, lvl)),
                        "description": desc,
                        "lineage_tag": str(pr.get("lineageTag") or ""),
                    }
                )

    tables.sort(key=lambda t: (t["auto_date"], t["name"].lower()))
    functions.sort(key=lambda f: f["name"].lower())
    return {
        "tables": tables,
        "expressions": expressions,
        "relationships": relationships,
        "roles": roles,
        "functions": functions,
    }


_SQL_ARGS_RE = re.compile(
    r"\b(Sql\.Databases?|AzureSql\.Database|PostgreSQL\.Database|MySQL\.Database|Oracle\.Database|Teradata\.Database|"
    r"Snowflake\.Databases|AmazonRedshift\.Database|Sql\.Endpoint|Fabric\.Warehouse|SapHana\.Database|"
    r"Databricks\.Catalogs|GoogleBigQuery\.Database|Odbc\.DataSource|Odbc\.Query|OleDb\.DataSource)\(\s*"
    r'(?:"((?:[^"]|"")*)"|([#\w".]+))\s*(?:,\s*(?:"((?:[^"]|"")*)"|([#\w".]+)))?',
)
DB_CONNECTOR_LABELS = {
    "Sql.Database": "SQL Server / Azure SQL",
    "Sql.Databases": "SQL Server / Azure SQL",
    "AzureSql.Database": "SQL Server / Azure SQL",
    "PostgreSQL.Database": "PostgreSQL",
    "MySQL.Database": "MySQL",
    "Oracle.Database": "Oracle",
    "Teradata.Database": "Teradata",
    "Snowflake.Databases": "Snowflake",
    "AmazonRedshift.Database": "Amazon Redshift",
    "Sql.Endpoint": "Microsoft Fabric",
    "Fabric.Warehouse": "Microsoft Fabric",
    "SapHana.Database": "SAP HANA",
    "Databricks.Catalogs": "Databricks",
    "GoogleBigQuery.Database": "BigQuery",
    "Odbc.DataSource": "ODBC",
    "Odbc.Query": "ODBC",
    "OleDb.DataSource": "OLE DB",
}
_FILE_URL_RE = re.compile(r'(?:File\.Contents|Web\.Contents|SharePoint\.(?:Files|Contents|Tables))\(\s*"((?:[^"]|"")*)"')


def _param_or_literal(lit: str | None, ident: str | None, params: dict[str, str]) -> str:
    if lit is not None:
        return lit.replace('""', '"')
    name = (ident or "").strip("#").strip('"')
    if not name:
        return ""
    return str(params.get(name, f"{{param:{name}}}"))


def analyze_m_partition(code: str, params: dict[str, str], shared_names: list[str]) -> dict:
    """Inspect a Power Query M script to detect connectors, endpoints, formatted native SQL, and step-by-step lineage."""
    from .mparse import extract_native_sql, find_dataflow_refs, parse_let_steps
    from .pq_steps import interpret_query
    from .sql_format import format_sql

    src = code or ""
    sources: list[dict] = []
    seen = set()

    for pattern, label in SOURCE_PATTERNS:
        for m in re.finditer(rf"({pattern})\(\s*(?:\"((?:[^\"]|\"\")*)\"|([#\w\"\.]+))?", src):
            arg = ""
            if m.group(2) is not None:
                arg = m.group(2).replace('""', '"')
            elif m.group(3):
                pname = m.group(3).strip("#").strip('"')
                if pname.lower() == "null":
                    arg = ""
                elif pname in params:
                    arg = f"{params[pname]} (param {pname})"
                else:
                    arg = pname
            arg = mask_secrets(arg)
            key = (label, arg)
            if key not in seen:
                seen.add(key)
                sources.append({"type": label, "detail": arg})

    endpoints: list[dict] = []
    for m in _SQL_ARGS_RE.finditer(src):
        server = mask_secrets(_param_or_literal(m.group(2), m.group(3), params))
        database = (
            mask_secrets(_param_or_literal(m.group(4), m.group(5), params))
            if (m.group(4) is not None or m.group(5))
            else ""
        )
        warehouse = ""
        if m.group(1) == "Snowflake.Databases":
            warehouse, database = database, ""
            nav = re.search(r'\{\[\s*Name\s*=\s*"((?:[^"]|"")*)"', src[m.end() : m.end() + 400])
            if nav:
                database = nav.group(1)
        endpoints.append(
            {
                "connector": m.group(1),
                "label": DB_CONNECTOR_LABELS.get(m.group(1), m.group(1)),
                "server": server,
                "database": database,
                "warehouse": warehouse,
                "pos": m.start(),
            }
        )

    files = list(dict.fromkeys(mask_secrets(m.group(1).replace('""', '"')) for m in _FILE_URL_RE.finditer(src)))

    # Extract navigated object/view/table names (Schema/Item records + HANA Package/View navigation)
    nav_objects: list[str] = []
    for rec in re.finditer(r'\{\[((?:[^\]"]|"(?:[^"]|"")*")*)\]\}', src):
        kv = {k.lower(): v.replace('""', '"') for k, v in re.findall(r'(\w+)\s*=\s*"((?:[^"]|"")*)"', rec.group(1))}
        if "schema" in kv and ("item" in kv or "name" in kv):
            nav_objects.append(f"{kv['schema']}/{kv.get('item') or kv.get('name')}")
    if not nav_objects:
        nav_names = [
            m.group(1).replace('""', '"')
            for m in re.finditer(r'\{\[\s*(?:Name|Item|Schema)\s*=\s*"((?:[^"]|"")*)"', src)
            if m.group(1) not in ("Contents",)
        ]
        if len(nav_names) >= 2:
            nav_objects.append("/".join(nav_names[-2:]))
        elif len(nav_names) == 1:
            nav_objects.append(nav_names[0])
    nav_objects = list(dict.fromkeys(nav_objects))

    sheets = list(
        dict.fromkeys(
            m.group(1).replace('""', '"')
            for m in re.finditer(
                r'\{\[\s*Item\s*=\s*"((?:[^"]|"")*)"\s*,\s*Kind\s*=\s*"(?:Sheet|Table|DefinedName)"', src
            )
        )
    )

    native_sql: list[dict] = []
    for q in extract_native_sql(src):
        raw = mask_secrets(q["sql"])
        ep = max(
            (e for e in endpoints if e["pos"] <= q["pos"]),
            key=lambda e: e["pos"],
            default=endpoints[0] if endpoints else None,
        )
        native_sql.append(
            {
                "sql": format_sql(raw),
                "raw": raw,
                "via": q["via"],
                "parameters": q["parameters"],
                "pos": q["pos"],
                "connector": (ep or {}).get("label", ""),
                "server": (ep or {}).get("server", ""),
                "database": (ep or {}).get("database", ""),
            }
        )
    native_queries = [n["sql"] for n in native_sql]

    deps = []
    for sname in shared_names:
        pat = r'(?<![\w."])(?:#"' + re.escape(sname) + r'"|' + re.escape(sname) + r')(?![\w"])'
        if re.search(pat, src):
            deps.append(sname)

    steps = {label: len(re.findall(pat, src)) for label, pat in STEP_PATTERNS}
    parsed_steps, _ = parse_let_steps(src)
    step_items = interpret_query(src, shared_names) if parsed_steps else []
    step_count = len(parsed_steps) if parsed_steps else len(re.findall(r'(?m)^\s*(?:#"(?:[^"]|"")+"|[A-Za-z_][\w.]*)\s*=(?!=)', src))

    src_types = sorted({s["type"] for s in sources})
    if "Entered Data (Manual Table)" in src_types and "JSON" in src_types:
        src_types.remove("JSON")

    df_refs = find_dataflow_refs(src, params)
    if not df_refs and ("Power BI Dataflow" in src_types or "Dataflows" in src):
        ent_m = re.search(r'(?i)(?:entity|Item)\s*=\s*"((?:[^"]|"")*)"', src)
        if ent_m or nav_objects:
            df_refs.append(
                {
                    "workspace_id": "",
                    "dataflow_id": "",
                    "entity": ent_m.group(1).replace('""', '"') if ent_m else nav_objects[-1],
                }
            )

    return {
        "source_types": src_types,
        "sources": sources,
        "endpoints": endpoints,
        "files": files,
        "sheets": sheets,
        "objects": nav_objects,
        "native_sql": native_sql,
        "native_queries": native_queries,
        "depends_on": deps,
        "step_count": step_count,
        "steps": steps,
        "step_items": step_items,
        "dataflow_refs": df_refs,
    }


def _strip_dax_comments_and_strings(expr: str) -> str:
    """Strip DAX string literals and single/multi-line comments so references inside them are ignored."""
    s = re.sub(r"//[^\n]*|--[^\n]*", " ", expr or "")
    s = re.sub(r"/\*.*?\*/", " ", s, flags=re.S)
    return re.sub(r'"(?:[^"]|"")*"', '""', s)


def build_dax_lineage(parsed_model: dict) -> dict[str, dict]:
    """Build upstream and downstream DAX measure & column dependency map (table-qualified aware)."""
    measure_by_bare: dict[str, str] = {}
    measure_by_qual: dict[tuple[str, str], str] = {}
    known_tables_low: dict[str, str] = {}
    items: dict[str, dict] = {}

    for tbl in parsed_model.get("tables", []):
        if tbl["auto_date"]:
            continue
        tname = tbl["name"]
        known_tables_low[tname.lower()] = tname
        for m in tbl["measures"]:
            key = f"{tname}[{m['name']}]"
            measure_by_bare[m["name"].lower()] = key
            measure_by_qual[(tname.lower(), m["name"].lower())] = key
            items[key] = {
                "key": key,
                "kind": "measure",
                "table": tname,
                "name": m["name"],
                "expr": m["expr"],
                "format_expr": m.get("format_expr", ""),
                "upstream_measures": [],
                "upstream_columns": [],
                "downstream_measures": [],
            }

    table_col_re = re.compile(r"('(?:[^']|'')+'|[^\W\d]\w*)\s*\[((?:[^\]]|\]\])+)\]")
    bare_ref_re = re.compile(r"(?<![\w'\]])\[((?:[^\]]|\]\])+)\]")

    for key, info in items.items():
        combined_expr = (info["expr"] or "") + ("\n" + info["format_expr"] if info.get("format_expr") else "")
        expr = _strip_dax_comments_and_strings(combined_expr)
        host_low = info["table"].lower()
        up_m = set()
        up_c = set()
        spans_to_blank: list[tuple[int, int]] = []

        for tm in table_col_re.finditer(expr):
            raw_t = tm.group(1)
            rt = _unquote(raw_t)
            rt_low = rt.lower()
            if not raw_t.startswith("'") and rt_low not in known_tables_low:
                continue
            spans_to_blank.append(tm.span())
            rc = tm.group(2).replace("]]", "]").strip()
            cand = measure_by_qual.get((rt_low, rc.lower()))
            if cand and cand != key:
                up_m.add(cand)
            else:
                canon_t = known_tables_low.get(rt_low, rt)
                up_c.add(f"{canon_t}[{rc}]")

        if spans_to_blank:
            chars = list(expr)
            for s_idx, e_idx in spans_to_blank:
                for i in range(s_idx, e_idx):
                    chars[i] = " "
            stripped_expr = "".join(chars)
        else:
            stripped_expr = expr

        for bm in bare_ref_re.finditer(stripped_expr):
            ref_name = bm.group(1).replace("]]", "]").strip()
            cand = measure_by_qual.get((host_low, ref_name.lower())) or measure_by_bare.get(ref_name.lower())
            if cand and cand != key:
                up_m.add(cand)

        info["upstream_measures"] = sorted(up_m)
        info["upstream_columns"] = sorted(up_c)

    for key, info in items.items():
        for up in info["upstream_measures"]:
            if up in items:
                items[up]["downstream_measures"].append(key)

    for info in items.values():
        info["downstream_measures"].sort()

    return items


def _parse_iso_date(val: str) -> datetime.datetime | None:
    if not val:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y %H:%M:%S"):
        try:
            return datetime.datetime.strptime(val, fmt)
        except ValueError:
            continue
    return None


def analyze_full_model(
    model_meta: dict,
    tmdl_bundle: str,
    reports: list[dict] | None = None,
    dataflows: dict[str, dict] | None = None,
    fabric_items: dict[str, dict] | None = None,
    dataset_dataflow_links: list[dict] | None = None,
    vpax_metrics: dict | None = None,
    workspace_reports: list[dict] | None = None,
) -> dict:
    """Combine live Power BI metadata + parsed TMDL into a complete governance & documentation profile."""
    parsed = parse_tmdl_bundle(tmdl_bundle)
    params = {x["name"]: x["default_value"] for x in parsed["expressions"] if x["kind"] == "parameter" and x.get("default_value")}
    shared_names = [x["name"] for x in parsed["expressions"] if x["kind"] != "parameter"]
    expr_by_name = {x["name"]: x["code"] for x in parsed["expressions"]}

    data_tables = [t for t in parsed["tables"] if not t["auto_date"]]
    auto_dates = [t for t in parsed["tables"] if t["auto_date"]]

    table_summaries = []
    all_source_types: set[str] = set()
    source_endpoints: list[dict] = []
    seen_endpoints = set()

    total_pq_steps = 0
    total_merges = 0
    total_appends = 0
    native_query_count = 0
    import_count = 0
    dq_count = 0
    local_drive_tables = []
    manual_tables = []
    non_prod_strong_targets: set[str] = set()
    non_prod_ambiguous_targets: set[str] = set()
    table_df_links: list[dict] = []

    code_by_table = {
        t["name"]: "\n".join(p["code"] for p in t["partitions"] if p["kind"] == "m")
        for t in data_tables
    }
    m_table_names = [t["name"] for t in data_tables if any(p["kind"] == "m" for p in t["partitions"])]

    for tbl in data_tables:
        t_types: list[str] = []
        t_details: list[str] = []
        t_objects: list[str] = []
        t_steps = 0
        t_merges = 0
        t_appends = 0
        t_native: list[str] = []
        t_native_sql: list[dict] = []
        t_step_items: list[dict] = []
        mode = ""

        for part in tbl["partitions"]:
            mode = mode or part.get("mode", "")
            if part["kind"] == "m":
                peer_queries = shared_names + [n for n in m_table_names if n != tbl["name"]]
                minfo = analyze_m_partition(part["code"], params, peer_queries)
                for st in minfo["source_types"]:
                    if st not in t_types:
                        t_types.append(st)
                    all_source_types.add(st)
                for df_ref in minfo.get("dataflow_refs", []):
                    table_df_links.append({"table": tbl["name"], **df_ref})
                for s in minfo["sources"]:
                    det = f"{s['type']}: {s['detail']}" if s["detail"] else s["type"]
                    if det not in t_details:
                        t_details.append(det)
                    if s["detail"]:
                        if NON_PROD_STRONG_RE.search(s["detail"]):
                            non_prod_strong_targets.add(s["detail"])
                        elif NON_PROD_AMBIGUOUS_RE.search(s["detail"]):
                            non_prod_ambiguous_targets.add(s["detail"])
                    if re.search(r"^[A-Za-z]:\\|^\\\\", s["detail"] or ""):
                        local_drive_tables.append(tbl["name"])
                    ep_key = (s["type"], s["detail"], ", ".join(minfo["objects"]))
                    if ep_key not in seen_endpoints:
                        seen_endpoints.add(ep_key)
                        source_endpoints.append(
                            {"type": s["type"], "endpoint": s["detail"], "object": ", ".join(minfo["objects"]), "table": tbl["name"]}
                        )
                for obj in minfo["objects"]:
                    if obj not in t_objects:
                        t_objects.append(obj)
                t_steps += minfo["step_count"]
                t_merges += minfo["steps"].get("Merges", 0)
                t_appends += minfo["steps"].get("Appends", 0)
                t_native.extend(minfo["native_queries"])
                t_native_sql.extend(minfo["native_sql"])
                if not t_step_items and minfo["step_items"]:
                    t_step_items = minfo["step_items"]
            elif part["kind"] == "calculated":
                if "DAX Calculated Table" not in t_types:
                    t_types.append("DAX Calculated Table")
            elif part["kind"] == "entity":
                if "Direct Lake" not in t_types:
                    t_types.append("Direct Lake")
                    all_source_types.add("Direct Lake")
                dl_obj = f"{part.get('schema_name')}.{part.get('entity_name')}" if part.get("schema_name") and part.get("entity_name") else (part.get("entity_name") or tbl["name"])
                if dl_obj and dl_obj not in t_objects:
                    t_objects.append(dl_obj)
                es_name = part.get("expression_source") or "OneLake / SQL Endpoint"
                es_code = expr_by_name.get(es_name, "")
                m_lh = re.search(r'(?:Sql\.Database|Lakehouse\.Contents|Fabric\.Warehouse)\(\s*"([^"]+)"(?:\s*,\s*"([^"]+)")?', es_code)
                dl_ep = (m_lh.group(2) or m_lh.group(1)) if m_lh else es_name
                det = f"Direct Lake: {dl_ep} ({dl_obj})"
                if det not in t_details:
                    t_details.append(det)
                ep_key = ("Direct Lake", dl_ep, dl_obj)
                if ep_key not in seen_endpoints:
                    seen_endpoints.add(ep_key)
                    source_endpoints.append({"type": "Direct Lake", "endpoint": dl_ep, "object": dl_obj, "table": tbl["name"]})

        if mode.lower() == "import":
            import_count += 1
        elif mode.lower() == "directquery":
            dq_count += 1

        if "Entered Data (Manual Table)" in t_types:
            manual_tables.append(tbl["name"])

        parent_ref = ""
        if not t_types and tbl["partitions"]:
            code = code_by_table.get(tbl["name"], "")
            refs = [
                other
                for other in code_by_table
                if other != tbl["name"]
                and re.search(r'(?<![\w."])(?:#"' + re.escape(other) + r'"|' + re.escape(other) + r')(?![\w"])', code)
            ]
            t_types = ["Derived Query"]
            if refs:
                parent_ref = refs[0] if len(refs) == 1 else ", ".join(refs)
                t_details = [f"Derived from {parent_ref}"]

        total_pq_steps += t_steps
        total_merges += t_merges
        total_appends += t_appends
        native_query_count += len(t_native)

        calc_cols = sum(1 for c in tbl["columns"] if c["expr"])
        table_summaries.append(
            {
                "name": tbl["name"],
                "description": tbl["description"],
                "hidden": tbl["hidden"],
                "mode": mode or "import",
                "source_types": t_types,
                "details": t_details,
                "objects": t_objects,
                "pq_steps": t_steps,
                "step_items": t_step_items,
                "m_code": code_by_table.get(tbl["name"], ""),
                "merges": t_merges,
                "native_queries": t_native,
                "native_sql": t_native_sql,
                "columns_count": len(tbl["columns"]),
                "calc_columns_count": calc_cols,
                "measures_count": len(tbl["measures"]),
                "parent": parent_ref,
            }
        )

    # Derived query fan-out check
    by_parent = collections.defaultdict(list)
    for ts in table_summaries:
        if ts["parent"] and "," not in ts["parent"]:
            by_parent[ts["parent"]].append(ts["name"])

    lineage = build_dax_lineage(parsed)

    # Governance & Architecture Health Checks
    findings: list[dict] = []
    refresh_info = model_meta.get("last_refresh") or {}
    ref_status = refresh_info.get("status") or ""
    ref_time = _parse_iso_date(refresh_info.get("end_time") or "")
    age_days = (datetime.datetime.now() - ref_time).days if ref_time else None

    if ref_status == "Failed":
        findings.append(
            {
                "severity": "bad",
                "category": "refresh",
                "title": "Last scheduled refresh failed",
                "detail": f"Last attempt ended {refresh_info.get('end_time', 'recently')}. Downstream reports may show stale figures.",
            }
        )
    if age_days is not None and age_days > 90:
        findings.append(
            {
                "severity": "bad",
                "category": "refresh",
                "title": f"Stale model (not refreshed for {age_days} days)",
                "detail": "Strong candidate for decommissioning or schedule review.",
            }
        )
    elif ref_status == "Disabled":
        findings.append(
            {
                "severity": "warn",
                "category": "refresh",
                "title": "Scheduled refresh is disabled",
                "detail": "Model is not refreshed automatically.",
            }
        )

    if non_prod_strong_targets:
        findings.append(
            {
                "severity": "bad",
                "category": "architecture",
                "title": "Connected to non-production source endpoint",
                "detail": f"Detected non-prod identifier in: {', '.join(sorted(non_prod_strong_targets))}.",
            }
        )
    if non_prod_ambiguous_targets:
        findings.append(
            {
                "severity": "warn",
                "category": "architecture",
                "title": "Possible non-production source endpoint (confirm)",
                "detail": (
                    f"Matched name token ('acc'/'test') in: {', '.join(sorted(non_prod_ambiguous_targets))}. "
                    "Verify whether this is a non-production environment or a legitimate production domain name (e.g. accounting, stress_test)."
                ),
            }
        )
    if local_drive_tables:
        findings.append(
            {
                "severity": "bad",
                "category": "architecture",
                "title": "Reads from local or mapped network drive",
                "detail": f"Tables ({', '.join(sorted(set(local_drive_tables)))}) reference a file path that breaks cloud refresh without a personal gateway.",
            }
        )
    for parent_q, children in by_parent.items():
        if len(children) >= 3:
            findings.append(
                {
                    "severity": "warn",
                    "category": "architecture",
                    "title": f"{len(children)} tables split off from query '{parent_q}'",
                    "detail": "Duplicating and filtering one base query into multiple Power BI tables reloads the source repeatedly.",
                }
            )
    if total_merges >= 10:
        findings.append(
            {
                "severity": "warn",
                "category": "architecture",
                "title": f"Heavy Power Query ETL ({total_merges} merges)",
                "detail": "Complex joins inside Power Query slow down refreshes and belong upstream in SQL / Warehouse / Lakehouse views.",
            }
        )
    if manual_tables:
        findings.append(
            {
                "severity": "warn",
                "category": "architecture",
                "title": f"{len(manual_tables)} manually entered static table(s)",
                "detail": f"Hardcoded data inside Power BI ({', '.join(manual_tables)}) bypasses source governance.",
            }
        )
    if native_query_count > 0:
        findings.append(
            {
                "severity": "warn",
                "category": "architecture",
                "title": f"{native_query_count} embedded native SQL quer{'ies' if native_query_count > 1 else 'y'}",
                "detail": "Embedded native SQL requires manual impact checks during database schema changes; confirm EnableFolding=true if downstream Power Query steps rely on query folding.",
            }
        )
    bi_rels = [r for r in parsed["relationships"] if r["bidirectional"]]
    high_risk_bi_rels: list[tuple[dict, list[str]]] = []
    benign_bi_rels: list[dict] = []
    if bi_rels:
        active_rels = [r for r in parsed["relationships"] if r.get("active", True)]
        # Build active undirected graph for cycle / multiple-active-path ambiguity detection
        pair_counts: dict[tuple[str, str], int] = collections.Counter()
        adj: dict[str, list[tuple[str, int]]] = collections.defaultdict(list)
        many_side_counts: dict[str, int] = collections.Counter()
        for idx_r, r in enumerate(active_rels):
            u = (r.get("from_table") or "").lower()
            v = (r.get("to_table") or "").lower()
            if u and v:
                pair_counts[(min(u, v), max(u, v))] += 1
                adj[u].append((v, idx_r))
                adj[v].append((u, idx_r))
                card = (r.get("cardinality") or "").lower()
                if card == "many-to-one":
                    many_side_counts[u] += 1
                elif card == "one-to-many":
                    many_side_counts[v] += 1
                elif card == "many-to-many":
                    many_side_counts[u] += 1
                    many_side_counts[v] += 1

        def _has_alt_active_path(start: str, target: str, skip_idx: int) -> bool:
            if not start or not target or start == target:
                return False
            visited = {start}
            q = collections.deque([start])
            while q:
                cur = q.popleft()
                for nxt, e_idx in adj.get(cur, ()):
                    if e_idx == skip_idx:
                        continue
                    if nxt == target:
                        return True
                    if nxt not in visited:
                        visited.add(nxt)
                        q.append(nxt)
            return False

        rel_idx_map = {id(r): idx_r for idx_r, r in enumerate(active_rels)}
        for r in bi_rels:
            reasons: list[str] = []
            u = (r.get("from_table") or "").lower()
            v = (r.get("to_table") or "").lower()
            card = (r.get("cardinality") or "").lower()
            if card == "many-to-many":
                reasons.append("many-to-many")
            if r.get("active", True) and u and v:
                e_idx = rel_idx_map.get(id(r), -1)
                if pair_counts[(min(u, v), max(u, v))] > 1 or (e_idx >= 0 and _has_alt_active_path(u, v, e_idx)):
                    reasons.append("ambiguous multi-path")
            # Fact-to-fact: both endpoints act as many-side tables in other active relationships
            u_other_many = many_side_counts[u] - (1 if card in {"many-to-one", "many-to-many"} else 0)
            v_other_many = many_side_counts[v] - (1 if card in {"one-to-many", "many-to-many"} else 0)
            if u_other_many > 0 and v_other_many > 0:
                reasons.append("fact-to-fact")

            if reasons:
                high_risk_bi_rels.append((r, reasons))
            else:
                benign_bi_rels.append(r)

        if high_risk_bi_rels:
            has_critical_trap = any(
                "many-to-many" in reasons or "ambiguous multi-path" in reasons
                for _, reasons in high_risk_bi_rels
            )
            sample_traps = ", ".join(
                f"{r['from_table']} <-> {r['to_table']} ({', '.join(reasons)})"
                for r, reasons in high_risk_bi_rels[:4]
            )
            extra_traps = f" and {len(high_risk_bi_rels) - 4} more" if len(high_risk_bi_rels) > 4 else ""
            benign_note = (
                f" ({len(benign_bi_rels)} additional single-path bridge bidirectional relationship(s) appear lower risk.)"
                if benign_bi_rels
                else ""
            )
            findings.append(
                {
                    "severity": "bad" if has_critical_trap else "warn",
                    "category": "architecture",
                    "title": f"{len(high_risk_bi_rels)} high-risk bidirectional relationship(s)",
                    "detail": (
                        f"High-signal bidirectional graph trap(s) detected: {sample_traps}{extra_traps}. "
                        f"Ambiguous filter paths, many-to-many cross-filters, and direct fact-to-fact joins can cause unpredictable DAX results and slow queries.{benign_note}"
                    ),
                }
            )
        else:
            findings.append(
                {
                    "severity": "warn",
                    "category": "architecture",
                    "title": f"{len(benign_bi_rels)} single-path bidirectional relationship(s) (verify bridge pattern)",
                    "detail": (
                        "No ambiguous multi-path, many-to-many, or direct fact-to-fact bidirectional traps were detected. "
                        "Single-path bridge patterns are often benign, but confirm CROSSFILTER() in DAX cannot replace static bidirectional filtering."
                    ),
                }
            )
    if len(auto_dates) >= 1:
        findings.append(
            {
                "severity": "warn",
                "category": "architecture",
                "title": f"{len(auto_dates)} hidden Auto Date/Time table{'s' if len(auto_dates) != 1 else ''}",
                "detail": "Switching off 'Auto date/time' and using one shared Calendar dimension reduces memory footprint.",
            }
        )
    perms = model_meta.get("permissions") or []
    if not parsed["roles"] and len(perms) > 10:
        findings.append(
            {
                "severity": "warn",
                "category": "architecture",
                "title": "Broad model access without Row-Level Security (RLS)",
                "detail": f"{len(perms)} principals hold direct permissions while 0 RLS roles are defined.",
            }
        )

    workspace_users = model_meta.get("workspace_users") or []
    rls_bypass_principals: list[dict] = []
    rls_bypass_breakdown = {"users": 0, "groups": 0, "service_principals": 0, "other": 0}
    if parsed["roles"] and workspace_users:
        for wu in workspace_users:
            if not isinstance(wu, dict):
                continue
            raw_role = str(wu.get("groupUserAccessRight") or wu.get("role") or "").strip()
            if raw_role.lower() in {"admin", "member", "contributor"}:
                disp_nm = str(wu.get("displayName") or wu.get("display_name") or wu.get("name") or "").strip()
                email_addr = str(wu.get("emailAddress") or wu.get("email") or "").strip()
                ident = str(wu.get("identifier") or wu.get("graphId") or "").strip()
                ptype = str(wu.get("principalType") or wu.get("principal_type") or "").strip()
                label = disp_nm or email_addr or ident or "Principal"
                ptype_low = ptype.lower()
                if ptype_low == "user":
                    rls_bypass_breakdown["users"] += 1
                elif ptype_low in {"group", "securitygroup"}:
                    rls_bypass_breakdown["groups"] += 1
                elif ptype_low in {"app", "serviceprincipal", "service_principal", "spn"}:
                    rls_bypass_breakdown["service_principals"] += 1
                else:
                    rls_bypass_breakdown["other"] += 1
                rls_bypass_principals.append(
                    {
                        "displayName": label,
                        "emailAddress": email_addr,
                        "identifier": ident,
                        "principalType": ptype,
                        "role": raw_role,
                    }
                )
        if rls_bypass_principals:
            bd_parts: list[str] = []
            if rls_bypass_breakdown["users"]:
                bd_parts.append(f"{rls_bypass_breakdown['users']} User(s)")
            if rls_bypass_breakdown["groups"]:
                bd_parts.append(f"{rls_bypass_breakdown['groups']} Group(s)")
            if rls_bypass_breakdown["service_principals"]:
                bd_parts.append(f"{rls_bypass_breakdown['service_principals']} Service Principal/App(s)")
            if rls_bypass_breakdown["other"]:
                bd_parts.append(f"{rls_bypass_breakdown['other']} Principal(s)")
            bd_summary = ", ".join(bd_parts)

            has_human_or_group = (
                rls_bypass_breakdown["users"]
                + rls_bypass_breakdown["groups"]
                + rls_bypass_breakdown["other"]
            ) > 0
            rls_sev = "bad" if has_human_or_group else "warn"

            app_reports = [
                r for r in (reports or [])
                if isinstance(r, dict) and (r.get("app_id") or r.get("appId") or r.get("is_from_app") or r.get("isFromApp"))
            ]
            has_app_dist = bool(model_meta.get("has_app") or model_meta.get("app_id") or app_reports)
            app_note = (
                f" App distribution detected ({len(app_reports) or 'workspace'} App report(s)): confirm business consumers access exclusively via the Power BI App rather than direct workspace roles."
                if has_app_dist
                else " Move report consumers to the Viewer role or distribute via a Power BI App."
            )

            sample_txt = ", ".join(
                f"{p['displayName']} ({p['role']}{', ' + p['principalType'] if p['principalType'] else ''})"
                for p in rls_bypass_principals[:5]
            )
            extra_txt = f" and {len(rls_bypass_principals) - 5} more" if len(rls_bypass_principals) > 5 else ""
            if has_human_or_group:
                rls_title = (
                    f"RLS bypass risk: {bd_summary} in Admin/Member/Contributor "
                    f"bypass {len(parsed['roles'])} RLS role(s)"
                )
            else:
                rls_title = (
                    f"RLS bypass (Service Principals only): {bd_summary} in Admin/Member/Contributor "
                    f"bypass {len(parsed['roles'])} RLS role(s)"
                )
            findings.append(
                {
                    "severity": rls_sev,
                    "category": "rls_bypass",
                    "title": rls_title,
                    "detail": (
                        f"Workspace roles Admin, Member, and Contributor silently bypass Power BI Row-Level Security "
                        f"[{bd_summary}]: {sample_txt}{extra_txt}.{app_note}"
                    ),
                    "detail_anonymous": (
                        f"Workspace roles Admin, Member, and Contributor silently bypass Power BI Row-Level Security "
                        f"[{bd_summary}] (<redacted in anonymous export>).{app_note}"
                    ),
                }
            )

    measures_total = sum(len(t["measures"]) for t in data_tables)
    calc_cols_total = sum(sum(1 for c in t["columns"] if c["expr"]) for t in data_tables)
    columns_total = sum(len(t["columns"]) for t in data_tables)

    # Build lookup sets for Column Usage Tracking, Report Visual Binding & Broken Reference Audit
    valid_cols: set[tuple[str, str]] = set()
    valid_col_names: set[str] = set()
    table_name_by_low: dict[str, str] = {}
    col_canon_by_low: dict[tuple[str, str], tuple[str, str]] = {}
    measure_key_by_low: dict[str, str] = {}
    measure_by_qual_low: dict[tuple[str, str], str] = {}
    hierarchy_levels_by_low: dict[tuple[str, str], list[str]] = {}
    level_alias_to_col_low: dict[tuple[str, str], str] = {}

    for tbl in parsed["tables"]:
        tl = tbl["name"].lower()
        if not tbl["auto_date"]:
            table_name_by_low[tl] = tbl["name"]
        for c in tbl["columns"]:
            cl = c["name"].lower()
            valid_cols.add((tl, cl))
            valid_col_names.add(cl)
            if not tbl["auto_date"]:
                col_canon_by_low[(tl, cl)] = (tbl["name"], c["name"])
        for h in tbl["hierarchies"]:
            hl = h["name"].lower()
            valid_cols.add((tl, hl))
            lvl_cols_low: list[str] = []
            for lv in h["levels"]:
                lvl_l = lv.lower()
                valid_cols.add((tl, lvl_l))
                lvl_cols_low.append(lvl_l)
            for al in h.get("level_aliases", []):
                al_l = al.lower()
                valid_cols.add((tl, al_l))
                if lvl_cols_low:
                    level_alias_to_col_low[(tl, al_l)] = lvl_cols_low[0]
            if not tbl["auto_date"]:
                hierarchy_levels_by_low[(tl, hl)] = lvl_cols_low
        for m in tbl["measures"]:
            ml = m["name"].lower()
            m_key = f"{tbl['name']}[{m['name']}]"
            measure_key_by_low[ml] = m_key
            measure_by_qual_low[(tl, ml)] = m_key
            valid_cols.add((tl, ml))

    dax_tbl_col_re = re.compile(r"('(?:[^']|'')+'|[^\W\d]\w*)\s*\[((?:[^\]]|\]\])+)\]")
    dax_bare_re = re.compile(r"(?<![\w'\]])\[((?:[^\]]|\]\])+)\]")
    dax_set_fn_re = re.compile(
        r"\b(?:UNION|EXCEPT|INTERSECT|NATURALINNERJOIN|NATURALLEFTOUTERJOIN)\s*\(([^()]*)\)",
        re.I,
    )

    def _scan_dax_usage(
        dax_code: str,
        row_context_table_low: str = "",
        local_measure_names: set[str] | None = None,
        collect_broken: bool = False,
    ) -> tuple[set[tuple[str, str]], set[str], set[str], list[str]]:
        """Extract `(col_pairs_low, measure_keys, set_locked_tables_low, broken_refs)` from a DAX expression."""
        cleaned = _strip_dax_comments_and_strings(dax_code or "")
        cols_found: set[tuple[str, str]] = set()
        meas_found: set[str] = set()
        set_tbls: set[str] = set()
        broken_found: list[str] = []
        seen_broken: set[str] = set()
        spans_blank: list[tuple[int, int]] = []
        local_m = local_measure_names or set()

        for sm in dax_set_fn_re.finditer(cleaned):
            args_txt = sm.group(1)
            for qm in re.finditer(r"'((?:[^']|'')+)'", args_txt):
                cand_tl = qm.group(1).replace("''", "'").lower()
                if cand_tl in table_name_by_low:
                    set_tbls.add(cand_tl)
            for um in re.finditer(r"\b([^\W\d]\w*)\b", args_txt):
                cand_tl = um.group(1).lower()
                if cand_tl in table_name_by_low:
                    set_tbls.add(cand_tl)

        for tm in dax_tbl_col_re.finditer(cleaned):
            raw_t = tm.group(1)
            rt = _unquote(raw_t)
            rt_low = rt.lower()
            is_quoted = raw_t.startswith("'")
            if not is_quoted and rt_low not in table_name_by_low:
                continue
            spans_blank.append(tm.span())
            rc = tm.group(2).replace("]]", "]").strip()
            rc_low = rc.lower()
            m_cand = measure_by_qual_low.get((rt_low, rc_low))
            if m_cand:
                meas_found.add(m_cand)
            elif (rt_low, rc_low) in col_canon_by_low:
                cols_found.add((rt_low, rc_low))
            elif rc_low in local_m:
                continue
            elif collect_broken and not rt_low.startswith(("localdatetable_", "datetabletemplate_")):
                b_str = f"{table_name_by_low.get(rt_low, rt)}[{rc}]"
                if b_str not in seen_broken:
                    seen_broken.add(b_str)
                    broken_found.append(b_str)

        if spans_blank:
            ch_arr = list(cleaned)
            for s_i, e_i in spans_blank:
                for idx_c in range(s_i, e_i):
                    ch_arr[idx_c] = " "
            rem = "".join(ch_arr)
        else:
            rem = cleaned

        for bm in dax_bare_re.finditer(rem):
            r_nm = bm.group(1).replace("]]", "]").strip()
            r_low = r_nm.lower()
            if row_context_table_low and (row_context_table_low, r_low) in col_canon_by_low:
                cols_found.add((row_context_table_low, r_low))
                continue
            m_cand = (
                (measure_by_qual_low.get((row_context_table_low, r_low)) if row_context_table_low else None)
                or measure_key_by_low.get(r_low)
            )
            if m_cand:
                meas_found.add(m_cand)
            elif r_low in local_m:
                continue
            elif collect_broken and not row_context_table_low:
                b_str = f"[{r_nm}]"
                if b_str not in seen_broken:
                    seen_broken.add(b_str)
                    broken_found.append(b_str)

        return cols_found, meas_found, set_tbls, broken_found

    # Intra-model column usage sets (case-insensitive `(table_low, col_low)`)
    key_cols_low: set[tuple[str, str]] = set()
    sort_by_cols_low: set[tuple[str, str]] = set()
    field_param_cols_low: set[tuple[str, str]] = set()
    hierarchy_cols_low: set[tuple[str, str]] = set()
    rls_cols_low: set[tuple[str, str]] = set()
    refresh_cols_low: set[tuple[str, str]] = set()
    dax_ref_counts: dict[tuple[str, str], int] = collections.Counter()

    for rel in parsed["relationships"]:
        ftl, fcl = rel["from_table"].lower(), rel["from_column"].lower()
        ttl, tcl = rel["to_table"].lower(), rel["to_column"].lower()
        if (ftl, fcl) in col_canon_by_low:
            key_cols_low.add((ftl, fcl))
        if (ttl, tcl) in col_canon_by_low:
            key_cols_low.add((ttl, tcl))

    intra_model_used_measures: set[str] = set()
    for tbl in data_tables:
        tl = tbl["name"].lower()
        is_calc_grp = bool(tbl.get("calculation_items"))
        rp_code = tbl.get("refresh_policy_code") or ""
        downstream_m_codes = [code_by_table.get(ch_name, "") for ch_name in by_parent.get(tbl["name"], [])]

        for h in tbl["hierarchies"]:
            for lv in h["levels"]:
                if (tl, lv.lower()) in col_canon_by_low:
                    hierarchy_cols_low.add((tl, lv.lower()))

        for c in tbl["columns"]:
            cl = c["name"].lower()
            if c.get("is_key") or is_calc_grp:
                key_cols_low.add((tl, cl))
            sb = (c.get("sort_by") or "").strip()
            if sb:
                if "." in sb:
                    sb_t, _, sb_c = sb.partition(".")
                    sb_pair = (_unquote(sb_t).lower(), _unquote(sb_c).lower())
                else:
                    sb_pair = (tl, _unquote(sb).lower())
                if sb_pair in col_canon_by_low:
                    sort_by_cols_low.add(sb_pair)
            for gb in c.get("group_by_columns") or []:
                if "." in gb:
                    gb_t, _, gb_c = gb.partition(".")
                    gb_pair = (_unquote(gb_t).lower(), _unquote(gb_c).lower())
                else:
                    gb_pair = (tl, _unquote(gb).lower())
                if gb_pair in col_canon_by_low:
                    field_param_cols_low.add(gb_pair)
            if rp_code and re.search(r'(?:\[\s*' + re.escape(c["name"]) + r'\s*\]|"' + re.escape(c["name"]) + r'")', rp_code, re.I):
                refresh_cols_low.add((tl, cl))
            for dm_code in downstream_m_codes:
                if dm_code and re.search(r'(?:\[\s*' + re.escape(c["name"]) + r'\s*\]|"' + re.escape(c["name"]) + r'")', dm_code, re.I):
                    refresh_cols_low.add((tl, cl))
            if c.get("expr"):
                c_cols, c_meas, c_sets, _ = _scan_dax_usage(c["expr"], row_context_table_low=tl)
                intra_model_used_measures.update(c_meas)
                for cp in c_cols:
                    if cp != (tl, cl):
                        dax_ref_counts[cp] += 1
                for st_l in c_sets:
                    for col_pair in col_canon_by_low:
                        if col_pair[0] == st_l:
                            dax_ref_counts[col_pair] += 1

        for part in tbl["partitions"]:
            if part["kind"] == "calculated" and part.get("code"):
                p_cols, p_meas, p_sets, _ = _scan_dax_usage(part["code"])
                intra_model_used_measures.update(p_meas)
                for cp in p_cols:
                    dax_ref_counts[cp] += 1
                for st_l in p_sets:
                    for col_pair in col_canon_by_low:
                        if col_pair[0] == st_l:
                            dax_ref_counts[col_pair] += 1

        for ci in tbl.get("calculation_items") or []:
            ci_code = (ci.get("expr") or "") + ("\n" + ci["format_expr"] if ci.get("format_expr") else "")
            if ci_code.strip():
                ci_cols, ci_meas, ci_sets, _ = _scan_dax_usage(ci_code)
                intra_model_used_measures.update(ci_meas)
                for cp in ci_cols:
                    dax_ref_counts[cp] += 1
                for st_l in ci_sets:
                    for col_pair in col_canon_by_low:
                        if col_pair[0] == st_l:
                            dax_ref_counts[col_pair] += 1

    # Model DAX measures -> column counts (plus UNION/EXCEPT set-locked tables)
    for m_key, m_info in lineage.items():
        for uc in m_info.get("upstream_columns", []):
            if "[" in uc and uc.endswith("]"):
                ut, ucol = split_qualified_ref(uc)
                upair = (ut.lower(), ucol.lower())
                if upair in col_canon_by_low:
                    dax_ref_counts[upair] += 1
        m_full_code = (m_info.get("expr") or "") + ("\n" + m_info["format_expr"] if m_info.get("format_expr") else "")
        _, _, m_sets, _ = _scan_dax_usage(m_full_code)
        for st_l in m_sets:
            for col_pair in col_canon_by_low:
                if col_pair[0] == st_l:
                    dax_ref_counts[col_pair] += 1

    # RLS tablePermission DAX + OLS columnPermission
    for role in parsed["roles"]:
        for tp in role.get("filters") or []:
            tp_tl = (tp.get("table") or "").lower()
            r_cols, r_meas, _, _ = _scan_dax_usage(tp.get("filter_dax") or "", row_context_table_low=tp_tl)
            rls_cols_low.update(r_cols)
            intra_model_used_measures.update(r_meas)
        for ols in role.get("ols_columns") or []:
            opair = ((ols.get("table") or "").lower(), (ols.get("column") or "").lower())
            if opair in col_canon_by_low:
                rls_cols_low.add(opair)

    # DAX User-Defined Functions (`definition/functions.tmdl`)
    for fn in parsed.get("functions") or []:
        fn_expr = fn.get("expr") or ""
        if not fn_expr:
            continue
        fn_cols, fn_meas, fn_sets, _ = _scan_dax_usage(fn_expr)
        intra_model_used_measures.update(fn_meas)
        for cp in fn_cols:
            dax_ref_counts[cp] += 1
        for st_l in fn_sets:
            for col_pair in col_canon_by_low:
                if col_pair[0] == st_l:
                    dax_ref_counts[col_pair] += 1

    auto_date_levels = {"year", "quarter", "month", "day", "date"}
    measure_report_usage: dict[str, list[dict]] = collections.defaultdict(list)
    visual_ref_counts: dict[tuple[str, str], int] = collections.Counter()
    filter_ref_counts: dict[tuple[str, str], int] = collections.Counter()
    visible_page_col_refs: set[tuple[str, str]] = set()
    hidden_plain_page_col_refs: set[tuple[str, str]] = set()
    col_report_names: dict[tuple[str, str], set[str]] = collections.defaultdict(set)
    enriched_reports: list[dict] = []
    has_parsed_layouts = False
    total_broken_visuals = 0
    broken_report_names: list[str] = []
    broken_report_targets: list[dict] = []
    unique_broken_visual_fields: list[str] = []
    seen_broken_visual_fields: set[str] = set()
    total_broken_active_filters = 0
    broken_filter_report_names: list[str] = []
    broken_filter_report_targets: list[dict] = []
    unique_broken_filter_fields: list[str] = []
    seen_broken_filter_fields: set[str] = set()
    total_broken_report_dax = 0
    broken_dax_report_names: list[str] = []
    broken_dax_report_targets: list[dict] = []
    unique_broken_dax_fields: list[str] = []
    seen_broken_dax_fields: set[str] = set()
    total_leftover_refs = 0
    leftover_report_names: list[str] = []
    leftover_report_targets: list[dict] = []
    unique_leftover_fields: list[str] = []
    seen_leftover_fields: set[str] = set()
    total_report_measures = 0
    shadow_report_names: list[str] = []
    shadow_report_targets: list[dict] = []
    total_hidden_hardcoded_filters = 0
    hidden_filter_report_names: list[str] = []
    hidden_filter_report_targets: list[dict] = []
    total_stale_bookmarks = 0
    stale_bookmark_report_names: list[str] = []
    stale_bookmark_report_targets: list[dict] = []
    stale_bookmark_labels: list[str] = []
    total_implicit_measures = 0
    implicit_measure_report_names: list[str] = []
    implicit_measure_report_targets: list[dict] = []
    overloaded_pages: list[dict] = []
    overloaded_report_targets_by_id: dict[str, dict] = {}
    custom_vis_map: dict[str, dict] = {}

    def _add_unique(bucket: list[str], seen: set[str], ref_txt: str) -> None:
        clean = str(ref_txt or "").strip()
        if clean and clean.lower() not in seen:
            seen.add(clean.lower())
            bucket.append(clean)

    def _extract_filter_candidates(
        structured_fields: list[dict] | None,
        raw_strings: list[str] | None,
    ) -> list[dict]:
        out_f: list[dict] = []
        seen_f: set[tuple[str, str, str]] = set()
        for sf in structured_fields or []:
            if not isinstance(sf, dict) or not sf.get("property"):
                continue
            sig = ((sf.get("kind") or "column").lower(), (sf.get("entity") or "").lower(), sf["property"].lower())
            if sig not in seen_f:
                seen_f.add(sig)
                out_f.append(sf)
        # When structured AST filter_fields are present, they are authoritative and already cover
        # every ref in raw_strings; skip re-parsing plain-text strings to avoid false positives
        # on table names containing brackets, parentheses, or special characters.
        if out_f:
            return out_f
        for rs in raw_strings or []:
            for ent_nm, prop_nm in parse_filter_string_refs(str(rs or ""), known_tables_low=table_name_by_low):
                ent_l = ent_nm.lower()
                prop_l = prop_nm.lower()
                kind_guess = "measure" if (ent_l, prop_l) in measure_by_qual_low else "column"
                sig = (kind_guess, ent_l, prop_l)
                if sig not in seen_f:
                    seen_f.add(sig)
                    out_f.append({"entity": ent_nm, "property": prop_nm, "kind": kind_guess, "ref": f"{ent_nm}[{prop_nm}]"})
        return out_f

    for rep in reports or []:
        rep_copy = dict(rep)
        rep_label = rep_copy.get("name", "Report")
        layout = rep_copy.get("layout")
        if isinstance(layout, dict) and layout.get("pages"):
            has_parsed_layouts = True
            rep_meas = layout.get("report_measures") or []
            rep_meas_names = {m.get("name", "").lower() for m in rep_meas if m.get("name")}
            if rep_meas:
                total_report_measures += len(rep_meas)
                shadow_report_names.append(rep_label)
                shadow_report_targets.append(
                    {
                        "report_id": rep_copy.get("id", ""),
                        "report_name": rep_label,
                        "workspace_id": rep_copy.get("workspace_id", ""),
                        "workspace": rep_copy.get("workspace", ""),
                        "broken_visuals": 0,
                        "broken_other": 0,
                    }
                )

            rep_broken: list[dict] = []
            rep_broken_visuals_count = 0
            rep_broken_active_filters: list[dict] = []
            seen_rep_active_filters: set[tuple[str, str, str, str]] = set()
            rep_broken_report_dax: list[dict] = []
            rep_broken_report_dax_count = 0
            rep_leftover: list[dict] = []
            seen_rep_leftover: set[tuple[str, str, str, str]] = set()
            rep_hidden_filters: list[dict] = []
            rep_stale_bookmarks: list[dict] = []
            rep_implicit_measures = 0
            rep_overloaded_pages = 0
            rep_custom_visuals_count = 0
            rep_used_m_pages: dict[str, set[str]] = collections.defaultdict(set)
            rep_used_m_vis_cnt: dict[str, int] = collections.defaultdict(int)
            broken_rep_meas_map: dict[str, tuple[str, list[str]]] = {}
            projected_data_rep_meas: set[str] = set()

            def _is_hidden_hardcoded(fi: object) -> bool:
                if not isinstance(fi, dict):
                    return False
                if "is_hidden_or_locked_hardcoded" in fi:
                    return bool(fi["is_hidden_or_locked_hardcoded"])
                return bool((fi.get("hidden") or fi.get("locked")) and (fi.get("values") or fi.get("condition")))

            def _make_hidden_filter_rec(fi: dict, lvl: str, scope_pg: str, scope_vis: str) -> dict:
                return {
                    "level": lvl,
                    "page": scope_pg,
                    "visual": scope_vis,
                    "ref": fi.get("ref") or "",
                    "condition": fi.get("condition") or "",
                    "values": list(fi.get("values") or []),
                    "hidden": bool(fi.get("hidden")),
                    "locked": bool(fi.get("locked")),
                }

            def _record_valid_non_visual_usage(ref_dict: dict, scope_page: str) -> bool:
                """Record valid column/measure usage for filters & bookmarks. Return True if reference resolves in model."""
                ent = (ref_dict.get("entity") or "").strip()
                prop = (ref_dict.get("property") or "").strip()
                kind = (ref_dict.get("kind") or "column").lower()
                if not prop:
                    return True
                ent_l = ent.lower()
                prop_l = prop.lower()
                if kind == "measure" or (not ent_l and kind != "column" and (prop_l in measure_key_by_low or prop_l in rep_meas_names)):
                    m_key = (measure_by_qual_low.get((ent_l, prop_l)) if ent_l else None) or measure_key_by_low.get(prop_l)
                    if m_key:
                        rep_used_m_pages[m_key].add(scope_page)
                        rep_used_m_vis_cnt[m_key] += 1
                        return True
                    if prop_l in rep_meas_names:
                        return True
                    return False
                if (ent_l, prop_l) in col_canon_by_low:
                    filter_ref_counts[(ent_l, prop_l)] += 1
                    col_report_names[(ent_l, prop_l)].add(rep_label)
                    return True
                if (ent_l, prop_l) in hierarchy_levels_by_low:
                    for h_col_l in hierarchy_levels_by_low[(ent_l, prop_l)]:
                        if (ent_l, h_col_l) in col_canon_by_low:
                            filter_ref_counts[(ent_l, h_col_l)] += 1
                            col_report_names[(ent_l, h_col_l)].add(rep_label)
                    return True
                if (ent_l, prop_l) in level_alias_to_col_low:
                    real_cl = level_alias_to_col_low[(ent_l, prop_l)]
                    if (ent_l, real_cl) in col_canon_by_low:
                        filter_ref_counts[(ent_l, real_cl)] += 1
                        col_report_names[(ent_l, real_cl)].add(rep_label)
                    return True
                if (ent_l, prop_l) in measure_by_qual_low:
                    m_key = measure_by_qual_low[(ent_l, prop_l)]
                    rep_used_m_pages[m_key].add(scope_page)
                    rep_used_m_vis_cnt[m_key] += 1
                    return True
                if (
                    (ent_l, prop_l) in valid_cols
                    or (not ent_l and (prop_l in valid_col_names or prop_l in measure_key_by_low or prop_l in rep_meas_names))
                    or ent_l.startswith(("localdatetable_", "datetabletemplate_"))
                    or (kind == "hierarchy" and bool(ref_dict.get("level")) and prop_l in auto_date_levels and not ent_l)
                ):
                    return True
                return False

            def _find_broken_bookmark_refs(bm_fields: list[dict]) -> list[str]:
                bm_broken_out: list[str] = []
                for bf in bm_fields or []:
                    if not isinstance(bf, dict) or not (bf.get("property") or "").strip():
                        continue
                    if _record_valid_non_visual_usage(bf, "Bookmarks"):
                        continue
                    ent = (bf.get("entity") or "").strip()
                    prop = (bf.get("property") or "").strip()
                    kind = (bf.get("kind") or "column").lower()
                    b_txt = bf.get("ref") or (f"{ent}[{prop}]" if ent else (f"[{prop}]" if kind == "measure" else prop))
                    if b_txt not in bm_broken_out:
                        bm_broken_out.append(b_txt)
                return bm_broken_out

            # Report-level measures can reference both model measures and model columns
            for rm in rep_meas:
                rm_name = rm.get("name") or "Measure"
                rm_cols, rm_meas, rm_sets, rm_broken = _scan_dax_usage(
                    rm.get("expr") or "",
                    local_measure_names=rep_meas_names,
                    collect_broken=True,
                )
                rm["broken_refs"] = rm_broken
                if rm_broken:
                    broken_rep_meas_map[rm_name.lower()] = (rm_name, rm_broken)
                for cand_m in rm_meas:
                    rep_used_m_pages[cand_m].add("Report Measure")
                    rep_used_m_vis_cnt[cand_m] += 1
                for cp in rm_cols:
                    dax_ref_counts[cp] += 1
                    col_report_names[cp].add(rep_label)
                for st_l in rm_sets:
                    for col_pair in col_canon_by_low:
                        if col_pair[0] == st_l:
                            dax_ref_counts[col_pair] += 1
                            col_report_names[col_pair].add(rep_label)

            # Parse bookmarks first so existing bookmark fields are marked used and cached v3 bookmark
            # refs mixed into report_filter_fields are never double-counted as report filter findings.
            bookmark_ref_sigs: set[tuple[str, str]] = set()
            for bm in layout.get("bookmarks") or []:
                if not isinstance(bm, dict):
                    continue
                for bf in bm.get("referenced_fields") or []:
                    if isinstance(bf, dict) and bf.get("property"):
                        bookmark_ref_sigs.add(((bf.get("entity") or "").strip().lower(), (bf.get("property") or "").strip().lower()))
                bm_broken = _find_broken_bookmark_refs(bm.get("referenced_fields") or [])
                has_bm_hc = bool(bm.get("has_hardcoded_filters"))
                bm["broken_refs"] = bm_broken
                bm["is_stale"] = bool(has_bm_hc or bm_broken)
                if bm["is_stale"]:
                    bm_disp = str(bm.get("display_name") or bm.get("name") or "Bookmark")
                    rep_stale_bookmarks.append(
                        {
                            "name": str(bm.get("name") or ""),
                            "display_name": bm_disp,
                            "has_hardcoded_filters": has_bm_hc,
                            "broken_refs": bm_broken,
                            "filter_conditions_count": len(bm.get("filter_conditions") or []),
                            "active_section": str(bm.get("active_section") or ""),
                        }
                    )
                    stale_bookmark_labels.append(f"{rep_label}: {bm_disp}")

            rep_filter_item_sigs: set[tuple[str, str]] = set()
            for rfi_sig in layout.get("report_filter_items") or []:
                if not isinstance(rfi_sig, dict):
                    continue
                for fr_sig in ([rfi_sig.get("field")] if isinstance(rfi_sig.get("field"), dict) else []) + list(rfi_sig.get("field_refs") or []):
                    if isinstance(fr_sig, dict) and fr_sig.get("property"):
                        rep_filter_item_sigs.add(((fr_sig.get("entity") or "").strip().lower(), (fr_sig.get("property") or "").strip().lower()))

            def _validate_and_record_filter(
                fcand: dict,
                scope_page: str,
                scope_vis_label: str,
                level: str,
                filter_items: list[dict] | None = None,
                has_filter_items_key: bool = False,
                vis_active_filters_out: list[dict] | None = None,
                vis_leftover_out: list[dict] | None = None,
            ) -> None:
                ent = (fcand.get("entity") or "").strip()
                prop = (fcand.get("property") or "").strip()
                if not prop:
                    return
                origin = str(fcand.get("origin") or "").strip().lower()
                ent_l = ent.lower()
                prop_l = prop.lower()
                if _record_valid_non_visual_usage(fcand, scope_page):
                    return
                # Bookmarks are tracked exclusively in the bookmark finding (never double-counted here).
                if origin == "bookmark":
                    return
                if (
                    level == "report"
                    and not origin
                    and has_filter_items_key
                    and (ent_l, prop_l) in bookmark_ref_sigs
                    and (ent_l, prop_l) not in rep_filter_item_sigs
                ):
                    return
                # Missing field in filter: classify strictly by whether the filter carries an active condition.
                b_ref = fcand.get("ref") or (f"{ent}[{prop}]" if ent else prop)
                has_cond = filter_field_has_condition(
                    fcand,
                    filter_items=filter_items,
                    has_filter_items_key=has_filter_items_key,
                    level=level,
                )
                if has_cond:
                    cond_txt = str(fcand.get("condition") or "").strip()
                    if not cond_txt and filter_items:
                        for fi in filter_items:
                            if not isinstance(fi, dict):
                                continue
                            cand_refs = ([fi.get("field")] if isinstance(fi.get("field"), dict) else []) + list(fi.get("field_refs") or [])
                            if any(
                                isinstance(cr, dict)
                                and (cr.get("entity") or "").strip().lower() == ent_l
                                and (cr.get("property") or "").strip().lower() == prop_l
                                for cr in cand_refs
                            ):
                                cond_txt = str(fi.get("condition") or "").strip()
                                if cond_txt:
                                    break
                    af_sig = (level, scope_page.lower(), scope_vis_label.lower(), b_ref.lower())
                    af_rec = {
                        "level": level,
                        "page": scope_page,
                        "visual": scope_vis_label,
                        "ref": b_ref,
                        "condition": cond_txt,
                        "kind": f"{level}_filter",
                    }
                    if af_sig not in seen_rep_active_filters:
                        seen_rep_active_filters.add(af_sig)
                        rep_broken_active_filters.append(af_rec)
                        _add_unique(unique_broken_filter_fields, seen_broken_filter_fields, b_ref)
                    if vis_active_filters_out is not None and not any(x.get("ref", "").lower() == b_ref.lower() for x in vis_active_filters_out):
                        vis_active_filters_out.append(af_rec)
                else:
                    lo_kind = "drillthrough" if origin == "drillthrough" else f"{level}_filter_empty"
                    lo_role = "Drillthrough" if origin == "drillthrough" else f"{level.capitalize()} Filter (no condition)"
                    lo_sig = (lo_kind, scope_page.lower(), scope_vis_label.lower(), b_ref.lower())
                    lo_rec = {
                        "level": level,
                        "page": scope_page,
                        "visual": scope_vis_label,
                        "ref": b_ref,
                        "kind": lo_kind,
                        "role": lo_role,
                    }
                    if lo_sig not in seen_rep_leftover:
                        seen_rep_leftover.add(lo_sig)
                        rep_leftover.append(lo_rec)
                        _add_unique(unique_leftover_fields, seen_leftover_fields, b_ref)
                    if vis_leftover_out is not None and not any(
                        x.get("ref", "").lower() == b_ref.lower() and x.get("kind") == lo_kind for x in vis_leftover_out
                    ):
                        vis_leftover_out.append(lo_rec)

            rep_has_fi_key = "report_filter_items" in layout
            for rf in _extract_filter_candidates(layout.get("report_filter_fields"), layout.get("report_filters")):
                _validate_and_record_filter(
                    rf,
                    "Report Filters",
                    "Report Filter",
                    level="report",
                    filter_items=layout.get("report_filter_items"),
                    has_filter_items_key=rep_has_fi_key,
                )

            report_lvl_hidden_filters: list[dict] = []
            for rfi in layout.get("report_filter_items") or []:
                if _is_hidden_hardcoded(rfi):
                    rec = _make_hidden_filter_rec(rfi, "report", "Report Filters", "Report Filter")
                    report_lvl_hidden_filters.append(rec)
                    rep_hidden_filters.append(rec)
            layout["hidden_hardcoded_filters"] = report_lvl_hidden_filters

            for pg in layout.get("pages", []):
                pg_name = pg.get("name", "Page")
                pg_type = str(pg.get("page_type") or "Default")
                # Tooltip and Drillthrough pages are normally hidden in view mode but ARE actively used.
                pg_is_plain_hidden = bool(pg.get("hidden")) and pg_type not in ("Tooltip", "Drillthrough")
                pg_has_fi_key = "filter_items" in pg
                for pf in _extract_filter_candidates(pg.get("filter_fields"), pg.get("filters")):
                    _validate_and_record_filter(
                        pf,
                        pg_name,
                        "Page Filter",
                        level="page",
                        filter_items=pg.get("filter_items"),
                        has_filter_items_key=pg_has_fi_key,
                    )

                pg_hidden_filters: list[dict] = []
                for pfi in pg.get("filter_items") or []:
                    if _is_hidden_hardcoded(pfi):
                        rec = _make_hidden_filter_rec(pfi, "page", pg_name, "Page Filter")
                        pg_hidden_filters.append(rec)
                        rep_hidden_filters.append(rec)

                pg_data_visuals_count = 0
                for vis in pg.get("visuals", []):
                    vis_broken: list[str] = []
                    vis_active_filters: list[dict] = []
                    vis_leftover: list[dict] = []
                    vis_implicit_cnt = 0
                    vtype = str(vis.get("type") or "")
                    is_cv = bool(vis.get("is_custom_visual")) if "is_custom_visual" in vis else is_custom_visual_type(vtype)
                    vis["is_custom_visual"] = is_cv
                    if is_cv:
                        rep_custom_visuals_count += 1
                        cv_key = vtype.lower()
                        if cv_key not in custom_vis_map:
                            custom_vis_map[cv_key] = {
                                "visual_type": vtype,
                                "reports": set(),
                                "visual_count": 0,
                                "workspaces": set(),
                            }
                        custom_vis_map[cv_key]["reports"].add(rep_label)
                        custom_vis_map[cv_key]["visual_count"] += 1
                        ws_lbl = str(rep_copy.get("workspace") or model_meta.get("workspace") or "").strip()
                        if ws_lbl:
                            custom_vis_map[cv_key]["workspaces"].add(ws_lbl)

                    if not vis.get("decorative") and vtype != "group":
                        pg_data_visuals_count += 1

                    vis_label = vis.get("title") or vis.get("type_label") or "Visual"
                    vis_hidden_filters: list[dict] = []
                    for vfi in vis.get("filter_items") or []:
                        if _is_hidden_hardcoded(vfi):
                            rec = _make_hidden_filter_rec(vfi, "visual", pg_name, vis_label)
                            vis_hidden_filters.append(rec)
                            pg_hidden_filters.append(rec)
                            rep_hidden_filters.append(rec)
                    vis["hidden_hardcoded_filters"] = vis_hidden_filters
                    vis["hidden_hardcoded_filters_count"] = len(vis_hidden_filters)

                    def _record_missing_visual_field(fld_obj: dict, b_kind_val: str, b_txt_val: str) -> None:
                        if b_kind_val == "data":
                            fld_obj["broken"] = True
                            fld_obj["leftover"] = False
                            if b_txt_val not in vis_broken:
                                vis_broken.append(b_txt_val)
                                _add_unique(unique_broken_visual_fields, seen_broken_visual_fields, b_txt_val)
                        else:
                            fld_obj["broken"] = False
                            fld_obj["leftover"] = True
                            lo_role = str(fld_obj.get("role") or ("Sort By" if b_kind_val == "sort" else "Conditional Formatting"))
                            lo_sig = (b_kind_val, pg_name.lower(), vis_label.lower(), b_txt_val.lower())
                            lo_rec = {
                                "level": "visual",
                                "page": pg_name,
                                "visual": vis_label,
                                "ref": b_txt_val,
                                "kind": b_kind_val,
                                "role": lo_role,
                            }
                            if not any(x.get("ref", "").lower() == b_txt_val.lower() and x.get("kind") == b_kind_val for x in vis_leftover):
                                vis_leftover.append(lo_rec)
                            if lo_sig not in seen_rep_leftover:
                                seen_rep_leftover.add(lo_sig)
                                rep_leftover.append(lo_rec)
                                _add_unique(unique_leftover_fields, seen_leftover_fields, b_txt_val)

                    for fld in vis.get("fields", []):
                        ent = (fld.get("entity") or "").strip()
                        prop = (fld.get("property") or "").strip()
                        kind = (fld.get("kind") or "column").lower()
                        if not prop:
                            continue
                        b_kind = field_binding_kind(fld)
                        fld["binding_kind"] = b_kind
                        fld["leftover"] = False
                        if b_kind == "data" and (bool(fld.get("is_implicit_measure")) or (kind == "column" and bool(fld.get("agg")))):
                            fld["is_implicit_measure"] = True
                            vis_implicit_cnt += 1
                        ent_l = ent.lower()
                        prop_l = prop.lower()

                        if kind == "measure" or (not ent_l and kind != "column" and (prop_l in measure_key_by_low or prop_l in rep_meas_names)):
                            m_key = (measure_by_qual_low.get((ent_l, prop_l)) if ent_l else None) or measure_key_by_low.get(prop_l)
                            if m_key:
                                rep_used_m_pages[m_key].add(pg_name)
                                rep_used_m_vis_cnt[m_key] += 1
                                fld["broken"] = False
                                fld["measure_key"] = m_key
                                continue
                            if prop_l in rep_meas_names:
                                fld["is_report_measure"] = True
                                rm_entry = broken_rep_meas_map.get(prop_l)
                                rm_errs = rm_entry[1] if rm_entry else None
                                if b_kind == "data":
                                    projected_data_rep_meas.add(prop_l)
                                    if rm_errs:
                                        fld["broken"] = True
                                        for r_err in rm_errs:
                                            msg = f"[{prop}] -> {r_err}"
                                            if msg not in vis_broken:
                                                vis_broken.append(msg)
                                            _add_unique(unique_broken_visual_fields, seen_broken_visual_fields, r_err)
                                    else:
                                        fld["broken"] = False
                                else:
                                    # Sort By / Conditional Formatting using a broken report measure does not break the visual;
                                    # if the report measure is nowhere in a data role, Rule 4 flags it as a Warning.
                                    fld["broken"] = False
                                    fld["leftover"] = bool(rm_errs)
                                continue
                            _record_missing_visual_field(fld, b_kind, fld.get("ref") or prop)
                            continue

                        # Also support legacy/demo bindings where kind defaulted to 'column' on a measure or report measure ONLY if no column exists with that (ent_l, prop_l)
                        if (ent_l, prop_l) not in col_canon_by_low:
                            m_qual = measure_by_qual_low.get((ent_l, prop_l)) if ent_l else measure_key_by_low.get(prop_l)
                            if m_qual:
                                rep_used_m_pages[m_qual].add(pg_name)
                                rep_used_m_vis_cnt[m_qual] += 1
                                fld["broken"] = False
                                fld["measure_key"] = m_qual
                                continue
                            if prop_l in rep_meas_names and (not ent_l or ent_l in table_name_by_low or ent_l == "report measures"):
                                fld["is_report_measure"] = True
                                rm_entry = broken_rep_meas_map.get(prop_l)
                                rm_errs = rm_entry[1] if rm_entry else None
                                if b_kind == "data":
                                    projected_data_rep_meas.add(prop_l)
                                    if rm_errs:
                                        fld["broken"] = True
                                        for r_err in rm_errs:
                                            msg = f"[{prop}] -> {r_err}"
                                            if msg not in vis_broken:
                                                vis_broken.append(msg)
                                            _add_unique(unique_broken_visual_fields, seen_broken_visual_fields, r_err)
                                    else:
                                        fld["broken"] = False
                                else:
                                    fld["broken"] = False
                                    fld["leftover"] = bool(rm_errs)
                                continue

                        if (ent_l, prop_l) in col_canon_by_low:
                            visual_ref_counts[(ent_l, prop_l)] += 1
                            col_report_names[(ent_l, prop_l)].add(rep_label)
                            fld["broken"] = False
                            continue

                        if (ent_l, prop_l) in hierarchy_levels_by_low:
                            for h_col_l in hierarchy_levels_by_low[(ent_l, prop_l)]:
                                if (ent_l, h_col_l) in col_canon_by_low:
                                    visual_ref_counts[(ent_l, h_col_l)] += 1
                                    col_report_names[(ent_l, h_col_l)].add(rep_label)
                            fld["broken"] = False
                            continue

                        if (ent_l, prop_l) in level_alias_to_col_low:
                            real_cl = level_alias_to_col_low[(ent_l, prop_l)]
                            if (ent_l, real_cl) in col_canon_by_low:
                                visual_ref_counts[(ent_l, real_cl)] += 1
                                col_report_names[(ent_l, real_cl)].add(rep_label)
                            fld["broken"] = False
                            continue

                        is_valid_col = (
                            (ent_l, prop_l) in valid_cols
                            or (not ent_l and prop_l in valid_col_names)
                            or ent_l.startswith("localdatetable_")
                            or ent_l.startswith("datetabletemplate_")
                            or (kind == "hierarchy" and bool(fld.get("level")) and prop_l in auto_date_levels and not ent_l)
                        )
                        if is_valid_col:
                            fld["broken"] = False
                        else:
                            _record_missing_visual_field(fld, b_kind, fld.get("ref") or prop)

                    vis_has_fi_key = "filter_items" in vis
                    for vf in _extract_filter_candidates(vis.get("filter_fields"), vis.get("filters")):
                        _validate_and_record_filter(
                            vf,
                            pg_name,
                            vis_label,
                            level="visual",
                            filter_items=vis.get("filter_items"),
                            has_filter_items_key=vis_has_fi_key,
                            vis_active_filters_out=vis_active_filters,
                            vis_leftover_out=vis_leftover,
                        )

                    vis["implicit_measures_count"] = vis_implicit_cnt
                    rep_implicit_measures += vis_implicit_cnt
                    vis["broken_refs"] = vis_broken
                    vis["is_broken_visual"] = bool(vis_broken)
                    vis["broken_active_filters"] = vis_active_filters
                    vis["leftover_refs"] = vis_leftover
                    if vis_broken:
                        rep_broken_visuals_count += 1
                    for br in vis_broken:
                        rep_broken.append({"page": pg_name, "visual": vis_label, "ref": br, "kind": "visual"})

                pg["hidden_hardcoded_filters"] = pg_hidden_filters
                pg["hidden_hardcoded_filters_count"] = len(pg_hidden_filters)
                pg["data_visuals_count"] = pg_data_visuals_count
                pg["is_overloaded"] = pg_data_visuals_count > 15
                if pg["is_overloaded"]:
                    rep_overloaded_pages += 1
                    overloaded_pages.append({"report": rep_label, "page": pg_name, "visual_count": pg_data_visuals_count})
                    rid_ov = rep_copy.get("id", "")
                    if rid_ov and rid_ov not in overloaded_report_targets_by_id:
                        overloaded_report_targets_by_id[rid_ov] = {
                            "report_id": rid_ov,
                            "report_name": rep_label,
                            "workspace_id": rep_copy.get("workspace_id", ""),
                            "workspace": rep_copy.get("workspace", ""),
                            "broken_visuals": 0,
                            "broken_other": 0,
                        }

            # Mark projection status on report measures and emit Warning for unprojected broken report DAX (Rule 4)
            for rm in rep_meas:
                rm_low = (rm.get("name") or "").lower()
                rm["is_projected_in_data_role"] = rm_low in projected_data_rep_meas
            for rm_low, (rm_orig_name, rm_errs) in broken_rep_meas_map.items():
                if rm_low not in projected_data_rep_meas:
                    rep_broken_report_dax_count += 1
                    for r_err in rm_errs:
                        rep_broken_report_dax.append(
                            {
                                "page": "Report Measures",
                                "visual": f"Report DAX [{rm_orig_name}]",
                                "measure": rm_orig_name,
                                "ref": r_err,
                                "kind": "report_dax",
                            }
                        )
                        _add_unique(unique_broken_dax_fields, seen_broken_dax_fields, r_err)

            for m_key, pg_set in rep_used_m_pages.items():
                measure_report_usage[m_key].append(
                    {
                        "report_id": rep_copy.get("id", ""),
                        "report_name": rep_label,
                        "workspace": rep_copy.get("workspace", ""),
                        "pages": sorted(pg_set),
                        "visual_count": rep_used_m_vis_cnt[m_key],
                    }
                )
            rep_copy["broken_refs"] = rep_broken
            rep_copy["broken_visuals_count"] = rep_broken_visuals_count
            rep_copy["broken_active_filters"] = rep_broken_active_filters
            rep_copy["broken_active_filters_count"] = len(rep_broken_active_filters)
            rep_copy["broken_report_dax"] = rep_broken_report_dax
            rep_copy["broken_report_dax_count"] = rep_broken_report_dax_count
            rep_copy["broken_other_count"] = len(rep_broken_active_filters) + rep_broken_report_dax_count
            rep_copy["leftover_refs"] = rep_leftover
            rep_copy["leftover_refs_count"] = len(rep_leftover)
            rep_copy["broken_summary"] = summarize_report_broken_state(rep_copy)
            rep_copy["pages_count"] = len(layout.get("pages", []))
            rep_copy["visuals_count"] = sum(len(pg.get("visuals", [])) for pg in layout.get("pages", []))
            rep_copy["report_measures_count"] = len(rep_meas)
            rep_copy["hidden_hardcoded_filters"] = rep_hidden_filters
            rep_copy["hidden_hardcoded_filters_count"] = len(rep_hidden_filters)
            rep_copy["stale_bookmarks"] = rep_stale_bookmarks
            rep_copy["stale_bookmarks_count"] = len(rep_stale_bookmarks)
            rep_copy["implicit_measures_count"] = rep_implicit_measures
            rep_copy["overloaded_pages_count"] = rep_overloaded_pages
            rep_copy["custom_visuals_count"] = rep_custom_visuals_count
            _base_rep_target = {
                "report_id": rep_copy.get("id", ""),
                "report_name": rep_label,
                "workspace_id": rep_copy.get("workspace_id", ""),
                "workspace": rep_copy.get("workspace", ""),
                "broken_visuals": rep_broken_visuals_count,
                "broken_active_filters": len(rep_broken_active_filters),
                "broken_report_dax": rep_broken_report_dax_count,
                "broken_other": len(rep_broken_active_filters) + rep_broken_report_dax_count,
                "leftover_refs": len(rep_leftover),
            }
            if rep_broken_visuals_count > 0:
                total_broken_visuals += rep_broken_visuals_count
                broken_report_names.append(rep_label)
                broken_report_targets.append(dict(_base_rep_target))
            if rep_broken_active_filters:
                total_broken_active_filters += len(rep_broken_active_filters)
                broken_filter_report_names.append(rep_label)
                broken_filter_report_targets.append(dict(_base_rep_target))
            if rep_broken_report_dax_count > 0:
                total_broken_report_dax += rep_broken_report_dax_count
                broken_dax_report_names.append(rep_label)
                broken_dax_report_targets.append(dict(_base_rep_target))
            if rep_leftover:
                total_leftover_refs += len(rep_leftover)
                leftover_report_names.append(rep_label)
                leftover_report_targets.append(dict(_base_rep_target))
            if rep_hidden_filters:
                total_hidden_hardcoded_filters += len(rep_hidden_filters)
                hidden_filter_report_names.append(rep_label)
                hidden_filter_report_targets.append(dict(_base_rep_target))
            if rep_stale_bookmarks:
                total_stale_bookmarks += len(rep_stale_bookmarks)
                stale_bookmark_report_names.append(rep_label)
                stale_bookmark_report_targets.append(dict(_base_rep_target))
            # Track visible/special-page vs plain-hidden-page column references for label-only tagging
            for pg in layout.get("pages", []):
                pg_type = str(pg.get("page_type") or "Default")
                pg_is_plain_hidden = bool(pg.get("hidden")) and pg_type not in ("Tooltip", "Drillthrough")
                for vis in pg.get("visuals", []):
                    for fld in vis.get("fields", []):
                        ent_l = (fld.get("entity") or "").strip().lower()
                        prop_l = (fld.get("property") or "").strip().lower()
                        if (ent_l, prop_l) in col_canon_by_low:
                            if pg_is_plain_hidden:
                                hidden_plain_page_col_refs.add((ent_l, prop_l))
                            else:
                                visible_page_col_refs.add((ent_l, prop_l))

            if rep_implicit_measures > 0:
                total_implicit_measures += rep_implicit_measures
                implicit_measure_report_names.append(rep_label)
                implicit_measure_report_targets.append(dict(_base_rep_target))
        else:
            rep_copy.setdefault("broken_refs", [])
            rep_copy.setdefault("broken_visuals_count", 0)
            rep_copy.setdefault("broken_active_filters", [])
            rep_copy.setdefault("broken_active_filters_count", 0)
            rep_copy.setdefault("broken_report_dax", [])
            rep_copy.setdefault("broken_report_dax_count", 0)
            rep_copy.setdefault("broken_other_count", 0)
            rep_copy.setdefault("leftover_refs", [])
            rep_copy.setdefault("leftover_refs_count", 0)
            rep_copy["broken_summary"] = summarize_report_broken_state(rep_copy)
            rep_copy.setdefault("hidden_hardcoded_filters", [])
            rep_copy.setdefault("hidden_hardcoded_filters_count", 0)
            rep_copy.setdefault("stale_bookmarks", [])
            rep_copy.setdefault("stale_bookmarks_count", 0)
            rep_copy.setdefault("implicit_measures_count", 0)
            rep_copy.setdefault("overloaded_pages_count", 0)
            rep_copy.setdefault("custom_visuals_count", 0)
        enriched_reports.append(rep_copy)

    custom_visuals: list[dict] = [
        {
            "visual_type": entry["visual_type"],
            "reports": sorted(entry["reports"]),
            "visual_count": entry["visual_count"],
            "workspaces": sorted(w for w in entry["workspaces"] if w),
        }
        for _, entry in sorted(custom_vis_map.items(), key=lambda kv: (-kv[1]["visual_count"], kv[0]))
    ]

    # Propagate transitive usage upstream so base measures feeding report KPIs or Field Parameters are recognized as used
    directly_used_measures = set(measure_report_usage.keys()) | intra_model_used_measures
    transitively_used_measures = set(directly_used_measures)
    queue = list(directly_used_measures)
    while queue:
        cur_m = queue.pop()
        for up_m in (lineage.get(cur_m) or {}).get("upstream_measures", []):
            if up_m not in transitively_used_measures:
                transitively_used_measures.add(up_m)
                queue.append(up_m)

    for m_key, m_info in lineage.items():
        m_info["used_in_reports"] = measure_report_usage.get(m_key, [])
        m_info["is_used_direct"] = m_key in directly_used_measures
        m_info["is_used_any"] = m_key in transitively_used_measures

    unused_measures_count = (measures_total - len(transitively_used_measures)) if has_parsed_layouts else 0

    # Finalize Column Usage Profiles on all non-auto-date tables & table_summaries
    unused_columns_count = 0
    ts_by_name = {ts["name"]: ts for ts in table_summaries}
    for tbl in data_tables:
        tl = tbl["name"].lower()
        tbl_unreferenced: list[str] = []
        for c in tbl["columns"]:
            cl = c["name"].lower()
            pair = (tl, cl)
            is_key = pair in key_cols_low
            is_sort_by = pair in sort_by_cols_low
            is_fp = pair in field_param_cols_low
            is_hier = pair in hierarchy_cols_low
            is_rls = pair in rls_cols_low
            is_ref_m = pair in refresh_cols_low
            dax_cnt = dax_ref_counts.get(pair, 0)
            vis_cnt = visual_ref_counts.get(pair, 0)
            flt_cnt = filter_ref_counts.get(pair, 0)

            badges: list[dict[str, str]] = []
            if is_key:
                badges.append({"label": "Key", "tone": "accent"})
            if is_sort_by:
                badges.append({"label": "SortBy", "tone": "dim"})
            if is_fp:
                badges.append({"label": "Field Param", "tone": "accent"})
            if is_hier:
                badges.append({"label": "Hierarchy", "tone": "dim"})
            if is_rls:
                badges.append({"label": "RLS", "tone": "warn"})
            if is_ref_m:
                badges.append({"label": "Refresh", "tone": "dim"})
            if dax_cnt > 0:
                badges.append({"label": f"DAX ({dax_cnt})", "tone": "accent"})
            if vis_cnt > 0:
                badges.append({"label": f"Visuals ({vis_cnt})", "tone": "ok"})
            if flt_cnt > 0:
                badges.append({"label": f"Filter ({flt_cnt})", "tone": "dim"})

            model_used = bool(is_key or is_sort_by or is_fp or is_hier or is_rls or is_ref_m or dax_cnt > 0)
            report_used = bool(vis_cnt > 0 or flt_cnt > 0)
            is_ref_any = model_used or report_used

            is_hidden_page_only = bool(
                has_parsed_layouts
                and not model_used
                and report_used
                and pair in hidden_plain_page_col_refs
                and pair not in visible_page_col_refs
                and flt_cnt == 0
            )
            if is_hidden_page_only:
                badges.append({"label": "Hidden page only", "tone": "dim"})

            if has_parsed_layouts:
                status_val = "used" if is_ref_any else "unused"
                if not is_ref_any:
                    unused_columns_count += 1
                    tbl_unreferenced.append(c["name"])
                summary_str = ", ".join(b["label"] for b in badges) if badges else "Unused"
            else:
                status_val = "used" if model_used else "unknown"
                summary_str = ", ".join(b["label"] for b in badges) if badges else "-"

            c["usage"] = {
                "status": status_val,
                "is_referenced": is_ref_any,
                "model_used": model_used,
                "report_used": report_used,
                "hidden_page_only": is_hidden_page_only,
                "key": is_key,
                "sort_by": is_sort_by,
                "field_param": is_fp,
                "hierarchy": is_hier,
                "rls": is_rls,
                "refresh": is_ref_m,
                "dax_count": dax_cnt,
                "visual_count": vis_cnt,
                "filter_count": flt_cnt,
                "reports": sorted(col_report_names.get(pair, set())),
                "badges": badges,
                "summary": summary_str,
            }

        ts_entry = ts_by_name.get(tbl["name"])
        if ts_entry is not None:
            ts_entry["unused_columns_count"] = len(tbl_unreferenced)
            ts_entry["unreferenced_columns"] = tbl_unreferenced

    used_columns_count = (columns_total - unused_columns_count) if has_parsed_layouts else columns_total

    broken_report_targets.sort(key=lambda t: (t.get("report_name") or "").lower())
    broken_filter_report_targets.sort(key=lambda t: (t.get("report_name") or "").lower())
    broken_dax_report_targets.sort(key=lambda t: (t.get("report_name") or "").lower())
    leftover_report_targets.sort(key=lambda t: (t.get("report_name") or "").lower())
    hidden_filter_report_targets.sort(key=lambda t: (t.get("report_name") or "").lower())
    stale_bookmark_report_targets.sort(key=lambda t: (t.get("report_name") or "").lower())
    implicit_measure_report_targets.sort(key=lambda t: (t.get("report_name") or "").lower())
    shadow_report_targets.sort(key=lambda t: (t.get("report_name") or "").lower())
    overloaded_report_targets = sorted(
        overloaded_report_targets_by_id.values(), key=lambda t: (t.get("report_name") or "").lower()
    )

    def _fmt_unique_fields(fields_list: list[str], limit: int = 6) -> str:
        if not fields_list:
            return ""
        shown = ", ".join(fields_list[:limit])
        extra = f" (+{len(fields_list) - limit} more)" if len(fields_list) > limit else ""
        return f" Missing fields ({len(fields_list)} unique): {shown}{extra}."

    if total_broken_visuals > 0:
        b_names_sorted = [t["report_name"] for t in broken_report_targets] or broken_report_names
        v_word = "broken visual" if total_broken_visuals == 1 else "broken visuals"
        r_word = "report" if len(b_names_sorted) == 1 else "reports"
        findings.append(
            {
                "severity": "bad",
                "category": "broken_refs",
                "title": f"{total_broken_visuals} {v_word} in {len(b_names_sorted)} {r_word}",
                "detail": (
                    f"Reports ({', '.join(b_names_sorted[:4])}) have visuals missing a field in a data role."
                    + _fmt_unique_fields(unique_broken_visual_fields)
                ),
                "report_targets": broken_report_targets,
            }
        )
    if total_broken_active_filters > 0:
        bf_names_sorted = [t["report_name"] for t in broken_filter_report_targets] or broken_filter_report_names
        f_word = "active filter" if total_broken_active_filters == 1 else "active filters"
        fld_word = "a missing field" if len(unique_broken_filter_fields) == 1 else "missing fields"
        r_word = "report" if len(bf_names_sorted) == 1 else "reports"
        findings.append(
            {
                "severity": "warn",
                "category": "broken_filters",
                "title": f"{total_broken_active_filters} {f_word} on {fld_word} in {len(bf_names_sorted)} {r_word}",
                "detail": (
                    f"Reports ({', '.join(bf_names_sorted[:4])}) apply visual, page, or report filters with conditions on missing model fields."
                    + _fmt_unique_fields(unique_broken_filter_fields)
                ),
                "report_targets": broken_filter_report_targets,
            }
        )
    if total_broken_report_dax > 0:
        bd_names_sorted = [t["report_name"] for t in broken_dax_report_targets] or broken_dax_report_names
        m_word = "report DAX measure" if total_broken_report_dax == 1 else "report DAX measures"
        r_word = "report" if len(bd_names_sorted) == 1 else "reports"
        findings.append(
            {
                "severity": "warn",
                "category": "broken_report_dax",
                "title": f"{total_broken_report_dax} {m_word} on missing fields in {len(bd_names_sorted)} {r_word}",
                "detail": (
                    f"Reports ({', '.join(bd_names_sorted[:4])}) define report-level DAX measures (not placed in a visual data role) that reference missing model fields."
                    + _fmt_unique_fields(unique_broken_dax_fields)
                ),
                "report_targets": broken_dax_report_targets,
            }
        )
    if total_leftover_refs > 0:
        lo_names_sorted = [t["report_name"] for t in leftover_report_targets] or leftover_report_names
        l_word = "leftover reference" if total_leftover_refs == 1 else "leftover references"
        r_word = "report" if len(lo_names_sorted) == 1 else "reports"
        findings.append(
            {
                "severity": "info",
                "category": "leftover_refs",
                "title": f"{total_leftover_refs} {l_word} to missing fields in {len(lo_names_sorted)} {r_word}",
                "detail": (
                    f"Reports ({', '.join(lo_names_sorted[:4])}) reference missing fields only in Sort By, Conditional Formatting, or filters without a condition."
                    + _fmt_unique_fields(unique_leftover_fields)
                ),
                "report_targets": leftover_report_targets,
            }
        )
    if total_hidden_hardcoded_filters > 0:
        findings.append(
            {
                "severity": "warn",
                "category": "hidden_filters",
                "title": f"{total_hidden_hardcoded_filters} hidden or locked hardcoded filter(s) in {len(hidden_filter_report_names)} bound report(s)",
                "detail": f"Reports ({', '.join(hidden_filter_report_names[:4])}) apply hidden or locked filters with hardcoded literal values that silently restrict figures for viewers.",
                "report_targets": hidden_filter_report_targets,
            }
        )
    if total_stale_bookmarks > 0:
        findings.append(
            {
                "severity": "warn",
                "category": "hidden_filters",
                "title": f"{total_stale_bookmarks} filter-restoring or stale bookmark(s) in {len(stale_bookmark_report_names)} bound report(s)",
                "detail": f"Bookmarks ({', '.join(stale_bookmark_labels[:5])}) capture hardcoded filter states or reference missing model fields and can silently override viewer selections.",
                "report_targets": stale_bookmark_report_targets,
            }
        )
    if total_implicit_measures > 0:
        findings.append(
            {
                "severity": "warn",
                "category": "visual_perf",
                "title": f"{total_implicit_measures} implicit measure(s) across {len(implicit_measure_report_names)} bound report(s)",
                "detail": f"Visuals in {', '.join(implicit_measure_report_names[:4])} aggregate raw columns directly instead of referencing explicit DAX measures. Define explicit measures for consistent formatting, Calculation Groups, and Analyze in Excel.",
                "report_targets": implicit_measure_report_targets,
            }
        )
    if overloaded_pages:
        ov_sample = ", ".join(f"{op['page']} ({op['visual_count']} visuals)" for op in overloaded_pages[:5])
        findings.append(
            {
                "severity": "warn",
                "category": "visual_perf",
                "title": f"{len(overloaded_pages)} overloaded report page(s) exceeding 15 data visuals",
                "detail": f"Pages with >15 data visuals issue excessive concurrent DAX queries and slow rendering: {ov_sample}.",
                "report_targets": overloaded_report_targets,
            }
        )
    if total_report_measures > 0:
        findings.append(
            {
                "severity": "warn",
                "category": "architecture",
                "title": f"{total_report_measures} report-level DAX measure(s) defined outside the semantic model",
                "detail": f"Thin report(s) ({', '.join(shadow_report_names[:4])}) contain local DAX extensions that cannot be shared across other reports.",
                "report_targets": shadow_report_targets,
            }
        )
    if has_parsed_layouts and measures_total >= 6 and unused_measures_count > 0:
        findings.append(
            {
                "severity": "warn",
                "category": "architecture",
                "title": f"{unused_measures_count} of {measures_total} DAX measure(s) unused in model & scanned reports",
                "detail": "Review the Unused filter in DAX Measure Catalog or open Cleanup & Maintenance before hiding or removing measures.",
            }
        )
    if has_parsed_layouts and columns_total >= 8 and unused_columns_count > 0:
        findings.append(
            {
                "severity": "warn",
                "category": "architecture",
                "title": f"{unused_columns_count} of {columns_total} column(s) unused in model & scanned reports",
                "detail": "Review the Unused filter in Sources & Tables or open Cleanup & Maintenance before hiding or removing columns.",
            }
        )

    # Match upstream Dataflows linked via M-partitions, REST links, or entity names (including multi-hop L2+ chains)
    upstream_dataflows: list[dict] = []
    if dataflows:
        df_by_id = {k.lower(): v for k, v in dataflows.items()}
        seen_df_ids: dict[str, int] = {}
        tables_by_df: dict[str, list[str]] = collections.defaultdict(list)
        raw_links = dataset_dataflow_links or []
        if isinstance(raw_links, dict):
            raw_links = raw_links.get(model_meta.get("id", ""), []) or []
        for ln in raw_links:
            if not isinstance(ln, dict):
                continue
            did = (ln.get("dataflow_id") or "").lower()
            if did in df_by_id:
                real_id = df_by_id[did]["id"]
                seen_df_ids.setdefault(real_id, 1)
        for lnk in table_df_links:
            did = (lnk.get("dataflow_id") or "").lower()
            ent_low = (lnk.get("entity") or "").lower()
            matched_df = df_by_id.get(did)
            if not matched_df and ent_low:
                for cand_df in dataflows.values():
                    if any(e.get("name", "").lower() == ent_low for e in cand_df.get("entities", [])):
                        matched_df = cand_df
                        break
            if matched_df:
                real_id = matched_df["id"]
                if lnk["table"] not in tables_by_df[real_id]:
                    tables_by_df[real_id].append(lnk["table"])
                seen_df_ids[real_id] = 1

        # Traverse multi-hop upstream dataflows (L1 -> L2 -> L3...)
        bfs_q = [(did, 1) for did in list(seen_df_ids)]
        while bfs_q:
            cur_id, cur_layer = bfs_q.pop(0)
            if cur_layer >= 8:
                continue
            cur_df = dataflows.get(cur_id) or {}
            up_ids: set[str] = set()
            for up in cur_df.get("upstream") or cur_df.get("upstream_dataflows") or []:
                if isinstance(up, dict):
                    uid = (up.get("targetDataflowId") or up.get("dataflow_id") or up.get("dataflowObjectId") or "").lower()
                    if uid in df_by_id:
                        up_ids.add(df_by_id[uid]["id"])
            for ent in cur_df.get("entities") or []:
                for r in ent.get("dataflow_refs") or []:
                    uid = (r.get("dataflow_id") or "").lower()
                    if uid in df_by_id:
                        up_ids.add(df_by_id[uid]["id"])
            for uid in up_ids:
                nxt_layer = cur_layer + 1
                if uid not in seen_df_ids or nxt_layer > seen_df_ids[uid]:
                    seen_df_ids[uid] = nxt_layer
                    for tname in tables_by_df.get(cur_id, []):
                        if tname not in tables_by_df[uid]:
                            tables_by_df[uid].append(tname)
                    bfs_q.append((uid, nxt_layer))

        missing_df_names: list[str] = []
        for did, layer in sorted(seen_df_ids.items(), key=lambda kv: (kv[1], (dataflows[kv[0]].get("name") or "").lower())):
            df_obj = dict(dataflows[did])
            df_obj["layer"] = layer
            df_obj["feeds_tables"] = tables_by_df[did]
            upstream_dataflows.append(df_obj)
            if str(df_obj.get("definition_status") or "").startswith("missing:"):
                missing_df_names.append(df_obj.get("name") or did)

        if missing_df_names:
            findings.append(
                {
                    "severity": "bad",
                    "category": "dataflow",
                    "title": f"{len(missing_df_names)} broken reference(s) to deleted or missing upstream Dataflow(s)",
                    "detail": f"Upstream dataflow(s) ({', '.join(missing_df_names)}) no longer exist in their workspace and will fail scheduled refresh.",
                }
            )

    # --- v1.3: VertiPaq (.vpax) & PBIX Storage Metrics Enrichment (strict source separation) ---
    from .bpa_rules import run_bpa_rules
    from .governance_extras import analyze_refresh_telemetry
    from .vpax_parser import bytes_to_mb, table_supports_ram_savings

    vpax_summary: dict | None = None
    reclaimable_ram_bytes = 0
    reclaimable_ram_eligible_tables = 0
    if isinstance(vpax_metrics, dict) and vpax_metrics.get("source") in ("vpax", "pbix_storage", "service"):
        v_src = vpax_metrics["source"]
        v_is_ram = bool(vpax_metrics.get("is_ram", v_src in ("vpax", "service")))
        v_tables_low = {(k or "").lower(): v for k, v in (vpax_metrics.get("tables") or {}).items() if isinstance(v, dict)}
        v_cols_low = {
            ((v.get("table") or "").lower(), (v.get("column") or "").lower()): v
            for v in (vpax_metrics.get("columns") or {}).values()
            if isinstance(v, dict)
        }
        for tbl in data_tables:
            tl = tbl["name"].lower()
            ts_entry = ts_by_name.get(tbl["name"])
            vt = v_tables_low.get(tl)
            if ts_entry is not None and vt is not None:
                ts_entry["vpax"] = vt
            tbl_can_reclaim = v_is_ram and table_supports_ram_savings(
                (ts_entry or {}).get("mode") or (ts_entry or {}).get("storage_mode", "")
            )
            if tbl_can_reclaim:
                reclaimable_ram_eligible_tables += 1
            tbl_reclaim_bytes = 0
            for c in tbl["columns"]:
                vc = v_cols_low.get((tl, c["name"].lower()))
                if vc is not None:
                    c["vpax"] = vc
                    if tbl_can_reclaim and (c.get("usage") or {}).get("status") == "unused":
                        sz = int(vc.get("total_size_bytes") or 0)
                        tbl_reclaim_bytes += sz
                        reclaimable_ram_bytes += sz
            if ts_entry is not None and tbl_can_reclaim and vt is not None:
                ts_entry["reclaimable_ram_bytes"] = tbl_reclaim_bytes
                ts_entry["reclaimable_ram_mb"] = bytes_to_mb(tbl_reclaim_bytes)

        v_mdl = vpax_metrics.get("model") or {}
        ri_cnt = v_mdl.get("ri_violations_count")
        ri_rels = [
            r for r in (vpax_metrics.get("relationships") or [])
            if isinstance(r, dict) and ((r.get("missing_keys") or 0) > 0 or (r.get("invalid_rows") or 0) > 0)
        ]
        # Only advertise RAM savings for Import/Dual models with genuine .vpax data (never Direct Lake / DirectQuery / pbix_storage)
        ram_savings_applicable = bool(v_is_ram and reclaimable_ram_eligible_tables > 0 and has_parsed_layouts)
        _default_src_labels = {
            "vpax": "VertiPaq Analyzer (.vpax)",
            "service": "Model size (Power BI Service)",
            "pbix_storage": "Estimated from .pbix storage",
        }
        vpax_summary = {
            "source": v_src,
            "source_label": vpax_metrics.get("source_label") or _default_src_labels.get(v_src, "Model Size Metrics"),
            "is_ram": v_is_ram,
            "file_name": vpax_metrics.get("file_name") or "",
            "imported_at": vpax_metrics.get("imported_at") or "",
            "total_size_bytes": v_mdl.get("total_size_bytes", 0),
            "total_size_mb": v_mdl.get("total_size_mb", 0.0),
            "data_size_bytes": v_mdl.get("data_size_bytes", 0),
            "dictionary_size_bytes": v_mdl.get("dictionary_size_bytes", 0),
            "hierarchy_size_bytes": v_mdl.get("hierarchy_size_bytes"),
            "hash_index_size_bytes": v_mdl.get("hash_index_size_bytes"),
            "max_table_rows": v_mdl.get("max_table_rows"),
            "ri_violations_count": ri_cnt,
            "ri_violation_relationships": ri_rels,
            "ram_savings_applicable": ram_savings_applicable,
            "reclaimable_ram_bytes": reclaimable_ram_bytes if ram_savings_applicable else None,
            "reclaimable_ram_mb": bytes_to_mb(reclaimable_ram_bytes) if ram_savings_applicable else None,
            "reclaimable_ram_pct": (
                round((reclaimable_ram_bytes / v_mdl["total_size_bytes"]) * 100.0, 1)
                if (ram_savings_applicable and (v_mdl.get("total_size_bytes") or 0) > 0)
                else None
            ),
            "top_tables": sorted(
                [
                    {
                        "table": t["name"],
                        "total_size_bytes": (t.get("vpax") or {}).get("total_size_bytes", 0),
                        "total_size_mb": (t.get("vpax") or {}).get("total_size_mb", 0.0),
                        "pct_of_model": (t.get("vpax") or {}).get("pct_of_model", 0.0),
                        "row_count": (t.get("vpax") or {}).get("row_count"),
                    }
                    for t in table_summaries
                    if t.get("vpax")
                ],
                key=lambda x: -int(x.get("total_size_bytes") or 0),
            )[:10],
        }
        if ri_cnt is not None and int(ri_cnt) > 0:
            rel_hint = ", ".join(f"{r['from_table']}[{r['from_column']}]->{r['to_table']}[{r['to_column']}]" for r in ri_rels[:3])
            findings.append(
                {
                    "severity": "warn",
                    "category": "vertipaq",
                    "title": f"{ri_cnt} Referential Integrity (RI) violation(s) detected in VertiPaq metrics",
                    "detail": (
                        "Missing dimension keys cause VertiPaq to inject Blank rows into visuals and filters"
                        + (f" ({rel_hint})." if rel_hint else ".")
                    ),
                }
            )

    # --- v1.3: Refresh Reliability & Upstream Dataflow Clash (text-only) ---
    refresh_telemetry = analyze_refresh_telemetry(
        model_meta.get("refresh_history") or ([refresh_info] if refresh_info and refresh_info.get("status") not in ("", "Local") else []),
        refresh_schedule=model_meta.get("refresh_schedule"),
        refresh_access=str(model_meta.get("refresh_access") or ""),
        upstream_dataflows=upstream_dataflows,
    )
    for clash_msg in refresh_telemetry.get("dataflow_clash_warnings") or []:
        findings.append(
            {
                "severity": "warn",
                "category": "refresh",
                "title": "Upstream Dataflow refresh overlap / timing clash",
                "detail": clash_msg,
            }
        )

    # --- v1.3: Unused-Audit Visibility Caveats (Paginated Reports, Downstream Composite Models, Excel/XMLA) ---
    all_ws_reps = list(workspace_reports or []) + list(enriched_reports)
    paginated_names = sorted(
        {
            str(r.get("name") or r.get("id") or "Paginated Report")
            for r in all_ws_reps
            if "paginated" in str(r.get("report_type") or "").lower()
        }
    )
    unused_audit_caveats: list[str] = [
        "Analyze in Excel, live Excel PivotTables, Paginated Reports (.rdl), external XMLA clients, and downstream composite models that connect to this model cannot be observed statically."
    ]
    if paginated_names:
        unused_audit_caveats.append(
            f"This workspace contains {len(paginated_names)} Paginated Report(s) ({', '.join(paginated_names[:5])}) whose internal .rdl field bindings are not inspected statically."
        )

    # --- v1.3: Focused 14-Rule Best Practice Analyzer (BPA) ---
    st_mode_low = (model_meta.get("target_storage_mode") or "").lower()
    is_partial_tmdl = bool(
        "pbix" in st_mode_low
        or "excel" in st_mode_low
        or model_meta.get("definition_source") == "pro_pbix_export"
    )
    pre_bpa_bad = sum(1 for f in findings if f.get("severity") == "bad")
    pre_bpa_warn = sum(1 for f in findings if f.get("severity") == "warn")
    bpa_result = run_bpa_rules(
        parsed,
        vpax_metrics=vpax_metrics if isinstance(vpax_metrics, dict) else None,
        is_partial_tmdl=is_partial_tmdl,
        existing_critical_count=pre_bpa_bad,
        existing_warn_count=pre_bpa_warn,
    )
    findings.extend(bpa_result["findings"])

    return {
        "dataset_id": model_meta.get("id", ""),
        "name": model_meta.get("name", "Model"),
        "workspace_id": model_meta.get("workspace_id", ""),
        "workspace": model_meta.get("workspace", "Local"),
        "owner": model_meta.get("configured_by", ""),
        "storage_mode": model_meta.get("target_storage_mode", "") or "Power BI Service",
        "created_date": model_meta.get("created_date", ""),
        "last_refresh": refresh_info,
        "refresh_telemetry": refresh_telemetry,
        "vpax": vpax_summary,
        "model_size_status": str(model_meta.get("model_size_status") or ""),
        "model_size_error": str(model_meta.get("model_size_error") or ""),
        "bpa": bpa_result,
        "unused_audit_caveats": unused_audit_caveats,
        "paginated_reports_in_workspace": paginated_names,
        "parameters": model_meta.get("parameters") or [],
        "gateways": model_meta.get("gateways") or [],
        "age_days": age_days,
        "reports": enriched_reports,
        "upstream_dataflows": upstream_dataflows,
        "fabric_items": list((fabric_items or {}).values()),
        "has_parsed_layouts": has_parsed_layouts,
        "workspace_users": workspace_users,
        "rls_bypass_principals": rls_bypass_principals,
        "custom_visuals": custom_visuals,
        "permissions": perms,
        "stats": {
            "tables": len(data_tables),
            "auto_date_tables": len(auto_dates),
            "import_tables": import_count,
            "directquery_tables": dq_count,
            "columns": columns_total,
            "used_columns": used_columns_count,
            "unused_columns": unused_columns_count,
            "measures": measures_total,
            "used_measures": len(transitively_used_measures) if has_parsed_layouts else measures_total,
            "unused_measures": unused_measures_count,
            "report_measures": total_report_measures,
            "broken_visuals": total_broken_visuals,
            "broken_reports": len(broken_report_targets),
            "broken_report_refs": total_broken_visuals,
            "broken_active_filters": total_broken_active_filters,
            "broken_report_dax": total_broken_report_dax,
            "leftover_report_refs": total_leftover_refs,
            "rls_bypass_count": len(rls_bypass_principals),
            "rls_bypass_breakdown": rls_bypass_breakdown,
            "hidden_hardcoded_filters": total_hidden_hardcoded_filters,
            "stale_bookmarks": total_stale_bookmarks,
            "implicit_measures": total_implicit_measures,
            "overloaded_pages": len(overloaded_pages),
            "custom_visuals": len(custom_visuals),
            "calc_columns": calc_cols_total,
            "relationships": len(parsed["relationships"]),
            "bidirectional_relationships": len(bi_rels),
            "high_risk_bidirectional_relationships": len(high_risk_bi_rels),
            "rls_roles": len(parsed["roles"]),
            "pq_steps": total_pq_steps,
            "merges": total_merges,
            "appends": total_appends,
            "native_queries": native_query_count,
            "bpa_p1_rules": bpa_result["p1_count"],
            "bpa_p2_rules": bpa_result["p2_count"],
            "bpa_verdict": bpa_result["verdict"],
            "vpax_size_mb": vpax_summary["total_size_mb"] if vpax_summary else None,
            "vpax_source": vpax_summary["source"] if vpax_summary else None,
            "reclaimable_ram_mb": vpax_summary["reclaimable_ram_mb"] if vpax_summary else None,
        },
        "source_types": sorted(all_source_types),
        "source_endpoints": source_endpoints,
        "table_summaries": table_summaries,
        "parsed": parsed,
        "lineage": lineage,
        "findings": findings,
    }


analyze_model = analyze_full_model

