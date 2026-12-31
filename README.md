# pbi-doc-generator: Open-Source Power BI & Fabric Documentation, Lineage, Memory & MCP Tool

[![PyPI version](https://img.shields.io/pypi/v/pbi-doc-generator?color=025DA4&label=PyPI)](https://pypi.org/project/pbi-doc-generator/)
[![CI](https://github.com/djrien-ai/pbi-doc-generator/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/djrien-ai/pbi-doc-generator/actions/workflows/ci.yml)
[![Latest Release](https://img.shields.io/github/v/release/djrien-ai/pbi-doc-generator?label=Release&color=0284c7)](https://github.com/djrien-ai/pbi-doc-generator/releases/latest)
[![Live Demo](https://img.shields.io/badge/Live_Demo-Explore_v1.3-2563eb)](https://djrien-ai.github.io/pbi-doc-generator/)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://github.com/djrien-ai/pbi-doc-generator/blob/main/LICENSE)
[![djrien-ai/pbi-doc-generator MCP server](https://glama.ai/mcp/servers/djrien-ai/pbi-doc-generator/badges/score.svg)](https://glama.ai/mcp/servers/djrien-ai/pbi-doc-generator)

[**Live Interactive Demo**](https://djrien-ai.github.io/pbi-doc-generator/) &bull; [**Download Windows `.zip` (No Python)**](https://github.com/djrien-ai/pbi-doc-generator/releases/latest/download/PBI_Doc_Generator_Windows_Portable.zip) &bull; [**Quick Start (`pip install`)**](#quick-start) &bull; [**Ask AI (Copilot / Claude MCP)**](#talk-to-your-power-bi-estate-local-mcp-server) &bull; [**Compare**](#how-it-compares) &bull; [**FAQ**](#frequently-asked-questions) &bull; [**Security**](https://github.com/djrien-ai/pbi-doc-generator/blob/main/SECURITY.md) &bull; [**Roadmap**](https://github.com/djrien-ai/pbi-doc-generator/blob/main/ROADMAP.md)

**Free, open-source Power BI & Microsoft Fabric documentation and audit tool for `.pbix`, `.pbip`/`TMDL`, `.xlsx` and live workspaces.** Generate an offline interactive documentation portal (tables, columns, relationships, DAX, Power Query M, RLS, Star Schemas, Word/PDF/Markdown exports), see which tables and columns use the most memory, pinpoint broken report visuals and active broken filters, clean up unused fields safely with Tabular Editor `.csx`, track refresh reliability, trace SQL/Dataflow/Fabric Notebook lineage to exact visuals, diff `DEV` vs. `PROD` in CI, and query your estate through a **14-tool local MCP server** (`Copilot`, `Claude`, `Cursor`). Zero Tenant Admin, zero cloud upload, MIT open source.

<p align="center">
  <a href="https://djrien-ai.github.io/pbi-doc-generator/">
    <img src="https://raw.githubusercontent.com/djrien-ai/pbi-doc-generator/main/docs/media/v1_3_walkthrough.gif" width="420" alt="pbi-doc-generator v1.3 walkthrough showing model memory size, broken visuals in Report X-Ray, safe cleanup dialog, and workspace scope bar - click to open the live demo">
  </a>
</p>

| Model Memory Size & Unused Import RAM | Multi-Workspace Overview & Scope Bar |
| :---: | :---: |
| ![Model memory size and unused Import column RAM savings in pbi-doc-generator v1.3](https://raw.githubusercontent.com/djrien-ai/pbi-doc-generator/main/docs/media/v1_3_model_size.png) | ![Multi-workspace portal overview, workspace scope bar and health verdicts in pbi-doc-generator v1.3](https://raw.githubusercontent.com/djrien-ai/pbi-doc-generator/main/docs/media/v1_3_portal_overview.png) |
| **Safe Unused-Field Cleanup Dialog (`.csx`)** | **16:9 Report X-Ray: Metadata-Based Report Look & Broken Visuals** |
| ![Unified safe cleanup dialog with live Import RAM savings in pbi-doc-generator v1.3](https://raw.githubusercontent.com/djrien-ai/pbi-doc-generator/main/docs/media/v1_3_cleanup_dialog.png) | ![16:9 Report X-Ray Metadata-Based Report Look showing theme colors, headers, table columns and broken visuals in pbi-doc-generator v1.3.1](https://raw.githubusercontent.com/djrien-ai/pbi-doc-generator/main/docs/media/v1_3_report_xray.png) |

> [!TIP]
> **Try `v1.3.1` in 30 Seconds**
> - **Interactive Browser Demo (Zero Install):** [**Explore the Live `v1.3` Portal**](https://djrien-ai.github.io/pbi-doc-generator/)
> - **Via PyPI (Windows / macOS / Linux):** `pip install pbi-doc-generator` -> run `pbi-doc-generator` *(package on [PyPI](https://pypi.org/project/pbi-doc-generator/))*
> - **Windows Portable (No Python required):** [**Download `PBI_Doc_Generator_Windows_Portable.zip`**](https://github.com/djrien-ai/pbi-doc-generator/releases/latest/download/PBI_Doc_Generator_Windows_Portable.zip) -> Extract All -> run `PBI_Doc_Generator.exe`

---

## Built for Both Worlds

Most Power BI tools stop at a single `.pbix` file, while Power BI's native Lineage View stops at the container boundary (`Dataflow -> Semantic Model -> Report`) without showing which tables consume memory, which SQL query or Fabric Notebook drives a measure, or which visual breaks when a column is dropped. `pbi-doc-generator v1.3` serves both classic Power BI estates and modern Microsoft Fabric lakehouses inside one calm **4-tab offline portal** with built-in contextual Help and an offline User Guide:

### For Power BI Pro & Premium Developers
- **Model Memory Size (`--model-size` / Studio opt-in):** See which tables and columns use the most memory, without opening another tool. Runs 2 read-only metadata queries (`INFO.STORAGETABLECOLUMNS()` / `INFO.STORAGETABLECOLUMNSEGMENTS()`) per Power BI Service model in parallel to show table share, column memory, and potential RAM savings (`up to X MB`) for unused Import/Dual columns (never claiming RAM savings for Direct Lake or DirectQuery; local `.pbix` files show `"Estimated from .pbix storage"`). Tested on dedicated capacity; not yet verified on Pro or PPU workspaces. For deeper byte-level encoding and segment diagnostics on a single model, DAX Studio / VertiPaq Analyzer remains the dedicated deep profiler.
- **Refresh Reliability & Schedule Telemetry:** Tracks up to 20 recent refresh runs per model with Failure Rate, Median duration, p95 duration (once >= 10 completed runs exist), scheduled slots, upstream Dataflow timing-clash alerts, and clean HTTP 403 (`Not available with your role`) handling.
- **16:9 Report X-Ray (Metadata-Based Report Look + Wireframe Toggle):** Click any report (`PBIR` or legacy `report.json`, locally or from Service without Fabric capacity) to inspect pages rendered with their real Power BI theme colors, page canvas, header shapes, textbox titles, navigator pills, and table column headers (pure metadata, zero live data), with a 1-click toggle back to classic `Wireframe`. Strictly separates **Critical** broken visuals (always surfaced in a top overlay layer so covering shapes never hide them) from **Warning** active filters on missing fields and **Advice** leftover sort/formatting/empty-filter references.
- **14 Built-In Best Practice Rules & Clear Health Verdicts:** Evaluates models across DAX, Data Model, Formatting, and Performance with categorical verdicts (`Healthy`, `Needs attention`, `Action required`), keeping optional `Advice` collapsed by default and out of finding totals.
- **Unified Safe Unused-Field Cleanup Dialog (`.csx`):** Audits columns and DAX measures across intra-model references (relationships, DAX, UDFs, SortBy, hierarchies, Field Parameters, RLS) and scanned bound reports, then opens one guided Tabular Editor 2/3 `.csx` dialog (defaulting to non-destructive `Hide`, blocking unsafe `Delete` when dependent fields are excluded, and supporting both `Download script` and `Copy script`).
- **RLS-Bypass Radar, Hidden Filters, Bookmarks & Custom Visuals:** Catches workspace `Admin`/`Member`/`Contributor` roles silently bypassing RLS, hidden/locked hardcoded filters, stale bookmarks, implicit measures, and pages with `>15` data visuals.
- **`DEV` vs. `PROD` Breaking-Change Diff & CI Gate (`--fail-on-breaking`):** Compares tables, columns, DAX measures, relationships, partitions, and RLS across environments, lists impacted `PROD` report visuals, and returns exit code `3` on breaking changes for CI/CD pipelines.
- **Zero-Python Windows Portable `.zip` or `pip install pbi-doc-generator`:** Run on locked-down corporate laptops with zero Azure Admin setup, plus opt-in `--pro-export-fallback` for restricted Pro workspaces.

### For Microsoft Fabric Engineers
- **End-to-End Bronze -> Silver -> Gold Medallion Lineage:** Automatically parses **Fabric PySpark & Spark SQL Notebooks** (`notebook-content.py` / `.ipynb` - *Preview* for live Fabric API, 100% locally testable via Fabric Git folders) using a pure-Python AST and CTE-aware SQL parser (`spark.read.table`, `saveAsTable`, `DeltaTable.forName().merge()`, `MERGE INTO`, `# META default_lakehouse`).
- **Lakehouse & Warehouse Delta Tables (Including Standalone Tables):** Inventories Lakehouse and Warehouse Delta tables and SQL DDL views/procedures, connecting upstream medallion stages even before a semantic model consumes them.
- **Fabric Dataflow Gen2, Direct Lake & Auto Vertical Swimlanes:** Connects Dataflow Gen2 (`mashup.pq` + Lakehouse/Warehouse destinations) and Direct Lake `entityName` partitions straight into semantic models and thin reports. When a catalog spans 6+ medallion layers, Live Lineage automatically switches to **Vertical Swimlanes** while pure Power BI estates stay in the classic 5-column horizontal layout.
- **Zero-Dependency Star-Schema Explorer & Print-Ready Exports:** Native HTML+SVG Star-Schema diagrams, A4 portrait PDF/Print presets (**Executive Summary** compact measure table and **Full Technical Blueprint** with all Power Query M scripts expanded, clean light-ink printing from Dark Mode, stripped local `file://` links, and `Ctrl+P` inside Single-File SharePoint HTML), Word/Markdown/CSV Data Dictionaries, single-file SharePoint HTML (`export-site`), and 1-click SharePoint Document Library upload.

---

## Talk to Your Power BI Estate (Local MCP Server)

Connect **VS Code GitHub Copilot**, **Claude Desktop**, **Cursor**, **Claude Code**, or **Antigravity** directly to your local catalog (`pbi-doc-generator mcp`) with zero cloud data exposure.

### 5 Things to Ask Your AI Right Away

1. **Breaking-Change Blast Radius:**
   > *"If we rename or drop column `DeliveryDate` in `CV_SD_DELIVERY_OTIF`, trace every affected Dataflow, Fabric Lakehouse table, semantic model, DAX measure, and Power BI report visual across the catalog."*
2. **Unused Bloat Audit + Tabular Editor `.csx` Cleanup:**
   > *"Find all unused columns and DAX measures in `Global Supply Chain & OTIF Core` and generate a safe hide-first Tabular Editor (`.csx`) cleanup script."*
3. **Pre-Release `DEV` vs. `PROD` Breaking-Change Diff:**
   > *"Compare `Global Supply Chain & OTIF Core` in workspace `Enterprise Core Semantic Models` against `Supply Chain - DEV`, highlight breaking column or DAX changes, and list every PROD report visual that would break."*
4. **Silent RLS-Bypass & Hidden Filter Security Audit:**
   > *"Audit our catalog for silent RLS bypasses (workspace Admin/Member/Contributor roles), hidden or locked hardcoded report filters, stale bookmarks, and implicit measures."*
5. **End-to-End KPI Markdown Specification:**
   > *"Generate an audit-ready Markdown lineage specification for `OTIF %` tracing every dependent DAX measure, Power Query step, Dataflow, Fabric Notebook, and SQL source."*

### 14 MCP Tools, 4 Built-In Slash Prompts & Bundled `SKILL.md`

- **Honest Read-Only Disclosure:** **13 of the 14 MCP tools are strictly read-only** (`readOnlyHint: true`). Only `pbi_generate_portal` writes files, and exclusively to your local `<catalog_dir>/portal/` folder. Zero Power BI Service write APIs exist anywhere in the codebase, and all secrets (passwords, SAS tokens, API keys, bearer tokens) are automatically masked.
- **4 Built-In MCP Slash Prompts (`prompts/list` & `prompts/get`):**
  - `audit-semantic-model` - Full architecture, governance, RLS, broken-ref, and bloat review
  - `trace-breaking-change` - Multi-layer blast radius before a DB, view, or Dataflow change
  - `find-unused-bloat` - Unused column/measure review (enforcing `has_parsed_layouts`) + `.csx` script
  - `explain-dax-chain` - Combines upstream-to-SQL trace with downstream dependent KPIs
- **Bundled Agent Playbook (`SKILL.md`) & LLM Docs:** Ships at repository root ([SKILL.md](https://github.com/djrien-ai/pbi-doc-generator/blob/main/SKILL.md)), inside the Python package (`pbi_catalog/resources/SKILL.md`), via **Studio Mode 3 (`Ask AI (MCP)`)** with 1-click Copy/Download and an in-process **MCP Self-Test** button, plus machine-readable [`llms.txt`](https://djrien-ai.github.io/pbi-doc-generator/llms.txt) and [`llms-full.txt`](https://djrien-ai.github.io/pbi-doc-generator/llms-full.txt).

### Client Configuration (Canonical Server Key: `"pbi-doc-generator"`)

#### VS Code GitHub Copilot (`.vscode/mcp.json`)
```json
{
  "servers": {
    "pbi-doc-generator": {
      "type": "stdio",
      "command": "pbi-doc-generator",
      "args": ["mcp"]
    }
  }
}
```

#### Claude Desktop (`claude_desktop_config.json`) & Cursor (`~/.cursor/mcp.json`)
```json
{
  "mcpServers": {
    "pbi-doc-generator": {
      "command": "pbi-doc-generator",
      "args": ["mcp"]
    }
  }
}
```

#### Claude Code CLI
```bash
claude mcp add pbi-doc-generator -- pbi-doc-generator mcp
```

*(Using the Windows Portable `.zip` instead of `pip`? Point `"command"` to `"C:\\path\\to\\PBI_Doc_Generator\\PBI_Doc_Generator.exe"` with `"args": ["mcp"]`. Override the catalog directory with `"env": { "PBI_CATALOG_DIR": "/path/to/catalog" }` if needed.)*

<details>
<summary><b>Complete 14-Tool MCP Reference (Click to expand)</b></summary>

> **Choosing the right lineage tool:** Use **`pbi_get_measure_lineage`** for fast, DAX-layer-only **BIDIRECTIONAL** lineage (direct columns, base measures, **downstream dependent KPIs**, and bound reports). Use **`pbi_trace_measure_end_to_end`** for deep, **UPSTREAM-ONLY** multi-hop lineage back through Power Query M, Dataflows (Gen1/Gen2), Fabric Notebooks/Lakehouse Delta tables, and Native SQL.

| Tool | Read-Only | Purpose |
| --- | :---: | --- |
| `pbi_get_catalog_summary` | Yes | Step 1 orientation: counts of workspaces, models, reports, Dataflows, Fabric items, tables, measures, and connectors. |
| `pbi_list_models` | Yes | Step 2 inventory: model names, dataset GUIDs, workspaces, refresh status, and health finding counts. |
| `pbi_inspect_model` | Yes | Step 3 blueprint: table summaries, relationships, RLS/OLS roles, upstream Dataflows, and governance findings. |
| `pbi_inspect_table` | Yes | Step 4 deep inspection: full column metadata/usage (`all`/`used`/`unused`/`calculated`/`hidden`), hosted DAX measures, complete unclipped M code, native SQL, hierarchies, calculation items, and relationships. |
| `pbi_search_dax_and_m` | Yes | Full-text substring search across DAX measures, calculated columns, model M partitions, Dataflow queries, and Native SQL (with `total_matches` and `truncated` disclosure). |
| `pbi_trace_source_impact` | Yes | Downstream blast radius from a physical server, database, view, SharePoint site, or Dataflow to impacted Dataflows, tables, models, DAX measures, and reports. |
| `pbi_get_measure_lineage` | Yes | Fast DAX-layer **BIDIRECTIONAL** lineage: direct columns, base measures, **downstream dependent KPIs**, and bound reports. |
| `pbi_trace_measure_end_to_end` | Yes | Deep **UPSTREAM-ONLY** multi-hop KPI specification (Markdown or JSON) from DAX through M, Dataflows, Fabric Notebooks/Lakehouses, and Native SQL. |
| `pbi_inspect_report_layout` | Yes | Inspect PBIR/PBIX pages, visual bindings, hidden/locked filters, stale bookmarks, thin-report DAX, and broken references (with optional literal redaction). |
| `pbi_audit_catalog_health` | Yes | Catalog-wide governance triage across refresh failures, staleness, non-prod endpoints, RLS bypasses, hidden filters, implicit measures, visual overload, and broken refs. |
| `pbi_find_unused_fields` | Yes | Audit one semantic model for unused columns and DAX measures (enforces `has_parsed_layouts` safety guard). |
| `pbi_generate_cleanup_script` | Yes | Generate a reviewable, leaf-first Tabular Editor 2/3 C# (`.csx`) script (`action="hide"` default or `"delete"`, supports `dry_run_comment`, allow/deny lists). Does not touch disk or live models. |
| `pbi_diff_model` | Yes | Compare two catalog models (e.g. `PROD` vs. `DEV`) across schema, DAX, M, relationships, and RLS, classifying breaking changes and impacted base reports. |
| `pbi_generate_portal` | Local disk only | Rebuild offline static HTML/CSS/JS portal under `<catalog_dir>/portal/` (zero Power BI Service calls). |

*Legacy v1.1 tool names (`pbi_catalog_summary`, `pbi_source_impact`, `pbi_measure_lineage`, `pbi_report_layout`, `pbi_health_audit`) remain silently accepted by `tools/call` for backwards compatibility.*

</details>

---

## Quick Start

### Option 1: Install from PyPI (Python 3.10+ on Windows, macOS & Linux)

```bash
pip install pbi-doc-generator
pbi-doc-generator
```

*(Tip on Windows if `pip` or Python's `Scripts` folder is not on `PATH`: run `py -m pip install pbi-doc-generator` and start with `py -m pbi_catalog`. Or clone the repo and double-click **`Start_Studio.cmd`**.)*

### Option 2: Portable Windows Download (No Python Required)

1. [**Download `PBI_Doc_Generator_Windows_Portable.zip` (Latest Stable Release)**](https://github.com/djrien-ai/pbi-doc-generator/releases/latest/download/PBI_Doc_Generator_Windows_Portable.zip) *(or view the [Latest Release page](https://github.com/djrien-ai/pbi-doc-generator/releases/latest))*.
2. Right-click the downloaded ZIP file and choose **Extract All...**
3. Open the extracted folder and double-click **`PBI_Doc_Generator.exe`** -> your browser opens **`http://127.0.0.1:8765`** automatically.

> [!NOTE]
> **Power BI Service Workspace Role Prerequisite (`Contributor` or higher)**
> Extracting semantic model TMDL, Dataflow definitions, and cloud report layouts via Microsoft's read-only `getDefinition` API requires at least **Contributor** (**Contributor**, **Member**, or **Admin**) in the target workspace. `Viewer`-only workspaces still return workspace and report inventory. For restricted Pro workspaces where `getDefinition` is blocked by tenant switches or legacy metadata, pass the opt-in `--pro-export-fallback` flag (or enable it in Studio Mode 1) to use the read-only `.pbix` export bridge. Local `.pbix`, `.pbip`, `.xlsx`, and Fabric Git folders require no Power BI Service permissions.

---

## Command-Line Usage (CLI & CI/CD)

```bash
# Launch the interactive Web Studio on http://127.0.0.1:8765 (default)
pbi-doc-generator

# Scan specific workspaces (add --follow-outside for cross-workspace upstream models/dataflows)
pbi-doc-generator scan --workspace "Supply Chain" --follow-outside

# Scan restricted Pro workspaces using opt-in read-only .pbix export fallback
pbi-doc-generator scan --workspace "Sales Pro" --pro-export-fallback

# Scan workspaces while skipping Fabric Notebook & Lakehouse/Warehouse API extraction
pbi-doc-generator scan --workspace "Supply Chain" --no-fabric-notebooks

# Compare two models in the catalog (e.g. PROD vs. DEV) with breaking-change report impact
pbi-doc-generator diff "Global Supply Chain & OTIF Core" "Global Supply Chain & OTIF Core (DEV)" \
  --base-workspace "Enterprise Core Semantic Models" --target-workspace "Supply Chain - DEV"

# Import a local .pbip, .SemanticModel, .pbix, .xlsx, or Fabric Git workspace folder
pbi-doc-generator import-local ./FabricGitWorkspace

# Generate an anonymized portal safe for external sharing (redacts owner/user names & filter literals)
pbi-doc-generator portal --anonymous

# Package the entire portal into a single SharePoint-safe HTML file
pbi-doc-generator export-site -o ./PBI_Catalog_SharePoint.html

# Export a deep end-to-end SQL -> Fabric Notebook -> Dataflow -> Power Query -> DAX lineage spec
pbi-doc-generator measure-doc "OTIF %" --model "Global Supply Chain & OTIF Core" -o ./OTIF_Lineage.md

# Start the local stdio MCP server (14 tools & 4 slash prompts) for AI assistants
pbi-doc-generator mcp
```

---

## Security & Privacy by Design

- **100% Local Execution:** Metadata, TMDL/PBIR/Notebook definitions, and generated HTML stay on your machine (`127.0.0.1`). Zero telemetry or external CDN calls.
- **Hardcoded Read-Only Power BI API Guard:** `PowerBiReadOnlyClient` blocks `DELETE`, `PATCH`, `PUT`, and mutating `POST` calls at the transport layer (including binary export requests), allowing only `GET` metadata/export endpoints and read-only `getDefinition` calls.
- **In-Memory OAuth Tokens:** Standard OAuth (`Sign in with Microsoft`) keeps access tokens in Python RAM for the active session and does not write them to disk. If you choose the alternative `Power BI Web Window` sign-in, it keeps a local browser profile in `%LOCALAPPDATA%\PbiDocGenerator\browser_profile` so your Microsoft session can remain on that computer.
- **Automatic Secret & Storage Redaction:** Connection passwords, SAS signatures, API keys, bearer tokens, and internal Dataflow storage URLs are automatically masked or stripped. See [SECURITY.md](https://github.com/djrien-ai/pbi-doc-generator/blob/main/SECURITY.md) for details.

---

## How It Compares

`pbi-doc-generator` is designed to **complement** model-authoring IDEs, live VertiPaq profilers, and commercial tenant governance platforms rather than replace them:

| Tool | Primary Focus | License / Model | Cross-Workspace Column & Visual Lineage | Report X-Ray, RLS-Bypass & Hidden Filters | Unused Fields & `.csx` Cleanup | Built-In MCP Server | How It Pairs with `pbi-doc-generator` |
| --- | --- | --- | :---: | :---: | :---: | :---: | --- |
| **`pbi-doc-generator`** | Local read-only auditing, lineage, offline portals & estate MCP | **MIT Open Source ($0)** | SQL / Notebooks / Dataflows -> Visuals | Yes (PBIR + PBIX) | Cross-report audit + leaf-first `.csx` | **14 read-only estate tools** | *(Baseline)* |
| **Power BI Native Lineage View** | Built-in workspace artifact graph | Included w/ PBI / Fabric | Artifact-level, single workspace | Refresh status only | No | No | Quick in-service overview; `pbi-doc-generator` adds column/visual & cross-workspace depth |
| **Measure Killer** *(Brunner BI)* | Unused cleanup, tenant governance & Fabric CU cost tracking | Free (single local file) / Paid (Enterprise & Automation) | Paid tiers (incl. CU cost & usage metrics) | Visual usage & access audits (paid) | Direct local & online cleanup | CLI (no OSS MCP) | Commercial CU billing & scheduled cloud pipelines; `pbi-doc-generator` gives a $0 MIT local option |
| **Tabular Editor 2 / 3** | Semantic model authoring IDE, C# scripting & BPA | TE2 MIT ($0) / TE3 Commercial | Intra-model DAX only | Model BPA only | Executes `.csx` scripts | TE3 built-in AI | **Direct partner:** run `pbi-doc-generator` hide-first `.csx` scripts inside TE2/TE3 |
| **DAX Studio & VertiPaq Analyzer** | Live DAX profiling & byte-level RAM diagnostics | Free Open Source ($0) | No | No | Shows column RAM bytes | No | **Direct partner:** check RAM savings of unused columns & tune live DAX queries |
| **Microsoft `powerbi-modeling-mcp`** | AI-assisted semantic model authoring & refactoring | Free proprietary binary | Intra-model schema & DAX | Model BPA only | AI model edits | **Authoring MCP** | **Ideal dual-MCP pair:** audit blast radius in `pbi-doc-generator`, author edits in Microsoft MCP |
| **Power BI Helper** *(RADACAD)* | Windows desktop `.pbix` / XMLA documentation utility | Freeware ($0, Windows) | Model + page/bookmark map | Basic `.pbix` inventory | Single-file audit | No | Classic `.pbix` desktop helper; `pbi-doc-generator` adds PBIP/PBIR, Fabric Notebooks, CLI & MCP |

---

## Frequently Asked Questions

**Is `pbi-doc-generator` a free, open-source alternative to Measure Killer for finding unused columns across shared semantic models?**
Yes for local, read-only multi-workspace auditing and safe cleanup generation. Under the MIT License ($0), `pbi-doc-generator` scans shared semantic models and all bound thin reports across workspaces or local `.pbip`/`.pbix` files, enforces a `has_parsed_layouts` safety guard, and exports a leaf-first, hide-first Tabular Editor `.csx` script. If you need Fabric Capacity Unit (CU) cost history, usage metrics, or scheduled automated cloud cleanup, Measure Killer's commercial tiers remain the dedicated choice.

**How does `pbi-doc-generator` compare to Microsoft's official `powerbi-modeling-mcp`? Should I use both?**
Yes, they cover complementary halves of the workflow. Microsoft's `powerbi-modeling-mcp` (Power BI Authoring MCP) is built for **writing and refactoring** a semantic model (tables, DAX, relationships, descriptions), while `pbi-doc-generator mcp` is a **100% open-source, read-only estate auditing and lineage server** covering multi-workspace SQL/Notebook/Dataflow lineage, report visual bindings, RLS-bypass checks, hidden filters, and `DEV` vs. `PROD` diffs. Running both side by side lets your AI check blast radius first and edit safely afterward.

**Why not just run a Tabular Editor `.csx` script directly to find unused columns?**
Tabular Editor `.csx` scripts inspect TOM metadata inside a single semantic model and cannot see which columns or measures are used by Power BI report visuals, page/visual filters, or thin-report local DAX (`reportExtensions.json`). `pbi-doc-generator` scans both the model and its bound report layouts first, then generates a reviewable `.csx` script specifically for Tabular Editor 2/3.

**Do I need Fabric Tenant Admin permissions or Fabric capacity to extract PBIR `visual.json` field bindings and audit RLS bypasses?**
No. Local `.pbix`, `.pbip`/`PBIR`, `TMDL`, `.xlsx`, and Fabric Git folders require zero Power BI Service permissions and zero Fabric capacity. Cloud scanning uses Microsoft's read-only `getDefinition` API with workspace `Contributor` (or higher), plus `--pro-export-fallback` for restricted Pro workspaces.

**How is `pbi-doc-generator diff` different from a raw Git diff on TMDL files?**
A raw Git diff shows text edits in TMDL files without telling you which production reports will break. `pbi-doc-generator diff` compares two semantic models structurally (`PROD` vs. `DEV`) across tables, columns, DAX, Power Query M, relationships, and RLS roles, and lists every impacted `PROD` report visual and thin-report measure.

---

## Community & Support

Created and maintained by [Rien Scheerlinck](https://www.linkedin.com/in/rienscheerlinck/) (`@djrien-ai`), with thanks to community contributors `@andreasfelder` (PR #19 contributions toward #13/#14 Dataflow Gen1, thin-report parsing & single-file SharePoint export), `@jakubpokusa` (PR #10 relationship viewer), `@okiyuki99` (PR #11 Xpress9 `pbixray` support), `@nblankes` (Issue #12 TMDL table doc-comment report), and `@ankepaelman-coder` (Issue #30 bracketed/parenthesized table-name report).

If `pbi-doc-generator` saves your BI team hours of manual documentation or impact analysis, consider starring the repository, connecting on [LinkedIn](https://www.linkedin.com/in/rienscheerlinck/), or [supporting ongoing open-source development on Ko-fi](https://ko-fi.com/rienscheerlinck). For enterprise Power BI architecture reviews or custom CI/CD integrations, feel free to reach out via [LinkedIn](https://www.linkedin.com/in/rienscheerlinck/).

## License

MIT License - Copyright (c) 2024-2026 Rien Scheerlinck. See [LICENSE](https://github.com/djrien-ai/pbi-doc-generator/blob/main/LICENSE) for full text.

<!-- mcp-name: io.github.djrien-ai/pbi-doc-generator -->
