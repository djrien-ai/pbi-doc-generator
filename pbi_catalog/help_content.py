"""
Single source of truth for all in-app Help text:
- Context-aware Help drawer (Studio, Portal Index, and Semantic Model pages)
- 4 Info Popovers (Unused, Model size, Refresh Reliability, Verdict)
- 2 Collapsible Intro Strips (Studio Setup and Governance & Health)
- 3 Visible Inline Legends (Star Schema, Lineage, Report X-Ray)
- Task-ordered offline User Guide (`guide.html`), including BPA rules generated from `get_bpa_rule_catalog()`.

Zero external links/CDNs, zero em-dashes, zero P0/P1/P2 labels, zero .vpax instructions.
"""

from __future__ import annotations

import json
from typing import Any

from .bpa_rules import get_bpa_rule_catalog
from .security import esc

# Every UI button, tab, or checkbox name referenced in help text.
# Automatically verified by tests to exist literally in Studio / Portal / Widgets source files.
UI_CONTROL_LABELS: tuple[str, ...] = (
    # Studio controls
    "Sign in with Microsoft",
    "Include report visual layouts & report-level DAX",
    "Include Dataflow Gen1 & Fabric Dataflow Gen2 M scripts + Native SQL",
    "Include user permissions",
    "Include model size",
    "Anonymize personal names, emails & report filter literals",
    "Open Documentation Portal",
    "3. Ask AI (Copilot / Claude MCP)",
    "Copy Configuration",
    "Run MCP Self-Test",
    # Portal top tabs & chrome
    "Semantic Models",
    "Workspaces & Reports",
    "Cross-workspace Lineage",
    "Governance & Health",
    "All workspaces",
    "Export / Publish",
    "Help",
    # Portal & Model actions
    "Advice",
    "Export Backlog (.csv)",
    "Show reports",
    "Inspect broken visual",
    "Inspect broken reference",
    "Clean up unused fields...",
    "Hide",
    "Delete",
    "Copy script",
    "Download script",
    "Trace to SQL",
    "View in Model",
    "Report Look",
    "Wireframe",
    "Print Executive Summary PDF",
    "Single-File Portal (.html)",
    "Download Standalone Model (.html)",
)

HELP_POPOVERS: dict[str, dict[str, str]] = {
    "unused": {
        "title": "Unused fields",
        "body": (
            "A column or measure is marked Unused when it is not referenced inside the model "
            "(relationships, DAX, SortBy, hierarchies, field parameters, RLS, refresh policies) "
            "or in scanned bound reports. Fields used only on a hidden report page count as used. "
            "Static scans cannot see Analyze in Excel, Paginated Reports (.rdl), external XMLA clients, "
            "or downstream composite models."
        ),
        "guide_anchor": "task-cleanup",
    },
    "model_size": {
        "title": "Model size",
        "body": (
            "Model size (Power BI Service) reflects memory at the time the scan ran. "
            'In Studio, "Include model size" is off by default because it runs 2 read-only metadata queries '
            "per model against capacity. Insufficient permissions on the model or a disabled tenant setting "
            '("Dataset Execute Queries REST API") can block it. Pro workspaces have not been tested yet. '
            "Local .pbix files show an estimate from file storage, not live VertiPaq RAM."
        ),
        "guide_anchor": "task-model-size",
    },
    "refresh": {
        "title": "Refresh Reliability",
        "body": (
            "Shows the latest refresh status, failure rate, median duration, and scheduled slots "
            "from up to 20 recent runs. p95 duration appears only once at least 10 completed runs exist. "
            "If Power BI returns HTTP 403, refresh history is shown as Not available with your role."
        ),
        "guide_anchor": "task-refreshes",
    },
    "verdict": {
        "title": "Health verdict",
        "body": (
            "Action required means at least one Critical finding exists (such as broken visuals missing a field "
            "in a data role, failed refresh, or missing upstream dataflows). Needs attention means Warning findings "
            "exist (such as active filters on a missing field, unused report DAX on missing fields, or stale bookmarks). "
            "Healthy means zero Critical or Warning findings. Optional Advice items (including leftover references in "
            "Sort By, Conditional Formatting, or filters without a condition) never change the verdict or findings count."
        ),
        "guide_anchor": "task-bpa",
    },
}

