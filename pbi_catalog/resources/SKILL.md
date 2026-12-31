---
name: pbi-doc-generator
description: Agentic BI playbook for pbi-doc-generator v1.3.1: Power BI & Microsoft Fabric semantic model catalog, model memory sizing, DAX-to-SQL end-to-end lineage, report layout X-Ray, unused-field Tabular Editor (.csx) cleanup scripts, semantic model diffing, and MCP server setup.
---

# pbi-doc-generator Agent Playbook (v1.3.1)

`pbi-doc-generator` turns local or Power BI / Microsoft Fabric workspaces into a queryable, read-only local catalog with an offline HTML Documentation Portal and a 14-tool Model Context Protocol (MCP) server (`pbi-doc-generator-mcp`).

Use this playbook whenever you are connecting an AI assistant to Power BI / Fabric metadata, auditing semantic models, tracing DAX KPIs back to SQL or Fabric Lakehouses, checking breaking changes between environments (PROD vs DEV), or generating safe Tabular Editor cleanup scripts.

---

## 1. Quick Install

### Python / PyPI (Recommended)
```bash
pip install pbi-doc-generator
```

### Windows Portable `.zip` (No Python Required)
Download the latest Windows Portable `.zip` from GitHub Releases, extract it anywhere, and double-click `PBI_Doc_Generator.exe` (or invoke `PBI_Doc_Generator.exe` for `mcp` / `scan` / `diff`).

### Build or Refresh Your Local Catalog
```bash
# Option A: Interactive Web Studio (default on http://127.0.0.1:8765)
pbi-doc-generator studio

# Option B: Headless Power BI / Fabric read-only scan
pbi-doc-generator scan --auth oauth --workspace "Finance BI"

# Option C: Import local .pbix, .pbip, .xlsx, .SemanticModel, or Fabric Git workspace folder
pbi-doc-generator import-local ./SalesAnalytics.pbip

# Option D: Compare two models in the catalog (e.g. PROD vs DEV)
pbi-doc-generator diff "Sales Core" "Sales Core" --base-workspace "BI PROD" --target-workspace "BI DEV"
```

Default catalog location: `~/.pbi-doc-generator/catalog` (override via `PBI_CATALOG_DIR` or `--catalog`).

---

## 2. MCP Client Configuration

All configurations below use the canonical server key `"pbi-doc-generator"` and communicate over stdio (JSON-RPC 2.0, MCP protocol `2025-03-26`, backwards compatible with `2024-11-05` and `2025-06-18`).

### VS Code Copilot (`.vscode/mcp.json`)
```json
{
  "servers": {
    "pbi-doc-generator": {
      "type": "stdio",
      "command": "pbi-doc-generator",
      "args": ["mcp"],
      "env": {
        "PBI_CATALOG_DIR": "${userHome}/.pbi-doc-generator/catalog"
      }
    }
  }
}
```

### Claude Desktop (`claude_desktop_config.json`)
```json
{
  "mcpServers": {
    "pbi-doc-generator": {
      "command": "pbi-doc-generator",
      "args": ["mcp"],
      "env": {
        "PBI_CATALOG_DIR": "/path/to/.pbi-doc-generator/catalog"
      }
    }
  }
}
```

### Cursor (`.cursor/mcp.json`)
```json
{
  "mcpServers": {
    "pbi-doc-generator": {
      "command": "pbi-doc-generator",
      "args": ["mcp"],
      "env": {
        "PBI_CATALOG_DIR": "/path/to/.pbi-doc-generator/catalog"
      }
    }
  }
}
```

### Claude Code CLI
```bash
claude mcp add pbi-doc-generator -- pbi-doc-generator mcp
```
To pin a custom catalog folder:
```bash
claude mcp add -e PBI_CATALOG_DIR=/path/to/catalog pbi-doc-generator -- pbi-doc-generator mcp
```

### Antigravity (`mcp_config.json`)
```json
{
  "mcpServers": {
    "pbi-doc-generator": {
      "command": "pbi-doc-generator",
      "args": ["mcp"],
      "env": {
        "PBI_CATALOG_DIR": "/path/to/.pbi-doc-generator/catalog"
      }
    }
  }
}
```

---

## 3. Complete 14-Tool Decision Matrix

