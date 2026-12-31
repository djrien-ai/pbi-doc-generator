"""
Pure-Python Model Context Protocol (MCP) Server over stdio (JSON-RPC 2.0).
Exposes scanned Power BI workspaces, semantic models, Dataflows (Gen1 & Gen2),
Fabric Notebooks & Lakehouse tables, report layouts, end-to-end DAX-to-SQL lineage,
upstream source impact, unused-field Tabular Editor (.csx) cleanup scripts,
semantic model diffs, and governance health audits to AI assistants
(VS Code Copilot, Claude Desktop, Cursor, Claude Code, Antigravity)
with automatic secret redaction.
"""

from __future__ import annotations

import collections
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .analyzer import analyze_model, split_qualified_ref
from .dataflows import parse_dataflow_definition
from .e2e_lineage import (
    build_e2e_graph,
    find_nodes,
    render_measure_doc_markdown,
    resolve_field_node_id,
    trace_upstream,
)
from .mcp_tools import (
    collect_unused_fields,
    diff_semantic_models,
    generate_cleanup_csx,
    inspect_table_detail,
)
from .portal import format_dax_pretty, generate_portal
from .report_parser import redact_report_layout_literals
from .security import mask_secrets
from .store import CatalogStore

SERVER_INFO = {"name": "pbi-doc-generator-mcp", "version": __version__}
PROTOCOL_VERSION = "2025-03-26"
SUPPORTED_PROTOCOL_VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}

SERVER_INSTRUCTIONS = (
    "Local Power BI & Microsoft Fabric architecture, lineage, governance, and cleanup MCP server "
    "operating on a pre-built local catalog (populated out-of-band via `pbi-doc-generator` CLI or Studio; "
    "override location via `PBI_CATALOG_DIR`). "
    "Safety: 13 of 14 tools are strictly read-only with automatic secret masking; only `pbi_generate_portal` "
    "writes local HTML/CSS/JS files under `<catalog_dir>/portal/`. Zero Power BI Service write APIs exist.\n"
    "Recommended discovery order: (1) `pbi_get_catalog_summary` for scope -> (2) `pbi_list_models` for exact "
    "model names/GUIDs -> (3) `pbi_inspect_model` for schema, relationships, RLS/OLS, and governance -> "
    "(4) `pbi_inspect_table` for full column metadata, DAX formulas, and unclipped Power Query M / Native SQL.\n"
    "Key disambiguation rules:\n"
    "- Measure lineage: use `pbi_get_measure_lineage` for fast DAX-layer BIDIRECTIONAL lineage (including "
    "downstream dependent KPIs); use `pbi_trace_measure_end_to_end` for deep UPSTREAM-ONLY tracing through "
    "Power Query M, Dataflows (Gen1/Gen2), Fabric Notebooks/Lakehouses, and Native SQL.\n"
    "- Blast radius from an upstream database, view, or Dataflow: use `pbi_trace_source_impact`.\n"
    "- Unused bloat cleanup: run `pbi_find_unused_fields` first and respect the `has_parsed_layouts` guard "
    "before calling `pbi_generate_cleanup_script` (defaults to safe non-destructive `action='hide'`)."
)

# Silent backwards-compatible aliases from v1.1 tool names to v1.2 canonical names.
# Only the 14 canonical names are advertised in tools/list.
TOOL_NAME_ALIASES: dict[str, str] = {
    "pbi_catalog_summary": "pbi_get_catalog_summary",
    "pbi_source_impact": "pbi_trace_source_impact",
    "pbi_measure_lineage": "pbi_get_measure_lineage",
    "pbi_report_layout": "pbi_inspect_report_layout",
    "pbi_health_audit": "pbi_audit_catalog_health",
}


def _ro_annotations(title: str) -> dict[str, Any]:
    return {
        "title": title,
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }


TOOLS_SPEC: list[dict[str, Any]] = [
    {
        "name": "pbi_get_catalog_summary",
        "description": (
            "Step 1 of discovery (orientation only). Returns high-level counts of scanned Power BI "
            "workspaces, semantic models, reports, Dataflows, Fabric items, tables, measures, and "
            "source connectors in the local catalog. Use first to understand catalog scope. "
            "Do NOT use to list individual model names or inspect model architecture "
            "(use pbi_list_models or pbi_inspect_model instead)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        "annotations": _ro_annotations("Get Catalog Summary"),
    },
    {
        "name": "pbi_list_models",
        "description": (
            "Step 2 of discovery (model inventory). Lists documented Power BI semantic models with "
            "dataset GUID, workspace, refresh status, source connectors, table/measure/relationship/"
            "report/dataflow counts, and health finding counts. Use to locate exact model names or "
            "dataset GUIDs before deeper inspection. Do NOT use to inspect tables, relationships, "
            "RLS roles, or DAX formulas (use pbi_inspect_model or pbi_inspect_table instead)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": {
                    "type": "string",
                    "default": "",
                    "description": "Optional case-insensitive workspace name substring filter.",
                },
                "search": {
                    "type": "string",
                    "default": "",
                    "description": "Optional case-insensitive substring filter on model name or source connector.",
                },
            },
            "additionalProperties": False,
        },
        "annotations": _ro_annotations("List Semantic Models"),
    },
    {
        "name": "pbi_inspect_model",
        "description": (
            "Step 3 of discovery (model-wide architectural blueprint). Returns summary stats, source "
            "connectors and endpoints, upstream Dataflows (Gen1/Gen2), table summaries (names, "
            "storage modes, column/measure counts), unreferenced column summary, relationships, "
            "RLS/OLS roles, bound report names, and governance health findings for one semantic model. "
            "Use to understand star schema, security, and overall model health. Does NOT return "
            "individual DAX measure formulas, full column metadata, or complete Power Query M "
            "partitions (use pbi_inspect_table for single-table detail, or pbi_search_dax_and_m "
            "to search code across models)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "model": {
                    "type": "string",
                    "description": "Semantic model name (exact or substring) or dataset GUID.",
                },
                "workspace": {
                    "type": "string",
                    "default": "",
                    "description": "Optional workspace name filter to disambiguate identically named models (e.g. DEV vs PROD).",
                },
            },
            "required": ["model"],
            "additionalProperties": False,
        },
        "annotations": _ro_annotations("Inspect Semantic Model Blueprint"),
    },
    {
        "name": "pbi_inspect_table",
        "description": (
            "Step 4 of discovery (granular single-table inspection). Returns full column metadata "
            "(data type, source column, format, folder, sort-by, key/group-by flags, calculated "
            "column DAX, hidden flag, usage profile), hosted DAX measures (formatted formulas plus "
            "lineage and report usage), complete unclipped Power Query M partition scripts with "
            "parsed steps and native SQL, hierarchies, calculation items, and inbound/outbound "
            "relationships for one table. Use after pbi_inspect_model when you need exact column "
            "definitions, DAX expressions, or full M code. Do NOT use for cross-model keyword "
            "search (use pbi_search_dax_and_m) or multi-hop KPI-to-SQL lineage "
            "(use pbi_trace_measure_end_to_end)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "model": {
                    "type": "string",
                    "description": "Semantic model name or dataset GUID.",
                },
                "table": {
                    "type": "string",
                    "description": "Table name (matched exact case-insensitive first, then substring).",
                },
                "workspace": {
                    "type": "string",
                    "default": "",
                    "description": "Optional workspace name filter to disambiguate identically named models.",
                },
                "column_filter": {
                    "type": "string",
                    "enum": ["all", "used", "unused", "calculated", "hidden"],
                    "default": "all",
                    "description": "Filter returned columns: 'all' (default), 'used', 'unused', 'calculated', or 'hidden'.",
                },
                "include_measures": {
                    "type": "boolean",
                    "default": True,
                    "description": "Include hosted DAX measures with formatted formulas and lineage (default: true).",
                },
                "include_m_code": {
                    "type": "boolean",
                    "default": True,
                    "description": "Include complete unclipped Power Query M partition code (default: true).",
                },
            },
            "required": ["model", "table"],
            "additionalProperties": False,
        },
        "annotations": _ro_annotations("Inspect Table Columns, Measures & M Code"),
    },
    {
        "name": "pbi_search_dax_and_m",
        "description": (
            "Full-text substring search across all DAX measures, calculated columns, model Power "
            "Query M partitions, Dataflow Gen1/Gen2 M queries, and Native SQL across the entire "
            "catalog. Returns up to 'limit' matches (default 50) along with total_matches and "
            "truncated flags; partition snippets are capped at 1200 chars (use pbi_inspect_table "
            "for complete unclipped M code). Use when searching for a DAX function, column name, "
            "or SQL keyword across unknown models. Do NOT use for structured upstream-to-downstream "
            "blast-radius analysis (use pbi_trace_source_impact instead)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Case-insensitive keyword, table, view, column, or function substring to search for.",
                },
                "limit": {
                    "type": "integer",
                    "default": 50,
                    "minimum": 1,
                    "maximum": 200,
                    "description": "Maximum number of matches to return (default: 50, max: 200).",
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        "annotations": _ro_annotations("Search DAX, Power Query M & Native SQL"),
    },
    {
        "name": "pbi_trace_source_impact",
        "description": (
            "Downstream blast-radius impact analysis starting from an upstream physical source "
            "(database, server, schema, view, table, SharePoint site, or Dataflow name/ID). "
            "Returns every affected Dataflow (Gen1/Gen2), Power BI table, semantic model, impacted "
            "DAX measures (up to 40 per model with impacted_measures_total and "
            "impacted_measures_truncated disclosure), and downstream bound reports. Use when "
            "planning a database, view, or Dataflow breaking change. Do NOT use to trace a single "
            "DAX measure backwards to its physical source (use pbi_trace_measure_end_to_end instead)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {
                    "type": "string",
                    "description": "Upstream database, server, schema/view, SharePoint site, Dataflow name/ID, or table substring.",
                },
            },
            "required": ["source"],
            "additionalProperties": False,
        },
        "annotations": _ro_annotations("Trace Upstream Source Impact"),
    },
    {
        "name": "pbi_get_measure_lineage",
        "description": (
            "Fast DAX-layer-only, BIDIRECTIONAL lineage for a measure (returns direct columns, "
            "base measures, DOWNSTREAM dependent KPIs, and bound reports; up to 'limit' matches, "
            "default 25, with total_matches and truncated disclosure). Use when you need downstream "
            "impact ('what other measures depend on this KPI?'). Do NOT use to trace into Power "
            "Query M, Dataflows, Fabric Notebooks, or SQL (use pbi_trace_measure_end_to_end instead)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "measure": {
                    "type": "string",
                    "description": "DAX measure name or Table[Measure] substring.",
                },
                "model": {
                    "type": "string",
                    "default": "",
                    "description": "Optional semantic model name substring filter.",
                },
                "limit": {
                    "type": "integer",
                    "default": 25,
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Maximum number of matching measures to return (default: 25, max: 100).",
                },
            },
            "required": ["measure"],
            "additionalProperties": False,
        },
        "annotations": _ro_annotations("Get DAX Measure Bidirectional Lineage"),
    },
    {
        "name": "pbi_trace_measure_end_to_end",
        "description": (
            "Deep UPSTREAM-ONLY, multi-hop lineage trace for the single best-matching DAX measure "
            "across Dependent Measures -> Columns & Tables -> Power Query M Steps -> Dataflows "
            "(Gen1/Gen2) / Fabric Notebooks & Lakehouse Delta Tables -> Native SQL & Physical "
            "Sources (returns audit-ready Markdown or JSON graph). Use when documenting a KPI "
            "end-to-end back to its physical source. Do NOT use to find downstream dependent "
            "measures (use pbi_get_measure_lineage instead)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "measure": {
                    "type": "string",
                    "description": "DAX measure name or Table[Measure] reference.",
                },
                "model": {
                    "type": "string",
                    "default": "",
                    "description": "Optional semantic model name or dataset GUID filter.",
                },
                "format": {
                    "type": "string",
                    "enum": ["markdown", "json"],
                    "default": "markdown",
                    "description": "Output format: 'markdown' (default, audit-ready KPI spec) or 'json' (nodes + edges).",
                },
            },
            "required": ["measure"],
            "additionalProperties": False,
        },
        "annotations": _ro_annotations("Trace Measure End-to-End to Source"),
    },
    {
        "name": "pbi_inspect_report_layout",
        "description": (
            "Inspect scanned Power BI report visual layouts (PBIR and legacy PBIX), pages, visual "
            "groups, field bindings (with E2E lineage node IDs), page/visual filters, slicer "
            "selections, report-level thin DAX measures, and broken visual references. Returns up "
            "to 'limit' reports (default 30) with total_matches and truncated disclosure. Use when "
            "auditing report visuals, filters, or broken field bindings. Do NOT use for semantic "
            "model schema or model DAX definitions (use pbi_inspect_model or pbi_inspect_table)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "report": {
                    "type": "string",
                    "default": "",
                    "description": "Optional report name or report GUID substring filter (omit to list scanned reports).",
                },
                "include_visuals": {
                    "type": "boolean",
                    "default": True,
                    "description": "Include per-page visual items and field bindings (default: true).",
                },
                "redact_literals": {
                    "type": "boolean",
                    "default": True,
                    "description": "Scrub filter literals, slicer selections, and free-text boxes before returning to the LLM (default: true; pass false explicitly only when literal filter values are needed).",
                },
                "limit": {
                    "type": "integer",
                    "default": 30,
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Maximum number of reports to return (default: 30, max: 100).",
                },
            },
            "additionalProperties": False,
        },
        "annotations": _ro_annotations("Inspect Report Layouts & Visual Bindings"),
    },
    {
        "name": "pbi_audit_catalog_health",
        "description": (
            "Returns governance, refresh failure, staleness, non-production endpoint, performance "
            "(bidirectional relationships, auto-date bloat, heavy PQ merges), broken visual "
            "reference, deleted-dataflow, and RLS findings across all scanned Power BI models. "
            "Use for catalog-wide governance triage. Do NOT use to enumerate individual unused "
            "columns or measures (use pbi_find_unused_fields instead)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "severity": {
                    "type": "string",
                    "enum": ["bad", "warn", "info"],
                    "description": "Optional severity filter: 'bad' (Critical), 'warn' (Warning), or 'info' (Advice / P2 BPA). Omit to return all severities.",
                },
                "category": {
                    "type": "string",
                    "default": "",
                    "description": "Optional category filter (e.g. 'broken_refs', 'broken_filters', 'broken_report_dax', 'leftover_refs', 'bpa', 'refresh', 'rls_bypass', 'hidden_filters', 'visual_perf', 'vertipaq').",
                },
                "limit": {
                    "type": "integer",
                    "default": 100,
                    "minimum": 1,
                    "maximum": 500,
                    "description": "Maximum number of findings to return (default: 100, max: 500).",
                },
            },
            "additionalProperties": False,
        },
        "annotations": _ro_annotations("Audit Catalog Governance Health"),
    },
    {
        "name": "pbi_find_unused_fields",
        "description": (
            "Audits one semantic model for columns and DAX measures not referenced inside the model "
            "(DAX, relationships, SortBy, Field Parameters, Hierarchies, RLS/OLS, Incremental "
            "Refresh, Derived M) or in scanned bound report layouts. Enforces the has_parsed_layouts "
            "safety guard: returns empty lists with a prominent warning if no bound report layouts "
            "were scanned. Use to review unused bloat before cleanup. Do NOT use to emit executable "
            "Tabular Editor code directly (use pbi_generate_cleanup_script after reviewing results)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "model": {
                    "type": "string",
                    "description": "Semantic model name or dataset GUID.",
                },
                "workspace": {
                    "type": "string",
                    "default": "",
                    "description": "Optional workspace name filter to disambiguate identically named models.",
                },
                "field_type": {
                    "type": "string",
                    "enum": ["all", "columns", "measures"],
                    "default": "all",
                    "description": "Which unused objects to return: 'all' (default), 'columns', or 'measures'.",
                },
                "table": {
                    "type": "string",
                    "default": "",
                    "description": "Optional table name filter.",
                },
                "include_hidden": {
                    "type": "boolean",
                    "default": True,
                    "description": "Include already hidden unused columns/measures (default: true).",
                },
                "include_calculated": {
                    "type": "boolean",
                    "default": True,
                    "description": "Include unused calculated columns (default: true).",
                },
            },
            "required": ["model"],
            "additionalProperties": False,
        },
        "annotations": _ro_annotations("Find Unused Columns & Measures"),
    },
    {
        "name": "pbi_generate_cleanup_script",
        "description": (
            "Generates a reviewable Tabular Editor 2/3 C# (.csx) cleanup script targeting unused "
            "columns and/or DAX measures in a semantic model, ordered leaf-first for safe "
            "dependency handling. Does NOT modify any Power BI model or file on disk; returns the "
            ".csx script text for human review. Defaults to safe non-destructive action='hide' "
            "rather than action='delete'. Refuses to emit mutation code when has_parsed_layouts is "
            "false. Use after auditing unused fields with pbi_find_unused_fields."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "model": {
                    "type": "string",
                    "description": "Semantic model name or dataset GUID.",
                },
                "workspace": {
                    "type": "string",
                    "default": "",
                    "description": "Optional workspace name filter to disambiguate identically named models.",
                },
                "action": {
                    "type": "string",
                    "enum": ["hide", "delete"],
                    "default": "hide",
                    "description": "Remediation action: 'hide' (default, marks IsHidden=true and tags Description) or 'delete' (calls Delete()).",
                },
                "field_type": {
                    "type": "string",
                    "enum": ["all", "columns", "measures"],
                    "default": "all",
                    "description": "Target object kind: 'all' (default), 'columns', or 'measures'.",
                },
                "table": {
                    "type": "string",
                    "default": "",
                    "description": "Optional table name filter.",
                },
                "include_fields": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": [],
                    "description": "Optional allow-list of field refs ('Table[Field]' or bare names) to include.",
                },
                "exclude_fields": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": [],
                    "description": "Optional deny-list of field refs ('Table[Field]' or bare names) to keep untouched.",
                },
                "dry_run_comment": {
                    "type": "boolean",
                    "default": False,
                    "description": "When true, comments out all mutations and emits Info() preview logs only (default: false).",
                },
            },
            "required": ["model"],
            "additionalProperties": False,
        },
        "annotations": _ro_annotations("Generate Tabular Editor Cleanup Script (.csx)"),
    },
    {
        "name": "pbi_diff_model",
        "description": (
            "Compares two semantic models in the local catalog (for example PROD vs DEV) across "
            "tables, columns, DAX measures, relationships, partitions, shared M expressions, and "
            "RLS/OLS roles. Classifies breaking changes and optionally checks bound reports on the "
            "base model to list impacted visuals and report-level DAX. Supports base_workspace and "
            "target_workspace filters to disambiguate identically named models across environments. "
            "Use for release review and deployment impact checks. Do NOT use to inspect a single "
            "model (use pbi_inspect_model instead)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "base_model": {
                    "type": "string",
                    "description": "Base semantic model name or dataset GUID (e.g. current PROD).",
                },
                "target_model": {
                    "type": "string",
                    "description": "Target semantic model name or dataset GUID (e.g. candidate DEV/UAT).",
                },
                "base_workspace": {
                    "type": "string",
                    "default": "",
                    "description": "Optional workspace filter for base_model.",
                },
                "target_workspace": {
                    "type": "string",
                    "default": "",
                    "description": "Optional workspace filter for target_model.",
                },
                "check_report_impact": {
                    "type": "boolean",
                    "default": True,
                    "description": "Cross-reference removed fields against reports bound to base_model (default: true).",
                },
                "ignore_formatting_only": {
                    "type": "boolean",
                    "default": True,
                    "description": "Ignore whitespace/newline-only differences in DAX, M, and RLS expressions (default: true).",
                },
            },
            "required": ["base_model", "target_model"],
            "additionalProperties": False,
        },
        "annotations": _ro_annotations("Diff Two Semantic Models"),
    },
    {
        "name": "pbi_generate_portal",
        "description": (
            "Regenerates the offline static HTML Documentation & Live Lineage Portal from the "
            "local catalog store. SIDE EFFECT: writes local HTML, CSS, and JS files under "
            "<catalog_dir>/portal/ and cleans stale model HTML files inside that portal folder. "
            "Makes zero Power BI Service API calls and does not modify any remote workspace or "
            "semantic model. Use only when the user asks to rebuild the local offline portal."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "anonymous": {
                    "type": "boolean",
                    "default": False,
                    "description": "Redact owner emails, user permission lists, and report filter literals (default: false).",
                },
            },
            "additionalProperties": False,
        },
        "annotations": {
            "title": "Generate Offline HTML Portal",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
]

