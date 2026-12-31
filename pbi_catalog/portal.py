"""
Static HTML Catalog, Workspaces & Reports Map, Interactive Live Lineage Explorer,
and Executive Semantic Model Documentation Generator.
100% offline-capable, zero external CDN dependencies, vendor-neutral, and designed for effortless reading.
"""

from __future__ import annotations

import base64
import collections
import datetime
import json
import re
import urllib.parse
from pathlib import Path
from typing import Any, Callable

from . import __version__
from .analyzer import analyze_model, split_qualified_ref, summarize_report_broken_state
from .dataflows import parse_dataflow_definition
from .e2e_lineage import build_e2e_graph
from .governance_extras import format_duration_short
from .help_content import (
    render_guide_html,
    render_help_data_js,
    render_info_popover_btn,
    render_inline_legend_html,
    render_intro_strip_html,
)
from .portal_widgets import (
    STAR_SCHEMA_WIDGET_JS,
    V11_WIDGETS_CSS,
    XRAY_DRAWER_JS,
    build_dataflow_xray_entry,
    build_notebook_xray_entry,
    build_report_xray_entry,
    build_star_schema_json,
    middle_truncate,
    render_model_access_html,
    render_model_reports_html,
    render_pq_partition_block,
    render_upstream_dataflows_banner,
)
from .security import anchor_id, esc, mask_secrets, old_anchor_attr, slugify
from .store import CatalogStore


def _load_mermaid_bytes() -> bytes:
    """Decode embedded offline mermaid.min.js from root mermaid_js.py if available."""
    try:
        import sys

        root_dir = str(Path(__file__).resolve().parent.parent)
        if root_dir not in sys.path:
            sys.path.insert(0, root_dir)
        from mermaid_js import MERMAID_B64  # type: ignore

        return base64.b64decode(MERMAID_B64)
    except Exception:
        return b"/* mermaid runtime unavailable */"


MULTILINE_DAX_FUNCS = {
    "CALCULATE", "CALCULATETABLE", "DIVIDE", "SWITCH", "IF", "FILTER",
    "SUMX", "AVERAGEX", "MINX", "MAXX", "COUNTX", "RANKX", "TOPN",
    "ADDCOLUMNS", "SUMMARIZE", "SUMMARIZECOLUMNS", "SELECTCOLUMNS",
    "TREATAS", "USERELATIONSHIP", "CROSSFILTER", "COALESCE", "KEEPFILTERS",
}


def format_dax_pretty(expr: str) -> str:
    """
    Auto-format single-line or inconsistently spaced DAX into clean multi-line DAX,
    while preserving expressions that the model author already indented across multiple lines.
    """
    raw = (expr or "").replace("\r\n", "\n").strip()
    if not raw:
        return ""
    lines = [ln.replace("\t", "    ") for ln in raw.split("\n")]
    if len(lines) >= 3 and any(ln.startswith("  ") for ln in lines[1:]):
        return "\n".join(lines)

    upper_raw = raw.upper()
    has_var_return = bool(re.search(r"\b(VAR|RETURN)\b", upper_raw))
    has_ml_func = any(re.search(rf"\b{fn}\s*\(", upper_raw) for fn in MULTILINE_DAX_FUNCS)
    if len(raw) < 52 and not has_var_return and not has_ml_func:
        return raw

    # Tokenize strings and bracket/table refs safely while formatting parens, commas, VAR, and RETURN
    out: list[str] = []
    indent = 0
    paren_stack: list[bool] = []
    i = 0
    n = len(raw)
    in_str = False
    in_sq = False
    in_br = False

    def _newline(ind: int) -> None:
        while out and out[-1] == " ":
            out.pop()
        out.append("\n" + ("    " * max(0, ind)))

    while i < n:
        ch = raw[i]
        if in_str:
            out.append(ch)
            if ch == '"':
                if i + 1 < n and raw[i + 1] == '"':
                    out.append('"')
                    i += 2
                    continue
                in_str = False
            i += 1
            continue
        if in_sq:
            out.append(ch)
            if ch == "'":
                if i + 1 < n and raw[i + 1] == "'":
                    out.append("'")
                    i += 2
                    continue
                in_sq = False
            i += 1
            continue
        if in_br:
            out.append(ch)
            if ch == "]":
                in_br = False
            i += 1
            continue

        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == "'":
            in_sq = True
            out.append(ch)
            i += 1
            continue
        if ch == "[":
            in_br = True
            out.append(ch)
            i += 1
            continue

        # Check VAR / RETURN keywords at word boundaries
        prev_ok = i == 0 or not (raw[i - 1].isalnum() or raw[i - 1] == "_")
        if prev_ok:
            m_kw = re.match(r"(?i)^(VAR|RETURN)\b", raw[i:])
            if m_kw:
                kw = m_kw.group(1).upper()
                if out and not out[-1].endswith("\n") and not out[-1].endswith("    "):
                    _newline(indent)
                out.append(kw)
                i += len(kw)
                if kw == "RETURN":
                    _newline(indent + 1)
                    while i < n and raw[i].isspace():
                        i += 1
                continue

            # Uppercase DAX function calls and break complex `VAR x = CALCULATE(...)` onto indented line
            m_fn = re.match(r"^([A-Za-z_][A-Za-z0-9_.]*)\s*(?=\()", raw[i:])
            if m_fn:
                fn_raw = m_fn.group(1)
                fn_up = fn_raw.upper()
                if fn_up in DAX_KEYWORDS or fn_up in MULTILINE_DAX_FUNCS:
                    out.append(fn_up)
                else:
                    out.append(fn_raw)
                i += len(m_fn.group(0))
                continue

        if ch == "(":
            # Look ahead to find matching ')' length and whether top-level commas exist
            depth = 1
            j = i + 1
            q_s = q_sq = q_b = False
            has_comma = False
            while j < n and depth > 0:
                cj = raw[j]
                if q_s:
                    if cj == '"':
                        q_s = False
                elif q_sq:
                    if cj == "'":
                        q_sq = False
                elif q_b:
                    if cj == "]":
                        q_b = False
                else:
                    if cj == '"':
                        q_s = True
                    elif cj == "'":
                        q_sq = True
                    elif cj == "[":
                        q_b = True
                    elif cj == "(":
                        depth += 1
                    elif cj == ")":
                        depth -= 1
                    elif cj == "," and depth == 1:
                        has_comma = True
                j += 1
            span = j - i
            prev_word_m = re.search(r"([A-Za-z_][A-Za-z0-9_.]*)$", "".join(out[-6:]).strip())
            caller_fn = prev_word_m.group(1).upper() if prev_word_m else ""
            out.append("(")
            if has_comma and (caller_fn in MULTILINE_DAX_FUNCS or span > 36):
                paren_stack.append(True)
                indent += 1
                _newline(indent)
                i += 1
                while i < n and raw[i].isspace():
                    i += 1
                continue
            paren_stack.append(False)
            i += 1
            continue

        if ch == ",":
            out.append(",")
            if paren_stack and paren_stack[-1]:
                _newline(indent)
                i += 1
                while i < n and raw[i].isspace():
                    i += 1
                continue
            i += 1
            continue

        if ch == ")":
            is_ml = paren_stack.pop() if paren_stack else False
            if is_ml:
                indent = max(0, indent - 1)
                _newline(indent)
            out.append(")")
            i += 1
            continue

        if ch in ("\n", "\r", "\t"):
            if out and out[-1] not in (" ", "\n"):
                out.append(" ")
            i += 1
            continue

        if ch == " " and out and out[-1] in (" ", "\n"):
            i += 1
            continue

        out.append(ch)
        i += 1

    return "".join(out).strip()


def extract_m_steps(m_code: str) -> list[dict[str, str]]:
    """Extract ordered Power Query `let ... in` steps with human-readable operation summaries."""
    if not m_code:
        return []
    steps: list[dict[str, str]] = []
    # Match top-level step assignments inside `let ... in`
    step_re = re.compile(r'^\s*(?:#"([^"]+)"|([A-Za-z_][A-Za-z0-9_]*))\s*=\s*(.+?)\s*,?\s*$', re.MULTILINE)
    fn_re = re.compile(r"\b([A-Z][A-Za-z0-9]*\.[A-Za-z0-9]+)\s*\(")
    for m in step_re.finditer(m_code):
        raw_name = (m.group(1) or m.group(2) or "").strip()
        if raw_name.lower() in ("let", "in", "section", "shared"):
            continue
        rhs = m.group(3)
        fn_match = fn_re.search(rhs)
        op = fn_match.group(1) if fn_match else ("Expression" if not rhs.startswith("{") else "List")
        steps.append({"name": raw_name, "op": op})
    return steps[:24]


PORTAL_CSS = r"""
:root {
  --bg: #f5f7fb;
  --surface: #ffffff;
  --surface-alt: #eef3f9;
  --fg: #0f172a;
  --fg-muted: #526077;
  --border: #dce3ee;
  --accent: #0b63ce;
  --accent-soft: #e7f0fd;
  --fact: #0b63ce;
  --fact-soft: #e8f1fd;
  --dim: #0f766e;
  --dim-soft: #e6f6f4;
  --ok: #15803d;
  --ok-bg: #dcfce7;
  --warn: #b45309;
  --warn-bg: #fef3c7;
  --bad: #b91c1c;
  --bad-bg: #fee2e2;
  --code-bg: #f8fafc;
  --code-fg: #1e293b;
  --code-border: #dce4f0;
  --code-accent-bar: #93c5fd;
  --tok-kw: #0550ae;
  --tok-fn: #6d28d9;
  --tok-str: #116329;
  --tok-cmt: #64748b;
  --on-accent: #fff;
  --shadow: 0 2px 10px rgba(15, 23, 42, 0.05);
  --radius: 12px;
}

[data-theme="dark"] {
  --bg: #0b1120;
  --surface: #111827;
  --surface-alt: #1e293b;
  --fg: #e5e7eb;
  --fg-muted: #94a3b8;
  --border: #283548;
  --accent: #60a5fa;
  --accent-soft: #172554;
  --fact: #60a5fa;
  --fact-soft: #172554;
  --dim: #2dd4bf;
  --dim-soft: #134e4a;
  --ok: #4ade80;
  --ok-bg: #052e16;
  --warn: #fbbf24;
  --warn-bg: #451a03;
  --bad: #f87171;
  --bad-bg: #450a0a;
  --code-bg: #172235;
  --code-fg: #e2e8f0;
  --code-border: #2b3b54;
  --code-accent-bar: #3b82f6;
  --tok-kw: #7dd3fc;
  --tok-fn: #c4b5fd;
  --tok-str: #6ee7b7;
  --tok-cmt: #94a3b8;
  --on-accent: #0b1120;
  --shadow: 0 4px 14px rgba(0, 0, 0, 0.35);
}

* { box-sizing: border-box; }
html { scroll-behavior: smooth; }
body {
  margin: 0;
  font-family: "Segoe UI", Inter, -apple-system, BlinkMacSystemFont, Roboto, sans-serif;
  background: var(--bg);
  color: var(--fg);
  line-height: 1.58;
  font-size: 14px;
}
button, input, select, textarea { font-family: inherit; }
::placeholder { color: var(--fg-muted); opacity: 1; }
@media screen { [data-theme="dark"] { color-scheme: dark; } }
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; }
code, pre {
  font-family: "Cascadia Code", Consolas, "SFMono-Regular", Menlo, monospace;
}

/* Catalog Topbar */
.topbar {
  background: linear-gradient(135deg, #072854 0%, #0b63ce 100%);
  color: #fff;
  padding: 24px 32px 0 32px;
  box-shadow: 0 2px 12px rgba(0,0,0,0.14);
}
.topbar-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  max-width: 1560px;
  margin: 0 auto;
}
.topbar h1 { margin: 0; font-size: 22px; font-weight: 700; letter-spacing: -0.015em; }
.topbar p { margin: 4px 0 0 0; opacity: 0.9; font-size: 13px; }
.top-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  max-width: 1560px;
  margin: 18px auto 0 auto;
}
.top-tab {
  background: rgba(255,255,255,0.12);
  color: #fff;
  border: none;
  padding: 10px 18px;
  border-radius: 10px 10px 0 0;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.15s;
}
.top-tab:hover { background: rgba(255,255,255,0.22); }
.top-tab.active {
  background: var(--bg);
  color: var(--fg);
}
.btn-ghost {
  background: rgba(255,255,255,0.15);
  color: #fff;
  border: 1px solid rgba(255,255,255,0.28);
  border-radius: 8px;
  padding: 6px 12px;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}
.btn-ghost:hover { background: rgba(255,255,255,0.25); text-decoration: none; }
.theme-icon-btn {
  width: 34px;
  height: 34px;
  border-radius: 9px;
  background: rgba(255,255,255,0.14);
  border: 1px solid rgba(255,255,255,0.26);
  color: #fff;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  padding: 0;
  flex-shrink: 0;
}
.theme-icon-btn:hover { background: rgba(255,255,255,0.26); }
.theme-icon-btn.surface-btn {
  background: var(--surface-alt);
  border-color: var(--border);
  color: var(--fg);
  width: 30px;
  height: 30px;
  border-radius: 8px;
}
.theme-icon-btn.surface-btn:hover { border-color: var(--accent); color: var(--accent); background: var(--accent-soft); }
.theme-icon-btn .icon-sun { display: none; }
[data-theme="dark"] .theme-icon-btn .icon-moon { display: none; }
[data-theme="dark"] .theme-icon-btn .icon-sun { display: block; }

.catalog-wrap {
  max-width: 1560px;
  margin: 0 auto;
  padding: 20px 32px 56px 32px;
}
.scope-bar {
  background: var(--surface);
  border-bottom: 1px solid var(--border);
  padding: 9px 32px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px 18px;
  font-size: 12.5px;
}
.scope-bar-left, .scope-bar-right {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px 14px;
}
.scope-bar-label {
  font-weight: 650;
  color: var(--fg-muted);
  font-size: 12px;
}
.scope-link-btn {
  border: 1px solid var(--border);
  background: var(--surface-alt);
  color: var(--fg);
  border-radius: 999px;
  padding: 3px 10px;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.scope-link-btn:hover { border-color: var(--accent); color: var(--accent); }
.scope-link-btn.has-alert { border-color: rgba(185,28,28,0.35); background: var(--bad-bg); color: var(--bad); }
.scope-lineage-note {
  display: none;
  font-size: 12px;
  color: var(--fg-muted);
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: 999px;
  padding: 2px 10px;
}
.scope-lineage-note.is-visible { display: inline-flex; align-items: center; }
.toc-group-label {
  font-size: 10.5px;
  font-weight: 750;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: var(--fg-muted);
  padding: 10px 10px 3px 10px;
  list-style: none;
}
.toc-group-label:first-child { padding-top: 2px; }
.sidebar-filter-count {
  font-size: 11px;
  color: var(--fg-muted);
  margin: -8px 2px 2px 2px;
  display: none;
}
.sidebar-filter-count.is-visible { display: block; }
.overview-status-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 14px;
}
.status-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 11px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--surface);
  color: var(--fg);
  font-size: 12px;
  font-weight: 600;
  text-decoration: none;
}
.status-pill:hover { border-color: var(--accent); color: var(--accent); text-decoration: none; }
.status-pill.is-ok { background: var(--ok-bg); border-color: rgba(21,128,61,0.3); color: var(--ok); }
.status-pill.is-warn { background: var(--warn-bg); border-color: rgba(180,83,9,0.3); color: var(--warn); }
.status-pill.is-bad { background: var(--bad-bg); border-color: rgba(185,28,28,0.35); color: var(--bad); }
.overview-critical-box {
  background: var(--bad-bg);
  border: 1px solid rgba(185,28,28,0.28);
  border-radius: var(--radius);
  padding: 12px 15px;
  margin-bottom: 16px;
  display: flex;
  flex-direction: column;
  gap: 9px;
}
.overview-critical-item {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
  font-size: 12.5px;
}
.finding-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 7px;
  align-items: center;
}
.model-card-title {
  color: var(--fg);
  text-decoration: none;
}
.model-card-title:hover { color: var(--accent); text-decoration: underline; }
.kpi-card.is-link {
  cursor: pointer;
  transition: border-color 0.14s ease, box-shadow 0.14s ease;
  text-align: left;
  width: 100%;
  font-family: inherit;
}
.kpi-card.is-link:hover {
  border-color: var(--accent);
  box-shadow: 0 3px 10px rgba(11,99,206,0.1);
}
.lin-not-found-note {
  display: none;
  margin-bottom: 10px;
  padding: 8px 12px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--surface-alt);
  color: var(--fg-muted);
  font-size: 12.5px;
}
.lin-not-found-note.is-visible { display: block; }
@media print {
  .scope-bar, .finding-actions, .overview-critical-box button { display: none !important; }
}
.tab-pane { display: none; }
.tab-pane.active { display: block; }

/* Model Page Layout */
.doc-shell {
  display: grid;
  grid-template-columns: 256px minmax(0, 1fr);
  min-height: 100vh;
}
.doc-sidebar {
  position: sticky;
  top: 0;
  height: 100vh;
  overflow-y: auto;
  overflow-x: hidden;
  background: var(--surface);
  border-right: 1px solid var(--border);
  padding: 20px 16px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.doc-back {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  font-weight: 600;
  color: var(--accent);
  padding: 7px 11px;
  border-radius: 8px;
  background: var(--accent-soft);
}
.doc-brand h2 {
  font-size: 16.5px;
  margin: 0;
  line-height: 1.3;
  overflow-wrap: anywhere;
  word-break: break-word;
}
.doc-brand .sub {
  font-size: 12px;
  color: var(--fg-muted);
  margin-top: 4px;
  overflow-wrap: anywhere;
  word-break: break-word;
}
.doc-search {
  width: 100%;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface-alt);
  color: var(--fg);
  font-size: 12.5px;
}
.toc-list {
  list-style: none;
  padding: 0;
  margin: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.toc-list a {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 8px 10px;
  border-radius: 8px;
  color: var(--fg);
  font-size: 13px;
  font-weight: 500;
}
.toc-list a:hover, .toc-list a.active {
  background: var(--accent-soft);
  color: var(--accent);
  text-decoration: none;
}
.toc-count {
  font-size: 11px;
  color: var(--fg-muted);
  background: var(--surface-alt);
  padding: 1px 7px;
  border-radius: 999px;
}
.doc-main {
  padding: 28px 32px 68px 32px;
  max-width: 100%;
  min-width: 0;
  overflow-x: hidden;
}

/* Sections & KPIs */
.section {
  margin-bottom: 38px;
  scroll-margin-top: 20px;
}
.section-header {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 16px;
  border-bottom: 1px solid var(--border);
  padding-bottom: 10px;
}
.section-header h2 {
  margin: 0;
  font-size: 19px;
  font-weight: 700;
  letter-spacing: -0.01em;
}
.section-header .hint {
  font-size: 12.5px;
  color: var(--fg-muted);
}

.kpi-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(155px, 1fr));
  gap: 12px;
  margin-bottom: 18px;
}
.kpi-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 15px 17px;
  box-shadow: var(--shadow);
}
.kpi-card .val {
  font-size: 25px;
  font-weight: 750;
  color: var(--accent);
  line-height: 1.15;
}
.kpi-card .lbl {
  font-size: 12px;
  color: var(--fg-muted);
  margin-top: 4px;
  font-weight: 500;
}

.card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 18px 20px;
  box-shadow: var(--shadow);
}

/* Badges */
.badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 9px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 600;
  background: var(--surface-alt);
  color: var(--fg);
  border: 1px solid var(--border);
  white-space: nowrap;
}
.badge-accent { background: var(--accent-soft); color: var(--accent); border-color: transparent; }
.badge-fact { background: var(--fact-soft); color: var(--fact); border-color: transparent; }
.badge-dim { background: var(--dim-soft); color: var(--dim); border-color: transparent; }
.badge-ok { background: var(--ok-bg); color: var(--ok); border-color: transparent; }
.badge-warn { background: var(--warn-bg); color: var(--warn); border-color: transparent; }
.badge-bad { background: var(--bad-bg); color: var(--bad); border-color: transparent; }

/* Findings */
.finding-list { display: grid; gap: 8px; }
.finding {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 11px 15px;
  border-radius: 10px;
  border: 1px solid var(--border);
  background: var(--surface);
}
.finding.bad { border-left: 4px solid var(--bad); background: var(--bad-bg); }
.finding.warn { border-left: 4px solid var(--warn); background: var(--warn-bg); }
.finding.ok { border-left: 4px solid var(--ok); background: var(--ok-bg); }
.finding.info { border-left: 4px solid var(--fg-muted); background: var(--surface-alt); }
.finding strong { display: block; font-size: 13.5px; }
.finding span { font-size: 12.5px; color: var(--fg-muted); }
.size-summary-banner {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 16px;
  margin-bottom: 14px;
  border-radius: 10px;
  border: 1px solid var(--border);
  background: var(--surface-alt);
  font-size: 12.5px;
}
.size-summary-banner.is-muted {
  color: var(--fg-muted);
  background: var(--surface);
}
.refresh-kpi-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
  gap: 12px;
  margin-bottom: 14px;
}
.refresh-kpi-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 12px 15px;
  box-shadow: var(--shadow);
}
.refresh-kpi-card .rval { font-size: 18px; font-weight: 750; color: var(--fg); line-height: 1.2; }
.refresh-kpi-card .rval.is-ok { color: var(--ok); }
.refresh-kpi-card .rval.is-bad { color: var(--bad); }
.refresh-kpi-card .rval.is-warn { color: var(--warn); }
.refresh-kpi-card .rval.is-muted { font-size: 13px; font-weight: 600; color: var(--fg-muted); }
.refresh-kpi-card .rlbl { font-size: 11.5px; color: var(--fg-muted); margin-top: 4px; }
.caveat-list {
  margin: 8px 0 0 0;
  padding-left: 18px;
  font-size: 12.5px;
  color: var(--fg-muted);
  display: grid;
  gap: 4px;
}
.is-unavailable {
  color: var(--fg-muted) !important;
  opacity: 0.72;
  border-style: dashed !important;
  cursor: help !important;
}
.is-unavailable:hover {
  border-color: var(--fg-muted) !important;
  color: var(--fg) !important;
}
.is-unavailable:focus-visible,
.cleanup-modal button:focus-visible,
.cleanup-modal input:focus-visible,
.cleanup-modal textarea:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}
.cleanup-modal {
  max-width: 720px;
}
.cleanup-section {
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 12px 14px;
  background: var(--surface);
  margin-bottom: 12px;
}
.cleanup-section-title {
  font-size: 13px;
  font-weight: 700;
  margin: 0 0 8px 0;
  color: var(--fg);
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.cleanup-field-list {
  max-height: 190px;
  overflow-y: auto;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface-alt);
  padding: 6px;
  display: grid;
  gap: 4px;
  margin-top: 8px;
}
.cleanup-field-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 5px 8px;
  border-radius: 6px;
  background: var(--surface);
  font-size: 12px;
  cursor: pointer;
}
.cleanup-field-item label {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  cursor: pointer;
  flex: 1;
  min-width: 0;
  overflow-wrap: anywhere;
}
.cleanup-ram-line {
  margin-top: 8px;
  padding: 7px 10px;
  border-radius: 7px;
  background: var(--warn-bg);
  color: var(--warn);
  font-size: 12px;
  font-weight: 600;
}
.cleanup-choice-group {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(230px, 1fr));
  gap: 10px;
}
.cleanup-choice-card {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface-alt);
  cursor: pointer;
  font-size: 12.5px;
}
.cleanup-choice-card.is-selected {
  border-color: var(--accent);
  background: var(--accent-soft);
}
.cleanup-choice-card.is-danger.is-selected {
  border-color: var(--bad);
  background: var(--bad-bg);
}
.cleanup-delete-confirm {
  margin-top: 10px;
  padding: 10px 12px;
  border: 1px solid var(--bad);
  border-radius: 8px;
  background: var(--bad-bg);
  color: var(--fg);
  font-size: 12px;
  display: flex;
  align-items: flex-start;
  gap: 8px;
}
.cleanup-steps {
  margin: 0;
  padding-left: 18px;
  font-size: 12.5px;
  color: var(--fg-muted);
  display: grid;
  gap: 4px;
}
.cleanup-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}
.pbi-modal-ftr {
  flex-shrink: 0;
  padding: 10px 18px 12px 18px;
  border-top: 1px solid var(--border);
  background: var(--surface);
}
.pbi-modal-hdr .xray-close-btn,
.pbi-modal-close-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 5px 11px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--surface-alt);
  color: var(--fg);
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}
.pbi-modal-hdr .xray-close-btn:hover,
.pbi-modal-close-btn:hover {
  border-color: var(--accent);
  color: var(--accent);
}
#pbiPublishModal button:disabled,
.pbi-modal button:disabled {
  opacity: 0.45 !important;
  cursor: not-allowed !important;
  pointer-events: auto;
  filter: grayscale(0.45);
  background: var(--surface-alt) !important;
  color: var(--fg-muted) !important;
  border-color: var(--border) !important;
  box-shadow: none !important;
}
.pub-anon-note {
  margin-top: 6px;
  padding: 6px 9px;
  border-radius: 7px;
  background: var(--warn-bg);
  color: var(--warn);
  font-size: 11.5px;
  line-height: 1.4;
}
.cleanup-dep-warn {
  margin-top: 10px;
  padding: 10px 12px;
  border: 1px solid var(--bad);
  border-radius: 8px;
  background: var(--bad-bg);
  color: var(--fg);
  font-size: 12px;
  display: none;
  flex-direction: column;
  gap: 8px;
}
.cleanup-dep-warn.is-visible { display: flex; }
.cleanup-status {
  margin-top: 10px;
  padding: 8px 11px;
  border-radius: 8px;
  font-size: 12px;
  border: 1px solid var(--border);
  background: var(--surface-alt);
  display: none;
}
.cleanup-status.is-visible { display: block; }
.cleanup-status.is-ok { background: var(--ok-bg); color: var(--ok); border-color: transparent; }
.cleanup-status.is-warn { background: var(--warn-bg); color: var(--warn); border-color: transparent; }
.cleanup-fallback-wrap {
  margin-top: 10px;
  display: none;
}
.cleanup-fallback-wrap.is-visible { display: block; }
.cleanup-fallback-area {
  width: 100%;
  min-height: 150px;
  font-family: "Cascadia Code", Consolas, monospace;
  font-size: 11.5px;
  padding: 8px 10px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--code-bg);
  color: var(--code-fg);
  resize: vertical;
}
@media print {
  #pbiCleanupModal, .cleanup-modal,
  #pbiHelpBackdrop, .help-drawer,
  .help-top-btn, .info-pop-btn, .info-popover-card, .help-intro-strip { display: none !important; }
}
/* Step D: Built-in Help Drawer, 4 Info Popovers, 2 Intro Strips, 3 Inline Legends */
.help-top-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 6px 12px;
  border-radius: 9px;
  font-size: 12.5px;
  font-weight: 650;
  cursor: pointer;
  border: 1px solid rgba(255,255,255,0.28);
  background: rgba(255,255,255,0.14);
  color: #fff;
  white-space: nowrap;
}
.help-top-btn:hover { background: rgba(255,255,255,0.24); }
.help-top-btn.surface-btn {
  background: var(--surface);
  color: var(--fg);
  border-color: var(--border);
}
.help-top-btn.surface-btn:hover { border-color: var(--accent); color: var(--accent); }
#pbiHelpBackdrop {
  position: fixed;
  inset: 0;
  background: rgba(15, 23, 42, 0.44);
  z-index: 9960;
  display: none;
  justify-content: flex-end;
}
#pbiHelpBackdrop.is-open { display: flex; }
.help-drawer {
  width: min(460px, 100vw);
  height: 100%;
  background: var(--surface);
  color: var(--fg);
  border-left: 1px solid var(--border);
  box-shadow: -12px 0 36px rgba(15, 23, 42, 0.24);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.help-drawer-hdr {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 14px 18px;
  border-bottom: 1px solid var(--border);
  flex-shrink: 0;
}
.help-drawer-hdr h3 { margin: 0; font-size: 16px; }
.help-drawer-body {
  flex: 1 1 auto;
  overflow-y: auto;
  padding: 14px 18px 28px 18px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.help-sec {
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 12px 14px;
  background: var(--surface-alt);
}
.help-sec h4 { margin: 0 0 6px 0; font-size: 13.5px; color: var(--fg); }
.help-sec p { margin: 0 0 8px 0; font-size: 12.5px; color: var(--fg-muted); }
.help-sec ul { margin: 0; padding-left: 18px; font-size: 12.5px; display: grid; gap: 5px; }
.help-guide-link-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 8px;
}
[data-standalone-model="1"] .help-guide-link,
[data-standalone-model="1"] .help-guide-link-row { display: none !important; }
.info-pop-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  border: 1px solid var(--border);
  background: var(--surface-alt);
  color: var(--accent);
  font-size: 11px;
  font-weight: 750;
  font-style: italic;
  font-family: Georgia, serif;
  cursor: pointer;
  padding: 0;
  margin-left: 6px;
  vertical-align: middle;
  flex-shrink: 0;
}
.info-pop-btn:hover, .info-pop-btn:focus-visible {
  border-color: var(--accent);
  background: var(--accent-soft);
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}
.info-popover-card {
  position: fixed;
  z-index: 9970;
  max-width: min(340px, calc(100vw - 24px));
  background: var(--surface);
  color: var(--fg);
  border: 1px solid var(--accent);
  border-radius: 10px;
  padding: 11px 13px;
  box-shadow: 0 12px 28px rgba(15, 23, 42, 0.22);
  font-size: 12.5px;
  line-height: 1.45;
  display: none;
}
.info-popover-card.is-open { display: block; }
.info-popover-card h5 { margin: 0 0 5px 0; font-size: 13px; color: var(--fg); }
.info-popover-card p { margin: 0; color: var(--fg-muted); }
.help-intro-strip {
  margin: 0 0 14px 0;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--accent-soft);
  color: var(--fg);
  font-size: 12.5px;
}
.help-intro-strip > summary {
  padding: 9px 14px;
  font-weight: 650;
  cursor: pointer;
  list-style: none;
  display: flex;
  align-items: center;
  gap: 7px;
}
.help-intro-strip > summary::-webkit-details-marker { display: none; }
.help-intro-strip[open] > summary .acc-chev { transform: rotate(90deg); }
.help-intro-body {
  padding: 0 14px 11px 14px;
  color: var(--fg-muted);
  line-height: 1.5;
}
.inline-legend-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px 14px;
  padding: 7px 12px;
  margin: 0 0 10px 0;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface-alt);
  font-size: 11.5px;
  color: var(--fg-muted);
}
.inline-legend-title { font-weight: 700; color: var(--fg); }
.inline-legend-item { display: inline-flex; align-items: center; gap: 5px; }
.inline-legend-item b { font-weight: 600; color: var(--fg); }
.legend-dot { width: 10px; height: 10px; border-radius: 3px; display: inline-block; flex-shrink: 0; }
.legend-dot.is-fact { background: #0b63ce; }
.legend-dot.is-dim { background: #0f766e; }
.legend-dot.is-single { width: 18px; height: 2.5px; border-radius: 2px; background: #0b63ce; }
.legend-dot.is-bidi { width: 18px; height: 2.5px; border-radius: 2px; background: #d97706; }
.legend-dot.is-inactive { width: 18px; height: 0; border-radius: 0; border-top: 2.5px dashed #0b63ce; background: transparent; }
.legend-dot.is-focus { background: #0b63ce; }
.legend-dot.is-upstream { background: #0f766e; }
.legend-dot.is-downstream { background: #7c3aed; }
.legend-dot.is-ok { background: var(--ok); }
.legend-dot.is-bad { background: var(--bad); }
.legend-dot.is-warn { background: var(--warn); }

/* Filter Bar & Cards */
.filter-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-bottom: 18px;
  background: var(--surface);
  padding: 10px 14px;
  border-radius: var(--radius);
  border: 1px solid var(--border);
  box-shadow: var(--shadow);
}
.filter-bar input[type="search"] {
  flex: 1 1 200px;
  min-width: 160px;
  padding: 7px 11px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface-alt);
  color: var(--fg);
  font-size: 13px;
}
.chip-btn {
  border: 1px solid var(--border);
  background: var(--surface-alt);
  color: var(--fg);
  padding: 5px 10px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}
#tab-health .filter-bar {
  gap: 6px;
}
#tab-health .filter-bar input[type="search"] {
  flex: 1 1 160px;
  min-width: 140px;
}
#tab-health .chip-btn {
  padding: 5px 9px;
  font-size: 11.5px;
}
.chip-btn.active, .chip-btn:hover {
  background: var(--accent);
  color: var(--on-accent);
  border-color: var(--accent);
}
.model-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(350px, 1fr));
  gap: 16px;
}
.model-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 18px;
  box-shadow: var(--shadow);
  display: flex;
  flex-direction: column;
  gap: 10px;
  transition: transform 0.12s ease, border-color 0.12s ease;
}
.model-card:hover {
  transform: translateY(-2px);
  border-color: var(--accent);
}
.model-card h3 { margin: 0; font-size: 16px; }
.model-meta { display: flex; flex-wrap: wrap; gap: 6px; }
.model-stats {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 6px;
  padding-top: 8px;
  border-top: 1px solid var(--border);
  font-size: 12px;
  color: var(--fg-muted);
}
.model-stats b { color: var(--fg); font-size: 14px; display: block; }
.card-eyebrow {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 10.5px;
  font-weight: 750;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: var(--fg-muted);
}
.eyebrow-type {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--accent);
  background: var(--accent-soft);
  padding: 2px 8px;
  border-radius: 6px;
}
.card-footer-meta {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 11.5px;
  color: var(--fg-muted);
  padding-top: 6px;
}
.app-switcher {
  display: inline-flex;
  background: rgba(255,255,255,0.12);
  padding: 4px;
  border-radius: 11px;
  border: 1px solid rgba(255,255,255,0.24);
  gap: 4px;
  align-items: center;
}
.app-switcher a, .app-switcher span {
  padding: 6px 12px;
  border-radius: 8px;
  font-size: 12.5px;
  font-weight: 650;
  text-decoration: none;
  color: #fff;
}
.app-switcher .active-seg {
  background: #fff;
  color: #072854;
  font-weight: 700;
}
.view-toggle {
  display: inline-flex;
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: 9px;
  padding: 3px;
  gap: 2px;
}
.view-btn {
  border: none;
  background: transparent;
  color: var(--fg-muted);
  padding: 5px 11px;
  border-radius: 6px;
  font-size: 12px;
  font-weight: 650;
  cursor: pointer;
}
.view-btn.active {
  background: var(--surface);
  color: var(--accent);
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.08);
}
.usage-scope-note {
  display: none;
  align-items: flex-start;
  gap: 9px;
  margin: -4px 0 14px 0;
  padding: 9px 13px;
  border-radius: 8px;
  border: 1px solid var(--border);
  border-left: 3px solid var(--warn);
  background: var(--surface-alt);
  color: var(--fg-muted);
  font-size: 12px;
  line-height: 1.5;
}
.usage-scope-note.is-visible {
  display: flex;
}
.usage-scope-note svg {
  flex-shrink: 0;
  margin-top: 2px;
  color: var(--warn);
}
.usage-scope-note b {
  color: var(--fg);
  font-weight: 650;
}
.sort-select {
  padding: 6px 10px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--surface-alt);
  color: var(--fg);
  font-size: 12px;
  font-weight: 600;
}
.ws-group-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  margin-bottom: 16px;
  overflow: hidden;
  box-shadow: var(--shadow);
}
.ws-group-card > summary {
  padding: 13px 18px;
  cursor: pointer;
  background: var(--surface-alt);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  font-weight: 700;
  font-size: 14px;
  list-style: none;
}
.ws-group-card > summary::-webkit-details-marker { display: none; }
.ws-group-body { padding: 14px 16px; }
th.sortable-th { cursor: pointer; user-select: none; }
th.sortable-th:hover { color: var(--accent); }

/* Tables */
.table-scroll {
  width: 100%;
  overflow-x: auto;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface);
}
.sticky-table-scroll {
  max-height: 460px;
  overflow-y: auto;
}
.table-scroll.sticky-table-scroll { overflow-x: auto; }
.sticky-table-scroll table.data-table thead th {
  position: sticky;
  top: 0;
  z-index: 3;
  box-shadow: 0 1px 0 var(--border);
}
table.data-table {
  width: 100%;
  table-layout: auto;
  border-collapse: collapse;
  font-size: 12.5px;
}
table.data-table th {
  text-align: left;
  padding: 9px 10px;
  background: var(--surface-alt);
  color: var(--fg);
  font-weight: 650;
  border-bottom: 1px solid var(--border);
  line-height: 1.25;
}
table.data-table td {
  padding: 8px 10px;
  border-bottom: 1px solid var(--border);
  vertical-align: top;
  overflow-wrap: anywhere;
  word-break: break-word;
}
table.data-table td code,
table.data-table td b,
table.data-table td a {
  overflow-wrap: anywhere;
  word-break: break-word;
}
table.data-table td .badge {
  white-space: nowrap;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
}
.inspector-cell-actions {
  display: flex;
  justify-content: flex-end;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
table.data-table tr:last-child td { border-bottom: none; }
table.data-table tr:hover td { background: rgba(11, 99, 206, 0.03); }
table.data-table th.col-size,
table.data-table td.col-size,
table.data-table td.col-share,
table.data-table th.col-num,
table.data-table td.col-num,
table.data-table td.col-mode {
  white-space: nowrap;
}
table.data-table th.col-size,
table.data-table td.col-size,
table.data-table th.col-share,
table.data-table td.col-share,
table.data-table th.col-num,
table.data-table td.col-num {
  text-align: right;
}
table.data-table th.col-share {
  white-space: normal;
  min-width: 64px;
}
table.data-table td.col-table,
table.data-table td.col-table a,
table.data-table td.col-table b {
  overflow-wrap: break-word;
  word-break: normal;
}
table.data-table td.col-table {
  min-width: 118px;
}
/* Eleven columns must fit a 1280px window: the text columns keep a readable
   minimum width, and only words longer than that minimum may break. */
table.tables-summary-table { font-size: 12px; }
table.tables-summary-table th,
table.tables-summary-table td {
  padding: 7px 6px;
}
table.tables-summary-table th.col-num { white-space: normal; }
table.tables-summary-table th.col-share { min-width: 62px; }
table.tables-summary-table td.col-table,
table.tables-summary-table td.col-table a,
table.tables-summary-table td.col-table b,
table.tables-summary-table td.col-endpoint,
table.tables-summary-table td.col-desc {
  overflow-wrap: anywhere;
  word-break: normal;
}
table.tables-summary-table td.col-table { min-width: 112px; }
table.tables-summary-table td.col-connector { min-width: 78px; }
table.tables-summary-table td.col-endpoint { min-width: 128px; }
table.tables-summary-table td.col-desc { min-width: 145px; }

/* Visual Power Query Pipeline Ribbon */
.pq-pipeline {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  padding: 10px 12px;
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: 9px;
  margin: 10px 0;
}
.pq-step {
  display: inline-flex;
  flex-direction: column;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 7px;
  padding: 4px 9px;
  font-size: 11.5px;
  line-height: 1.25;
}
.pq-step b { color: var(--fg); font-weight: 650; }
.pq-step small { color: var(--fg-muted); font-size: 10px; font-family: "Cascadia Code", Consolas, monospace; }
.pq-arrow { color: var(--fg-muted); font-size: 12px; font-weight: 700; }

details.m-script-toggle {
  margin-top: 8px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface);
  overflow: hidden;
}
details.m-script-toggle > summary {
  padding: 8px 12px;
  cursor: pointer;
  font-size: 12px;
  font-weight: 600;
  color: var(--accent);
  background: var(--surface-alt);
}

/* Structured DAX Measure Cards */
.dax-table-group {
  margin-bottom: 20px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  overflow: hidden;
  box-shadow: var(--shadow);
}
.dax-table-group > summary {
  padding: 13px 18px;
  cursor: pointer;
  font-weight: 700;
  font-size: 14.5px;
  background: var(--surface-alt);
  display: flex;
  align-items: center;
  justify-content: space-between;
  list-style: none;
}
.dax-table-group > summary::-webkit-details-marker { display: none; }
.dax-folder {
  padding: 16px 18px;
  border-top: 1px solid var(--border);
}
.dax-folder-title {
  font-size: 12px;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: var(--fg-muted);
  margin: 0 0 10px 0;
}
.dax-tier-label {
  font-size: 12.5px;
  font-weight: 650;
  color: var(--accent);
  margin: 12px 0 8px 0;
}
.measure-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(420px, 1fr));
  gap: 12px;
}
.measure-card {
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 13px 15px;
  background: var(--surface);
  scroll-margin-top: 24px;
  display: flex;
  flex-direction: column;
}
.measure-card:target {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
}
.measure-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 4px;
}
.measure-name { font-weight: 700; font-size: 14px; color: var(--fg); }
.measure-desc { font-size: 12.5px; color: var(--fg-muted); margin: 2px 0 8px 0; }
.code-block {
  position: relative;
  background: var(--code-bg);
  color: var(--code-fg);
  border: 1px solid var(--code-border);
  border-left: 3px solid var(--code-accent-bar);
  border-radius: 8px;
  padding: 11px 86px 11px 14px;
  overflow-x: hidden;
  font-size: 12.5px;
  line-height: 1.56;
  margin: 4px 0;
}
.code-block pre { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; word-break: break-word; }
.copy-btn {
  position: absolute;
  top: 7px;
  right: 8px;
  background: var(--surface);
  color: var(--fg-muted);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 2px 8px;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}
.copy-btn:hover { background: var(--accent-soft); border-color: var(--accent); color: var(--accent); }
.kw { color: var(--tok-kw); font-weight: 650; }
.fn { color: var(--tok-fn); font-weight: 550; }
.str { color: var(--tok-str); }
.cmt { color: var(--tok-cmt); font-style: italic; }

.dep-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-top: 8px;
  font-size: 11.5px;
  color: var(--fg-muted);
}
.dep-chip {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: 6px;
  background: var(--surface-alt);
  border: 1px solid var(--border);
  color: var(--fg);
  font-family: "Cascadia Code", Consolas, monospace;
  font-size: 11px;
}
.dep-chip:hover { border-color: var(--accent); color: var(--accent); text-decoration: none; }

/* Expandable Table Blueprints */
details.table-blueprint {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  margin-bottom: 10px;
  overflow: hidden;
  box-shadow: var(--shadow);
}
details.table-blueprint > summary {
  padding: 12px 16px;
  cursor: pointer;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-weight: 650;
  background: var(--surface);
}
details.table-blueprint[open] > summary {
  background: var(--surface-alt);
  border-bottom: 1px solid var(--border);
}
.blueprint-body { padding: 14px 16px; }

/* 3-Panel Interactive Live Lineage Explorer */
.lineage-app {
  display: grid;
  grid-template-columns: 220px minmax(0, 1fr) 310px;
  height: 610px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  box-shadow: var(--shadow);
  overflow: hidden;
}
.lineage-app.is-fullscreen {
  position: fixed;
  inset: 0;
  z-index: 9400; /* below the X-Ray drawer (9500) */
  height: 100vh;
  border-radius: 0;
}
body.lin-fullscreen-lock { overflow: hidden; }
.lin-left {
  border-right: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  background: var(--surface-alt);
}
.lin-left-top {
  padding: 10px;
  border-bottom: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.lin-left-top input {
  width: 100%;
  padding: 7px 10px;
  border: 1px solid var(--border);
  border-radius: 7px;
  background: var(--surface);
  color: var(--fg);
  font-size: 12px;
}
.lin-layer-pills { display: flex; flex-wrap: wrap; gap: 4px; }
.lin-pill {
  border: 1px solid var(--border);
  background: var(--surface);
  color: var(--fg-muted);
  border-radius: 999px;
  padding: 2px 8px;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}
.lin-pill.active { background: var(--accent); color: var(--on-accent); border-color: var(--accent); }
.lin-nav-list {
  flex: 1 1 auto;
  overflow-y: auto;
  overflow-x: hidden;
  padding: 6px;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.lin-nav-item {
  text-align: left;
  border: 1px solid transparent;
  background: transparent;
  color: var(--fg);
  padding: 7px 9px;
  border-radius: 8px;
  cursor: pointer;
  font-size: 12px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  overflow-wrap: anywhere;
  word-break: break-word;
}
.lin-nav-item:hover { background: var(--surface); border-color: var(--border); }
.lin-nav-item.active {
  background: var(--accent-soft);
  border-color: var(--accent);
  color: var(--accent);
  font-weight: 600;
}
.lin-nav-item small { color: var(--fg-muted); font-size: 10.5px; overflow-wrap: anywhere; word-break: break-word; }

.lin-center {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  background: var(--bg);
}
.lin-toolbar {
  padding: 8px 14px;
  border-bottom: 1px solid var(--border);
  background: var(--surface);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  flex-wrap: wrap;
}
.lin-toolbar-actions { display: flex; gap: 6px; align-items: center; }
.lin-btn {
  border: 1px solid var(--border);
  background: var(--surface-alt);
  color: var(--fg);
  border-radius: 6px;
  padding: 4px 9px;
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
}
.lin-btn.active, .lin-btn:hover { border-color: var(--accent); color: var(--accent); }
.lin-canvas-scroll { position: relative; flex: 1 1 auto; overflow-y: auto; overflow-x: hidden; padding: 12px; }
.lin-columns {
  position: relative;
  display: grid;
  grid-auto-flow: column;
  grid-auto-columns: minmax(0, 1fr);
  gap: 12px;
  width: 100%;
  min-width: 0;
  z-index: 2;
}
.lin-columns.is-vertical {
  display: flex;
  flex-direction: column;
  gap: 22px;
}
.lin-columns.is-dense-cols {
  gap: 8px;
}
.lin-columns.is-dense-cols .lin-node {
  padding: 5px 7px;
  font-size: 11px;
}
.lin-columns.is-dense-cols .lin-col-hdr {
  font-size: 9.5px;
}
.lin-col { display: flex; flex-direction: column; gap: 7px; min-width: 0; }
.lin-columns.is-vertical .lin-col {
  flex-direction: row;
  flex-wrap: wrap;
  align-items: stretch;
  gap: 8px;
  background: rgba(148, 163, 184, 0.05);
  border: 1px dashed var(--border);
  border-radius: 10px;
  padding: 10px 12px;
}
.lin-col-hdr {
  font-size: 10.5px;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  color: var(--fg-muted);
  padding-bottom: 5px;
  border-bottom: 2px solid var(--border);
  margin-bottom: 3px;
  overflow-wrap: anywhere;
  word-break: break-word;
}
.lin-columns.is-vertical .lin-col-hdr {
  flex: 0 0 100%;
  margin-bottom: 4px;
}
.lin-columns.is-vertical .lin-node {
  flex: 0 1 215px;
}
.lin-scope-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border-radius: 6px;
  font-size: 10px;
  font-weight: 750;
  letter-spacing: 0.05em;
  text-transform: uppercase;
  background: var(--accent-soft);
  color: var(--accent);
}
.lin-filter-select {
  padding: 4px 8px;
  border-radius: 6px;
  border: 1px solid var(--border);
  background: var(--surface-alt);
  color: var(--fg);
  font-size: 11.5px;
  font-weight: 600;
  max-width: 190px;
}
.publish-top-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 13px;
  border-radius: 8px;
  font-size: 12.5px;
  font-weight: 700;
  cursor: pointer;
  border: 1px solid var(--accent);
  background: var(--accent);
  color: var(--on-accent);
  transition: filter 0.12s ease, transform 0.1s ease;
}
.publish-top-btn:hover { filter: brightness(1.08); }
.topbar .publish-top-btn {
  background: #ffffff;
  color: #072854;
  border-color: #ffffff;
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.16);
}
[data-standalone-model="1"] .doc-sidebar .doc-back,
[data-standalone-model="1"] .doc-topbar .model-switcher-select,
[data-standalone-model="1"] .doc-crumbs a[href*="index.html"],
[data-standalone-model="1"] .doc-crumbs .crumb-sep:first-of-type {
  display: none !important;
}
.lin-node {
  background: var(--surface);
  border: 1.5px solid var(--border);
  border-radius: 8px;
  padding: 7px 9px;
  cursor: pointer;
  box-shadow: 0 1px 3px rgba(15,23,42,0.05);
  transition: transform 0.1s, border-color 0.12s, opacity 0.15s;
  font-size: 11.5px;
  min-width: 0;
  overflow-wrap: anywhere;
  word-break: break-word;
}
.lin-node:hover { border-color: var(--accent); transform: translateY(-1px); }
.lin-node .n-title { font-weight: 650; overflow-wrap: anywhere; word-break: break-word; line-height: 1.25; }
.lin-node .n-sub { font-size: 10.5px; color: var(--fg-muted); margin-top: 2px; overflow-wrap: anywhere; word-break: break-word; }
.lin-node.is-focus {
  border-color: var(--accent);
  background: var(--accent-soft);
  box-shadow: 0 0 0 3px rgba(11, 99, 206, 0.18);
}
.lin-node.is-upstream { border-left: 4px solid #0f766e; }
.lin-node.is-downstream { border-left: 4px solid #7c3aed; }
.lin-node.is-muted { opacity: 0.22; }
svg.lin-svg { position: absolute; top: 0; left: 0; pointer-events: none; z-index: 1; }

.lin-right {
  border-left: 1px solid var(--border);
  padding: 14px 16px;
  overflow-y: auto;
  overflow-x: hidden;
  min-width: 0;
  overflow-wrap: anywhere;
  word-break: break-word;
  background: var(--surface);
  display: flex;
  flex-direction: column;
  gap: 10px;
  font-size: 12.5px;
}
.lin-right h4 { margin: 0; font-size: 14.5px; word-break: break-word; }
.lin-kv { font-size: 12px; color: var(--fg-muted); }
.lin-list { display: flex; flex-wrap: wrap; gap: 5px; }

/* Interactive Mermaid Relationship Shell (@jakubpokusa PR #10) */
.mermaid-shell {
  margin: 8px 0;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface);
  overflow: hidden;
  box-shadow: var(--shadow);
}
.mermaid-shell.is-fallback-fullscreen {
  position: fixed;
  inset: 0;
  z-index: 9999;
  border-radius: 0;
  display: flex;
  flex-direction: column;
}
body.mermaid-fallback-fullscreen { overflow: hidden; }
.mermaid-toolbar {
  position: sticky;
  top: 0;
  z-index: 2;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  padding: 8px 12px;
  border-bottom: 1px solid var(--border);
  background: var(--surface-alt);
  color: var(--fg-muted);
  font-size: 12px;
}
.mermaid-toolbar .mermaid-hint { margin-right: auto; }
.mermaid-toolbar button {
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--surface);
  color: var(--fg);
  padding: 4px 9px;
  font-size: 12px;
  cursor: pointer;
}
.mermaid-toolbar button:hover { border-color: var(--accent); color: var(--accent); }
.mermaid-viewport {
  width: 100%;
  max-height: 62vh;
  overflow: hidden;
  padding: 16px;
  cursor: grab;
}
.mermaid-viewport.is-panning { cursor: grabbing; user-select: none; }
.mermaid-viewport pre.mermaid { margin: 0; background: transparent; border: 0; padding: 0; }
.mermaid-viewport svg { display: block; max-width: none !important; height: auto !important; }
svg.mermaid-interactive .node,
svg.mermaid-interactive .edgePath,
svg.mermaid-interactive .edgeLabel,
svg.mermaid-interactive .flowchart-link {
  cursor: pointer;
  transition: opacity 0.15s ease;
}
svg.mermaid-interactive.is-dimmed .node,
svg.mermaid-interactive.is-dimmed .edgePath,
svg.mermaid-interactive.is-dimmed .edgeLabel,
svg.mermaid-interactive.is-dimmed .flowchart-link { opacity: 0.18; }
svg.mermaid-interactive.is-dimmed .node.is-related,
svg.mermaid-interactive.is-dimmed .node.is-selected,
svg.mermaid-interactive.is-dimmed .edgePath.is-related,
svg.mermaid-interactive.is-dimmed .edgePath.is-selected,
svg.mermaid-interactive.is-dimmed .edgeLabel.is-related,
svg.mermaid-interactive.is-dimmed .edgeLabel.is-selected,
svg.mermaid-interactive.is-dimmed .flowchart-link.is-related,
svg.mermaid-interactive.is-dimmed .flowchart-link.is-selected { opacity: 1; }
svg.mermaid-interactive .node.is-selected rect { stroke: var(--accent) !important; stroke-width: 3px !important; }

@media screen and (max-width: 1100px) {
  .doc-shell { grid-template-columns: 1fr; }
  .doc-sidebar { position: relative; height: auto; border-right: none; border-bottom: 1px solid var(--border); }
  .lineage-app { grid-template-columns: 1fr; height: auto; }
  .measure-grid { grid-template-columns: 1fr; }
}
"""


INTERACTIVE_MERMAID_JS = r"""
(function () {
    function ready(fn) {
        if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", fn);
        else fn();
    }
    function decodeHtml(value) {
        var txt = document.createElement("textarea");
        txt.innerHTML = value || "";
        return txt.value;
    }
    function norm(value) {
        return decodeHtml(value || "").replace(/\s+/g, " ").replace(/^['"]|['"]$/g, "").trim();
    }
    function parseMermaidSource(source) {
        var nodes = new Map();
        var edges = [];
        String(source || "").split(/\r?\n/).forEach(function (raw) {
            var line = raw.replace(/%%.*$/, "").trim();
            if (!line || /^(graph|flowchart|classDef|class\s|style\s|linkStyle\s|subgraph\b|end\b)/i.test(line)) return;
            var edgeMatch = line.match(/^([A-Za-z0-9_]+)\s*(?:-->|---|-\.->|==>|--x|--o|<-->|<--|--)\s*(?:\|\s*["']?([^|"']*?)["']?\s*\|\s*)?([A-Za-z0-9_]+)/);
            if (edgeMatch) {
                var from = edgeMatch[1], label = norm(edgeMatch[2] || ""), to = edgeMatch[3];
                if (!nodes.has(from)) nodes.set(from, { id: from, label: from });
                if (!nodes.has(to)) nodes.set(to, { id: to, label: to });
                edges.push({ key: from + "->" + to + "#" + edges.length, index: edges.length, from: from, to: to, label: label });
                return;
            }
            var nodeMatch = line.match(/^([A-Za-z0-9_]+)\s*\[\s*["']?([^\]"']+?)["']?\s*\]/);
            if (nodeMatch) {
                nodes.set(nodeMatch[1], { id: nodeMatch[1], label: norm(nodeMatch[2] || nodeMatch[1]) });
            }
        });
        return { nodes: Array.from(nodes.values()), edges: edges };
    }
    function prepareShells() {
        var pres = Array.from(document.querySelectorAll("pre.mermaid"));
        pres.forEach(function (pre, index) {
            if (pre.closest(".mermaid-shell")) return;
            pre.dataset.mermaidSource = pre.textContent || pre.innerText || "";
            var shell = document.createElement("div");
            shell.className = "mermaid-shell";
            var toolbar = document.createElement("div");
            toolbar.className = "mermaid-toolbar";
            toolbar.innerHTML = '<span class="mermaid-hint">Hover to preview relationships. Click a table to pin connected paths; drag canvas to pan.</span>' +
                '<button type="button" data-action="zoom-out" title="Zoom out">-</button>' +
                '<button type="button" data-action="zoom-reset" title="Fit to width">Fit</button>' +
                '<button type="button" data-action="zoom-in" title="Zoom in">+</button>' +
                '<button type="button" data-action="fullscreen" title="Toggle fullscreen">Fullscreen</button>' +
                '<button type="button" data-action="clear" title="Clear pinned tables">Reset highlight</button>';
            var viewport = document.createElement("div");
            viewport.className = "mermaid-viewport";
            viewport.dataset.diagramIndex = String(index);
            pre.parentNode.insertBefore(shell, pre);
            shell.appendChild(toolbar);
            shell.appendChild(viewport);
            viewport.appendChild(pre);
        });
        return pres;
    }
    function findNodeElement(svg, node) {
        var candidates = Array.from(svg.querySelectorAll("g.node, g[class*='node']"));
        var match = candidates.find(function (el) {
            var id = el.id || "";
            return id.indexOf("flowchart-" + node.id + "-") !== -1 || id === node.id;
        });
        if (match) return match;
        var expected = norm(node.label || node.id);
        return candidates.find(function (el) { return norm(el.textContent).indexOf(expected) !== -1; }) || null;
    }
    function findEdgeElements(svg, edge) {
        var fromClass = "LS-" + edge.from, toClass = "LE-" + edge.to;
        var edgeCandidates = Array.from(svg.querySelectorAll("g.edgePath, .edgePath, path.flowchart-link, .flowchart-link"));
        var labelCandidates = Array.from(svg.querySelectorAll("g.edgeLabel"));
        var paths = edgeCandidates.filter(function (el) { return el.classList && el.classList.contains(fromClass) && el.classList.contains(toClass); });
        var labels = labelCandidates.filter(function (el) { return el.classList && el.classList.contains(fromClass) && el.classList.contains(toClass); });
        if (!paths.length) {
            paths = edgeCandidates.filter(function (el) {
                var id = el.id || "", cls = el.getAttribute("class") || "";
                return (id.indexOf(edge.from) !== -1 && id.indexOf(edge.to) !== -1) || (cls.indexOf(edge.from) !== -1 && cls.indexOf(edge.to) !== -1);
            });
        }
        if (!labels.length && typeof edge.index === "number" && labelCandidates[edge.index]) labels = [labelCandidates[edge.index]];
        return {
            paths: Array.from(new Set(paths.map(function (el) { return el.closest("g.edgePath") || el; }))),
            labels: Array.from(new Set(labels))
        };
    }
    function setBaseSvgSize(svg, viewport) {
        var vb = (svg.getAttribute("viewBox") || "").split(/\s+/).map(Number);
        var baseWidth = vb.length === 4 && vb[2] ? vb[2] : (svg.getBoundingClientRect().width || 900);
        svg.dataset.baseWidth = String(baseWidth);
        var avail = Math.max(260, viewport.clientWidth - 36);
        var fit = Math.max(0.15, Math.min(1.0, avail / baseWidth));
        svg.dataset.zoom = String(fit);
        svg.style.width = Math.max(220, Math.floor(baseWidth * fit)) + "px";
    }
    function applyZoom(svg, factor) {
        var baseWidth = Number(svg.dataset.baseWidth || 900);
        var zoom = Math.max(0.35, Math.min(3.0, Number(svg.dataset.zoom || "1") * factor));
        svg.dataset.zoom = String(zoom);
        svg.style.width = Math.max(260, baseWidth * zoom) + "px";
    }
    function enablePanning(viewport) {
        var dragging = false, sx = 0, sy = 0, sl = 0, st = 0;
        viewport.addEventListener("mousedown", function (e) {
            if (e.button !== 0 || (e.target.closest && e.target.closest(".node, .edgePath, .edgeLabel, button"))) return;
            dragging = true; sx = e.pageX; sy = e.pageY; sl = viewport.scrollLeft; st = viewport.scrollTop;
            viewport.classList.add("is-panning"); e.preventDefault();
        });
        window.addEventListener("mousemove", function (e) {
            if (!dragging) return;
            viewport.scrollLeft = sl - (e.pageX - sx);
            viewport.scrollTop = st - (e.pageY - sy);
        });
        window.addEventListener("mouseup", function () { dragging = false; viewport.classList.remove("is-panning"); });
    }
    function setupDiagram(shell) {
        if (!shell || shell.dataset.ready === "1") return;
        var pre = shell.querySelector("pre.mermaid"), viewport = shell.querySelector(".mermaid-viewport"), toolbar = shell.querySelector(".mermaid-toolbar"), svg = shell.querySelector("svg");
        if (!pre || !viewport || !toolbar || !svg) return;
        shell.dataset.ready = "1";
        svg.classList.add("mermaid-interactive");
        setBaseSvgSize(svg, viewport);
        enablePanning(viewport);
        var graph = parseMermaidSource(pre.dataset.mermaidSource || "");
        var nodeById = new Map(), edgeByKey = new Map(), selectedNodes = new Set(), selectedEdges = new Set(), hoverNode = null, hoverEdge = null;
        graph.nodes.forEach(function (n) {
            var el = findNodeElement(svg, n);
            if (!el) return;
            n.el = el; nodeById.set(n.id, n);
        });
        graph.edges.forEach(function (e) {
            e.elements = findEdgeElements(svg, e);
            edgeByKey.set(e.key, e);
        });
        function updateView() {
            svg.querySelectorAll(".is-selected, .is-related").forEach(function (el) { el.classList.remove("is-selected", "is-related"); });
            var aNodes = new Set(Array.from(selectedNodes)), aEdges = new Set(Array.from(selectedEdges));
            if (hoverNode) aNodes.add(hoverNode);
            if (hoverEdge) aEdges.add(hoverEdge);
            aNodes.forEach(function (nid) {
                graph.edges.forEach(function (e) { if (e.from === nid || e.to === nid) aEdges.add(e.key); });
            });
            var relNodes = new Set(Array.from(aNodes));
            aEdges.forEach(function (ek) {
                var e = edgeByKey.get(ek);
                if (e) { relNodes.add(e.from); relNodes.add(e.to); }
            });
            var hasActive = aNodes.size > 0 || aEdges.size > 0;
            svg.classList.toggle("is-dimmed", hasActive);
            relNodes.forEach(function (nid) {
                var n = nodeById.get(nid);
                if (n && n.el) n.el.classList.add(aNodes.has(nid) ? "is-selected" : "is-related");
            });
            aEdges.forEach(function (ek) {
                var e = edgeByKey.get(ek);
                if (e) e.elements.paths.concat(e.elements.labels).forEach(function (el) { el.classList.add(selectedEdges.has(ek) ? "is-selected" : "is-related"); });
            });
        }
        nodeById.forEach(function (n) {
            n.el.addEventListener("mouseenter", function () { hoverNode = n.id; updateView(); });
            n.el.addEventListener("mouseleave", function () { hoverNode = null; updateView(); });
            n.el.addEventListener("click", function (ev) {
                ev.preventDefault(); ev.stopPropagation();
                if (selectedNodes.has(n.id)) selectedNodes.delete(n.id); else selectedNodes.add(n.id);
                updateView();
            });
        });
        toolbar.addEventListener("click", function (ev) {
            var btn = ev.target.closest("button[data-action]");
            if (!btn) return;
            var act = btn.dataset.action;
            if (act === "zoom-in") applyZoom(svg, 1.2);
            if (act === "zoom-out") applyZoom(svg, 1 / 1.2);
            if (act === "zoom-reset") setBaseSvgSize(svg, viewport);
            if (act === "fullscreen") {
                shell.classList.toggle("is-fallback-fullscreen");
                document.body.classList.toggle("mermaid-fallback-fullscreen", shell.classList.contains("is-fallback-fullscreen"));
                setBaseSvgSize(svg, viewport);
            }
            if (act === "clear") { selectedNodes.clear(); selectedEdges.clear(); hoverNode = null; hoverEdge = null; updateView(); }
        });
    }
    ready(function () {
        if (typeof mermaid === "undefined") return;
        var nodes = prepareShells();
        if (!nodes.length) return;
        mermaid.initialize({ startOnLoad: false, theme: "neutral", securityLevel: "strict", flowchart: { useMaxWidth: false, htmlLabels: true, curve: "basis" } });
        var done = function () { window.requestAnimationFrame(function () { document.querySelectorAll(".mermaid-shell").forEach(setupDiagram); }); };
        if (typeof mermaid.run === "function") mermaid.run({ nodes: nodes, suppressErrors: true }).then(done).catch(done);
        else if (typeof mermaid.init === "function") mermaid.init(undefined, nodes, done);
    });
})();
"""


LINEAGE_WIDGET_JS = r"""
(function () {
    function escHtml(s) {
        return String(s || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
    }

    function initLineageApp(container) {
        var scriptId = container.getAttribute("data-lineage-id");
        var dataEl = document.getElementById(scriptId);
        if (!dataEl) return;
        var graph;
        try { graph = JSON.parse(dataEl.textContent || "{}"); } catch (e) { return; }
        var allNodes = graph.nodes || [];
        var allEdges = graph.edges || [];
        var layers = graph.layers || [];
        if (!allNodes.length) {
            container.innerHTML = '<div style="padding:24px;color:var(--fg-muted)">No lineage objects available for this view.</div>';
            return;
        }

        var isPortfolio = (scriptId === "portfolioLineageData") || (graph.scope === "portfolio");
        var wsOptions = graph.workspaces || [];
        var mdlOptions = graph.models || [];
        var rawSavedOrient = (window.PbiStorage && window.PbiStorage.get("pbidoc-v12-lin-orient")) || "";
        var savedOrient = rawSavedOrient || "vertical";

        var state = {
            focusId: graph.defaultFocus || (allNodes[0] && allNodes[0].id) || null,
            hoverId: null,
            layerFilter: "all",
            search: "",
            connectedOnly: true,
            showKpis: !isPortfolio,
            orientation: (savedOrient === "horizontal") ? "horizontal" : "vertical",
            userPickedOrient: Boolean(rawSavedOrient),
            wsFilter: "all",
            modelFilter: "all",
            expandedCols: {}
        };

        // Smart default: if portfolio is small (<= 3 models), show full clean estate map right away; if larger, focus primary model cleanly
        if (isPortfolio && mdlOptions.length > 0 && mdlOptions.length <= 4) {
            state.focusId = null;
            state.connectedOnly = false;
        }

        var scopeBadgeHtml = isPortfolio
            ? '<span class="lin-scope-badge" title="High-level cross-workspace architecture">Macro &bull; Portfolio Architecture</span>'
            : '<span class="lin-scope-badge" title="Granular table, column, Power Query, Native SQL &amp; DAX lineage">Micro &bull; Model SQL &amp; DAX Lineage</span>';

        var scopeSelectsHtml = "";
        if (isPortfolio && wsOptions.length > 1) {
            scopeSelectsHtml += '<select class="lin-filter-select lin-ws-select" aria-label="Filter by workspace"><option value="all">All Workspaces (' + wsOptions.length + ')</option>' +
                wsOptions.map(function (w) { return '<option value="' + escHtml(w) + '">' + escHtml(w) + '</option>'; }).join("") + '</select>';
        }
        if (isPortfolio && mdlOptions.length > 1) {
            scopeSelectsHtml += '<select class="lin-filter-select lin-mdl-select" aria-label="Filter by semantic model"><option value="all">All Models (' + mdlOptions.length + ')</option>' +
                mdlOptions.map(function (m) { return '<option value="' + escHtml(m.slug) + '">' + escHtml(m.name) + '</option>'; }).join("") + '</select>';
        }
        var kpiToggleHtml = isPortfolio
            ? '<button type="button" class="lin-btn lin-toggle-kpis" title="Toggle intermediate DAX KPI nodes between Semantic Models and Reports">+ Core KPIs</button>'
            : '';

        container.innerHTML =
            '<div class="lin-left">' +
              '<div class="lin-left-top">' +
                '<input type="search" class="lin-search" placeholder="Search SQL, dataflows, tables, DAX, reports...">' +
                '<div class="lin-layer-pills"></div>' +
              '</div>' +
              '<div class="lin-nav-list"></div>' +
            '</div>' +
            '<div class="lin-center">' +
              '<div class="lin-toolbar">' +
                '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">' +
                  scopeBadgeHtml +
                  '<span class="lin-status"></span>' +
                '</div>' +
                '<div class="lin-toolbar-actions" style="flex-wrap:wrap">' +
                  scopeSelectsHtml +
                  kpiToggleHtml +
                  '<button type="button" class="lin-btn lin-toggle-orient" title="Switch between Horizontal (Left-to-Right) and Vertical (Top-to-Bottom) swimlanes"></button>' +
                  '<button type="button" class="lin-btn lin-toggle-conn"></button>' +
                  '<button type="button" class="lin-btn lin-show-all">Show full map</button>' +
                  '<button type="button" class="lin-btn lin-toggle-fs">Fullscreen</button>' +
                '</div>' +
              '</div>' +
              '<div class="lin-canvas-scroll">' +
                '<svg class="lin-svg"></svg>' +
                '<div class="lin-columns"></div>' +
              '</div>' +
            '</div>' +
            '<div class="lin-right"></div>';

        var searchInput = container.querySelector(".lin-search");
        var pillsWrap = container.querySelector(".lin-layer-pills");
        var navList = container.querySelector(".lin-nav-list");
        var statusEl = container.querySelector(".lin-status");
        var btnConn = container.querySelector(".lin-toggle-conn");
        var btnAll = container.querySelector(".lin-show-all");
        var btnFs = container.querySelector(".lin-toggle-fs");
        var btnOrient = container.querySelector(".lin-toggle-orient");
        var btnKpis = container.querySelector(".lin-toggle-kpis");
        var selWs = container.querySelector(".lin-ws-select");
        var selMdl = container.querySelector(".lin-mdl-select");
        var scrollBox = container.querySelector(".lin-canvas-scroll");
        var svgEl = container.querySelector("svg.lin-svg");
        var colsEl = container.querySelector(".lin-columns");
        var rightEl = container.querySelector(".lin-right");

        var e2eIndex = new Map();
        allNodes.forEach(function (n) {
            if (n.e2eId) e2eIndex.set(n.e2eId, n.id);
        });

        var activeNodes = [];
        var activeEdges = [];
        var nodeMap = new Map();
        var outMap = new Map();
        var inMap = new Map();

        function rebuildActiveGraph() {
            var baseNodes = allNodes.filter(function (n) {
                if (isPortfolio && !state.showKpis && n.kpiDetail && n.id !== state.focusId) return false;
                return true;
            });
            var baseIds = new Set(baseNodes.map(function (n) { return n.id; }));
            var baseEdges = allEdges.filter(function (e) {
                if (!baseIds.has(e.from) || !baseIds.has(e.to)) return false;
                if (isPortfolio && state.showKpis && e.directModelEdge) return false;
                return true;
            });

            // Apply optional Workspace / Model scope filter while preserving upstream/downstream context of matching models
            if (isPortfolio && (state.wsFilter !== "all" || state.modelFilter !== "all")) {
                var tmpOut = new Map();
                var tmpIn = new Map();
                baseNodes.forEach(function (n) { tmpOut.set(n.id, []); tmpIn.set(n.id, []); });
                baseEdges.forEach(function (e) {
                    tmpOut.get(e.from).push(e.to);
                    tmpIn.get(e.to).push(e.from);
                });
                var seeds = baseNodes.filter(function (n) {
                    if (state.modelFilter !== "all") return n.modelSlug === state.modelFilter || n.id === ("mdl:" + state.modelFilter);
                    if (state.wsFilter !== "all") return (n.workspace || "") === state.wsFilter;
                    return true;
                });
                var keep = new Set();
                seeds.forEach(function (s) {
                    keep.add(s.id);
                    var q1 = (tmpIn.get(s.id) || []).slice();
                    while (q1.length) {
                        var u = q1.shift();
                        if (!keep.has(u)) { keep.add(u); (tmpIn.get(u) || []).forEach(function (p) { q1.push(p); }); }
                    }
                    var q2 = (tmpOut.get(s.id) || []).slice();
                    while (q2.length) {
                        var v = q2.shift();
                        if (!keep.has(v)) { keep.add(v); (tmpOut.get(v) || []).forEach(function (nx) { q2.push(nx); }); }
                    }
                });
                activeNodes = baseNodes.filter(function (n) { return keep.has(n.id); });
                activeEdges = baseEdges.filter(function (e) { return keep.has(e.from) && keep.has(e.to); });
            } else {
                activeNodes = baseNodes;
                activeEdges = baseEdges;
            }

            nodeMap = new Map();
            outMap = new Map();
            inMap = new Map();
            activeNodes.forEach(function (n) {
                nodeMap.set(n.id, n);
                outMap.set(n.id, []);
                inMap.set(n.id, []);
            });
            activeEdges.forEach(function (e) {
                if (outMap.has(e.from) && inMap.has(e.to)) {
                    outMap.get(e.from).push(e.to);
                    inMap.get(e.to).push(e.from);
                }
            });
            if (state.focusId && !nodeMap.has(state.focusId)) {
                state.focusId = null;
            }
        }

        function traceSet(startId, adj) {
            var visited = new Set();
            if (!startId || !adj.has(startId)) return visited;
            var queue = (adj.get(startId) || []).slice();
            while (queue.length) {
                var cur = queue.shift();
                if (visited.has(cur) || cur === startId) continue;
                visited.add(cur);
                (adj.get(cur) || []).forEach(function (nxt) {
                    if (!visited.has(nxt)) queue.push(nxt);
                });
            }
            return visited;
        }

        function cleanLayerBase(lbl) {
            return String(lbl || "").replace(/^\d+\.\s*/, "");
        }

        function renderPills() {
            var html = '<button type="button" class="lin-pill ' + (state.layerFilter === "all" ? "active" : "") + '" data-layer="all">All (' + activeNodes.length + ')</button>';
            var visIdx = 0;
            layers.forEach(function (l) {
                var cnt = activeNodes.filter(function (n) { return n.layer === l.id; }).length;
                if (!cnt) return;
                visIdx += 1;
                html += '<button type="button" class="lin-pill ' + (state.layerFilter === l.id ? "active" : "") + '" data-layer="' + escHtml(l.id) + '">' + visIdx + '. ' + escHtml(cleanLayerBase(l.label)) + ' (' + cnt + ')</button>';
            });
            pillsWrap.innerHTML = html;
        }

        function renderNav() {
            var q = state.search.toLowerCase();
            var filtered = activeNodes.filter(function (n) {
                if (state.layerFilter !== "all" && n.layer !== state.layerFilter) return false;
                if (q && (n.label + " " + (n.sub || "") + " " + (n.detail || "") + " " + (n.sqlCode || "")).toLowerCase().indexOf(q) === -1) return false;
                return true;
            });
            navList.innerHTML = filtered.slice(0, 300).map(function (n) {
                var deg = (inMap.get(n.id) || []).length + (outMap.get(n.id) || []).length;
                return '<button type="button" class="lin-nav-item ' + (state.focusId === n.id ? "active" : "") + '" data-id="' + escHtml(n.id) + '">' +
                    '<span>' + escHtml(n.label) + '</span>' +
                    '<small>' + escHtml(n.layerLabel || n.layer) + (n.sub ? " - " + escHtml(n.sub) : "") + ' (' + deg + ' links)</small>' +
                '</button>';
            }).join("");
        }

        function drawEdges(upstreamSet, downstreamSet) {
            var boxRect = scrollBox.getBoundingClientRect();
            var width = Math.max(scrollBox.scrollWidth, scrollBox.clientWidth);
            var height = Math.max(scrollBox.scrollHeight, scrollBox.clientHeight);
            svgEl.setAttribute("width", String(width));
            svgEl.setAttribute("height", String(height));

            var domNodes = new Map();
            colsEl.querySelectorAll(".lin-node[data-id]").forEach(function (el) {
                domNodes.set(el.getAttribute("data-id"), el);
            });

            var activeTarget = state.focusId || state.hoverId;
            var hovUp = (!state.focusId && state.hoverId) ? traceSet(state.hoverId, inMap) : upstreamSet;
            var hovDown = (!state.focusId && state.hoverId) ? traceSet(state.hoverId, outMap) : downstreamSet;
            var denseUnfocused = !activeTarget && domNodes.size > 34;

            var paths = [];
            var isVert = state.orientation === "vertical";
            activeEdges.forEach(function (e) {
                if (!domNodes.has(e.from) || !domNodes.has(e.to)) return;
                var a = domNodes.get(e.from).getBoundingClientRect();
                var b = domNodes.get(e.to).getBoundingClientRect();

                var active = !activeTarget ||
                    (e.from === activeTarget || e.to === activeTarget) ||
                    (hovUp.has(e.from) && (hovUp.has(e.to) || e.to === activeTarget)) ||
                    (hovDown.has(e.to) && (hovDown.has(e.from) || e.from === activeTarget));

                var stroke;
                var sw;
                if (activeTarget) {
                    stroke = active ? (hovUp.has(e.from) || e.to === activeTarget ? "#0f766e" : "#0b63ce") : "rgba(148,163,184,0.14)";
                    sw = active ? "2.1" : "1.0";
                } else if (denseUnfocused) {
                    stroke = "rgba(148,163,184,0.13)";
                    sw = "1.0";
                } else {
                    stroke = "rgba(11,99,206,0.34)";
                    sw = "1.35";
                }

                var dAttr;
                if (isVert) {
                    var vx1 = a.left + a.width / 2 - boxRect.left + scrollBox.scrollLeft;
                    var vy1 = a.bottom - boxRect.top + scrollBox.scrollTop;
                    var vx2 = b.left + b.width / 2 - boxRect.left + scrollBox.scrollLeft;
                    var vy2 = b.top - boxRect.top + scrollBox.scrollTop;
                    if (vy2 < vy1) {
                        vy1 = a.top - boxRect.top + scrollBox.scrollTop;
                        vy2 = b.bottom - boxRect.top + scrollBox.scrollTop;
                    }
                    var dy = Math.max(22, Math.abs(vy2 - vy1) * 0.45);
                    dAttr = 'M ' + vx1.toFixed(1) + ' ' + vy1.toFixed(1) + ' C ' + vx1.toFixed(1) + ' ' + (vy1 + dy).toFixed(1) + ', ' + vx2.toFixed(1) + ' ' + (vy2 - dy).toFixed(1) + ', ' + vx2.toFixed(1) + ' ' + vy2.toFixed(1);
                } else {
                    var x1 = a.right - boxRect.left + scrollBox.scrollLeft;
                    var y1 = a.top + a.height / 2 - boxRect.top + scrollBox.scrollTop;
                    var x2 = b.left - boxRect.left + scrollBox.scrollLeft;
                    var y2 = b.top + b.height / 2 - boxRect.top + scrollBox.scrollTop;
                    if (x2 < x1) {
                        x1 = a.left - boxRect.left + scrollBox.scrollLeft;
                        x2 = b.right - boxRect.left + scrollBox.scrollLeft;
                    }
                    var dx = Math.max(28, Math.abs(x2 - x1) * 0.45);
                    dAttr = 'M ' + x1.toFixed(1) + ' ' + y1.toFixed(1) + ' C ' + (x1 + dx).toFixed(1) + ' ' + y1.toFixed(1) + ', ' + (x2 - dx).toFixed(1) + ' ' + y2.toFixed(1) + ', ' + x2.toFixed(1) + ' ' + y2.toFixed(1);
                }
                paths.push('<path d="' + dAttr + '" fill="none" stroke="' + stroke + '" stroke-width="' + sw + '"/>');
            });
            svgEl.innerHTML = paths.join("");
        }

        function renderCanvasAndInspector() {
            var up = traceSet(state.focusId, inMap);
            var down = traceSet(state.focusId, outMap);
            var connected = new Set([state.focusId]);
            up.forEach(function (x) { connected.add(x); });
            down.forEach(function (x) { connected.add(x); });

            var populatedCols = [];
            layers.forEach(function (layer) {
                var colNodes = activeNodes.filter(function (n) {
                    if (n.layer !== layer.id) return false;
                    if (state.focusId && state.connectedOnly && !connected.has(n.id)) return false;
                    return true;
                });
                if (colNodes.length) {
                    populatedCols.push({ layer: layer, nodes: colNodes });
                }
            });
            var activeColCount = populatedCols.length;
            if (activeColCount >= 6 && !state.userPickedOrient) {
                state.orientation = "vertical";
            }

            colsEl.classList.toggle("is-vertical", state.orientation === "vertical");
            colsEl.classList.toggle("is-dense-cols", activeColCount >= 6 && state.orientation === "horizontal");
            if (btnOrient) {
                btnOrient.textContent = state.orientation === "vertical" ? "Layout: Vertical" : "Layout: Horizontal";
                btnOrient.classList.toggle("active", state.orientation === "vertical");
            }
            if (btnKpis) {
                btnKpis.textContent = state.showKpis ? "Hide Core KPIs" : "+ Show Core KPIs";
                btnKpis.classList.toggle("active", state.showKpis);
            }
            var hasFocus = !!(state.focusId && nodeMap.has(state.focusId));
            btnConn.textContent = state.connectedOnly ? "Filter: Connected path" : "Filter: All objects";
            btnConn.classList.toggle("active", hasFocus && state.connectedOnly);
            btnConn.disabled = !hasFocus;
            btnConn.title = hasFocus ? "Toggle between connected path and all objects" : "Click any node first to filter its connected path";
            btnAll.disabled = !hasFocus && !state.connectedOnly;

            if (hasFocus) {
                var fn = nodeMap.get(state.focusId);
                statusEl.innerHTML = 'Focused: <b>' + escHtml(fn.label) + '</b> (' + up.size + ' upstream, ' + down.size + ' downstream) ' +
                    '<button type="button" class="lin-btn lin-clear-focus" style="padding:1px 7px;font-size:11px;margin-left:4px">&times; Clear</button>';
            } else {
                statusEl.textContent = activeNodes.length + " objects, " + activeEdges.length + " links (hover or click any card to trace)";
            }

            var capPerCol = state.focusId ? 85 : 18;
            var colsHtml = [];
            populatedCols.forEach(function (entry, colIdx) {
                var layer = entry.layer;
                var colNodes = entry.nodes;
                var isExp = !!state.expandedCols[layer.id];
                var shownNodes = isExp ? colNodes.slice(0, 120) : colNodes.slice(0, capPerCol);
                var cards = shownNodes.map(function (n) {
                    var cls = "lin-node";
                    if (state.focusId) {
                        if (n.id === state.focusId) cls += " is-focus";
                        else if (up.has(n.id)) cls += " is-upstream";
                        else if (down.has(n.id)) cls += " is-downstream";
                        else cls += " is-muted";
                    }
                    return '<div class="' + cls + '" data-id="' + escHtml(n.id) + '">' +
                        '<div class="n-title">' + escHtml(n.label) + '</div>' +
                        (n.sub ? '<div class="n-sub">' + escHtml(n.sub) + '</div>' : '') +
                    '</div>';
                }).join("");
                var moreBtn = "";
                if (!isExp && colNodes.length > capPerCol) {
                    moreBtn = '<button type="button" class="lin-btn" style="margin-top:2px;text-align:center" data-expand-col="' + escHtml(layer.id) + '">+ Show ' + (colNodes.length - capPerCol) + ' more</button>';
                } else if (isExp && colNodes.length > capPerCol) {
                    moreBtn = '<button type="button" class="lin-btn" style="margin-top:2px;text-align:center" data-collapse-col="' + escHtml(layer.id) + '">Show fewer</button>';
                }
                colsHtml.push('<div class="lin-col"><div class="lin-col-hdr">' + (colIdx + 1) + '. ' + escHtml(cleanLayerBase(layer.label)) + ' (' + colNodes.length + ')</div>' + cards + moreBtn + '</div>');
            });
            colsEl.innerHTML = colsHtml.join("");

            if (state.focusId && nodeMap.has(state.focusId)) {
                var cur = nodeMap.get(state.focusId);
                var directIn = (inMap.get(cur.id) || []).map(function (id) { return nodeMap.get(id); }).filter(Boolean);
                var directOut = (outMap.get(cur.id) || []).map(function (id) { return nodeMap.get(id); }).filter(Boolean);
                var insp = '<span class="badge badge-accent">' + escHtml(cur.layerLabel || cur.layer) + '</span>' +
                    '<h4>' + escHtml(cur.label) + '</h4>';
                if (cur.sub) insp += '<div class="lin-kv">' + escHtml(cur.sub) + '</div>';
                if (cur.detail) insp += '<div style="font-size:12px">' + escHtml(cur.detail) + '</div>';
                if (cur.href || cur.xrayId || cur.e2eMeasureId) {
                    insp += '<div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center">';
                    if (cur.href) {
                        insp += '<a class="dep-chip" style="border-color:var(--accent);color:var(--accent);font-weight:600;padding:4px 9px" href="' + escHtml(cur.href) + '">' + escHtml(cur.hrefLabel || "Jump to documentation") + ' &rarr;</a>';
                    }
                    if (cur.xrayId) {
                        insp += '<button type="button" class="xray-trigger-btn" data-open-xray="' + escHtml(cur.xrayId) + '">' + escHtml(cur.xrayLabel || "Inspect Layout") + ' &rarr;</button>';
                    }
                    if (cur.e2eMeasureId) {
                        insp += '<button type="button" class="lin-btn" data-export-measure-md="' + escHtml(cur.e2eMeasureId) + '" title="Download full Measure-to-SQL lineage spec as Markdown">Measure Doc (.md)</button>';
                        insp += '<button type="button" class="lin-btn" data-export-measure-doc="' + escHtml(cur.e2eMeasureId) + '" title="Download formatted Word specification">Word (.doc)</button>';
                    }
                    insp += '</div>';
                }
                if (cur.sqlCode) {
                    insp += '<div class="lin-kv" style="margin-top:2px"><b>Formatted Native SQL</b></div>' +
                        '<div class="code-block" style="font-size:11px;padding:8px 54px 8px 10px"><button type="button" class="copy-btn" data-copy="1">Copy</button><pre>' + escHtml(cur.sqlCode) + '</pre></div>';
                }
                if (cur.stepsSummary && cur.stepsSummary.length) {
                    insp += '<div class="lin-kv" style="margin-top:2px"><b>Power Query Steps (' + cur.stepsSummary.length + ')</b></div>' +
                        '<div style="display:flex;flex-direction:column;gap:3px;font-size:11px">' +
                        cur.stepsSummary.slice(0, 8).map(function (st, idx) {
                            return '<div style="padding:3px 6px;border-radius:5px;background:var(--surface-alt);border:1px solid var(--border)"><b>' + (idx + 1) + '. ' + escHtml(st.name) + '</b>: ' + escHtml(st.summary) + '</div>';
                        }).join("") + '</div>';
                }
                if (cur.code) {
                    insp += '<div class="code-block" style="font-size:11.5px;padding:8px 54px 8px 10px"><button type="button" class="copy-btn" data-copy="1">Copy</button><pre>' + escHtml(cur.code) + '</pre></div>';
                }
                insp += '<div class="lin-kv" style="margin-top:4px"><b>Direct Upstream (' + directIn.length + ')</b></div><div class="lin-list">' +
                    (directIn.length ? directIn.map(function (x) { return '<button type="button" class="dep-chip lin-jump" data-id="' + escHtml(x.id) + '">' + escHtml(x.label) + '</button>'; }).join("") : '<span class="lin-kv">None (root source)</span>') +
                    '</div>';
                insp += '<div class="lin-kv" style="margin-top:4px"><b>Direct Downstream (' + directOut.length + ')</b></div><div class="lin-list">' +
                    (directOut.length ? directOut.map(function (x) { return '<button type="button" class="dep-chip lin-jump" data-id="' + escHtml(x.id) + '">' + escHtml(x.label) + '</button>'; }).join("") : '<span class="lin-kv">None (leaf consumer)</span>') +
                    '</div>';
                rightEl.innerHTML = insp;
            } else {
                var hintScope = isPortfolio
                    ? "Cross-workspace Lineage hides intermediate DAX KPIs by default so Source &rarr; Dataflow &rarr; Semantic Model &rarr; Report chains stay clean. Click any model or toggle <b>+ Show Core KPIs</b> to drill deeper."
                    : "Click any source, SQL query, dataflow Gen1/Gen2 entity, table, column, DAX measure, or thin report to trace its upstream origins and downstream impact in real time.";
                rightEl.innerHTML = '<h4>Interactive Live Lineage</h4><div class="lin-kv">' + hintScope + '</div>';
            }

            window.requestAnimationFrame(function () { drawEdges(up, down); });
        }

        function refreshAll() {
            rebuildActiveGraph();
            renderPills();
            renderNav();
            renderCanvasAndInspector();
        }

        container._focusNode = function (targetId) {
            var resolved = e2eIndex.get(targetId) || targetId;
            var rawMatch = allNodes.some(function (n) { return n.id === resolved; });
            if (!rawMatch) return false;
            var targetObj = allNodes.find(function (n) { return n.id === resolved; });
            if (targetObj && targetObj.kpiDetail && !state.showKpis) {
                state.showKpis = true;
            }
            state.wsFilter = "all";
            state.modelFilter = "all";
            if (selWs) selWs.value = "all";
            if (selMdl) selMdl.value = "all";
            state.focusId = resolved;
            state.connectedOnly = true;
            state.layerFilter = "all";
            refreshAll();
            return true;
        };

        searchInput.addEventListener("input", function () { state.search = searchInput.value || ""; renderNav(); });
        pillsWrap.addEventListener("click", function (e) {
            var b = e.target.closest("button[data-layer]");
            if (!b) return;
            state.layerFilter = b.getAttribute("data-layer");
            renderPills(); renderNav();
        });
        navList.addEventListener("click", function (e) {
            var b = e.target.closest("button[data-id]");
            if (!b) return;
            state.focusId = b.getAttribute("data-id");
            renderNav(); renderCanvasAndInspector();
        });
        colsEl.addEventListener("click", function (e) {
            var expCol = e.target.closest("[data-expand-col]");
            if (expCol) {
                state.expandedCols[expCol.getAttribute("data-expand-col")] = true;
                renderCanvasAndInspector();
                return;
            }
            var colCol = e.target.closest("[data-collapse-col]");
            if (colCol) {
                state.expandedCols[colCol.getAttribute("data-collapse-col")] = false;
                renderCanvasAndInspector();
                return;
            }
            var card = e.target.closest(".lin-node[data-id]");
            if (!card) return;
            state.focusId = card.getAttribute("data-id");
            renderNav(); renderCanvasAndInspector();
        });
        colsEl.addEventListener("mouseover", function (e) {
            if (state.focusId) return;
            var card = e.target.closest(".lin-node[data-id]");
            var nid = card ? card.getAttribute("data-id") : null;
            if (nid !== state.hoverId) {
                state.hoverId = nid;
                drawEdges(new Set(), new Set());
            }
        });
        colsEl.addEventListener("mouseleave", function () {
            if (!state.focusId && state.hoverId) {
                state.hoverId = null;
                drawEdges(new Set(), new Set());
            }
        });
        rightEl.addEventListener("click", function (e) {
            var b = e.target.closest(".lin-jump[data-id]");
            if (!b) return;
            state.focusId = b.getAttribute("data-id");
            renderNav(); renderCanvasAndInspector();
        });
        statusEl.addEventListener("click", function (e) {
            if (e.target.closest(".lin-clear-focus")) {
                state.focusId = null;
                state.connectedOnly = false;
                renderNav();
                renderCanvasAndInspector();
            }
        });
        btnConn.addEventListener("click", function () { if (!state.focusId) return; state.connectedOnly = !state.connectedOnly; renderCanvasAndInspector(); });
        btnAll.addEventListener("click", function () { state.focusId = null; state.connectedOnly = false; renderNav(); renderCanvasAndInspector(); });
        if (btnOrient) {
            btnOrient.addEventListener("click", function () {
                state.userPickedOrient = true;
                state.orientation = (state.orientation === "vertical") ? "horizontal" : "vertical";
                if (window.PbiStorage) window.PbiStorage.set("pbidoc-v12-lin-orient", state.orientation);
                renderCanvasAndInspector();
            });
        }
        if (btnKpis) {
            btnKpis.addEventListener("click", function () {
                state.showKpis = !state.showKpis;
                refreshAll();
            });
        }
        if (selWs) {
            selWs.addEventListener("change", function () {
                state.wsFilter = selWs.value || "all";
                state.focusId = null;
                refreshAll();
            });
        }
        if (selMdl) {
            selMdl.addEventListener("change", function () {
                state.modelFilter = selMdl.value || "all";
                state.focusId = (state.modelFilter !== "all") ? ("mdl:" + state.modelFilter) : null;
                state.connectedOnly = (state.modelFilter !== "all");
                refreshAll();
            });
        }
        btnFs.addEventListener("click", function () {
            var isFs = container.classList.toggle("is-fullscreen");
            document.body.classList.toggle("lin-fullscreen-lock", isFs);
            btnFs.textContent = isFs ? "Exit Fullscreen" : "Fullscreen";
            setTimeout(refreshAll, 35);
        });
        scrollBox.addEventListener("scroll", function () { drawEdges(traceSet(state.focusId, inMap), traceSet(state.focusId, outMap)); });
        window.addEventListener("resize", function () { drawEdges(traceSet(state.focusId, inMap), traceSet(state.focusId, outMap)); });

        container._lineageRedraw = refreshAll;
        refreshAll();
    }

    document.addEventListener("DOMContentLoaded", function () {
        document.querySelectorAll(".lineage-app[data-lineage-id]").forEach(initLineageApp);
    });
    window.PbiLineageRedrawAll = function () {
        document.querySelectorAll(".lineage-app").forEach(function (el) {
            if (typeof el._lineageRedraw === "function") el._lineageRedraw();
        });
    };
    window.PbiFocusLineage = function (targetId) {
        if (!targetId) return false;
        var tabBtn = document.querySelector('.top-tab[data-tab="tab-lineage"]');
        if (tabBtn && !tabBtn.classList.contains("active")) {
            tabBtn.click();
        }
        var secLin = document.getElementById("sec-lineage");
        var noteEl = document.getElementById("lineageNotFoundNote");
        if (noteEl) noteEl.classList.remove("is-visible");
        var matched = false;
        document.querySelectorAll(".lineage-app").forEach(function (el) {
            if (!matched && typeof el._focusNode === "function") {
                matched = !!el._focusNode(targetId);
                if (matched) {
                    setTimeout(function () {
                        (secLin || el).scrollIntoView({ behavior: "smooth", block: "start" });
                    }, 40);
                }
            }
        });
        if (!matched && noteEl) {
            noteEl.textContent = "This field is not in the lineage of this model";
            noteEl.classList.add("is-visible");
            if (secLin) {
                setTimeout(function () { secLin.scrollIntoView({ behavior: "smooth", block: "start" }); }, 40);
            }
        }
        return matched;
    };
})();
"""


PORTAL_COMMON_JS = r"""
(function () {
    function safeGet(k) {
        try { return window.localStorage.getItem(k); } catch (e) { return null; }
    }
    function safeSet(k, v) {
        try { window.localStorage.setItem(k, v); } catch (e) { /* sandboxed */ }
    }
    window.PbiStorage = { get: safeGet, set: safeSet };

    window.PbiNavigate = function (href) {
        if (!href) return;
        if (window.PBIDOC_SHELL && typeof window.PBIDOC_SHELL.nav === "function" && !/^(#|[a-z][a-z0-9+.-]*:)/i.test(href)) {
            var k = href.indexOf("#");
            window.PBIDOC_SHELL.nav(k < 0 ? href : href.slice(0, k), k < 0 ? "" : href.slice(k + 1));
            return;
        }
        window.location.href = href;
    };

    window.PbiHash = {
        raw: function () {
            var h = "";
            try { h = String(window.location.hash || "").replace(/^#/, ""); } catch (e) {}
            if (!h && window.PBIDOC_SHELL && window.PBIDOC_SHELL.hash) {
                h = String(window.PBIDOC_SHELL.hash || "").replace(/^#/, "");
            }
            return h;
        },
        parse: function (overrideRaw) {
            var s = (overrideRaw !== undefined ? String(overrideRaw || "") : window.PbiHash.raw()).replace(/^#/, "");
            var out = { base: "", params: {} };
            if (!s) return out;
            var parts = s.split("&");
            out.base = parts[0] || "";
            for (var i = 1; i < parts.length; i++) {
                var seg = parts[i];
                if (!seg) continue;
                var eq = seg.indexOf("=");
                if (eq > 0) {
                    var k = decodeURIComponent(seg.slice(0, eq));
                    var v = decodeURIComponent(seg.slice(eq + 1));
                    out.params[k] = v;
                }
            }
            return out;
        },
        build: function (base, params) {
            var out = String(base || "");
            if (params && typeof params === "object") {
                Object.keys(params).forEach(function (k) {
                    var v = params[k];
                    if (v !== undefined && v !== null && String(v) !== "" && String(v) !== "all") {
                        out += "&" + encodeURIComponent(k) + "=" + encodeURIComponent(String(v));
                    }
                });
            }
            return out;
        },
        set: function (hashStr) {
            var clean = String(hashStr || "").replace(/^#/, "");
            if (window.PBIDOC_SHELL) window.PBIDOC_SHELL.hash = clean;
            try {
                if (window.history && typeof window.history.replaceState === "function") {
                    window.history.replaceState(null, "", clean ? ("#" + clean) : (location.pathname + location.search));
                }
            } catch (e) {}
        }
    };

    var saved = safeGet("pbidoc-v1-theme");
    if (saved) document.documentElement.setAttribute("data-theme", saved);

    function triggerDownload(filename, mime, content) {
        var blob = new Blob([content], { type: mime });
        var url = URL.createObjectURL(blob);
        var a = document.createElement("a");
        a.href = url;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        setTimeout(function () { document.body.removeChild(a); URL.revokeObjectURL(url); }, 250);
    }

    function slugFile(s) {
        return String(s || "export").replace(/[^A-Za-z0-9_.-]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 80) || "export";
    }

    function buildMeasureMarkdown(rootId) {
        var g = window.PBI_E2E_GRAPH;
        if (!g || !g.nodes || !g.nodes[rootId]) return null;
        var nodes = g.nodes;
        var adj = {};
        (g.edges || []).forEach(function (e) {
            if (!adj[e.from]) adj[e.from] = [];
            adj[e.from].push(e);
        });
        var visited = {};
        var order = [];
        var queue = [rootId];
        visited[rootId] = 0;
        while (queue.length) {
            var cur = queue.shift();
            order.push(cur);
            (adj[cur] || []).forEach(function (e) {
                if (visited[e.to] === undefined) {
                    visited[e.to] = visited[cur] + 1;
                    queue.push(e.to);
                }
            });
        }
        var root = nodes[rootId];
        var byKind = { source: [], fabric_notebook: [], lakehouse_table: [], dataflow_query: [], expression: [], table: [], calc_table: [], calc_column: [], measure: [] };
        order.forEach(function (id) {
            var n = nodes[id];
            if (n && byKind[n.kind]) byKind[n.kind].push(n);
        });

        var lines = [
            "# Measure End-to-End Lineage Specification: [" + root.name + "]",
            "",
            "- **Semantic Model:** " + (root.model || "-") + " (Workspace: " + (root.workspace || "-") + ")",
            "- **Host Table:** `" + (root.table || "-") + "`" + (root.folder ? " | **Folder:** `" + root.folder + "`" : "") + (root.format ? " | **Format:** `" + root.format + "`" : ""),
            root.report ? ("- **Report Scope:** Thin-Report Measure in `" + root.report + "`") : "- **Scope:** Shared Semantic Model Measure",
            ""
        ];
        if (root.description) {
            lines.push("> " + root.description, "");
        }
        lines.push("## 1. Primary DAX Formula", "", "```dax", (root.code || ""), "```", "");

        lines.push("## 2. Physical Data Sources & Native SQL (" + byKind.source.length + ")", "");
        if (!byKind.source.length) {
            lines.push("_No external physical source dependencies detected._", "");
        } else {
            byKind.source.forEach(function (s, idx) {
                lines.push("### 2." + (idx + 1) + " " + s.name + " (" + (s.source_type || "Source") + ")");
                if (s.server) lines.push("- **Server / Endpoint:** `" + s.server + "`");
                if (s.database) lines.push("- **Database:** `" + s.database + "`");
                if (s.code) {
                    lines.push("", "```sql", s.code, "```");
                }
                lines.push("");
            });
        }

        lines.push("## 3. Upstream Dataflow Transformations (Gen1 & Gen2) (" + byKind.dataflow_query.length + ")", "");
        if (!byKind.dataflow_query.length) {
            lines.push("_This measure does not traverse any upstream Dataflow._", "");
        } else {
            byKind.dataflow_query.forEach(function (q, idx) {
                lines.push("### 3." + (idx + 1) + " " + (q.group || "Dataflow") + " -> `" + q.name + "` (" + (q.generation || "Gen1") + ")");
                lines.push("- **Workspace:** " + (q.workspace || "-"));
                if (q.destination && q.destination.table) {
                    lines.push("- **OneLake Destination:** " + (q.destination.kind || "Lakehouse") + " `" + q.destination.table + "`");
                }
                if (q.step_items && q.step_items.length) {
                    lines.push("- **Transformation Steps:**");
                    q.step_items.forEach(function (st, si) {
                        lines.push("  " + (si + 1) + ". **" + st.name + "** (`" + (st.op || "M") + "`): " + (st.summary || ""));
                    });
                }
                if (q.code) lines.push("", "```powerquery", q.code, "```");
                lines.push("");
            });
        }

        if (byKind.fabric_notebook.length || byKind.lakehouse_table.length) {
            lines.push("## 3b. Upstream Fabric Notebooks & Lakehouse / Warehouse Tables (" + (byKind.fabric_notebook.length + byKind.lakehouse_table.length) + ")", "");
            byKind.lakehouse_table.forEach(function (lh) {
                lines.push("- **" + (lh.item_type || "Lakehouse") + " Table:** `" + (lh.lakehouse ? (lh.lakehouse + ".") : "") + (lh.name || "") + "` (" + (lh.format || "Delta") + ")");
            });
            byKind.fabric_notebook.forEach(function (nb) {
                lines.push("### Fabric Notebook: `" + (nb.name || "") + "` (" + (nb.language || "pyspark") + ")");
                if (nb.default_lakehouse) lines.push("- **Default Lakehouse:** `" + nb.default_lakehouse + "`");
                if (nb.code) lines.push("", "```" + (nb.lang || "python"), nb.code, "```");
                lines.push("");
            });
            lines.push("");
        }

        var pqNodes = byKind.expression.concat(byKind.table).concat(byKind.calc_table);
        lines.push("## 4. Semantic Model Tables & Power Query (" + pqNodes.length + ")", "");
        pqNodes.forEach(function (t, idx) {
            lines.push("### 4." + (idx + 1) + " `" + t.name + "` (" + (t.storage_mode || t.kind) + ")");
            if (t.step_items && t.step_items.length) {
                t.step_items.forEach(function (st, si) {
                    lines.push("- Step " + (si + 1) + " **" + st.name + "**: " + (st.summary || st.op || ""));
                });
            }
            if (t.code) lines.push("", "```" + (t.lang || "powerquery"), t.code, "```");
            lines.push("");
        });

        if (byKind.measure.length > 1) {
            lines.push("## 5. Referenced DAX Measure Chain (" + byKind.measure.length + ")", "");
            byKind.measure.slice().reverse().forEach(function (m, idx) {
                lines.push("### 5." + (idx + 1) + " `[" + m.name + "]` (Table: `" + (m.table || "-") + "`)");
                lines.push("", "```dax", (m.code || ""), "```", "");
            });
        }
        return { name: root.name, markdown: lines.join("\n") };
    }

    function exportMeasureSpec(rootId, asWordDoc) {
        var res = buildMeasureMarkdown(rootId);
        if (!res) return;
        var base = "Measure_Lineage_" + slugFile(res.name);
        if (!asWordDoc) {
            triggerDownload(base + ".md", "text/markdown;charset=utf-8", res.markdown);
            return;
        }
        var esc = function (s) { return String(s || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;"); };
        var htmlBody = res.markdown
            .replace(/```([a-z]*)\n([\s\S]*?)```/g, function (_, lang, code) {
                return '<pre style="background:#f1f5f9;border:1px solid #cbd5e1;padding:10px;font-family:Consolas,monospace;font-size:10pt;white-space:pre-wrap">' + esc(code) + '</pre>';
            })
            .replace(/^### (.+)$/gm, "<h3>$1</h3>")
            .replace(/^## (.+)$/gm, "<h2>$1</h2>")
            .replace(/^# (.+)$/gm, "<h1>$1</h1>")
            .replace(/^- (.+)$/gm, "<p style='margin:2px 0'>&bull; $1</p>")
            .replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>")
            .replace(/`([^`]+)`/g, "<code>$1</code>");
        var wordHtml = '<!DOCTYPE html><html xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:w="urn:schemas-microsoft-com:office:word"><head><meta charset="utf-8"><title>' +
            esc(res.name) + '</title><style>body{font-family:Segoe UI,Calibri,sans-serif;font-size:11pt;color:#0f172a}h1{color:#072854}h2{color:#0b63ce;border-bottom:1px solid #cbd5e1;padding-bottom:4px;margin-top:18px}code{font-family:Consolas,monospace;background:#eef2f7;padding:1px 4px}</style></head><body>' +
            htmlBody + '</body></html>';
        triggerDownload(base + ".doc", "application/msword;charset=utf-8", wordHtml);
    }

    function csvEscape(v) {
        var s = String(v == null ? "" : v).replace(/\r?\n/g, " ").trim();
        if (/[",\n;]/.test(s)) return '"' + s.replace(/"/g, '""') + '"';
        return s;
    }

    function getPageModelMeta() {
        var slugEl = document.querySelector('meta[name="pbi-model-slug"]');
        var nameEl = document.querySelector('meta[name="pbi-model-name"]');
        var idEl = document.querySelector('meta[name="pbi-model-id"]');
        var wsEl = document.querySelector('meta[name="pbi-model-ws"]');
        return {
            isModelPage: !!(slugEl && slugEl.content),
            slug: slugEl ? slugEl.content : "",
            name: nameEl ? nameEl.content : "",
            id: idEl ? idEl.content : "",
            workspace: wsEl ? wsEl.content : ""
        };
    }

    function isStudioServer() {
        return (location.protocol === "http:" || location.protocol === "https:") &&
            (location.hostname === "127.0.0.1" || location.hostname === "localhost") &&
            /^\/portal(\/|$)/.test(location.pathname || "");
    }

    function buildModelSpecFromGraph(modelId, modelName, modelWs) {
        var g = window.PBI_E2E_GRAPH || {};
        var nodes = g.nodes || {};
        var tables = [];
        var measures = [];
        var sources = [];
        var dataflows = [];
        Object.keys(nodes).forEach(function (k) {
            var n = nodes[k];
            if (!n) return;
            if (modelId && n.model_id && n.model_id !== modelId) return;
            if (!modelId && modelName && n.model && n.model !== modelName) return;
            if (n.kind === "table" || n.kind === "calc_table") tables.push(n);
            else if (n.kind === "measure" && !n.report) measures.push(n);
        });
        // Collect upstream sources/dataflows linked to this model's nodes
        var modelNodeSet = new Set();
        tables.forEach(function (t) { modelNodeSet.add(t.id); });
        measures.forEach(function (m) { modelNodeSet.add(m.id); });
        var adj = {};
        (g.edges || []).forEach(function (e) {
            if (!adj[e.from]) adj[e.from] = [];
            adj[e.from].push(e.to);
        });
        var q = Array.from(modelNodeSet);
        var vis = new Set(q);
        while (q.length) {
            var cur = q.shift();
            (adj[cur] || []).forEach(function (nx) {
                if (!vis.has(nx)) { vis.add(nx); q.push(nx); }
            });
        }
        vis.forEach(function (id) {
            var n = nodes[id];
            if (!n) return;
            if (n.kind === "source") sources.push(n);
            else if (n.kind === "dataflow_query") dataflows.push(n);
        });

        tables.sort(function (a, b) { return String(a.name || "").localeCompare(String(b.name || "")); });
        measures.sort(function (a, b) { return String(a.name || "").localeCompare(String(b.name || "")); });

        var md = [
            "# Semantic Model Technical Blueprint: " + (modelName || "Model"),
            "",
            "- **Workspace:** " + (modelWs || "-"),
            "- **Tables:** " + tables.length + " | **DAX Measures:** " + measures.length + " | **Upstream Sources:** " + sources.length,
            ""
        ];
        if (sources.length) {
            md.push("## 1. Data Sources & Native SQL (" + sources.length + ")", "");
            sources.forEach(function (s) {
                md.push("- **" + (s.name || "Source") + "** (" + (s.source_type || "Connector") + ")" + (s.database ? " - DB: `" + s.database + "`" : ""));
                if (s.code) md.push("", "```sql", s.code, "```", "");
            });
            md.push("");
        }
        if (dataflows.length) {
            md.push("## 2. Upstream Dataflow Entities (" + dataflows.length + ")", "");
            dataflows.forEach(function (d) {
                md.push("- **" + (d.group || "Dataflow") + "** -> `" + (d.name || "") + "` (" + (d.generation || "Gen1") + ", Workspace: " + (d.workspace || "-") + ")");
            });
            md.push("");
        }
        md.push("## 3. Model Tables & Columns (" + tables.length + ")", "");
        tables.forEach(function (t) {
            md.push("### Table: `" + t.name + "` (" + (t.storage_mode || t.kind || "Table") + ")");
            var cols = t.columns || [];
            if (cols.length) {
                cols.forEach(function (c) {
                    var cname = typeof c === "string" ? c : (c.name || "");
                    var ctype = (typeof c === "object" && c.type) ? " (`" + c.type + "`)" : "";
                    var cusage = (typeof c === "object" && c.usage && c.usage !== "-") ? " - Usage: " + c.usage : "";
                    md.push("- `" + cname + "`" + ctype + cusage);
                });
            }
            if (t.code) md.push("", "```" + (t.lang || "powerquery"), t.code, "```");
            md.push("");
        });
        md.push("## 4. DAX Measure Catalog (" + measures.length + ")", "");
        measures.forEach(function (m) {
            md.push("### `[" + m.name + "]` (Table: `" + (m.table || "-") + "`" + (m.folder ? ", Folder: `" + m.folder + "`" : "") + ")");
            if (m.description) md.push("> " + m.description);
            md.push("", "```dax", (m.code || ""), "```", "");
        });

        var csvRows = ["ObjectType,Table,Name,DataTypeOrFolder,Format,Usage,StorageOrSource,Expression"];
        tables.forEach(function (t) {
            (t.columns || []).forEach(function (c) {
                var cname = typeof c === "string" ? c : (c.name || "");
                var ctype = typeof c === "object" ? (c.type || "") : "";
                var cfmt = typeof c === "object" ? (c.format || "") : "";
                var cusage = typeof c === "object" ? (c.usage || "-") : "-";
                var csrc = typeof c === "object" ? (c.source || "") : (t.storage_mode || "");
                var cexpr = typeof c === "object" ? (c.expr || "") : "";
                csvRows.push(["Column", t.name, cname, ctype, cfmt, cusage, csrc, cexpr].map(csvEscape).join(","));
            });
        });
        measures.forEach(function (m) {
            var mRepCnt = (m.used_in_reports && m.used_in_reports.length) ? ("Reports (" + m.used_in_reports.length + ")") : "-";
            csvRows.push(["Measure", m.table || "", m.name || "", m.folder || "General", m.format || "", mRepCnt, "DAX", m.code || ""].map(csvEscape).join(","));
        });
        // Also harvest DOM columns if graph columns are compact strings
        if (tables.length === 0 && document.querySelectorAll("details.table-blueprint").length) {
            document.querySelectorAll("details.table-blueprint").forEach(function (det) {
                var tTitle = (det.querySelector("summary span") && det.querySelector("summary span").textContent || "Table").split(":")[0].trim();
                det.querySelectorAll("tbody tr").forEach(function (tr) {
                    var tds = tr.querySelectorAll("td");
                    if (tds.length >= 5) {
                        csvRows.push(["Column", tTitle, tds[0].textContent, tds[1].textContent, tds[4].textContent, tds[2].textContent, tds[3].textContent, tds[5] ? tds[5].textContent : ""].map(csvEscape).join(","));
                    }
                });
            });
        }

        return {
            markdown: md.join("\n"),
            csv: "\uFEFF" + csvRows.join("\r\n")
        };
    }

    function exportModelHandover(modelSlug, fmt) {
        var meta = getPageModelMeta();
        var g = window.PBI_E2E_GRAPH || {};
        var models = g.models || [];
        var mEntry = models.find(function (m) { return m.slug === modelSlug || m.id === meta.id || m.name === meta.name; }) || {};
        var mId = (meta.isModelPage && meta.slug === modelSlug && meta.id) ? meta.id : (mEntry.id || "");
        var mName = mEntry.name || meta.name || modelSlug || "Model";
        var mWs = mEntry.workspace || meta.workspace || "";
        var built = buildModelSpecFromGraph(mId, mName, mWs);
        var base = slugFile(mName);
        if (fmt === "csv") {
            triggerDownload(base + "_Data_Dictionary.csv", "text/csv;charset=utf-8", built.csv);
            return;
        }
        if (fmt === "md") {
            triggerDownload(base + "_Blueprint.md", "text/markdown;charset=utf-8", built.markdown);
            return;
        }
        var esc = function (s) { return String(s || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;"); };
        var htmlBody = built.markdown
            .replace(/```([a-z]*)\n([\s\S]*?)```/g, function (_, _l, code) {
                return '<pre style="background:#f1f5f9;border:1px solid #cbd5e1;padding:10px;font-family:Consolas,monospace;font-size:9.5pt;white-space:pre-wrap">' + esc(code) + '</pre>';
            })
            .replace(/^### (.+)$/gm, "<h3>$1</h3>")
            .replace(/^## (.+)$/gm, "<h2>$1</h2>")
            .replace(/^# (.+)$/gm, "<h1>$1</h1>")
            .replace(/^- (.+)$/gm, "<p style='margin:2px 0'>&bull; $1</p>")
            .replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>")
            .replace(/`([^`]+)`/g, "<code>$1</code>");
        var wordHtml = '<!DOCTYPE html><html xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:w="urn:schemas-microsoft-com:office:word"><head><meta charset="utf-8"><title>' +
            esc(mName) + '</title><style>body{font-family:Segoe UI,Calibri,sans-serif;font-size:10.5pt;color:#0f172a}h1{color:#072854}h2{color:#0b63ce;border-bottom:1px solid #cbd5e1;padding-bottom:4px;margin-top:18px}code{font-family:Consolas,monospace;background:#eef2f7;padding:1px 4px}</style></head><body>' +
            htmlBody + '</body></html>';
        triggerDownload(base + "_Handover_Spec.doc", "application/msword;charset=utf-8", wordHtml);
    }

    function exportGovernanceCsv() {
        var rows = ["SemanticModel,Workspace,Severity,Finding,RecommendedAction"];
        document.querySelectorAll("#tab-health tbody tr[data-health-sev]").forEach(function (tr) {
            if (tr.style.display === "none") return;
            var tds = tr.querySelectorAll("td");
            if (tds.length >= 5) {
                rows.push([tds[0].textContent, tds[1].textContent, tds[2].textContent, tds[3].textContent, tds[4].textContent].map(csvEscape).join(","));
            }
        });
        if (rows.length === 1) {
            rows.push('"All Models","-","OK","Healthy","Zero governance warnings detected"');
        }
        triggerDownload("PBI_Governance_Remediation_Backlog.csv", "text/csv;charset=utf-8", "\uFEFF" + rows.join("\r\n"));
    }

    var _ctrlPOpened = [], _printLinks = [];
    window.addEventListener("beforeprint", function () {
        // A PDF stores relative links as full local paths (C:/Users/<account>/...), so leave them out of the print
        var inFrame = location.protocol === "about:";
        if (inFrame || location.protocol === "file:" || /^(localhost|127\.0\.0\.1|\[::1\])$/.test(location.hostname)) {
            document.querySelectorAll("a[href]").forEach(function (a) {
                var h = a.getAttribute("href");
                if (/^[a-z][a-z0-9+.-]*:/i.test(h) || (!inFrame && h.charAt(0) === "#")) return;
                _printLinks.push([a, h]);
                a.removeAttribute("href");
            });
        }
        document.querySelectorAll("details.dax-folder-details, details.dax-table-group, details.principals-details, #tab-workspaces.active details.section-accordion").forEach(function (d) {
            if (!d.open) { d.open = true; _ctrlPOpened.push(d); }
        });
    });
    window.addEventListener("afterprint", function () {
        while (_printLinks.length) { var l = _printLinks.pop(); l[0].setAttribute("href", l[1]); }
        while (_ctrlPOpened.length) {
            var d = _ctrlPOpened.pop();
            try { d.open = false; } catch (e) {}
        }
    });

    function runCleanPrint(preset) {
        var prevTheme = document.documentElement.getAttribute("data-theme");
        document.documentElement.setAttribute("data-theme", "light");
        document.documentElement.setAttribute("data-print-preset", preset);
        var openedDetails = [];
        var unhiddenEls = [];
        var hiddenScopeNotes = [];
        if (preset === "full") {
            document.querySelectorAll("tr[data-column-usage], [data-measure-usage], details.table-blueprint, details.dax-folder-details, details.dax-table-group").forEach(function (el) {
                if (el.style.display === "none") {
                    el.style.display = "";
                    unhiddenEls.push(el);
                }
            });
            document.querySelectorAll(".usage-scope-note.is-visible").forEach(function (n) {
                n.classList.remove("is-visible");
                hiddenScopeNotes.push(n);
            });
        }
        var alwaysOpenSel = "details.dax-folder-details, details.dax-table-group, details.principals-details, #tab-workspaces.active details.section-accordion";
        var fullOpenSel = "details.table-blueprint, details.dax-folder-details, details.dax-table-group, details.section-accordion, details.principals-details, details.m-script-toggle";
        document.querySelectorAll(preset === "full" ? fullOpenSel : alwaysOpenSel).forEach(function (d) {
            if (!d.open) { d.open = true; openedDetails.push(d); }
        });
        var modal = document.getElementById("pbiPublishModal");
        if (modal) modal.classList.remove("is-open");

        var restored = false;
        function restoreAfterPrint() {
            if (restored) return;
            restored = true;
            document.documentElement.removeAttribute("data-print-preset");
            if (prevTheme) document.documentElement.setAttribute("data-theme", prevTheme);
            else document.documentElement.removeAttribute("data-theme");
            openedDetails.forEach(function (d) { d.open = false; });
            unhiddenEls.forEach(function (el) { el.style.display = "none"; });
            hiddenScopeNotes.forEach(function (n) { n.classList.add("is-visible"); });
            document.querySelectorAll(".section[data-print-hide]").forEach(function (s) { s.removeAttribute("data-print-hide"); });
            window.removeEventListener("afterprint", restoreAfterPrint);
        }
        window.addEventListener("afterprint", restoreAfterPrint);
        setTimeout(function () {
            if (window.PBIDOC_SHELL && typeof window.PBIDOC_SHELL.print === "function") {
                window.PBIDOC_SHELL.print();
            } else {
                window.print();
            }
            setTimeout(restoreAfterPrint, 1200);
        }, 80);
    }

    function openPublishModal(initialMode) {
        var meta = getPageModelMeta();
        var g = window.PBI_E2E_GRAPH || {};
        var models = g.models || [];
        var studio = isStudioServer();

        var modal = document.getElementById("pbiPublishModal");
        if (!modal) {
            modal = document.createElement("div");
            modal.id = "pbiPublishModal";
            modal.className = "pbi-modal-backdrop";
            document.body.appendChild(modal);
        }

        var scope = (initialMode === "model" || meta.isModelPage) ? "model" : "catalog";
        if (scope === "model" && !meta.slug && models.length) {
            meta.slug = models[0].slug || "";
            meta.name = models[0].name || "";
        }
        var savedSpUrl = safeGet("pbidoc-v11-sp-url") || "";
        var anonChecked = false;

        function renderModalBody() {
            var curSlug = meta.slug || (models[0] && models[0].slug) || "";
            var curModelObj = models.find(function (m) { return m.slug === curSlug; }) || { name: meta.name || curSlug, workspace: meta.workspace || "" };
            var curModelLabel = curModelObj.name || meta.name || "Selected Model";
            var modelPickerHtml = "";
            if (scope === "model" && models.length > 1) {
                modelPickerHtml = '<select id="pubModelSelect" class="sort-select" style="max-width:210px;padding:4px 8px;font-size:11.5px" aria-label="Choose semantic model">' +
                    models.map(function (m) {
                        var sl = m.slug || "";
                        var sel = (sl === curSlug) ? " selected" : "";
                        return '<option value="' + sl.replace(/"/g, "&quot;") + '"' + sel + '>' + (m.workspace ? m.workspace + " - " : "") + m.name + '</option>';
                    }).join("") + '</select>';
            }

            var chaptersHtml = "";
            if (scope === "model" && meta.isModelPage && curSlug === getPageModelMeta().slug) {
                var chapDefs = [
                    ["sec-overview", "Overview", true],
                    ["sec-schema", "Star Schema", true],
                    ["sec-tables", "Sources & Tables", true],
                    ["sec-dax", "DAX Measures", true],
                    ["sec-lineage", "Model Lineage", false],
                    ["sec-reports", "Bound Reports", true],
                    ["sec-security", "RLS & Access", true],
                    ["sec-health", "Health & Governance", true],
                    ["sec-refresh", "Refresh Reliability", true],
                    ["sec-cleanup", "Cleanup & Maintenance", true]
                ];
                var pillsArr = [];
                chapDefs.forEach(function (cd) {
                    if (document.getElementById(cd[0])) {
                        pillsArr.push('<label><input type="checkbox" class="pub-ch-chk" value="' + cd[0] + '"' + (cd[2] ? " checked" : "") + '> ' + cd[1] + '</label>');
                    }
                });
                chaptersHtml = '<div class="print-chap-pills">' + pillsArr.join("") + '</div>';
            }

            var validInitialSp = /^https:\/\//i.test((savedSpUrl || "").trim());
            var studioReqMsg = "Open this portal from Studio to create this export.";
            var spCardBody = studio
                ? ('<input type="url" id="pubSpUrlInput" value="' + savedSpUrl.replace(/"/g, "&quot;") + '" placeholder="https://contoso.sharepoint.com/sites/BI/Shared%20Documents/Portal" style="width:100%;padding:7px 10px;border:1px solid var(--border);border-radius:8px;background:var(--surface);color:var(--fg);font-size:12px">' +
                   '<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">' +
                     '<label style="font-size:11.5px;color:var(--fg-muted);display:inline-flex;align-items:center;gap:5px"><input type="checkbox" id="pubSpAspxChk"> Use <code>.aspx</code> extension (strict SharePoint tenants)</label>' +
                   '</div>' +
                   '<div id="pubSpStatus" style="display:none;font-size:12px;padding:8px 10px;border-radius:8px;border:1px solid var(--border);background:var(--surface)"></div>' +
                   '<div class="publish-card-actions">' +
                     '<button type="button" class="publish-top-btn" id="btnDirectPublishSp"' + (validInitialSp ? '' : ' disabled title="Paste a https:// SharePoint Document Library URL above first"') + '>Publish Directly to SharePoint &rarr;</button>' +
                     '<button type="button" class="lin-btn" id="btnDownloadSpFile">Download SharePoint File</button>' +
                   '</div>')
                : ('<p>' + studioReqMsg + ' (Run <code>pbi-doc-generator studio</code> to package a self-contained SharePoint file or publish directly.)</p>' +
                   '<div class="publish-card-actions">' +
                     '<button type="button" class="lin-btn" id="btnDownloadSpFile" disabled title="' + studioReqMsg + '">Download SharePoint File (.html)</button>' +
                   '</div>');

            modal.innerHTML =
                '<div class="pbi-modal" role="dialog" aria-modal="true" aria-labelledby="pubModalTitle">' +
                  '<div class="pbi-modal-hdr">' +
                    '<div>' +
                      '<h3 id="pubModalTitle">Export &amp; Publish Documentation</h3>' +
                      '<div style="font-size:12px;color:var(--fg-muted);margin-top:2px">' +
                        (scope === "model"
                          ? ('Scope: <b>Single Semantic Model</b> (' + curModelLabel.replace(/</g, "&lt;") + ') - isolated without other models')
                          : ('Scope: <b>Entire Documentation Catalog</b> (' + (models.length || 1) + ' model' + (models.length === 1 ? '' : 's') + ')')) +
                      '</div>' +
                    '</div>' +
                    '<button type="button" class="xray-close-btn" data-close-publish="1" aria-label="Close modal">&times; Close</button>' +
                  '</div>' +
                  '<div class="pbi-modal-body">' +
                    '<div class="publish-scope-bar">' +
                      '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">' +
                        '<div class="view-toggle" role="group" aria-label="Export scope">' +
                          (models.length > 0 || meta.isModelPage
                            ? '<button type="button" class="view-btn ' + (scope === "model" ? "active" : "") + '" data-pub-scope="model">' + (meta.isModelPage ? "This Semantic Model" : "Selected Semantic Model") + '</button>'
                            : '') +
                          '<button type="button" class="view-btn ' + (scope === "catalog" ? "active" : "") + '" data-pub-scope="catalog">Entire Catalog (' + (models.length || 1) + ')</button>' +
                        '</div>' +
                        modelPickerHtml +
                      '</div>' +
                      (studio
                        ? ('<label style="font-size:12px;display:inline-flex;align-items:center;gap:6px;cursor:pointer">' +
                           '<input type="checkbox" id="pubAnonChk"' + (anonChecked ? ' checked' : '') + '> Anonymize owners &amp; emails' +
                           '</label>')
                        : '') +
                    '</div>' +

                    '<div class="publish-grid">' +
                      '<div class="publish-card">' +
                        '<h4>1. Print or Save as Clean PDF</h4>' +
                        '<p>' + (scope === "model"
                          ? "A4 print layout in light ink, without navigation. The Executive Summary lists the measures; the Full Technical Blueprint adds all tables, DAX and Power Query code."
                          : "Prints the active catalog view cleanly as an executive PDF inventory.") + '</p>' +
                        chaptersHtml +
                        (studio && anonChecked
                          ? '<div class="pub-anon-note" id="pubPrintAnonNote" role="status">Print does not anonymize. Download the anonymized HTML first, then print that file.</div>'
                          : '') +
                        '<div class="publish-card-actions">' +
                          (scope === "model"
                            ? ('<button type="button" class="publish-top-btn" data-pub-print="exec"' + (studio && anonChecked ? ' disabled title="Print does not anonymize. Download the anonymized HTML first, then print that file."' : '') + '>Print Executive Summary PDF</button>' +
                               '<button type="button" class="lin-btn" data-pub-print="full"' + (studio && anonChecked ? ' disabled title="Print does not anonymize. Download the anonymized HTML first, then print that file."' : '') + '>Print Full Technical Blueprint</button>')
                            : '<button type="button" class="publish-top-btn" data-pub-print="catalog"' + (studio && anonChecked ? ' disabled title="Print does not anonymize. Download the anonymized HTML first, then print that file."' : '') + '>Print Current Catalog View</button>') +
                        '</div>' +
                      '</div>' +

                      '<div class="publish-card">' +
                        '<h4>2. Standalone HTML or Offline .zip</h4>' +
                        '<p>' + (studio
                          ? (scope === "model"
                              ? "Self-contained interactive HTML file for <b>" + curModelLabel.replace(/</g, "&lt;") + "</b> (Star Schema, formatted DAX, SQL &amp; Report X-Ray wireframes in 1 file)."
                              : "Share the complete multi-model portal by email, network drive, or static web server.")
                          : studioReqMsg) + '</p>' +
                        '<div class="publish-card-actions">' +
                          (scope === "model"
                            ? '<button type="button" class="' + (studio ? 'publish-top-btn' : 'lin-btn') + '" data-pub-html="model-single"' + (studio ? '' : (' disabled title="' + studioReqMsg + '"')) + '>Download Standalone Model (.html)</button>'
                            : ('<button type="button" class="' + (studio ? 'publish-top-btn' : 'lin-btn') + '" data-pub-html="catalog-single"' + (studio ? '' : (' disabled title="' + studioReqMsg + '"')) + '>Single-File Portal (.html)</button>' +
                               (studio ? '<button type="button" class="lin-btn" data-pub-html="catalog-zip">Offline Site Bundle (.zip)</button>' : ''))) +
                        '</div>' +
                      '</div>' +

                      '<div class="publish-card">' +
                        '<h4>3. SharePoint Online</h4>' +
                        '<p>Publish ' + (scope === "model" ? ('<b>' + curModelLabel.replace(/</g, "&lt;") + '</b>') : 'the <b>Entire Catalog</b>') + ' to a SharePoint Document Library using your Windows / Edge session.</p>' +
                        spCardBody +
                      '</div>' +

                      '<div class="publish-card">' +
                        '<h4>' + (scope === "model" ? "4. Editable Spec &amp; Data Dictionary" : "4. Catalog Inventory &amp; Governance Backlog") + '</h4>' +
                        '<p>' + (scope === "model"
                          ? "Generate handover files for Confluence, Word, Git, or Excel governance reviews."
                          : "Export catalog inventory &amp; prioritized governance findings.") + '</p>' +
                        (studio && anonChecked && scope === "catalog"
                          ? '<div class="pub-anon-note" id="pubCsvAnonNote" role="status">Governance Backlog (.csv) does not anonymize. Download the anonymized HTML first, then export from that file.</div>'
                          : '') +
                        '<div class="publish-card-actions">' +
                          (scope === "model"
                            ? ('<button type="button" class="lin-btn" data-pub-spec="doc">Word Spec (.doc)</button>' +
                               '<button type="button" class="lin-btn" data-pub-spec="md">Markdown (.md)</button>' +
                               '<button type="button" class="lin-btn" data-pub-spec="csv">Data Dictionary (.csv)</button>')
                            : ('<button type="button" class="lin-btn" data-export-catalog-md="1">Catalog Inventory (.md)</button>' +
                               '<button type="button" class="lin-btn" data-pub-gov-csv="1"' + (studio && anonChecked ? ' disabled title="Governance Backlog (.csv) does not anonymize. Download the anonymized HTML first, then export from that file."' : '') + '>Governance Backlog (.csv)</button>')) +
                        '</div>' +
                      '</div>' +
                    '</div>' +
                  '</div>' +
                '</div>';

            var selEl = modal.querySelector("#pubModelSelect");
            if (selEl) {
                selEl.addEventListener("change", function () {
                    meta.slug = selEl.value;
                    var mFound = models.find(function (m) { return m.slug === meta.slug; });
                    if (mFound) meta.name = mFound.name;
                    renderModalBody();
                });
            }
            var anonEl = modal.querySelector("#pubAnonChk");
            if (anonEl) {
                anonEl.addEventListener("change", function () {
                    anonChecked = !!anonEl.checked;
                    renderModalBody();
                    var nextAnon = modal.querySelector("#pubAnonChk");
                    if (nextAnon) { try { nextAnon.focus(); } catch (e) {} }
                });
            }
            var spInpEl = modal.querySelector("#pubSpUrlInput");
            var spBtnEl = modal.querySelector("#btnDirectPublishSp");
            if (spInpEl && spBtnEl) {
                spInpEl.addEventListener("input", function () {
                    var okUrl = /^https:\/\//i.test((spInpEl.value || "").trim());
                    spBtnEl.disabled = !okUrl;
                    spBtnEl.title = okUrl ? "" : "Paste a https:// SharePoint Document Library URL above first";
                });
            }
        }

        renderModalBody();
        modal.classList.add("is-open");

        modal.onclick = function (ev) {
            if (ev.target === modal || ev.target.closest("[data-close-publish]")) {
                modal.classList.remove("is-open");
                return;
            }
            var scBtn = ev.target.closest("[data-pub-scope]");
            if (scBtn) {
                scope = scBtn.getAttribute("data-pub-scope");
                if (scope === "model" && !meta.slug && models.length) {
                    meta.slug = models[0].slug || "";
                    meta.name = models[0].name || "";
                }
                renderModalBody();
                return;
            }
            var anonFlag = (modal.querySelector("#pubAnonChk") && modal.querySelector("#pubAnonChk").checked) ? "1" : "0";
            var curSlug = (modal.querySelector("#pubModelSelect") && modal.querySelector("#pubModelSelect").value) || meta.slug || "";

            var prBtn = ev.target.closest("[data-pub-print]");
            if (prBtn) {
                if (prBtn.disabled || (studio && anonFlag === "1")) return;
                var pMode = prBtn.getAttribute("data-pub-print");
                if (pMode === "catalog") {
                    runCleanPrint("exec");
                    return;
                }
                var pageMeta = getPageModelMeta();
                if (!pageMeta.isModelPage || (curSlug && pageMeta.slug !== curSlug)) {
                    var targetHref = (pageMeta.isModelPage ? (curSlug + ".html") : ("models/" + curSlug + ".html")) + "?autoprint=" + pMode;
                    modal.classList.remove("is-open");
                    window.PbiNavigate(targetHref);
                    return;
                }
                var chChecks = modal.querySelectorAll(".pub-ch-chk");
                if (chChecks.length) {
                    chChecks.forEach(function (chk) {
                        var sec = document.getElementById(chk.value);
                        if (!sec) return;
                        if (!chk.checked) sec.setAttribute("data-print-hide", "1");
                        else sec.removeAttribute("data-print-hide");
                    });
                }
                runCleanPrint(pMode);
                return;
            }

            var htmlBtn = ev.target.closest("[data-pub-html]");
            if (htmlBtn) {
                if (!studio || htmlBtn.disabled) return;
                var hKind = htmlBtn.getAttribute("data-pub-html");
                if (hKind === "model-single") {
                    window.location.href = "/api/export-site?format=single&model=" + encodeURIComponent(curSlug) + "&anonymous=" + anonFlag;
                } else if (hKind === "catalog-zip") {
                    window.location.href = "/api/export-site?format=zip&anonymous=" + anonFlag;
                } else {
                    window.location.href = "/api/export-site?format=single&anonymous=" + anonFlag;
                }
                return;
            }

            var dlSpBtn = ev.target.closest("#btnDownloadSpFile");
            if (dlSpBtn) {
                if (!studio || dlSpBtn.disabled) return;
                var useAspx = (modal.querySelector("#pubSpAspxChk") && modal.querySelector("#pubSpAspxChk").checked) ? "1" : "0";
                var qModel = (scope === "model" && curSlug) ? ("&model=" + encodeURIComponent(curSlug)) : "";
                window.location.href = "/api/export-site?format=single&aspx=" + useAspx + "&anonymous=" + anonFlag + qModel;
                return;
            }

            var pubSpBtn = ev.target.closest("#btnDirectPublishSp");
            if (pubSpBtn) {
                var urlInp = modal.querySelector("#pubSpUrlInput");
                var statusBox = modal.querySelector("#pubSpStatus");
                var spTarget = (urlInp && urlInp.value || "").trim();
                if (!spTarget) {
                    if (statusBox) {
                        statusBox.style.display = "block";
                        statusBox.style.color = "var(--bad)";
                        statusBox.innerHTML = "Paste a SharePoint Document Library folder URL first (e.g. <code>https://tenant.sharepoint.com/sites/BI/Shared%20Documents</code>).";
                    }
                    return;
                }
                safeSet("pbidoc-v11-sp-url", spTarget);
                savedSpUrl = spTarget;
                var aspxBool = !!(modal.querySelector("#pubSpAspxChk") && modal.querySelector("#pubSpAspxChk").checked);
                pubSpBtn.disabled = true;
                if (statusBox) {
                    statusBox.style.display = "block";
                    statusBox.style.color = "var(--fg)";
                    statusBox.innerHTML = "Authenticating via Windows / Edge SSO &amp; uploading to SharePoint Online...";
                }
                fetch("/api/publish-sharepoint", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                        target_url: spTarget,
                        scope: scope,
                        model_slug: (scope === "model" ? curSlug : ""),
                        anonymous: anonFlag === "1",
                        aspx: aspxBool
                    })
                }).then(function (r) { return r.json(); }).then(function (res) {
                    pubSpBtn.disabled = false;
                    if (!statusBox) return;
                    if (res.ok) {
                        statusBox.style.color = "var(--ok)";
                        statusBox.innerHTML = "<b>Published to SharePoint!</b> (" + (res.size_kb || 0) + " KB) &bull; <a href='" + String(res.web_url || spTarget).replace(/'/g, "%27") + "' target='_blank' rel='noopener' style='font-weight:700;color:var(--accent)'>Open on SharePoint &rarr;</a>";
                    } else {
                        statusBox.style.color = "var(--bad)";
                        statusBox.innerHTML = "<b>SharePoint upload failed:</b> " + String(res.error || "Unknown error").replace(/</g, "&lt;");
                    }
                }).catch(function (err) {
                    pubSpBtn.disabled = false;
                    if (statusBox) {
                        statusBox.style.color = "var(--bad)";
                        statusBox.textContent = "Network error: " + err;
                    }
                });
                return;
            }

            var specBtn = ev.target.closest("[data-pub-spec]");
            if (specBtn) {
                exportModelHandover(curSlug, specBtn.getAttribute("data-pub-spec"));
                return;
            }

            var govCsvBtn = ev.target.closest("[data-pub-gov-csv]");
            if (govCsvBtn) {
                if (govCsvBtn.disabled || (studio && anonFlag === "1")) return;
                exportGovernanceCsv();
                return;
            }
        };
    }

    // Reveal Studio-only links only when served by local Studio HTTP server, and support ?autoprint=exec|full
    document.addEventListener("DOMContentLoaded", function () {
        if (isStudioServer()) {
            document.querySelectorAll(".studio-only-link").forEach(function (el) {
                el.style.display = "";
            });
        }
        try {
            var params = new URLSearchParams(location.search || (window.PBIDOC_SHELL && window.PBIDOC_SHELL.query) || "");
            var ap = params.get("autoprint");
            if (ap === "exec" || ap === "full") {
                if (!window.PBIDOC_SHELL && window.history && typeof window.history.replaceState === "function") {
                    params.delete("autoprint");
                    var cleanQs = params.toString();
                    window.history.replaceState({}, document.title, location.pathname + (cleanQs ? ("?" + cleanQs) : "") + location.hash);
                }
                setTimeout(function () { runCleanPrint(ap); }, 260);
            }
        } catch (e) {}
    });

    function _csCommentJs(val) {
        var s = String(val || "");
        var out = "";
        for (var i = 0; i < s.length; i++) {
            var c = s.charCodeAt(i);
            if (c < 0x20 || c === 0x7F || c === 0x0085 || c === 0x2028 || c === 0x2029) {
                out += " ";
            } else {
                out += s.charAt(i);
            }
        }
        return out;
    }

    function _csEscapeJs(val) {
        var s = String(val || "");
        var out = "";
        for (var i = 0; i < s.length; i++) {
            var ch = s.charAt(i);
            var c = s.charCodeAt(i);
            if (ch === "\\") out += "\\\\";
            else if (ch === '"') out += '\\"';
            else if (c === 0x0D) out += "\\r";
            else if (c === 0x0A) out += "\\n";
            else if (c === 0x09) out += "\\t";
            else if (c === 0x00) out += "\\0";
            else if (c < 0x20 || c === 0x7F || c === 0x0085 || c === 0x2028 || c === 0x2029) {
                var hx = c.toString(16);
                while (hx.length < 4) hx = "0" + hx;
                out += "\\u" + hx;
            } else {
                out += ch;
            }
        }
        return out;
    }
    window.PbiCsEscape = _csEscapeJs;
    window.PbiCsCommentSanitize = _csCommentJs;

    function _escHtmlJs(val) {
        return String(val || "")
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;");
    }

    function _fmtBytesJs(b) {
        var n = Number(b || 0);
        if (n >= 1024 * 1024) return (n / (1024 * 1024)).toFixed(2) + " MB";
        if (n >= 1024) return (n / 1024).toFixed(1) + " KB";
        return n + " B";
    }

    function buildCleanupCsxScript(data, selCols, selMeas, action) {
        var act = action === "delete" ? "delete" : "hide";
        var modelName = _csCommentJs(data.model || "Model");
        var wsName = _csCommentJs(data.workspace || "");
        var depTag = "[Deprecated by pbi-doc-generator audit]";
        var lines = [
            "// ============================================================================",
            "// pbi-doc-generator Tabular Editor 2/3 Cleanup Script (.csx)",
            "// Model:           " + modelName,
            "// Workspace:       " + wsName,
            "// Action:          " + act.toUpperCase(),
            "// Scanned Reports: " + (data.scanned_reports || 0) + " of " + (data.total_reports || 0) + " bound report(s)",
            "// Target Measures: " + selMeas.length + " (ordered leaf-first for dependency safety)",
            "// Target Columns:  " + selCols.length,
            "// ============================================================================",
            "// SAFETY CHECKLIST BEFORE EXECUTION:",
            "// 1. Verify unscanned workspaces, Analyze in Excel workbooks, Paginated Reports, and downstream composite models.",
            "// 2. Back up your semantic model (.bim / .pbip) or commit to Git first.",
            "// 3. Prefer Hide before permanently deleting fields.",
            "// ============================================================================",
            "",
            "int affectedMeasures = 0;",
            "int affectedColumns = 0;",
            'string deprecationTag = "' + _csEscapeJs(depTag) + '";',
            ""
        ];

        if (selMeas.length) {
            lines.push("// --- Unused DAX Measures (leaf-first dependency order) ---");
            selMeas.forEach(function (m) {
                var tEsc = _csEscapeJs(m.table);
                var nEsc = _csEscapeJs(m.name);
                lines.push('if (Model.Tables.Contains("' + tEsc + '") && Model.Tables["' + tEsc + '"].Measures.Contains("' + nEsc + '"))');
                lines.push("{");
                lines.push('    var m = Model.Tables["' + tEsc + '"].Measures["' + nEsc + '"];');
                if (act === "hide") {
                    lines.push("    m.IsHidden = true;");
                    lines.push("    if (string.IsNullOrEmpty(m.Description) || !m.Description.Contains(deprecationTag))");
                    lines.push("    {");
                    lines.push('        m.Description = string.IsNullOrEmpty(m.Description) ? deprecationTag : m.Description + "\\n" + deprecationTag;');
                    lines.push("    }");
                } else {
                    lines.push("    m.Delete();");
                }
                lines.push("    affectedMeasures++;");
                lines.push("}");
                lines.push("");
            });
        }

        if (selCols.length) {
            lines.push("// --- Unused Columns ---");
            selCols.forEach(function (c) {
                var tEsc = _csEscapeJs(c.table);
                var nEsc = _csEscapeJs(c.name);
                lines.push('if (Model.Tables.Contains("' + tEsc + '") && Model.Tables["' + tEsc + '"].Columns.Contains("' + nEsc + '"))');
                lines.push("{");
                lines.push('    var c = Model.Tables["' + tEsc + '"].Columns["' + nEsc + '"];');
                if (act === "hide") {
                    lines.push("    c.IsHidden = true;");
                    lines.push("    if (string.IsNullOrEmpty(c.Description) || !c.Description.Contains(deprecationTag))");
                    lines.push("    {");
                    lines.push('        c.Description = string.IsNullOrEmpty(c.Description) ? deprecationTag : c.Description + "\\n" + deprecationTag;');
                    lines.push("    }");
                } else {
                    lines.push("    c.Delete();");
                }
                lines.push("    affectedColumns++;");
                lines.push("}");
                lines.push("");
            });
        }

        lines.push('Info("Cleanup (" + "' + act.toUpperCase() + '" + ") complete: " + affectedMeasures + " measure(s) and " + affectedColumns + " column(s) updated.");');
        return lines.join("\n") + "\n";
    }

    function openCleanupDialog(initialScope, triggerEl) {
        var tag = document.getElementById("cleanupDialogData");
        if (!tag) return;
        var data;
        try { data = JSON.parse(tag.textContent || "{}"); } catch (e) { return; }
        var cols = Array.isArray(data.columns) ? data.columns : [];
        var meas = Array.isArray(data.measures) ? data.measures : [];
        if (!cols.length && !meas.length) return;

        var returnFocusEl = triggerEl || document.activeElement;
        var modal = document.getElementById("pbiCleanupModal");
        if (!modal) {
            modal = document.createElement("div");
            modal.id = "pbiCleanupModal";
            modal.className = "pbi-modal-backdrop";
            modal.setAttribute("data-print-hide", "1");
            document.body.appendChild(modal);
        }

        var selectedCols = new Set();
        var selectedMeas = new Set();
        var action = "hide";
        var deleteConfirmed = false;
        var statusMsg = "";
        var statusTone = "";
        var fallbackScript = "";

        function applyPreset(scopeKey) {
            selectedCols.clear();
            selectedMeas.clear();
            if (scopeKey === "columns") {
                cols.forEach(function (_, i) { selectedCols.add(i); });
                if (!cols.length) meas.forEach(function (_, i) { selectedMeas.add(i); });
            } else if (scopeKey === "measures") {
                meas.forEach(function (_, i) { selectedMeas.add(i); });
                if (!meas.length) cols.forEach(function (_, i) { selectedCols.add(i); });
            } else {
                cols.forEach(function (_, i) { selectedCols.add(i); });
                meas.forEach(function (_, i) { selectedMeas.add(i); });
            }
            deleteConfirmed = false;
            statusMsg = "";
            fallbackScript = "";
        }

        applyPreset(initialScope || "both");

        function getSelectedLists() {
            var sCols = [];
            cols.forEach(function (c, i) { if (selectedCols.has(i)) sCols.push(c); });
            var sMeas = [];
            meas.forEach(function (m, i) { if (selectedMeas.has(i)) sMeas.push(m); });
            return { cols: sCols, meas: sMeas };
        }

        function getMissingDependents(lists) {
            var selRefs = new Set();
            lists.cols.forEach(function (c) { if (c.ref) selRefs.add(c.ref); });
            lists.meas.forEach(function (m) { if (m.ref) selRefs.add(m.ref); });
            var missing = [];
            var seenMiss = new Set();
            lists.cols.concat(lists.meas).forEach(function (item) {
                (item.dependents || []).forEach(function (depRef) {
                    if (depRef && !selRefs.has(depRef) && !seenMiss.has(depRef)) {
                        seenMiss.add(depRef);
                        missing.push(depRef);
                    }
                });
            });
            return missing;
        }

        function selectMissingDependents() {
            var lists = getSelectedLists();
            var missing = new Set(getMissingDependents(lists));
            cols.forEach(function (c, i) { if (missing.has(c.ref)) selectedCols.add(i); });
            meas.forEach(function (m, i) { if (missing.has(m.ref)) selectedMeas.add(i); });
            deleteConfirmed = false;
            statusMsg = "";
            fallbackScript = "";
            syncCheckboxesFromSets();
        }

        function currentScript() {
            var lists = getSelectedLists();
            return buildCleanupCsxScript(data, lists.cols, lists.meas, action);
        }

        function currentFilename() {
            return "cleanup_" + slugFile(data.slug || data.model || "model") + "_" + action + ".csx";
        }

        function closeDialog() {
            modal.classList.remove("is-open");
            document.removeEventListener("keydown", onKeyDown, true);
            if (returnFocusEl && typeof returnFocusEl.focus === "function") {
                try { returnFocusEl.focus(); } catch (e) {}
            }
        }

        function onKeyDown(ev) {
            if (!modal.classList.contains("is-open")) return;
            if (ev.key === "Escape") {
                ev.preventDefault();
                ev.stopPropagation();
                closeDialog();
                return;
            }
            if (ev.key === "Tab") {
                var dlg = modal.querySelector(".pbi-modal");
                if (!dlg) return;
                var focusables = Array.from(
                    dlg.querySelectorAll('button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])')
                ).filter(function (el) { return el.offsetParent !== null; });
                if (!focusables.length) return;
                var first = focusables[0];
                var last = focusables[focusables.length - 1];
                if (ev.shiftKey) {
                    if (document.activeElement === first || !dlg.contains(document.activeElement)) {
                        ev.preventDefault();
                        last.focus();
                    }
                } else {
                    if (document.activeElement === last || !dlg.contains(document.activeElement)) {
                        ev.preventDefault();
                        first.focus();
                    }
                }
            }
        }

        function updateDynamicParts() {
            var lists = getSelectedLists();
            var totalSel = lists.cols.length + lists.meas.length;
            var cntEl = modal.querySelector("#cleanupSelSummary");
            if (cntEl) {
                cntEl.textContent = "Selected: " + lists.cols.length + " column" + (lists.cols.length === 1 ? "" : "s") +
                    ", " + lists.meas.length + " measure" + (lists.meas.length === 1 ? "" : "s");
            }
            var ramEl = modal.querySelector("#cleanupRamLine");
            if (ramEl) {
                if (data.ram_savings_applicable) {
                    var sumBytes = 0;
                    lists.cols.forEach(function (c) { if (c.ram_eligible && c.size_bytes) sumBytes += Number(c.size_bytes); });
                    if (sumBytes > 0) {
                        var mbTxt = (sumBytes / (1024 * 1024)).toFixed(2);
                        ramEl.style.display = "";
                        ramEl.textContent = "Estimated Import/Dual RAM savings for selected columns: up to " + mbTxt + " MB (upper bound; actual savings depend on dictionary overlap).";
                    } else {
                        ramEl.style.display = "none";
                        ramEl.textContent = "";
                    }
                } else {
                    ramEl.style.display = "none";
                }
            }
            var missingDeps = (action === "delete") ? getMissingDependents(lists) : [];
            var depWarnEl = modal.querySelector("#cleanupDepWarn");
            var depListEl = modal.querySelector("#cleanupDepList");
            if (depWarnEl && depListEl) {
                if (missingDeps.length > 0) {
                    depListEl.textContent = missingDeps.join(", ");
                    depWarnEl.classList.add("is-visible");
                } else {
                    depListEl.textContent = "";
                    depWarnEl.classList.remove("is-visible");
                }
            }

            var delBox = modal.querySelector("#cleanupDeleteConfirmWrap");
            var delChk = modal.querySelector("#cleanupDeleteConfirmChk");
            if (delBox) delBox.style.display = (action === "delete") ? "flex" : "none";
            if (delChk) delChk.checked = deleteConfirmed;

            modal.querySelectorAll(".cleanup-choice-card").forEach(function (card) {
                card.classList.toggle("is-selected", card.getAttribute("data-choice-val") === action);
            });
            modal.querySelectorAll('input[name="cleanupActionRadio"]').forEach(function (r) {
                r.checked = (r.value === action);
            });

            var canRun = totalSel > 0 && (action === "hide" || (deleteConfirmed && missingDeps.length === 0));
            var copyBtn = modal.querySelector("#cleanupCopyBtn");
            var dlBtn = modal.querySelector("#cleanupDownloadBtn");
            if (copyBtn) copyBtn.disabled = !canRun;
            if (dlBtn) dlBtn.disabled = !canRun;

            var stEl = modal.querySelector("#cleanupStatus");
            if (stEl) {
                stEl.className = "cleanup-status" + (statusMsg ? (" is-visible" + (statusTone ? (" is-" + statusTone) : "")) : "");
                stEl.textContent = statusMsg;
            }
            var fbWrap = modal.querySelector("#cleanupFallbackWrap");
            var fbTxt = modal.querySelector("#cleanupFallbackText");
            if (fbWrap && fbTxt) {
                if (fallbackScript) {
                    fbWrap.classList.add("is-visible");
                    fbTxt.value = fallbackScript;
                } else {
                    fbWrap.classList.remove("is-visible");
                    fbTxt.value = "";
                }
            }
        }

        function syncCheckboxesFromSets() {
            modal.querySelectorAll('input[data-cl-col]').forEach(function (inp) {
                inp.checked = selectedCols.has(parseInt(inp.getAttribute("data-cl-col"), 10));
            });
            modal.querySelectorAll('input[data-cl-meas]').forEach(function (inp) {
                inp.checked = selectedMeas.has(parseInt(inp.getAttribute("data-cl-meas"), 10));
            });
            updateDynamicParts();
        }

        var colRowsHtml = [];
        cols.forEach(function (c, i) {
            var szBadge = (data.ram_savings_applicable && c.ram_eligible && c.size_bytes > 0)
                ? ('<span class="badge">' + _escHtmlJs(_fmtBytesJs(c.size_bytes)) + '</span>')
                : "";
            colRowsHtml.push(
                '<div class="cleanup-field-item">' +
                  '<label><input type="checkbox" data-cl-col="' + i + '"' + (selectedCols.has(i) ? " checked" : "") + '> ' +
                  '<span class="badge badge-dim">Column</span> <code>' + _escHtmlJs(c.ref || (c.table + "[" + c.name + "]")) + '</code></label>' +
                  szBadge +
                '</div>'
            );
        });
        var measRowsHtml = [];
        meas.forEach(function (m, i) {
            measRowsHtml.push(
                '<div class="cleanup-field-item">' +
                  '<label><input type="checkbox" data-cl-meas="' + i + '"' + (selectedMeas.has(i) ? " checked" : "") + '> ' +
                  '<span class="badge badge-accent">Measure</span> <code>' + _escHtmlJs(m.ref || (m.table + "[" + m.name + "]")) + '</code></label>' +
                '</div>'
            );
        });
        // Show the preselected type first in the list
        var fieldRowsHtml = (initialScope === "measures")
            ? measRowsHtml.concat(colRowsHtml)
            : colRowsHtml.concat(measRowsHtml);

        var caveatsHtml = (data.caveats || []).map(function (cv) {
            return "<li>" + _escHtmlJs(cv) + "</li>";
        }).join("");

        var presetBtns = [];
        if (cols.length) presetBtns.push('<button type="button" class="lin-btn" data-cl-preset="columns">Columns (' + cols.length + ')</button>');
        if (meas.length) presetBtns.push('<button type="button" class="lin-btn" data-cl-preset="measures">Measures (' + meas.length + ')</button>');
        if (cols.length && meas.length) presetBtns.push('<button type="button" class="lin-btn" data-cl-preset="both">Both (' + (cols.length + meas.length) + ')</button>');
        presetBtns.push('<button type="button" class="lin-btn" data-cl-preset="none">Clear</button>');

        modal.innerHTML =
            '<div class="pbi-modal cleanup-modal" role="dialog" aria-modal="true" aria-labelledby="cleanupModalTitle">' +
              '<div class="pbi-modal-hdr">' +
                '<div>' +
                  '<h3 id="cleanupModalTitle">Clean up unused fields</h3>' +
                  '<div style="font-size:12px;color:var(--fg-muted);margin-top:2px">' + _escHtmlJs(data.model || "Model") + ' &bull; Tabular Editor 2/3 (.csx) script generator</div>' +
                '</div>' +
                '<button type="button" class="pbi-modal-close-btn" id="cleanupCloseBtn" aria-label="Close dialog">&times; Close</button>' +
              '</div>' +
              '<div class="pbi-modal-body" id="cleanupModalBody">' +
                '<div class="cleanup-section">' +
                  '<div class="cleanup-section-title">' +
                    '<span>1. Fields to include</span>' +
                    '<span id="cleanupSelSummary" style="font-weight:600;color:var(--accent);font-size:12px"></span>' +
                  '</div>' +
                  '<div style="display:flex;gap:6px;flex-wrap:wrap">' + presetBtns.join("") + '</div>' +
                  '<div id="cleanupRamLine" class="cleanup-ram-line" style="display:none"></div>' +
                  '<div class="cleanup-field-list">' + fieldRowsHtml.join("") + '</div>' +
                '</div>' +

                '<div class="cleanup-section">' +
                  '<div class="cleanup-section-title"><span>2. What this scan cannot see</span></div>' +
                  '<ul class="caveat-list">' + caveatsHtml + '</ul>' +
                '</div>' +

                '<div class="cleanup-section">' +
                  '<div class="cleanup-section-title"><span>3. Action: Hide or Delete</span></div>' +
                  '<div class="cleanup-choice-group">' +
                    '<label class="cleanup-choice-card is-selected" data-choice-val="hide">' +
                      '<input type="radio" name="cleanupActionRadio" value="hide" checked style="margin-top:2px">' +
                      '<span><b>Hide (Recommended)</b><br><span style="color:var(--fg-muted);font-size:11.5px">Sets IsHidden = true and marks Description as deprecated. Easy to reverse if a user reports a hidden dependency.</span></span>' +
                    '</label>' +
                    '<label class="cleanup-choice-card is-danger" data-choice-val="delete">' +
                      '<input type="radio" name="cleanupActionRadio" value="delete" style="margin-top:2px">' +
                      '<span><b>Delete (Permanent)</b><br><span style="color:var(--fg-muted);font-size:11.5px">Permanently removes selected fields from the model. Measures are ordered leaf-first.</span></span>' +
                    '</label>' +
                  '</div>' +
                  '<div id="cleanupDepWarn" class="cleanup-dep-warn" role="alert">' +
                    '<div><b>Delete blocked:</b> these dependent field(s) would break if left in the model: <code id="cleanupDepList"></code></div>' +
                    '<div><button type="button" class="lin-btn" id="cleanupSelectDepsBtn">Also select dependent fields</button></div>' +
                  '</div>' +
                  '<label id="cleanupDeleteConfirmWrap" class="cleanup-delete-confirm" style="display:none">' +
                    '<input type="checkbox" id="cleanupDeleteConfirmChk" style="margin-top:2px">' +
                    '<span>I understand that permanent deletion cannot be undone and I have verified Analyze in Excel, Paginated Reports, and downstream composite models.</span>' +
                  '</label>' +
                '</div>' +

                '<div class="cleanup-section" style="margin-bottom:0">' +
                  '<div class="cleanup-section-title"><span>4. How to run in Tabular Editor</span></div>' +
                  '<ol class="cleanup-steps">' +
                    '<li>Back up your semantic model (<code>.pbip</code> / <code>.bim</code>) or commit to Git first.</li>' +
                    '<li>Open the model in Tabular Editor 2 or 3 and open the <b>C# Script</b> tab.</li>' +
                    '<li>Load the downloaded <code>.csx</code> file or paste the copied script, review the target list, and click <b>Run</b> (F5).</li>' +
                  '</ol>' +
                '</div>' +
              '</div>' +
              '<div class="pbi-modal-ftr">' +
                '<div class="cleanup-footer">' +
                  '<button type="button" class="lin-btn" id="cleanupCancelBtn">Cancel</button>' +
                  '<div style="display:flex;gap:8px;flex-wrap:wrap">' +
                    '<button type="button" class="lin-btn" id="cleanupCopyBtn">Copy script</button>' +
                    '<button type="button" class="publish-top-btn" id="cleanupDownloadBtn">Download script</button>' +
                  '</div>' +
                '</div>' +
                '<div id="cleanupStatus" class="cleanup-status" role="status" aria-live="polite"></div>' +
                '<div id="cleanupFallbackWrap" class="cleanup-fallback-wrap">' +
                  '<label for="cleanupFallbackText" style="display:block;font-size:12px;font-weight:650;margin-bottom:4px">Select all and copy (Ctrl+A, Ctrl+C):</label>' +
                  '<textarea id="cleanupFallbackText" class="cleanup-fallback-area" readonly></textarea>' +
                '</div>' +
              '</div>' +
            '</div>';

        updateDynamicParts();
        modal.classList.add("is-open");
        document.addEventListener("keydown", onKeyDown, true);

        var bodyScrollEl = modal.querySelector("#cleanupModalBody");
        if (bodyScrollEl) bodyScrollEl.scrollTop = 0;
        var cancelBtn = modal.querySelector("#cleanupCancelBtn");
        if (cancelBtn) {
            try { cancelBtn.focus({ preventScroll: true }); } catch (e) {
                try { cancelBtn.focus(); } catch (e2) {}
            }
        }
        if (bodyScrollEl) bodyScrollEl.scrollTop = 0;

        modal.onchange = function (ev) {
            var colChk = ev.target.closest("input[data-cl-col]");
            if (colChk) {
                var ci = parseInt(colChk.getAttribute("data-cl-col"), 10);
                if (colChk.checked) selectedCols.add(ci); else selectedCols.delete(ci);
                deleteConfirmed = false;
                statusMsg = "";
                fallbackScript = "";
                updateDynamicParts();
                return;
            }
            var measChk = ev.target.closest("input[data-cl-meas]");
            if (measChk) {
                var mi = parseInt(measChk.getAttribute("data-cl-meas"), 10);
                if (measChk.checked) selectedMeas.add(mi); else selectedMeas.delete(mi);
                deleteConfirmed = false;
                statusMsg = "";
                fallbackScript = "";
                updateDynamicParts();
                return;
            }
            var actRad = ev.target.closest('input[name="cleanupActionRadio"]');
            if (actRad) {
                action = actRad.value === "delete" ? "delete" : "hide";
                deleteConfirmed = false;
                statusMsg = "";
                fallbackScript = "";
                updateDynamicParts();
                return;
            }
            if (ev.target && ev.target.id === "cleanupDeleteConfirmChk") {
                deleteConfirmed = !!ev.target.checked;
                updateDynamicParts();
            }
        };

        modal.onclick = function (ev) {
            if (ev.target === modal || ev.target.closest("#cleanupCloseBtn") || ev.target.closest("#cleanupCancelBtn")) {
                closeDialog();
                return;
            }
            if (ev.target.closest("#cleanupSelectDepsBtn")) {
                selectMissingDependents();
                return;
            }
            var pBtn = ev.target.closest("[data-cl-preset]");
            if (pBtn) {
                var pk = pBtn.getAttribute("data-cl-preset");
                if (pk === "none") {
                    selectedCols.clear();
                    selectedMeas.clear();
                    deleteConfirmed = false;
                    statusMsg = "";
                    fallbackScript = "";
                } else {
                    applyPreset(pk);
                }
                syncCheckboxesFromSets();
                return;
            }
            if (ev.target.closest("#cleanupCopyBtn")) {
                var scriptTxt = currentScript();
                var lists = getSelectedLists();
                var nTotal = lists.cols.length + lists.meas.length;
                var showCopyFallback = function () {
                    statusMsg = "Clipboard access is blocked in this browser context. Select and copy the script below.";
                    statusTone = "warn";
                    fallbackScript = scriptTxt;
                    updateDynamicParts();
                    var ta = modal.querySelector("#cleanupFallbackText");
                    if (ta) { try { ta.focus(); ta.select(); } catch (e) {} }
                };
                if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
                    navigator.clipboard.writeText(scriptTxt).then(function () {
                        statusMsg = "Copied " + action.toUpperCase() + " script to clipboard (" + nTotal + " field" + (nTotal === 1 ? "" : "s") + ").";
                        statusTone = "ok";
                        fallbackScript = "";
                        updateDynamicParts();
                    }).catch(showCopyFallback);
                } else {
                    showCopyFallback();
                }
                return;
            }
            if (ev.target.closest("#cleanupDownloadBtn")) {
                var dlScript = currentScript();
                var dlName = currentFilename();
                var dlLists = getSelectedLists();
                var dlN = dlLists.cols.length + dlLists.meas.length;
                try {
                    if (typeof Blob === "undefined" || typeof URL === "undefined" || typeof URL.createObjectURL !== "function") {
                        throw new Error("Download API unavailable");
                    }
                    triggerDownload(dlName, "text/plain;charset=utf-8", dlScript);
                    statusMsg = "Downloaded " + dlName + " (" + dlN + " field" + (dlN === 1 ? "" : "s") + "). If your browser blocked the download, use Copy script.";
                    statusTone = "ok";
                    fallbackScript = "";
                    updateDynamicParts();
                } catch (dlErr) {
                    statusMsg = "File download is blocked in this browser context. Select and copy the script below.";
                    statusTone = "warn";
                    fallbackScript = dlScript;
                    updateDynamicParts();
                    var ta2 = modal.querySelector("#cleanupFallbackText");
                    if (ta2) { try { ta2.focus(); ta2.select(); } catch (e) {} }
                }
            }
        };
    }

    function getActiveHelpViewKey() {
        var meta = getPageModelMeta();
        if (meta.isModelPage) return "model";
        var actTab = document.querySelector(".top-tab.active");
        if (actTab) {
            var tid = actTab.getAttribute("data-tab") || "tab-portfolio";
            return tid;
        }
        return "tab-portfolio";
    }

    function openHelpDrawer(triggerEl) {
        var hData = window.PBI_HELP_DATA;
        if (!hData) return;
        var returnFocusEl = triggerEl || document.activeElement;
        var isStandalone = document.documentElement.getAttribute("data-standalone-model") === "1";
        var meta = getPageModelMeta();
        var guideBase = meta.isModelPage ? "../guide.html" : "guide.html";
        var viewKey = getActiveHelpViewKey();
        var viewObj = (hData.views && hData.views[viewKey]) || (hData.views && hData.views["tab-portfolio"]) || { title: "Help", summary: "", bullets: [], guide_links: [] };

        var backdrop = document.getElementById("pbiHelpBackdrop");
        if (!backdrop) {
            backdrop = document.createElement("div");
            backdrop.id = "pbiHelpBackdrop";
            backdrop.setAttribute("data-print-hide", "1");
            document.body.appendChild(backdrop);
        }

        var bulletsHtml = (viewObj.bullets || []).map(function (b) { return "<li>" + _escHtmlJs(b) + "</li>"; }).join("");
        var gLinksHtml = "";
        if (!isStandalone) {
            var lnks = (viewObj.guide_links || []).map(function (gl) {
                return '<a class="lin-btn help-guide-link" href="' + _escHtmlJs(guideBase + "#" + gl.anchor) + '" style="text-decoration:none">' + _escHtmlJs(gl.label) + ' &rarr;</a>';
            });
            lnks.push('<a class="publish-top-btn help-guide-link" href="' + _escHtmlJs(guideBase) + '" style="text-decoration:none">Open full guide &rarr;</a>');
            gLinksHtml = '<div class="help-guide-link-row">' + lnks.join("") + '</div>';
        }

        var legendsHtml = "";
        if (hData.legends) {
            ["star_schema", "lineage", "xray"].forEach(function (lk) {
                var lg = hData.legends[lk];
                if (!lg) return;
                var items = (lg.items || []).map(function (it) {
                    var dot = it.swatch
                        ? ('<span class="legend-dot is-' + _escHtmlJs(it.swatch) + '" style="margin-right:6px;vertical-align:middle"></span>')
                        : "";
                    return '<li>' + dot + '<b>' + _escHtmlJs(it.label) + ':</b> ' + _escHtmlJs(it.desc) + '</li>';
                }).join("");
                legendsHtml += '<div style="margin-bottom:10px"><div style="font-weight:700;font-size:12.5px;margin-bottom:4px">' + _escHtmlJs(lg.title) + '</div><ul style="list-style:none;padding:0;margin:0;display:grid;gap:4px;font-size:12px">' + items + '</ul></div>';
            });
        }

        var glossHtml = (hData.glossary || []).map(function (g) {
            return '<li><b>' + _escHtmlJs(g.term) + ':</b> ' + _escHtmlJs(g.def) + '</li>';
        }).join("");

        backdrop.innerHTML =
            '<div class="help-drawer" role="dialog" aria-modal="true" aria-labelledby="helpDrawerTitle">' +
              '<div class="help-drawer-hdr">' +
                '<h3 id="helpDrawerTitle">Help: ' + _escHtmlJs(viewObj.title) + '</h3>' +
                '<button type="button" class="pbi-modal-close-btn" id="helpDrawerCloseBtn" aria-label="Close help">&times; Close</button>' +
              '</div>' +
              '<div class="help-drawer-body" id="helpDrawerBody">' +
                '<section class="help-sec">' +
                  '<h4>This view</h4>' +
                  '<p>' + _escHtmlJs(viewObj.summary || "") + '</p>' +
                  '<ul>' + bulletsHtml + '</ul>' +
                  gLinksHtml +
                '</section>' +
                '<section class="help-sec">' +
                  '<h4>Legend</h4>' +
                  legendsHtml +
                '</section>' +
                '<section class="help-sec">' +
                  '<h4>Glossary</h4>' +
                  '<ul style="list-style:none;padding:0;margin:0;display:grid;gap:6px;font-size:12px">' + glossHtml + '</ul>' +
                '</section>' +
              '</div>' +
            '</div>';

        function closeHelp() {
            backdrop.classList.remove("is-open");
            document.removeEventListener("keydown", onHelpKey, true);
            if (returnFocusEl && typeof returnFocusEl.focus === "function") {
                try { returnFocusEl.focus(); } catch (e) {}
            }
        }

        function onHelpKey(ev) {
            if (!backdrop.classList.contains("is-open")) return;
            if (ev.key === "Escape") {
                ev.preventDefault();
                ev.stopPropagation();
                closeHelp();
                return;
            }
            if (ev.key === "Tab") {
                var dr = backdrop.querySelector(".help-drawer");
                if (!dr) return;
                var fcs = Array.from(dr.querySelectorAll('button:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])')).filter(function (el) { return el.offsetParent !== null; });
                if (!fcs.length) return;
                if (ev.shiftKey) {
                    if (document.activeElement === fcs[0] || !dr.contains(document.activeElement)) { ev.preventDefault(); fcs[fcs.length - 1].focus(); }
                } else {
                    if (document.activeElement === fcs[fcs.length - 1] || !dr.contains(document.activeElement)) { ev.preventDefault(); fcs[0].focus(); }
                }
            }
        }

        backdrop.classList.add("is-open");
        document.addEventListener("keydown", onHelpKey, true);
        var bBody = backdrop.querySelector("#helpDrawerBody");
        if (bBody) bBody.scrollTop = 0;
        var closeBtn = backdrop.querySelector("#helpDrawerCloseBtn");
        if (closeBtn) {
            try { closeBtn.focus({ preventScroll: true }); } catch (e) { try { closeBtn.focus(); } catch (e2) {} }
        }

        backdrop.onclick = function (ev) {
            if (ev.target === backdrop || ev.target.closest("#helpDrawerCloseBtn")) {
                closeHelp();
                return;
            }
            var gA = ev.target.closest("a.help-guide-link");
            if (gA && window.PBIDOC_SHELL && typeof window.PBIDOC_SHELL.nav === "function") {
                ev.preventDefault();
                var href = gA.getAttribute("href") || "";
                closeHelp();
                window.PbiNavigate(href);
            }
        };
    }

    // 4 Info Popovers (open on click / Enter / Space; close on Escape, outside click, or focus elsewhere)
    (function initInfoPopoversAndIntros() {
        var popCard = null;
        var activeTrigger = null;

        function closePopover(restoreFocus) {
            if (popCard) popCard.classList.remove("is-open");
            if (activeTrigger) {
                activeTrigger.setAttribute("aria-expanded", "false");
                if (restoreFocus) { try { activeTrigger.focus(); } catch (e) {} }
                activeTrigger = null;
            }
        }

        function showPopover(btn) {
            var hData = window.PBI_HELP_DATA;
            if (!hData || !hData.popovers) return;
            var key = btn.getAttribute("data-info-pop");
            var info = hData.popovers[key];
            if (!info) return;
            if (!popCard) {
                popCard = document.createElement("div");
                popCard.id = "pbiInfoPopover";
                popCard.className = "info-popover-card";
                popCard.setAttribute("role", "tooltip");
                popCard.setAttribute("data-print-hide", "1");
                document.body.appendChild(popCard);
            }
            if (activeTrigger && activeTrigger !== btn) activeTrigger.setAttribute("aria-expanded", "false");
            activeTrigger = btn;
            btn.setAttribute("aria-expanded", "true");
            popCard.innerHTML = "<h5>" + _escHtmlJs(info.title) + "</h5><p>" + _escHtmlJs(info.body) + "</p>";
            popCard.style.visibility = "hidden";
            popCard.classList.add("is-open");
            var r = btn.getBoundingClientRect();
            var popRect = popCard.getBoundingClientRect();
            var popH = popRect.height || popCard.offsetHeight || 120;
            var popW = popRect.width || popCard.offsetWidth || 320;
            var pad = 8;
            var top;
            if (r.bottom + pad + popH <= window.innerHeight - pad) {
                top = r.bottom + pad;
            } else if (r.top - pad - popH >= pad) {
                top = r.top - pad - popH;
            } else {
                top = Math.max(pad, Math.min(window.innerHeight - popH - pad, r.bottom + pad));
            }
            var left = Math.max(pad, Math.min(window.innerWidth - popW - pad, r.left - 12));
            popCard.style.top = Math.round(top) + "px";
            popCard.style.left = Math.round(left) + "px";
            popCard.style.visibility = "";
        }

        document.addEventListener("click", function (ev) {
            var btn = ev.target.closest("[data-info-pop]");
            if (btn) {
                ev.preventDefault();
                ev.stopPropagation();
                if (activeTrigger === btn && popCard && popCard.classList.contains("is-open")) {
                    closePopover(false);
                } else {
                    showPopover(btn);
                }
                return;
            }
            if (popCard && popCard.classList.contains("is-open") && !popCard.contains(ev.target)) {
                closePopover(false);
            }
        });
        document.addEventListener("focusin", function (ev) {
            if (!popCard || !popCard.classList.contains("is-open")) return;
            var t = ev.target;
            if (t && activeTrigger && t !== activeTrigger && !popCard.contains(t)) {
                closePopover(false);
            }
        });
        document.addEventListener("keydown", function (ev) {
            if (ev.key === "Escape" && popCard && popCard.classList.contains("is-open")) {
                ev.preventDefault();
                closePopover(true);
            }
        });

        // Collapsible intro strips with blocked-localStorage-safe persistence
        document.addEventListener("DOMContentLoaded", function () {
            document.querySelectorAll("details.help-intro-strip[data-intro-key]").forEach(function (det) {
                var k = det.getAttribute("data-intro-key");
                if (safeGet(k) === "closed") det.open = false;
                det.addEventListener("toggle", function () {
                    safeSet(k, det.open ? "open" : "closed");
                });
            });
        });
    })();

    document.addEventListener("keydown", function (e) {
        if (e.key === "Escape") {
            var m = document.getElementById("pbiPublishModal");
            if (m && m.classList.contains("is-open")) m.classList.remove("is-open");
        }
    });

    document.addEventListener("change", function (e) {
        var sw = e.target.closest("select.model-switcher-select");
        if (sw && sw.value) {
            window.PbiNavigate(sw.value);
        }
    });

    // A jump to a table or measure must not end behind a fullscreen diagram
    window.PbiExitFullscreen = function (starOnly) {
        document.querySelectorAll(".star-shell.is-fullscreen button[data-star-fs]" + (starOnly ? "" : ", .lineage-app.is-fullscreen .lin-toggle-fs")).forEach(function (b) { b.click(); });
    };

    window.PbiApplyModelFilters = function () {
        var input = document.getElementById("modelQuickFilter");
        var q = input ? (input.value || "").toLowerCase().trim() : "";
        var activeColBtn = document.querySelector("[data-col-usage].active");
        var cMode = activeColBtn ? (activeColBtn.getAttribute("data-col-usage") || "all") : "all";
        var activeDaxBtn = document.querySelector("[data-dax-usage].active");
        var dMode = activeDaxBtn ? (activeDaxBtn.getAttribute("data-dax-usage") || "all") : "all";

        var colNote = document.getElementById("colUnusedScopeNote");
        if (colNote) colNote.classList.toggle("is-visible", cMode === "unused");
        var daxNote = document.getElementById("daxUnusedScopeNote");
        if (daxNote) daxNote.classList.toggle("is-visible", dMode === "unused");

        document.querySelectorAll("tr[data-column-usage]").forEach(function (row) {
            var cu = row.getAttribute("data-column-usage");
            var usageOk = (cMode === "all") || (cu === cMode);
            var textOk = !q || (row.getAttribute("data-searchable") || row.textContent || "").toLowerCase().indexOf(q) !== -1;
            row.style.display = (usageOk && textOk) ? "" : "none";
        });

        document.querySelectorAll("details.table-blueprint").forEach(function (det) {
            var colRows = Array.from(det.querySelectorAll("tr[data-column-usage]"));
            var tableTextMatch = !q || (det.getAttribute("data-searchable") || "").toLowerCase().indexOf(q) !== -1;
            if (q && tableTextMatch && colRows.length) {
                colRows.forEach(function (row) {
                    var cu = row.getAttribute("data-column-usage");
                    if ((cMode === "all") || (cu === cMode)) row.style.display = "";
                });
            }
            var anyColVis = colRows.some(function (r) { return r.style.display !== "none"; });
            var showDet = colRows.length
                ? ((cMode === "all" && !q) || anyColVis || (cMode === "all" && tableTextMatch))
                : (cMode === "all" && tableTextMatch);
            det.style.display = showDet ? "" : "none";
            if ((cMode !== "all" || q) && showDet) det.open = true;
        });

        document.querySelectorAll("[data-measure-usage]").forEach(function (el) {
            var u = el.getAttribute("data-measure-usage");
            var usageOk = (dMode === "all") || (u === dMode);
            var textOk = !q || (el.getAttribute("data-searchable") || el.textContent || "").toLowerCase().indexOf(q) !== -1;
            el.style.display = (usageOk && textOk) ? "" : "none";
        });
        document.querySelectorAll("details.dax-folder-details").forEach(function (f) {
            var anyVis = Array.from(f.querySelectorAll(".measure-card[data-measure-usage]")).some(function (c) { return c.style.display !== "none"; });
            f.style.display = ((dMode === "all" && !q) || anyVis) ? "" : "none";
            if ((dMode !== "all" || q) && anyVis) f.open = true;
        });
        document.querySelectorAll("details.dax-table-group").forEach(function (grp) {
            var anyFolderVis = Array.from(grp.querySelectorAll("details.dax-folder-details")).some(function (f) { return f.style.display !== "none"; });
            grp.style.display = ((dMode === "all" && !q) || anyFolderVis) ? "" : "none";
            if ((dMode !== "all" || q) && anyFolderVis) grp.open = true;
        });

        document.querySelectorAll("[data-searchable]").forEach(function (el) {
            if (el.matches("details.table-blueprint, tr[data-column-usage], [data-measure-usage]")) return;
            var match = !q || (el.getAttribute("data-searchable") || "").toLowerCase().indexOf(q) !== -1;
            el.style.display = match ? "" : "none";
            if (q && match && el.tagName === "DETAILS") el.open = true;
        });

        var cntEl = document.getElementById("modelFilterCount");
        if (cntEl) {
            if (q) {
                var visTbls = Array.from(document.querySelectorAll("details.table-blueprint")).filter(function (d) { return d.style.display !== "none"; }).length;
                var visMeas = Array.from(document.querySelectorAll("#daxListContainer tr[data-measure-usage]")).filter(function (r) { return r.style.display !== "none"; }).length;
                cntEl.textContent = visTbls + " table(s), " + visMeas + " measure(s) matched";
                cntEl.classList.add("is-visible");
            } else {
                cntEl.textContent = "";
                cntEl.classList.remove("is-visible");
            }
        }
    };

    function activateTopTab(target, syncHash) {
        var btn = document.querySelector('.top-tab[data-tab="' + target + '"]');
        if (!btn) return;
        document.querySelectorAll(".top-tab").forEach(function (b) { b.classList.toggle("active", b === btn); });
        document.querySelectorAll(".tab-pane").forEach(function (p) { p.classList.toggle("active", p.id === target); });
        var linNote = document.getElementById("scopeLineageNote");
        if (linNote) linNote.classList.toggle("is-visible", target === "tab-lineage");
        if (syncHash) {
            var curWsVal = (typeof window.PbiGetScopeWs === "function") ? window.PbiGetScopeWs() : "";
            window.PbiHash.set(window.PbiHash.build(target, { ws: curWsVal }));
        }
        try { window.scrollTo(0, 0); } catch (e) {}
        if (window.PbiLineageRedrawAll) setTimeout(window.PbiLineageRedrawAll, 40);
    }
    window.PbiActivateTopTab = activateTopTab;

    (function initHashAndModelScrollspy() {
        var parsedInit = window.PbiHash.parse();
        var isIndexPage = !!document.querySelector(".top-tab[data-tab]");
        if (isIndexPage) {
            if (parsedInit.base && document.querySelector('.top-tab[data-tab="' + parsedInit.base + '"]')) {
                activateTopTab(parsedInit.base, false);
            }
            window.addEventListener("hashchange", function () {
                var ph = window.PbiHash.parse();
                if (ph.base && document.querySelector('.top-tab[data-tab="' + ph.base + '"]')) {
                    activateTopTab(ph.base, false);
                }
                if (typeof window.PbiApplyHashScope === "function") {
                    window.PbiApplyHashScope(ph.params.ws || "");
                }
            });
            return;
        }

        // Model page: remember originating tab & workspace in memory once at load
        var returnTab = parsedInit.params.from || "";
        var returnWs = parsedInit.params.ws || "";
        var modelWsKey = (document.querySelector('meta[name="pbi-model-ws-key"]') || {}).content || "";
        var homeHash = window.PbiHash.build(returnTab || "tab-portfolio", { ws: returnWs });
        var homeHref = "../index.html" + (homeHash && homeHash !== "tab-portfolio" ? ("#" + homeHash) : "");
        var wsHash = window.PbiHash.build("tab-portfolio", { ws: modelWsKey || returnWs });
        var wsHref = "../index.html#" + wsHash;

        document.querySelectorAll('a[data-crumb-home="1"]').forEach(function (a) { a.setAttribute("href", homeHref); });
        document.querySelectorAll('a[data-crumb-ws="1"]').forEach(function (a) { a.setAttribute("href", wsHref); });

        function setActiveToc(secId) {
            document.querySelectorAll(".toc-list a[href^='#']").forEach(function (a) {
                a.classList.toggle("active", a.getAttribute("href") === ("#" + secId));
            });
        }

        // Scrollspy via IntersectionObserver with explicit pin on click/hash (keeps short bottom sections active)
        var secEls = Array.from(document.querySelectorAll('main.doc-main section[id^="sec-"]'));
        var pinnedSecId = null;
        var pinClearTimer = null;
        function pinActiveToc(secId) {
            pinnedSecId = secId;
            setActiveToc(secId);
            if (pinClearTimer) { clearTimeout(pinClearTimer); pinClearTimer = null; }
        }
        function releasePinnedToc() {
            pinnedSecId = null;
        }
        window.addEventListener("wheel", releasePinnedToc, { passive: true });
        window.addEventListener("touchmove", releasePinnedToc, { passive: true });
        window.addEventListener("keydown", function (ke) {
            var tag = (ke.target && ke.target.tagName) ? ke.target.tagName.toUpperCase() : "";
            if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
            if (["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "].indexOf(ke.key) !== -1) {
                releasePinnedToc();
            }
        });

        function updateScrollspyFromViewport(visibleMap) {
            if (pinnedSecId) return;
            if (!secEls.length) return;
            var docEl = document.documentElement;
            var atBottom = (window.innerHeight + window.scrollY) >= ((docEl.scrollHeight || document.body.scrollHeight) - 8);
            if (atBottom) {
                setActiveToc(secEls[secEls.length - 1].id);
                return;
            }
            var bestId = null;
            for (var i = 0; i < secEls.length; i++) {
                if (visibleMap[secEls[i].id] > 0) { bestId = secEls[i].id; break; }
            }
            if (bestId) setActiveToc(bestId);
        }

        if (secEls.length) {
            var initSecId = (parsedInit.base && document.getElementById(parsedInit.base)) ? parsedInit.base : secEls[0].id;
            if (parsedInit.base && document.getElementById(parsedInit.base)) {
                pinActiveToc(initSecId);
            } else {
                setActiveToc(initSecId);
            }
            var visibleMap = {};
            if (typeof IntersectionObserver === "function") {
                var obs = new IntersectionObserver(function (entries) {
                    entries.forEach(function (en) {
                        visibleMap[en.target.id] = en.isIntersecting ? en.intersectionRatio : 0;
                    });
                    updateScrollspyFromViewport(visibleMap);
                }, { rootMargin: "-12% 0px -65% 0px", threshold: [0, 0.1, 0.5] });
                secEls.forEach(function (s) { obs.observe(s); });
            }
            window.addEventListener("scroll", function () {
                updateScrollspyFromViewport(visibleMap);
            }, { passive: true });
        }

        document.addEventListener("click", function (ev) {
            var tocA = ev.target.closest('.toc-list a[href^="#sec-"], a.status-pill[href^="#sec-"], button[data-jump-sec]');
            if (!tocA) return;
            var targetId = tocA.getAttribute("data-jump-sec") || (tocA.getAttribute("href") || "").replace(/^#/, "");
            var targetEl = targetId ? document.getElementById(targetId) : null;
            if (!targetEl) return;
            ev.preventDefault();
            pinActiveToc(targetId);
            window.PbiHash.set(targetId);
            targetEl.scrollIntoView({ behavior: "smooth", block: "start" });
        });

        function applyModelHash(ph) {
            if (!ph || !ph.base) return;
            if (ph.base === "sec-lineage" && ph.params && ph.params.focus) {
                pinActiveToc("sec-lineage");
                setTimeout(function () {
                    pinActiveToc("sec-lineage");
                    if (window.PbiFocusLineage) window.PbiFocusLineage(ph.params.focus);
                }, 80);
                return;
            }
            var targetEl = document.getElementById(ph.base);
            if (!targetEl && /^[mt]-/.test(ph.base)) {
                // Links saved before v1.3.1 have no hash at the end of the id
                targetEl = document.querySelector('[data-old-id="' + ph.base.replace(/[^a-z0-9-]/g, "") + '"]');
            }
            if (targetEl) {
                var cardsBtn = /^m-/.test(ph.base) && document.querySelector('[data-dax-view="cards"]');
                if (cardsBtn && !cardsBtn.classList.contains("active")) cardsBtn.click();
                var quick = document.getElementById("modelQuickFilter");
                if (quick && quick.value && targetEl.closest('[style*="display: none"], [style*="display:none"]')) {
                    quick.value = "";
                    if (window.PbiApplyModelFilters) window.PbiApplyModelFilters();
                }
                for (var d = targetEl; d; d = d.parentElement) if (d.tagName === "DETAILS") d.open = true;
                var host = targetEl.closest('section[id^="sec-"]');
                pinActiveToc(host ? host.id : ph.base);
                setTimeout(function () { targetEl.scrollIntoView({ behavior: "auto", block: "start" }); }, 40);
            }
        }

        document.addEventListener("DOMContentLoaded", function () {
            applyModelHash(window.PbiHash.parse());
        });
        window.addEventListener("hashchange", function () {
            applyModelHash(window.PbiHash.parse());
        });
    })();

    document.addEventListener("click", function (e) {
        var openHelp = e.target.closest("[data-open-help]");
        if (openHelp) {
            e.preventDefault();
            openHelpDrawer(openHelp);
            return;
        }
        var openPub = e.target.closest("[data-open-publish-modal]");
        if (openPub) {
            e.preventDefault();
            openPublishModal(openPub.getAttribute("data-open-publish-modal") || "");
            return;
        }
        var dlGov = e.target.closest("[data-export-gov-csv]");
        if (dlGov) {
            e.preventDefault();
            exportGovernanceCsv();
            return;
        }
        var expMenuBtn = e.target.closest("[data-toggle-export-menu]");
        if (expMenuBtn) {
            e.stopPropagation();
            var menu = expMenuBtn.parentElement && expMenuBtn.parentElement.querySelector(".export-dropdown-menu");
            if (menu) menu.classList.toggle("is-open");
            return;
        }
        document.querySelectorAll(".export-dropdown-menu.is-open").forEach(function (m) { m.classList.remove("is-open"); });

        var traceBtn = e.target.closest("[data-trace-e2e]");
        if (traceBtn && !traceBtn.closest(".xray-drawer")) {
            e.preventDefault();
            if (window.PbiFocusLineage) window.PbiFocusLineage(traceBtn.getAttribute("data-trace-e2e"));
            return;
        }
        var cleanupBtn = e.target.closest("[data-open-cleanup-dialog]");
        if (cleanupBtn) {
            e.preventDefault();
            if (cleanupBtn.getAttribute("aria-disabled") === "true") {
                var noteId = cleanupBtn.getAttribute("data-unavailable-note");
                if (noteId) {
                    var noteEl = document.getElementById(noteId);
                    if (noteEl) noteEl.classList.add("is-visible");
                }
                return;
            }
            openCleanupDialog(cleanupBtn.getAttribute("data-open-cleanup-dialog") || "both", cleanupBtn);
            return;
        }
        var unavailBtn = e.target.closest('[aria-disabled="true"][data-unavailable-note]');
        if (unavailBtn) {
            e.preventDefault();
            var uNoteId = unavailBtn.getAttribute("data-unavailable-note");
            if (uNoteId) {
                var uNoteEl = document.getElementById(uNoteId);
                if (uNoteEl) uNoteEl.classList.toggle("is-visible");
            }
            return;
        }
        var mdBtn = e.target.closest("[data-export-measure-md]");
        if (mdBtn) {
            e.preventDefault();
            exportMeasureSpec(mdBtn.getAttribute("data-export-measure-md"), false);
            return;
        }
        var docBtn = e.target.closest("[data-export-measure-doc]");
        if (docBtn) {
            e.preventDefault();
            exportMeasureSpec(docBtn.getAttribute("data-export-measure-doc"), true);
            return;
        }
        var catMdBtn = e.target.closest("[data-export-catalog-md]");
        if (catMdBtn) {
            e.preventDefault();
            var g = window.PBI_E2E_GRAPH || {};
            var mList = g.models || [];
            var dfList = g.dataflows || [];
            var out = ["# Power BI Documentation Catalog Summary", "", "## Semantic Models (" + mList.length + ")", ""];
            mList.forEach(function (m) {
                out.push("- **" + m.name + "** (Workspace: `" + (m.workspace || "-") + "`): " + m.tables + " tables, " + m.measures + " DAX measures");
            });
            if (dfList.length) {
                out.push("", "## Dataflows Gen1 & Gen2 (" + dfList.length + ")", "");
                dfList.forEach(function (d) {
                    out.push("- **" + d.name + "** (" + (d.generation || "Gen1") + ", Workspace: `" + (d.workspace || "-") + "`): " + d.queries + " entities/queries");
                });
            }
            triggerDownload("PBI_Catalog_Summary.md", "text/markdown;charset=utf-8", out.join("\n") + "\n");
            return;
        }

        var expBtn = e.target.closest("[data-details-toggle]");
        if (expBtn) {
            var scopeId = expBtn.getAttribute("data-details-toggle");
            var shouldOpen = expBtn.getAttribute("data-open") === "1";
            var root = document.getElementById(scopeId) || document;
            if (scopeId === "daxCardsContainer") {
                var cBtn = document.querySelector('[data-dax-view="cards"]');
                if (cBtn && !cBtn.classList.contains("active")) cBtn.click();
                var folderDets = root.querySelectorAll("details.dax-folder-details");
                if (folderDets.length) {
                    root.querySelectorAll("details.dax-table-group").forEach(function (g) { g.open = true; });
                    folderDets.forEach(function (d) { d.open = shouldOpen; });
                    return;
                }
            }
            root.querySelectorAll("details").forEach(function (d) { d.open = shouldOpen; });
            return;
        }
        if (e.target.closest('.is-fullscreen a[href^="#m-"], .is-fullscreen a[href^="#t-"]')) window.PbiExitFullscreen();
        var measureJump = e.target.closest('a[href^="#m-"], a[href^="#measure-"]');
        if (measureJump) {
            var cardsBtn = document.querySelector('[data-dax-view="cards"]');
            if (cardsBtn && !cardsBtn.classList.contains("active")) {
                cardsBtn.click();
            }
            var targetHref = measureJump.getAttribute("href") || "";
            if (targetHref.length > 1) {
                var mEl = document.getElementById(targetHref.slice(1));
                if (mEl) {
                    var fDet = mEl.closest("details.dax-folder-details");
                    if (fDet) fDet.open = true;
                    var tDet = mEl.closest("details.dax-table-group");
                    if (tDet) tDet.open = true;
                }
            }
        }
        var tableJump = e.target.closest('a[href^="#t-"]');
        if (tableJump) {
            var tHref = tableJump.getAttribute("href") || "";
            if (tHref.length > 1) {
                var tEl = document.getElementById(tHref.slice(1));
                if (tEl && tEl.tagName === "DETAILS") tEl.open = true;
            }
        }
        var daxViewBtn = e.target.closest("[data-dax-view]");
        if (daxViewBtn) {
            var v = daxViewBtn.getAttribute("data-dax-view");
            document.querySelectorAll("[data-dax-view]").forEach(function (b) { b.classList.toggle("active", b === daxViewBtn); });
            var cardsBox = document.getElementById("daxCardsContainer");
            var listBox = document.getElementById("daxListContainer");
            if (cardsBox && listBox) {
                cardsBox.style.display = (v === "cards") ? "" : "none";
                listBox.style.display = (v === "list") ? "" : "none";
            }
            return;
        }
        var colUsageBtn = e.target.closest("[data-col-usage]");
        if (colUsageBtn) {
            if (colUsageBtn.getAttribute("aria-disabled") === "true") return;
            document.querySelectorAll("[data-col-usage]").forEach(function (b) { b.classList.toggle("active", b === colUsageBtn); });
            window.PbiApplyModelFilters();
            return;
        }
        var daxUsageBtn = e.target.closest("[data-dax-usage]");
        if (daxUsageBtn) {
            if (daxUsageBtn.getAttribute("aria-disabled") === "true") return;
            document.querySelectorAll("[data-dax-usage]").forEach(function (b) { b.classList.toggle("active", b === daxUsageBtn); });
            window.PbiApplyModelFilters();
            return;
        }
        var themeBtn = e.target.closest("[data-toggle-theme]");
        if (themeBtn) {
            var cur = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
            document.documentElement.setAttribute("data-theme", cur);
            safeSet("pbidoc-v1-theme", cur);
            return;
        }
        var copyBtn = e.target.closest(".copy-btn[data-copy]");
        if (copyBtn) {
            var pre = copyBtn.parentElement && copyBtn.parentElement.querySelector("pre");
            if (pre && navigator.clipboard) {
                navigator.clipboard.writeText(pre.innerText || pre.textContent || "");
                var old = copyBtn.textContent;
                copyBtn.textContent = "Copied!";
                setTimeout(function () { copyBtn.textContent = old; }, 1200);
            }
            return;
        }
        var tabBtn = e.target.closest(".top-tab[data-tab]");
        if (tabBtn) {
            var target = tabBtn.getAttribute("data-tab");
            activateTopTab(target, true);
        }
    });

    document.addEventListener("keydown", function (e) {
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
            var search = document.querySelector("[data-quick-search]");
            if (search) { e.preventDefault(); search.focus(); search.select(); }
        }
        if (e.key === "Escape") {
            if (document.querySelector(".xray-drawer.is-open")) return;
            var starFs = document.querySelector(".star-shell.is-fullscreen button[data-star-fs]");
            if (starFs) starFs.click();
            document.querySelectorAll(".lineage-app.is-fullscreen").forEach(function (el) {
                el.classList.remove("is-fullscreen");
                document.body.classList.remove("lin-fullscreen-lock");
                var fb = el.querySelector(".lin-toggle-fs");
                if (fb) fb.textContent = "Fullscreen";
                if (typeof el._lineageRedraw === "function") el._lineageRedraw();
            });
        }
    });
})();
"""


DAX_KEYWORDS = {
    "VAR", "RETURN", "CALCULATE", "CALCULATETABLE", "FILTER", "ALL", "ALLEXCEPT", "ALLSELECTED",
    "REMOVEFILTERS", "KEEPFILTERS", "VALUES", "DISTINCT", "SUM", "SUMX", "AVERAGE", "AVERAGEX",
    "MIN", "MAX", "COUNT", "COUNTA", "COUNTROWS", "DISTINCTCOUNT", "DIVIDE", "IF", "SWITCH",
    "TRUE", "FALSE", "BLANK", "ISBLANK", "COALESCE", "SELECTEDVALUE", "HASONEVALUE", "RELATED",
    "RELATEDTABLE", "USERELATIONSHIP", "CROSSFILTER", "TREATAS", "DATESYTD", "SAMEPERIODLASTYEAR",
    "DATEADD", "TOTALYTD", "DATESINPERIOD", "FORMAT", "NOT", "IN", "AND", "OR",
}

M_KEYWORDS = {
    "let", "in", "each", "if", "then", "else", "try", "otherwise", "section", "shared",
    "true", "false", "null", "type", "table", "record", "list", "number", "text", "date", "datetime",
}


def _highlight_dax(code: str, auto_pretty: bool = True) -> str:
    formatted = format_dax_pretty(code) if auto_pretty else (code or "")
    safe = esc(mask_secrets(formatted))

    def _tok(match: re.Match) -> str:
        tok = match.group(0)
        if tok.startswith("//") or tok.startswith("--"):
            return f'<span class="cmt">{tok}</span>'
        if tok.startswith('"') or tok.startswith("&quot;"):
            return f'<span class="str">{tok}</span>'
        if tok.upper() in DAX_KEYWORDS:
            return f'<span class="kw">{tok}</span>'
        return tok

    pattern = re.compile(r"(//[^\n]*|--[^\n]*|&quot;.*?&quot;|\b[A-Za-z_][A-Za-z0-9_.]*\b)")
    return pattern.sub(_tok, safe)


def _highlight_m(code: str) -> str:
    safe = esc(mask_secrets(code or ""))

    def _tok(match: re.Match) -> str:
        tok = match.group(0)
        if tok.startswith("//"):
            return f'<span class="cmt">{tok}</span>'
        if tok.startswith("&quot;"):
            return f'<span class="str">{tok}</span>'
        if tok in M_KEYWORDS:
            return f'<span class="kw">{tok}</span>'
        if "." in tok and tok[0].isupper():
            return f'<span class="fn">{tok}</span>'
        return tok

    pattern = re.compile(r"(//[^\n]*|&quot;.*?&quot;|\b[A-Z][A-Za-z0-9]*\.[A-Za-z0-9]+\b|\b[a-z]+\b)")
    return pattern.sub(_tok, safe)


def _measure_anchor(table_name: str, measure_name: str) -> str:
    return anchor_id("m-", table_name, measure_name)


def _table_anchor(table_name: str) -> str:
    return anchor_id("t-", table_name)


def _compute_measure_depths(lineage: dict) -> dict[str, int]:
    memo: dict[str, int] = {}
    visiting: set[str] = set()

    def depth(m_key: str) -> int:
        if m_key in memo:
            return memo[m_key]
        if m_key in visiting:
            return 1
        visiting.add(m_key)
        deps = (lineage.get(m_key) or {}).get("upstream_measures") or []
        d = 0 if not deps else 1 + max((depth(dep) for dep in deps), default=0)
        visiting.remove(m_key)
        memo[m_key] = d
        return d

    for k in lineage:
        depth(k)
    return memo


def _finding_detail_for_portal(finding: dict, anonymous: bool = False) -> str:
    """Return finding detail with principal names redacted on rls_bypass findings when anonymous=True."""
    if anonymous and finding.get("category") == "rls_bypass":
        if finding.get("detail_anonymous"):
            return str(finding["detail_anonymous"])
        detail = str(finding.get("detail") or "")
        return re.sub(r"\([^)]+\)", "(<redacted in anonymous export>)", detail, count=1)
    return str(finding.get("detail") or "")


def _build_model_lineage_json(analysis: dict, e2e_graph: dict | None = None) -> dict:
    ds_id = analysis.get("dataset_id", "")
    layers = [
        {"id": "source", "label": "1. Sources, SQL & Dataflows"},
        {"id": "table", "label": "2. Model Tables & PQ"},
        {"id": "column", "label": "3. Referenced Columns"},
        {"id": "base_measure", "label": "4. Base Measures"},
        {"id": "kpi_measure", "label": "5. Derived KPIs & Reports"},
    ]
    nodes: list[dict] = []
    edges: list[dict] = []
    seen_nodes: set[str] = set()
    seen_edges: set[tuple[str, str]] = set()

    def add_node(
        nid: str,
        label: str,
        layer: str,
        layer_lbl: str,
        sub: str = "",
        detail: str = "",
        href: str = "",
        code: str = "",
        sql_code: str = "",
        steps_summary: list[dict] | None = None,
        xray_id: str = "",
        xray_lbl: str = "",
        e2e_id: str = "",
        e2e_measure_id: str = "",
    ):
        if nid in seen_nodes:
            return
        seen_nodes.add(nid)
        nodes.append(
            {
                "id": nid,
                "label": label,
                "layer": layer,
                "layerLabel": layer_lbl,
                "sub": sub,
                "detail": detail,
                "href": href,
                "hrefLabel": "Jump to section",
                "code": format_dax_pretty(code) if code else "",
                "sqlCode": sql_code,
                "stepsSummary": steps_summary or [],
                "xrayId": xray_id,
                "xrayLabel": xray_lbl,
                "e2eId": e2e_id,
                "e2eMeasureId": e2e_measure_id,
            }
        )

    def add_edge(u: str, v: str):
        if (u, v) not in seen_edges:
            seen_edges.add((u, v))
            edges.append({"from": u, "to": v})

    df_ids_present = {str(df.get("id", "")).lower(): f"df:{df['id']}" for df in (analysis.get("upstream_dataflows") or []) if df.get("id")}

    for ts in analysis["table_summaries"]:
        tid = f"tbl:{ts['name']}"
        src_label = ", ".join(ts["source_types"]) or ts["mode"]
        tbl_sql = "\n\n".join(sq.get("sql", "") for sq in (ts.get("native_sql") or []) if sq.get("sql"))
        tbl_steps = [
            {"name": st.get("name", ""), "summary": st.get("summary") or st.get("op") or ""}
            for st in (ts.get("step_items") or [])
        ]
        add_node(
            tid,
            ts["name"],
            "table",
            "Model Table",
            sub=f"{ts['mode'].upper()} - {ts['columns_count']} cols, {ts['measures_count']} measures",
            detail=ts["description"] or f"Power Query steps: {ts['pq_steps']}",
            href=f"#{_table_anchor(ts['name'])}",
            sql_code=tbl_sql,
            steps_summary=tbl_steps,
            e2e_id=f"t:{ds_id}:{ts['name']}" if ds_id else "",
        )
        endpoints = [d for d in (ts["details"] or []) if d]
        if not endpoints and not any("Dataflow" in st for st in ts["source_types"]):
            endpoints = ts["source_types"] or ["Internal / Calculated"]
        for ep in endpoints:
            sid = f"src:{ep}"
            add_node(
                sid,
                ep,
                "source",
                "External Data Source",
                sub=src_label,
                detail="Upstream connection or Native SQL endpoint read by Power Query / Direct Lake.",
                sql_code=tbl_sql,
            )
            add_edge(sid, tid)
        for obj in ts["objects"][:6]:
            ep_key = endpoints[0] if endpoints else "source"
            oid = f"srcobj:{ep_key}:{obj}"
            add_node(oid, obj, "source", "Source View / Object", sub=", ".join(ts["source_types"]), detail=f"Loaded into table '{ts['name']}'.")
            add_edge(oid, tid)

    for df in analysis.get("upstream_dataflows") or []:
        df_nid = f"df:{df['id']}"
        gen_lbl = "Gen2" if str(df.get("generation", 1)).replace("Gen", "") == "2" else "Gen1"
        layer_num = int(df.get("layer") or 1)
        ents = df.get("queries") or df.get("entities") or []
        df_sql = "\n\n".join(
            sq.get("sql", "")
            for ent in ents
            for sq in (ent.get("native_sql") or [])
            if sq.get("sql")
        )
        df_steps = [
            {"name": f"{ent.get('name', '')}.{st.get('name', '')}", "summary": st.get("summary") or st.get("op") or ""}
            for ent in ents[:3]
            for st in (ent.get("step_items") or [])[:5]
        ]
        add_node(
            df_nid,
            df.get("name", "Dataflow"),
            "source",
            f"Dataflow {gen_lbl} (Layer L{layer_num})",
            sub=f"Workspace: {df.get('workspace', '')}",
            detail=df.get("description") or f"Feeds: {', '.join(df.get('feeds_tables') or [])}",
            sql_code=df_sql,
            steps_summary=df_steps,
            xray_id=f"df:{df['id']}",
            xray_lbl="Inspect Dataflow",
        )
        for fed_tbl in df.get("feeds_tables") or []:
            if f"tbl:{fed_tbl}" in seen_nodes:
                add_edge(df_nid, f"tbl:{fed_tbl}")
        for ent in ents:
            for ref in ent.get("dataflow_refs") or []:
                up_df_low = str(ref.get("dataflow_id") or "").lower()
                if up_df_low in df_ids_present and df_ids_present[up_df_low] != df_nid:
                    add_edge(df_ids_present[up_df_low], df_nid)
            for ep in ent.get("endpoints") or []:
                srv = ep.get("server") or ep.get("label") or ""
                if srv:
                    sid = f"src:{srv}"
                    add_node(sid, srv, "source", ep.get("label", "Database Source"), sub=ep.get("database", ""), sql_code=df_sql)
                    add_edge(sid, df_nid)

    # Wire upstream Fabric Lakehouse/Warehouse tables & Notebooks for this model if present in e2e_graph
    if e2e_graph and ds_id:
        e2e_nodes = e2e_graph.get("nodes") or {}
        e2e_edges = e2e_graph.get("edges") or []
        if isinstance(e2e_nodes, dict) and any(
            isinstance(v, dict) and v.get("kind") in ("lakehouse_table", "fabric_notebook")
            for v in e2e_nodes.values()
        ):
            e2e_adj: dict[str, list[str]] = collections.defaultdict(list)
            for ed in e2e_edges:
                if isinstance(ed, dict) and ed.get("from") and ed.get("to"):
                    e2e_adj[ed["from"]].append(ed["to"])

            tbl_e2e_to_local = {
                f"t:{ds_id}:{ts['name']}": f"tbl:{ts['name']}"
                for ts in analysis["table_summaries"]
            }
            visited_fab: set[str] = set()
            fab_queue: list[str] = []
            for t_e2e, t_loc in tbl_e2e_to_local.items():
                for up_id in e2e_adj.get(t_e2e, []):
                    up_node = e2e_nodes.get(up_id)
                    if isinstance(up_node, dict) and up_node.get("kind") in ("lakehouse_table", "fabric_notebook"):
                        if up_id not in visited_fab:
                            visited_fab.add(up_id)
                            fab_queue.append(up_id)
            while fab_queue:
                cur_id = fab_queue.pop(0)
                for nxt_id in e2e_adj.get(cur_id, []):
                    nxt_node = e2e_nodes.get(nxt_id)
                    if isinstance(nxt_node, dict) and nxt_node.get("kind") in ("lakehouse_table", "fabric_notebook"):
                        if nxt_id not in visited_fab:
                            visited_fab.add(nxt_id)
                            fab_queue.append(nxt_id)

            for fid in visited_fab:
                fn = e2e_nodes.get(fid) or {}
                fkind = fn.get("kind")
                if fkind == "lakehouse_table":
                    lh_lbl = f"{fn.get('lakehouse')}.{fn.get('name')}" if fn.get("lakehouse") else (fn.get("name") or fid)
                    add_node(
                        fid,
                        lh_lbl,
                        "source",
                        f"{fn.get('item_type') or 'Lakehouse'} Table",
                        sub=f"{fn.get('format') or 'Delta'}" + (f" - {fn.get('workspace')}" if fn.get("workspace") else ""),
                        detail=fn.get("location") or "OneLake Delta table / Warehouse object",
                        sql_code=fn.get("code") or "",
                        e2e_id=fid,
                    )
                elif fkind == "fabric_notebook":
                    raw_nb_id = fid[3:] if fid.startswith("nb:") else fid
                    lang_lbl = "Spark SQL" if str(fn.get("language") or "").lower() == "sql" else "PySpark"
                    add_node(
                        fid,
                        fn.get("name") or raw_nb_id,
                        "source",
                        f"Fabric Notebook ({lang_lbl})",
                        sub=f"Lakehouse: {fn.get('default_lakehouse')}" if fn.get("default_lakehouse") else (fn.get("workspace") or "Fabric"),
                        detail=f"Reads {len(fn.get('reads') or [])}, Writes {len(fn.get('writes') or [])}",
                        xray_id=f"nb:{raw_nb_id}",
                        xray_lbl="Inspect Notebook",
                        e2e_id=fid,
                    )

            for t_e2e, t_loc in tbl_e2e_to_local.items():
                for up_id in e2e_adj.get(t_e2e, []):
                    if up_id in visited_fab and t_loc in seen_nodes:
                        add_edge(up_id, t_loc)
            for fid in visited_fab:
                for up_id in e2e_adj.get(fid, []):
                    if up_id in visited_fab:
                        add_edge(up_id, fid)

    lin_measures = analysis["lineage"] or {}
    depths = _compute_measure_depths(lin_measures)
    m_meta_map: dict[str, dict] = {}
    for tbl in analysis["parsed"]["tables"]:
        for m in tbl["measures"]:
            m_meta_map[f"{tbl['name']}[{m['name']}]"] = m

    default_focus = None
    best_score = -1

    for m_key, m_info in lin_measures.items():
        m_name = m_info["name"]
        m_raw = m_meta_map.get(m_key) or {}
        d = depths.get(m_key, 0)
        is_base = d == 0
        mid = f"meas:{m_key}"
        layer_id = "base_measure" if is_base else "kpi_measure"
        layer_lbl = "Base Measure" if is_base else f"Derived KPI (Tier {d})"
        anchor = f"#{_measure_anchor(m_info['table'], m_name)}"
        e2e_mid = f"m:{ds_id}:{m_key}" if ds_id else ""
        add_node(
            mid,
            m_name,
            layer_id,
            layer_lbl,
            sub=f"{m_info['table']}" + (f" / {m_raw['folder']}" if m_raw.get("folder") else ""),
            detail=m_raw.get("description") or (f"Format: {m_raw['format']}" if m_raw.get("format") else ""),
            href=anchor,
            code=m_info.get("expr", ""),
            e2e_id=e2e_mid,
            e2e_measure_id=e2e_mid,
        )
        score = len(m_info.get("upstream_measures", [])) + len(m_info.get("downstream_measures", [])) * 2 + len(m_info.get("upstream_columns", []))
        if score > best_score:
            best_score = score
            default_focus = mid

        if not m_info.get("upstream_columns") and is_base:
            add_edge(f"tbl:{m_info['table']}", mid)

        for col_ref in m_info.get("upstream_columns", []):
            cid = f"col:{col_ref}"
            tbl_part, _ = split_qualified_ref(col_ref)
            add_node(
                cid,
                col_ref,
                "column",
                "Table Column",
                sub=f"Table: {tbl_part}",
                href=f"#{_table_anchor(tbl_part)}",
                e2e_id=f"c:{ds_id}:{col_ref}" if ds_id else "",
            )
            if f"tbl:{tbl_part}" in seen_nodes:
                add_edge(f"tbl:{tbl_part}", cid)
            add_edge(cid, mid)

        for upstream_m in m_info.get("upstream_measures", []):
            add_edge(f"meas:{upstream_m}", mid)

    bare_to_mkey = {m_info["name"].lower(): mk for mk, m_info in lin_measures.items()}

    for rep in analysis.get("reports") or []:
        rid = f"rep:{rep['id']}"
        pg_cnt = rep.get("pages_count") or 0
        vis_cnt = rep.get("visuals_count") or 0
        det_txt = f"{pg_cnt} page(s), {vis_cnt} visual(s) bound to this semantic model." if pg_cnt else "Downstream report bound to this semantic model."
        add_node(
            rid,
            rep["name"],
            "kpi_measure",
            "Power BI Report",
            sub=f"Workspace: {rep.get('workspace', '')}",
            detail=det_txt,
            xray_id=f"rep:{rep['id']}",
            xray_lbl="Inspect Report Layout",
        )
        rep_layout = rep.get("layout") or {}
        for rm in rep_layout.get("report_measures") or []:
            rm_name = rm.get("name", "")
            rm_tbl = rm.get("table", "")
            rm_nid = f"rmeas:{rep['id']}:{rm_tbl}[{rm_name}]"
            rm_e2e = f"m:{ds_id}:rpt:{rep['id']}:{rm_tbl}[{rm_name}]" if ds_id else ""
            add_node(
                rm_nid,
                rm_name,
                "kpi_measure",
                "Thin-Report DAX Measure",
                sub=f"Report: {rep['name']} ({rm_tbl})",
                code=rm.get("expr", ""),
                xray_id=f"rep:{rep['id']}",
                xray_lbl="Inspect Report",
                e2e_id=rm_e2e,
                e2e_measure_id=rm_e2e,
            )
            add_edge(rm_nid, rid)
            for ref_br in re.findall(r"\[([^\]]+)\]", rm.get("expr") or ""):
                mk_hit = bare_to_mkey.get(ref_br.strip().lower())
                if mk_hit and f"meas:{mk_hit}" in seen_nodes:
                    add_edge(f"meas:{mk_hit}", rm_nid)

        exact_bound_measures = [
            m_key
            for m_key, m_info in lin_measures.items()
            if any(u.get("report_id") == rep.get("id") for u in (m_info.get("used_in_reports") or []))
        ]
        if exact_bound_measures:
            for m_key in exact_bound_measures:
                add_edge(f"meas:{m_key}", rid)
        elif lin_measures and not pg_cnt:
            for m_key, m_info in list(lin_measures.items())[:25]:
                if not m_info.get("downstream_measures"):
                    add_edge(f"meas:{m_key}", rid)
        else:
            for ts in analysis["table_summaries"][:10]:
                add_edge(f"tbl:{ts['name']}", rid)

    if not default_focus and nodes:
        default_focus = nodes[0]["id"]

    return {"layers": layers, "nodes": nodes, "edges": edges, "defaultFocus": default_focus}


def _build_workspace_lineage_json(
    analyses: list[tuple[str, dict]],
    e2e_graph: dict | None = None,
    fabric_notebooks: dict | None = None,
    lakehouse_tables: dict | None = None,
) -> dict:
    e2e_nodes_map = (e2e_graph.get("nodes") or {}) if isinstance(e2e_graph, dict) else {}
    e2e_edges_list = (e2e_graph.get("edges") or []) if isinstance(e2e_graph, dict) else []
    e2e_nb_nodes = (
        {k: v for k, v in e2e_nodes_map.items() if isinstance(v, dict) and v.get("kind") == "fabric_notebook"}
        if isinstance(e2e_nodes_map, dict)
        else {}
    )
    e2e_lh_nodes = (
        {k: v for k, v in e2e_nodes_map.items() if isinstance(v, dict) and v.get("kind") == "lakehouse_table"}
        if isinstance(e2e_nodes_map, dict)
        else {}
    )
    has_notebooks = bool(fabric_notebooks or e2e_nb_nodes)
    has_lh_tables = bool(lakehouse_tables or e2e_lh_nodes)
    has_fabric = has_notebooks or has_lh_tables

    if not has_fabric:
        layers = [
            {"id": "source", "label": "1. Sources & Native SQL"},
            {"id": "object", "label": "2. Views & Dataflows (L2/L1)"},
            {"id": "model", "label": "3. Semantic Models"},
            {"id": "kpi", "label": "4. Core DAX KPIs"},
            {"id": "report", "label": "5. Power BI Reports"},
        ]
    else:
        layer_specs: list[tuple[str, str]] = [
            ("source", "Sources & Native SQL"),
            ("object", "Views & Dataflows"),
        ]
        if has_notebooks:
            layer_specs.append(("fabric_notebook", "Fabric Notebooks"))
        if has_lh_tables:
            layer_specs.append(("lakehouse_table", "Lakehouse / Warehouse"))
        layer_specs.extend(
            [
                ("model", "Semantic Models"),
                ("kpi", "Core DAX KPIs"),
                ("report", "Power BI Reports"),
            ]
        )
        layers = [{"id": lid, "label": f"{idx}. {lbl}"} for idx, (lid, lbl) in enumerate(layer_specs, 1)]
    nodes: list[dict] = []
    edges: list[dict] = []
    seen_nodes: set[str] = set()
    seen_edges: set[tuple[str, str, bool]] = set()
    ws_names: set[str] = set()
    mdl_list: list[dict] = []

    def add_node(
        nid: str,
        label: str,
        layer: str,
        layer_lbl: str,
        sub: str = "",
        detail: str = "",
        href: str = "",
        href_lbl: str = "",
        code: str = "",
        sql_code: str = "",
        steps_summary: list[dict] | None = None,
        xray_id: str = "",
        xray_lbl: str = "",
        e2e_id: str = "",
        e2e_measure_id: str = "",
        workspace: str = "",
        model_slug: str = "",
        kpi_detail: bool = False,
    ):
        if nid in seen_nodes:
            return
        seen_nodes.add(nid)
        nodes.append(
            {
                "id": nid,
                "label": label,
                "layer": layer,
                "layerLabel": layer_lbl,
                "sub": sub,
                "detail": detail,
                "href": href,
                "hrefLabel": href_lbl or "Open model documentation",
                "code": format_dax_pretty(code) if code else "",
                "sqlCode": sql_code,
                "stepsSummary": steps_summary or [],
                "xrayId": xray_id,
                "xrayLabel": xray_lbl,
                "e2eId": e2e_id,
                "e2eMeasureId": e2e_measure_id,
                "workspace": workspace,
                "modelSlug": model_slug,
                "kpiDetail": kpi_detail,
            }
        )

    def add_edge(u: str, v: str, direct_model_edge: bool = False):
        key = (u, v, direct_model_edge)
        if key not in seen_edges:
            seen_edges.add(key)
            ep: dict[str, Any] = {"from": u, "to": v}
            if direct_model_edge:
                ep["directModelEdge"] = True
            edges.append(ep)

    default_focus = None
    best_deg = -1
    all_df_nodes: dict[str, str] = {}

    for slug, a in analyses:
        ds_id = a.get("dataset_id", "")
        ws_val = a.get("workspace") or ""
        if ws_val:
            ws_names.add(ws_val)
        mdl_list.append({"slug": slug, "name": a["name"], "workspace": ws_val})
        mid = f"mdl:{slug}"
        stats = a["stats"]
        href = f"models/{slug}.html"
        add_node(
            mid,
            a["name"],
            "model",
            "Semantic Model",
            sub=f"{ws_val} - {stats['tables']} tables, {stats['measures']} measures",
            detail=f"Sources: {', '.join(a['source_types']) or 'Internal'}",
            href=href,
            workspace=ws_val,
            model_slug=slug,
        )

        deg = len(a["source_endpoints"]) + len(a["reports"]) + stats["measures"]
        if deg > best_deg:
            best_deg = deg
            default_focus = mid

        for df in a.get("upstream_dataflows") or []:
            df_nid = f"df:{df['id']}"
            all_df_nodes[str(df.get("id", "")).lower()] = df_nid
            gen_lbl = "Gen2" if str(df.get("generation", 1)).replace("Gen", "") == "2" else "Gen1"
            layer_num = int(df.get("layer") or 1)
            ents = df.get("queries") or df.get("entities") or []
            df_sql = "\n\n".join(
                sq.get("sql", "")
                for ent in ents
                for sq in (ent.get("native_sql") or [])
                if sq.get("sql")
            )
            df_steps = [
                {"name": f"{ent.get('name', '')}.{st.get('name', '')}", "summary": st.get("summary") or st.get("op") or ""}
                for ent in ents[:3]
                for st in (ent.get("step_items") or [])[:5]
            ]
            sys_id = "sys:Fabric Dataflows" if gen_lbl == "Gen2" else "sys:Power BI Dataflows"
            add_node(sys_id, "Fabric Dataflow Gen2" if gen_lbl == "Gen2" else "Power BI Dataflows", "source", "Source Platform", sub="Managed Power Query ETL")
            add_node(
                df_nid,
                df.get("name", "Dataflow"),
                "object",
                f"Dataflow {gen_lbl} (Layer L{layer_num})",
                sub=f"Workspace: {df.get('workspace', '')}",
                detail=f"Feeds: {', '.join(df.get('feeds_tables') or [])}",
                sql_code=df_sql,
                steps_summary=df_steps,
                xray_id=f"df:{df['id']}",
                xray_lbl="Inspect Dataflow",
                workspace=df.get("workspace", "") or ws_val,
            )
            if layer_num == 1:
                add_edge(df_nid, mid)
            else:
                add_edge(sys_id, df_nid)
            for ent in ents:
                for ep in ent.get("endpoints") or []:
                    srv = ep.get("server") or ep.get("label") or ""
                    if srv:
                        sid = f"src:{srv}"
                        add_node(sid, srv, "source", ep.get("label", "Database Source"), sub=ep.get("database", ""), sql_code=df_sql)
                        add_edge(sid, df_nid)
            if layer_num == 1 and not any(ent.get("endpoints") for ent in ents):
                add_edge(sys_id, df_nid)

        for df in a.get("upstream_dataflows") or []:
            df_nid = f"df:{df['id']}"
            for ent in (df.get("queries") or df.get("entities") or []):
                for ref in ent.get("dataflow_refs") or []:
                    up_low = str(ref.get("dataflow_id") or "").lower()
                    if up_low in all_df_nodes and all_df_nodes[up_low] != df_nid:
                        add_edge(all_df_nodes[up_low], df_nid)

        sql_by_tbl = {
            ts["name"]: "\n\n".join(sq.get("sql", "") for sq in (ts.get("native_sql") or []) if sq.get("sql"))
            for ts in a["table_summaries"]
        }
        for stype in a["source_types"]:
            if stype == "Power BI Dataflow":
                continue
            sid = f"sys:{stype}"
            add_node(sid, stype, "source", "Source Platform", sub="Connector technology")
            matched_ep = False
            for ep in a["source_endpoints"]:
                if ep["type"] == stype:
                    matched_ep = True
                    ep_lbl = ep["object"] or ep["endpoint"] or stype
                    oid = f"ep:{stype}:{ep_lbl}"
                    add_node(
                        oid,
                        ep_lbl,
                        "object",
                        "Source Endpoint / Object",
                        sub=f"{stype} ({ep['endpoint']})" if ep["endpoint"] else stype,
                        detail=f"Read by table '{ep['table']}'",
                        sql_code=sql_by_tbl.get(ep["table"], ""),
                    )
                    add_edge(sid, oid)
                    add_edge(oid, mid)
            if not matched_ep:
                add_edge(sid, mid)

        lin_m = a["lineage"] or {}
        ranked_m = sorted(
            lin_m.items(),
            key=lambda kv: (
                len(kv[1].get("used_in_reports") or []),
                len(kv[1].get("downstream_measures", [])),
                len(kv[1].get("upstream_measures", [])),
            ),
            reverse=True,
        )[:12]
        kpi_ids = []
        kpi_by_mkey: dict[str, str] = {}
        for m_key, m_info in ranked_m:
            m_name = m_info["name"]
            kid = f"kpi:{slug}:{m_key}"
            e2e_mid = f"m:{ds_id}:{m_key}" if ds_id else ""
            kpi_ids.append(kid)
            kpi_by_mkey[m_key] = kid
            add_node(
                kid,
                m_name,
                "kpi",
                "DAX KPI Measure",
                sub=f"{a['name']} ({m_info['table']})",
                detail="",
                href=f"{href}#{_measure_anchor(m_info['table'], m_name)}",
                href_lbl="Inspect DAX formula",
                code=m_info.get("expr", ""),
                e2e_id=e2e_mid,
                e2e_measure_id=e2e_mid,
                workspace=ws_val,
                model_slug=slug,
                kpi_detail=True,
            )
            add_edge(mid, kid)

        for m_key, kid in kpi_by_mkey.items():
            for up_m in (lin_m.get(m_key) or {}).get("upstream_measures") or []:
                if up_m in kpi_by_mkey and kpi_by_mkey[up_m] != kid:
                    add_edge(kpi_by_mkey[up_m], kid)

        for rep in a["reports"]:
            rid = f"rep:{rep['id']}"
            rep_ws = rep.get("workspace") or ws_val
            if rep_ws:
                ws_names.add(rep_ws)
            cross_ws = rep_ws and ws_val and rep_ws != ws_val
            ws_note = f"Workspace: {rep_ws}" + (" (Cross-Workspace)" if cross_ws else "")
            add_node(
                rid,
                rep["name"],
                "report",
                "Power BI Report",
                sub=ws_note,
                href=href,
                xray_id=f"rep:{rep['id']}",
                xray_lbl="Inspect Report Layout",
                workspace=rep_ws,
                model_slug=slug,
            )
            # Always emit a direct Estate Architecture edge (used when + Show Core KPIs is hidden)
            add_edge(mid, rid, direct_model_edge=True)

            rep_layout = rep.get("layout") or {}
            for rm in rep_layout.get("report_measures") or []:
                rm_nm = rm.get("name", "")
                rm_tbl = rm.get("table", "")
                rm_nid = f"rmeas:{rep['id']}:{rm_tbl}[{rm_nm}]"
                rm_e2e = f"m:{ds_id}:rpt:{rep['id']}:{rm_tbl}[{rm_nm}]" if ds_id else ""
                add_node(
                    rm_nid,
                    rm_nm,
                    "kpi",
                    "Thin-Report DAX Measure",
                    sub=f"Report: {rep['name']}",
                    code=rm.get("expr", ""),
                    xray_id=f"rep:{rep['id']}",
                    xray_lbl="Inspect Report",
                    e2e_id=rm_e2e,
                    e2e_measure_id=rm_e2e,
                    workspace=rep_ws,
                    model_slug=slug,
                    kpi_detail=True,
                )
                add_edge(mid, rm_nid)
                add_edge(rm_nid, rid)

            bound_kids = [
                kpi_by_mkey[mk]
                for mk, minfo in lin_m.items()
                if mk in kpi_by_mkey and any(u.get("report_id") == rep.get("id") for u in (minfo.get("used_in_reports") or []))
            ]
            if bound_kids:
                for kid in bound_kids:
                    add_edge(kid, rid)
            elif kpi_ids:
                for kid in kpi_ids[:5]:
                    add_edge(kid, rid)
            else:
                add_edge(mid, rid)

    # Wire Fabric Lakehouse/Warehouse Delta tables & Notebooks upstream of Semantic Models when present
    if has_fabric:
        slug_by_ds = {a.get("dataset_id", ""): slug for slug, a in analyses if a.get("dataset_id")}

        for lh_nid, lh_node in e2e_lh_nodes.items():
            lh_ws = lh_node.get("workspace") or ""
            if lh_ws:
                ws_names.add(lh_ws)
            lh_group = lh_node.get("lakehouse") or ""
            lh_lbl = f"{lh_group}.{lh_node.get('name')}" if lh_group else (lh_node.get("name") or lh_nid)
            add_node(
                lh_nid,
                lh_lbl,
                "lakehouse_table",
                f"{lh_node.get('item_type') or 'Lakehouse'} Table",
                sub=f"{lh_node.get('format') or 'Delta'}" + (f" - {lh_ws}" if lh_ws else ""),
                detail=lh_node.get("location") or "OneLake Delta table / Warehouse object",
                sql_code=lh_node.get("code") or "",
                e2e_id=lh_nid,
                workspace=lh_ws,
            )

        for nb_nid, nb_node in e2e_nb_nodes.items():
            nb_ws = nb_node.get("workspace") or ""
            if nb_ws:
                ws_names.add(nb_ws)
            raw_nb_id = nb_nid[3:] if nb_nid.startswith("nb:") else nb_nid
            nb_lang = "Spark SQL" if str(nb_node.get("language") or "").lower() == "sql" else "PySpark"
            add_node(
                nb_nid,
                nb_node.get("name") or raw_nb_id,
                "fabric_notebook",
                f"Fabric Notebook ({nb_lang})",
                sub=f"Lakehouse: {nb_node.get('default_lakehouse')}" if nb_node.get("default_lakehouse") else (nb_ws or "Fabric"),
                detail=f"Reads {len(nb_node.get('reads') or [])}, Writes {len(nb_node.get('writes') or [])}",
                xray_id=f"nb:{raw_nb_id}",
                xray_lbl="Inspect Notebook",
                e2e_id=nb_nid,
                workspace=nb_ws,
            )

        # Edges in e2e_graph point consumer -> provider; Portal lineage flows provider -> consumer
        for ed in e2e_edges_list:
            if not isinstance(ed, dict):
                continue
            consumer = str(ed.get("from") or "")
            provider = str(ed.get("to") or "")
            if not consumer or not provider:
                continue

            # Direct Lake table in a Semantic Model -> Lakehouse/Warehouse table
            if consumer.startswith("t:") and provider in seen_nodes and provider in e2e_lh_nodes:
                parts_c = consumer.split(":", 2)
                if len(parts_c) >= 2 and parts_c[1] in slug_by_ds:
                    target_mid = f"mdl:{slug_by_ds[parts_c[1]]}"
                    if target_mid in seen_nodes:
                        add_edge(provider, target_mid)
            # Lakehouse/Warehouse table written by Fabric Notebook or reading another table
            elif consumer in seen_nodes and provider in seen_nodes and (consumer in e2e_lh_nodes or consumer in e2e_nb_nodes):
                add_edge(provider, consumer)
            # Lakehouse table loaded by Dataflow Gen2 query q:<df_id>:<qname>
            elif consumer in seen_nodes and consumer in e2e_lh_nodes and provider.startswith("q:"):
                parts_p = provider.split(":", 2)
                if len(parts_p) >= 2:
                    df_low = parts_p[1].lower()
                    if df_low in all_df_nodes and all_df_nodes[df_low] in seen_nodes:
                        add_edge(all_df_nodes[df_low], consumer)

    return {
        "scope": "portfolio",
        "layers": layers,
        "nodes": nodes,
        "edges": edges,
        "defaultFocus": default_focus,
        "workspaces": sorted(ws_names, key=lambda x: x.lower()),
        "models": sorted(mdl_list, key=lambda x: x["name"].lower()),
    }


def _ws_scope_key(ws_id: str | None, ws_name: str | None, anonymous: bool = False) -> str:
    """Return a stable workspace scope key for URL hashes (never leaks raw tenant GUIDs when anonymous)."""
    if anonymous:
        return slugify(ws_name or "workspace")
    wid = str(ws_id or "").strip()
    if wid:
        return wid
    return str(ws_name or "").strip()


def _render_finding_action_buttons(f: dict[str, Any], slug: str = "", from_index: bool = False) -> str:
    """Render direct Report X-Ray action buttons for a governance finding (Claude Decision 3)."""
    targets = f.get("report_targets") or []
    if not targets:
        return ""
    f_cat = str(f.get("category") or "")
    is_broken_vis = f_cat == "broken_refs"
    is_broken_ref_warn = f_cat in ("broken_filters", "broken_report_dax")
    btns: list[str] = []
    if is_broken_vis:
        shown = targets[:3]
        multi = len(targets) > 1
        for t in shown:
            rid = str(t.get("report_id") or "")
            if not rid:
                continue
            rname = str(t.get("report_name") or "Report")
            has_vis = int(t.get("broken_visuals") or 0) > 0
            base_lbl = "Inspect broken visual" if has_vis else "Inspect broken reference"
            lbl = f"{base_lbl}: {middle_truncate(rname, 28)}" if multi else base_lbl
            btns.append(
                f'<button type="button" class="badge-bad-btn" data-open-xray="rep:{esc(rid)}" '
                f'data-xray-jump-broken="0" title="{esc(base_lbl + " in " + rname)}">{esc(lbl)}</button>'
            )
        if len(targets) > 3:
            all_href = f"models/{slug}.html#sec-reports" if (from_index and slug) else "#sec-reports"
            btns.append(
                f'<a class="lin-btn" href="{esc(all_href)}" style="text-decoration:none">Show all broken reports ({len(targets)})</a>'
            )
    elif is_broken_ref_warn:
        shown = targets[:3]
        multi = len(targets) > 1
        for t in shown:
            rid = str(t.get("report_id") or "")
            if not rid:
                continue
            rname = str(t.get("report_name") or "Report")
            base_lbl = "Inspect broken reference"
            lbl = f"{base_lbl}: {middle_truncate(rname, 28)}" if multi else base_lbl
            btns.append(
                f'<button type="button" class="badge-warn-btn" data-open-xray="rep:{esc(rid)}" '
                f'title="{esc(base_lbl + " in " + rname)}">{esc(lbl)}</button>'
            )
        if len(targets) > 3:
            all_href = f"models/{slug}.html#sec-reports" if (from_index and slug) else "#sec-reports"
            btns.append(
                f'<a class="lin-btn" href="{esc(all_href)}" style="text-decoration:none">Show all affected reports ({len(targets)})</a>'
            )
    else:
        shown = targets[:2]
        multi = len(targets) > 1
        for t in shown:
            rid = str(t.get("report_id") or "")
            if not rid:
                continue
            rname = str(t.get("report_name") or "Report")
            lbl = f"Open Report X-Ray: {middle_truncate(rname, 28)}" if multi else "Open Report X-Ray"
            btns.append(
                f'<button type="button" class="lin-btn" data-open-xray="rep:{esc(rid)}" '
                f'title="Open Report X-Ray for {esc(rname)}">{esc(lbl)}</button>'
            )
    if not btns:
        return ""
    return f'<div class="finding-actions">{"".join(btns)}</div>'


def render_model_html(
    analysis: dict,
    slug: str,
    anonymous: bool = False,
    all_models_nav: list[tuple[str, str, str]] | None = None,
    e2e_graph: dict | None = None,
) -> str:
    """Render an effortless-to-read, logically structured HTML documentation page for one Semantic Model."""
    stats = analysis["stats"]
    parsed = analysis["parsed"]
    findings = analysis["findings"]
    owner_txt = "Anonymized" if anonymous else (analysis["owner"] or "Not specified")
    ref = analysis.get("last_refresh") or {}
    ref_status = ref.get("status") or "Unknown"
    ref_badge = "badge-ok" if ref_status in ("Completed", "Local") else ("badge-bad" if ref_status == "Failed" else "badge-warn")
    model_ws_key = _ws_scope_key(analysis.get("workspace_id"), analysis.get("workspace"), anonymous=anonymous)

    # Sticky Breadcrumb & Quick Model Switcher options
    switcher_html = ""
    if all_models_nav and len(all_models_nav) > 1:
        opt_items = []
        for s_item, ws_item, nm_item in all_models_nav:
            sel_attr = " selected" if s_item == slug else ""
            lbl_item = f"{ws_item} - {middle_truncate(nm_item, 36)}" if ws_item else middle_truncate(nm_item, 42)
            opt_items.append(f'<option value="{esc(s_item)}.html"{sel_attr}>{esc(lbl_item)}</option>')
        switcher_html = (
            '<select class="model-switcher-select" aria-label="Switch semantic model">'
            + "".join(opt_items)
            + "</select>"
        )

    # Actionable vs Advice findings (Advice does not count in "N findings" or verdict)
    crit_findings = sorted(
        [f for f in findings if f.get("severity") == "bad"],
        key=lambda f: 0 if f.get("report_targets") else 1,
    )
    warn_findings = [f for f in findings if f.get("severity") == "warn"]
    advice_findings = [f for f in findings if f.get("severity") == "info"]
    actionable_findings = crit_findings + warn_findings
    bpa_info = analysis.get("bpa") or {}
    bpa_verdict = bpa_info.get("verdict") or (
        "Action required" if crit_findings else ("Needs attention" if warn_findings else "Healthy")
    )
    verdict_pill_cls = "is-bad" if bpa_verdict == "Action required" else ("is-warn" if bpa_verdict == "Needs attention" else "is-ok")

    def _render_finding_card(f: dict[str, Any]) -> str:
        f_sev = str(f.get("severity") or "warn")
        card_sev_cls = "bad" if f_sev == "bad" else ("ok" if f_sev == "ok" else ("info" if f_sev == "info" else "warn"))
        sev_tag = (
            '<span class="badge badge-bad" style="margin-right:6px">Critical</span>'
            if f_sev == "bad"
            else ('<span class="badge" style="margin-right:6px">Advice</span>' if f_sev == "info" else '<span class="badge badge-warn" style="margin-right:6px">Warning</span>')
        )
        acts_html = _render_finding_action_buttons(f, slug=slug, from_index=False)
        return (
            f'<div class="finding {card_sev_cls}" data-finding-sev="{esc(f_sev)}">'
            f'<div><strong>{sev_tag}{esc(f["title"])}</strong>'
            f'<span>{esc(_finding_detail_for_portal(f, anonymous))}</span>'
            f'{acts_html}</div></div>'
        )

    # Health & Governance Findings HTML (#sec-health): actionable shown directly, Advice & Not Evaluated collapsed by default
    if actionable_findings:
        findings_html = '<div class="finding-list">' + "".join(_render_finding_card(f) for f in actionable_findings) + "</div>"
        health_badge_cls = "badge-bad" if crit_findings else "badge-warn"
        health_badge_lbl = bpa_verdict
    else:
        findings_html = '<div class="finding ok"><div><strong>Healthy model architecture</strong><span>Zero refresh errors, non-production endpoints, bidirectional filter traps, broken report bindings, or critical governance findings detected.</span></div></div>'
        health_badge_cls = "badge-ok"
        health_badge_lbl = "Healthy"

    advice_section_html = ""
    if advice_findings:
        advice_cards_html = '<div class="finding-list">' + "".join(_render_finding_card(f) for f in advice_findings) + "</div>"
        advice_section_html = (
            f'<details class="section-accordion" id="modelAdviceAccordion" style="margin-top:14px">'
            f'<summary><span class="acc-title"><span class="acc-chev">&#9656;</span> Advice (Optional Best-Practice Improvements)</span>'
            f'<span class="badge">{len(advice_findings)} advice item{"s" if len(advice_findings) != 1 else ""}</span></summary>'
            f'<div class="accordion-body">'
            f'<p style="font-size:12px;color:var(--fg-muted);margin:0 0 10px 0">Advice items are optional improvements and do not affect the model health verdict.</p>'
            f'{advice_cards_html}</div></details>'
        )

    bpa_not_eval = bpa_info.get("not_evaluated_rules") or []
    not_eval_html = ""
    if bpa_not_eval:
        ne_rows = "".join(
            f'<tr><td><code>{esc(r.get("rule_id") or "")}</code></td>'
            f'<td><b>{esc(r.get("title") or "")}</b></td>'
            f'<td style="color:var(--fg-muted)">{esc(r.get("reason") or "Metadata not available in this export.")}</td></tr>'
            for r in bpa_not_eval
        )
        not_eval_html = (
            f'<details class="section-accordion" id="modelBpaNotEval" style="margin-top:12px">'
            f'<summary><span class="acc-title"><span class="acc-chev">&#9656;</span> Best-Practice Rules Not Evaluated</span>'
            f'<span class="badge">{len(bpa_not_eval)}</span></summary>'
            f'<div class="accordion-body"><div class="table-scroll"><table class="data-table">'
            f'<thead><tr><th>Rule</th><th>Check</th><th>Why Not Evaluated</th></tr></thead>'
            f'<tbody>{ne_rows}</tbody></table></div></div></details>'
        )

    # Overview Status Row + top Critical Findings Callout (at most 3, X-Ray targets first, omitted when 0)
    broken_reports_on_model = [
        r for r in (analysis.get("reports") or []) if summarize_report_broken_state(r)["is_broken_report"]
    ]
    broken_rep_cnt = len(broken_reports_on_model)
    rt = analysis.get("refresh_telemetry") or {}
    has_refresh_section = bool(
        rt.get("access_status") == "role_restricted"
        or (rt.get("runs_count") or 0) > 0
        or bool(rt.get("schedule_summary"))
    )
    vpax_info = analysis.get("vpax") or {}
    has_size_info = bool(vpax_info.get("source"))
    size_unavailable = (not has_size_info) and (str(analysis.get("model_size_status") or "") == "unavailable")
    size_error_reason = str(analysis.get("model_size_error") or "").strip()

    status_pills: list[str] = [
        f'<a class="status-pill {verdict_pill_cls}" href="#sec-health">Health: {esc(bpa_verdict)}'
        + (f" ({len(actionable_findings)})" if actionable_findings else "")
        + "</a>",
        f'<a class="status-pill" href="#sec-reports">Bound reports: {len(analysis["reports"])}</a>',
    ]
    if broken_rep_cnt > 0:
        status_pills.append(
            f'<a class="status-pill is-bad" href="#sec-reports">{broken_rep_cnt} broken report{"s" if broken_rep_cnt != 1 else ""}</a>'
        )
    if has_refresh_section:
        if rt.get("access_status") == "role_restricted":
            status_pills.append('<a class="status-pill" href="#sec-refresh">Refresh: Not available with your role</a>')
        else:
            r_cls = "is-bad" if str(rt.get("last_status") or "").lower() == "failed" else ("is-ok" if str(rt.get("last_status") or "").lower() == "completed" else "")
            r_lbl = rt.get("last_status") or rt.get("schedule_summary") or "Scheduled"
            status_pills.append(f'<a class="status-pill {r_cls}" href="#sec-refresh">Refresh: {esc(r_lbl)}</a>')
    elif ref_status and ref_status != "Unknown":
        r_cls = "is-bad" if ref_status == "Failed" else ("is-ok" if ref_status in ("Completed", "Local") else "")
        status_pills.append(f'<span class="status-pill {r_cls}">Refresh: {esc(ref_status)}</span>')
    if has_size_info:
        sz_mb = vpax_info.get("total_size_mb")
        sz_tag = str(vpax_info.get("source_label") or "Model size")
        if sz_mb is not None:
            status_pills.append(f'<a class="status-pill" href="#sec-tables">{esc(sz_tag)}: {sz_mb} MB</a>')
    elif size_unavailable:
        status_pills.append(
            f'<a class="status-pill" href="#sec-tables" style="color:var(--fg-muted)" title="{esc(size_error_reason)}">Model size not available</a>'
        )
    overview_status_row_html = f'<div class="overview-status-row">{"".join(status_pills)}</div>'

    overview_critical_html = ""
    if crit_findings:
        crit_items = []
        for cf in crit_findings[:3]:
            c_acts = _render_finding_action_buttons(cf, slug=slug, from_index=False)
            if not c_acts:
                c_acts = '<div class="finding-actions"><a class="lin-btn" href="#sec-health" style="text-decoration:none">View in Health &amp; Governance</a></div>'
            crit_items.append(
                f'<div class="overview-critical-item">'
                f'<div><b style="color:var(--bad)">Critical:</b> <b>{esc(cf["title"])}</b></div>'
                f'{c_acts}'
                f'</div>'
            )
        if len(crit_findings) > 3:
            crit_items.append(
                f'<div style="padding-top:4px">'
                f'<a class="lin-btn" href="#sec-health" style="text-decoration:none">Show all {len(crit_findings)} critical findings</a>'
                f'</div>'
            )
        overview_critical_html = f'<div class="overview-critical-box">{"".join(crit_items)}</div>'

    # 2. Modern HTML+SVG Star-Schema Explorer + Relationships Table
    star_payload, facts, dims = build_star_schema_json(analysis)
    star_json = json.dumps(star_payload, ensure_ascii=False).replace("<", "\\u003c")
    rels = parsed["relationships"]
    rel_key_cols: dict[str, set[str]] = collections.defaultdict(set)
    for r in rels:
        rel_key_cols[r["from_table"]].add(r["from_column"])
        rel_key_cols[r["to_table"]].add(r["to_column"])

    if rels:
        rel_rows = "".join(
            f"<tr>"
            f"<td><b>{esc(r['from_table'])}</b>.<code>{esc(r['from_column'])}</code></td>"
            f"<td><code>{'*' if r['cardinality'].startswith('many') else '1'} : {'*' if r['cardinality'].endswith('many') else '1'}</code></td>"
            f"<td><b>{esc(r['to_table'])}</b>.<code>{esc(r['to_column'])}</code></td>"
            f"<td><span class='badge {'badge-warn' if r['bidirectional'] else ''}'>{'Both (Bidirectional)' if r['bidirectional'] else 'Single'}</span></td>"
            f"<td><span class='badge {'badge-ok' if r['active'] else 'badge-warn'}'>{'Active' if r['active'] else 'Inactive (USERELATIONSHIP)'}</span></td>"
            f"</tr>"
            for r in rels
        )
        rel_open = " open" if len(rels) <= 12 else ""
        bidi_cnt = stats["bidirectional_relationships"]
        bidi_badge = f'<span class="badge badge-warn">{bidi_cnt} Bi-Di</span>' if bidi_cnt else '<span class="badge badge-ok">Single-direction clean</span>'
        rel_table_html = (
            f'<details class="section-accordion" style="margin-top:14px"{rel_open}>'
            f'<summary><span class="acc-title"><span class="acc-chev">&#9656;</span> Relationship Join Matrix</span>'
            f'<span style="display:flex;gap:6px;align-items:center"><span class="badge badge-accent">{len(rels)} joins</span>{bidi_badge}</span></summary>'
            f'<div class="accordion-body"><div class="table-scroll sticky-table-scroll"><table class="data-table">'
            f"<thead><tr><th>Many / Fact Side</th><th>Cardinality</th><th>One / Dimension Side</th><th>Filter Direction</th><th>State</th></tr></thead>"
            f"<tbody>{rel_rows}</tbody></table></div></div></details>"
        )
    else:
        rel_table_html = '<p style="color:var(--fg-muted)">Single-table or standalone model (0 relationships defined).</p>'

    # 3. Data Sources, Upstream Dataflows, Model Size & Tables Blueprint
    upstream_df_html = render_upstream_dataflows_banner(analysis)

    def _fmt_bytes_short(b_val: int | None) -> str:
        if b_val is None:
            return "-"
        b_int = int(b_val)
        if b_int >= 1024 * 1024:
            return f"{round(b_int / (1024 * 1024), 2)} MB"
        if b_int >= 1024:
            return f"{round(b_int / 1024, 1)} KB"
        return f"{b_int} B"

    model_size_banner_html = ""
    if has_size_info:
        sz_src = str(vpax_info.get("source") or "")
        sz_lbl = str(vpax_info.get("source_label") or "Model size")
        sz_total_mb = vpax_info.get("total_size_mb", 0.0)
        sz_ts_raw = str(vpax_info.get("imported_at") or "").strip()
        sz_ts_disp = sz_ts_raw[:19].replace("T", " ") + (" UTC" if sz_ts_raw.endswith("Z") else "") if sz_ts_raw else ""
        sz_meta_parts: list[str] = [f"<b>{esc(sz_lbl)}</b>: <b>{sz_total_mb} MB</b>"]
        if sz_src == "pbix_storage":
            sz_meta_parts.append("Storage estimate from local .pbix file (not live VertiPaq RAM)")
        else:
            d_mb = round(int(vpax_info.get("data_size_bytes") or 0) / (1024 * 1024), 2)
            dict_mb = round(int(vpax_info.get("dictionary_size_bytes") or 0) / (1024 * 1024), 2)
            sz_meta_parts.append(f"Data: {d_mb} MB &bull; Dictionary: {dict_mb} MB")
        if sz_ts_disp:
            sz_meta_parts.append(f"Measured: {esc(sz_ts_disp)}")
        sz_right_badges: list[str] = []
        if vpax_info.get("ram_savings_applicable") and (vpax_info.get("reclaimable_ram_mb") or 0) > 0:
            pct_s = f" ({vpax_info['reclaimable_ram_pct']}%)" if vpax_info.get("reclaimable_ram_pct") is not None else ""
            sz_right_badges.append(
                f'<span class="badge badge-warn">Unused Import/Dual columns: up to {vpax_info["reclaimable_ram_mb"]} MB{pct_s}</span>'
            )
        ri_cnt_banner = vpax_info.get("ri_violations_count")
        if ri_cnt_banner is not None and int(ri_cnt_banner) > 0:
            sz_right_badges.append(f'<span class="badge badge-warn">{int(ri_cnt_banner)} RI violation(s)</span>')
        model_size_banner_html = (
            f'<div class="size-summary-banner" id="modelSizeBanner">'
            f'<div>{" &bull; ".join(sz_meta_parts)}{render_info_popover_btn("model_size")}</div>'
            f'<div style="display:flex;gap:6px;flex-wrap:wrap">{"".join(sz_right_badges)}</div>'
            f'</div>'
        )
    elif size_unavailable:
        reason_txt = size_error_reason or "Metadata query did not succeed for this semantic model."
        model_size_banner_html = (
            f'<div class="size-summary-banner is-muted" id="modelSizeBanner">'
            f'<div><b>Model size not available:</b> {esc(reason_txt)}{render_info_popover_btn("model_size")}</div>'
            f'</div>'
        )

    ri_rels_by_table: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for r_ri in (vpax_info.get("ri_violation_relationships") or []):
        if isinstance(r_ri, dict):
            ft_l = str(r_ri.get("from_table") or "").lower()
            tt_l = str(r_ri.get("to_table") or "").lower()
            if ft_l:
                ri_rels_by_table[ft_l].append(r_ri)
            if tt_l and tt_l != ft_l:
                ri_rels_by_table[tt_l].append(r_ri)

    def _wrap_endpoint_html(raw_ep: str) -> str:
        """Escape endpoint text and allow clean breaks at '.', '/', '-', ':', '_' and backslash instead of mid-word."""
        safe = esc(raw_ep)
        return re.sub(r"([./:_\\-])", r"\1<wbr>", safe)

    summary_rows = []
    for ts in analysis["table_summaries"]:
        role_badge = (
            '<span class="badge badge-fact">Fact</span>'
            if ts["name"] in facts
            else ('<span class="badge badge-dim">Dimension</span>' if ts["name"] in dims else '<span class="badge">KPI / Table</span>')
        )
        sql_badge = f' <span class="badge badge-warn">{len(ts["native_queries"])} Native SQL</span>' if ts["native_queries"] else ""
        hid_tbl_badge = ' <span class="badge">Hidden</span>' if ts["hidden"] else ""
        ts_vpax = ts.get("vpax") or {}
        size_tds = ""
        if has_size_info:
            t_sz_txt = _fmt_bytes_short(ts_vpax.get("total_size_bytes")) if ts_vpax else "-"
            t_pct_txt = f"{ts_vpax.get('pct_of_model', 0.0)}%" if ts_vpax and ts_vpax.get("pct_of_model") is not None else "-"
            size_tds = f'<td class="col-size"><b>{esc(t_sz_txt)}</b></td><td class="col-share">{esc(t_pct_txt)}</td>'
        ep_txt = ", ".join(ts["details"][:2]) or "-"
        summary_rows.append(
            f"<tr>"
            f'<td class="col-table"><a href="#{_table_anchor(ts["name"])}"><b>{esc(ts["name"])}</b></a>{hid_tbl_badge}</td>'
            f"<td>{role_badge}</td>"
            f'<td class="col-mode"><code>{esc(ts["mode"])}</code></td>'
            f'<td class="col-connector">{esc(", ".join(ts["source_types"]) or "Calculated / Measures")}{sql_badge}</td>'
            f'<td class="col-endpoint">{_wrap_endpoint_html(ep_txt)}</td>'
            f'<td class="col-desc">{esc(ts["description"] or "-")}</td>'
            f'<td class="col-num">{ts["columns_count"]}</td>'
            f'<td class="col-num">{ts["measures_count"]}</td>'
            f'<td class="col-num">{ts["pq_steps"]}</td>'
            f"{size_tds}"
            f"</tr>"
        )

    has_layouts = bool(analysis.get("has_parsed_layouts"))
    bound_reps = analysis.get("reports") or []
    bound_rep_cnt = len(bound_reps)
    scanned_rep_cnt = sum(
        1 for r in bound_reps if isinstance(r.get("layout"), dict) and r["layout"].get("pages")
    )
    if scanned_rep_cnt == bound_rep_cnt:
        rep_scope_html = f"<b>{scanned_rep_cnt} scanned bound report{'s' if scanned_rep_cnt != 1 else ''}</b>"
    else:
        unscanned_rep_cnt = bound_rep_cnt - scanned_rep_cnt
        rep_scope_html = (
            f"<b>{scanned_rep_cnt} of {bound_rep_cnt} bound reports</b> "
            f"({unscanned_rep_cnt} bound report{'s' if unscanned_rep_cnt != 1 else ''} without readable visual layout)"
        )
    scope_icon_svg = (
        '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/></svg>'
    )
    raw_tables_by_name = {t["name"]: t for t in parsed["tables"] if not re.match(r"^'?(LocalDateTable|DateTableTemplate)_", t["name"])}
    blueprint_cards = []
    consistent_tbl_open = " open" if len(analysis["table_summaries"]) <= 3 else ""
    badge_tone_cls = {
        "accent": "badge badge-accent",
        "ok": "badge badge-ok",
        "warn": "badge badge-warn",
        "dim": "badge badge-dim",
    }
    for ts in analysis["table_summaries"]:
        raw_t = raw_tables_by_name.get(ts["name"])
        if not raw_t:
            continue
        key_set = rel_key_cols.get(ts["name"], set())
        hid_col_badge_html = ' <span class="badge">Hidden</span>'
        tbl_has_col_size = has_size_info and any(isinstance(c.get("vpax"), dict) for c in raw_t["columns"])
        tbl_has_col_card = tbl_has_col_size and any(
            (c.get("vpax") or {}).get("cardinality") is not None for c in raw_t["columns"]
        )
        col_row_items = []
        for c in raw_t["columns"]:
            c_usage = c.get("usage") or {}
            c_status = c_usage.get("status", "used")
            c_badges = c_usage.get("badges") or []
            if not c_badges and c["name"] in key_set:
                c_badges = [{"label": "Key", "tone": "accent"}]
            if c_badges:
                usage_cell_html = '<div style="display:flex;gap:4px;flex-wrap:wrap">' + "".join(
                    f'<span class="{badge_tone_cls.get(b.get("tone", "dim"), "badge")}">{esc(b["label"])}</span>'
                    for b in c_badges
                ) + "</div>"
            elif has_layouts and c_status == "unused":
                usage_cell_html = '<span class="badge badge-warn" title="Unreferenced across model relationships, DAX, SortBy, hierarchies, field parameters, RLS, refresh policies, and scanned reports">Unused</span>'
            else:
                usage_cell_html = '<span style="color:var(--fg-muted)">-</span>'
            sort_note = f' <span class="badge badge-dim" title="Sorted by column {esc(c["sort_by"])}">Sort: {esc(c["sort_by"])}</span>' if c.get("sort_by") else ""
            row_usage_attr = "unused" if (has_layouts and c_status == "unused") else "used"
            c_vpax = c.get("vpax") or {}
            c_sz_td = f"<td>{esc(_fmt_bytes_short(c_vpax.get('total_size_bytes')))}</td>" if tbl_has_col_size else ""
            c_card_val = c_vpax.get("cardinality")
            c_card_td = (
                f"<td>{f'{int(c_card_val):,}' if c_card_val is not None else '-'}</td>"
                if tbl_has_col_card
                else ""
            )
            col_row_items.append(
                f'<tr data-column-usage="{row_usage_attr}">'
                f"<td><b>{esc(c['name'])}</b>{hid_col_badge_html if c['hidden'] else ''}{sort_note}</td>"
                f"<td><code>{esc(c['type'] or '-')}</code></td>"
                f"<td>{usage_cell_html}</td>"
                f"<td>{esc(c['source'] or ('Calculated DAX' if c['expr'] else '-'))}</td>"
                f"<td>{esc(c['format'] or '-')}</td>"
                f"<td>{esc(c['description'] or '-')}</td>"
                f"{c_sz_td}{c_card_td}"
                f"</tr>"
            )
        col_rows = "".join(col_row_items)
        extra_col_ths = ("<th>Size</th>" if tbl_has_col_size else "") + ("<th>Cardinality</th>" if tbl_has_col_card else "")
        cols_html = (
            '<div class="table-scroll"><table class="data-table">'
            f"<thead><tr><th>Column</th><th>Data Type</th><th>Usage</th><th>Origin / Source Column</th><th>Format</th><th>Description</th>{extra_col_ths}</tr></thead>"
            f"<tbody>{col_rows}</tbody></table></div>"
            if col_rows
            else '<p style="margin:0;color:var(--fg-muted)">Measure-only container table (0 physical columns).</p>'
        )
        tbl_ri_rels = ri_rels_by_table.get(ts["name"].lower()) or []
        tbl_ri_note = ""
        if tbl_ri_rels:
            ri_parts = ", ".join(
                f"{r.get('from_table')}[{r.get('from_column')}] -> {r.get('to_table')}[{r.get('to_column')}]"
                for r in tbl_ri_rels[:4]
            )
            tbl_ri_note = (
                f'<div class="finding warn" style="margin-bottom:10px"><div>'
                f'<strong>Referential Integrity violation detected on this table</strong>'
                f'<span>Missing dimension keys in: {esc(ri_parts)}.</span></div></div>'
            )

        calc_col_blocks = "".join(
            f'<div style="margin-top:12px"><b>Calculated Column: <code>{esc(c["name"])}</code></b>'
            f'<div class="code-block"><button type="button" class="copy-btn" data-copy="1">Copy DAX</button><pre>{_highlight_dax(c["expr"])}</pre></div></div>'
            for c in raw_t["columns"]
            if c["expr"]
        )

        part_blocks = []
        for p in raw_t["partitions"]:
            if p["kind"] == "entity":
                ent_schema = p.get("schema_name") or "dbo"
                ent_name = p.get("entity_name") or ts["name"]
                exp_src = p.get("expression_source") or "DatabaseQuery"
                part_blocks.append(
                    f'<div style="margin-top:12px;padding:10px 12px;border:1px solid var(--border);border-radius:8px;background:var(--surface-alt);font-size:12.5px">'
                    f'<b>Direct Lake OneLake Binding (<code>{esc(p["name"])}</code>)</b>: '
                    f'Delta Table <code>{esc(ent_schema)}.{esc(ent_name)}</code> via expression <code>{esc(exp_src)}</code>'
                    f"</div>"
                )
            elif p["code"]:
                if p["kind"] == "m":
                    single_part = len(raw_t["partitions"]) == 1
                    part_blocks.append(
                        render_pq_partition_block(
                            m_code=p["code"],
                            highlight_m_fn=_highlight_m,
                            script_title=f"View Power Query M Script - Partition {p['name']} ({p['mode']})",
                            native_sql_items=ts.get("native_sql") if single_part else None,
                            step_items=ts.get("step_items") if single_part else None,
                        )
                    )
                else:
                    part_blocks.append(
                        f'<div style="margin-top:12px"><b>Calculated Table Expression (<code>{esc(p["name"])}</code>)</b>'
                        f'<div class="code-block"><button type="button" class="copy-btn" data-copy="1">Copy DAX</button><pre>{_highlight_dax(p["code"])}</pre></div></div>'
                    )

        hier_html = ""
        if raw_t["hierarchies"]:
            hier_items = "".join(f"<li><b>{esc(h['name'])}</b>: {' &rarr; '.join(esc(lv) for lv in h['levels'])}</li>" for h in raw_t["hierarchies"])
            hier_html = f'<div style="margin-top:10px"><b>Drill-Down Hierarchies:</b><ul style="margin:4px 0">{hier_items}</ul></div>'

        role_txt = "Fact" if ts["name"] in facts else ("Dimension" if ts["name"] in dims else "Table")
        desc_suffix = f' <span style="font-weight:400;color:var(--fg-muted)">: {esc(ts["description"])}</span>' if ts["description"] else ""
        tbl_unused_cnt = int(ts.get("unused_columns_count") or 0)
        tbl_unused_badge = (
            f'<span class="badge badge-warn" title="Columns unreferenced across model relationships, DAX, SortBy, hierarchies, RLS, and scanned reports">{tbl_unused_cnt} unused</span>'
            if (has_layouts and tbl_unused_cnt > 0)
            else ""
        )
        ts_vpax_hdr = ts.get("vpax") or {}
        tbl_size_badge = ""
        if has_size_info and ts_vpax_hdr:
            t_mb_s = _fmt_bytes_short(ts_vpax_hdr.get("total_size_bytes"))
            t_pct_s = f" ({ts_vpax_hdr['pct_of_model']}%)" if ts_vpax_hdr.get("pct_of_model") is not None else ""
            tbl_size_badge = f'<span class="badge">{esc(t_mb_s)}{esc(t_pct_s)}</span>'
            if ts_vpax_hdr.get("row_count") is not None:
                tbl_size_badge += f'<span class="badge">{int(ts_vpax_hdr["row_count"]):,} rows</span>'
        unused_tbl_tokens = " unused unreferenced unused columns unreferenced columns" if (has_layouts and tbl_unused_cnt > 0) else ""
        tbl_search_blob = (ts["name"] + " " + ts["description"] + " " + " ".join(c["name"] for c in raw_t["columns"]) + unused_tbl_tokens).lower()
        blueprint_cards.append(
            f'<details class="table-blueprint" id="{_table_anchor(ts["name"])}"{old_anchor_attr("t-", ts["name"])}{consistent_tbl_open} data-searchable="{esc(tbl_search_blob)}">'
            f"<summary><span>{esc(ts['name'])}{desc_suffix}</span>"
            f'<div class="model-meta"><span class="badge badge-accent">{role_txt}</span><span class="badge">{ts["columns_count"]} cols</span>{tbl_size_badge}{tbl_unused_badge}<span class="badge">{ts["pq_steps"]} PQ steps</span></div></summary>'
            f'<div class="blueprint-body">{tbl_ri_note}{cols_html}{hier_html}{calc_col_blocks}{"".join(part_blocks)}</div>'
            f"</details>"
        )

    _studio_reports_chk = "Include report visual layouts & report-level DAX"
    _unavail_reason_title = (
        f'Unavailable: bound report layouts were not scanned. Re-scan in Studio with "{_studio_reports_chk}" enabled (Contributor+ role).'
    )

    col_usage_pills_html = ""
    col_unused_scope_html = ""
    unused_cols_stat = 0
    if stats["columns"] > 0:
        if has_layouts:
            used_cols_stat = stats.get("used_columns", stats["columns"])
            unused_cols_stat = int(stats.get("unused_columns", 0) or 0)
            col_cleanup_btn_html = (
                '<button type="button" class="lin-btn csx-export-btn" data-open-cleanup-dialog="columns" data-print-hide="1">Clean up unused fields...</button>'
                if unused_cols_stat > 0
                else ""
            )
            col_usage_pills_html = (
                f'<div class="view-toggle" role="group" aria-label="Filter columns by model and report usage">'
                f'<button type="button" class="view-btn active" data-col-usage="all">All Columns ({stats["columns"]})</button>'
                f'<button type="button" class="view-btn" data-col-usage="used">Used ({used_cols_stat})</button>'
                f'<button type="button" class="view-btn" data-col-usage="unused" title="Columns with zero references in model internals or scanned reports">Unused ({unused_cols_stat})</button>'
                f"</div>{col_cleanup_btn_html}"
            )
            col_unused_scope_html = (
                f'<div class="usage-scope-note" id="colUnusedScopeNote" role="status">'
                f"{scope_icon_svg}"
                f"<div><b>Static scan scope:</b> Unreferenced across model relationships, DAX, SortBy, hierarchies, field parameters, RLS, refresh policies, and {rep_scope_html}. "
                f"Before deleting, verify no unscanned workspaces, Personal Workspaces, Analyze in Excel, Paginated Reports, or composite models use these columns.</div>"
                f"</div>"
            )
        else:
            col_usage_pills_html = (
                f'<div class="view-toggle" role="group" aria-label="Filter columns by model and report usage">'
                f'<button type="button" class="view-btn active" data-col-usage="all">All Columns ({stats["columns"]})</button>'
                f'<button type="button" class="view-btn is-unavailable" aria-disabled="true" data-unavailable-note="colUnavailableNote" title="{esc(_unavail_reason_title)}">Unused</button>'
                f'</div>'
                f'<button type="button" class="lin-btn is-unavailable" aria-disabled="true" data-open-cleanup-dialog="columns" data-unavailable-note="colUnavailableNote" data-print-hide="1" title="{esc(_unavail_reason_title)}">Clean up unused fields...</button>'
            )
            col_unused_scope_html = (
                f'<div class="usage-scope-note" id="colUnavailableNote" role="status">'
                f"{scope_icon_svg}"
                f'<div><b>Unused column detection unavailable:</b> Bound report layouts were not scanned for this model. Re-scan in Studio with <b>{esc(_studio_reports_chk)}</b> enabled (Contributor+ role).</div>'
                f"</div>"
            )

    expr_html = ""
    if parsed["expressions"]:
        expr_items = []
        for ex in parsed["expressions"]:
            ex_desc = f' <span style="color:var(--fg-muted)">({esc(ex["description"])})</span>' if ex["description"] else ""
            expr_items.append(
                f'<div style="margin-bottom:10px"><b><code>{esc(ex["name"])}</code></b>{ex_desc}'
                f'<div class="code-block"><button type="button" class="copy-btn" data-copy="1">Copy M</button><pre>{_highlight_m(ex["code"])}</pre></div></div>'
            )
        expr_html = f'<div class="card" style="margin-top:16px"><h3 style="margin-top:0;font-size:15px">Shared Power Query Parameters &amp; Functions ({len(parsed["expressions"])})</h3>{"".join(expr_items)}</div>'

    # 4. Structured DAX Library (Auto-Formatted Multi-Line DAX + Consistent Display Folders)
    lin_measures = analysis["lineage"] or {}
    depths = _compute_measure_depths(lin_measures)
    consistent_folder_open = " open" if stats["measures"] <= 30 else ""
    dax_groups_html: list[str] = []

    for tbl in sorted(parsed["tables"], key=lambda x: x["name"].lower()):
        if not tbl["measures"]:
            continue
        by_folder: dict[str, list[dict]] = collections.defaultdict(list)
        for m in tbl["measures"]:
            folder = (m.get("folder") or "General Measures").strip()
            by_folder[folder].append(m)

        folder_blocks: list[str] = []
        for folder_name in sorted(by_folder.keys(), key=lambda f: ("" if f == "General Measures" else f.lower())):
            ms = by_folder[folder_name]
            base_ms = sorted([m for m in ms if depths.get(f"{tbl['name']}[{m['name']}]", 0) == 0], key=lambda x: x["name"].lower())
            derived_ms = sorted(
                [m for m in ms if depths.get(f"{tbl['name']}[{m['name']}]", 0) > 0],
                key=lambda x: (depths.get(f"{tbl['name']}[{x['name']}]", 1), x["name"].lower()),
            )

            def _render_m_card(m: dict) -> str:
                m_name = m["name"]
                m_key = f"{tbl['name']}[{m_name}]"
                anchor = _measure_anchor(tbl["name"], m_name)
                li = lin_measures.get(m_key) or {}
                d_val = depths.get(m_key, 0)
                tier_badge = '<span class="badge badge-dim">Base Measure</span>' if d_val == 0 else f'<span class="badge badge-accent">Derived KPI (Tier {d_val})</span>'
                fmt_badge = f'<span class="badge">Format: {esc(m["format"])}</span>' if m.get("format") else ""
                hid_badge = '<span class="badge badge-warn">Hidden</span>' if m.get("hidden") else ""
                is_used_any = bool(li.get("is_used_any", True))
                usage_attr = "used" if is_used_any else "unused"
                unused_badge = '<span class="badge badge-warn" title="Unreferenced across model expressions, scanned reports, and downstream used measures">Unused</span>' if (has_layouts and not is_used_any) else ""
                m_unused_tokens = " unused unreferenced unused measures unreferenced measures" if (has_layouts and not is_used_any) else ""
                desc_html = f'<div class="measure-desc">{esc(m["description"])}</div>' if m.get("description") else ""

                up_chips = []
                for um_key in li.get("upstream_measures", []):
                    um_info = lin_measures.get(um_key) or {"table": tbl["name"], "name": um_key}
                    up_chips.append(f'<a class="dep-chip" href="#{_measure_anchor(um_info["table"], um_info["name"])}">[{esc(um_info["name"])}]</a>')
                for uc in li.get("upstream_columns", []):
                    uc_tbl, _ = split_qualified_ref(uc)
                    up_chips.append(f'<a class="dep-chip" href="#{_table_anchor(uc_tbl)}">{esc(uc)}</a>')

                down_chips = []
                for dm_key in li.get("downstream_measures", []):
                    dm_info = lin_measures.get(dm_key) or {"table": tbl["name"], "name": dm_key}
                    down_chips.append(f'<a class="dep-chip" href="#{_measure_anchor(dm_info["table"], dm_info["name"])}">[{esc(dm_info["name"])}]</a>')

                rep_chips = []
                for ru in li.get("used_in_reports") or []:
                    r_lbl = middle_truncate(ru.get("report_name", "Report"), 32)
                    v_cnt = ru.get("visual_count", 1)
                    rep_chips.append(
                        f'<button type="button" class="dep-chip xray-chip" data-open-xray="rep:{esc(ru.get("report_id", ""))}" '
                        f'title="Click to inspect report layout">{esc(r_lbl)} ({v_cnt} vis)</button>'
                    )

                deps_html = ""
                if up_chips:
                    deps_html += f'<div class="dep-row"><span>Reads:</span>{"".join(up_chips)}</div>'
                if down_chips:
                    deps_html += f'<div class="dep-row"><span>Used by:</span>{"".join(down_chips)}</div>'
                if rep_chips:
                    deps_html += f'<div class="dep-row"><span>Reports:</span>{"".join(rep_chips)}</div>'

                ds_id_str = analysis.get("dataset_id") or ""
                e2e_mid = f"m:{ds_id_str}:{m_key}" if ds_id_str else ""
                actions_html = ""
                if e2e_mid:
                    actions_html = (
                        f'<div class="measure-actions-row">'
                        f'<button type="button" class="lin-btn" data-trace-e2e="{esc(e2e_mid)}">Trace to SQL &rarr;</button>'
                        f'<button type="button" class="lin-btn" data-export-measure-md="{esc(e2e_mid)}">Measure Doc (.md)</button>'
                        f'<button type="button" class="lin-btn" data-export-measure-doc="{esc(e2e_mid)}">Word (.doc)</button>'
                        f"</div>"
                    )

                return (
                    f'<div class="measure-card" id="{anchor}"{old_anchor_attr("m-", tbl["name"], m_name)} data-measure-usage="{usage_attr}" data-searchable="{esc((m_name + " " + m.get("description", "") + " " + m.get("expr", "") + m_unused_tokens).lower())}">'
                    f'<div class="measure-head"><span class="measure-name">{esc(m_name)}</span><div class="model-meta">{tier_badge}{fmt_badge}{hid_badge}{unused_badge}</div></div>'
                    f"{desc_html}"
                    f'<div class="code-block"><button type="button" class="copy-btn" data-copy="1">Copy DAX</button><pre>{_highlight_dax(m.get("expr", ""), auto_pretty=True)}</pre></div>'
                    f"{deps_html}"
                    f"{actions_html}"
                    f"</div>"
                )

            tier_sections = []
            if base_ms:
                tier_sections.append(f'<div class="dax-tier-label">Tier 1: Base Aggregations ({len(base_ms)})</div><div class="measure-grid">' + "".join(_render_m_card(m) for m in base_ms) + "</div>")
            if derived_ms:
                tier_sections.append(f'<div class="dax-tier-label">Tier 2+: Derived &amp; Time-Intelligence KPIs ({len(derived_ms)})</div><div class="measure-grid">' + "".join(_render_m_card(m) for m in derived_ms) + "</div>")

            folder_blocks.append(
                f'<details class="dax-folder-details"{consistent_folder_open}>'
                f'<summary><span>Display Folder: {esc(folder_name)}</span><span class="badge">{len(ms)} measure{"s" if len(ms) != 1 else ""}</span></summary>'
                f'<div class="dax-folder-body">{"".join(tier_sections)}</div>'
                f"</details>"
            )

        dax_groups_html.append(
            f'<details class="dax-table-group" open>'
            f'<summary><span>Measure Host Table: {esc(tbl["name"])}</span><span class="badge badge-accent">{len(tbl["measures"])} measures</span></summary>'
            + "".join(folder_blocks)
            + "</details>"
        )

    dax_list_rows: list[str] = []
    for tbl in sorted(parsed["tables"], key=lambda x: x["name"].lower()):
        for m in sorted(tbl["measures"], key=lambda x: ((x.get("folder") or "").lower(), x["name"].lower())):
            m_key = f"{tbl['name']}[{m['name']}]"
            d_val = depths.get(m_key, 0)
            tier_txt = "Base" if d_val == 0 else f"Tier {d_val}"
            li = lin_measures.get(m_key) or {}
            reads_cnt = len(li.get("upstream_measures", [])) + len(li.get("upstream_columns", []))
            used_cnt = len(li.get("downstream_measures", [])) + len(li.get("used_in_reports") or [])
            is_used_any = bool(li.get("is_used_any", True))
            usage_attr = "used" if is_used_any else "unused"
            m_unused_tokens = " unused unreferenced unused measures unreferenced measures" if (has_layouts and not is_used_any) else ""
            used_by_cell = (
                '<span class="badge badge-warn" title="Unreferenced across model expressions, scanned reports, and downstream used measures">Unused</span>'
                if (has_layouts and not is_used_any)
                else str(used_cnt)
            )
            one_line = re.sub(r"\s+", " ", m.get("expr", "")).strip()
            preview = (one_line[:110] + "...") if len(one_line) > 110 else one_line
            anchor = _measure_anchor(tbl["name"], m["name"])
            dax_list_rows.append(
                f'<tr data-measure-usage="{usage_attr}" data-searchable="{esc((m["name"] + " " + tbl["name"] + " " + (m.get("folder") or "") + " " + one_line + m_unused_tokens).lower())}">'
                f'<td><a href="#{anchor}"><b>{esc(m["name"])}</b></a></td>'
                f"<td>{esc(tbl['name'])}</td>"
                f"<td>{esc(m.get('folder') or 'General')}</td>"
                f"<td><span class='badge {'badge-dim' if d_val == 0 else 'badge-accent'}'>{tier_txt}</span></td>"
                f"<td><code>{esc(m.get('format') or '-')}</code></td>"
                f"<td>{reads_cnt}</td>"
                f"<td>{used_by_cell}</td>"
                f"<td><code style='font-size:11.5px'>{esc(preview)}</code></td>"
                f"</tr>"
            )

    dax_usage_pills_html = ""
    dax_unused_scope_html = ""
    unused_measures_stat = int(stats.get("unused_measures", 0) or 0)
    if stats["measures"] > 0:
        if has_layouts:
            dax_cleanup_btn_html = (
                '<button type="button" class="lin-btn csx-export-btn" data-open-cleanup-dialog="measures" data-print-hide="1">Clean up unused fields...</button>'
                if unused_measures_stat > 0
                else ""
            )
            dax_usage_pills_html = (
                f'<div class="view-toggle" role="group" aria-label="Filter measures by model and report usage">'
                f'<button type="button" class="view-btn active" data-dax-usage="all">All Measures ({stats["measures"]})</button>'
                f'<button type="button" class="view-btn" data-dax-usage="used">Used ({stats["used_measures"]})</button>'
                f'<button type="button" class="view-btn" data-dax-usage="unused" title="Measures unreferenced across model expressions, scanned reports, and downstream used measures">Unused ({unused_measures_stat})</button>'
                f"</div>{dax_cleanup_btn_html}"
            )
            dax_unused_scope_html = (
                f'<div class="usage-scope-note" id="daxUnusedScopeNote" role="status">'
                f"{scope_icon_svg}"
                f"<div><b>Static scan scope:</b> Unreferenced across model expressions, visual projections, filters, report-level DAX, and upstream measure chains in {rep_scope_html}. "
                f"Before deleting, verify no unscanned workspaces, Personal Workspaces, Analyze in Excel, or Paginated Reports reference these measures.</div>"
                f"</div>"
            )
        else:
            dax_usage_pills_html = (
                f'<div class="view-toggle" role="group" aria-label="Filter measures by model and report usage">'
                f'<button type="button" class="view-btn active" data-dax-usage="all">All Measures ({stats["measures"]})</button>'
                f'<button type="button" class="view-btn is-unavailable" aria-disabled="true" data-unavailable-note="daxUnavailableNote" title="{esc(_unavail_reason_title)}">Unused</button>'
                f'</div>'
                f'<button type="button" class="lin-btn is-unavailable" aria-disabled="true" data-open-cleanup-dialog="measures" data-unavailable-note="daxUnavailableNote" data-print-hide="1" title="{esc(_unavail_reason_title)}">Clean up unused fields...</button>'
            )
            dax_unused_scope_html = (
                f'<div class="usage-scope-note" id="daxUnavailableNote" role="status">'
                f"{scope_icon_svg}"
                f'<div><b>Unused measure detection unavailable:</b> Bound report layouts were not scanned for this model. Re-scan in Studio with <b>{esc(_studio_reports_chk)}</b> enabled (Contributor+ role).</div>'
                f"</div>"
            )

    csx_cleanup_script_tag = ""
    if has_layouts and (unused_cols_stat > 0 or unused_measures_stat > 0):
        from .mcp_tools import _order_measures_leaf_first, collect_unused_fields, compute_unused_dependents
        from .vpax_parser import table_supports_ram_savings

        unused_info = collect_unused_fields(
            analysis, field_type="all", include_hidden=True, include_calculated=True
        )
        raw_unused_cols = list(unused_info.get("unused_columns") or [])
        raw_unused_meas = list(unused_info.get("unused_measures") or [])
        deps_map = compute_unused_dependents(analysis, raw_unused_cols, raw_unused_meas)
        ts_mode_by_low = {
            (ts_item["name"] or "").lower(): (ts_item.get("mode") or ts_item.get("storage_mode") or "")
            for ts_item in analysis.get("table_summaries") or []
        }
        col_vpax_by_pair: dict[tuple[str, str], dict[str, Any]] = {}
        for raw_tbl_item in parsed.get("tables") or []:
            tl_k = (raw_tbl_item.get("name") or "").lower()
            for raw_col_item in raw_tbl_item.get("columns") or []:
                if isinstance(raw_col_item.get("vpax"), dict):
                    col_vpax_by_pair[(tl_k, (raw_col_item.get("name") or "").lower())] = raw_col_item["vpax"]

        ram_ok_global = bool(vpax_info.get("ram_savings_applicable"))
        dlg_cols = []
        for uc in sorted(raw_unused_cols, key=lambda x: (x["table"].lower(), x["name"].lower())):
            tl_k = uc["table"].lower()
            cl_k = uc["name"].lower()
            c_vp = col_vpax_by_pair.get((tl_k, cl_k)) or {}
            c_bytes = int(c_vp.get("total_size_bytes") or 0)
            c_ram_elig = bool(ram_ok_global and table_supports_ram_savings(ts_mode_by_low.get(tl_k, "")) and c_bytes > 0)
            dlg_cols.append(
                {
                    "table": uc["table"],
                    "name": uc["name"],
                    "ref": uc["ref"],
                    "hidden": bool(uc.get("hidden")),
                    "size_bytes": c_bytes if c_ram_elig else 0,
                    "ram_eligible": c_ram_elig,
                    "dependents": deps_map.get(uc["ref"], []),
                }
            )
        ordered_unused_meas = _order_measures_leaf_first(raw_unused_meas)
        dlg_meas = [
            {
                "table": um["table"],
                "name": um["name"],
                "ref": um["ref"],
                "hidden": bool(um.get("hidden")),
                "folder": um.get("folder") or "",
                "dependents": deps_map.get(um["ref"], []),
            }
            for um in ordered_unused_meas
        ]
        cleanup_dialog_payload = {
            "model": analysis["name"],
            "workspace": analysis["workspace"],
            "slug": slug,
            "scanned_reports": scanned_rep_cnt,
            "total_reports": bound_rep_cnt,
            "ram_savings_applicable": ram_ok_global,
            "caveats": list(
                analysis.get("unused_audit_caveats")
                or [
                    "Analyze in Excel, Paginated Reports (.rdl), external XMLA clients, and downstream composite models cannot be observed statically."
                ]
            ),
            "columns": dlg_cols,
            "measures": dlg_meas,
        }
        dlg_json_str = json.dumps(cleanup_dialog_payload, ensure_ascii=False).replace("<", "\\u003c")
        csx_cleanup_script_tag = f'<script type="application/json" id="cleanupDialogData">{dlg_json_str}</script>\n'

    if dax_groups_html:
        dax_scroll_cls = "table-scroll sticky-table-scroll" if len(dax_list_rows) > 12 else "table-scroll"
        dax_section_body = (
            f'<div id="daxListContainer"><div class="{dax_scroll_cls}"><table class="data-table">'
            f"<thead><tr><th>Measure</th><th>Host Table</th><th>Display Folder</th><th>Tier</th><th>Format</th><th>Reads</th><th>Used By</th><th>DAX Preview</th></tr></thead>"
            f'<tbody>{"".join(dax_list_rows)}</tbody></table></div></div>'
            f'<div id="daxCardsContainer" style="display:none">{"".join(dax_groups_html)}</div>'
        )
    else:
        dax_section_body = '<div class="card"><p style="margin:0;color:var(--fg-muted)">No DAX measures are defined in this semantic model.</p></div>'

    # 5. Model Live Lineage JSON
    lineage_json = json.dumps(_build_model_lineage_json(analysis, e2e_graph=e2e_graph), ensure_ascii=False).replace("<", "\\u003c")

    # 6. RLS, Downstream Reports & Governance (Overflow-Safe & Proportioned)
    rls_blocks = []
    for role in parsed["roles"]:
        filt_rows = "".join(
            f'<div style="margin-top:8px"><b>Table <code>{esc(tp["table"])}</code></b>'
            f'<div class="code-block"><button type="button" class="copy-btn" data-copy="1">Copy DAX</button><pre>{_highlight_dax(tp["filter_dax"] or "TRUE()")}</pre></div></div>'
            for tp in role["filters"]
        )
        rls_blocks.append(f'<div class="card" style="margin-bottom:10px"><b>RLS Role: {esc(role["name"])}</b> <span class="badge">{esc(role["permission"])}</span>{filt_rows or "<p>No table filter expressions</p>"}</div>')
    rls_html = "".join(rls_blocks) if rls_blocks else '<div class="card"><p style="margin:0;color:var(--fg-muted)">No Row-Level Security (RLS) roles defined in this model.</p></div>'

    reports_html = render_model_reports_html(analysis)
    access_html = render_model_access_html(analysis, anonymous=anonymous)

    # Build Slide-Over X-Ray Registry for bound Reports & Upstream Dataflows
    xray_items: dict[str, Any] = {}
    report_order: list[str] = []
    for rep in analysis.get("reports") or []:
        rid = f"rep:{rep['id']}"
        report_order.append(rid)
        xray_items[rid] = build_report_xray_entry(
            rep=rep,
            model_name=analysis["name"],
            model_slug=slug,
            model_workspace=analysis["workspace"],
            highlight_dax_fn=lambda expr: _highlight_dax(expr, auto_pretty=True),
            from_index=False,
            anonymous=anonymous,
            e2e_graph=e2e_graph,
            dataset_id=analysis.get("dataset_id") or "",
        )
    for df in analysis.get("upstream_dataflows") or []:
        did = f"df:{df['id']}"
        xray_items[did] = build_dataflow_xray_entry(df, _highlight_m, extract_m_steps)
    if isinstance(e2e_graph, dict) and isinstance(e2e_graph.get("nodes"), dict):
        for nid_k, n_obj in e2e_graph["nodes"].items():
            if isinstance(n_obj, dict) and n_obj.get("kind") == "fabric_notebook":
                raw_nb_id = nid_k[3:] if nid_k.startswith("nb:") else nid_k
                xray_items[f"nb:{raw_nb_id}"] = build_notebook_xray_entry(
                    {
                        "id": raw_nb_id,
                        "name": n_obj.get("name", raw_nb_id),
                        "workspace": n_obj.get("workspace", ""),
                        "language": n_obj.get("language", "pyspark"),
                        "default_lakehouse": n_obj.get("default_lakehouse", ""),
                        "reads": n_obj.get("reads") or [],
                        "writes": n_obj.get("writes") or [],
                        "code_preview": n_obj.get("code") or "",
                    }
                )

    xray_json = json.dumps({"items": xray_items, "reportOrder": report_order}, ensure_ascii=False).replace("<", "\\u003c")

    # Conditional #sec-refresh and #sec-cleanup sections (flat siblings; full Step B1 data)
    refresh_section_html = ""
    refresh_toc_li = ""
    if has_refresh_section:
        if rt.get("access_status") == "role_restricted":
            ref_body = (
                '<div class="card" style="color:var(--fg-muted)">'
                '<p style="margin:0 0 4px 0;font-size:13.5px;font-weight:650;color:var(--fg)">Not available with your role</p>'
                '<p style="margin:0;font-size:12.5px">Power BI returned HTTP 403 for refresh history and schedule. Dataset Write or workspace Contributor+ access is required to read refresh telemetry.</p>'
                '</div>'
            )
            ref_toc_badge = "403"
        else:
            last_st = str(rt.get("last_status") or ref_status or "Unknown")
            last_cls = "is-ok" if last_st.lower() == "completed" else ("is-bad" if last_st.lower() == "failed" else "")
            runs_c = int(rt.get("runs_count") or 0)
            comp_c = int(rt.get("completed_count") or 0)
            fail_c = int(rt.get("failed_count") or 0)
            fail_pct = rt.get("failure_rate_pct")
            fail_disp = f"{fail_pct}%" if fail_pct is not None else "-"
            fail_cls = "is-bad" if (fail_pct or 0) >= 25 else ("is-warn" if (fail_pct or 0) > 0 else "is-ok")
            med_disp = format_duration_short(rt.get("median_duration_sec"))
            p95_val = rt.get("p95_duration_sec")
            if comp_c >= 10 and p95_val is not None:
                p95_disp = format_duration_short(p95_val)
                p95_cls = ""
                p95_sub = f"Across {comp_c} completed runs"
            else:
                p95_disp = "Shown after 10+ completed runs"
                p95_cls = "is-muted"
                p95_sub = f"{comp_c} completed run{'s' if comp_c != 1 else ''} recorded"

            sched_html = (
                f'<div style="margin-bottom:12px;font-size:12.5px;color:var(--fg-muted)">Schedule: <b style="color:var(--fg)">{esc(rt["schedule_summary"])}</b></div>'
                if rt.get("schedule_summary")
                else ""
            )
            clash_html = ""
            if rt.get("dataflow_clash_warnings"):
                clash_cards = "".join(
                    f'<div class="finding warn"><div><strong>Upstream Dataflow timing overlap</strong><span>{esc(w)}</span></div></div>'
                    for w in rt["dataflow_clash_warnings"]
                )
                clash_html = f'<div class="finding-list" style="margin-bottom:12px">{clash_cards}</div>'

            hist_runs = (rt.get("history") or [])[:20]
            hist_html = ""
            if hist_runs:
                h_rows = []
                for hr in hist_runs:
                    hst = str(hr.get("status") or "Unknown")
                    hb_cls = "badge-ok" if hst.lower() == "completed" else ("badge-bad" if hst.lower() == "failed" else "badge-warn")
                    st_str = str(hr.get("start_time") or "-")[:19].replace("T", " ")
                    h_rows.append(
                        f"<tr>"
                        f"<td><code>{esc(st_str)}</code></td>"
                        f"<td>{esc(hr.get('refresh_type') or '-')}</td>"
                        f'<td><span class="badge {hb_cls}">{esc(hst)}</span></td>'
                        f"<td>{esc(format_duration_short(hr.get('duration_sec')))}</td>"
                        f"<td style='color:var(--fg-muted)'>{esc(hr.get('error_summary') or '-')}</td>"
                        f"</tr>"
                    )
                hist_html = (
                    f'<details class="section-accordion">'
                    f'<summary><span class="acc-title"><span class="acc-chev">&#9656;</span> Recent Refresh History</span>'
                    f'<span class="badge">{len(hist_runs)} run{"s" if len(hist_runs) != 1 else ""}</span></summary>'
                    f'<div class="accordion-body"><div class="table-scroll"><table class="data-table">'
                    f'<thead><tr><th>Started (UTC)</th><th>Type</th><th>Status</th><th>Duration</th><th>Error Excerpt</th></tr></thead>'
                    f'<tbody>{"".join(h_rows)}</tbody></table></div></div></details>'
                )

            ref_body = (
                f'<div class="refresh-kpi-grid">'
                f'<div class="refresh-kpi-card"><div class="rval {last_cls}">{esc(last_st)}</div><div class="rlbl">Last Refresh Status</div></div>'
                f'<div class="refresh-kpi-card"><div class="rval {fail_cls}">{esc(fail_disp)}</div><div class="rlbl">Failure Rate ({fail_c} of {runs_c} runs)</div></div>'
                f'<div class="refresh-kpi-card"><div class="rval">{esc(med_disp)}</div><div class="rlbl">Median Duration</div></div>'
                f'<div class="refresh-kpi-card"><div class="rval {p95_cls}">{esc(p95_disp)}</div><div class="rlbl">p95 Duration ({esc(p95_sub)})</div></div>'
                f'</div>'
                f'{sched_html}{clash_html}{hist_html}'
            )
            ref_toc_badge = str(runs_c or "Sched")
        refresh_section_html = (
            f'\n    <section class="section" id="sec-refresh">\n'
            f'      <div class="section-header">\n'
            f'        <div><h2>Refresh Reliability{render_info_popover_btn("refresh")}</h2><div class="hint">Recent refresh runs, duration percentiles, and scheduled refresh settings</div></div>\n'
            f'      </div>\n'
            f'      {ref_body}\n'
            f'    </section>\n'
        )
        refresh_toc_li = f'      <li><a href="#sec-refresh"><span>Refresh Reliability</span><span class="toc-count">{esc(ref_toc_badge)}</span></a></li>\n'

    total_unused_fields = int(unused_cols_stat) + int(unused_measures_stat)
    has_cleanup_section = bool((has_layouts and total_unused_fields > 0) or (not has_layouts))
    cleanup_section_html = ""
    cleanup_toc_li = ""
    if has_cleanup_section:
        caveats_list = analysis.get("unused_audit_caveats") or [
            "Analyze in Excel, Paginated Reports (.rdl), external XMLA clients, and downstream composite models cannot be observed statically."
        ]
        caveats_ul = '<ul class="caveat-list">' + "".join(f"<li>{esc(cv)}</li>" for cv in caveats_list) + "</ul>"
        if has_layouts:
            ram_line_html = ""
            if vpax_info.get("ram_savings_applicable"):
                rec_mb = vpax_info.get("reclaimable_ram_mb") or 0.0
                rec_pct = vpax_info.get("reclaimable_ram_pct")
                pct_part = f" ({rec_pct}% of model)" if rec_pct is not None else ""
                ram_line_html = (
                    f'<p style="margin:6px 0 8px 0;font-size:13px">'
                    f'<b>Estimated Import/Dual RAM savings:</b> up to <b>{rec_mb} MB</b>{esc(pct_part)} '
                    f'<span style="color:var(--fg-muted)">(upper bound; actual memory reclaimed depends on dictionary and encoding overlap).</span></p>'
                )
            elif has_size_info:
                if vpax_info.get("source") == "pbix_storage":
                    ram_line_html = '<p style="margin:6px 0 8px 0;font-size:12.5px;color:var(--fg-muted)">RAM savings are not estimated from .pbix storage files (storage size does not equal live VertiPaq RAM).</p>'
                else:
                    ram_line_html = '<p style="margin:6px 0 8px 0;font-size:12.5px;color:var(--fg-muted)">RAM savings are not estimated for Direct Lake or DirectQuery tables.</p>'
            cleanup_body = (
                f'<div class="card">'
                f'<p style="margin:0 0 6px 0;font-size:13.5px"><b>{unused_cols_stat}</b> unused column(s) and <b>{unused_measures_stat}</b> unused measure(s) detected across {rep_scope_html}.</p>'
                f'{ram_line_html}'
                f'<div style="margin:10px 0 10px 0" data-print-hide="1"><button type="button" class="publish-top-btn" data-open-cleanup-dialog="both">Clean up unused fields...</button></div>'
                f'<div style="font-size:12.5px;font-weight:650;margin-top:8px">What static analysis cannot observe:</div>'
                f'{caveats_ul}'
                f'</div>'
            )
            cleanup_toc_badge = str(total_unused_fields)
        else:
            cleanup_body = (
                '<div class="card">'
                f'<p style="margin:0 0 8px 0;font-size:13px;color:var(--fg-muted)">Unused field detection is unavailable because bound report layouts were not scanned for this model. Re-scan in Studio with <b>{esc(_studio_reports_chk)}</b> enabled (Contributor+ role).</p>'
                f'<div style="margin:0 0 10px 0" data-print-hide="1"><button type="button" class="lin-btn is-unavailable" aria-disabled="true" data-open-cleanup-dialog="both" data-unavailable-note="cleanupUnavailableNote" title="{esc(_unavail_reason_title)}">Clean up unused fields...</button></div>'
                f'<div class="usage-scope-note" id="cleanupUnavailableNote" role="status">{scope_icon_svg}<div><b>Cleanup script unavailable:</b> Re-scan in Studio with <b>{esc(_studio_reports_chk)}</b> enabled (Contributor+ role) so unused fields can be verified safely.</div></div>'
                f'{caveats_ul}'
                '</div>'
            )
            cleanup_toc_badge = "N/A"
        cleanup_section_html = (
            f'\n    <section class="section" id="sec-cleanup">\n'
            f'      <div class="section-header">\n'
            f'        <div><h2>Cleanup &amp; Maintenance{render_info_popover_btn("unused")}</h2><div class="hint">Unreferenced columns and DAX measures across scanned bound reports</div></div>\n'
            f'      </div>\n'
            f'      {cleanup_body}\n'
            f'    </section>\n'
        )
        cleanup_toc_li = f'      <li><a href="#sec-cleanup"><span>Cleanup &amp; Maintenance</span><span class="toc-count">{esc(cleanup_toc_badge)}</span></a></li>\n'

    tbl_scroll_cls = "table-scroll sticky-table-scroll" if len(summary_rows) > 10 else "table-scroll"
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="pbi-model-slug" content="{esc(slug)}">
  <meta name="pbi-model-name" content="{esc(analysis['name'])}">
  <meta name="pbi-model-id" content="{esc(analysis.get('dataset_id') or '')}">
  <meta name="pbi-model-ws" content="{esc(analysis.get('workspace') or '')}">
  <meta name="pbi-model-ws-key" content="{esc(model_ws_key)}">
  <title>{esc(analysis['name'])} - Semantic Model Documentation</title>
  <link rel="stylesheet" href="../assets/portal.css">
</head>
<body>
<div class="doc-shell">
  <aside class="doc-sidebar">
    <a class="doc-back" data-crumb-home="1" href="../index.html">&larr; All workspaces</a>
    <div class="doc-brand">
      <h2>{esc(analysis['name'])}</h2>
      <div class="sub">Workspace: <b>{esc(analysis['workspace'])}</b></div>
    </div>
    <input type="search" class="doc-search" data-quick-search="1" id="modelQuickFilter" placeholder="Filter model (Ctrl+K)">
    <div id="modelFilterCount" class="sidebar-filter-count" aria-live="polite"></div>
    <ul class="toc-list">
      <li class="toc-group-label">1. Overview</li>
      <li><a href="#sec-overview"><span>Executive Overview</span><span class="toc-count">Summary</span></a></li>
      <li class="toc-group-label">2. Structure</li>
      <li><a href="#sec-schema"><span>Data Model &amp; Star Schema</span><span class="toc-count">{stats['relationships']}</span></a></li>
      <li><a href="#sec-tables"><span>Sources &amp; Tables</span><span class="toc-count">{stats['tables']}</span></a></li>
      <li class="toc-group-label">3. Measures and lineage</li>
      <li><a href="#sec-dax"><span>DAX Measure Catalog</span><span class="toc-count">{stats['measures']}</span></a></li>
      <li><a href="#sec-lineage"><span>Model Lineage</span><span class="toc-count">Interactive</span></a></li>
      <li class="toc-group-label">4. Reports and access</li>
      <li><a href="#sec-reports"><span>Bound Reports</span><span class="toc-count">{len(analysis['reports'])}</span></a></li>
      <li><a href="#sec-security"><span>Row-Level Security &amp; Access</span><span class="toc-count">{stats['rls_roles']}</span></a></li>
      <li class="toc-group-label">5. Health and maintenance</li>
      <li><a href="#sec-health"><span>Health &amp; Governance</span><span class="toc-count">{len(actionable_findings)}</span></a></li>
{refresh_toc_li}{cleanup_toc_li}    </ul>
    <div style="margin-top:auto;padding-top:12px;border-top:1px solid var(--border);display:flex;justify-content:space-between;align-items:center;font-size:11.5px;color:var(--fg-muted)">
      <span><a href="https://github.com/djrien-ai/pbi-doc-generator" target="_blank" rel="noopener" style="color:inherit;text-decoration:none;font-weight:600">PBI Doc Generator v{__version__}</a> &bull; <a href="https://www.linkedin.com/in/rienscheerlinck/" target="_blank" rel="noopener" style="color:var(--accent);text-decoration:none">Rien Scheerlinck</a></span>
    </div>
  </aside>

  <main class="doc-main">
    <div class="print-only-doc-banner">
      <div>
        <div style="font-size:9.5px;font-weight:700;text-transform:uppercase;letter-spacing:0.06em;color:#0b63ce;margin-bottom:2px">Power BI Semantic Model Blueprint</div>
        <div style="font-size:19px;font-weight:800;color:#0f172a;line-height:1.2">{esc(analysis['name'])}</div>
        <div style="font-size:11px;color:#475569;margin-top:3px">Workspace: <b>{esc(analysis['workspace'])}</b> &bull; Owner: <b>{esc(owner_txt)}</b></div>
      </div>
      <div style="text-align:right;font-size:10.5px;color:#475569;white-space:nowrap">
        <div><b>{stats['tables']}</b> Tables &bull; <b>{stats['measures']}</b> Measures &bull; <b>{stats['relationships']}</b> Rels</div>
        <div style="margin-top:2px">PBI Doc Generator v{__version__}</div>
      </div>
    </div>
    <div class="doc-topbar">
      <nav class="doc-crumbs" aria-label="Breadcrumb">
        <a data-crumb-home="1" href="../index.html">All workspaces</a>
        <span class="crumb-sep">/</span>
        <a data-crumb-ws="1" href="../index.html#tab-portfolio&amp;ws={urllib.parse.quote(model_ws_key)}">{esc(analysis['workspace'])}</a>
        <span class="crumb-sep">/</span>
        <span class="crumb-current" title="{esc(analysis['name'])}">{esc(middle_truncate(analysis['name'], 48))}</span>
      </nav>
      <div class="doc-topbar-actions">
        <a class="lin-btn studio-only-link" href="/" style="display:none;text-decoration:none">&larr; 1. Scanner &amp; Setup</a>
        <a class="lin-btn studio-only-link" href="/#mcp" style="display:none;text-decoration:none">AI Assistant (MCP)</a>
        {switcher_html}
        <button type="button" class="publish-top-btn" data-open-publish-modal="model" title="Export PDF, standalone HTML, SharePoint page, or Data Dictionary for this model">Export / Publish</button>
        <button type="button" class="help-top-btn surface-btn" data-open-help="1" aria-label="Open Help">Help</button>
        <button type="button" class="theme-icon-btn surface-btn" data-toggle-theme="1" title="Toggle Light / Dark theme" aria-label="Toggle Light / Dark theme">
          <svg class="icon-moon" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>
          <svg class="icon-sun" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="5"/><line x1="12" y1="1" x2="12" y2="3"/><line x1="12" y1="21" x2="12" y2="23"/><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"/><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"/><line x1="1" y1="12" x2="3" y2="12"/><line x1="21" y1="12" x2="23" y2="12"/><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"/><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"/></svg>
        </button>
      </div>
    </div>

    <section class="section" id="sec-overview">
      <div class="section-header">
        <div>
          <h2>Executive Overview</h2>
          <div class="hint">Owner: <b>{esc(owner_txt)}</b> &bull; Upstream Connectors: <b>{esc(', '.join(analysis['source_types']) or 'Internal')}</b></div>
        </div>
      </div>
      {overview_status_row_html}
      {overview_critical_html}
      <div class="kpi-grid">
        <button type="button" class="kpi-card is-link" data-jump-sec="sec-tables"><div class="val">{stats['tables']}</div><div class="lbl">Tables ({stats['import_tables']} Import / {stats['directquery_tables']} DQ)</div></button>
        <div class="kpi-card"><div class="val">{stats['columns']}</div><div class="lbl">Columns ({stats['calc_columns']} Calculated)</div></div>
        <button type="button" class="kpi-card is-link" data-jump-sec="sec-dax"><div class="val">{stats['measures']}</div><div class="lbl">DAX Measures</div></button>
        <button type="button" class="kpi-card is-link" data-jump-sec="sec-schema"><div class="val">{stats['relationships']}</div><div class="lbl">Relationships ({stats['bidirectional_relationships']} Bi-Di)</div></button>
        <div class="kpi-card"><div class="val">{stats['pq_steps']}</div><div class="lbl">Power Query Steps</div></div>
        <button type="button" class="kpi-card is-link" data-jump-sec="sec-reports"><div class="val">{len(analysis['reports'])}</div><div class="lbl">Bound Reports</div></button>
      </div>
    </section>

    <section class="section" id="sec-schema">
      <div class="section-header">
        <div>
          <h2>Data Model &amp; Star Schema</h2>
          <div class="hint">Switch between Focused Stars per Fact table or All Tables &bull; Click any table card to isolate its join keys</div>
        </div>
      </div>
      {render_inline_legend_html("star_schema")}
      <div class="star-shell" data-star-id="starSchemaData"></div>
      <script type="application/json" id="starSchemaData">{star_json}</script>
      {rel_table_html}
    </section>

    <section class="section" id="sec-tables">
      <div class="section-header">
        <div>
          <h2>Sources &amp; Tables</h2>
          <div class="hint">Storage modes, source endpoints, upstream Dataflows, visual Power Query pipelines, and column definitions</div>
        </div>
        {('<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">' + col_usage_pills_html + '<button type="button" class="lin-btn" data-details-toggle="tablesBlueprintContainer" data-open="1">Expand All</button><button type="button" class="lin-btn" data-details-toggle="tablesBlueprintContainer" data-open="0">Collapse All</button></div>') if blueprint_cards else ''}
      </div>
      {col_unused_scope_html}
      {upstream_df_html}
      {model_size_banner_html}
      <div class="{tbl_scroll_cls}" style="margin-bottom:18px">
        <table class="data-table tables-summary-table">
          <thead>
            <tr><th>Table</th><th>Role</th><th>Mode</th><th>Connector</th><th>Endpoint / Database</th><th>Description</th><th class="col-num">Cols</th><th class="col-num">Measures</th><th class="col-num">PQ Steps</th>{('<th class="col-size">Size</th><th class="col-share">Share of model</th>' if has_size_info else '')}</tr>
          </thead>
          <tbody>{''.join(summary_rows)}</tbody>
        </table>
      </div>
      <div id="tablesBlueprintContainer">{''.join(blueprint_cards)}</div>
      {expr_html}
    </section>

    <section class="section" id="sec-dax">
      <div class="section-header">
        <div>
          <h2>DAX Measure Catalog</h2>
          <div class="hint">Auto-formatted multi-line DAX &bull; Organized by Table &rarr; Collapsible Display Folder &rarr; Base vs. Derived KPIs</div>
        </div>
        {('<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">' + dax_usage_pills_html + '<div class="view-toggle"><button type="button" class="view-btn active" data-dax-view="list">Compact Table</button><button type="button" class="view-btn" data-dax-view="cards">Formatted Cards</button></div><button type="button" class="lin-btn" data-details-toggle="daxCardsContainer" data-open="1">Expand All</button><button type="button" class="lin-btn" data-details-toggle="daxCardsContainer" data-open="0">Collapse All</button></div>') if stats['measures'] > 0 else ''}
      </div>
      {dax_unused_scope_html}
      {dax_section_body}
    </section>

    <section class="section" id="sec-lineage">
      <div class="section-header">
        <h2>Model Lineage</h2>
        <span class="hint">Click any source, dataflow, table, column, DAX measure, or report to trace upstream &amp; downstream impact</span>
      </div>
      {render_inline_legend_html("lineage")}
      <div id="lineageNotFoundNote" class="lin-not-found-note" role="status"></div>
      <div class="lineage-app" data-lineage-id="modelLineageData"></div>
      <script type="application/json" id="modelLineageData">{lineage_json}</script>
    </section>

    <section class="section" id="sec-reports">
      <div class="section-header">
        <h2>Bound Reports</h2>
        <span class="hint">{len(analysis['reports'])} bound report(s) &bull; Open Report X-Ray to inspect visuals, filters, and broken bindings</span>
      </div>
      {reports_html}
    </section>

    <section class="section" id="sec-security">
      <div class="section-header">
        <h2>Row-Level Security &amp; Access</h2>
        <span class="hint">{stats['rls_roles']} RLS role(s)</span>
      </div>
      {rls_html}
      {access_html}
    </section>

    <section class="section" id="sec-health">
      <div class="section-header">
        <div>
          <h2>Health &amp; Governance{render_info_popover_btn("verdict")}</h2>
          <div class="hint">Refresh health, architecture best practices, broken references, and governance checks</div>
        </div>
        <span class="badge {health_badge_cls}">{health_badge_lbl}</span>
      </div>
      {findings_html}
      {advice_section_html}
      {not_eval_html}
    </section>{refresh_section_html}{cleanup_section_html}
  </main>
</div>

{csx_cleanup_script_tag}<script type="application/json" id="xrayRegistryData">{xray_json}</script>
<script src="../assets/e2e_graph.js"></script>
<script src="../assets/help_data.js"></script>
<script src="../assets/portal_common.js"></script>
<script src="../assets/star_schema_widget.js"></script>
<script src="../assets/lineage_widget.js"></script>
<script src="../assets/xray_drawer.js"></script>
<script>
(function () {{
  var input = document.getElementById("modelQuickFilter");
  if (input) {{
    input.addEventListener("input", function () {{
      if (window.PbiApplyModelFilters) window.PbiApplyModelFilters();
    }});
  }}

  var repSearch = document.getElementById("boundReportsSearch");
  if (repSearch) {{
    repSearch.addEventListener("input", function () {{
      var rq = (repSearch.value || "").toLowerCase().trim();
      document.querySelectorAll("#boundReportsBody tr[data-report-row]").forEach(function (row) {{
        row.style.display = (!rq || (row.getAttribute("data-report-row") || "").indexOf(rq) !== -1) ? "" : "none";
      }});
    }});
  }}

  var pSearch = document.getElementById("principalsSearchInput");
  if (pSearch) {{
    pSearch.addEventListener("input", function () {{
      var pq = (pSearch.value || "").toLowerCase().trim();
      document.querySelectorAll("#principalsTableBody tr[data-principal-row]").forEach(function (row) {{
        row.style.display = (!pq || (row.getAttribute("data-principal-row") || "").indexOf(pq) !== -1) ? "" : "none";
      }});
    }});
  }}
}})();
</script>
</body>
</html>
"""


def _atomic_write_text(dest: Path, content: str) -> None:
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8", errors="replace")  # half an emoji in a name must not stop the build
    tmp.replace(dest)


def generate_portal(
    store: CatalogStore,
    output_dir: str | Path | None = None,
    anonymous: bool = False,
    progress_fn: Callable[[int, int, str], None] | None = None,
) -> Path:
    """Generate the complete 4-tab Power BI Workspace, Report, Semantic Model & Lineage Portal."""
    out_root = Path(output_dir) if output_dir else (store.root / "portal")
    assets_dir = out_root / "assets"
    models_dir = out_root / "models"
    assets_dir.mkdir(parents=True, exist_ok=True)
    models_dir.mkdir(parents=True, exist_ok=True)

    def _report_portal_prog(done_n: int, total_n: int, item_lbl: str) -> None:
        if progress_fn is not None:
            try:
                progress_fn(done_n, max(1, total_n), item_lbl)
            except Exception:
                pass

    _atomic_write_text(assets_dir / "portal.css", PORTAL_CSS + "\n" + V11_WIDGETS_CSS)
    _atomic_write_text(assets_dir / "star_schema_widget.js", STAR_SCHEMA_WIDGET_JS)
    _atomic_write_text(assets_dir / "lineage_widget.js", LINEAGE_WIDGET_JS)
    _atomic_write_text(assets_dir / "help_data.js", render_help_data_js())
    _atomic_write_text(assets_dir / "portal_common.js", PORTAL_COMMON_JS)
    _atomic_write_text(assets_dir / "xray_drawer.js", XRAY_DRAWER_JS)
    _atomic_write_text(out_root / "guide.html", render_guide_html(__version__))

    state = store.load_scoped()
    portal_warnings: list[str] = list(state.get("errors") or [])
    enriched_dataflows: dict[str, dict] = {}
    for df_id, df_meta in (state.get("dataflows") or {}).items():
        df_copy = dict(df_meta)
        try:
            raw_def = store.read_dataflow_definition(df_id)
            if raw_def:
                parsed_df = parse_dataflow_definition(df_copy, raw_def)
                for k in ("queries", "entities", "description", "generation", "source_types"):
                    if parsed_df.get(k) or k not in df_copy:
                        df_copy[k] = parsed_df.get(k)
        except Exception as exc:
            portal_warnings.append(f"[ERR_DATAFLOW_PARSE] Dataflow '{df_meta.get('name') or df_id}': {mask_secrets(str(exc))}")
        enriched_dataflows[df_id] = df_copy

    reports_by_ds: dict[str, list[dict]] = collections.defaultdict(list)
    reports_by_ws: dict[str, list[dict]] = collections.defaultdict(list)
    for rep in state["reports"].values():
        rep_with_layout = dict(rep)
        layout_obj = store.read_report_layout(rep.get("id", ""))
        if layout_obj:
            rep_with_layout["layout"] = layout_obj
        ws_id_r = rep.get("workspace_id")
        if ws_id_r:
            reports_by_ws[ws_id_r].append(rep_with_layout)
        ds_id = rep.get("dataset_id")
        if ds_id:
            reports_by_ds[ds_id].append(rep_with_layout)

    analyses: list[tuple[str, dict]] = []
    slug_by_ds_id: dict[str, str] = {}
    used_slugs: set[str] = set()

    sorted_models = sorted(
        state["models"].items(),
        key=lambda kv: ((kv[1].get("workspace") or "").lower(), (kv[1].get("name") or "").lower()),
    )
    portal_total_steps = max(1, len(sorted_models) * 2)
    _report_portal_prog(0, portal_total_steps, "Analyzing semantic models & DAX lineage...")

    for m_step_idx, (ds_id, m_meta) in enumerate(sorted_models, 1):
        bundle = store.read_tmdl_bundle(m_meta.get("name") or "", ds_id)
        if not bundle:
            _report_portal_prog(m_step_idx, portal_total_steps, m_meta.get("name") or ds_id)
            continue
        base_slug = slugify(f"{m_meta.get('workspace') or ''}-{m_meta.get('name') or ''}") if len(state["workspaces"]) > 1 else slugify(m_meta.get("name") or "")
        slug = base_slug
        idx = 2
        while slug in used_slugs:
            slug = f"{base_slug}-{idx}"
            idx += 1
        try:
            analysis = analyze_model(
                m_meta,
                bundle,
                reports=reports_by_ds.get(ds_id, []),
                dataflows=enriched_dataflows,
                fabric_items=state.get("fabric_items"),
                dataset_dataflow_links=(state.get("dataset_dataflow_links") or {}).get(ds_id, []),
                vpax_metrics=store.read_vpax_metrics(ds_id),
                workspace_reports=reports_by_ws.get(m_meta.get("workspace_id", ""), []),
            )
        except Exception as exc:
            portal_warnings.append(f"[ERR_MODEL_ANALYZE] Semantic model '{m_meta.get('name') or ds_id}': {mask_secrets(str(exc))}")
            _report_portal_prog(m_step_idx, portal_total_steps, m_meta.get("name") or ds_id)
            continue
        used_slugs.add(slug)
        slug_by_ds_id[ds_id] = slug
        analyses.append((slug, analysis))
        _report_portal_prog(m_step_idx, portal_total_steps, m_meta.get("name") or slug)

    try:
        e2e_graph = build_e2e_graph(store, [a for _, a in analyses])
    except Exception as exc:
        portal_warnings.append(f"[ERR_E2E_GRAPH] End-to-end lineage graph fallback triggered: {mask_secrets(str(exc))}")
        e2e_graph = {"nodes": [], "edges": [], "models": []}
    for m_entry in e2e_graph.get("models") or []:
        if isinstance(m_entry, dict) and m_entry.get("id") in slug_by_ds_id:
            m_entry["slug"] = slug_by_ds_id[m_entry["id"]]
    e2e_js_payload = json.dumps(e2e_graph, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    _atomic_write_text(assets_dir / "e2e_graph.js", f"window.PBI_E2E_GRAPH = {e2e_js_payload};\n")

    all_models_nav = [(s, a["workspace"], a["name"]) for s, a in analyses]
    written_model_files: set[str] = set()
    rendered_analyses: list[tuple[str, dict]] = []
    base_render_offset = len(sorted_models)
    for r_step_idx, (slug, analysis) in enumerate(analyses, 1):
        try:
            model_html = render_model_html(
                analysis,
                slug=slug,
                anonymous=anonymous,
                all_models_nav=all_models_nav,
                e2e_graph=e2e_graph,
            )
            fname = f"{slug}.html"
            written_model_files.add(fname)
            _atomic_write_text(models_dir / fname, model_html)
            rendered_analyses.append((slug, analysis))
        except Exception as exc:
            portal_warnings.append(f"[ERR_MODEL_RENDER] Semantic model '{analysis.get('name') or slug}': {mask_secrets(str(exc))}")
        _report_portal_prog(min(portal_total_steps, base_render_offset + r_step_idx), portal_total_steps, analysis.get("name") or slug)
    analyses = rendered_analyses
    state["errors"] = portal_warnings

    # Summary KPIs
    total_ws = len(state["workspaces"]) or len({a["workspace"] for _, a in analyses})
    total_tables = sum(a["stats"]["tables"] for _, a in analyses)
    total_measures = sum(a["stats"]["measures"] for _, a in analyses)
    total_reports = len(state["reports"]) or sum(len(a["reports"]) for _, a in analyses)
    all_sources = sorted({s for _, a in analyses for s in a["source_types"]})
    total_findings = sum(len(a["findings"]) for _, a in analyses)

    fabric_notebooks_map = state.get("fabric_notebooks") or {}
    lakehouse_tables_map = state.get("lakehouse_tables") or {}
    portfolio_lineage_json = json.dumps(
        _build_workspace_lineage_json(
            analyses,
            e2e_graph=e2e_graph,
            fabric_notebooks=fabric_notebooks_map,
            lakehouse_tables=lakehouse_tables_map,
        ),
        ensure_ascii=False,
    ).replace("<", "\\u003c")

    # Build Catalog-Level Slide-Over X-Ray Registry (Reports + Dataflows)
    catalog_xray_items: dict[str, Any] = {}
    catalog_report_order: list[str] = []
    enriched_rep_by_id: dict[str, tuple[dict, str, str, str]] = {}
    for slug, a in analyses:
        for r in a["reports"]:
            enriched_rep_by_id[r["id"]] = (r, a["name"], slug, a["workspace"])

    for rep in sorted(state["reports"].values(), key=lambda r: ((r.get("workspace") or "").lower(), (r.get("name") or "").lower())):
        rid_raw = rep.get("id", "")
        rid = f"rep:{rid_raw}"
        catalog_report_order.append(rid)
        if rid_raw in enriched_rep_by_id:
            r_obj, m_nm, m_sl, m_ws = enriched_rep_by_id[rid_raw]
        else:
            r_obj = dict(rep)
            lo = store.read_report_layout(rid_raw)
            if lo:
                r_obj["layout"] = lo
            m_nm = "External / Unscanned Model"
            m_sl = ""
            m_ws = rep.get("workspace") or ""
        try:
            catalog_xray_items[rid] = build_report_xray_entry(
                rep=r_obj,
                model_name=m_nm,
                model_slug=m_sl,
                model_workspace=m_ws,
                highlight_dax_fn=lambda expr: _highlight_dax(expr, auto_pretty=True),
                from_index=True,
                anonymous=anonymous,
                e2e_graph=e2e_graph,
                dataset_id=r_obj.get("dataset_id") or "",
            )
        except Exception as exc:
            portal_warnings.append(f"[ERR_REPORT_XRAY] Report '{rep.get('name') or rid_raw}': {mask_secrets(str(exc))}")

    for df_id, df_obj in enriched_dataflows.items():
        try:
            catalog_xray_items[f"df:{df_id}"] = build_dataflow_xray_entry(df_obj, _highlight_m, extract_m_steps)
        except Exception as exc:
            portal_warnings.append(f"[ERR_DATAFLOW_XRAY] Dataflow '{df_obj.get('name') or df_id}': {mask_secrets(str(exc))}")

    for nb_id, nb_obj in fabric_notebooks_map.items():
        try:
            catalog_xray_items[f"nb:{nb_id}"] = build_notebook_xray_entry(nb_obj)
        except Exception as exc:
            portal_warnings.append(f"[ERR_NOTEBOOK_XRAY] Notebook '{nb_obj.get('name') or nb_id}': {mask_secrets(str(exc))}")

    catalog_xray_json = json.dumps({"items": catalog_xray_items, "reportOrder": catalog_report_order}, ensure_ascii=False).replace("<", "\\u003c")

    # Build Workspace Scope Directory (includes report-only workspaces too)
    ws_dir_map: dict[str, dict[str, Any]] = {}
    for ws_id, ws in (state.get("workspaces") or {}).items():
        ws_nm = ws.get("name") or ws_id or "Workspace"
        ws_k = _ws_scope_key(ws_id, ws_nm, anonymous=anonymous)
        ws_dir_map[ws_k] = {"key": ws_k, "name": ws_nm, "reports": 0, "models": 0}
    for _, a in analyses:
        ws_nm = a.get("workspace") or "Local"
        ws_k = _ws_scope_key(a.get("workspace_id"), ws_nm, anonymous=anonymous)
        entry = ws_dir_map.setdefault(ws_k, {"key": ws_k, "name": ws_nm, "reports": 0, "models": 0})
        entry["models"] += 1
    for rep in (state.get("reports") or {}).values():
        ws_nm = rep.get("workspace") or "Local"
        ws_k = _ws_scope_key(rep.get("workspace_id"), ws_nm, anonymous=anonymous)
        entry = ws_dir_map.setdefault(ws_k, {"key": ws_k, "name": ws_nm, "reports": 0, "models": 0})
        entry["reports"] += 1

    ws_scope_list = sorted(ws_dir_map.values(), key=lambda x: x["name"].lower())

    # Build Workspaces & Reports Map (Tab 2 - Collapsible Scannable Accordions)
    ws_rows = []
    for ws_id, ws in sorted(state["workspaces"].items(), key=lambda kv: (kv[1].get("name") or "").lower()):
        ws_models = [m for m in state["models"].values() if m.get("workspace_id") == ws_id]
        ws_reports = [r for r in state["reports"].values() if r.get("workspace_id") == ws_id]
        ws_dfs = [d for d in state["dataflows"].values() if d.get("workspace_id") == ws_id]
        sku = ws.get("capacity_sku") or ("Dedicated" if ws.get("is_dedicated") else "Shared (Pro)")
        sku_cls = "badge-accent" if ws.get("is_dedicated") else ""
        ws_nm = ws.get("name") or ""
        ws_k = _ws_scope_key(ws_id, ws_nm, anonymous=anonymous)
        ws_rows.append(
            f'<tr data-wstab-row="1" data-ws-id="{esc(ws_k)}" data-wstab-search="{esc((ws_nm + " " + sku).lower())}" data-wstab-broken="0" data-wstab-cross="0">'
            f"<td><b>{esc(ws_nm)}</b></td>"
            f"<td><span class='badge {sku_cls}'>{esc(sku)}</span></td>"
            f"<td><b>{len(ws_models)}</b></td>"
            f"<td><b>{len(ws_reports)}</b></td>"
            f"<td>{len(ws_dfs)}</td>"
            f"<td>{len(ws.get('users') or []) if not anonymous else 'Redacted'}</td>"
            f"</tr>"
        )

    report_entries_raw = []
    broken_reports_total = 0
    cross_reports_total = 0
    for rep in state["reports"].values():
        rid_raw = rep.get("id", "")
        enr_tuple = enriched_rep_by_id.get(rid_raw)
        enr_rep = enr_tuple[0] if enr_tuple else rep
        br_st = summarize_report_broken_state(enr_rep)
        report_entries_raw.append((rep, enr_rep, br_st))

    report_entries_raw.sort(
        key=lambda item: (
            -item[2]["broken_visuals"],
            -item[2]["broken_other"],
            (item[0].get("workspace") or "").lower(),
            (item[0].get("name") or "").lower(),
        )
    )

    report_map_rows = []
    rep_models_for_select: dict[str, str] = {}
    for rep, enr_rep, br_st in report_entries_raw:
        rid_raw = rep.get("id", "")
        ds_id = rep.get("dataset_id", "")
        ds_meta = state["models"].get(ds_id) or {}
        ds_name = ds_meta.get("name") or (f"External Model ({ds_id[:8]})" if ds_id else "Unbound")
        ds_ws = ds_meta.get("workspace") or rep.get("workspace") or ""
        slug = slug_by_ds_id.get(ds_id)
        ds_link = f'<a href="models/{slug}.html"><b>{esc(ds_name)}</b></a>' if slug else esc(ds_name)
        if ds_name:
            rep_models_for_select[ds_name.lower()] = ds_name
        cross = bool(ds_ws and rep.get("workspace") and ds_ws != rep.get("workspace"))
        if cross:
            cross_reports_total += 1
        br_vis_cnt = br_st["broken_visuals"]
        br_oth_cnt = br_st["broken_other"]
        is_broken_rep = br_st["is_broken_report"]
        if is_broken_rep:
            broken_reports_total += 1
        arch_badge = (
            '<span class="badge badge-accent" title="Cross-Workspace Shared Dataset">Cross-Workspace</span>'
            if cross
            else '<span class="badge badge-ok" title="Same-Workspace Model">Same Workspace</span>'
        )
        pg_c = enr_rep.get("pages_count") or len((store.read_report_layout(rid_raw) or {}).get("pages", []))
        vis_c = enr_rep.get("visuals_count") or sum(len(p.get("visuals", [])) for p in (store.read_report_layout(rid_raw) or {}).get("pages", []))
        struct_cell = f"{pg_c} page(s) &bull; {vis_c} visual(s)" if pg_c else f"<code>{esc(rep.get('report_type', 'PowerBIReport'))}</code>"
        if br_vis_cnt > 0:
            br_pill = (
                f'<button type="button" class="badge badge-bad badge-bad-btn" data-open-xray="rep:{esc(rid_raw)}" data-xray-jump-broken="0" title="Inspect broken visual">Inspect broken visual ({br_vis_cnt})</button>'
            )
        elif br_oth_cnt > 0:
            br_pill = (
                f'<button type="button" class="badge badge-warn badge-warn-btn" data-open-xray="rep:{esc(rid_raw)}" title="Inspect broken reference">Inspect broken reference ({br_oth_cnt})</button>'
            )
        else:
            br_pill = ""
        insp_btn = f'<button type="button" class="xray-trigger-btn" data-open-xray="rep:{esc(rid_raw)}">Open Report X-Ray &rarr;</button>'
        rep_nm = rep.get("name") or ""
        rep_ws = rep.get("workspace") or ""
        rep_ws_k = _ws_scope_key(rep.get("workspace_id"), rep_ws, anonymous=anonymous)
        report_map_rows.append(
            f'<tr data-wstab-row="1" data-wstab-report="1" data-report-id="rep:{esc(rid_raw)}" data-ws-id="{esc(rep_ws_k)}" data-rep-model="{esc(ds_name.lower())}" data-wstab-search="{esc((rep_nm + " " + rep_ws + " " + ds_name).lower())}" data-wstab-broken="{"1" if is_broken_rep else "0"}" data-wstab-cross="{"1" if cross else "0"}">'
            f"<td><b>{esc(middle_truncate(rep_nm, 48))}</b></td>"
            f"<td>{esc(rep_ws)}</td>"
            f"<td>{ds_link}</td>"
            f"<td>{struct_cell}</td>"
            f"<td>{arch_badge}</td>"
            f'<td><div class="inspector-cell-actions">{br_pill}{insp_btn}</div></td>'
            f"</tr>"
        )

    # Auto-detected Dataflows & Upstream Fabric Items Accordion (shown ONLY when workspace contains them!)
    dataflows_map = enriched_dataflows
    fabric_map = state.get("fabric_items") or {}
    dataflows_section_html = ""
    if dataflows_map or fabric_map or fabric_notebooks_map or lakehouse_tables_map:
        df_rows = []
        lh_tbl_counts_by_id: dict[str, int] = collections.Counter()
        lh_tbl_counts_by_name: dict[str, int] = collections.Counter()
        for lt in lakehouse_tables_map.values():
            if not isinstance(lt, dict):
                continue
            if lt.get("lakehouse_id"):
                lh_tbl_counts_by_id[str(lt["lakehouse_id"]).lower()] += 1
            if lt.get("lakehouse_name"):
                lh_tbl_counts_by_name[str(lt["lakehouse_name"]).lower()] += 1

        for df_id, df in sorted(dataflows_map.items(), key=lambda kv: ((kv[1].get("workspace") or "").lower(), (kv[1].get("name") or "").lower())):
            ent_cnt = len(df.get("queries") or df.get("entities") or [])
            ent_lbl = f"{ent_cnt} entit{'ies' if ent_cnt != 1 else 'y'}" if ent_cnt else "Metadata scanned"
            gen_str = str(df.get("generation") or "1")
            is_gen2 = "2" in gen_str
            gen_badge = (
                '<span class="badge badge-accent">Fabric Dataflow Gen2</span>'
                if is_gen2
                else '<span class="badge badge-dim">Dataflow Gen1</span>'
            )
            df_nm = df.get("name") or ""
            df_ws = df.get("workspace") or ""
            df_ws_k = _ws_scope_key(df.get("workspace_id"), df_ws, anonymous=anonymous)
            df_rows.append(
                f'<tr data-wstab-row="1" data-ws-id="{esc(df_ws_k)}" data-wstab-search="{esc((df_nm + " " + df_ws + " dataflow").lower())}" data-wstab-broken="0" data-wstab-cross="0">'
                f"<td><b>{esc(df_nm)}</b></td>"
                f"<td>{gen_badge}</td>"
                f"<td>{esc(df_ws)}</td>"
                f"<td>{ent_lbl}</td>"
                f'<td style="text-align:right"><button type="button" class="xray-trigger-btn" data-open-xray="df:{esc(df_id)}">Inspect Dataflow &rarr;</button></td>'
                f"</tr>"
            )
        rendered_nb_ids: set[str] = set()
        for fi_id, fi in sorted(fabric_map.items(), key=lambda kv: ((kv[1].get("workspace") or "").lower(), (kv[1].get("name") or "").lower())):
            if fi.get("type") in ("SemanticModel", "Report", "Dataset"):
                continue
            if fi_id in dataflows_map:
                continue
            fi_nm = fi.get("name") or ""
            fi_ws = fi.get("workspace") or ""
            fi_tp = fi.get("type") or "Fabric Item"
            if fi_id in fabric_notebooks_map:
                rendered_nb_ids.add(fi_id)
                nb_meta = fabric_notebooks_map[fi_id]
                nb_lang = "Spark SQL" if str(nb_meta.get("language") or "").lower() == "sql" else "PySpark"
                r_c = len(nb_meta.get("reads") or [])
                w_c = len(nb_meta.get("writes") or [])
                notes_cell = f"{nb_lang} &bull; Reads {r_c}, Writes {w_c}"
                action_cell = f'<button type="button" class="xray-trigger-btn" data-open-xray="nb:{esc(fi_id)}">Inspect Notebook &rarr;</button>'
            else:
                tbl_c = lh_tbl_counts_by_id.get(fi_id.lower(), 0) or lh_tbl_counts_by_name.get(fi_nm.lower(), 0)
                if tbl_c > 0:
                    tbl_lbl = "SQL object(s)" if fi_tp.lower() == "warehouse" else "Delta table(s)"
                    notes_cell = f"{tbl_c} {tbl_lbl}"
                else:
                    notes_cell = esc(fi.get("description") or "Auto-detected workspace item")
                action_cell = '<span style="font-size:11.5px;color:var(--fg-muted)">Cataloged</span>'
            fi_ws_k = _ws_scope_key(fi.get("workspace_id"), fi_ws, anonymous=anonymous)
            df_rows.append(
                f'<tr data-wstab-row="1" data-ws-id="{esc(fi_ws_k)}" data-wstab-search="{esc((fi_nm + " " + fi_ws + " " + fi_tp).lower())}" data-wstab-broken="0" data-wstab-cross="0">'
                f"<td><b>{esc(fi_nm)}</b></td>"
                f"<td><span class='badge badge-accent'>{esc(fi_tp)}</span></td>"
                f"<td>{esc(fi_ws)}</td>"
                f"<td>{notes_cell}</td>"
                f'<td style="text-align:right">{action_cell}</td>'
                f"</tr>"
            )
        for nb_id, nb_meta in sorted(fabric_notebooks_map.items(), key=lambda kv: ((kv[1].get("workspace") or "").lower(), (kv[1].get("name") or "").lower())):
            if nb_id in rendered_nb_ids:
                continue
            nb_nm = nb_meta.get("name") or nb_id
            nb_ws = nb_meta.get("workspace") or ""
            nb_lang = "Spark SQL" if str(nb_meta.get("language") or "").lower() == "sql" else "PySpark"
            r_c = len(nb_meta.get("reads") or [])
            w_c = len(nb_meta.get("writes") or [])
            nb_ws_k = _ws_scope_key(nb_meta.get("workspace_id"), nb_ws, anonymous=anonymous)
            df_rows.append(
                f'<tr data-wstab-row="1" data-ws-id="{esc(nb_ws_k)}" data-wstab-search="{esc((nb_nm + " " + nb_ws + " notebook " + nb_lang).lower())}" data-wstab-broken="0" data-wstab-cross="0">'
                f"<td><b>{esc(nb_nm)}</b></td>"
                f"<td><span class='badge badge-accent'>Notebook</span></td>"
                f"<td>{esc(nb_ws)}</td>"
                f"<td>{nb_lang} &bull; Reads {r_c}, Writes {w_c}</td>"
                f'<td style="text-align:right"><button type="button" class="xray-trigger-btn" data-open-xray="nb:{esc(nb_id)}">Inspect Notebook &rarr;</button></td>'
                f"</tr>"
            )
        if df_rows:
            dataflows_section_html = (
                f'<details class="section-accordion">'
                f'<summary><span class="acc-title"><span class="acc-chev">&#9656;</span> 3. Dataflows &amp; Upstream Fabric Items (Gen1 &amp; Gen2)</span>'
                f'<span class="badge badge-accent">{len(df_rows)} item(s)</span></summary>'
                f'<div class="accordion-body"><div class="table-scroll sticky-table-scroll">'
                f'<table class="data-table fixed-table">'
                f'<colgroup><col style="width:30%"><col style="width:16%"><col style="width:20%"><col style="width:18%"><col style="width:16%"></colgroup>'
                f"<thead><tr><th>Item Name</th><th>Type</th><th>Workspace</th><th>Entities / Notes</th><th style='text-align:right'>Inspector</th></tr></thead>"
                f'<tbody>{"".join(df_rows)}</tbody></table></div></div></details>'
            )

    orphan_models = [(slug, a) for slug, a in analyses if len(a["reports"]) == 0]
    orphan_html = ""
    if orphan_models:
        o_rows = "".join(
            f'<tr data-wstab-row="1" data-ws-id="{esc(_ws_scope_key(a.get("workspace_id"), a.get("workspace"), anonymous=anonymous))}" data-wstab-search="{esc((a["name"] + " " + a["workspace"]).lower())}" data-wstab-broken="0" data-wstab-cross="0">'
            f'<td><a href="models/{slug}.html"><b>{esc(a["name"])}</b></a></td>'
            f"<td>{esc(a['workspace'])}</td>"
            f"<td>{a['stats']['tables']} tables &bull; {a['stats']['measures']} DAX measures</td>"
            f"<td><span class='badge'>0 bound reports in scanned workspaces</span></td>"
            f"</tr>"
            for slug, a in orphan_models
        )
        orphan_Step = "4" if dataflows_section_html else "3"
        orphan_html = (
            f'<details class="section-accordion">'
            f'<summary><span class="acc-title"><span class="acc-chev">&#9656;</span> {orphan_Step}. Semantic Models Without Bound Reports</span>'
            f'<span class="badge">{len(orphan_models)} model(s)</span></summary>'
            f'<div class="accordion-body">'
            f'<p style="font-size:12.5px;color:var(--fg-muted);margin:0 0 10px 0">Shared core datasets consumed via Excel / XMLA / external workspaces, or candidates for cleanup:</p>'
            f'<div class="table-scroll sticky-table-scroll"><table class="data-table">'
            f"<thead><tr><th>Semantic Model</th><th>Workspace</th><th>Structure</th><th>Status</th></tr></thead>"
            f"<tbody>{o_rows}</tbody></table></div></div></details>"
        )

    def _short_format_label(raw_fmt: str) -> str:
        low = (raw_fmt or "").lower()
        if "pbip" in low or "tmdl" in low:
            return "PBIP / TMDL"
        if "pbix" in low:
            return "Local .pbix"
        if "xlsx" in low or "excel" in low or "powerpivot" in low:
            return "Excel PowerPivot"
        if raw_fmt and raw_fmt != "Power BI Service":
            return f"Service ({raw_fmt})"
        return "Power BI Service"

    # Semantic Model Cards, Compact List Rows, By-Workspace Groups & Health Rows
    cards_html: list[str] = []
    list_rows_html: list[str] = []
    cards_by_ws: dict[str, list[tuple[str, dict, str]]] = collections.defaultdict(list)
    health_entries: list[tuple[int, int, str, str, str]] = []

    for slug, a in analyses:
        st = a["stats"]
        bad_cnt = sum(1 for f in a["findings"] if f["severity"] == "bad")
        warn_cnt = sum(1 for f in a["findings"] if f["severity"] == "warn")
        status_cls = "bad" if bad_cnt else ("warn" if warn_cnt else "ok")
        sev_rank = 2 if bad_cnt else (1 if warn_cnt else 0)
        bpa_verdict = (a.get("bpa") or {}).get("verdict") or (
            "Action required" if bad_cnt else ("Needs attention" if warn_cnt else "Healthy")
        )
        status_badge = (
            f'<span class="badge badge-bad">{esc(bpa_verdict)}</span>'
            if bad_cnt
            else (f'<span class="badge badge-warn">{esc(bpa_verdict)}</span>' if warn_cnt else '<span class="badge badge-ok">Healthy</span>')
        )
        fmt_short = _short_format_label(a.get("storage_mode", ""))
        src_badges = "".join(f'<span class="badge badge-accent">{esc(s)}</span>' for s in a["source_types"][:4])
        owner_val = "Redacted" if anonymous else (a.get("owner") or "Local / Unassigned")
        last_ref_dict = a.get("last_refresh") or {}
        ref_txt = last_ref_dict.get("status") or "Snapshot"
        search_blob = f"{a['name']} {a['workspace']} {fmt_short} {' '.join(a['source_types'])} {' '.join(t['name'] for t in a['table_summaries'])}".lower()
        mdl_ws_key = _ws_scope_key(a.get("workspace_id"), a.get("workspace"), anonymous=anonymous)
        mdl_broken_reps = [r for r in (a.get("reports") or []) if summarize_report_broken_state(r)["is_broken_report"]]
        if len(mdl_broken_reps) == 1:
            r0 = mdl_broken_reps[0]
            br_card_btn = (
                f'<button type="button" class="badge-bad-btn" data-open-xray="rep:{esc(r0["id"])}" '
                f'data-xray-jump-broken="0" title="Open Report X-Ray on broken reference">1 broken report</button>'
            )
        elif len(mdl_broken_reps) > 1:
            br_card_btn = (
                f'<a class="badge-bad-btn" href="models/{slug}.html#sec-reports" '
                f'style="text-decoration:none" title="Show all broken reports for this model">{len(mdl_broken_reps)} broken reports</a>'
            )
        else:
            br_card_btn = ""

        data_attrs = (
            f'data-status="{status_cls}" '
            f'data-ws="{esc(a["workspace"].lower())}" '
            f'data-ws-id="{esc(mdl_ws_key)}" '
            f'data-sources="{esc("|".join(a["source_types"]))}" '
            f'data-search="{esc(search_blob)}" '
            f'data-name="{esc(a["name"].lower())}" '
            f'data-measures="{st["measures"]}" '
            f'data-tables="{st["tables"]}" '
            f'data-columns="{st["columns"]}" '
            f'data-rels="{st["relationships"]}" '
            f'data-reports="{len(a["reports"])}" '
            f'data-sev="{sev_rank}"'
        )

        internal_badge = '<span class="badge">Internal</span>'
        card_markup = (
            f'<div class="model-card" data-model-item="card" {data_attrs}>'
            f'<div class="card-eyebrow"><span class="eyebrow-type">Semantic Model</span><span>{esc(fmt_short)}</span></div>'
            f'<div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px">'
            f'<h3><a class="model-card-title" href="models/{slug}.html">{esc(a["name"])}</a></h3>'
            f'<div style="display:flex;gap:5px;flex-wrap:wrap;justify-content:flex-end;flex-shrink:0">{br_card_btn}{status_badge}</div>'
            f'</div>'
            f'<div style="font-size:12px;color:var(--fg-muted)">Workspace: <b>{esc(a["workspace"])}</b></div>'
            f'<div class="model-meta">{src_badges or internal_badge}</div>'
            f'<div class="model-stats">'
            f'<div><b>{st["tables"]}</b>Tables</div>'
            f'<div><b>{st["measures"]}</b>Measures</div>'
            f'<div><b>{st["relationships"]}</b>Rels</div>'
            f'<div><b>{len(a["reports"])}</b>Reports</div>'
            f"</div>"
            f'<div class="card-footer-meta"><span>Owner: {esc(owner_val)}</span><span>Refresh: {esc(ref_txt)}</span></div>'
            f"</div>"
        )
        cards_html.append(card_markup)
        cards_by_ws[a["workspace"]].append((slug, a, card_markup))

        list_rows_html.append(
            f'<tr data-model-item="row" {data_attrs}>'
            f'<td><a href="models/{slug}.html"><b>{esc(a["name"])}</b></a></td>'
            f"<td>{esc(a['workspace'])}</td>"
            f"<td><span class='badge'>{esc(fmt_short)}</span></td>"
            f"<td>{src_badges or internal_badge}</td>"
            f"<td><b>{st['tables']}</b></td>"
            f"<td>{st['columns']}</td>"
            f"<td><b>{st['measures']}</b></td>"
            f"<td>{st['relationships']}</td>"
            f"<td>{len(a['reports'])}</td>"
            f"<td>{status_badge} {br_card_btn}</td>"
            f"</tr>"
        )

        for f in a["findings"]:
            f_sev = str(f.get("severity") or "warn")
            is_bad = f_sev == "bad"
            is_info = f_sev == "info"
            b_cls = "badge-bad" if is_bad else ("badge" if is_info else "badge-warn")
            sev_lbl = "Critical" if is_bad else ("Advice" if is_info else "Warning")
            f_cat = str(f.get("category") or "general")
            f_det = _finding_detail_for_portal(f, anonymous)
            acts_html = _render_finding_action_buttons(f, slug=slug, from_index=True)
            h_ws_keys = {mdl_ws_key}
            for rt_item in f.get("report_targets") or []:
                h_ws_keys.add(_ws_scope_key(rt_item.get("workspace_id"), rt_item.get("workspace"), anonymous=anonymous))
            h_search = f"{a['name']} {a['workspace']} {f_cat} {f['title']} {f_det}".lower()
            row_str = (
                f'<tr data-health-sev="{esc(f_sev)}" data-health-cat="{esc(f_cat)}" data-ws-ids="{esc("|".join(sorted(k for k in h_ws_keys if k)))}" data-health-search="{esc(h_search)}">'
                f'<td><a href="models/{slug}.html#sec-health"><b>{esc(a["name"])}</b></a></td>'
                f"<td>{esc(a['workspace'])}</td>"
                f"<td><span class='badge {b_cls}'>{sev_lbl}</span></td>"
                f"<td><b>{esc(f['title'])}</b></td>"
                f"<td>{esc(f_det)}{acts_html}</td>"
                f"</tr>"
            )
            sort_sev = 0 if is_bad else (2 if is_info else 1)
            health_entries.append((sort_sev, -len(a["reports"]), a["name"].lower(), row_str, f_cat))

    for w_msg in portal_warnings:
        clean_w = mask_secrets(str(w_msg))
        w_search = f"catalog scan warning {clean_w}".lower()
        w_row = (
            f'<tr data-health-sev="warn" data-health-cat="scanner" data-ws-ids="*" data-health-search="{esc(w_search)}">'
            f"<td><b>Catalog Scanner / Parser</b></td>"
            f"<td>All workspaces</td>"
            f"<td><span class='badge badge-warn'>Warning</span></td>"
            f"<td><b>Handled Item Warning</b></td>"
            f"<td>{esc(clean_w)}</td>"
            f"</tr>"
        )
        health_entries.append((1, 0, "zz_scanner", w_row, "scanner"))

    actionable_findings_total = sum(1 for t in health_entries if t[0] in (0, 1))
    health_entries.sort(key=lambda t: (t[0], t[1], t[2]))
    health_rows = [t[3] for t in health_entries]
    crit_findings_cnt = sum(1 for t in health_entries if t[0] == 0)
    warn_findings_cnt = sum(1 for t in health_entries if t[0] == 1)
    advice_findings_cnt = sum(1 for t in health_entries if t[0] == 2)
    cat_counts: dict[str, int] = collections.Counter(t[4] for t in health_entries if t[0] in (0, 1))
    health_cat_defs = [
        ("broken_refs", "Broken Visuals", "Visuals missing a field in a data role"),
        ("broken_filters", "Broken Filters", "Active visual, page, or report filters referencing missing fields"),
        ("broken_report_dax", "Broken Report DAX", "Unused report-level DAX measures referencing missing fields"),
        ("rls_bypass", "RLS Bypass", ""),
        ("hidden_filters", "Hidden Filters", "Hidden or locked hardcoded filters and stale bookmarks"),
        ("visual_perf", "Visual Perf", "Implicit column aggregations and overloaded report pages (>15 visuals)"),
        ("bpa", "Best Practices", "Model and DAX best-practice warnings"),
        ("refresh", "Refresh", "Refresh failures and upstream Dataflow overlaps"),
    ]
    health_cat_chips_parts: list[str] = []
    for c_key, c_lbl, c_title in health_cat_defs:
        c_num = cat_counts.get(c_key, 0)
        if c_num > 0:
            t_attr = f' title="{esc(c_title)}"' if c_title else ""
            health_cat_chips_parts.append(
                f'<button type="button" class="chip-btn" data-health-cat-chip="{esc(c_key)}" data-cat-label="{esc(c_lbl)}"{t_attr}>{esc(c_lbl)} ({c_num})</button>'
            )
    health_cat_chips_html = "".join(health_cat_chips_parts)
    advice_chip_html = (
        f'<button type="button" class="chip-btn" data-health-chip="info" title="Optional best-practice advice (excluded from finding totals and verdict)">Advice ({advice_findings_cnt})</button>'
        if advice_findings_cnt > 0
        else ""
    )

    # Tenant-wide Custom Visuals Governance Inventory (shown ONLY when custom_visuals count > 0)
    tenant_cv_map: dict[str, dict[str, Any]] = {}
    for _, a in analyses:
        for cv in a.get("custom_visuals") or []:
            vtype = str(cv.get("visual_type") or "").strip()
            if not vtype:
                continue
            ckey = vtype.lower()
            if ckey not in tenant_cv_map:
                tenant_cv_map[ckey] = {"visual_type": vtype, "workspaces": set(), "reports": set(), "visual_count": 0}
            tenant_cv_map[ckey]["workspaces"].update(cv.get("workspaces") or [])
            tenant_cv_map[ckey]["reports"].update(cv.get("reports") or [])
            tenant_cv_map[ckey]["visual_count"] += int(cv.get("visual_count") or 0)
    custom_visuals_inventory_html = ""
    if tenant_cv_map:
        cv_rows = []
        for _, cv_entry in sorted(tenant_cv_map.items(), key=lambda kv: (-kv[1]["visual_count"], kv[0])):
            ws_txt = ", ".join(sorted(cv_entry["workspaces"])) or "-"
            rep_txt = ", ".join(sorted(cv_entry["reports"])) or "-"
            # CRITICAL ZERO-REGRESSION GUARD: no data-health-sev on these rows!
            cv_rows.append(
                f"<tr>"
                f"<td><code>{esc(cv_entry['visual_type'])}</code></td>"
                f"<td>{esc(ws_txt)}</td>"
                f"<td>{esc(rep_txt)}</td>"
                f"<td><b>{cv_entry['visual_count']}</b></td>"
                f"</tr>"
            )
        custom_visuals_inventory_html = (
            f'<details class="section-accordion" id="customVisualsInventory" style="margin-top:16px">'
            f'<summary><span class="acc-title"><span class="acc-chev">&#9656;</span> Custom Visuals Governance Inventory</span>'
            f'<span class="badge badge-warn">{len(cv_rows)} custom visual type(s)</span></summary>'
            f'<div class="accordion-body">'
            f'<p style="font-size:12.5px;color:var(--fg-muted);margin:0 0 10px 0">Non-core AppSource or organizational custom visuals detected across scanned report layouts (verify certification and tenant governance):</p>'
            f'<div class="table-scroll sticky-table-scroll"><table class="data-table">'
            f"<thead><tr><th>Custom Visual Type</th><th>Used In Workspaces</th><th>Used In Reports</th><th>Visual Count</th></tr></thead>"
            f'<tbody>{"".join(cv_rows)}</tbody></table></div></div></details>'
        )

    ws_groups_html: list[str] = []
    for ws_name in sorted(cards_by_ws.keys(), key=lambda s: s.lower()):
        ws_items = cards_by_ws[ws_name]
        ws_rep_cnt = sum(len(item_a["reports"]) for _, item_a, _ in ws_items)
        ws_meas_cnt = sum(item_a["stats"]["measures"] for _, item_a, _ in ws_items)
        ws_cards_joined = "".join(c_html.replace('data-model-item="card"', 'data-model-item="wscard"') for _, _, c_html in ws_items)
        ws_groups_html.append(
            f'<details class="ws-group-card" data-ws-group="{esc(ws_name.lower())}" open>'
            f"<summary>"
            f'<span>Workspace: <b>{esc(ws_name)}</b></span>'
            f'<span style="display:flex;gap:8px;align-items:center">'
            f'<span class="badge badge-accent">{len(ws_items)} semantic model(s)</span>'
            f'<span class="badge">{ws_meas_cnt} DAX measures</span>'
            f'<span class="badge">{ws_rep_cnt} report(s)</span>'
            f"</span>"
            f"</summary>"
            f'<div class="ws-group-body"><div class="model-grid">{ws_cards_joined}</div></div>'
            f"</details>"
        )

    ws_scope_opts = "".join(
        f'<option value="{esc(w["key"])}" data-ws-name="{esc(w["name"].lower())}" data-ws-reports="{w["reports"]}">{esc(w["name"])}</option>'
        for w in ws_scope_list
    )
    ws_tab_model_opts = "".join(
        f'<option value="{esc(k)}">{esc(v)}</option>'
        for k, v in sorted(rep_models_for_select.items(), key=lambda kv: kv[1].lower())
    )
    ws_tab_model_select_html = (
        f'<select id="wsTabModelSelect" class="sort-select" aria-label="Filter reports by semantic model" style="max-width:210px">'
        f'<option value="all">All Semantic Models</option>{ws_tab_model_opts}</select>'
        if ws_tab_model_opts
        else ""
    )
    broken_chip_html = (
        f'<button type="button" class="chip-btn" data-wstab-chip="broken">Broken Bindings ({broken_reports_total})</button>'
        if broken_reports_total
        else ""
    )
    cross_chip_html = (
        f'<button type="button" class="chip-btn" data-wstab-chip="cross">Cross-Workspace ({cross_reports_total})</button>'
        if cross_reports_total
        else ""
    )
    rep_broken_summary_badge = (
        f'<span class="badge badge-bad">{broken_reports_total} with broken bindings</span>'
        if broken_reports_total
        else '<span class="badge badge-ok">All bindings healthy</span>'
    )

    gen_ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    index_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Power BI Documentation &amp; Live Lineage Portal</title>
  <link rel="stylesheet" href="assets/portal.css">
</head>
<body>
<header class="topbar">
  <div class="topbar-row">
    <div>
      <h1>Power BI Documentation &amp; Lineage Portal</h1>
      <p>Semantic Models, Bound Reports, Lineage &amp; Governance</p>
    </div>
    <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
      <div class="app-switcher studio-only-link" style="display:none">
        <a href="/">&larr; 1. Scanner &amp; Setup</a>
        <span class="active-seg">2. Documentation Portal</span>
      </div>
      <a class="btn-ghost studio-only-link" href="/#mcp" style="display:none;text-decoration:none">AI Assistant (MCP)</a>
      <button type="button" class="publish-top-btn" data-open-publish-modal="catalog" aria-label="Export or Publish Documentation">Export / Publish</button>
      <button type="button" class="help-top-btn" data-open-help="1" aria-label="Open Help">Help</button>
      <button type="button" class="theme-icon-btn" data-toggle-theme="1" title="Toggle Light / Dark theme" aria-label="Toggle Light / Dark theme">
        <svg class="icon-moon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>
        <svg class="icon-sun" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="5"/><line x1="12" y1="1" x2="12" y2="3"/><line x1="12" y1="21" x2="12" y2="23"/><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"/><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"/><line x1="1" y1="12" x2="3" y2="12"/><line x1="21" y1="12" x2="23" y2="12"/><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"/><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"/></svg>
      </button>
    </div>
  </div>
  <nav class="top-tabs">
    <button type="button" class="top-tab active" data-tab="tab-portfolio">Semantic Models</button>
    <button type="button" class="top-tab" data-tab="tab-workspaces">Workspaces &amp; Reports</button>
    <button type="button" class="top-tab" data-tab="tab-lineage">Cross-workspace Lineage</button>
    <button type="button" class="top-tab" data-tab="tab-health">Governance &amp; Health</button>
  </nav>
</header>

<div class="scope-bar" id="portalScopeBar">
  <div class="scope-bar-left">
    <label class="scope-bar-label" for="scopeWsSelect">Scope:</label>
    <select id="scopeWsSelect" class="sort-select" aria-label="Filter by workspace" style="max-width:240px">
      <option value="all">All workspaces</option>
      {ws_scope_opts}
    </select>
    <span id="scopeLineageNote" class="scope-lineage-note">Lineage shows all workspaces</span>
  </div>
  <div class="scope-bar-right">
    <button type="button" id="scopeBrokenLink" class="scope-link-btn{' has-alert' if broken_reports_total else ''}" data-scope-jump="broken">{broken_reports_total} broken report{'s' if broken_reports_total != 1 else ''}</button>
    <button type="button" id="scopeFindingsLink" class="scope-link-btn" data-scope-jump="findings">{actionable_findings_total} finding{'s' if actionable_findings_total != 1 else ''}</button>
    <span style="color:var(--fg-muted)">Generated {esc(gen_ts)}</span>
  </div>
</div>

<main class="catalog-wrap">
  <div class="print-only-doc-banner">
    <div>
      <div style="font-size:9.5px;font-weight:700;text-transform:uppercase;letter-spacing:0.06em;color:#0b63ce;margin-bottom:2px">Power BI Workspace &amp; Governance Summary</div>
      <div style="font-size:19px;font-weight:800;color:#0f172a;line-height:1.2">Power BI Documentation &amp; Lineage Portal</div>
      <div style="font-size:11px;color:#475569;margin-top:3px">Generated: <b>{esc(gen_ts)}</b></div>
    </div>
    <div style="text-align:right;font-size:10.5px;color:#475569;white-space:nowrap">
      <div><b>{total_ws}</b> Workspaces &bull; <b>{len(analyses)}</b> Models &bull; <b>{total_reports}</b> Reports</div>
      <div style="margin-top:2px">PBI Doc Generator v{__version__}</div>
    </div>
  </div>

  <section class="tab-pane active" id="tab-portfolio">
    <div class="kpi-grid" id="portfolioKpiGrid">
      <button type="button" class="kpi-card is-link" data-kpi-tab="tab-workspaces"><div class="val" id="kpiWsVal">{total_ws}</div><div class="lbl">Workspaces</div></button>
      <div class="kpi-card"><div class="val" id="kpiModelsVal">{len(analyses)}</div><div class="lbl">Semantic Models</div></div>
      <button type="button" class="kpi-card is-link" data-kpi-tab="tab-workspaces"><div class="val" id="kpiReportsVal">{total_reports}</div><div class="lbl">Power BI Reports</div></button>
      <div class="kpi-card"><div class="val" id="kpiTablesVal">{total_tables}</div><div class="lbl">Model Tables</div></div>
      <div class="kpi-card"><div class="val" id="kpiMeasuresVal">{total_measures}</div><div class="lbl">DAX Measures</div></div>
      <div class="kpi-card"><div class="val" id="kpiSourcesVal">{len(all_sources)}</div><div class="lbl">Source Connectors</div></div>
    </div>

    <div class="filter-bar" style="justify-content:space-between">
      <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;flex:1;min-width:260px">
        <input type="search" id="catalogSearch" data-quick-search="1" placeholder="Search models, workspaces, connectors, or tables (Ctrl+K)">
        <button type="button" class="chip-btn active" data-status-chip="all">All</button>
        <button type="button" class="chip-btn" data-status-chip="ok">Healthy</button>
        <button type="button" class="chip-btn" data-status-chip="warn">Needs attention</button>
        <button type="button" class="chip-btn" data-status-chip="bad">Action required</button>
      </div>
      <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center">
        <select id="catalogSort" class="sort-select" aria-label="Sort semantic models">
          <option value="name">Sort: Name (A-Z)</option>
          <option value="measures">Sort: Most DAX Measures</option>
          <option value="tables">Sort: Most Tables</option>
          <option value="ws">Sort: Workspace (A-Z)</option>
          <option value="sev">Sort: Health / Action Required First</option>
        </select>
        <div class="view-toggle" role="group" aria-label="Catalog layout view">
          <button type="button" class="view-btn active" data-catalog-view="grid">Grid</button>
          <button type="button" class="view-btn" data-catalog-view="list">List</button>
          <button type="button" class="view-btn" data-catalog-view="workspace">By Workspace</button>
        </div>
      </div>
    </div>

    <div style="display:flex;justify-content:space-between;align-items:center;margin:-6px 2px 12px 2px;font-size:12.5px;color:var(--fg-muted)">
      <span id="catalogCountLabel">Showing <b>{len(analyses)}</b> of <b>{len(analyses)}</b> semantic models</span>
      <button type="button" id="catalogResetBtn" class="lin-btn" style="display:none">Reset filters</button>
    </div>

    <div id="catalogEmptyMatch" class="card" style="display:none;text-align:center;padding:24px;color:var(--fg-muted)">
      <span id="catalogEmptyMsg">No semantic models match the active search or filter.</span>
      <button type="button" id="catalogShowReportsBtn" class="publish-top-btn" style="display:none;margin-left:10px">Show reports</button>
      <button type="button" class="lin-btn" style="margin-left:8px" onclick="document.getElementById('catalogResetBtn').click()">Reset filters</button>
    </div>

    <div class="model-grid" id="modelGrid">
      {''.join(cards_html) or '<div class="card">No semantic models documented yet. Open 1. Scanner &amp; Setup to connect or import a local model.</div>'}
    </div>

    <div class="table-scroll sticky-table-scroll" id="modelListWrap" style="display:none">
      <table class="data-table" id="modelListTable">
        <thead>
          <tr>
            <th class="sortable-th" data-sort-col="name">Semantic Model &updownarrow;</th>
            <th class="sortable-th" data-sort-col="ws">Workspace &updownarrow;</th>
            <th>Format</th>
            <th>Connectors</th>
            <th class="sortable-th" data-sort-col="tables">Tables &updownarrow;</th>
            <th class="sortable-th" data-sort-col="columns">Cols &updownarrow;</th>
            <th class="sortable-th" data-sort-col="measures">DAX Measures &updownarrow;</th>
            <th class="sortable-th" data-sort-col="rels">Rels &updownarrow;</th>
            <th class="sortable-th" data-sort-col="reports">Reports &updownarrow;</th>
            <th class="sortable-th" data-sort-col="sev">Health &updownarrow;</th>
          </tr>
        </thead>
        <tbody id="modelListBody">
          {''.join(list_rows_html) or '<tr><td colspan="10">No semantic models documented yet.</td></tr>'}
        </tbody>
      </table>
    </div>

    <div id="modelWsGroups" style="display:none">
      {''.join(ws_groups_html) or '<div class="card">No workspaces documented yet.</div>'}
    </div>
  </section>

  <section class="tab-pane" id="tab-workspaces">
    <div class="filter-bar" style="justify-content:space-between">
      <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;flex:1;min-width:240px">
        <input type="search" id="wsTabSearch" placeholder="Filter reports, workspaces, underlying semantic models, or dataflows...">
        {ws_tab_model_select_html}
        <button type="button" class="chip-btn active" data-wstab-chip="all">All</button>
        {broken_chip_html}
        {cross_chip_html}
      </div>
      <div style="display:flex;gap:6px;flex-wrap:wrap">
        <button type="button" class="lin-btn" data-details-toggle="tab-workspaces" data-open="1">Expand All</button>
        <button type="button" class="lin-btn" data-details-toggle="tab-workspaces" data-open="0">Collapse All</button>
      </div>
    </div>

    <details class="section-accordion">
      <summary>
        <span class="acc-title"><span class="acc-chev">&#9656;</span> Workspace Inventory &amp; Capacity Overview</span>
        <span class="badge badge-accent">{len(ws_rows)} workspace(s)</span>
      </summary>
      <div class="accordion-body">
        <div class="table-scroll sticky-table-scroll">
          <table class="data-table fixed-table">
            <colgroup><col style="width:32%"><col style="width:20%"><col style="width:12%"><col style="width:12%"><col style="width:12%"><col style="width:12%"></colgroup>
            <thead>
              <tr><th>Workspace</th><th>Capacity / SKU</th><th>Semantic Models</th><th>Reports</th><th>Dataflows</th><th>Principals</th></tr>
            </thead>
            <tbody>
              {''.join(ws_rows) or '<tr><td colspan="6">No workspaces recorded.</td></tr>'}
            </tbody>
          </table>
        </div>
      </div>
    </details>

    <details class="section-accordion" open>
      <summary>
        <span class="acc-title"><span class="acc-chev">&#9656;</span> Power BI Reports &amp; Semantic Model Mapping</span>
        <span style="display:flex;gap:6px;align-items:center">
          <span class="badge badge-accent">{len(report_map_rows)} report(s)</span>
          {rep_broken_summary_badge}
        </span>
      </summary>
      <div class="accordion-body">
        <div class="table-scroll sticky-table-scroll">
          <table class="data-table fixed-table">
            <colgroup><col style="width:22%"><col style="width:14%"><col style="width:19%"><col style="width:12%"><col style="width:11%"><col style="width:22%"></colgroup>
            <thead>
              <tr><th>Power BI Report</th><th>Report Workspace</th><th>Underlying Semantic Model</th><th>Pages &amp; Visuals</th><th>Binding</th><th style="text-align:right">Report X-Ray</th></tr>
            </thead>
            <tbody>
              {''.join(report_map_rows) or '<tr><td colspan="6">No reports recorded in scanned workspaces.</td></tr>'}
            </tbody>
          </table>
        </div>
      </div>
    </details>

    {dataflows_section_html}
    {orphan_html}
  </section>

  <section class="tab-pane" id="tab-lineage">
    <div style="margin-bottom:10px;color:var(--fg-muted);font-size:13px">
      Trace data end-to-end across all workspaces from upstream platforms, dataflows, and database views through semantic models into downstream Power BI reports. Toggle <b>+ Show Core KPIs</b> or switch between <b>Horizontal / Vertical</b> swimlanes in the toolbar.
    </div>
    {render_inline_legend_html("lineage")}
    <div class="lineage-app" data-lineage-id="portfolioLineageData"></div>
    <script type="application/json" id="portfolioLineageData">{portfolio_lineage_json}</script>
  </section>

  <section class="tab-pane" id="tab-health">
    {render_intro_strip_html("governance")}
    <div class="filter-bar" style="justify-content:space-between">
      <div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;flex:1;min-width:200px">
        <input type="search" id="healthTabSearch" placeholder="Filter findings by model, workspace, or rule...">
        <button type="button" class="chip-btn active" data-health-chip="all">All ({actionable_findings_total})</button>
        <button type="button" class="chip-btn" data-health-chip="bad">Critical ({crit_findings_cnt})</button>
        <button type="button" class="chip-btn" data-health-chip="warn">Warnings ({warn_findings_cnt})</button>
        {advice_chip_html}
        {health_cat_chips_html}
      </div>
      <button type="button" class="lin-btn" data-export-gov-csv="1" style="white-space:nowrap">Export Backlog (.csv)</button>
    </div>
    <div class="table-scroll sticky-table-scroll">
      <table class="data-table">
        <thead>
          <tr><th>Semantic Model</th><th>Workspace</th><th>Severity</th><th>Finding</th><th>Details &amp; Action</th></tr>
        </thead>
        <tbody>
          {''.join(health_rows) or '<tr><td colspan="5">Zero governance or refresh warnings across all documented models.</td></tr>'}
        </tbody>
      </table>
    </div>
    {custom_visuals_inventory_html}
  </section>
</main>

<footer style="max-width:1440px;margin:28px auto 14px auto;padding:14px 24px;border-top:1px solid var(--border);display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px;font-size:12px;color:var(--fg-muted)">
  <span>Generated locally with <a href="https://github.com/djrien-ai/pbi-doc-generator" target="_blank" rel="noopener" style="color:var(--accent);text-decoration:none;font-weight:600">PBI Doc Generator v{__version__}</a> (MIT Open Source)</span>
  <span>Created by <a href="https://github.com/djrien-ai" target="_blank" rel="noopener" style="color:var(--accent);text-decoration:none;font-weight:600">Rien Scheerlinck</a></span>
</footer>

<script type="application/json" id="xrayRegistryData">{catalog_xray_json}</script>
<script src="assets/e2e_graph.js"></script>
<script src="assets/help_data.js"></script>
<script src="assets/portal_common.js"></script>
<script src="assets/lineage_widget.js"></script>
<script src="assets/xray_drawer.js"></script>
<script>
(function () {{
  var search = document.getElementById("catalogSearch");
  var sortSelect = document.getElementById("catalogSort");
  var countLbl = document.getElementById("catalogCountLabel");
  var resetBtn = document.getElementById("catalogResetBtn");
  var gridWrap = document.getElementById("modelGrid");
  var listWrap = document.getElementById("modelListWrap");
  var listBody = document.getElementById("modelListBody");
  var wsWrap = document.getElementById("modelWsGroups");
  var scopeSelect = document.getElementById("scopeWsSelect");
  var wsTabModelSelect = document.getElementById("wsTabModelSelect");

  var activeStatus = "all";
  var activeWs = "all";
  var activeView = (window.PbiStorage ? window.PbiStorage.get("pbidoc-v1-catalog-view") : null) || "grid";
  var sortDir = 1;
  var totalCount = {len(analyses)};
  var totalWsAll = {total_ws};

  function getActiveTabId() {{
    var b = document.querySelector(".top-tab.active");
    return b ? (b.getAttribute("data-tab") || "tab-portfolio") : "tab-portfolio";
  }}

  window.PbiGetScopeWs = function () {{
    return activeWs === "all" ? "" : activeWs;
  }};

  window.PbiGetReturnHashParams = function () {{
    var tab = getActiveTabId();
    var p = "&from=" + encodeURIComponent(tab);
    if (activeWs && activeWs !== "all") p += "&ws=" + encodeURIComponent(activeWs);
    return p;
  }};

  function resolveWsOptionValue(raw) {{
    if (!raw || raw === "all") return "all";
    var needle = String(raw).trim();
    var low = needle.toLowerCase();
    if (!scopeSelect) return "all";
    var opts = Array.from(scopeSelect.options);
    var exact = opts.find(function (o) {{ return o.value === needle || o.value.toLowerCase() === low; }});
    if (exact) return exact.value;
    var byName = opts.find(function (o) {{ return (o.getAttribute("data-ws-name") || "") === low; }});
    return byName ? byName.value : "all";
  }}

  function setCatalogView(v) {{
    if (["grid", "list", "workspace"].indexOf(v) === -1) v = "grid";
    activeView = v;
    if (window.PbiStorage) window.PbiStorage.set("pbidoc-v1-catalog-view", v);
    document.querySelectorAll("[data-catalog-view]").forEach(function (b) {{
      b.classList.toggle("active", b.getAttribute("data-catalog-view") === v);
    }});
    if (gridWrap) gridWrap.style.display = (v === "grid") ? "" : "none";
    if (listWrap) listWrap.style.display = (v === "list") ? "" : "none";
    if (wsWrap) wsWrap.style.display = (v === "workspace") ? "" : "none";
  }}

  function compareItems(a, b, key, dir) {{
    var numCols = ["measures", "tables", "columns", "rels", "reports", "sev"];
    if (numCols.indexOf(key) !== -1) {{
      var na = parseFloat(a.getAttribute("data-" + key) || "0");
      var nb = parseFloat(b.getAttribute("data-" + key) || "0");
      if (na !== nb) return (nb - na) * dir;
    }} else {{
      var sa = (a.getAttribute("data-" + key) || "");
      var sb = (b.getAttribute("data-" + key) || "");
      if (sa !== sb) return sa.localeCompare(sb) * dir;
    }}
    return (a.getAttribute("data-name") || "").localeCompare(b.getAttribute("data-name") || "");
  }}

  function applySort(key, dir) {{
    var d = dir || 1;
    if (gridWrap) {{
      Array.from(gridWrap.querySelectorAll('[data-model-item="card"]'))
        .sort(function (a, b) {{ return compareItems(a, b, key, d); }})
        .forEach(function (el) {{ gridWrap.appendChild(el); }});
    }}
    if (listBody) {{
      Array.from(listBody.querySelectorAll('[data-model-item="row"]'))
        .sort(function (a, b) {{ return compareItems(a, b, key, d); }})
        .forEach(function (el) {{ listBody.appendChild(el); }});
    }}
    if (wsWrap) {{
      wsWrap.querySelectorAll(".model-grid").forEach(function (wg) {{
        Array.from(wg.querySelectorAll('[data-model-item="wscard"]'))
          .sort(function (a, b) {{ return compareItems(a, b, key, d); }})
          .forEach(function (el) {{ wg.appendChild(el); }});
      }});
    }}
  }}

  function matchesModelScope(el) {{
    return activeWs === "all" || el.getAttribute("data-ws-id") === activeWs;
  }}

  function matchesFilter(el, q) {{
    var okStatus = activeStatus === "all" || el.getAttribute("data-status") === activeStatus;
    var okWs = matchesModelScope(el);
    var okQ = !q || (el.getAttribute("data-search") || "").indexOf(q) !== -1;
    return okStatus && okWs && okQ;
  }}

  function updateScopedKpisAndBar() {{
    var cardsInWs = Array.from(document.querySelectorAll('[data-model-item="card"]')).filter(matchesModelScope);
    var reportsInWs = Array.from(document.querySelectorAll('#tab-workspaces tr[data-wstab-report="1"]')).filter(function (tr) {{
      return activeWs === "all" || tr.getAttribute("data-ws-id") === activeWs;
    }});
    var brokenInWs = reportsInWs.filter(function (tr) {{ return tr.getAttribute("data-wstab-broken") === "1"; }}).length;
    var findingsInWs = Array.from(document.querySelectorAll("#tab-health tr[data-health-sev]")).filter(function (tr) {{
      var sv = tr.getAttribute("data-health-sev") || "";
      if (sv === "info") return false;
      if (activeWs === "all") return true;
      var wsIds = (tr.getAttribute("data-ws-ids") || "").split("|");
      return wsIds.indexOf("*") !== -1 || wsIds.indexOf(activeWs) !== -1;
    }}).length;

    var brLink = document.getElementById("scopeBrokenLink");
    if (brLink) {{
      brLink.textContent = brokenInWs + " broken report" + (brokenInWs === 1 ? "" : "s");
      brLink.classList.toggle("has-alert", brokenInWs > 0);
    }}
    var fLink = document.getElementById("scopeFindingsLink");
    if (fLink) {{
      fLink.textContent = findingsInWs + " finding" + (findingsInWs === 1 ? "" : "s");
    }}

    var tblSum = 0, measSum = 0;
    var srcSet = {{}};
    cardsInWs.forEach(function (c) {{
      tblSum += parseInt(c.getAttribute("data-tables") || "0", 10);
      measSum += parseInt(c.getAttribute("data-measures") || "0", 10);
      (c.getAttribute("data-sources") || "").split("|").forEach(function (s) {{ if (s) srcSet[s] = 1; }});
    }});
    var elWs = document.getElementById("kpiWsVal");
    var elM = document.getElementById("kpiModelsVal");
    var elR = document.getElementById("kpiReportsVal");
    var elT = document.getElementById("kpiTablesVal");
    var elMe = document.getElementById("kpiMeasuresVal");
    var elS = document.getElementById("kpiSourcesVal");
    if (elWs) elWs.textContent = activeWs === "all" ? String(totalWsAll) : "1";
    if (elM) elM.textContent = String(cardsInWs.length);
    if (elR) elR.textContent = String(reportsInWs.length);
    if (elT) elT.textContent = String(tblSum);
    if (elMe) elMe.textContent = String(measSum);
    if (elS) elS.textContent = String(Object.keys(srcSet).length);
  }}

  function applyFilters() {{
    var q = (search && search.value || "").toLowerCase().trim();
    var shown = 0;
    var inScopeModels = 0;
    document.querySelectorAll('[data-model-item="card"]').forEach(function (el) {{
      if (matchesModelScope(el)) inScopeModels++;
      var ok = matchesFilter(el, q);
      el.style.display = ok ? "" : "none";
      if (ok) shown++;
    }});
    document.querySelectorAll('[data-model-item="row"]').forEach(function (el) {{
      el.style.display = matchesFilter(el, q) ? "" : "none";
    }});
    document.querySelectorAll('[data-model-item="wscard"]').forEach(function (el) {{
      el.style.display = matchesFilter(el, q) ? "" : "none";
    }});
    document.querySelectorAll("[data-ws-group]").forEach(function (grp) {{
      var hasVisible = Array.from(grp.querySelectorAll('[data-model-item="wscard"]')).some(function (c) {{ return c.style.display !== "none"; }});
      grp.style.display = hasVisible ? "" : "none";
    }});
    if (countLbl) {{
      countLbl.innerHTML = "Showing <b>" + shown + "</b> of <b>" + totalCount + "</b> semantic models";
    }}
    var emptyMatchEl = document.getElementById("catalogEmptyMatch");
    var emptyMsgEl = document.getElementById("catalogEmptyMsg");
    var showRepBtn = document.getElementById("catalogShowReportsBtn");
    if (emptyMatchEl) {{
      if (shown === 0 && (totalCount > 0 || activeWs !== "all")) {{
        var wsRepCnt = 0;
        if (activeWs !== "all" && scopeSelect) {{
          var selOpt = scopeSelect.options[scopeSelect.selectedIndex];
          wsRepCnt = selOpt ? parseInt(selOpt.getAttribute("data-ws-reports") || "0", 10) : 0;
        }}
        if (activeWs !== "all" && inScopeModels === 0 && wsRepCnt > 0 && !q && activeStatus === "all") {{
          if (emptyMsgEl) emptyMsgEl.textContent = "No semantic models in this workspace. It has " + wsRepCnt + " report" + (wsRepCnt === 1 ? "" : "s") + ".";
          if (showRepBtn) showRepBtn.style.display = "";
        }} else {{
          if (emptyMsgEl) emptyMsgEl.textContent = "No semantic models match the active search or filter.";
          if (showRepBtn) showRepBtn.style.display = "none";
        }}
        emptyMatchEl.style.display = "";
      }} else {{
        emptyMatchEl.style.display = "none";
      }}
    }}
    if (resetBtn) {{
      resetBtn.style.display = (q || activeStatus !== "all" || activeWs !== "all") ? "" : "none";
    }}
    updateScopedKpisAndBar();
  }}

  // Tab 2 (Workspaces & Reports) live filtering
  var wsTabSearch = document.getElementById("wsTabSearch");
  var wsTabChip = "all";
  var wsTabModel = "all";
  function applyWsTabFilters() {{
    var wq = (wsTabSearch && wsTabSearch.value || "").toLowerCase().trim();
    document.querySelectorAll("#tab-workspaces tr[data-wstab-row]").forEach(function (tr) {{
      var okWs = activeWs === "all" || tr.getAttribute("data-ws-id") === activeWs;
      var okMdl = wsTabModel === "all" || !tr.hasAttribute("data-rep-model") || tr.getAttribute("data-rep-model") === wsTabModel;
      var okQ = !wq || (tr.getAttribute("data-wstab-search") || "").indexOf(wq) !== -1;
      var okC = wsTabChip === "all" ||
        (wsTabChip === "broken" && tr.getAttribute("data-wstab-broken") === "1") ||
        (wsTabChip === "cross" && tr.getAttribute("data-wstab-cross") === "1");
      tr.style.display = (okWs && okMdl && okQ && okC) ? "" : "none";
    }});
    if (wq || wsTabChip !== "all" || wsTabModel !== "all") {{
      document.querySelectorAll("#tab-workspaces details.section-accordion").forEach(function (det) {{
        var hasMatch = Array.from(det.querySelectorAll("tr[data-wstab-row]")).some(function (r) {{ return r.style.display !== "none"; }});
        if (hasMatch) det.open = true;
      }});
    }}
  }}
  window.PbiGetVisibleReportIds = function () {{
    return Array.from(document.querySelectorAll('#tab-workspaces tr[data-wstab-report="1"]'))
      .filter(function (tr) {{ return tr.style.display !== "none"; }})
      .map(function (tr) {{ return tr.getAttribute("data-report-id"); }})
      .filter(Boolean);
  }};
  if (wsTabSearch) wsTabSearch.addEventListener("input", applyWsTabFilters);
  if (wsTabModelSelect) {{
    wsTabModelSelect.addEventListener("change", function () {{
      wsTabModel = wsTabModelSelect.value || "all";
      applyWsTabFilters();
    }});
  }}

  // Tab 4 (Governance & Health) live filtering + workspace-scoped chip counts
  var healthSearch = document.getElementById("healthTabSearch");
  var healthChip = "all";
  var healthCatChip = "all";
  function rowMatchesHealthWs(tr) {{
    if (activeWs === "all") return true;
    var wsIds = (tr.getAttribute("data-ws-ids") || "").split("|");
    return wsIds.indexOf("*") !== -1 || wsIds.indexOf(activeWs) !== -1;
  }}
  function applyHealthFilters() {{
    var hq = (healthSearch && healthSearch.value || "").toLowerCase().trim();
    var allRows = Array.from(document.querySelectorAll("#tab-health tr[data-health-sev]"));
    var scCrit = 0, scWarn = 0, scInfo = 0;
    var scCats = {{}};
    allRows.forEach(function (tr) {{
      if (!rowMatchesHealthWs(tr)) return;
      var sv = tr.getAttribute("data-health-sev") || "";
      var cat = tr.getAttribute("data-health-cat") || "";
      if (sv === "bad") scCrit++;
      else if (sv === "info") scInfo++;
      else scWarn++;
      if (sv !== "info" && cat) {{
        scCats[cat] = (scCats[cat] || 0) + 1;
      }}
    }});
    var scAct = scCrit + scWarn;

    var btnAll = document.querySelector('[data-health-chip="all"]');
    var btnCrit = document.querySelector('[data-health-chip="bad"]');
    var btnWarn = document.querySelector('[data-health-chip="warn"]');
    var btnInfo = document.querySelector('[data-health-chip="info"]');
    if (btnAll) btnAll.textContent = "All (" + scAct + ")";
    if (btnCrit) btnCrit.textContent = "Critical (" + scCrit + ")";
    if (btnWarn) btnWarn.textContent = "Warnings (" + scWarn + ")";
    if (btnInfo) {{
      btnInfo.textContent = "Advice (" + scInfo + ")";
      btnInfo.style.display = scInfo > 0 ? "" : "none";
      if (scInfo === 0 && healthChip === "info") {{
        healthChip = "all";
        document.querySelectorAll("[data-health-chip]").forEach(function (b) {{
          b.classList.toggle("active", b.getAttribute("data-health-chip") === "all");
        }});
      }}
    }}
    document.querySelectorAll("[data-health-cat-chip]").forEach(function (cb) {{
      var ck = cb.getAttribute("data-health-cat-chip") || "";
      var clbl = cb.getAttribute("data-cat-label") || ck;
      var cnt = scCats[ck] || 0;
      cb.textContent = clbl + " (" + cnt + ")";
      cb.style.display = (cnt > 0 && healthChip !== "info") ? "" : "none";
      if (cnt === 0 && healthCatChip === ck) {{
        healthCatChip = "all";
        cb.classList.remove("active");
      }}
    }});

    allRows.forEach(function (tr) {{
      var rowSev = tr.getAttribute("data-health-sev") || "";
      var okSev = healthChip === "all" ? (rowSev !== "info") : (rowSev === healthChip);
      var okCat = (healthChip === "info") || healthCatChip === "all" || tr.getAttribute("data-health-cat") === healthCatChip;
      var okWs = rowMatchesHealthWs(tr);
      var okQ = !hq || (tr.getAttribute("data-health-search") || "").indexOf(hq) !== -1;
      tr.style.display = (okSev && okCat && okWs && okQ) ? "" : "none";
    }});
  }}
  if (healthSearch) healthSearch.addEventListener("input", applyHealthFilters);

  function setActiveWorkspace(wsVal, syncHash) {{
    activeWs = resolveWsOptionValue(wsVal);
    if (scopeSelect) scopeSelect.value = activeWs;
    applyFilters();
    applyWsTabFilters();
    applyHealthFilters();
    if (syncHash && window.PbiHash) {{
      window.PbiHash.set(window.PbiHash.build(getActiveTabId(), {{ ws: activeWs === "all" ? "" : activeWs }}));
    }}
  }}
  window.PbiApplyHashScope = function (wsVal) {{
    setActiveWorkspace(wsVal || "all", false);
  }};

  setCatalogView(activeView);
  if (search) search.addEventListener("input", applyFilters);
  if (sortSelect) {{
    sortSelect.addEventListener("change", function () {{
      sortDir = 1;
      applySort(sortSelect.value, 1);
    }});
  }}
  if (scopeSelect) {{
    scopeSelect.addEventListener("change", function () {{
      setActiveWorkspace(scopeSelect.value || "all", true);
    }});
  }}
  var showRepBtnInit = document.getElementById("catalogShowReportsBtn");
  if (showRepBtnInit) {{
    showRepBtnInit.addEventListener("click", function () {{
      if (window.PbiActivateTopTab) window.PbiActivateTopTab("tab-workspaces", true);
    }});
  }}
  if (resetBtn) {{
    resetBtn.addEventListener("click", function () {{
      if (search) search.value = "";
      activeStatus = "all";
      document.querySelectorAll("[data-status-chip]").forEach(function (b) {{ b.classList.toggle("active", b.getAttribute("data-status-chip") === "all"); }});
      setActiveWorkspace("all", true);
    }});
  }}

  // Initialize scope from URL hash (#tab-...&ws=<id>) with legacy ?ws=<name> fallback
  try {{
    var phInit = window.PbiHash ? window.PbiHash.parse() : {{ base: "", params: {{}} }};
    var initWs = (phInit.params && phInit.params.ws) || (new URLSearchParams(location.search || "").get("ws") || "");
    if (initWs) {{
      setActiveWorkspace(initWs, false);
    }} else {{
      applyFilters();
      applyWsTabFilters();
      applyHealthFilters();
    }}
  }} catch (e) {{
    applyFilters();
    applyWsTabFilters();
    applyHealthFilters();
  }}

  document.addEventListener("click", function (e) {{
    // Carry originating tab & scope when navigating to a model page
    var mdlLink = e.target.closest('a[href^="models/"]');
    if (mdlLink && !mdlLink.hasAttribute("download")) {{
      var rawHref = mdlLink.getAttribute("href") || "";
      var parts = rawHref.split("#");
      var basePath = parts[0];
      var secAnchor = (parts[1] || "sec-overview").split("&")[0] || "sec-overview";
      var newHash = window.PbiHash.build(secAnchor, {{ from: getActiveTabId(), ws: activeWs === "all" ? "" : activeWs }});
      var dest = basePath + "#" + newHash;
      if (window.PBIDOC_SHELL && typeof window.PBIDOC_SHELL.nav === "function") {{
        e.preventDefault();
        window.PbiNavigate(dest);
      }} else {{
        mdlLink.setAttribute("href", dest);
      }}
      return;
    }}

    var scopeJump = e.target.closest("[data-scope-jump]");
    if (scopeJump) {{
      var sj = scopeJump.getAttribute("data-scope-jump");
      if (sj === "broken") {{
        if (window.PbiActivateTopTab) window.PbiActivateTopTab("tab-workspaces", true);
        wsTabChip = "broken";
        document.querySelectorAll("[data-wstab-chip]").forEach(function (b) {{ b.classList.toggle("active", b.getAttribute("data-wstab-chip") === "broken"); }});
        applyWsTabFilters();
      }} else if (sj === "findings") {{
        if (window.PbiActivateTopTab) window.PbiActivateTopTab("tab-health", true);
      }}
      return;
    }}

    var kpiTab = e.target.closest("[data-kpi-tab]");
    if (kpiTab) {{
      var kt = kpiTab.getAttribute("data-kpi-tab");
      if (kt && window.PbiActivateTopTab) window.PbiActivateTopTab(kt, true);
      return;
    }}

    var wtb = e.target.closest("[data-wstab-chip]");
    if (wtb) {{
      wsTabChip = wtb.getAttribute("data-wstab-chip");
      document.querySelectorAll("[data-wstab-chip]").forEach(function (b) {{ b.classList.toggle("active", b === wtb); }});
      applyWsTabFilters();
      return;
    }}
    var hcb = e.target.closest("[data-health-chip]");
    if (hcb) {{
      healthChip = hcb.getAttribute("data-health-chip");
      if (healthChip === "all" || healthChip === "info") {{
        healthCatChip = "all";
        document.querySelectorAll("[data-health-cat-chip]").forEach(function (b) {{ b.classList.remove("active"); }});
      }}
      document.querySelectorAll("[data-health-chip]").forEach(function (b) {{ b.classList.toggle("active", b === hcb); }});
      applyHealthFilters();
      return;
    }}
    var hcat = e.target.closest("[data-health-cat-chip]");
    if (hcat) {{
      var catVal = hcat.getAttribute("data-health-cat-chip");
      healthCatChip = (healthCatChip === catVal) ? "all" : catVal;
      document.querySelectorAll("[data-health-cat-chip]").forEach(function (b) {{ b.classList.toggle("active", b.getAttribute("data-health-cat-chip") === healthCatChip); }});
      applyHealthFilters();
      return;
    }}
    var vb = e.target.closest("[data-catalog-view]");
    if (vb) {{
      setCatalogView(vb.getAttribute("data-catalog-view"));
      return;
    }}
    var th = e.target.closest("[data-sort-col]");
    if (th) {{
      var col = th.getAttribute("data-sort-col");
      if (sortSelect && ["name", "measures", "tables", "ws", "sev"].indexOf(col) !== -1) {{
        if (sortSelect.value === col) sortDir = -sortDir; else sortDir = 1;
        sortSelect.value = col;
      }} else {{
        sortDir = -sortDir;
      }}
      applySort(col, sortDir);
      return;
    }}
    var sb = e.target.closest("[data-status-chip]");
    if (sb) {{
      activeStatus = sb.getAttribute("data-status-chip");
      document.querySelectorAll("[data-status-chip]").forEach(function (b) {{ b.classList.toggle("active", b === sb); }});
      applyFilters();
      return;
    }}
  }});
}})();
</script>
</body>
</html>
"""
    index_path = out_root / "index.html"
    _atomic_write_text(index_path, index_html)

    # Clean up stale model files ONLY after all replacement files have been written atomically
    for existing_html in models_dir.glob("*.html"):
        if existing_html.name not in written_model_files:
            try:
                existing_html.unlink()
            except OSError:
                pass

    return index_path
