"""
Microsoft Fabric PySpark / Spark SQL Notebook AST & Warehouse SQL DDL Lineage Extractor.

Pure Python stdlib (ast, json, re, pathlib) - zero external dependencies, never uses eval/exec.
Extracts table-level read/write lineage from:
- Fabric Git / REST API `notebook-content.py` / `notebook-content.sql` definitions
- Jupyter `.ipynb` notebooks (PySpark + `%%sql` / `%sql` magic cells)
- Fabric `.Warehouse` SQL DDL files (`CREATE TABLE`, `CREATE VIEW`, `CREATE PROCEDURE`)
- Local Fabric Git workspace folders (`*.Notebook`, `*.Lakehouse`, `*.Warehouse`, `*.SemanticModel`, `*.Report`)
"""

from __future__ import annotations

import ast
import bisect
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .security import mask_secrets

_SQL_KEYWORDS = {
    "select", "from", "where", "group", "order", "having", "limit", "union", "all",
    "intersect", "except", "values", "set", "as", "on", "using", "inner", "left",
    "right", "full", "outer", "cross", "join", "lateral", "view", "explode", "unnest",
    "dual", "table", "into", "overwrite", "insert", "merge", "update", "delete",
    "create", "replace", "temporary", "temp", "global", "if", "not", "exists", "drop",
    "with", "recursive", "case", "when", "then", "else", "end", "and", "or", "in",
    "between", "like", "is", "null", "true", "false", "distinct", "top", "percent",
    "pivot", "unpivot", "tablesample", "fetch", "next", "rows", "only", "offset",
    "qualify", "window", "partition", "by", "asc", "desc", "nulls", "first", "last",
    "delta", "parquet", "csv", "json", "orc", "avro", "text", "hive", "jdbc",
    "iceberg", "hudi", "libsvm", "binaryfile", "xml", "excel",
}

_SPARK_READ_METHODS = {"delta", "parquet", "csv", "json", "orc", "text", "load"}
_SPARK_WRITE_PATH_METHODS = {"save", "delta", "parquet", "csv", "json", "orc", "text"}
_SPARK_WRITETO_ACTIONS = {"create", "createOrReplace", "append", "overwrite", "overwritePartitions", "replace"}
_TEMP_VIEW_METHODS = {"createOrReplaceTempView", "createTempView", "createGlobalTempView", "createOrReplaceGlobalTempView"}
_DELTA_WRITE_METHODS = {"merge", "update", "updateExpr", "delete"}

_SQL_IDENT_PART = r'(?:`[^`]+`|"[^"]+"|\[[^\]]+\]|[A-Za-z_][A-Za-z0-9_$]*)'
_SQL_OBJ_RE = rf"{_SQL_IDENT_PART}(?:\s*\.\s*{_SQL_IDENT_PART}){{0,3}}"

_CREATE_TBL_VIEW_RE = re.compile(
    rf"(?is)\bCREATE\s+(?:OR\s+(?:REPLACE|ALTER)\s+)?(?:(GLOBAL)\s+)?(?:(TEMP|TEMPORARY)\s+)?(TABLE|VIEW)\s+(?:IF\s+NOT\s+EXISTS\s+)?({_SQL_OBJ_RE})"
)
_INSERT_RE = re.compile(
    rf"(?is)\bINSERT\s+(?:INTO|OVERWRITE)\s+(?:TABLE\s+)?({_SQL_OBJ_RE})"
)
_MERGE_RE = re.compile(
    rf"(?is)\bMERGE\s+(?:INTO\s+)?({_SQL_OBJ_RE})"
)
_DROP_TBL_RE = re.compile(
    rf"(?is)\bDROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?({_SQL_OBJ_RE})"
)
_CREATE_PROC_RE = re.compile(
    rf"(?is)\bCREATE\s+(?:OR\s+(?:REPLACE|ALTER)\s+)?PROC(?:EDURE)?\s+({_SQL_OBJ_RE})"
)
_FROM_JOIN_USING_RE = re.compile(
    rf"(?is)\b(FROM|JOIN|USING)\s+(?!\()({_SQL_OBJ_RE})"
)
_FUNC_NAME_END_RE = re.compile(
    r"(?is)\b(?:EXTRACT|TRIM|SUBSTRING|OVERLAY|POSITION)$"
)
_DELETE_END_RE = re.compile(r"(?is)\bDELETE$")
_CREATE_TABLE_HEAD_RE = re.compile(
    r"(?is)\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:GLOBAL\s+)?(?:TEMP|TEMPORARY)\s+)?TABLE\b"
)
_MERGE_KW_RE = re.compile(r"(?is)\bMERGE\b")

_ABFSS_LAKEHOUSE_RE = re.compile(
    r"(?i)(?:abfss?|wasbs?|https?)://[^/]+/(?:[^/]+/)*?([^/]+?)\.(?:Lakehouse|Warehouse)/(Tables|Files)/(.+?)(?:[?#].*)?$"
)
_REL_TABLES_RE = re.compile(r"(?i)^(?:\./|/)?Tables/(.+?)/?$")
_REL_FILES_RE = re.compile(r"(?i)^(?:\./|/)?Files/(.+?)/?$")
_SKIP_SCAN_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".idea", ".vscode"}


def _unquote_ident(part: str) -> str:
    p = (part or "").strip()
    if len(p) >= 2 and ((p[0] == "`" and p[-1] == "`") or (p[0] == '"' and p[-1] == '"') or (p[0] == "[" and p[-1] == "]")):
        return p[1:-1].strip()
    return p


