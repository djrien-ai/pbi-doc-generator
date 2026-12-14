> [!TIP]
> **Direct Windows Download (No Python Required):** [**Click here to download `PBI_Doc_Generator_Windows_Portable.zip`**](https://github.com/djrien-ai/pbi-doc-generator/releases/latest/download/PBI_Doc_Generator_Windows_Portable.zip) -> Right-click **Extract All...** -> double-click **`PBI_Doc_Generator.exe`**. *(Prefer a zero-install preview first? [**Open the Live Interactive `v1.2` Browser Demo**](https://djrien-ai.github.io/pbi-doc-generator/).)*

![pbi-doc-generator v1.2 Interactive Portal, RLS-Bypass, .csx Cleanup, Medallion Lineage & MCP Walkthrough](https://raw.githubusercontent.com/djrien-ai/pbi-doc-generator/main/docs/media/v1_2_showcase_walkthrough.gif)

> [!IMPORTANT]
> **Now Also Live on PyPI (`pip install --upgrade pbi-doc-generator`):** `v1.2.1` fixes false broken field bindings on bracketed/parenthesized table names (e.g. `[D] Customer`, `(F) Sales`, #30) and moves model-page Health Checks to a dedicated **Section 7** at the bottom so Section 1 stays a clean executive overview.

## What's New in `v1.2.x` (At a Glance)

- **RLS-Bypass Security Radar & Report Governance (`#17`):** Automatically detects workspace `Admin` / `Member` / `Contributor` principals silently bypassing Row-Level Security, flags hidden or locked hardcoded filters and stale/filter-restoring bookmarks, spots implicit column aggregations and overloaded report pages (`>15` data visuals), and builds a tenant-wide **Custom Visuals Inventory**.
- **1-Click Tabular Editor `.csx` Unused Field Cleanup (`#15`):** Export reviewable C# (`.csx`) cleanup scripts directly from the Model Detail page or via MCP (`pbi_generate_cleanup_script`), defaulting to non-destructive soft-deprecation (`IsHidden = true`) while protecting keys, `SortByColumn`, hierarchies, Field Parameters, and RLS.
- **`DEV` vs. `PROD` Breaking-Change Diff (`#15`):** Compare any two semantic models in your local catalog via CLI (`pbi-doc-generator diff`) or MCP (`pbi_diff_model`) to pinpoint changed DAX/M/RLS/relationships and flag bound `PROD` report visuals that will break on deploy.
- **14-Tool Local MCP Server 2.0 + 4 Built-in Slash Prompts + Bundled `SKILL.md` (`#15`):** Uniform `pbi_<verb>_<noun>` toolset (with silent v1.1 aliases), protocol `2025-03-26` tool annotations, built-in prompts (`audit-semantic-model`, `trace-breaking-change`, `find-unused-bloat`, `explain-dax-chain`), and a redesigned Studio Mode 3 with 5 client-specific setup tabs (`VS Code Copilot`, `Claude Desktop`, `Cursor`, `Claude Code CLI`, `Antigravity`).
- **Fabric Medallion Notebook & Lakehouse/Warehouse Lineage (`#18`, *Preview* for live API):** Static Python `ast` PySpark & CTE-aware Spark SQL parser (`notebook-content.py` / `.ipynb`), standalone Lakehouse/Warehouse Delta tables, and local Fabric Git folder support (`*.Notebook`, `*.Lakehouse`, `*.Warehouse`) tracing **Bronze -> Silver -> Gold -> Direct Lake -> Report Visual**.
- **Opt-In REST `.pbix` Export Fallback for Restricted Pro Workspaces (`#16`):** Strictly opt-in (`--pro-export-fallback` or Advanced checkbox in Studio) for Pro workspaces where `getDefinition` is disabled.

---

## Download & Start in 30 Seconds (Windows - No Python Required)

1. **Download:** [**Click here to download `PBI_Doc_Generator_Windows_Portable.zip`**](https://github.com/djrien-ai/pbi-doc-generator/releases/latest/download/PBI_Doc_Generator_Windows_Portable.zip) *(or pick it under **Assets** below; ignore `Source code (zip)` and `Source code (tar.gz)`, which GitHub adds automatically)*.
2. **Extract:** Right-click the downloaded ZIP file and choose **Extract All...**
3. **Launch:** Open the extracted folder and double-click **`PBI_Doc_Generator.exe`**. Your default browser opens automatically at **`http://127.0.0.1:8765`**.
   - *First-run Windows SmartScreen note:* Click **More info** -> **Run anyway** if Windows prompts on first launch.
   - *Workspace role note:* Cloud TMDL, Dataflow, and report layout extraction requires **Contributor** (or higher) in the target workspace (or enable opt-in `--pro-export-fallback` on restricted Pro workspaces). Local `.pbix`, `.pbip`, `.xlsx`, and Fabric Git folders work 100% offline.

> **Try in Browser First:** [**Explore the Live Interactive `v1.2` Demo Portal**](https://djrien-ai.github.io/pbi-doc-generator/)
>
> **Prefer Python / macOS / Linux?** Run `pip install --upgrade pbi-doc-generator` (from [PyPI](https://pypi.org/project/pbi-doc-generator/)) and start with `pbi-doc-generator`.
>
> **Saves your team time?** Star the repository, share it with a fellow BI engineer, or [**support ongoing open-source development on Ko-fi**](https://ko-fi.com/rienscheerlinck)!

---
