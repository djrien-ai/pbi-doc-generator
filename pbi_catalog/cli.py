"""
Unified Command-Line Interface for PBI Doc Generator v1.2.

Commands:
  pbi-doc-generator                  Launch the Localhost Web Studio (default)
  pbi-doc-generator studio           Launch the Localhost Web Studio
  pbi-doc-generator scan             Scan Power BI Service workspaces, TMDL, Reports, Dataflows & Fabric Notebooks
  pbi-doc-generator portal           Generate offline HTML Documentation & Lineage Portal
  pbi-doc-generator export-site      Export SharePoint Single-File (.html) or Offline Bundle (.zip)
  pbi-doc-generator measure-doc      Export audit-ready End-to-End Measure Specification (.md)
  pbi-doc-generator diff             Compare two semantic models (e.g. PROD vs DEV) for schema & report impact
  pbi-doc-generator import-local     Import a local .pbix, .pbip, .xlsx, .SemanticModel, or Fabric Git folder into catalog
  pbi-doc-generator file <path>      Generate standalone HTML for a single .pbix, .pbip, or .xlsx
  pbi-doc-generator mcp              Start the Model Context Protocol (MCP) server over stdio
"""

from __future__ import annotations

import argparse
import inspect
import json
import os
import sys
from pathlib import Path

from . import __version__
from .api import PowerBiReadOnlyClient
from .auth import TokenProvider
from .e2e_lineage import build_e2e_graph, find_nodes, render_measure_doc_markdown
from .export_bundle import build_site_export
from .mcp_server import CatalogMcpEngine, run_mcp_stdio
from .mcp_tools import diff_semantic_models, render_diff_markdown
from .portal import generate_portal
from .scanner import WorkspaceScanner
from .security import mask_secrets
from .store import CatalogStore
from .web_ui import run_web_studio

KNOWN_SUBCOMMANDS = (
    "studio",
    "ui",
    "scan",
    "portal",
    "export-site",
    "measure-doc",
    "diff",
    "import-local",
    "attach-vpax",
    "file",
    "mcp",
    "-h",
    "--help",
    "--version",
)


