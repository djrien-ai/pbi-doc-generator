"""
Builds a rich, realistic, 100% fictional multi-workspace demo catalog in `demo_catalog/`
so users (and visual QA) can immediately explore the generated v1.3 HTML Portal:
- Model Memory Size (Power BI Service) + Estimated from .pbix storage + Direct Lake no-RAM-savings guard
- Refresh Reliability telemetry (15-20 runs per service model with Failure Rate, Median, and p95)
- Modern Interactive Star-Schema Explorer with Focused Star switching (2 Fact stars + All Tables)
- SQLBI-style DAX formatting across all expressions + Collapsible Display Folders + Usage Filter Pills
- Slide-Over Report X-Ray Inspector (16:9 SVG wireframes, visual field bindings, active filters, leftovers, broken visuals)
- Unified Safe Cleanup Dialog (.csx), Built-in Contextual Help Drawer & offline User Guide (guide.html)
- Upstream Power BI Dataflow Gen1/Gen2 M-pipeline bridge + Fabric Notebooks + Direct Lake OneLake binding
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pbi_catalog import __version__ as PKG_VERSION
from pbi_catalog.arrow_ipc import build_service_size_metrics
from pbi_catalog.fabric_notebooks import parse_notebook_content
from pbi_catalog.portal import generate_portal
from pbi_catalog.report_parser import LAYOUT_VERSION
from pbi_catalog.store import CatalogStore
from pbi_catalog.vpax_parser import bytes_to_mb, summary_from_vpax


_MB = 1024 * 1024


def _make_demo_refresh_history(
    anchor_utc: datetime,
    durations_sec: list[int],
    failed_indices: dict[int, str] | None = None,
    interval_hours: int = 12,
) -> list[dict]:
    """Build deterministic fictional Power BI refresh history runs (newest first)."""
    failed_map = failed_indices or {}
    runs: list[dict] = []
    for idx, dur in enumerate(durations_sec):
        end_dt = anchor_utc - timedelta(hours=idx * interval_hours)
        start_dt = end_dt - timedelta(seconds=dur)
        is_failed = idx in failed_map
        runs.append(
            {
                "request_id": f"demo-ref-{idx + 1:02d}",
                "status": "Failed" if is_failed else "Completed",
                "refresh_type": "Scheduled",
                "start_time": start_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "end_time": end_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "duration_sec": dur,
                "error_summary": failed_map[idx] if is_failed else "",
            }
        )
    return runs


def _build_demo_service_metrics(
    model_name: str,
    tables_spec: list[tuple[str, int, list[tuple[str, float, float]]]],
    internal_tables_mb: list[tuple[str, float]] | None = None,
    measured_at: str = "2026-12-30T08:15:00Z",
) -> dict:
    """Build authentic `source='service'` metrics using the exact `build_service_size_metrics()` pipeline.

    Each `tables_spec` entry is `(table_name, row_count, [(col_name, data_mb, dict_mb), ...])`.
    """
    col_rows: list[dict] = []
    seg_rows: list[dict] = []
    for t_idx, (tname, row_cnt, cols) in enumerate(tables_spec, 1):
        tid = f"{tname} ({t_idx})"
        for c_idx, (cname, data_mb, dict_mb) in enumerate(cols, 1):
            cid = f"{cname} ({t_idx * 100 + c_idx})"
            col_rows.append(
                {
                    "TABLE_ID": tid,
                    "COLUMN_ID": cid,
                    "DIMENSION_NAME": tname,
                    "ATTRIBUTE_NAME": cname,
                    "COLUMN_TYPE": "BASIC_DATA",
                    "DICTIONARY_SIZE": int(round(dict_mb * _MB)),
                }
            )
            seg_rows.append(
                {
                    "TABLE_ID": tid,
                    "COLUMN_ID": cid,
                    "DIMENSION_NAME": tname,
                    "USED_SIZE": int(round(data_mb * _MB)),
                    "RECORDS_COUNT": int(row_cnt),
                }
            )
    for idx_i, (int_tid, int_mb) in enumerate(internal_tables_mb or [], 1):
        seg_rows.append(
            {
                "TABLE_ID": int_tid,
                "COLUMN_ID": f"SEG_{idx_i}",
                "DIMENSION_NAME": int_tid,
                "USED_SIZE": int(round(int_mb * _MB)),
                "RECORDS_COUNT": 0,
            }
        )
    return build_service_size_metrics(col_rows, seg_rows, model_name=model_name, measured_at=measured_at)


def _build_demo_pbix_storage_metrics(
    file_name: str,
    tables_spec: list[tuple[str, list[tuple[str, float, float, float, int]]]],
    imported_at: str = "2026-12-30T08:15:00Z",
) -> dict:
    """Build authentic `source='pbix_storage'` metrics matching `extract_pbix_storage_stats()`."""
    tables_out: dict[str, dict] = {}
    columns_out: dict[str, dict] = {}
    total_bytes = 0
    total_data = 0
    total_dict = 0
    total_hash = 0
    for tname, cols in tables_spec:
        t_tot = t_data = t_dict = t_hash = 0
        for cname, data_mb, dict_mb, hash_mb, card in cols:
            db = int(round(data_mb * _MB))
            kb = int(round(dict_mb * _MB))
            hb = int(round(hash_mb * _MB))
            tot = db + kb + hb
            t_tot += tot
            t_data += db
            t_dict += kb
            t_hash += hb
            ref_key = f"{tname}[{cname}]"
            columns_out[ref_key] = {
                "table": tname,
                "column": cname,
                "ref": ref_key,
                "cardinality": card,
                "encoding": "",
                "total_size_bytes": tot,
                "total_size_mb": bytes_to_mb(tot),
                "data_size_bytes": db,
                "dictionary_size_bytes": kb,
                "hash_index_size_bytes": hb,
                "hierarchy_size_bytes": None,
                "pct_of_model": 0.0,
                "pct_of_table": 0.0,
            }
        total_bytes += t_tot
        total_data += t_data
        total_dict += t_dict
        total_hash += t_hash
        tables_out[tname] = {
            "table": tname,
            "row_count": None,
            "total_size_bytes": t_tot,
            "total_size_mb": bytes_to_mb(t_tot),
            "data_size_bytes": t_data,
            "dictionary_size_bytes": t_dict,
            "hash_index_size_bytes": t_hash,
            "hierarchy_size_bytes": None,
            "ri_violations": None,
            "pct_of_model": 0.0,
        }
    for tinfo in tables_out.values():
        tinfo["pct_of_model"] = round((tinfo["total_size_bytes"] / total_bytes) * 100.0, 2) if total_bytes > 0 else 0.0
    for cinfo in columns_out.values():
        cinfo["pct_of_model"] = round((cinfo["total_size_bytes"] / total_bytes) * 100.0, 2) if total_bytes > 0 else 0.0
        t_tot = (tables_out.get(cinfo["table"]) or {}).get("total_size_bytes") or 0
        cinfo["pct_of_table"] = round((cinfo["total_size_bytes"] / t_tot) * 100.0, 2) if t_tot > 0 else 0.0
    return {
        "source": "pbix_storage",
        "source_label": "Estimated from .pbix storage",
        "is_ram": False,
        "file_name": file_name,
        "model_name_hint": Path(file_name).stem,
        "imported_at": imported_at,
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


# Four fictional report brands. The Report X-Ray look of r-1 to r-4 comes only from this theme metadata plus the
# sparse page and visual "style" dicts below, in the same compact shape the report parser writes to report_layouts/*.json.
_DEMO_THEMES: dict[str, dict] = {
    # Corporate blue on a cool grey page
    "r-1": {
        "name": "Northwind Corporate Blue",
        "data_colors": ["#1F5FBF", "#E0781E", "#0E8C7C", "#8A4FBF", "#B8860B", "#C2478A", "#5C8A1E", "#3D8FD1"],
        "background": "#FFFFFF",
        "foreground": "#1B2B44",
        "table_accent": "#173F7A",
        "page_bg": "#EDF2F9",
        "visual_bg": "#FFFFFF",
        "visual_border": "#D3DEED",
        "visual_radius": 8,
        "font_family": "Segoe UI",
    },
    # Dark control-room theme for the warehouse wallboard
    "r-2": {
        "name": "Northwind Control Room Dark",
        "data_colors": ["#1FA2BF", "#D98A1B", "#8C7AE6", "#3FA66B", "#C264C9", "#A8892B", "#5B8DEF", "#D9659B"],
        "background": "#1B2638",
        "foreground": "#E6EDF7",
        "table_accent": "#14687C",
        "page_bg": "#111927",
        "visual_bg": "#1B2638",
        "visual_border": "#31415C",
        "visual_radius": 4,
        "font_family": "Segoe UI",
    },
    # Warm neutral board-pack look
    "r-3": {
        "name": "Northwind Board Pack Warm",
        "data_colors": ["#A8512F", "#1F917A", "#B9832A", "#6A5FA8", "#85892A", "#B0567A", "#2F82B5", "#9C6420"],
        "background": "#FFFDF9",
        "foreground": "#43301F",
        "table_accent": "#7A3B22",
        "page_bg": "#F6F0E6",
        "visual_bg": "#FFFDF9",
        "visual_border": "#E3D5C1",
        "visual_radius": 2,
        "font_family": "Georgia",
    },
    # Dark teal procurement brand
    "r-4": {
        "name": "Northwind Procurement Teal",
        "data_colors": ["#008778", "#D97A1E", "#3B6FC5", "#B08A12", "#8A5BB0", "#4C9A3A", "#B4568C", "#2F8FBF"],
        "background": "#FFFFFF",
        "foreground": "#17332F",
        "table_accent": "#134E4A",
        "page_bg": "#EAF3F1",
        "visual_bg": "#FFFFFF",
        "visual_border": "#C9DEDA",
        "visual_radius": 6,
        "font_family": "Segoe UI",
    },
}


def _demo_header(page_id: str, heading: str, fill: str, text_color: str, line_color: str = "") -> list[dict]:
    """Full-width header shape plus a transparent heading textbox on top of it (decorative, no field bindings)."""
    shape_style: dict = {"shape_type": "rectangle", "fill_show": True, "fill_color": fill, "fill_alpha": 1.0}
    if line_color:
        shape_style.update({"line_show": True, "line_color": line_color, "line_weight": 2})
    return [
        {
            "id": f"{page_id}-hdr-shape",
            "type": "shape",
            "type_label": "Shape",
            "title": "",
            "decorative": True,
            "x": 0,
            "y": 0,
            "width": 1280,
            "height": 64,
            "z": 1,
            "fields": [],
            "filters": [],
            "style": shape_style,
        },
        {
            "id": f"{page_id}-hdr-title",
            "type": "textbox",
            "type_label": "Text Box",
            "title": "",
            "text": heading,
            "decorative": True,
            "x": 24,
            "y": 10,
            "width": 640,
            "height": 44,
            "z": 2,
            "fields": [],
            "filters": [],
            "style": {"text_color": text_color, "text_size": 20, "text_bold": True, "text_align": "left"},
        },
    ]


def _demo_decor(
    vis_id: str,
    vtype: str,
    type_label: str,
    box: tuple[int, int, int, int],
    style: dict | None = None,
    title: str = "",
    text: str = "",
    z: int = 3,
) -> dict:
    """One decorative visual (navigator, button, image or note) without field bindings."""
    x, y, width, height = box
    vis: dict = {
        "id": vis_id,
        "type": vtype,
        "type_label": type_label,
        "title": title,
        "decorative": True,
        "x": x,
        "y": y,
        "width": width,
        "height": height,
        "z": z,
        "fields": [],
        "filters": [],
    }
    if text:
        vis["text"] = text
    if style:
        vis["style"] = style
    return vis


def build_demo(out_dir: Path) -> Path:
    store = CatalogStore(out_dir)

    core_principals = [
        {"displayName": "Clara Vance (clara.vance@northwind-global.example)", "principalType": "User", "datasetUserAccessRight": "ReadWriteReshareExplore"},
        {"displayName": "BI Platform Engineering", "principalType": "Group", "datasetUserAccessRight": "ReadWriteExplore"},
        {"displayName": "SVC-Fabric-Deployment-Pipeline-Prod", "principalType": "App", "datasetUserAccessRight": "ReadWriteReshareExplore"},
        {"displayName": "Global Supply Chain Analysts", "principalType": "Group", "datasetUserAccessRight": "ReadExplore"},
        {"displayName": "EMEA Regional Plant Directors", "principalType": "Group", "datasetUserAccessRight": "Read"},
        {"displayName": "Americas Logistics Operations", "principalType": "Group", "datasetUserAccessRight": "Read"},
        {"displayName": "APAC Distribution Hub Leads", "principalType": "Group", "datasetUserAccessRight": "Read"},
        {"displayName": "Marcus Lindqvist (marcus.lindqvist@northwind-global.example)", "principalType": "User", "datasetUserAccessRight": "ReadExplore"},
        {"displayName": "Hannah Vermeulen (hannah.vermeulen@northwind-global.example)", "principalType": "User", "datasetUserAccessRight": "ReadExplore"},
        {"displayName": "Sander Peeters (sander.peeters@northwind-global.example)", "principalType": "User", "datasetUserAccessRight": "Read"},
        {"displayName": "Nadia Benali (nadia.benali@northwind-global.example)", "principalType": "User", "datasetUserAccessRight": "Read"},
        {"displayName": "Jonas Bergstrom (jonas.bergstrom@northwind-global.example)", "principalType": "User", "datasetUserAccessRight": "Read"},
        {"displayName": "Liam O'Connor (liam.oconnor@northwind-global.example)", "principalType": "User", "datasetUserAccessRight": "Read"},
        {"displayName": "Sofia Rossi (sofia.rossi@northwind-global.example)", "principalType": "User", "datasetUserAccessRight": "Read"},
        {"displayName": "Procurement Category Managers", "principalType": "Group", "datasetUserAccessRight": "Read"},
        {"displayName": "Executive SteerCo Viewers", "principalType": "Group", "datasetUserAccessRight": "Read"},
    ]

    # Deterministic fictional Refresh Reliability telemetry (16-18 runs per service model -> Failure Rate, Median, p95)
    otif_refreshes = _make_demo_refresh_history(
        datetime(2026, 12, 30, 6, 12, 0, tzinfo=timezone.utc),
        [242, 268, 251, 310, 238, 495, 255, 246, 274, 260, 288, 244, 512, 252, 239, 264, 279, 248],
        failed_indices={},
        interval_hours=12,
    )
    fin_refreshes = _make_demo_refresh_history(
        datetime(2026, 12, 30, 5, 45, 0, tzinfo=timezone.utc),
        [194, 205, 188, 212, 224, 198, 201, 235, 382, 190, 208, 215, 196, 228, 204, 192],
        failed_indices={8: "Transient timeout while reading Azure SQL view mart.v_FactGLMargin"},
        interval_hours=24,
    )
    legacy_refreshes = _make_demo_refresh_history(
        datetime(2026, 12, 29, 23, 10, 0, tzinfo=timezone.utc),
        [142, 136, 128, 165, 248, 131, 144, 139, 262, 126, 148, 152, 134, 210, 129, 138],
        failed_indices={
            0: "Column 'RebateTier' was not found in SQL source dbo.SpendLines",
            4: "Gateway timeout reaching local workbook VendorMapping_2025.xlsx",
            8: "Column 'RebateTier' was not found in SQL source dbo.SpendLines",
            13: "Gateway timeout reaching local workbook VendorMapping_2025.xlsx",
        },
        interval_hours=24,
    )

    # Authentic model size metrics (source='service' for Power BI Service models, 'pbix_storage' for local .pbix)
    otif_metrics = _build_demo_service_metrics(
        "Global Supply Chain & OTIF Core",
        tables_spec=[
            (
                "Fact Deliveries",
                18_450_000,
                [
                    ("DeliveryDate", 9.4, 4.6),
                    ("CustomerKey", 14.8, 7.2),
                    ("PlantCode", 5.2, 2.8),
                    ("MaterialKey", 19.6, 11.4),
                    ("DeliveredQty", 32.0, 16.0),
                    ("NetValueEUR", 41.5, 20.5),
                    ("IsOnTime", 3.1, 0.9),
                    ("IsInFull", 3.1, 0.9),
                    # Large unused Import columns -> showcases "up to X MB" reclaimable RAM
                    ("LegacyCarrierMemo", 44.0, 68.0),
                    ("RawSapBatchId", 32.0, 52.0),
                    ("StagingLoadTimestamp", 28.0, 18.0),
                    ("OldRegionCode", 13.5, 7.5),
                    ("TempMigrationFlag", 8.8, 3.2),
                ],
            ),
            (
                "Fact Inventory Snapshots",
                6_200_000,
                [
                    ("SnapshotDate", 8.2, 3.8),
                    ("PlantCode", 4.1, 1.9),
                    ("MaterialKey", 11.5, 6.5),
                    ("StockQty", 13.4, 5.6),
                    ("StockValueEUR", 14.8, 6.2),
                ],
            ),
            (
                "Dim Customer",
                142_000,
                [
                    ("CustomerKey", 3.2, 1.8),
                    ("CustomerName", 4.1, 4.9),
                    ("ServiceTier", 0.6, 0.4),
                    ("Country", 0.6, 0.4),
                ],
            ),
            (
                "Dim Material",
                86_500,
                [
                    ("MaterialKey", 2.1, 1.4),
                    ("MaterialDescription", 2.9, 3.6),
                    ("ProductFamily", 0.6, 0.4),
                ],
            ),
            (
                "Dim Calendar",
                2_557,
                [
                    ("Date", 0.6, 0.4),
                    ("FiscalYear", 0.3, 0.2),
                    ("YearMonth", 0.5, 0.3),
                    ("YearMonthSort", 0.4, 0.3),
                ],
            ),
            (
                "Dim Plant",
                340,
                [
                    ("PlantCode", 0.15, 0.1),
                    ("PlantName", 0.25, 0.2),
                    ("Region", 0.1, 0.05),
                    ("RegionEmail", 0.1, 0.05),
                ],
            ),
        ],
        internal_tables_mb=[
            ("H$Fact Deliveries$DeliveryDate", 3.8),
            ("R$Fact Deliveries$CustomerKey", 3.2),
        ],
    )
    fin_metrics = _build_demo_service_metrics(
        "Group Working Capital & Margin",
        tables_spec=[
            (
                "Fact GL Margin",
                9_120_000,
                [
                    ("PostingDate", 15.2, 6.8),
                    ("RevenueEUR", 49.5, 24.5),
                    ("CogsEUR", 46.2, 22.8),
                    # Large unused Import column -> showcases "up to 52.0 MB"
                    ("LegacyCostCenterNotes", 19.0, 33.0),
                ],
            ),
            (
                "Dim Calendar",
                2_557,
                [
                    ("Date", 1.2, 0.8),
                    ("YearMonth", 0.6, 0.4),
                ],
            ),
        ],
        internal_tables_mb=[("R$Fact GL Margin$PostingDate", 4.0)],
    )
    legacy_metrics = _build_demo_service_metrics(
        "Regional Vendor Spend Tracker",
        tables_spec=[
            (
                "Fact Spend",
                2_450_000,
                [
                    ("VendorID", 11.4, 7.6),
                    ("SpendEUR", 28.5, 13.5),
                ],
            ),
            (
                "Dim Vendor",
                18_400,
                [
                    ("VendorID", 1.1, 0.9),
                    ("VendorName", 1.4, 1.6),
                ],
            ),
        ],
        internal_tables_mb=[("R$Fact Spend$VendorID", 2.0)],
    )
    dev_pbix_metrics = _build_demo_pbix_storage_metrics(
        "Global_Supply_Chain_OTIF_DEV.pbix",
        tables_spec=[
            (
                "Fact Deliveries",
                [
                    ("DeliveryDate", 9.0, 4.2, 1.2, 1825),
                    ("CustomerKey", 14.2, 6.8, 2.4, 142000),
                    ("SiteCode", 5.0, 2.6, 0.8, 340),
                    ("MaterialKey", 19.0, 10.8, 3.1, 86500),
                    ("DeliveredQty", 31.2, 15.4, 2.8, 42000),
                    ("NetValueEUR", 40.4, 19.6, 3.5, 610000),
                    ("IsOnTime", 2.8, 0.8, 0.2, 2),
                    ("IsInFull", 2.8, 0.8, 0.2, 2),
                ],
            ),
            (
                "Dim Customer",
                [
                    ("CustomerKey", 2.8, 1.5, 0.5, 142000),
                    ("CustomerName", 3.6, 4.2, 1.1, 141800),
                    ("ServiceTier", 0.5, 0.3, 0.1, 4),
                    ("Country", 0.5, 0.3, 0.1, 38),
                ],
            ),
            (
                "Dim Material",
                [
                    ("MaterialKey", 1.8, 1.2, 0.4, 86500),
                    ("MaterialDescription", 2.4, 3.1, 0.8, 86100),
                    ("ProductFamily", 0.4, 0.3, 0.1, 18),
                ],
            ),
            (
                "Dim Calendar",
                [
                    ("Date", 0.5, 0.3, 0.1, 2557),
                    ("FiscalYear", 0.2, 0.1, 0.05, 7),
                    ("YearMonth", 0.3, 0.2, 0.05, 84),
                ],
            ),
            (
                "Dim Plant",
                [
                    ("SiteCode", 0.1, 0.08, 0.02, 340),
                    ("PlantName", 0.2, 0.15, 0.05, 340),
                    ("Region", 0.08, 0.05, 0.02, 4),
                ],
            ),
        ],
    )

    store.write_vpax_metrics("ds-otif", otif_metrics)
    store.write_vpax_metrics("ds-fin", fin_metrics)
    store.write_vpax_metrics("ds-legacy", legacy_metrics)
    store.write_vpax_metrics("ds-otif-dev", dev_pbix_metrics)

    state = {
        "schema_version": "1.1",
        "updated_at": "2026-12-30T08:30:00Z",
        "workspaces": {
            "ws-core": {
                "id": "ws-core",
                "name": "Enterprise Core Semantic Models",
                "type": "Workspace",
                "capacity_sku": "Fabric F64",
                "is_dedicated": True,
                "is_read_only": False,
                "users": [
                    {"displayName": "Clara Vance", "principalType": "User", "groupUserAccessRight": "Admin"},
                    {"displayName": "BI Platform Engineering", "principalType": "Group", "groupUserAccessRight": "Contributor"},
                ],
                "last_scanned": "2026-11-14T20:30:00Z",
            },
            "ws-sc": {
                "id": "ws-sc",
                "name": "Supply Chain & Procurement Analytics",
                "type": "Workspace",
                "capacity_sku": "Fabric F64",
                "is_dedicated": True,
                "is_read_only": False,
                "users": [
                    {"displayName": "Marcus Lindqvist", "principalType": "User", "groupUserAccessRight": "Member"},
                    {"displayName": "Global Supply Chain Analysts", "principalType": "Group", "groupUserAccessRight": "Viewer"},
                ],
                "last_scanned": "2026-11-14T20:30:00Z",
            },
            "ws-fin": {
                "id": "ws-fin",
                "name": "Corporate Finance & FP&A",
                "type": "Workspace",
                "capacity_sku": "Premium P1",
                "is_dedicated": True,
                "is_read_only": False,
                "users": [
                    {"displayName": "Elena Rostova", "principalType": "User", "groupUserAccessRight": "Admin"},
                ],
                "last_scanned": "2026-11-14T20:30:00Z",
            },
            "ws-sc-dev": {
                "id": "ws-sc-dev",
                "name": "Supply Chain - DEV",
                "type": "Workspace",
                "capacity_sku": "Shared (Pro)",
                "is_dedicated": False,
                "is_read_only": False,
                "users": [
                    {"displayName": "Clara Vance", "principalType": "User", "groupUserAccessRight": "Admin"},
                    {"displayName": "Regional Supply Planners", "principalType": "Group", "groupUserAccessRight": "Contributor"},
                ],
                "last_scanned": "2026-11-14T20:30:00Z",
            },
        },
        "models": {
            "ds-otif": {
                "id": "ds-otif",
                "name": "Global Supply Chain & OTIF Core",
                "workspace_id": "ws-core",
                "workspace": "Enterprise Core Semantic Models",
                "configured_by": "clara.vance@northwind-global.example",
                "last_refresh": {"status": "Completed", "end_time": "2026-12-30T06:12:00Z"},
                "refresh_history": otif_refreshes,
                "refresh_schedule": {
                    "enabled": True,
                    "days": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
                    "times": ["05:30", "13:30"],
                    "localTimeZoneId": "UTC",
                },
                "vpax": summary_from_vpax(otif_metrics),
                "model_size_status": "ok",
                "permissions": core_principals,
                "workspace_users": [
                    {"displayName": "Regional Supply Planners", "principalType": "Group", "groupUserAccessRight": "Contributor"},
                    {"displayName": "BI Platform Engineering", "principalType": "Group", "groupUserAccessRight": "Admin"},
                    {"displayName": "Executive SteerCo Viewers", "principalType": "Group", "groupUserAccessRight": "Viewer"},
                ],
                "definition_status": "ok",
            },
            "ds-otif-dev": {
                "id": "ds-otif-dev",
                "name": "Global Supply Chain & OTIF Core (DEV)",
                "workspace_id": "ws-sc-dev",
                "workspace": "Supply Chain - DEV",
                "configured_by": "clara.vance@northwind-global.example",
                "target_storage_mode": "Local .pbix (PBIX Fallback)",
                "last_refresh": {"status": "Completed", "end_time": "2026-12-29T18:05:00Z"},
                "vpax": summary_from_vpax(dev_pbix_metrics),
                "permissions": [
                    {"displayName": "Clara Vance", "principalType": "User", "datasetUserAccessRight": "Admin"},
                ],
                "workspace_users": [],
                "definition_status": "ok",
                "definition_source": "pro_pbix_export",
            },
            "ds-fin": {
                "id": "ds-fin",
                "name": "Group Working Capital & Margin",
                "workspace_id": "ws-fin",
                "workspace": "Corporate Finance & FP&A",
                "configured_by": "elena.rostova@northwind-global.example",
                "last_refresh": {"status": "Completed", "end_time": "2026-12-30T05:45:00Z"},
                "refresh_history": fin_refreshes,
                "refresh_schedule": {
                    "enabled": True,
                    "days": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"],
                    "times": ["05:00"],
                    "localTimeZoneId": "UTC",
                },
                "vpax": summary_from_vpax(fin_metrics),
                "model_size_status": "ok",
                "permissions": [
                    {"displayName": "Elena Rostova", "principalType": "User", "datasetUserAccessRight": "Admin"},
                    {"displayName": "FP&A Controllers", "principalType": "Group", "datasetUserAccessRight": "ReadExplore"},
                ],
                "workspace_users": [],
                "definition_status": "ok",
            },
            "ds-legacy": {
                "id": "ds-legacy",
                "name": "Regional Vendor Spend Tracker",
                "workspace_id": "ws-sc",
                "workspace": "Supply Chain & Procurement Analytics",
                "configured_by": "marcus.lindqvist@northwind-global.example",
                "last_refresh": {"status": "Failed", "end_time": "2026-12-29T23:10:00Z"},
                "refresh_history": legacy_refreshes,
                "refresh_schedule": {
                    "enabled": True,
                    "days": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
                    "times": ["22:00"],
                    "localTimeZoneId": "UTC",
                },
                "vpax": summary_from_vpax(legacy_metrics),
                "model_size_status": "ok",
                "permissions": [],
                "workspace_users": [],
                "definition_status": "ok",
            },
        },
        "reports": {
            "r-1": {
                "id": "r-1",
                "name": "Executive OTIF & Carrier Performance",
                "workspace_id": "ws-sc",
                "workspace": "Supply Chain & Procurement Analytics",
                "dataset_id": "ds-otif",
                "report_type": "PowerBIReport",
                "layout_status": "ok",
            },
            "r-2": {
                "id": "r-2",
                "name": "Warehouse Dispatch & Inventory Monitor",
                "workspace_id": "ws-sc",
                "workspace": "Supply Chain & Procurement Analytics",
                "dataset_id": "ds-otif",
                "report_type": "PowerBIReport",
                "layout_status": "ok",
            },
            "r-3": {
                "id": "r-3",
                "name": "CFO Monthly Margin & Cashflow Pack",
                "workspace_id": "ws-fin",
                "workspace": "Corporate Finance & FP&A",
                "dataset_id": "ds-fin",
                "report_type": "PowerBIReport",
                "layout_status": "ok",
            },
            "r-4": {
                "id": "r-4",
                "name": "Vendor Rebate & Spend Variance",
                "workspace_id": "ws-sc",
                "workspace": "Supply Chain & Procurement Analytics",
                "dataset_id": "ds-legacy",
                "report_type": "PowerBIReport",
                "layout_status": "ok",
            },
        },
        "dataflows": {
            "df-raw-erp": {
                "id": "df-raw-erp",
                "name": "Raw S/4HANA Master Staging",
                "description": "Layer-2 staging Dataflow extracting raw MARA & LFA1 master tables via parameterized Native SQL.",
                "generation": 1,
                "workspace_id": "ws-core",
                "workspace": "Enterprise Core Semantic Models",
                "definition_status": "ok",
            },
            "df-1": {
                "id": "df-1",
                "name": "Master Vendor & Material Harmonization",
                "description": "Centralized Power Query Dataflow harmonizing staged S/4HANA master records across regions.",
                "generation": 1,
                "workspace_id": "ws-core",
                "workspace": "Enterprise Core Semantic Models",
                "definition_status": "ok",
            },
            "df-gen2-inv": {
                "id": "df-gen2-inv",
                "name": "Warehouse Daily Inventory Ingestion (Gen2)",
                "description": "Fabric Dataflow Gen2 ingesting WMS stock snapshots into OneLake Lakehouse lh_supply_chain_gold.",
                "generation": 2,
                "workspace_id": "ws-core",
                "workspace": "Enterprise Core Semantic Models",
                "definition_status": "ok",
            },
        },
        "fabric_items": {
            "lh-sc-bronze": {
                "id": "lh-sc-bronze",
                "name": "lh_supply_chain_bronze",
                "type": "Lakehouse",
                "description": "Raw OneLake landing zone for ERP deliveries and WMS stock feeds.",
                "workspace_id": "ws-core",
                "workspace": "Enterprise Core Semantic Models",
            },
            "lh-sc-silver": {
                "id": "lh-sc-silver",
                "name": "lh_supply_chain_silver",
                "type": "Lakehouse",
                "description": "Conformed Silver Delta tables deduplicated by PySpark ETL.",
                "workspace_id": "ws-core",
                "workspace": "Enterprise Core Semantic Models",
            },
            "lh-sc-gold": {
                "id": "lh-sc-gold",
                "name": "lh_supply_chain_gold",
                "type": "Lakehouse",
                "description": "Curated OneLake Delta tables for daily warehouse inventory snapshots.",
                "workspace_id": "ws-core",
                "workspace": "Enterprise Core Semantic Models",
            },
            "wh-fin-gold": {
                "id": "wh-fin-gold",
                "name": "wh_finance_gold",
                "type": "Warehouse",
                "description": "Gold Finance Fabric Warehouse serving consolidated GL margin views.",
                "workspace_id": "ws-fin",
                "workspace": "Corporate Finance & FP&A",
            },
            "nb-01-bronze-silver": {
                "id": "nb-01-bronze-silver",
                "name": "nb_01_bronze_to_silver_deliveries",
                "type": "Notebook",
                "description": "PySpark cleansing notebook from Bronze ERP & WMS landing tables to Silver Delta.",
                "workspace_id": "ws-core",
                "workspace": "Enterprise Core Semantic Models",
            },
            "nb-02-silver-gold": {
                "id": "nb-02-silver-gold",
                "name": "nb_02_silver_to_gold_otif",
                "type": "Notebook",
                "description": "Spark SQL MERGE INTO notebook publishing Gold Direct Lake inventory snapshots.",
                "workspace_id": "ws-core",
                "workspace": "Enterprise Core Semantic Models",
            },
        },
        "lakehouse_tables": {
            "lh-sc-bronze:raw_wms_inventory": {
                "id": "lh-sc-bronze:raw_wms_inventory",
                "name": "raw_wms_inventory",
                "schema": "bronze",
                "lakehouse_id": "lh-sc-bronze",
                "lakehouse_name": "lh_supply_chain_bronze",
                "workspace_id": "ws-core",
                "workspace": "Enterprise Core Semantic Models",
                "item_type": "Lakehouse",
                "format": "Delta",
                "location": "Tables/bronze/raw_wms_inventory",
            },
            "lh-sc-bronze:raw_erp_deliveries": {
                "id": "lh-sc-bronze:raw_erp_deliveries",
                "name": "raw_erp_deliveries",
                "schema": "bronze",
                "lakehouse_id": "lh-sc-bronze",
                "lakehouse_name": "lh_supply_chain_bronze",
                "workspace_id": "ws-core",
                "workspace": "Enterprise Core Semantic Models",
                "item_type": "Lakehouse",
                "format": "Delta",
                "location": "Tables/bronze/raw_erp_deliveries",
            },
            "lh-sc-silver:clean_inventory_snapshots": {
                "id": "lh-sc-silver:clean_inventory_snapshots",
                "name": "clean_inventory_snapshots",
                "schema": "silver",
                "lakehouse_id": "lh-sc-silver",
                "lakehouse_name": "lh_supply_chain_silver",
                "workspace_id": "ws-core",
                "workspace": "Enterprise Core Semantic Models",
                "item_type": "Lakehouse",
                "format": "Delta",
                "location": "Tables/silver/clean_inventory_snapshots",
            },
            "lh-sc-silver:clean_deliveries": {
                "id": "lh-sc-silver:clean_deliveries",
                "name": "clean_deliveries",
                "schema": "silver",
                "lakehouse_id": "lh-sc-silver",
                "lakehouse_name": "lh_supply_chain_silver",
                "workspace_id": "ws-core",
                "workspace": "Enterprise Core Semantic Models",
                "item_type": "Lakehouse",
                "format": "Delta",
                "location": "Tables/silver/clean_deliveries",
            },
            "lh-sc-gold:fact_inventory_daily": {
                "id": "lh-sc-gold:fact_inventory_daily",
                "name": "fact_inventory_daily",
                "schema": "gold",
                "lakehouse_id": "lh-sc-gold",
                "lakehouse_name": "lh_supply_chain_gold",
                "workspace_id": "ws-core",
                "workspace": "Enterprise Core Semantic Models",
                "item_type": "Lakehouse",
                "format": "Delta",
                "location": "Tables/gold/fact_inventory_daily",
            },
            "wh-fin-gold:v_fact_gl_margin": {
                "id": "wh-fin-gold:v_fact_gl_margin",
                "name": "v_fact_gl_margin",
                "schema": "mart",
                "lakehouse_id": "wh-fin-gold",
                "lakehouse_name": "wh_finance_gold",
                "workspace_id": "ws-fin",
                "workspace": "Corporate Finance & FP&A",
                "item_type": "Warehouse",
                "format": "SQL View",
                "location": "mart.v_fact_gl_margin",
            },
        },
        "fabric_notebooks": {},
        "dataset_dataflow_links": {
            "ds-otif": [
                {"dataflow_id": "df-1", "workspace_id": "ws-core"},
            ],
        },
        "errors": [],
    }

    # Parse 2 realistic Fabric Notebooks (Bronze -> Silver PySpark + Silver -> Gold Spark SQL MERGE)
    nb1_source = (
        "# Fabric notebook source\n"
        "# METADATA ********************\n"
        "# META {\n"
        '# META   "kernel_info": {"name": "synapse_pyspark"},\n'
        '# META   "dependencies": {"lakehouse": {"default_lakehouse_name": "lh_supply_chain_silver", "default_lakehouse": "lh-sc-silver"}}\n'
        "# META }\n"
        "# CELL ********************\n"
        "from pyspark.sql import functions as F\n\n"
        'df_raw_inv = spark.read.table("lh_supply_chain_bronze.raw_wms_inventory")\n'
        'df_raw_del = spark.read.table("lh_supply_chain_bronze.raw_erp_deliveries")\n\n'
        "df_clean_inv = (\n"
        '    df_raw_inv.filter(F.col("StockQty") >= 0)\n'
        '    .dropDuplicates(["SnapshotDate", "PlantCode", "MaterialKey"])\n'
        ")\n"
        'df_clean_inv.write.format("delta").mode("overwrite").saveAsTable("lh_supply_chain_silver.clean_inventory_snapshots")\n\n'
        'df_clean_del = df_raw_del.filter(F.col("DeliveryStatus") == "C")\n'
        'df_clean_del.write.format("delta").mode("overwrite").saveAsTable("lh_supply_chain_silver.clean_deliveries")\n'
    )
    nb2_source = (
        "# Fabric notebook source\n"
        "# METADATA ********************\n"
        "# META {\n"
        '# META   "kernel_info": {"name": "synapse_pyspark"},\n'
        '# META   "dependencies": {"lakehouse": {"default_lakehouse_name": "lh_supply_chain_gold", "default_lakehouse": "lh-sc-gold"}}\n'
        "# META }\n"
        "# CELL ********************\n"
        "# MAGIC %%sql\n"
        "# MAGIC MERGE INTO lh_supply_chain_gold.fact_inventory_daily AS tgt\n"
        "# MAGIC USING (\n"
        "# MAGIC     SELECT\n"
        "# MAGIC         inv.SnapshotDate,\n"
        "# MAGIC         inv.PlantCode,\n"
        "# MAGIC         inv.MaterialKey,\n"
        "# MAGIC         inv.StockQty,\n"
        "# MAGIC         inv.StockValueEUR\n"
        "# MAGIC     FROM lh_supply_chain_silver.clean_inventory_snapshots AS inv\n"
        "# MAGIC     LEFT JOIN lh_supply_chain_silver.clean_deliveries AS del\n"
        "# MAGIC         ON inv.PlantCode = del.PlantCode AND inv.MaterialKey = del.MaterialKey\n"
        "# MAGIC ) AS src\n"
        "# MAGIC ON tgt.SnapshotDate = src.SnapshotDate\n"
        "# MAGIC    AND tgt.PlantCode = src.PlantCode\n"
        "# MAGIC    AND tgt.MaterialKey = src.MaterialKey\n"
        "# MAGIC WHEN MATCHED THEN UPDATE SET *\n"
        "# MAGIC WHEN NOT MATCHED THEN INSERT *;\n"
    )
    nb1_parsed = parse_notebook_content({"notebook-content.py": nb1_source}, notebook_name="nb_01_bronze_to_silver_deliveries")
    nb2_parsed = parse_notebook_content({"notebook-content.py": nb2_source}, notebook_name="nb_02_silver_to_gold_otif")
    nb2_parsed["language"] = "sql"
    state["fabric_notebooks"]["nb-01-bronze-silver"] = {
        "id": "nb-01-bronze-silver",
        "name": "nb_01_bronze_to_silver_deliveries",
        "workspace_id": "ws-core",
        "workspace": "Enterprise Core Semantic Models",
        **{k: nb1_parsed[k] for k in ("language", "default_lakehouse", "default_lakehouse_id", "reads", "writes", "code_preview", "cell_count")},
        "definition_status": "ok",
    }
    state["fabric_notebooks"]["nb-02-silver-gold"] = {
        "id": "nb-02-silver-gold",
        "name": "nb_02_silver_to_gold_otif",
        "workspace_id": "ws-core",
        "workspace": "Enterprise Core Semantic Models",
        **{k: nb2_parsed[k] for k in ("language", "default_lakehouse", "default_lakehouse_id", "reads", "writes", "code_preview", "cell_count")},
        "definition_status": "ok",
    }
    store.save(state)

    # Write Dataflow Gen1 (L2 staging -> L1 harmonized) & Fabric Dataflow Gen2 definitions
    store.write_dataflow_definition(
        "df-raw-erp",
        {
            "name": "Raw S/4HANA Master Staging",
            "description": "Layer-2 staging Dataflow extracting raw MARA & LFA1 master tables via parameterized Native SQL.",
            "entities": [
                {
                    "name": "RawMaterials",
                    "description": "Raw SAP MARA material extraction.",
                    "attributes": [
                        {"name": "MaterialKey", "dataType": "string"},
                        {"name": "MaterialDescription", "dataType": "string"},
                        {"name": "ProductFamily", "dataType": "string"},
                        {"name": "DeletionFlag", "dataType": "string"},
                    ],
                }
            ],
            "pbi:mashup": {
                "document": (
                    "section Section1;\n"
                    "shared SapClient = \"100\" meta [IsParameterQuery=true, Type=\"Text\"];\n"
                    "shared RawMaterials = let\n"
                    "    Source = Sql.Database(\"hana-sql-bridge.northwind.internal\", \"S4P\"),\n"
                    "    Extracted = Value.NativeQuery(Source, \"SELECT MANDT, MATNR AS MaterialKey, MAKTX AS MaterialDescription, SPART AS ProductFamily, LVORM AS DeletionFlag FROM sapsr3.MARA WHERE MANDT = '\" & SapClient & \"'\"),\n"
                    "    #\"Removed Client Col\" = Table.RemoveColumns(Extracted, {\"MANDT\"})\n"
                    "in\n"
                    "    #\"Removed Client Col\";\n"
                )
            },
        },
    )

    store.write_dataflow_definition(
        "df-1",
        {
            "name": "Master Vendor & Material Harmonization",
            "description": "Centralized Power Query Dataflow harmonizing staged S/4HANA master records across regions.",
            "entities": [
                {
                    "name": "HarmonizedMaterials",
                    "description": "Cleaned global material master with ABC velocity classification.",
                    "attributes": [
                        {"name": "MaterialKey", "dataType": "string"},
                        {"name": "MaterialDescription", "dataType": "string"},
                        {"name": "ProductFamily", "dataType": "string"},
                    ],
                },
                {
                    "name": "HarmonizedVendors",
                    "description": "Deduplicated global supplier master with DUNS hierarchy.",
                    "attributes": [
                        {"name": "VendorKey", "dataType": "string"},
                        {"name": "VendorName", "dataType": "string"},
                    ],
                },
            ],
            "pbi:mashup": {
                "document": (
                    "section Section1;\n"
                    "shared HarmonizedMaterials = let\n"
                    "    Source = PowerPlatform.Dataflows(null),\n"
                    "    Workspaces = Source{[Id=\"Workspaces\"]}[Data],\n"
                    "    Ws = Workspaces{[workspaceId=\"ws-core\"]}[Data],\n"
                    "    StagingDf = Ws{[dataflowId=\"df-raw-erp\"]}[Data],\n"
                    "    RawMaterials = StagingDf{[entity=\"RawMaterials\"]}[Data],\n"
                    "    #\"Filtered Active\" = Table.SelectRows(RawMaterials, each [DeletionFlag] = null),\n"
                    "    #\"Trimmed Codes\" = Table.TransformColumns(#\"Filtered Active\", {{\"MaterialKey\", Text.Trim, type text}})\n"
                    "in\n"
                    "    #\"Trimmed Codes\";\n"
                    "shared HarmonizedVendors = let\n"
                    "    Source = SapHana.Database(\"hana-ent-prod.northwind.internal:30015\"),\n"
                    "    VendorView = Source{[Name=\"CV_MD_VENDOR_GLOBAL\"]}[Data],\n"
                    "    #\"Uppercased Names\" = Table.TransformColumns(VendorView, {{\"VendorName\", Text.Upper, type text}})\n"
                    "in\n"
                    "    #\"Uppercased Names\";\n"
                )
            },
        },
    )

    store.write_dataflow_definition(
        "df-gen2-inv",
        {
            "format": "FabricDataflowGen2",
            "mashup_pq": (
                "section Section1;\n"
                "shared fact_inventory_daily = let\n"
                "    Source = Snowflake.Databases(\"northwind.eu-central-1.snowflakecomputing.com\", \"WH_ENTERPRISE\"),\n"
                "    Db = Source{[Name=\"EDW_CORE\"]}[Data],\n"
                "    RawStock = Db{[Name=\"V_WMS_DAILY_STOCK\"]}[Data],\n"
                "    #\"Filtered Positive Stock\" = Table.SelectRows(RawStock, each [StockQty] >= 0)\n"
                "in\n"
                "    #\"Filtered Positive Stock\";\n"
            ),
            "query_metadata": {
                "formatVersion": "202502",
                "queriesMetadata": {
                    "fact_inventory_daily": {
                        "queryId": "q-inv-1",
                        "queryName": "fact_inventory_daily",
                        "loadEnabled": True,
                        "destinationSettings": {
                            "kind": "Lakehouse",
                            "workspaceId": "ws-core",
                            "itemId": "lh-sc-gold",
                            "itemName": "lh_supply_chain_gold",
                            "schemaName": "gold",
                            "tableName": "fact_inventory_daily",
                            "updateMethod": "Replace",
                        },
                    }
                },
            },
        },
    )

    # Model 1: Global Supply Chain & OTIF Core (2 Fact Tables + Dataflow Gen1 + Direct Lake + Multi-Folder DAX)
    store.write_tmdl_bundle(
        "Global Supply Chain & OTIF Core",
        "ds-otif",
        {
            "definition/model.tmdl": "model Model\n\tculture: en-US\n",
            "definition/expressions.tmdl": (
                "/// Production SAP HANA Calculation View endpoint.\n"
                "expression pHanaServer = \"hana-ent-prod.northwind.internal:30015\" meta [IsParameterQuery=true, Type=\"Text\"]\n\n"
                "/// Shared OneLake SQL Analytics Endpoint for Direct Lake tables.\n"
                "expression DatabaseQuery =\n"
                "\t\tlet\n"
                "\t\t\tdatabase = Sql.Database(\"onelake-sc-prod.datawarehouse.fabric.microsoft.com\", \"lh_supply_chain_gold\")\n"
                "\t\tin\n"
                "\t\t\tdatabase\n"
            ),
            "definition/relationships.tmdl": (
                "relationship r_cal\n\tfromColumn: 'Fact Deliveries'.DeliveryDate\n\ttoColumn: 'Dim Calendar'.Date\n"
                "relationship r_cust\n\tfromColumn: 'Fact Deliveries'.CustomerKey\n\ttoColumn: 'Dim Customer'.CustomerKey\n"
                "relationship r_plant\n\tfromColumn: 'Fact Deliveries'.PlantCode\n\ttoColumn: 'Dim Plant'.PlantCode\n"
                "relationship r_mat\n\tfromColumn: 'Fact Deliveries'.MaterialKey\n\ttoColumn: 'Dim Material'.MaterialKey\n"
                "relationship r_inv_cal\n\tfromColumn: 'Fact Inventory Snapshots'.SnapshotDate\n\ttoColumn: 'Dim Calendar'.Date\n"
                "relationship r_inv_plant\n\tfromColumn: 'Fact Inventory Snapshots'.PlantCode\n\ttoColumn: 'Dim Plant'.PlantCode\n"
                "relationship r_inv_mat\n\tfromColumn: 'Fact Inventory Snapshots'.MaterialKey\n\ttoColumn: 'Dim Material'.MaterialKey\n"
            ),
            "definition/roles/Regional_Director.tmdl": (
                "role 'Regional Supply Director'\n"
                "\tmodelPermission: read\n"
                "\ttablePermission 'Dim Plant' = 'Dim Plant'[RegionEmail] == USERPRINCIPALNAME()\n"
            ),
            "definition/tables/DimCalendar.tmdl": (
                "/// Shared corporate fiscal & ISO calendar dimension (2022-2028).\n"
                "table 'Dim Calendar'\n"
                "\tcolumn Date\n\t\tdataType: dateTime\n\t\tformatString: yyyy-mm-dd\n\t\tsourceColumn: Date\n\t\tdescription: Primary calendar date key\n"
                "\tcolumn FiscalYear\n\t\tdataType: string\n\t\tsourceColumn: FiscalYear\n"
                "\tcolumn YearMonth\n\t\tdataType: string\n\t\tsortByColumn: YearMonthSort\n\t\tsourceColumn: YearMonth\n"
                "\tcolumn YearMonthSort\n\t\tdataType: int64\n\t\tisHidden\n\t\tsourceColumn: YearMonthSort\n"
                "\thierarchy 'Fiscal Calendar'\n\t\tlevel FiscalYear\n\t\tlevel YearMonth\n\t\tlevel Date\n"
                "\tpartition 'Dim Calendar' = m\n\t\tmode: import\n\t\tsource =\n"
                "\t\t\tlet\n"
                "\t\t\t\tSource = Snowflake.Databases(\"northwind.eu-central-1.snowflakecomputing.com\", \"WH_ENTERPRISE\"),\n"
                "\t\t\t\tDatabase = Source{[Name=\"EDW_CORE\"]}[Data],\n"
                "\t\t\t\t#\"Selected View\" = Database{[Name=\"DIM_CALENDAR_ISO\"]}[Data],\n"
                "\t\t\t\t#\"Filtered Active Years\" = Table.SelectRows(#\"Selected View\", each [FiscalYear] >= \"FY22\")\n"
                "\t\t\tin\n"
                "\t\t\t\t#\"Filtered Active Years\"\n"
            ),
            "definition/tables/DimCustomer.tmdl": (
                "/// Harmonized B2B customer accounts and service-level tiers.\n"
                "table 'Dim Customer'\n"
                "\tcolumn CustomerKey\n\t\tdataType: int64\n\t\tsourceColumn: CustomerKey\n"
                "\tcolumn CustomerName\n\t\tdataType: string\n\t\tsourceColumn: CustomerName\n"
                "\tcolumn ServiceTier\n\t\tdataType: string\n\t\tsourceColumn: ServiceTier\n"
                "\tcolumn Country\n\t\tdataType: string\n\t\tsourceColumn: Country\n"
                "\tpartition 'Dim Customer' = m\n\t\tmode: import\n\t\tsource =\n"
                "\t\t\tlet\n"
                "\t\t\t\tSource = Snowflake.Databases(\"northwind.eu-central-1.snowflakecomputing.com\", \"WH_ENTERPRISE\"),\n"
                "\t\t\t\tView = Source{[Name=\"DIM_CUSTOMER_MDM\"]}[Data],\n"
                "\t\t\t\t#\"Renamed Columns\" = Table.RenameColumns(View, {{\"CUST_ID\", \"CustomerKey\"}})\n"
                "\t\t\tin\n"
                "\t\t\t\t#\"Renamed Columns\"\n"
            ),
            "definition/tables/DimPlant.tmdl": (
                "/// Manufacturing plants and distribution hubs with RLS ownership mapping.\n"
                "table 'Dim Plant'\n"
                "\tcolumn PlantCode\n\t\tdataType: string\n\t\tsourceColumn: PlantCode\n"
                "\tcolumn PlantName\n\t\tdataType: string\n\t\tsourceColumn: PlantName\n"
                "\tcolumn Region\n\t\tdataType: string\n\t\tsourceColumn: Region\n"
                "\tcolumn RegionEmail\n\t\tdataType: string\n\t\tisHidden\n\t\tsourceColumn: RegionEmail\n"
                "\tpartition 'Dim Plant' = m\n\t\tmode: import\n\t\tsource =\n"
                "\t\t\tlet\n"
                "\t\t\t\tSource = SapHana.Database(pHanaServer),\n"
                "\t\t\t\tView = Source{[Name=\"CV_MD_PLANT_NETWORK\"]}[Data]\n"
                "\t\t\tin\n"
                "\t\t\t\tView\n"
            ),
            "definition/tables/DimMaterial.tmdl": (
                "/// Product hierarchy, material group, and ABC velocity classification sourced via Corporate Dataflow.\n"
                "table 'Dim Material'\n"
                "\tcolumn MaterialKey\n\t\tdataType: string\n\t\tsourceColumn: MaterialKey\n"
                "\tcolumn MaterialDescription\n\t\tdataType: string\n\t\tsourceColumn: MaterialDescription\n"
                "\tcolumn ProductFamily\n\t\tdataType: string\n\t\tsourceColumn: ProductFamily\n"
                "\tpartition 'Dim Material' = m\n\t\tmode: import\n\t\tsource =\n"
                "\t\t\tlet\n"
                "\t\t\t\tSource = PowerPlatform.Dataflows(null),\n"
                "\t\t\t\tWorkspaces = Source{[Id=\"Workspaces\"]}[Data],\n"
                "\t\t\t\tWs = Workspaces{[workspaceId=\"ws-core\"]}[Data],\n"
                "\t\t\t\tDf = Ws{[dataflowId=\"df-1\"]}[Data],\n"
                "\t\t\t\tEntity = Df{[entity=\"HarmonizedMaterials\"]}[Data]\n"
                "\t\t\tin\n"
                "\t\t\t\tEntity\n"
            ),
            "definition/tables/FactDeliveries.tmdl": (
                "/// Outbound delivery lines from SAP S/4HANA via HANA Calculation View CV_SD_DELIVERY_OTIF.\n"
                "table 'Fact Deliveries'\n"
                "\t/// Total outbound delivery lines shipped in the selected period.\n"
                "\tmeasure 'Delivery Lines' = COUNTROWS('Fact Deliveries')\n"
                "\t\tformatString: #,##0\n\t\tdisplayFolder: 01. Base Volumes\n"
                "\t/// Total shipped quantity in base unit of measure.\n"
                "\tmeasure 'Shipped Quantity' = SUM('Fact Deliveries'[DeliveredQty])\n"
                "\t\tformatString: #,##0\n\t\tdisplayFolder: 01. Base Volumes\n"
                "\t/// Net commercial value of shipped goods in EUR.\n"
                "\tmeasure 'Shipped Net Value' = SUM('Fact Deliveries'[NetValueEUR])\n"
                "\t\tformatString: #,##0.00 \"EUR\"\n\t\tdisplayFolder: 01. Base Volumes\n"
                "\t/// Lines delivered both On-Time and In-Full against customer requested date.\n"
                "\tmeasure 'OTIF Lines' = CALCULATE([Delivery Lines], 'Fact Deliveries'[IsOnTime] = 1, 'Fact Deliveries'[IsInFull] = 1)\n"
                "\t\tformatString: #,##0\n\t\tdisplayFolder: 02. Service Level KPIs\n"
                "\t/// Core customer service KPI: share of delivery lines arriving on time and in full.\n"
                "\tmeasure 'OTIF %' = DIVIDE([OTIF Lines], [Delivery Lines], 0)\n"
                "\t\tformatString: 0.0%\n\t\tdisplayFolder: 02. Service Level KPIs\n"
                "\t/// Late delivery lines missing promised customer window.\n"
                "\tmeasure 'Late Lines' = CALCULATE([Delivery Lines], 'Fact Deliveries'[IsOnTime] = 0)\n"
                "\t\tformatString: #,##0\n\t\tdisplayFolder: 02. Service Level KPIs\n"
                "\t/// Year-to-date OTIF service rate across fiscal calendar.\n"
                "\tmeasure 'OTIF % YTD' = CALCULATE([OTIF %], DATESYTD('Dim Calendar'[Date]))\n"
                "\t\tformatString: 0.0%\n\t\tdisplayFolder: 03. Time Intelligence\n"
                "\t/// Year-over-year OTIF variance in percentage points.\n"
                "\tmeasure 'OTIF % vs PY' = VAR CurrentOTIF = [OTIF %] VAR PriorOTIF = CALCULATE([OTIF %], SAMEPERIODLASTYEAR('Dim Calendar'[Date])) RETURN IF(NOT ISBLANK(PriorOTIF), CurrentOTIF - PriorOTIF)\n"
                "\t\tformatString: +0.0%;-0.0%;0.0%\n\t\tdisplayFolder: 03. Time Intelligence\n"
                "\t/// Historical experimental scoring measure no longer bound to active reports.\n"
                "\tmeasure 'Legacy Buffer Safety Score' = DIVIDE(SUM('Fact Deliveries'[DeliveredQty]), COUNTROWS('Fact Deliveries'), 0)\n"
                "\t\tformatString: 0.00\n\t\tdisplayFolder: 04. Experimental & Legacy\n"
                "\t/// Retired transit average replaced by carrier scorecard metric.\n"
                "\tmeasure 'Legacy Transit Days Avg' = AVERAGE('Fact Deliveries'[IsOnTime])\n"
                "\t\tformatString: 0.0\n\t\tdisplayFolder: 04. Experimental & Legacy\n"
                "\t/// Unused composite buffer index left over from FY24 pilot.\n"
                "\tmeasure 'Deprecated SLA Buffer Index' = DIVIDE([Legacy Buffer Safety Score], 100, 0)\n"
                "\t\tformatString: 0.00\n\t\tdisplayFolder: 04. Experimental & Legacy\n"
                "\tcolumn DeliveryDate\n\t\tdataType: dateTime\n\t\tsourceColumn: DeliveryDate\n"
                "\tcolumn CustomerKey\n\t\tdataType: int64\n\t\tsourceColumn: CustomerKey\n"
                "\tcolumn PlantCode\n\t\tdataType: string\n\t\tsourceColumn: PlantCode\n"
                "\tcolumn MaterialKey\n\t\tdataType: string\n\t\tsourceColumn: MaterialKey\n"
                "\tcolumn DeliveredQty\n\t\tdataType: double\n\t\tsourceColumn: DeliveredQty\n"
                "\tcolumn NetValueEUR\n\t\tdataType: decimal\n\t\tsourceColumn: NetValueEUR\n"
                "\tcolumn IsOnTime\n\t\tdataType: int64\n\t\tsourceColumn: IsOnTime\n"
                "\tcolumn IsInFull\n\t\tdataType: int64\n\t\tsourceColumn: IsInFull\n"
                "\tcolumn RawSapBatchId\n\t\tdataType: string\n\t\tsourceColumn: RawSapBatchId\n\t\tdescription: Technical SAP IDoc batch identifier not used in reporting\n"
                "\tcolumn TempMigrationFlag\n\t\tdataType: int64\n\t\tsourceColumn: TempMigrationFlag\n\t\tdescription: Temporary S/4HANA cutover flag retained after migration\n"
                "\tcolumn OldRegionCode\n\t\tdataType: string\n\t\tsourceColumn: OldRegionCode\n\t\tdescription: Superseded legacy region code replaced by Dim Plant[Region]\n"
                "\tcolumn StagingLoadTimestamp\n\t\tdataType: dateTime\n\t\tsourceColumn: StagingLoadTimestamp\n\t\tdescription: Internal ETL audit load timestamp\n"
                "\tcolumn LegacyCarrierMemo\n\t\tdataType: string\n\t\tsourceColumn: LegacyCarrierMemo\n\t\tdescription: Deprecated SAP delivery note text column retained from legacy extractor\n"
                "\tpartition 'Fact Deliveries' = m\n\t\tmode: import\n\t\tsource =\n"
                "\t\t\tlet\n"
                "\t\t\t\tSource = SapHana.Database(pHanaServer),\n"
                "\t\t\t\tNavigation = Source{[Name=\"CV_SD_DELIVERY_OTIF\"]}[Data],\n"
                "\t\t\t\t#\"Filtered Completed\" = Table.SelectRows(Navigation, each [DeliveryStatus] = \"C\"),\n"
                "\t\t\t\t#\"Typed Columns\" = Table.TransformColumnTypes(#\"Filtered Completed\", {{\"NetValueEUR\", Currency.Type}})\n"
                "\t\t\tin\n"
                "\t\t\t\t#\"Typed Columns\"\n"
            ),
            "definition/tables/FactInventorySnapshots.tmdl": (
                "/// Daily warehouse stock-on-hand Delta table in OneLake (Direct Lake mode).\n"
                "table 'Fact Inventory Snapshots'\n"
                "\t/// Latest stock on hand across selected warehouse hubs.\n"
                "\tmeasure 'Stock On Hand Value' = CALCULATE(SUM('Fact Inventory Snapshots'[StockValueEUR]), LASTDATE('Dim Calendar'[Date]))\n"
                "\t\tformatString: #,##0 \"EUR\"\n\t\tdisplayFolder: 01. Inventory KPIs\n"
                "\tcolumn SnapshotDate\n\t\tdataType: dateTime\n\t\tsourceColumn: SnapshotDate\n"
                "\tcolumn PlantCode\n\t\tdataType: string\n\t\tsourceColumn: PlantCode\n"
                "\tcolumn MaterialKey\n\t\tdataType: string\n\t\tsourceColumn: MaterialKey\n"
                "\tcolumn StockQty\n\t\tdataType: double\n\t\tsourceColumn: StockQty\n"
                "\tcolumn StockValueEUR\n\t\tdataType: decimal\n\t\tsourceColumn: StockValueEUR\n"
                "\tpartition 'Fact Inventory Snapshots' = entity\n"
                "\t\tmode: directLake\n"
                "\t\tsource\n"
                "\t\t\tentityName: fact_inventory_daily\n"
                "\t\t\tschemaName: gold\n"
                "\t\t\texpressionSource: DatabaseQuery\n"
            ),
        },
    )

    # Model 1b: Global Supply Chain & OTIF Core (DEV) in Power BI Pro workspace (3 realistic diffs vs PROD)
    store.write_tmdl_bundle(
        "Global Supply Chain & OTIF Core (DEV)",
        "ds-otif-dev",
        {
            "definition/model.tmdl": "model Model\n\tculture: en-US\n",
            "definition/relationships.tmdl": (
                "relationship r_cal\n\tfromColumn: 'Fact Deliveries'.DeliveryDate\n\ttoColumn: 'Dim Calendar'.Date\n"
                "relationship r_cust\n\tfromColumn: 'Fact Deliveries'.CustomerKey\n\ttoColumn: 'Dim Customer'.CustomerKey\n"
                "relationship r_plant\n\tfromColumn: 'Fact Deliveries'.SiteCode\n\ttoColumn: 'Dim Plant'.SiteCode\n"
                "relationship r_mat\n\tfromColumn: 'Fact Deliveries'.MaterialKey\n\ttoColumn: 'Dim Material'.MaterialKey\n"
            ),
            "definition/tables/DimCalendar.tmdl": (
                "/// Shared corporate fiscal & ISO calendar dimension (2022-2028).\n"
                "table 'Dim Calendar'\n"
                "\tcolumn Date\n\t\tdataType: dateTime\n\t\tformatString: yyyy-mm-dd\n\t\tsourceColumn: Date\n"
                "\tcolumn FiscalYear\n\t\tdataType: string\n\t\tsourceColumn: FiscalYear\n"
                "\tcolumn YearMonth\n\t\tdataType: string\n\t\tsourceColumn: YearMonth\n"
                "\tpartition 'Dim Calendar' = m\n\t\tmode: import\n\t\tsource =\n"
                "\t\t\tlet\n"
                "\t\t\t\tSource = Snowflake.Databases(\"northwind.eu-central-1.snowflakecomputing.com\", \"WH_ENTERPRISE\"),\n"
                "\t\t\t\tDatabase = Source{[Name=\"EDW_CORE\"]}[Data],\n"
                "\t\t\t\t#\"Selected View\" = Database{[Name=\"DIM_CALENDAR_ISO\"]}[Data]\n"
                "\t\t\tin\n"
                "\t\t\t\t#\"Selected View\"\n"
            ),
            "definition/tables/DimCustomer.tmdl": (
                "table 'Dim Customer'\n"
                "\tcolumn CustomerKey\n\t\tdataType: int64\n\t\tsourceColumn: CustomerKey\n"
                "\tcolumn CustomerName\n\t\tdataType: string\n\t\tsourceColumn: CustomerName\n"
                "\tcolumn ServiceTier\n\t\tdataType: string\n\t\tsourceColumn: ServiceTier\n"
                "\tcolumn Country\n\t\tdataType: string\n\t\tsourceColumn: Country\n"
                "\tpartition 'Dim Customer' = m\n\t\tmode: import\n\t\tsource =\n"
                "\t\t\tlet\n"
                "\t\t\t\tSource = Snowflake.Databases(\"northwind.eu-central-1.snowflakecomputing.com\", \"WH_ENTERPRISE\"),\n"
                "\t\t\t\tView = Source{[Name=\"DIM_CUSTOMER_MDM\"]}[Data]\n"
                "\t\t\tin\n"
                "\t\t\t\tView\n"
            ),
            "definition/tables/DimPlant.tmdl": (
                "/// Manufacturing plants and distribution hubs (DEV rename: PlantCode -> SiteCode).\n"
                "table 'Dim Plant'\n"
                "\tcolumn SiteCode\n\t\tdataType: string\n\t\tsourceColumn: SiteCode\n"
                "\tcolumn PlantName\n\t\tdataType: string\n\t\tsourceColumn: PlantName\n"
                "\tcolumn Region\n\t\tdataType: string\n\t\tsourceColumn: Region\n"
                "\tpartition 'Dim Plant' = m\n\t\tmode: import\n\t\tsource =\n"
                "\t\t\tlet\n"
                "\t\t\t\tSource = SapHana.Database(\"hana-ent-prod.northwind.internal:30015\"),\n"
                "\t\t\t\tView = Source{[Name=\"CV_MD_PLANT_NETWORK\"]}[Data]\n"
                "\t\t\tin\n"
                "\t\t\t\tView\n"
            ),
            "definition/tables/DimMaterial.tmdl": (
                "table 'Dim Material'\n"
                "\tcolumn MaterialKey\n\t\tdataType: string\n\t\tsourceColumn: MaterialKey\n"
                "\tcolumn MaterialDescription\n\t\tdataType: string\n\t\tsourceColumn: MaterialDescription\n"
                "\tcolumn ProductFamily\n\t\tdataType: string\n\t\tsourceColumn: ProductFamily\n"
                "\tpartition 'Dim Material' = m\n\t\tmode: import\n\t\tsource =\n"
                "\t\t\tlet\n"
                "\t\t\t\tSource = SapHana.Database(\"hana-ent-prod.northwind.internal:30015\"),\n"
                "\t\t\t\tView = Source{[Name=\"CV_MD_MATERIAL\"]}[Data]\n"
                "\t\t\tin\n"
                "\t\t\t\tView\n"
            ),
            "definition/tables/FactDeliveries.tmdl": (
                "/// DEV candidate release: modified OTIF %, renamed PlantCode -> SiteCode, new OTIF Target Variance.\n"
                "table 'Fact Deliveries'\n"
                "\tmeasure 'Delivery Lines' = COUNTROWS('Fact Deliveries')\n"
                "\t\tformatString: #,##0\n\t\tdisplayFolder: 01. Base Volumes\n"
                "\tmeasure 'Shipped Quantity' = SUM('Fact Deliveries'[DeliveredQty])\n"
                "\t\tformatString: #,##0\n\t\tdisplayFolder: 01. Base Volumes\n"
                "\tmeasure 'Shipped Net Value' = SUM('Fact Deliveries'[NetValueEUR])\n"
                "\t\tformatString: #,##0.00 \"EUR\"\n\t\tdisplayFolder: 01. Base Volumes\n"
                "\tmeasure 'OTIF Lines' = CALCULATE([Delivery Lines], 'Fact Deliveries'[IsOnTime] = 1, 'Fact Deliveries'[IsInFull] = 1)\n"
                "\t\tformatString: #,##0\n\t\tdisplayFolder: 02. Service Level KPIs\n"
                "\t/// Modified in DEV: uses COALESCE to treat empty periods as 0.0%.\n"
                "\tmeasure 'OTIF %' = COALESCE(DIVIDE([OTIF Lines], [Delivery Lines]), 0)\n"
                "\t\tformatString: 0.0%\n\t\tdisplayFolder: 02. Service Level KPIs\n"
                "\t/// Added in DEV: variance against 95.0% corporate OTIF SLA target.\n"
                "\tmeasure 'OTIF Target Variance' = [OTIF %] - 0.95\n"
                "\t\tformatString: +0.0%;-0.0%;0.0%\n\t\tdisplayFolder: 02. Service Level KPIs\n"
                "\tmeasure 'Late Lines' = CALCULATE([Delivery Lines], 'Fact Deliveries'[IsOnTime] = 0)\n"
                "\t\tformatString: #,##0\n\t\tdisplayFolder: 02. Service Level KPIs\n"
                "\tcolumn DeliveryDate\n\t\tdataType: dateTime\n\t\tsourceColumn: DeliveryDate\n"
                "\tcolumn CustomerKey\n\t\tdataType: int64\n\t\tsourceColumn: CustomerKey\n"
                "\tcolumn SiteCode\n\t\tdataType: string\n\t\tsourceColumn: SiteCode\n"
                "\tcolumn MaterialKey\n\t\tdataType: string\n\t\tsourceColumn: MaterialKey\n"
                "\tcolumn DeliveredQty\n\t\tdataType: double\n\t\tsourceColumn: DeliveredQty\n"
                "\tcolumn NetValueEUR\n\t\tdataType: decimal\n\t\tsourceColumn: NetValueEUR\n"
                "\tcolumn IsOnTime\n\t\tdataType: int64\n\t\tsourceColumn: IsOnTime\n"
                "\tcolumn IsInFull\n\t\tdataType: int64\n\t\tsourceColumn: IsInFull\n"
                "\tpartition 'Fact Deliveries' = m\n\t\tmode: import\n\t\tsource =\n"
                "\t\t\tlet\n"
                "\t\t\t\tSource = SapHana.Database(\"hana-ent-prod.northwind.internal:30015\"),\n"
                "\t\t\t\tNavigation = Source{[Name=\"CV_SD_DELIVERY_OTIF\"]}[Data]\n"
                "\t\t\tin\n"
                "\t\t\t\tNavigation\n"
            ),
        },
    )

    # Model 2: Group Working Capital & Margin
    store.write_tmdl_bundle(
        "Group Working Capital & Margin",
        "ds-fin",
        {
            "definition/model.tmdl": "model Model\n\tculture: en-US\n",
            "definition/relationships.tmdl": "relationship r_f1\n\tfromColumn: 'Fact GL Margin'.PostingDate\n\ttoColumn: 'Dim Calendar'.Date\n",
            "definition/tables/DimCalendar.tmdl": (
                "/// Shared corporate fiscal calendar.\n"
                "table 'Dim Calendar'\n"
                "\tcolumn Date\n\t\tdataType: dateTime\n\t\tsourceColumn: Date\n"
                "\tcolumn YearMonth\n\t\tdataType: string\n\t\tsourceColumn: YearMonth\n"
                "\tpartition 'Dim Calendar' = m\n\t\tmode: import\n\t\tsource =\n"
                "\t\t\tlet\n\t\t\t\tSource = Snowflake.Databases(\"northwind.eu-central-1.snowflakecomputing.com\", \"WH_ENTERPRISE\"),\n"
                "\t\t\t\tView = Source{[Name=\"DIM_CALENDAR_ISO\"]}[Data]\n\t\t\tin\n\t\t\t\tView\n"
            ),
            "definition/tables/FactGLMargin.tmdl": (
                "/// Consolidated General Ledger revenue and COGS postings.\n"
                "table 'Fact GL Margin'\n"
                "\tmeasure 'Gross Revenue' = SUM('Fact GL Margin'[RevenueEUR])\n\t\tformatString: #,##0 \"EUR\"\n\t\tdisplayFolder: P&L Core\n"
                "\tmeasure 'COGS' = SUM('Fact GL Margin'[CogsEUR])\n\t\tformatString: #,##0 \"EUR\"\n\t\tdisplayFolder: P&L Core\n"
                "\tmeasure 'Gross Margin %' = DIVIDE([Gross Revenue] - [COGS], [Gross Revenue], 0)\n\t\tformatString: 0.0%\n\t\tdisplayFolder: Profitability\n"
                "\t/// Legacy margin ratio superseded by Gross Margin %.\n"
                "\tmeasure 'Deprecated Gross Ratio' = DIVIDE([Gross Revenue], [COGS], 0)\n\t\tformatString: 0.00\n\t\tdisplayFolder: Experimental & Legacy\n"
                "\tcolumn PostingDate\n\t\tdataType: dateTime\n\t\tsourceColumn: PostingDate\n"
                "\tcolumn RevenueEUR\n\t\tdataType: decimal\n\t\tsourceColumn: RevenueEUR\n"
                "\tcolumn CogsEUR\n\t\tdataType: decimal\n\t\tsourceColumn: CogsEUR\n"
                "\tcolumn LegacyCostCenterNotes\n\t\tdataType: string\n\t\tsourceColumn: LegacyCostCenterNotes\n\t\tdescription: Unreferenced free-text GL posting comment column\n"
                "\tpartition 'Fact GL Margin' = m\n\t\tmode: import\n\t\tsource =\n"
                "\t\t\tlet\n\t\t\t\tSource = AzureSql.Database(\"sql-fin-prod.database.windows.net\", \"DB_FINANCE\"),\n"
                "\t\t\t\tView = Source{[Schema=\"mart\",Item=\"v_FactGLMargin\"]}[Data]\n\t\t\tin\n\t\t\t\tView\n"
            ),
        },
    )

    # Model 3: Regional Vendor Spend Tracker (intentionally demonstrates governance & broken report ref findings!)
    store.write_tmdl_bundle(
        "Regional Vendor Spend Tracker",
        "ds-legacy",
        {
            "definition/model.tmdl": "model Model\n\tculture: en-US\n",
            "definition/relationships.tmdl": (
                "relationship r_bi\n\tfromColumn: 'Fact Spend'.VendorID\n\ttoColumn: 'Dim Vendor'.VendorID\n\tcrossFilteringBehavior: bothDirections\n"
            ),
            "definition/tables/DimVendor.tmdl": (
                "table 'Dim Vendor'\n"
                "\tcolumn VendorID\n\t\tdataType: string\n\t\tsourceColumn: VendorID\n"
                "\tcolumn VendorName\n\t\tdataType: string\n\t\tsourceColumn: VendorName\n"
                "\tpartition 'Dim Vendor' = m\n\t\tmode: import\n\t\tsource =\n"
                "\t\t\tlet\n\t\t\t\tSource = Excel.Workbook(File.Contents(\"C:\\Users\\Public\\VendorMapping_2025.xlsx\"))\n\t\t\tin\n\t\t\t\tSource\n"
            ),
            "definition/tables/FactSpend.tmdl": (
                "table 'Fact Spend'\n"
                "\tmeasure 'Total Spend' = SUM('Fact Spend'[SpendEUR])\n\t\tformatString: #,##0\n"
                "\tcolumn VendorID\n\t\tdataType: string\n\t\tsourceColumn: VendorID\n"
                "\tcolumn SpendEUR\n\t\tdataType: decimal\n\t\tsourceColumn: SpendEUR\n"
                "\tpartition 'Fact Spend' = m\n\t\tmode: import\n\t\tsource =\n"
                "\t\t\tlet\n\t\t\t\tSource = Sql.Database(\"sql-procurement-dev.northwind.internal\", \"ProcurementDB\", [Query=\"SELECT VendorID, SpendEUR FROM dbo.SpendLines\"])\n\t\t\tin\n\t\t\t\tSource\n"
            ),
        },
    )

    # Write Report Visual Layouts for the Slide-Over Report X-Ray Inspector
    store.write_report_layout(
        "r-1",
        {
            "version": LAYOUT_VERSION,
            "format": "PBIR",
            "theme": _DEMO_THEMES["r-1"],
            "report_filters": ["Dim Calendar[FiscalYear]", "Dim Customer[Country] <> 'Test'"],
            "report_filter_items": [
                {
                    "level": "report",
                    "ref": "Dim Customer[Country]",
                    "condition": "Dim Customer[Country] <> 'Test'",
                    "values": ["Test"],
                    "hidden": True,
                    "locked": True,
                    "is_hidden_or_locked_hardcoded": True,
                }
            ],
            "bookmarks": [
                {
                    "name": "bm_fy24_emea_freeze",
                    "display_name": "FY24 EMEA Board Snapshot",
                    "captures_data": True,
                    "active_section": "p-exec",
                    "filter_conditions": ["Dim Calendar[FiscalYear] = 'FY24'", "Dim Plant[Region] = 'EMEA'"],
                    "filter_values": ["FY24", "EMEA"],
                    "referenced_fields": [
                        {"kind": "column", "entity": "Dim Calendar", "property": "FiscalYear", "ref": "Dim Calendar[FiscalYear]"},
                        {"kind": "column", "entity": "Dim Plant", "property": "Region", "ref": "Dim Plant[Region]"},
                    ],
                    "has_hardcoded_filters": True,
                }
            ],
            "report_measures": [
                {
                    "table": "Fact Deliveries",
                    "name": "Carrier Penalty Exposure EUR",
                    "expr": "CALCULATE([Late Lines] * 125, 'Dim Customer'[ServiceTier] = \"Strategic\")",
                    "format": "#,##0 \"EUR\"",
                    "description": "Estimated contractual SLA penalty defined locally inside the Executive OTIF thin report.",
                }
            ],
            "pages": [
                {
                    "id": "p-exec",
                    "name": "1. Executive OTIF Overview",
                    "hidden": False,
                    "width": 1280,
                    "height": 720,
                    "filters": ["Dim Calendar[FiscalYear]"],
                    "style": {"bg_color": "#EDF2F9", "bg_alpha": 1.0},
                    "visuals": [
                        *_demo_header("p-exec", "Executive OTIF Performance", "#173F7A", "#FFFFFF"),
                        _demo_decor("p-exec-nav", "pageNavigator", "Page Navigator", (872, 12, 384, 40)),
                        {
                            "id": "grp-kpis",
                            "type": "group",
                            "type_label": "Visual Group",
                            "title": "Executive KPI Header Group",
                            "decorative": False,
                            "x": 312,
                            "y": 72,
                            "width": 952,
                            "height": 108,
                            "z": 5,
                            "fields": [],
                            "filters": [],
                        },
                        {
                            "id": "v1",
                            "type": "slicer",
                            "type_label": "Slicer",
                            "title": "Fiscal Year & Region",
                            "decorative": False,
                            "x": 24,
                            "y": 80,
                            "width": 280,
                            "height": 92,
                            "z": 10,
                            "selection": ["FY26", "EMEA"],
                            "style": {"slicer_mode": "dropdown"},
                            "fields": [
                                {"role": "Values", "kind": "column", "entity": "Dim Calendar", "property": "FiscalYear", "ref": "Dim Calendar[FiscalYear]", "display": "FiscalYear"},
                                {"role": "Values", "kind": "column", "entity": "Dim Plant", "property": "Region", "ref": "Dim Plant[Region]", "display": "Region"},
                            ],
                            "filters": [],
                        },
                        {
                            "id": "v2",
                            "type": "card",
                            "type_label": "KPI Card",
                            "title": "OTIF Service Rate",
                            "parent": "grp-kpis",
                            "decorative": False,
                            "x": 320,
                            "y": 80,
                            "width": 256,
                            "height": 92,
                            "z": 20,
                            "style": {"shadow": True},
                            "fields": [
                                {"role": "Values", "kind": "measure", "entity": "Fact Deliveries", "property": "OTIF %", "ref": "Fact Deliveries[OTIF %]", "display": "OTIF %"},
                                {"role": "Values", "kind": "measure", "entity": "Fact Deliveries", "property": "OTIF % vs PY", "ref": "Fact Deliveries[OTIF % vs PY]", "display": "OTIF % vs PY"},
                            ],
                            "filters": [],
                        },
                        {
                            "id": "v3",
                            "type": "card",
                            "type_label": "KPI Card",
                            "title": "YTD OTIF & Shipped Value",
                            "parent": "grp-kpis",
                            "decorative": False,
                            "x": 588,
                            "y": 80,
                            "width": 366,
                            "height": 92,
                            "z": 30,
                            "style": {"shadow": True},
                            "fields": [
                                {"role": "Values", "kind": "measure", "entity": "Fact Deliveries", "property": "OTIF % YTD", "ref": "Fact Deliveries[OTIF % YTD]", "display": "OTIF % YTD"},
                                {"role": "Values", "kind": "measure", "entity": "Fact Deliveries", "property": "Shipped Net Value", "ref": "Fact Deliveries[Shipped Net Value]", "display": "Shipped Net Value"},
                            ],
                            "filters": [],
                        },
                        {
                            "id": "v4",
                            "type": "card",
                            "type_label": "KPI Card",
                            "title": "SLA Penalty Exposure",
                            "parent": "grp-kpis",
                            "decorative": False,
                            "x": 966,
                            "y": 80,
                            "width": 290,
                            "height": 92,
                            "z": 40,
                            "style": {"shadow": True},
                            "fields": [
                                {"role": "Values", "kind": "measure", "entity": "Fact Deliveries", "property": "Carrier Penalty Exposure EUR", "ref": "Fact Deliveries[Carrier Penalty Exposure EUR]", "display": "Carrier Penalty Exposure EUR"},
                            ],
                            "filters": [],
                        },
                        {
                            "id": "v4-hidden",
                            "type": "card",
                            "type_label": "KPI Card",
                            "title": "Hidden SLA QA Check",
                            "hidden": True,
                            "decorative": False,
                            "x": 954,
                            "y": 176,
                            "width": 160,
                            "height": 48,
                            "z": 45,
                            "fields": [
                                {"role": "Values", "kind": "measure", "entity": "Fact Deliveries", "property": "Late Lines", "ref": "Fact Deliveries[Late Lines]", "display": "Late Lines"},
                            ],
                            "filters": [],
                        },
                        {
                            "id": "v5",
                            "type": "lineClusteredColumnComboChart",
                            "type_label": "Line & Column Chart",
                            "title": "Monthly OTIF % Trend vs. Delivery Volume",
                            "decorative": False,
                            "x": 24,
                            "y": 192,
                            "width": 760,
                            "height": 500,
                            "z": 50,
                            "style": {"shadow": True},
                            "fields": [
                                {"role": "Category", "kind": "column", "entity": "Dim Calendar", "property": "YearMonth", "ref": "Dim Calendar[YearMonth]", "display": "YearMonth"},
                                {"role": "ColumnValues", "kind": "measure", "entity": "Fact Deliveries", "property": "Delivery Lines", "ref": "Fact Deliveries[Delivery Lines]", "display": "Delivery Lines"},
                                {"role": "LineValues", "kind": "measure", "entity": "Fact Deliveries", "property": "OTIF %", "ref": "Fact Deliveries[OTIF %]", "display": "OTIF %"},
                            ],
                            "filters": [],
                        },
                        {
                            "id": "v6",
                            "type": "clusteredBarChart",
                            "type_label": "Clustered Bar Chart",
                            "title": "OTIF % by Manufacturing Plant",
                            "decorative": False,
                            "x": 804,
                            "y": 192,
                            "width": 452,
                            "height": 500,
                            "z": 60,
                            "style": {"shadow": True, "accent_color": "#0E8C7C"},
                            "fields": [
                                {"role": "Category", "kind": "column", "entity": "Dim Plant", "property": "PlantName", "ref": "Dim Plant[PlantName]", "display": "PlantName"},
                                {"role": "Y", "kind": "measure", "entity": "Fact Deliveries", "property": "OTIF %", "ref": "Fact Deliveries[OTIF %]", "display": "OTIF %"},
                            ],
                            "filters": ["Dim Customer[ServiceTier]"],
                        },
                    ],
                },
                {
                    "id": "p-mat",
                    "name": "2. Customer & Product Breakdown",
                    "hidden": False,
                    "width": 1280,
                    "height": 720,
                    "filters": [],
                    "style": {"bg_color": "#EDF2F9", "bg_alpha": 1.0},
                    "visuals": [
                        *_demo_header("p-mat", "Customer & Product Breakdown", "#173F7A", "#FFFFFF"),
                        _demo_decor("p-mat-nav", "pageNavigator", "Page Navigator", (872, 12, 384, 40)),
                        {
                            "id": "v7",
                            "type": "pivotTable",
                            "type_label": "Matrix",
                            "title": "Customer Service Tier x Product Family Matrix",
                            "decorative": False,
                            "x": 24,
                            "y": 84,
                            "width": 740,
                            "height": 612,
                            "z": 10,
                            "style": {"header_bg": "#173F7A", "header_color": "#FFFFFF"},
                            "fields": [
                                {"role": "Rows", "kind": "column", "entity": "Dim Customer", "property": "CustomerName", "ref": "Dim Customer[CustomerName]", "display": "CustomerName"},
                                {"role": "Columns", "kind": "column", "entity": "Dim Material", "property": "ProductFamily", "ref": "Dim Material[ProductFamily]", "display": "ProductFamily"},
                                {"role": "Values", "kind": "measure", "entity": "Fact Deliveries", "property": "Shipped Quantity", "ref": "Fact Deliveries[Shipped Quantity]", "display": "Shipped Quantity"},
                                {"role": "Values", "kind": "measure", "entity": "Fact Deliveries", "property": "OTIF %", "ref": "Fact Deliveries[OTIF %]", "display": "OTIF %"},
                                {"role": "Values", "kind": "column", "entity": "Fact Deliveries", "property": "NetValueEUR", "agg": "Sum", "is_implicit_measure": True, "ref": "Sum(Fact Deliveries[NetValueEUR])", "display": "Sum of NetValueEUR"},
                            ],
                            "filters": [],
                        },
                        {
                            "id": "v8",
                            "type": "DenebVegaLiteVisual",
                            "type_label": "Deneb Vega-Lite Visual",
                            "is_custom_visual": True,
                            "title": "OTIF Distribution Violin Plot",
                            "decorative": False,
                            "x": 784,
                            "y": 84,
                            "width": 472,
                            "height": 612,
                            "z": 20,
                            "fields": [
                                {"role": "Dataset", "kind": "column", "entity": "Dim Plant", "property": "Region", "ref": "Dim Plant[Region]", "display": "Region"},
                                {"role": "Dataset", "kind": "measure", "entity": "Fact Deliveries", "property": "OTIF %", "ref": "Fact Deliveries[OTIF %]", "display": "OTIF %"},
                            ],
                            "filters": [],
                        },
                    ],
                },
            ],
        },
    )

    store.write_report_layout(
        "r-2",
        {
            "version": LAYOUT_VERSION,
            "format": "PBIR",
            "theme": _DEMO_THEMES["r-2"],
            "report_filters": [],
            "report_measures": [],
            "pages": [
                {
                    "id": "p-inv",
                    "name": "Daily Hub Stock & Dispatch",
                    "hidden": False,
                    "width": 1280,
                    "height": 720,
                    "filters": [],
                    "style": {"bg_color": "#111927", "bg_alpha": 1.0},
                    "visuals": [
                        *_demo_header("p-inv", "Daily Hub Stock & Dispatch", "#0B111C", "#F4F8FD", "#1FA2BF"),
                        _demo_decor(
                            "p-inv-reset",
                            "actionButton",
                            "Action Button",
                            (1076, 12, 180, 40),
                            {"button_text": "Reset filters", "fill_show": True, "fill_color": "#D98A1B", "fill_alpha": 1.0, "text_color": "#111927"},
                        ),
                        _demo_decor(
                            "p-inv-note",
                            "textbox",
                            "Text Box",
                            (424, 80, 832, 104),
                            {"bg_show": True, "bg_color": "#1B2638", "bg_alpha": 1.0, "text_color": "#A9BAD2", "text_size": 12},
                            text="Stock values load daily from the gold Lakehouse.\nLate lines missed the promised delivery date.",
                        ),
                        {
                            "id": "w1",
                            "type": "card",
                            "type_label": "KPI Card",
                            "title": "Direct Lake Stock On Hand",
                            "decorative": False,
                            "x": 24,
                            "y": 80,
                            "width": 380,
                            "height": 104,
                            "z": 10,
                            "fields": [
                                {"role": "Values", "kind": "measure", "entity": "Fact Inventory Snapshots", "property": "Stock On Hand Value", "ref": "Fact Inventory Snapshots[Stock On Hand Value]", "display": "Stock On Hand Value"},
                            ],
                            "filters": [],
                        },
                        {
                            "id": "w2",
                            "type": "tableEx",
                            "type_label": "Table",
                            "title": "Plant Material Stock & Late Lines",
                            "decorative": False,
                            "x": 24,
                            "y": 200,
                            "width": 1232,
                            "height": 496,
                            "z": 20,
                            "style": {"header_bg": "#14687C", "header_color": "#FFFFFF"},
                            "fields": [
                                {"role": "Values", "kind": "column", "entity": "Dim Plant", "property": "PlantName", "ref": "Dim Plant[PlantName]", "display": "PlantName"},
                                {"role": "Values", "kind": "column", "entity": "Dim Material", "property": "MaterialDescription", "ref": "Dim Material[MaterialDescription]", "display": "MaterialDescription"},
                                {"role": "Values", "kind": "measure", "entity": "Fact Inventory Snapshots", "property": "Stock On Hand Value", "ref": "Fact Inventory Snapshots[Stock On Hand Value]", "display": "Stock On Hand Value"},
                                {"role": "Values", "kind": "measure", "entity": "Fact Deliveries", "property": "Late Lines", "ref": "Fact Deliveries[Late Lines]", "display": "Late Lines"},
                            ],
                            "filters": [],
                        },
                    ],
                }
            ],
        },
    )

    store.write_report_layout(
        "r-3",
        {
            "version": LAYOUT_VERSION,
            "format": "PBIR",
            "theme": _DEMO_THEMES["r-3"],
            "report_filters": [],
            "report_measures": [],
            "pages": [
                {
                    "id": "p-cfo",
                    "name": "CFO P&L Margin Summary",
                    "hidden": False,
                    "width": 1280,
                    "height": 720,
                    "filters": [],
                    "style": {"bg_color": "#F6F0E6", "bg_alpha": 1.0},
                    "visuals": [
                        *_demo_header("p-cfo", "CFO Margin & Cashflow Pack", "#EADBC6", "#5A2C19", "#D8C2A4"),
                        _demo_decor("p-cfo-logo", "image", "Image", (1176, 10, 80, 44), title="Northwind logo"),
                        _demo_decor(
                            "p-cfo-note",
                            "textbox",
                            "Text Box",
                            (404, 80, 852, 104),
                            {"bg_show": True, "bg_color": "#FFFDF9", "bg_alpha": 1.0, "text_color": "#6B5139", "text_size": 12},
                            text="Figures follow the monthly close calendar.\nMargin is gross revenue minus COGS, before overhead.",
                        ),
                        {
                            "id": "f1",
                            "type": "card",
                            "type_label": "KPI Card",
                            "title": "Gross Margin %",
                            "decorative": False,
                            "x": 24,
                            "y": 80,
                            "width": 360,
                            "height": 104,
                            "z": 10,
                            "fields": [
                                {"role": "Values", "kind": "measure", "entity": "Fact GL Margin", "property": "Gross Margin %", "ref": "Fact GL Margin[Gross Margin %]", "display": "Gross Margin %"},
                            ],
                            "filters": [],
                        },
                        {
                            "id": "f2",
                            "type": "clusteredColumnChart",
                            "type_label": "Clustered Column Chart",
                            "title": "Monthly Revenue vs. COGS",
                            "decorative": False,
                            "x": 24,
                            "y": 200,
                            "width": 1232,
                            "height": 496,
                            "z": 20,
                            "style": {"title_bg": "#EFE4D3", "title_color": "#5A2C19", "title_bold": True},
                            "fields": [
                                {"role": "Category", "kind": "column", "entity": "Dim Calendar", "property": "YearMonth", "ref": "Dim Calendar[YearMonth]", "display": "YearMonth"},
                                {"role": "Y", "kind": "measure", "entity": "Fact GL Margin", "property": "Gross Revenue", "ref": "Fact GL Margin[Gross Revenue]", "display": "Gross Revenue"},
                                {"role": "Y", "kind": "measure", "entity": "Fact GL Margin", "property": "COGS", "ref": "Fact GL Margin[COGS]", "display": "COGS"},
                            ],
                            "filters": [],
                        },
                    ],
                }
            ],
        },
    )

    store.write_report_layout(
        "r-4",
        {
            "version": LAYOUT_VERSION,
            "format": "PBIR-Legacy",
            "theme": _DEMO_THEMES["r-4"],
            "report_filters": [],
            "report_filter_items": [],
            "report_filter_fields": [],
            "report_measures": [],
            "pages": [
                {
                    "id": "p-vend",
                    "name": "Vendor Spend & Rebates",
                    "hidden": False,
                    "width": 1280,
                    "height": 720,
                    "filters": ["Fact Spend[DeletedRegionFilter] in ('EMEA')"],
                    "filter_items": [
                        {
                            "level": "page",
                            "name": "pf-region",
                            "ref": "Fact Spend[DeletedRegionFilter]",
                            "condition": "Fact Spend[DeletedRegionFilter] in ('EMEA')",
                            "has_condition": True,
                            "values": ["EMEA"],
                            "hidden": False,
                            "locked": False,
                            "field": {"kind": "column", "entity": "Fact Spend", "property": "DeletedRegionFilter", "ref": "Fact Spend[DeletedRegionFilter]"},
                            "field_refs": [{"kind": "column", "entity": "Fact Spend", "property": "DeletedRegionFilter", "ref": "Fact Spend[DeletedRegionFilter]"}],
                        }
                    ],
                    "filter_fields": [
                        {
                            "kind": "column",
                            "entity": "Fact Spend",
                            "property": "DeletedRegionFilter",
                            "ref": "Fact Spend[DeletedRegionFilter]",
                            "has_condition": True,
                            "condition": "Fact Spend[DeletedRegionFilter] in ('EMEA')",
                            "filter_level": "page",
                            "origin": "filter",
                        }
                    ],
                    "style": {"bg_color": "#EAF3F1", "bg_alpha": 1.0},
                    "visuals": [
                        *_demo_header("p-vend", "Vendor Spend & Rebates", "#134E4A", "#FFFFFF"),
                        _demo_decor(
                            "p-vend-policy",
                            "actionButton",
                            "Action Button",
                            (1076, 12, 180, 40),
                            {"button_text": "Rebate policy", "fill_show": True, "fill_color": "#FFFFFF", "fill_alpha": 1.0, "text_color": "#134E4A"},
                        ),
                        {
                            "id": "b1",
                            "type": "clusteredBarChart",
                            "type_label": "Clustered Bar Chart",
                            "title": "Spend by Vendor",
                            "decorative": False,
                            "x": 24,
                            "y": 84,
                            "width": 600,
                            "height": 612,
                            "z": 10,
                            "fields": [
                                {"role": "Category", "binding_kind": "data", "kind": "column", "entity": "Dim Vendor", "property": "VendorName", "ref": "Dim Vendor[VendorName]", "display": "VendorName"},
                                {"role": "Y", "binding_kind": "data", "kind": "measure", "entity": "Fact Spend", "property": "Total Spend", "ref": "Fact Spend[Total Spend]", "display": "Total Spend"},
                                {"role": "Sort By", "binding_kind": "sort", "kind": "column", "entity": "Fact Spend", "property": "LegacySortWeight", "ref": "Fact Spend[LegacySortWeight]", "display": "LegacySortWeight"},
                            ],
                            "filters": [],
                            "filter_items": [],
                            "filter_fields": [
                                {
                                    "kind": "column",
                                    "entity": "Dim Vendor",
                                    "property": "LegacyVendorGroup",
                                    "ref": "Dim Vendor[LegacyVendorGroup]",
                                    "has_condition": False,
                                    "filter_level": "visual",
                                    "origin": "filter",
                                }
                            ],
                        },
                        {
                            "id": "b2",
                            "type": "tableEx",
                            "type_label": "Table",
                            "title": "Rebate Accrual Breakdown",
                            "decorative": False,
                            "x": 648,
                            "y": 84,
                            "width": 608,
                            "height": 612,
                            "z": 20,
                            "style": {"header_bg": "#134E4A", "header_color": "#FFFFFF"},
                            "fields": [
                                {"role": "Values", "binding_kind": "data", "kind": "column", "entity": "Dim Vendor", "property": "VendorName", "ref": "Dim Vendor[VendorName]", "display": "VendorName"},
                                {"role": "Values", "binding_kind": "data", "kind": "column", "entity": "Fact Spend", "property": "DeletedRebateColumn", "ref": "Fact Spend[DeletedRebateColumn]", "display": "DeletedRebateColumn"},
                            ],
                            "filters": [],
                            "filter_items": [],
                            "filter_fields": [],
                        },
                    ],
                }
            ],
        },
    )

    return generate_portal(store)


def publish_to_docs(portal_dir: Path, docs_dir: Path) -> None:
    """Copy generated demo portal into docs/ (preserving docs/media/ and docs/favicon.svg) and inject SEO/GEO + Demo Tour UX."""
    from datetime import datetime, timezone
    import html as html_lib
    import json
    import re
    import shutil

    docs_dir.mkdir(parents=True, exist_ok=True)
    for item in portal_dir.iterdir():
        dest = docs_dir / item.name
        if item.is_dir():
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(item, dest)
        else:
            shutil.copy2(item, dest)

    base_url = "https://djrien-ai.github.io/pbi-doc-generator/"
    repo_url = "https://github.com/djrien-ai/pbi-doc-generator"
    pypi_url = "https://pypi.org/project/pbi-doc-generator/"
    glama_url = "https://glama.ai/mcp/servers/djrien-ai/pbi-doc-generator"
    zip_url = f"{repo_url}/releases/latest/download/PBI_Doc_Generator_Windows_Portable.zip"
    og_img = f"{base_url}media/v1_3_portal_overview.png"
    og_img_alt = (
        "pbi-doc-generator v1.3 interactive Power BI and Microsoft Fabric portal showing "
        "model memory size, 16:9 Report X-Ray, Medallion Notebook lineage, safe .csx cleanup, and 14-tool MCP server"
    )
    social_img = f"{base_url}media/social_preview.png"
    social_img_alt = (
        "pbi-doc-generator - Open-source Power BI and Microsoft Fabric documentation tool for PBIX, PBIP/TMDL "
        "and workspaces with offline portal, Report X-Ray, Model Memory, Medallion lineage and 14-tool local MCP server"
    )

    faq_items = [
        (
            "Is pbi-doc-generator a free, open-source alternative to Measure Killer for finding unused columns across shared semantic models?",
            "Yes for local, read-only multi-workspace auditing and safe cleanup generation. Under the MIT License ($0), pbi-doc-generator scans shared semantic models and bound thin reports across workspaces or local PBIP/PBIX files, enforces a has_parsed_layouts safety guard, and exports a leaf-first, hide-first Tabular Editor .csx script.",
        ),
        (
            "How does pbi-doc-generator compare to Microsoft's official powerbi-modeling-mcp server?",
            "They complement each other directly. Microsoft powerbi-modeling-mcp focuses on AI-assisted read/write semantic model authoring, while pbi-doc-generator mcp is a 100% MIT open-source, read-only estate auditing and lineage server covering SQL/Fabric Notebook/Dataflow lineage, 16:9 report visuals, RLS-bypass checks, hidden filters, and DEV vs. PROD diffs.",
        ),
        (
            "Do I need Fabric Tenant Admin permissions or Fabric capacity to scan models and extract PBIR visual.json field bindings?",
            "No. Scanning local .pbix, .pbip, PBIR, TMDL, .xlsx, and Fabric Git workspace folders requires zero Power BI Service permissions and zero Fabric capacity. Cloud scanning via Microsoft's read-only getDefinition API only requires workspace Contributor or higher, plus an opt-in --pro-export-fallback flag for restricted Pro workspaces.",
        ),
        (
            "Why use pbi-doc-generator instead of a standalone Tabular Editor .csx script to find unused fields?",
            "Tabular Editor .csx scripts inspect TOM metadata inside a single semantic model and cannot see which columns or measures are used by Power BI report visuals, filters, or thin-report local DAX (reportExtensions.json). pbi-doc-generator inspects both the semantic model and all scanned bound report layouts first, then generates a reviewable .csx script for Tabular Editor 2 or 3.",
        ),
        (
            "How is pbi-doc-generator diff different from a raw Git diff on TMDL files?",
            "A raw Git diff shows text changes in TMDL files without telling you which production reports will break. pbi-doc-generator diff compares two semantic models structurally (PROD vs. DEV) across tables, columns, DAX measures, Power Query M, relationships, and RLS roles, and lists every impacted PROD report visual.",
        ),
    ]
    # Published in the FAQPage JSON-LD only; the visible FAQ list on index.html stays at the items above.
    faq_jsonld_items = [
        *faq_items,
        (
            "Can pbi-doc-generator build a central multi-workspace BI documentation repository, or only document single PBIX files?",
            "pbi-doc-generator builds a full multi-workspace, offline searchable BI documentation portal and catalog from local PBIX, PBIP, TMDL, model.bim, PBIR and Excel files as well as live Power BI and Microsoft Fabric workspaces. It maps cross-workspace shared semantic models, bound thin reports, Dataflows Gen1/Gen2, and Fabric Notebooks in one searchable static portal exportable to HTML, SharePoint, PDF, Word, Markdown and CSV.",
        ),
    ]

    index_jsonld = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": ["SoftwareApplication", "SoftwareSourceCode"],
                "@id": f"{base_url}#software",
                "name": "Power BI & Microsoft Fabric Doc Generator",
                "alternateName": "pbi-doc-generator",
                "applicationCategory": "DeveloperApplication",
                "applicationSubCategory": "Business Intelligence Documentation, Data Lineage & MCP Server",
                "operatingSystem": "Windows, Linux, macOS, Docker",
                "programmingLanguage": "Python",
                "softwareVersion": PKG_VERSION,
                "url": base_url,
                "codeRepository": repo_url,
                "downloadUrl": pypi_url,
                "installUrl": zip_url,
                "releaseNotes": f"{repo_url}/blob/main/CHANGELOG.md",
                "screenshot": og_img,
                "license": "https://opensource.org/licenses/MIT",
                "isAccessibleForFree": True,
                "offers": {
                    "@type": "Offer",
                    "price": "0",
                    "priceCurrency": "EUR",
                },
                "author": {
                    "@type": "Person",
                    "name": "Rien Scheerlinck",
                    "url": "https://github.com/djrien-ai",
                    "sameAs": [
                        "https://github.com/djrien-ai",
                        "https://www.linkedin.com/in/rienscheerlinck/",
                    ],
                },
                "publisher": {
                    "@type": "Organization",
                    "name": "Bohan VOF",
                    "url": "https://github.com/djrien-ai",
                },
                "sameAs": [repo_url, pypi_url, glama_url],
                "description": (
                    "100% local, zero-admin, MIT open-source Power BI and Microsoft Fabric multi-workspace offline searchable "
                    "documentation catalog for PBIX, PBIP/TMDL, model.bim, PBIR, Excel and live workspaces. Includes Model Memory "
                    "sizing, Refresh Reliability telemetry, 16:9 Report X-Ray and broken visual detection, Medallion Notebook "
                    "end-to-end lineage, RLS-bypass and hidden filter audit, safe Tabular Editor .csx cleanup, DEV vs. PROD diff, "
                    "and a 14-tool local Model Context Protocol (MCP) server."
                ),
                "featureList": [
                    "Multi-workspace offline searchable Power BI and Microsoft Fabric documentation portal (PBIX, PBIP, TMDL, model.bim, PBIR, XLSX and live Service workspaces)",
                    "Model memory sizing (table and column RAM usage plus unused Import RAM savings) and Refresh Reliability telemetry",
                    "16:9 Report X-Ray with PBIR visual.json field-binding extraction, broken visual classification, hidden filter audit, and RLS-bypass radar",
                    "Cross-report unused column and measure detection with leaf-first Tabular Editor .csx cleanup scripts",
                    "End-to-end Bronze-to-Gold Medallion lineage from SQL, Dataflows Gen1/Gen2, and Fabric PySpark Notebooks to visuals",
                    "DEV vs. PROD semantic model breaking-change diff with impacted PROD report visuals",
                    "14-tool local Model Context Protocol (MCP) server for VS Code Copilot, Claude Desktop, Cursor, and Claude Code",
                ],
            },
            {
                "@type": "WebSite",
                "@id": f"{base_url}#website",
                "url": base_url,
                "name": "pbi-doc-generator Live Demo",
                "publisher": {"@type": "Organization", "name": "Bohan VOF"},
            },
            {
                "@type": "FAQPage",
                "@id": f"{base_url}#faq",
                "mainEntity": [
                    {
                        "@type": "Question",
                        "name": q,
                        "acceptedAnswer": {"@type": "Answer", "text": a},
                    }
                    for q, a in faq_jsonld_items
                ],
            },
        ],
    }
    jsonld_block = (
        '  <script type="application/ld+json">\n'
        + json.dumps(index_jsonld, indent=2, ensure_ascii=False)
        + "\n  </script>\n"
    )

    index_meta = (
        '  <meta name="description" content="Open-source Power BI &amp; Fabric documentation tool for PBIX, PBIP/TMDL &amp; workspaces: generate offline docs, inspect model memory, find broken visuals, clean up unused fields, trace SQL-to-visual lineage, and connect AI via MCP.">\n'
        '  <meta name="robots" content="index, follow">\n'
        f'  <link rel="canonical" href="{base_url}">\n'
        '  <link rel="icon" type="image/svg+xml" href="favicon.svg">\n'
        f'  <link rel="alternate" type="text/markdown" href="{base_url}llms.txt" title="LLM Overview (llms.txt)">\n'
        f'  <link rel="alternate" type="text/markdown" href="{base_url}llms-full.txt" title="LLM Full Technical Reference (llms-full.txt)">\n'
        '  <meta property="og:type" content="website">\n'
        '  <meta property="og:site_name" content="pbi-doc-generator (Open-Source MIT)">\n'
        '  <meta property="og:title" content="pbi-doc-generator - Open-Source Power BI &amp; Fabric Documentation, Lineage, Memory &amp; MCP">\n'
        '  <meta property="og:description" content="Open-source Power BI &amp; Fabric offline searchable documentation catalog for PBIX, PBIP/TMDL &amp; multi-workspace estates: Model Memory, 16:9 Report X-Ray, Medallion Lineage, safe .csx cleanup &amp; 14-tool MCP.">\n'
        f'  <meta property="og:url" content="{base_url}">\n'
        f'  <meta property="og:image" content="{social_img}">\n'
        '  <meta property="og:image:width" content="1280">\n'
        '  <meta property="og:image:height" content="640">\n'
        f'  <meta property="og:image:alt" content="{social_img_alt}">\n'
        '  <meta name="twitter:card" content="summary_large_image">\n'
        '  <meta name="twitter:title" content="pbi-doc-generator - Open-Source Power BI &amp; Fabric Documentation, Lineage &amp; MCP">\n'
        '  <meta name="twitter:description" content="Open-source Power BI &amp; Fabric offline searchable catalog for PBIX, PBIP/TMDL &amp; workspaces: Model Memory, 16:9 Report X-Ray, Medallion lineage, safe .csx cleanup &amp; 14-tool MCP.">\n'
        f'  <meta name="twitter:image" content="{social_img}">\n'
        f'  <meta name="twitter:image:alt" content="{social_img_alt}">\n'
        + jsonld_block
        + '  <style>@media print { .demo-tour-bar, .demo-gh-links, #demoMcpModal, .demo-about-section { display: none !important; } }</style>\n'
    )

    static_vscode_mcp_cfg = html_lib.escape(
        json.dumps(
            {
                "servers": {
                    "pbi-doc-generator": {
                        "type": "stdio",
                        "command": "pbi-doc-generator",
                        "args": ["mcp"],
                    }
                }
            },
            indent=2,
        )
    )

    faq_html_items = "\n".join(
        (
            '        <details style="padding:10px 12px;border:1px solid var(--border);border-radius:8px;background:var(--surface)">\n'
            f'          <summary style="cursor:pointer;font-weight:600;color:var(--fg)">{html_lib.escape(q)}</summary>\n'
            f'          <p style="margin:8px 0 0 0;color:var(--fg-muted);line-height:1.55">{html_lib.escape(a)}</p>\n'
            "        </details>"
        )
        for q, a in faq_items
    )

    demo_about_section = (
        '\n<section class="demo-about-section" aria-labelledby="demoAboutHeading" '
        'style="max-width:1440px;margin:24px auto 0 auto;padding:20px 24px;border-top:1px solid var(--border)">\n'
        '  <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:20px;align-items:start">\n'
        '    <div>\n'
        f'      <h2 id="demoAboutHeading" style="margin:0 0 8px 0;font-size:16px;color:var(--fg)">About pbi-doc-generator (v{html_lib.escape(PKG_VERSION)}, MIT Open Source)</h2>\n'
        '      <p style="margin:0 0 10px 0;font-size:13px;line-height:1.6;color:var(--fg-muted)">'
        'This live interactive catalog is generated by <strong>pbi-doc-generator</strong>, a 100% local, zero-admin '
        'Power BI and Microsoft Fabric documentation portal, 16:9 Report X-Ray (PBIR <code>visual.json</code> &amp; '
        '<code>report.json</code>), end-to-end Medallion Notebook lineage explorer, RLS-bypass and hidden-filter radar, '
        'unused-column Tabular Editor <code>.csx</code> cleanup generator, <code>DEV</code> vs. <code>PROD</code> diff engine, '
        'and 14-tool local Model Context Protocol (MCP) server for VS Code GitHub Copilot, Claude Desktop, Cursor, and Claude Code.'
        '</p>\n'
        '      <p style="margin:0 0 10px 0;font-size:12.5px;line-height:1.6;color:var(--fg-muted)">'
        '<strong>Install locally:</strong> <code>pip install pbi-doc-generator</code> (Python 3.10+ on Windows, macOS, Linux) '
        'or download the zero-Python <a href="' + zip_url + '" style="color:var(--accent)">Windows Portable .zip</a>. '
        'Supports <code>.pbix</code>, <code>.pbip</code>, <code>TMDL</code>, <code>PBIR</code>, Excel <code>.xlsx</code>, '
        'Fabric Git folders, and multi-workspace Power BI Service scanning with zero telemetry.'
        '</p>\n'
        '      <div style="display:flex;flex-wrap:wrap;gap:10px;font-size:12px">\n'
        f'        <a href="{repo_url}" target="_blank" rel="noopener" style="color:var(--accent);font-weight:600;text-decoration:none">GitHub Repository</a>\n'
        f'        <a href="{pypi_url}" target="_blank" rel="noopener" style="color:var(--accent);font-weight:600;text-decoration:none">PyPI Package</a>\n'
        f'        <a href="{glama_url}" target="_blank" rel="noopener" style="color:var(--accent);font-weight:600;text-decoration:none">Glama MCP (Rated A)</a>\n'
        '        <a href="llms.txt" style="color:var(--accent);font-weight:600;text-decoration:none">llms.txt</a>\n'
        '        <a href="llms-full.txt" style="color:var(--accent);font-weight:600;text-decoration:none">llms-full.txt</a>\n'
        '      </div>\n'
        '    </div>\n'
        '    <div>\n'
        '      <h3 style="margin:0 0 8px 0;font-size:14px;color:var(--fg)">Frequently Asked Questions</h3>\n'
        '      <div style="display:grid;gap:8px;font-size:12.5px">\n'
        f'{faq_html_items}\n'
        '      </div>\n'
        '    </div>\n'
        '  </div>\n'
        '</section>\n'
    )

    tour_bar = (
        '<div class="demo-tour-bar" style="background:linear-gradient(90deg,#0f172a,#1e293b);color:#f8fafc;padding:7px 20px;font-size:12px;display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;border-bottom:1px solid #334155">\n'
        '  <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">\n'
        '    <span style="background:#2563eb;color:#fff;font-weight:700;padding:2px 8px;border-radius:999px;font-size:10.5px;letter-spacing:0.03em;white-space:nowrap">LIVE v1.3 DEMO</span>\n'
        '    <a href="models/enterprise-core-semantic-models-global-supply-chain-otif-core.html#sec-tables" id="demoTourSizeBtn" style="background:#1e293b;color:#a5f3fc;border:1px solid #0891b2;border-radius:6px;padding:3px 8px;font-size:11.5px;font-weight:600;text-decoration:none;white-space:nowrap">Model size &rarr;</a>\n'
        '    <button type="button" data-open-xray="rep:r-1" style="background:#1e293b;color:#93c5fd;border:1px solid #3b82f6;border-radius:6px;padding:3px 8px;font-size:11.5px;font-weight:600;cursor:pointer;white-space:nowrap">Report X-Ray &rarr;</button>\n'
        '    <button type="button" data-open-xray="rep:r-4" data-xray-jump-broken="0" style="background:#450a0a;color:#fca5a5;border:1px solid #dc2626;border-radius:6px;padding:3px 8px;font-size:11.5px;font-weight:600;cursor:pointer;white-space:nowrap">! Broken + Filter &rarr;</button>\n'
        '    <button type="button" id="demoTourMedallionBtn" style="background:#1e293b;color:#6ee7b7;border:1px solid #059669;border-radius:6px;padding:3px 8px;font-size:11.5px;font-weight:600;cursor:pointer;white-space:nowrap">Medallion &rarr;</button>\n'
        '    <button type="button" id="demoTourGovBtn" style="background:#1e293b;color:#fcd34d;border:1px solid #d97706;border-radius:6px;padding:3px 8px;font-size:11.5px;font-weight:600;cursor:pointer;white-space:nowrap">RLS &amp; .csx &rarr;</button>\n'
        '    <button type="button" id="demoTourMcpBtn" style="background:#172554;color:#bfdbfe;border:1px solid #60a5fa;border-radius:6px;padding:3px 8px;font-size:11.5px;font-weight:600;cursor:pointer;white-space:nowrap">Ask AI (MCP) &rarr;</button>\n'
        '  </div>\n'
        '  <div style="display:flex;align-items:center;gap:6px;flex-shrink:0">\n'
        '    <a href="https://github.com/djrien-ai/pbi-doc-generator" target="_blank" rel="noopener" title="Star pbi-doc-generator on GitHub (MIT)" style="background:transparent;color:#f8fafc;border:1px solid #64748b;border-radius:6px;padding:3px 9px;font-size:11.5px;font-weight:700;text-decoration:none;white-space:nowrap">&#9733; Star</a>\n'
        '    <a href="https://github.com/djrien-ai/pbi-doc-generator/releases/latest/download/PBI_Doc_Generator_Windows_Portable.zip" title="Direct download: Windows Portable v1.3 .zip (no Python required)" style="background:#2563eb;color:#fff;border:1px solid #3b82f6;border-radius:6px;padding:3px 10px;font-size:11.5px;font-weight:700;text-decoration:none;white-space:nowrap">&#11015; Download (.zip)</a>\n'
        '  </div>\n'
        '</div>\n'
    )

    demo_mcp_modal = (
        '<div id="demoMcpModal" class="pbi-modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="demoMcpTitle">\n'
        '  <div class="pbi-modal">\n'
        '    <div class="pbi-modal-hdr">\n'
        '      <div>\n'
        '        <h3 id="demoMcpTitle">Ask Your AI About Power BI &amp; Fabric (14-Tool MCP Server)</h3>\n'
        '        <div style="font-size:12px;color:var(--fg-muted);margin-top:2px">100% local, read-only stdio MCP server with automatic secret masking</div>\n'
        '      </div>\n'
        '      <button type="button" class="lin-btn" id="demoMcpCloseBtn">Close (Esc)</button>\n'
        '    </div>\n'
        '    <div class="pbi-modal-body" style="display:grid;gap:12px">\n'
        '      <div style="padding:10px 12px;border-radius:9px;background:var(--surface-alt);border:1px solid var(--border);display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">\n'
        '        <span style="font-size:12.5px"><b>1. Install via PyPI:</b> <code>pip install pbi-doc-generator</code></span>\n'
        '        <button type="button" class="lin-btn" data-demo-copy="pip install pbi-doc-generator">Copy Install</button>\n'
        '      </div>\n'
        '      <div>\n'
        '        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px">\n'
        '          <div class="view-toggle" role="group" aria-label="Choose MCP client schema">\n'
        '            <button type="button" class="view-btn active" data-demo-mcp-tab="vscode">VS Code Copilot (.vscode/mcp.json)</button>\n'
        '            <button type="button" class="view-btn" data-demo-mcp-tab="claude">Claude Desktop / Cursor / Antigravity</button>\n'
        '          </div>\n'
        '          <button type="button" class="lin-btn" id="demoMcpCopyCfgBtn">Copy JSON</button>\n'
        '        </div>\n'
        '        <div class="code-block" style="padding:10px 14px"><pre id="demoMcpCfgPre" style="margin:0;font-size:11.5px">' + static_vscode_mcp_cfg + '</pre></div>\n'
        '      </div>\n'
        '      <div>\n'
        '        <div style="font-size:12.5px;font-weight:700;margin-bottom:6px">Try Asking Your AI (Click to Copy):</div>\n'
        '        <div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:8px">\n'
        '          <div style="padding:9px 11px;border-radius:8px;background:var(--surface-alt);border:1px solid var(--border);font-size:11.5px;display:flex;flex-direction:column;gap:6px"><b>1. Breaking-Change Blast Radius</b><span style="color:var(--fg-muted)">If we rename PlantCode to SiteCode in SQL/Dataflow, trace every affected table, DAX measure, and report visual.</span><div><button type="button" class="lin-btn" data-demo-copy="If we rename PlantCode to SiteCode in SQL/Dataflow, trace every affected table, DAX measure, and report visual.">Copy Prompt</button></div></div>\n'
        '          <div style="padding:9px 11px;border-radius:8px;background:var(--surface-alt);border:1px solid var(--border);font-size:11.5px;display:flex;flex-direction:column;gap:6px"><b>2. Unused Bloat + .csx Cleanup</b><span style="color:var(--fg-muted)">Find all unused columns and measures in Global Supply Chain &amp; OTIF Core and generate a safe hide-first Tabular Editor (.csx) script.</span><div><button type="button" class="lin-btn" data-demo-copy="Find all unused columns and measures in Global Supply Chain & OTIF Core and generate a safe hide-first Tabular Editor (.csx) script.">Copy Prompt</button></div></div>\n'
        '          <div style="padding:9px 11px;border-radius:8px;background:var(--surface-alt);border:1px solid var(--border);font-size:11.5px;display:flex;flex-direction:column;gap:6px"><b>3. Pre-Release DEV vs. PROD Diff</b><span style="color:var(--fg-muted)">Diff Global Supply Chain &amp; OTIF Core (PROD vs DEV) and flag every PROD report visual that would break on deploy.</span><div><button type="button" class="lin-btn" data-demo-copy="Diff Global Supply Chain & OTIF Core (PROD vs DEV) and flag every PROD report visual that would break on deploy.">Copy Prompt</button></div></div>\n'
        '          <div style="padding:9px 11px;border-radius:8px;background:var(--surface-alt);border:1px solid var(--border);font-size:11.5px;display:flex;flex-direction:column;gap:6px"><b>4. Silent RLS-Bypass &amp; Hidden Filters</b><span style="color:var(--fg-muted)">Audit the catalog for silent RLS bypasses, hidden or locked hardcoded report filters, and stale bookmarks.</span><div><button type="button" class="lin-btn" data-demo-copy="Audit the catalog for silent RLS bypasses, hidden or locked hardcoded report filters, and stale bookmarks.">Copy Prompt</button></div></div>\n'
        '          <div style="padding:9px 11px;border-radius:8px;background:var(--surface-alt);border:1px solid var(--border);font-size:11.5px;display:flex;flex-direction:column;gap:6px"><b>5. End-to-End KPI Markdown Spec</b><span style="color:var(--fg-muted)">Generate an end-to-end Markdown lineage spec for Stock On Hand Value from Bronze Lakehouse &amp; Fabric Notebooks to Power BI visuals.</span><div><button type="button" class="lin-btn" data-demo-copy="Generate an end-to-end Markdown lineage spec for Stock On Hand Value from Bronze Lakehouse & Fabric Notebooks to Power BI visuals.">Copy Prompt</button></div></div>\n'
        '        </div>\n'
        '      </div>\n'
        '    </div>\n'
        '  </div>\n'
        '</div>\n'
    )

    demo_tour_script = (
        "<script>\n"
        "(function(){\n"
        "  document.addEventListener('DOMContentLoaded',function(){\n"
        "    var s=document.getElementById('catalogSort');\n"
        "    if(s&&s.value==='measures'){s.dispatchEvent(new Event('change'));}\n"
        "    var mcpSnippets={\n"
        "      vscode: JSON.stringify({servers:{'pbi-doc-generator':{type:'stdio',command:'pbi-doc-generator',args:['mcp']}}}, null, 2),\n"
        "      claude: JSON.stringify({mcpServers:{'pbi-doc-generator':{command:'pbi-doc-generator',args:['mcp']}}}, null, 2)\n"
        "    };\n"
        "    var modal=document.getElementById('demoMcpModal');\n"
        "    var pre=document.getElementById('demoMcpCfgPre');\n"
        "    if(pre){pre.textContent=mcpSnippets.vscode;}\n"
        "    var medBtn=document.getElementById('demoTourMedallionBtn');\n"
        "    if(medBtn){medBtn.addEventListener('click',function(){\n"
        "      if(window.PbiFocusLineage){window.PbiFocusLineage('nb:nb-02-silver-gold');}\n"
        "      else{var tb=document.querySelector('.top-tab[data-tab=\"tab-lineage\"]');if(tb)tb.click();}\n"
        "    });}\n"
        "    var govBtn=document.getElementById('demoTourGovBtn');\n"
        "    if(govBtn){govBtn.addEventListener('click',function(){\n"
        "      var tb=document.querySelector('.top-tab[data-tab=\"tab-health\"]');if(tb)tb.click();\n"
        "      var rlsChip=document.querySelector('[data-health-cat-chip=\"rls_bypass\"]');\n"
        "      if(rlsChip&&!rlsChip.classList.contains('active'))rlsChip.click();\n"
        "    });}\n"
        "    var mcpBtn=document.getElementById('demoTourMcpBtn');\n"
        "    if(mcpBtn&&modal){mcpBtn.addEventListener('click',function(){modal.classList.add('is-open');});}\n"
        "    var closeBtn=document.getElementById('demoMcpCloseBtn');\n"
        "    if(closeBtn&&modal){closeBtn.addEventListener('click',function(){modal.classList.remove('is-open');});}\n"
        "    if(modal){\n"
        "      modal.addEventListener('click',function(e){\n"
        "        if(e.target===modal){modal.classList.remove('is-open');return;}\n"
        "        var tab=e.target.closest('[data-demo-mcp-tab]');\n"
        "        if(tab&&pre){\n"
        "          var k=tab.getAttribute('data-demo-mcp-tab');\n"
        "          modal.querySelectorAll('[data-demo-mcp-tab]').forEach(function(b){b.classList.toggle('active',b===tab);});\n"
        "          pre.textContent=mcpSnippets[k]||mcpSnippets.vscode;\n"
        "          return;\n"
        "        }\n"
        "        var cpCfg=e.target.closest('#demoMcpCopyCfgBtn');\n"
        "        if(cpCfg&&pre&&navigator.clipboard){\n"
        "          navigator.clipboard.writeText(pre.textContent||'');\n"
        "          var old=cpCfg.textContent;cpCfg.textContent='Copied!';\n"
        "          setTimeout(function(){cpCfg.textContent=old;},1400);\n"
        "          return;\n"
        "        }\n"
        "        var cpBtn=e.target.closest('[data-demo-copy]');\n"
        "        if(cpBtn&&navigator.clipboard){\n"
        "          navigator.clipboard.writeText(cpBtn.getAttribute('data-demo-copy')||'');\n"
        "          var o2=cpBtn.textContent;cpBtn.textContent='Copied!';\n"
        "          setTimeout(function(){cpBtn.textContent=o2;},1400);\n"
        "        }\n"
        "      });\n"
        "      document.addEventListener('keydown',function(e){if(e.key==='Escape'&&modal.classList.contains('is-open'))modal.classList.remove('is-open');});\n"
        "    }\n"
        "  });\n"
        "})();\n"
        "</script>\n"
    )

    idx_file = docs_dir / "index.html"
    idx_html = idx_file.read_text(encoding="utf-8")
    idx_html = idx_html.replace(
        "<title>Power BI Documentation &amp; Live Lineage Portal</title>",
        "<title>pbi-doc-generator - Power BI &amp; Fabric Documentation, Lineage &amp; MCP Demo</title>",
        1,
    )
    idx_html = idx_html.replace("</head>", index_meta + "</head>", 1)
    idx_html = idx_html.replace("</header>", "</header>\n" + tour_bar, 1)
    # Default Tab 1 sort to 'measures' so flagship Direct Lake + Dataflow + SAP HANA model leads first
    idx_html = idx_html.replace(
        '<option value="measures">Sort: Most DAX Measures</option>',
        '<option value="measures" selected>Sort: Most DAX Measures</option>',
        1,
    )
    idx_html = idx_html.replace("</main>", "</main>" + demo_about_section, 1)
    idx_html = idx_html.replace(
        "</body>",
        demo_mcp_modal + demo_tour_script + "</body>",
        1,
    )
    idx_file.write_text(idx_html, encoding="utf-8")

    # Enrich individual model blueprint pages in docs/models/*.html with SEO/JSON-LD + canonical home links
    today_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    sitemap_urls: list[tuple[str, str, str]] = [(base_url, "weekly", "1.0")]
    models_dir = docs_dir / "models"
    if models_dir.is_dir():
        for mf in sorted(models_dir.glob("*.html")):
            mhtml = mf.read_text(encoding="utf-8")
            t_match = re.search(r"<title>(.*?)</title>", mhtml, flags=re.S)
            raw_title = t_match.group(1).strip() if t_match else "Semantic Model Blueprint"
            clean_name = re.sub(r"\s*-\s*Semantic Model Documentation\s*$", "", raw_title, flags=re.I).strip() or raw_title
            model_url = f"{base_url}models/{mf.name}"
            model_desc = (
                f"{clean_name}: live semantic model blueprint generated by pbi-doc-generator featuring "
                "interactive SVG Star Schema, SQLBI-formatted DAX, Power Query M, Fabric Medallion lineage, and Tabular Editor .csx cleanup."
            )
            model_jsonld = {
                "@context": "https://schema.org",
                "@graph": [
                    {
                        "@type": "TechArticle",
                        "headline": html_lib.unescape(raw_title),
                        "description": html_lib.unescape(model_desc),
                        "url": model_url,
                        "image": og_img,
                        "author": {"@type": "Person", "name": "Rien Scheerlinck", "url": "https://github.com/djrien-ai"},
                        "isPartOf": {"@id": f"{base_url}#website"},
                    },
                    {
                        "@type": "BreadcrumbList",
                        "itemListElement": [
                            {"@type": "ListItem", "position": 1, "name": "pbi-doc-generator Live Demo", "item": base_url},
                            {"@type": "ListItem", "position": 2, "name": html_lib.unescape(clean_name), "item": model_url},
                        ],
                    },
                ],
            }
            model_meta = (
                f'  <meta name="description" content="{html_lib.escape(html_lib.unescape(model_desc))}">\n'
                '  <meta name="robots" content="index, follow">\n'
                f'  <link rel="canonical" href="{model_url}">\n'
                '  <link rel="icon" type="image/svg+xml" href="../favicon.svg">\n'
                '  <meta property="og:type" content="article">\n'
                '  <meta property="og:site_name" content="pbi-doc-generator (Open-Source MIT)">\n'
                f'  <meta property="og:title" content="{raw_title}">\n'
                f'  <meta property="og:description" content="{html_lib.escape(html_lib.unescape(model_desc))}">\n'
                f'  <meta property="og:url" content="{model_url}">\n'
                f'  <meta property="og:image" content="{og_img}">\n'
                '  <meta property="og:image:width" content="1280">\n'
                '  <meta property="og:image:height" content="640">\n'
                f'  <meta property="og:image:alt" content="{og_img_alt}">\n'
                '  <meta name="twitter:card" content="summary_large_image">\n'
                f'  <meta name="twitter:title" content="{raw_title}">\n'
                f'  <meta name="twitter:description" content="{html_lib.escape(html_lib.unescape(model_desc))}">\n'
                f'  <meta name="twitter:image" content="{og_img}">\n'
                f'  <meta name="twitter:image:alt" content="{og_img_alt}">\n'
                '  <script type="application/ld+json">\n'
                + json.dumps(model_jsonld, indent=2, ensure_ascii=False)
                + "\n  </script>\n"
                '  <style>@media print { .demo-tour-bar { display: none !important; } }</style>\n'
            )
            model_bar = (
                '<div class="demo-tour-bar" style="background:linear-gradient(90deg,#0f172a,#1e293b);color:#f8fafc;padding:7px 24px;font-size:12px;display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;border-bottom:1px solid #334155">\n'
                '  <div><span style="background:#2563eb;color:#fff;font-weight:700;padding:2px 8px;border-radius:999px;font-size:10.5px;margin-right:8px">LIVE v1.3 DEMO</span><a href="../" style="color:#93c5fd;font-weight:600;text-decoration:none">&larr; Back to Full Multi-Workspace Catalog &amp; Report X-Ray</a></div>\n'
                f'  <div style="display:flex;align-items:center;gap:8px"><a href="{repo_url}" target="_blank" rel="noopener" style="color:#f8fafc;border:1px solid #64748b;border-radius:6px;padding:3px 9px;font-weight:700;text-decoration:none">&#9733; Star on GitHub</a><a href="{zip_url}" title="Direct download: Windows Portable v1.3 .zip (no Python required)" style="background:#2563eb;color:#fff;border-radius:6px;padding:3px 10px;font-weight:700;text-decoration:none">&#11015; Download v1.3 (.zip)</a></div>\n'
                '</div>\n'
            )
            mhtml = mhtml.replace("</head>", model_meta + "</head>", 1)
            mhtml = re.sub(r"(<body[^>]*>)", r"\1\n" + model_bar, mhtml, count=1)
            # Canonicalize GitHub Pages home links on published model pages (../ instead of ../index.html)
            mhtml = mhtml.replace('href="../index.html?ws=', 'href="../?ws=')
            mhtml = mhtml.replace('href="../index.html#', 'href="../#')
            mhtml = mhtml.replace('href="../index.html"', 'href="../"')
            mf.write_text(mhtml, encoding="utf-8")
            prio = "0.7" if "-dev-" in mf.name or mf.name.endswith("-dev.html") else "0.8"
            sitemap_urls.append((model_url, "monthly", prio))

    # Enrich docs/guide.html with LIVE v1.3 DEMO bar and favicon
    guide_file = docs_dir / "guide.html"
    if guide_file.is_file():
        ghtml = guide_file.read_text(encoding="utf-8")
        guide_seo = (
            "  <title>User Guide - pbi-doc-generator (Open-Source Power BI &amp; Fabric Documentation Tool)</title>\n"
            '  <meta name="description" content="Complete user guide for pbi-doc-generator v1.3: scan PBIX, PBIP/TMDL and multi-workspace Power BI &amp; Fabric estates locally, inspect Model Memory, Report X-Ray, Medallion lineage, safe .csx cleanup and 14-tool MCP.">\n'
            '  <meta name="robots" content="index, follow">\n'
            f'  <link rel="canonical" href="{base_url}guide.html">\n'
            f'  <meta property="og:image" content="{social_img}">'
        )
        guide_meta = (
            '  <link rel="icon" type="image/svg+xml" href="favicon.svg">\n'
            '  <style>@media print { .demo-tour-bar { display: none !important; } }</style>\n'
        )
        guide_bar = (
            '<div class="demo-tour-bar" style="background:linear-gradient(90deg,#0f172a,#1e293b);color:#f8fafc;padding:7px 24px;font-size:12px;display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;border-bottom:1px solid #334155">\n'
            '  <div><span style="background:#2563eb;color:#fff;font-weight:700;padding:2px 8px;border-radius:999px;font-size:10.5px;margin-right:8px">LIVE v1.3 DEMO</span><a href="./" style="color:#93c5fd;font-weight:600;text-decoration:none">&larr; Back to Live Demo Portal</a></div>\n'
            f'  <div style="display:flex;align-items:center;gap:8px"><a href="{repo_url}" target="_blank" rel="noopener" style="color:#f8fafc;border:1px solid #64748b;border-radius:6px;padding:3px 9px;font-weight:700;text-decoration:none">&#9733; Star on GitHub</a><a href="{zip_url}" title="Direct download: Windows Portable v1.3 .zip (no Python required)" style="background:#2563eb;color:#fff;border-radius:6px;padding:3px 10px;font-weight:700;text-decoration:none">&#11015; Download v1.3 (.zip)</a></div>\n'
            '</div>\n'
        )
        ghtml = re.sub(r"[ \t]*<title>.*?</title>", lambda _m: guide_seo, ghtml, count=1, flags=re.S)
        ghtml = ghtml.replace("</head>", guide_meta + "</head>", 1)
        ghtml = re.sub(r"(<body[^>]*>)", r"\1\n" + guide_bar, ghtml, count=1)
        ghtml = ghtml.replace('href="index.html"', 'href="./"')
        guide_file.write_text(ghtml, encoding="utf-8")
        sitemap_urls.append((f"{base_url}guide.html", "monthly", "0.7"))

    sitemap_entries = "\n".join(
        f"  <url>\n    <loc>{loc}</loc>\n    <lastmod>{today_iso}</lastmod>\n    <changefreq>{freq}</changefreq>\n    <priority>{prio}</priority>\n  </url>"
        for loc, freq, prio in sitemap_urls
    )
    sitemap_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{sitemap_entries}\n"
        "</urlset>\n"
    )
    (docs_dir / "sitemap.xml").write_text(sitemap_xml, encoding="utf-8")


if __name__ == "__main__":
    demo_dir = ROOT / "demo_catalog"
    idx = build_demo(demo_dir)
    print(f"Demo portal generated at: {idx}")
    if "--no-publish-docs" not in sys.argv:
        publish_to_docs(idx.parent, ROOT / "docs")
        print(f"Published enriched Live v1.3 Demo with OpenGraph & Tour Bar to: {ROOT / 'docs'}")
