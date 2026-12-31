# Changelog

All notable changes to `pbi-doc-generator` are documented in this file.
This project follows [Semantic Versioning](https://semver.org/).

## [1.3.1] - 2026-12-31

### Added
- **Report X-Ray Metadata-Based Report Look (#35):** Renders Power BI report pages using their actual theme colors (`BaseThemes`, `BuiltInThemes`, and `RegisteredResources` custom themes with full `ThemeDataColor(ColorId, Percent)` resolution across PBIR, PBIR-Legacy, `.pbix`, `.pbip`, and Fabric `getDefinition`), page canvas background, header shapes, textbox titles, action buttons, page navigators, and table column headers (pure metadata, zero live report data). Includes a 1-click **`Report Look` | `Wireframe`** toggle persisted in `localStorage`, automatic per-line WCAG contrast selection, and a dedicated top overlay layer so broken visual borders and clickable warning triangles are never hidden behind covering shapes. Bumps `LAYOUT_VERSION` from `4` to `5` (fully backward-compatible with cached v4 layouts).
- **Multi-Viewport Browser QA Suite (`scripts/qa_portal_playwright.py`):** Repeatable Chromium Playwright verification suite covering 4 viewports (`1280x720`, `1366x768`, `1440x900`, `1920x1080`), Light and Dark themes, interactive buttons/drawers/modals, Single-File SharePoint HTML, anonymous exports, and PDF print output.

### Security
- **Fixed Two Literal Redaction Leaks in Anonymous Exports & MCP (`redact_report_layout_literals`, also affects v1.3.0):**
  - `"is not"` filters whose value contains `" in ("` (for example `Made in (EU) Acme`) previously left part of the literal value unredacted.
  - Broken active filter conditions with multi-word values were previously only partially redacted in anonymous portals and redacted MCP responses.
  - *Recommendation: Anyone who previously shared an anonymous export containing such filters should regenerate it with `v1.3.1`.*
- **Stripped Local `file://` Paths in Printed PDFs:** `beforeprint` now temporarily removes relative links when printing from local disk or localhost so exported catalog PDFs no longer embed local filesystem paths or Windows account names.
- **Hardened Embedded Script Escaping & UTF-8 Safety:** Replaced `.replace("</", "<\\/")` with `.replace("<", "\\u003c")` across embedded JSON blocks (preventing `<!-- <script>` comment escapes from breaking page JS), stripped lone UTF-16 surrogates (half emojis) in report titles/text, and added finite-number coordinate guards plus a 512 KB bounded read cap on theme JSON resources.

### Fixed
- **Sources & Tables Summary Table Clipping (`#sec-tables`, `.table-scroll`):** Switched `.table-scroll` from `overflow-x: hidden` to `overflow-x: auto` so wide tables never silently amputate columns, tuned column widths and wrapping so all 11 columns including `Share of model` fit cleanly at `1280px` without horizontal scrollbars or mid-word breaks in `Description`, and shortened the sidebar search placeholder to `Filter model (Ctrl+K)`.
- **Print & A4 PDF Export Fixes:**
  - Dark Mode now prints cleanly in light ink (`@media print` resets theme CSS tokens and disables color transitions).
  - Wide summary and dictionary tables now fit cleanly within A4 width without shrinking the entire PDF.
  - `Ctrl+P` inside Single-File SharePoint HTML exports now prints the framed portal document instead of only the outer viewport, and printing a model from the catalog view now prints reliably.
  - `Print Full Technical Blueprint` now opens all Power Query M scripts (`details.m-script-toggle`).
  - `Executive Summary PDF` now renders a compact measure summary table instead of expanding every full DAX card, and fullscreen lineage no longer repeats across printed pages.
- **Deep Links, Fullscreen Layering & Dark Mode Contrast:** Added collision-safe `anchor_id()` (with `data-old-id` compatibility for saved `v1.3.0` links), raised Report X-Ray above fullscreen lineage (`z-index`), unified button/input fonts, and raised dark-mode accent button text contrast to >= 4.5:1 across both Portal and Studio.

## [1.3.0] - 2026-12-30

### Added
- **Model Memory Size from Power BI Service (`--model-size` & Studio opt-in):** See which tables and columns use the most memory without opening another tool. Uses 2 read-only `INFO.STORAGETABLECOLUMNS()` / `INFO.STORAGETABLECOLUMNSEGMENTS()` metadata queries per model via a pure-stdlib Apache Arrow IPC + LZ4 reader (zero extra dependencies), processed across 4 parallel workers with shared rate limiting (120 calls/min dedicated, 40 calls/min Pro/PPU). Tested on dedicated capacity; not yet verified on Pro or PPU workspaces. Local `.pbix` imports continue to show `"Estimated from .pbix storage"`, Direct Lake / DirectQuery models never claim RAM savings, and different size sources are never summed or compared.
- **Refresh Reliability & Schedule Telemetry (`#sec-refresh`):** Tracks up to 20 recent refresh runs per model with failure rate, median duration, p95 duration (shown once >= 10 completed runs exist), scheduled slots, upstream Dataflow timing-clash warnings, and graceful HTTP 403 (`Not available with your role`) handling.
- **14 Built-In Best Practice Analyzer (BPA) Rules & Clear Health Verdict:** Evaluates models across DAX, Data Model, Formatting, and Performance rules with a categorical verdict (`Healthy` / `Needs attention` / `Action required`), separating optional `Advice` items (`severity: "info"`, collapsed by default and excluded from finding totals and verdict) from actionable Critical and Warning findings.
- **Unified Safe Cleanup Dialog (`Clean up unused fields...`):** Replaces separate direct `.csx` downloads with one guided dialog across Sources & Tables, DAX Measure Catalog, and Cleanup & Maintenance (`#sec-cleanup`). Defaults to non-destructive `Hide`, blocks `Delete` when dependent unused fields are excluded (both in UI and MCP `pbi_generate_cleanup_script`), hardens C# comment and literal escaping, offers both `Download script` and `Copy script` with selectable fallback, and keeps unavailable filters visible in grey when report layouts were not scanned.
- **Built-In Contextual Help Drawer, Info Popovers, Legends & Offline `guide.html`:** Single-source help text (`pbi_catalog/help_content.py`) powering a contextual Help drawer in Studio, Portal Index, and Model pages, 4 info popovers (`Unused`, `Model size`, `Refresh Reliability`, `Verdict`), 2 collapsible intro strips, 3 visible inline legends (Star Schema, Lineage, Report X-Ray), and a task-ordered offline User Guide (`guide.html`) whose BPA rule list stays synced with `bpa_rules.py`.
- **Workspace Scope Bar, 5-Chapter Model Navigation & 1-Click Report X-Ray:** Persistent URL-hash workspace scope bar (`All workspaces` or a single workspace) surviving folder and SharePoint single-file exports, 5 grouped sidebar chapters with active scrollspy, dedicated `#sec-reports` / `#sec-refresh` / `#sec-cleanup` sections, and direct `"Inspect broken visual"` / `"Inspect broken reference"` buttons from model cards and Governance findings.
- **Local `*.Dataflow` Folder Import & CI Diff Gate (`--fail-on-breaking`):** Completes nested Fabric Git `*.Dataflow` discovery (Refs #31) and adds `--fail-on-breaking` + `--fail-level` (`high` default, `medium`, `low`) with exit code `3` on `pbi-doc-generator diff` for CI/CD pipelines.

### Fixed
- **Accurate Broken Visual vs. Active Filter vs. Leftover Reference Classification:** Separated visual data-role bindings (`Critical` broken visuals, counting distinct visuals rather than raw references) from active filters with conditions (`Warning`), unprojected broken report DAX (`Warning`), bookmarks (only in the existing bookmark finding, no double counting), and leftover references in `Sort By`, `Conditional Formatting`, or filters without a condition (`Advice`, shown neutrally without red in Report X-Ray). Existing columns used only in sorting, formatting, filters, or bookmarks remain `"used"` and are never offered for cleanup.
- **SharePoint Single-File Navigation & Privacy Guards:** Fixed breadcrumb workspace scope preservation, `"View in Model"`, `"Trace to SQL"`, and `guide.html` anchor links inside SharePoint single-file exports; disabled non-Studio broken DOM HTML export clones; disabled Print/PDF and Governance Backlog CSV while `"Anonymize owners & emails"` is checked inside Studio (and hid the checkbox outside Studio); improved disabled button contrast and `not-allowed` cursor in light and dark themes.
- **Capacity Limit Resilience & Refresh Telemetry Status Handling:** Fixed `scan_refresh_telemetry()` HTTP status comparisons (`200`/`403`) and restored `Retry-After` retry handling on `CapacityLimitExceededError` in definition/report/dataflow/notebook phases so unscanned items stay pending instead of error.

## [1.2.3] - 2026-12-30

> Note: v1.2.3 was not released separately; all changes below are included in v1.3.0.

### Fixed
- **DAX User-Defined Functions (`definition/functions.tmdl`) Usage, Search & Diff:** Added `functions.tmdl` parsing in `parse_tmdl_bundle()` (`pbi_catalog/analyzer.py`), counted column and measure references inside DAX UDF bodies as active model usage so `pbi_find_unused_fields` and `pbi_generate_cleanup_script` (`action="delete"`) never flag or delete columns used only by UDFs, and included DAX UDFs in MCP `pbi_search_dax_and_m` and `diff_semantic_models` / `render_diff_markdown`.
- **Dataflow Power Query M Code & Source Impact Restoration:** Emitted `m_code` alongside `code` in `parse_dataflow_definition()` (`pbi_catalog/dataflows.py`) so Portal Dataflow X-Ray and MCP `pbi_search_dax_and_m` no longer drop Dataflow M scripts, and updated `pbi_trace_source_impact` (`pbi_catalog/mcp_server.py`) to inspect normalized `endpoints` (`connector`, `label`, `server`, `database`) and `sources` (`type`, `detail`).
- **Incremental Rescan Metadata Preservation:** Updated `WorkspaceScanner.scan_inventory()` (`pbi_catalog/scanner.py`) to preserve existing extra fields on models, reports, dataflows, and workspaces across consecutive incremental scans (preventing loss of `definition_source` and future catalog metadata while still resetting layout counters when a report switches datasets).
- **Forward-Compatible Catalog Schema Check:** Kept writing `schema_version = "1.1"` (`pbi_catalog/store.py`) so catalogs remain backward-compatible with v1.2.2 installs, and updated `legacy_schema_info()` to treat only versions older than `1.1` (`1.0`) as legacy.
- **Nested Power BI / Fabric Git Folders & `definition.pbir` Binding (#31, Part 1):** Updated `WorkspaceScanner.register_local_any()` and `parse_pbir_dataset_binding()` (`pbi_catalog/report_parser.py`) to discover multiple nested `*.SemanticModel` and `*.Report` folders even without Fabric Notebooks/Lakehouses, bind cross-folder reports via `byPath` (confined to the import root), `byConnection` (both Schema 1 `pbiModelDatabaseName` and Schema 2 `semanticmodelid=`), or unambiguous name fallback, preserve stable `-local` IDs while storing `.platform` `logical_id`, and raise an error instead of silently succeeding on 0-table imports. *(Local `*.Dataflow` folders remain tracked in #31 for v1.3.0.)*
- **Microsoft Fabric Workspace Item Pagination:** Extracted reusable `_fabric_get_paginated()` in `pbi_catalog/api.py` so `get_fabric_workspace_items()` follows `continuationToken` / `continuationUri` pages and logs non-200 HTTP responses instead of silently truncating large workspaces.

### Security
- **HTTP Client Hardening (`pbi_catalog/api.py`):** Restricted bearer-token requests (including LRO `Location` and `continuationUri` redirects) to HTTPS Microsoft Power BI / Fabric hosts, tightened `_assert_readonly()` so `POST` is permitted only when the URL path ends with `/getdefinition`, and added RFC 7231 HTTP-date support with a safe upper cap for `Retry-After` headers.

### Improved
- **Portal & Studio UX Polish:** Composed `#modelQuickFilter` with active `Used`/`Unused` column and measure pills (`window.PbiApplyModelFilters`), unlocked Studio mode tabs during active scans so users can view MCP setup while scanning, made Governance CSV export respect active table filters, synced Portal top tabs with `window.location.hash`, and displayed `pbi_catalog.__version__` dynamically across Studio and Portal footers (preserving v1.0 -> v1.1 schema upgrade notices).
- **MCP Server & Official MCP Registry Readiness:** Added `SERVER_INSTRUCTIONS` and MCP `2025-11-25` protocol negotiation (`pbi_catalog/mcp_server.py`), added `glama.json` and `server.json`, fixed relative README links/images for PyPI, added `How It Compares` and `FAQ`, and automated Official MCP Registry publication in `.github/workflows/pypi.yml`.

## [1.2.2] - 2026-12-28

### Security
- **Fixed Quadratic-Time ReDoS in Spark SQL Lineage Parser (`GHSA-g32g-q2r2-pj48`):** Replaced repeated `stmt[:m.start()]` prefix slicing and full-prefix regex rescans inside `parse_spark_sql_lineage()` (`pbi_catalog/fabric_notebooks.py`) with a single-pass `O(n)` forward cursor and precomputed `CREATE TABLE`, `MERGE`, and `;` offsets, eliminating CPU/GIL stalls on adversarial or very large SQL cells while preserving 100% identical lineage output. Reported by `@q7256` and `@zengjiahao-1322`.
- **Safe Default Literal Redaction on MCP `pbi_inspect_report_layout` (#28):** Changed `redact_literals` to default to `true` in `pbi_catalog/mcp_server.py` so filter values, slicer selections, and free-text boxes are scrubbed before reaching LLMs unless callers explicitly opt in with `redact_literals=false`.

### Improved
- **Governance Audit Precision & Model Diff Risk Signals (#28):**
  - **Non-Production Endpoint Signal Split:** Kept strong non-prod identifiers (`dev`, `tst`, `uat`, `qa`, `sandbox`, `staging`) at Critical (`bad`) severity, while downgrading ambiguous domain tokens (`acc`, `test`) to Warning (`warn`) to avoid false positives on production schemas like `accounting` or `stress_test`.
  - **RLS-Bypass Breakdown by Principal Type & App Context:** Split `rls_bypass` findings across Users, Groups, and Service Principals/Apps (calibrating Service-Principal-only findings to `warn`, preserving leak-proof anonymous redaction via `detail_anonymous`, and surfacing Power BI App distribution context when available).
  - **Model Diff Silent Logic Risk & Usage-Weighted Removals:** Added dedicated `measure_logic_changed` risk findings when a measure's DAX expression changes under the same name (`high` when report-bound, `medium` otherwise) and weighted removed columns/measures by scanned report/model usage so unused removals do not drown out real breaking changes.
  - **Sharpened Bidirectional Relationship Diagnostics:** Prioritized high-signal graph traps (`many-to-many`, ambiguous multi-path cycles, and direct `fact-to-fact` joins) over benign single-path bridge patterns.

## [1.2.1] - 2026-12-14

### Fixed
- **False "Broken Field Bindings" on Bracketed or Parenthesized Table Names (#30):** Fixed filter validation in `pbi_catalog/analyzer.py` and `pbi_catalog/mcp_tools.py` where plain-text filter strings were re-parsed on top of already-extracted structured AST `filter_fields`, causing false broken bindings on table names starting with `[` or `(` (e.g. `[D] Customer`, `(F) Sales`). Added a bracket-safe `parse_filter_string_refs()` fallback for legacy layouts and `split_qualified_ref()` (splitting on the last `[`) so DAX column usage counts, upstream impact lookups, lineage nodes, dependency chips, and Report X-Ray measure anchors all stay intact for bracketed table names. Reported by `@ankepaelman-coder`.

### Changed
- **Model Documentation Layout (Health Checks Moved to Section 7):** Moved the yellow/red Health Checks & Governance Findings block from Section 1 (`Executive Overview`) to a dedicated **Section 7 (`7. Health Checks & Governance Findings`)** at the bottom of each model documentation page, keeping Section 1 focused on the clean executive KPI overview. Updated the sidebar table of contents, Export/Publish chapter picker, and Catalog Governance tab links (`#sec-health`).

## [1.2.0] - 2026-11-30

### Added
- **Granular MCP Table Inspection, Tabular Editor `.csx` Cleanup, `DEV` vs. `PROD` Diffs & Agentic `SKILL.md` (#15):**
  - Expanded the local MCP server to **14 canonical `pbi_<verb>_<noun>` tools** (adding `pbi_inspect_table`, `pbi_find_unused_fields`, `pbi_generate_cleanup_script`, and `pbi_diff_model`) plus **4 built-in MCP Slash Prompts** (`audit-semantic-model`, `trace-breaking-change`, `find-unused-bloat`, `explain-dax-chain`) and silent backwards-compatible aliases for all v1.1 tool names.
  - Added CLI **`pbi-doc-generator diff`** command with workspace disambiguation (`--base-workspace`, `--target-workspace`), breaking-change classification, and base-report visual impact analysis.
  - Added 1-click **Export Cleanup (`.csx`)** buttons in the Semantic Model portal page for unused columns and DAX measures (leaf-first ordering, safe `hide` default, `has_parsed_layouts` guard).
  - Bundled the **`SKILL.md`** agent playbook at repository root and inside `pbi_catalog/resources/SKILL.md`.
- **Glama TDQS `A` MCP Server Hardening:**
  - Negotiates MCP protocol `2025-03-26` (compatible with `2024-11-05` and `2025-06-18`), advertises `capabilities.prompts`, attaches complete MCP tool `annotations` (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`) and `additionalProperties: false` on every tool, explicitly disambiguates `pbi_get_measure_lineage` vs. `pbi_trace_measure_end_to_end`, discloses truncation (`total_matches`, `truncated`), and separates read-only tools (13) from local portal regeneration (`pbi_generate_portal`).
- **Advanced Report & RLS-Bypass Security Governance Rules (#17):**
  - **RLS-Bypass Security Radar:** Flags workspace `Admin`, `Member`, and `Contributor` principals on RLS-protected models (`category: "rls_bypass"`, `severity: "bad"`), with automatic principal redaction in `--anonymous` exports.
  - **Hidden/Locked Hardcoded Filters & Stale Bookmarks:** Detects `isHiddenInViewMode` / `isLockedInViewMode` hardcoded literal filters (report, page, visual) and filter-restoring/stale bookmarks (`category: "hidden_filters"`), with full literal scrubbing in `redact_report_layout_literals()`.
  - **Implicit Measures, Visual Overload (`>15`) & Custom Visuals Inventory:** Flags raw-column implicit aggregations and pages with `>15` non-decorative visuals (`category: "visual_perf"`), surfaces inspector badges in the Report X-Ray Drawer, adds category filter chips in Governance & Health, and renders a dedicated `#customVisualsInventory` table.
- **Opt-In REST `.pbix` Export Fallback for Restricted Pro Workspaces (#16):**
  - Added opt-in `--pro-export-fallback` (CLI and Studio Mode 1 unchecked-by-default checkbox) using the read-only `Export?downloadType=IncludeModel` bridge via `request_bytes()` (strictly enforced by `_assert_readonly()`), extracting TMDL and report layouts from temporary `.pbix` downloads and deleting temporary files immediately.
- **Fabric PySpark / Spark SQL Notebook AST & Medallion Lineage (#18):**
  - Added pure-Python `pbi_catalog/fabric_notebooks.py` AST and CTE-aware Spark SQL / Warehouse DDL parser (`spark.read.table`, `saveAsTable`, `DeltaTable.forName().merge()`, `MERGE INTO`, `# META default_lakehouse`, `.ipynb` magic cells) with automatic secret masking.
  - Added local Fabric Git workspace folder import (`*.Notebook`, `*.Lakehouse`, `*.Warehouse`, `*.SemanticModel`, `*.Report`) via CLI `import-local` and Studio Mode 2 folder picker, plus live Fabric API support (with `--no-fabric-notebooks` opt-out and full `403`/`404` fault isolation).
  - Added **Auto Vertical Swimlanes** in Live Lineage when a catalog activates 6+ Medallion layers, preserving the exact 5-column horizontal layout for pure Power BI catalogs.
- **Studio Mode 3 (`Ask AI (MCP)`) & Live Demo Upgrades:**
  - Added dedicated **Studio Mode 3** tab with client-specific JSON configs (VS Code Copilot `"servers"`, Claude Desktop, Cursor, Claude Code CLI, Antigravity), 5 copyable prompts, `/api/mcp-selftest`, and `/api/skill-md`.
  - Upgraded the Live Demo (`docs/`) with 7-layer Medallion lineage, `Supply Chain - DEV` diffable model, RLS-bypass/hidden-filter/custom-visual showcase, and an interactive `Ask AI (MCP) ->` preview modal.
- **Official PyPI Package Configuration:**
  - Configured `pyproject.toml` `v1.2.0` with `[tool.setuptools.package-data]` for `pbi_catalog/resources/SKILL.md` for direct `pip install pbi-doc-generator` installation.

## [1.1.0] - 2026-11-15

### Added
- **High-Speed Parallel Scanner & 5-Stage Live Progress Bar:** Progressive `1s` Fabric LRO polling, persistent HTTP/1.1 TLS keep-alive pooling, parallel workers (`8` inventory / `6` model / `8` report), `O(1)` lineage indexing, and a real-time 5-stage progress bar with percentage and ETA.
- **Slide-Over Report & Dataflow X-Ray Inspector + Unused Column & DAX Auditing (#14, #17):** 4-tab portal with a slide-over X-Ray drawer rendering **16:9 SVG page wireframes**, visual bindings, filters, thin-report local DAX measures, a 1-click **Broken Visual Binding Stepper**, and full **`All | Used | Unused`** dependency filtering across both **Columns** (relationships, `SortByColumn`, Field Parameters, hierarchies, RLS/OLS, refresh policies, DAX, and scanned report visuals/filters) and **DAX Measures**.
- **Dataflow Gen1, Fabric Dataflow Gen2 & Direct Lake Lineage (#13, #18):** Multi-hop Gen1 chains (`ReferenceEntity`), Fabric Gen2 (`mashup.pq` + Lakehouse/Warehouse destinations), Direct Lake bindings, Native SQL formatting, and plain-English Power Query M steps.
- **Stacked Vector Star-Schema PDF Export & Scoped SharePoint Publishing:** Clean A4 portrait PDF engine with stacked full-width vector Star-Schema diagrams, scoped exports (`This Semantic Model` vs. `Entire Catalog`), Word/Markdown/CSV Data Dictionaries, 1-click SharePoint Document Library upload, and single-file SharePoint HTML (`export-site`).
- **Smart `v1.0 -> v1.1` Upgrade Detector & Hardened OAuth Sign-In:** Automatic pre-`v1.1` local cache detection with 1-click clean reset and safe backup (`catalog_state.v1_0.bak.json`), guided 3-step Studio workflow, instant OAuth popup with `Switch Account`, and automatic `HTTP 401` token refresh.
- **Expanded 10-Tool Local MCP Server (#15):** Added `pbi_trace_measure_end_to_end`, `pbi_report_layout`, and `measure-doc` CLI specification export (includes PR #19 contributions by `@andreasfelder` toward #13 and #14).

## [1.0.0] - 2026-11-12

### Added
- **Power BI Service Multi-Workspace Scanner (`pbi_catalog`):** Scan 1 to 50+ Power BI / Microsoft Fabric workspaces into a unified, searchable offline HTML catalog (`Semantic Models`, `Workspaces & Reports Map` including cross-workspace shared datasets & orphan models, `Live Lineage Explorer`, and `Governance & Health`).
- **Zero-Admin Browser Authentication:** Supports standard Microsoft OAuth 2.0 PKCE (`Sign in with Microsoft`), corporate Edge/Chrome Web Window fallback (`Sign in via Power BI Web Window`), Azure CLI (`az`), Service Principal (`client_credentials`), and in-memory bearer tokens.
- **Unified Localhost Web Studio (`http://127.0.0.1:8765`):** Guided 2-part web interface (`1. Scanner & Setup` and `2. Documentation Portal`) with native browser file/drag-and-drop import for `.pbix`, `.pbip` (automatic companion `.SemanticModel` resolution), and Excel PowerPivot `.xlsx` files.
- **Interactive 3-Panel Live Lineage Explorer:** End-to-end interactive SVG impact tracing from upstream data sources (28+ enterprise connectors including SAP HANA, SAP BW, Snowflake, Databricks, Fabric, SQL Server, SharePoint, BigQuery) through tables and columns to DAX measures and downstream reports.
- **Structured DAX & Visual Power Query Catalog:** Auto-pretty-prints single-line DAX formulas, groups measures by `Table -> Display Folder -> Dependency Tier`, defaults to a fast `Compact Table` view with instant toggle to `Formatted Cards`, and renders step-by-step Power Query M transformation ribbons on crisp light-themed code blocks.
- **Flexible Catalog Views:** Switch between `Grid`, sortable `List`, and `By Workspace` views with synchronized Light/Dark mode.
- **Model Context Protocol (MCP) Server (`pbi-doc-generator mcp`):** Local read-only stdio MCP server with automatic secret redaction.
- **Interactive Star-Schema Mermaid Viewer:** Zoom, pan, fullscreen, hover preview, and click-to-pin relationship highlighting (contributed by `@jakubpokusa` in PR #10).
- **Automated CI/CD & Portable Packaging:** GitHub Actions workflows for multi-version test matrices and automated zero-install `Windows_Portable.zip` + Python wheel builds on release tags.

### Fixed
- **TMDL Table Documentation Comments (`///`):** Fixed table-level doc comments inadvertently overwriting the parsed table name (reported by `@nblankes` in Issue #12).
- **Legacy Compatibility `.pbix` Power Query Extraction:** Added automatic fallback extraction from `DataMashup` (`Formulas/Section1.m`) when SQLite partition metadata returns empty Power Query rows.
- **Zero Horizontal Scrollbars:** Responsive wrapping across wide relationship, column, DAX, and lineage panels.

## [0.7.0] - 2026-03-19
- Added AI Prompt-Pack extraction and Excel PowerPivot (`.xlsx`) Power Query & Data Model support.
- Bumped `pbixray` to `0.15.5` for Xpress9 DataModel decompression support (contributed by `@okiyuki99` in PR #11).

## [0.6.1] - 2026-03-01
- Standalone portable `.exe` build improvements, resilient error reporting (`ExtractionError`), and secret redaction in logs.

## [0.5.0] - 2026-02-15
- Report page & visual inventory mapping and semantic data-role extraction.

## [0.2.0] - 2026-01-20
- Native TMDL / `.pbip` SemanticModel parsing, calculation groups, and Mermaid measure lineage diagrams.

## [0.1.0-beta] - 2026-01-05
- Initial release: standalone HTML documentation generator for Power BI `.pbix` files.