HELP_INTROS: dict[str, dict[str, str]] = {
    "studio": {
        "id": "studioIntroStrip",
        "storage_key": "pbidoc-v13-intro-studio",
        "summary": "New here? How PBI Doc Generator works (3 quick steps)",
        "body": (
            'Click "Sign in with Microsoft" in Step 1 (read-only access; the access token stays in memory '
            "and is not written to disk), select one or more workspaces in Step 2 (Contributor+ access is "
            "needed to read full model definitions), and run the scan in Step 3. When finished, click "
            '"Open Documentation Portal". Need model memory sizes? Enable "Include model size" under '
            "Advanced options (off by default)."
        ),
        "guide_anchor": "task-broken-report",
    },
    "governance": {
        "id": "govIntroStrip",
        "storage_key": "pbidoc-v13-intro-gov",
        "summary": "How to read Governance & Health",
        "body": (
            "All counts follow the selected workspace in the Scope bar above. "
            "Critical and Warning items count toward the findings total and model verdict. "
            'Click "Advice" to view optional best-practice suggestions (hidden by default). '
            'Use "Inspect broken visual" or "Inspect broken reference" to jump straight into Report X-Ray, '
            'or click "Export Backlog (.csv)" to export visible rows.'
        ),
        "guide_anchor": "task-bpa",
    },
}

HELP_LEGENDS: dict[str, dict[str, Any]] = {
    "star_schema": {
        "title": "Star Schema legend",
        "items": [
            {"swatch": "fact", "label": "Fact table", "desc": "Transactional or event table on the many (*) side of joins."},
            {"swatch": "dim", "label": "Dimension table", "desc": "Lookup table on the one (1) side that filters facts."},
            {"swatch": "single", "label": "Single direction", "desc": "Standard one-way filter propagation (recommended)."},
            {"swatch": "bidi", "label": "Bidirectional", "desc": "Two-way filter propagation (check for ambiguity or performance cost)."},
            {"swatch": "inactive", "label": "Inactive join", "desc": "Dashed blue line activated only via USERELATIONSHIP() in DAX."},
        ],
    },
    "lineage": {
        "title": "Lineage legend",
        "items": [
            {"swatch": "focus", "label": "Selected node", "desc": "Focused object currently being traced."},
            {"swatch": "upstream", "label": "Upstream origin", "desc": "Sources, Dataflows, Lakehouse tables, or measures feeding the selected node."},
            {"swatch": "downstream", "label": "Downstream impact", "desc": "Measures or Power BI reports affected by the selected node."},
            {"swatch": "", "label": "Tip", "desc": "Click any node to highlight its connected upstream and downstream path."},
        ],
    },
    "xray": {
        "title": "Report X-Ray legend",
        "items": [
            {"swatch": "ok", "label": "Healthy visual", "desc": "All data-role fields resolve cleanly in the semantic model."},
            {"swatch": "bad", "label": "Broken visual", "desc": "Red border, red tint and a warning triangle mark a missing field in a visual data role (or a broken report measure in a data role)."},
            {"swatch": "warn", "label": "Filter / DAX warning", "desc": "Amber chip marks an active filter on a missing field, unused broken report DAX, or a hidden hardcoded filter."},
            {"swatch": "dim", "label": "Hidden / leftover", "desc": "Hidden page (counts as used), hidden visual (dimmed with a dashed border) or neutral leftover reference (Sort By, Conditional Formatting, or filter without a condition)."},
        ],
    },
}

