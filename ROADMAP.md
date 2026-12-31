# Roadmap

## Delivered in `v1.3.1` (Latest Stable)

- **Report X-Ray Metadata-Based Report Look ([#35](https://github.com/djrien-ai/pbi-doc-generator/issues/35)):** Renders Power BI report pages from metadata using real theme colors (`BaseThemes` / `RegisteredResources` + `ThemeDataColor`), page canvas backgrounds, header shapes, textbox titles, navigator pills, and table column headers (zero live data), with a 1-click `Report Look` | `Wireframe` toggle and a top diagnostic overlay layer for broken visuals.
- **Print / A4 PDF & Privacy Hardening:** Strips local `file://` paths from printed PDFs, fixes Dark Mode printing, fits wide tables cleanly on A4, fixes `Ctrl+P` inside Single-File SharePoint HTML exports, opens Power Query scripts in Full Technical Blueprint prints, compacts Executive Summary measure lists, and closes two literal-redaction leaks in anonymous exports and MCP (`"is not"` filters containing `" in ("` and multi-word broken active filters).
- **Table Fit, Anchor Stability & Dark-Mode Contrast:** Fixes `.table-scroll` clipping on 11-column summary tables at `1280px`, adds collision-safe `anchor_id()` with backward-compatible links, layers X-Ray cleanly above fullscreen lineage, and improves dark-mode accent contrast across Portal and Studio.

---

## Delivered in `v1.3.0`

- **Model Memory Size from Power BI Service (`--model-size` & Studio opt-in):** Automatic parallel collection of table and column memory sizes via read-only `INFO.STORAGETABLECOLUMNS()` / `INFO.STORAGETABLECOLUMNSEGMENTS()` metadata queries (pure-stdlib Apache Arrow IPC + LZ4 reader, zero extra dependencies), showing table share, column memory, and potential Import/Dual RAM savings (`up to X MB`) for unused columns while never claiming RAM savings for Direct Lake or DirectQuery. Local `.pbix` imports show `"Estimated from .pbix storage"`. Tested on dedicated capacity; not yet verified on Pro or PPU workspaces.
- **Refresh Reliability & Schedule Telemetry (`#sec-refresh`):** Tracks up to 20 recent refresh runs per model with Failure Rate, Median duration, p95 duration (once >= 10 completed runs exist), scheduled slots, upstream Dataflow timing-clash warnings, and graceful HTTP 403 (`Not available with your role`) handling.
- **14 Built-In Best Practice Rules & Categorical Health Verdicts:** Evaluates models with `Healthy`, `Needs attention`, and `Action required` verdicts, keeping optional `Advice` items collapsed by default and excluded from finding totals.
- **Accurate Broken Visual vs. Active Filter vs. Leftover Classification:** Separates Critical broken visuals (missing field in a visual data role or broken report measure in a data role) from Warning active filters with conditions and unprojected broken report DAX, while treating missing `Sort By`, `Conditional Formatting`, or unconfigured filter references as optional Advice (neutral in Report X-Ray, never red). Existing fields used only in sorting, formatting, filters, or bookmarks remain `"used"`.
- **Unified Safe Cleanup Dialog (`Clean up unused fields...`):** Single guided Tabular Editor `.csx` dialog defaulting to `Hide`, blocking unsafe `Delete` when dependent unused fields are excluded (UI and MCP), hardened C# escaping, and both `Download script` and `Copy script`.
- **Workspace Scope Bar, 5-Chapter Model Sidebar, Built-In Help & Offline `guide.html`:** Persistent URL-hash workspace scope surviving folder and SharePoint single-file exports, 5 sidebar chapters with scrollspy, contextual Help drawer, 4 info popovers, inline legends, and offline User Guide.
- **Local `*.Dataflow` Folders & CI/CD Diff Gate (`--fail-on-breaking`):** Completes nested Fabric Git `*.Dataflow` discovery ([#31](https://github.com/djrien-ai/pbi-doc-generator/issues/31)) and adds `--fail-on-breaking` / `--fail-level` (exit code `3`) on `pbi-doc-generator diff`.
- **Also includes all `v1.2.3` fixes** (DAX UDFs in `functions.tmdl`, Dataflow M restoration, incremental rescan metadata preservation, Fabric pagination, and HTTP client hardening), which were not released separately.

---

## Delivered in `v1.2.3` (Included in `v1.3.0`)

- **DAX User-Defined Functions (`functions.tmdl`), Dataflow M Restoration & Hardening:** Added full `definition/functions.tmdl` parsing across unused-field auditing, MCP search, and `diff`; restored Dataflow M scripts and `endpoints` in Portal X-Ray and MCP; preserved extra catalog fields across incremental rescans; added full Fabric `continuationToken` pagination, strict HTTPS host allowlisting, end-of-path `/getdefinition` checking, and HTTP-date `Retry-After` handling; shipped nested Power BI/Fabric `.SemanticModel` + `definition.pbir` cross-folder `.Report` binding (#31 Part 1); and added Studio/Portal UX polish + Official MCP Registry automation (`server.json`).

---

## Delivered in `v1.2.2`

- **Spark SQL Parser ReDoS Hardening (`GHSA-g32g-q2r2-pj48`):** Replaced repeated prefix slicing in `parse_spark_sql_lineage()` with a single-pass `O(n)` cursor and precomputed statement offsets.
- **Governance Precision, Diff Risk Signals & MCP Redaction Default ([#28](https://github.com/djrien-ai/pbi-doc-generator/issues/28)):** Defaulted MCP `pbi_inspect_report_layout` `redact_literals` to `true`, split `acc`/`test` non-prod endpoint warnings from Critical signals, broke down RLS-bypass findings by `principalType` + App context, added silent DAX logic-change detection & usage-weighted removals in `diff`, and prioritized high-risk bidirectional relationship traps (`many-to-many`, ambiguous cycles, `fact-to-fact`).

---

## Delivered in `v1.2.1`

- **Bracketed & Parenthesized Table-Name Parsing ([#30](https://github.com/djrien-ai/pbi-doc-generator/issues/30)):** Fixed false "broken field bindings" in Report X-Ray and Governance Health when Power BI tables use bracketed or parenthesized naming prefixes such as `[D] Customer` or `(F) Sales`.
- **Cleaner Model Detail Hierarchy:** Moved model-page **Health Checks & Governance Findings** into a dedicated **Section 7** at the bottom so Section 1 remains a focused Executive Overview.

---

## Delivered in `v1.2.0`

- **Fabric PySpark / Spark SQL Notebook & Standalone Lakehouse/Warehouse Table Lineage ([#18](https://github.com/djrien-ai/pbi-doc-generator/issues/18)):** Pure-Python AST and CTE-aware Spark SQL / Warehouse DDL parser tracing Medallion `Bronze -> Silver -> Gold` lineage across `notebook-content.py` / `.ipynb` (`spark.read.table`, `saveAsTable`, `DeltaTable.forName().merge()`, `MERGE INTO`), local Fabric Git workspace folder import, standalone Lakehouse/Warehouse Delta tables, and Auto Vertical Swimlanes for 6+ lineage layers.
- **Advanced Report & RLS-Bypass Security Governance Rules ([#17](https://github.com/djrien-ai/pbi-doc-generator/issues/17)):** RLS-Bypass Security Radar (cross-checking RLS models against workspace `Admin`/`Member`/`Contributor` roles with anonymous redaction), hidden/locked hardcoded filter & stale bookmark detection, implicit measure & page visual overload (`>15`) flags, third-party Custom Visuals inventory, Governance category filter chips, and Report X-Ray Drawer badges.
- **Granular MCP Table Inspection, `.csx` Cleanup Scripts, `DEV` vs. `PROD` Diffs & Bundled `SKILL.md` ([#15](https://github.com/djrien-ai/pbi-doc-generator/issues/15)):** Expanded to 14 canonical Glama-hardened MCP tools (`pbi_inspect_table`, `pbi_find_unused_fields`, `pbi_generate_cleanup_script`, `pbi_diff_model`), 4 built-in MCP Slash Prompts, CLI `pbi-doc-generator diff`, 1-click portal `.csx` cleanup export, Studio Mode 3 (`Ask AI (MCP)`), and bundled `SKILL.md`.
- **Opt-In REST `.pbix` Export Fallback for Restricted Pro Models ([#16](https://github.com/djrien-ai/pbi-doc-generator/issues/16)):** Optional `--pro-export-fallback` bridge via read-only `Export?downloadType=IncludeModel` when tenant switches or legacy Pro metadata block `getDefinition`, with immediate temp-file cleanup.
- **Direct PyPI Publication (`pip install pbi-doc-generator`):** Official package installation from [PyPI](https://pypi.org/project/pbi-doc-generator/) alongside the zero-Python Windows Portable `.zip`.

---

## Delivered in `v1.1.0`

- **10x-15x Faster Parallel Enterprise Scanner + Live ETA:** Concurrent workspace inventory, semantic model TMDL extraction, and report layout retrieval with a real-time 5-stage progress bar, percentage, ETA, and automatic `v1.0 -> v1.1` cache upgrade detection.
- **Slide-Over Report & Dataflow X-Ray Inspector ([#14](https://github.com/djrien-ai/pbi-doc-generator/issues/14)):** Cloud `PBIR` and legacy `report.json` extraction, interactive `16:9` SVG page wireframes, thin-report local DAX measures (`reportExtensions.json`), and a 1-click **Broken Visual Binding Stepper**.
- **Multi-Layer Dataflow Gen1, Fabric Dataflow Gen2 & Direct Lake Lineage ([#13](https://github.com/djrien-ai/pbi-doc-generator/issues/13)):** Chained `L1` / `L2+` Dataflow Gen1 entities across workspaces, Fabric Dataflow Gen2 (`mashup.pq` + OneLake Lakehouse/Warehouse destinations), Direct Lake `entityName` binding, Native SQL formatting, and plain-English Power Query step explanations.
- **End-to-End Measure Lineage & 10 Read-Only MCP Tools:** Full `Visual -> DAX -> Column -> Power Query -> Dataflow -> SQL` impact tracing in the Portal, CLI (`measure-doc`), and MCP server (`pbi_trace_measure_end_to_end`, `pbi_report_layout`).
- **Scoped Export & 1-Click SharePoint Online Publishing:** Per-model or full-catalog executive A4 portrait PDF (with stacked vector Star-Schema diagrams), standalone HTML, `.zip`, Word/Markdown/CSV Data Dictionary, single-file SharePoint HTML (`export-site`), and direct 1-click SharePoint Document Library upload.

---

## Delivered in `v1.0.0`

- **Multi-Workspace Power BI Service Scanner:** Incremental TMDL extraction, workspace capacity inventory, and cross-workspace thin-report mapping.
- **Interactive Live Lineage Explorer:** Upstream source -> table -> column -> DAX measure -> downstream report impact tracing.
- **Unified Local + Service Studio (`http://127.0.0.1:8765`):** Single web workflow supporting Power BI Service, `.pbix`, `.pbip` / `.SemanticModel`, and Excel PowerPivot `.xlsx`.
- **Structured DAX & Visual Power Query Catalog:** Auto-formatted multi-line DAX formulas, Star-Schema SVG Explorer, and step-by-step M pipelines.
- **Built-in MCP Server & Zero-Install Windows Portable ZIP:** Automated cloud builds and clean-VM end-to-end verification via GitHub Actions.

---

## Exploring for Upcoming Releases

- **Workspace-Filtered Cross-Workspace Lineage & Broken Badges on Lineage Nodes:** Filter the Cross-workspace Lineage view by active workspace scope while keeping connected upstream sources visible, and highlight broken downstream nodes directly on the lineage graph.
- **Fabric Data Pipeline & Copy Activity Lineage:** Trace Fabric Data Factory pipeline Copy/Notebook activities into the Medallion graph alongside Notebooks and Dataflows Gen2.
- **Pro & PPU Workspace Verification for Model Memory Size ([#27](https://github.com/djrien-ai/pbi-doc-generator/issues/27)):** Verify and refine `executeDaxQueries` model-size extraction across Power BI Pro and Premium Per User (PPU) workspaces.
- **Historical Drift Snapshots:** Track model size, refresh reliability, and schema growth over time across consecutive catalog scans.
- **Paginated Reports (`.rdl`) & Analyze in Excel Telemetry Hints:** Surface additional downstream consumer references alongside Power BI thin reports.

---

Have a feature request or real-world Fabric/Power BI edge case? [Open an issue](https://github.com/djrien-ai/pbi-doc-generator/issues/new/choose).
