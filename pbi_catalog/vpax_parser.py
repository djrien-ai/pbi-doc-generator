"""
Zero-Dependency SQLBI VertiPaq Analyzer (`.vpax`) & PBIX Storage Statistics Parser.

Strict engineering contracts:
1. Parses `DaxVpaView.json` inside `.vpax` OPC ZIP archives (skips `DaxModel.json` `$id`/`$ref` graph).
2. Stream-decompresses with an actual decompressed-byte ceiling (128 MB) and path-traversal rejection.
3. Detects and refuses obfuscated `.ovpax` archives with a clear error message.
4. Treats omitted fields on present `DaxVpaView.json` rows as defaults (`0` / `False`, per SQLBI
   `DefaultValueHandling.Ignore`), while absent column rows remain unmeasured (`None` -> `-` in UI).
5. Aggregates per-segment `Temperature` and `IsResident` telemetry from `ColumnsSegments`.
6. Keeps `.vpax` (`source="vpax"`, VertiPaq RAM) strictly separate from `pbixray.statistics`
   (`source="pbix_storage"`, "Estimated from .pbix storage", never called RAM, never summed/diffed
   across sources, and VPAX always takes precedence).
"""

from __future__ import annotations

import json
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .security import mask_secrets

MAX_VPAX_DECOMPRESSED_BYTES = 128 * 1024 * 1024  # 128 MB actual decompressed cap
_CHUNK_SIZE = 65536
_OBFUSCATED_TABLE_RE = re.compile(r"^(?:Table|T)_\d{2,}$", re.I)


def _safe_int(val: Any, default: int = 0) -> int:
    if val is None or val == "":
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        try:
            return int(float(val))
        except (TypeError, ValueError):
            return default


def _safe_float(val: Any, default: float | None = None) -> float | None:
    if val is None or val == "":
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _safe_bool(val: Any, default: bool = False) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    s = str(val).strip().lower()
    if s in ("true", "1", "yes"):
        return True
    if s in ("false", "0", "no", ""):
        return False
    return default