def _default_catalog_dir() -> Path:
    env_dir = os.environ.get("PBI_CATALOG_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return (Path.home() / ".pbi-doc-generator" / "catalog").resolve()


def main(argv: list[str] | None = None) -> int:
    try:
        return _run_cli(argv)
    except KeyboardInterrupt:
        print("\nInterrupted by user.", file=sys.stderr)
        return 130
    except Exception as exc:
        err_code = type(exc).__name__.upper()
        safe_msg = mask_secrets(str(exc) or err_code)
        print(f"Error [{err_code}]: {safe_msg}", file=sys.stderr)
        return 1


def _run_cli(argv: list[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)

    # Backwards compatibility: if first arg is an existing .pbix / .pbip / .xlsx file, run single-file doc
    if args_list and args_list[0] not in KNOWN_SUBCOMMANDS:
        candidate = Path(args_list[0])
        if candidate.exists():
            args_list = ["file", *args_list]

    parser = argparse.ArgumentParser(
        prog="pbi-doc-generator",
        description=f"Power BI & Fabric Catalog, Semantic Model Documentation, Dataflows, Report X-Ray, Live Lineage & MCP Server (v{__version__})",
    )
    parser.add_argument("--version", action="version", version=f"pbi-doc-generator {__version__}")
    sub = parser.add_subparsers(dest="command")

    # studio / ui
    p_ui = sub.add_parser("studio", aliases=["ui"], help="Launch the Localhost Web Studio in your browser")
    p_ui.add_argument("--catalog", default=str(_default_catalog_dir()), help="Local catalog directory")
    p_ui.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    p_ui.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")
    p_ui.add_argument("--no-browser", action="store_true", help="Do not auto-open browser tab")

    # scan
    p_scan = sub.add_parser("scan", help="Scan Power BI workspaces, semantic models, TMDL, reports, dataflows, and Fabric notebooks")
    p_scan.add_argument("--catalog", default=str(_default_catalog_dir()), help="Local catalog directory")
    p_scan.add_argument("--auth", default="oauth", choices=["oauth", "browser", "az", "spn", "token", "clipboard", "auto"], help="Authentication mode")
    p_scan.add_argument("--workspace", default="", help="Optional case-insensitive workspace name filter")
    p_scan.add_argument("--refresh", action="store_true", help="Re-fetch definitions even for already scanned items")
    p_scan.add_argument("--no-reports", action="store_true", help="Skip report visual layout scanning")
    p_scan.add_argument("--no-dataflows", action="store_true", help="Skip Dataflow Gen1/Gen2 definition scanning")
    p_scan.add_argument("--no-fabric-notebooks", action="store_true", help="Skip Fabric PySpark/SQL Notebook and Lakehouse table lineage extraction")
    p_scan.add_argument("--no-refresh-telemetry", action="store_true", help="Skip refresh history ($top=20) and schedule scanning")
    p_scan.add_argument("--model-size", action="store_true", help="Opt-in: query Power BI Service model sizes via read-only INFO.STORAGETABLE* queries (runs queries against capacity)")
    p_scan.add_argument("--deep-scan", action="store_true", help="Also fetch dataset parameters, gateway bindings, and report datasources")
    p_scan.add_argument("--pro-export-fallback", action="store_true", help="Opt-in read-only .pbix export fallback when Fabric getDefinition is blocked on Pro workspaces")
    p_scan.add_argument("--follow-outside", action="store_true", help="Follow shared models and upstream dataflows outside filtered workspaces")
    p_scan.add_argument("--include-access", action="store_true", help="Fetch workspace and dataset user permissions")
    p_scan.add_argument("--anonymous", action="store_true", help="Redact owner, user names, and filter literals in generated portal")
    p_scan.add_argument("--limit", type=int, default=0, help="Optional max items to scan per step")

    # portal
    p_portal = sub.add_parser("portal", help="Build offline HTML Documentation & Live Lineage Portal from catalog")
    p_portal.add_argument("--catalog", default=str(_default_catalog_dir()), help="Local catalog directory")
    p_portal.add_argument("--output", default="", help="Optional custom output folder")
    p_portal.add_argument("--anonymous", action="store_true", help="Redact owner, user names, and report filter literals")

    # export-site
    p_exp = sub.add_parser("export-site", help="Export SharePoint Single-File (.html) or Offline Portal Bundle (.zip)")
    p_exp.add_argument("--catalog", default=str(_default_catalog_dir()), help="Local catalog directory")
    p_exp.add_argument("--format", default="single", choices=["single", "zip"], help="Export format: 'single' (.html for SharePoint) or 'zip'")
    p_exp.add_argument("-o", "--output", default="", help="Output file path")
    p_exp.add_argument("--anonymous", action="store_true", help="Redact personal names and report filter literals")
    p_exp.add_argument("--aspx", action="store_true", help="Include .aspx page copies inside zip bundle")

    # measure-doc
    p_mdoc = sub.add_parser("measure-doc", help="Generate End-to-End DAX-to-SQL Measure Specification in Markdown")
    p_mdoc.add_argument("measure", help="DAX measure name or Table[Measure] reference")
    p_mdoc.add_argument("--catalog", default=str(_default_catalog_dir()), help="Local catalog directory")
    p_mdoc.add_argument("--model", default="", help="Optional semantic model name filter")
    p_mdoc.add_argument("-o", "--output", default="", help="Optional Markdown file path (prints to stdout if omitted)")

    # diff
    p_diff = sub.add_parser("diff", help="Compare two semantic models in the catalog for schema, DAX, RLS, and report impact")
    p_diff.add_argument("base_model", help="Base semantic model name or dataset GUID (e.g. PROD)")
    p_diff.add_argument("target_model", help="Target semantic model name or dataset GUID (e.g. DEV)")
    p_diff.add_argument("--catalog", default=str(_default_catalog_dir()), help="Local catalog directory")
    p_diff.add_argument("--base-workspace", default="", help="Optional workspace name filter for base_model")
    p_diff.add_argument("--target-workspace", default="", help="Optional workspace name filter for target_model")
    p_diff.add_argument("--format", default="markdown", choices=["markdown", "json"], help="Output format: 'markdown' (default) or 'json'")
    p_diff.add_argument("--no-report-impact", action="store_true", help="Skip checking base model reports for impacted bindings")
    p_diff.add_argument("--fail-on-breaking", action="store_true", help="Exit with code 3 when breaking changes meet or exceed --fail-level (for CI/CD gates)")
    p_diff.add_argument("--fail-level", default="high", choices=["high", "medium", "low"], help="Minimum breaking severity that triggers exit code 3 (default: high)")
    p_diff.add_argument("-o", "--output", default="", help="Optional output file path (prints to stdout if omitted)")

    # attach-vpax
    p_vpax = sub.add_parser(
        "attach-vpax",
        help="Attach a VertiPaq Analyzer (.vpax) snapshot to a semantic model in the catalog",
    )
    p_vpax.add_argument("path", help="Path to local .vpax file (obfuscated .ovpax files are not supported)")
    p_vpax.add_argument("--model", default="", help="Optional target semantic model name or dataset GUID")
    p_vpax.add_argument("--workspace", default="", help="Optional workspace name filter")
    p_vpax.add_argument("--catalog", default=str(_default_catalog_dir()), help="Local catalog directory")
    p_vpax.add_argument("--no-portal", action="store_true", help="Skip regenerating the offline HTML portal after attaching")

    # import-local
    p_imp = sub.add_parser(
        "import-local",
        help="Import a local .pbix, .pbip, .xlsx, .SemanticModel, or Fabric Git workspace folder (.Notebook / .Lakehouse / .Warehouse) into the catalog",
    )
    p_imp.add_argument(
        "path",
        help="Path to local .pbix, .pbip, .xlsx, .SemanticModel, or Fabric Git workspace folder (.Notebook / .Lakehouse / .Warehouse)",
    )
    p_imp.add_argument("--catalog", default=str(_default_catalog_dir()), help="Local catalog directory")
    p_imp.add_argument("--workspace-name", default="Local Projects", help="Workspace label in catalog")

    # file (single-file legacy compatibility)
    p_file = sub.add_parser("file", help="Generate standalone HTML documentation for a single .pbix, .pbip, or .xlsx file")
    p_file.add_argument("path", help="Path to .pbix, .pbip, or .xlsx file")
    p_file.add_argument("-o", "--output", default=None, help="Output HTML path")

    # mcp
    p_mcp = sub.add_parser("mcp", help="Run the Model Context Protocol (MCP) server over stdio")
    p_mcp.add_argument("--catalog", default=str(_default_catalog_dir()), help="Local catalog directory")

    ns = parser.parse_args(args_list)
    cmd = ns.command or "studio"

    if cmd in ("studio", "ui") or ns.command is None:
        cat = getattr(ns, "catalog", str(_default_catalog_dir()))
        port = getattr(ns, "port", 8765)
        host = getattr(ns, "host", "127.0.0.1")
        no_br = getattr(ns, "no_browser", False)
        run_web_studio(cat, host=host, port=port, open_browser=not no_br)
        return 0

    if cmd == "scan":
        store = CatalogStore(ns.catalog)
        if store.legacy_schema_info()["is_legacy"]:
            bak = store.archive_legacy_and_clear()
            print(
                f"[v1.2 Upgrade Notice] Detected legacy v1.0 catalog cache. "
                f"Backed up to {bak.name if bak else 'backup'} and starting from a clean state.",
                file=sys.stderr,
            )
        auth = TokenProvider(mode=ns.auth)
        client = PowerBiReadOnlyClient(auth)
        scanner = WorkspaceScanner(client, store)
        scanner.scan_inventory(workspace_filter=ns.workspace)

        model_scan_kwargs: dict[str, object] = {
            "workspace_filter": ns.workspace,
            "refresh": ns.refresh,
            "include_access": ns.include_access,
            "limit": ns.limit,
        }
        sig = inspect.signature(scanner.scan_model_definitions)
        if "pro_export_fallback" in sig.parameters:
            model_scan_kwargs["pro_export_fallback"] = ns.pro_export_fallback
        scanner.scan_model_definitions(**model_scan_kwargs)

        if not ns.no_reports:
            scanner.scan_report_definitions(
                workspace_filter=ns.workspace,
                refresh=ns.refresh,
                limit=ns.limit,
                follow_shared_models=ns.follow_outside,
            )
        if not ns.no_dataflows:
            scanner.scan_dataflow_definitions(
                workspace_filter=ns.workspace,
                refresh=ns.refresh,
                limit=ns.limit,
                follow_outside=ns.follow_outside,
            )
        if not ns.no_fabric_notebooks and hasattr(scanner, "scan_fabric_notebooks_and_tables"):
            scanner.scan_fabric_notebooks_and_tables(
                workspace_filter=ns.workspace,
                refresh=ns.refresh,
                limit=ns.limit,
            )
        if not ns.no_refresh_telemetry and hasattr(scanner, "scan_refresh_telemetry"):
            scanner.scan_refresh_telemetry(
                workspace_filter=ns.workspace,
                deep_scan=bool(ns.deep_scan),
            )
        if ns.model_size and hasattr(scanner, "scan_service_model_sizes"):
            scanner.scan_service_model_sizes(
                workspace_filter=ns.workspace,
            )
        idx = generate_portal(store, anonymous=ns.anonymous)
        print(f"Portal generated: {idx}")
        return 0

    if cmd == "portal":
        store = CatalogStore(ns.catalog)
        if store.legacy_schema_info()["is_legacy"]:
            print(
                "[v1.2 Upgrade Notice] Warning: local catalog was created by v1.0 and lacks Report X-Ray layouts, "
                "thin-report DAX, and Dataflow M-lineage. Run 'pbi-doc-generator scan' to start clean.",
                file=sys.stderr,
            )
        out = ns.output or None
        idx = generate_portal(store, output_dir=out, anonymous=ns.anonymous)
        print(f"Portal generated: {idx}")
        return 0

    if cmd == "export-site":
        store = CatalogStore(ns.catalog)
        if store.legacy_schema_info()["is_legacy"]:
            print(
                "[v1.2 Upgrade Notice] Warning: exporting from a legacy v1.0 cache. Run a clean scan for complete lineage.",
                file=sys.stderr,
            )
        is_single = ns.format == "single"
        default_name = "PBI_Documentation_Portal_SharePoint.html" if is_single else "PBI_Documentation_Portal_Bundle.zip"
        out_path = Path(ns.output) if ns.output else (Path.cwd() / default_name)
        built = build_site_export(
            store,
            out_path,
            anonymous=ns.anonymous,
            include_aspx=ns.aspx,
            single_file_only=is_single,
        )
        print(f"Exported portal package: {built}")
        return 0

    if cmd == "measure-doc":
        store = CatalogStore(ns.catalog)
        engine = CatalogMcpEngine(store)
        analyses = engine._load_analyses()
        if ns.model:
            mdl_low = ns.model.strip().lower()
            analyses = [a for a in analyses if mdl_low in a["name"].lower() or mdl_low == a["dataset_id"].lower()]
        graph = build_e2e_graph(store, analyses)
        matches = find_nodes(graph, ns.measure, kinds=["measure"])
        if not matches:
            print(f"Measure matching '{ns.measure}' not found in catalog.", file=sys.stderr)
            return 1
        md_text = mask_secrets(render_measure_doc_markdown(graph, matches[0]["id"]))
        if ns.output:
            out_f = Path(ns.output)
            out_f.parent.mkdir(parents=True, exist_ok=True)
            out_f.write_text(md_text, encoding="utf-8")
            print(f"Measure specification written: {out_f}")
        else:
            sys.stdout.write(md_text + ("\n" if not md_text.endswith("\n") else ""))
        return 0

    if cmd == "diff":
        store = CatalogStore(ns.catalog)
        engine = CatalogMcpEngine(store)
        analyses = engine._load_analyses()
        base_a, base_err = engine.resolve_model(
            analyses,
            ns.base_model,
            ns.base_workspace,
            role_label="base_model",
        )
        if base_err is not None or base_a is None:
            print(mask_secrets((base_err or {}).get("error", "Base model not found.")), file=sys.stderr)
            for cand in (base_err or {}).get("candidates") or []:
                print(f"  - {cand['name']} (workspace: {cand['workspace']}, id: {cand['dataset_id']})", file=sys.stderr)
            return 1

        target_a, target_err = engine.resolve_model(
            analyses,
            ns.target_model,
            ns.target_workspace,
            role_label="target_model",
        )
        if target_err is not None or target_a is None:
            print(mask_secrets((target_err or {}).get("error", "Target model not found.")), file=sys.stderr)
            for cand in (target_err or {}).get("candidates") or []:
                print(f"  - {cand['name']} (workspace: {cand['workspace']}, id: {cand['dataset_id']})", file=sys.stderr)
            return 1

        diff_payload = diff_semantic_models(
            base_a,
            target_a,
            check_report_impact=not ns.no_report_impact,
            ignore_formatting_only=True,
        )
        if ns.format == "json":
            rendered = mask_secrets(json.dumps(diff_payload, indent=2, ensure_ascii=False)) + "\n"
        else:
            rendered = render_diff_markdown(diff_payload)

        if ns.output:
            out_f = Path(ns.output)
            out_f.parent.mkdir(parents=True, exist_ok=True)
            out_f.write_text(rendered, encoding="utf-8")
            print(f"Semantic model diff written: {out_f}")
        else:
            sys.stdout.write(rendered)

        if ns.fail_on_breaking:
            level_rank = {"low": 1, "medium": 2, "high": 3}
            min_rank = level_rank.get(ns.fail_level, 3)
            tripped = [
                bc
                for bc in (diff_payload.get("breaking_changes") or [])
                if level_rank.get(str(bc.get("severity") or "").lower(), 0) >= min_rank
            ]
            if tripped:
                print(
                    f"CI gate failed: {len(tripped)} breaking change(s) at severity >= '{ns.fail_level}'.",
                    file=sys.stderr,
                )
                return 3
        return 0

    if cmd == "attach-vpax":
        store = CatalogStore(ns.catalog)
        res = WorkspaceScanner.register_local_vpax(
            store,
            ns.path,
            model_query=ns.model,
            workspace_filter=ns.workspace,
        )
        if res.get("status") != "matched":
            print(mask_secrets(str(res.get("error") or "Could not attach .vpax file.")), file=sys.stderr)
            for cand in (res.get("candidates") or [])[:10]:
                print(
                    f"  - {cand['name']} (workspace: {cand['workspace']}, overlap: {cand['overlap_pct']}%, id: {cand['dataset_id']})",
                    file=sys.stderr,
                )
            return 1
        print(
            f"Attached '{res['summary']['file_name']}' ({res['summary']['total_size_mb']} MB VertiPaq RAM, "
            f"{res['overlap_pct']}% column overlap) to '{res['model_name']}' ({res['workspace']})."
        )
        if not ns.no_portal:
            idx = generate_portal(store)
            print(f"Portal updated: {idx}")
        return 0

    if cmd == "import-local":
        store = CatalogStore(ns.catalog)
        if store.legacy_schema_info()["is_legacy"]:
            bak = store.archive_legacy_and_clear()
            print(
                f"[v1.2 Upgrade Notice] Detected legacy v1.0 catalog cache. "
                f"Backed up to {bak.name if bak else 'backup'} and starting from a clean state.",
                file=sys.stderr,
            )
        WorkspaceScanner.register_local_any(store, ns.path, workspace_name=ns.workspace_name)
        idx = generate_portal(store)
        print(f"Imported local project and updated portal: {idx}")
        return 0

    if cmd == "file":
        root_dir = str(Path(__file__).resolve().parent.parent)
        if root_dir not in sys.path:
            sys.path.insert(0, root_dir)
        from extract import ExtractionError, extract_documentation  # type: ignore

        res = extract_documentation(ns.path, ns.output)
        if isinstance(res, ExtractionError):
            print(f"Extraction error ({res.code}):\n{res.report}", file=sys.stderr)
            return 1
        out_path = res[0] if isinstance(res, tuple) else res
        print(f"Generated standalone documentation: {out_path}")
        return 0

    if cmd == "mcp":
        store = CatalogStore(ns.catalog)
        if store.legacy_schema_info()["is_legacy"]:
            print(
                "[v1.2 Upgrade Notice] Local catalog was created by v1.0. Run a fresh scan to populate report layouts and dataflow M-lineage.",
                file=sys.stderr,
            )
        run_mcp_stdio(ns.catalog)
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