def _normalize_table_ref(raw: str, default_lakehouse: str = "") -> dict[str, str]:
    """Normalize a Spark table identifier or OneLake/Tables/Files path into a structured reference."""
    raw_clean = (raw or "").strip().strip("'\"")
    if not raw_clean:
        return {"raw": "", "lakehouse": "", "schema": "", "table": "", "qualified": ""}

    lh = ""
    schema = ""
    table = ""

    m_abfss = _ABFSS_LAKEHOUSE_RE.match(raw_clean)
    if m_abfss:
        lh = m_abfss.group(1).strip()
        area = m_abfss.group(2).strip()
        tail = m_abfss.group(3).strip().strip("/")
        if area.lower() == "tables":
            segs = [s for s in tail.split("/") if s]
            if len(segs) >= 2:
                schema, table = segs[-2], segs[-1]
            elif segs:
                table = segs[0]
        else:
            table = f"Files/{tail}"
    elif _REL_TABLES_RE.match(raw_clean):
        tail = _REL_TABLES_RE.match(raw_clean).group(1).strip().strip("/")  # type: ignore[union-attr]
        segs = [s for s in tail.split("/") if s]
        lh = default_lakehouse
        if len(segs) >= 2:
            schema, table = segs[-2], segs[-1]
        elif segs:
            table = segs[0]
    elif _REL_FILES_RE.match(raw_clean):
        tail = _REL_FILES_RE.match(raw_clean).group(1).strip().strip("/")  # type: ignore[union-attr]
        lh = default_lakehouse
        table = f"Files/{tail}"
    elif "://" in raw_clean or "/" in raw_clean:
        # Generic path (e.g. abfss://container@acct/path/to/table)
        cleaned_path = raw_clean.split("?", 1)[0].rstrip("/")
        if "/Tables/" in cleaned_path or "/tables/" in cleaned_path:
            idx = cleaned_path.lower().find("/tables/")
            tail = cleaned_path[idx + len("/tables/"):].strip("/")
            segs = [s for s in tail.split("/") if s]
            lh = default_lakehouse
            if len(segs) >= 2:
                schema, table = segs[-2], segs[-1]
            elif segs:
                table = segs[0]
        else:
            lh = default_lakehouse
            table = cleaned_path.rsplit("/", 1)[-1] or cleaned_path
    else:
        parts = [_unquote_ident(p) for p in re.split(r"\s*\.\s*", raw_clean) if p.strip()]
        if len(parts) >= 3:
            lh, schema, table = parts[-3], parts[-2], parts[-1]
        elif len(parts) == 2:
            if parts[0].lower() in ("dbo", "default") and default_lakehouse:
                lh, schema, table = default_lakehouse, parts[0], parts[1]
            else:
                lh, schema, table = parts[0], "", parts[1]
        elif len(parts) == 1:
            lh, schema, table = default_lakehouse, "", parts[0]

    qual_parts = [x for x in (lh, schema, table) if x]
    qualified = ".".join(qual_parts)
    return {
        "raw": raw_clean,
        "lakehouse": lh,
        "schema": schema,
        "table": table,
        "qualified": qualified,
    }