PROMPTS_SPEC: list[dict[str, Any]] = [
    {
        "name": "audit-semantic-model",
        "description": "Run a structured architecture, governance, security, and unused-bloat audit on a Power BI semantic model.",
        "arguments": [
            {
                "name": "model",
                "description": "Semantic model name or dataset GUID to audit.",
                "required": True,
            }
        ],
    },
    {
        "name": "trace-breaking-change",
        "description": "Perform end-to-end downstream impact analysis for a planned upstream database, view, column, or Dataflow change.",
        "arguments": [
            {
                "name": "source",
                "description": "Upstream database, server, view, table, or Dataflow name/ID changing.",
                "required": True,
            },
            {
                "name": "change_description",
                "description": "Optional summary of the planned change (e.g. column rename, view deprecation).",
                "required": False,
            },
        ],
    },
    {
        "name": "find-unused-bloat",
        "description": "Identify unreferenced columns and DAX measures in a semantic model and prepare a safe Tabular Editor (.csx) cleanup script.",
        "arguments": [
            {
                "name": "model",
                "description": "Semantic model name or dataset GUID to audit for unused fields.",
                "required": True,
            },
            {
                "name": "action",
                "description": "Tabular Editor cleanup action: 'hide' (recommended default) or 'delete'.",
                "required": False,
            },
        ],
    },
    {
        "name": "explain-dax-chain",
        "description": "Trace and explain a DAX measure end-to-end from physical source and Power Query M through model tables, dependent KPIs, and reports.",
        "arguments": [
            {
                "name": "measure",
                "description": "DAX measure name or Table[Measure] reference.",
                "required": True,
            },
            {
                "name": "model",
                "description": "Optional semantic model name or dataset GUID filter.",
                "required": False,
            },
        ],
    },
]

_PROMPTS_BY_NAME: dict[str, dict[str, Any]] = {p["name"]: p for p in PROMPTS_SPEC}