HELP_VIEWS: dict[str, dict[str, Any]] = {
    "studio": {
        "title": "Scanner & Setup (Studio)",
        "summary": "Connect to Power BI Service, import local .pbix/.pbip/.xlsx files, or configure the local MCP server for AI assistants.",
        "bullets": [
            'Use "Sign in with Microsoft" for read-only workspace scanning. Contributor+ access is required to read full TMDL definitions.',
            'Keep "Include report visual layouts & report-level DAX" enabled to unlock broken visual checks, Report X-Ray, and unused field detection.',
            '"Include model size" is off by default because it runs 2 read-only metadata queries per model against Power BI Service capacity.',
            'Open "3. Ask AI (Copilot / Claude MCP)" to copy client config with "Copy Configuration" and verify with "Run MCP Self-Test".',
        ],
        "guide_links": [
            {"label": "Read model size", "anchor": "task-model-size"},
            {"label": "Connect an AI assistant", "anchor": "task-ai"},
        ],
    },
    "tab-portfolio": {
        "title": "Semantic Models",
        "summary": "Browse every documented semantic model, filter by health verdict or workspace, and jump directly to broken reports.",
        "bullets": [
            'Use the Scope picker ("All workspaces") at the top to focus all counts, models, reports, and findings on one workspace.',
            'If a workspace has reports but no semantic models, click "Show reports" to view its bound reports.',
            'Click "Export / Publish" to create a PDF, "Single-File Portal (.html)", or "Download Standalone Model (.html)".',
        ],
        "guide_links": [
            {"label": "Find a broken report", "anchor": "task-broken-report"},
            {"label": "Share documentation", "anchor": "task-share"},
        ],
    },
    "tab-workspaces": {
        "title": "Workspaces & Reports",
        "summary": "Inspect workspace capacity, report-to-model bindings, broken reports, cross-workspace links, and upstream Dataflows.",
        "bullets": [
            "Filter reports by workspace (top Scope bar), underlying semantic model, Broken Bindings, or Cross-Workspace links.",
            "Click any report button to open Report X-Ray directly on its page layouts and broken fields.",
            'In Report X-Ray, "Report Look" draws each page with its theme colors, headers and labels from report metadata, without report data. "Wireframe" shows the classic structural view.',
        ],
        "guide_links": [
            {"label": "Find a broken report", "anchor": "task-broken-report"},
        ],
    },
    "tab-lineage": {
        "title": "Cross-workspace Lineage",
        "summary": "Trace data across all workspaces from upstream sources, Dataflows, and Fabric items through semantic models into Power BI reports.",
        "bullets": [
            "Lineage always shows all workspaces so shared upstream sources and cross-workspace dependencies stay connected.",
            "Click any node to isolate its upstream and downstream path and inspect SQL or Power Query steps.",
        ],
        "guide_links": [
            {"label": "Find a broken report", "anchor": "task-broken-report"},
        ],
    },
    "tab-health": {
        "title": "Governance & Health",
        "summary": "Prioritized Critical and Warning findings across the active workspace scope, plus optional Advice.",
        "bullets": [
            'Click "Inspect broken visual" or "Inspect broken reference" to open Report X-Ray directly on the broken item.',
            'Click "Advice" to view optional best-practice suggestions (hidden by default and excluded from finding totals).',
            'Click "Export Backlog (.csv)" to download the currently visible findings.',
        ],
        "guide_links": [
            {"label": "Best-practice rules", "anchor": "task-bpa"},
            {"label": "Use the CI check", "anchor": "task-ci"},
        ],
    },
    "model": {
        "title": "Semantic Model Blueprint",
        "summary": "Complete technical documentation for one semantic model: overview, star schema, tables, DAX, lineage, reports, security, health, refresh, and cleanup.",
        "bullets": [
            "Use the left sidebar to jump between chapters or filter tables and DAX measures by keyword.",
            'In Report X-Ray, use "View in Model" to jump to a column or measure, or "Trace to SQL" to highlight its lineage path.',
            'Click "Clean up unused fields..." in Sources & Tables, DAX Measure Catalog, or Cleanup & Maintenance to open the safe Tabular Editor script dialog.',
            'Click "Export / Publish" for "Print Executive Summary PDF" or "Download Standalone Model (.html)".',
        ],
        "guide_links": [
            {"label": "Read model size", "anchor": "task-model-size"},
            {"label": "Check refreshes", "anchor": "task-refreshes"},
            {"label": "Clean up unused fields", "anchor": "task-cleanup"},
        ],
    },
}

