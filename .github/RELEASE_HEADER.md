> [!TIP]
> **Direct Windows Download (No Python Required):** [**Click here to download `PBI_Doc_Generator_Windows_Portable.zip`**](https://github.com/djrien-ai/pbi-doc-generator/releases/latest/download/PBI_Doc_Generator_Windows_Portable.zip) -> Right-click **Extract All...** -> double-click **`PBI_Doc_Generator.exe`**. *(Prefer a zero-install preview first? [**Open the Live Interactive `v1.3.1` Browser Demo**](https://djrien-ai.github.io/pbi-doc-generator/).)*

| Model Memory Size & Unused Import RAM | Multi-Workspace Overview & Scope Bar |
| :---: | :---: |
| ![Model memory size and unused Import column RAM savings in pbi-doc-generator v1.3](https://raw.githubusercontent.com/djrien-ai/pbi-doc-generator/main/docs/media/v1_3_model_size.png) | ![Multi-workspace portal overview, workspace scope bar and health verdicts in pbi-doc-generator v1.3](https://raw.githubusercontent.com/djrien-ai/pbi-doc-generator/main/docs/media/v1_3_portal_overview.png) |
| **Safe Unused-Field Cleanup Dialog (`.csx`)** | **16:9 Report X-Ray: Metadata-Based Report Look & Broken Visuals** |
| ![Unified safe cleanup dialog with live Import RAM savings in pbi-doc-generator v1.3](https://raw.githubusercontent.com/djrien-ai/pbi-doc-generator/main/docs/media/v1_3_cleanup_dialog.png) | ![16:9 Report X-Ray Metadata-Based Report Look showing theme colors, headers, table columns and broken visuals in pbi-doc-generator v1.3.1](https://raw.githubusercontent.com/djrien-ai/pbi-doc-generator/main/docs/media/v1_3_report_xray.png) |

## What's New in `v1.3.1` (At a Glance)

- **Report X-Ray Metadata-Based Report Look (#35):** Renders Power BI report pages using their actual theme colors (`BaseThemes`, `BuiltInThemes`, and custom `RegisteredResources` themes with `ThemeDataColor(ColorId, Percent)` math across PBIR, PBIR-Legacy, `.pbix`, `.pbip`, and Fabric `getDefinition`), page canvas background, header shapes, textbox titles, navigator pills, and table column headers (100% offline metadata, zero live data). Includes a 1-click **`Report Look` | `Wireframe`** toggle and a dedicated top overlay layer so broken visuals are never hidden behind covering shapes.
- **Overhauled A4 PDF & Print Output:** Strips local `file://` paths from printed catalog PDFs (no leaked local Windows usernames/paths), fits wide tables cleanly on A4 without shrinking the document, forces clean light-ink print tokens from Dark Mode, fixes `Ctrl+P` inside Single-File SharePoint HTML exports, expands all Power Query M scripts in **Full Technical Blueprint**, and prints a compact measure summary table in **Executive Summary PDF**.
- **Sources & Tables Responsive Fit (`1280px`):** Fixed `.table-scroll` clipping so all 11 columns including `Share of model` fit cleanly at `1280px` without horizontal scrollbars or mid-word `Description` breaks, and shortened the sidebar search placeholder.
- **Security & Privacy Redaction Fixes (Also Affects `v1.3.0`):** Closed two literal-redaction leaks in anonymous exports and redacted MCP output (`"is not"` filters whose value contains `" in ("` and multi-word values inside broken active filter conditions). *Anyone who shared an anonymous export containing such filters should regenerate it with `v1.3.1`.*
- **Deep Links, Fullscreen Layering & Dark-Mode Contrast:** Collision-safe `anchor_id()` (backward-compatible with saved `v1.3.0` links), Report X-Ray layered cleanly above fullscreen lineage, unified UI fonts, and WCAG >= 4.5:1 dark-mode accent button contrast across Portal and Studio.

---

## Download & Start in 30 Seconds (Windows - No Python Required)

1. **Download:** [**Click here to download `PBI_Doc_Generator_Windows_Portable.zip`**](https://github.com/djrien-ai/pbi-doc-generator/releases/latest/download/PBI_Doc_Generator_Windows_Portable.zip) *(or pick it under **Assets** below; ignore `Source code (zip)` and `Source code (tar.gz)`, which GitHub adds automatically)*.
2. **Extract:** Right-click the downloaded ZIP file and choose **Extract All...**
3. **Launch:** Open the extracted folder and double-click **`PBI_Doc_Generator.exe`**. Your default browser opens automatically at **`http://127.0.0.1:8765`**.
   - *First-run Windows SmartScreen note:* Click **More info** -> **Run anyway** if Windows prompts on first launch.
   - *Workspace role note:* Cloud TMDL, Dataflow, and report layout extraction requires **Contributor** (or higher) in the target workspace (or enable opt-in `--pro-export-fallback` on restricted Pro workspaces). Local `.pbix`, `.pbip`, `.xlsx`, and Fabric Git folders work 100% offline.

> **Try in Browser First:** [**Explore the Live Interactive `v1.3.1` Demo Portal**](https://djrien-ai.github.io/pbi-doc-generator/)
>
> **Prefer Python / macOS / Linux?** Run `pip install --upgrade pbi-doc-generator` (from [PyPI](https://pypi.org/project/pbi-doc-generator/)) and start with `pbi-doc-generator`.
>
> **Saves your team time?** Star the repository, share it with a fellow BI engineer, or [**support ongoing open-source development on Ko-fi**](https://ko-fi.com/rienscheerlinck)!

---