def _render_prompt_messages(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    spec = _PROMPTS_BY_NAME.get(name)
    if spec is None:
        raise KeyError(f"Unknown prompt: {name}")

    args = {k: ("" if v is None else str(v).strip()) for k, v in (arguments or {}).items()}
    for arg_def in spec.get("arguments") or []:
        aname = arg_def["name"]
        if arg_def.get("required") and not args.get(aname):
            raise ValueError(f"Missing required prompt argument: '{aname}'")

    if name == "audit-semantic-model":
        model = args["model"]
        text = (
            f"Perform a comprehensive architecture and governance audit of the Power BI semantic model '{model}'.\n\n"
            "Follow these steps using the pbi-doc-generator MCP tools:\n"
            f"1. Call `pbi_inspect_model` with `model='{model}'` to review model stats, star schema relationships, "
            "storage modes, upstream Dataflows, RLS/OLS roles, and governance findings.\n"
            "2. For any fact tables, heavy Power Query tables, or tables with findings, call `pbi_inspect_table` "
            "to inspect column definitions, calculated columns, DAX measures, and complete M partitions.\n"
            f"3. Call `pbi_find_unused_fields` with `model='{model}'` to evaluate model bloat. Respect the "
            "`has_parsed_layouts` safety guard: if `has_parsed_layouts` is false, clearly state that bound reports "
            "must be scanned before assessing unused fields.\n"
            "4. Inspect any bound reports with broken references using `pbi_inspect_report_layout`.\n\n"
            "Deliver a concise executive report organized into: Architecture Overview, Critical Issues (severity=bad), "
            "Warnings & Performance Opportunities, Security/RLS Summary, and Prioritized Action Plan."
        )
    elif name == "trace-breaking-change":
        source = args["source"]
        change_desc = args.get("change_description") or "schema modification or deprecation"
        text = (
            f"Analyze the full downstream Power BI blast radius for an upstream change to '{source}' "
            f"(planned change: {change_desc}).\n\n"
            "Follow these steps using the pbi-doc-generator MCP tools:\n"
            f"1. Call `pbi_trace_source_impact` with `source='{source}'` to identify all impacted Dataflows "
            "(Gen1/Gen2), semantic models, tables, DAX measures, and downstream bound reports.\n"
            f"2. Call `pbi_search_dax_and_m` with `query='{source}'` to catch any embedded Native SQL, "
            "Dataflow M expressions, or calculated logic referencing the source.\n"
            "3. For each impacted table, call `pbi_inspect_table` to review exact M partition steps and "
            "hosted measures referencing affected columns.\n"
            "4. For key impacted measures, call `pbi_get_measure_lineage` to check downstream dependent KPIs "
            "(do NOT rely solely on `pbi_trace_measure_end_to_end`, which is upstream-only).\n\n"
            "Summarize: Impacted Dataflows, Impacted Semantic Models & Tables, Affected DAX Measures "
            "(including transitive dependents), Affected Reports, and a concrete migration checklist."
        )
    elif name == "find-unused-bloat":
        model = args["model"]
        action = (args.get("action") or "hide").lower()
        if action not in ("hide", "delete"):
            raise ValueError("Prompt argument 'action' must be 'hide' or 'delete'.")
        text = (
            f"Audit unused columns and DAX measures in Power BI semantic model '{model}' and prepare a safe "
            f"Tabular Editor cleanup script (requested action: '{action}').\n\n"
            "Follow these steps and mandatory safety rules:\n"
            f"1. Call `pbi_find_unused_fields` with `model='{model}'`.\n"
            "2. Check `has_parsed_layouts`: if it is false, STOP and inform the user that no bound report "
            "layouts were scanned, so unused detection is disabled to avoid false positives.\n"
            "3. Present the unused columns and measures grouped by table, highlighting calculated columns "
            "and high-impact VertiPaq candidates.\n"
            f"4. Call `pbi_generate_cleanup_script` with `model='{model}'` and `action='{action}'` "
            "(prefer `action='hide'` for one release cycle before permanent deletion, and remind the user to "
            "verify unscanned workspaces, Analyze in Excel workbooks, Paginated Reports, and external XMLA tools).\n"
            "5. Return the generated Tabular Editor `.csx` script along with the safety checklist."
        )
    elif name == "explain-dax-chain":
        measure = args["measure"]
        model = args.get("model") or ""
        model_clause = f" in model '{model}'" if model else ""
        model_arg = f", `model='{model}'`" if model else ""
        text = (
            f"Explain the DAX measure '{measure}'{model_clause} end-to-end from physical source to downstream KPIs.\n\n"
            "Follow these steps using BOTH lineage tools (they complement each other):\n"
            f"1. Call `pbi_trace_measure_end_to_end` with `measure='{measure}'`{model_arg} and `format='markdown'` "
            "to trace UPSTREAM across dependent base measures -> columns & tables -> Power Query M steps -> "
            "Dataflows (Gen1/Gen2) / Fabric Notebooks & Lakehouse tables -> Native SQL & physical sources.\n"
            f"2. Call `pbi_get_measure_lineage` with `measure='{measure}'`{model_arg} to capture DOWNSTREAM "
            "dependent measures and bound reports.\n"
            "3. If a source table's full Power Query M script is needed for clarification, call `pbi_inspect_table`.\n\n"
            "Present: Business Logic Summary, Formatted DAX Formula, Upstream Lineage Chain to Physical Source, "
            "Downstream Dependent KPIs & Reports, and any Data Quality or Governance Caveats."
        )
    else:
        raise KeyError(f"Unknown prompt: {name}")

    return {
        "description": spec["description"],
        "messages": [
            {
                "role": "user",
                "content": {"type": "text", "text": text},
            }
        ],
    }


def _clamp_limit(raw: Any, default: int, maximum: int) -> int:
    if raw is None or raw == "":
        return default
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return default
    return max(1, min(val, maximum))


class CatalogMcpEngine:
    def __init__(self, store: CatalogStore):
        self.store = store
        self._cache_sig: tuple | None = None
        self._cached_analyses: list[dict[str, Any]] | None = None

    def _compute_catalog_fingerprint(self) -> tuple:
        """Fast mtime + size fingerprint over catalog_state.json and sidecar dirs for automatic cache invalidation."""
        parts: list[tuple[str, int, int]] = []
        cat_f = self.store.state_file
        try:
            st = cat_f.stat()
            parts.append(("catalog_state.json", st.st_mtime_ns, st.st_size))
        except OSError:
            parts.append(("catalog_state.json", 0, 0))
        for sub_name, sub_dir in (
            ("defs", self.store.defs_dir),
            ("layouts", self.store.root / "report_layouts"),
            ("dataflows", self.store.root / "dataflows"),
        ):
            if sub_dir.is_dir():
                try:
                    for p in sorted(sub_dir.iterdir(), key=lambda x: x.name):
                        try:
                            st = p.stat()
                            parts.append((f"{sub_name}/{p.name}", st.st_mtime_ns, st.st_size))
                        except OSError:
                            pass
                except OSError:
                    pass
        return tuple(parts)

    def _load_enriched_dataflows(self, state: dict[str, Any]) -> dict[str, dict[str, Any]]:
        enriched: dict[str, dict[str, Any]] = {}
        for df_id, df_meta in (state.get("dataflows") or {}).items():
            df_copy = dict(df_meta)
            raw_def = self.store.read_dataflow_definition(df_id)
            if raw_def:
                parsed_df = parse_dataflow_definition(df_copy, raw_def)
                for k in ("queries", "entities", "description", "generation", "source_types"):
                    if parsed_df.get(k) or k not in df_copy:
                        df_copy[k] = parsed_df.get(k)
            enriched[df_id] = df_copy
        return enriched

    def _load_analyses(self, state: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        use_cache = state is None
        sig = self._compute_catalog_fingerprint() if use_cache else None
        if use_cache and sig == self._cache_sig and self._cached_analyses is not None:
            return self._cached_analyses

        st = state if state is not None else self.store.load_scoped()
        enriched_dfs = self._load_enriched_dataflows(st)
        reports_by_ds: dict[str, list[dict]] = collections.defaultdict(list)
        reports_by_ws: dict[str, list[dict]] = collections.defaultdict(list)
        for r in st["reports"].values():
            rc = dict(r)
            if rc.get("workspace_id"):
                reports_by_ws[rc["workspace_id"]].append(rc)
            if rc.get("dataset_id"):
                lay = self.store.read_report_layout(rc["id"])
                if lay:
                    rc["layout"] = lay
                reports_by_ds[rc["dataset_id"]].append(rc)

        out = []
        for ds_id, m in st["models"].items():
            bundle = self.store.read_tmdl_bundle(m["name"], ds_id)
            if not bundle:
                continue
            vpax_m = self.store.read_vpax_metrics(ds_id)
            out.append(
                analyze_model(
                    m,
                    bundle,
                    reports=reports_by_ds.get(ds_id, []),
                    dataflows=enriched_dfs,
                    fabric_items=st.get("fabric_items"),
                    dataset_dataflow_links=(st.get("dataset_dataflow_links") or {}).get(ds_id, []),
                    vpax_metrics=vpax_m,
                    workspace_reports=reports_by_ws.get(m.get("workspace_id", ""), []),
                )
            )
        if use_cache:
            self._cache_sig = sig
            self._cached_analyses = out
        return out

    @staticmethod
    def resolve_model(
        analyses: list[dict[str, Any]],
        model_query: str,
        workspace_query: str = "",
        role_label: str = "model",
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Resolve a single analyzed model with optional workspace filter and clear ambiguity disclosure."""
        q = (model_query or "").strip().lower()
        ws_q = (workspace_query or "").strip().lower()
        if not q:
            return None, {"error": f"Missing required '{role_label}' identifier."}

        pool = list(analyses)
        if ws_q:
            exact_ws = [a for a in pool if (a.get("workspace") or "").lower() == ws_q]
            pool = exact_ws if exact_ws else [a for a in pool if ws_q in (a.get("workspace") or "").lower()]

        # 1. Exact dataset_id match
        by_id = [a for a in pool if (a.get("dataset_id") or "").lower() == q]
        if len(by_id) == 1:
            return by_id[0], None

        # 2. Exact model name match
        by_exact = [a for a in pool if (a.get("name") or "").lower() == q]
        if len(by_exact) == 1:
            return by_exact[0], None
        if len(by_exact) > 1:
            return None, {
                "error": (
                    f"Ambiguous {role_label} '{model_query}': matched {len(by_exact)} models with the same name. "
                    "Pass a workspace filter or exact dataset_id to disambiguate."
                ),
                "candidates": [
                    {"dataset_id": a["dataset_id"], "name": a["name"], "workspace": a["workspace"]}
                    for a in by_exact
                ],
            }

        # 3. Substring model name match
        by_sub = [a for a in pool if q in (a.get("name") or "").lower()]
        if len(by_sub) == 1:
            return by_sub[0], None
        if len(by_sub) > 1:
            return None, {
                "error": (
                    f"Ambiguous {role_label} '{model_query}': matched {len(by_sub)} models. "
                    "Provide a more specific name, a workspace filter, or the exact dataset_id."
                ),
                "candidates": [
                    {"dataset_id": a["dataset_id"], "name": a["name"], "workspace": a["workspace"]}
                    for a in by_sub
                ],
            }

        ws_note = f" in workspace matching '{workspace_query}'" if workspace_query else ""
        return None, {
            "error": f"Model matching '{model_query}'{ws_note} not found in catalog.",
            "available_models": [
                {"dataset_id": a["dataset_id"], "name": a["name"], "workspace": a["workspace"]}
                for a in analyses[:30]
            ],
            "total_available_models": len(analyses),
            "truncated": len(analyses) > 30,
        }

    def call_tool(self, name: str, args: dict[str, Any]) -> Any:
        raw_name = name
        name = TOOL_NAME_ALIASES.get(name, name)
        args = args or {}
        state = self.store.load_scoped()

        if name == "pbi_get_catalog_summary":
            analyses = self._load_analyses()
            fabric_items = state.get("fabric_items") or {}
            notebooks_cnt = sum(
                1 for it in fabric_items.values() if str(it.get("type") or "").lower() == "notebook"
            )
            return {
                "catalog_dir": str(self.store.root),
                "workspaces": len(state["workspaces"]),
                "models_inventory": len(state["models"]),
                "models_with_tmdl": len(analyses),
                "reports": len(state["reports"]),
                "dataflows": len(state["dataflows"]),
                "fabric_items": len(fabric_items),
                "fabric_notebooks": notebooks_cnt,
                "source_connectors": sorted({s for a in analyses for s in a["source_types"]}),
                "total_measures": sum(a["stats"]["measures"] for a in analyses),
                "total_tables": sum(a["stats"]["tables"] for a in analyses),
            }

        if name == "pbi_list_models":
            ws_q = (args.get("workspace") or "").lower()
            s_q = (args.get("search") or "").lower()
            items = []
            for a in self._load_analyses():
                if ws_q and ws_q not in a["workspace"].lower():
                    continue
                blob = f"{a['name']} {' '.join(a['source_types'])}".lower()
                if s_q and s_q not in blob:
                    continue
                crit_cnt = sum(1 for f in a["findings"] if f.get("severity") == "bad")
                warn_cnt = sum(1 for f in a["findings"] if f.get("severity") == "warn")
                info_cnt = sum(1 for f in a["findings"] if f.get("severity") == "info")
                vp = a.get("vpax") or {}
                rt = a.get("refresh_telemetry") or {}
                row: dict[str, Any] = {
                    "dataset_id": a["dataset_id"],
                    "name": a["name"],
                    "workspace": a["workspace"],
                    "source_types": a["source_types"],
                    "tables": a["stats"]["tables"],
                    "measures": a["stats"]["measures"],
                    "relationships": a["stats"]["relationships"],
                    "reports": len(a["reports"]),
                    "broken_reports": a["stats"].get("broken_reports", 0),
                    "broken_visuals": a["stats"].get("broken_visuals", 0),
                    "broken_active_filters": a["stats"].get("broken_active_filters", 0),
                    "broken_report_dax": a["stats"].get("broken_report_dax", 0),
                    "leftover_report_refs": a["stats"].get("leftover_report_refs", 0),
                    "upstream_dataflows": len(a.get("upstream_dataflows") or []),
                    "refresh_status": (a.get("last_refresh") or {}).get("status", ""),
                    "verdict": (a.get("bpa") or {}).get("verdict") or ("Action required" if crit_cnt else ("Needs attention" if warn_cnt else "Healthy")),
                    "findings_count": crit_cnt + warn_cnt,
                    "critical_count": crit_cnt,
                    "warning_count": warn_cnt,
                    "advice_count": info_cnt,
                }
                if vp.get("source"):
                    row["size_source"] = vp.get("source")
                    row["total_size_mb"] = vp.get("total_size_mb")
                if rt.get("failure_rate_pct") is not None:
                    row["refresh_failure_rate_pct"] = rt.get("failure_rate_pct")
                items.append(row)
            return items

        if name == "pbi_inspect_model":
            analyses = self._load_analyses()
            a, err = self.resolve_model(
                analyses,
                str(args.get("model") or ""),
                str(args.get("workspace") or ""),
                role_label="model",
            )
            if err is not None or a is None:
                return err or {"error": "Model not found in catalog."}

            unref_cols = []
            if a.get("has_parsed_layouts"):
                for tbl in a["parsed"]["tables"]:
                    if tbl.get("auto_date"):
                        continue
                    for c in tbl["columns"]:
                        if (c.get("usage") or {}).get("status") == "unused":
                            unref_cols.append(
                                {
                                    "ref": f"{tbl['name']}[{c['name']}]",
                                    "table": tbl["name"],
                                    "column": c["name"],
                                    "type": c.get("type", ""),
                                }
                            )
            bpa_raw = a.get("bpa") or {}
            return {
                "dataset_id": a["dataset_id"],
                "name": a["name"],
                "workspace": a["workspace"],
                "has_parsed_layouts": bool(a.get("has_parsed_layouts")),
                "verdict": bpa_raw.get("verdict") or "Healthy",
                "stats": a["stats"],
                "source_types": a["source_types"],
                "source_endpoints": a["source_endpoints"],
                "upstream_dataflows": [
                    {
                        "id": df.get("id"),
                        "name": df.get("name"),
                        "workspace": df.get("workspace"),
                        "generation": df.get("generation", 1),
                        "layer": df.get("layer", 1),
                    }
                    for df in (a.get("upstream_dataflows") or [])
                ],
                "tables": a["table_summaries"],
                "unreferenced_columns": unref_cols,
                "relationships": a["parsed"]["relationships"],
                "rls_roles": a["parsed"]["roles"],
                "reports": [r["name"] for r in a["reports"]],
                "vpax": a.get("vpax"),
                "refresh_telemetry": a.get("refresh_telemetry"),
                "bpa": {
                    "verdict": bpa_raw.get("verdict"),
                    "p1_count": bpa_raw.get("p1_count", 0),
                    "p2_count": bpa_raw.get("p2_count", 0),
                    "not_evaluated_rules": bpa_raw.get("not_evaluated_rules") or [],
                },
                "unused_audit_caveats": a.get("unused_audit_caveats") or [],
                "findings": a["findings"],
            }

        if name == "pbi_inspect_table":
            analyses = self._load_analyses(state)
            a, err = self.resolve_model(
                analyses,
                str(args.get("model") or ""),
                str(args.get("workspace") or ""),
                role_label="model",
            )
            if err is not None or a is None:
                return err or {"error": "Model not found in catalog."}
            return inspect_table_detail(
                a,
                table_query=str(args.get("table") or ""),
                column_filter=str(args.get("column_filter") or "all"),
                include_measures=bool(args.get("include_measures", True)),
                include_m_code=bool(args.get("include_m_code", True)),
            )

        if name == "pbi_search_dax_and_m":
            q = (args.get("query") or "").strip().lower()
            limit = _clamp_limit(args.get("limit"), default=50, maximum=200)
            hits = []
            for a in self._load_analyses(state):
                for tbl in a["parsed"]["tables"]:
                    for m in tbl["measures"]:
                        if q in m["name"].lower() or q in m["expr"].lower() or q in m.get("description", "").lower():
                            hits.append(
                                {
                                    "kind": "DAX Measure",
                                    "model": a["name"],
                                    "workspace": a["workspace"],
                                    "table": tbl["name"],
                                    "name": m["name"],
                                    "expression": mask_secrets(format_dax_pretty(m["expr"])),
                                }
                            )
                    for c in tbl["columns"]:
                        if c.get("expr") and (q in c["name"].lower() or q in c["expr"].lower()):
                            hits.append(
                                {
                                    "kind": "Calculated Column",
                                    "model": a["name"],
                                    "workspace": a["workspace"],
                                    "table": tbl["name"],
                                    "name": c["name"],
                                    "expression": mask_secrets(format_dax_pretty(c["expr"])),
                                }
                            )
                    for p in tbl["partitions"]:
                        p_code = p.get("code") or ""
                        if p_code and q in p_code.lower():
                            hits.append(
                                {
                                    "kind": f"Partition ({p['kind']})",
                                    "model": a["name"],
                                    "workspace": a["workspace"],
                                    "table": tbl["name"],
                                    "name": p["name"],
                                    "expression": mask_secrets(p_code[:1200]),
                                    "expression_truncated": len(p_code) > 1200,
                                }
                            )
                for fn in a["parsed"].get("functions") or []:
                    fn_expr = fn.get("expr") or ""
                    if q in (fn.get("name") or "").lower() or q in fn_expr.lower() or q in (fn.get("description") or "").lower():
                        hits.append(
                            {
                                "kind": "DAX Function",
                                "model": a["name"],
                                "workspace": a["workspace"],
                                "name": fn.get("name", ""),
                                "expression": mask_secrets(format_dax_pretty(fn_expr)),
                            }
                        )
            enriched_dfs = self._load_enriched_dataflows(state)
            for df in enriched_dfs.values():
                for qry in df.get("queries") or df.get("entities") or []:
                    m_txt = qry.get("m_code") or qry.get("expression") or ""
                    sql_blobs = " ".join((sq.get("formatted") or sq.get("sql") or "") for sq in (qry.get("native_sql") or []))
                    if q in (qry.get("name") or "").lower() or q in m_txt.lower() or q in sql_blobs.lower():
                        raw_snippet = m_txt or sql_blobs
                        hits.append(
                            {
                                "kind": f"Dataflow Gen{df.get('generation', 1)} Query",
                                "dataflow": df.get("name", ""),
                                "workspace": df.get("workspace", ""),
                                "name": qry.get("name", ""),
                                "expression": mask_secrets(raw_snippet[:1200]),
                                "expression_truncated": len(raw_snippet) > 1200,
                            }
                        )
            sliced = hits[:limit]
            return {
                "query": args.get("query"),
                "total_matches": len(hits),
                "returned": len(sliced),
                "truncated": len(hits) > limit,
                "matches": sliced,
            }

        if name == "pbi_trace_source_impact":
            q = (args.get("source") or "").strip().lower()
            enriched_dfs = self._load_enriched_dataflows(state)
            matched_df_ids: set[str] = set()
            matched_dataflows: list[dict[str, Any]] = []
            for df_id, df in enriched_dfs.items():
                df_hit = q in (df.get("name") or "").lower() or q == df_id.lower()
                for qry in df.get("queries") or df.get("entities") or []:
                    m_txt = qry.get("m_code") or qry.get("code") or qry.get("expression") or ""
                    sql_txt = " ".join((sq.get("sql") or "") for sq in (qry.get("native_sql") or []))
                    ep_txt = " ".join(
                        f"{ep.get('connector', '')} {ep.get('label', '')} {ep.get('server', '')} {ep.get('database', '')}"
                        for ep in (qry.get("endpoints") or [])
                        if isinstance(ep, dict)
                    )
                    src_txt = " ".join(
                        f"{s.get('type', '')} {s.get('detail', '')}"
                        for s in (qry.get("sources") or [])
                        if isinstance(s, dict)
                    )
                    if (
                        q in (qry.get("name") or "").lower()
                        or q in m_txt.lower()
                        or q in sql_txt.lower()
                        or q in ep_txt.lower()
                        or q in src_txt.lower()
                    ):
                        df_hit = True
                if df_hit:
                    matched_df_ids.add(df_id)
                    matched_dataflows.append(
                        {"id": df_id, "name": df.get("name", ""), "workspace": df.get("workspace", ""), "generation": df.get("generation", 1)}
                    )

            impacts = []
            for a in self._load_analyses(state):
                matched_tables = []
                up_df_ids = {df.get("id") for df in (a.get("upstream_dataflows") or []) if df.get("id")}
                df_linked = bool(matched_df_ids & up_df_ids)
                for tbl in a["parsed"]["tables"]:
                    part_hit = any(
                        q in (p.get("code") or "").lower() or any(did.lower() in (p.get("code") or "").lower() for did in matched_df_ids)
                        for p in tbl["partitions"]
                    )
                    if part_hit or q in tbl["name"].lower():
                        matched_tables.append(tbl["name"])
                if not matched_tables and df_linked:
                    matched_tables = [t["name"] for t in a["table_summaries"] if "Power BI Dataflow" in (t.get("source_types") or [])]
                if matched_tables or df_linked:
                    t_set = set(matched_tables)
                    impacted_measures = [
                        mi["name"]
                        for mi in (a["lineage"] or {}).values()
                        if mi["table"] in t_set or any(split_qualified_ref(c)[0] in t_set for c in mi.get("upstream_columns", []))
                    ]
                    impacts.append(
                        {
                            "model": a["name"],
                            "workspace": a["workspace"],
                            "impacted_tables": matched_tables,
                            "impacted_measures": impacted_measures[:40],
                            "impacted_measures_total": len(impacted_measures),
                            "impacted_measures_truncated": len(impacted_measures) > 40,
                            "downstream_reports": [{"name": r["name"], "workspace": r.get("workspace", "")} for r in a["reports"]],
                        }
                    )
            return {
                "source_query": args.get("source"),
                "impacted_dataflows": matched_dataflows,
                "impacted_models_count": len(impacts),
                "impacts": impacts,
            }

        if name == "pbi_get_measure_lineage":
            m_q = (args.get("measure") or "").strip().lower()
            mdl_q = (args.get("model") or "").strip().lower()
            limit = _clamp_limit(args.get("limit"), default=25, maximum=100)
            results = []
            for a in self._load_analyses(state):
                if mdl_q and mdl_q not in a["name"].lower() and mdl_q != a["dataset_id"].lower():
                    continue
                for m_key, mi in (a["lineage"] or {}).items():
                    if m_q == mi["name"].lower() or m_q in m_key.lower():
                        results.append(
                            {
                                "model": a["name"],
                                "workspace": a["workspace"],
                                "measure": mi["name"],
                                "table": mi["table"],
                                "expression": mask_secrets(format_dax_pretty(mi.get("expr", ""))),
                                "uses_columns": mi.get("upstream_columns", []),
                                "uses_measures": mi.get("upstream_measures", []),
                                "used_by_measures": mi.get("downstream_measures", []),
                                "used_in_reports": mi.get("used_in_reports", []),
                                "downstream_reports": [r["name"] for r in a["reports"]],
                            }
                        )
            sliced = results[:limit]
            return {
                "measure_query": args.get("measure"),
                "total_matches": len(results),
                "returned": len(sliced),
                "truncated": len(results) > limit,
                "matches": sliced,
            }

        if name == "pbi_trace_measure_end_to_end":
            m_q = (args.get("measure") or "").strip()
            mdl_q = (args.get("model") or "").strip().lower()
            out_fmt = (args.get("format") or "markdown").strip().lower()
            analyses = self._load_analyses(state)
            if mdl_q:
                analyses = [a for a in analyses if mdl_q in a["name"].lower() or mdl_q == a["dataset_id"].lower()]
            graph = build_e2e_graph(self.store, analyses)
            matches = find_nodes(graph, m_q, kinds=["measure"])
            if not matches:
                return {"error": f"No DAX measure matching '{m_q}' found in catalog."}
            primary = matches[0]
            other_cands = [m["id"] for m in matches[1:10]]
            if out_fmt == "json":
                sub = trace_upstream(graph, primary["id"])
                return {
                    "matched_measure": primary,
                    "total_candidates": len(matches),
                    "other_candidates": other_cands,
                    "truncated_candidates": len(matches) > 10,
                    "upstream_trace": sub,
                }
            md_doc = render_measure_doc_markdown(graph, primary["id"])
            return {
                "measure_id": primary["id"],
                "label": primary.get("label"),
                "model": primary.get("model"),
                "total_candidates": len(matches),
                "other_candidates": other_cands,
                "truncated_candidates": len(matches) > 10,
                "markdown": mask_secrets(md_doc),
            }

        if name == "pbi_inspect_report_layout":
            rep_q = (args.get("report") or "").strip().lower()
            include_vis = bool(args.get("include_visuals", True))
            redact_lit = bool(args.get("redact_literals", True))
            limit = _clamp_limit(args.get("limit"), default=30, maximum=100)
            analyses = self._load_analyses(state)
            graph = build_e2e_graph(self.store, analyses)
            enriched_rep_by_id: dict[str, dict] = {}
            for a in analyses:
                for r in a.get("reports") or []:
                    enriched_rep_by_id[r["id"]] = r

            reports_out = []
            for rep_id, rep_meta in sorted(
                state["reports"].items(),
                key=lambda kv: (kv[1].get("workspace", "").lower(), kv[1].get("name", "").lower()),
            ):
                if rep_q and rep_q not in rep_id.lower() and rep_q not in (rep_meta.get("name") or "").lower():
                    continue
                enr = enriched_rep_by_id.get(rep_id) or rep_meta
                lay = enr.get("layout") or self.store.read_report_layout(rep_id)
                if lay and redact_lit:
                    lay = redact_report_layout_literals(lay)
                ds_id = rep_meta.get("dataset_id") or ""
                ds_name = (state["models"].get(ds_id) or {}).get("name", "")
                entry: dict[str, Any] = {
                    "id": rep_id,
                    "name": rep_meta.get("name", ""),
                    "workspace": rep_meta.get("workspace", ""),
                    "dataset_id": ds_id,
                    "model": ds_name,
                    "has_layout": bool(lay),
                }
                if lay:
                    pages_raw = lay.get("pages") or []
                    entry["format"] = lay.get("format", "")
                    entry["pages_count"] = len(pages_raw)
                    entry["visuals_count"] = sum(len(p.get("visuals") or []) for p in pages_raw)
                    entry["report_measures"] = [
                        {
                            "table": rm.get("table", ""),
                            "name": rm.get("name", ""),
                            "expression": mask_secrets(format_dax_pretty(rm.get("expr", ""))),
                        }
                        for rm in (lay.get("report_measures") or [])
                    ]
                    entry["broken_visuals_count"] = int(enr.get("broken_visuals_count") or 0)
                    entry["broken_refs"] = enr.get("broken_refs") or []
                    active_flts = enr.get("broken_active_filters") or []
                    entry["broken_active_filters"] = redact_report_layout_literals({"broken_active_filters": active_flts})["broken_active_filters"] if redact_lit else active_flts
                    entry["broken_report_dax"] = enr.get("broken_report_dax") or []
                    entry["leftover_refs"] = enr.get("leftover_refs") or []
                    if include_vis:
                        pages_out = []
                        for p in pages_raw:
                            vis_list = []
                            for v in p.get("visuals") or []:
                                fields_out = []
                                for fld in v.get("fields") or []:
                                    f_tbl = fld.get("entity") or fld.get("table") or ""
                                    f_nm = fld.get("property") or fld.get("name") or ""
                                    nid = resolve_field_node_id(graph, ds_id, f_tbl, f_nm, fld.get("kind")) if ds_id else None
                                    fields_out.append({**fld, "e2e_node_id": nid})
                                vis_list.append(
                                    {
                                        "id": v.get("id", ""),
                                        "type": v.get("type", ""),
                                        "title": v.get("title", ""),
                                        "hidden": bool(v.get("hidden")),
                                        "parent": v.get("parent", ""),
                                        "rect": {
                                            "x": v.get("x", 0),
                                            "y": v.get("y", 0),
                                            "w": v.get("width", v.get("w", 0)),
                                            "h": v.get("height", v.get("h", 0)),
                                            "z": v.get("z", 0),
                                        },
                                        "fields": fields_out,
                                        "filters": v.get("filters") or [],
                                        "selection": v.get("selection") if v.get("selection") is not None else [],
                                    }
                                )
                            pages_out.append(
                                {
                                    "name": p.get("name", ""),
                                    "hidden": bool(p.get("hidden")),
                                    "width": p.get("width", 1280),
                                    "height": p.get("height", 720),
                                    "filters": p.get("filters") or [],
                                    "visuals": vis_list,
                                }
                            )
                        entry["pages"] = pages_out
                reports_out.append(entry)
            sliced = reports_out[:limit]
            return {
                "total_matches": len(reports_out),
                "returned": len(sliced),
                "truncated": len(reports_out) > limit,
                "reports": sliced,
            }

        if name == "pbi_audit_catalog_health":
            sev = (args.get("severity") or "").strip().lower()
            cat_q = (args.get("category") or "").strip().lower()
            limit = _clamp_limit(args.get("limit"), default=100, maximum=500)
            sev_order = {"bad": 0, "warn": 1, "info": 2}
            findings = []
            for a in self._load_analyses():
                for f in a["findings"]:
                    f_sev = (f.get("severity") or "warn").lower()
                    f_cat = (f.get("category") or "general").lower()
                    if sev and f_sev != sev:
                        continue
                    if cat_q and f_cat != cat_q:
                        continue
                    findings.append({"model": a["name"], "workspace": a["workspace"], **f})
            findings.sort(key=lambda x: (sev_order.get((x.get("severity") or "warn").lower(), 9), (x.get("model") or "").lower()))
            sliced = findings[:limit]
            # Legacy v1.1 alias MUST keep returning the bare list for backwards compatibility
            if raw_name == "pbi_health_audit":
                return sliced
            by_sev = dict(collections.Counter((f.get("severity") or "warn").lower() for f in findings))
            by_cat = dict(collections.Counter((f.get("category") or "general").lower() for f in findings))
            return {
                "total_matches": len(findings),
                "returned": len(sliced),
                "truncated": len(findings) > limit,
                "counts_by_severity": by_sev,
                "counts_by_category": by_cat,
                "findings": sliced,
            }

        if name == "pbi_find_unused_fields":
            analyses = self._load_analyses(state)
            a, err = self.resolve_model(
                analyses,
                str(args.get("model") or ""),
                str(args.get("workspace") or ""),
                role_label="model",
            )
            if err is not None or a is None:
                return err or {"error": "Model not found in catalog."}
            return collect_unused_fields(
                a,
                field_type=str(args.get("field_type") or "all"),
                table=str(args.get("table") or ""),
                include_hidden=bool(args.get("include_hidden", True)),
                include_calculated=bool(args.get("include_calculated", True)),
            )

        if name == "pbi_generate_cleanup_script":
            analyses = self._load_analyses(state)
            a, err = self.resolve_model(
                analyses,
                str(args.get("model") or ""),
                str(args.get("workspace") or ""),
                role_label="model",
            )
            if err is not None or a is None:
                return err or {"error": "Model not found in catalog."}
            inc = args.get("include_fields")
            exc = args.get("exclude_fields")
            return generate_cleanup_csx(
                a,
                action=str(args.get("action") or "hide"),
                field_type=str(args.get("field_type") or "all"),
                table=str(args.get("table") or ""),
                include_fields=list(inc) if isinstance(inc, list) else None,
                exclude_fields=list(exc) if isinstance(exc, list) else None,
                dry_run_comment=bool(args.get("dry_run_comment", False)),
            )

        if name == "pbi_diff_model":
            analyses = self._load_analyses(state)
            base_a, base_err = self.resolve_model(
                analyses,
                str(args.get("base_model") or ""),
                str(args.get("base_workspace") or ""),
                role_label="base_model",
            )
            if base_err is not None or base_a is None:
                return base_err or {"error": "Base model not found in catalog."}
            target_a, target_err = self.resolve_model(
                analyses,
                str(args.get("target_model") or ""),
                str(args.get("target_workspace") or ""),
                role_label="target_model",
            )
            if target_err is not None or target_a is None:
                return target_err or {"error": "Target model not found in catalog."}
            return diff_semantic_models(
                base_a,
                target_a,
                check_report_impact=bool(args.get("check_report_impact", True)),
                ignore_formatting_only=bool(args.get("ignore_formatting_only", True)),
            )

        if name == "pbi_generate_portal":
            idx = generate_portal(self.store, anonymous=bool(args.get("anonymous")))
            return {"portal_index": str(idx)}

        raise ValueError(f"Unknown MCP tool: {name}")


def handle_jsonrpc_message(engine: CatalogMcpEngine, msg: Any) -> dict[str, Any] | None:
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid JSON-RPC request object"}}
    method = str(msg.get("method") or "")
    req_id = msg.get("id")

    if method.startswith("notifications/"):
        return None

    if method == "initialize":
        req_ver = str((msg.get("params") or {}).get("protocolVersion") or "")
        negotiated = req_ver if req_ver in SUPPORTED_PROTOCOL_VERSIONS else PROTOCOL_VERSION
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": negotiated,
                "capabilities": {"tools": {}, "prompts": {}},
                "serverInfo": SERVER_INFO,
                "instructions": SERVER_INSTRUCTIONS,
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS_SPEC}}

    if method == "tools/call":
        params = msg.get("params") or {}
        t_name = params.get("name", "")
        t_args = params.get("arguments") or {}
        try:
            payload = engine.call_tool(t_name, t_args)
            safe_text = mask_secrets(json.dumps(payload, indent=2, ensure_ascii=False))
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": safe_text}], "isError": False},
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": mask_secrets(str(exc))}], "isError": True},
            }

    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": PROMPTS_SPEC}}

    if method == "prompts/get":
        params = msg.get("params") or {}
        p_name = str(params.get("name") or "")
        p_args = params.get("arguments") or {}
        try:
            rendered = _render_prompt_messages(p_name, p_args if isinstance(p_args, dict) else {})
            return {"jsonrpc": "2.0", "id": req_id, "result": rendered}
        except (KeyError, ValueError) as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": mask_secrets(str(exc))},
            }

    if req_id is not None:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}
    return None


def run_mcp_stdio(catalog_dir: str | Path) -> None:
    """Serve MCP over stdin/stdout supporting both newline-delimited JSON and Content-Length framing."""
    store = CatalogStore(catalog_dir)
    engine = CatalogMcpEngine(store)
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer

    while True:
        first_line = stdin.readline()
        if not first_line:
            break
        stripped = first_line.strip()
        if not stripped:
            continue

        use_framing = False
        if stripped.lower().startswith(b"content-length:"):
            use_framing = True
            try:
                length = int(stripped.split(b":", 1)[1].strip())
            except ValueError:
                continue
            while True:
                hdr = stdin.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            raw_body = stdin.read(max(0, length))
        else:
            raw_body = stripped

        try:
            msg = json.loads(raw_body.decode("utf-8", errors="replace"))
        except Exception:
            continue

        try:
            resp = handle_jsonrpc_message(engine, msg)
        except Exception as exc:
            req_id = msg.get("id") if isinstance(msg, dict) else None
            resp = {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32603, "message": mask_secrets(f"Internal MCP server error: {exc}")},
            }
        if resp is not None:
            encoded = json.dumps(resp, ensure_ascii=False).encode("utf-8")
            try:
                if use_framing:
                    stdout.write(f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii") + encoded)
                else:
                    stdout.write(encoded + b"\n")
                stdout.flush()
            except BrokenPipeError:
                break