HELP_GLOSSARY: tuple[dict[str, str], ...] = (
    {"term": "Semantic Model", "def": "The Power BI data model (tables, relationships, Power Query M, DAX measures, and RLS) that feeds reports."},
    {"term": "Bound Report", "def": "A Power BI report connected to a semantic model in the same or another workspace."},
    {"term": "Report X-Ray", "def": "Slide-over viewer showing report page layouts (Report Look or Wireframe, drawn from metadata without report data), projected fields, filters, bookmarks, and broken references."},
    {"term": "Verdict", "def": "Model health summary: Healthy, Needs attention (Warnings), or Action required (Critical findings)."},
    {"term": "Advice", "def": "Optional best-practice suggestions. Closed by default and never counted in finding totals or the verdict."},
    {"term": "Model size (Power BI Service)", "def": "Memory footprint measured at scan time via 2 read-only INFO.STORAGETABLE metadata queries."},
    {"term": "Direct Lake", "def": "Fabric storage mode that reads Delta tables directly from OneLake. Columns are loaded into memory when needed, so the tool shows no RAM savings for unused columns."},
    {"term": "Hidden page only", "def": "A field used only on a hidden report page. It still counts as used and is never included in cleanup scripts."},
    {"term": "MCP", "def": "Model Context Protocol: lets local AI assistants (VS Code Copilot, Claude, Cursor) query your local catalog read-only."},
)