### 4-Step Discovery Escalation Ladder
Start broad and escalate only to the granularity you need:
1. **`pbi_get_catalog_summary`**: Counts and connector inventory only (orient yourself).
2. **`pbi_list_models`**: List models with dataset GUIDs, workspaces, table/measure counts, and finding counts.
3. **`pbi_inspect_model`**: Model-wide blueprint (table summaries, relationships, RLS/OLS roles, upstream Dataflows, findings). Does NOT return individual DAX measure formulas or full M scripts.
4. **`pbi_inspect_table`**: Deep single-table detail (every column with metadata/usage, every hosted DAX measure with formatted expression and lineage, complete unclipped Power Query M partitions, native SQL, hierarchies, calculation items, and inbound/outbound relationships).

### Critical Lineage Disambiguation
- Use **`pbi_get_measure_lineage`** for **fast, DAX-layer-only, BIDIRECTIONAL** lineage: direct columns, base measures, **downstream dependent KPIs**, and bound reports.
- Use **`pbi_trace_measure_end_to_end`** for **deep, UPSTREAM-ONLY, multi-hop** lineage: Dependent Measures -> Columns & Tables -> Power Query M Steps -> Dataflows (Gen1/Gen2) / Fabric Notebooks & Lakehouse Delta Tables -> Native SQL & Physical Sources.
- Need both full upstream SQL and downstream dependent KPIs? Call **both** tools.

### Full 14-Tool Reference

| Tool Name | Read-Only | When to Use | When NOT to Use |
| --- | :---: | --- | --- |
| `pbi_get_catalog_summary` | Yes | First orientation step: counts of workspaces, models, reports, Dataflows, Fabric items, tables, measures, connectors. | Do NOT use to list individual models or inspect schema (`pbi_list_models`, `pbi_inspect_model`). |
| `pbi_list_models` | Yes | Find exact model names, dataset GUIDs, workspaces, refresh status, and finding counts. | Do NOT use to inspect tables, relationships, or DAX (`pbi_inspect_model`, `pbi_inspect_table`). |
| `pbi_inspect_model` | Yes | Inspect one model's architecture: table summaries, relationships, RLS/OLS roles, upstream Dataflows, and health findings. | Does NOT return individual DAX measure formulas or full M code (use `pbi_inspect_table`). |
| `pbi_inspect_table` | Yes | Deep single-table view: full column metadata/usage (filterable), hosted DAX measures, complete unclipped M code, steps, native SQL, hierarchies, calculation items, relationships. | Do NOT use for catalog-wide keyword search (`pbi_search_dax_and_m`) or multi-hop KPI-to-SQL lineage (`pbi_trace_measure_end_to_end`). |
| `pbi_search_dax_and_m` | Yes | Substring search across DAX measures, calculated columns, model M partitions, Dataflow queries, and Native SQL across all models. | Do NOT use for structured upstream source blast-radius analysis (`pbi_trace_source_impact`). |
| `pbi_trace_source_impact` | Yes | Downstream blast-radius from a physical server, database, view, SharePoint site, or Dataflow to impacted Dataflows, tables, models, measures, and reports. | Do NOT use to trace a DAX measure backwards to SQL (`pbi_trace_measure_end_to_end`). |
| `pbi_get_measure_lineage` | Yes | Fast DAX-layer BIDIRECTIONAL lineage (upstream columns/measures + downstream dependent KPIs and reports). | Do NOT use to trace into M, Dataflows, Fabric Notebooks, or SQL (`pbi_trace_measure_end_to_end`). |
| `pbi_trace_measure_end_to_end` | Yes | Deep UPSTREAM-ONLY multi-hop KPI documentation from DAX through M, Dataflows, Fabric Notebooks/Lakehouses, and Native SQL (Markdown or JSON). | Do NOT use to find downstream dependent measures (`pbi_get_measure_lineage`). |
| `pbi_inspect_report_layout` | Yes | Inspect PBIR/PBIX pages, visual containers, field bindings (with E2E node IDs), filters, slicers, thin-report DAX, and broken refs. | Do NOT use for semantic model tables or model DAX (`pbi_inspect_model`, `pbi_inspect_table`). |
| `pbi_audit_catalog_health` | Yes | Catalog-wide governance triage: refresh failures, staleness, non-prod endpoints, broken visual refs, deleted Dataflows, bidirectional joins, RLS gaps. | Do NOT use to list every unused column/measure (`pbi_find_unused_fields`). |
| `pbi_find_unused_fields` | Yes | Audit one model for unused columns and measures across intra-model refs and scanned bound reports (with `has_parsed_layouts` guard). | Do NOT use to generate executable Tabular Editor code directly (`pbi_generate_cleanup_script`). |
| `pbi_generate_cleanup_script` | Yes | Generate a reviewable, leaf-first Tabular Editor 2/3 C# (`.csx`) script to hide (default) or delete unused fields. Does NOT write to disk or alter any model. | Do NOT skip `pbi_find_unused_fields` review first; never force `delete` without user confirmation. |
| `pbi_diff_model` | Yes | Compare two catalog models (e.g. PROD vs DEV) across tables, columns, measures, relationships, partitions, expressions, RLS, breaking changes, and base report impact. | Do NOT use to inspect a single model (`pbi_inspect_model`). |
| `pbi_generate_portal` | **No** (local disk only) | Rebuild offline static HTML/CSS/JS portal under `<catalog_dir>/portal/` (and clean stale model HTML files). Makes zero Power BI Service API calls. | Do NOT call during read-only Q&A unless the user explicitly wants refreshed portal HTML files. |