def _dedupe_refs(refs: list[dict[str, str]]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for r in refs:
        q = (r.get("qualified") or r.get("table") or "").strip().lower()
        if not q or q in seen:
            continue
        seen.add(q)
        out.append(r)
    return out


# ---------------------------------------------------------------------------
# CTE-Aware Spark SQL & Warehouse SQL Parser
# ---------------------------------------------------------------------------
def _strip_sql_comments_and_strings(sql: str) -> str:
    """Single-pass SQL cleaner: replaces comments with spaces and single-quoted literals with ''."""
    out: list[str] = []
    n = len(sql)
    i = 0
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""
        # Line comment --
        if ch == "-" and nxt == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            out.append(" ")
            continue
        # Block comment /* ... */
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (sql[i] == "*" and sql[i + 1] == "/"):
                i += 1
            i = min(n, i + 2)
            out.append(" ")
            continue
        # Single-quoted string literal '...'
        if ch == "'":
            i += 1
            while i < n:
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    break
                if sql[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                i += 1
            out.append("''")
            continue
        # Preserve identifier quotes (`...`, "...", [...]) verbatim
        if ch in ("`", '"', "["):
            end_ch = "]" if ch == "[" else ch
            start = i
            i += 1
            while i < n and sql[i] != end_ch:
                i += 1
            if i < n:
                i += 1
            out.append(sql[start:i])
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _extract_cte_names(cleaned_sql: str) -> set[str]:
    """Extract all CTE names declared in `WITH [RECURSIVE] cte1 AS (...), cte2 AS (...)`."""
    ctes: set[str] = set()
    n = len(cleaned_sql)
    ident_pat = re.compile(rf"\s*({_SQL_IDENT_PART})\s*(?:\([^)]*\))?\s*AS\s*\(", re.IGNORECASE)
    for m_with in re.finditer(r"(?i)\bWITH\b(?:\s+RECURSIVE\b)?", cleaned_sql):
        pos = m_with.end()
        while pos < n:
            m_cte = ident_pat.match(cleaned_sql, pos)
            if not m_cte:
                break
            cte_name = _unquote_ident(m_cte.group(1)).lower()
            if cte_name and cte_name not in _SQL_KEYWORDS:
                ctes.add(cte_name)
            # Walk balanced parentheses of the CTE body
            depth = 1
            cur = m_cte.end()
            while cur < n and depth > 0:
                if cleaned_sql[cur] == "(":
                    depth += 1
                elif cleaned_sql[cur] == ")":
                    depth -= 1
                cur += 1
            pos = cur
            while pos < n and cleaned_sql[pos].isspace():
                pos += 1
            if pos < n and cleaned_sql[pos] == ",":
                pos += 1
                continue
            break
    return ctes


def _split_sql_statements(cleaned_sql: str) -> list[str]:
    stmts: list[str] = []
    cur: list[str] = []
    depth = 0
    for ch in cleaned_sql:
        if ch == "(":
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
        if ch == ";" and depth == 0:
            s = "".join(cur).strip()
            if s:
                stmts.append(s)
            cur = []
        else:
            cur.append(ch)
    tail = "".join(cur).strip()
    if tail:
        stmts.append(tail)
    return stmts


def parse_spark_sql_lineage(sql: str, default_lakehouse: str = "") -> dict[str, Any]:
    """Parse Spark SQL / T-SQL text for CTE-aware reads, writes, and temp views."""
    raw_sql = sql or ""
    cleaned = _strip_sql_comments_and_strings(raw_sql)
    all_ctes: set[str] = set()
    temp_views: set[str] = set()
    reads: list[dict[str, str]] = []
    writes: list[dict[str, str]] = []

    for stmt in _split_sql_statements(cleaned):
        ctes = _extract_cte_names(stmt)
        all_ctes |= ctes

        # Writes
        for m in _CREATE_TBL_VIEW_RE.finditer(stmt):
            is_temp = bool(m.group(1) or m.group(2))
            obj = m.group(4).strip()
            ref = _normalize_table_ref(obj, default_lakehouse)
            if not ref["table"] or ref["table"].lower() in _SQL_KEYWORDS:
                continue
            if is_temp:
                temp_views.add(ref["table"].lower())
            else:
                writes.append(ref)

        for m in _INSERT_RE.finditer(stmt):
            ref = _normalize_table_ref(m.group(1), default_lakehouse)
            if ref["table"] and ref["table"].lower() not in _SQL_KEYWORDS:
                writes.append(ref)

        for m in _MERGE_RE.finditer(stmt):
            ref = _normalize_table_ref(m.group(1), default_lakehouse)
            if ref["table"] and ref["table"].lower() not in _SQL_KEYWORDS:
                writes.append(ref)

        for m in _DROP_TBL_RE.finditer(stmt):
            ref = _normalize_table_ref(m.group(1), default_lakehouse)
            if ref["table"] and ref["table"].lower() not in _SQL_KEYWORDS:
                writes.append(ref)

        # Reads (FROM / JOIN / USING) - single-pass O(n) guards without prefix slicing
        create_ends = [cm.end() for cm in _CREATE_TABLE_HEAD_RE.finditer(stmt)]
        merge_m = _MERGE_KW_RE.search(stmt)
        first_merge_end = merge_m.end() if merge_m else len(stmt) + 1
        semi_positions = [idx for idx, ch in enumerate(stmt) if ch == ";"]

        cursor = 0
        last_lp = -1
        last_rp = -1
        last_non_ws = -1
        lp_word_end = -1

        for m in _FROM_JOIN_USING_RE.finditer(stmt):
            kw = m.group(1).upper()
            obj = m.group(2).strip()
            pos = m.start()

            while cursor < pos:
                ch = stmt[cursor]
                if ch == "(":
                    last_lp = cursor
                    lp_word_end = last_non_ws
                elif ch == ")":
                    last_rp = cursor
                if not ch.isspace():
                    last_non_ws = cursor
                cursor += 1

            if kw == "FROM":
                if last_lp > last_rp and lp_word_end >= 0:
                    if _FUNC_NAME_END_RE.search(stmt[max(0, lp_word_end - 16) : lp_word_end + 1]):
                        continue
                if pos > 0 and stmt[pos - 1].isspace() and last_non_ws >= 0:
                    if _DELETE_END_RE.search(stmt[max(0, last_non_ws - 12) : last_non_ws + 1]):
                        continue
            elif kw == "USING":
                # In CREATE TABLE foo USING DELTA ..., USING specifies storage format, not a source table.
                if first_merge_end > pos and create_ends:
                    si = bisect.bisect_left(semi_positions, pos)
                    last_semi = semi_positions[si - 1] if si > 0 else -1
                    ci = bisect.bisect_right(create_ends, pos)
                    if ci > 0 and create_ends[ci - 1] > last_semi:
                        continue
                if obj.lower() in _SQL_KEYWORDS:
                    continue

            parts = [_unquote_ident(p) for p in re.split(r"\s*\.\s*", obj) if p.strip()]
            if not parts:
                continue
            if len(parts) == 1:
                low_name = parts[0].lower()
                if low_name in _SQL_KEYWORDS or low_name in ctes or low_name in temp_views:
                    continue
            elif parts[-1].lower() in _SQL_KEYWORDS:
                continue

            ref = _normalize_table_ref(obj, default_lakehouse)
            if ref["table"]:
                reads.append(ref)

    return {
        "reads": _dedupe_refs(reads),
        "writes": _dedupe_refs(writes),
        "ctes": sorted(all_ctes),
        "temp_views": sorted(temp_views),
        "sql": mask_secrets(raw_sql),
    }


# ---------------------------------------------------------------------------
# PySpark AST Extractor (per Python cell, never uses eval/exec)
# ---------------------------------------------------------------------------
def _eval_str_expr(node: ast.AST | None, env: dict[str, str]) -> str | None:
    """Safely resolve string literals, local variables, f-strings, `+` concat, and `.format()`."""
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return env.get(node.id)
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for val in node.values:
            if isinstance(val, ast.Constant) and isinstance(val.value, str):
                parts.append(val.value)
            elif isinstance(val, ast.FormattedValue):
                resolved = _eval_str_expr(val.value, env)
                if resolved is None:
                    return None
                parts.append(resolved)
            else:
                return None
        return "".join(parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _eval_str_expr(node.left, env)
        right = _eval_str_expr(node.right, env)
        if left is not None and right is not None:
            return left + right
        return None
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format":
        tmpl = _eval_str_expr(node.func.value, env)
        if tmpl is None:
            return None
        pos_args: list[str] = []
        for a in node.args:
            v = _eval_str_expr(a, env)
            if v is None:
                return None
            pos_args.append(v)
        kw_args: dict[str, str] = {}
        for kw in node.keywords:
            if kw.arg:
                v = _eval_str_expr(kw.value, env)
                if v is None:
                    return None
                kw_args[kw.arg] = v
        try:
            return tmpl.format(*pos_args, **kw_args)
        except Exception:
            return None
    return None


def _get_arg(call: ast.Call, pos: int, kw_names: tuple[str, ...], env: dict[str, str]) -> str | None:
    if len(call.args) > pos:
        val = _eval_str_expr(call.args[pos], env)
        if val is not None:
            return val
    for kw in call.keywords:
        if kw.arg in kw_names:
            val = _eval_str_expr(kw.value, env)
            if val is not None:
                return val
    return None


def _unwind_chain(node: ast.AST) -> tuple[ast.AST, list[tuple[str, ast.Call | None]]]:
    """Unwind `a.b(1).c.d(2)` into `(Name('a'), [('b', Call), ('c', None), ('d', Call)])`."""
    steps: list[tuple[str, ast.Call | None]] = []
    cur = node
    while True:
        if isinstance(cur, ast.Call) and isinstance(cur.func, ast.Attribute):
            steps.append((cur.func.attr, cur))
            cur = cur.func.value
        elif isinstance(cur, ast.Attribute):
            steps.append((cur.attr, None))
            cur = cur.value
        else:
            break
    steps.reverse()
    return cur, steps


def _extract_pyspark_cell(
    code: str,
    default_lakehouse: str,
    shared_env: dict[str, str],
    shared_delta_vars: dict[str, str],
) -> dict[str, Any]:
    """Parse a single PySpark cell via `ast.parse` and extract reads, writes, SQL, and temp views."""
    reads: list[dict[str, str]] = []
    writes: list[dict[str, str]] = []
    temp_views: set[str] = set()
    sql_statements: list[str] = []

    # Strip IPython line magics (%pip, !ls, etc.) so ast.parse succeeds on Fabric cells
    cleaned_lines = []
    for ln in (code or "").splitlines():
        stripped = ln.lstrip()
        if stripped.startswith(("%", "!")):
            cleaned_lines.append("")
        else:
            cleaned_lines.append(ln)
    py_source = "\n".join(cleaned_lines)

    try:
        tree = ast.parse(py_source)
    except SyntaxError:
        # Safe regex fallback when a cell has non-Python syntax
        for m in re.finditer(r"""spark(?:\.read)?\.table\(\s*['"]([^'"]+)['"]\s*\)""", code or ""):
            reads.append(_normalize_table_ref(m.group(1), default_lakehouse))
        for m in re.finditer(r"""\.saveAsTable\(\s*['"]([^'"]+)['"]\s*\)""", code or ""):
            writes.append(_normalize_table_ref(m.group(1), default_lakehouse))
        return {
            "reads": _dedupe_refs(reads),
            "writes": _dedupe_refs(writes),
            "temp_views": temp_views,
            "sql_statements": sql_statements,
        }

    # Track calls that are already handled as part of a larger outer chain
    delta_merge_inner_ids: set[int] = set()
    delta_for_calls: list[tuple[int, str]] = []  # (call_id, target_str)
    delta_vars_written: set[str] = set()
    delta_var_targets: list[tuple[str, str]] = []

    def _visit_expr(expr: ast.AST) -> None:
        if isinstance(expr, ast.Call):
            root, chain = _unwind_chain(expr)
            attrs = [name for name, _ in chain]
            root_name = root.id if isinstance(root, ast.Name) else ""

            # 1. spark.sql(sql_str)
            if root_name in ("spark", "sqlContext") and attrs == ["sql"]:
                sql_str = _get_arg(expr, 0, ("sqlQuery", "query", "sql"), shared_env)
                if sql_str:
                    sql_res = parse_spark_sql_lineage(sql_str, default_lakehouse)
                    reads.extend(sql_res["reads"])
                    writes.extend(sql_res["writes"])
                    temp_views.update(sql_res["temp_views"])
                    sql_statements.append(sql_res["sql"])

            # 2. spark.table(x) / spark.read...table(x)
            if root_name in ("spark", "sqlContext") and attrs and attrs[-1] == "table":
                if len(attrs) == 1 or "read" in attrs or "readStream" in attrs:
                    tbl = _get_arg(expr, 0, ("tableName", "name"), shared_env)
                    if tbl:
                        reads.append(_normalize_table_ref(tbl, default_lakehouse))

            # 3. spark.read.format(...).load(path) / spark.read.delta/parquet/csv/json(path)
            if root_name in ("spark", "sqlContext") and ("read" in attrs or "readStream" in attrs):
                last_attr, last_call = chain[-1]
                if last_call is not None and last_attr in _SPARK_READ_METHODS:
                    path_val = _get_arg(last_call, 0, ("path", "paths"), shared_env)
                    if path_val:
                        reads.append(_normalize_table_ref(path_val, default_lakehouse))

            # 4. DeltaTable.forName(spark, name) / DeltaTable.forPath(spark, path)
            if root_name == "DeltaTable" and attrs:
                first_attr, first_call = chain[0]
                if first_attr in ("forName", "forPath") and first_call is not None:
                    arg_idx = 1 if len(first_call.args) >= 2 else 0
                    kw_names = ("tableOrViewName", "name", "path")
                    target = _get_arg(first_call, arg_idx, kw_names, shared_env)
                    if target:
                        if any(a in _DELTA_WRITE_METHODS for a in attrs[1:]):
                            writes.append(_normalize_table_ref(target, default_lakehouse))
                            delta_merge_inner_ids.add(id(first_call))
                        elif len(attrs) == 1:
                            delta_for_calls.append((id(first_call), target))
                        else:
                            # e.g. DeltaTable.forName(spark, "x").toDF()
                            reads.append(_normalize_table_ref(target, default_lakehouse))
                            delta_merge_inner_ids.add(id(first_call))

            # 5. Variable-based DeltaTable merge/update/delete: dt.alias("t").merge(...)
            if root_name and root_name in shared_delta_vars and any(a in _DELTA_WRITE_METHODS for a in attrs):
                writes.append(_normalize_table_ref(shared_delta_vars[root_name], default_lakehouse))
                delta_vars_written.add(root_name)

            # 6. df.write...saveAsTable(name) / insertInto(name) / save(path) / delta(path)
            if attrs:
                last_attr, last_call = chain[-1]
                if last_call is not None and last_attr == "saveAsTable":
                    tbl = _get_arg(last_call, 0, ("name", "tableName"), shared_env)
                    if tbl:
                        writes.append(_normalize_table_ref(tbl, default_lakehouse))
                elif last_call is not None and last_attr == "insertInto":
                    tbl = _get_arg(last_call, 0, ("tableName", "name"), shared_env)
                    if tbl:
                        writes.append(_normalize_table_ref(tbl, default_lakehouse))
                elif last_call is not None and last_attr in _SPARK_WRITE_PATH_METHODS and ("write" in attrs or "writeStream" in attrs):
                    path_val = _get_arg(last_call, 0, ("path",), shared_env)
                    if path_val:
                        writes.append(_normalize_table_ref(path_val, default_lakehouse))
                elif last_call is not None and last_attr in _TEMP_VIEW_METHODS:
                    vname = _get_arg(last_call, 0, ("name",), shared_env)
                    if vname:
                        temp_views.add(vname.strip().lower())

            # 7. df.writeTo(name).createOrReplace() / .append() / .create() / .overwrite(...)
            if "writeTo" in attrs:
                wt_idx = attrs.index("writeTo")
                wt_call = chain[wt_idx][1]
                if wt_call is not None and (wt_idx == len(attrs) - 1 or any(a in _SPARK_WRITETO_ACTIONS for a in attrs[wt_idx + 1:])):
                    tbl = _get_arg(wt_call, 0, ("table", "name"), shared_env)
                    if tbl:
                        writes.append(_normalize_table_ref(tbl, default_lakehouse))

        # Recurse into child nodes (except skipping already-processed inner DeltaTable calls via ID)
        for child in ast.iter_child_nodes(expr):
            _visit_expr(child)

    def _visit_stmt(stmt: ast.stmt) -> None:
        # Track simple string assignments and DeltaTable variable assignments first
        if isinstance(stmt, ast.Assign):
            val_str = _eval_str_expr(stmt.value, shared_env)
            if val_str is not None:
                for tgt in stmt.targets:
                    if isinstance(tgt, ast.Name):
                        shared_env[tgt.id] = val_str
            # Track dt = DeltaTable.forName(spark, "...")
            if isinstance(stmt.value, ast.Call):
                r_node, r_chain = _unwind_chain(stmt.value)
                if isinstance(r_node, ast.Name) and r_node.id == "DeltaTable" and len(r_chain) == 1:
                    f_attr, f_call = r_chain[0]
                    if f_attr in ("forName", "forPath") and f_call is not None:
                        arg_idx = 1 if len(f_call.args) >= 2 else 0
                        target = _get_arg(f_call, arg_idx, ("tableOrViewName", "name", "path"), shared_env)
                        if target:
                            delta_merge_inner_ids.add(id(f_call))
                            for tgt in stmt.targets:
                                if isinstance(tgt, ast.Name):
                                    shared_delta_vars[tgt.id] = target
                                    delta_var_targets.append((tgt.id, target))
            _visit_expr(stmt.value)
            return

        if isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
            val_str = _eval_str_expr(stmt.value, shared_env)
            if val_str is not None and isinstance(stmt.target, ast.Name):
                shared_env[stmt.target.id] = val_str
            _visit_expr(stmt.value)
            return

        # Recurse cleanly through compound statements in execution order
        for field_name in ("body", "orelse", "finalbody"):
            sub = getattr(stmt, field_name, None)
            if isinstance(sub, list):
                for s in sub:
                    if isinstance(s, ast.stmt):
                        _visit_stmt(s)
        if hasattr(stmt, "handlers"):
            for h in getattr(stmt, "handlers", []):
                for s in getattr(h, "body", []):
                    _visit_stmt(s)
        if not any(hasattr(stmt, f) for f in ("body", "orelse", "finalbody", "handlers")):
            _visit_expr(stmt)

    for top_stmt in tree.body:
        _visit_stmt(top_stmt)

    # Record standalone DeltaTable.forName/forPath calls that were NOT merge targets as reads
    for call_id, target in delta_for_calls:
        if call_id not in delta_merge_inner_ids:
            reads.append(_normalize_table_ref(target, default_lakehouse))
    for var_name, target in delta_var_targets:
        if var_name not in delta_vars_written:
            reads.append(_normalize_table_ref(target, default_lakehouse))

    return {
        "reads": _dedupe_refs(reads),
        "writes": _dedupe_refs(writes),
        "temp_views": temp_views,
        "sql_statements": sql_statements,
    }


# ---------------------------------------------------------------------------
# Fabric Notebook Parser (`notebook-content.py`, `.sql`, `.ipynb`)
# ---------------------------------------------------------------------------
def _extract_fabric_meta_blocks(text: str) -> list[dict[str, Any]]:
    """Parse `# META { ... }` or `-- META { ... }` JSON blocks from Fabric notebook source."""
    blocks: list[dict[str, Any]] = []
    cur: list[str] = []
    meta_re = re.compile(r"^\s*(?:#|--)\s*META(?:\s(.*)|$)")
    for line in (text or "").splitlines():
        m = meta_re.match(line)
        if m:
            cur.append(m.group(1) or "")
        else:
            if cur:
                raw = "\n".join(cur).strip()
                if raw.startswith("{"):
                    try:
                        obj = json.loads(raw)
                        if isinstance(obj, dict):
                            blocks.append(obj)
                    except ValueError:
                        pass
                cur = []
    if cur:
        raw = "\n".join(cur).strip()
        if raw.startswith("{"):
            try:
                obj = json.loads(raw)
                if isinstance(obj, dict):
                    blocks.append(obj)
            except ValueError:
                pass
    return blocks


def _extract_lakehouse_deps(meta_obj: dict[str, Any]) -> tuple[str, str, list[str]]:
    """Return `(default_lakehouse_name, default_lakehouse_id, known_lakehouse_ids)` from metadata."""
    deps = meta_obj.get("dependencies") or {}
    lh = deps.get("lakehouse") or {}
    lh_id = str(lh.get("default_lakehouse") or "")
    lh_name = str(lh.get("default_lakehouse_name") or "")
    known: list[str] = []
    for item in lh.get("known_lakehouses") or []:
        if isinstance(item, dict) and item.get("id"):
            known.append(str(item["id"]))
        elif isinstance(item, str) and item:
            known.append(item)
    return lh_name, lh_id, known


def _parse_ipynb_notebook(ipynb: dict[str, Any], notebook_name: str = "") -> dict[str, Any]:
    meta = ipynb.get("metadata") or {}
    default_lh, default_lh_id, known_lh = _extract_lakehouse_deps(meta)
    lang_info = (meta.get("language_info") or {}).get("name") or (meta.get("kernelspec") or {}).get("language") or "pyspark"
    language = "sql" if str(lang_info).lower() in ("sql", "sparksql", "tsql") else "pyspark"

    reads: list[dict[str, str]] = []
    writes: list[dict[str, str]] = []
    temp_views: set[str] = set()
    sql_statements: list[str] = []
    preview_chunks: list[str] = []
    shared_env: dict[str, str] = {}
    shared_delta_vars: dict[str, str] = {}

    cells = ipynb.get("cells") or []
    code_cells = 0
    for cell in cells:
        if not isinstance(cell, dict) or cell.get("cell_type") != "code":
            continue
        src_raw = cell.get("source") or ""
        src = "".join(src_raw) if isinstance(src_raw, list) else str(src_raw)
        if not src.strip():
            continue
        code_cells += 1
        lines = src.splitlines()
        first_idx = next((i for i, l in enumerate(lines) if l.strip()), 0)
        first_line = lines[first_idx].strip().lower()

        if first_line.startswith(("%%md", "%md")):
            continue
        if first_line.startswith(("%%sql", "%sql")) or language == "sql":
            sql_body = "\n".join(lines[first_idx + 1 :]) if first_line.startswith(("%%sql", "%sql")) else src
            res = parse_spark_sql_lineage(sql_body, default_lh)
            reads.extend(res["reads"])
            writes.extend(res["writes"])
            temp_views.update(res["temp_views"])
            if sql_body.strip():
                sql_statements.append(res["sql"])
                preview_chunks.append("%%sql\n" + sql_body.strip())
        else:
            py_body = "\n".join(lines[first_idx + 1 :]) if first_line.startswith(("%%pyspark", "%pyspark", "%%python")) else src
            res = _extract_pyspark_cell(py_body, default_lh, shared_env, shared_delta_vars)
            reads.extend(res["reads"])
            writes.extend(res["writes"])
            temp_views.update(res["temp_views"])
            sql_statements.extend(res["sql_statements"])
            if py_body.strip():
                preview_chunks.append(py_body.strip())

    # Exclude notebook-local temp views from physical reads
    filtered_reads = [
        r
        for r in reads
        if not (
            "." not in (r.get("raw") or "")
            and "/" not in (r.get("raw") or "")
            and r["table"].lower() in temp_views
        )
    ]
    preview = "\n\n# -----\n\n".join(preview_chunks)[:12000]
    return {
        "name": notebook_name or "Notebook",
        "language": language,
        "default_lakehouse": default_lh,
        "default_lakehouse_id": default_lh_id,
        "known_lakehouses": known_lh,
        "cell_count": code_cells,
        "reads": _dedupe_refs(filtered_reads),
        "writes": _dedupe_refs(writes),
        "temp_views": sorted(temp_views),
        "sql_statements": sql_statements,
        "code_preview": mask_secrets(preview),
    }


def _parse_fabric_source_notebook(text: str, notebook_name: str = "", default_lang: str = "pyspark") -> dict[str, Any]:
    meta_blocks = _extract_fabric_meta_blocks(text)
    default_lh = ""
    default_lh_id = ""
    known_lh: list[str] = []
    language = default_lang

    for mb in meta_blocks:
        lh_name, lh_id, known = _extract_lakehouse_deps(mb)
        if lh_name and not default_lh:
            default_lh = lh_name
        if lh_id and not default_lh_id:
            default_lh_id = lh_id
        for k in known:
            if k not in known_lh:
                known_lh.append(k)
        kinfo = mb.get("kernel_info") or {}
        kname = str(kinfo.get("name") or "").lower()
        if "sql" in kname and "pyspark" not in kname:
            language = "sql"
        elif "pyspark" in kname or "python" in kname:
            language = "pyspark"

    # Split into cells on `# CELL *****` or `# MARKDOWN *****` or `-- CELL *****`
    cell_sep_re = re.compile(r"(?m)^\s*(?:#|--)\s*(CELL|MARKDOWN)\s*\*+.*$")
    markers = list(cell_sep_re.finditer(text or ""))
    raw_cells: list[tuple[str, str]] = []
    if markers:
        for idx, m in enumerate(markers):
            ctype = m.group(1).upper()
            start = m.end()
            end = markers[idx + 1].start() if idx + 1 < len(markers) else len(text)
            raw_cells.append((ctype, text[start:end]))
    else:
        raw_cells.append(("CELL", text or ""))

    reads: list[dict[str, str]] = []
    writes: list[dict[str, str]] = []
    temp_views: set[str] = set()
    sql_statements: list[str] = []
    preview_chunks: list[str] = []
    shared_env: dict[str, str] = {}
    shared_delta_vars: dict[str, str] = {}
    cell_count = 0

    magic_re = re.compile(r"^\s*(?:#|--)\s*MAGIC(?:\s(.*)|$)")
    meta_line_re = re.compile(r"^\s*(?:#|--)\s*(?:META(?:\s|$)|METADATA\s*\*+).*$")

    for ctype, body in raw_cells:
        if ctype == "MARKDOWN":
            continue
        cell_metas = _extract_fabric_meta_blocks(body)
        cell_lang = ""
        for cm in cell_metas:
            if cm.get("language"):
                cell_lang = str(cm["language"]).lower()

        code_lines: list[str] = []
        magic_lines: list[str] = []
        for ln in body.splitlines():
            if meta_line_re.match(ln):
                continue
            m_mag = magic_re.match(ln)
            if m_mag:
                magic_lines.append(m_mag.group(1) or "")
            else:
                code_lines.append(ln)

        if magic_lines:
            first_m = next((l.strip().lower() for l in magic_lines if l.strip()), "")
            if first_m.startswith(("%%md", "%md")):
                continue
            if first_m.startswith(("%%sql", "%sql")) or cell_lang == "sql":
                sql_lines = [l for l in magic_lines if not l.strip().lower().startswith(("%%sql", "%sql"))]
                sql_body = "\n".join(sql_lines).strip()
                if sql_body:
                    cell_count += 1
                    res = parse_spark_sql_lineage(sql_body, default_lh)
                    reads.extend(res["reads"])
                    writes.extend(res["writes"])
                    temp_views.update(res["temp_views"])
                    sql_statements.append(res["sql"])
                    preview_chunks.append("%%sql\n" + sql_body)
                continue
            # %%pyspark or mixed magic + code
            unwrapped = [l for l in magic_lines if not l.strip().lower().startswith(("%%pyspark", "%pyspark", "%%python"))]
            code_lines = unwrapped + code_lines

        cell_code = "\n".join(code_lines).strip()
        if not cell_code:
            continue
        # Remove top Fabric header comment if single-cell file without CELL markers
        cell_code_no_hdr = re.sub(r"(?m)^\s*#\s*Fabric notebook source\s*$", "", cell_code).strip()
        if not cell_code_no_hdr:
            continue

        cell_count += 1
        first_line = cell_code_no_hdr.splitlines()[0].strip().lower()
        if cell_lang == "sql" or language == "sql" or first_line.startswith(("%%sql", "%sql")):
            sql_body = (
                "\n".join(cell_code_no_hdr.splitlines()[1:]).strip()
                if first_line.startswith(("%%sql", "%sql"))
                else cell_code_no_hdr
            )
            res = parse_spark_sql_lineage(sql_body, default_lh)
            reads.extend(res["reads"])
            writes.extend(res["writes"])
            temp_views.update(res["temp_views"])
            sql_statements.append(res["sql"])
            preview_chunks.append("%%sql\n" + sql_body)
        else:
            res = _extract_pyspark_cell(cell_code_no_hdr, default_lh, shared_env, shared_delta_vars)
            reads.extend(res["reads"])
            writes.extend(res["writes"])
            temp_views.update(res["temp_views"])
            sql_statements.extend(res["sql_statements"])
            preview_chunks.append(cell_code_no_hdr)

    filtered_reads = [
        r
        for r in reads
        if not (
            "." not in (r.get("raw") or "")
            and "/" not in (r.get("raw") or "")
            and r["table"].lower() in temp_views
        )
    ]
    preview = "\n\n# -----\n\n".join(preview_chunks)[:12000]
    return {
        "name": notebook_name or "Notebook",
        "language": language,
        "default_lakehouse": default_lh,
        "default_lakehouse_id": default_lh_id,
        "known_lakehouses": known_lh,
        "cell_count": cell_count,
        "reads": _dedupe_refs(filtered_reads),
        "writes": _dedupe_refs(writes),
        "temp_views": sorted(temp_views),
        "sql_statements": sql_statements,
        "code_preview": mask_secrets(preview),
    }


def parse_notebook_content(files_or_text: dict[str, str] | str, notebook_name: str = "") -> dict[str, Any]:
    """Parse a Fabric notebook (dict of definition parts or raw text/ipynb JSON) into structured lineage."""
    name = notebook_name or ""
    raw_text = ""
    default_lang = "pyspark"

    if isinstance(files_or_text, dict):
        # Extract displayName from .platform if available
        for k, v in files_or_text.items():
            if k.lower().endswith(".platform") and not name:
                try:
                    plat = json.loads(v)
                    name = (plat.get("metadata") or {}).get("displayName") or name
                except ValueError:
                    pass
        # Prefer .ipynb, then notebook-content.py, then .sql, then any .py/.sql
        ordered_keys = sorted(files_or_text.keys(), key=lambda p: p.lower())
        chosen_key = ""
        for pred in (
            lambda p: p.lower().endswith(".ipynb"),
            lambda p: p.lower().endswith("notebook-content.py"),
            lambda p: p.lower().endswith("notebook-content.sql"),
            lambda p: p.lower().endswith(".py"),
            lambda p: p.lower().endswith(".sql"),
        ):
            chosen_key = next((k for k in ordered_keys if pred(k)), "")
            if chosen_key:
                break
        if not chosen_key:
            return {
                "name": name or "Notebook",
                "language": "pyspark",
                "default_lakehouse": "",
                "default_lakehouse_id": "",
                "known_lakehouses": [],
                "cell_count": 0,
                "reads": [],
                "writes": [],
                "temp_views": [],
                "sql_statements": [],
                "code_preview": "",
            }
        raw_text = files_or_text[chosen_key] or ""
        if chosen_key.lower().endswith(".sql"):
            default_lang = "sql"
    else:
        raw_text = str(files_or_text or "")

    stripped = raw_text.lstrip()
    if stripped.startswith("{"):
        try:
            parsed_json = json.loads(stripped)
            if isinstance(parsed_json, dict) and isinstance(parsed_json.get("cells"), list):
                return _parse_ipynb_notebook(parsed_json, notebook_name=name)
        except ValueError:
            pass

    return _parse_fabric_source_notebook(raw_text, notebook_name=name, default_lang=default_lang)


# ---------------------------------------------------------------------------
# Fabric Warehouse SQL DDL Parser
# ---------------------------------------------------------------------------
def parse_warehouse_sql_ddl(sql_text: str, warehouse_name: str = "") -> dict[str, Any]:
    """Parse Fabric Warehouse `.sql` DDL files (`CREATE TABLE`, `CREATE VIEW`, `CREATE PROCEDURE`)."""
    raw = sql_text or ""
    cleaned = _strip_sql_comments_and_strings(raw)
    tables: list[dict[str, str]] = []
    views: list[dict[str, Any]] = []
    procedures: list[dict[str, Any]] = []
    all_reads: list[dict[str, str]] = []
    all_writes: list[dict[str, str]] = []

    # Split on GO batch separators or semicolons
    batches = re.split(r"(?im)^\s*GO\s*$", cleaned)
    raw_batches = re.split(r"(?im)^\s*GO\s*$", raw)
    if len(raw_batches) != len(batches):
        raw_batches = [raw] * len(batches)

    for b_clean, b_raw in zip(batches, raw_batches):
        for stmt in _split_sql_statements(b_clean):
            m_proc = _CREATE_PROC_RE.search(stmt)
            if m_proc:
                pref = _normalize_table_ref(m_proc.group(1), warehouse_name)
                body_res = parse_spark_sql_lineage(stmt[m_proc.end() :], warehouse_name)
                procedures.append(
                    {
                        "name": pref["qualified"] or pref["table"],
                        "reads": body_res["reads"],
                        "writes": body_res["writes"],
                        "sql": mask_secrets(b_raw.strip()[:6000]),
                    }
                )
                all_reads.extend(body_res["reads"])
                all_writes.extend(body_res["writes"])
                continue

            m_tv = _CREATE_TBL_VIEW_RE.search(stmt)
            if m_tv:
                kind_kw = m_tv.group(3).upper()
                ref = _normalize_table_ref(m_tv.group(4), warehouse_name)
                if not ref["table"]:
                    continue
                if kind_kw == "VIEW":
                    as_match = re.search(r"(?is)\bAS\b", stmt[m_tv.end() :])
                    select_part = stmt[m_tv.end() + as_match.end() :] if as_match else stmt[m_tv.end() :]
                    view_res = parse_spark_sql_lineage(select_part, warehouse_name)
                    views.append(
                        {
                            "table": ref,
                            "reads": view_res["reads"],
                            "sql": mask_secrets(b_raw.strip()[:6000]),
                        }
                    )
                    all_reads.extend(view_res["reads"])
                    all_writes.append(ref)
                else:
                    tables.append(ref)
                    all_writes.append(ref)
                    # Handle CTAS (`CREATE TABLE ... AS SELECT ...`)
                    as_match = re.search(r"(?is)\bAS\s+(?:WITH\b|SELECT\b)", stmt[m_tv.end() :])
                    if as_match:
                        ctas_res = parse_spark_sql_lineage(stmt[m_tv.end() + as_match.start() + 2 :], warehouse_name)
                        all_reads.extend(ctas_res["reads"])

    return {
        "warehouse": warehouse_name,
        "tables": _dedupe_refs(tables),
        "views": views,
        "procedures": procedures,
        "reads": _dedupe_refs(all_reads),
        "writes": _dedupe_refs(all_writes),
    }


# ---------------------------------------------------------------------------
# Local Fabric Git Workspace Scanner
# ---------------------------------------------------------------------------
def _read_platform_meta(folder: Path, suffix: str) -> tuple[str, str]:
    """Read `(display_name, item_id)` from `.platform` or derive stable defaults from folder path."""
    default_name = folder.name[: -len(suffix)] if folder.name.endswith(suffix) else folder.name
    default_id = hashlib.sha1(str(folder.resolve()).lower().encode("utf-8")).hexdigest()[:12] + "-local"
    plat_file = folder / ".platform"
    if plat_file.is_file():
        try:
            plat = json.loads(plat_file.read_text(encoding="utf-8-sig"))
            meta = plat.get("metadata") or {}
            cfg = plat.get("config") or {}
            name = str(meta.get("displayName") or default_name).strip() or default_name
            lid = str(cfg.get("logicalId") or default_id).strip() or default_id
            return name, lid
        except (OSError, ValueError):
            pass
    return default_name, default_id


def scan_local_fabric_workspace(root_dir: str | Path) -> dict[str, Any]:
    """Scan a local directory for Fabric Git items (*.Notebook, *.Lakehouse, *.Warehouse, *.Dataflow, *.SemanticModel, *.Report)."""
    root = Path(root_dir).expanduser().resolve()
    notebooks: list[dict[str, Any]] = []
    lakehouses: list[dict[str, Any]] = []
    warehouses: list[dict[str, Any]] = []
    dataflows: list[dict[str, Any]] = []
    semantic_models: list[str] = []
    reports: list[str] = []

    def _walk(cur: Path, depth: int = 0) -> None:
        if depth > 5 or not cur.is_dir():
            return
        name = cur.name
        if name.endswith(".Notebook"):
            nb_name, nb_id = _read_platform_meta(cur, ".Notebook")
            parts: dict[str, str] = {}
            for f in sorted(cur.iterdir()):
                if f.is_file() and (
                    f.name == ".platform"
                    or f.suffix.lower() in (".py", ".sql", ".ipynb", ".scala", ".r", ".json")
                ):
                    try:
                        parts[f.name] = f.read_text(encoding="utf-8-sig", errors="replace")
                    except OSError:
                        pass
            parsed = parse_notebook_content(parts, notebook_name=nb_name)
            notebooks.append(
                {
                    "id": nb_id,
                    "name": parsed.get("name") or nb_name,
                    "path": str(cur),
                    "parts": parts,
                    "parsed": parsed,
                }
            )
            return

        if name.endswith(".Lakehouse"):
            lh_name, lh_id = _read_platform_meta(cur, ".Lakehouse")
            discovered_tables: list[dict[str, str]] = []
            seen_tbl: set[str] = set()
            for meta_name in ("shortcuts.metadata.json", "tables.json", "lakehouse.metadata.json"):
                mf = cur / meta_name
                if not mf.is_file():
                    continue
                try:
                    payload = json.loads(mf.read_text(encoding="utf-8-sig"))
                except (OSError, ValueError):
                    continue
                entries = payload if isinstance(payload, list) else (payload.get("tables") or payload.get("shortcuts") or payload.get("data") or [])
                for ent in entries:
                    if not isinstance(ent, dict):
                        continue
                    tname = str(ent.get("name") or ent.get("tableName") or "").strip()
                    tpath = str(ent.get("path") or "").strip()
                    if not tname:
                        continue
                    if tpath and "tables" not in tpath.lower() and meta_name == "shortcuts.metadata.json":
                        continue
                    if tname.lower() not in seen_tbl:
                        seen_tbl.add(tname.lower())
                        discovered_tables.append(
                            {
                                "name": tname,
                                "schema": str(ent.get("schema") or ent.get("schemaName") or ""),
                                "format": str(ent.get("format") or "Delta"),
                                "location": tpath,
                            }
                        )
            lakehouses.append(
                {
                    "id": lh_id,
                    "name": lh_name,
                    "path": str(cur),
                    "tables": discovered_tables,
                }
            )
            return

        if name.endswith(".Warehouse"):
            wh_name, wh_id = _read_platform_meta(cur, ".Warehouse")
            wh_tables: list[dict[str, str]] = []
            wh_views: list[dict[str, Any]] = []
            wh_procs: list[dict[str, Any]] = []
            for sql_file in sorted(cur.rglob("*.sql")):
                try:
                    ddl = parse_warehouse_sql_ddl(
                        sql_file.read_text(encoding="utf-8-sig", errors="replace"),
                        warehouse_name=wh_name,
                    )
                    wh_tables.extend(ddl["tables"])
                    wh_views.extend(ddl["views"])
                    wh_procs.extend(ddl["procedures"])
                except OSError:
                    pass
            warehouses.append(
                {
                    "id": wh_id,
                    "name": wh_name,
                    "path": str(cur),
                    "tables": _dedupe_refs(wh_tables),
                    "views": wh_views,
                    "procedures": wh_procs,
                }
            )
            return

        if name.endswith(".Dataflow"):
            df_name, df_id = _read_platform_meta(cur, ".Dataflow")
            parts: dict[str, str] = {}
            for f in sorted(cur.rglob("*")):
                if f.is_file() and (
                    f.name in (".platform", "mashup.pq", "queryMetadata.json", "model.json")
                    or f.suffix.lower() in (".pq", ".json")
                ):
                    try:
                        rel_k = f.relative_to(cur).as_posix()
                        parts[rel_k] = f.read_text(encoding="utf-8-sig", errors="replace")
                    except OSError:
                        pass
            dataflows.append(
                {
                    "id": df_id,
                    "name": df_name,
                    "path": str(cur),
                    "parts": parts,
                }
            )
            return

        if name.endswith(".SemanticModel"):
            semantic_models.append(str(cur))
            return

        if name.endswith(".Report"):
            reports.append(str(cur))
            return

        try:
            children = sorted(cur.iterdir(), key=lambda x: x.name.lower())
        except OSError:
            return
        for child in children:
            if child.is_dir() and child.name not in _SKIP_SCAN_DIRS:
                _walk(child, depth + 1)

    _walk(root, 0)
    return {
        "root": str(root),
        "notebooks": notebooks,
        "lakehouses": lakehouses,
        "warehouses": warehouses,
        "dataflows": dataflows,
        "semantic_models": semantic_models,
        "reports": reports,
    }