GUIDE_TASKS: tuple[dict[str, Any], ...] = (
    {
        "id": "task-broken-report",
        "title": "1. Find a broken report",
        "intro": "Missing model fields are classified by real viewer impact so broken visuals are never inflated by leftover sort, formatting, or empty filter metadata.",
        "steps": [
            'Critical (broken visuals): only visuals missing a field in a data role (or using a report-level DAX measure in a data role that references a missing field). Click the red broken report button on a model card, or open "Governance & Health" and click "Inspect broken visual".',
            'Warning (active filters and unused report DAX): visual, page, or report filters with a condition on a missing field, and report-level DAX measures not placed in a visual data role. Click "Inspect broken reference" to open Report X-Ray on the amber warning strip.',
            'Advice (leftover references): missing fields that appear only in Sort By, Conditional Formatting, or filters without a condition. These do not count in broken visuals, finding totals, or the health verdict, and appear neutrally (never red) inside the visual detail pane.',
            'Report X-Ray highlights only broken data-role visuals in red. Click a warning chip to jump to that page, or click "View in Model" / "Trace to SQL" on any healthy field.',
        ],
    },
    {
        "id": "task-model-size",
        "title": "2. Read model size",
        "intro": "Understanding table and column memory footprint helps pinpoint large text columns, high-memory tables, and safe cleanup candidates.",
        "steps": [
            'In Studio, open Advanced scan options and tick "Include model size" (or pass --model-size to the CLI). The option is off by default because it executes 2 read-only metadata queries per model against Power BI Service capacity.',
            'The reported "Model size (Power BI Service)" reflects memory at the exact time the scan ran, shown with its measurement timestamp.',
            'On a model page under Sources & Tables, the table summary adds Size and Share of model. Column sizes appear inside each expanded table detail.',
            'Why it can be unavailable: insufficient permissions on the model or a disabled tenant setting ("Dataset Execute Queries REST API") returns an unavailable notice with the reason, while the rest of the scan continues. Pro workspaces have not been tested yet.',
            'Local .pbix files show "Estimated from .pbix storage", which reflects file storage rather than live VertiPaq RAM. Different size sources are never summed or compared.',
        ],
    },
    {
        "id": "task-refreshes",
        "title": "3. Check refreshes",
        "intro": "Refresh Reliability tracks recent refresh runs, failure rates, duration trends, schedules, and upstream Dataflow timing overlaps.",
        "steps": [
            "Open a semantic model page and click the Refresh pill in Executive Overview to jump to Refresh Reliability.",
            "Review Last Refresh Status, Failure Rate, Median Duration, and p95 Duration. p95 Duration appears only once at least 10 completed runs exist.",
            "Expand Recent Refresh History to inspect up to 20 runs and any secret-masked error excerpts.",
            "If Power BI returns HTTP 403, the section shows Not available with your role (Dataset Write or Contributor+ access is required).",
        ],
    },
    {
        "id": "task-cleanup",
        "title": "4. Clean up unused fields",
        "intro": "Clean up unreferenced columns and DAX measures safely with one guided Tabular Editor (.csx) dialog.",
        "steps": [
            'Ensure your scan ran with "Include report visual layouts & report-level DAX" enabled. Without scanned report layouts, the Unused filter and cleanup buttons stay visible in grey with the reason.',
            'Click "Clean up unused fields..." from Sources & Tables (preselects columns), DAX Measure Catalog (preselects measures), or Cleanup & Maintenance (preselects both).',
            "Review the selected field list and what static analysis cannot see (Analyze in Excel, Paginated Reports .rdl, external XMLA clients, and downstream composite models). Fields marked Hidden page only count as used and never appear here.",
            'Choose "Hide" (recommended default) to set IsHidden = true and tag descriptions without deleting anything. If you choose "Delete", every dependent unused field must also be selected and you must tick the confirmation checkbox.',
            'Click "Download script" or "Copy script" and run the .csx script in Tabular Editor 2 or 3 after backing up your model.',
            'Potential RAM savings ("up to X MB") appear only for Import or Dual models with live RAM metrics and recalculate for the columns you currently select.',
        ],
    },
    {
        "id": "task-share",
        "title": "5. Share documentation",
        "intro": "Every export works 100% offline with zero external scripts or cloud dependencies.",
        "steps": [
            'Before scanning for external audiences, tick "Anonymize personal names, emails & report filter literals". Inside Studio, the anonymize option in "Export / Publish" applies to the HTML, .zip, and SharePoint exports (not Print/PDF or Governance Backlog CSV: download the anonymized HTML first, then print or export from that file).',
            'Click "Export / Publish" in the portal top bar.',
            'Print/PDF ("Print Executive Summary PDF") and CSV exports work from any copy of the portal. Self-contained HTML exports ("Single-File Portal (.html)" for SharePoint and "Download Standalone Model (.html)" for a single model) are created when you open the portal from Studio.',
        ],
    },
    {
        "id": "task-ai",
        "title": "6. Connect an AI assistant",
        "intro": "Query your local Power BI catalog from VS Code Copilot, Claude Desktop, Claude Code, or Cursor using the built-in read-only MCP server.",
        "steps": [
            'Open Studio and switch to "3. Ask AI (Copilot / Claude MCP)".',
            'Select your AI client, click "Copy Configuration", and paste it into your client MCP config file.',
            'Click "Run MCP Self-Test" in Studio to verify protocol initialization, tools, prompts, and indexed model count.',
            "The MCP server reads only your local catalog files and never sends tokens or live queries to Power BI Service.",
        ],
    },
    {
        "id": "task-ci",
        "title": "7. Use the CI check",
        "intro": "Block breaking semantic model changes in pull requests or release pipelines before reports break.",
        "steps": [
            "Run: pbi-doc-generator diff <prod-model> <dev-model> --fail-on-breaking --catalog <catalog-dir>",
            'By default, --fail-level is "high". Pass --fail-level medium or --fail-level low for a stricter gate.',
            "The command exits with code 0 when no breaking changes at or above --fail-level are found, and exits with code 3 when breaking changes (such as removed columns or measures used by reports) are detected.",
            "Combine with --output diff.md to attach a Markdown impact report to your pull request.",
        ],
    },
    {
        "id": "task-faq",
        "title": "9. Frequently asked questions",
        "intro": "Quick answers to common setup and troubleshooting questions.",
        "qa": [
            {
                "q": "Why does a workspace show only basic inventory without tables or DAX?",
                "a": "Reading full semantic model TMDL definitions requires at least Contributor access in that workspace. Viewer access returns inventory only.",
            },
            {
                "q": "Why is the Unused filter greyed out on a model?",
                "a": 'Bound report layouts were not scanned for that model. Re-scan in Studio with "Include report visual layouts & report-level DAX" enabled (Contributor+ role).',
            },
            {
                "q": "Why does Model size say unavailable?",
                "a": 'Either your account lacks Build/Contributor permissions on the model, or your Power BI tenant admin disabled "Dataset Execute Queries REST API". Pro workspaces have not been tested yet.',
            },
            {
                "q": "Why does Cross-workspace Lineage ignore the workspace picker?",
                "a": "Sources, Dataflows, and shared semantic models span workspaces. Cross-workspace Lineage always shows all workspaces so upstream and downstream chains stay intact.",
            },
            {
                "q": "Does PBI Doc Generator modify anything in Power BI Service?",
                "a": "No. All API calls are strictly read-only metadata reads. Cleanup scripts are generated locally for you to review and run manually in Tabular Editor.",
            },
        ],
    },
)