> **Backwards-compatible aliases:** Legacy v1.1 names (`pbi_catalog_summary`, `pbi_source_impact`, `pbi_measure_lineage`, `pbi_report_layout`, `pbi_health_audit`) remain silently accepted by `tools/call`, though only the 14 canonical names above are advertised in `tools/list`.

---

## 4. Built-In MCP Slash Prompts

The server exposes 4 ready-to-run workflow prompts via `prompts/list` and `prompts/get`:

1. **`audit-semantic-model`** (`model` required)
   - Runs a structured architecture, governance, security, broken-ref, and bloat audit across `pbi_inspect_model`, `pbi_inspect_table`, `pbi_find_unused_fields`, and `pbi_inspect_report_layout`.
2. **`trace-breaking-change`** (`source` required, `change_description` optional)
   - Combines `pbi_trace_source_impact`, `pbi_search_dax_and_m`, `pbi_inspect_table`, and `pbi_get_measure_lineage` to map full blast radius before a DB/view/Dataflow change.
3. **`find-unused-bloat`** (`model` required, `action` optional: `"hide"` or `"delete"`)
   - Runs `pbi_find_unused_fields` (enforcing `has_parsed_layouts`), summarizes bloat, and prepares a safe Tabular Editor `.csx` script via `pbi_generate_cleanup_script`.
4. **`explain-dax-chain`** (`measure` required, `model` optional)
   - Pairs `pbi_trace_measure_end_to_end` (upstream to SQL/Lakehouse) with `pbi_get_measure_lineage` (downstream KPIs/reports) for complete KPI documentation.

---

## 5. Mandatory Agent Safety Rules

1. **Respect the `has_parsed_layouts` guard:** Never recommend hiding or deleting "unused" fields if `has_parsed_layouts` is `false`. Without scanned bound report layouts, report-only columns and measures cannot be observed and would produce false positives.
2. **Default to `action="hide"` before `action="delete"`:** When generating Tabular Editor `.csx` scripts via `pbi_generate_cleanup_script`, default to `action="hide"` (which hides fields and tags `.Description` with `[Deprecated by pbi-doc-generator audit]`) for one release cycle before recommending permanent deletion.
3. **Always state the scope caveat before deletion:** Remind users to verify unscanned workspaces, Analyze in Excel workbooks, Paginated Reports, and external XMLA consumers before permanently deleting any field.
4. **Disclose truncation and disambiguate workspaces:** Always check `truncated` and `total_matches` fields returned by search/lineage/report tools. If `pbi_search_dax_and_m` sets `expression_truncated: true`, call `pbi_inspect_table` for the complete unclipped Power Query M script. When a model name exists in multiple workspaces (such as DEV and PROD), pass `workspace` (or `base_workspace` / `target_workspace` on `pbi_diff_model`) or the exact `dataset_id`.
5. **Be transparent about side effects:** 13 of the 14 MCP tools are strictly read-only (`readOnlyHint: true`). Only `pbi_generate_portal` writes files, and exclusively to the local `<catalog_dir>/portal/` directory with zero Power BI Service API calls. All secrets (passwords, SAS tokens, account keys, bearer tokens) are automatically redacted before output.
