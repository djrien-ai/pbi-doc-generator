"""
Automated Verification Suite for PBI Doc Generator v1.2.
Verifies:
1. Issue #12 fix: leading /// TMDL table doc-comments do not overwrite Table Name.
2. Security redaction: passwords, bearer tokens, SAS tokens, and account keys are masked.
3. Read-only API guard: blocks non-GET mutations and allows only Fabric getDefinition POST.
4. DAX Auto-Formatter & Power Query M Step Extractor.
5. Multi-workspace Portal + Live Lineage HTML generation + zero em-dashes check.
6. MCP JSON-RPC 2.0 server (`initialize`, `tools/list`, `tools/call`, `prompts/list`, `prompts/get`).
7. v1.2 WP1-WP4: Glama-A MCP + .csx + Model Diff, Governance Radar (RLS-Bypass, Hidden Filters, Bookmarks, Implicit Measures, Visual Overload, Custom Visuals), Pro PBIX Export Fallback, Fabric Notebook AST & Medallion Lineage, and UI / Zero-Regression Contracts.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import threading
import types
import urllib.request
from pathlib import Path

try:
    import pandas as pd  # type: ignore
except ImportError:
    class _MiniDF:
        def __init__(self, rows=None, columns=None):
            self._rows = list(rows or [])
            self.columns = list(columns or (list(self._rows[0].keys()) if self._rows else []))
            self.empty = len(self._rows) == 0

        def iterrows(self):
            return enumerate(self._rows)

    class _MiniPd:
        DataFrame = _MiniDF

    pd = _MiniPd()  # type: ignore

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pbi_catalog.analyzer import analyze_model
from pbi_catalog.api import PowerBiReadOnlyClient
from pbi_catalog.auth import TokenProvider
from pbi_catalog.cli import main as cli_main
from pbi_catalog.dataflows import parse_dataflow_definition, strip_data_locations
from pbi_catalog.e2e_lineage import build_e2e_graph, render_measure_doc_markdown, resolve_field_node_id
from pbi_catalog.export_bundle import (
    build_single_file,
    build_single_model_export,
    build_site_export,
    pack_single_model_from_portal,
)
from pbi_catalog.mcp_server import CatalogMcpEngine, handle_jsonrpc_message
from pbi_catalog.portal import extract_m_steps, format_dax_pretty, generate_portal
from pbi_catalog.pq_steps import interpret_query
from pbi_catalog.report_parser import (
    parse_dataflow_model_json,
    parse_report_definition_files,
    redact_report_layout_literals,
)
from pbi_catalog.scanner import WorkspaceScanner
from pbi_catalog.security import mask_secrets
from pbi_catalog.sharepoint_publisher import parse_sharepoint_target
from pbi_catalog.sql_format import format_sql
from pbi_catalog.store import CatalogStore
from pbi_catalog.web_ui import create_studio_server
from tmdl_parser import TmdlModel


def test_issue_12_tmdl_table_doc_comment() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="pbidoc_issue12_"))
    try:
        def_dir = tmp / "Demo.SemanticModel" / "definition" / "tables"
        def_dir.mkdir(parents=True)
        (def_dir.parent / "model.tmdl").write_text("model Model\n\tculture: en-US\n", encoding="utf-8")
        (def_dir / "DimDate.tmdl").write_text(
            "/// Shared calendar dimension used to link multiple fact tables across fiscal periods.\n"
            "table 'Dim Calendar'\n"
            "\tcolumn Date\n"
            "\t\tdataType: dateTime\n"
            "\t\tsourceColumn: Date\n"
            "\tpartition 'Dim Calendar' = m\n"
            "\t\tmode: import\n"
            "\t\tsource =\n"
            "\t\t\tlet\n"
            "\t\t\t\tSource = Sql.Database(\"sql-prod.contoso.net\", \"DW_Core\")\n"
            "\t\t\tin\n"
            "\t\t\t\tSource\n",
            encoding="utf-8",
        )
        model = TmdlModel.from_pbip_folder(str(tmp))
        assert len(model.tables) == 1
        assert model.tables[0].name == "Dim Calendar", f"Got wrong table name: {model.tables[0].name}"
        assert "Shared calendar dimension" in model.tables[0].description
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_secret_masking_and_readonly_guard() -> None:
    raw = 'Sql.Database("srv", "db", [Query="SELECT * FROM t WHERE Password=SuperSecret123;AccountKey=abcdef1234567890=="])'
    redacted = mask_secrets(raw)
    assert "SuperSecret123" not in redacted
    assert "abcdef1234567890==" not in redacted

    client = PowerBiReadOnlyClient(TokenProvider(mode="token", manual_token="dummy"))
    blocked = False
    try:
        client._assert_readonly("DELETE", "https://api.powerbi.com/v1.0/myorg/groups/123")
    except PermissionError:
        blocked = True
    assert blocked, "DELETE should have been blocked by read-only guard!"

    blocked_post = False
    try:
        client._assert_readonly("POST", "https://api.powerbi.com/v1.0/myorg/groups/123/datasets/456/refreshes")
    except PermissionError:
        blocked_post = True
    assert blocked_post, "Refresh trigger POST should have been blocked!"

    # Fabric getDefinition POST must pass guard
    client._assert_readonly("POST", "https://api.fabric.microsoft.com/v1/workspaces/w1/semanticModels/m1/getDefinition?format=TMDL")


def test_dax_formatter_and_m_steps() -> None:
    ugly = "VAR BaseAmt = SUM('Fact Sales'[Net Amount]) RETURN CALCULATE(DIVIDE(BaseAmt, COUNTROWS('Fact Sales'), 0), DATESYTD('Dim Calendar'[Date]))"
    pretty = format_dax_pretty(ugly)
    assert "\n" in pretty and "RETURN" in pretty and "    " in pretty, f"Expected multi-line DAX, got:\n{pretty}"

    m_code = 'let\n    Source = SapHana.Database("hana-prod:30015"),\n    #"Filtered Rows" = Table.SelectRows(Source, each [Active] = 1),\n    #"Changed Type" = Table.TransformColumnTypes(#"Filtered Rows", {{"Amount", type number}})\nin\n    #"Changed Type"'
    steps = extract_m_steps(m_code)
    assert len(steps) == 3
    assert steps[0]["name"] == "Source" and steps[0]["op"] == "SapHana.Database"
    assert steps[1]["name"] == "Filtered Rows" and steps[1]["op"] == "Table.SelectRows"


def test_end_to_end_portal_and_mcp() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="pbidoc_portal_"))
    try:
        store = CatalogStore(tmp)
        state = store.load()
        state["workspaces"]["ws-core"] = {
            "id": "ws-core",
            "name": "Core Enterprise Datasets",
            "type": "Workspace",
            "capacity_sku": "F64",
            "is_dedicated": True,
            "is_read_only": False,
            "users": [{"displayName": "Alex Morgan", "principalType": "User", "groupUserAccessRight": "Admin"}],
            "last_scanned": "2026-11-12T10:00:00Z",
        }
        state["workspaces"]["ws-exec"] = {
            "id": "ws-exec",
            "name": "Executive Commercial Reports",
            "type": "Workspace",
            "capacity_sku": "F64",
            "is_dedicated": True,
            "is_read_only": False,
            "users": [],
            "last_scanned": "2026-11-12T10:00:00Z",
        }
        state["models"]["ds-1"] = {
            "id": "ds-1",
            "name": "Supply Chain OTIF Hub",
            "workspace_id": "ws-core",
            "workspace": "Core Enterprise Datasets",
            "configured_by": "alex.morgan@contoso.com",
            "last_refresh": {"status": "Completed", "end_time": "2026-11-12T06:15:00Z"},
            "permissions": [],
            "workspace_users": [],
            "definition_status": "ok",
        }
        state["reports"]["rep-1"] = {
            "id": "rep-1",
            "name": "Global OTIF Scorecard",
            "workspace_id": "ws-exec",
            "workspace": "Executive Commercial Reports",
            "dataset_id": "ds-1",
            "report_type": "PowerBIReport",
        }
        store.save(state)

        store.write_tmdl_bundle(
            "Supply Chain OTIF Hub",
            "ds-1",
            {
                "definition/model.tmdl": "model Model\n\tculture: en-US\n",
                "definition/relationships.tmdl": (
                    "relationship rel_1\n"
                    "\tfromColumn: 'Fact Shipments'.CalendarDate\n"
                    "\ttoColumn: 'Dim Calendar'.Date\n"
                ),
                "definition/roles/EMEA_Viewer.tmdl": (
                    "role 'EMEA Viewer'\n"
                    "\tmodelPermission: read\n"
                    "\ttablePermission 'Fact Shipments' = [Region] == \"EMEA\"\n"
                ),
                "definition/tables/DimCalendar.tmdl": (
                    "/// Conformed enterprise calendar table.\n"
                    "table 'Dim Calendar'\n"
                    "\tcolumn Date\n"
                    "\t\tdataType: dateTime\n"
                    "\t\tsourceColumn: Date\n"
                    "\tpartition 'Dim Calendar' = m\n"
                    "\t\tmode: import\n"
                    "\t\tsource =\n"
                    "\t\t\tlet\n"
                    "\t\t\t\tSource = Snowflake.Databases(\"contoso.eu-west-1.snowflakecomputing.com\", \"WH_BI\")\n"
                    "\t\t\tin\n"
                    "\t\t\t\tSource\n"
                ),
                "definition/tables/FactShipments.tmdl": (
                    "/// Granular outbound shipment lines with promised and actual delivery dates.\n"
                    "table 'Fact Shipments'\n"
                    "\tmeasure 'Total Shipments' = COUNTROWS('Fact Shipments')\n"
                    "\t\tformatString: #,##0\n"
                    "\t\tdisplayFolder: 01. Volumes\n"
                    "\tmeasure 'On-Time Shipments' = CALCULATE([Total Shipments], 'Fact Shipments'[DeliveredOnTime] = 1)\n"
                    "\t\tformatString: #,##0\n"
                    "\t\tdisplayFolder: 01. Volumes\n"
                    "\tmeasure 'OTIF %' = DIVIDE([On-Time Shipments], [Total Shipments], 0)\n"
                    "\t\tformatString: 0.0%\n"
                    "\t\tdisplayFolder: 02. Service KPIs\n"
                    "\tcolumn CalendarDate\n"
                    "\t\tdataType: dateTime\n"
                    "\t\tsourceColumn: CalendarDate\n"
                    "\tcolumn Region\n"
                    "\t\tdataType: string\n"
                    "\t\tsourceColumn: Region\n"
                    "\tcolumn DeliveredOnTime\n"
                    "\t\tdataType: int64\n"
                    "\t\tsourceColumn: DeliveredOnTime\n"
                    "\tpartition 'Fact Shipments' = m\n"
                    "\t\tmode: import\n"
                    "\t\tsource =\n"
                    "\t\t\tlet\n"
                    "\t\t\t\tSource = SapHana.Database(\"hana-bi-prod.contoso.internal:30015\"),\n"
                    "\t\t\t\tView = Source{[Name=\"CV_SHIPMENT_OTIF\"]}[Data]\n"
                    "\t\t\tin\n"
                    "\t\t\t\tView\n"
                ),
            },
        )

        idx = generate_portal(store)
        assert idx.exists()
        idx_html = idx.read_text(encoding="utf-8")
        assert "\u2014" not in idx_html and "\u2013" not in idx_html, "Found forbidden dash in index.html"
        assert "Cross-Workspace Shared Dataset" in idx_html

        model_pages = list((tmp / "portal" / "models").glob("*.html"))
        assert len(model_pages) == 1
        m_html = model_pages[0].read_text(encoding="utf-8")
        assert "\u2014" not in m_html and "\u2013" not in m_html, "Found forbidden dash in model page"
        assert "Conformed enterprise calendar table." in m_html

        # Verify MCP JSON-RPC calls
        engine = CatalogMcpEngine(store)
        init_resp = handle_jsonrpc_message(engine, {"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        assert init_resp and init_resp["result"]["serverInfo"]["name"] == "pbi-doc-generator-mcp"

        list_resp = handle_jsonrpc_message(engine, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert list_resp and len(list_resp["result"]["tools"]) == 14

        impact_resp = handle_jsonrpc_message(
            engine,
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "pbi_source_impact", "arguments": {"source": "CV_SHIPMENT_OTIF"}}},
        )
        assert impact_resp and not impact_resp["result"]["isError"]
        assert "Global OTIF Scorecard" in impact_resp["result"]["content"][0]["text"]

        trace_resp = handle_jsonrpc_message(
            engine,
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "pbi_trace_measure_end_to_end", "arguments": {"measure": "OTIF %", "format": "markdown"}}},
        )
        assert trace_resp and not trace_resp["result"]["isError"]
        assert "CV_SHIPMENT_OTIF" in trace_resp["result"]["content"][0]["text"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_local_pbix_and_pbip_import_and_cli_file() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="pbidoc_local_import_"))
    try:
        # 1. Create a local .pbip + .SemanticModel + .Report structure
        proj_dir = tmp / "SalesDemo"
        def_dir = proj_dir / "SalesDemo.SemanticModel" / "definition" / "tables"
        rep_dir = proj_dir / "SalesDemo.Report"
        def_dir.mkdir(parents=True)
        rep_dir.mkdir(parents=True)
        pbip_file = proj_dir / "SalesDemo.pbip"
        pbip_file.write_text('{"version": "1.0"}', encoding="utf-8")
        (def_dir.parent / "model.tmdl").write_text("model Model\n\tculture: en-US\n", encoding="utf-8")
        (def_dir / "FactOrders.tmdl").write_text(
            "/// Order line fact table.\n"
            "table 'Fact Orders'\n"
            "\tmeasure 'Net Revenue' = SUM('Fact Orders'[Amount])\n"
            "\t\tformatString: $#,##0\n"
            "\tcolumn Amount\n"
            "\t\tdataType: decimal\n"
            "\t\tsourceColumn: Amount\n"
            "\tpartition 'Fact Orders' = m\n"
            "\t\tmode: import\n"
            "\t\tsource =\n"
            "\t\t\tlet\n"
            "\t\t\t\tSource = PostgreSQL.Database(\"pg-analytics.contoso.net\", \"sales_dw\")\n"
            "\t\t\tin\n"
            "\t\t\t\tSource\n",
            encoding="utf-8",
        )

        # Verify legacy single-file CLI (`pbi-doc-generator file <pbip>`) works cleanly
        standalone_out = tmp / "SalesDemo_Standalone.html"
        rc = cli_main(["file", str(pbip_file), "-o", str(standalone_out)])
        assert rc == 0 and standalone_out.is_file(), "CLI `file` subcommand failed on .pbip"

        # 2. Verify PBIX -> v1.0 TMDL bridge (`register_local_pbix_or_xlsx`) with mocked PBIXRay
        dummy_pbix = tmp / "Executive_Margin.pbix"
        dummy_pbix.write_bytes(b"PK\x03\x04dummy")

        class FakePBIXRay:
            def __init__(self, file_path: str):
                self.tables = ["Fact Margin", "Dim Product"]
                self.schema = pd.DataFrame(
                    [
                        {"TableName": "Fact Margin", "ColumnName": "ProductKey", "PandasDataType": "int64"},
                        {"TableName": "Fact Margin", "ColumnName": "GrossMargin", "PandasDataType": "float64"},
                        {"TableName": "Dim Product", "ColumnName": "ProductKey", "PandasDataType": "int64"},
                        {"TableName": "Dim Product", "ColumnName": "Category", "PandasDataType": "string"},
                    ]
                )
                self.power_query = pd.DataFrame(
                    [
                        {
                            "TableName": "Fact Margin",
                            "Expression": 'let\n    Source = Sql.Database("sql-dw.contoso.net", "FIN_MART"),\n    Tbl = Source{[Schema="dbo",Item="FACT_MARGIN"]}[Data]\nin\n    Tbl',
                        },
                        {
                            "TableName": "Dim Product",
                            "Expression": 'let\n    Source = Sql.Database("sql-dw.contoso.net", "FIN_MART"),\n    Tbl = Source{[Schema="dbo",Item="DIM_PRODUCT"]}[Data]\nin\n    Tbl',
                        },
                    ]
                )
                self.dax_measures = pd.DataFrame(
                    [
                        {
                            "TableName": "Fact Margin",
                            "Name": "Total Margin",
                            "Expression": "SUM('Fact Margin'[GrossMargin])",
                            "DisplayFolder": "01. Financials",
                            "Description": "Total gross margin in reporting currency.",
                        },
                        {
                            "TableName": "Fact Margin",
                            "Name": "Margin per Product",
                            "Expression": "DIVIDE([Total Margin], DISTINCTCOUNT('Dim Product'[ProductKey]), 0)",
                            "DisplayFolder": "02. Ratios",
                            "Description": "Average gross margin per distinct product.",
                        },
                    ]
                )
                self.dax_columns = pd.DataFrame(
                    [
                        {
                            "TableName": "Dim Product",
                            "ColumnName": "Category Upper",
                            "Expression": "UPPER('Dim Product'[Category])",
                        }
                    ]
                )
                self.dax_tables = pd.DataFrame(columns=["TableName", "Expression"])
                self.m_parameters = pd.DataFrame(
                    [
                        {
                            "ParameterName": "Environment",
                            "Description": "Target DW environment",
                            "Expression": '"PROD" meta [IsParameterQuery=true, Type="Text"]',
                        }
                    ]
                )
                self.relationships = pd.DataFrame(
                    [
                        {
                            "FromTableName": "Fact Margin",
                            "FromColumnName": "ProductKey",
                            "ToTableName": "Dim Product",
                            "ToColumnName": "ProductKey",
                            "IsActive": 1,
                            "Cardinality": "M:1",
                            "CrossFilteringBehavior": "Single",
                        }
                    ]
                )

        real_pbixray_mod = sys.modules.get("pbixray")
        fake_mod = types.ModuleType("pbixray")
        fake_mod.PBIXRay = FakePBIXRay  # type: ignore[attr-defined]
        sys.modules["pbixray"] = fake_mod
        try:
            cat_dir = tmp / "cat"
            store = CatalogStore(cat_dir)
            WorkspaceScanner.register_local_any(store, str(dummy_pbix))
            idx = generate_portal(store)
            assert idx.is_file()
            html_pages = list((cat_dir / "portal" / "models").glob("*.html"))
            assert len(html_pages) == 1
            page_txt = html_pages[0].read_text(encoding="utf-8")
            assert "Total Margin" in page_txt
            assert "Margin per Product" in page_txt
            assert "sql-dw.contoso.net" in page_txt
            assert "Executive_Margin (Embedded Report)" in page_txt
        finally:
            if real_pbixray_mod is not None:
                sys.modules["pbixray"] = real_pbixray_mod
            else:
                sys.modules.pop("pbixray", None)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_web_studio_http_endpoints() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="pbidoc_studio_http_"))
    try:
        proj_dir = tmp / "HttpModel.SemanticModel" / "definition" / "tables"
        proj_dir.mkdir(parents=True)
        (proj_dir.parent / "model.tmdl").write_text("model Model\n\tculture: en-US\n", encoding="utf-8")
        (proj_dir / "KPIs.tmdl").write_text(
            "table KPIs\n\tmeasure 'Order Count' = COUNTROWS(KPIs)\n\tcolumn Id\n\t\tdataType: int64\n\t\tsourceColumn: Id\n",
            encoding="utf-8",
        )

        cat_dir = tmp / "studio_cat"
        httpd, _ = create_studio_server(cat_dir, host="127.0.0.1", port=0)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            base = f"http://127.0.0.1:{port}"
            with urllib.request.urlopen(f"{base}/") as r:
                studio_html = r.read().decode("utf-8")
                assert r.status == 200 and "Sign in with Microsoft" in studio_html

            with urllib.request.urlopen(f"{base}/api/status") as r:
                st = json.loads(r.read().decode("utf-8"))
                assert "auth" in st and "logs" in st

            req = urllib.request.Request(
                f"{base}/api/import-local",
                data=json.dumps({"path": str(proj_dir.parent.parent)}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req) as r:
                imp = json.loads(r.read().decode("utf-8"))
                assert imp["ok"] is True and imp["model_name"] == "HttpModel"

            with urllib.request.urlopen(f"{base}/portal/index.html") as r:
                portal_html = r.read().decode("utf-8")
                assert r.status == 200 and "HttpModel" in portal_html

            with urllib.request.urlopen(f"{base}/api/export-site?format=single") as r:
                sp_html = r.read().decode("utf-8")
                assert r.status == 200 and "pbidoc-vfs" in sp_html and "DecompressionStream" in sp_html

            with urllib.request.urlopen(f"{base}/api/export-site?format=zip&aspx=1") as r:
                zip_bytes = r.read()
                assert r.status == 200 and zip_bytes[:2] == b"PK"
        finally:
            httpd.shutdown()
            httpd.server_close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_v11_report_xray_star_schema_dataflow_and_dax() -> None:
    # 1. Verify short multi-argument DAX expressions (< 68 chars) format across indented lines
    short_div = "DIVIDE([OTIF Lines], [Delivery Lines], 0)"
    pretty_div = format_dax_pretty(short_div)
    assert "\n    [OTIF Lines]," in pretty_div and "\n    [Delivery Lines]," in pretty_div, f"Expected multi-line DIVIDE, got:\n{pretty_div}"

    short_calc = "calculate([Total Sales], 'Dim Region'[Country] = \"BE\")"
    pretty_calc = format_dax_pretty(short_calc)
    assert pretty_calc.startswith("CALCULATE(\n    [Total Sales],"), f"Expected uppercase multi-line CALCULATE, got:\n{pretty_calc}"

    # 2. Verify Fabric getDefinition guard allows Reports, Dataflows & Workspace Items read-only calls
    client = PowerBiReadOnlyClient(TokenProvider(mode="token", manual_token="dummy"))
    client._assert_readonly("POST", "https://api.fabric.microsoft.com/v1/workspaces/w1/reports/r1/getDefinition")
    client._assert_readonly("POST", "https://api.fabric.microsoft.com/v1/workspaces/w1/dataflows/d1/getDefinition")
    client._assert_readonly("GET", "https://api.fabric.microsoft.com/v1/workspaces/w1/items")

    # 3. Verify PBIR report definition + reportExtensions.json + Dataflow model.json parsers
    pbir_files = {
        "definition/pages/pages.json": json.dumps({"pageOrder": ["PageExec"]}),
        "definition/pages/PageExec/page.json": json.dumps(
            {"name": "PageExec", "displayName": "Executive Summary", "width": 1280, "height": 720}
        ),
        "definition/pages/PageExec/visuals/v1/visual.json": json.dumps(
            {
                "name": "v1",
                "position": {"x": 20, "y": 30, "width": 300, "height": 120},
                "visual": {
                    "visualType": "card",
                    "query": {
                        "queryState": {
                            "Values": {
                                "projections": [
                                    {"field": {"Measure": {"Expression": {"SourceRef": {"Entity": "Fact Sales"}}, "Property": "Margin %"}}},
                                    {"field": {"Column": {"Expression": {"SourceRef": {"Entity": "Fact Sales"}}, "Property": "MissingCol"}}},
                                ]
                            }
                        }
                    },
                },
            }
        ),
        "definition/reportExtensions.json": json.dumps(
            {
                "entities": [
                    {
                        "name": "Fact Sales",
                        "measures": [
                            {"name": "Local Target KPI", "expression": "DIVIDE([Net Sales], 100, 0)", "formatString": "0.0%"}
                        ],
                    }
                ]
            }
        ),
    }
    parsed_rep = parse_report_definition_files(pbir_files)
    assert parsed_rep["format"] == "PBIR"
    assert len(parsed_rep["pages"]) == 1
    assert len(parsed_rep["report_measures"]) == 1
    assert parsed_rep["report_measures"][0]["name"] == "Local Target KPI"

    df_parsed = parse_dataflow_model_json(
        {
            "name": "Harmonized MDM",
            "description": "Shared vendor & material dataflow",
            "entities": [{"name": "HarmonizedMaterials", "attributes": [{"name": "MatKey"}, {"name": "MatDesc"}]}],
            "pbi:mashup": {
                "document": 'section Section1;\nshared HarmonizedMaterials = let\n    Source = Sql.Database("dw-prod", "MDM"),\n    Tbl = Source{[Schema="dbo",Item="MAT"]}[Data]\nin\n    Tbl;\n'
            },
        }
    )
    assert len(df_parsed["entities"]) == 1
    assert df_parsed["entities"][0]["columns_count"] == 2
    assert df_parsed["entities"][0]["pq_steps"] == 2

    # 4. Verify Direct Lake + Dataflow Lineage + Broken Ref + Transitive Measure Usage + v1.1 Portal Widgets
    from scripts.build_demo_portal import build_demo

    tmp = Path(tempfile.mkdtemp(prefix="pbidoc_v11_demo_"))
    try:
        idx = build_demo(tmp)
        idx_txt = idx.read_text(encoding="utf-8")
        assert "xrayRegistryData" in idx_txt
        assert "Dataflows &amp; Upstream Fabric Items" in idx_txt
        assert "Inspect Dataflow" in idx_txt

        otif_html = (tmp / "portal" / "models" / "enterprise-core-semantic-models-global-supply-chain-otif-core.html").read_text(encoding="utf-8")
        assert 'class="doc-topbar"' in otif_html
        assert 'class="model-switcher-select"' in otif_html
        assert 'class="star-shell"' in otif_html
        assert "Fact Inventory Snapshots" in otif_html
        assert "Direct Lake OneLake Binding" in otif_html
        assert "Upstream Power BI Dataflows Feeding This Model" in otif_html
        assert 'class="dax-folder-details" open' in otif_html
        assert 'data-dax-usage="unused"' in otif_html
        assert "principals-details" in otif_html

        legacy_html = (tmp / "portal" / "models" / "supply-chain-procurement-analytics-regional-vendor-spend-tracker.html").read_text(encoding="utf-8")
        assert "broken visual" in legacy_html

        for html_file in (tmp / "portal").rglob("*.html"):
            content = html_file.read_text(encoding="utf-8")
            assert "\u2014" not in content and "\u2013" not in content, f"Forbidden dash in {html_file}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_v11_unified_backend_e2e_sharepoint_and_privacy() -> None:
    import re
    import zipfile
    from scripts.build_demo_portal import build_demo

    # 1. SQL pretty-formatter + comment preservation + placeholder safety
    sql_one_liner = "SELECT MANDT, MATNR AS MaterialKey FROM sapsr3.MARA WHERE MANDT = '{{SapClient}}' AND LVORM IS NULL ORDER BY MATNR"
    formatted_sql = format_sql(sql_one_liner)
    assert "SELECT" in formatted_sql and "\nFROM" in formatted_sql and "{{SapClient}}" in formatted_sql
    hand_indented = "-- Keep author layout\nSELECT\n    a,\n    b\nFROM dbo.T"
    assert format_sql(hand_indented) == hand_indented

    # 2. PQ Step-by-step interpreter UTF-16 code-unit span accuracy (including surrogate pairs)
    m_with_emoji = 'let\n    Tag = "\U0001f680 Launch",\n    Cleaned = Table.SelectRows(Src, each [Tag] <> Tag)\nin\n    Cleaned'
    pq_steps = interpret_query(m_with_emoji)
    utf16_units = m_with_emoji.encode("utf-16-le")
    assert len(pq_steps) == 2
    st2 = pq_steps[1]
    sliced = utf16_units[st2["start"] * 2 : st2["end"] * 2].decode("utf-16-le")
    assert "Cleaned" in sliced and "Table.SelectRows" in sliced, f"UTF-16 slice mismatch: {sliced!r}"

    # 3. Dataflow Gen1 strip_data_locations + Gen2 Lakehouse destination parsing
    raw_df_model = {
        "name": "Secure DF",
        "pbi:dataLocations": [{"path": "https://adls.dfs.core.windows.net/secret?sig=SUPERSECRET"}],
        "entities": [
            {
                "name": "Orders",
                "partitions": [{"name": "Part1", "location": "https://blob.core.windows.net/p1?sv=2024&sig=SECRET2"}],
                "attributes": [{"name": "OrderId", "dataType": "int64"}],
            }
        ],
        "pbi:mashup": {"document": 'section Section1;\nshared Orders = let Source = Sql.Database("srv", "db") in Source;\n'},
    }
    stripped = strip_data_locations(raw_df_model)
    dumped_stripped = json.dumps(stripped)
    assert "SUPERSECRET" not in dumped_stripped and "SECRET2" not in dumped_stripped
    assert "pbi:mashup" in stripped

    gen2_parsed = parse_dataflow_definition(
        {"id": "df-g2", "name": "Gen2 Sales"},
        {
            "format": "FabricDataflowGen2",
            "mashup_pq": 'section Section1;\nshared fact_sales = let Source = Sql.Database("sql-prod", "ERP") in Source;\n',
            "query_metadata": {
                "queriesMetadata": {
                    "fact_sales": {
                        "loadEnabled": True,
                        "destinationSettings": {
                            "kind": "Lakehouse",
                            "itemName": "lh_gold",
                            "schemaName": "dbo",
                            "tableName": "fact_sales",
                        },
                    }
                }
            },
        },
    )
    assert gen2_parsed["generation"] == "Gen2"
    assert gen2_parsed["queries"][0]["destination"]["table"] == "fact_sales"
    assert gen2_parsed["queries"][0]["destination"]["item_name"] == "lh_gold"

    # 4. Full Demo Catalog: 4-tab UI invariant, L2->L1 Dataflows, E2E Measure Doc, CLI, SharePoint Export & Anonymous Scrubbing
    tmp = Path(tempfile.mkdtemp(prefix="pbidoc_v11_unified_"))
    try:
        idx = build_demo(tmp)
        idx_html = idx.read_text(encoding="utf-8")

        # Strict 4-Tab Calm UI invariant & zero iframes on index.html
        tab_ids = re.findall(r'class="top-tab[^"]*"\s+data-tab="([^"]+)"', idx_html)
        assert tab_ids == ["tab-portfolio", "tab-workspaces", "tab-lineage", "tab-health"], f"Unexpected tabs: {tab_ids}"
        assert "<iframe" not in idx_html.lower(), "Forbidden <iframe> found in portal index.html"
        assert "Fabric Dataflow Gen2" in idx_html

        # Multi-hop L1 + L2 Dataflow lineage on OTIF model page
        otif_html = (tmp / "portal" / "models" / "enterprise-core-semantic-models-global-supply-chain-otif-core.html").read_text(encoding="utf-8")
        assert "Layer L1 Direct" in otif_html
        assert "Layer L2 Upstream" in otif_html
        assert "Measure Doc (.md)" in otif_html
        assert "Trace to SQL" in otif_html

        # Broken visual column must NOT falsely resolve to table node in E2E graph
        store = CatalogStore(tmp)
        mcp_engine = CatalogMcpEngine(store)
        analyses = mcp_engine._load_analyses()
        graph = build_e2e_graph(store, analyses)
        assert resolve_field_node_id(graph, "ds-legacy", "Fact Spend", "DeletedRebateColumn", "column") is None
        assert resolve_field_node_id(graph, "ds-otif", "Dim Material", "MaterialKey", "column") is not None

        # CLI `measure-doc` & `export-site`
        md_path = tmp / "DimMaterial_MeasureDoc.md"
        rc_md = cli_main(["measure-doc", "OTIF %", "--catalog", str(tmp), "-o", str(md_path)])
        assert rc_md == 0 and md_path.is_file()
        md_txt = md_path.read_text(encoding="utf-8")
        assert "OTIF %" in md_txt and "CV_SD_DELIVERY_OTIF" in md_txt
        assert "\u2014" not in md_txt and "\u2013" not in md_txt

        sp_single = tmp / "SharePoint_Single.html"
        rc_sp = cli_main(["export-site", "--catalog", str(tmp), "--format", "single", "-o", str(sp_single)])
        assert rc_sp == 0 and sp_single.is_file()
        sp_txt = sp_single.read_text(encoding="utf-8")
        assert "PBIDOC_SHELL" in sp_txt and "e2e_graph.js" in sp_txt

        zip_out = tmp / "Portal_Bundle.zip"
        build_site_export(store, zip_out, anonymous=True, include_aspx=True, single_file_only=False)
        with zipfile.ZipFile(zip_out, "r") as zf:
            names = zf.namelist()
            assert any(n.endswith("/index.html") for n in names)
            assert any(n.endswith("/index.aspx") for n in names)
            assert any(n.endswith("/PBI_Documentation_Portal_SharePoint.html") for n in names)

        # Anonymous report literal scrubbing check
        dirty_layout = {
            "format": "PBIR",
            "report_filters": ["Customer[Name] = 'TopSecretClient'"],
            "filter_items": [{"target": "Customer[Name]", "type": "Categorical", "condition": "= 'TopSecretClient'"}],
            "pages": [
                {
                    "id": "p1",
                    "name": "Secret Page",
                    "filters": ["Region[Code] = 'CONFIDENTIAL_REGION'"],
                    "filter_items": [{"target": "Region[Code]", "type": "Categorical", "condition": "= 'CONFIDENTIAL_REGION'"}],
                    "visuals": [
                        {
                            "id": "v1",
                            "type": "slicer",
                            "title": "Client Filter",
                            "selection": ["TopSecretClient"],
                            "text": "Private board commentary",
                            "filters": ["Customer[Tier] = 'VIPOnly'"],
                            "filter_items": [{"target": "Customer[Tier]", "type": "Categorical", "condition": "= 'VIPOnly'"}],
                            "fields": [],
                        }
                    ],
                }
            ],
        }
        clean_layout = redact_report_layout_literals(dirty_layout)
        clean_blob = json.dumps(clean_layout)
        assert "TopSecretClient" not in clean_blob
        assert "CONFIDENTIAL_REGION" not in clean_blob
        assert "Private board commentary" not in clean_blob
        assert "VIPOnly" not in clean_blob

        # Deleted upstream dataflow governance warning check
        del_analysis = analyze_model(
            {"id": "ds-del", "name": "Broken DF Model", "workspace": "WS", "workspace_id": "ws-1"},
            {
                "definition/model.tmdl": "model Model\n",
                "definition/tables/T1.tmdl": (
                    "table T1\n\tcolumn Id\n\t\tdataType: int64\n\t\tsourceColumn: Id\n"
                    "\tpartition T1 = m\n\t\tmode: import\n\t\tsource =\n"
                    "\t\t\tlet\n"
                    "\t\t\t\tSource = PowerPlatform.Dataflows(null),\n"
                    "\t\t\t\tWs = Source{[workspaceId=\"ws-1\"]}[Data],\n"
                    "\t\t\t\tDf = Ws{[dataflowId=\"df-missing-ghost\"]}[Data],\n"
                    "\t\t\t\tEnt = Df{[entity=\"GhostEntity\"]}[Data]\n"
                    "\t\t\tin\n"
                    "\t\t\t\tEnt\n"
                ),
            },
            dataflows={
                "df-missing-ghost": {
                    "id": "df-missing-ghost",
                    "name": "df-missing-ghost",
                    "workspace": "WS",
                    "definition_status": "missing: HTTP 404 deleted in service",
                }
            },
        )
        assert any("df-missing-ghost" in f["detail"] for f in del_analysis["findings"]), f"Expected missing DF warning, got: {del_analysis['findings']}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_v11_clean_slate_single_model_export_and_sharepoint_publisher() -> None:
    from scripts.build_demo_portal import build_demo

    # 1. Verify SharePoint Document Library URL parser (direct folder, AllItems.aspx?id=..., .aspx file, non-SP rejection)
    sp1_site, sp1_folder, sp1_file = parse_sharepoint_target(
        "https://contoso.sharepoint.com/sites/BI_Hub/Shared%20Documents/Architecture"
    )
    assert sp1_site == "https://contoso.sharepoint.com/sites/BI_Hub"
    assert sp1_folder == "/sites/BI_Hub/Shared Documents/Architecture"
    assert sp1_file is None

    sp2_site, sp2_folder, sp2_file = parse_sharepoint_target(
        "https://contoso.sharepoint.com/sites/100200/Shared%20Documents/Forms/AllItems.aspx?id=%2Fsites%2F100200%2FShared%20Documents%2FDocs&viewid=abc"
    )
    assert sp2_site == "https://contoso.sharepoint.com/sites/100200"
    assert sp2_folder == "/sites/100200/Shared Documents/Docs"
    assert sp2_file is None

    sp3_site, sp3_folder, sp3_file = parse_sharepoint_target(
        "https://contoso.sharepoint.com/teams/DataOps/Shared%20Documents/MyPortal.html"
    )
    assert sp3_site == "https://contoso.sharepoint.com/teams/DataOps"
    assert sp3_folder == "/teams/DataOps/Shared Documents"
    assert sp3_file == "MyPortal.html"

    rejected = False
    try:
        parse_sharepoint_target("https://example.com/not-sharepoint/folder")
    except ValueError:
        rejected = True
    assert rejected, "Expected non-SharePoint URL to raise ValueError"

    # 2. Verify Single-Model Standalone Export (zero external assets + zero sibling model leakage) & CatalogStore.clear()
    tmp = Path(tempfile.mkdtemp(prefix="pbidoc_v11_single_model_"))
    try:
        idx = build_demo(tmp)
        assert idx.is_file()
        store = CatalogStore(tmp)

        slug = "enterprise-core-semantic-models-global-supply-chain-otif-core"
        out_single = tmp / "OTIF_Standalone.html"
        build_single_model_export(store, slug, out_single, anonymous=True)
        assert out_single.is_file()
        txt = out_single.read_text(encoding="utf-8")
        assert 'data-standalone-model="1"' in txt
        assert "../assets/portal.css" not in txt
        assert "../assets/e2e_graph.js" not in txt
        assert "Global Supply Chain &amp; OTIF Core" in txt or "Global Supply Chain & OTIF Core" in txt
        # Sibling models must NOT leak into scoped PBI_E2E_GRAPH
        assert "Group Working Capital & Margin" not in txt
        assert "clara.vance@northwind-global.example" not in txt, "Anonymous single-model export leaked owner email!"
        # Verify isolated PDF / Print engine safeguards (screen responsive breakpoint must never fire on A4 print)
        assert "@media screen and (max-width: 1100px)" in txt
        assert "@media (max-width: 1100px)" not in txt
        assert "print-only-star-stack" in txt and "buildSvgStarBlock" in txt
        assert "print-only-doc-banner" in txt
        assert "print-only-doc-banner" in idx.read_text(encoding="utf-8")

        # Verify Store.clear() resets everything cleanly
        store.clear()
        cleared = store.load()
        assert len(cleared.get("models", {})) == 0
        assert len(cleared.get("reports", {})) == 0
        assert not (tmp / "portal" / "index.html").exists()

        # 3. Verify Studio HTTP Empty State (themed HTML, never plain text), Single-Model HTTP Export & Reset API
        httpd, _ = create_studio_server(tmp, host="127.0.0.1", port=0)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            base = f"http://127.0.0.1:{port}"
            with urllib.request.urlopen(f"{base}/portal/index.html") as r:
                empty_html = r.read().decode("utf-8")
                ctype = r.headers.get("Content-Type", "")
                assert r.status == 200 and "text/html" in ctype
                assert "No Documentation Portal Generated Yet" in empty_html
                assert "<!DOCTYPE html>" in empty_html

            # Re-populate demo into tmp and test single-model HTTP export + reset-catalog endpoint
            build_demo(tmp)
            with urllib.request.urlopen(f"{base}/api/export-site?format=single&model={slug}") as r:
                http_single = r.read().decode("utf-8")
                assert r.status == 200 and 'data-standalone-model="1"' in http_single

            req_reset = urllib.request.Request(
                f"{base}/api/reset-catalog",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_reset) as r:
                res_reset = json.loads(r.read().decode("utf-8"))
                assert res_reset["ok"] is True

            with urllib.request.urlopen(f"{base}/api/status") as r:
                st_after = json.loads(r.read().decode("utf-8"))
                assert st_after["models_count"] == 0
        finally:
            httpd.shutdown()
            httpd.server_close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_v11_studio_oauth_signin_cancel_and_error_resilience() -> None:
    """Verify Studio OAuth PKCE sign-in, non-blocking /api/status, instant Cancel, and clean Entra HTTP 400 error surfacing."""
    import base64
    import io
    import tempfile
    import threading
    import time
    import urllib.error
    import urllib.parse
    import urllib.request
    from unittest.mock import patch

    import pbi_catalog.auth as auth_mod
    from pbi_catalog.web_ui import create_studio_server

    header = base64.urlsafe_b64encode(b'{"alg":"none","typ":"JWT"}').decode("ascii").rstrip("=")
    payload = base64.urlsafe_b64encode(
        json.dumps({"upn": "architect@contoso.com", "exp": int(time.time()) + 3600}).encode("utf-8")
    ).decode("ascii").rstrip("=")
    fake_jwt = f"{header}.{payload}.sig"

    tmp = Path(tempfile.mkdtemp(prefix="pbi_v11_auth_"))
    try:
        httpd, _ = create_studio_server(tmp, host="127.0.0.1", port=0)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{port}"
        try:
            opened_urls: list[str] = []

            # 1. Start OAuth via /api/connect on a worker thread, verify /api/status never blocks, then Cancel
            connect_res: dict = {}

            def _call_connect() -> None:
                req = urllib.request.Request(
                    f"{base}/api/connect",
                    data=b'{"mode":"oauth"}',
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=10) as r:
                    connect_res.update(json.loads(r.read().decode("utf-8")))

            with patch.object(auth_mod.webbrowser, "open", side_effect=lambda u: (opened_urls.append(u), True)[1]):
                t_conn = threading.Thread(target=_call_connect, daemon=True)
                t_conn.start()
                deadline = time.time() + 5.0
                st = {}
                while time.time() < deadline:
                    with urllib.request.urlopen(f"{base}/api/status", timeout=2) as r:
                        st = json.loads(r.read().decode("utf-8"))
                    if st.get("auth", {}).get("pending_auth_url"):
                        break
                    time.sleep(0.05)

                assert st["auth"]["auth_in_progress"] is True
                assert "login.microsoftonline.com" in st["auth"]["pending_auth_url"]
                assert len(opened_urls) == 1

                # Click Cancel -> /api/connect must terminate cleanly within < 1s and clear auth_in_progress
                req_cancel = urllib.request.Request(
                    f"{base}/api/cancel-auth",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_cancel, timeout=2) as r:
                    assert json.loads(r.read().decode("utf-8"))["ok"] is True

                t_conn.join(timeout=3.0)
                assert not t_conn.is_alive()
                assert connect_res.get("ok") is False

                with urllib.request.urlopen(f"{base}/api/status", timeout=2) as r:
                    st_cancelled = json.loads(r.read().decode("utf-8"))
                assert st_cancelled["auth"]["auth_in_progress"] is False
                assert st_cancelled["auth"]["authenticated"] is False

            # 2. Complete full loopback OAuth redirect -> verify token exchange & principal
            opened_urls.clear()
            connect_res.clear()
            with (
                patch.object(auth_mod.webbrowser, "open", side_effect=lambda u: (opened_urls.append(u), True)[1]),
                patch.object(auth_mod, "_post_token_endpoint", return_value={"access_token": fake_jwt, "refresh_token": "ref123"}),
            ):
                t_conn2 = threading.Thread(target=_call_connect, daemon=True)
                t_conn2.start()
                deadline = time.time() + 5.0
                pending_url = ""
                while time.time() < deadline:
                    with urllib.request.urlopen(f"{base}/api/status", timeout=2) as r:
                        pending_url = json.loads(r.read().decode("utf-8")).get("auth", {}).get("pending_auth_url", "")
                    if pending_url:
                        break
                    time.sleep(0.05)

                assert pending_url
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(pending_url).query)
                redir = qs["redirect_uri"][0]
                state_nonce = qs["state"][0]
                cb_port = urllib.parse.urlparse(redir).port

                # Open 2 raw idle keep-alive/preconnect TCP sockets on cb_port (reproduces Chromium 60s keep-alive deadlock)
                import socket
                hung_socks = [socket.create_connection(("127.0.0.1", cb_port), timeout=5) for _ in range(2)]
                try:
                    t_cb0 = time.perf_counter()
                    with urllib.request.urlopen(f"{redir}/?code=mock_auth_code&state={urllib.parse.quote(state_nonce)}", timeout=5) as cb:
                        assert cb.status == 200
                        assert cb.headers.get("Connection", "").lower() == "close"
                        assert "Signed in with Microsoft" in cb.read().decode("utf-8")

                    t_conn2.join(timeout=2.0)
                    assert not t_conn2.is_alive(), "OAuth PKCE hung on browser keep-alive TCP socket!"
                    assert (time.perf_counter() - t_cb0) < 2.0
                finally:
                    for hs in hung_socks:
                        hs.close()

                assert connect_res.get("ok") is True
                assert connect_res["status"]["authenticated"] is True
                assert connect_res["status"]["principal"] == "architect@contoso.com"

            # 2b. Switch Account with open_browser=False (client popup mode) -> switches cleanly to second user
            payload2 = base64.urlsafe_b64encode(
                json.dumps({"upn": "lead@contoso.com", "exp": int(time.time()) + 3600}).encode("utf-8")
            ).decode("ascii").rstrip("=")
            fake_jwt2 = f"{header}.{payload2}.sig"
            opened_urls.clear()
            connect_res.clear()

            def _call_switch_popup() -> None:
                req = urllib.request.Request(
                    f"{base}/api/connect",
                    data=b'{"mode":"oauth","open_browser":false}',
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=10) as r:
                    connect_res.update(json.loads(r.read().decode("utf-8")))

            with (
                patch.object(auth_mod.webbrowser, "open", side_effect=lambda u, *a, **kw: (opened_urls.append(u), True)[1]),
                patch.object(auth_mod, "_post_token_endpoint", return_value={"access_token": fake_jwt2, "refresh_token": "ref456"}),
            ):
                t_sw = threading.Thread(target=_call_switch_popup, daemon=True)
                t_sw.start()
                deadline = time.time() + 5.0
                sw_url = ""
                while time.time() < deadline:
                    with urllib.request.urlopen(f"{base}/api/status", timeout=2) as r:
                        st_sw = json.loads(r.read().decode("utf-8"))["auth"]
                        if st_sw.get("pending_auth_url") and st_sw.get("attempt_seq", 0) >= 3:
                            sw_url = st_sw["pending_auth_url"]
                            break
                    time.sleep(0.03)
                assert sw_url
                assert len(opened_urls) == 0, "Backend webbrowser.open should not fire when client opened popup!"
                qs2 = urllib.parse.parse_qs(urllib.parse.urlparse(sw_url).query)
                with urllib.request.urlopen(f"{qs2['redirect_uri'][0]}/?code=mock_code_2&state={urllib.parse.quote(qs2['state'][0])}", timeout=5) as cb2:
                    assert cb2.status == 200
                t_sw.join(timeout=2.0)
                assert connect_res.get("ok") is True
                assert connect_res["status"]["principal"] == "lead@contoso.com"

            # 2c. Mid-scan HTTP 401 Unauthorized -> automatic silent token refresh & retry
            from pbi_catalog.api import HttpResponse
            tp_401 = auth_mod.TokenProvider(mode="oauth")
            tp_401._cached_token = fake_jwt
            tp_401._expires_at = time.time() + 3600
            tp_401._refresh_token = "ref123"
            ro_client = PowerBiReadOnlyClient(tp_401)
            seen_tokens: list[str] = []

            def _mock_req(method: str, url: str, token: str) -> HttpResponse:
                seen_tokens.append(token)
                if len(seen_tokens) == 1:
                    return HttpResponse(status=401, headers={}, body='{"error":"TokenExpired"}')
                return HttpResponse(status=200, headers={}, body='{"value":[{"id":"w1","name":"WS"}]}')

            with (
                patch.object(auth_mod, "_post_token_endpoint", return_value={"access_token": fake_jwt2, "refresh_token": "ref789"}),
                patch.object(ro_client, "_request_urllib", side_effect=_mock_req),
            ):
                ws_res = ro_client.pbi_get_list("groups?$top=10")
                assert len(ws_res) == 1 and ws_res[0]["id"] == "w1"
                assert seen_tokens == [fake_jwt, fake_jwt2]

            # 3. Verify _post_token_endpoint surfaces human-readable Entra JSON error_description on HTTP 400
            err_payload = json.dumps({"error": "invalid_grant", "error_description": "AADSTS500200: User account is a personal Microsoft account.\r\nTrace ID: 123"}).encode("utf-8")
            http_400 = urllib.error.HTTPError("https://login.microsoftonline.com/organizations/oauth2/v2.0/token", 400, "Bad Request", {}, io.BytesIO(err_payload))
            with patch.object(auth_mod.urllib.request, "urlopen", side_effect=http_400):
                try:
                    auth_mod._post_token_endpoint("https://login.microsoftonline.com/organizations/oauth2/v2.0/token", b"grant_type=authorization_code")
                    raise AssertionError("Expected RuntimeError on HTTP 400")
                except RuntimeError as exc:
                    assert "AADSTS500200" in str(exc)
                    assert "HTTP Error 400: Bad Request" not in str(exc)
        finally:
            httpd.shutdown()
            httpd.server_close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_v11_crash_resilience_and_fault_isolation() -> None:
    """Verify Studio HTTP, CatalogStore, Portal builder, MCP server, and CLI never crash on corrupt input or runtime errors."""
    import contextlib
    import io
    import tempfile
    import threading
    import urllib.error
    import urllib.request
    from unittest.mock import patch

    import pbi_catalog.portal as portal_mod
    from pbi_catalog.cli import main as cli_main
    from pbi_catalog.mcp_server import CatalogMcpEngine, handle_jsonrpc_message
    from pbi_catalog.store import CatalogStore
    from pbi_catalog.web_ui import create_studio_server
    from scripts.build_demo_portal import build_demo

    tmp = Path(tempfile.mkdtemp(prefix="pbi_v11_resilience_"))
    try:
        # 1. Corrupted catalog_state.json recovery
        store = CatalogStore(tmp)
        store.ensure_dirs()
        store.state_file.write_text("{TRUNCATED_CORRUPT_JSON!!!", encoding="utf-8")
        recovered = store.load()
        assert isinstance(recovered, dict) and recovered.get("models") == {}
        assert store.state_file.with_suffix(".corrupt.json").is_file()

        # 2. Studio HTTP server resilience against malformed JSON, bad binary payloads, and unexpected exceptions
        httpd, state_obj = create_studio_server(tmp, host="127.0.0.1", port=0)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{port}"
        try:
            # 2a. Broken JSON payload -> HTTP 400 with error_code ERR_BAD_JSON, server stays alive
            bad_req = urllib.request.Request(
                f"{base}/api/connect",
                data=b"{broken_json_payload",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                urllib.request.urlopen(bad_req, timeout=5)
                raise AssertionError("Expected HTTP 400 on malformed JSON")
            except urllib.error.HTTPError as he:
                assert he.code == 400
                err_obj = json.loads(he.read().decode("utf-8"))
                assert err_obj["ok"] is False and err_obj["error_code"] == "ERR_BAD_JSON"

            # 2b. Invalid UTF-8 bytes -> HTTP 400 with error_code ERR_BAD_JSON
            bad_utf8 = urllib.request.Request(
                f"{base}/api/connect",
                data=b"\xff\xfe\xfd\x00",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                urllib.request.urlopen(bad_utf8, timeout=5)
                raise AssertionError("Expected HTTP 400 on invalid UTF-8")
            except urllib.error.HTTPError as he:
                assert he.code == 400
                err_obj = json.loads(he.read().decode("utf-8"))
                assert err_obj["ok"] is False and err_obj["error_code"] == "ERR_BAD_JSON"

            # 2c. Unexpected exception inside handler -> HTTP 500 with error_code + secret redaction, server stays alive!
            with patch.object(state_obj, "get_models_count", side_effect=RuntimeError("boom password=SuperSecretPassword123!")):
                try:
                    urllib.request.urlopen(f"{base}/api/status", timeout=5)
                    raise AssertionError("Expected HTTP 500 when handler raises RuntimeError")
                except urllib.error.HTTPError as he:
                    assert he.code == 500
                    err_obj = json.loads(he.read().decode("utf-8"))
                    assert err_obj["ok"] is False
                    assert err_obj["error_code"] == "ERR_RUNTIMEERROR"
                    assert "SuperSecretPassword123" not in err_obj["error"]

            # Immediately verify server is STILL healthy right after the 500 error!
            with urllib.request.urlopen(f"{base}/api/status", timeout=5) as r:
                assert r.status == 200
                st_ok = json.loads(r.read().decode("utf-8"))
                assert "models_count" in st_ok
        finally:
            httpd.shutdown()
            httpd.server_close()

        # 3. Per-model fault isolation in generate_portal(): 1 exploding model must NOT crash the rest of the catalog
        demo_dir = tmp / "fault_isolated_demo"
        build_demo(demo_dir)
        demo_store = CatalogStore(demo_dir)
        orig_analyze = portal_mod.analyze_model

        def _flaky_analyze(m_meta, bundle, **kwargs):
            if m_meta.get("id") == "ds-legacy":
                raise ValueError("Simulated corrupt TMDL partition in ds-legacy")
            return orig_analyze(m_meta, bundle, **kwargs)

        with patch.object(portal_mod, "analyze_model", side_effect=_flaky_analyze):
            idx_html = portal_mod.generate_portal(demo_store)
            assert idx_html.is_file()
            idx_txt = idx_html.read_text(encoding="utf-8")
            # Healthy sibling models still rendered cleanly!
            assert "Global Supply Chain" in idx_txt
            assert "Group Working Capital" in idx_txt
            assert "ERR_MODEL_ANALYZE" in idx_txt

        # 4. MCP JSON-RPC resilience against non-dict payloads & unknown tools
        mcp_eng = CatalogMcpEngine(demo_store)
        non_dict_resp = handle_jsonrpc_message(mcp_eng, [1, 2, 3])  # type: ignore[arg-type]
        assert non_dict_resp is not None and non_dict_resp["error"]["code"] == -32600
        bad_tool_resp = handle_jsonrpc_message(
            mcp_eng,
            {"jsonrpc": "2.0", "id": 99, "method": "tools/call", "params": {"name": "nonexistent_tool", "arguments": {}}},
        )
        assert bad_tool_resp is not None and bad_tool_resp["result"]["isError"] is True

        # 5. CLI top-level exception shield returns exit code 1 + clean stderr message (never raw traceback)
        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc = cli_main(["import-local", str(tmp / "nonexistent_missing_model_999.pbix"), "--catalog", str(tmp)])
        assert rc == 1
        err_out = err_buf.getvalue()
        assert "Error [" in err_out and "Traceback" not in err_out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_v11_legacy_v10_cache_detection_and_clean_upgrade() -> None:
    """Verify v1.0 catalog_state.json is detected, surfaces a clear upgrade notice, blocks stale v1.0 portal rendering, and archives cleanly to catalog_state.v1_0.bak.json."""
    tmp = Path(tempfile.mkdtemp(prefix="pbi_v10_upgrade_"))
    try:
        store = CatalogStore(tmp)
        store.ensure_dirs()
        # Simulate a real v1.0.0 catalog_state.json + stale v1.0 portal/index.html on disk
        v10_state = {
            "schema_version": "1.0",
            "updated_at": "2026-11-10T10:00:00Z",
            "workspaces": {
                "ws-1": {"id": "ws-1", "name": "Scanned WS"},
                "ws-ghost-99": {"id": "ws-ghost-99", "name": "Unscanned Tenant WS From v1.0"},
            },
            "models": {
                "ds-old": {"id": "ds-old", "name": "Legacy v1.0 Model", "workspace_id": "ws-1", "workspace": "Scanned WS", "definition_status": "ok"}
            },
            "reports": {"rep-old": {"id": "rep-old", "name": "Old Report", "dataset_id": "ds-old", "workspace_id": "ws-1"}},
            "dataflows": {},
            "errors": [],
        }
        store.state_file.write_text(json.dumps(v10_state), encoding="utf-8")
        (store.portal_dir / "index.html").write_text("<html>STALE_V10_PORTAL</html>", encoding="utf-8")

        leg = store.legacy_schema_info()
        assert leg["is_legacy"] is True and leg["schema_version"] == "1.0"
        assert leg["models_count"] == 1 and leg["workspaces_count"] == 2

        httpd, _ = create_studio_server(tmp, host="127.0.0.1", port=0)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{port}"
        try:
            # 1. /api/status flags legacy_catalog.is_legacy == True and portal_ready == False
            with urllib.request.urlopen(f"{base}/api/status", timeout=5) as r:
                st_before = json.loads(r.read().decode("utf-8"))
                assert st_before["legacy_catalog"]["is_legacy"] is True
                assert st_before["portal_ready"] is False
                assert any("Upgrade Notice" in ln for ln in st_before["logs"])

            # 2. Visiting /portal/index.html does NOT serve STALE_V10_PORTAL; serves clean Upgrade Notice page
            with urllib.request.urlopen(f"{base}/portal/index.html", timeout=5) as r:
                p_html = r.read().decode("utf-8")
                assert "STALE_V10_PORTAL" not in p_html
                assert "Clean v1.1 Scan Required" in p_html

            # 2b. Bad path / unsupported extension upload must NOT prematurely wipe legacy v1.0 state
            bad_imp = urllib.request.Request(
                f"{base}/api/import-local",
                data=json.dumps({"path": str(tmp / "missing_file_xyz.pbip")}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(bad_imp, timeout=5) as r:
                assert json.loads(r.read().decode("utf-8"))["ok"] is False
            assert store.legacy_schema_info()["is_legacy"] is True

            # 3. Clicking 'Start Clean for v1.1' (/api/reset-catalog) EVEN WHILE another reader holds catalog_state.json open on Windows!
            open_reader = open(store.state_file, "r", encoding="utf-8")
            try:
                req = urllib.request.Request(
                    f"{base}/api/reset-catalog",
                    data=b'{"from_legacy":true}',
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as r:
                    res = json.loads(r.read().decode("utf-8"))
                    assert res["ok"] is True

                bak = tmp / "catalog_state.v1_0.bak.json"
                assert bak.is_file(), "Expected v1.0 state backup file catalog_state.v1_0.bak.json"
                assert "Legacy v1.0 Model" in bak.read_text(encoding="utf-8")
                assert store.legacy_schema_info()["is_legacy"] is False
            finally:
                open_reader.close()

            with urllib.request.urlopen(f"{base}/api/status", timeout=5) as r:
                st_after = json.loads(r.read().decode("utf-8"))
                assert st_after["legacy_catalog"]["is_legacy"] is False
                assert st_after["models_count"] == 0
        finally:
            httpd.shutdown()
            httpd.server_close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_v11_parallel_scanner_lro_and_progress_telemetry() -> None:
    """Verify persistent HTTP/1.1 connection reuse, progressive LRO polling, parallel scanner, and Studio 5-stage progress bar."""
    import base64
    import http.server
    import time
    from unittest.mock import patch
    from pbi_catalog.web_ui import StudioState

    # 1. Persistent HTTP/1.1 socket reuse + Retry-After: 20 progressive LRO polling (< 3.5s instead of 20s)
    client_ports: set[int] = set()
    tmdl_b64 = base64.b64encode(b"model Model\n\tculture: en-US\n").decode("ascii")

    class _LroSrv(http.server.ThreadingHTTPServer):
        daemon_threads = True

    class _LroHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args) -> None:
            return

        def _reply(self, code: int, body_obj: dict, hdrs: dict | None = None) -> None:
            raw = json.dumps(body_obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Connection", "keep-alive")
            for k, v in (hdrs or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self) -> None:
            client_ports.add(self.client_address[1])
            n = int(self.headers.get("Content-Length") or "0")
            if n:
                self.rfile.read(n)
            p = self.server.server_address[1]
            self._reply(202, {}, {"Location": f"http://127.0.0.1:{p}/v1/operations/op1", "Retry-After": "20"})

        def do_GET(self) -> None:
            client_ports.add(self.client_address[1])
            if self.path.endswith("/result"):
                self._reply(200, {"definition": {"parts": [{"path": "definition/model.tmdl", "payload": tmdl_b64}]}})
            else:
                self._reply(200, {"status": "Succeeded"})

    srv = _LroSrv(("127.0.0.1", 0), _LroHandler)
    srv_port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        hdr_b = base64.urlsafe_b64encode(b'{"alg":"none"}').decode().rstrip("=")
        pay_b = base64.urlsafe_b64encode(json.dumps({"upn": "u@contoso.com", "exp": int(time.time()) + 3600}).encode()).decode().rstrip("=")
        tp = TokenProvider(mode="token", manual_token=f"{hdr_b}.{pay_b}.sig")
        tp.set_manual_token(f"{hdr_b}.{pay_b}.sig")
        ro = PowerBiReadOnlyClient(tp)
        ro._proxies = {}
        t0 = time.perf_counter()
        with patch("pbi_catalog.api.FABRIC_BASE", f"http://127.0.0.1:{srv_port}/v1/"):
            res_files = ro.get_model_tmdl_files("ws-1", "ds-1")
        assert "definition/model.tmdl" in res_files
        assert (time.perf_counter() - t0) < 4.0, "Progressive LRO should not sleep 20s!"
        assert len(client_ports) == 1, f"Expected single persistent TCP client port across POST + LRO GETs, got {client_ports}"
    finally:
        srv.shutdown()
        srv.server_close()

    # 2. Parallel WorkspaceScanner + StudioState monotonic 5-stage progress telemetry
    tmp = Path(tempfile.mkdtemp(prefix="pbi_v11_prog_"))
    try:
        st_state = StudioState(tmp)
        st_state.start_scan_progress(workspaces_count=1, include_reports=True, include_dataflows=True)
        pct_history: list[float] = []

        def _track(evt: dict) -> None:
            st_state.update_scan_progress(evt)
            snap = st_state.get_scan_progress_snapshot()
            pct_history.append(float(snap["percent"]))

        tp2 = TokenProvider(mode="token", manual_token="dummy")
        ro2 = PowerBiReadOnlyClient(tp2)
        scanner = WorkspaceScanner(ro2, st_state.store, log_fn=st_state.log, progress_fn=_track)

        with (
            patch.object(
                ro2,
                "pbi_get_list",
                side_effect=lambda p: (
                    [{"id": "ws-1", "name": "Portfolio WS", "isOnDedicatedCapacity": True}]
                    if p.startswith("groups?")
                    else [{"id": f"ds-{i}", "name": f"Model {i}"} for i in range(1, 16)]
                    if p.endswith("/datasets")
                    else [{"id": f"rep-{i}", "name": f"Report {i}", "datasetId": "ds-1"} for i in range(1, 21)]
                    if p.endswith("/reports")
                    else [{"objectId": "df-1", "name": "DF 1", "generation": 1}]
                    if p.endswith("/dataflows")
                    else []
                ),
            ),
            patch.object(ro2, "get_fabric_workspace_items", return_value=[]),
            patch.object(ro2, "get_model_tmdl_files", return_value={"definition/model.tmdl": "model Model\n", "definition/tables/T.tmdl": "table T\n\tcolumn C\n\t\tdataType: string\n"}),
            patch.object(ro2, "get_report_definition_files", return_value={"definition/pages/P1/page.json": '{"name":"P1","displayName":"Overview"}'}),
            patch.object(ro2, "get_dataflow_definition", return_value={"name": "DF 1", "entities": [{"name": "E1"}]}),
        ):
            scanner.scan_inventory(workspace_ids=["ws-1"])
            scanner.scan_model_definitions(workspace_ids=["ws-1"], refresh=True, include_access=False)
            scanner.scan_report_definitions(workspace_ids=["ws-1"], refresh=True)
            scanner.scan_dataflow_definitions(workspace_ids=["ws-1"], refresh=True)
            generate_portal(
                st_state.store,
                progress_fn=lambda dn, tot, itm: _track({"phase": "portal", "done": dn, "total": tot, "item": itm}),
            )
            st_state.finish_scan_progress(ok=True)
            final_snap = st_state.get_scan_progress_snapshot()
            pct_history.append(float(final_snap["percent"]))

        assert pct_history == sorted(pct_history), f"Progress % was not monotonic: {pct_history}"
        assert final_snap["percent"] == 100.0
        assert final_snap["counts"] == {"workspaces": 1, "models": 15, "reports": 20, "dataflows": 1}
        assert all(sg["status"] == "done" for sg in final_snap["stages"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_v11_column_usage_and_broken_reference_recovery() -> None:
    """Exhaustively verify intra-model + report-layer column usage tracking, safety guard without layouts, and post-deletion broken-reference recovery."""
    tmp = Path(tempfile.mkdtemp(prefix="pbi_v11_col_usage_"))
    try:
        tmdl_files = {
            "definition/model.tmdl": "model Model\n\tculture: en-US\n",
            "definition/relationships.tmdl": (
                "relationship r_active\n"
                "\tfromColumn: 'Fact Sales'.OrderDate\n"
                "\ttoColumn: 'Dim Calendar'.Date\n"
                "relationship r_inactive\n"
                "\tisActive: false\n"
                "\tfromColumn: 'Fact Sales'.ShipDate\n"
                "\ttoColumn: 'Dim Calendar'.Date\n"
                "relationship r_cust\n"
                "\tfromColumn: 'Fact Sales'.CustomerKey\n"
                "\ttoColumn: 'Dim Customer'.CustomerKey\n"
            ),
            "definition/roles/Security.tmdl": (
                "role 'Regional Security'\n"
                "\tmodelPermission: read\n"
                "\ttablePermission 'Dim Customer' = [RegionCode] == \"EMEA\" && 'Dim Customer'[ManagerUpn] == USERPRINCIPALNAME()\n"
                "\ttablePermission 'Fact Sales'\n"
                "\t\tcolumnPermission SecretCost = none\n"
            ),
            "definition/tables/DimCalendar.tmdl": (
                "table 'Dim Calendar'\n"
                "\tcolumn Date\n\t\tdataType: dateTime\n\t\tisKey\n\t\tsourceColumn: Date\n"
                "\tcolumn MonthName\n\t\tdataType: string\n\t\tsortByColumn: MonthSort\n\t\tsourceColumn: MonthName\n"
                "\tcolumn MonthSort\n\t\tdataType: int64\n\t\tisHidden\n\t\tsourceColumn: MonthSort\n"
                "\tcolumn FiscalYear\n\t\tdataType: string\n\t\tsourceColumn: FiscalYear\n"
                "\thierarchy 'Calendar Hierarchy'\n"
                "\t\tlevel 'Fiscal Year'\n\t\t\tcolumn: FiscalYear\n"
            ),
            "definition/tables/DimCustomer.tmdl": (
                "table 'Dim Customer'\n"
                "\tcolumn CustomerKey\n\t\tdataType: int64\n\t\tsourceColumn: CustomerKey\n"
                "\tcolumn 'Country Name'\n\t\tdataType: string\n\t\tsourceColumn: CountryName\n"
                "\tcolumn Tier\n\t\tdataType: string\n\t\tsourceColumn: Tier\n"
                "\tcolumn RegionCode\n\t\tdataType: string\n\t\tsourceColumn: RegionCode\n"
                "\tcolumn ManagerUpn\n\t\tdataType: string\n\t\tisHidden\n\t\tsourceColumn: ManagerUpn\n"
                "\tcolumn SortRank\n\t\tdataType: int64\n\t\tsourceColumn: SortRank\n"
                "\tcolumn BookmarkSeg\n\t\tdataType: string\n\t\tsourceColumn: BookmarkSeg\n"
                "\tcolumn DrillRegion\n\t\tdataType: string\n\t\tsourceColumn: DrillRegion\n"
                "\tcolumn UnusedCustomerFax\n\t\tdataType: string\n\t\tsourceColumn: Fax\n"
                "\thierarchy Geo\n"
                "\t\tlevel Country\n\t\t\tcolumn: 'Country Name'\n"
            ),
            "definition/tables/CurrencyFormat.tmdl": (
                "table Currency\n"
                "\tcolumn FormatMask\n\t\tdataType: string\n\t\tsourceColumn: FormatMask\n"
            ),
            "definition/tables/StagingFeed.tmdl": (
                "table StagingFeed\n"
                "\tcolumn StagingId\n\t\tdataType: int64\n\t\tsourceColumn: StagingId\n"
                "\tcolumn UnusedStagingCol\n\t\tdataType: string\n\t\tsourceColumn: UnusedStagingCol\n"
                "\tpartition StagingFeed = m\n\t\tmode: import\n\t\tsource =\n"
                "\t\t\tlet Source = Sql.Database(\"dw-prod\", \"RAW\") in Source\n"
            ),
            "definition/tables/DerivedLookup.tmdl": (
                "table DerivedLookup\n"
                "\tcolumn StagingId\n\t\tdataType: int64\n\t\tsourceColumn: StagingId\n"
                "\tpartition DerivedLookup = m\n\t\tmode: import\n\t\tsource =\n"
                "\t\t\tlet Src = StagingFeed, Filtered = Table.SelectRows(Src, each [StagingId] > 0) in Filtered\n"
            ),
            "definition/tables/FieldParam.tmdl": (
                "table 'Metric Selector'\n"
                "\tcolumn 'Metric Selector'\n\t\tdataType: string\n\t\tsortByColumn: 'Metric Selector Order'\n"
                "\t\trelatedColumnDetails\n\t\t\tgroupByColumn: 'Metric Selector Fields'\n"
                "\tcolumn 'Metric Selector Fields'\n\t\tdataType: string\n\t\tisHidden\n"
                "\tcolumn 'Metric Selector Order'\n\t\tdataType: int64\n\t\tisHidden\n"
                "\tpartition 'Metric Selector' = calculated\n\t\tmode: import\n\t\tsource =\n"
                "\t\t\t{\n"
                "\t\t\t    (\"Tier\", NAMEOF('Dim Customer'[Tier]), 0)\n"
                "\t\t\t}\n"
            ),
            "definition/tables/TimeCalcGroup.tmdl": (
                "table 'Time Intelligence'\n"
                "\tcalculationGroup\n"
                "\t\tcalculationItem CY = CALCULATE(SELECTEDMEASURE(), 'Dim Calendar'[FiscalYear] = \"FY26\")\n"
                "\tcolumn 'Time Calc'\n\t\tdataType: string\n\t\tsourceColumn: Name\n"
            ),
            "definition/tables/SnapA.tmdl": (
                "table 'Snap A'\n\tcolumn SnapVal\n\t\tdataType: int64\n\t\tsourceColumn: SnapVal\n"
            ),
            "definition/tables/SnapB.tmdl": (
                "table 'Snap B'\n\tcolumn SnapVal\n\t\tdataType: int64\n\t\tsourceColumn: SnapVal\n"
            ),
            "definition/tables/SnapUnion.tmdl": (
                "table 'Snap Union'\n\tcolumn SnapVal\n\t\tdataType: int64\n"
                "\tpartition 'Snap Union' = calculated\n\t\tmode: import\n\t\tsource = UNION('Snap A', 'Snap B')\n"
            ),
            "definition/tables/FactSales.tmdl": (
                "table 'Fact Sales'\n"
                "\trefreshPolicy\n"
                "\t\tsourceExpression =\n"
                "\t\t\tlet\n"
                "\t\t\t\tSource = Sql.Database(\"sql-erp.contoso.net\", \"ERP_PROD\"),\n"
                "\t\t\t\tFiltered = Table.SelectRows(Source, each [ModifiedTimestamp] >= RangeStart and [ModifiedTimestamp] < RangeEnd)\n"
                "\t\t\tin\n"
                "\t\t\t\tFiltered\n"
                "\tmeasure 'Base Sales' = SUM('Fact Sales'[GrossAmt])\n"
                "\t\tformatStringDefinition = SELECTEDVALUE(Currency[FormatMask], \"$#,##0\")\n"
                "\tmeasure 'Net Sales' = VAR x = 1 RETURN [Base Sales]\n"
                "\tcolumn OrderDate\n\t\tdataType: dateTime\n\t\tsourceColumn: OrderDate\n"
                "\tcolumn ShipDate\n\t\tdataType: dateTime\n\t\tsourceColumn: ShipDate\n"
                "\tcolumn CustomerKey\n\t\tdataType: int64\n\t\tsourceColumn: CustomerKey\n"
                "\tcolumn GrossAmt\n\t\tdataType: decimal\n\t\tsourceColumn: GrossAmt\n"
                "\tcolumn UnitCost\n\t\tdataType: decimal\n\t\tsourceColumn: UnitCost\n"
                "\tcolumn Qty\n\t\tdataType: int64\n\t\tsourceColumn: Qty\n"
                "\tcolumn LineCost = [UnitCost] * [Qty]\n\t\tdataType: decimal\n"
                "\tcolumn DiscountAmt\n\t\tdataType: decimal\n\t\tsourceColumn: DiscountAmt\n"
                "\tcolumn CondColorHex\n\t\tdataType: string\n\t\tsourceColumn: CondColorHex\n"
                "\tcolumn PageFilterChannel\n\t\tdataType: string\n\t\tsourceColumn: PageFilterChannel\n"
                "\tcolumn ModifiedTimestamp\n\t\tdataType: dateTime\n\t\tsourceColumn: ModifiedTimestamp\n"
                "\tcolumn SecretCost\n\t\tdataType: decimal\n\t\tsourceColumn: SecretCost\n"
                "\tcolumn LegacyAuditGuid\n\t\tdataType: string\n\t\tsourceColumn: LegacyAuditGuid\n"
                "\tpartition 'Fact Sales' = m\n\t\tmode: import\n\t\tsource =\n"
                "\t\t\tlet Source = Sql.Database(\"sql-erp.contoso.net\", \"ERP_PROD\") in Source\n"
            ),
        }

        store = CatalogStore(tmp)
        st = store.load()
        st["workspaces"]["ws-1"] = {"id": "ws-1", "name": "Commercial BI", "type": "Workspace", "is_dedicated": True}
        st["models"]["ds-col"] = {
            "id": "ds-col",
            "name": "Column Usage Hub",
            "workspace_id": "ws-1",
            "workspace": "Commercial BI",
            "definition_status": "ok",
        }
        st["reports"]["rep-thin"] = {
            "id": "rep-thin",
            "name": "Executive Thin Scorecard",
            "workspace_id": "ws-1",
            "workspace": "Commercial BI",
            "dataset_id": "ds-col",
            "report_type": "PowerBIReport",
            "definition_status": "ok",
        }
        store.save(st)
        store.write_tmdl_bundle("Column Usage Hub", "ds-col", tmdl_files)
        bundle_str = store.read_tmdl_bundle("Column Usage Hub", "ds-col")

        # 1. SAFETY GUARD: When NO report layouts are scanned (has_parsed_layouts == False),
        # intra-model usage badges MUST appear, while unused_columns MUST be 0 (never falsely mark Unreferenced!).
        no_rep_analysis = analyze_model(
            st["models"]["ds-col"],
            bundle_str,
            reports=[{"id": "rep-no-layout", "name": "Unscanned Report", "workspace": "WS"}],
        )
        assert no_rep_analysis["has_parsed_layouts"] is False
        assert no_rep_analysis["stats"]["unused_columns"] == 0

        pbir_files = {
            "definition/report.json": json.dumps(
                {
                    "filterConfig": {
                        "filters": [
                            {
                                "field": {
                                    "Column": {
                                        "Expression": {"SourceRef": {"Entity": "Dim Calendar"}},
                                        "Property": "MonthName",
                                    }
                                }
                            }
                        ]
                    }
                }
            ),
            "definition/pages/pages.json": json.dumps({"pageOrder": ["P1"]}),
            "definition/pages/P1/page.json": json.dumps(
                {
                    "name": "P1",
                    "displayName": "Commercial Overview",
                    "pageBinding": {
                        "type": "Drillthrough",
                        "parameters": [
                            {
                                "field": {
                                    "Column": {
                                        "Expression": {"SourceRef": {"Entity": "Dim Customer"}},
                                        "Property": "DrillRegion",
                                    }
                                }
                            }
                        ],
                    },
                    "filterConfig": {
                        "filters": [
                            {
                                "field": {
                                    "Column": {
                                        "Expression": {"SourceRef": {"Entity": "Fact Sales"}},
                                        "Property": "PageFilterChannel",
                                    }
                                }
                            },
                            {
                                "field": {
                                    "Column": {
                                        "Expression": {"SourceRef": {"Entity": "Fact Sales"}},
                                        "Property": "DeletedFilterFlag",
                                    }
                                }
                            },
                        ]
                    },
                }
            ),
            "definition/pages/P1/visuals/v1/visual.json": json.dumps(
                {
                    "name": "v1",
                    "visual": {
                        "visualType": "tableEx",
                        "query": {
                            "queryState": {
                                "Values": {
                                    "projections": [
                                        {"field": {"Measure": {"Expression": {"SourceRef": {"Entity": "Fact Sales"}}, "Property": "Net Sales"}}},
                                        {"field": {"Measure": {"Expression": {"SourceRef": {"Entity": "Fact Sales"}}, "Property": "Adjusted Margin"}}},
                                        {"field": {"Column": {"Expression": {"SourceRef": {"Entity": "Metric Selector"}}, "Property": "Metric Selector"}}},
                                        {"field": {"Column": {"Expression": {"SourceRef": {"Entity": "Fact Sales"}}, "Property": "DeletedPromoCode"}}},
                                        {"field": {"Column": {"Expression": {"SourceRef": {"Entity": "Dim Calendar"}}, "Property": "Year"}}},
                                    ]
                                }
                            },
                            "sortDefinition": {
                                "sort": [
                                    {
                                        "field": {
                                            "Column": {
                                                "Expression": {"SourceRef": {"Entity": "Dim Customer"}},
                                                "Property": "SortRank",
                                            }
                                        },
                                        "direction": "Ascending",
                                    }
                                ]
                            },
                        },
                        "objects": {
                            "values": [
                                {
                                    "properties": {
                                        "backColor": {
                                            "solid": {
                                                "color": {
                                                    "expr": {
                                                        "FillRule": {
                                                            "Input": {
                                                                "Column": {
                                                                    "Expression": {"SourceRef": {"Entity": "Fact Sales"}},
                                                                    "Property": "CondColorHex",
                                                                }
                                                            }
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            ]
                        },
                    },
                }
            ),
            "definition/bookmarks/b1.bookmark.json": json.dumps(
                {
                    "name": "b1",
                    "explorationState": {
                        "filters": {
                            "byExpr": [
                                {
                                    "Column": {
                                        "Expression": {"SourceRef": {"Entity": "Dim Customer"}},
                                        "Property": "BookmarkSeg",
                                    }
                                }
                            ]
                        }
                    },
                }
            ),
            "definition/reportExtensions.json": json.dumps(
                {
                    "entities": [
                        {
                            "name": "Fact Sales",
                            "measures": [
                                {
                                    "name": "Adjusted Margin",
                                    "expression": "[Net Sales] - SUM('Fact Sales'[DiscountAmt]) - SUM('Fact Sales'[DeletedMarginAdj])",
                                }
                            ],
                        }
                    ]
                }
            ),
        }

        parsed_layout = parse_report_definition_files(pbir_files)
        store.write_report_layout("rep-thin", parsed_layout)
        rep_with_layout = dict(st["reports"]["rep-thin"], layout=parsed_layout)
        full_analysis = analyze_model(
            st["models"]["ds-col"],
            bundle_str,
            reports=[rep_with_layout],
        )

        # Helper to look up column usage dict
        col_map: dict[str, dict] = {}
        for rt in full_analysis["parsed"]["tables"]:
            for rc in rt["columns"]:
                col_map[f"{rt['name']}[{rc['name']}]"] = rc["usage"]

        # Verify every single intra-model & report-layer protection category!
        assert col_map["Fact Sales[OrderDate]"]["key"] is True
        assert col_map["Fact Sales[ShipDate]"]["key"] is True, "Inactive relationship column must be protected!"
        assert col_map["Dim Calendar[Date]"]["key"] is True
        assert col_map["Dim Calendar[MonthSort]"]["sort_by"] is True, "sortByColumn target must be protected!"
        assert col_map["Dim Calendar[MonthName]"]["filter_count"] >= 1
        assert col_map["Dim Calendar[FiscalYear]"]["hierarchy"] is True
        assert col_map["Dim Calendar[FiscalYear]"]["dax_count"] >= 1, "Calc group item ref must be protected!"
        assert col_map["Dim Customer[Country Name]"]["hierarchy"] is True, "Quoted hierarchy column must be protected!"
        assert col_map["Dim Customer[RegionCode]"]["rls"] is True, "Bare row-context RLS column must be protected!"
        assert col_map["Dim Customer[ManagerUpn]"]["rls"] is True, "Qualified RLS column must be protected!"
        assert col_map["Fact Sales[SecretCost]"]["rls"] is True, "OLS columnPermission must be protected!"
        assert col_map["Metric Selector[Metric Selector Fields]"]["field_param"] is True, "groupByColumn must be protected!"
        assert col_map["Metric Selector[Metric Selector Order]"]["sort_by"] is True
        assert col_map["Dim Customer[Tier]"]["dax_count"] >= 1, "NAMEOF() Field Parameter target must be protected!"
        assert col_map["Time Intelligence[Time Calc]"]["key"] is True, "Calc group structural column must be protected!"
        assert col_map["Snap A[SnapVal]"]["dax_count"] >= 1 and col_map["Snap B[SnapVal]"]["dax_count"] >= 1, "UNION set-op columns must be protected!"
        assert col_map["Fact Sales[ModifiedTimestamp]"]["refresh"] is True, "Incremental Refresh column must be protected!"
        assert col_map["StagingFeed[StagingId]"]["refresh"] is True, "Downstream Derived M column must be protected!"
        assert col_map["Currency[FormatMask]"]["dax_count"] >= 1, "Dynamic formatStringDefinition column must be protected!"
        assert col_map["Fact Sales[GrossAmt]"]["dax_count"] >= 1
        assert col_map["Fact Sales[UnitCost]"]["dax_count"] >= 1 and col_map["Fact Sales[Qty]"]["dax_count"] >= 1, "Calc column row-context bare refs must be protected!"
        assert col_map["Fact Sales[DiscountAmt]"]["dax_count"] >= 1, "Thin-report local DAX measure column ref must be protected!"
        assert col_map["Dim Customer[SortRank]"]["visual_count"] >= 1, "Visual sortDefinition column must be protected!"
        assert col_map["Fact Sales[CondColorHex]"]["visual_count"] >= 1, "Conditional formatting fx column must be protected!"
        assert col_map["Fact Sales[PageFilterChannel]"]["filter_count"] >= 1
        assert col_map["Dim Customer[DrillRegion]"]["filter_count"] >= 1, "Drillthrough pageBinding column must be protected!"
        assert col_map["Dim Customer[BookmarkSeg]"]["filter_count"] >= 1, "Bookmark filter column must be protected!"

        # Verify genuinely unreferenced columns ARE accurately caught!
        assert col_map["Fact Sales[LegacyAuditGuid]"]["is_referenced"] is False
        assert col_map["Dim Customer[UnusedCustomerFax]"]["is_referenced"] is False
        assert col_map["StagingFeed[UnusedStagingCol]"]["is_referenced"] is False

        # Verify Post-Deletion Broken-Reference Recovery & Central Classification!
        rep_out = full_analysis["reports"][0]
        broken_refs_strs = [b["ref"] for b in rep_out["broken_refs"]]
        leftover_refs_strs = [b["ref"] for b in rep_out["leftover_refs"]]
        assert "Fact Sales[DeletedPromoCode]" in broken_refs_strs, f"Missing visual broken ref in {broken_refs_strs}"
        assert "Dim Calendar[Year]" in broken_refs_strs, f"Deleted physical 'Year' column must NOT be hidden by auto-date skip: {broken_refs_strs}"
        assert "Fact Sales[DeletedFilterFlag]" in leftover_refs_strs, f"Unconfigured page filter on missing col must be Advice leftover: {leftover_refs_strs}"
        assert "Fact Sales[DeletedFilterFlag]" not in broken_refs_strs, "Unconfigured page filter must NOT inflate broken visual refs!"
        assert "[Adjusted Margin] -> Fact Sales[DeletedMarginAdj]" in broken_refs_strs, f"Missing thin-report local DAX broken ref in {broken_refs_strs}"

        # Verify Portal HTML generation, Unused filter pills, progressive-disclosure scope note, Report X-Ray broken badge, and MCP tool output
        idx_path = generate_portal(store)
        assert idx_path.is_file()
        m_page = next((tmp / "portal" / "models").glob("*.html")).read_text(encoding="utf-8")
        assert 'data-col-usage="unused"' in m_page
        assert 'data-column-usage="unused"' in m_page
        assert "unused</span>" in m_page
        assert 'id="colUnusedScopeNote"' in m_page
        assert 'id="daxUnusedScopeNote"' in m_page
        assert "1 scanned bound report" in m_page
        assert "DeletedMarginAdj" in m_page
        assert "sql-erp.contoso.net" in m_page  # Upstream source endpoint right on Fact Sales to restore deleted column!
        assert "\u2014" not in m_page and "\u2013" not in m_page

        mcp_eng = CatalogMcpEngine(store)
        insp_resp = handle_jsonrpc_message(
            mcp_eng,
            {"jsonrpc": "2.0", "id": 77, "method": "tools/call", "params": {"name": "pbi_inspect_model", "arguments": {"model": "ds-col"}}},
        )
        assert insp_resp is not None and not insp_resp["result"]["isError"]
        insp_json = json.loads(insp_resp["result"]["content"][0]["text"])
        unref_refs = [u["ref"] for u in insp_json.get("unreferenced_columns", [])]
        assert "Fact Sales[LegacyAuditGuid]" in unref_refs
        assert "Dim Customer[UnusedCustomerFax]" in unref_refs
        assert "Dim Customer[ManagerUpn]" not in unref_refs
        assert "Dim Calendar[MonthSort]" not in unref_refs
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_start_studio_cmd_batch_launcher() -> None:
    import os
    import re
    import subprocess
    from unittest.mock import patch

    # Verify zero-arg `pbi-doc-generator` dispatches to Web Studio on 127.0.0.1:8765
    captured_studio: dict = {}
    with patch("pbi_catalog.cli.run_web_studio", side_effect=lambda cat, **kw: captured_studio.update({"cat": cat, **kw})):
        assert cli_main([]) == 0
    assert captured_studio.get("host") == "127.0.0.1" and captured_studio.get("port") == 8765 and captured_studio.get("open_browser") is True

    # Verify `python -m pbi_catalog --version` works when Scripts folder is not on PATH
    res_mod = subprocess.run([sys.executable, "-m", "pbi_catalog", "--version"], cwd=str(ROOT), capture_output=True, text=True, timeout=15)
    from pbi_catalog import __version__ as _pkg_v
    assert res_mod.returncode == 0 and _pkg_v in (res_mod.stdout or ""), f"`python -m pbi_catalog --version` failed: {res_mod.stdout} {res_mod.stderr}"

    cmd_file = ROOT / "Start_Studio.cmd"
    assert cmd_file.is_file(), "Missing Start_Studio.cmd in repository root"
    raw = cmd_file.read_text(encoding="utf-8")

    # Static guard (runs on Linux & Windows): every & and parenthesis on echo/title lines must be ^-escaped
    for lineno, line in enumerate(raw.splitlines(), start=1):
        stripped = line.strip()
        low = stripped.lower()
        if low.startswith(("echo ", "title ")):
            assert not re.search(r"(?<!\^)&", stripped), f"Unescaped '&' on line {lineno} of Start_Studio.cmd: {line!r}"
            assert not re.search(r"(?<!\^)[()]", stripped), f"Unescaped '(' or ')' on line {lineno} of Start_Studio.cmd: {line!r}"

    # Live cmd.exe execution guard on Windows (both with Python and simulated clean PC without Python)
    if os.name == "nt":
        res_ok = subprocess.run(
            ["cmd.exe", "/c", str(cmd_file), "--help"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=20,
        )
        combined_ok = (res_ok.stdout or "") + "\n" + (res_ok.stderr or "")
        assert res_ok.returncode == 0, f"Start_Studio.cmd --help failed (rc={res_ok.returncode}):\n{combined_ok}"
        assert "usage: pbi-doc-generator studio" in combined_ok, f"Unexpected Start_Studio.cmd output:\n{combined_ok}"
        assert "is not recognized" not in combined_ok and "was unexpected at this time" not in combined_ok, combined_ok

        tmp = Path(tempfile.mkdtemp(prefix="pbidoc_cmd_nopy_"))
        try:
            isolated_cmd = tmp / "Start_Studio.cmd"
            shutil.copy2(cmd_file, isolated_cmd)
            clean_env = dict(os.environ)
            sys_root = os.environ.get("SystemRoot", r"C:\Windows")
            # Keep System32 only (excludes C:\Windows\py.exe which lives in %SystemRoot% on GitHub Windows runners)
            clean_env["PATH"] = f"{sys_root}\\System32"
            res_nopy = subprocess.run(
                ["cmd.exe", "/c", str(isolated_cmd)],
                cwd=str(tmp),
                env=clean_env,
                input="\n",
                capture_output=True,
                text=True,
                timeout=15,
            )
            combined_nopy = (res_nopy.stdout or "") + "\n" + (res_nopy.stderr or "")
            assert res_nopy.returncode == 1, f"Expected rc=1 without Python, got {res_nopy.returncode}:\n{combined_nopy}"
            assert "Python 3.10+ was not found" in combined_nopy, combined_nopy
            assert "(no Python needed)" in combined_nopy, combined_nopy
            assert "is not recognized" not in combined_nopy and "was unexpected at this time" not in combined_nopy, combined_nopy
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def test_v12_mcp_server_glama_a_prompts_and_tools() -> None:
    """WP1 (#15): Glama TDQS A MCP protocol, annotations, 14 canonical tools, 5 silent aliases, 4 slash prompts, .csx, diff, CLI diff, and SKILL.md."""
    import contextlib
    import io
    import re
    from scripts.build_demo_portal import build_demo

    tmp = Path(tempfile.mkdtemp(prefix="pbidoc_v12_mcp_"))
    try:
        # 1. SKILL.md parity, PyPI install command, and zero em-dashes
        root_skill = ROOT / "SKILL.md"
        pkg_skill = ROOT / "pbi_catalog" / "resources" / "SKILL.md"
        assert root_skill.is_file(), "Missing root SKILL.md"
        assert pkg_skill.is_file(), "Missing packaged pbi_catalog/resources/SKILL.md"
        root_txt = root_skill.read_text(encoding="utf-8")
        pkg_txt = pkg_skill.read_text(encoding="utf-8")
        assert root_txt == pkg_txt, "SKILL.md and pbi_catalog/resources/SKILL.md diverged!"
        assert "pip install pbi-doc-generator" in root_txt
        assert "\u2014" not in root_txt

        build_demo(tmp)
        store = CatalogStore(tmp)
        engine = CatalogMcpEngine(store)

        # 2. Protocol version negotiation + capabilities.prompts + server instructions + glama.json
        glama_file = ROOT / "glama.json"
        assert glama_file.is_file(), "Missing root glama.json"
        glama_cfg = json.loads(glama_file.read_text(encoding="utf-8"))
        assert glama_cfg.get("$schema") == "https://glama.ai/mcp/schemas/server.json"
        assert "djrien-ai" in (glama_cfg.get("maintainers") or [])

        for req_ver, exp_ver in [
            ("2025-11-25", "2025-11-25"),
            ("2025-06-18", "2025-06-18"),
            ("2025-03-26", "2025-03-26"),
            ("2024-11-05", "2024-11-05"),
            ("1999-01-01", "2025-03-26"),
            (None, "2025-03-26"),
        ]:
            params = {"protocolVersion": req_ver} if req_ver is not None else {}
            r_init = handle_jsonrpc_message(engine, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": params})
            assert r_init is not None and "result" in r_init
            res = r_init["result"]
            assert res["protocolVersion"] == exp_ver, f"Got {res['protocolVersion']} for {req_ver}"
            from pbi_catalog import __version__ as _pkg_v
            assert res["serverInfo"]["version"] == _pkg_v
            assert "prompts" in res["capabilities"] and "tools" in res["capabilities"]
            instr = res.get("instructions") or ""
            assert "pbi_get_catalog_summary" in instr and "PBI_CATALOG_DIR" in instr
            assert "\u2014" not in instr

        # 3. tools/list: exact 14 canonical pbi_<verb>_<noun> tools, annotations, additionalProperties=False, readOnly split
        list_resp = handle_jsonrpc_message(engine, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert list_resp is not None
        tools = list_resp["result"]["tools"]
        assert len(tools) == 14
        expected_names = {
            "pbi_get_catalog_summary",
            "pbi_list_models",
            "pbi_inspect_model",
            "pbi_inspect_table",
            "pbi_search_dax_and_m",
            "pbi_trace_source_impact",
            "pbi_get_measure_lineage",
            "pbi_trace_measure_end_to_end",
            "pbi_inspect_report_layout",
            "pbi_audit_catalog_health",
            "pbi_find_unused_fields",
            "pbi_generate_cleanup_script",
            "pbi_diff_model",
            "pbi_generate_portal",
        }
        got_names = {t["name"] for t in tools}
        assert got_names == expected_names, f"Tool names mismatch: {got_names ^ expected_names}"

        ro_true_cnt = 0
        tools_by_name = {t["name"]: t for t in tools}
        for t in tools:
            assert re.match(r"^pbi_[a-z]+_[a-z0-9_]+$", t["name"]), f"Non-canonical name: {t['name']}"
            schema = t["inputSchema"]
            assert schema.get("additionalProperties") is False, f"Missing additionalProperties:False on {t['name']}"
            ann = t.get("annotations") or {}
            for key in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
                assert key in ann, f"Missing annotation '{key}' on {t['name']}"
            if t["name"] == "pbi_generate_portal":
                assert ann["readOnlyHint"] is False
            else:
                assert ann["readOnlyHint"] is True
                ro_true_cnt += 1
        assert ro_true_cnt == 13

        # Disambiguation cross-references between pbi_get_measure_lineage and pbi_trace_measure_end_to_end
        d_lin = tools_by_name["pbi_get_measure_lineage"]["description"]
        d_e2e = tools_by_name["pbi_trace_measure_end_to_end"]["description"]
        assert "pbi_trace_measure_end_to_end" in d_lin and "BIDIRECTIONAL" in d_lin
        assert "pbi_get_measure_lineage" in d_e2e and "UPSTREAM-ONLY" in d_e2e

        # 4. All 5 silent legacy v1.1 aliases work via tools/call and are NOT in tools/list
        legacy_calls = [
            ("pbi_catalog_summary", {}),
            ("pbi_source_impact", {"source": "CV_SD_DELIVERY_OTIF"}),
            ("pbi_measure_lineage", {"measure": "OTIF %"}),
            ("pbi_report_layout", {"report": "Supply Chain"}),
            ("pbi_health_audit", {}),
        ]
        for alias_name, alias_args in legacy_calls:
            assert alias_name not in got_names
            resp = handle_jsonrpc_message(
                engine,
                {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": alias_name, "arguments": alias_args}},
            )
            assert resp is not None and not resp["result"]["isError"], f"Legacy alias {alias_name} failed: {resp}"

        # 5. prompts/list & prompts/get (4 prompts + -32602 error cases)
        p_list = handle_jsonrpc_message(engine, {"jsonrpc": "2.0", "id": 20, "method": "prompts/list"})
        assert p_list is not None
        prompts = p_list["result"]["prompts"]
        assert len(prompts) == 4
        p_names = {p["name"] for p in prompts}
        assert p_names == {"audit-semantic-model", "trace-breaking-change", "find-unused-bloat", "explain-dax-chain"}

        for pname, pargs in [
            ("audit-semantic-model", {"model": "Global Supply Chain & OTIF Core"}),
            ("trace-breaking-change", {"source": "CV_SD_DELIVERY_OTIF", "change_description": "Rename col"}),
            ("find-unused-bloat", {"model": "Global Supply Chain & OTIF Core", "action": "hide"}),
            ("explain-dax-chain", {"measure": "OTIF %", "model": "Global Supply Chain & OTIF Core"}),
        ]:
            pg = handle_jsonrpc_message(
                engine,
                {"jsonrpc": "2.0", "id": 21, "method": "prompts/get", "params": {"name": pname, "arguments": pargs}},
            )
            assert pg is not None and "result" in pg and len(pg["result"]["messages"]) >= 1

        bad_p = handle_jsonrpc_message(
            engine,
            {"jsonrpc": "2.0", "id": 22, "method": "prompts/get", "params": {"name": "no-such-prompt", "arguments": {}}},
        )
        assert bad_p is not None and bad_p["error"]["code"] == -32602
        missing_arg_p = handle_jsonrpc_message(
            engine,
            {"jsonrpc": "2.0", "id": 23, "method": "prompts/get", "params": {"name": "audit-semantic-model", "arguments": {}}},
        )
        assert missing_arg_p is not None and missing_arg_p["error"]["code"] == -32602

        # 6. pbi_inspect_table
        tbl_resp = handle_jsonrpc_message(
            engine,
            {
                "jsonrpc": "2.0",
                "id": 30,
                "method": "tools/call",
                "params": {
                    "name": "pbi_inspect_table",
                    "arguments": {
                        "model": "Global Supply Chain & OTIF Core",
                        "workspace": "Enterprise Core Semantic Models",
                        "table": "Fact Deliveries",
                        "column_filter": "all",
                    },
                },
            },
        )
        assert tbl_resp is not None and not tbl_resp["result"]["isError"]
        tbl_data = json.loads(tbl_resp["result"]["content"][0]["text"])
        assert tbl_data["table"] == "Fact Deliveries"
        assert tbl_data["total_columns"] > 0 and tbl_data["total_measures"] > 0
        assert len(tbl_data["partitions"]) >= 1 and tbl_data["partitions"][0].get("m_code")

        # 7. pbi_find_unused_fields & pbi_generate_cleanup_script (hide, delete, dry_run_comment, leaf-first, C# escaping, has_parsed_layouts=False guard)
        un_resp = handle_jsonrpc_message(
            engine,
            {
                "jsonrpc": "2.0",
                "id": 31,
                "method": "tools/call",
                "params": {
                    "name": "pbi_find_unused_fields",
                    "arguments": {
                        "model": "Global Supply Chain & OTIF Core",
                        "workspace": "Enterprise Core Semantic Models",
                    },
                },
            },
        )
        assert un_resp is not None and not un_resp["result"]["isError"]
        un_data = json.loads(un_resp["result"]["content"][0]["text"])
        assert un_data["has_parsed_layouts"] is True
        assert un_data["unused_measures_count"] >= 1 or un_data["unused_columns_count"] >= 1

        # Custom synthetic model to verify leaf-first ordering, C# quote escaping, and has_parsed_layouts=False guard
        csx_tmp = Path(tempfile.mkdtemp(prefix="pbidoc_v12_csx_"))
        try:
            csx_store = CatalogStore(csx_tmp)
            st = csx_store.load()
            st["workspaces"]["ws1"] = {"id": "ws1", "name": "WS1", "type": "Workspace"}
            st["models"]["ds-csx"] = {"id": "ds-csx", "name": "CSX Model", "workspace_id": "ws1", "workspace": "WS1", "definition_status": "ok"}
            st["reports"]["rep-csx"] = {"id": "rep-csx", "name": "CSX Report", "workspace_id": "ws1", "workspace": "WS1", "dataset_id": "ds-csx"}
            csx_store.save(st)
            csx_store.write_tmdl_bundle(
                "CSX Model",
                "ds-csx",
                {
                    "definition/model.tmdl": "model Model\n",
                    "definition/tables/Sales.tmdl": (
                        "table 'Fact \"Quoted\" Sales'\n"
                        "\tmeasure 'Used KPI' = SUM('Fact \"Quoted\" Sales'[UsedAmt])\n"
                        "\tmeasure 'Base Unused' = SUM('Fact \"Quoted\" Sales'[UsedAmt])\n"
                        "\tmeasure 'Leaf Unused' = [Base Unused] * 2\n"
                        "\tcolumn UsedAmt\n\t\tdataType: decimal\n\t\tsourceColumn: UsedAmt\n"
                        "\tcolumn 'Unused \"Col\"'\n\t\tdataType: string\n\t\tsourceColumn: UnusedCol\n"
                    ),
                },
            )
            csx_eng = CatalogMcpEngine(csx_store)
            # Without scanned layouts -> guard blocks mutations
            guard_un = json.loads(
                handle_jsonrpc_message(
                    csx_eng,
                    {"jsonrpc": "2.0", "id": 40, "method": "tools/call", "params": {"name": "pbi_find_unused_fields", "arguments": {"model": "ds-csx"}}},
                )["result"]["content"][0]["text"]
            )
            assert guard_un["has_parsed_layouts"] is False and guard_un["unused_columns_count"] == 0 and guard_un["unused_measures_count"] == 0

            guard_csx = json.loads(
                handle_jsonrpc_message(
                    csx_eng,
                    {"jsonrpc": "2.0", "id": 41, "method": "tools/call", "params": {"name": "pbi_generate_cleanup_script", "arguments": {"model": "ds-csx", "action": "delete"}}},
                )["result"]["content"][0]["text"]
            )
            assert guard_csx["has_parsed_layouts"] is False
            assert ".Delete()" not in guard_csx["script_csx"] and "BLOCKED BY SAFETY GUARD" in guard_csx["script_csx"]

            # Add scanned layout referencing Used KPI -> now unused Leaf Unused, Base Unused, Unused "Col" detected!
            csx_store.write_report_layout(
                "rep-csx",
                {
                    "version": 2,
                    "format": "PBIR",
                    "pages": [
                        {
                            "id": "p1",
                            "name": "Overview",
                            "visuals": [
                                {
                                    "id": "v1",
                                    "type": "card",
                                    "fields": [{"entity": 'Fact "Quoted" Sales', "property": "Used KPI", "kind": "measure"}],
                                }
                            ],
                        }
                    ],
                },
            )
            csx_eng_ok = CatalogMcpEngine(csx_store)
            hide_res = json.loads(
                handle_jsonrpc_message(
                    csx_eng_ok,
                    {"jsonrpc": "2.0", "id": 42, "method": "tools/call", "params": {"name": "pbi_generate_cleanup_script", "arguments": {"model": "ds-csx", "action": "hide"}}},
                )["result"]["content"][0]["text"]
            )
            hide_code = hide_res["script_csx"]
            assert "m.IsHidden = true;" in hide_code and "c.IsHidden = true;" in hide_code
            assert r'Fact \"Quoted\" Sales' in hide_code and r'Unused \"Col\"' in hide_code
            assert hide_code.index("Leaf Unused") < hide_code.index("Base Unused"), "Expected leaf-first measure order!"

            del_res = json.loads(
                handle_jsonrpc_message(
                    csx_eng_ok,
                    {"jsonrpc": "2.0", "id": 43, "method": "tools/call", "params": {"name": "pbi_generate_cleanup_script", "arguments": {"model": "ds-csx", "action": "delete"}}},
                )["result"]["content"][0]["text"]
            )
            assert "m.Delete();" in del_res["script_csx"] and "c.Delete();" in del_res["script_csx"]

            dry_res = json.loads(
                handle_jsonrpc_message(
                    csx_eng_ok,
                    {"jsonrpc": "2.0", "id": 44, "method": "tools/call", "params": {"name": "pbi_generate_cleanup_script", "arguments": {"model": "ds-csx", "action": "delete", "dry_run_comment": True}}},
                )["result"]["content"][0]["text"]
            )
            assert "// m.Delete();" in dry_res["script_csx"] and "[DRY RUN]" in dry_res["script_csx"]
        finally:
            shutil.rmtree(csx_tmp, ignore_errors=True)

        # 8. pbi_diff_model: same-name ambiguity error -> workspace disambiguation -> breaking changes + impacted_base_reports + CLI `diff`
        ambig_resp = handle_jsonrpc_message(
            engine,
            {
                "jsonrpc": "2.0",
                "id": 50,
                "method": "tools/call",
                "params": {
                    "name": "pbi_diff_model",
                    "arguments": {
                        "base_model": "Global Supply Chain",
                        "target_model": "Global Supply Chain",
                    },
                },
            },
        )
        assert ambig_resp is not None
        ambig_payload = json.loads(ambig_resp["result"]["content"][0]["text"])
        assert "error" in ambig_payload and len(ambig_payload.get("candidates") or []) >= 2

        diff_resp = handle_jsonrpc_message(
            engine,
            {
                "jsonrpc": "2.0",
                "id": 51,
                "method": "tools/call",
                "params": {
                    "name": "pbi_diff_model",
                    "arguments": {
                        "base_model": "Global Supply Chain",
                        "target_model": "Global Supply Chain",
                        "base_workspace": "Enterprise Core Semantic Models",
                        "target_workspace": "Supply Chain - DEV",
                    },
                },
            },
        )
        assert diff_resp is not None and not diff_resp["result"]["isError"]
        diff_data = json.loads(diff_resp["result"]["content"][0]["text"])
        assert diff_data["summary"]["breaking_changes"] >= 1
        assert len(diff_data.get("impacted_base_reports") or []) >= 1

        # CLI `diff` subcommand
        diff_md_out = tmp / "prod_vs_dev.md"
        rc_diff = cli_main(
            [
                "diff",
                "Global Supply Chain",
                "Global Supply Chain",
                "--base-workspace",
                "Enterprise Core Semantic Models",
                "--target-workspace",
                "Supply Chain - DEV",
                "--catalog",
                str(tmp),
                "-o",
                str(diff_md_out),
            ]
        )
        assert rc_diff == 0 and diff_md_out.is_file()
        diff_md = diff_md_out.read_text(encoding="utf-8")
        assert "Breaking Changes" in diff_md and "\u2014" not in diff_md
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_v12_governance_rls_filters_bookmarks_visuals() -> None:
    """WP2 (#17): RLS-bypass security radar (incl. anonymous redaction), hidden/locked hardcoded filters, stale bookmarks, implicit measures, visual overload (>15), and custom visuals inventory."""
    tmp = Path(tempfile.mkdtemp(prefix="pbidoc_v12_gov_"))
    try:
        tmdl_rls = {
            "definition/model.tmdl": "model Model\n",
            "definition/roles/RegionRLS.tmdl": (
                "role 'Region Viewer'\n"
                "\tmodelPermission: read\n"
                "\ttablePermission Sales = [Region] == \"EMEA\"\n"
            ),
            "definition/tables/Sales.tmdl": (
                "table Sales\n"
                "\tmeasure 'Total Sales' = SUM(Sales[Amount])\n"
                "\tcolumn Region\n\t\tdataType: string\n\t\tsourceColumn: Region\n"
                "\tcolumn Amount\n\t\tdataType: double\n\t\tsourceColumn: Amount\n"
                "\tcolumn Status\n\t\tdataType: string\n\t\tsourceColumn: Status\n"
            ),
        }
        tmdl_no_rls = {k: v for k, v in tmdl_rls.items() if "roles/" not in k}

        # 1. RLS-Bypass: Admin/Member/Contributor triggers bad rls_bypass; Viewer-only or no-RLS does NOT
        a_bypass = analyze_model(
            {
                "id": "ds-rls",
                "name": "RLS Model",
                "workspace": "Finance WS",
                "workspace_id": "ws-fin",
                "workspace_users": [
                    {"displayName": "Alice Admin", "emailAddress": "alice.admin@contoso.example", "groupUserAccessRight": "Admin"},
                    {"displayName": "Bob Contrib", "emailAddress": "bob.contrib@contoso.example", "groupUserAccessRight": "Contributor"},
                    {"displayName": "Vera Viewer", "emailAddress": "vera.viewer@contoso.example", "groupUserAccessRight": "Viewer"},
                ],
            },
            tmdl_rls,
        )
        rls_findings = [f for f in a_bypass["findings"] if f.get("category") == "rls_bypass"]
        assert len(rls_findings) == 1 and rls_findings[0]["severity"] == "bad"
        assert "Alice Admin" in rls_findings[0]["detail"] and "Bob Contrib" in rls_findings[0]["detail"]
        assert "Vera Viewer" not in rls_findings[0]["detail"]
        assert a_bypass["stats"]["rls_bypass_count"] == 2

        a_viewer_only = analyze_model(
            {
                "id": "ds-rls-v",
                "name": "RLS Viewer Model",
                "workspace": "Finance WS",
                "workspace_id": "ws-fin",
                "workspace_users": [
                    {"displayName": "Vera Viewer", "groupUserAccessRight": "Viewer"},
                ],
            },
            tmdl_rls,
        )
        assert not [f for f in a_viewer_only["findings"] if f.get("category") == "rls_bypass"]

        a_no_rls = analyze_model(
            {
                "id": "ds-norls",
                "name": "No RLS Model",
                "workspace": "Finance WS",
                "workspace_id": "ws-fin",
                "workspace_users": [
                    {"displayName": "Alice Admin", "groupUserAccessRight": "Admin"},
                ],
            },
            tmdl_no_rls,
        )
        assert not [f for f in a_no_rls["findings"] if f.get("category") == "rls_bypass"]

        # 2. Hidden/locked hardcoded filters (report, page, visual) + filter-restoring/stale bookmarks + implicit measures + >15 overload (excluding decorative) + custom visuals
        visuals_pbir: dict[str, str] = {}
        # 16 data visuals (triggers >15 overload) + 4 decorative shapes/textboxes (excluded from overload count)
        for i in range(16):
            v_payload: dict = {
                "name": f"vis_{i}",
                "visual": {
                    "visualType": "DenebVegaLiteVisual" if i == 0 else "clusteredColumnChart",
                    "query": {
                        "queryState": {
                            "Values": {
                                "projections": [
                                    {
                                        "field": (
                                            {
                                                "Aggregation": {
                                                    "Expression": {"Column": {"Expression": {"SourceRef": {"Entity": "Sales"}}, "Property": "Amount"}},
                                                    "Function": 0,
                                                }
                                            }
                                            if i == 0
                                            else {"Measure": {"Expression": {"SourceRef": {"Entity": "Sales"}}, "Property": "Total Sales"}}
                                        )
                                    }
                                ]
                            }
                        }
                    },
                },
            }
            if i == 1:
                v_payload["filterConfig"] = {
                    "filters": [
                        {
                            "name": "vf_hidden",
                            "type": "Categorical",
                            "isHiddenInViewMode": True,
                            "field": {"Column": {"Expression": {"SourceRef": {"Entity": "Sales"}}, "Property": "Status"}},
                            "filter": {
                                "Where": [
                                    {
                                        "Condition": {
                                            "In": {
                                                "Expressions": [{"Column": {"Expression": {"SourceRef": {"Entity": "Sales"}}, "Property": "Status"}}],
                                                "Values": [[{"Literal": {"Value": "'SECRET_VIS_FILTER'"}}]],
                                            }
                                        }
                                    }
                                ]
                            },
                        }
                    ]
                }
            visuals_pbir[f"definition/pages/P1/visuals/vis_{i}/visual.json"] = json.dumps(v_payload)

        for d_i in range(4):
            visuals_pbir[f"definition/pages/P1/visuals/dec_{d_i}/visual.json"] = json.dumps(
                {"name": f"dec_{d_i}", "visual": {"visualType": "textbox"}}
            )

        # Second page with 12 data visuals + 6 decorative shapes (12 <= 15 -> must NOT trigger overload!)
        for i in range(12):
            visuals_pbir[f"definition/pages/P2/visuals/p2v_{i}/visual.json"] = json.dumps(
                {"name": f"p2v_{i}", "visual": {"visualType": "card"}}
            )
        for d_i in range(6):
            visuals_pbir[f"definition/pages/P2/visuals/p2d_{d_i}/visual.json"] = json.dumps(
                {"name": f"p2d_{d_i}", "visual": {"visualType": "shape"}}
            )

        pbir_files = {
            "definition/report.json": json.dumps(
                {
                    "filterConfig": {
                        "filters": [
                            {
                                "name": "rf_locked",
                                "type": "Categorical",
                                "isLockedInViewMode": True,
                                "field": {"Column": {"Expression": {"SourceRef": {"Entity": "Sales"}}, "Property": "Region"}},
                                "filter": {
                                    "Where": [
                                        {
                                            "Condition": {
                                                "In": {
                                                    "Expressions": [{"Column": {"Expression": {"SourceRef": {"Entity": "Sales"}}, "Property": "Region"}}],
                                                    "Values": [[{"Literal": {"Value": "'SECRET_REP_REGION'"}}]],
                                                }
                                            }
                                        }
                                    ]
                                },
                            }
                        ]
                    }
                }
            ),
            "definition/pages/pages.json": json.dumps({"pageOrder": ["P1", "P2"]}),
            "definition/pages/P1/page.json": json.dumps(
                {
                    "name": "P1",
                    "displayName": "Overloaded Page",
                    "filterConfig": {
                        "filters": [
                            {
                                "name": "pf_hidden",
                                "type": "Categorical",
                                "isHiddenInViewMode": True,
                                "field": {"Column": {"Expression": {"SourceRef": {"Entity": "Sales"}}, "Property": "Region"}},
                                "filter": {
                                    "Where": [
                                        {
                                            "Condition": {
                                                "In": {
                                                    "Expressions": [{"Column": {"Expression": {"SourceRef": {"Entity": "Sales"}}, "Property": "Region"}}],
                                                    "Values": [[{"Literal": {"Value": "'SECRET_PAGE_VAL'"}}]],
                                                }
                                            }
                                        }
                                    ]
                                },
                            }
                        ]
                    },
                }
            ),
            "definition/pages/P2/page.json": json.dumps({"name": "P2", "displayName": "Healthy Page"}),
            "definition/bookmarks/bm1.bookmark.json": json.dumps(
                {
                    "name": "bm1",
                    "displayName": "Stale Q1 Filter Bookmark",
                    "options": {"applyOnlyToTargetVisuals": False},
                    "explorationState": {
                        "filters": {
                            "byExpr": [
                                {
                                    "Column": {"Expression": {"SourceRef": {"Entity": "Sales"}}, "Property": "DeletedBookmarkCol"},
                                    "filter": {
                                        "Where": [
                                            {
                                                "Condition": {
                                                    "In": {
                                                        "Expressions": [{"Column": {"Expression": {"SourceRef": {"Entity": "Sales"}}, "Property": "DeletedBookmarkCol"}}],
                                                        "Values": [[{"Literal": {"Value": "'SECRET_BOOKMARK_VAL'"}}]],
                                                    }
                                                }
                                            }
                                        ]
                                    },
                                }
                            ]
                        }
                    },
                }
            ),
            **visuals_pbir,
        }

        parsed_layout = parse_report_definition_files(pbir_files)
        # Verify redact_report_layout_literals scrubs hidden filter literals AND bookmark literals
        redacted = redact_report_layout_literals(parsed_layout)
        redacted_blob = json.dumps(redacted)
        for secret_val in ("SECRET_REP_REGION", "SECRET_PAGE_VAL", "SECRET_VIS_FILTER", "SECRET_BOOKMARK_VAL"):
            assert secret_val not in redacted_blob, f"Leaked literal {secret_val} after redaction!"

        rep_entry = {"id": "rep-gov", "name": "Governance Report", "workspace": "Finance WS", "workspace_id": "ws-fin", "dataset_id": "ds-rls", "layout": parsed_layout}
        a_full = analyze_model(
            {
                "id": "ds-rls",
                "name": "RLS Model",
                "workspace": "Finance WS",
                "workspace_id": "ws-fin",
                "workspace_users": [
                    {"displayName": "Alice Admin", "emailAddress": "alice.admin@contoso.example", "groupUserAccessRight": "Admin"},
                ],
            },
            tmdl_rls,
            reports=[rep_entry],
        )

        cats = {f.get("category") for f in a_full["findings"]}
        assert "rls_bypass" in cats
        assert "hidden_filters" in cats
        assert "visual_perf" in cats
        assert a_full["stats"]["hidden_hardcoded_filters"] == 3
        assert a_full["stats"]["stale_bookmarks"] >= 1
        assert a_full["stats"]["implicit_measures"] >= 1
        assert a_full["stats"]["overloaded_pages"] == 1  # Only P1 (16 data visuals), NOT P2 (12 data + 6 decorative)

        cv_types = [c["visual_type"] for c in a_full["custom_visuals"]]
        assert "DenebVegaLiteVisual" in cv_types
        assert "clusteredColumnChart" not in cv_types and "textbox" not in cv_types and "card" not in cv_types

        # 3. Anonymous portal redacts RLS-bypass principal names/emails
        store = CatalogStore(tmp)
        st = store.load()
        st["workspaces"]["ws-fin"] = {
            "id": "ws-fin",
            "name": "Finance WS",
            "type": "Workspace",
            "users": [{"displayName": "Alice Admin", "emailAddress": "alice.admin@contoso.example", "groupUserAccessRight": "Admin"}],
        }
        st["models"]["ds-rls"] = {
            "id": "ds-rls",
            "name": "RLS Model",
            "workspace_id": "ws-fin",
            "workspace": "Finance WS",
            "workspace_users": st["workspaces"]["ws-fin"]["users"],
            "definition_status": "ok",
        }
        st["reports"]["rep-gov"] = {
            "id": "rep-gov",
            "name": "Governance Report",
            "workspace_id": "ws-fin",
            "workspace": "Finance WS",
            "dataset_id": "ds-rls",
            "definition_status": "ok",
        }
        store.save(st)
        store.write_tmdl_bundle("RLS Model", "ds-rls", tmdl_rls)
        store.write_report_layout("rep-gov", parsed_layout)

        anon_idx = generate_portal(store, anonymous=True)
        anon_all_html = anon_idx.read_text(encoding="utf-8") + "".join(
            p.read_text(encoding="utf-8") for p in (tmp / "portal" / "models").glob("*.html")
        )
        assert "Alice Admin" not in anon_all_html and "alice.admin@contoso.example" not in anon_all_html
        assert "SECRET_REP_REGION" not in anon_all_html and "SECRET_BOOKMARK_VAL" not in anon_all_html
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_v12_pro_pbix_export_fallback() -> None:
    """WP3 (#16): Opt-in Pro .pbix export fallback (default False never exports; True converts PBIX, tags definition_source, cleans temp files; request_bytes enforces _assert_readonly)."""
    from unittest.mock import patch
    import pbi_catalog.scanner as scanner_mod

    # 1. request_bytes enforces _assert_readonly
    ro = PowerBiReadOnlyClient(TokenProvider(mode="token", manual_token="dummy"))
    for bad_method, bad_url in [
        ("DELETE", "https://api.powerbi.com/v1.0/myorg/groups/w1/reports/r1"),
        ("POST", "https://api.powerbi.com/v1.0/myorg/groups/w1/datasets/d1/refreshes"),
    ]:
        blocked = False
        try:
            ro.request_bytes(bad_method, bad_url)
        except PermissionError:
            blocked = True
        assert blocked, f"request_bytes failed to block {bad_method} {bad_url}"

    tmp = Path(tempfile.mkdtemp(prefix="pbidoc_v12_pro_"))
    try:
        store = CatalogStore(tmp)
        st = store.load()
        st["workspaces"]["ws-pro"] = {"id": "ws-pro", "name": "Sales Pro", "type": "Workspace"}
        st["models"]["ds-pro"] = {
            "id": "ds-pro",
            "name": "Pro Sales Model",
            "workspace_id": "ws-pro",
            "workspace": "Sales Pro",
            "definition_status": "pending",
        }
        st["reports"]["rep-pro"] = {
            "id": "rep-pro",
            "name": "Pro Sales Report",
            "workspace_id": "ws-pro",
            "workspace": "Sales Pro",
            "dataset_id": "ds-pro",
            "report_type": "PowerBIReport",
        }
        store.save(st)

        scanner = WorkspaceScanner(ro, store, log_fn=lambda *_: None)

        # 2. Default pro_export_fallback=False NEVER calls export_report_pbix
        export_calls: list[tuple[str, str, Path]] = []

        def _fake_export(ws_id: str, rep_id: str, dest: Path) -> Path:
            export_calls.append((ws_id, rep_id, Path(dest)))
            Path(dest).write_bytes(b"PK\x03\x04mock_pbix")
            return Path(dest)

        with (
            patch.object(ro, "get_model_tmdl_files", side_effect=RuntimeError("HTTP 403 Forbidden: getDefinition blocked")),
            patch.object(ro, "export_report_pbix", side_effect=_fake_export),
        ):
            st_off = scanner.scan_model_definitions(workspace_ids=["ws-pro"], refresh=True, include_access=False, pro_export_fallback=False)
        assert len(export_calls) == 0, "export_report_pbix must NEVER run when pro_export_fallback=False!"
        assert st_off["models"]["ds-pro"]["definition_status"] != "ok"

        # 3. Opt-in pro_export_fallback=True converts PBIX -> TMDL + layout, marks definition_source == "pro_pbix_export", and deletes temp .pbix!
        mock_tmdl = {
            "definition/model.tmdl": "model Model\n",
            "definition/tables/Orders.tmdl": "table Orders\n\tcolumn OrderId\n\t\tdataType: int64\n\t\tsourceColumn: OrderId\n",
        }
        mock_layout = {
            "version": 2,
            "format": "PBIX",
            "pages": [{"id": "p1", "name": "Pro Page", "visuals": [{"id": "v1", "type": "card", "fields": []}]}],
            "report_measures": [],
        }
        with (
            patch.object(ro, "get_model_tmdl_files", side_effect=RuntimeError("HTTP 403 Forbidden: getDefinition blocked")),
            patch.object(ro, "export_report_pbix", side_effect=_fake_export),
            patch.object(scanner_mod, "_pbix_or_xlsx_to_tmdl_files", return_value=mock_tmdl),
            patch.object(scanner_mod, "parse_pbix_report", return_value=mock_layout),
        ):
            st_on = scanner.scan_model_definitions(workspace_ids=["ws-pro"], refresh=True, include_access=False, pro_export_fallback=True)

        assert len(export_calls) == 1
        exported_tmp_path = export_calls[0][2]
        assert not exported_tmp_path.exists(), f"Temporary .pbix file was leaked on disk: {exported_tmp_path}"
        assert st_on["models"]["ds-pro"]["definition_status"] == "ok"
        assert st_on["models"]["ds-pro"]["definition_source"] == "pro_pbix_export"
        assert store.read_report_layout("rep-pro") is not None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_v12_fabric_notebooks_ast_and_medallion_lineage() -> None:
    """WP4 (#18): PySpark AST, CTE-aware Spark SQL, .ipynb, Warehouse DDL, secret masking, local Fabric Git workspace Medallion lineage, fault isolation, and 5-layer pure-PBI zero-regression."""
    from unittest.mock import patch
    from pbi_catalog.fabric_notebooks import parse_notebook_content, parse_spark_sql_lineage, parse_warehouse_sql_ddl

    # 1. PySpark AST (spark.read.table, delta path, f-string var resolution, saveAsTable, DeltaTable.forName().merge, # META default_lakehouse, secret masking)
    py_nb_text = """# Fabric notebook source
# METADATA ********************
# META {
# META   "dependencies": {
# META     "lakehouse": {
# META       "default_lakehouse": "lh-silver-guid",
# META       "default_lakehouse_name": "lh_silver"
# META     }
# META   }
# META }
# CELL ********************
src_schema = "bronze_erp"
token = "AccountKey=SuperSecretFabricKey12345=="
df_orders = spark.read.table(f"lh_bronze.{src_schema}.raw_orders")
df_rates = spark.read.format("delta").load("abfss://ws@onelake.dfs.fabric.microsoft.com/lh_bronze.Lakehouse/Tables/fx_rates")
df_orders.write.mode("overwrite").saveAsTable("silver_orders")
from delta.tables import DeltaTable
DeltaTable.forName(spark, "lh_gold.gold_fact_orders").alias("t").merge(df_orders.alias("s"), "t.id = s.id").execute()
# CELL ********************
# MAGIC %%sql
# MAGIC WITH staged_cte AS (
# MAGIC     SELECT * FROM lh_silver.silver_orders
# MAGIC )
# MAGIC MERGE INTO lh_gold.gold_summary AS tgt
# MAGIC USING staged_cte AS src ON tgt.id = src.id
# MAGIC WHEN MATCHED THEN UPDATE SET tgt.amt = src.amt
"""
    parsed_py = parse_notebook_content({"notebook-content.py": py_nb_text}, notebook_name="NB_Bronze_To_Gold")
    assert parsed_py["default_lakehouse"] == "lh_silver"
    read_tables = {r["table"].lower() for r in parsed_py["reads"]}
    write_tables = {w["table"].lower() for w in parsed_py["writes"]}
    assert "raw_orders" in read_tables and "fx_rates" in read_tables and "silver_orders" in read_tables
    assert "staged_cte" not in read_tables, "CTE name leaked into physical SQL reads!"
    assert "silver_orders" in write_tables and "gold_fact_orders" in write_tables and "gold_summary" in write_tables
    assert "SuperSecretFabricKey12345" not in parsed_py["code_preview"]

    # 2. CTE-aware standalone Spark SQL & .ipynb & Warehouse SQL DDL
    sql_res = parse_spark_sql_lineage(
        "WITH cte_a AS (SELECT * FROM lh_bronze.raw_sales), cte_b AS (SELECT * FROM cte_a) MERGE INTO lh_silver.clean_sales t USING cte_b s ON t.id = s.id WHEN MATCHED THEN UPDATE SET t.v = s.v",
        default_lakehouse="lh_silver",
    )
    assert {r["table"].lower() for r in sql_res["reads"]} == {"raw_sales"}
    assert {w["table"].lower() for w in sql_res["writes"]} == {"clean_sales"}

    ipynb_payload = json.dumps(
        {
            "metadata": {"dependencies": {"lakehouse": {"default_lakehouse_name": "lh_gold"}}},
            "cells": [
                {"cell_type": "code", "source": ["%%sql\n", "INSERT INTO gold_kpi SELECT * FROM lh_silver.clean_sales\n"]},
            ],
        }
    )
    parsed_ipynb = parse_notebook_content(ipynb_payload, notebook_name="NB_Ipynb")
    assert any(r["table"] == "clean_sales" for r in parsed_ipynb["reads"])
    assert any(w["table"] == "gold_kpi" for w in parsed_ipynb["writes"])

    wh_ddl = parse_warehouse_sql_ddl(
        "CREATE TABLE dbo.dim_vendor (id INT);\nGO\nCREATE VIEW dbo.vw_vendor_kpi AS SELECT * FROM lh_gold.gold_fact_orders JOIN dbo.dim_vendor ON 1=1;",
        warehouse_name="wh_analytics",
    )
    assert any(t["table"] == "dim_vendor" for t in wh_ddl["tables"])
    assert len(wh_ddl["views"]) == 1 and any(r["table"] == "gold_fact_orders" for r in wh_ddl["reads"])

    # 3. Local Fabric Git Workspace folder -> register_local_any -> multi-hop E2E graph + measure-doc Markdown
    tmp = Path(tempfile.mkdtemp(prefix="pbidoc_v12_fabric_git_"))
    try:
        git_ws = tmp / "FabricGitWS"
        (git_ws / "lh_bronze.Lakehouse").mkdir(parents=True)
        (git_ws / "lh_bronze.Lakehouse" / "tables.json").write_text(json.dumps({"tables": [{"name": "raw_orders"}]}), encoding="utf-8")
        (git_ws / "lh_gold.Lakehouse").mkdir(parents=True)
        (git_ws / "lh_gold.Lakehouse" / "tables.json").write_text(json.dumps({"tables": [{"name": "gold_fact_orders"}]}), encoding="utf-8")
        (git_ws / "wh_core.Warehouse").mkdir(parents=True)
        (git_ws / "wh_core.Warehouse" / "views.sql").write_text("CREATE VIEW dbo.vw_orders AS SELECT * FROM lh_gold.gold_fact_orders;", encoding="utf-8")
        (git_ws / "NB_Orders_ETL.Notebook").mkdir(parents=True)
        (git_ws / "NB_Orders_ETL.Notebook" / "notebook-content.py").write_text(
            'df = spark.read.table("lh_bronze.raw_orders")\ndf.write.saveAsTable("lh_gold.gold_fact_orders")\n',
            encoding="utf-8",
        )
        sm_tbls = git_ws / "OrdersDL.SemanticModel" / "definition" / "tables"
        sm_tbls.mkdir(parents=True)
        (sm_tbls.parent / "model.tmdl").write_text("model Model\n\tculture: en-US\n", encoding="utf-8")
        (sm_tbls.parent / "expressions.tmdl").write_text(
            'expression DatabaseQuery =\n\tlet\n\t\tSource = Sql.Database("onelake.dfs.fabric.microsoft.com", "lh_gold")\n\tin\n\t\tSource\n',
            encoding="utf-8",
        )
        (sm_tbls / "FactOrders.tmdl").write_text(
            "table 'Fact Orders'\n"
            "\tmeasure 'Total Orders' = COUNTROWS('Fact Orders')\n"
            "\tcolumn OrderId\n\t\tdataType: int64\n\t\tsourceColumn: OrderId\n"
            "\tpartition 'Fact Orders' = entity\n"
            "\t\tmode: directLake\n"
            "\t\tsource\n"
            "\t\t\tentityName: gold_fact_orders\n"
            "\t\t\texpressionSource: DatabaseQuery\n",
            encoding="utf-8",
        )
        (git_ws / "OrdersDL.Report" / "definition" / "pages" / "P1" / "visuals" / "v1").mkdir(parents=True)
        (git_ws / "OrdersDL.Report" / "definition.pbir").write_text(
            json.dumps({"datasetReference": {"byPath": {"path": "../OrdersDL.SemanticModel"}}}),
            encoding="utf-8",
        )
        (git_ws / "OrdersDL.Report" / "definition" / "pages" / "pages.json").write_text(json.dumps({"pageOrder": ["P1"]}), encoding="utf-8")
        (git_ws / "OrdersDL.Report" / "definition" / "pages" / "P1" / "page.json").write_text(json.dumps({"name": "P1", "displayName": "Orders"}), encoding="utf-8")
        (git_ws / "OrdersDL.Report" / "definition" / "pages" / "P1" / "visuals" / "v1" / "visual.json").write_text(
            json.dumps(
                {
                    "name": "v1",
                    "visual": {
                        "visualType": "card",
                        "query": {
                            "queryState": {
                                "Values": {
                                    "projections": [
                                        {"field": {"Measure": {"Expression": {"SourceRef": {"Entity": "Fact Orders"}}, "Property": "Total Orders"}}}
                                    ]
                                }
                            }
                        },
                    },
                }
            ),
            encoding="utf-8",
        )

        cat_dir = tmp / "cat_fabric"
        store = CatalogStore(cat_dir)
        WorkspaceScanner.register_local_any(store, str(git_ws))
        eng = CatalogMcpEngine(store)
        analyses = eng._load_analyses()
        graph = build_e2e_graph(store, analyses)
        node_kinds = {n.get("kind") for n in (graph.get("nodes") or {}).values()}
        assert "fabric_notebook" in node_kinds and "lakehouse_table" in node_kinds

        from pbi_catalog.e2e_lineage import find_nodes
        m_nodes = find_nodes(graph, "Total Orders", kinds=("measure",))
        assert len(m_nodes) >= 1
        md = render_measure_doc_markdown(graph, m_nodes[0]["id"])
        assert "NB_Orders_ETL" in md and "gold_fact_orders" in md and "raw_orders" in md

        # 4. Fault isolation: mocked 403/404 on Fabric notebook & lakehouse endpoints -> 0 crashes
        ro = PowerBiReadOnlyClient(TokenProvider(mode="token", manual_token="dummy"))
        f_store = CatalogStore(tmp / "cat_fault")
        fst = f_store.load()
        fst["workspaces"]["ws-f"] = {"id": "ws-f", "name": "Fabric WS", "type": "Workspace"}
        fst["fabric_items"] = {
            "lh-1": {"id": "lh-1", "name": "lh_denied", "type": "Lakehouse", "workspace_id": "ws-f", "workspace": "Fabric WS"},
            "nb-1": {"id": "nb-1", "name": "nb_missing", "type": "Notebook", "workspace_id": "ws-f", "workspace": "Fabric WS"},
        }
        f_store.save(fst)
        f_scanner = WorkspaceScanner(ro, f_store, log_fn=lambda *_: None)
        with (
            patch.object(ro, "get_fabric_lakehouse_tables", side_effect=RuntimeError("HTTP 403 Forbidden")),
            patch.object(ro, "get_fabric_notebook_definition", side_effect=RuntimeError("HTTP 404 Not Found")),
        ):
            res_st = f_scanner.scan_fabric_notebooks_and_tables(workspace_ids=["ws-f"])
        assert isinstance(res_st, dict)

        # 5. Pure Power BI catalog (0 notebooks/tables) produces exact v1.1 5-layer lineage (no fabric_notebook / lakehouse_table nodes)
        pbi_store = CatalogStore(tmp / "cat_pure_pbi")
        pst = pbi_store.load()
        pst["workspaces"]["ws-p"] = {"id": "ws-p", "name": "Pure PBI WS", "type": "Workspace"}
        pst["models"]["ds-p"] = {"id": "ds-p", "name": "Pure PBI Model", "workspace_id": "ws-p", "workspace": "Pure PBI WS", "definition_status": "ok"}
        pst["reports"]["rep-p"] = {"id": "rep-p", "name": "Pure PBI Report", "workspace_id": "ws-p", "workspace": "Pure PBI WS", "dataset_id": "ds-p"}
        pbi_store.save(pst)
        pbi_store.write_tmdl_bundle(
            "Pure PBI Model",
            "ds-p",
            {
                "definition/model.tmdl": "model Model\n",
                "definition/tables/Sales.tmdl": (
                    "table Sales\n\tmeasure Rev = SUM(Sales[Amt])\n\tcolumn Amt\n\t\tdataType: double\n\t\tsourceColumn: Amt\n"
                    "\tpartition Sales = m\n\t\tmode: import\n\t\tsource =\n\t\t\tlet Source = Sql.Database(\"sql-prod\", \"DW\") in Source\n"
                ),
            },
        )
        pbi_eng = CatalogMcpEngine(pbi_store)
        pbi_graph = build_e2e_graph(pbi_store, pbi_eng._load_analyses())
        pbi_kinds = {n.get("kind") for n in (pbi_graph.get("nodes") or {}).values()}
        assert "fabric_notebook" not in pbi_kinds and "lakehouse_table" not in pbi_kinds
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_v12_ui_contracts_and_zero_regression() -> None:
    """WP5/Zero-Regression: Studio Mode 1/2/3 contracts, /api/mcp-selftest, /api/skill-md, non-Fabric portal invariants, enriched demo portal contracts, and zero em-dashes."""
    import re
    from scripts.build_demo_portal import build_demo

    tmp = Path(tempfile.mkdtemp(prefix="pbidoc_v12_ui_"))
    try:
        # 1. Studio HTTP UI contracts (Mode 1, Mode 2, Mode 3, /api/mcp-selftest, /api/skill-md)
        httpd, _ = create_studio_server(tmp / "studio_cat", host="127.0.0.1", port=0)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{port}"
            with urllib.request.urlopen(f"{base}/", timeout=5) as r:
                studio_html = r.read().decode("utf-8")

            # Mode 1: chkProExportFallback present and unchecked by default
            m_chk = re.search(r'<input[^>]+id="chkProExportFallback"[^>]*>', studio_html)
            assert m_chk is not None and "checked" not in m_chk.group(0).lower()

            # Mode 2: handleNativeFolder accepts Fabric Git extensions (.py, .ipynb, .sql, .platform)
            m_fn = re.search(r"async function handleNativeFolder[\s\S]{0,1000}", studio_html)
            assert m_fn is not None
            for ext in (".py", ".ipynb", ".sql", ".platform"):
                assert ext in m_fn.group(0), f"Missing Fabric extension {ext} in handleNativeFolder"

            # Mode 3: mcpClientsData JSON schema accuracy (VS Code servers+stdio, Claude/Cursor/Antigravity mcpServers, canonical key pbi-doc-generator)
            m_mcp = re.search(r'<script type="application/json" id="mcpClientsData">([\s\S]*?)</script>', studio_html)
            assert m_mcp is not None
            clients_map = json.loads(m_mcp.group(1))
            vs_snip = json.loads(clients_map["vscode"]["snippet"])
            assert "servers" in vs_snip and vs_snip["servers"]["pbi-doc-generator"]["type"] == "stdio"
            for cname in ("claude", "cursor", "antigravity"):
                snip = json.loads(clients_map[cname]["snippet"])
                assert "mcpServers" in snip and "pbi-doc-generator" in snip["mcpServers"]

            # /api/mcp-selftest -> 14 tools & 4 prompts
            with urllib.request.urlopen(f"{base}/api/mcp-selftest", timeout=5) as r:
                st_mcp = json.loads(r.read().decode("utf-8"))
                assert st_mcp["ok"] is True and st_mcp["tools_count"] == 14 and st_mcp["prompts_count"] == 4

            # /api/skill-md -> 200 OK
            with urllib.request.urlopen(f"{base}/api/skill-md", timeout=5) as r:
                assert r.status == 200
                skill_body = r.read().decode("utf-8")
                assert "pbi-doc-generator" in skill_body and "pip install pbi-doc-generator" in skill_body
        finally:
            httpd.shutdown()
            httpd.server_close()

        # 2. Clean non-Fabric / 0-unused / 0-custom-visual portal zero-regression contract
        clean_store = CatalogStore(tmp / "clean_pbi")
        cst = clean_store.load()
        cst["workspaces"]["ws-c"] = {"id": "ws-c", "name": "Clean BI", "type": "Workspace"}
        cst["models"]["ds-c"] = {"id": "ds-c", "name": "Clean Sales", "workspace_id": "ws-c", "workspace": "Clean BI", "definition_status": "ok"}
        cst["reports"]["rep-c"] = {"id": "rep-c", "name": "Clean Report", "workspace_id": "ws-c", "workspace": "Clean BI", "dataset_id": "ds-c", "definition_status": "ok"}
        clean_store.save(cst)
        clean_store.write_tmdl_bundle(
            "Clean Sales",
            "ds-c",
            {
                "definition/model.tmdl": "model Model\n",
                "definition/tables/Sales.tmdl": (
                    "table Sales\n\tmeasure Rev = SUM(Sales[Amt])\n\tcolumn Amt\n\t\tdataType: double\n\t\tsourceColumn: Amt\n"
                    "\tpartition Sales = m\n\t\tmode: import\n\t\tsource =\n\t\t\tlet Source = Sql.Database(\"sql-prod\", \"DW\") in Source\n"
                ),
            },
        )
        clean_store.write_report_layout(
            "rep-c",
            {
                "version": 2,
                "format": "PBIR",
                "pages": [
                    {
                        "id": "p1",
                        "name": "Overview",
                        "visuals": [{"id": "v1", "type": "card", "fields": [{"entity": "Sales", "property": "Rev", "kind": "measure"}]}],
                    }
                ],
            },
        )
        clean_idx = generate_portal(clean_store)
        clean_idx_html = clean_idx.read_text(encoding="utf-8")
        tab_ids = re.findall(r'class="top-tab[^"]*"\s+data-tab="([^"]+)"', clean_idx_html)
        assert tab_ids == ["tab-portfolio", "tab-workspaces", "tab-lineage", "tab-health"]
        assert "<iframe" not in clean_idx_html.lower()
        assert 'id="customVisualsInventory"' not in clean_idx_html
        assert 'id="demoMcpModal"' not in clean_idx_html
        assert 'studio-only-link" style="display:none"' in clean_idx_html or 'studio-only-link" href="/#mcp" style="display:none' in clean_idx_html
        clean_model_html = next((tmp / "clean_pbi" / "portal" / "models").glob("*.html")).read_text(encoding="utf-8")
        assert "data-export-csx" not in clean_model_html
        assert 'id="cleanupDialogData"' not in clean_model_html

        # 3. Enriched Demo / Fabric portal contracts
        demo_dir = tmp / "demo_v12"
        demo_idx = build_demo(demo_dir)
        demo_idx_html = demo_idx.read_text(encoding="utf-8")
        demo_otif_html = (demo_dir / "portal" / "models" / "enterprise-core-semantic-models-global-supply-chain-otif-core.html").read_text(encoding="utf-8")
        demo_css = (demo_dir / "portal" / "assets" / "portal.css").read_text(encoding="utf-8")
        demo_lin_js = (demo_dir / "portal" / "assets" / "lineage_widget.js").read_text(encoding="utf-8")

        assert "data-export-csx" not in demo_otif_html
        assert 'data-open-cleanup-dialog="columns"' in demo_otif_html
        assert 'data-open-cleanup-dialog="measures"' in demo_otif_html
        assert 'data-open-cleanup-dialog="both"' in demo_otif_html
        assert 'id="cleanupDialogData"' in demo_otif_html
        assert ".csx-export-btn" in demo_css[demo_css.index("@media print") :]
        assert 'id="customVisualsInventory"' in demo_idx_html
        cv_sec = re.search(r'<details[^>]+id="customVisualsInventory"[\s\S]*?</details>', demo_idx_html)
        assert cv_sec is not None and "data-health-sev" not in cv_sec.group(0), "Custom Visuals rows must NOT carry data-health-sev!"
        assert "activeColCount >= 6" in demo_lin_js and 'is-vertical' in demo_lin_js
        assert 'pbidoc-v12-lin-orient' in demo_lin_js and 'rawSavedOrient || "vertical"' in demo_lin_js
        # Visual polish contracts: Workspace scope dropdown (no loose workspace pills), Tab 2 compact badges & flex inspector, Tab 3 sequential renumbering, Tab 4 compact chips
        assert 'id="scopeWsSelect"' in demo_idx_html and "data-ws-chip=" not in demo_idx_html
        assert 'class="inspector-cell-actions"' in demo_idx_html
        assert ">Same Workspace<" in demo_idx_html and ">Cross-Workspace<" in demo_idx_html
        assert "function cleanLayerBase" in demo_lin_js
        assert "Hidden Filters (" in demo_idx_html and "Visual Perf (" in demo_idx_html

        # 4. Zero em-dashes across README.md, CHANGELOG.md, ROADMAP.md, SKILL.md, manifests, and committed docs/
        for doc_f in [
            ROOT / "README.md",
            ROOT / "CHANGELOG.md",
            ROOT / "ROADMAP.md",
            ROOT / "SKILL.md",
            ROOT / "server.json",
            ROOT / "glama.json",
        ]:
            assert doc_f.is_file(), f"Missing {doc_f}"
            assert "\u2014" not in doc_f.read_text(encoding="utf-8"), f"Em-dash found in {doc_f}"
        for f in (ROOT / "docs").rglob("*"):
            if f.is_file() and f.suffix.lower() in (".html", ".js", ".css", ".md", ".txt", ".xml", ".json"):
                assert "\u2014" not in f.read_text(encoding="utf-8"), f"Em-dash found in {f}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_issue_30_bracket_and_paren_table_names() -> None:
    """Regression test for GitHub Issue #30: table names starting with brackets or parentheses
    such as `[D] Customer` and `(F) Sales` must not trigger false broken field bindings or lose
    column/measure lineage and portal anchor links.
    """
    import copy
    from pbi_catalog.analyzer import (
        analyze_model,
        bundle_from_local_tmdl_dir,
        parse_filter_string_refs,
        split_qualified_ref,
    )
    from pbi_catalog.mcp_tools import diff_semantic_models
    from pbi_catalog.portal_widgets import build_report_xray_entry
    from pbi_catalog.report_parser import parse_pbip_report_dir

    # 1. Helper unit assertions
    assert split_qualified_ref("[D] Customer[Customer Name]") == ("[D] Customer", "Customer Name")
    assert split_qualified_ref("(F) Sales[Sales]") == ("(F) Sales", "Sales")
    assert split_qualified_ref("Customer [D][Code]") == ("Customer [D]", "Code")
    assert split_qualified_ref("Fact Sales[Margin %]") == ("Fact Sales", "Margin %")

    known = {"[d] customer": "[D] Customer", "(f) sales": "(F) Sales"}
    assert parse_filter_string_refs("[D] Customer[Customer Name]", known) == [("[D] Customer", "Customer Name")]
    assert parse_filter_string_refs("(F) Sales[Sales]", known) == [("(F) Sales", "Sales")]
    assert parse_filter_string_refs("[D] Deleted Table[Ghost Col]", known) == [("[D] Deleted Table", "Ghost Col")]
    assert parse_filter_string_refs(
        "([D] Customer[Customer Name] = 'A[B]' and (F) Sales[Amount] > 0)",
        known,
    ) == [("[D] Customer", "Customer Name"), ("(F) Sales", "Amount")]
    assert parse_filter_string_refs("Sum((F) Sales[Amount]) > 0", known) == [("(F) Sales", "Amount")]
    assert parse_filter_string_refs("'[D] Customer'[Customer Name] in (Acme, Contoso)", known) == [
        ("[D] Customer", "Customer Name")
    ]
    assert parse_filter_string_refs("'[D] Customer'[Customer Name] = 'Acme'", known) == [
        ("[D] Customer", "Customer Name")
    ]
    assert parse_filter_string_refs("'O''Brien [D]'[Name] = 'x'", known) == [
        ("O'Brien [D]", "Name")
    ]
    assert parse_filter_string_refs("DeletedCustomer[Name] = 'Acme'", {"customer": "Customer"}) == [
        ("DeletedCustomer", "Name")
    ]
    assert parse_filter_string_refs("Sales[A]=Sales[B]", {"sales": "Sales"}) == [
        ("Sales", "A"),
        ("Sales", "B"),
    ]
    assert parse_filter_string_refs("Customer [D][Region] = 'EU'", {"customer [d]": "Customer [D]"}) == [
        ("Customer [D]", "Region")
    ]

    # 2. Full PBIP end-to-end repro matching Issue #30 steps
    tmp = Path(tempfile.mkdtemp(prefix="pbidoc_issue30_"))
    try:
        proj_dir = tmp / "BracketModel"
        tbl_dir = proj_dir / "BracketModel.SemanticModel" / "definition" / "tables"
        rep_dir = proj_dir / "BracketModel.Report"
        pg_dir = rep_dir / "definition" / "pages" / "Page1"
        vis_dir = pg_dir / "visuals" / "Vis1"
        tbl_dir.mkdir(parents=True)
        vis_dir.mkdir(parents=True)

        (proj_dir / "BracketModel.pbip").write_text('{"version": "1.0"}', encoding="utf-8")
        (tbl_dir.parent / "model.tmdl").write_text("model Model\n\tculture: en-US\n", encoding="utf-8")
        (tbl_dir / "[D] Customer.tmdl").write_text(
            "table '[D] Customer'\n"
            "\tcolumn 'Customer ID'\n"
            "\t\tdataType: int64\n"
            "\t\tsourceColumn: CustomerID\n"
            "\tcolumn 'Customer Name'\n"
            "\t\tdataType: string\n"
            "\t\tsourceColumn: CustomerName\n"
            "\tcolumn 'Unused Note'\n"
            "\t\tdataType: string\n"
            "\t\tsourceColumn: UnusedNote\n"
            "\tmeasure 'Customer Count' = DISTINCTCOUNT('[D] Customer'[Customer ID])\n"
            "\tpartition '[D] Customer' = m\n"
            "\t\tmode: import\n"
            "\t\tsource =\n"
            "\t\t\tlet Source = Sql.Database(\"srv\", \"db\") in Source\n",
            encoding="utf-8",
        )
        (tbl_dir / "(F) Sales.tmdl").write_text(
            "table '(F) Sales'\n"
            "\tcolumn 'Customer ID'\n"
            "\t\tdataType: int64\n"
            "\t\tsourceColumn: CustomerID\n"
            "\tcolumn Amount\n"
            "\t\tdataType: decimal\n"
            "\t\tsourceColumn: Amount\n"
            "\tmeasure Sales = SUM('(F) Sales'[Amount])\n"
            "\tpartition '(F) Sales' = m\n"
            "\t\tmode: import\n"
            "\t\tsource =\n"
            "\t\t\tlet Source = Sql.Database(\"srv\", \"db\") in Source\n",
            encoding="utf-8",
        )

        (rep_dir / "definition" / "report.json").write_text(
            json.dumps(
                {
                    "filterConfig": {
                        "filters": [
                            {
                                "name": "rf1",
                                "field": {
                                    "Column": {
                                        "Expression": {"SourceRef": {"Entity": "[D] Customer"}},
                                        "Property": "Customer Name",
                                    }
                                },
                                "type": "Categorical",
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )
        (pg_dir / "page.json").write_text(
            json.dumps(
                {
                    "name": "Page1",
                    "displayName": "Overview",
                    "filterConfig": {
                        "filters": [
                            {
                                "name": "pf1",
                                "field": {
                                    "Column": {
                                        "Expression": {"SourceRef": {"Entity": "[D] Customer"}},
                                        "Property": "Customer Name",
                                    }
                                },
                                "type": "Categorical",
                            }
                        ]
                    },
                }
            ),
            encoding="utf-8",
        )
        (vis_dir / "visual.json").write_text(
            json.dumps(
                {
                    "name": "Vis1",
                    "visual": {
                        "visualType": "tableEx",
                        "query": {
                            "queryState": {
                                "Values": {
                                    "projections": [
                                        {
                                            "field": {
                                                "Column": {
                                                    "Expression": {"SourceRef": {"Entity": "[D] Customer"}},
                                                    "Property": "Customer Name",
                                                }
                                            }
                                        },
                                        {
                                            "field": {
                                                "Measure": {
                                                    "Expression": {"SourceRef": {"Entity": "[D] Customer"}},
                                                    "Property": "Customer Count",
                                                }
                                            }
                                        },
                                        {
                                            "field": {
                                                "Measure": {
                                                    "Expression": {"SourceRef": {"Entity": "(F) Sales"}},
                                                    "Property": "Sales",
                                                }
                                            }
                                        },
                                    ]
                                }
                            }
                        },
                    },
                    "filterConfig": {
                        "filters": [
                            {
                                "name": "vf_sales",
                                "field": {
                                    "Measure": {
                                        "Expression": {"SourceRef": {"Entity": "(F) Sales"}},
                                        "Property": "Sales",
                                    }
                                },
                                "type": "Advanced",
                                "filter": {
                                    "From": [{"Name": "f", "Entity": "(F) Sales"}],
                                    "Where": [
                                        {
                                            "Condition": {
                                                "Comparison": {
                                                    "ComparisonKind": 2,
                                                    "Left": {
                                                        "Measure": {
                                                            "Expression": {"SourceRef": {"Source": "f"}},
                                                            "Property": "Sales",
                                                        }
                                                    },
                                                    "Right": {"Literal": {"Value": "0D"}},
                                                }
                                            }
                                        }
                                    ],
                                },
                            },
                            {
                                "name": "vf_cust",
                                "field": {
                                    "Column": {
                                        "Expression": {"SourceRef": {"Entity": "[D] Customer"}},
                                        "Property": "Customer Name",
                                    }
                                },
                                "type": "Categorical",
                            },
                            {
                                "name": "vf_cnt",
                                "field": {
                                    "Measure": {
                                        "Expression": {"SourceRef": {"Entity": "[D] Customer"}},
                                        "Property": "Customer Count",
                                    }
                                },
                                "type": "Advanced",
                            },
                        ]
                    },
                }
            ),
            encoding="utf-8",
        )

        m_name, tmdl_bundle = bundle_from_local_tmdl_dir(proj_dir / "BracketModel.pbip")
        layout = parse_pbip_report_dir(rep_dir)
        model_meta = {"id": "ds-issue30", "name": m_name, "workspace": "Local"}
        reports = [{"id": "rep-issue30", "name": "BracketReport", "workspace": "Local", "layout": layout}]
        analysis = analyze_model(model_meta, tmdl_bundle, reports=reports)

        assert analysis["stats"]["broken_report_refs"] == 0, f"Unexpected broken refs: {analysis['reports'][0]['broken_refs']}"
        assert analysis["reports"][0]["broken_refs"] == []
        vis_parsed = analysis["reports"][0]["layout"]["pages"][0]["visuals"][0]
        assert vis_parsed["broken_refs"] == []

        # Verify column usage via DAX (split_qualified_ref) and filters
        cust_tbl = next(t for t in analysis["parsed"]["tables"] if t["name"] == "[D] Customer")
        sales_tbl = next(t for t in analysis["parsed"]["tables"] if t["name"] == "(F) Sales")
        cust_id_col = next(c for c in cust_tbl["columns"] if c["name"] == "Customer ID")
        cust_name_col = next(c for c in cust_tbl["columns"] if c["name"] == "Customer Name")
        unused_col = next(c for c in cust_tbl["columns"] if c["name"] == "Unused Note")
        amount_col = next(c for c in sales_tbl["columns"] if c["name"] == "Amount")
        assert cust_id_col["usage"]["dax_count"] >= 1, "DAX upstream_columns for [D] Customer must be counted"
        assert amount_col["usage"]["dax_count"] >= 1, "DAX upstream_columns for (F) Sales must be counted"
        assert cust_name_col["usage"]["filter_count"] >= 1, "Filter refs for [D] Customer must be counted"
        assert unused_col["usage"]["status"] == "unused"

        # Verify portal widget measure anchors stay intact for bracketed table names
        from pbi_catalog.security import anchor_id

        xray = build_report_xray_entry(
            analysis["reports"][0],
            model_name="BracketModel",
            model_slug="bracketmodel",
            model_workspace="Local",
            highlight_dax_fn=lambda expr: expr,
            from_index=False,
        )
        vis_fields = xray["pages"][0]["visuals"][0]["fields"]
        cnt_fld = next(f for f in vis_fields if f["property"] == "Customer Count")
        assert cnt_fld["anchor_href"] == "#" + anchor_id("m-", "[D] Customer", "Customer Count"), f"Bad measure anchor: {cnt_fld['anchor_href']}"

        # 3. Real broken bindings on bracketed table are caught cleanly (data-role -> broken visual, active filter -> warning)
        broken_layout = copy.deepcopy(layout)
        broken_layout["pages"][0]["visuals"][0]["fields"].append(
            {
                "entity": "[D] Customer",
                "property": "Deleted Col",
                "kind": "column",
                "role": "Values",
                "binding_kind": "data",
                "ref": "[D] Customer[Deleted Col]",
            }
        )
        broken_layout["pages"][0]["visuals"][0]["filter_fields"].append(
            {
                "entity": "[D] Customer",
                "property": "Deleted Filter Col",
                "kind": "column",
                "has_condition": True,
                "condition": "[D] Customer[Deleted Filter Col] = 'X'",
                "ref": "[D] Customer[Deleted Filter Col]",
            }
        )
        broken_analysis = analyze_model(
            model_meta,
            tmdl_bundle,
            reports=[{"id": "rep-broken", "name": "BrokenReport", "workspace": "Local", "layout": broken_layout}],
        )
        assert broken_analysis["stats"]["broken_visuals"] == 1
        assert broken_analysis["stats"]["broken_report_refs"] == 1
        assert broken_analysis["reports"][0]["broken_refs"][0]["ref"] == "[D] Customer[Deleted Col]"
        assert broken_analysis["stats"]["broken_active_filters"] == 1
        assert broken_analysis["reports"][0]["broken_active_filters"][0]["ref"] == "[D] Customer[Deleted Filter Col]"

        # 4. Legacy raw-strings-only layout (no filter_fields) also avoids false positives
        legacy_layout = {
            "version": 1,
            "format": "PBIX",
            "report_filters": ["[D] Customer[Customer Name]"],
            "pages": [
                {
                    "name": "LegacyPage",
                    "filters": ["[D] Customer[Customer Name] = 'Acme'"],
                    "visuals": [
                        {
                            "type": "tableEx",
                            "title": "Sales Table",
                            "fields": [],
                            "filters": ["(F) Sales[Sales]", "Sum((F) Sales[Amount]) > 0"],
                        }
                    ],
                }
            ],
        }
        legacy_analysis = analyze_model(
            model_meta,
            tmdl_bundle,
            reports=[{"id": "rep-legacy", "name": "LegacyReport", "workspace": "Local", "layout": legacy_layout}],
        )
        assert legacy_analysis["stats"]["broken_report_refs"] == 0, f"Unexpected legacy broken refs: {legacy_analysis['reports'][0]['broken_refs']}"

        # 5. diff_semantic_models in mcp_tools.py handles bracketed/paren table filters cleanly
        diff_same = diff_semantic_models(analysis, analysis)
        assert diff_same["impacted_base_reports"] == []

        # 6. Verify Reports precede Security, and Health renders after Security (#sec-health)
        from pbi_catalog.portal import render_model_html

        model_html = render_model_html(broken_analysis, slug="bracketmodel", anonymous=False)
        pos_overview = model_html.index('id="sec-overview"')
        pos_reports = model_html.index('id="sec-reports"')
        pos_security = model_html.index('id="sec-security"')
        pos_health = model_html.index('id="sec-health"')
        pos_findings = model_html.index('class="finding-list"')
        assert pos_overview < pos_reports < pos_security < pos_health < pos_findings
        assert 'href="#sec-health"' in model_html
        assert "Health &amp; Governance" in model_html
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_v122_redos_and_governance_precision() -> None:
    """v1.2.2: O(n) Spark SQL ReDoS fix (GHSA-g32g-q2r2-pj48) + Issue #28 precision & security improvements."""
    import time
    from pbi_catalog.fabric_notebooks import parse_spark_sql_lineage
    from pbi_catalog.mcp_tools import diff_semantic_models, render_diff_markdown

    # 1. ReDoS fix (GHSA-g32g-q2r2-pj48): O(n) performance + exact semantic equivalence
    sql_from_adv = "SELECT " + ("FROM a " * 4000)
    t0 = time.perf_counter()
    res_from_adv = parse_spark_sql_lineage(sql_from_adv)
    dt_from = time.perf_counter() - t0
    assert dt_from < 0.5, f"FROM ReDoS regression: took {dt_from:.3f}s"
    assert [r["table"] for r in res_from_adv["reads"]] == ["a"]

    sql_using_adv = "CREATE TABLE t " + ("USING x " * 4000)
    t0 = time.perf_counter()
    res_using_adv = parse_spark_sql_lineage(sql_using_adv)
    dt_using = time.perf_counter() - t0
    assert dt_using < 0.5, f"USING ReDoS regression: took {dt_using:.3f}s"
    assert res_using_adv["reads"] == []

    # Semantic equivalence on SQL edge cases: EXTRACT/TRIM/SUBSTRING FROM, DELETE FROM, CREATE TABLE USING DELTA vs MERGE USING
    sql_edge = """
    SELECT EXTRACT(YEAR FROM order_date), TRIM(BOTH 'x' FROM customer_name), SUBSTRING(code FROM 1 FOR 3)
    FROM silver.orders o
    JOIN gold.customers c ON o.cust_id = c.id;
    DELETE   FROM staging.old_orders WHERE dt < '2025-01-01';
    CREATE OR REPLACE TABLE gold.summary USING DELTA AS SELECT * FROM silver.orders;
    MERGE INTO gold.summary t USING silver.delta_batch s ON t.id = s.id WHEN MATCHED THEN UPDATE SET t.v = s.v;
    """
    edge_res = parse_spark_sql_lineage(sql_edge)
    read_tables = {r["table"].lower() for r in edge_res["reads"]}
    assert "orders" in read_tables and "customers" in read_tables and "delta_batch" in read_tables
    assert "order_date" not in read_tables and "customer_name" not in read_tables and "code" not in read_tables
    assert "old_orders" not in read_tables and "delta" not in read_tables

    # 2. Issue #28 Item 1: MCP pbi_inspect_report_layout defaults redact_literals to True
    tmp = Path(tempfile.mkdtemp(prefix="pbidoc_v122_"))
    try:
        store = CatalogStore(tmp)
        st = store.load()
        tmdl_base = {
            "definition/model.tmdl": "model Model\n",
            "definition/tables/Sales.tmdl": (
                "table Sales\n"
                "\tmeasure 'Total Sales' = SUM(Sales[Amount])\n"
                "\tmeasure 'Unused Measure' = COUNTROWS(Sales)\n"
                "\tcolumn Amount\n\t\tdataType: double\n\t\tsourceColumn: Amount\n"
                "\tcolumn UnusedCol\n\t\tdataType: string\n\t\tsourceColumn: UnusedCol\n"
                "\tcolumn Region\n\t\tdataType: string\n\t\tsourceColumn: Region\n"
            ),
        }
        rep_layout = {
            "source_format": "pbir",
            "report_filters": ["Sales[Region] = 'CONFIDENTIAL_CLIENT_42'"],
            "report_filter_fields": [{"entity": "Sales", "property": "Region", "kind": "column", "literals": ["CONFIDENTIAL_CLIENT_42"]}],
            "pages": [
                {
                    "name": "Overview",
                    "filters": ["Sales[Region] = 'CONFIDENTIAL_CLIENT_42'"],
                    "visuals": [
                        {
                            "type": "card",
                            "title": "Revenue",
                            "fields": [
                                {"entity": "Sales", "property": "Total Sales", "kind": "measure"},
                                {"entity": "Sales", "property": "Amount", "kind": "column"},
                            ],
                            "filters": [],
                        }
                    ],
                }
            ],
        }
        st["models"]["ds-base"] = {"id": "ds-base", "name": "SalesModel", "workspace": "PROD", "workspace_id": "ws-p", "definition_status": "ok"}
        st["reports"]["rep-1"] = {"id": "rep-1", "name": "SalesRep", "workspace": "PROD", "workspace_id": "ws-p", "dataset_id": "ds-base", "definition_status": "ok"}
        store.save(st)
        store.write_tmdl_bundle("SalesModel", "ds-base", tmdl_base)
        store.write_report_layout("rep-1", rep_layout)

        from pbi_catalog.mcp_server import CatalogMcpEngine, handle_jsonrpc_message

        engine = CatalogMcpEngine(store)
        list_resp = handle_jsonrpc_message(engine, {"jsonrpc": "2.0", "id": 0, "method": "tools/list"})
        layout_tool = next(t for t in list_resp["result"]["tools"] if t["name"] == "pbi_inspect_report_layout")
        assert layout_tool["inputSchema"]["properties"]["redact_literals"]["default"] is True

        # Default call (omitting redact_literals) MUST scrub literals
        resp_default = handle_jsonrpc_message(engine, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "pbi_inspect_report_layout", "arguments": {"report": "SalesRep"}}})
        txt_default = resp_default["result"]["content"][0]["text"]
        assert "CONFIDENTIAL_CLIENT_42" not in txt_default

        # Explicit opt-out redact_literals=False returns literal
        resp_unredacted = handle_jsonrpc_message(engine, {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "pbi_inspect_report_layout", "arguments": {"report": "SalesRep", "redact_literals": False}}})
        txt_unredacted = resp_unredacted["result"]["content"][0]["text"]
        assert "CONFIDENTIAL_CLIENT_42" in txt_unredacted

        # 3. Issue #28 Item 2: Non-prod endpoint split (acc/test -> warn, dev/uat -> bad)
        tmdl_acc_prod = {
            "definition/model.tmdl": "model Model\n",
            "definition/tables/GL.tmdl": (
                "table GL\n"
                "\tcolumn ID\n\t\tdataType: int64\n\t\tsourceColumn: ID\n"
                "\tpartition GL = m\n"
                "\t\tmode: import\n"
                "\t\tsource =\n"
                "\t\t\tlet\n"
                "\t\t\t\tSource = Sql.Database(\"sql-acc-01.contoso.com\", \"fin_db\")\n"
                "\t\t\tin Source\n"
            ),
        }
        a_acc = analyze_model({"id": "ds-acc", "name": "FinanceGL", "workspace": "PROD"}, tmdl_acc_prod)
        non_prod_bad = [f for f in a_acc["findings"] if "non-production" in f["title"].lower() and f["severity"] == "bad"]
        non_prod_warn = [f for f in a_acc["findings"] if "non-production" in f["title"].lower() and f["severity"] == "warn"]
        assert not non_prod_bad, f"acc/test should not be Critical bad: {non_prod_bad}"
        assert len(non_prod_warn) == 1

        tmdl_dev = {
            "definition/model.tmdl": "model Model\n",
            "definition/tables/GL.tmdl": (
                "table GL\n"
                "\tcolumn ID\n\t\tdataType: int64\n\t\tsourceColumn: ID\n"
                "\tpartition GL = m\n"
                "\t\tmode: import\n"
                "\t\tsource =\n"
                "\t\t\tlet\n"
                "\t\t\t\tSource = Sql.Database(\"sql-dev-01.contoso.com\", \"fin_db\")\n"
                "\t\t\tin Source\n"
            ),
        }
        a_dev = analyze_model({"id": "ds-dev", "name": "DevGL", "workspace": "PROD"}, tmdl_dev)
        assert any("non-production" in f["title"].lower() and f["severity"] == "bad" for f in a_dev["findings"])

        # 4. Issue #28 Item 3: RLS bypass split by principalType + App distribution context
        tmdl_rls = {
            "definition/model.tmdl": "model Model\n",
            "definition/roles/R1.tmdl": "role R1\n\tmodelPermission: read\n\ttablePermission Sales = [Region] == \"EU\"\n",
            "definition/tables/Sales.tmdl": "table Sales\n\tcolumn Region\n\t\tdataType: string\n\t\tsourceColumn: Region\n",
        }
        a_spn_only = analyze_model(
            {
                "id": "ds-spn",
                "name": "SPN Model",
                "workspace": "PROD",
                "workspace_users": [
                    {"displayName": "CI-Deploy-SPN", "principalType": "App", "groupUserAccessRight": "Admin"},
                    {"displayName": "Viewer User", "principalType": "User", "groupUserAccessRight": "Viewer"},
                ],
            },
            tmdl_rls,
            reports=[{"id": "r-app", "name": "AppRep", "app_id": "app-123"}],
        )
        rls_spn = [f for f in a_spn_only["findings"] if f["category"] == "rls_bypass"]
        assert len(rls_spn) == 1 and rls_spn[0]["severity"] == "warn"
        assert "Service Principal/App" in rls_spn[0]["title"]
        assert "App distribution detected" in rls_spn[0]["detail"]
        assert a_spn_only["stats"]["rls_bypass_breakdown"]["service_principals"] == 1
        assert a_spn_only["stats"]["rls_bypass_breakdown"]["users"] == 0

        # 5. Issue #28 Item 4: Model Diff silent DAX changes vs unused removals
        tmdl_target = {
            "definition/model.tmdl": "model Model\n",
            "definition/tables/Sales.tmdl": (
                "table Sales\n"
                "\tmeasure 'Total Sales' = SUM(Sales[Amount]) * 1.1\n"
                "\tcolumn Amount\n\t\tdataType: double\n\t\tsourceColumn: Amount\n"
                "\tcolumn Region\n\t\tdataType: string\n\t\tsourceColumn: Region\n"
            ),
        }
        base_a = analyze_model(
            {"id": "ds-base", "name": "SalesModel", "workspace": "PROD"},
            tmdl_base,
            reports=[{"id": "rep-1", "name": "SalesRep", "workspace": "PROD", "layout": rep_layout}],
        )
        target_a = analyze_model({"id": "ds-tgt", "name": "SalesModel", "workspace": "DEV"}, tmdl_target)
        diff = diff_semantic_models(base_a, target_a)
        assert diff["summary"]["silent_logic_changes"] == 1
        bcs = diff["breaking_changes"]
        logic_bc = [b for b in bcs if b["category"] == "measure_logic_changed"]
        assert len(logic_bc) == 1 and logic_bc[0]["severity"] == "high" and "SalesRep" in logic_bc[0]["detail"]
        unused_col_bc = [b for b in bcs if b["category"] == "column_removed" and b["object"] == "Sales[UnusedCol]"]
        assert len(unused_col_bc) == 1 and unused_col_bc[0]["severity"] == "low" and unused_col_bc[0].get("unused") is True
        unused_meas_bc = [b for b in bcs if b["category"] == "measure_removed" and b["object"] == "Sales[Unused Measure]"]
        assert len(unused_meas_bc) == 1 and unused_meas_bc[0]["severity"] == "low" and unused_meas_bc[0].get("unused") is True
        md = render_diff_markdown(diff)
        assert "Silent DAX Logic Changes: 1" in md

        # 6. Issue #28 Item 5: Bidirectional relationship trap prioritization (M2M / ambiguous cycle vs benign bridge)
        tmdl_bi_trap = {
            "definition/model.tmdl": "model Model\n",
            "definition/tables/FactA.tmdl": "table FactA\n\tcolumn K\n\t\tdataType: int64\n\t\tsourceColumn: K\n",
            "definition/tables/FactB.tmdl": "table FactB\n\tcolumn K\n\t\tdataType: int64\n\t\tsourceColumn: K\n",
            "definition/relationships.tmdl": (
                "relationship r1\n"
                "\tfromColumn: FactA.K\n"
                "\ttoColumn: FactB.K\n"
                "\tfromCardinality: many\n"
                "\ttoCardinality: many\n"
                "\tcrossFilteringBehavior: bothDirections\n"
            ),
        }
        a_trap = analyze_model({"id": "ds-trap", "name": "TrapModel", "workspace": "PROD"}, tmdl_bi_trap)
        bi_trap_f = [f for f in a_trap["findings"] if "bidirectional" in f["title"].lower()]
        assert len(bi_trap_f) == 1 and bi_trap_f[0]["severity"] == "bad" and "many-to-many" in bi_trap_f[0]["detail"]
        assert a_trap["stats"]["high_risk_bidirectional_relationships"] == 1

        tmdl_bi_benign = {
            "definition/model.tmdl": "model Model\n",
            "definition/tables/FactSales.tmdl": "table FactSales\n\tcolumn CustKey\n\t\tdataType: int64\n\t\tsourceColumn: CustKey\n",
            "definition/tables/BridgeCust.tmdl": "table BridgeCust\n\tcolumn CustKey\n\t\tdataType: int64\n\t\tsourceColumn: CustKey\n",
            "definition/relationships.tmdl": (
                "relationship r1\n"
                "\tfromColumn: FactSales.CustKey\n"
                "\ttoColumn: BridgeCust.CustKey\n"
                "\tfromCardinality: many\n"
                "\ttoCardinality: one\n"
                "\tcrossFilteringBehavior: bothDirections\n"
            ),
        }
        a_benign = analyze_model({"id": "ds-benign", "name": "BenignModel", "workspace": "PROD"}, tmdl_bi_benign)
        bi_benign_f = [f for f in a_benign["findings"] if "bidirectional" in f["title"].lower()]
        assert len(bi_benign_f) == 1 and bi_benign_f[0]["severity"] == "warn" and "single-path" in bi_benign_f[0]["title"].lower()
        assert a_benign["stats"]["high_risk_bidirectional_relationships"] == 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_seo_geo_and_mcp_registry_contracts() -> None:
    """Verify Official MCP Registry manifest, PyPI README link safety, llmstxt.org compliance, and idempotent Demo SEO/JSON-LD."""
    import re
    import xml.etree.ElementTree as ET
    from pbi_catalog import __version__ as pkg_ver
    from scripts.build_demo_portal import build_demo, publish_to_docs

    # 1. Official MCP Registry server.json + README PyPI ownership marker + zero relative README links
    srv_path = ROOT / "server.json"
    assert srv_path.is_file(), "Missing root server.json"
    srv = json.loads(srv_path.read_text(encoding="utf-8"))
    assert srv.get("$schema") == "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json"
    assert srv.get("name") == "io.github.djrien-ai/pbi-doc-generator"
    assert 1 <= len(srv.get("description") or "") <= 100
    assert srv.get("version") == pkg_ver
    pkgs = srv.get("packages") or []
    assert len(pkgs) == 1 and pkgs[0]["registryType"] == "pypi" and pkgs[0]["identifier"] == "pbi-doc-generator"
    assert pkgs[0]["version"] == pkg_ver and pkgs[0]["transport"]["type"] == "stdio"
    assert any(e.get("name") == "PBI_CATALOG_DIR" for e in pkgs[0].get("environmentVariables") or [])

    readme_txt = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "<!-- mcp-name: io.github.djrien-ai/pbi-doc-generator -->" in readme_txt
    for broken_rel in ["(LICENSE)", "(SECURITY.md)", "(ROADMAP.md)", "(SKILL.md)", "(docs/media/"]:
        assert broken_rel not in readme_txt, f"PyPI-breaking relative link found in README.md: {broken_rel}"
    assert "## How It Compares" in readme_txt and "## Frequently Asked Questions" in readme_txt

    # 2. llmstxt.org compliant docs/llms.txt + docs/llms-full.txt + docs/favicon.svg + docs/robots.txt
    llms_txt = (ROOT / "docs" / "llms.txt").read_text(encoding="utf-8")
    assert re.search(r"^- \[.+\]\(https://", llms_txt, flags=re.M), "docs/llms.txt must use llmstxt.org Markdown link syntax"
    assert (ROOT / "docs" / "llms-full.txt").is_file() and len((ROOT / "docs" / "llms-full.txt").read_text(encoding="utf-8")) > 3000
    assert (ROOT / "docs" / "favicon.svg").is_file()
    robots_txt = (ROOT / "docs" / "robots.txt").read_text(encoding="utf-8")
    assert "OAI-SearchBot" in robots_txt and "Sitemap:" in robots_txt

    # 3. publish_to_docs() idempotently preserves JSON-LD, FAQ parity, model TechArticle, canonical links, and sitemap.xml
    tmp = Path(tempfile.mkdtemp(prefix="pbidoc_seo_"))
    try:
        cat_dir = tmp / "cat"
        docs_out = tmp / "docs"
        idx_portal = build_demo(cat_dir)
        publish_to_docs(idx_portal.parent, docs_out)

        idx_html = (docs_out / "index.html").read_text(encoding="utf-8")
        assert '<meta name="robots" content="index, follow">' in idx_html
        assert '<link rel="canonical" href="https://djrien-ai.github.io/pbi-doc-generator/">' in idx_html
        assert 'type="text/markdown"' in idx_html and "llms-full.txt" in idx_html
        ld_matches = re.findall(r'<script type="application/ld\+json">\s*(.*?)\s*</script>', idx_html, flags=re.S)
        assert len(ld_matches) == 1, f"Expected 1 JSON-LD block on index.html, got {len(ld_matches)}"
        graph = json.loads(ld_matches[0])["@graph"]
        sw = next(n for n in graph if isinstance(n.get("@type"), list) and "SoftwareApplication" in n["@type"])
        assert "SoftwareSourceCode" in sw["@type"] and sw["softwareVersion"] == pkg_ver
        faq_node = next(n for n in graph if n.get("@type") == "FAQPage")
        assert len(faq_node["mainEntity"]) >= 5
        # Verify visible HTML FAQ parity with JSON-LD FAQPage
        for qa in faq_node["mainEntity"]:
            assert qa["name"] in idx_html, f"FAQ question missing from visible HTML: {qa['name']}"

        model_files = sorted((docs_out / "models").glob("*.html"))
        assert len(model_files) == 4
        for mf in model_files:
            mhtml = mf.read_text(encoding="utf-8")
            assert 'href="../index.html"' not in mhtml, f"Non-canonical ../index.html link in {mf.name}"
            assert '<meta name="robots" content="index, follow">' in mhtml
            m_ld = re.findall(r'<script type="application/ld\+json">\s*(.*?)\s*</script>', mhtml, flags=re.S)
            assert len(m_ld) == 1
            m_types = {n.get("@type") for n in json.loads(m_ld[0])["@graph"]}
            assert {"TechArticle", "BreadcrumbList"}.issubset(m_types)

        sm_root = ET.fromstring((docs_out / "sitemap.xml").read_text(encoding="utf-8"))
        locs = [el.text for el in sm_root.iter() if el.tag.endswith("loc")]
        assert "https://djrien-ai.github.io/pbi-doc-generator/" in locs
        expected_locs = 1 + len(model_files) + (1 if (docs_out / "guide.html").is_file() else 0)
        assert len(locs) == expected_locs, f"Unexpected sitemap locs count: {locs}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_v123_correctness_and_hardening() -> None:
    """v1.2.3 regression suite covering Sections 2.1 to 2.8:
    2.1 DAX User-Defined Functions (`definition/functions.tmdl`) usage, MCP search, and diff.
    2.2 Dataflow M code (`code` + `m_code`) in X-Ray, MCP search, and `pbi_trace_source_impact` via `endpoints`.
    2.3 Inventory rescan field preservation across consecutive scans.
    2.4 Schema version compatibility (`1.1` written; `1.0` legacy; `1.1`/`1.3`/`2.0` not legacy).
    2.5 Issue #31 Part 1: nested Power BI/Fabric models, `definition.pbir` `byPath`/`byConnection`, traversal guard, zero-table error.
    2.6 Fabric `get_fabric_workspace_items()` pagination via `continuationToken` and non-200 logging.
    2.7 HTTP client hardening: bearer-token host allowlist, strict end-of-path `/getdefinition`, HTTP-date `Retry-After`.
    2.8 Small UX fixes: composed quick filter + usage pill, non-locked Studio tabs during scan, filtered CSV export, tab hash, dynamic version.
    """
    import base64
    import time
    from email.utils import format_datetime
    from datetime import datetime, timedelta, timezone
    from unittest.mock import patch
    from pbi_catalog import __version__ as pkg_ver
    from pbi_catalog.api import HttpResponse
    from pbi_catalog.dataflows import parse_dataflow_definition
    from pbi_catalog.mcp_tools import collect_unused_fields, diff_semantic_models, generate_cleanup_csx, render_diff_markdown
    from pbi_catalog.portal import generate_portal
    from pbi_catalog.portal_widgets import build_dataflow_xray_entry
    from pbi_catalog.web_ui import STUDIO_HTML

    tmp = Path(tempfile.mkdtemp(prefix="pbidoc_v123_"))
    try:
        # --- 2.1 DAX User-Defined Functions (definition/functions.tmdl) ---
        tmdl_udf_base = {
            "definition/model.tmdl": "model Model\n\tculture: en-US\n",
            "definition/tables/Sales.tmdl": (
                "table Sales\n"
                "\tmeasure 'Active Rev' = SUM(Sales[Amount])\n"
                "\tcolumn Amount\n\t\tdataType: decimal\n\t\tsourceColumn: Amount\n"
                "\tcolumn TaxRate\n\t\tdataType: double\n\t\tsourceColumn: TaxRate\n"
                "\tcolumn TrulyUnused\n\t\tdataType: string\n\t\tsourceColumn: TrulyUnused\n"
                "\tpartition Sales = m\n\t\tmode: import\n\t\tsource =\n\t\t\tlet Source = Sql.Database(\"srv\", \"db\") in Source\n"
            ),
            "definition/functions.tmdl": (
                "/// Computes total including tax rate from Sales[TaxRate]\n"
                "function Finance.CalcTax = (amt : NUMERIC) => amt * MAX(Sales[TaxRate])\n"
            ),
        }
        rep_layout = {
            "version": 3,
            "format": "PBIR",
            "pages": [
                {
                    "name": "P1",
                    "visuals": [
                        {
                            "id": "v1",
                            "type": "card",
                            "fields": [{"entity": "Sales", "property": "Active Rev", "kind": "measure"}],
                            "filters": [],
                        }
                    ],
                    "filters": [],
                    "filter_fields": [],
                }
            ],
            "report_filters": [],
            "report_filter_fields": [],
            "report_measures": [],
            "bookmarks": [],
        }
        a_udf = analyze_model(
            {"id": "ds-udf", "name": "UdfModel", "workspace": "PROD"},
            tmdl_udf_base,
            reports=[{"id": "r1", "name": "R1", "layout_status": "ok", "layout": rep_layout}],
        )
        assert len(a_udf["parsed"].get("functions") or []) == 1, "Expected 1 parsed DAX UDF from functions.tmdl"
        assert a_udf["parsed"]["functions"][0]["name"] == "Finance.CalcTax"
        unused_udf = collect_unused_fields(a_udf)
        unused_col_names = {c.get("name") or c.get("column") for c in unused_udf["unused_columns"]}
        assert "TaxRate" not in unused_col_names, "Column referenced only by DAX UDF must NOT be marked unused!"
        assert "TrulyUnused" in unused_col_names
        csx_del = generate_cleanup_csx(a_udf, action="delete", field_type="columns")
        assert "TaxRate" not in csx_del["script_csx"], "Column referenced by DAX UDF must NEVER appear in delete .csx!"
        assert "TrulyUnused" in csx_del["script_csx"]

        # UDF in diff
        tmdl_udf_target = dict(tmdl_udf_base)
        tmdl_udf_target["definition/functions.tmdl"] = (
            "function Finance.CalcTax = (amt : NUMERIC) => amt * (1 + MAX(Sales[TaxRate]))\n"
        )
        a_udf_tgt = analyze_model({"id": "ds-udf-dev", "name": "UdfModel", "workspace": "DEV"}, tmdl_udf_target)
        d_udf = diff_semantic_models(a_udf, a_udf_tgt)
        assert len((d_udf.get("functions") or {}).get("modified") or []) == 1, "Modified DAX UDF must appear in diff!"
        assert "DAX Functions" in render_diff_markdown(d_udf)

        # UDF in MCP pbi_search_dax_and_m + 2.2 Dataflow M code in X-Ray / MCP search / trace_source_impact
        s_udf = CatalogStore(tmp / "cat_udf_df")
        st_u = s_udf.load()
        st_u["workspaces"]["ws-1"] = {"id": "ws-1", "name": "PROD", "type": "Workspace"}
        s_udf.write_tmdl_bundle("UdfModel", "ds-udf", tmdl_udf_base)
        st_u["models"]["ds-udf"] = {
            "id": "ds-udf",
            "name": "UdfModel",
            "workspace_id": "ws-1",
            "workspace": "PROD",
            "definition_status": "ok",
        }
        df_def = {
            "name": "DF_SecretSrv",
            "pbi:mashup": {
                "document": (
                    'section Section1;\n'
                    'shared Orders = let Source = Sql.Database("df-only-host.corp.local", "SalesDW") in Source;\n'
                ),
                "queriesMetadata": {"Orders": {"queryId": "q1", "loadEnabled": True}},
            },
            "entities": [{"name": "Orders", "attributes": [{"name": "OrderId", "dataType": "int64"}]}],
        }
        df_meta = {"id": "df-1", "name": "DF_SecretSrv", "workspace_id": "ws-1", "workspace": "PROD", "generation": "Gen1"}
        parsed_df = parse_dataflow_definition(df_meta, df_def)
        assert parsed_df["queries"][0].get("m_code") and "df-only-host.corp.local" in parsed_df["queries"][0]["m_code"]
        assert parsed_df["queries"][0].get("code") == parsed_df["queries"][0].get("m_code")
        xray_df = build_dataflow_xray_entry(parsed_df, lambda s: s)
        assert any("df-only-host.corp.local" in (q.get("pq_block_html") or "") for q in xray_df.get("entities") or []), "Dataflow X-Ray dropped M code!"

        s_udf.write_dataflow_definition("df-1", df_def)
        st_u["dataflows"]["df-1"] = {**df_meta, "definition_status": "ok"}
        s_udf.save(st_u)
        eng = CatalogMcpEngine(s_udf)
        search_udf = eng.call_tool("pbi_search_dax_and_m", {"query": "CalcTax"})
        assert any(h.get("kind") == "DAX Function" and h.get("name") == "Finance.CalcTax" for h in search_udf["matches"])
        search_df = eng.call_tool("pbi_search_dax_and_m", {"query": "df-only-host.corp.local"})
        assert search_df["total_matches"] >= 1, "MCP search missed server name occurring only in Dataflow query!"
        impact_df = eng.call_tool("pbi_trace_source_impact", {"source": "df-only-host.corp.local"})
        assert any(d.get("id") == "df-1" for d in impact_df.get("impacted_dataflows") or []), "pbi_trace_source_impact missed Dataflow endpoint!"

        # --- 2.3 Inventory rescans preserve extra fields on models, reports, dataflows, workspaces ---
        s_inv = CatalogStore(tmp / "cat_inv")
        ro_inv = PowerBiReadOnlyClient(TokenProvider(mode="token", manual_token="dummy"))
        sc_inv = WorkspaceScanner(ro_inv, s_inv)
        with (
            patch.object(
                ro_inv,
                "pbi_get_list",
                side_effect=lambda p: (
                    [{"id": "ws-a", "name": "WS A", "isOnDedicatedCapacity": True}]
                    if p.startswith("groups?")
                    else [{"id": "ds-a", "name": "Model A", "isRefreshable": True}]
                    if p.endswith("/datasets")
                    else [{"id": "rep-a", "name": "Rep A", "datasetId": "ds-a"}]
                    if p.endswith("/reports")
                    else [{"objectId": "df-a", "name": "DF A", "modifiedDateTime": "2026-12-01T00:00:00Z"}]
                    if p.endswith("/dataflows")
                    else []
                ),
            ),
            patch.object(ro_inv, "get_dataset_dataflow_links", return_value=[]),
            patch.object(ro_inv, "get_fabric_workspace_items", return_value=[]),
        ):
            sc_inv.scan_inventory(workspace_ids=["ws-a"])
            st_i = s_inv.load()
            st_i["models"]["ds-a"]["definition_source"] = "pro_pbix_export"
            st_i["models"]["ds-a"]["custom_v13_key"] = {"vpax_mb": 42}
            st_i["reports"]["rep-a"]["custom_rep_key"] = "keep-me"
            st_i["dataflows"]["df-a"]["custom_df_key"] = "keep-df"
            st_i["workspaces"]["ws-a"]["custom_ws_key"] = "keep-ws"
            s_inv.save(st_i)
            # Two consecutive incremental rescans
            sc_inv.scan_inventory(workspace_ids=["ws-a"])
            sc_inv.scan_inventory(workspace_ids=["ws-a"])
            st_after = s_inv.load()
            assert st_after["models"]["ds-a"].get("definition_source") == "pro_pbix_export"
            assert st_after["models"]["ds-a"].get("custom_v13_key") == {"vpax_mb": 42}
            assert st_after["reports"]["rep-a"].get("custom_rep_key") == "keep-me"
            assert st_after["dataflows"]["df-a"].get("custom_df_key") == "keep-df"
            assert st_after["workspaces"]["ws-a"].get("custom_ws_key") == "keep-ws"

        # --- 2.4 Schema version compatibility: keep writing 1.1; 1.0 legacy; 1.1, 1.3, 2.0 NOT legacy ---
        s_ver = CatalogStore(tmp / "cat_ver")
        st_v = s_ver.load()
        assert st_v["schema_version"] == "1.1"
        st_v["models"]["m1"] = {"id": "m1", "name": "M1"}
        for ver_str, exp_legacy in [("1.0", True), ("1.1", False), ("1.3", False), ("2.0", False)]:
            st_v["schema_version"] = ver_str
            s_ver.save(st_v)
            assert s_ver.legacy_schema_info()["is_legacy"] is exp_legacy, f"schema_version={ver_str} expected is_legacy={exp_legacy}"

        # --- 2.5 Issue #31 Part 1: nested Power BI models & reports, byPath, byConnection (schema 1 & 2), traversal guard, zero-table error ---
        ws_nested = tmp / "NestedPBIWorkspace"
        for sub, mname, lid in [("Models/Sales.SemanticModel", "Sales", "11111111-1111-1111-1111-111111111111"), ("Models/Finance.SemanticModel", "Finance", "22222222-2222-2222-2222-222222222222")]:
            tdir = ws_nested / sub / "definition" / "tables"
            tdir.mkdir(parents=True)
            (ws_nested / sub / ".platform").write_text(
                json.dumps({"metadata": {"type": "SemanticModel", "displayName": mname, "logicalId": lid}}),
                encoding="utf-8",
            )
            (ws_nested / sub / "definition" / "model.tmdl").write_text("model Model\n\tculture: en-US\n", encoding="utf-8")
            (tdir / f"{mname}Fact.tmdl").write_text(
                f"table {mname}Fact\n\tcolumn Val\n\t\tdataType: int64\n\t\tsourceColumn: Val\n",
                encoding="utf-8",
            )
        # Report 1: byPath relative to Reports/SalesExec.Report -> ../../Models/Sales.SemanticModel
        r1_dir = ws_nested / "Reports" / "SalesExec.Report"
        (r1_dir / "definition" / "pages" / "p1").mkdir(parents=True)
        (r1_dir / "definition.pbir").write_text(
            json.dumps({"version": "4.0", "datasetReference": {"byPath": {"path": "../../Models/Sales.SemanticModel"}}}),
            encoding="utf-8",
        )
        (r1_dir / "definition" / "pages" / "p1" / "page.json").write_text(json.dumps({"name": "p1", "displayName": "Overview"}), encoding="utf-8")
        # Report 2: byConnection Schema 1 (pbiModelDatabaseName = Finance logicalId)
        r2_dir = ws_nested / "Reports" / "FinBoard.Report"
        (r2_dir / "definition" / "pages" / "p1").mkdir(parents=True)
        (r2_dir / "definition.pbir").write_text(
            json.dumps({"version": "1.0", "datasetReference": {"byConnection": {"pbiModelDatabaseName": "22222222-2222-2222-2222-222222222222"}}}),
            encoding="utf-8",
        )
        (r2_dir / "definition" / "pages" / "p1" / "page.json").write_text(json.dumps({"name": "p1", "displayName": "Fin"}), encoding="utf-8")
        # Report 2b: byConnection Schema 2 (semanticmodelid= inside connectionString)
        r2b_dir = ws_nested / "Reports" / "SalesConn.Report"
        (r2b_dir / "definition" / "pages" / "p1").mkdir(parents=True)
        (r2b_dir / "definition.pbir").write_text(
            json.dumps({"version": "4.0", "datasetReference": {"byConnection": {"connectionString": "Data Source=powerbi://api.powerbi.com/v1.0/myorg/WS;Initial Catalog=Sales;semanticmodelid=11111111-1111-1111-1111-111111111111"}}}),
            encoding="utf-8",
        )
        (r2b_dir / "definition" / "pages" / "p1" / "page.json").write_text(json.dumps({"name": "p1", "displayName": "Conn"}), encoding="utf-8")
        # Report 3: path traversal attempt outside import root -> must NOT bind, stays unbound
        r3_dir = ws_nested / "Reports" / "Escape.Report"
        (r3_dir / "definition" / "pages" / "p1").mkdir(parents=True)
        (r3_dir / "definition.pbir").write_text(
            json.dumps({"version": "4.0", "datasetReference": {"byPath": {"path": "../../../../outside.SemanticModel"}}}),
            encoding="utf-8",
        )
        (r3_dir / "definition" / "pages" / "p1" / "page.json").write_text(json.dumps({"name": "p1", "displayName": "Esc"}), encoding="utf-8")

        s_n = CatalogStore(tmp / "cat_nested")
        WorkspaceScanner.register_local_any(s_n, str(ws_nested))
        st_n = s_n.load()
        assert len(st_n["models"]) == 2, f"Expected 2 nested models, got {len(st_n['models'])}: {list(st_n['models'].values())}"
        by_mname = {m["name"]: m for m in st_n["models"].values()}
        assert by_mname["Sales"].get("logical_id") == "11111111-1111-1111-1111-111111111111"
        assert by_mname["Sales"]["id"].endswith("-local"), "Local model IDs must stay stable (-local)"
        by_rname = {r["name"]: r for r in st_n["reports"].values()}
        assert by_rname["SalesExec"]["dataset_id"] == by_mname["Sales"]["id"]
        assert by_rname["SalesConn"]["dataset_id"] == by_mname["Sales"]["id"]
        assert by_rname["FinBoard"]["dataset_id"] == by_mname["Finance"]["id"]
        assert by_rname["Escape"]["dataset_id"] == "", "Traversal report must remain unbound!"

        # Zero-table import must raise an error, not succeed silently
        empty_sm = tmp / "Empty.SemanticModel" / "definition"
        empty_sm.mkdir(parents=True)
        (empty_sm / "model.tmdl").write_text("model Model\n", encoding="utf-8")
        zero_raised = False
        try:
            WorkspaceScanner.register_local_tmdl(CatalogStore(tmp / "cat_empty"), str(empty_sm.parent))
        except ValueError:
            zero_raised = True
        assert zero_raised, "Importing a semantic model with 0 tables must raise ValueError!"

        # --- 2.6 Fabric get_fabric_workspace_items() pagination + non-200 logging ---
        logs_cap: list[str] = []
        ro_pg = PowerBiReadOnlyClient(TokenProvider(mode="token", manual_token="dummy"), log_fn=logs_cap.append)
        page_calls: list[str] = []

        def _fake_req(method: str, url: str, max_retries: int = 6) -> HttpResponse:
            page_calls.append(url)
            if "continuationToken=tok2" in url:
                return HttpResponse(200, {}, json.dumps({"value": [{"id": "i2", "type": "Notebook", "displayName": "NB2"}]}))
            return HttpResponse(
                200,
                {},
                json.dumps({"value": [{"id": "i1", "type": "Lakehouse", "displayName": "LH1"}], "continuationToken": "tok2"}),
            )

        with patch.object(ro_pg, "request", side_effect=_fake_req):
            items = ro_pg.get_fabric_workspace_items("ws-1")
        assert [x["id"] for x in items] == ["i1", "i2"], f"Expected paginated items [i1, i2], got {items}"
        with patch.object(ro_pg, "request", return_value=HttpResponse(403, {}, '{"message":"Forbidden"}')):
            assert ro_pg.get_fabric_workspace_items("ws-1") == []
        assert any("403" in m for m in logs_cap), "Non-200 from get_fabric_workspace_items must be logged!"

        # --- 2.7 HTTP client hardening: host allowlist, strict end-of-path /getdefinition, HTTP-date Retry-After ---
        hdr_b = base64.urlsafe_b64encode(b'{"alg":"none"}').decode().rstrip("=")
        pay_b = base64.urlsafe_b64encode(json.dumps({"upn": "u@contoso.com", "exp": int(time.time()) + 3600}).encode()).decode().rstrip("=")
        tp_h = TokenProvider(mode="token", manual_token=f"{hdr_b}.{pay_b}.sig")
        tp_h.set_manual_token(f"{hdr_b}.{pay_b}.sig")
        ro_h = PowerBiReadOnlyClient(tp_h)
        # Host allowlist blocks non-Microsoft hosts and plaintext http://
        for bad_host_url in [
            "https://evil.example.com/v1/workspaces/w1/items",
            "https://api.powerbi.com.evil.com/v1.0/myorg/groups",
            "http://api.powerbi.com/v1.0/myorg/groups",
        ]:
            blocked_h = False
            try:
                ro_h._assert_readonly("GET", bad_host_url)
            except PermissionError:
                blocked_h = True
            assert blocked_h, f"Expected host allowlist to block: {bad_host_url}"

        # Strict end-of-path /getdefinition check
        for bad_post_url in [
            "https://api.fabric.microsoft.com/v1/workspaces/w1/semanticModels/d1/getDefinition/delete",
            "https://api.fabric.microsoft.com/v1/workspaces/w1/items?next=/getDefinition",
        ]:
            blocked_p = False
            try:
                ro_h._assert_readonly("POST", bad_post_url)
            except PermissionError:
                blocked_p = True
            assert blocked_p, f"Expected strict /getdefinition path guard to block: {bad_post_url}"
        # Valid regional & standard hosts pass
        ro_h._assert_readonly("POST", "https://api.fabric.microsoft.com/v1/workspaces/w1/semanticModels/d1/getDefinition?format=TMDL")
        ro_h._assert_readonly("GET", "https://wabi-west-europe-redirect.analysis.windows.net/v1/operations/op1")

        # HTTP-date Retry-After parsing does not crash and respects cap
        future_dt = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=12), usegmt=True)
        slept: list[float] = []
        seq = [HttpResponse(429, {"retry-after": future_dt}, "throttled"), HttpResponse(200, {}, '{"ok":true}')]
        with (
            patch.object(ro_h, "_request_urllib", side_effect=seq),
            patch("pbi_catalog.api.time.sleep", side_effect=lambda s: slept.append(s)),
        ):
            r_ok = ro_h.request("GET", "https://api.powerbi.com/v1.0/myorg/groups")
        assert r_ok.status == 200 and len(slept) == 1 and 5 <= slept[0] <= 120

        # --- 2.8 Small UX fixes ---
        # Studio tabs must NOT be locked during scan, dynamic version present, v1.1 schema upgrade copy preserved
        assert 'if (latestBusy) return;' not in STUDIO_HTML, "Mode tabs must remain switchable during active scans!"
        assert 'b.disabled = !!st.busy' not in STUDIO_HTML, "Mode tabs must not be disabled during active scans!"
        assert f"PBI Doc Generator v{pkg_ver}" in STUDIO_HTML
        assert "Upgrade Notice: v1.0 -> v1.1" in STUDIO_HTML or "Start Clean for v1.1" in STUDIO_HTML

        # Portal: composed quick filter + usage pill, filtered CSV export, tab hash sync, dynamic version
        idx_p = generate_portal(s_udf)
        idx_txt = idx_p.read_text(encoding="utf-8")
        common_js = (idx_p.parent / "assets" / "portal_common.js").read_text(encoding="utf-8")
        assert f"PBI Doc Generator v{pkg_ver}" in idx_txt
        assert 'tr.style.display === "none"' in common_js or 'tr.style.display !== "none"' in common_js, "exportGovernanceCsv must export only visible/filtered rows!"
        assert "location.hash" in common_js and "replaceState" in common_js, "Top tabs must sync with location.hash!"
        assert "PbiApplyModelFilters" in common_js, "Model quick filter and usage pills must compose cleanly!"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_v13_backend_contracts():
    """Verify v1.3 backend: refresh telemetry (real client), capacity limits, 14-rule BPA, vpax/pbix/service, report_targets, MCP, CI diff, local Dataflow, rescan preservation."""
    import json
    import time as _time
    import zipfile
    from unittest.mock import patch

    import re as _re
    from pbi_catalog.analyzer import analyze_model
    from pbi_catalog.api import CapacityLimitExceededError, HttpResponse, PowerBiReadOnlyClient
    from pbi_catalog.bpa_rules import get_bpa_rule_catalog, run_bpa_rules
    from pbi_catalog.cli import main as cli_main
    from pbi_catalog.governance_extras import analyze_refresh_telemetry
    from pbi_catalog.mcp_server import CatalogMcpEngine
    from pbi_catalog.scanner import WorkspaceScanner
    from pbi_catalog.store import CatalogStore
    from pbi_catalog.vpax_parser import extract_pbix_storage_stats, parse_vpax_file

    tmp = Path(tempfile.mkdtemp(prefix="pbidoc_v13_be_"))
    try:
        class _DummyTok:
            def get_token(self) -> str:
                return "dummy-token"

        # -----------------------------------------------------------------
        # 1. Refresh telemetry through REAL PowerBiReadOnlyClient (mocking request())
        #    Tests HTTP 200 (9 runs -> no p95; 10 runs -> p95), HTTP 403, HTTP 500 preserve, 24h schedule cache
        # -----------------------------------------------------------------
        s_ref = CatalogStore(tmp / "cat_ref")
        st_ref = s_ref.load()
        st_ref["workspaces"]["w1"] = {"id": "w1", "name": "Finance WS", "capacity_sku": "P1"}
        for ds_id, nm in (("d9", "Model Nine"), ("d10", "Model Ten"), ("d403", "Model Forbidden"), ("d500", "Model Err")):
            st_ref["models"][ds_id] = {
                "id": ds_id,
                "name": nm,
                "workspace_id": "w1",
                "workspace": "Finance WS",
                "is_refreshable": True,
                "definition_status": "ok",
                "refresh_history": [{"status": "Completed", "duration_sec": 42.0}] if ds_id == "d500" else [],
                "refresh_schedule": {"enabled": True, "times": ["05:00"]} if ds_id == "d500" else {},
            }
        s_ref.save(st_ref)

        def _make_runs(n: int) -> list[dict]:
            out = []
            for i in range(n):
                sec = 10 + i * 5
                out.append(
                    {
                        "requestId": f"req-{i}",
                        "status": "Completed",
                        "refreshType": "Scheduled",
                        "startTime": f"2026-12-{10 + (i % 15):02d}T06:00:00Z",
                        "endTime": f"2026-12-{10 + (i % 15):02d}T06:{sec // 60:02d}:{sec % 60:02d}Z",
                    }
                )
            return out

        sched_calls = {"d9": 0, "d10": 0, "d403": 0, "d500": 0}
        real_client = PowerBiReadOnlyClient(_DummyTok(), log_fn=lambda _m: None)

        def _fake_request(method: str, url: str, max_retries: int = 6, *, fail_fast_capacity: bool = False) -> HttpResponse:
            if "/datasets/d9/refreshes" in url:
                return HttpResponse(200, {}, json.dumps({"value": _make_runs(9)}))
            if "/datasets/d10/refreshes" in url:
                return HttpResponse(200, {}, json.dumps({"value": _make_runs(10)}))
            if "/datasets/d403/refreshes" in url:
                return HttpResponse(403, {}, '{"error":"Forbidden"}')
            if "/datasets/d500/refreshes" in url:
                return HttpResponse(500, {}, '{"error":"InternalServerError"}')
            for did in ("d9", "d10", "d403", "d500"):
                if f"/datasets/{did}/refreshSchedule" in url:
                    sched_calls[did] += 1
                    if did == "d403":
                        return HttpResponse(403, {}, '{"error":"Forbidden"}')
                    if did == "d500":
                        return HttpResponse(500, {}, '{"error":"Boom"}')
                    return HttpResponse(200, {}, json.dumps({"enabled": True, "times": ["06:00"], "days": ["Monday"], "localTimeZoneId": "UTC"}))
            return HttpResponse(200, {}, json.dumps({"value": []}))

        with patch.object(real_client, "request", side_effect=_fake_request):
            sc_ref = WorkspaceScanner(real_client, s_ref, log_fn=lambda _m: None)
            sc_ref.scan_refresh_telemetry(workspace_ids=["w1"])
            # Second scan immediately -> 24h schedule cache MUST prevent re-fetching d9/d10/d403 schedules
            sc_ref.scan_refresh_telemetry(workspace_ids=["w1"])

        st_after = s_ref.load()
        assert st_after["models"]["d9"]["refresh_access"] == "ok" and len(st_after["models"]["d9"]["refresh_history"]) == 9
        assert st_after["models"]["d10"]["refresh_access"] == "ok" and len(st_after["models"]["d10"]["refresh_history"]) == 10
        assert st_after["models"]["d403"]["refresh_access"] == "role_restricted"
        assert st_after["models"]["d500"]["refresh_history"][0]["duration_sec"] == 42.0, "HTTP 500 must preserve existing refresh_history"
        assert st_after["models"]["d500"]["refresh_schedule"]["times"] == ["05:00"], "HTTP 500 must preserve existing refresh_schedule"
        assert sched_calls["d9"] == 1 and sched_calls["d10"] == 1 and sched_calls["d403"] == 1, f"Expected 24h schedule cache hit, got {sched_calls}"
        assert any(e.get("step") == "refresh_telemetry" for e in st_after["errors"]), "HTTP 500 must log an error"

        rt9 = analyze_refresh_telemetry(st_after["models"]["d9"]["refresh_history"], st_after["models"]["d9"]["refresh_schedule"], "ok")
        rt10 = analyze_refresh_telemetry(st_after["models"]["d10"]["refresh_history"], st_after["models"]["d10"]["refresh_schedule"], "ok")
        rt403 = analyze_refresh_telemetry([], st_after["models"]["d403"]["refresh_schedule"], "role_restricted")
        assert rt9["p95_duration_sec"] is None and rt9["median_duration_sec"] is not None
        assert rt10["p95_duration_sec"] is not None and rt10["p95_duration_sec"] >= rt10["median_duration_sec"]
        assert rt403["status_label"] == "Not available with your role"
        print("  [v1.3] refresh telemetry (200/9-run/10-run/403/500-preserve/24h-cache): OK")

        # -----------------------------------------------------------------
        # 2. CapacityLimitExceeded in definition phase (retry -> succeed; persistent -> stop & keep pending)
        #    and in refresh phase (fail-fast immediately, 0 retries)
        # -----------------------------------------------------------------
        cap_client = PowerBiReadOnlyClient(_DummyTok(), log_fn=lambda _m: None)
        slept_def: list[float] = []
        seq_transient = [
            HttpResponse(429, {"retry-after": "6"}, '{"errorCode":"CapacityLimitExceeded"}'),
            HttpResponse(200, {}, '{"ok":true}'),
        ]
        with (
            patch.object(cap_client, "_request_urllib", side_effect=seq_transient),
            patch("pbi_catalog.api.time.sleep", side_effect=lambda s: slept_def.append(s)),
        ):
            r_tr = cap_client.request("GET", "https://api.fabric.microsoft.com/v1/workspaces/w1/items")
        assert r_tr.status == 200 and len(slept_def) == 1, f"Definition phase must retry transient CapacityLimitExceeded: {slept_def}"

        # Refresh phase fails fast (0 sleeps, immediate CapacityLimitExceededError)
        slept_ref_cap: list[float] = []
        s_rcap = CatalogStore(tmp / "cat_rcap")
        st_rc = s_rcap.load()
        st_rc["workspaces"]["w1"] = {"id": "w1", "name": "WS"}
        st_rc["models"]["m1"] = {"id": "m1", "name": "M1", "workspace_id": "w1", "workspace": "WS", "is_refreshable": True}
        st_rc["models"]["m2"] = {"id": "m2", "name": "M2", "workspace_id": "w1", "workspace": "WS", "is_refreshable": True}
        s_rcap.save(st_rc)
        cap_client2 = PowerBiReadOnlyClient(_DummyTok(), log_fn=lambda _m: None)
        calls_rcap = []

        def _cap_429_urllib(method: str, url: str, tok: str) -> HttpResponse:
            calls_rcap.append(url)
            return HttpResponse(429, {"retry-after": "15"}, '{"errorCode":"CapacityLimitExceeded"}')

        with (
            patch.object(cap_client2, "_request_urllib", side_effect=_cap_429_urllib),
            patch("pbi_catalog.api.time.sleep", side_effect=lambda s: slept_ref_cap.append(s)),
        ):
            sc_rc = WorkspaceScanner(cap_client2, s_rcap, log_fn=lambda _m: None)
            sc_rc.scan_refresh_telemetry(workspace_ids=["w1"])
        assert len(slept_ref_cap) == 0 and len(calls_rcap) == 1, f"Refresh phase must stop immediately on CapacityLimitExceeded: calls={len(calls_rcap)}, slept={slept_ref_cap}"

        # Persistent CapacityLimitExceeded in scan_model_definitions stops phase & keeps items pending (NEVER error)
        s_dcap = CatalogStore(tmp / "cat_dcap")
        st_dc = s_dcap.load()
        st_dc["workspaces"]["w1"] = {"id": "w1", "name": "WS"}
        for mid in ("m1", "m2", "m3"):
            st_dc["models"][mid] = {"id": mid, "name": mid.upper(), "workspace_id": "w1", "workspace": "WS", "definition_status": "pending"}
        s_dcap.save(st_dc)
        cap_client3 = PowerBiReadOnlyClient(_DummyTok(), log_fn=lambda _m: None)
        sc_dc = WorkspaceScanner(cap_client3, s_dcap, log_fn=lambda _m: None)
        sc_dc.definition_workers = 1
        with patch.object(cap_client3, "get_model_tmdl_files", side_effect=CapacityLimitExceededError("cap limit")):
            sc_dc.scan_model_definitions(workspace_ids=["w1"], include_access=False)
        st_dc_after = s_dcap.load()
        for mid in ("m1", "m2", "m3"):
            assert st_dc_after["models"][mid]["definition_status"] == "pending", f"Unscanned model {mid} must remain pending, got {st_dc_after['models'][mid]['definition_status']}"
        print("  [v1.3] CapacityLimitExceeded (definition retry + stop-pending, refresh fail-fast): OK")

        # -----------------------------------------------------------------
        # 3. BPA 14 rules: EVERY rule tested with hit AND non-hit + Not evaluated
        # -----------------------------------------------------------------
        all_14_ids = {r["rule_id"] for r in get_bpa_rule_catalog()}
        assert len(all_14_ids) == 14

        dirty_parsed = {
            "tables": [
                {
                    "name": "Sales",
                    "data_category": "",
                    "columns": [
                        {"name": "CustKey", "data_type": "int64", "hidden": False, "summarize_by": "sum", "is_available_in_mdx": True},
                        {"name": "DateKey", "data_type": "int64", "hidden": True, "summarize_by": "none", "is_available_in_mdx": True},
                        {"name": "Amount", "data_type": "double", "hidden": False, "summarize_by": "sum", "is_available_in_mdx": True},
                    ],
                    "measures": [
                        {"name": "BadFilter", "expr": "CALCULATE(SUM(Sales[Amount]), FILTER(Sales, Sales[Amount] > 0))", "hidden": False, "format": ""},
                        {"name": "TiSales", "expr": "TOTALYTD(SUM(Sales[Amount]), Dates[Date])", "hidden": False, "format": "#,0"},
                        {"name": "DebugM", "expr": "EVALUATEANDLOG(SUM(Sales[Amount]))", "hidden": False, "format": "#,0"},
                        {"name": "DupA", "expr": "SUMX(Sales, Sales[Amount] * 2)", "hidden": False, "format": "#,0"},
                        {"name": "DupB", "expr": "SUMX(Sales,   Sales[Amount] * 2)", "hidden": False, "format": "#,0"},
                        {"name": "ErrWrap", "expr": "IFERROR(Sales[Amount] / 10, 0)", "hidden": False, "format": "#,0"},
                    ],
                },
                {
                    "name": "Customer",
                    "data_category": "",
                    "columns": [
                        {"name": "CustKey", "data_type": "string", "hidden": False, "summarize_by": "none"},
                    ],
                    "measures": [],
                },
                {
                    "name": "Dates",
                    "data_category": "",
                    "columns": [
                        {"name": "DateKey", "data_type": "int64", "hidden": False, "summarize_by": "none"},
                        {"name": "Date", "data_type": "dateTime", "hidden": False, "summarize_by": "none"},
                    ],
                    "measures": [],
                },
            ],
            "relationships": [
                {"from_table": "Sales", "from_column": "CustKey", "to_table": "Customer", "to_column": "CustKey", "active": True, "security_filtering_behavior": "bothDirections"},
                {"from_table": "Sales", "from_column": "DateKey", "to_table": "Dates", "to_column": "DateKey", "active": False, "security_filtering_behavior": "oneDirection"},
            ],
            "functions": [],
        }
        bpa_dirty = run_bpa_rules(dirty_parsed, is_partial_tmdl=False)
        hit_ids = {r["rule_id"] for r in bpa_dirty["rules"]}
        assert hit_ids == all_14_ids, f"Expected all 14 BPA rules to hit; missing: {sorted(all_14_ids - hit_ids)}"
        assert bpa_dirty["verdict"] == "Needs attention"
        assert all(r["severity"] == "warn" for r in bpa_dirty["rules"] if r["tier"] == "P1")
        assert all(r["severity"] == "info" for r in bpa_dirty["rules"] if r["tier"] == "P2")

        clean_parsed = {
            "tables": [
                {
                    "name": "Sales",
                    "data_category": "",
                    "columns": [
                        {"name": "CustKey", "data_type": "int64", "hidden": True, "summarize_by": "none", "is_available_in_mdx": False},
                        {"name": "DateKey", "data_type": "int64", "hidden": True, "summarize_by": "none", "is_available_in_mdx": False},
                        {"name": "Amount", "data_type": "decimal", "hidden": False, "summarize_by": "none", "is_available_in_mdx": True},
                    ],
                    "measures": [
                        {"name": "Total Sales", "expr": "CALCULATE(SUM(Sales[Amount]), Sales[Amount] > 0)", "hidden": False, "format": "#,0"},
                        {"name": "YTD Sales", "expr": "TOTALYTD([Total Sales], Dates[Date])", "hidden": False, "format": "#,0"},
                        {"name": "Order Sales", "expr": "CALCULATE([Total Sales], USERELATIONSHIP(Sales[DateKey], Dates[DateKey]))", "hidden": False, "format": "#,0"},
                        {"name": "Avg Sales", "expr": "DIVIDE([Total Sales], COUNTROWS(Sales))", "hidden": False, "format": "#,0.00"},
                    ],
                },
                {
                    "name": "Customer",
                    "data_category": "",
                    "columns": [{"name": "CustKey", "data_type": "int64", "hidden": False, "summarize_by": "none"}],
                    "measures": [],
                },
                {
                    "name": "Dates",
                    "data_category": "Time",
                    "columns": [
                        {"name": "DateKey", "data_type": "int64", "hidden": False, "summarize_by": "none"},
                        {"name": "Date", "data_type": "dateTime", "hidden": False, "summarize_by": "none"},
                    ],
                    "measures": [],
                },
            ],
            "relationships": [
                {"from_table": "Sales", "from_column": "CustKey", "to_table": "Customer", "to_column": "CustKey", "active": True, "security_filtering_behavior": "oneDirection"},
                {"from_table": "Sales", "from_column": "DateKey", "to_table": "Dates", "to_column": "DateKey", "active": False, "security_filtering_behavior": "oneDirection"},
            ],
            "functions": [],
        }
        bpa_clean = run_bpa_rules(clean_parsed, is_partial_tmdl=False)
        assert len(bpa_clean["rules"]) == 0 and bpa_clean["verdict"] == "Healthy", f"Clean model should have 0 BPA hits, got {bpa_clean['rules']}"

        # Partial .pbix TMDL + "service" source lacking is_available_in_mdx -> Not evaluated (never false fail)
        partial_parsed = {
            "tables": [
                {
                    "name": "Sales",
                    "data_category": "",
                    "columns": [{"name": "CustKey", "data_type": "int64", "hidden": False, "summarize_by": "", "is_available_in_mdx": None}],
                    "measures": [{"name": "YTD", "expr": "TOTALYTD(SUM(Sales[CustKey]), Sales[CustKey])", "hidden": False, "format": "#,0"}],
                }
            ],
            "relationships": [],
            "functions": [],
        }
        service_no_mdx = {"source": "service", "is_ram": True, "columns": {"Sales[CustKey]": {"table": "Sales", "column": "CustKey", "total_size_bytes": 1024}}}
        bpa_partial = run_bpa_rules(partial_parsed, vpax_metrics=service_no_mdx, is_partial_tmdl=True)
        not_eval_ids = {x["rule_id"] for x in bpa_partial["not_evaluated_rules"]}
        assert {"BPA-MOD-003", "BPA-MOD-005", "BPA-MOD-006", "BPA-MOD-007"}.issubset(not_eval_ids), f"Missing not_evaluated rules: {not_eval_ids}"
        assert "BPA-MOD-007" not in {r["rule_id"] for r in bpa_partial["rules"]}
        print("  [v1.3] 14-rule BPA (all 14 hit + all 14 non-hit + partial/service not_evaluated): OK")

        # -----------------------------------------------------------------
        # 4. Sources "vpax", "pbix_storage", "service" + Direct Lake / DirectQuery no RAM savings
        # -----------------------------------------------------------------
        vpax_path = tmp / "SalesModel.vpax"
        vpa_payload = {
            "Tables": [{"TableName": "Sales", "RowsCount": 1000, "TableSize": 2_097_152, "ReferentialIntegrityViolationCount": 2}],
            "Columns": [
                {"TableName": "Sales", "ColumnName": "UsedCol", "ColumnCardinality": 50, "ColumnsSize": 1_048_576, "DataSize": 524_288, "DictionarySize": 524_288, "IsAvailableInMDX": True},
                {"TableName": "Sales", "ColumnName": "UnusedCol", "ColumnCardinality": 500, "ColumnsSize": 1_048_576, "DataSize": 524_288, "DictionarySize": 524_288},
            ],
            "Relationships": [{"FromTableName": "Sales", "FromColumnName": "UsedCol", "ToTableName": "Dim", "ToColumnName": "UsedCol", "MissingKeys": 2}],
            "Partitions": [{"TableName": "Sales", "PartitionMode": "Import"}],
        }
        with zipfile.ZipFile(vpax_path, "w") as zf:
            zf.writestr("DaxVpaView.json", json.dumps(vpa_payload))
        parsed_vpax = parse_vpax_file(vpax_path)
        assert parsed_vpax["source"] == "vpax" and parsed_vpax["is_ram"] is True
        assert parsed_vpax["columns"]["Sales[UnusedCol]"]["is_available_in_mdx"] is False

        # .ovpax refused
        ovpax_path = tmp / "Blocked.ovpax"
        with zipfile.ZipFile(ovpax_path, "w") as zf:
            zf.writestr("DaxVpaView.json", json.dumps(vpa_payload))
        refused_ovpax = False
        try:
            parse_vpax_file(ovpax_path)
        except ValueError:
            refused_ovpax = True
        assert refused_ovpax, ".ovpax must be refused"

        # pbix_storage via extract_pbix_storage_stats
        class _FakeStatsDf:
            empty = False
            def to_dict(self, orient="records"):
                return [
                    {"TableName": "Sales", "ColumnName": "UsedCol", "Dictionary": 500_000, "HashIndex": 100_000, "DataSize": 400_000, "Cardinality": 50},
                    {"TableName": "Sales", "ColumnName": "UnusedCol", "Dictionary": 500_000, "HashIndex": 100_000, "DataSize": 400_000, "Cardinality": 500},
                ]

        class _FakePbix:
            statistics = _FakeStatsDf()

        pbix_stats = extract_pbix_storage_stats(_FakePbix(), file_name="SalesModel.pbix")
        assert pbix_stats and pbix_stats["source"] == "pbix_storage" and pbix_stats["is_ram"] is False and pbix_stats["source_label"] == "Estimated from .pbix storage"

        # Analyze across Import (vpax/service/pbix_storage), Direct Lake (service), DirectQuery (vpax)
        def _bundle_for_mode(mode_str: str) -> str:
            part = (
                "partition Sales = entity\n\t\tmode: directLake\n\t\tentityName: sales\n"
                if mode_str == "directLake"
                else f"partition Sales = m\n\t\tmode: {mode_str}\n\t\tsource = let Source = 1 in Source\n"
            )
            return (
                "// ===== definition/model.tmdl\nmodel Model\n\tculture: en-US\n\n"
                "// ===== definition/tables/Sales.tmdl\n"
                "table Sales\n"
                "\tcolumn UsedCol\n\t\tdataType: int64\n\t\tsourceColumn: UsedCol\n"
                "\tcolumn UnusedCol\n\t\tdataType: int64\n\t\tsourceColumn: UnusedCol\n"
                "\tcolumn HiddenPgCol\n\t\tdataType: string\n\t\tsourceColumn: HiddenPgCol\n"
                f"\t{part}"
            )

        sample_rep = {
            "id": "rep-1",
            "name": "Sales Report",
            "workspace_id": "w1",
            "workspace": "WS",
            "layout": {
                "pages": [
                    {"name": "Overview", "hidden": False, "page_type": "Default", "visuals": [{"id": "v1", "title": "KPI", "type": "card", "fields": [{"entity": "Sales", "property": "UsedCol", "kind": "column"}]}]},
                    {"name": "HiddenTab", "hidden": True, "page_type": "Default", "visuals": [{"id": "v2", "title": "Tbl", "type": "table", "fields": [{"entity": "Sales", "property": "HiddenPgCol", "kind": "column"}]}]},
                ],
                "report_measures": [],
            },
        }
        m_base = {"id": "ds-1", "name": "SalesModel", "workspace_id": "w1", "workspace": "WS"}
        a_imp_vpax = analyze_model(m_base, _bundle_for_mode("import"), reports=[sample_rep], vpax_metrics=parsed_vpax)
        service_metrics = {
            "source": "service",
            "is_ram": True,
            "model": {"total_size_bytes": 2_097_152, "total_size_mb": 2.0, "data_size_bytes": 1_048_576, "dictionary_size_bytes": 1_048_576},
            "tables": {"Sales": {"table": "Sales", "total_size_bytes": 2_097_152, "total_size_mb": 2.0, "pct_of_model": 100.0}},
            "columns": {
                "Sales[UsedCol]": {"table": "Sales", "column": "UsedCol", "total_size_bytes": 1_048_576, "total_size_mb": 1.0},
                "Sales[UnusedCol]": {"table": "Sales", "column": "UnusedCol", "total_size_bytes": 1_048_576, "total_size_mb": 1.0},
            },
        }
        a_imp_svc = analyze_model(m_base, _bundle_for_mode("import"), reports=[sample_rep], vpax_metrics=service_metrics)
        a_imp_pbix = analyze_model(m_base, _bundle_for_mode("import"), reports=[sample_rep], vpax_metrics=pbix_stats)
        a_dl_svc = analyze_model(m_base, _bundle_for_mode("directLake"), reports=[sample_rep], vpax_metrics=service_metrics)
        a_dq_vpax = analyze_model(m_base, _bundle_for_mode("directQuery"), reports=[sample_rep], vpax_metrics=parsed_vpax)

        assert a_imp_vpax["vpax"]["ram_savings_applicable"] is True and a_imp_vpax["vpax"]["reclaimable_ram_mb"] == 1.0
        assert a_imp_svc["vpax"]["source"] == "service" and a_imp_svc["vpax"]["ram_savings_applicable"] is True and a_imp_svc["vpax"]["reclaimable_ram_mb"] == 1.0
        assert a_imp_pbix["vpax"]["source"] == "pbix_storage" and a_imp_pbix["vpax"]["ram_savings_applicable"] is False and a_imp_pbix["vpax"]["reclaimable_ram_mb"] is None
        assert a_dl_svc["vpax"]["ram_savings_applicable"] is False and a_dl_svc["vpax"]["reclaimable_ram_mb"] is None
        assert a_dq_vpax["vpax"]["ram_savings_applicable"] is False and a_dq_vpax["vpax"]["reclaimable_ram_mb"] is None

        # F6 check: Hidden page only has neutral tone "dim" & label "Hidden page only"; F5 check: downstream composite caveat always present
        hcol = next(c for c in a_imp_vpax["parsed"]["tables"][0]["columns"] if c["name"] == "HiddenPgCol")
        assert any(b["label"] == "Hidden page only" and b["tone"] == "dim" for b in hcol["usage"]["badges"])
        assert any("downstream composite models" in c.lower() for c in a_imp_vpax["unused_audit_caveats"])
        print("  [v1.3] size sources (vpax/pbix_storage/service, Direct Lake & DQ guard, F5/F6): OK")

        # -----------------------------------------------------------------
        # 5. report_targets: broken visual vs filter-only broken reference
        # -----------------------------------------------------------------
        rep_vis_broken = {
            "id": "rep-vis",
            "name": "Alpha Broken Visual",
            "workspace_id": "w1",
            "workspace": "WS",
            "layout": {
                "pages": [{"name": "P1", "visuals": [{"id": "v1", "title": "Chart", "type": "bar", "fields": [{"entity": "Sales", "property": "DeletedCol", "kind": "column"}]}]}],
                "report_measures": [],
            },
        }
        rep_flt_broken = {
            "id": "rep-flt",
            "name": "Beta Broken Filter",
            "workspace_id": "w1",
            "workspace": "WS",
            "layout": {
                "pages": [{"name": "P1", "filter_fields": [{"entity": "Sales", "property": "DeletedFilterCol", "kind": "column", "ref": "Sales[DeletedFilterCol]"}], "visuals": []}],
                "report_measures": [],
            },
        }
        a_brk = analyze_model(m_base, _bundle_for_mode("import"), reports=[rep_vis_broken, rep_flt_broken])
        brk_f = next(f for f in a_brk["findings"] if f.get("category") == "broken_refs")
        flt_f = next(f for f in a_brk["findings"] if f.get("category") == "broken_filters")
        assert "Open the Report Inspector" not in brk_f["detail"]
        assert brk_f["severity"] == "bad" and brk_f["title"] == "1 broken visual in 1 report"
        assert flt_f["severity"] == "warn"
        vis_targs = {t["report_id"]: t for t in brk_f["report_targets"]}
        flt_targs = {t["report_id"]: t for t in flt_f["report_targets"]}
        assert "rep-vis" in vis_targs and vis_targs["rep-vis"]["broken_visuals"] == 1 and "rep-flt" not in vis_targs
        assert "rep-flt" in flt_targs and flt_targs["rep-flt"]["broken_visuals"] == 0 and flt_targs["rep-flt"]["broken_active_filters"] >= 1
        print("  [v1.3] report_targets (broken visual vs active broken filter separation): OK")

        # -----------------------------------------------------------------
        # 6. MCP: envelope, legacy alias bare list, severity="info" filter, mtime cache invalidation
        # -----------------------------------------------------------------
        s_mcp = CatalogStore(tmp / "cat_mcp")
        st_m = s_mcp.load()
        st_m["workspaces"]["w1"] = {"id": "w1", "name": "WS"}
        st_m["models"]["ds-a"] = {"id": "ds-a", "name": "SalesModel", "workspace_id": "w1", "workspace": "WS", "definition_status": "ok"}
        s_mcp.save(st_m)
        s_mcp.write_tmdl_bundle(
            "SalesModel",
            "ds-a",
            {
                "definition/model.tmdl": "model Model\n\tculture: en-US\n",
                "definition/tables/Sales.tmdl": (
                    "table Sales\n"
                    "\tcolumn Amount\n\t\tdataType: double\n\t\tsourceColumn: Amount\n"
                    "\tmeasure Ratio = SUM(Sales[Amount]) / 2\n"
                ),
            },
        )
        eng = CatalogMcpEngine(s_mcp)
        env_all = eng.call_tool("pbi_audit_catalog_health", {})
        assert isinstance(env_all, dict) and {"total_matches", "returned", "truncated", "counts_by_severity", "counts_by_category", "findings"}.issubset(env_all.keys())
        env_info = eng.call_tool("pbi_audit_catalog_health", {"severity": "info"})
        assert env_info["returned"] >= 1 and all(f["severity"] == "info" for f in env_info["findings"])
        legacy_list = eng.call_tool("pbi_health_audit", {"severity": "info"})
        assert isinstance(legacy_list, list) and len(legacy_list) == env_info["returned"]

        # Cache hit then auto-invalidation on file change
        sig1 = eng._cache_sig
        _ = eng.call_tool("pbi_list_models", {})
        assert eng._cache_sig == sig1
        _time.sleep(0.02)
        s_mcp.write_tmdl_bundle(
            "SalesModel",
            "ds-a",
            {
                "definition/model.tmdl": "model Model\n\tculture: en-US\n",
                "definition/tables/Sales.tmdl": (
                    "table Sales\n"
                    "\tcolumn Amount\n\t\tdataType: decimal\n\t\tsourceColumn: Amount\n"
                    "\tmeasure Ratio = DIVIDE(SUM(Sales[Amount]), 2)\n\t\tformatString: #,0\n"
                ),
            },
        )
        env_after = eng.call_tool("pbi_audit_catalog_health", {"severity": "info"})
        assert eng._cache_sig != sig1 and env_after["returned"] == 0, "MCP cache must refresh after TMDL edit"
        print("  [v1.3] MCP (health envelope, legacy alias list, info filter, mtime cache invalidation): OK")

        # -----------------------------------------------------------------
        # 7. CLI diff --fail-on-breaking (exit 0 and exit 3)
        # -----------------------------------------------------------------
        st_m = s_mcp.load()
        st_m["models"]["ds-b"] = {"id": "ds-b", "name": "SalesModel_DEV", "workspace_id": "w1", "workspace": "WS", "definition_status": "ok"}
        st_m["models"]["ds-c"] = {"id": "ds-c", "name": "SalesModel_OK", "workspace_id": "w1", "workspace": "WS", "definition_status": "ok"}
        s_mcp.save(st_m)
        s_mcp.write_tmdl_bundle(
            "SalesModel_DEV",
            "ds-b",
            {
                "definition/model.tmdl": "model Model\n\tculture: en-US\n",
                "definition/tables/Sales.tmdl": "table Sales\n\tcolumn Amount\n\t\tdataType: string\n\t\tsourceColumn: Amount\n",
            },
        )
        s_mcp.write_tmdl_bundle(
            "SalesModel_OK",
            "ds-c",
            {
                "definition/model.tmdl": "model Model\n\tculture: en-US\n",
                "definition/tables/Sales.tmdl": (
                    "table Sales\n"
                    "\tcolumn Amount\n\t\tdataType: decimal\n\t\tsourceColumn: Amount\n"
                    "\tmeasure Ratio = DIVIDE(SUM(Sales[Amount]), 2)\n\t\tformatString: #,0\n"
                ),
            },
        )
        rc_ok = cli_main(["diff", "SalesModel", "SalesModel_OK", "--catalog", str(s_mcp.root), "--fail-on-breaking", "-o", str(tmp / "d_ok.md")])
        rc_brk = cli_main(["diff", "SalesModel", "SalesModel_DEV", "--catalog", str(s_mcp.root), "--fail-on-breaking", "--fail-level", "high", "-o", str(tmp / "d_brk.md")])
        assert rc_ok == 0 and rc_brk == 3, f"Expected diff exit codes 0 and 3, got {rc_ok} and {rc_brk}"
        print("  [v1.3] CLI diff --fail-on-breaking (exit 0 & exit 3): OK")

        # -----------------------------------------------------------------
        # 8. Local *.Dataflow import, attach-vpax CLI, and rescan preservation of v1.3 keys
        # -----------------------------------------------------------------
        s_loc = CatalogStore(tmp / "cat_loc")
        git_ws = tmp / "fabric_git"
        df_dir = git_ws / "Staging.Dataflow"
        df_dir.mkdir(parents=True)
        (df_dir / ".platform").write_text(json.dumps({"metadata": {"displayName": "Staging DF"}, "config": {"logicalId": "df-loc-1"}}), encoding="utf-8")
        (df_dir / "mashup.pq").write_text('section Section1;\nshared Orders = let Source = Sql.Database("srv.db", "SalesDB") in Source;\n', encoding="utf-8")
        sm_dir = git_ws / "SalesModel.SemanticModel" / "definition" / "tables"
        sm_dir.mkdir(parents=True)
        (git_ws / "SalesModel.SemanticModel" / "definition" / "model.tmdl").write_text("model Model\n\tculture: en-US\n", encoding="utf-8")
        (sm_dir / "Sales.tmdl").write_text("table Sales\n\tcolumn UsedCol\n\t\tdataType: int64\n\tcolumn UnusedCol\n\t\tdataType: int64\n", encoding="utf-8")
        res_loc = WorkspaceScanner.register_local_any(s_loc, str(git_ws))
        assert res_loc.get("dataflows_count") == 1
        st_loc = s_loc.load()
        assert "df-loc-1" in st_loc["dataflows"] and st_loc["dataflows"]["df-loc-1"]["name"] == "Staging DF"

        rc_vp = cli_main(["attach-vpax", str(vpax_path), "--catalog", str(s_loc.root), "--no-portal"])
        assert rc_vp == 0
        loc_ds_id = next(iter(s_loc.load()["models"].keys()))
        assert s_loc.read_vpax_metrics(loc_ds_id)["source"] == "vpax"

        # Rescan inventory preserves v1.3 keys (refresh_history, refresh_schedule, refresh_access, vpax)
        s_pres = CatalogStore(tmp / "cat_pres")
        st_p = s_pres.load()
        st_p["models"]["ds-p"] = {
            "id": "ds-p",
            "name": "Preserved",
            "workspace_id": "wp1",
            "workspace": "WS P",
            "refresh_history": [{"status": "Completed", "duration_sec": 12.0}],
            "refresh_schedule": {"enabled": True, "times": ["07:00"]},
            "refresh_access": "ok",
            "vpax": {"source": "vpax", "total_size_mb": 4.2},
        }
        s_pres.save(st_p)

        class _InvClient:
            def pbi_get_list(self, ep: str):
                if ep == "capacities":
                    return []
                if ep.startswith("groups?"):
                    return [{"id": "wp1", "name": "WS P", "type": "Workspace"}]
                if ep == "groups/wp1/datasets":
                    return [{"id": "ds-p", "name": "Preserved", "isRefreshable": True}]
                return []
            def get_dataset_dataflow_links(self, _ws):
                return []
            def get_fabric_workspace_items(self, _ws):
                return []

        WorkspaceScanner(_InvClient(), s_pres, log_fn=lambda _m: None).scan_inventory(workspace_ids=["wp1"])
        m_p_after = s_pres.load()["models"]["ds-p"]
        assert m_p_after["refresh_history"][0]["duration_sec"] == 12.0
        assert m_p_after["refresh_schedule"]["times"] == ["07:00"]
        assert m_p_after["refresh_access"] == "ok"
        assert m_p_after["vpax"]["total_size_mb"] == 4.2
        print("  [v1.3] local *.Dataflow import, attach-vpax CLI, and rescan v1.3 key preservation: OK")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _fb_pad4(buf: bytearray) -> None:
    while len(buf) % 4:
        buf.append(0)


def _fb_pad8(buf: bytearray) -> None:
    while len(buf) % 8:
        buf.append(0)


class _MiniFbBuilder:
    """Standard right-to-left FlatBuffers writer for purely synthetic Apache Arrow IPC test streams."""

    def __init__(self) -> None:
        self._chunks: list[bytes] = []
        self._size = 0

    def _pad_for(self, data_len: int, align: int) -> None:
        rem = (self._size + data_len) % align
        if rem:
            pad = align - rem
            self._chunks.append(b"\x00" * pad)
            self._size += pad

    def _place(self, data: bytes, align: int = 1) -> int:
        self._pad_for(len(data), align)
        self._chunks.append(data)
        self._size += len(data)
        return self._size  # distance from end of final buffer

    def write_string(self, s: str) -> int:
        raw = s.encode("utf-8")
        payload = struct.pack("<I", len(raw)) + raw + b"\x00"
        return self._place(payload, align=4)

    def write_uoffset_vec(self, targets: list[int]) -> int:
        total_len = 4 + 4 * len(targets)
        self._pad_for(total_len, 4)
        vec_from_end = self._size + total_len
        out = bytearray(struct.pack("<I", len(targets)))
        for k, t_from_end in enumerate(targets):
            elem_from_end = vec_from_end - (4 + 4 * k)
            out.extend(struct.pack("<I", elem_from_end - t_from_end))
        return self._place(bytes(out), align=4)

    def write_struct_vec(self, struct_bytes: list[bytes], align: int = 8) -> int:
        body = b"".join(struct_bytes)
        # In FlatBuffers struct vector: [4-byte count][structs...] where structs start at vector_start + 4
        # Pad after vector if needed; elements sit immediately at r + 4 (matches _FbTable.vec)
        payload = struct.pack("<I", len(struct_bytes)) + body
        return self._place(payload, align=4)

    def write_table(self, fields: list[tuple[int, str, Any]]) -> int:
        """
        Write a FlatBuffers table given [(field_idx, kind, value), ...].
        kind is 'ref' (target from_end), 'b', 'h', 'i', 'q', '?'
        """
        max_idx = max((idx for idx, _, _ in fields), default=-1)
        n_slots = max_idx + 1
        # Lay out table slots left-to-right starting at offset 4 (after 4-byte vtable soffset)
        slot_offsets = [0] * n_slots
        tbuf = bytearray(4)
        ref_patches: list[tuple[int, int]] = []
        for idx, kind, val in sorted(fields, key=lambda x: x[0]):
            if val is None:
                continue
            if kind == "ref":
                while len(tbuf) % 4:
                    tbuf.append(0)
                slot_offsets[idx] = len(tbuf)
                ref_patches.append((len(tbuf), int(val)))
                tbuf.extend(b"\x00\x00\x00\x00")
            else:
                sz = struct.calcsize("<" + kind)
                while len(tbuf) % sz:
                    tbuf.append(0)
                slot_offsets[idx] = len(tbuf)
                tbuf.extend(struct.pack("<" + kind, val))
        obj_size = len(tbuf)
        # Place vtable first (closer to end of buffer), then table before it so vtable is at higher address
        vlen = 4 + 2 * n_slots
        vt_bytes = bytearray(struct.pack("<HH", vlen, obj_size))
        for off in slot_offsets:
            vt_bytes.extend(struct.pack("<H", off))
        vtable_from_end = self._place(bytes(vt_bytes), align=2)

        self._pad_for(len(tbuf), 8)
        table_from_end = self._size + len(tbuf)
        # soffset = table_pos - vtable_pos = (N - table_from_end) - (N - vtable_from_end) = vtable_from_end - table_from_end
        struct.pack_into("<i", tbuf, 0, vtable_from_end - table_from_end)
        for local_off, target_from_end in ref_patches:
            ref_from_end = table_from_end - local_off
            struct.pack_into("<I", tbuf, local_off, ref_from_end - target_from_end)
        return self._place(bytes(tbuf), align=8)

    def finish(self, root_from_end: int) -> bytes:
        self._pad_for(4, 8)
        root_field_from_end = self._size + 4
        self._place(struct.pack("<I", root_field_from_end - root_from_end), align=4)
        return b"".join(reversed(self._chunks))


def _encode_lz4_frame_simple(raw: bytes, use_match: bool = False) -> bytes:
    """Encode bytes into a valid LZ4 Frame (magic 0x184D2204) with literal or match-compressed block."""
    hdr = bytearray(b"\x04\x22\x4d\x18\x60\x40\x00")
    if use_match and len(raw) >= 16:
        # Encode raw + raw repeat via match if desired, or build compressed sequence with a literal run + match
        # Specifically: emit first half as literals, second half if identical as match; else emit literal block
        half = len(raw) // 2
        if half >= 4 and raw[:half] == raw[half : 2 * half] and len(raw) == 2 * half:
            blk = bytearray()
            lit_len = half
            match_len = half - 4
            tok_l = min(15, lit_len)
            tok_m = min(15, match_len)
            blk.append((tok_l << 4) | tok_m)
            if lit_len >= 15:
                rem = lit_len - 15
                while rem >= 255:
                    blk.append(255)
                    rem -= 255
                blk.append(rem)
            blk.extend(raw[:half])
            blk.extend(struct.pack("<H", half))
            if match_len >= 15:
                rem = match_len - 15
                while rem >= 255:
                    blk.append(255)
                    rem -= 255
                blk.append(rem)
            hdr.extend(struct.pack("<I", len(blk)))
            hdr.extend(blk)
            hdr.extend(struct.pack("<I", 0))
            return bytes(hdr)
    # Uncompressed LZ4 block (high bit set)
    hdr.extend(struct.pack("<I", 0x80000000 | len(raw)))
    hdr.extend(raw)
    hdr.extend(struct.pack("<I", 0))
    return bytes(hdr)


def _wrap_arrow_message(md: bytes, body: bytes = b"") -> bytes:
    pad_md = (8 - (len(md) % 8)) % 8
    md_p = md + (b"\x00" * pad_md)
    pad_body = (8 - (len(body) % 8)) % 8
    body_p = body + (b"\x00" * pad_body)
    return struct.pack("<II", 0xFFFFFFFF, len(md_p)) + md_p + body_p


def _build_synthetic_arrow_stream(
    col_specs: list[tuple[str, str, bool]],
    rows: list[list[Any]],
    *,
    metadata: dict[str, str] | None = None,
    compress_lz4: bool = False,
    bad_codec: int | None = None,
    bad_type_id: int | None = None,
) -> bytes:
    """
    Build a purely synthetic Apache Arrow IPC stream for testing.
    col_specs: [(name, kind, dict_encoded)] where kind is 'utf8' or 'int64'.
    """
    # 1. Schema message (header_type=1)
    fb = _MiniFbBuilder()
    field_offsets: list[int] = []
    dict_tables: dict[int, list[str]] = {}
    for idx, (cname, ckind, is_dict) in enumerate(col_specs):
        nm_off = fb.write_string(cname)
        if bad_type_id is not None and idx == 0:
            ty_id = bad_type_id
            ty_off = fb.write_table([])
            dict_off = None
        elif ckind == "utf8":
            ty_id = 5
            ty_off = fb.write_table([])
            if is_dict:
                uniq: list[str] = []
                for r in rows:
                    v = r[idx]
                    if v is not None and v not in uniq:
                        uniq.append(str(v))
                dict_tables[idx] = uniq
                idx_ty_off = fb.write_table([(0, "i", 32), (1, "?", True)])
                dict_off = fb.write_table([(0, "q", idx), (1, "ref", idx_ty_off)])
            else:
                dict_off = None
        else:
            ty_id = 2
            ty_off = fb.write_table([(0, "i", 64), (1, "?", True)])
            dict_off = None
        f_fields: list[tuple[int, str, Any]] = [
            (0, "ref", nm_off),
            (1, "?", True),
            (2, "b", ty_id),
            (3, "ref", ty_off),
        ]
        if dict_off is not None:
            f_fields.append((4, "ref", dict_off))
        field_offsets.append(fb.write_table(f_fields))
    fields_vec = fb.write_uoffset_vec(field_offsets)
    kv_vec = None
    if metadata:
        kv_offs = []
        for k, v in metadata.items():
            ko = fb.write_string(k)
            vo = fb.write_string(v)
            kv_offs.append(fb.write_table([(0, "ref", ko), (1, "ref", vo)]))
        kv_vec = fb.write_uoffset_vec(kv_offs)
    schema_fields: list[tuple[int, str, Any]] = [(1, "ref", fields_vec)]
    if kv_vec is not None:
        schema_fields.append((2, "ref", kv_vec))
    schema_off = fb.write_table(schema_fields)
    msg_off = fb.write_table([(0, "h", 4), (1, "b", 1), (2, "ref", schema_off), (3, "q", 0)])
    out = bytearray(_wrap_arrow_message(fb.finish(msg_off)))

    def _pack_buffers(raw_bufs: list[bytes], use_comp: bool, codec_id: int) -> tuple[bytes, list[tuple[int, int]]]:
        body = bytearray()
        slices: list[tuple[int, int]] = []
        for b in raw_bufs:
            while len(body) % 8:
                body.append(0)
            off = len(body)
            if use_comp and len(b) > 0:
                comp_b = _encode_lz4_frame_simple(b)
                chunk = struct.pack("<q", len(b)) + comp_b
            else:
                chunk = b
            body.extend(chunk)
            slices.append((off, len(chunk)))
        while len(body) % 8:
            body.append(0)
        return bytes(body), slices

    def _make_utf8_bufs(vals: list[str | None]) -> list[bytes]:
        # Validity bitmap (empty = all valid when no nulls)
        has_null = any(v is None for v in vals)
        vbuf = bytearray((len(vals) + 7) // 8) if has_null else b""
        offs = [0]
        data = bytearray()
        for i, v in enumerate(vals):
            if v is not None:
                if has_null:
                    vbuf[i >> 3] |= 1 << (i & 7)
                enc = v.encode("utf-8")
                data.extend(enc)
                offs.append(len(data))
            else:
                offs.append(len(data))
        return [bytes(vbuf), struct.pack(f"<{len(offs)}i", *offs), bytes(data)]

    def _make_int_bufs(vals: list[int | None], fmt: str = "q") -> list[bytes]:
        has_null = any(v is None for v in vals)
        vbuf = bytearray((len(vals) + 7) // 8) if has_null else b""
        packed = bytearray()
        for i, v in enumerate(vals):
            if v is not None:
                if has_null:
                    vbuf[i >> 3] |= 1 << (i & 7)
                packed.extend(struct.pack("<" + fmt, int(v)))
            else:
                packed.extend(struct.pack("<" + fmt, 0))
        return [bytes(vbuf), bytes(packed)]

    # 2. DictionaryBatches (header_type=2)
    for d_id, uniq_vals in dict_tables.items():
        raw_bufs = _make_utf8_bufs(uniq_vals)
        body, slices = _pack_buffers(raw_bufs, compress_lz4, bad_codec if bad_codec is not None else 0)
        dfb = _MiniFbBuilder()
        b_vec = dfb.write_struct_vec([struct.pack("<qq", o, l) for o, l in slices], align=8)
        rb_fields: list[tuple[int, str, Any]] = [(0, "q", len(uniq_vals)), (2, "ref", b_vec)]
        if compress_lz4 or bad_codec is not None:
            comp_off = dfb.write_table([(0, "b", bad_codec if bad_codec is not None else 0), (1, "b", 0)])
            rb_fields.append((3, "ref", comp_off))
        rb_off = dfb.write_table(rb_fields)
        db_off = dfb.write_table([(0, "q", d_id), (1, "ref", rb_off), (2, "?", False)])
        dmsg = dfb.write_table([(0, "h", 4), (1, "b", 2), (2, "ref", db_off), (3, "q", len(body))])
        out.extend(_wrap_arrow_message(dfb.finish(dmsg), body))

    # 3. RecordBatch (header_type=3)
    if rows:
        raw_bufs = []
        for idx, (_cname, ckind, is_dict) in enumerate(col_specs):
            col_vals = [r[idx] for r in rows]
            if ckind == "utf8" and is_dict:
                uniq = dict_tables[idx]
                code_vals = [uniq.index(str(v)) if v is not None else None for v in col_vals]
                raw_bufs.extend(_make_int_bufs(code_vals, fmt="i"))
            elif ckind == "utf8":
                raw_bufs.extend(_make_utf8_bufs([str(v) if v is not None else None for v in col_vals]))
            else:
                raw_bufs.extend(_make_int_bufs(col_vals, fmt="q"))
        use_c = compress_lz4 or (bad_codec is not None)
        body, slices = _pack_buffers(raw_bufs, use_c, bad_codec if bad_codec is not None else 0)
        rfb = _MiniFbBuilder()
        b_vec = rfb.write_struct_vec([struct.pack("<qq", o, l) for o, l in slices], align=8)
        rb_fields = [(0, "q", len(rows)), (2, "ref", b_vec)]
        if use_c:
            comp_off = rfb.write_table([(0, "b", bad_codec if bad_codec is not None else 0), (1, "b", 0)])
            rb_fields.append((3, "ref", comp_off))
        rb_off = rfb.write_table(rb_fields)
        rmsg = rfb.write_table([(0, "h", 4), (1, "b", 3), (2, "ref", rb_off), (3, "q", len(body))])
        out.extend(_wrap_arrow_message(rfb.finish(rmsg), body))

    # EOS marker
    out.extend(struct.pack("<II", 0xFFFFFFFF, 0))
    return bytes(out)


def test_v13_step_b_arrow_service_size_and_ui_contracts():
    """Verify Step A 3 corrections + Step B1 UI/Studio refresh + Step B2 pure-stdlib Arrow & service model size."""
    import struct as _struct

    # Ensure struct is available in helper module scope
    globals()["struct"] = _struct

    from pbi_catalog.api import (
        _ALLOWED_DAX_INFO_QUERIES,
        PowerBiReadOnlyClient,
    )
    from pbi_catalog.arrow_ipc import (
        ArrowIpcError,
        build_service_size_metrics,
        decompress_lz4_frame,
        read_arrow_ipc_stream,
    )
    from pbi_catalog.cli import _run_cli
    from pbi_catalog.portal import PORTAL_COMMON_JS, generate_portal
    from pbi_catalog.scanner import WorkspaceScanner
    from pbi_catalog.store import CatalogStore
    from pbi_catalog.web_ui import STUDIO_HTML, StudioState

    # 1. Pure-stdlib LZ4 match decompression + Arrow IPC stream (uncompressed + LZ4 + dictionary + bracketed columns)
    repeated = b"SalesFactColumn!" * 2
    lz4_match = _encode_lz4_frame_simple(repeated, use_match=True)
    assert decompress_lz4_frame(lz4_match) == repeated

    cols_stream = _build_synthetic_arrow_stream(
        [
            ("[TABLE_ID]", "utf8", True),
            ("[COLUMN_ID]", "utf8", True),
            ("[DICTIONARY_SIZE]", "int64", False),
        ],
        [
            ["FactSales", "OrderKey", 1048576],
            ["FactSales", "Amount", 524288],
            ["FactSales", "UnusedNote", 2097152],
            ["DimCustomer", "CustomerKey", 262144],
            ["H$FactSales$Date", "RowNumber", 131072],
            ["U$FactSales$OrderKey", "UserHier", 65536],
            ["R$1234", "RelIdx", 65536],
        ],
        compress_lz4=True,
    )
    segs_stream = _build_synthetic_arrow_stream(
        [
            ("[TABLE_ID]", "utf8", True),
            ("[COLUMN_ID]", "utf8", True),
            ("[USED_SIZE]", "int64", False),
            ("[RECORDS_COUNT]", "int64", False),
        ],
        [
            ["FactSales", "OrderKey", 1048576, 50000],
            ["FactSales", "OrderKey", 1048576, 50000],
            ["FactSales", "Amount", 1572864, 50000],
            ["FactSales", "Amount", 1572864, 50000],
            ["FactSales", "UnusedNote", 1048576, 100000],
            ["DimCustomer", "CustomerKey", 262144, 2500],
            ["H$FactSales$Date", "RowNumber", 131072, 100000],
            ["U$FactSales$OrderKey", "UserHier", 65536, 100000],
            ["R$1234", "RelIdx", 65536, 100000],
        ],
        compress_lz4=True,
    )

    t_cols = read_arrow_ipc_stream(cols_stream)
    t_segs = read_arrow_ipc_stream(segs_stream)
    assert len(t_cols) == 1 and not t_cols[0].is_error and len(t_cols[0].rows) == 7
    assert len(t_segs) == 1 and not t_segs[0].is_error and len(t_segs[0].rows) == 9

    svc_metrics = build_service_size_metrics(
        t_cols[0].rows,
        t_segs[0].rows,
        measured_at="2026-12-30T12:00:00Z",
    )
    assert svc_metrics["source"] == "service"
    assert svc_metrics["source_label"] == "Model size (Power BI Service)"
    assert svc_metrics["imported_at"] == "2026-12-30T12:00:00Z"
    assert svc_metrics["model"]["ri_violations_count"] is None
    # H$, U$, R$ excluded from user tables/columns, included in model total
    assert "FactSales" in svc_metrics["tables"] and "DimCustomer" in svc_metrics["tables"]
    assert not any(k.startswith(("H$", "U$", "R$")) for k in svc_metrics["tables"])
    assert not any(k.startswith(("H$", "U$", "R$")) for k in svc_metrics["columns"])
    # Column size = DICTIONARY_SIZE + sum(USED_SIZE)
    ord_col = svc_metrics["columns"]["FactSales[OrderKey]"]
    assert ord_col["dictionary_size_bytes"] == 1048576
    assert ord_col["data_size_bytes"] == 2097152
    assert ord_col["total_size_bytes"] == 3145728
    assert ord_col["cardinality"] is None  # NEVER 0!
    assert svc_metrics["tables"]["FactSales"]["row_count"] == 100000
    # Model total includes internal H$/U$/R$ (524288 bytes) + user cols
    user_sum = sum(c["total_size_bytes"] for c in svc_metrics["columns"].values())
    internal_sum = (131072 + 131072) + (65536 + 65536) + (65536 + 65536)
    assert svc_metrics["model"]["total_size_bytes"] == user_sum + internal_sum

    # 2. Arrow error handling: IsError metadata on HTTP 200, bad codec, bad type, oversized cap
    err_stream = _build_synthetic_arrow_stream(
        [("[Message]", "utf8", False)],
        [["Dataset is not on a supported capacity"]],
        metadata={"IsError": "true", "ErrorMessage": "Model size query rejected by service"},
    )
    t_err = read_arrow_ipc_stream(err_stream)
    assert t_err[0].is_error is True
    assert "rejected by service" in t_err[0].error_message

    bad_codec_stream = _build_synthetic_arrow_stream(
        [("[X]", "int64", False)], [[1]], bad_codec=1
    )
    try:
        read_arrow_ipc_stream(bad_codec_stream)
        raise AssertionError("Unsupported codec 1 must raise ArrowIpcError")
    except ArrowIpcError:
        pass

    bad_type_stream = _build_synthetic_arrow_stream(
        [("[X]", "int64", False)], [[1]], bad_type_id=99
    )
    try:
        read_arrow_ipc_stream(bad_type_stream)
        raise AssertionError("Unsupported type 99 must raise ArrowIpcError")
    except ArrowIpcError:
        pass

    try:
        read_arrow_ipc_stream(cols_stream, max_stream_bytes=16)
        raise AssertionError("Oversized stream must raise ArrowIpcError")
    except ArrowIpcError:
        pass

    # 3. _assert_readonly allowlist: ONLY the 2 exact INFO.STORAGETABLE* queries on executeDaxQueries
    class _DummyAuth:
        def get_token(self, **_kw):
            return "fake-token"

    real_c = PowerBiReadOnlyClient(_DummyAuth())
    exec_url = "https://api.powerbi.com/v1.0/myorg/groups/ws-1/datasets/ds-1/executeDaxQueries"
    for q_text in _ALLOWED_DAX_INFO_QUERIES.values():
        real_c._assert_readonly("POST", exec_url, {"query": q_text})
    for bad_call in [
        ("POST", exec_url, {"query": "EVALUATE FactSales"}),
        ("POST", exec_url, {"query": "EVALUATE INFO.STORAGETABLECOLUMNS()", "extra": 1}),
        ("POST", exec_url, None),
        ("POST", "https://api.powerbi.com/v1.0/myorg/groups/ws-1/datasets/ds-1/executeQueries", {"query": "EVALUATE INFO.STORAGETABLECOLUMNS()"}),
        ("POST", "https://api.powerbi.com/v1.0/myorg/groups/ws-1/datasets/ds-1/refreshes", {"notifyOption": "NoNotification"}),
    ]:
        try:
            real_c._assert_readonly(*bad_call)
            raise AssertionError(f"_assert_readonly must block {bad_call}")
        except PermissionError:
            pass

    # Test real PowerBiReadOnlyClient.execute_dax_info_query with HTTP 200 Arrow IsError
    real_c.request_bytes = lambda _m, _u, **_kw: (200, {"content-type": "application/octet-stream"}, err_stream)  # type: ignore[method-assign]
    st_err, rows_err, msg_err = real_c.execute_dax_info_query("ws-1", "ds-1", "columns")
    assert st_err == 200 and rows_err == [] and "rejected by service" in msg_err

    # 4. scan_service_model_sizes precedence (vpax > service > pbix_storage) & per-model fault isolation
    tmp = Path(tempfile.mkdtemp(prefix="pbidoc_v13_step_b_"))
    try:
        store = CatalogStore(tmp / "cat")
        st = store.load()
        st["workspaces"] = {
            "ws-prod": {"id": "ws-prod", "name": "Finance PROD", "is_dedicated": True, "capacity_sku": "F64"},
            "ws-dev": {"id": "ws-dev", "name": "Sandbox DEV", "is_dedicated": False, "capacity_sku": "Pro"},
        }
        st["models"] = {
            "ds-vpax": {
                "id": "ds-vpax",
                "name": "Manual Vpax Model",
                "workspace_id": "ws-prod",
                "workspace": "Finance PROD",
                "definition_status": "ok",
            },
            "ds-fail": {
                "id": "ds-fail",
                "name": "Restricted Model",
                "workspace_id": "ws-dev",
                "workspace": "Sandbox DEV",
                "definition_status": "ok",
            },
            "ds-svc": {
                "id": "ds-svc",
                "name": "Service Sized Model",
                "workspace_id": "ws-prod",
                "workspace": "Finance PROD",
                "definition_status": "ok",
            },
        }
        store.save(st)
        store.write_vpax_metrics(
            "ds-vpax",
            {"source": "vpax", "source_label": "VertiPaq Analyzer (.vpax)", "model": {"total_size_mb": 99.0}},
        )
        store.write_vpax_metrics(
            "ds-svc",
            {"source": "pbix_storage", "source_label": "Estimated from .pbix storage", "model": {"total_size_mb": 1.2}},
        )

        class _SvcSizeClient:
            def __init__(self) -> None:
                self.calls: list[tuple[str, str]] = []

            def execute_dax_info_query(self, _ws_id: str, ds_id: str, query_kind: str) -> tuple[int, list[dict], str]:
                self.calls.append((ds_id, query_kind))
                if ds_id == "ds-fail":
                    return 403, [], "HTTP 403 (insufficient permissions)"
                if query_kind == "columns":
                    return 200, t_cols[0].rows, ""
                return 200, t_segs[0].rows, ""

        sc_client = _SvcSizeClient()
        scanner = WorkspaceScanner(sc_client, store, log_fn=lambda _m: None)
        scanner.scan_service_model_sizes(pace_requests=False)
        st_after = store.load()
        assert store.read_vpax_metrics("ds-vpax")["source"] == "vpax"
        assert not any(ds == "ds-vpax" for ds, _ in sc_client.calls), "Manual .vpax must skip service size query"
        assert st_after["models"]["ds-fail"]["model_size_status"] == "unavailable"
        assert "403" in st_after["models"]["ds-fail"]["model_size_error"]
        assert store.read_vpax_metrics("ds-svc")["source"] == "service"
        assert st_after["models"]["ds-svc"]["vpax"]["source"] == "service"
        assert st_after["models"]["ds-svc"]["model_size_status"] == "ok"

        # CLI --model-size flag
        import contextlib
        import io as _io

        help_buf = _io.StringIO()
        try:
            with contextlib.redirect_stdout(help_buf):
                _run_cli(["scan", "--help"])
        except SystemExit as se:
            assert se.code == 0
        assert "--model-size" in help_buf.getvalue()

        # 5. Portal UI: 3 Step A corrections + Step B1/B2 rendering (Advice, crit_findings[:3], service/pbix/unavailable, refresh 9/10/403)
        store_ui = CatalogStore(tmp / "cat_ui")
        tmdl_ok = {
            "definition/tables/FactSales.tmdl": (
                "table FactSales\n"
                "\tcolumn OrderKey\n\t\tdataType: int64\n\t\tsourceColumn: OrderKey\n"
                "\tcolumn Amount\n\t\tdataType: double\n\t\tsourceColumn: Amount\n"
                "\tcolumn UnusedNote\n\t\tdataType: string\n\t\tsourceColumn: UnusedNote\n"
                "\tmeasure 'Gross Margin' = SUM(FactSales[Amount]) / 100\n"
                "\tpartition FactSales = m\n\t\tmode: import\n\t\tsource =\n\t\t\tlet\n\t\t\t\tSource = Sql.Database(\"dev-sql\", \"Fin\")\n\t\t\tin Source\n"
            ),
            "definition/tables/DimCustomer.tmdl": (
                "table DimCustomer\n"
                "\tcolumn CustomerKey\n\t\tdataType: int64\n\t\tsourceColumn: CustomerKey\n"
                "\tpartition DimCustomer = m\n\t\tmode: import\n\t\tsource =\n\t\t\tlet\n\t\t\t\tSource = Sql.Database(\"prod-sql\", \"Fin\")\n\t\t\tin Source\n"
            ),
            "definition/relationships.tmdl": (
                "relationship r1\n\tfromColumn: FactSales.OrderKey\n\ttoColumn: DimCustomer.CustomerKey\n"
            ),
        }
        store_ui.write_tmdl_bundle("Alpha Finance", "ds-prod", tmdl_ok)
        store_ui.write_tmdl_bundle("Beta Sandbox", "ds-dev", tmdl_ok)
        store_ui.write_tmdl_bundle("Local Pbix Estimate", "ds-pbix", tmdl_ok)
        store_ui.write_report_layout(
            "rep-brk",
            {
                "layout_version": 3,
                "pages": [
                    {
                        "name": "Overview",
                        "visuals": [
                            {"id": "v1", "type": "card", "title": "Revenue", "fields": [{"entity": "FactSales", "property": "DeletedCol", "kind": "column"}]},
                        ],
                    }
                ],
            },
        )
        store_ui.write_vpax_metrics("ds-prod", svc_metrics)
        store_ui.write_vpax_metrics(
            "ds-pbix",
            {
                "source": "pbix_storage",
                "source_label": "Estimated from .pbix storage",
                "is_ram": False,
                "model": {"total_size_bytes": 5242880, "total_size_mb": 5.0},
                "tables": {"FactSales": {"total_size_bytes": 5242880, "total_size_mb": 5.0, "pct_of_model": 100.0}},
                "columns": {},
            },
        )

        # Build 10 completed runs vs 9 completed runs
        runs_10 = [
            {
                "status": "Completed",
                "refresh_type": "Scheduled",
                "start_time": f"2026-12-{10 + i:02d}T06:00:00Z",
                "end_time": f"2026-12-{10 + i:02d}T06:02:00Z",
                "duration_sec": 120.0 + i * 10.0,
            }
            for i in range(10)
        ]
        runs_9 = runs_10[:9]
        ui_state = store_ui.load()
        ui_state["workspaces"] = {
            "ws-a": {"id": "ws-a", "name": "Alpha PROD", "capacity_sku": "F64"},
            "ws-b": {"id": "ws-b", "name": "Beta DEV", "capacity_sku": "Pro"},
        }
        ui_state["models"] = {
            "ds-prod": {
                "id": "ds-prod",
                "name": "Alpha Finance",
                "workspace_id": "ws-a",
                "workspace": "Alpha PROD",
                "definition_status": "ok",
                "vpax": svc_metrics,
                "model_size_status": "ok",
                "refresh_access": "ok",
                "refresh_history": runs_10,
                "refresh_schedule": {"enabled": True, "times": ["06:00"], "days": ["Monday"], "localTimeZoneId": "UTC"},
                # Create 4+ criticals by having failed last refresh + broken report + missing dataflow + multiple issues
                "last_refresh": {"status": "Failed", "endTime": "2026-12-20T06:05:00Z", "error": "Gateway timeout"},
                "datasources": [
                    {"datasourceType": "File", "connectionDetails": {"path": "C:\\Users\\demo\\local.xlsx"}},
                ],
                "roles_present": True,
            },
            "ds-dev": {
                "id": "ds-dev",
                "name": "Beta Sandbox",
                "workspace_id": "ws-b",
                "workspace": "Beta DEV",
                "definition_status": "ok",
                "model_size_status": "unavailable",
                "model_size_error": "HTTP 403: Dataset execute permission required",
                "refresh_access": "role_restricted",
                "refresh_history": [],
            },
            "ds-pbix": {
                "id": "ds-pbix",
                "name": "Local Pbix Estimate",
                "workspace_id": "ws-b",
                "workspace": "Beta DEV",
                "definition_status": "ok",
                "target_storage_mode": "Local .pbix",
                "vpax": {
                    "source": "pbix_storage",
                    "source_label": "Estimated from .pbix storage",
                    "is_ram": False,
                    "model": {"total_size_bytes": 5242880, "total_size_mb": 5.0},
                    "tables": {"FactSales": {"total_size_bytes": 5242880, "total_size_mb": 5.0, "pct_of_model": 100.0}},
                    "columns": {},
                },
                "refresh_access": "ok",
                "refresh_history": runs_9,
            },
        }
        ui_state["reports"] = {
            "rep-brk": {
                "id": "rep-brk",
                "name": "Executive Broken Visual Report",
                "workspace_id": "ws-a",
                "workspace": "Alpha PROD",
                "dataset_id": "ds-prod",
                "layout": {
                    "layout_version": 3,
                    "pages": [
                        {
                            "name": "Overview",
                            "visuals": [
                                {"id": "v1", "type": "card", "title": "Revenue", "fields": [{"table": "FactSales", "column": "DeletedCol"}]},
                            ],
                        }
                    ],
                },
            }
        }
        ui_state["dataflows"] = {
            "df-miss": {
                "id": "df-miss",
                "name": "Missing Staging DF",
                "workspace_id": "ws-a",
                "workspace": "Alpha PROD",
                "definition_status": "missing:404",
                "entities": [],
            }
        }
        ui_state["dataset_dataflow_links"] = {"ds-prod": [{"dataflow_id": "df-miss"}]}
        ui_state["workspace_users"] = {
            "ws-a": [{"displayName": "Admin User", "groupUserAccessRight": "Admin", "principalType": "User"}]
        }
        store_ui.save(ui_state)

        idx_path = generate_portal(store_ui)
        idx_html = idx_path.read_text(encoding="utf-8")
        assert 'data-health-chip="info"' in idx_html, "Index must expose separate Advice filter chip"
        assert 'data-cat-label="' in idx_html, "Governance category chips must carry data-cat-label for scoped counting"
        assert "rowMatchesHealthWs" in idx_html, "Governance filter must compute workspace-scoped chip counts"
        assert "\u2014" not in idx_html, "Zero em-dashes in index HTML"

        # Check Alpha Finance model page (service size + 10 runs p95 + Advice collapsed + crit_findings X-Ray first + Show all N critical)
        model_files = {p.name: p for p in (idx_path.parent / "models").glob("*.html")}
        m_prod_path = next(p for nm, p in model_files.items() if "alpha-finance" in nm)
        m_dev_path = next(p for nm, p in model_files.items() if "beta-sandbox" in nm)
        m_pbix_path = next(p for nm, p in model_files.items() if "local-pbix" in nm)
        m_prod_html = m_prod_path.read_text(encoding="utf-8")
        assert "Model size (Power BI Service)" in m_prod_html
        assert "2026-12-30 12:00:00 UTC" in m_prod_html
        sec_tables_chunk = m_prod_html[m_prod_html.index('id="sec-tables"') : m_prod_html.index('id="sec-dax"')]
        assert '<th class="col-size">Size</th><th class="col-share">Share of model</th>' in sec_tables_chunk
        assert "<th>Cardinality</th>" not in sec_tables_chunk, "Service size must omit Cardinality column in #sec-tables (never show 0)"
        assert 'id="modelAdviceAccordion"' in m_prod_html and '<details class="section-accordion" id="modelAdviceAccordion"' in m_prod_html
        assert "Across 10 completed runs" in m_prod_html
        assert "up to " in m_prod_html, "Import model with service size + layouts must show 'up to X MB' RAM savings"
        # X-Ray broken-visual finding must appear inside overview-critical-box and come first
        ov_start = m_prod_html.index('class="overview-critical-box"')
        ov_end = m_prod_html.index('class="kpi-grid"', ov_start)
        ov_chunk = m_prod_html[ov_start:ov_end]
        assert "Inspect broken visual" in ov_chunk
        assert "broken" in ov_chunk.split("overview-critical-item")[1].lower()
        assert "\u2014" not in m_prod_html

        # Check Beta Sandbox model page (unavailable size + 403 refresh)
        m_dev_html = m_dev_path.read_text(encoding="utf-8")
        assert "Model size not available" in m_dev_html
        assert "HTTP 403: Dataset execute permission required" in m_dev_html
        assert "Not available with your role" in m_dev_html

        # Check Local Pbix model page (pbix_storage label + 9 runs p95 hidden + zero RAM savings)
        m_pbix_html = m_pbix_path.read_text(encoding="utf-8")
        assert "Estimated from .pbix storage" in m_pbix_html
        assert "Shown after 10+ completed runs" in m_pbix_html
        assert "up to " not in m_pbix_html

        # Correction 2: Explicit 4-critical-findings test (4th finding has X-Ray target -> must sort 1st + render "Show all 4 critical findings")
        from pbi_catalog.analyzer import analyze_model
        from pbi_catalog.portal import render_model_html

        a_four = analyze_model(
            store_ui.load()["models"]["ds-prod"],
            store_ui.read_tmdl_bundle("Alpha Finance", "ds-prod"),
        )
        a_four["findings"] = [
            {"severity": "bad", "category": "refresh", "title": "Critical One (No X-Ray)", "detail": "Refresh error 1"},
            {"severity": "bad", "category": "source", "title": "Critical Two (No X-Ray)", "detail": "Local file 2"},
            {"severity": "bad", "category": "dataflow", "title": "Critical Three (No X-Ray)", "detail": "Missing DF 3"},
            {
                "severity": "bad",
                "category": "broken_refs",
                "title": "Critical Four Broken Visual (X-Ray Target)",
                "detail": "Broken visual in report",
                "report_targets": [
                    {"report_id": "rep-brk", "report_name": "Executive Broken Visual Report", "broken_visuals": 1, "broken_other": 0}
                ],
            },
        ]
        html_four = render_model_html(a_four, "alpha-prod-alpha-finance")
        ov4_start = html_four.index('class="overview-critical-box"')
        ov4_end = html_four.index('class="kpi-grid"', ov4_start)
        ov4_chunk = html_four[ov4_start:ov4_end]
        assert "Critical Four Broken Visual (X-Ray Target)" in ov4_chunk.split("overview-critical-item")[1], (
            "Critical finding with X-Ray report_targets must sort FIRST in overview-critical-box"
        )
        assert "Inspect broken visual" in ov4_chunk
        assert "Show all 4 critical findings" in ov4_chunk

        # Correction 3: Scrollspy pin mechanism in PORTAL_COMMON_JS
        assert "pinActiveToc" in PORTAL_COMMON_JS and "pinnedSecId" in PORTAL_COMMON_JS

        # 6. Studio web_ui.py contracts (Refresh + Include model size unchecked by default + zero .vpax)
        assert 'id="chkModelSize"' in STUDIO_HTML
        assert 'id="chkModelSize" checked' not in STUDIO_HTML
        assert "vpax" not in STUDIO_HTML.lower()
        st_studio = StudioState(tmp / "studio_cat")
        st_studio.start_scan_progress(2, include_reports=True, include_dataflows=True, include_model_size=True)
        snap = st_studio.get_scan_progress_snapshot()
        stage_keys = [s["key"] for s in snap["stages"]]
        assert stage_keys == ["inventory", "models", "reports", "dataflows", "fabric", "refresh", "model_size", "portal"]
        st_studio.start_scan_progress(2, include_reports=True, include_dataflows=True, include_model_size=False)
        stage_keys_no_sz = [s["key"] for s in st_studio.get_scan_progress_snapshot()["stages"]]
        assert "model_size" not in stage_keys_no_sz and "refresh" in stage_keys_no_sz and "fabric" in stage_keys_no_sz

        # 7. Step B Corrections (1-4 + ArrowIpcError guard)
        # (a) Correction 2: Studio #chkAccess label only mentions user permissions, not refresh history
        chk_acc_pos = STUDIO_HTML.index('id="chkAccess"')
        chk_acc_snip = STUDIO_HTML[chk_acc_pos : chk_acc_pos + 260]
        assert "Include user permissions" in chk_acc_snip
        assert "refresh history" not in chk_acc_snip.lower()

        # (b) Correction 3: execute_dax_info_query() 401/403 mentions both causes + service error code
        err_403_json = b'{"error":{"code":"PowerBIEntityNotFoundOrTenantDisabled","message":"Forbidden"}}'
        real_c.request_bytes = lambda _m, _u, **_kw: (403, {"content-type": "application/json"}, err_403_json)  # type: ignore[method-assign]
        st403, rows403, msg403 = real_c.execute_dax_info_query("ws-1", "ds-1", "columns")
        assert st403 == 403 and rows403 == []
        assert "Dataset Execute Queries REST API" in msg403
        assert "Insufficient permissions" in msg403
        assert "PowerBIEntityNotFoundOrTenantDisabled" in msg403
        # Header fallback for error code
        real_c.request_bytes = lambda _m, _u, **_kw: (401, {"X-PowerBI-Error-Info": "ExecuteQueriesDisabled"}, b"")  # type: ignore[method-assign]
        st401, _, msg401 = real_c.execute_dax_info_query("ws-1", "ds-1", "columns")
        assert st401 == 401 and "ExecuteQueriesDisabled" in msg401 and "Dataset Execute Queries REST API" in msg401

        # (c) Correction 4: Model page #sec-overview shows Refresh status ONCE (status pill only, no top-right header badge)
        sec_ov_chunk = m_prod_html[m_prod_html.index('id="sec-overview"') : m_prod_html.index('id="sec-schema"')]
        assert sec_ov_chunk.count("Refresh:") == 1, f"Expected Refresh: once in #sec-overview, got {sec_ov_chunk.count('Refresh:')}"
        ov_hdr_chunk = sec_ov_chunk[: sec_ov_chunk.index('class="overview-status-row"')]
        assert "Refresh:" not in ov_hdr_chunk, "Refresh badge must not appear in #sec-overview top-right header"

        # (d) Small fix: read_arrow_ipc_stream() turns corrupted/out-of-range inputs into ArrowIpcError (never IndexError)
        # Build a valid dictionary batch then corrupt a dictionary index to 999
        corrupt_dict_stream = _build_synthetic_arrow_stream(
            [("[TABLE_ID]", "utf8", True)], [["OnlyTable"]], compress_lz4=False
        )
        # Patch dictionary index 0 (4-byte int32 near end before EOS) to 999
        patched_dict = bytearray(corrupt_dict_stream)
        patched_dict[-16:-12] = _struct.pack("<i", 999)
        for bad_blob in [
            bytes(patched_dict),
            b"\xff\xff\xff\xff\x08\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00",
            cols_stream[:-5],
            b"\xff\xff\xff\xff\x10\x00\x00\x00" + b"\x04\x00\x00\x00" + b"\x00" * 12,
        ]:
            try:
                read_arrow_ipc_stream(bad_blob)
                # Empty valid stream or error must not raise IndexError
            except ArrowIpcError:
                pass
            except IndexError as ie:
                raise AssertionError(f"read_arrow_ipc_stream leaked IndexError: {ie}") from ie

        # (e) Correction 1: Parallel 4-worker scan_service_model_sizes + intermediate saves + shared limiter + CapacityLimitExceeded stop
        import threading as _threading
        import time as _time
        from pbi_catalog.api import CapacityLimitExceededError

        store_par = CatalogStore(tmp / "cat_par")
        st_p = store_par.load()
        st_p["workspaces"] = {
            "ws-ded": {"id": "ws-ded", "name": "Dedicated WS", "is_dedicated": True, "capacity_sku": "F64"},
            "ws-pro": {"id": "ws-pro", "name": "Pro WS", "is_dedicated": False, "capacity_sku": "Pro"},
        }
        st_p["models"] = {
            f"ds-{i}": {
                "id": f"ds-{i}",
                "name": f"Model {i}",
                "workspace_id": "ws-ded",
                "workspace": "Dedicated WS",
                "definition_status": "ok",
            }
            for i in range(6)
        }
        store_par.save(st_p)

        active_now = 0
        peak_active = 0
        act_lock = _threading.Lock()
        save_calls = 0
        orig_save = store_par.save

        def _counting_save(s_obj):
            nonlocal save_calls
            save_calls += 1
            return orig_save(s_obj)

        store_par.save = _counting_save  # type: ignore[method-assign]

        class _ParClient:
            def execute_dax_info_query(self, _ws_id: str, _ds_id: str, query_kind: str):
                nonlocal active_now, peak_active
                with act_lock:
                    active_now += 1
                    peak_active = max(peak_active, active_now)
                _time.sleep(0.06)
                with act_lock:
                    active_now -= 1
                return (200, t_cols[0].rows, "") if query_kind == "columns" else (200, t_segs[0].rows, "")

        WorkspaceScanner(_ParClient(), store_par, log_fn=lambda _m: None).scan_service_model_sizes(
            pace_requests=False, max_workers=4, save_every=2
        )
        assert peak_active >= 2, f"Expected parallel workers active simultaneously, peak={peak_active}"
        assert save_calls >= 3, f"Expected intermediate state saves during scan, got {save_calls}"

        # Shared limiter check on Pro workspace (2 calls = 1 model -> >= 1.45s gap between call 1 & call 2)
        store_pro = CatalogStore(tmp / "cat_pro")
        sp_st = store_pro.load()
        sp_st["workspaces"] = {"ws-pro": {"id": "ws-pro", "name": "Pro WS", "is_dedicated": False, "capacity_sku": "Pro"}}
        sp_st["models"] = {"ds-pro": {"id": "ds-pro", "name": "Pro M", "workspace_id": "ws-pro", "workspace": "Pro WS", "definition_status": "ok"}}
        store_pro.save(sp_st)
        call_times: list[float] = []

        class _ProTimingClient:
            def execute_dax_info_query(self, _ws_id: str, _ds_id: str, query_kind: str):
                call_times.append(_time.monotonic())
                return (200, t_cols[0].rows, "") if query_kind == "columns" else (200, t_segs[0].rows, "")

        WorkspaceScanner(_ProTimingClient(), store_pro, log_fn=lambda _m: None).scan_service_model_sizes(
            pace_requests=True, max_workers=4
        )
        assert len(call_times) == 2 and (call_times[1] - call_times[0]) >= 1.40, (
            f"Pro limiter must enforce <=40/min (~1.5s gap), got {call_times[1] - call_times[0]:.3f}s"
        )

        # CapacityLimitExceeded stops all workers cleanly
        store_cap = CatalogStore(tmp / "cat_cap")
        sc_st = store_cap.load()
        sc_st["workspaces"] = {"ws-ded": {"id": "ws-ded", "name": "Dedicated WS", "is_dedicated": True, "capacity_sku": "F64"}}
        sc_st["models"] = {
            f"ds-c{i}": {"id": f"ds-c{i}", "name": f"Cap M{i}", "workspace_id": "ws-ded", "workspace": "Dedicated WS", "definition_status": "ok"}
            for i in range(8)
        }
        store_cap.save(sc_st)
        cap_calls = 0

        class _CapFailClient:
            def execute_dax_info_query(self, _ws_id: str, _ds_id: str, _query_kind: str):
                nonlocal cap_calls
                cap_calls += 1
                raise CapacityLimitExceededError("HTTP 429 CapacityLimitExceeded")

        WorkspaceScanner(_CapFailClient(), store_cap, log_fn=lambda _m: None).scan_service_model_sizes(
            pace_requests=False, max_workers=4
        )
        # At most initial batch of workers (<= 4) hit the endpoint before stop_event halts remaining queued tasks
        assert cap_calls <= 4, f"CapacityLimitExceeded must halt all workers early, got {cap_calls} calls"

        print("  [v1.3 Step B] Arrow IPC (LZ4/dict/IsError/caps), _assert_readonly, service size precedence, 4-worker parallel/limiter/429, 3 Step A + 4 Step B fixes, B1/B2 UI & Studio: OK")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_v13_step_c_cleanup_dialog_and_special_names():
    """Verify Step C unified cleanup dialog data, C# escaping, Hidden-page-only exclusion, and grey unavailable states."""
    import re as _re
    from pbi_catalog.analyzer import analyze_model
    from pbi_catalog.mcp_tools import generate_cleanup_csx
    from pbi_catalog.portal import PORTAL_COMMON_JS, generate_portal
    from pbi_catalog.store import CatalogStore

    tmp = Path(tempfile.mkdtemp(prefix="pbidoc_v13_step_c_"))
    try:
        store = CatalogStore(tmp / "cat_c")
        special_tbl = 'Sales "Q1" (Réel)\\2026'
        special_col = 'Cost "Net" (EUR)\\Tax'
        accent_col = "Café Ratio (é/è)"
        special_meas = 'Margin "Gross" (Réel)\\YTD'

        tmdl_special = {
            "definition/tables/Special.tmdl": (
                f"table '{special_tbl}'\n"
                "\tcolumn ActiveCol\n\t\tdataType: int64\n\t\tsourceColumn: ActiveCol\n"
                "\tcolumn HiddenOnlyCol\n\t\tdataType: string\n\t\tsourceColumn: HiddenOnlyCol\n"
                f"\tcolumn '{special_col}'\n\t\tdataType: double\n\t\tsourceColumn: CostNet\n"
                f"\tcolumn '{accent_col}'\n\t\tdataType: string\n\t\tsourceColumn: CafeRatio\n"
                "\tmeasure 'Used Measure' = SUM('" + special_tbl + "'[ActiveCol])\n\t\tformatString: #,0\n"
                "\tmeasure 'HiddenOnlyMeas' = COUNTROWS('" + special_tbl + "')\n\t\tformatString: #,0\n"
                f"\tmeasure '{special_meas}' = [Used Measure] * 2\n\t\tformatString: #,0\n"
                "\tpartition Special = m\n\t\tmode: import\n\t\tsource =\n\t\t\tlet\n\t\t\t\tSource = Sql.Database(\"demo\", \"DB\")\n\t\t\tin Source\n"
            ),
        }
        store.write_tmdl_bundle("Special Model", "ds-sp", tmdl_special)
        store.write_tmdl_bundle("NoLayout Model", "ds-nl", tmdl_special)
        store.write_vpax_metrics(
            "ds-sp",
            {
                "source": "service",
                "source_label": "Model size (Power BI Service)",
                "is_ram": True,
                "imported_at": "2026-12-30T14:00:00Z",
                "model": {"total_size_bytes": 10_485_760, "total_size_mb": 10.0, "ri_violations_count": None},
                "tables": {special_tbl: {"total_size_bytes": 10_485_760, "total_size_mb": 10.0, "pct_of_model": 100.0}},
                "columns": {
                    f"{special_tbl}[{special_col}]": {"table": special_tbl, "column": special_col, "total_size_bytes": 3_145_728, "cardinality": None},
                    f"{special_tbl}[{accent_col}]": {"table": special_tbl, "column": accent_col, "total_size_bytes": 2_097_152, "cardinality": None},
                },
            },
        )
        store.write_report_layout(
            "rep-sp",
            {
                "layout_version": 3,
                "pages": [
                    {
                        "name": "Main Page",
                        "hidden": False,
                        "page_type": "Default",
                        "visuals": [
                            {"id": "v1", "type": "card", "title": "Used", "fields": [{"entity": special_tbl, "property": "Used Measure", "kind": "measure"}]},
                        ],
                    },
                    {
                        "name": "Secret Draft",
                        "hidden": True,
                        "page_type": "Default",
                        "visuals": [
                            {
                                "id": "v2",
                                "type": "tableEx",
                                "title": "Hidden Only",
                                "fields": [
                                    {"entity": special_tbl, "property": "HiddenOnlyCol", "kind": "column"},
                                    {"entity": special_tbl, "property": "HiddenOnlyMeas", "kind": "measure"},
                                ],
                            },
                        ],
                    },
                ],
            },
        )
        st = store.load()
        st["workspaces"] = {"ws-c": {"id": "ws-c", "name": "Cleanup WS", "capacity_sku": "F64"}}
        st["models"] = {
            "ds-sp": {"id": "ds-sp", "name": "Special Model", "workspace_id": "ws-c", "workspace": "Cleanup WS", "definition_status": "ok"},
            "ds-nl": {"id": "ds-nl", "name": "NoLayout Model", "workspace_id": "ws-c", "workspace": "Cleanup WS", "definition_status": "ok"},
        }
        st["reports"] = {
            "rep-sp": {"id": "rep-sp", "name": "Special Report", "workspace_id": "ws-c", "workspace": "Cleanup WS", "dataset_id": "ds-sp"},
        }
        store.save(st)

        # 1. Verify Python generate_cleanup_csx escaping & zero Delete() in hide mode & Hidden-page-only excluded
        analysis_sp = analyze_model(
            st["models"]["ds-sp"],
            store.read_tmdl_bundle("Special Model", "ds-sp"),
            reports=[{"id": "rep-sp", "name": "Special Report", "workspace": "Cleanup WS", "workspace_id": "ws-c", "layout": store.read_report_layout("rep-sp")}],
            vpax_metrics=store.read_vpax_metrics("ds-sp"),
        )
        csx_hide = generate_cleanup_csx(analysis_sp, action="hide", field_type="all")["script_csx"]
        csx_del = generate_cleanup_csx(analysis_sp, action="delete", field_type="all")["script_csx"]
        assert "Delete()" not in csx_hide, "Hide script must never contain Delete() even as comments"
        assert 'Sales \\"Q1\\" (Réel)\\\\2026' in csx_hide
        assert 'Cost \\"Net\\" (EUR)\\\\Tax' in csx_hide
        assert "Café Ratio (é/è)" in csx_hide
        assert 'Margin \\"Gross\\" (Réel)\\\\YTD' in csx_hide
        assert "HiddenOnlyCol" not in csx_hide and "HiddenOnlyMeas" not in csx_hide
        assert "m.Delete();" in csx_del and "c.Delete();" in csx_del
        assert "HiddenOnlyCol" not in csx_del and "HiddenOnlyMeas" not in csx_del

        # 2. Portal HTML checks: 3 entry points, zero direct export, per-column RAM bytes, Hidden-page-only absent
        idx = generate_portal(store)
        models_dir = idx.parent / "models"
        sp_html = next(p for p in models_dir.glob("*.html") if "special-model" in p.name).read_text(encoding="utf-8")
        nl_html = next(p for p in models_dir.glob("*.html") if "nolayout-model" in p.name).read_text(encoding="utf-8")

        assert "data-export-csx" not in sp_html and "Export Cleanup (.csx)" not in sp_html
        assert "data-export-csx" not in PORTAL_COMMON_JS
        assert 'data-open-cleanup-dialog="columns"' in sp_html
        assert 'data-open-cleanup-dialog="measures"' in sp_html
        assert 'data-open-cleanup-dialog="both"' in sp_html
        assert sp_html.count("Clean up unused fields...") == 3

        m_json = _re.search(r'<script type="application/json" id="cleanupDialogData">(.*?)</script>', sp_html, _re.S)
        assert m_json is not None
        dlg_data = json.loads(m_json.group(1).replace("<\\/", "</"))
        assert dlg_data["ram_savings_applicable"] is True
        col_names = [c["name"] for c in dlg_data["columns"]]
        meas_names = [m["name"] for m in dlg_data["measures"]]
        assert special_col in col_names and accent_col in col_names
        assert special_meas in meas_names
        assert "HiddenOnlyCol" not in col_names, "Hidden page only column must NEVER be in cleanup dialog list"
        assert "HiddenOnlyMeas" not in meas_names, "Hidden page only measure must NEVER be in cleanup dialog list"
        by_c = {c["name"]: c for c in dlg_data["columns"]}
        assert by_c[special_col]["size_bytes"] == 3_145_728 and by_c[special_col]["ram_eligible"] is True
        assert by_c[accent_col]["size_bytes"] == 2_097_152 and by_c[accent_col]["ram_eligible"] is True

        # 3. Model WITHOUT scanned report layouts: grey keyboard-focusable Unused + Clean up buttons with exact Studio checkbox name
        assert 'id="cleanupDialogData"' not in nl_html
        assert 'aria-disabled="true" data-unavailable-note="colUnavailableNote"' in nl_html
        assert 'aria-disabled="true" data-unavailable-note="daxUnavailableNote"' in nl_html
        assert 'aria-disabled="true" data-open-cleanup-dialog="both" data-unavailable-note="cleanupUnavailableNote"' in nl_html
        assert "Include report visual layouts &amp; report-level DAX" in nl_html
        # Ensure buttons are NOT native disabled (so Tab keyboard focus works)
        for seg in _re.findall(r'<button[^>]*is-unavailable[^>]*>', nl_html):
            assert " disabled" not in seg, f"Grey unavailable button must use aria-disabled, not native disabled: {seg}"

        # 4. Step C Corrections (1-4): Delete dependencies (direct & indirect), code-injection sanitization, sticky footer, Close style
        from pbi_catalog.mcp_tools import _cs_comment_sanitize, _cs_escape, compute_unused_dependents

        tmdl_deps = {
            "definition/tables/BaseTbl.tmdl": (
                "table BaseTbl\n"
                "\tcolumn Id\n\t\tdataType: int64\n\t\tsourceColumn: Id\n"
                "\tmeasure ActiveKPI = COUNTROWS(BaseTbl)\n\t\tformatString: #,0\n"
                "\tmeasure ZBase = SUM(BaseTbl[Id])\n\t\tformatString: #,0\n"
                "\tmeasure ZDerived = [ZBase] * 2\n\t\tformatString: #,0\n"
                "\tpartition BaseTbl = m\n\t\tmode: import\n\t\tsource = let Source = #table({}, {}) in Source\n"
            ),
            "definition/tables/OtherTbl.tmdl": (
                "table OtherTbl\n"
                "\tcolumn Tag\n\t\tdataType: string\n\t\tsourceColumn: Tag\n"
                "\tmeasure ZTop = [ZDerived] + 1\n\t\tformatString: #,0\n"
                "\tpartition OtherTbl = m\n\t\tmode: import\n\t\tsource = let Source = #table({}, {}) in Source\n"
            ),
        }
        store.write_tmdl_bundle("DepModel", "ds-dep", tmdl_deps)
        store.write_report_layout(
            "rep-dep",
            {
                "layout_version": 3,
                "pages": [
                    {
                        "name": "P1",
                        "visuals": [{"id": "v1", "type": "card", "title": "Active", "fields": [{"entity": "BaseTbl", "property": "ActiveKPI", "kind": "measure"}]}],
                    }
                ],
            },
        )
        evil_name = "X\nModel.Tables[0].Delete(); //\r\u0085\u2028\u2029"
        a_dep = analyze_model(
            {"id": "ds-dep", "name": evil_name, "workspace_id": "ws-c", "workspace": "WS\u2028Inject"},
            store.read_tmdl_bundle("DepModel", "ds-dep"),
            reports=[{"id": "rep-dep", "name": "R", "workspace": "WS", "workspace_id": "ws-c", "layout": store.read_report_layout("rep-dep")}],
        )
        # (a) Correction 1: direct + indirect dependents block Delete via include_fields, exclude_fields, and table
        del_inc = generate_cleanup_csx(a_dep, action="delete", include_fields=["ZBase"])
        assert del_inc.get("blocked") is True and del_inc["script_csx"] == ""
        assert "BaseTbl[ZDerived]" in del_inc["missing_dependents"]
        assert "OtherTbl[ZTop]" in del_inc["missing_dependents"]
        del_exc = generate_cleanup_csx(a_dep, action="delete", exclude_fields=["ZTop"])
        assert del_exc.get("blocked") is True and del_exc["script_csx"] == ""
        assert "OtherTbl[ZTop]" in del_exc["missing_dependents"]
        del_tbl = generate_cleanup_csx(a_dep, action="delete", table="BaseTbl")
        assert del_tbl.get("blocked") is True and del_tbl["script_csx"] == ""
        assert "OtherTbl[ZTop]" in del_tbl["missing_dependents"]
        # Selecting all 3 allows Delete (leaf-first: ZTop -> ZDerived -> ZBase)
        del_all = generate_cleanup_csx(a_dep, action="delete", include_fields=["ZBase", "ZDerived", "ZTop"])
        assert not del_all.get("blocked") and del_all["script_csx"]
        assert del_all["script_csx"].index("ZTop") < del_all["script_csx"].index("ZDerived") < del_all["script_csx"].index("ZBase")
        # Hide remains allowed for ZBase alone!
        hide_base = generate_cleanup_csx(a_dep, action="hide", include_fields=["ZBase"])
        assert not hide_base.get("blocked") and "m.IsHidden = true;" in hide_base["script_csx"]

        # (b) Correction 2: Code-injection via model/workspace/field names neutralized in comments & literals
        for ln in hide_base["script_csx"].splitlines():
            assert not ln.lstrip().startswith("Model.Tables[0].Delete()"), f"Comment injection leaked executable line: {ln!r}"
        assert "\u0085" not in hide_base["script_csx"] and "\u2028" not in hide_base["script_csx"] and "\u2029" not in hide_base["script_csx"]
        tricky_names = [
            'X\nModel.Tables[0].Delete(); //',
            'Line\r\nBreak\u0085Next\u2028Para\u2029End',
            'Quote "A" \\ Backslash (Paren) [Brack] Café é/è',
            'Ctrl\x00Null\x07Bell\tTab\x1fSep\x7fDel',
        ]
        for tn in tricky_names:
            esc_v = _cs_escape(tn)
            assert "\n" not in esc_v and "\r" not in esc_v and "\u0085" not in esc_v and "\u2028" not in esc_v and "\u2029" not in esc_v
            cmt_v = _cs_comment_sanitize(tn)
            assert "\n" not in cmt_v and "\r" not in cmt_v and "\u0085" not in cmt_v and "\u2028" not in cmt_v and "\u2029" not in cmt_v

        # (c) Correction 3 & 4: Sticky footer outside scroll area, preventScroll, preselected type first, styled Close button
        assert 'class="pbi-modal-ftr"' in PORTAL_COMMON_JS
        assert "preventScroll: true" in PORTAL_COMMON_JS
        assert 'initialScope === "measures"' in PORTAL_COMMON_JS
        assert 'class="pbi-modal-close-btn" id="cleanupCloseBtn"' in PORTAL_COMMON_JS
        assert "#cleanupSelectDepsBtn" in PORTAL_COMMON_JS

        print("  [v1.3 Step C] unified cleanup dialog data, Delete dependency blocker, C# injection guard, sticky footer, Close style & grey unavailable controls: OK")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_v13_step_d_help_guide_anchors_labels_and_budget():
    """Verify Step D single-source help, BPA rule sync, anchor/label validation, standalone hiding, and the SharePoint size budget."""
    import re as _re
    import urllib.request

    from pbi_catalog.bpa_rules import get_bpa_rule_catalog
    from pbi_catalog.export_bundle import build_single_model_export, build_site_export
    from pbi_catalog.help_content import (
        HELP_INTROS,
        HELP_POPOVERS,
        HELP_VIEWS,
        UI_CONTROL_LABELS,
        build_help_drawer_payload,
        get_all_guide_anchors,
        render_guide_html,
    )
    from pbi_catalog.portal import PORTAL_COMMON_JS
    from pbi_catalog.store import CatalogStore
    from pbi_catalog.web_ui import create_studio_server

    # 1. Single-source content rules: zero em-dashes, zero P0/P1/P2, zero .vpax, zero CDN links, zero '?' shortcut
    g_html = render_guide_html("1.3.0")
    payload = build_help_drawer_payload()
    combined = g_html + json.dumps(payload, ensure_ascii=False) + json.dumps(HELP_INTROS, ensure_ascii=False)
    assert "\u2014" not in combined, "Help content must contain zero em-dashes"
    assert "vpax" not in combined.lower(), "Help content must contain zero .vpax mentions"
    for forbidden in ("P0", "P1", "P2"):
        assert forbidden not in combined, f"Help content must not use {forbidden}"
    assert "http://" not in g_html and "https://" not in g_html, "guide.html must have zero external links/CDNs"
    assert 'key === "?"' not in PORTAL_COMMON_JS and "key === '?'" not in PORTAL_COMMON_JS, "No '?' keyboard shortcut"

    # Model size honesty points & text refinements (points 5-8)
    ms_text = (HELP_POPOVERS["model_size"]["body"] + "\n" + g_html).lower()
    assert "off by default" in ms_text
    assert "dataset execute queries rest api" in ms_text
    assert "pro workspaces have not been tested" in ms_text
    assert "time the scan ran" in ms_text
    assert "no credentials saved on disk" not in combined.lower()
    assert "tab 3" not in combined.lower()
    assert "3. Ask AI (Copilot / Claude MCP)" in combined
    assert "Columns are loaded into memory when needed, so the tool shows no RAM savings for unused columns." in combined
    assert "--fail-level" in g_html and "medium" in g_html and "low" in g_html
    assert "open the portal from Studio" in g_html

    # Bug 1-4 static contracts (popover positioning & no focusin open, guide anchor handler, no DOM clone export, legend colors)
    assert "popRect.height" in PORTAL_COMMON_JS and "r.top - pad - popH" in PORTAL_COMMON_JS
    assert "cloneNode(true)" not in PORTAL_COMMON_JS, "Broken DOM-cloning HTML export outside Studio must be removed"
    assert "Open this portal from Studio to create this export." in PORTAL_COMMON_JS
    assert 'closest(\'a[href^="#"]\')' in g_html and "scrollToGuideAnchor" in g_html
    from pbi_catalog.portal import PORTAL_CSS
    assert ".legend-dot.is-single { width: 18px; height: 2.5px; border-radius: 2px; background: #0b63ce; }" in PORTAL_CSS
    assert ".legend-dot.is-bidi { width: 18px; height: 2.5px; border-radius: 2px; background: #d97706; }" in PORTAL_CSS
    assert ".legend-dot.is-inactive { width: 18px; height: 0; border-radius: 0; border-top: 2.5px dashed #0b63ce;" in PORTAL_CSS
    assert ".legend-dot.is-upstream { background: #0f766e; }" in PORTAL_CSS
    assert ".legend-dot.is-downstream { background: #7c3aed; }" in PORTAL_CSS
    lin_items = payload["legends"]["lineage"]["items"]
    assert any(it["swatch"] == "" and "Click any node" in it["desc"] for it in lin_items)
    from pbi_catalog.web_ui import STUDIO_HTML
    assert "credentials are never stored on disk" not in STUDIO_HTML.lower()
    assert "The access token stays in memory and is not written to disk." in STUDIO_HTML
    assert r"%LOCALAPPDATA%\PbiDocGenerator\browser_profile" in STUDIO_HTML
    readme_txt = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
    assert r"%LOCALAPPDATA%\PbiDocGenerator\browser_profile" in readme_txt

    # Export/Publish privacy guard (#pubAnonChk) & disabled button CSS
    assert "Print does not anonymize. Download the anonymized HTML first, then print that file." in PORTAL_COMMON_JS
    assert "Governance Backlog (.csv) does not anonymize." in PORTAL_COMMON_JS
    assert "#pbiPublishModal button:disabled" in PORTAL_CSS and "cursor: not-allowed" in PORTAL_CSS
    assert "HTML, .zip, and SharePoint exports" in g_html

    # Anonymized standalone export from Studio must contain zero owner emails or personal names (including print banner!)
    from pbi_catalog.portal import generate_portal as _gen_portal
    tmp_anon = Path(tempfile.mkdtemp(prefix="pbidoc_v13_anon_"))
    try:
        st_anon = CatalogStore(tmp_anon / "cat")
        st_anon.write_tmdl_bundle(
            "Payroll Model",
            "ds-pay",
            {
                "definition/tables/Salary.tmdl": (
                    "table Salary\n\tcolumn EmpId\n\t\tdataType: int64\n\t\tsourceColumn: EmpId\n"
                    "\tpartition Salary = m\n\t\tmode: import\n\t\tsource = let Source = #table({}, {}) in Source\n"
                )
            },
        )
        s_obj = st_anon.load()
        s_obj["workspaces"] = {"ws-pay": {"id": "ws-pay", "name": "HR PROD"}}
        s_obj["models"] = {
            "ds-pay": {
                "id": "ds-pay",
                "name": "Payroll Model",
                "workspace_id": "ws-pay",
                "workspace": "HR PROD",
                "configured_by": "jane.doe@example.org",
                "definition_status": "ok",
                "workspace_users": [{"displayName": "Jane Doe", "emailAddress": "jane.doe@example.org", "groupUserAccessRight": "Admin", "principalType": "User"}],
            }
        }
        st_anon.save(s_obj)
        _gen_portal(st_anon, anonymous=False)
        pay_slug = next(p.stem for p in (st_anon.portal_dir / "models").glob("*.html"))
        anon_sa = build_single_model_export(st_anon, pay_slug, tmp_anon / "anon_standalone.html", anonymous=True)
        anon_txt = anon_sa.read_text(encoding="utf-8")
        assert "jane.doe@example.org" not in anon_txt, "Anonymized standalone leaked owner/user email!"
        assert "Jane Doe" not in anon_txt, "Anonymized standalone leaked personal name!"
        assert "Owner: <b>Anonymized</b>" in anon_txt
    finally:
        shutil.rmtree(tmp_anon, ignore_errors=True)

    # 2. All 14 BPA rules from get_bpa_rule_catalog() appear in guide.html
    from pbi_catalog.security import esc as _esc

    catalog_rules = get_bpa_rule_catalog()
    assert len(catalog_rules) == 14
    for r in catalog_rules:
        assert r["rule_id"] in g_html and _esc(r["title"]) in g_html

    # 3. Every guide anchor referenced in help links & guide TOC exists in guide.html
    valid_anchors = get_all_guide_anchors()
    for a in valid_anchors:
        assert f'id="{a}"' in g_html, f"Missing anchor id={a} in guide.html"
    for toc_a in _re.findall(r'href="#([^"]+)"', g_html):
        assert f'id="{toc_a}"' in g_html, f"Broken TOC link #{toc_a} in guide.html"
    for vk, vo in HELP_VIEWS.items():
        for gl in vo.get("guide_links") or []:
            assert gl["anchor"] in valid_anchors, f"Broken guide link {gl} in view {vk}"
    for pk, po in HELP_POPOVERS.items():
        assert po["guide_anchor"] in valid_anchors, f"Broken guide anchor in popover {pk}"
    for ik, io_item in HELP_INTROS.items():
        assert io_item["guide_anchor"] in valid_anchors, f"Broken guide anchor in intro {ik}"

    # 4. Every UI control label referenced in help exists literally in Studio / Portal / Widgets source
    pkg_dir = Path(__file__).resolve().parent.parent / "pbi_catalog"
    ui_src = (
        (pkg_dir / "web_ui.py").read_text(encoding="utf-8")
        + "\n"
        + (pkg_dir / "portal.py").read_text(encoding="utf-8")
        + "\n"
        + (pkg_dir / "portal_widgets.py").read_text(encoding="utf-8")
    )
    for lbl in UI_CONTROL_LABELS:
        assert (lbl in ui_src) or (lbl.replace("&", "&amp;") in ui_src), f"Help references UI label not found verbatim in UI: {lbl!r}"

    # 5. SharePoint demo single-file size budget + guide.html packed + standalone hides guide
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
    import build_demo_portal as bdp

    tmp = Path(tempfile.mkdtemp(prefix="pbidoc_v13_step_d_"))
    studio_srv = None
    try:
        demo_cat = tmp / "demo"
        idx = bdp.build_demo(demo_cat)
        assert (idx.parent / "guide.html").is_file()
        assert (idx.parent / "assets" / "help_data.js").is_file()
        sp_file = build_site_export(CatalogStore(demo_cat), tmp / "demo_sp.html", single_file_only=True)
        sp_size = sp_file.stat().st_size
        # Only a guard against packing something large by accident (images, videos). There is no SharePoint limit near this size.
        assert sp_size <= 1024 * 1024, f"The demo single file grew to {sp_size / 1024:.0f} KB"
        sp_txt = sp_file.read_text(encoding="utf-8")
        assert '"guide.html"' in sp_txt and '"assets/help_data.js"' in sp_txt

        # Standalone model export: embeds PBI_HELP_DATA, marks data-standalone-model="1", does not embed guide.html
        first_slug = next(p.stem for p in (idx.parent / "models").glob("*.html"))
        sa_file = build_single_model_export(CatalogStore(demo_cat), first_slug, tmp / "standalone.html")
        sa_txt = sa_file.read_text(encoding="utf-8")
        assert 'data-standalone-model="1"' in sa_txt
        assert "window.PBI_HELP_DATA=" in sa_txt
        assert "PBI Doc Generator User Guide" not in sa_txt

        # Studio HTTP endpoints: / serves Help button + intro strip, /guide.html returns 200 with all 14 BPA rules
        studio_srv, _ = create_studio_server(demo_cat, host="127.0.0.1", port=0)
        port = studio_srv.server_address[1]
        t_srv = threading.Thread(target=studio_srv.serve_forever, daemon=True)
        t_srv.start()
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as r_home:
            home_body = r_home.read().decode("utf-8")
            assert 'id="btnStudioHelp"' in home_body and 'id="studioIntroStrip"' in home_body
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/guide.html", timeout=5) as r_g:
            assert r_g.status == 200
            g_body = r_g.read().decode("utf-8")
            assert "BPA-DAX-001" in g_body and "BPA-FMT-001" in g_body

        print(f"  [v1.3 Step D] single-source help, 14 BPA sync, anchors & literal UI labels, standalone hiding, Studio /guide.html, single file {sp_size / 1024:.0f} KB: OK")
    finally:
        if studio_srv:
            studio_srv.shutdown()
            studio_srv.server_close()
        shutil.rmtree(tmp, ignore_errors=True)


def test_v13_broken_visual_classification_pbir_and_legacy() -> None:
    """Suite 29: Verify central broken-visual / active-filter / report-DAX / leftover / bookmark
    classification in BOTH PBIR and PBIR-Legacy formats, used-field preservation for sort/formatting/filters,
    and exact count parity across Portal, CSV rows, MCP, X-Ray, and Diff/CI.
    """
    import re

    from pbi_catalog.analyzer import analyze_model, summarize_report_broken_state
    from pbi_catalog.mcp_server import CatalogMcpEngine
    from pbi_catalog.mcp_tools import collect_unused_fields, diff_semantic_models, generate_cleanup_csx
    from pbi_catalog.portal import generate_portal
    from pbi_catalog.report_parser import parse_legacy_report_json, parse_pbir_files_map
    from pbi_catalog.store import CatalogStore

    tmp = Path(tempfile.mkdtemp(prefix="pbidoc_v13_brk_cls_"))
    try:
        tmdl_bundle = """// ===== definition/tables/FactOrders.tmdl
table FactOrders
\tcolumn OrderId
\t\tdataType: int64
\tcolumn OrderAmount
\t\tdataType: decimal
\tcolumn ValidSortCol
\t\tdataType: int64
\tcolumn ValidFmtCol
\t\tdataType: string
\tcolumn ValidEmptyFilterCol
\t\tdataType: string
\tcolumn ValidActiveFilterCol
\t\tdataType: string
\tcolumn ValidBookmarkCol
\t\tdataType: string
\tcolumn TrulyUnusedCol
\t\tdataType: string
\tmeasure 'Total Revenue' = SUM(FactOrders[OrderAmount])
\t\tformatString: #,0
\tpartition FactOrders = m
\t\tmode: import
\t\tsource =
\t\t\tlet Source = Sql.Database("srv.demo.local", "SalesDb") in Source
"""
        clean_small_tmdl = """// ===== definition/tables/FactOrders.tmdl
table FactOrders
\tcolumn OrderId
\t\tdataType: int64
\tcolumn OrderAmount
\t\tdataType: decimal
\tcolumn ValidSortCol
\t\tdataType: int64
\tcolumn ValidFmtCol
\t\tdataType: string
\tcolumn ValidEmptyFilterCol
\t\tdataType: string
\tmeasure 'Total Revenue' = SUM(FactOrders[OrderAmount])
\t\tformatString: #,0
\tpartition FactOrders = m
\t\tmode: import
\t\tsource =
\t\t\tlet Source = Sql.Database("srv.demo.local", "SalesDb") in Source
"""
        m_meta = {
            "id": "ds-cls-1",
            "name": "Contoso Orders Model",
            "workspace_id": "ws-cls-1",
            "workspace": "Contoso Analytics",
            "configured_by": "owner@contoso.example",
            "definition_status": "ok",
        }

        def _make_col_expr(col_name: str, src: str | None = None) -> dict:
            if src:
                return {"Column": {"Expression": {"SourceRef": {"Source": src}}, "Property": col_name}}
            return {"Column": {"Expression": {"SourceRef": {"Entity": "FactOrders"}}, "Property": col_name}}

        def _make_meas_expr(meas_name: str, src: str | None = None) -> dict:
            if src:
                return {"Measure": {"Expression": {"SourceRef": {"Source": src}}, "Property": meas_name}}
            return {"Measure": {"Expression": {"SourceRef": {"Entity": "FactOrders"}}, "Property": meas_name}}

        def _make_active_filter(col_name: str, val: str, name: str) -> dict:
            return {
                "name": name,
                "field": _make_col_expr(col_name),
                "type": "Categorical",
                "filter": {
                    "Version": 2,
                    "From": [{"Name": "f", "Entity": "FactOrders"}],
                    "Where": [
                        {
                            "Condition": {
                                "In": {
                                    "Expressions": [_make_col_expr(col_name, "f")],
                                    "Values": [[{"Literal": {"Value": f"'{val}'"}}]],
                                }
                            }
                        }
                    ],
                },
            }

        def _make_empty_filter(col_name: str, name: str) -> dict:
            return {
                "name": name,
                "field": _make_col_expr(col_name),
                "type": "Categorical",
            }

        # ------------------------------------------------------------------
        # Build IDENTICAL test scenarios in BOTH PBIR and PBIR-Legacy!
        # Scenarios across separate focused reports so every verdict / count is tested cleanly:
        #   R1 (DataRole + DataRole&Sort + BrokenDataReportDax): 3 broken visuals (v_data, v_both, v_dax)
        #   R2 (SortOnly + FmtOnly + EmptyFiltersOnly): 0 broken visuals, 0 warnings, Advice leftovers ONLY + existing sort/fmt/empty-filter used!
        #   R3 (ActiveFiltersOnly: visual + page + report): 0 broken visuals, 3 active filter Warnings!
        #   R4 (BookmarkMissingOnly + UnprojectedReportDax): 0 broken visuals, 1 bookmark Warning (no double count!), 1 unprojected report DAX Warning!
        # ------------------------------------------------------------------

        # --- PBIR builders ---
        pbir_r1 = parse_pbir_files_map(
            {
                "definition/pages/pages.json": json.dumps({"pageOrder": ["P1"]}),
                "definition/pages/P1/page.json": json.dumps({"name": "P1", "displayName": "Sales Overview"}),
                "definition/reportExtensions.json": json.dumps(
                    {
                        "entities": [
                            {
                                "name": "FactOrders",
                                "measures": [
                                    {"name": "Broken Data Role Measure", "expression": "SUM(FactOrders[MissingInDataDax])"}
                                ],
                            }
                        ]
                    }
                ),
                # Visual 1: missing field in data role (2 missing fields in 1 visual -> still counts as 1 broken visual!)
                "definition/pages/P1/visuals/v1/visual.json": json.dumps(
                    {
                        "name": "v1",
                        "visual": {
                            "visualType": "clusteredColumnChart",
                            "query": {
                                "queryState": {
                                    "Category": {"projections": [{"field": _make_col_expr("DeletedDataColA")}]},
                                    "Y": {"projections": [{"field": _make_col_expr("DeletedDataColB")}]},
                                }
                            },
                        },
                    }
                ),
                # Visual 2: missing field in data role AND missing field in Sort By together -> 1 broken visual + 1 leftover
                "definition/pages/P1/visuals/v2/visual.json": json.dumps(
                    {
                        "name": "v2",
                        "visual": {
                            "visualType": "tableEx",
                            "query": {
                                "queryState": {
                                    "Values": {"projections": [{"field": _make_col_expr("DeletedDataAndSortMain")}]},
                                },
                                "sortDefinition": {
                                    "sort": [{"field": _make_col_expr("DeletedSortAlongsideData"), "direction": "Ascending"}]
                                },
                            },
                        },
                    }
                ),
                # Visual 3: report measure in a data role that references a missing field -> 1 broken visual
                "definition/pages/P1/visuals/v3/visual.json": json.dumps(
                    {
                        "name": "v3",
                        "visual": {
                            "visualType": "card",
                            "query": {
                                "queryState": {
                                    "Values": {"projections": [{"field": _make_meas_expr("Broken Data Role Measure")}]},
                                }
                            },
                        },
                    }
                ),
            }
        )

        pbir_r2_leftover_and_used = parse_pbir_files_map(
            {
                "definition/report.json": json.dumps(
                    {
                        "filterConfig": {
                            "filters": [
                                _make_empty_filter("DeletedRepEmptyFlt", "rf1"),
                                _make_empty_filter("ValidEmptyFilterCol", "rf2"),
                            ]
                        }
                    }
                ),
                "definition/pages/pages.json": json.dumps({"pageOrder": ["P1"]}),
                "definition/pages/P1/page.json": json.dumps(
                    {
                        "name": "P1",
                        "displayName": "Leftover Page",
                        "filterConfig": {"filters": [_make_empty_filter("DeletedPageEmptyFlt", "pf1")]},
                    }
                ),
                # Visual with valid data role + missing Sort By ONLY + existing ValidSortCol
                "definition/pages/P1/visuals/v_sort/visual.json": json.dumps(
                    {
                        "name": "v_sort",
                        "visual": {
                            "visualType": "barChart",
                            "query": {
                                "queryState": {"Y": {"projections": [{"field": _make_meas_expr("Total Revenue")}]}},
                                "sortDefinition": {
                                    "sort": [
                                        {"field": _make_col_expr("DeletedSortOnlyCol"), "direction": "Descending"},
                                        {"field": _make_col_expr("ValidSortCol"), "direction": "Ascending"},
                                    ]
                                },
                            },
                        },
                    }
                ),
                # Visual with valid data role + missing Conditional Formatting ONLY + existing ValidFmtCol
                "definition/pages/P1/visuals/v_fmt/visual.json": json.dumps(
                    {
                        "name": "v_fmt",
                        "visual": {
                            "visualType": "card",
                            "query": {"queryState": {"Values": {"projections": [{"field": _make_meas_expr("Total Revenue")}]}}},
                            "objects": {
                                "labels": [
                                    {"properties": {"color": {"solid": {"color": {"expr": _make_col_expr("DeletedFmtOnlyCol")}}}}},
                                    {"properties": {"bg": {"solid": {"color": {"expr": _make_col_expr("ValidFmtCol")}}}}},
                                ]
                            },
                        },
                    }
                ),
                # Visual with valid data role + visual filter WITHOUT condition on missing field
                "definition/pages/P1/visuals/v_emptyflt/visual.json": json.dumps(
                    {
                        "name": "v_emptyflt",
                        "visual": {
                            "visualType": "tableEx",
                            "query": {"queryState": {"Values": {"projections": [{"field": _make_col_expr("OrderId")}]}}},
                        },
                        "filterConfig": {"filters": [_make_empty_filter("DeletedVisEmptyFlt", "vf1")]},
                    }
                ),
            }
        )

        pbir_r3_active_filters = parse_pbir_files_map(
            {
                "definition/report.json": json.dumps(
                    {
                        "filterConfig": {
                            "filters": [
                                _make_active_filter("DeletedRepActiveFlt", "EU", "raf1"),
                                _make_active_filter("ValidActiveFilterCol", "US", "raf2"),
                            ]
                        }
                    }
                ),
                "definition/pages/pages.json": json.dumps({"pageOrder": ["P1"]}),
                "definition/pages/P1/page.json": json.dumps(
                    {
                        "name": "P1",
                        "displayName": "Filtered Page",
                        "filterConfig": {"filters": [_make_active_filter("DeletedPageActiveFlt", "Direct", "paf1")]},
                    }
                ),
                "definition/pages/P1/visuals/v_af/visual.json": json.dumps(
                    {
                        "name": "v_af",
                        "visual": {
                            "visualType": "barChart",
                            "query": {"queryState": {"Y": {"projections": [{"field": _make_meas_expr("Total Revenue")}]}}},
                        },
                        "filterConfig": {"filters": [_make_active_filter("DeletedVisActiveFlt", "Active", "vaf1")]},
                    }
                ),
            }
        )

        pbir_r4_bm_and_unproj_dax = parse_pbir_files_map(
            {
                "definition/pages/pages.json": json.dumps({"pageOrder": ["P1"]}),
                "definition/pages/P1/page.json": json.dumps({"name": "P1", "displayName": "Bookmarks Page"}),
                "definition/pages/P1/visuals/v_ok/visual.json": json.dumps(
                    {
                        "name": "v_ok",
                        "visual": {
                            "visualType": "card",
                            "query": {"queryState": {"Values": {"projections": [{"field": _make_meas_expr("Total Revenue")}]}}},
                        },
                    }
                ),
                "definition/bookmarks/bm1.bookmark.json": json.dumps(
                    {
                        "name": "bm1",
                        "displayName": "Legacy View",
                        "explorationState": {
                            "activeSection": "P1",
                            "filters": {
                                "byExpr": [
                                    _make_col_expr("DeletedBookmarkOnlyCol"),
                                    _make_col_expr("ValidBookmarkCol"),
                                ]
                            },
                        },
                    }
                ),
                "definition/reportExtensions.json": json.dumps(
                    {
                        "entities": [
                            {
                                "name": "FactOrders",
                                "measures": [
                                    {"name": "Unused Broken Report DAX", "expression": "SUM(FactOrders[DeletedUnprojDaxCol])"}
                                ],
                            }
                        ]
                    }
                ),
            }
        )

        # --- PBIR-Legacy builders (mirroring ALL same scenarios, including Select entries not in projections!) ---
        legacy_r1 = parse_legacy_report_json(
            {
                "config": json.dumps(
                    {
                        "modelExtensions": [
                            {
                                "entities": [
                                    {
                                        "name": "FactOrders",
                                        "measures": [
                                            {"name": "Broken Data Role Measure", "expression": "SUM(FactOrders[MissingInDataDax])"}
                                        ],
                                    }
                                ]
                            }
                        ]
                    }
                ),
                "sections": [
                    {
                        "name": "S1",
                        "displayName": "Sales Overview",
                        "visualContainers": [
                            {
                                "config": json.dumps(
                                    {
                                        "name": "lv1",
                                        "singleVisual": {
                                            "visualType": "clusteredColumnChart",
                                            "projections": {"Category": [{"queryRef": "FactOrders.DeletedDataColA"}], "Y": [{"queryRef": "FactOrders.DeletedDataColB"}]},
                                            "prototypeQuery": {
                                                "From": [{"Name": "f", "Entity": "FactOrders"}],
                                                "Select": [
                                                    {"Name": "FactOrders.DeletedDataColA", **_make_col_expr("DeletedDataColA", "f")},
                                                    {"Name": "FactOrders.DeletedDataColB", **_make_col_expr("DeletedDataColB", "f")},
                                                ],
                                            },
                                        },
                                    }
                                )
                            },
                            {
                                "config": json.dumps(
                                    {
                                        "name": "lv2",
                                        "singleVisual": {
                                            "visualType": "tableEx",
                                            "projections": {"Values": [{"queryRef": "FactOrders.DeletedDataAndSortMain"}]},
                                            "prototypeQuery": {
                                                "From": [{"Name": "f", "Entity": "FactOrders"}],
                                                "Select": [
                                                    {"Name": "FactOrders.DeletedDataAndSortMain", **_make_col_expr("DeletedDataAndSortMain", "f")},
                                                    {"Name": "FactOrders.DeletedSortAlongsideData", **_make_col_expr("DeletedSortAlongsideData", "f")},
                                                ],
                                                "OrderBy": [{"Direction": 1, "Expression": _make_col_expr("DeletedSortAlongsideData", "f")}],
                                            },
                                        },
                                    }
                                )
                            },
                            {
                                "config": json.dumps(
                                    {
                                        "name": "lv3",
                                        "singleVisual": {
                                            "visualType": "card",
                                            "projections": {"Values": [{"queryRef": "FactOrders.Broken Data Role Measure"}]},
                                            "prototypeQuery": {
                                                "From": [{"Name": "f", "Entity": "FactOrders"}],
                                                "Select": [{"Name": "FactOrders.Broken Data Role Measure", **_make_meas_expr("Broken Data Role Measure", "f")}],
                                            },
                                        },
                                    }
                                )
                            },
                        ],
                    }
                ],
            }
        )

        legacy_r2_leftover_and_used = parse_legacy_report_json(
            {
                "filters": json.dumps([_make_empty_filter("DeletedRepEmptyFlt", "lrf1"), _make_empty_filter("ValidEmptyFilterCol", "lrf2")]),
                "sections": [
                    {
                        "name": "S1",
                        "displayName": "Leftover Page",
                        "filters": json.dumps([_make_empty_filter("DeletedPageEmptyFlt", "lpf1")]),
                        "visualContainers": [
                            {
                                "config": json.dumps(
                                    {
                                        "name": "lv_sort",
                                        "singleVisual": {
                                            "visualType": "barChart",
                                            "projections": {"Y": [{"queryRef": "FactOrders.Total Revenue"}]},
                                            "prototypeQuery": {
                                                "From": [{"Name": "f", "Entity": "FactOrders"}],
                                                "Select": [
                                                    {"Name": "FactOrders.Total Revenue", **_make_meas_expr("Total Revenue", "f")},
                                                    {"Name": "FactOrders.DeletedSortOnlyCol", **_make_col_expr("DeletedSortOnlyCol", "f")},
                                                    {"Name": "FactOrders.ValidSortCol", **_make_col_expr("ValidSortCol", "f")},
                                                ],
                                                "OrderBy": [
                                                    {"Direction": 2, "Expression": _make_col_expr("DeletedSortOnlyCol", "f")},
                                                    {"Direction": 1, "Expression": _make_col_expr("ValidSortCol", "f")},
                                                ],
                                            },
                                        },
                                    }
                                )
                            },
                            {
                                "config": json.dumps(
                                    {
                                        "name": "lv_fmt",
                                        "singleVisual": {
                                            "visualType": "card",
                                            "projections": {"Values": [{"queryRef": "FactOrders.Total Revenue"}]},
                                            "prototypeQuery": {
                                                "From": [{"Name": "f", "Entity": "FactOrders"}],
                                                "Select": [
                                                    {"Name": "FactOrders.Total Revenue", **_make_meas_expr("Total Revenue", "f")},
                                                    {"Name": "FactOrders.DeletedFmtOnlyCol", **_make_col_expr("DeletedFmtOnlyCol", "f")},
                                                    {"Name": "FactOrders.ValidFmtCol", **_make_col_expr("ValidFmtCol", "f")},
                                                ],
                                            },
                                            "objects": {
                                                "labels": [
                                                    {"properties": {"color": {"solid": {"color": {"expr": _make_col_expr("DeletedFmtOnlyCol", "f")}}}}},
                                                    {"properties": {"bg": {"solid": {"color": {"expr": _make_col_expr("ValidFmtCol", "f")}}}}},
                                                ]
                                            },
                                        },
                                    }
                                )
                            },
                            {
                                "config": json.dumps(
                                    {
                                        "name": "lv_emptyflt",
                                        "singleVisual": {
                                            "visualType": "tableEx",
                                            "projections": {"Values": [{"queryRef": "FactOrders.OrderId"}]},
                                            "prototypeQuery": {
                                                "From": [{"Name": "f", "Entity": "FactOrders"}],
                                                "Select": [{"Name": "FactOrders.OrderId", **_make_col_expr("OrderId", "f")}],
                                            },
                                        },
                                    }
                                ),
                                "filters": json.dumps([_make_empty_filter("DeletedVisEmptyFlt", "lvf1")]),
                            },
                        ],
                    }
                ],
            }
        )

        legacy_r3_active_filters = parse_legacy_report_json(
            {
                "filters": json.dumps([_make_active_filter("DeletedRepActiveFlt", "EU", "lraf1"), _make_active_filter("ValidActiveFilterCol", "US", "lraf2")]),
                "sections": [
                    {
                        "name": "S1",
                        "displayName": "Filtered Page",
                        "filters": json.dumps([_make_active_filter("DeletedPageActiveFlt", "Direct", "lpaf1")]),
                        "visualContainers": [
                            {
                                "config": json.dumps(
                                    {
                                        "name": "lv_af",
                                        "singleVisual": {
                                            "visualType": "barChart",
                                            "projections": {"Y": [{"queryRef": "FactOrders.Total Revenue"}]},
                                            "prototypeQuery": {
                                                "From": [{"Name": "f", "Entity": "FactOrders"}],
                                                "Select": [{"Name": "FactOrders.Total Revenue", **_make_meas_expr("Total Revenue", "f")}],
                                            },
                                        },
                                    }
                                ),
                                "filters": json.dumps([_make_active_filter("DeletedVisActiveFlt", "Active", "lvaf1")]),
                            }
                        ],
                    }
                ],
            }
        )

        legacy_r4_bm_and_unproj_dax = parse_legacy_report_json(
            {
                "config": json.dumps(
                    {
                        "bookmarks": [
                            {
                                "name": "lbm1",
                                "displayName": "Legacy View",
                                "explorationState": {
                                    "activeSection": "S1",
                                    "filters": {
                                        "byExpr": [
                                            _make_col_expr("DeletedBookmarkOnlyCol"),
                                            _make_col_expr("ValidBookmarkCol"),
                                        ]
                                    },
                                },
                            }
                        ],
                        "modelExtensions": [
                            {
                                "entities": [
                                    {
                                        "name": "FactOrders",
                                        "measures": [
                                            {"name": "Unused Broken Report DAX", "expression": "SUM(FactOrders[DeletedUnprojDaxCol])"}
                                        ],
                                    }
                                ]
                            }
                        ],
                    }
                ),
                "sections": [
                    {
                        "name": "S1",
                        "displayName": "Bookmarks Page",
                        "visualContainers": [
                            {
                                "config": json.dumps(
                                    {
                                        "name": "lv_ok",
                                        "singleVisual": {
                                            "visualType": "card",
                                            "projections": {"Values": [{"queryRef": "FactOrders.Total Revenue"}]},
                                            "prototypeQuery": {
                                                "From": [{"Name": "f", "Entity": "FactOrders"}],
                                                "Select": [{"Name": "FactOrders.Total Revenue", **_make_meas_expr("Total Revenue", "f")}],
                                            },
                                        },
                                    }
                                )
                            }
                        ],
                    }
                ],
            }
        )

        for fmt_name, lay_r1, lay_r2, lay_r3, lay_r4 in (
            ("PBIR", pbir_r1, pbir_r2_leftover_and_used, pbir_r3_active_filters, pbir_r4_bm_and_unproj_dax),
            ("PBIR-Legacy", legacy_r1, legacy_r2_leftover_and_used, legacy_r3_active_filters, legacy_r4_bm_and_unproj_dax),
        ):
            # A. Leftover-only report: verdict MUST stay Healthy on a clean model, 0 broken visuals, 0 actionable findings!
            a_lo_clean = analyze_model(
                m_meta,
                clean_small_tmdl,
                reports=[{"id": "rep-lo", "name": "Leftover Only Report", "workspace_id": "ws-cls-1", "workspace": "Contoso Analytics", "layout": lay_r2}],
            )
            assert a_lo_clean["bpa"]["verdict"] == "Healthy", f"[{fmt_name}] Leftover Advice changed verdict to {a_lo_clean['bpa']['verdict']}: {a_lo_clean['findings']}"
            assert sum(1 for f in a_lo_clean["findings"] if f.get("severity") in ("bad", "warn")) == 0

            a_leftover_only = analyze_model(
                m_meta,
                tmdl_bundle,
                reports=[{"id": "rep-lo", "name": "Leftover Only Report", "workspace_id": "ws-cls-1", "workspace": "Contoso Analytics", "layout": lay_r2}],
            )
            assert a_leftover_only["stats"]["broken_visuals"] == 0, f"[{fmt_name}] Leftover-only inflated broken_visuals!"
            assert a_leftover_only["stats"]["broken_reports"] == 0, f"[{fmt_name}] Leftover-only inflated broken_reports!"
            assert a_leftover_only["stats"]["broken_active_filters"] == 0
            assert a_leftover_only["stats"]["leftover_report_refs"] == 5, f"[{fmt_name}] Expected 5 leftovers (sort, fmt, vis/page/rep empty flt), got {a_leftover_only['stats']['leftover_report_refs']}"
            lo_f = next(f for f in a_leftover_only["findings"] if f.get("category") == "leftover_refs")
            assert lo_f["severity"] == "info"
            assert not any(f.get("category") in ("broken_refs", "broken_filters") for f in a_leftover_only["findings"])
            # Existing sort/formatting/empty-filter columns MUST stay "used"!
            col_u = {c["name"]: c["usage"] for c in a_leftover_only["parsed"]["tables"][0]["columns"]}
            for kept_col in ("ValidSortCol", "ValidFmtCol", "ValidEmptyFilterCol"):
                assert col_u[kept_col]["status"] == "used" and col_u[kept_col]["is_referenced"] is True, f"[{fmt_name}] {kept_col} falsely marked unused!"
            assert col_u["TrulyUnusedCol"]["status"] == "unused"
            unused_res = collect_unused_fields(a_leftover_only)
            unused_col_names = {c["name"] for c in unused_res["unused_columns"]}
            assert "ValidSortCol" not in unused_col_names and "ValidFmtCol" not in unused_col_names and "ValidEmptyFilterCol" not in unused_col_names
            assert "TrulyUnusedCol" in unused_col_names
            csx_res = generate_cleanup_csx(a_leftover_only, action="hide")
            assert "ValidSortCol" not in csx_res["script_csx"] and "ValidFmtCol" not in csx_res["script_csx"]

            # B. Active filters only: Warning (Needs attention), 0 broken visuals, 3 active filters!
            a_flt_only = analyze_model(
                m_meta,
                tmdl_bundle,
                reports=[{"id": "rep-af", "name": "Active Filter Report", "workspace_id": "ws-cls-1", "workspace": "Contoso Analytics", "layout": lay_r3}],
            )
            assert a_flt_only["stats"]["broken_visuals"] == 0, f"[{fmt_name}] Active filter must not count as broken visual"
            assert a_flt_only["stats"]["broken_reports"] == 0
            assert a_flt_only["stats"]["broken_active_filters"] == 3
            assert a_flt_only["bpa"]["verdict"] == "Needs attention"
            af_f = next(f for f in a_flt_only["findings"] if f.get("category") == "broken_filters")
            assert af_f["severity"] == "warn" and "3 active filters" in af_f["title"]
            assert not any(f.get("category") == "broken_refs" for f in a_flt_only["findings"])

            # C. Bookmark + unprojected report DAX: NO double counting of bookmark, Warning for unprojected DAX, 0 broken visuals!
            a_bm_dax = analyze_model(
                m_meta,
                tmdl_bundle,
                reports=[{"id": "rep-bm", "name": "Bookmark & DAX Report", "workspace_id": "ws-cls-1", "workspace": "Contoso Analytics", "layout": lay_r4}],
            )
            assert a_bm_dax["stats"]["broken_visuals"] == 0
            assert a_bm_dax["stats"]["broken_active_filters"] == 0
            assert a_bm_dax["stats"]["leftover_report_refs"] == 0, f"[{fmt_name}] Bookmark missing col must not leak into leftover_refs!"
            assert a_bm_dax["stats"]["broken_report_dax"] == 1
            assert a_bm_dax["stats"]["stale_bookmarks"] == 1
            assert not any(f.get("category") == "broken_refs" for f in a_bm_dax["findings"])
            dax_f = next(f for f in a_bm_dax["findings"] if f.get("category") == "broken_report_dax")
            assert dax_f["severity"] == "warn"
            bm_f = next(f for f in a_bm_dax["findings"] if f.get("category") == "hidden_filters" and "bookmark" in f["title"].lower())
            assert bm_f["severity"] == "warn"
            # Existing bookmark column MUST stay used!
            col_u_bm = {c["name"]: c["usage"] for c in a_bm_dax["parsed"]["tables"][0]["columns"]}
            assert col_u_bm["ValidBookmarkCol"]["status"] == "used"

            # D. Combined 4-report catalog: verify exact titles, counts, and Portal == CSV == MCP == Diff parity!
            cat_dir = tmp / f"cat_{fmt_name.lower().replace('-', '_')}"
            store = CatalogStore(cat_dir)
            st = store.load()
            st["workspaces"]["ws-cls-1"] = {"id": "ws-cls-1", "name": "Contoso Analytics"}
            tmdl_p = store.write_tmdl_bundle("Contoso Orders Model", "ds-cls-1", {"definition/tables/FactOrders.tmdl": tmdl_bundle})
            st["models"]["ds-cls-1"] = {**m_meta, "definition_file": str(tmdl_p)}
            for rid, rname, rlay in (
                ("rep-1", "Sales Broken Visuals", lay_r1),
                ("rep-2", "Leftover Only Report", lay_r2),
                ("rep-3", "Active Filter Report", lay_r3),
                ("rep-4", "Bookmark & DAX Report", lay_r4),
            ):
                store.write_report_layout(rid, rlay)
                st["reports"][rid] = {
                    "id": rid,
                    "name": rname,
                    "workspace_id": "ws-cls-1",
                    "workspace": "Contoso Analytics",
                    "dataset_id": "ds-cls-1",
                    "layout_status": "ok",
                }
            store.save(st)

            # Generate portal & inspect HTML + Governance rows (exact source of CSV export) + X-Ray JSON
            idx_path = generate_portal(store)
            idx_html = idx_path.read_text(encoding="utf-8")
            mdl_html = next((cat_dir / "portal" / "models").glob("*.html")).read_text(encoding="utf-8")

            # MCP server queries on the exact same catalog
            mcp = CatalogMcpEngine(store)
            mcp_models = mcp.call_tool("pbi_list_models", {})
            mcp_health = mcp.call_tool("pbi_audit_catalog_health", {})
            mcp_reps = mcp.call_tool("pbi_inspect_report_layout", {"include_visuals": True})

            assert len(mcp_models) == 1
            m_row = mcp_models[0]
            assert m_row["broken_visuals"] == 3, f"[{fmt_name}] Expected 3 broken visuals (not refs!), got {m_row['broken_visuals']}"
            assert m_row["broken_reports"] == 1, f"[{fmt_name}] Expected 1 broken report, got {m_row['broken_reports']}"
            assert m_row["broken_active_filters"] == 3
            assert m_row["broken_report_dax"] == 1
            assert m_row["leftover_report_refs"] == 6  # 5 in rep-2 + 1 sort alongside data in rep-1

            # Check Critical title counts visuals (3) and reports (1), NOT references (4)!
            crit_f_mcp = next(f for f in mcp_health["findings"] if f.get("category") == "broken_refs")
            assert crit_f_mcp["severity"] == "bad"
            assert crit_f_mcp["title"] == "3 broken visuals in 1 report", f"[{fmt_name}] Wrong title: {crit_f_mcp['title']}"
            assert "DeletedDataColA" in crit_f_mcp["detail"] and "DeletedDataColB" in crit_f_mcp["detail"]

            # Portal Scope bar & model card & Workspaces tab MUST match MCP broken_reports == 1!
            assert ">1 broken report</button>" in idx_html, f"[{fmt_name}] Scope bar broken report count mismatch"
            assert "3 broken visuals in 1 report" in idx_html and "3 broken visuals in 1 report" in mdl_html
            assert "Inspect broken visual (3)" in idx_html and "Inspect broken visual (3)" in mdl_html
            assert "Inspect broken reference (3)" in idx_html and "Inspect broken reference (3)" in mdl_html

            # Portal Governance rows (exact source of CSV export) MUST match MCP finding counts per severity!
            portal_bad_rows = len(re.findall(r'data-health-sev="bad"', idx_html))
            portal_warn_rows = len(re.findall(r'data-health-sev="warn"', idx_html))
            portal_info_rows = len(re.findall(r'data-health-sev="info"', idx_html))
            assert portal_bad_rows == mcp_health["counts_by_severity"].get("bad", 0)
            assert portal_warn_rows == mcp_health["counts_by_severity"].get("warn", 0)
            assert portal_info_rows == mcp_health["counts_by_severity"].get("info", 0)

            # MCP report layout entries MUST match central counts!
            reps_by_id = {r["id"]: r for r in mcp_reps["reports"]}
            assert reps_by_id["rep-1"]["broken_visuals_count"] == 3 and len(reps_by_id["rep-1"]["leftover_refs"]) == 1
            assert reps_by_id["rep-2"]["broken_visuals_count"] == 0 and len(reps_by_id["rep-2"]["leftover_refs"]) == 5
            assert reps_by_id["rep-3"]["broken_visuals_count"] == 0 and len(reps_by_id["rep-3"]["broken_active_filters"]) == 3
            assert reps_by_id["rep-4"]["broken_visuals_count"] == 0 and len(reps_by_id["rep-4"]["broken_report_dax"]) == 1

            # X-Ray JSON embedded in portal MUST have zero broken_refs on rep-2 (leftover-only) and 3 broken_visuals_count on rep-1!
            m_xr = re.search(r'<script type="application/json" id="xrayRegistryData">(.*?)</script>', idx_html, re.S)
            assert m_xr is not None
            xr_items = json.loads(m_xr.group(1))["items"]
            assert xr_items["rep:rep-1"]["broken_visuals_count"] == 3
            assert xr_items["rep:rep-2"]["broken_visuals_count"] == 0
            assert xr_items["rep:rep-2"]["broken_refs"] == []
            assert len(xr_items["rep:rep-2"]["leftover_refs"]) == 5
            assert xr_items["rep:rep-3"]["broken_visuals_count"] == 0
            assert len(xr_items["rep:rep-3"]["broken_active_filters"]) == 3

            # Diff/CI: removing ValidSortCol vs OrderId classifies impact_kind cleanly (leftover vs broken_visual)!
            tmdl_target = tmdl_bundle.replace("\tcolumn ValidSortCol\n\t\tdataType: int64\n", "").replace(
                "\tcolumn ValidActiveFilterCol\n\t\tdataType: string\n", ""
            ).replace("\tcolumn OrderId\n\t\tdataType: int64\n", "")
            a_base = analyze_model(
                m_meta,
                tmdl_bundle,
                reports=[
                    {"id": "rep-2", "name": "Leftover Only Report", "workspace_id": "ws-cls-1", "workspace": "Contoso Analytics", "layout": lay_r2},
                    {"id": "rep-3", "name": "Active Filter Report", "workspace_id": "ws-cls-1", "workspace": "Contoso Analytics", "layout": lay_r3},
                ],
            )
            a_tgt = analyze_model(m_meta, tmdl_target, reports=[])
            diff_res = diff_semantic_models(a_base, a_tgt)
            imp_by_fld = {imp["broken_field"]: imp for imp in diff_res["impacted_base_reports"]}
            assert imp_by_fld["FactOrders[OrderId]"]["impact_kind"] == "broken_visual"
            assert imp_by_fld["FactOrders[ValidSortCol]"]["impact_kind"] == "leftover"
            assert imp_by_fld["FactOrders[ValidActiveFilterCol]"]["impact_kind"] == "active_filter"
            assert diff_res["summary"]["impacted_broken_visuals"] == 1

            # Verify summarize_report_broken_state matches everywhere
            for r_obj in a_base["reports"]:
                assert summarize_report_broken_state(r_obj)["is_broken_report"] is False

        # Verify PowerPlatform.Dataflows(null) and PowerBI.Dataflows(null) never emit "Power BI Dataflow: null"
        from pbi_catalog.analyzer import analyze_m_partition

        for m_df in (
            'let Source = PowerPlatform.Dataflows(null), Ws = Source{[Id="Workspaces"]}[Data] in Ws',
            'let Source = PowerBI.Dataflows(null), Ws = Source{[workspaceId="w1"]}[Data] in Ws',
        ):
            minfo_df = analyze_m_partition(m_df, {}, [])
            df_srcs = [s for s in minfo_df["sources"] if s["type"] == "Power BI Dataflow"]
            assert df_srcs and all(s["detail"] == "" for s in df_srcs), f"Unexpected null detail in {df_srcs}"
        df_tmdl = """// ===== definition/tables/DimDfNull.tmdl
table DimDfNull
\tcolumn Id
\t\tdataType: int64
\tpartition DimDfNull = m
\t\tmode: import
\t\tsource =
\t\t\tlet Source = PowerPlatform.Dataflows(null), Ws = Source{[Id="Workspaces"]}[Data] in Ws
"""
        a_df_null = analyze_model(m_meta, df_tmdl, reports=[])
        ts_df_null = a_df_null["table_summaries"][0]
        assert ts_df_null["details"] == ["Power BI Dataflow"], f"Got unexpected Dataflow detail: {ts_df_null['details']}"
        assert not any("null" in d.lower() for d in ts_df_null["details"])

        print("  [v1.3] broken-visual central classification (PBIR + PBIR-Legacy, all 7 scenarios, used-col guard, Portal/CSV/MCP/X-Ray/Diff parity) + Dataflow(null) fix: OK")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _look_lit(val: str) -> dict:
    return {"expr": {"Literal": {"Value": val}}}


def _look_hex(color: str) -> dict:
    return {"solid": {"color": _look_lit(f"'{color}'")}}


def _look_tdc(color_id: int, percent: float = 0) -> dict:
    return {"solid": {"color": {"expr": {"ThemeDataColor": {"ColorId": color_id, "Percent": percent}}}}}


def _look_props(selector: dict | None = None, **props) -> dict:
    return {"properties": props, **({"selector": selector} if selector else {})}


_LOOK_BASE_THEME = {
    "name": "CY24SU08",
    "dataColors": ["#111111", "#222222"],
    "background": "#FFFFFF",
    "foreground": "#252423",
    "good": "#1AAB40",
    "textClasses": {"title": {"fontFace": "DIN, helvetica"}},
    "visualStyles": {"page": {"*": {"background": [{"transparency": 100}], "outspace": [{"color": {"solid": {"color": "#FFFFFF"}}}]}}},
}
_LOOK_CUSTOM_THEME = {
    "name": "Contoso Secret Brand",
    "dataColors": ["#0F6B66", "#1E40AF", "#E66C37", "#6B007B", "#E044A7", "#744EC2", "#D9B300", "#D64550", "#ABCDEF", "not-a-color"],
    "tableAccent": "#0F6B66",
    "visualStyles": {
        "*": {
            "*": {
                "border": [{"show": True, "color": {"solid": {"color": "#CCDDEE"}}, "radius": 99}],
                "columnHeaders": [{"backColor": {"solid": {"color": "#0B3D3A"}}, "fontColor": {"solid": {"color": "#FFF"}}}],
            }
        }
    },
}


def _look_sources(visuals: list[tuple[str, dict, dict]], page_objects: dict | None = None, extra_files: dict | None = None) -> tuple[dict, dict, dict]:
    """Return `(pbir_files, legacy_report_json, theme_files)` that describe the same one-page report."""
    themes = {
        "StaticResources/SharedResources/BaseThemes/CY24SU08.json": json.dumps(_LOOK_BASE_THEME),
        "StaticResources/RegisteredResources/Brand123.json": json.dumps(_LOOK_CUSTOM_THEME),
        **(extra_files or {}),
    }
    collection = {"baseTheme": {"name": "CY24SU08", "type": "SharedResources"}, "customTheme": {"name": "Brand123.json", "type": "RegisteredResources"}}
    pbir = {
        "definition/report.json": json.dumps({"themeCollection": collection}),
        "definition/pages/P1/page.json": json.dumps({"name": "P1", "displayName": "Overview", "objects": page_objects or {}}),
        **themes,
    }
    containers = []
    for i, (vtype, objs, vc_objs) in enumerate(visuals):
        pbir[f"definition/pages/P1/visuals/v{i:02d}/visual.json"] = json.dumps(
            {"name": f"v{i:02d}", "position": {"x": 0, "y": 0, "width": 200, "height": 80}, "visual": {"visualType": vtype, "objects": objs, "visualContainerObjects": vc_objs}}
        )
        containers.append({"config": json.dumps({"name": f"v{i:02d}", "singleVisual": {"visualType": vtype, "objects": objs, "vcObjects": vc_objs}})})
    legacy = {
        "config": json.dumps({"themeCollection": collection}),
        "sections": [{"name": "P1", "displayName": "Overview", "config": json.dumps({"objects": page_objects or {}}), "visualContainers": containers}],
    }
    return pbir, legacy, themes


def test_v131_report_theme_resolution_all_ingestion_paths() -> None:
    """#35: theme JSON survives all ingestion paths (3 theme folders, 512 KB cap, no binaries) and resolves base + custom."""
    import base64
    import zipfile
    from unittest.mock import patch

    from pbi_catalog.api import HttpResponse
    from pbi_catalog.report_parser import (
        LAYOUT_VERSION,
        _collect_dir_theme_jsons,
        _collect_pbix_theme_jsons,
        parse_legacy_report_json,
        parse_pbip_report_dir,
        parse_pbix_report,
    )
    from pbi_catalog.report_style import (
        DEFAULT_REPORT_THEME,
        MAX_THEME_JSON_BYTES,
        _resolve_pbi_color,
        _sanitize_hex_color,
        default_theme_context,
        resolve_theme_context,
    )

    assert LAYOUT_VERSION == 5
    oversized = json.dumps({"dataColors": ["#BAD000"], "pad": "x" * MAX_THEME_JSON_BYTES})
    topojson = json.dumps({"type": "Topology", "objects": {}})
    pbir, legacy, themes = _look_sources([("card", {}, {})], extra_files={"StaticResources/RegisteredResources/map.json": topojson})

    def _check(layout: dict, label: str) -> None:
        theme = layout["theme"]
        assert layout["version"] == 5 and layout["pages"], label
        assert theme["name"] == "Contoso Secret Brand", (label, theme)
        assert theme["data_colors"] == _LOOK_CUSTOM_THEME["dataColors"][:8], (label, theme)
        assert theme["table_accent"] == "#0F6B66" and theme["good"] == "#1AAB40" and theme["font_family"] == "DIN", (label, theme)
        assert theme["visual_border"] == "#CCDDEE" and theme["visual_radius"] == 20 and theme["page_bg"] == "#F3F4F6", (label, theme)
        assert not any(k.startswith("_") for k in theme), label

    # 1. Fabric getDefinition: with and without a report/ prefix, any case, all theme folders, size cap before decoding.
    b64 = lambda txt: base64.b64encode(txt.encode()).decode()
    client = PowerBiReadOnlyClient(TokenProvider(mode="token", manual_token="dummy"))
    dropped = {
        "StaticResources/RegisteredResources/logo.png": "png",
        "StaticResources/RegisteredResources/logo.svg": "<svg/>",
        "StaticResources/RegisteredResources/nested/other.json": "{}",
        "StaticResources/SharedResources/Other/x.json": "{}",
        "CustomVisuals/x/resources/visual.json": "{}",
        "StaticResources/RegisteredResources/A_huge.json": oversized,
    }
    kept = {
        "report/staticresources/registeredresources/lower.json": "{}",
        "Report/StaticResources/SharedResources/BuiltInThemes/Executive.json": "{}",
    }
    body = json.dumps({"definition": {"parts": [{"path": p, "payload": b64(t)} for p, t in {**pbir, **dropped, **kept}.items()]}})
    with patch.object(client, "request", return_value=HttpResponse(200, {}, body)):
        fetched = client.get_report_definition_files("ws", "rep")
    assert set(fetched) == set(pbir) | set(kept), sorted(set(fetched) ^ (set(pbir) | set(kept)))
    _check(parse_report_definition_files(fetched), "getDefinition PBIR")
    _check(parse_report_definition_files({"report.json": json.dumps(legacy), **themes}), "getDefinition PBIR-Legacy")

    tmp = Path(tempfile.mkdtemp(prefix="pbidoc_look_"))
    try:
        # 2. PBIX, classic Report/Layout and PBIR inside PBIX
        for label, entries in (
            ("PBIX classic", {"Report/Layout": json.dumps(legacy).encode("utf-16-le")}),
            ("PBIX PBIR", {f"Report/{k}": v.encode() for k, v in pbir.items() if k.startswith("definition/")}),
        ):
            pbix = tmp / "r.pbix"
            with zipfile.ZipFile(pbix, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("Report/StaticResources/SharedResources/BuiltInThemes/Brand123.json", oversized)
                zf.writestr("Report/StaticResources/RegisteredResources/logo.png", b"\x89PNG")
                for name, raw in {**entries, **{f"Report/{k}": v.encode() for k, v in themes.items()}}.items():
                    zf.writestr(name, raw)
            _check(parse_pbix_report(pbix), label)
            with zipfile.ZipFile(pbix) as zf:
                assert set(_collect_pbix_theme_jsons(zf, set(zf.namelist()))) == {f"Report/{k}" for k in themes}, "oversized or binary resource was read"

        # 3. .Report folders, PBIR and PBIR-Legacy
        for label, files in (("PBIP PBIR", pbir), ("PBIP Legacy", {"report.json": json.dumps(legacy), **themes})):
            rdir = tmp / label / "R.Report"
            for rel, txt in {**files, "StaticResources/SharedResources/BuiltInThemes/Brand123.json": oversized}.items():
                (rdir / rel).parent.mkdir(parents=True, exist_ok=True)
                (rdir / rel).write_text(txt, encoding="utf-8")
            (rdir / "StaticResources/RegisteredResources/logo.png").write_bytes(b"\x89PNG")
            _check(parse_pbip_report_dir(rdir), label)
            assert set(_collect_dir_theme_jsons(rdir)) == set(themes), "oversized or binary resource was read"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # 4. Resolution rules: resource package item path, single real theme, and no guess between several candidates
    reg = "Report/StaticResources/RegisteredResources/"
    red, blue = json.dumps({"dataColors": ["#FF0000"]}), json.dumps({"dataColors": ["#0000FF"]})
    first = lambda coll, pkgs, files: resolve_theme_context(coll, pkgs, files)["data_colors"][0]
    named = {"customTheme": {"name": "Brand"}}
    pkgs = [{"resourcePackage": {"type": 1, "items": [{"type": 100, "name": "Brand", "path": "file9.json"}]}}]
    assert first(named, pkgs, {reg + "file9.json": red, reg + "b.json": blue}) == "#FF0000"
    assert first(named, None, {reg + "x.json": red, reg + "map.json": topojson}) == "#FF0000"
    assert first(named, None, {reg + "x.json": red, reg + "y.json": blue}) == "#118DFF"
    assert first(None, None, {reg + "x.json": red}) == "#FF0000"
    assert first({"baseTheme": {"name": "CY24SU08"}}, None, {reg + "leftover.json": red}) == "#118DFF"
    assert first(named, None, {reg + "Brand.json": "{broken"}) == "#118DFF"
    assert first(named, None, {reg + "Brand.json": oversized}) == "#118DFF"
    assert parse_legacy_report_json({"sections": []})["theme"] == DEFAULT_REPORT_THEME

    # 5. ThemeDataColor math (indexes beyond the 8 stored colors still resolve) and strict color validation
    ctx = resolve_theme_context(named, None, {reg + "Brand.json": json.dumps(_LOOK_CUSTOM_THEME)})
    assert _resolve_pbi_color(_look_tdc(0), ctx) == "#FFFFFF" and _resolve_pbi_color(_look_tdc(1), ctx) == "#252423"
    for idx in range(2, 10):
        assert _resolve_pbi_color(_look_tdc(idx), ctx) == _LOOK_CUSTOM_THEME["dataColors"][idx - 2]
    assert _resolve_pbi_color(_look_tdc(10), ctx) == "#ABCDEF"
    plain = {**default_theme_context(), "data_colors": ["#406080"]}
    assert _resolve_pbi_color(_look_tdc(2, -0.25), plain) == "#304860"
    assert _resolve_pbi_color(_look_tdc(2, 0.4), plain) == "#8CA0B3"
    assert _resolve_pbi_color(_look_tdc(2, -7), plain) == "#000000"
    assert _resolve_pbi_color({"solid": {"color": {"expr": {"Measure": {"Property": "Color"}}}}}, plain) == ""
    assert _resolve_pbi_color({"solid": {"color": "#abc"}}, plain) == "#aabbcc"
    assert _sanitize_hex_color("#11223344") == "#112233"
    for evil in ("'#fff\" onload=\"alert(1)'", '#fff" onload="alert(1)', "#12345", "red", "url(#x)", "#FFFFFF\n<script>", None, 7, {}):
        assert _sanitize_hex_color(evil) == "", evil
    print("  [v1.3.1] #35 report theme: 5 ingestion paths, 3 theme folders, 512 KB cap, name-first resolution, ThemeDataColor math: OK")


def test_v131_report_page_and_visual_style_extraction() -> None:
    """#35: sparse page and visual styles are identical for PBIR and PBIR-Legacy, base state only."""
    default_state = {"id": "default"}
    run = lambda txt, **ts: {"value": txt, "textStyle": ts}
    field = {"expr": {"Column": {"Expression": {"SourceRef": {"Entity": "T"}}, "Property": "Label"}}}
    cases: list[tuple[str, dict, dict, dict, str]] = [
        # Container chrome
        (
            "barChart",
            {"dataPoint": [_look_props(fill=_look_tdc(3))]},
            {
                "background": [_look_props(show=_look_lit("true"), color=_look_hex("#EEF2F6"), transparency=_look_lit("20D"))],
                "border": [_look_props(show=_look_lit("true"), color=_look_tdc(2), radius=_look_lit("80L"))],
                "dropShadow": [_look_props(show=_look_lit("true"))],
                "divider": [_look_props(show=_look_lit("true"), color=_look_hex("#DDD"))],
                "title": [
                    _look_props(
                        fontColor=_look_hex("#0F4C4C"), background=_look_hex("#F0F0F0"), alignment=_look_lit("'center'"), fontSize=_look_lit("'14'"), bold=_look_lit("true")
                    )
                ],
                "subTitle": [_look_props(text=_look_lit("'It''s fine'"))],
            },
            {
                "bg_show": True, "bg_color": "#EEF2F6", "bg_alpha": 0.8, "border_show": True, "border_color": "#0F6B66", "border_radius": 24,
                "shadow": True, "divider_show": True, "divider_color": "#DDDDDD", "title_color": "#0F4C4C", "title_bg": "#F0F0F0", "title_align": "center",
                "title_size": 14, "title_bold": True, "subtitle": "It's fine", "accent_color": "#1E40AF",
            },
            "",
        ),
        # Switched-off chrome drops the settings that no longer show; per-category colors are not an accent
        (
            "columnChart",
            {"dataPoint": [_look_props({"data": [{}]}, fill=_look_hex("#FF0000")), _look_props({"data": [{}]}, fill=_look_hex("#00FF00"))]},
            {
                "title": [_look_props(show=_look_lit("false"), fontColor=_look_hex("#111111"))],
                "background": [_look_props(show=_look_lit("false"), color=_look_hex("#111111"))],
                "subTitle": [_look_props(show=_look_lit("false"), text=_look_lit("'hidden'"))],
            },
            {"title_show": False, "bg_show": False},
            "",
        ),
        # Shape: `show` and text live in different entries, hover state never wins
        (
            "shape",
            {
                "shape": [_look_props(tileShape=_look_lit("'rectangleRounded'"), rectangleRoundedCurve=_look_lit("12L"))],
                "fill": [_look_props(show=_look_lit("true")), _look_props(default_state, fillColor=_look_hex("#134E4A"), transparency=_look_lit("0D")), _look_props({"id": "hover"}, fillColor=_look_hex("#FF0000"))],
                "outline": [_look_props(show=_look_lit("true")), _look_props(default_state, lineColor=_look_hex("#99AABB"), weight=_look_lit("2D"))],
                "text": [_look_props(default_state, text=_look_lit("'Header'"), fontColor=_look_hex("#FFFFFF"), fontSize=_look_lit("18D"), bold=_look_lit("true"), horizontalAlignment=_look_lit("'left'")), _look_props(show=_look_lit("true"))],
            },
            {},
            {
                "shape_round": 12, "shape_type": "roundedRectangle", "fill_show": True, "fill_color": "#134E4A", "fill_alpha": 1.0, "line_show": True,
                "line_color": "#99AABB", "line_weight": 2, "text_color": "#FFFFFF", "text_size": 18, "text_bold": True, "text_align": "left",
            },
            "Header",
        ),
        ("shape", {"text": [_look_props(show=_look_lit("false")), _look_props(default_state, text=_look_lit("'Off'"))]}, {}, {}, ""),
        (
            "basicShape",
            {
                "general": [_look_props(shapeType=_look_lit("'oval'"))],
                "fill": [_look_props(show=_look_lit("true"), fillColor=_look_tdc(2, -0.5), transparency=_look_lit("30D"))],
                "line": [_look_props(lineColor=_look_hex("#000000"), weight=_look_lit("3D"), roundEdge=_look_lit("15L"))],
            },
            {},
            {"shape_round": 15, "shape_type": "oval", "fill_show": True, "fill_color": "#083633", "fill_alpha": 0.7, "line_color": "#000000", "line_weight": 3},
            "",
        ),
        ("basicShape", {"line": [_look_props(lineColor=_look_hex("#000000"), transparency=_look_lit("100D"))]}, {}, {"line_show": False}, ""),
        # Textbox: first non-empty run, no background unless the report sets one
        (
            "textbox",
            {"general": [_look_props(paragraphs=[{"textRuns": [run(" ")]}, {"horizontalTextAlignment": "right", "textRuns": [run("Sales overview", color="#0F4C4C", fontSize="20pt", fontWeight="bold")]}])]},
            {},
            {"text_color": "#0F4C4C", "text_size": 20, "text_bold": True, "text_align": "right"},
            " \nSales overview",
        ),
        (
            "actionButton",
            {
                "text": [_look_props(show=_look_lit("true")), _look_props(default_state, text=_look_lit("'Go'"), fontColor=_look_hex("#FFFFFF")), _look_props({"id": "hover"}, text=_look_lit("'Hovered'"))],
                "fill": [_look_props(show=_look_lit("true")), _look_props(default_state, fillColor=_look_hex("#0F6B66"))],
            },
            {},
            {"fill_show": True, "fill_color": "#0F6B66", "text_color": "#FFFFFF", "button_text": "Go"},
            "",
        ),
        ("actionButton", {"text": [_look_props(text=field)]}, {}, {}, ""),
        ("slicer", {"data": [_look_props(mode=_look_lit("'Dropdown'"))]}, {}, {"slicer_mode": "dropdown"}, ""),
        ("slicer", {"data": [_look_props(mode=_look_lit("'Basic'"))]}, {}, {"slicer_mode": "list"}, ""),
        ("slicer", {"data": [_look_props(mode=_look_lit("'Basic'"))], "general": [_look_props(orientation=_look_lit("1D"))]}, {}, {"slicer_mode": "tiles"}, ""),
        ("slicer", {"data": [_look_props(mode=_look_lit("'Between'"))]}, {}, {"slicer_mode": "range"}, ""),
        ("advancedSlicerVisual", {}, {}, {"slicer_mode": "tiles"}, ""),
        # Table headers: own colors first, theme header colors otherwise
        ("tableEx", {"columnHeaders": [_look_props(backColor=_look_hex("#222222"))]}, {}, {"header_bg": "#222222", "header_color": "#FFFFFF"}, ""),
        ("pivotTable", {}, {}, {"header_bg": "#0B3D3A", "header_color": "#FFFFFF"}, ""),
        ("card", {}, {}, {}, ""),
    ]
    pbir, legacy, themes = _look_sources([c[:3] for c in cases])
    for label, files in (("PBIR", pbir), ("PBIR-Legacy", {"report.json": json.dumps(legacy), **themes})):
        layout = parse_report_definition_files(files)
        visuals = layout["pages"][0]["visuals"]
        assert len(visuals) == len(cases)
        for vis, (vtype, _objs, _vc, want, text) in zip(visuals, cases):
            assert vis.get("style", {}) == want, f"[{label}] {vtype}: {vis.get('style')} != {want}"
            assert ("style" in vis) == bool(want), f"[{label}] {vtype}: empty style must be omitted"
            assert vis.get("text", "") == text, f"[{label}] {vtype}: {vis.get('text')!r}"
        assert visuals[2]["decorative"] is True and visuals[2]["fields"] == []
        assert "style" not in layout["pages"][0]

    # Page background, transparency, wallpaper fallback, and the theme's own page transparency (100 = invisible)
    page_cases = [
        ({"background": [_look_props(color=_look_hex("#EEF2F6"), transparency=_look_lit("0D"))]}, {"bg_color": "#EEF2F6", "bg_alpha": 1.0}),
        ({"background": [_look_props(color=_look_tdc(2), transparency=_look_lit("85D"))]}, {"bg_color": "#0F6B66", "bg_alpha": 0.15}),
        (
            {"background": [_look_props(color=_look_hex("#EEF2F6"), transparency=_look_lit("100D"))], "outspace": [_look_props(color=_look_hex("#102030"))]},
            {"bg_color": "#102030", "bg_alpha": 1.0},
        ),
        ({"background": [_look_props(color=_look_hex("#EEF2F6"))]}, None),
        ({"background": [_look_props(transparency=_look_lit("0D"))]}, None),
    ]
    for page_objects, want_page in page_cases:
        pbir, legacy, themes = _look_sources([], page_objects)
        for files in (pbir, {"report.json": json.dumps(legacy), **themes}):
            assert parse_report_definition_files(files)["pages"][0].get("style") == want_page, page_objects
    print("  [v1.3.1] #35 page + visual style extraction (PBIR = PBIR-Legacy, default state only, sparse): OK")


def test_v131_report_style_privacy_rescan_and_fault_isolation() -> None:
    """#35: no style text leaks from anonymous or redacted output, v4 layouts are refetched, bad styles never break parsing."""
    from unittest.mock import patch

    text = lambda val: [_look_props(show=_look_lit("true"), text=_look_lit(f"'{val}'"))]
    visuals = [
        ("shape", {"text": text("LEAK_SHAPE"), "fill": [_look_props(fillColor=_look_hex("#134E4A"))]}, {}),
        ("actionButton", {"text": text("LEAK_BUTTON password=hunter2secret")}, {}),
        ("card", {}, {"subTitle": text("LEAK_SUBTITLE")}),
    ]
    pbir, _legacy, _themes = _look_sources(visuals)
    layout = parse_report_definition_files(pbir)
    assert layout["pages"][0]["visuals"][0]["text"] == "LEAK_SHAPE"
    assert "hunter2secret" not in json.dumps(layout), "Secrets in button labels must be masked at parse time"

    red = redact_report_layout_literals(layout)
    blob = json.dumps(red)
    assert "LEAK_" not in blob and "Contoso Secret Brand" not in blob
    r_shape, r_button, r_card = red["pages"][0]["visuals"]
    assert r_shape["text"] == "<redacted in anonymous export>" and r_shape["style"]["fill_color"] == "#134E4A"
    assert r_button["style"]["button_text"] == "<redacted>" and r_card["style"]["subtitle"] == "<redacted>"
    assert red["theme"]["name"] == "Custom theme" and red["theme"]["data_colors"] == layout["theme"]["data_colors"]
    assert redact_report_layout_literals({"theme": {"name": "Power BI Default"}})["theme"]["name"] == "Power BI Default"
    assert redact_report_layout_literals({"theme": {"name": ""}})["theme"]["name"] == ""
    # Operators stay readable, values never survive
    conds = ["Dim C[Country] <> 'Secret'", "F[Qty] >= 5 and F[Qty] < 9", "F[Qty] <> 7", "F[Name] contains Secret"]
    assert redact_report_layout_literals({"report_filters": conds})["report_filters"] == [
        "Dim C[Country] <> '<redacted>'", "F[Qty] >= <redacted> and F[Qty] < <redacted>", "F[Qty] <> <redacted>", "F[Name] contains <redacted>"
    ]
    # Two values that start with an apostrophe, and records without a value list (multi-word values)
    tail = redact_report_layout_literals({"report_filters": ["(S[City] contains 's-Gravenhage or S[City] contains 's-Hertogenbosch)"]})["report_filters"][0]
    assert "Hertogenbosch" not in tail and "Gravenhage" not in tail, tail
    active = redact_report_layout_literals({"broken_active_filters": [{"ref": "T[Customer]", "condition": "T[Customer] = Acme Holding Secret"}]})
    assert active["broken_active_filters"][0]["condition"] == "T[Customer] <redacted>"
    from pbi_catalog.report_style import _textbox_style

    px_run = {"general": [{"properties": {"paragraphs": [{"textRuns": [{"value": "Title", "textStyle": {"fontSize": "24px"}}]}]}}]}
    assert _textbox_style(px_run, {})["text_size"] == 18, "24 px is 18 pt"

    tmp = Path(tempfile.mkdtemp(prefix="pbidoc_look_priv_"))
    try:
        store = CatalogStore(tmp)
        state = store.load()
        state["workspaces"]["ws-1"] = {"id": "ws-1", "name": "Analytics"}
        state["models"]["ds-1"] = {"id": "ds-1", "name": "Sales", "workspace_id": "ws-1", "workspace": "Analytics", "definition_status": "ok"}
        rep_base = {"dataset_id": "ds-1", "workspace_id": "ws-1", "workspace": "Analytics", "report_type": "PowerBIReport", "layout_status": "ok"}
        state["reports"]["rep-4"] = {**rep_base, "id": "rep-4", "name": "Cached v4", "layout_version": 4}
        state["reports"]["rep-5"] = {**rep_base, "id": "rep-5", "name": "Current v5", "layout_version": 5}
        store.save(state)
        store.write_tmdl_bundle("Sales", "ds-1", {"definition/model.tmdl": "model Model\n", "definition/tables/T.tmdl": "table T\n\tcolumn C\n\t\tdataType: string\n"})

        # Incremental rescan refreshes the v4 layout only
        client = PowerBiReadOnlyClient(TokenProvider(mode="token", manual_token="dummy"))
        with patch.object(client, "get_report_definition_files", return_value=pbir) as fetch:
            scanner = WorkspaceScanner(client, store, log_fn=lambda _m: None)
            scanner.scan_report_definitions(workspace_ids=["ws-1"])
            assert [c.args for c in fetch.call_args_list] == [("ws-1", "rep-4")]
            assert store.load()["reports"]["rep-4"]["layout_version"] == 5
            scanner.scan_report_definitions(workspace_ids=["ws-1"])
            assert fetch.call_count == 1
        assert store.read_report_layout("rep-4")["theme"]["name"] == "Contoso Secret Brand"

        # Anonymous portal and redacted MCP output carry none of the authored text
        site = tmp / "anon_site"
        generate_portal(store, output_dir=site, anonymous=True)
        for f in site.rglob("*"):
            if f.is_file():
                raw = f.read_text(encoding="utf-8", errors="ignore")
                assert "LEAK_" not in raw and "Contoso Secret Brand" not in raw, f"{f.name} leaks report text"
        resp = CatalogMcpEngine(store).call_tool("pbi_inspect_report_layout", {"redact_literals": True})
        assert "Overview" in json.dumps(resp) and "LEAK_" not in json.dumps(resp) and "Contoso Secret Brand" not in json.dumps(resp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # Malformed theme and style nodes degrade to defaults; the visual, its fields, and its title stay intact
    junk: list = [None, 5, "x", [], [None], [{}], [{"properties": None}], [{"properties": 7, "selector": "s"}], {"a": 1}]
    junk += [[_look_props(show=n, color=n, fillColor=n, text=n, transparency=n, radius=n, weight=n, paragraphs=n, mode=n, fill=n)] for n in (None, [], {}, "NaN", float("nan"), {"solid": 3}, {"expr": []}, {"expr": {"Literal": 4}}, {"solid": {"color": {"expr": {"ThemeDataColor": {"ColorId": "x", "Percent": []}}}}})]
    names = ("background", "border", "dropShadow", "divider", "subTitle", "shape", "fill", "outline", "line", "text", "data", "general", "dataPoint", "columnHeaders")
    query = {"queryState": {"Values": {"projections": [{"field": {"Column": {"Expression": {"SourceRef": {"Entity": "T"}}, "Property": "C"}}}]}}}
    for node in junk:
        for vtype in ("shape", "basicShape", "actionButton", "barChart", "tableEx"):
            objs = {n: node for n in names}
            vis_json = {"name": "v", "visual": {"visualType": vtype, "query": query, "objects": objs, "visualContainerObjects": {**objs, "title": [_look_props(text=_look_lit("'Kept'"))]}}}
            theme_json = {"name": node, "dataColors": node, "background": node, "textClasses": node, "visualStyles": {"*": {"*": objs}, "page": node}}
            out = parse_report_definition_files(
                {
                    "definition/report.json": json.dumps({"themeCollection": {"baseTheme": node, "customTheme": {"name": "T"}}, "resourcePackages": node}),
                    "definition/pages/P1/page.json": json.dumps({"displayName": "Overview", "objects": {"background": node, "outspace": node}}),
                    "definition/pages/P1/visuals/v/visual.json": json.dumps(vis_json),
                    "StaticResources/RegisteredResources/T.json": json.dumps(theme_json),
                }
            )
            vis = out["pages"][0]["visuals"][0]
            assert vis["title"] == "Kept" and [f["ref"] for f in vis["fields"]] == ["T[C]"], (vtype, node)
            assert out["theme"]["data_colors"] == ["#118DFF", "#12239E", "#E66C37", "#6B007B", "#E044A7", "#744EC2", "#D9B300", "#D64550"], (vtype, node)
    print("  [v1.3.1] #35 privacy (anonymous portal, MCP, layout), v4 -> v5 rescan, malformed style fault isolation: OK")


def test_v131_xray_report_look_renderer() -> None:
    """#35: registry passes theme/style, and the drawer renders Report Look next to an unchanged wireframe."""
    import copy
    import hashlib
    import re
    import shutil
    import subprocess

    from pbi_catalog.help_content import HELP_LEGENDS
    from pbi_catalog.portal_widgets import V11_WIDGETS_CSS, XRAY_DRAWER_JS, build_report_xray_entry
    from pbi_catalog.report_parser import redact_report_layout_literals

    def _vis(vtype: str, label: str, title: str, box: tuple, fields: list | None = None, **extra) -> dict:
        x, y, w, h = box
        return {"type": vtype, "type_label": label, "title": title, "x": x, "y": y, "width": w, "height": h, "fields": fields or [], **extra}

    def _fld(role: str, name: str, broken: bool = False) -> dict:
        return {"role": role, "binding_kind": "data", "display": name, "property": name, "ref": f"T[{name}]", "broken": broken}

    visuals_v4 = [
        _vis("shape", "Shape", "", (0, 0, 1280, 60), decorative=True, z=0),
        _vis("textbox", "Text Box", "", (24, 8, 620, 44), decorative=True, z=1, text="Sales <Overview>"),
        _vis("slicer", "Slicer", "Year", (24, 72, 404, 60), [_fld("Values", "Year")], z=2),
        _vis("clusteredColumnChart", "Clustered Column", "Rebate by Customer", (24, 246, 404, 222), [_fld("Category", "Customer"), _fld("Y", "Rebate", True)], z=3, broken_refs=["T[Rebate]"]),
        _vis("tableEx", "Table", "", (440, 246, 816, 222), [_fld("Values", "Order No"), _fld("Values", "Region")], z=4),
        # An opaque shape on top must not hide the broken warning
        _vis("shape", "Shape", "", (10, 240, 420, 240), decorative=True, z=5),
        _vis("group", "Visual Group", "KPIs", (0, 0, 0, 0), z=0),
        _vis("card", "Card", "Zero", (9000, 9000, 0, 0), [_fld("Values", "Net Sales")], z=6),
    ]
    layout_v4 = {"version": 4, "pages": [{"name": "Overview", "width": 1280, "height": 720, "visuals": visuals_v4}]}
    layout_v5 = copy.deepcopy(layout_v4)
    layout_v5["version"] = 5
    layout_v5["theme"] = {"name": "Contoso Internal", "data_colors": ["#0F766E", "#1D4ED8"], "table_accent": "#0F766E", "page_bg": "#F1F5F4", "font_family": "Segoe UI"}
    pg5 = layout_v5["pages"][0]
    pg5["style"] = {"bg_color": "#EEF2F6", "bg_alpha": 1.0}
    pg5["visuals"][0]["style"] = {"fill_show": True, "fill_color": "#134E4A"}
    pg5["visuals"][1]["style"] = {"text_size": 20.0, "text_bold": True}
    pg5["visuals"][3]["style"] = {"border_show": True, "border_color": '#fff" onload="alert(1)', "subtitle": "Secret subtitle"}
    pg5["visuals"][5]["style"] = {"fill_show": True, "fill_color": "#CBD5E1"}

    def _entry(layout: dict, anonymous: bool = False) -> dict:
        return build_report_xray_entry(
            rep={"id": "r1", "name": "Sales", "workspace": "WS", "layout": layout},
            model_name="M", model_slug="m", model_workspace="WS", highlight_dax_fn=lambda e: e, anonymous=anonymous,
        )

    # 1. Registry: theme without its name, sparse page and visual styles, nothing extra for old layouts
    entry5 = _entry(layout_v5)
    assert entry5["theme"]["data_colors"] == ["#0F766E", "#1D4ED8"] and "name" not in entry5["theme"]
    assert "Contoso Internal" not in json.dumps(entry5)
    assert layout_v5["theme"]["name"] == "Contoso Internal", "The source layout must not be modified"
    assert entry5["pages"][0]["style"] == {"bg_color": "#EEF2F6", "bg_alpha": 1.0}
    assert entry5["pages"][0]["visuals"][0]["style"]["fill_color"] == "#134E4A"
    assert "style" not in entry5["pages"][0]["visuals"][2]
    entry4 = _entry(layout_v4)
    assert "theme" not in entry4 and "style" not in entry4["pages"][0]
    assert all("style" not in v for v in entry4["pages"][0]["visuals"])
    anon = json.dumps(_entry(layout_v5, anonymous=True))
    assert "Sales <Overview>" not in anon and "Contoso Internal" not in anon and "#134E4A" in anon

    # 2. Classic wireframe renderer is byte-identical to v1.3.0
    js = XRAY_DRAWER_JS
    start = js.index("    function renderWireframeSvg(pg, visuals) {")
    wire = js[start : js.index("\n    }\n", start) + 7]
    assert hashlib.sha256(wire.encode("utf-8")).hexdigest() == "7953690db16604cffe08a51364aa8765c4d6b012e3afcc8a5ab5c6be8c0a2b0b", "renderWireframeSvg must not change"

    # 3. Toggle, persistence, contrast helpers and preserved drawer hooks
    for needle in (
        'data-xray-view-mode="', '["report", "Report Look"', '["wireframe", "Wireframe"', "aria-pressed", '"pbi_xray_view_mode"',
        "function renderReportLookSvg(pg, visuals, theme, unitsPerPx)", "function renderPageCanvasSvg(", "function safeHex(",
        "function contrastRatio(", "function pickContrastText(", "data-xray-vis=", "data-xray-broken-go", "is-broken-pulse", "data-xray-toggle-hidden",
    ):
        assert needle in js, needle
    look = js[js.index("var VIEW_MODE_KEY") : js.index("function renderDrawerContent()")]
    assert look.count("window.localStorage") == 2
    for line in look.splitlines():
        assert "window.localStorage" not in line or line.strip().startswith("try {"), line
    # Portal dark mode never recolours the report canvas: only the selection ring follows the portal accent
    renderer = look[look.index("function renderReportLookSvg") : look.index("function canvasKey")]
    assert renderer.count("var(--") == 1 and 'stroke="var(--accent)"' in renderer
    assert ".xray-mode-toggle button:focus-visible" in V11_WIDGETS_CSS
    assert [it["swatch"] for it in HELP_LEGENDS["xray"]["items"]] == ["ok", "bad", "warn", "dim"]

    # 4. Render for real when Node is available (GitHub runners and most dev machines have it)
    node = shutil.which("node")
    if not node:
        return
    helpers = js[js.index("    function escHtml(s)") : js.index("    var registry = {};")]
    core = js[js.index("    var VIEW_MODE_KEY") : js.index("    function canvasKey(item)")]
    redacted = redact_report_layout_literals(layout_v5)
    cases = [{"pg": lay["pages"][0], "theme": lay.get("theme")} for lay in (layout_v5, layout_v4, redacted)]
    cases.append({"pg": {"name": "Empty", "visuals": []}, "theme": None})
    program = (
        "var window = {}, document = {}, registry = {}, activeItemId = '', activePageIdx = 0, activeVisIdx = 3, pulseBrokenOnce = true;\n"
        + helpers + core
        + "\nvar cases = " + json.dumps(cases) + ";"
        + "\nvar out = cases.map(function (c) { pulseBrokenOnce = true; return renderReportLookSvg(c.pg, c.pg.visuals, c.theme, 1280 / 532); });"
        + "\nconsole.log(JSON.stringify({ svg: out, colors: [safeHex('#abc', 'x'), safeHex('#0F766E', 'x'), safeHex('red', 'x'), safeHex('#fff\" onload=\"x', 'x'), safeHex('#12345', 'x')],"
        + " ratio: contrastRatio('#000000', '#FFFFFF'), picks: ['#134E4A', '#FFFFFF', '#808080', '#118DFF', '#FEE9E9'].map(function (b) { return contrastRatio(b, pickContrastText(b)); }),"
        + " kept: pickContrastText('#FFFFFF', '#1D4ED8'), replaced: pickContrastText('#FFFFFF', '#FFFFFF') }));"
    )
    # The program goes through stdin: it is longer than a Windows command line allows
    proc = subprocess.run([node, "-"], input=program, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr[:800]
    res = json.loads(proc.stdout)
    assert res["colors"] == ["#aabbcc", "#0F766E", "x", "x", "x"]
    assert round(res["ratio"], 1) == 21.0 and min(res["picks"]) >= 4.5
    assert res["kept"] == "#1D4ED8" and res["replaced"] == "#1E293B"

    svg5, svg4, svg_red, svg_empty = res["svg"]
    for svg in res["svg"]:
        assert svg.startswith('<svg class="xray-look-svg" viewBox="0 0 532 ') and "NaN" not in svg and "undefined" not in svg
        assert "onload" not in svg
        assert all(float(part.split('"', 1)[0]) >= 9 for part in svg.split('font-size="')[1:]), "Text below 9 px"
    assert svg_empty.count("data-xray-vis") == 0
    for svg in (svg5, svg4, svg_red):
        assert svg.count('<g class="xray-vis-group') == len(visuals_v4)
        assert svg.count("is-broken-pulse") == 1 and 'fill="#FEE9E9"' in svg
        # Broken warning and selection ring are drawn after every visual, in a layer that ignores the pointer
        overlay = svg.rindex('<g pointer-events="none">')
        assert overlay > svg.rindex('<g class="xray-vis-group') and svg.index('class="xray-look-broken') > overlay and svg.index('class="xray-look-ring"') > overlay
    assert 'fill="#eef2f6"' in svg5.lower() and "#134E4A" in svg5
    # A textbox without its own colour turns white on the dark header shape below it
    title = svg5[: svg5.index("Sales &lt;Overview&gt;</text>")].rsplit("<text ", 1)[1]
    assert 'fill="#FFFFFF"' in title, title
    assert "Order No" in svg5 and "Order No" in svg4
    assert "redacted" not in svg_red and ">Text Box<" in svg_red

    # 5. Every extracted style option reaches the drawing (one small page per option)
    dark_band = _vis("shape", "Shape", "", (0, 0, 1280, 150), decorative=True, z=0, style={"fill_show": True, "fill_color": "#0B1F3A"})
    box = (40, 200, 600, 300)
    cat, val = _fld("Category", "Customer"), _fld("Y", "Rebate")
    rockets = "ab" + chr(0x1F680) * 80
    options: dict[str, list[dict]] = {
        "header_bg": [_vis("tableEx", "Table", "", box, [_fld("Values", "Order No")], style={"header_bg": "#123456"})],
        "accent": [_vis("card", "Card", "Total", box, [val], style={"accent_color": "#FF00FF"})],
        "title_off": [_vis("lineChart", "Line", "Hidden heading", box, [cat, val], style={"title_show": False})],
        "button": [_vis("actionButton", "Button", "", (40, 200, 300, 60), decorative=True, style={"button_text": "Open details"})],
        "subtitle": [_vis("lineChart", "Line", "Trend", box, [cat, val], style={"subtitle": "Last twelve months"})],
        "line": [_vis("shape", "Shape", "", (40, 200, 600, 4), decorative=True, style={"shape_type": "line", "line_color": "#AA5500"})],
        "slicer_range": [_vis("slicer", "Slicer", "Date", (40, 200, 500, 200), [_fld("Values", "Date")], style={"slicer_mode": "range"})],
        "slicer_list": [_vis("slicer", "Slicer", "Date", (40, 200, 500, 200), [_fld("Values", "Date")], style={"slicer_mode": "list"})],
        "slicer_small": [_vis("slicer", "Slicer", "Region", (40, 200, 180, 48), [_fld("Values", "Region")], style={"slicer_mode": "dropdown"})],
        "page_image": [_vis("image", "Image", "", (0, 0, 1280, 720), decorative=True)],
        "combo": [_vis("lineClusteredColumnComboChart", "Combo", "Mix", box, [cat, val, _fld("Y2", "Margin")])],
        "scorecard": [_vis("scorecard", "Scorecard", "Goals", box, [cat, val, _fld("Values", "Status")])],
        "banner": [dark_band] + [
            _vis(t, "V", name, b, [val], z=i + 1, style={"bg_show": False})
            for i, (t, name, b) in enumerate((("card", "Total Sales", (30, 60, 280, 240)), ("tableEx", "Orders overview", (400, 100, 500, 400)), ("slicer", "Region", (950, 60, 280, 240))))
        ],
        "tiny_broken": [_vis("image", "Image", "", (0, 0, 10, 10), decorative=True, broken_refs=["T[Gone]"])],
        "full_textbox": [_vis("textbox", "Text", "", (40, 40, 280, 92), decorative=True, text="Average delivery performance by region and carrier for the last twelve months " * 4)],
        "crossing": [_vis("shape", "Shape", "", (0, 0, 1280, 100), decorative=True, style={"fill_show": True, "fill_color": "#0B1F3A"}), _vis("lineChart", "Line", "Average delivery performance by region", (40, 65, 260, 300), [cat, val], style={"bg_show": False})],
        "narrow": [_vis("card", "Card", "", (10, 10, 35, 200), [cat, val]), _vis("slicer", "Slicer", "", (100, 10, 46, 200), [cat], style={"slicer_mode": "list"}), _vis("treemap", "Treemap", "", (200, 10, 45, 200), [cat, val])],
        "emoji": [_vis("lineChart", "Line", rockets, (0, 0, 900, 60), [cat, val])],
    }
    nav_registry = {"rep": {"pages": [{"name": "First"}, {"name": "Second"}]}}
    nav_page = {"name": "Second", "width": 1280, "height": 720, "visuals": [_vis("pageNavigator", "Nav", "", (0, 0, 600, 60), decorative=True)]}
    program2 = (
        "var window = {}, document = {}, registry = " + json.dumps(nav_registry) + ", activeItemId = 'rep', activePageIdx = 0, activeVisIdx = -1, pulseBrokenOnce = false;\n"
        + helpers + core
        + "\nvar opts = " + json.dumps(options) + ", th = {data_colors: ['#0F766E', '#1D4ED8']}, out = {};"
        + "\nObject.keys(opts).forEach(function (k) { out[k] = renderReportLookSvg({name: k, width: 1280, height: 720, visuals: opts[k]}, opts[k], th, 1280 / 532); });"
        + "\nactivePageIdx = 1; var nav = " + json.dumps(nav_page) + "; out.nav = renderReportLookSvg(nav, nav.visuals, th, 1280 / 532);"
        + "\nconsole.log(JSON.stringify(out));"
    )
    proc = subprocess.run([node, "-"], input=program2, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr[:800]
    o = json.loads(proc.stdout)
    assert "#123456" in o["header_bg"] and "#ff14ff" in o["accent"].lower()
    assert "Hidden heading</text>" not in o["title_off"] and "Rebate by" not in o["title_off"]
    assert ">Open details</text>" in o["button"] and ">Last twelve months</text>" in o["subtitle"]
    assert "<line " in o["line"] and 'stroke="#AA5500"' in o["line"]
    assert "<circle" in o["slicer_range"] and "<circle" not in o["slicer_list"]
    assert ">Region</text>" in o["slicer_small"] and o["slicer_small"].count("<path") + o["slicer_small"].count("<polyline") > 0, "A small slicer keeps its dropdown"
    assert "<circle" not in o["page_image"] and "<polyline" in o["combo"]
    assert o["scorecard"].count("<rect") > 12, "A scorecard is drawn as a table"
    band_titles = re.findall(r'fill="(#[0-9A-Fa-f]{6})"[^>]*>(?:Total Sales|Orders overview|Region)</text>', o["banner"])
    assert len(band_titles) == 3 and all(c.upper() == "#FFFFFF" for c in band_titles), band_titles
    tri_x = float(re.search(r'translate\((-?[\d.]+)', o["tiny_broken"][o["tiny_broken"].index("xray-look-broken") :]).group(1))
    assert tri_x >= 0, tri_x
    assert not re.search(r"[\ud800-\udfff]", o["emoji"]), "An emoji title is never cut in half"
    boxes_y = [float(y) for y in re.findall(r'<text [^>]*? y="([\d.]+)"', o["full_textbox"])]
    assert boxes_y and max(boxes_y) <= (40 + 92) / (1280 / 532), "The last line of a full textbox stays inside the box"
    cross = re.findall(r'<text [^>]*fill="(#[0-9A-Fa-f]{6})"', o["crossing"])
    assert len(cross) >= 2 and cross[0].upper() == "#FFFFFF" and cross[1].upper() != "#FFFFFF", cross
    assert not re.search(r'(?:width|height|rx)="-', o["narrow"]), "No negative sizes"
    pills = re.findall(r'<rect [^>]*fill="(#[0-9A-Fa-f]{6})" pointer-events="none"', o["nav"])
    assert pills[1].upper() == "#0F766E" and pills[0].upper() != "#0F766E", pills
    print("  [v1.3.1] X-Ray Report Look: registry, unchanged wireframe, toggle, contrast, broken overlay, style options, redacted and v4 layouts: OK")


def test_v131_table_scroll_never_clips():
    """Table wrappers must scroll instead of clipping, and the 11-column summary table must fit at 1280px."""
    import re
    import tempfile
    from pathlib import Path

    from pbi_catalog.portal import PORTAL_CSS
    from scripts.build_demo_portal import build_demo

    def props(selector: str) -> dict[str, str]:
        """Merged declarations of every top-level rule that lists exactly this selector."""
        css = re.sub(r"/\*.*?\*/", "", PORTAL_CSS, flags=re.S)
        merged: dict[str, str] = {}
        for sels, body in re.findall(r"(?:^|(?<=\}))\s*([^{}@]+)\{([^{}]*)\}", css):
            if selector in [re.sub(r"\s+", " ", s).strip() for s in sels.split(",")]:
                for decl in body.split(";"):
                    if ":" in decl:
                        k, v = decl.split(":", 1)
                        merged[k.strip()] = v.strip()
        return merged

    # 1. A wide table scrolls; it never loses its last column. The two-class rule outranks the
    #    later single-class .sticky-table-scroll rule in portal_widgets.py.
    assert props(".table-scroll").get("overflow-x") == "auto"
    assert props(".table-scroll.sticky-table-scroll").get("overflow-x") == "auto"
    assert props(".sticky-table-scroll").get("overflow-y") == "auto"
    assert props(".sticky-table-scroll table.data-table thead th").get("position") == "sticky"

    # 2. Summary table: words wrap on word boundaries, column minimums leave room for all 11 columns.
    summary = "table.tables-summary-table "
    for cls in ("col-table", "col-endpoint", "col-desc"):
        p = props(f"{summary}td.{cls}")
        assert p.get("word-break") == "normal" and p.get("overflow-wrap") == "anywhere", (cls, p)
    widths = {
        c: int(props(f"{summary}td.{c}")["min-width"].removesuffix("px"))
        for c in ("col-table", "col-connector", "col-endpoint", "col-desc")
    }
    assert widths["col-desc"] >= 130, "Description needs room for ordinary words"
    assert sum(widths.values()) <= 470, f"Text column minimums no longer fit at 1280px: {widths}"
    assert props(f"{summary}th.col-num").get("white-space") == "normal"

    # 3. Generated pages use those classes, and every data table on a model page sits in a scroll wrapper.
    with tempfile.TemporaryDirectory() as td:
        portal = Path(build_demo(Path(td))).parent
        pages = sorted((portal / "models").glob("*.html"))
        assert pages
        for page in pages:
            html = page.read_text(encoding="utf-8")
            table = re.search(r'<table class="data-table tables-summary-table">.*?</table>', html, re.S).group(0)
            rows = table.split("<tbody>", 1)[1].count("<tr")
            assert rows > 0
            for cls in ("col-table", "col-connector", "col-endpoint", "col-desc"):
                assert table.count(f'<td class="{cls}"') == rows, (page.name, cls)
            for m in re.finditer(r'<table class="data-table', html):
                assert "table-scroll" in html[max(0, m.start() - 160) : m.start()], (page.name, m.start())
            # 4. The sidebar search box is 181px wide inside; about 30 characters is the limit.
            ph = re.search(r'id="modelQuickFilter" placeholder="([^"]*)"', html).group(1)
            assert "(Ctrl+K)" in ph and len(ph) <= 26, ph
    print("  [v1.3.1] table wrappers scroll instead of clipping, 11-column summary fits, sidebar placeholder fits: OK")


def test_v131_theme_files_survive_bad_neighbours() -> None:
    """#35 review: a lying zip size, an unreadable neighbour, half an emoji and an unknown shape name never hurt the layout."""
    import zipfile

    from pbi_catalog.report_parser import _collect_dir_theme_jsons, _collect_pbix_theme_jsons
    from pbi_catalog.report_style import MAX_THEME_JSON_BYTES, _resolve_pbi_text, extract_visual_style

    lit = lambda v: {"expr": {"Literal": {"Value": v}}}  # noqa: E731
    assert _resolve_pbi_text(lit("'Hi \ud83d'")) == "Hi"
    shape = lambda name: {"general": [{"properties": {"shapeType": lit(f"'{name}'")}}]}  # noqa: E731
    assert (extract_visual_style("basicShape", shape("CANKIND"), {}, {})[0] or {}).get("shape_type") is None
    assert extract_visual_style("basicShape", shape("oval"), {}, {})[0]["shape_type"] == "oval"

    with tempfile.TemporaryDirectory(prefix="pbidoc_theme_") as td:
        base = Path(td) / "R.Report"
        (base / "StaticResources/SharedResources/BaseThemes").mkdir(parents=True)
        (base / "StaticResources/SharedResources/BaseThemes/B.json").write_text('{"name": "B"}', encoding="utf-8")
        (base / "StaticResources/RegisteredResources/A.json").mkdir(parents=True)  # a folder with a file name cannot be read
        assert list(_collect_dir_theme_jsons(base)) == ["StaticResources/SharedResources/BaseThemes/B.json"]

        big = "Report/StaticResources/SharedResources/BaseThemes/Big.json"
        pbix = Path(td) / "lie.pbix"
        with zipfile.ZipFile(pbix, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(big, " " * (MAX_THEME_JSON_BYTES * 4))
        with zipfile.ZipFile(pbix) as z:
            z.getinfo(big).file_size = 1000
            assert _collect_pbix_theme_jsons(z, {big}) == {}
    print("  [v1.3.1] theme files: bounded read, unreadable neighbour, lone surrogate and shape allowlist: OK")


def test_v131_print_links_and_dark_contrast_contracts() -> None:
    """Print fixes P0-P5, working deep links (QW1) and dark-mode button contrast (QW3). Behaviour is tested in scripts/qa_portal_playwright.py."""
    import re

    from pbi_catalog.export_bundle import SHELL_HTML, SHELL_JS
    from pbi_catalog.portal import PORTAL_COMMON_JS, PORTAL_CSS, _measure_anchor, _table_anchor
    from pbi_catalog.portal_widgets import V11_WIDGETS_CSS
    from pbi_catalog.security import anchor_id
    from pbi_catalog.web_ui import STUDIO_HTML

    # Ids: plain names keep their v1.3.0 id, names that lose characters in the slug get a stable hash
    assert _measure_anchor("Fact Deliveries", "Late Lines") == "m-fact-deliveries-late-lines"
    assert _table_anchor("Dim Calendar") == "t-dim-calendar"
    sales, sales_pct = _measure_anchor("Fact", "Sales"), _measure_anchor("Fact", "Sales %")
    assert sales == "m-fact-sales" and re.fullmatch(r"m-fact-sales-[0-9a-f]{6}", sales_pct)
    assert anchor_id("t-", "Measures") != anchor_id("t-", "_Measures")
    assert anchor_id("m-", "FACT", "sales %") == sales_pct, "Power BI names are case-insensitive"
    assert anchor_id("t-", "\u0417\u0430\u043a\u0430\u0437\u044b") != anchor_id("t-", "\u041a\u043b\u0438\u0435\u043d\u0442\u044b")

    def css_block(css: str, selector: str) -> dict[str, str]:
        body = css[css.index(selector) + len(selector) :].split("{", 1)[1].split("}", 1)[0]
        return {k.strip(): v.strip() for k, v in re.findall(r"(--[\w-]+):\s*([^;]+);", body)}

    # Every colour token of the dark theme has a light value in print
    dark = css_block(PORTAL_CSS, '[data-theme="dark"]')
    print_css = V11_WIDGETS_CSS[V11_WIDGETS_CSS.index("@media print {") :]
    printed = css_block(print_css, ':root, [data-theme="dark"]')
    assert set(dark) <= set(printed), set(dark) - set(printed)
    light = css_block(PORTAL_CSS, ":root")
    for token in ("--fg", "--accent", "--ok", "--warn", "--bad", "--code-fg", "--on-accent"):
        assert printed[token] == light[token], token
    assert 'html[data-print-preset="exec"] #daxListContainer' in print_css
    assert "details.m-script-toggle" in PORTAL_COMMON_JS[PORTAL_COMMON_JS.index("var fullOpenSel") :].split("\n", 1)[0]
    assert 'removeAttribute("data-print-preset")' in PORTAL_COMMON_JS
    assert "prevents split code/tables" not in PORTAL_COMMON_JS
    assert "onCtrlP(e, window)" in SHELL_JS and "onCtrlP(e, view.contentWindow)" in SHELL_JS and 'id="printNote"' in SHELL_HTML

    # Text on the accent colour is readable in both themes, in the portal and in Studio
    def lum(h: str) -> float:
        h = h.lstrip("#")
        h = "".join(c * 2 for c in h) if len(h) == 3 else h
        v = [int(h[i : i + 2], 16) / 255 for i in (0, 2, 4)]
        v = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in v]
        return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]

    def ratio(a: str, b: str) -> float:
        hi, lo = sorted((lum(a), lum(b)), reverse=True)
        return (hi + 0.05) / (lo + 0.05)

    for css in (PORTAL_CSS, STUDIO_HTML):
        for sel in (":root", '[data-theme="dark"]'):
            tok = css_block(css, sel)
            pairs = [("--accent", "--on-accent")] + ([("--ok", "--on-ok"), ("--warn-bg", "--warn"), ("--bad-bg", "--bad")] if css is STUDIO_HTML else [])
            for bg, fg in pairs:
                assert ratio(tok[bg], tok[fg]) >= 4.5, (sel, bg, fg, round(ratio(tok[bg], tok[fg]), 2))
        assert "button, input, select, textarea { font-family: inherit; }" in css
    print("  [v1.3.1] stable unique ids, light print tokens, print presets, Ctrl+P in the single file, readable accent buttons: OK")


def test_v131_redaction_and_names_edge_cases() -> None:
    """Values and names that broke redaction, links or the whole page: ' in (' in a value, brackets, half an emoji, '<!-- <script>'."""
    import re
    import tempfile
    from pathlib import Path

    from pbi_catalog.portal import generate_portal
    from pbi_catalog.portal_widgets import build_report_xray_entry
    from pbi_catalog.report_parser import _fnum, _parse_filters_full
    from pbi_catalog.security import anchor_id, old_anchor_attr
    from pbi_catalog.store import CatalogStore
    from scripts.build_demo_portal import build_demo

    def col(entity: str, prop: str) -> dict:
        return {"Column": {"Expression": {"SourceRef": {"Entity": entity}}, "Property": prop}}

    def lit(value: str) -> dict:
        return {"Literal": {"Value": value}}

    def parse(entity: str, prop: str, condition: dict) -> dict:
        items = _parse_filters_full([{"field": col(entity, prop), "filter": {"Where": [{"Condition": condition}]}}], "report")[1]
        return redact_report_layout_literals({"report_filter_items": items})["report_filter_items"][0] | {"raw": items[0]["condition"]}

    secret = "Made in (EU) Acme Secret Holding"
    for op, extra in (("Comparison", {"ComparisonKind": 0}), ("Contains", {}), ("StartsWith", {})):
        got = parse("Customer", "Name", {"Not": {"Expression": {op: {**extra, "Left": col("Customer", "Name"), "Right": lit(f"'{secret}'")}}}})
        assert secret in got["raw"] and got["raw"].startswith("not ("), got["raw"]
        assert not re.search("EU|Acme|Secret|Holding", got["condition"]) and "Customer[Name]" in got["condition"], got["condition"]
    not_in = parse("Customer", "Name", {"Not": {"Expression": {"In": {"Expressions": [col("Customer", "Name")], "Values": [[lit("'A in (B) C'")], [lit("'D'")]]}}}})
    assert not_in["raw"] == "Customer[Name] not in (A in (B) C, D)" and "not in (<redacted>, <redacted>)" in not_in["condition"], not_in
    # A short value never damages the field name, and a changed text in an old cache keeps only the field
    flag = parse("Dim Level1", "IsCredit1", {"In": {"Expressions": [col("Dim Level1", "IsCredit1")], "Values": [[lit("1L")], [lit("'red'")]]}})
    assert flag["condition"] == "Dim Level1[IsCredit1] in (<redacted>, <redacted>)", flag["condition"]
    old = {"ref": "Customer[Name]", "condition": "Customer[Name] = Made not in (EU) Acme Secret Holding", "values": [secret]}
    assert redact_report_layout_literals({"report_filter_items": [old]})["report_filter_items"][0]["condition"] == "Customer[Name] <redacted>"
    bm = {"filter_values": [secret], "filter_conditions": ["Customer[Name] = Made not in (EU) Acme Secret Holding"]}
    assert redact_report_layout_literals({"bookmarks": [bm]})["bookmarks"][0]["filter_conditions"] == ["<redacted>"]

    assert _fnum("1e999", 160) == 160 and _fnum(None, 720) == 720 and _fnum("x", 5) == 5 and _fnum(12.5, 1) == 12.5
    assert old_anchor_attr("t-", "Dim Calendar") == "" and old_anchor_attr("m-", "Fact", "Sales %") == ' data-old-id="m-fact-sales"'
    field = {"measure_key": "Sales[Sales [net]]", "entity": "Sales", "property": "Sales [net]", "kind": "measure"}
    entry = build_report_xray_entry({"id": "r", "layout": {"pages": [{"name": "P", "visuals": [{"type": "card", "fields": [field]}]}]}}, "Model", "m", "Workspace", str)
    assert entry["pages"][0]["visuals"][0]["fields"][0]["anchor_href"].endswith("#" + anchor_id("m-", "Sales", "Sales [net]"))

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        build_demo(root)
        store = CatalogStore(root)
        layout = store.read_report_layout("r-1")
        visuals = layout["pages"][0]["visuals"]
        visuals[0]["title"], visuals[1]["title"] = "Embed <!-- <script> snippet", "Half \ud83d"
        store.write_report_layout("r-1", layout)
        index = generate_portal(CatalogStore(root), output_dir=root / "out")
        for page in [index, *index.parent.glob("models/*.html")]:
            html = page.read_text(encoding="utf-8")
            assert "<!-- <script>" not in html, page.name
        assert r"Embed \u003c!-- \u003cscript> snippet" in index.read_text(encoding="utf-8")
    print("  [v1.3.1] redaction of excluded values, old caches, bracket names, half emoji and script text in titles: OK")


if __name__ == "__main__":
    test_issue_12_tmdl_table_doc_comment()
    test_secret_masking_and_readonly_guard()
    test_dax_formatter_and_m_steps()
    test_end_to_end_portal_and_mcp()
    test_local_pbix_and_pbip_import_and_cli_file()
    test_web_studio_http_endpoints()
    test_v11_report_xray_star_schema_dataflow_and_dax()
    test_v11_unified_backend_e2e_sharepoint_and_privacy()
    test_v11_clean_slate_single_model_export_and_sharepoint_publisher()
    test_v11_studio_oauth_signin_cancel_and_error_resilience()
    test_v11_crash_resilience_and_fault_isolation()
    test_v11_legacy_v10_cache_detection_and_clean_upgrade()
    test_v11_parallel_scanner_lro_and_progress_telemetry()
    test_v11_column_usage_and_broken_reference_recovery()
    test_start_studio_cmd_batch_launcher()
    test_v12_mcp_server_glama_a_prompts_and_tools()
    test_v12_governance_rls_filters_bookmarks_visuals()
    test_v12_pro_pbix_export_fallback()
    test_v12_fabric_notebooks_ast_and_medallion_lineage()
    test_v12_ui_contracts_and_zero_regression()
    test_issue_30_bracket_and_paren_table_names()
    test_v122_redos_and_governance_precision()
    test_seo_geo_and_mcp_registry_contracts()
    test_v123_correctness_and_hardening()
    test_v13_backend_contracts()
    test_v13_step_b_arrow_service_size_and_ui_contracts()
    test_v13_step_c_cleanup_dialog_and_special_names()
    test_v13_step_d_help_guide_anchors_labels_and_budget()
    test_v13_broken_visual_classification_pbir_and_legacy()
    test_v131_report_theme_resolution_all_ingestion_paths()
    test_v131_report_page_and_visual_style_extraction()
    test_v131_report_style_privacy_rescan_and_fault_isolation()
    test_v131_xray_report_look_renderer()
    test_v131_table_scroll_never_clips()
    test_v131_theme_files_survive_bad_neighbours()
    test_v131_print_links_and_dark_contrast_contracts()
    test_v131_redaction_and_names_edge_cases()
    print("ALL 37 V1.3 TEST SUITES PASSED SUCCESSFULLY!")