def _first_present(row: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for k in keys:
        if k in row and row[k] is not None:
            return row[k]
    return default


def _decode_json_bytes(raw: bytes) -> Any:
    """Decode JSON bytes (UTF-8 primary, with cheap BOM check for UTF-16)."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16")
    else:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("utf-16", errors="replace")
    return json.loads(text)


def _read_zip_member_bounded(zf: zipfile.ZipFile, info: zipfile.ZipInfo, max_bytes: int = MAX_VPAX_DECOMPRESSED_BYTES) -> bytes:
    """Read a ZIP member in chunks enforcing an upper limit on actual decompressed bytes."""
    norm = info.filename.replace("\\", "/")
    if norm.startswith("/") or ".." in Path(norm).parts:
        raise ValueError(f"Unsafe path in ZIP archive: {info.filename}")
    chunks: list[bytes] = []
    total = 0
    with zf.open(info, "r") as fh:
        while True:
            buf = fh.read(_CHUNK_SIZE)
            if not buf:
                break
            total += len(buf)
            if total > max_bytes:
                raise ValueError(
                    f"Archive entry '{info.filename}' exceeds safe decompressed limit ({max_bytes // (1024 * 1024)} MB)."
                )
            chunks.append(buf)
    return b"".join(chunks)


def format_bytes_human(num_bytes: int | float | None) -> str:
    if num_bytes is None:
        return "-"
    b = float(num_bytes)
    if b < 1024:
        return f"{int(round(b))} B"
    if b < 1024 * 1024:
        return f"{b / 1024:.1f} KB"
    if b < 1024 * 1024 * 1024:
        return f"{b / (1024 * 1024):.1f} MB"
    return f"{b / (1024 * 1024 * 1024):.2f} GB"


def bytes_to_mb(num_bytes: int | float | None) -> float | None:
    if num_bytes is None:
        return None
    return round(float(num_bytes) / (1024 * 1024), 2)


def parse_vpax_file(path: str | Path, max_bytes: int = MAX_VPAX_DECOMPRESSED_BYTES) -> dict[str, Any]:
    """Parse a SQLBI VertiPaq Analyzer `.vpax` archive (`DaxVpaView.json` only)."""
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"VPAX file not found: {p}")
    if p.suffix.lower() == ".ovpax":
        raise ValueError("Obfuscated .ovpax archives are not supported.")

    try:
        zf = zipfile.ZipFile(p, "r")
    except zipfile.BadZipFile as exc:
        raise ValueError(f"Invalid .vpax archive (not a valid ZIP file): {p.name}") from exc

    with zf:
        infos = zf.infolist()
        for info in infos:
            norm = info.filename.replace("\\", "/")
            if norm.startswith("/") or ".." in Path(norm).parts:
                raise ValueError(f"Unsafe path entry inside .vpax archive: {info.filename}")
            if norm.lower().endswith(".dict") or "obfuscat" in norm.lower():
                raise ValueError("Obfuscated .ovpax archives are not supported.")

        vpa_info = next((i for i in infos if i.filename.replace("\\", "/").lower().endswith("daxvpaview.json")), None)
        if vpa_info is None:
            raise ValueError(
                f"'{p.name}' does not contain DaxVpaView.json. Export a standard .vpax file from "
                "DAX Studio, Bravo for Power BI, or Tabular Editor."
            )

        raw_bytes = _read_zip_member_bounded(zf, vpa_info, max_bytes=max_bytes)

    try:
        vpa = _decode_json_bytes(raw_bytes)
    except Exception as exc:
        raise ValueError(f"Failed to parse DaxVpaView.json in '{p.name}': {exc}") from exc

    if not isinstance(vpa, dict):
        raise ValueError(f"Unexpected DaxVpaView.json root type in '{p.name}'.")

    raw_tables = vpa.get("Tables") or []
    raw_cols = vpa.get("Columns") or []
    raw_rels = vpa.get("Relationships") or []
    raw_segs = vpa.get("ColumnsSegments") or vpa.get("ColumnSegments") or []
    raw_parts = vpa.get("Partitions") or []

    # Heuristic check for obfuscated `.ovpax` renamed to `.vpax`
    table_names_raw = [str(t.get("TableName") or "").strip() for t in raw_tables if isinstance(t, dict) and t.get("TableName")]
    if table_names_raw and all(_OBFUSCATED_TABLE_RE.match(tn) for tn in table_names_raw):
        raise ValueError(
            "This archive appears to be an obfuscated .ovpax file (anonymized Table_NNN names). "
            "Export an unobfuscated .vpax from DAX Studio, Bravo for Power BI, or Tabular Editor."
        )

    # 1. Aggregate per-segment residency & temperature by (table_low, col_low)
    seg_by_col: dict[tuple[str, str], dict[str, Any]] = {}
    for seg in raw_segs:
        if not isinstance(seg, dict):
            continue
        tname = str(seg.get("TableName") or "").strip()
        cname = str(seg.get("ColumnName") or "").strip()
        if not tname or not cname:
            continue
        key = (tname.lower(), cname.lower())
        agg = seg_by_col.setdefault(
            key,
            {
                "segments_count": 0,
                "resident_segments": 0,
                "has_residency_data": False,
                "temperature_max": None,
                "last_accessed": "",
                "partition_modes": set(),
            },
        )
        agg["segments_count"] += 1
        if "IsResident" in seg:
            agg["has_residency_data"] = True
        if _safe_bool(seg.get("IsResident"), False):
            agg["resident_segments"] += 1
        temp = _safe_float(seg.get("Temperature"), None)
        if temp is not None:
            if agg["temperature_max"] is None or temp > agg["temperature_max"]:
                agg["temperature_max"] = temp
        la = str(seg.get("LastAccessed") or "").strip()
        if la and la > agg["last_accessed"]:
            agg["last_accessed"] = la
        pmode = str(seg.get("PartitionMode") or "").strip()
        if pmode:
            agg["partition_modes"].add(pmode)

    # 2. Parse Tables (DefaultValueHandling.Ignore -> missing numeric = 0)
    tables_out: dict[str, dict[str, Any]] = {}
    total_model_bytes = 0
    total_data_bytes = 0
    total_dict_bytes = 0
    total_hier_bytes = 0
    total_ri_violations = 0
    max_table_rows = 0

    for t in raw_tables:
        if not isinstance(t, dict):
            continue
        tname = str(t.get("TableName") or "").strip()
        if not tname:
            continue
        rows = _safe_int(t.get("RowsCount"), 0)
        cols_sz = _safe_int(_first_present(t, "ColumnsSize", "ColumnsTotalSize", default=0), 0)
        uhier_sz = _safe_int(t.get("UserHierarchiesSize"), 0)
        rel_sz = _safe_int(t.get("RelationshipsSize"), 0)
        tbl_sz = _safe_int(t.get("TableSize"), 0) or (cols_sz + uhier_sz + rel_sz)
        ri_cnt = _safe_int(_first_present(t, "ReferentialIntegrityViolationCount", "RIViolations", default=0), 0)
        parts_cnt = _safe_int(_first_present(t, "PartitionsNumber", "PartitionsCount", default=0), 0)
        segs_cnt = _safe_int(_first_present(t, "SegmentsNumber", "SegmentsCount", default=0), 0)

        max_table_rows = max(max_table_rows, rows)
        total_model_bytes += tbl_sz
        total_ri_violations += ri_cnt

        tables_out[tname] = {
            "table": tname,
            "row_count": rows,
            "total_size_bytes": tbl_sz,
            "total_size_mb": bytes_to_mb(tbl_sz),
            "columns_size_bytes": cols_sz,
            "user_hierarchies_size_bytes": uhier_sz,
            "relationships_size_bytes": rel_sz,
            "partitions_count": parts_cnt,
            "segments_count": segs_cnt,
            "ri_violations": ri_cnt,
            "data_size_bytes": 0,
            "dictionary_size_bytes": 0,
            "hierarchy_size_bytes": 0,
            "pct_of_model": 0.0,
        }

    # 3. Parse Columns (DefaultValueHandling.Ignore -> missing numeric = 0, missing IsAvailableInMDX = False!)
    columns_out: dict[str, dict[str, Any]] = {}
    for c in raw_cols:
        if not isinstance(c, dict):
            continue
        tname = str(c.get("TableName") or "").strip()
        cname = str(c.get("ColumnName") or "").strip()
        if not tname or not cname:
            continue
        if cname.startswith("RowNumber-"):
            continue
        dict_sz = _safe_int(c.get("DictionarySize"), 0)
        data_sz = _safe_int(c.get("DataSize"), 0)
        hier_sz = _safe_int(c.get("HierarchiesSize"), 0)
        tot_sz = _safe_int(_first_present(c, "TotalSize", "ColumnSize", "ColumnsSize", "ColumnsTotalSize", default=0), 0)
        if tot_sz == 0 and (dict_sz or data_sz or hier_sz):
            tot_sz = dict_sz + data_sz + hier_sz
        card = _safe_int(_first_present(c, "ColumnCardinality", "Cardinality", default=0), 0)
        enc = str(c.get("Encoding") or "").strip().upper()
        is_avail_mdx = _safe_bool(c.get("IsAvailableInMDX"), False)
        is_hidden = _safe_bool(c.get("IsHidden"), False)
        is_key = _safe_bool(c.get("IsKey"), False)
        col_type = str(c.get("ColumnType") or "Data").strip()
        seg_agg = seg_by_col.get((tname.lower(), cname.lower())) or {}

        total_data_bytes += data_sz
        total_dict_bytes += dict_sz
        total_hier_bytes += hier_sz
        if tname in tables_out:
            tables_out[tname]["data_size_bytes"] += data_sz
            tables_out[tname]["dictionary_size_bytes"] += dict_sz
            tables_out[tname]["hierarchy_size_bytes"] += hier_sz

        ref_key = f"{tname}[{cname}]"
        col_rec: dict[str, Any] = {
            "table": tname,
            "column": cname,
            "ref": ref_key,
            "data_type": str(c.get("DataType") or "").strip(),
            "column_type": col_type,
            "cardinality": card,
            "encoding": enc,
            "total_size_bytes": tot_sz,
            "total_size_mb": bytes_to_mb(tot_sz),
            "data_size_bytes": data_sz,
            "dictionary_size_bytes": dict_sz,
            "hierarchy_size_bytes": hier_sz,
            "is_available_in_mdx": is_avail_mdx,
            "is_hidden": is_hidden,
            "is_key": is_key,
            "segments_count": _safe_int(_first_present(c, "SegmentsNumber", "SegmentsCount", default=seg_agg.get("segments_count", 0)), 0),
            "pct_of_model": 0.0,
            "pct_of_table": 0.0,
        }
        if seg_agg:
            col_rec["resident_segments"] = seg_agg["resident_segments"]
            col_rec["is_resident"] = seg_agg["resident_segments"] > 0 if seg_agg["segments_count"] > 0 else False
            if seg_agg["temperature_max"] is not None:
                col_rec["temperature"] = round(float(seg_agg["temperature_max"]), 4)
            if seg_agg["last_accessed"]:
                col_rec["last_accessed"] = seg_agg["last_accessed"]
            if seg_agg["partition_modes"]:
                col_rec["partition_modes"] = sorted(seg_agg["partition_modes"])
        columns_out[ref_key] = col_rec

    # Fallback model total if Tables lacked TableSize
    if total_model_bytes == 0 and columns_out:
        total_model_bytes = sum(c["total_size_bytes"] for c in columns_out.values())
        for tname, tinfo in tables_out.items():
            tinfo["total_size_bytes"] = sum(c["total_size_bytes"] for c in columns_out.values() if c["table"] == tname)
            tinfo["total_size_mb"] = bytes_to_mb(tinfo["total_size_bytes"])

    # Compute percentages
    for tinfo in tables_out.values():
        tinfo["pct_of_model"] = round((tinfo["total_size_bytes"] / total_model_bytes) * 100.0, 2) if total_model_bytes > 0 else 0.0
    for cinfo in columns_out.values():
        cinfo["pct_of_model"] = round((cinfo["total_size_bytes"] / total_model_bytes) * 100.0, 2) if total_model_bytes > 0 else 0.0
        t_tot = (tables_out.get(cinfo["table"]) or {}).get("total_size_bytes") or 0
        cinfo["pct_of_table"] = round((cinfo["total_size_bytes"] / t_tot) * 100.0, 2) if t_tot > 0 else 0.0

    # 4. Parse Relationships & RI Violations
    rels_out: list[dict[str, Any]] = []
    rel_ri_total = 0
    for r in raw_rels:
        if not isinstance(r, dict):
            continue
        missing_keys = _safe_int(r.get("MissingKeys"), 0)
        invalid_rows = _safe_int(_first_present(r, "InvalidRows", "ReferentialIntegrityViolationCount", "RIViolationCount", default=0), 0)
        used_sz = _safe_int(_first_present(r, "UsedSize", "RelationshipSize", default=0), 0)
        if missing_keys > 0 or invalid_rows > 0:
            rel_ri_total += 1
        rels_out.append(
            {
                "from_table": str(r.get("FromTableName") or "").strip(),
                "from_column": str(r.get("FromColumnName") or "").strip(),
                "to_table": str(r.get("ToTableName") or "").strip(),
                "to_column": str(r.get("ToColumnName") or "").strip(),
                "max_from_cardinality": _safe_int(r.get("MaxFromCardinality"), 0),
                "max_to_cardinality": _safe_int(r.get("MaxToCardinality"), 0),
                "used_size_bytes": used_sz,
                "missing_keys": missing_keys,
                "invalid_rows": invalid_rows,
            }
        )

    if rel_ri_total > total_ri_violations:
        total_ri_violations = rel_ri_total

    partition_modes = sorted(
        {
            str(pt.get("PartitionMode") or pt.get("Mode") or "").strip()
            for pt in raw_parts
            if isinstance(pt, dict) and (pt.get("PartitionMode") or pt.get("Mode"))
        }
    )

    return {
        "source": "vpax",
        "source_label": "VertiPaq Analyzer (.vpax)",
        "is_ram": True,
        "file_name": p.name,
        "model_name_hint": p.stem,
        "imported_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "model": {
            "total_size_bytes": total_model_bytes,
            "total_size_mb": bytes_to_mb(total_model_bytes),
            "data_size_bytes": total_data_bytes,
            "dictionary_size_bytes": total_dict_bytes,
            "hierarchy_size_bytes": total_hier_bytes,
            "table_count": len(tables_out),
            "column_count": len(columns_out),
            "max_table_rows": max_table_rows,
            "ri_violations_count": total_ri_violations,
            "partition_modes": partition_modes,
        },
        "tables": tables_out,
        "columns": columns_out,
        "relationships": rels_out,
    }


def extract_pbix_storage_stats(pbix_model: Any, file_name: str = "") -> dict[str, Any] | None:
    """Extract optional `.pbix` internal storage metrics from `pbixray.PBIXRay.statistics`.

    Stored strictly with `source="pbix_storage"` ("Estimated from .pbix storage") and `is_ram=False`.
    `HashIndex` is kept separate and NEVER mapped to VertiPaq `hierarchy_size_bytes`.
    """
    try:
        stats_df = getattr(pbix_model, "statistics", None)
        if stats_df is None or getattr(stats_df, "empty", True):
            return None
        rows = stats_df.to_dict(orient="records")
    except Exception:
        return None

    tables_out: dict[str, dict[str, Any]] = {}
    columns_out: dict[str, dict[str, Any]] = {}
    total_bytes = 0
    total_data = 0
    total_dict = 0
    total_hash = 0

    for row in rows:
        if not isinstance(row, dict):
            continue
        tname = str(row.get("TableName") or "").strip()
        cname = str(row.get("ColumnName") or "").strip()
        if not tname or not cname or cname.startswith("RowNumber-"):
            continue
        dict_sz = _safe_int(row.get("Dictionary"), 0)
        hash_sz = _safe_int(row.get("HashIndex"), 0)
        data_sz = _safe_int(row.get("DataSize"), 0)
        tot_sz = dict_sz + hash_sz + data_sz
        card = _safe_int(row.get("Cardinality"), 0)

        total_bytes += tot_sz
        total_data += data_sz
        total_dict += dict_sz
        total_hash += hash_sz

        trec = tables_out.setdefault(
            tname,
            {
                "table": tname,
                "row_count": None,
                "total_size_bytes": 0,
                "total_size_mb": 0.0,
                "data_size_bytes": 0,
                "dictionary_size_bytes": 0,
                "hash_index_size_bytes": 0,
                "hierarchy_size_bytes": None,
                "ri_violations": None,
                "pct_of_model": 0.0,
            },
        )
        trec["total_size_bytes"] += tot_sz
        trec["data_size_bytes"] += data_sz
        trec["dictionary_size_bytes"] += dict_sz
        trec["hash_index_size_bytes"] += hash_sz

        ref_key = f"{tname}[{cname}]"
        columns_out[ref_key] = {
            "table": tname,
            "column": cname,
            "ref": ref_key,
            "cardinality": card,
            "encoding": "",
            "total_size_bytes": tot_sz,
            "total_size_mb": bytes_to_mb(tot_sz),
            "data_size_bytes": data_sz,
            "dictionary_size_bytes": dict_sz,
            "hash_index_size_bytes": hash_sz,
            "hierarchy_size_bytes": None,
            "pct_of_model": 0.0,
            "pct_of_table": 0.0,
        }

    if not columns_out:
        return None

    for tinfo in tables_out.values():
        tinfo["total_size_mb"] = bytes_to_mb(tinfo["total_size_bytes"])
        tinfo["pct_of_model"] = round((tinfo["total_size_bytes"] / total_bytes) * 100.0, 2) if total_bytes > 0 else 0.0
    for cinfo in columns_out.values():
        cinfo["pct_of_model"] = round((cinfo["total_size_bytes"] / total_bytes) * 100.0, 2) if total_bytes > 0 else 0.0
        t_tot = (tables_out.get(cinfo["table"]) or {}).get("total_size_bytes") or 0
        cinfo["pct_of_table"] = round((cinfo["total_size_bytes"] / t_tot) * 100.0, 2) if t_tot > 0 else 0.0

    return {
        "source": "pbix_storage",
        "source_label": "Estimated from .pbix storage",
        "is_ram": False,
        "file_name": mask_secrets(file_name),
        "model_name_hint": Path(file_name).stem if file_name else "",
        "imported_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "model": {
            "total_size_bytes": total_bytes,
            "total_size_mb": bytes_to_mb(total_bytes),
            "data_size_bytes": total_data,
            "dictionary_size_bytes": total_dict,
            "hash_index_size_bytes": total_hash,
            "hierarchy_size_bytes": None,
            "table_count": len(tables_out),
            "column_count": len(columns_out),
            "max_table_rows": None,
            "ri_violations_count": None,
            "partition_modes": [],
        },
        "tables": tables_out,
        "columns": columns_out,
        "relationships": [],
    }


def _model_column_keys(tmdl_bundle: str) -> set[tuple[str, str]]:
    """Extract normalized `(table_low, col_low)` pairs from a model's TMDL bundle (excluding Auto Date/Time)."""
    from .analyzer import parse_tmdl_bundle

    parsed = parse_tmdl_bundle(tmdl_bundle)
    out: set[tuple[str, str]] = set()
    for tbl in parsed.get("tables") or []:
        if tbl.get("auto_date"):
            continue
        tl = (tbl.get("name") or "").strip().lower()
        for col in tbl.get("columns") or []:
            cl = (col.get("name") or "").strip().lower()
            if tl and cl:
                out.add((tl, cl))
    return out


def compute_vpax_column_overlap(vpax_data: dict[str, Any], tmdl_bundle: str) -> float:
    """Compute fraction of model non-auto-date columns present in the VPAX column set (0.0 to 1.0)."""
    model_cols = _model_column_keys(tmdl_bundle)
    if not model_cols:
        return 0.0
    vpax_cols = {
        ((c.get("table") or "").strip().lower(), (c.get("column") or "").strip().lower())
        for c in (vpax_data.get("columns") or {}).values()
        if isinstance(c, dict)
    }
    if not vpax_cols:
        return 0.0
    matched = len(model_cols & vpax_cols)
    return round(matched / len(model_cols), 4)


def match_vpax_to_model(
    vpax_data: dict[str, Any],
    models: dict[str, dict[str, Any]],
    store: Any,
    explicit_model: str = "",
    workspace_filter: str = "",
) -> dict[str, Any]:
    """Match a parsed `.vpax` to a catalog semantic model using strict deterministic rules.

    Rules:
    - Explicit target (`explicit_model`): match by GUID or exact name (scoped by optional `workspace_filter`),
      and refuse if column overlap is below 50%.
    - Auto-attach (no explicit target): attach ONLY when there is a single exact case-insensitive model name
      match with >= 80% column overlap. Otherwise return `status="needs_selection"` with candidate list.
    """
    hint = str(vpax_data.get("model_name_hint") or "").strip()
    ws_q = (workspace_filter or "").strip().lower()
    exp_q = (explicit_model or "").strip().lower()

    candidates: list[dict[str, Any]] = []
    for ds_id, m in (models or {}).items():
        if m.get("definition_status") != "ok":
            continue
        if ws_q and ws_q not in (m.get("workspace") or "").lower():
            continue
        bundle = store.read_tmdl_bundle(m.get("name") or "", ds_id) or ""
        overlap = compute_vpax_column_overlap(vpax_data, bundle) if bundle else 0.0
        candidates.append(
            {
                "dataset_id": ds_id,
                "name": m.get("name") or "",
                "workspace": m.get("workspace") or "",
                "overlap": overlap,
                "overlap_pct": round(overlap * 100.0, 1),
            }
        )

    if exp_q:
        exact = [
            c
            for c in candidates
            if c["dataset_id"].lower() == exp_q or c["name"].lower() == exp_q
        ]
        if not exact:
            exact = [c for c in candidates if exp_q in c["name"].lower()]
        if not exact:
            return {"status": "not_found", "error": f"No scanned semantic model matched '{explicit_model}'.", "candidates": candidates}
        if len(exact) > 1:
            return {
                "status": "ambiguous",
                "error": f"Multiple models matched '{explicit_model}'. Specify --workspace or exact dataset GUID.",
                "candidates": exact,
            }
        chosen = exact[0]
        if chosen["overlap"] < 0.50:
            return {
                "status": "mismatch",
                "error": (
                    f"Refused to attach '{vpax_data.get('file_name', '')}' to '{chosen['name']}': "
                    f"only {chosen['overlap_pct']}% column overlap (minimum 50% required)."
                ),
                "candidates": [chosen],
            }
        return {"status": "matched", "dataset_id": chosen["dataset_id"], "overlap": chosen["overlap"], "overlap_pct": chosen["overlap_pct"], "candidate": chosen}

    # Auto-attach: require ONE exact name match with >= 80% column overlap
    exact_name = [c for c in candidates if hint and c["name"].lower() == hint.lower()]
    if len(exact_name) == 1 and exact_name[0]["overlap"] >= 0.80:
        chosen = exact_name[0]
        return {"status": "matched", "dataset_id": chosen["dataset_id"], "overlap": chosen["overlap"], "overlap_pct": chosen["overlap_pct"], "candidate": chosen}

    candidates.sort(key=lambda c: (-c["overlap"], c["name"].lower()))
    return {
        "status": "needs_selection",
        "error": (
            f"Could not auto-attach '{vpax_data.get('file_name', '')}' (requires one exact model name match with >=80% column overlap). "
            "Specify --model (and optionally --workspace) to attach explicitly."
        ),
        "candidates": candidates,
    }


def summary_from_vpax(vpax_data: dict[str, Any], overlap_pct: float | None = None) -> dict[str, Any]:
    """Compact metadata summary persisted on `state['models'][ds_id]['vpax']`."""
    mdl = vpax_data.get("model") or {}
    src = vpax_data.get("source") or "vpax"
    default_labels = {
        "vpax": "VertiPaq Analyzer (.vpax)",
        "service": "Model size (Power BI Service)",
        "pbix_storage": "Estimated from .pbix storage",
    }
    out: dict[str, Any] = {
        "status": "ok",
        "source": src,
        "source_label": vpax_data.get("source_label") or default_labels.get(src, "Model Size Metrics"),
        "is_ram": bool(vpax_data.get("is_ram", src in ("vpax", "service"))),
        "file_name": vpax_data.get("file_name") or "",
        "imported_at": vpax_data.get("imported_at") or "",
        "total_size_bytes": mdl.get("total_size_bytes", 0),
        "total_size_mb": mdl.get("total_size_mb", 0.0),
        "table_count": mdl.get("table_count", 0),
        "column_count": mdl.get("column_count", 0),
        "max_table_rows": mdl.get("max_table_rows"),
        "ri_violations_count": mdl.get("ri_violations_count"),
    }
    if overlap_pct is not None:
        out["overlap_pct"] = round(float(overlap_pct), 1)
    return out


def table_supports_ram_savings(storage_mode: str) -> bool:
    """Return True only when removing unused columns can plausibly reclaim VertiPaq Import RAM.

    Direct Lake loads columns on demand (unused columns occupy no resident RAM) and DirectQuery
    does not store column data in VertiPaq.
    """
    m = (storage_mode or "").strip().lower()
    if "directlake" in m or "direct lake" in m:
        return False
    if m == "directquery" or m == "direct query":
        return False
    return True
