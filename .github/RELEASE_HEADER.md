> [!TIP]
> **Direct Windows Download (No Python Required):** [**Click here to download `PBI_Doc_Generator_Windows_Portable.zip`**](https://github.com/djrien-ai/pbi-doc-generator/releases/latest/download/PBI_Doc_Generator_Windows_Portable.zip) -> Right-click **Extract All...** -> double-click **`PBI_Doc_Generator.exe`**. *(Prefer a zero-install preview first? [**Open the Live Interactive `v1.3` Browser Demo**](https://djrien-ai.github.io/pbi-doc-generator/).)*

| Model Memory Size & Unused Import RAM | Multi-Workspace Overview & Scope Bar |
| :---: | :---: |
| ![Model memory size and unused Import column RAM savings in pbi-doc-generator v1.3](https://raw.githubusercontent.com/djrien-ai/pbi-doc-generator/main/docs/media/v1_3_model_size.png) | ![Multi-workspace portal overview, workspace scope bar and health verdicts in pbi-doc-generator v1.3](https://raw.githubusercontent.com/djrien-ai/pbi-doc-generator/main/docs/media/v1_3_portal_overview.png) |
| **Safe Unused-Field Cleanup Dialog (`.csx`)** | **16:9 Report X-Ray: Broken Visuals & Active Filters** |
| ![Unified safe cleanup dialog with live Import RAM savings in pbi-doc-generator v1.3](https://raw.githubusercontent.com/djrien-ai/pbi-doc-generator/main/docs/media/v1_3_cleanup_dialog.png) | ![16:9 Report X-Ray separating broken visuals from active filter warnings in pbi-doc-generator v1.3](https://raw.githubusercontent.com/djrien-ai/pbi-doc-generator/main/docs/media/v1_3_report_xray.png) |

## What's New in `v1.3.0` (At a Glance)

- **Model Memory Size (`--model-size` & Studio opt-in):** See which tables and columns use the most memory, without opening another tool. Runs 2 read-only metadata queries per Power BI Service model across 4 parallel workers (zero extra dependencies) and shows table share, column memory, and potential Import/Dual RAM savings (`up to X MB`) for unused columns. Tested on dedicated capacity; not yet verified on Pro or PPU workspaces. Local `.pbix` files show `"Estimated from .pbix storage"`, Direct Lake / DirectQuery models never claim RAM savings, and DAX Studio / VertiPaq Analyzer remains the dedicated tool when you need deeper single-model encoding detail.
- **Refresh Reliability & Schedule Telemetry (`#sec-refresh`):** Tracks up to 20 recent refresh runs per model with Failure Rate, Median duration, p95 duration (once >= 10 completed runs exist), scheduled slots, upstream Dataflow timing-clash alerts, and clean HTTP 403 (`Not available with your role`) handling.
- **Accurate Broken Visual vs. Active Filter vs. Leftover Classification:** Counts distinct broken visuals (missing data-role fields or broken report measures in a data role) as **Critical**, active filters with conditions and unprojected broken report DAX as **Warning**, and leftover `Sort By`, `Conditional Formatting`, or unconfigured filter references as optional **Advice** (neutral in Report X-Ray, never red, excluded from verdict). Existing columns used only in sorting, formatting, filters, or bookmarks remain `"used"`.
- **14 Built-In Best Practice Rules & Categorical Verdicts:** Evaluates models with clear `Healthy`, `Needs attention`, and `Action required` verdicts, keeping optional `Advice` collapsed by default and excluded from finding totals.
- **Unified Safe Cleanup Dialog (`Clean up unused fields...`):** One guided Tabular Editor `.csx` dialog across tables, measures, and Cleanup & Maintenance, defaulting to `Hide`, blocking unsafe `Delete` when dependent unused fields are excluded, and supporting both `Download script` and `Copy script`.
- **Workspace Scope Bar, 5-Chapter Model Navigation, Built-In Help & Offline `guide.html`:** Persistent URL-hash workspace scope across tabs and SharePoint single-file exports, 5 sidebar chapters with scrollspy, contextual Help drawer, 4 info popovers, inline legends, and a task-ordered offline User Guide.
- **Local `*.Dataflow` Import & CI Diff Gate (`--fail-on-breaking`):** Completes nested Fabric Git `*.Dataflow` discovery and adds `--fail-on-breaking` / `--fail-level` (`high`, `medium`, `low`, exit code `3`) for CI/CD pipelines.

Also includes all v1.2.3 fixes, which were not released separately.

---

## Download & Start in 30 Seconds (Windows - No Python Required)

1. **Download:** [**Click here to download `PBI_Doc_Generator_Windows_Portable.zip`**](https://github.com/djrien-ai/pbi-doc-generator/releases/latest/download/PBI_Doc_Generator_Windows_Portable.zip) *(or pick it under **Assets** below; ignore `Source code (zip)` and `Source code (tar.gz)`, which GitHub adds automatically)*.
2. **Extract:** Right-click the downloaded ZIP file and choose **Extract All...**
3. **Launch:** Open the extracted folder and double-click **`PBI_Doc_Generator.exe`**. Your default browser opens automatically at **`http://127.0.0.1:8765`**.
   - *First-run Windows SmartScreen note:* Click **More info** -> **Run anyway** if Windows prompts on first launch.
   - *Workspace role note:* Cloud TMDL, Dataflow, and report layout extraction requires **Contributor** (or higher) in the target workspace (or enable opt-in `--pro-export-fallback` on restricted Pro workspaces). Local `.pbix`, `.pbip`, `.xlsx`, and Fabric Git folders work 100% offline.

> **Try in Browser First:** [**Explore the Live Interactive `v1.3` Demo Portal**](https://djrien-ai.github.io/pbi-doc-generator/)
>
> **Prefer Python / macOS / Linux?** Run `pip install --upgrade pbi-doc-generator` (from [PyPI](https://pypi.org/project/pbi-doc-generator/)) and start with `pbi-doc-generator`.
>
> **Saves your team time?** Star the repository, share it with a fellow BI engineer, or [**support ongoing open-source development on Ko-fi**](https://ko-fi.com/rienscheerlinck)!

---