def get_all_guide_anchors() -> set[str]:
    """Return every valid anchor ID present in generated `guide.html`."""
    anchors = {t["id"] for t in GUIDE_TASKS}
    anchors.add("task-bpa")
    anchors.add("guide-glossary")
    return anchors


def build_help_drawer_payload() -> dict[str, Any]:
    """Return the compact, single-source JSON payload powering the Help drawer & 4 info popovers."""
    return {
        "views": HELP_VIEWS,
        "legends": HELP_LEGENDS,
        "popovers": HELP_POPOVERS,
        "glossary": list(HELP_GLOSSARY),
    }


def render_help_data_js() -> str:
    """Render `assets/help_data.js` (loaded once by index, model pages, standalone exports, and SharePoint shell)."""
    payload = json.dumps(build_help_drawer_payload(), ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return f"window.PBI_HELP_DATA={payload};\n"


def render_inline_legend_html(kind: str) -> str:
    """Render a compact visible inline legend strip directly beside Star Schema, Lineage, or Report X-Ray."""
    leg = HELP_LEGENDS.get(kind)
    if not leg:
        return ""
    chips = []
    for item in leg["items"]:
        sw = esc(item["swatch"])
        lbl = esc(item["label"])
        desc = esc(item["desc"])
        if sw:
            chips.append(
                f'<span class="inline-legend-item" title="{desc}">'
                f'<span class="legend-dot is-{sw}" aria-hidden="true"></span>'
                f"<b>{lbl}</b>"
                f"</span>"
            )
        else:
            chips.append(
                f'<span class="inline-legend-item inline-legend-tip" title="{desc}">'
                f"<b>{lbl}:</b> {desc}"
                f"</span>"
            )
    return (
        f'<div class="inline-legend-bar" data-legend-kind="{esc(kind)}" aria-label="{esc(leg["title"])}">'
        f'<span class="inline-legend-title">{esc(leg["title"])}:</span>'
        f'{"".join(chips)}'
        f"</div>"
    )


def render_info_popover_btn(key: str, aria_label: str = "") -> str:
    """Render one of the 4 allowed info popover triggers (opens on click and keyboard focus, closes on Escape)."""
    pop = HELP_POPOVERS.get(key)
    if not pop:
        return ""
    lbl = aria_label or f"About {pop['title']}"
    return (
        f'<button type="button" class="info-pop-btn" data-info-pop="{esc(key)}" '
        f'aria-expanded="false" aria-label="{esc(lbl)}" title="{esc(lbl)}" data-print-hide="1">i</button>'
    )


def render_intro_strip_html(key: str) -> str:
    """Render one of the 2 allowed collapsible intro strips (Studio or Governance & Health)."""
    intro = HELP_INTROS.get(key)
    if not intro:
        return ""
    return (
        f'<details class="help-intro-strip" id="{esc(intro["id"])}" '
        f'data-intro-key="{esc(intro["storage_key"])}" data-print-hide="1" open>'
        f'<summary><span class="acc-chev">&#9656;</span> {esc(intro["summary"])}</summary>'
        f'<div class="help-intro-body">{esc(intro["body"])}</div>'
        f"</details>"
    )


def render_guide_html(version: str, home_href: str = "index.html", css_href: str = "assets/portal.css") -> str:
    """Generate the offline task-ordered `guide.html` from the single Python help source + `get_bpa_rule_catalog()`."""
    bpa_rules = get_bpa_rule_catalog()
    bpa_rows = []
    for r in bpa_rules:
        sev = str(r.get("severity") or "Advice")
        b_cls = "badge-warn" if sev == "Warning" else "badge"
        bpa_rows.append(
            f"<tr>"
            f"<td><code>{esc(r.get('rule_id') or '')}</code></td>"
            f'<td><span class="badge {b_cls}">{esc(sev)}</span></td>'
            f"<td>{esc(r.get('category') or '')}</td>"
            f"<td><b>{esc(r.get('title') or '')}</b></td>"
            f"<td>{esc(r.get('fix_hint') or '')}</td>"
            f"</tr>"
        )
    bpa_section_html = (
        '<section class="guide-section" id="task-bpa">'
        "<h2>8. Best-practice rules</h2>"
        "<p>Every semantic model is checked against 14 built-in rules. Warning rules contribute to the Needs attention verdict; "
        "Advice rules are optional improvements hidden by default. Rules whose required metadata is absent are listed as Not evaluated.</p>"
        '<div class="table-scroll"><table class="data-table">'
        "<thead><tr><th>Rule</th><th>Level</th><th>Area</th><th>Check</th><th>How to fix</th></tr></thead>"
        f'<tbody>{"".join(bpa_rows)}</tbody></table></div>'
        "</section>"
    )

    toc_links: list[str] = []
    body_sections: list[str] = []
    for task in GUIDE_TASKS:
        if task["id"] == "task-faq":
            # Insert section 8 (BPA) right before section 9 (FAQ)
            toc_links.append('<li><a href="#task-bpa">8. Best-practice rules</a></li>')
            body_sections.append(bpa_section_html)
        toc_links.append(f'<li><a href="#{esc(task["id"])}">{esc(task["title"])}</a></li>')
        inner = f'<p>{esc(task["intro"])}</p>'
        if task.get("steps"):
            items_html = "".join(f"<li>{esc(st)}</li>" for st in task["steps"])
            inner += f"<ol class=\"guide-steps\">{items_html}</ol>"
        if task.get("qa"):
            qa_html = "".join(
                f'<div class="guide-qa"><h3>{esc(qa["q"])}</h3><p>{esc(qa["a"])}</p></div>'
                for qa in task["qa"]
            )
            inner += qa_html
        body_sections.append(f'<section class="guide-section" id="{esc(task["id"])}"><h2>{esc(task["title"])}</h2>{inner}</section>')

    toc_links.append('<li><a href="#guide-glossary">Glossary</a></li>')
    gloss_rows = "".join(
        f"<tr><td><b>{esc(g['term'])}</b></td><td>{esc(g['def'])}</td></tr>"
        for g in HELP_GLOSSARY
    )
    body_sections.append(
        '<section class="guide-section" id="guide-glossary">'
        "<h2>Glossary</h2>"
        '<div class="table-scroll"><table class="data-table">'
        "<thead><tr><th>Term</th><th>Meaning</th></tr></thead>"
        f"<tbody>{gloss_rows}</tbody></table></div></section>"
    )

    return f"""<!DOCTYPE html>
<html lang="en" data-guide-page="1">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>User Guide - PBI Doc Generator v{esc(version)}</title>
  <link rel="stylesheet" href="{esc(css_href)}">
  <style>
    .guide-wrap {{ max-width: 980px; margin: 0 auto; padding: 24px 24px 64px 24px; }}
    .guide-toc {{ background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 14px 18px; margin-bottom: 22px; }}
    .guide-toc h2 {{ margin: 0 0 8px 0; font-size: 14px; }}
    .guide-toc ul {{ list-style: none; padding: 0; margin: 0; display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 6px 14px; font-size: 13px; }}
    .guide-section {{ background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 18px 22px; margin-bottom: 16px; scroll-margin-top: 16px; }}
    .guide-section h2 {{ margin: 0 0 8px 0; font-size: 17px; color: var(--fg); }}
    .guide-section p {{ margin: 0 0 10px 0; font-size: 13.5px; color: var(--fg-muted); }}
    .guide-steps {{ margin: 0; padding-left: 20px; display: grid; gap: 6px; font-size: 13.5px; }}
    .guide-qa {{ padding: 10px 0; border-top: 1px solid var(--border); }}
    .guide-qa:first-of-type {{ border-top: none; padding-top: 0; }}
    .guide-qa h3 {{ margin: 0 0 4px 0; font-size: 14px; color: var(--fg); }}
    .guide-qa p {{ margin: 0; font-size: 13px; }}
    @media print {{
      body {{ background: #fff !important; color: #0f172a !important; }}
      .guide-topbar-actions, .theme-icon-btn, .guide-back-link {{ display: none !important; }}
      .guide-wrap {{ max-width: none; padding: 0; }}
      .guide-section, .guide-toc {{ box-shadow: none !important; break-inside: avoid; border: 1px solid #cbd5e1; }}
    }}
  </style>
</head>
<body>
<header class="topbar">
  <div class="topbar-row">
    <div>
      <h1>PBI Doc Generator User Guide</h1>
      <p>Task-based reference for the Documentation Portal, Report X-Ray, Cleanup Scripts, and MCP</p>
    </div>
    <div class="guide-topbar-actions" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
      <a class="btn-ghost guide-back-link" href="{esc(home_href)}" style="text-decoration:none">&larr; Back to Portal</a>
      <button type="button" class="publish-top-btn" onclick="window.print()">Print Guide</button>
      <button type="button" class="theme-icon-btn" data-toggle-theme="1" title="Toggle Light / Dark theme" aria-label="Toggle Light / Dark theme">
        <svg class="icon-moon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>
        <svg class="icon-sun" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="5"/><line x1="12" y1="1" x2="12" y2="3"/><line x1="12" y1="21" x2="12" y2="23"/><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"/><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"/><line x1="1" y1="12" x2="3" y2="12"/><line x1="21" y1="12" x2="23" y2="12"/><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"/><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"/></svg>
      </button>
    </div>
  </div>
</header>
<main class="guide-wrap">
  <nav class="guide-toc" aria-label="Guide topics">
    <h2>Tasks &amp; Reference</h2>
    <ul>{"".join(toc_links)}</ul>
  </nav>
  {"".join(body_sections)}
</main>
<script>
(function () {{
  try {{ var t = localStorage.getItem("pbidoc-v1-theme"); if (t) document.documentElement.setAttribute("data-theme", t); }} catch (e) {{}}
  function scrollToGuideAnchor(rawId, smooth) {{
    var cleanId = String(rawId || "").replace(/^#/, "").split("&")[0];
    if (!cleanId) return false;
    var el = document.getElementById(cleanId);
    if (!el) return false;
    el.scrollIntoView({{ behavior: smooth ? "smooth" : "auto", block: "start" }});
    return true;
  }}
  document.addEventListener("click", function (e) {{
    var tb = e.target.closest("[data-toggle-theme]");
    if (tb) {{
      var cur = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
      document.documentElement.setAttribute("data-theme", cur);
      try {{ localStorage.setItem("pbidoc-v1-theme", cur); }} catch (e2) {{}}
      return;
    }}
    var anc = e.target.closest('a[href^="#"]');
    if (anc) {{
      var targetId = (anc.getAttribute("href") || "").slice(1);
      if (targetId && document.getElementById(targetId)) {{
        e.preventDefault();
        scrollToGuideAnchor(targetId, true);
        if (!window.PBIDOC_SHELL && window.history && typeof window.history.replaceState === "function") {{
          try {{ window.history.replaceState(null, "", "#" + targetId); }} catch (e3) {{}}
        }} else if (window.PBIDOC_SHELL) {{
          window.PBIDOC_SHELL.hash = targetId;
        }}
      }}
    }}
  }});
  function applyInitialHash() {{
    var h = (window.PBIDOC_SHELL && window.PBIDOC_SHELL.hash) || (location.hash ? location.hash.slice(1) : "");
    if (h) setTimeout(function () {{ scrollToGuideAnchor(h, false); }}, 40);
  }}
  document.addEventListener("DOMContentLoaded", applyInitialHash);
  window.addEventListener("hashchange", applyInitialHash);
}})();
</script>
</body>
</html>
"""
