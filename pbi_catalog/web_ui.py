"""
Modern Localhost Web Studio for Power BI Documentation, Live Lineage & MCP Setup.
100% Pure Python stdlib (`http.server`), clean English UI, designed for both non-technical users and BI teams.
"""

from __future__ import annotations

import collections
import hashlib
import http.server
import json
import mimetypes
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path

from . import __version__
from .api import PowerBiReadOnlyClient
from .auth import TokenProvider
from .export_bundle import build_single_model_export, build_site_export
from .help_content import render_guide_html, render_help_data_js, render_intro_strip_html
from .portal import PORTAL_CSS, generate_portal
from .portal_widgets import V11_WIDGETS_CSS
from .scanner import WorkspaceScanner
from .security import mask_secrets
from .sharepoint_publisher import publish_file_to_sharepoint
from .store import CatalogStore


STUDIO_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>PBI Doc Generator v1.2 - Studio</title>
  <style>
    :root {
      --bg: #f4f7fb;
      --surface: #ffffff;
      --surface-alt: #eef3f9;
      --fg: #0f172a;
      --fg-muted: #526077;
      --border: #dce3ee;
      --accent: #0b63ce;
      --accent-hover: #084fa6;
      --accent-soft: #e7f0fd;
      --ok: #15803d;
      --ok-bg: #dcfce7;
      --on-accent: #ffffff;
      --on-ok: #ffffff;
      --warn: #b45309;
      --warn-bg: #fef3c7;
      --bad: #b91c1c;
      --bad-bg: #fef2f2;
      --code-bg: #f8fafc;
      --code-fg: #1e293b;
      --code-border: #dce4f0;
      --radius: 14px;
      --shadow: 0 3px 14px rgba(15, 23, 42, 0.06);
    }
    [data-theme="dark"] {
      --bg: #0b1120;
      --surface: #111827;
      --surface-alt: #1e293b;
      --fg: #e5e7eb;
      --fg-muted: #94a3b8;
      --border: #283548;
      --accent: #60a5fa;
      --accent-hover: #3b82f6;
      --accent-soft: #172554;
      --ok: #4ade80;
      --ok-bg: #052e16;
      --on-accent: #0b1120;
      --on-ok: #052e16;
      --warn: #fbbf24;
      --warn-bg: #451a03;
      --bad: #f87171;
      --bad-bg: #450a0a;
      --code-bg: #172235;
      --code-fg: #e2e8f0;
      --code-border: #2b3b54;
      --shadow: 0 4px 14px rgba(0, 0, 0, 0.35);
    }
    @media screen { [data-theme="dark"] { color-scheme: dark; } }
    button, input, select, textarea { font-family: inherit; }
    ::placeholder { color: var(--fg-muted); opacity: 1; }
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
    .theme-icon-btn .icon-sun { display: none; }
    [data-theme="dark"] .theme-icon-btn .icon-moon { display: none; }
    [data-theme="dark"] .theme-icon-btn .icon-sun { display: block; }
    .studio-help-btn {
      height: 34px;
      padding: 0 13px;
      border-radius: 9px;
      background: rgba(255,255,255,0.14);
      border: 1px solid rgba(255,255,255,0.26);
      color: #fff;
      font-size: 12.5px;
      font-weight: 650;
      cursor: pointer;
    }
    .studio-help-btn:hover { background: rgba(255,255,255,0.26); }
    .help-intro-strip {
      margin: 0 0 16px 0;
      border: 1px solid var(--border);
      border-radius: 11px;
      background: var(--accent-soft);
      color: var(--fg);
      font-size: 13px;
    }
    .help-intro-strip > summary {
      padding: 10px 15px;
      font-weight: 650;
      cursor: pointer;
      list-style: none;
      display: flex;
      align-items: center;
      gap: 7px;
    }
    .help-intro-strip > summary::-webkit-details-marker { display: none; }
    .help-intro-strip .acc-chev { display: inline-block; transition: transform 0.15s ease; }
    .help-intro-strip[open] > summary .acc-chev { transform: rotate(90deg); }
    .help-intro-body { padding: 0 15px 12px 15px; color: var(--fg-muted); line-height: 1.5; }
    #studioHelpBackdrop {
      position: fixed;
      inset: 0;
      background: rgba(15,23,42,0.44);
      z-index: 9960;
      display: none;
      justify-content: flex-end;
    }
    #studioHelpBackdrop.is-open { display: flex; }
    .studio-help-drawer {
      width: min(460px, 100vw);
      height: 100%;
      background: var(--surface);
      color: var(--fg);
      border-left: 1px solid var(--border);
      box-shadow: -12px 0 36px rgba(15,23,42,0.24);
      display: flex;
      flex-direction: column;
      overflow: hidden;
    }
    .studio-help-hdr {
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 14px 18px;
      border-bottom: 1px solid var(--border);
    }
    .studio-help-hdr h3 { margin: 0; font-size: 16px; }
    .studio-help-body {
      flex: 1 1 auto;
      overflow-y: auto;
      padding: 14px 18px 28px 18px;
      display: flex;
      flex-direction: column;
      gap: 14px;
    }
    .studio-help-sec {
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 12px 14px;
      background: var(--surface-alt);
    }
    .studio-help-sec h4 { margin: 0 0 6px 0; font-size: 13.5px; }
    .studio-help-sec p { margin: 0 0 8px 0; font-size: 12.5px; color: var(--fg-muted); }
    .studio-help-sec ul { margin: 0; padding-left: 18px; font-size: 12.5px; display: grid; gap: 5px; }
    @media print { .studio-help-btn, .help-intro-strip, #studioHelpBackdrop { display: none !important; } }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: "Segoe UI", Inter, -apple-system, BlinkMacSystemFont, Roboto, sans-serif;
      background: var(--bg);
      color: var(--fg);
      font-size: 14px;
      line-height: 1.55;
    }
    .hero {
      background: linear-gradient(135deg, #072854 0%, #0b63ce 100%);
      color: #fff;
      padding: 26px 32px 0 32px;
    }
    .hero-inner {
      max-width: 1120px;
      margin: 0 auto;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 16px;
    }
    .hero h1 { margin: 0; font-size: 22px; font-weight: 700; letter-spacing: -0.015em; }
    .hero p { margin: 4px 0 0 0; opacity: 0.9; font-size: 13.5px; }
    .mode-tabs {
      max-width: 1120px;
      margin: 20px auto 0 auto;
      display: flex;
      gap: 8px;
    }
    .mode-tab {
      border: none;
      background: rgba(255,255,255,0.14);
      color: #fff;
      padding: 11px 20px;
      border-radius: 11px 11px 0 0;
      font-size: 13.5px;
      font-weight: 600;
      cursor: pointer;
    }
    .mode-tab:hover { background: rgba(255,255,255,0.24); }
    .mode-tab.active { background: var(--bg); color: var(--fg); }

    .wrap { max-width: 1120px; margin: 0 auto; padding: 26px 32px 64px 32px; }
    .pane { display: none; }
    .pane.active { display: block; }

    .step-card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 22px 24px;
      margin-bottom: 18px;
      box-shadow: var(--shadow);
    }
    .step-hdr {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      margin-bottom: 12px;
    }
    .step-title {
      display: flex;
      align-items: center;
      gap: 10px;
      font-size: 16px;
      font-weight: 700;
      margin: 0;
    }
    .step-num {
      width: 26px;
      height: 26px;
      border-radius: 50%;
      background: var(--accent-soft);
      color: var(--accent);
      display: inline-flex;
      align-items: center;
      justify-content: center;
      font-size: 13px;
      font-weight: 750;
    }
    .btn {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      border: 1px solid transparent;
      border-radius: 9px;
      padding: 10px 18px;
      font-size: 13.5px;
      font-weight: 650;
      cursor: pointer;
      text-decoration: none;
    }
    .btn-primary { background: var(--accent); color: var(--on-accent); }
    .btn-primary:hover { background: var(--accent-hover); }
    .btn-secondary { background: var(--surface-alt); color: var(--fg); border-color: var(--border); }
    .btn-secondary:hover { border-color: var(--accent); color: var(--accent); }
    .btn-success { background: var(--ok); color: var(--on-ok); }
    .btn:disabled { opacity: 0.55; cursor: not-allowed; pointer-events: none; }
    .step-card { transition: opacity 0.18s ease, border-color 0.18s ease; }
    .step-card.is-locked { opacity: 0.52; pointer-events: none; user-select: none; }
    .step-num.done { background: var(--ok); color: var(--on-ok); }

    .status-pill {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 5px 12px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 650;
      background: var(--surface-alt);
      color: var(--fg-muted);
    }
    .status-pill.connected { background: var(--ok-bg); color: var(--ok); }
    .status-pill.connecting { background: var(--warn-bg); color: var(--warn); }
    .status-pill.failed { background: var(--bad-bg); color: var(--bad); }

    @keyframes spin { to { transform: rotate(360deg); } }
    .spin {
      width: 14px;
      height: 14px;
      border: 2px solid currentColor;
      border-right-color: transparent;
      border-radius: 50%;
      display: inline-block;
      animation: spin 0.7s linear infinite;
      flex-shrink: 0;
    }

    .inline-banner {
      margin-top: 12px;
      padding: 11px 14px;
      border-radius: 10px;
      font-size: 13px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      flex-wrap: wrap;
      border: 1px solid var(--border);
    }
    .inline-banner.info { background: var(--accent-soft); border-color: #bfdbfe; color: #1e40af; }
    [data-theme="dark"] .inline-banner.info { border-color: #1e3a8a; color: var(--fg); }
    .inline-banner.ok { background: var(--ok-bg); border-color: #bbf7d0; color: var(--ok); }
    .inline-banner.warn { background: #fffbeb; border-color: #fcd34d; color: #92400e; }
    [data-theme="dark"] .inline-banner.warn { background: rgba(245,158,11,0.14); border-color: rgba(245,158,11,0.4); color: #fcd34d; }
    .inline-banner.err { background: var(--bad-bg); border-color: #fecaca; color: var(--bad); }
    [data-theme="dark"] .inline-banner.err { border-color: #7f1d1d; }

    .ws-list {
      max-height: 240px;
      overflow-y: auto;
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 8px;
      background: var(--surface-alt);
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
      gap: 6px;
    }
    .ws-item {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      background: var(--surface);
      padding: 7px 10px;
      border-radius: 8px;
      border: 1px solid var(--border);
      font-size: 12.5px;
    }
    .sku-tag {
      font-size: 10.5px;
      font-weight: 650;
      padding: 1px 7px;
      border-radius: 999px;
      background: var(--surface-alt);
      color: var(--fg-muted);
    }
    input[type="text"], input[type="search"], textarea {
      width: 100%;
      padding: 9px 12px;
      border: 1px solid var(--border);
      border-radius: 8px;
      background: var(--surface);
      color: var(--fg);
      font-size: 13px;
      font-family: inherit;
    }
    .log-box {
      background: var(--code-bg);
      color: var(--code-fg);
      border: 1px solid var(--code-border);
      font-family: "Cascadia Code", Consolas, monospace;
      font-size: 12px;
      padding: 14px;
      border-radius: 10px;
      max-height: 220px;
      overflow-y: auto;
      overflow-x: hidden;
      white-space: pre-wrap;
      overflow-wrap: anywhere;
      margin-top: 14px;
    }
    .scan-prog-card {
      background: var(--surface-alt);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 14px 16px;
      margin-bottom: 14px;
    }
    .scan-prog-hdr {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      flex-wrap: wrap;
      margin-bottom: 9px;
    }
    .scan-prog-pct {
      display: inline-block;
      background: var(--accent-soft);
      color: var(--accent);
      font-weight: 750;
      font-size: 12.5px;
      padding: 2px 9px;
      border-radius: 999px;
      font-variant-numeric: tabular-nums;
    }
    .scan-prog-time {
      font-size: 12px;
      color: var(--fg-muted);
      font-variant-numeric: tabular-nums;
    }
    .scan-prog-track {
      height: 10px;
      background: var(--border);
      border-radius: 999px;
      overflow: hidden;
      margin-bottom: 9px;
    }
    .scan-prog-fill {
      height: 100%;
      width: 1%;
      background: linear-gradient(90deg, #0b63ce, #2563eb, #38bdf8);
      border-radius: 999px;
      transition: width 0.4s cubic-bezier(0.22, 1, 0.36, 1);
      position: relative;
      overflow: hidden;
    }
    .scan-prog-fill::after {
      content: "";
      position: absolute;
      inset: 0;
      background: linear-gradient(90deg, transparent, rgba(255,255,255,0.35), transparent);
      animation: progShimmer 1.5s linear infinite;
    }
    @keyframes progShimmer {
      0% { transform: translateX(-100%); }
      100% { transform: translateX(100%); }
    }
    .scan-prog-sub {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      flex-wrap: wrap;
      font-size: 12px;
      color: var(--fg-muted);
      margin-bottom: 10px;
    }
    .scan-prog-item {
      max-width: 460px;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
      font-variant-numeric: tabular-nums;
    }
    .scan-stage-strip {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
    }
    .scan-stage-pill {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      padding: 3px 9px;
      border-radius: 999px;
      font-size: 11.5px;
      font-weight: 600;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--fg-muted);
      font-variant-numeric: tabular-nums;
    }
    .scan-stage-pill.active {
      background: var(--accent-soft);
      color: var(--accent);
      border-color: var(--accent);
      font-weight: 700;
    }
    .scan-stage-pill.done {
      background: rgba(22, 163, 74, 0.12);
      color: #15803d;
      border-color: rgba(22, 163, 74, 0.32);
    }
    [data-theme="dark"] .scan-stage-pill.done {
      color: #4ade80;
    }
    details.subtle {
      margin-top: 12px;
      font-size: 12.5px;
      color: var(--fg-muted);
    }
    details.subtle > summary { cursor: pointer; font-weight: 600; color: var(--accent); }
    pre.cfg {
      background: var(--code-bg);
      color: var(--code-fg);
      border: 1px solid var(--code-border);
      padding: 14px;
      border-radius: 10px;
      overflow-x: hidden;
      white-space: pre-wrap;
      overflow-wrap: anywhere;
      font-size: 12px;
      margin: 8px 0 12px 0;
    }
    .mcp-readiness-strip {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      flex-wrap: wrap;
      padding: 11px 14px;
      background: var(--surface-alt);
      border: 1px solid var(--border);
      border-radius: 10px;
      margin-bottom: 16px;
    }
    .mcp-client-tabs {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      margin-bottom: 10px;
    }
    .mcp-client-tab {
      border: 1px solid var(--border);
      background: var(--surface-alt);
      color: var(--fg);
      border-radius: 8px;
      padding: 7px 12px;
      font-size: 12.5px;
      font-weight: 650;
      cursor: pointer;
    }
    .mcp-client-tab:hover {
      border-color: var(--accent);
      color: var(--accent);
    }
    .mcp-client-tab.active {
      background: var(--accent);
      border-color: var(--accent);
      color: var(--on-accent);
    }
    .mcp-target-row {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      flex-wrap: wrap;
      font-size: 12px;
      color: var(--fg-muted);
      margin-bottom: 6px;
    }
    .mcp-prompts-grid {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(290px, 1fr));
      gap: 10px;
      margin-top: 10px;
    }
    .mcp-prompt-card {
      background: var(--surface-alt);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 12px 14px;
      display: flex;
      flex-direction: column;
      gap: 8px;
    }
    .mcp-prompt-card h4 {
      margin: 0;
      font-size: 13px;
      font-weight: 700;
      color: var(--fg);
    }
    .mcp-prompt-card p {
      margin: 0;
      font-size: 12px;
      color: var(--fg-muted);
      line-height: 1.45;
      flex: 1 1 auto;
    }
    .mcp-slash-row {
      display: flex;
      flex-wrap: wrap;
      gap: 7px;
      margin: 8px 0 12px 0;
    }
    .mcp-slash-chip {
      display: inline-flex;
      align-items: center;
      padding: 4px 10px;
      border-radius: 999px;
      background: var(--accent-soft);
      color: var(--accent);
      font-family: "Cascadia Code", Consolas, monospace;
      font-size: 12px;
      font-weight: 650;
      border: 1px solid var(--border);
    }
    .mcp-subsec {
      margin-top: 20px;
      padding-top: 16px;
      border-top: 1px solid var(--border);
    }
    .mcp-subsec h3 {
      margin: 0 0 4px 0;
      font-size: 14.5px;
      font-weight: 700;
    }
    .btn-copied {
      background: var(--ok-bg) !important;
      color: var(--ok) !important;
      border-color: var(--ok) !important;
    }
  </style>
  <script>
    (function() {
      try {
        var saved = localStorage.getItem("pbidoc-v1-theme");
        if (saved) document.documentElement.setAttribute("data-theme", saved);
      } catch (e) {}
    })();
  </script>
</head>
<body>
<header class="hero">
  <div class="hero-inner">
    <div>
      <h1>Power BI Documentation &amp; Live Lineage</h1>
      <p>1. Scan Workspaces or Local Files &bull; 2. Explore Interactive Portal &bull; 3. Ask AI (Copilot / Claude MCP)</p>
    </div>
    <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
      <div style="display:inline-flex;background:rgba(255,255,255,0.12);padding:4px;border-radius:11px;border:1px solid rgba(255,255,255,0.24);gap:4px;align-items:center">
        <span style="padding:7px 13px;border-radius:8px;background:#fff;color:#072854;font-weight:700;font-size:12.5px">1. Scanner &amp; Setup</span>
        <a href="/portal/index.html" id="topOpenPortalBtn" title="Scan at least one workspace or import a local file first" style="padding:7px 13px;border-radius:8px;color:rgba(255,255,255,0.5);text-decoration:none;font-weight:650;font-size:12.5px;pointer-events:none;cursor:default">2. Documentation Portal (scan first)</a>
      </div>
      <button type="button" class="studio-help-btn" id="btnStudioHelp" onclick="openStudioHelp(this)" aria-label="Open Help">Help</button>
      <button type="button" class="theme-icon-btn" onclick="toggleStudioTheme()" title="Toggle Light / Dark theme" aria-label="Toggle Light / Dark theme">
        <svg class="icon-moon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>
        <svg class="icon-sun" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="5"/><line x1="12" y1="1" x2="12" y2="3"/><line x1="12" y1="21" x2="12" y2="23"/><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"/><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"/><line x1="1" y1="12" x2="3" y2="12"/><line x1="21" y1="12" x2="23" y2="12"/><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"/><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"/></svg>
      </button>
    </div>
  </div>
  <nav class="mode-tabs">
    <button type="button" class="mode-tab active" data-pane="pane-service">1. Power BI Service (Workspaces &amp; Catalog)</button>
    <button type="button" class="mode-tab" data-pane="pane-local">2. Local Power BI Files (.pbix, .pbip, .xlsx)</button>
    <button type="button" class="mode-tab" data-pane="pane-mcp">3. Ask AI (Copilot / Claude MCP)</button>
  </nav>
</header>

<main class="wrap">
  <div id="legacyUpgradeBanner" class="inline-banner warn" style="display:none;margin-bottom:16px"></div>

  <!-- MODE 1: POWER BI SERVICE -->
  <section class="pane active" id="pane-service">
    {{STUDIO_INTRO_STRIP}}
    <div class="step-card" id="stepCard1">
      <div class="step-hdr">
        <h2 class="step-title"><span class="step-num" id="stepNum1">1</span> Sign in to Power BI</h2>
        <span class="status-pill" id="authStatusPill">Not connected</span>
      </div>

      <div id="authDisconnectedWrap">
        <p style="margin:0 0 14px 0;color:var(--fg-muted);font-size:13px">
          Sign in with your Microsoft work account in your default browser. Read-only access. The access token stays in memory and is not written to disk.
        </p>
        <div style="display:flex;flex-wrap:wrap;gap:10px;align-items:center">
          <button type="button" class="btn btn-primary" id="btnAuthOauth" onclick="connectAuth('oauth')">Sign in with Microsoft</button>
        </div>

        <details class="subtle" id="altAuthDetails">
          <summary>Corporate tenant restricts standard OAuth apps? Alternative sign-in options</summary>
          <div style="margin-top:10px;padding:12px;background:var(--surface-alt);border-radius:10px;display:grid;gap:8px">
            <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center">
              <button type="button" class="btn btn-secondary" id="btnAuthBrowser" onclick="connectAuth('browser')">Sign in via Power BI Web Window (Edge/Chrome)</button>
              <button type="button" class="btn btn-secondary" id="btnAuthAz" onclick="connectAuth('az')">Use Azure CLI (az login)</button>
            </div>
            <div style="font-size:12px;color:var(--fg-muted)">
              <b>Power BI Web Window note:</b> This option keeps a local browser profile in <code>%LOCALAPPDATA%\PbiDocGenerator\browser_profile</code>, so your Microsoft session can remain on this computer.
            </div>
          </div>
        </details>
      </div>

      <div id="authConnectedWrap" style="display:none;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding:10px 14px;background:var(--surface-alt);border:1px solid var(--border);border-radius:10px">
        <span style="font-size:13px">Signed in as <b id="authPrincipalLabel">Microsoft account</b></span>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button type="button" class="btn btn-secondary" style="padding:6px 12px;font-size:12px" onclick="connectAuth('oauth')">Switch Account</button>
          <button type="button" class="btn btn-secondary" style="padding:6px 12px;font-size:12px" onclick="signOutAuth()">Sign Out</button>
        </div>
      </div>

      <div id="authBanner" class="inline-banner info" style="display:none"></div>
    </div>

    <div class="step-card is-locked" id="stepCard2">
      <div class="step-hdr">
        <h2 class="step-title"><span class="step-num" id="stepNum2">2</span> Choose Workspaces to Document</h2>
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
          <span class="status-pill" id="wsSelectedPill" style="display:none">0 selected</span>
          <button type="button" class="btn btn-secondary" id="btnRefreshWs" style="padding:5px 10px;font-size:12px" onclick="loadWorkspaces(true)" disabled>Refresh</button>
          <button type="button" class="btn btn-secondary" id="btnWsAll" style="padding:5px 10px;font-size:12px" onclick="toggleAllWs(true)" disabled>Select All</button>
          <button type="button" class="btn btn-secondary" id="btnWsClear" style="padding:5px 10px;font-size:12px" onclick="toggleAllWs(false)" disabled>Clear</button>
        </div>
      </div>
      <p style="margin:0 0 10px 0;color:var(--fg-muted);font-size:12.5px">
        <b>Workspace permission required:</b> You need at least <b>Contributor</b> (or Member / Admin) access in a workspace to extract full semantic model definitions (tables, DAX &amp; Power Query). Workspaces where you only have <b>Viewer</b> access return basic inventory only.
      </p>
      <input type="search" id="wsFilter" placeholder="Filter workspaces by name (e.g. Finance, Sales, PROD)..." oninput="filterWs()" style="margin-bottom:10px" disabled>
      <div class="ws-list" id="wsList">
        <div style="color:var(--fg-muted);padding:8px;font-size:12.5px">Complete Step 1 above to load your visible Power BI workspaces.</div>
      </div>
    </div>

    <div class="step-card is-locked" id="stepCard3">
      <div class="step-hdr">
        <h2 class="step-title"><span class="step-num" id="stepNum3">3</span> Generate Documentation Portal</h2>
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
          <span class="status-pill" id="activeCatalogPill">Catalog: Empty</span>
          <button type="button" class="btn btn-secondary" id="btnResetCatalog" style="padding:5px 11px;font-size:12px;display:none" onclick="resetCatalogFresh()" title="Wipe local catalog cache and start completely empty">Reset Catalog (Start Fresh)</button>
        </div>
      </div>
      <p style="margin:0 0 12px 0;color:var(--fg-muted);font-size:13px">
        <b>Full Blueprint included by default:</b> Semantic Models (TMDL), Star-Schema diagrams, auto-formatted DAX, Slide-Over Report X-Ray wireframes, Dataflow Gen1/Gen2 pipelines &amp; Live Lineage.
      </p>

      <details class="subtle" id="advScanDetails" style="margin-top:0;margin-bottom:16px">
        <summary>Advanced scan &amp; privacy options (cross-workspace lineage, permissions, anonymization)</summary>
        <div style="display:grid;gap:10px;margin-top:10px;padding:12px 14px;background:var(--surface-alt);border:1px solid var(--border);border-radius:10px;font-size:13px;color:var(--fg)">
          <div id="existingCatalogModeWrap" style="display:none;padding-bottom:10px;border-bottom:1px solid var(--border)">
            <div style="font-weight:700;font-size:12.5px;margin-bottom:6px">Existing catalog update mode:</div>
            <div style="display:flex;flex-wrap:wrap;gap:14px">
              <label style="display:inline-flex;align-items:center;gap:6px;cursor:pointer">
                <input type="radio" name="scanCatalogMode" id="radScanIncremental" value="incremental" checked>
                <span><b>Incremental update (Recommended)</b> - keep cached models &amp; scan new/unscanned</span>
              </label>
              <label style="display:inline-flex;align-items:center;gap:6px;cursor:pointer">
                <input type="radio" name="scanCatalogMode" id="radScanClean" value="clean">
                <span><b>Replace catalog</b> - clear previous scan before running</span>
              </label>
            </div>
          </div>
          <label style="display:flex;align-items:flex-start;gap:9px;cursor:pointer">
            <input type="checkbox" id="chkReports" checked style="margin-top:3px">
            <span><b>Include report visual layouts &amp; report-level DAX</b> <span style="color:var(--fg-muted)">- enables the Slide-Over Report X-Ray Inspector, broken visual field detection, and Used vs. Unused DAX measure tracking.</span></span>
          </label>
          <label style="display:flex;align-items:flex-start;gap:9px;cursor:pointer">
            <input type="checkbox" id="chkDataflows" checked style="margin-top:3px">
            <span><b>Include Dataflow Gen1 &amp; Fabric Dataflow Gen2 M scripts + Native SQL</b> <span style="color:var(--fg-muted)">- parses Power Query transformation pipelines, formatted Native SQL queries, OneLake destinations, and multi-hop Dataflow chains.</span></span>
          </label>
          <label style="display:flex;align-items:flex-start;gap:9px;cursor:pointer">
            <input type="checkbox" id="chkFollowOutside" style="margin-top:3px">
            <span><b>Follow linked models &amp; upstream dataflows outside selected workspaces</b> <span style="color:var(--fg-muted)">- resolves cross-workspace shared semantic models and upstream L2+ staging dataflows in other workspaces where you have access.</span></span>
          </label>
          <label style="display:flex;align-items:flex-start;gap:9px;cursor:pointer">
            <input type="checkbox" id="chkAccess" style="margin-top:3px">
            <span><b>Include user permissions</b> <span style="color:var(--fg-muted)">- also fetches who has Admin/Member/Viewer access on each workspace &amp; dataset (slower on large tenants).</span></span>
          </label>
          <label style="display:flex;align-items:flex-start;gap:9px;cursor:pointer">
            <input type="checkbox" id="chkProExportFallback" style="margin-top:3px">
            <span><b>Enable Pro-workspace .pbix export fallback (when Fabric API is blocked)</b> <span style="color:var(--fg-muted)">- opt-in fallback for shared Power BI Pro workspaces where Fabric TMDL API is unavailable; temporarily exports a bound .pbix and deletes it immediately after parsing.</span></span>
          </label>
          <label style="display:flex;align-items:flex-start;gap:9px;cursor:pointer">
            <input type="checkbox" id="chkModelSize" style="margin-top:3px">
            <span><b>Include model size</b> <span style="color:var(--fg-muted)">- runs 2 read-only metadata queries per model against Power BI Service capacity to measure table and column memory footprint (off by default).</span></span>
          </label>
          <label style="display:flex;align-items:flex-start;gap:9px;cursor:pointer">
            <input type="checkbox" id="chkAnon" style="margin-top:3px">
            <span><b>Anonymize personal names, emails &amp; report filter literals</b> <span style="color:var(--fg-muted)">- scrubs owner names, user emails, slicer selections, and filter values when sharing externally.</span></span>
          </label>
        </div>
      </details>

      <div id="scanProgressCard" class="scan-prog-card" style="display:none">
        <div class="scan-prog-hdr">
          <span style="display:flex;align-items:center;gap:9px;font-size:13px;font-weight:700;color:var(--fg)">
            <span class="spin"></span>
            <span id="spPhaseTitle">Stage 1: Discovering workspace inventory...</span>
          </span>
          <span style="display:flex;align-items:center;gap:9px">
            <span id="spPctBadge" class="scan-prog-pct">1%</span>
            <span id="spTiming" class="scan-prog-time">Elapsed 00:00</span>
          </span>
        </div>
        <div class="scan-prog-track"><div id="spBarFill" class="scan-prog-fill" style="width:1%"></div></div>
        <div class="scan-prog-sub">
          <span id="spCurrentItem" class="scan-prog-item">Connecting to Power BI Service...</span>
          <span id="spTotalsChip" style="font-weight:600"></span>
        </div>
        <div id="spStageStrip" class="scan-stage-strip"></div>
      </div>

      <div id="scanBanner" class="inline-banner info" style="display:none;margin-top:0;margin-bottom:14px"></div>

      <div style="display:flex;flex-wrap:wrap;gap:10px">
        <button type="button" class="btn btn-primary" id="btnScanBuild" onclick="runScanAndBuild()" disabled>Sign in &amp; select workspaces above to scan</button>
        <button type="button" class="btn btn-secondary" id="btnRebuildOnly" style="display:none" onclick="rebuildPortalOnly()">Rebuild HTML Portal from Local Cache</button>
        <a class="btn btn-success" id="btnOpenPortalStep3" style="display:none" href="/portal/index.html">Open Documentation Portal &rarr;</a>
      </div>

      <div id="portalExportHint" style="margin-top:12px;padding-top:10px;border-top:1px dashed var(--border);font-size:12.5px;color:var(--fg-muted);display:none">
        <b>PDF, Standalone HTML, SharePoint Online &amp; Data Dictionary:</b> open the Documentation Portal and click <b>Export / Publish</b> in the top bar (available for the <b>entire catalog</b> or any <b>individual semantic model</b>).
      </div>

      <div class="log-box" id="logBox">Ready. Catalog folder: {{CATALOG_DIR}}</div>
    </div>
  </section>

  <!-- MODE 2: LOCAL POWER BI FILES -->
  <section class="pane" id="pane-local">
    <div class="step-card">
      <h2 class="step-title" style="margin-bottom:8px">Document Local Power BI Files &amp; Projects</h2>
      <p style="margin:0 0 14px 0;color:var(--fg-muted);font-size:13px">
        Select local Power BI files directly from your computer (works 100% offline, no Power BI Service sign-in needed): Power BI Desktop files (<code>.pbix</code>), Power BI Project folders (<code>.pbip</code> / <code>.SemanticModel</code>), Fabric Git workspace folders (<code>.Notebook</code>, <code>.Lakehouse</code>, <code>.Warehouse</code>), or Excel PowerPivot workbooks (<code>.xlsx</code>).
      </p>

      <input type="file" id="nativeFilePicker" accept=".pbix,.pbip,.xlsx,.bim" multiple style="display:none" onchange="handleNativeFiles(this.files)">
      <input type="file" id="nativeFolderPicker" webkitdirectory directory multiple style="display:none" onchange="handleNativeFolder(this.files)">

      <div id="localDropZone" style="border:2px dashed var(--border);border-radius:12px;padding:22px 20px;background:var(--surface-alt);text-align:center;margin-bottom:14px;transition:border-color 0.15s,background 0.15s">
        <div style="font-weight:700;font-size:14.5px;margin-bottom:6px">Choose or drag &amp; drop your Power BI file(s) here</div>
        <div style="font-size:12.5px;color:var(--fg-muted);margin-bottom:14px">Supports <code>.pbix</code>, <code>.pbip</code> (automatically loads its companion <code>.SemanticModel</code>), and Excel PowerPivot <code>.xlsx</code></div>
        <div style="display:flex;justify-content:center;gap:10px;flex-wrap:wrap">
          <button type="button" class="btn btn-primary" id="btnPickFile" onclick="document.getElementById('nativeFilePicker').click()">Select Power BI File (.pbix, .pbip, .xlsx)...</button>
          <a class="btn btn-success" id="btnOpenPortalLocal" style="display:none" href="/portal/index.html">Open Documentation Portal &rarr;</a>
        </div>
      </div>

      <div id="localBanner" class="inline-banner info" style="display:none;margin-bottom:12px"></div>

      <details class="subtle">
        <summary>Advanced: select a .SemanticModel or Fabric Git folder (.Notebook, .Lakehouse, .Warehouse), or paste a path</summary>
        <div style="display:flex;gap:8px;margin-top:10px;flex-wrap:wrap">
          <input type="text" id="localPathInput" style="flex:1;min-width:260px" placeholder="e.g. C:\Reports\Sales.pbip, C:\Projects\Sales.SemanticModel, or a Fabric Git workspace folder" oninput="document.getElementById('btnImportLocal').disabled=!this.value.trim()">
          <button type="button" class="btn btn-primary" id="btnImportLocal" onclick="importLocalPath()" disabled>Generate from Path</button>
          <button type="button" class="btn btn-secondary" id="btnPickFolder" onclick="document.getElementById('nativeFolderPicker').click()">Browse .SemanticModel / Fabric Folder...</button>
        </div>
      </details>

      <div class="log-box" id="localLogBox">Ready. Click 'Select Power BI File (.pbix, .pbip, .xlsx)...' or drop a file above.</div>
    </div>
  </section>

  <!-- MODE 3: MCP SERVER -->
  <section class="pane" id="pane-mcp">
    <div class="step-card">
      <div class="step-hdr" style="margin-bottom:8px">
        <h2 class="step-title">Ask AI Assistants via Model Context Protocol (MCP)</h2>
        <span class="status-pill">14 Tools &bull; 4 Prompts &bull; Read-Only</span>
      </div>
      <p style="margin:0 0 14px 0;color:var(--fg-muted);font-size:13px">
        Connect VS Code Copilot, Claude Desktop, Cursor, Claude Code CLI, or Antigravity directly to your local Power BI &amp; Fabric catalog for instant breaking-change blast radius, unused-field <code>.csx</code> scripts, DEV vs. PROD diffs, and KPI-to-SQL lineage (with automatic secret masking).
      </p>

      <div class="mcp-readiness-strip">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
          <span class="status-pill connecting" id="mcpReadinessPill">Scan a workspace or drop a .pbix first</span>
          <span id="mcpEmptyActions" style="display:inline-flex;gap:6px;flex-wrap:wrap">
            <button type="button" class="btn btn-secondary" style="padding:5px 10px;font-size:12px" onclick="switchStudioPane('pane-service')">1. Power BI Service</button>
            <button type="button" class="btn btn-secondary" style="padding:5px 10px;font-size:12px" onclick="switchStudioPane('pane-local')">2. Drop Local File</button>
          </span>
        </div>
        <button type="button" class="btn btn-primary" id="btnMcpSelfTest" style="padding:7px 14px;font-size:12.5px" onclick="runMcpSelfTest()">Run MCP Self-Test</button>
      </div>
      <div id="mcpSelfTestBanner" class="inline-banner info" style="display:none;margin-top:0;margin-bottom:14px"></div>

      <div>
        <div class="mcp-client-tabs" role="tablist" aria-label="Choose MCP client">
          <button type="button" class="mcp-client-tab active" data-mcp-client="vscode">VS Code Copilot</button>
          <button type="button" class="mcp-client-tab" data-mcp-client="claude">Claude Desktop</button>
          <button type="button" class="mcp-client-tab" data-mcp-client="cursor">Cursor</button>
          <button type="button" class="mcp-client-tab" data-mcp-client="claude_code">Claude Code CLI</button>
          <button type="button" class="mcp-client-tab" data-mcp-client="antigravity">Antigravity</button>
        </div>
        <div class="mcp-target-row">
          <span>Target file: <code id="mcpTargetPath">.vscode/mcp.json</code></span>
          <span id="mcpClientHint">Global CLI install: <code>pip install pbi-doc-generator</code></span>
        </div>
        <pre class="cfg" id="mcpConfigBlock">{{MCP_JSON}}</pre>
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
          <button type="button" class="btn btn-secondary" id="btnCopyMcpCfg" onclick="copyMcpConfig()">Copy Configuration</button>
        </div>
      </div>

      <div class="mcp-subsec">
        <h3>Try Asking Your AI (Click to Copy)</h3>
        <p style="margin:0 0 8px 0;font-size:12.5px;color:var(--fg-muted)">Paste any prompt below into Copilot, Claude, Cursor, or Antigravity once connected:</p>
        <div class="mcp-prompts-grid">
          <div class="mcp-prompt-card">
            <h4>1. Breaking-Change Blast Radius</h4>
            <p data-prompt-text="1">If we rename or drop a column in upstream SQL or a Dataflow, trace every affected table, DAX measure, and Power BI report visual across the catalog.</p>
            <div><button type="button" class="btn btn-secondary" style="padding:5px 11px;font-size:12px" onclick="copyPromptCard(this)">Copy Prompt</button></div>
          </div>
          <div class="mcp-prompt-card">
            <h4>2. Unused Bloat Audit + .csx Cleanup</h4>
            <p data-prompt-text="1">Find all unused columns and DAX measures in our flagship semantic model and generate a safe hide-first Tabular Editor (.csx) cleanup script.</p>
            <div><button type="button" class="btn btn-secondary" style="padding:5px 11px;font-size:12px" onclick="copyPromptCard(this)">Copy Prompt</button></div>
          </div>
          <div class="mcp-prompt-card">
            <h4>3. Pre-Release DEV vs. PROD Diff</h4>
            <p data-prompt-text="1">Compare the DEV and PROD versions of our semantic model, highlight breaking column or DAX changes, and list every PROD report visual that would break.</p>
            <div><button type="button" class="btn btn-secondary" style="padding:5px 11px;font-size:12px" onclick="copyPromptCard(this)">Copy Prompt</button></div>
          </div>
          <div class="mcp-prompt-card">
            <h4>4. Silent RLS-Bypass &amp; Hidden Filters</h4>
            <p data-prompt-text="1">Audit the catalog for silent RLS bypasses (workspace Admin, Member, or Contributor roles), hidden or locked hardcoded report filters, and stale bookmarks.</p>
            <div><button type="button" class="btn btn-secondary" style="padding:5px 11px;font-size:12px" onclick="copyPromptCard(this)">Copy Prompt</button></div>
          </div>
          <div class="mcp-prompt-card">
            <h4>5. End-to-End KPI Markdown Spec</h4>
            <p data-prompt-text="1">Generate an audit-ready Markdown lineage specification for our top KPI tracing every DAX measure, Power Query step, Dataflow, Fabric Notebook, and SQL source.</p>
            <div><button type="button" class="btn btn-secondary" style="padding:5px 11px;font-size:12px" onclick="copyPromptCard(this)">Copy Prompt</button></div>
          </div>
        </div>
      </div>

      <div class="mcp-subsec">
        <h3>Built-in MCP Slash Prompts &amp; Agent Playbook (SKILL.md)</h3>
        <p style="margin:0 0 6px 0;font-size:12.5px;color:var(--fg-muted)">Invoke these 4 structured MCP workflows directly in supported clients, or drop <code>SKILL.md</code> into your repo for agentic tool routing:</p>
        <div class="mcp-slash-row">
          <span class="mcp-slash-chip">/audit-semantic-model</span>
          <span class="mcp-slash-chip">/trace-breaking-change</span>
          <span class="mcp-slash-chip">/find-unused-bloat</span>
          <span class="mcp-slash-chip">/explain-dax-chain</span>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
          <button type="button" class="btn btn-secondary" id="btnCopySkillMd" onclick="copySkillMd()">Copy SKILL.md</button>
          <a class="btn btn-secondary" href="/api/skill-md?download=1" download="SKILL.md">Download SKILL.md</a>
        </div>
      </div>
    </div>
    <script type="application/json" id="mcpClientsData">{{MCP_CLIENTS_JSON}}</script>
  </section>
</main>

<footer style="max-width:1120px;margin:24px auto 14px auto;padding:14px 24px;border-top:1px solid var(--border);display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px;font-size:12px;color:var(--fg-muted)">
  <span><a href="https://github.com/djrien-ai/pbi-doc-generator" target="_blank" rel="noopener" style="color:var(--accent);text-decoration:none;font-weight:600">PBI Doc Generator v1.2</a> &bull; 100% Local &amp; Read-Only (MIT Open Source)</span>
  <span>Created by <a href="https://www.linkedin.com/in/rienscheerlinck/" target="_blank" rel="noopener" style="color:var(--accent);text-decoration:none;font-weight:600">Rien Scheerlinck</a> (<a href="https://github.com/djrien-ai" target="_blank" rel="noopener" style="color:var(--accent);text-decoration:none">GitHub</a>) &bull; <a href="mailto:dj.rien@gmail.com?subject=Power%20BI%20Enterprise%20%26%20Architecture%20Inquiry" style="color:var(--accent);text-decoration:none;font-weight:600">Contact</a> &bull; <a href="https://ko-fi.com/rienscheerlinck" target="_blank" rel="noopener" style="color:var(--accent);text-decoration:none;font-weight:600">Support on Ko-fi</a></span>
</footer>

<script>{{HELP_DATA_JS}}</script>
<script>
var uiConnecting = false;
var wsLoadedOnce = false;
var wasBusy = false;
var latestAuthenticated = false;
var latestBusy = false;
var latestServerAuthSeq = 0;
var _authReqSeq = 0;
var _activeAuthPopup = null;
var _lastAuthWaitUrl = "";
var _lastLegacyBannerKey = "";

function toggleStudioTheme() {
  var cur = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", cur);
  try { localStorage.setItem("pbidoc-v1-theme", cur); } catch (e) {}
}

(function initStudioIntroStrip() {
  var det = document.getElementById("studioIntroStrip");
  if (!det) return;
  var k = det.getAttribute("data-intro-key") || "pbidoc-v13-intro-studio";
  try { if (localStorage.getItem(k) === "closed") det.open = false; } catch (e) {}
  det.addEventListener("toggle", function() {
    try { localStorage.setItem(k, det.open ? "open" : "closed"); } catch (e) {}
  });
})();

function openStudioHelp(triggerEl) {
  var hData = window.PBI_HELP_DATA;
  if (!hData) return;
  var retEl = triggerEl || document.activeElement;
  var viewObj = (hData.views && hData.views.studio) || { title: "Studio Help", summary: "", bullets: [], guide_links: [] };
  var bd = document.getElementById("studioHelpBackdrop");
  if (!bd) {
    bd = document.createElement("div");
    bd.id = "studioHelpBackdrop";
    document.body.appendChild(bd);
  }
  var bulletsHtml = (viewObj.bullets || []).map(function(b) { return "<li>" + escHtml(b) + "</li>"; }).join("");
  var gLinks = (viewObj.guide_links || []).map(function(gl) {
    return '<a class="btn btn-secondary" style="padding:5px 11px;font-size:12px" href="/guide.html#' + escHtml(gl.anchor) + '">' + escHtml(gl.label) + ' &rarr;</a>';
  });
  gLinks.push('<a class="btn btn-primary" style="padding:5px 11px;font-size:12px" href="/guide.html">Open full guide &rarr;</a>');

  var legHtml = "";
  if (hData.legends) {
    ["star_schema", "lineage", "xray"].forEach(function(lk) {
      var lg = hData.legends[lk];
      if (!lg) return;
      var items = (lg.items || []).map(function(it) { return "<li><b>" + escHtml(it.label) + ":</b> " + escHtml(it.desc) + "</li>"; }).join("");
      legHtml += '<div style="margin-bottom:8px"><div style="font-weight:700;font-size:12.5px;margin-bottom:4px">' + escHtml(lg.title) + '</div><ul style="list-style:none;padding:0;margin:0;display:grid;gap:4px;font-size:12px">' + items + '</ul></div>';
    });
  }
  var glossHtml = (hData.glossary || []).map(function(g) { return "<li><b>" + escHtml(g.term) + ":</b> " + escHtml(g.def) + "</li>"; }).join("");

  bd.innerHTML =
    '<div class="studio-help-drawer" role="dialog" aria-modal="true" aria-labelledby="studioHelpTitle">' +
      '<div class="studio-help-hdr"><h3 id="studioHelpTitle">Help: ' + escHtml(viewObj.title) + '</h3>' +
        '<button type="button" class="btn btn-secondary" style="padding:5px 11px;font-size:12px" id="studioHelpCloseBtn">&times; Close</button>' +
      '</div>' +
      '<div class="studio-help-body" id="studioHelpBody">' +
        '<section class="studio-help-sec"><h4>This view</h4><p>' + escHtml(viewObj.summary) + '</p><ul>' + bulletsHtml + '</ul>' +
          '<div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px">' + gLinks.join("") + '</div></section>' +
        '<section class="studio-help-sec"><h4>Legend</h4>' + legHtml + '</section>' +
        '<section class="studio-help-sec"><h4>Glossary</h4><ul style="list-style:none;padding:0;margin:0;display:grid;gap:5px;font-size:12px">' + glossHtml + '</ul></section>' +
      '</div>' +
    '</div>';

  function closeStHelp() {
    bd.classList.remove("is-open");
    document.removeEventListener("keydown", onStHelpKey, true);
    if (retEl && typeof retEl.focus === "function") { try { retEl.focus(); } catch (e) {} }
  }
  function onStHelpKey(ev) {
    if (!bd.classList.contains("is-open")) return;
    if (ev.key === "Escape") { ev.preventDefault(); closeStHelp(); return; }
    if (ev.key === "Tab") {
      var dr = bd.querySelector(".studio-help-drawer");
      if (!dr) return;
      var fcs = Array.from(dr.querySelectorAll("button:not([disabled]), a[href]")).filter(function(el) { return el.offsetParent !== null; });
      if (!fcs.length) return;
      if (ev.shiftKey) { if (document.activeElement === fcs[0] || !dr.contains(document.activeElement)) { ev.preventDefault(); fcs[fcs.length - 1].focus(); } }
      else { if (document.activeElement === fcs[fcs.length - 1] || !dr.contains(document.activeElement)) { ev.preventDefault(); fcs[0].focus(); } }
    }
  }
  bd.classList.add("is-open");
  document.addEventListener("keydown", onStHelpKey, true);
  var bodyEl = bd.querySelector("#studioHelpBody");
  if (bodyEl) bodyEl.scrollTop = 0;
  var cb = bd.querySelector("#studioHelpCloseBtn");
  if (cb) { try { cb.focus({ preventScroll: true }); } catch (e) { cb.focus(); } }
  bd.onclick = function(ev) {
    if (ev.target === bd || ev.target.closest("#studioHelpCloseBtn")) closeStHelp();
  };
}

function switchStudioPane(target) {
  document.querySelectorAll(".mode-tab").forEach(function(b) { b.classList.toggle("active", b.getAttribute("data-pane") === target); });
  document.querySelectorAll(".pane").forEach(function(p) { p.classList.toggle("active", p.id === target); });
}

document.querySelectorAll(".mode-tab").forEach(function(btn) {
  btn.addEventListener("click", function() {
    var target = btn.getAttribute("data-pane");
    switchStudioPane(target);
  });
});

function applyUrlHashPane() {
  var h = (window.location.hash || "").toLowerCase();
  if (h === "#mcp" || h === "#pane-mcp") {
    switchStudioPane("pane-mcp");
  } else if (h === "#local" || h === "#pane-local") {
    switchStudioPane("pane-local");
  }
}
applyUrlHashPane();
window.addEventListener("hashchange", applyUrlHashPane);

var _mcpClientsMap = {};
(function() {
  var dataEl = document.getElementById("mcpClientsData");
  if (dataEl) {
    try { _mcpClientsMap = JSON.parse(dataEl.textContent || "{}"); } catch (e) { _mcpClientsMap = {}; }
  }
  function selectMcpClient(key) {
    var cfg = _mcpClientsMap[key];
    if (!cfg) return;
    document.querySelectorAll(".mcp-client-tab").forEach(function(b) {
      b.classList.toggle("active", b.getAttribute("data-mcp-client") === key);
    });
    var pre = document.getElementById("mcpConfigBlock");
    if (pre) pre.textContent = cfg.snippet || "";
    var tp = document.getElementById("mcpTargetPath");
    if (tp) tp.textContent = cfg.target_path || "";
    var hint = document.getElementById("mcpClientHint");
    if (hint && cfg.hint_html) hint.innerHTML = cfg.hint_html;
  }
  document.querySelectorAll(".mcp-client-tab").forEach(function(btn) {
    btn.addEventListener("click", function() {
      selectMcpClient(btn.getAttribute("data-mcp-client"));
    });
  });
  if (_mcpClientsMap.vscode) selectMcpClient("vscode");
})();

function flashCopiedBtn(btn, originalText) {
  if (!btn) return;
  var prev = originalText || btn.textContent;
  btn.textContent = "Copied!";
  btn.classList.add("btn-copied");
  setTimeout(function() {
    btn.textContent = prev;
    btn.classList.remove("btn-copied");
  }, 1500);
}

async function copyMcpConfig() {
  var pre = document.getElementById("mcpConfigBlock");
  var btn = document.getElementById("btnCopyMcpCfg");
  if (!pre) return;
  try {
    await navigator.clipboard.writeText(pre.textContent || "");
    flashCopiedBtn(btn, "Copy Configuration");
  } catch (e) {}
}

async function copyPromptCard(btn) {
  var card = btn && btn.closest(".mcp-prompt-card");
  var p = card && card.querySelector("[data-prompt-text]");
  if (!p) return;
  try {
    await navigator.clipboard.writeText((p.textContent || "").trim());
    flashCopiedBtn(btn, "Copy Prompt");
  } catch (e) {}
}

async function copySkillMd() {
  var btn = document.getElementById("btnCopySkillMd");
  try {
    var resp = await fetch("/api/skill-md");
    if (!resp.ok) throw new Error("HTTP " + resp.status);
    var txt = await resp.text();
    await navigator.clipboard.writeText(txt);
    flashCopiedBtn(btn, "Copy SKILL.md");
  } catch (e) {
    setBanner("mcpSelfTestBanner", "err", "<span><b>Could not load SKILL.md:</b> " + escHtml(e) + "</span>");
  }
}

async function runMcpSelfTest() {
  var btn = document.getElementById("btnMcpSelfTest");
  if (btn) btn.disabled = true;
  setBanner("mcpSelfTestBanner", "info", "<span style='display:flex;align-items:center;gap:8px'><span class='spin'></span><span>Running in-process MCP JSON-RPC self-test (initialize, tools/list, prompts/list)...</span></span>");
  try {
    var res = await (await fetch("/api/mcp-selftest")).json();
    if (res && res.ok) {
      setBanner("mcpSelfTestBanner", "ok",
        "<span><b>MCP Self-Test Passed!</b> Protocol <code>" + escHtml(res.protocol_version) + "</code> &bull; <b>" +
        res.tools_count + "</b> tools &bull; <b>" + res.prompts_count + "</b> prompts &bull; <b>" +
        res.catalog_models + "</b> model(s) indexed.</span>"
      );
    } else {
      setBanner("mcpSelfTestBanner", "err", "<span><b>MCP Self-Test failed:</b> " + escHtml((res && res.error) || "Unknown error") + "</span>");
    }
  } catch (err) {
    setBanner("mcpSelfTestBanner", "err", "<span><b>MCP Self-Test error:</b> " + escHtml(err) + "</span>");
  } finally {
    if (btn) btn.disabled = false;
  }
}

function escHtml(s) {
  return String(s || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

function setBanner(id, kind, html) {
  var el = document.getElementById(id);
  if (!el) return;
  if (!html) { el.style.display = "none"; el.innerHTML = ""; return; }
  el.className = "inline-banner " + kind;
  el.style.display = "flex";
  el.innerHTML = html;
}

function setAuthButtonsDisabled(disabled) {
  ["btnAuthOauth", "btnAuthBrowser", "btnAuthAz", "btnRefreshWs"].forEach(function(id) {
    var b = document.getElementById(id);
    if (b) b.disabled = disabled;
  });
}

function appendLog(msg, boxId) {
  var box = document.getElementById(boxId || "logBox");
  box.textContent += "\n" + msg;
  box.scrollTop = box.scrollHeight;
}

async function apiPost(path, payload) {
  var res = await fetch(path, { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload || {}) });
  return await res.json();
}

function updateWsSelectionUi() {
  var allChks = Array.from(document.querySelectorAll("#wsList .ws-chk"));
  var checkedChks = allChks.filter(function(c) { return c.checked; });
  var total = allChks.length;
  var sel = checkedChks.length;

  var wsPill = document.getElementById("wsSelectedPill");
  if (wsPill) {
    if (latestAuthenticated && total > 0) {
      wsPill.style.display = "inline-flex";
      wsPill.textContent = sel + " of " + total + " selected";
      wsPill.className = sel > 0 ? "status-pill connected" : "status-pill";
    } else {
      wsPill.style.display = "none";
    }
  }

  var hasItems = latestAuthenticated && total > 0 && !latestBusy;
  ["btnWsAll", "btnWsClear", "wsFilter"].forEach(function(id) {
    var el = document.getElementById(id);
    if (el) el.disabled = !hasItems;
  });
  var refBtn = document.getElementById("btnRefreshWs");
  if (refBtn) refBtn.disabled = !latestAuthenticated || latestBusy;

  var scanBtn = document.getElementById("btnScanBuild");
  if (scanBtn) {
    if (latestBusy) {
      scanBtn.disabled = true;
      scanBtn.textContent = "Scanning workspaces...";
    } else if (!latestAuthenticated) {
      scanBtn.disabled = true;
      scanBtn.textContent = "Sign in & select workspaces above to scan";
    } else if (sel === 0) {
      scanBtn.disabled = true;
      scanBtn.textContent = total > 0 ? "Select at least 1 workspace in Step 2" : "No workspaces available to scan";
    } else {
      scanBtn.disabled = false;
      scanBtn.textContent = "Scan " + sel + " Selected Workspace" + (sel === 1 ? "" : "s") + " & Build Portal";
    }
  }
}

async function signOutAuth() {
  _authReqSeq++;
  uiConnecting = false;
  _lastAuthWaitUrl = "";
  if (_activeAuthPopup && !_activeAuthPopup.closed) {
    try { _activeAuthPopup.close(); } catch (e) {}
  }
  _activeAuthPopup = null;
  await apiPost("/api/sign-out", {});
  wsLoadedOnce = false;
  latestAuthenticated = false;
  var wsFilter = document.getElementById("wsFilter");
  if (wsFilter) wsFilter.value = "";
  var list = document.getElementById("wsList");
  if (list) {
    list.innerHTML = "<div style='color:var(--fg-muted);padding:8px;font-size:12.5px'>Complete Step 1 above to load your visible Power BI workspaces.</div>";
  }
  setBanner("authBanner", "", "");
  await refreshStatus();
}

async function cancelAuth() {
  _authReqSeq++;
  uiConnecting = false;
  _lastAuthWaitUrl = "";
  if (_activeAuthPopup && !_activeAuthPopup.closed) {
    try { _activeAuthPopup.close(); } catch (e) {}
  }
  _activeAuthPopup = null;
  setAuthButtonsDisabled(false);
  await apiPost("/api/cancel-auth", {});
  await refreshStatus();
  setBanner("authBanner", "err",
    "<span>Sign-in cancelled. If standard Microsoft OAuth is restricted by your IT policy, use <b>Power BI Web Window</b>.</span>" +
    "<button type='button' class='btn btn-secondary' style='padding:6px 12px;font-size:12px' onclick=\"connectAuth('browser')\">Use Power BI Web Window &rarr;</button>"
  );
}

async function refreshStatus() {
  try {
    var st = await (await fetch("/api/status")).json();
    var pill = document.getElementById("authStatusPill");
    var stepNum1 = document.getElementById("stepNum1");
    var disWrap = document.getElementById("authDisconnectedWrap");
    var conWrap = document.getElementById("authConnectedWrap");
    var prinLbl = document.getElementById("authPrincipalLabel");
    var step2 = document.getElementById("stepCard2");
    var step3 = document.getElementById("stepCard3");

    var isConnecting = !!(uiConnecting || (st.auth && st.auth.auth_in_progress));
    var isAuth = !!(st.auth && st.auth.authenticated);
    if (st.auth && typeof st.auth.attempt_seq === "number") {
      latestServerAuthSeq = st.auth.attempt_seq;
    }
    latestAuthenticated = isAuth;
    latestBusy = !!st.busy;

    if (isConnecting) {
      pill.className = "status-pill connecting";
      pill.innerHTML = "<span class='spin'></span> Connecting...";
      if (disWrap) disWrap.style.display = "";
      if (conWrap) conWrap.style.display = "none";
      if (stepNum1) { stepNum1.className = "step-num"; stepNum1.textContent = "1"; }
      if (st.auth && st.auth.pending_auth_url && _lastAuthWaitUrl !== st.auth.pending_auth_url) {
        _lastAuthWaitUrl = st.auth.pending_auth_url;
        setBanner("authBanner", "info",
          "<span style='display:flex;align-items:center;gap:10px'><span class='spin'></span>" +
          "<span><b>Waiting for Microsoft sign-in...</b> Pick your account in the opened sign-in window, or <a href='" + escHtml(st.auth.pending_auth_url) + "' target='_blank' style='color:inherit;font-weight:700'>click here to reopen sign-in</a>.</span></span>" +
          "<button type='button' class='btn btn-secondary' style='padding:5px 12px;font-size:12px' onclick='cancelAuth()'>Cancel</button>"
        );
      }
    } else if (isAuth) {
      _lastAuthWaitUrl = "";
      pill.className = "status-pill connected";
      pill.textContent = "Connected (" + st.auth.minutes_remaining + "m remaining)";
      if (disWrap) disWrap.style.display = "none";
      if (conWrap) conWrap.style.display = "flex";
      if (prinLbl) prinLbl.textContent = st.auth.principal || "Microsoft account";
      if (stepNum1) { stepNum1.className = "step-num done"; stepNum1.innerHTML = "&#10003;"; }
      if (!wsLoadedOnce) {
        wsLoadedOnce = true;
        loadWorkspaces(false);
      }
    } else if (st.auth && st.auth.last_error) {
      _lastAuthWaitUrl = "";
      pill.className = "status-pill failed";
      pill.textContent = "Sign-in failed";
      if (disWrap) disWrap.style.display = "";
      if (conWrap) conWrap.style.display = "none";
      if (stepNum1) { stepNum1.className = "step-num"; stepNum1.textContent = "1"; }
    } else {
      _lastAuthWaitUrl = "";
      pill.className = "status-pill";
      pill.textContent = "Not connected";
      if (disWrap) disWrap.style.display = "";
      if (conWrap) conWrap.style.display = "none";
      if (stepNum1) { stepNum1.className = "step-num"; stepNum1.textContent = "1"; }
    }

    var leg = st.legacy_catalog || {};
    var isLegacy = !!leg.is_legacy;
    var hasModels = !isLegacy && typeof st.models_count === "number" && st.models_count > 0;
    var portalReady = !isLegacy && !!st.portal_ready;
    if (hasModels || st.busy) {
      window._legacyClearedFlash = false;
    }

    var legBanner = document.getElementById("legacyUpgradeBanner");
    if (legBanner) {
      if (isLegacy) {
        window._legacyClearedFlash = false;
        var legLabel = (leg.models_count > 0)
          ? (leg.models_count + " model" + (leg.models_count === 1 ? "" : "s"))
          : ((leg.workspaces_count || 1) + " cached item(s)");
        var legKey = "legacy:" + legLabel;
        if (_lastLegacyBannerKey !== legKey) {
          _lastLegacyBannerKey = legKey;
          legBanner.className = "inline-banner warn";
          legBanner.style.display = "flex";
          legBanner.innerHTML =
            "<span style='flex:1;min-width:260px;line-height:1.45'><b>Version 1.0 local scan cache detected (" + legLabel + "):</b> " +
            "Version 1.1 adds Report X-Ray wireframes, thin-report DAX measures, Unused Measure detection, and Dataflow Gen1/Gen2 M-lineage, which are not in your v1.0 cache. " +
            "Start from a clean state before running your first v1.1 scan (your v1.0 state file is automatically backed up).</span>" +
            "<button type='button' id='btnStartCleanLegacy' class='btn btn-primary' style='padding:7px 14px;font-size:12.5px;white-space:nowrap' onclick='startCleanFromLegacy()'>Start Clean for v1.1 &rarr;</button>";
          var cleanRad = document.getElementById("radScanClean");
          if (cleanRad) cleanRad.checked = true;
        }
      } else if (!window._legacyClearedFlash) {
        if (_lastLegacyBannerKey !== "") {
          _lastLegacyBannerKey = "";
          legBanner.style.display = "none";
          legBanner.innerHTML = "";
        }
      }
    }

    if (step2) step2.classList.toggle("is-locked", !isAuth || !!st.busy);
    if (step3) step3.classList.toggle("is-locked", (!isAuth && !hasModels && !portalReady && !isLegacy));

    var existingModeWrap = document.getElementById("existingCatalogModeWrap");
    if (existingModeWrap) existingModeWrap.style.display = (hasModels || isLegacy) ? "" : "none";

    if (st.logs && st.logs.length) {
      document.getElementById("logBox").textContent = st.logs.join("\n");
      document.getElementById("logBox").scrollTop = document.getElementById("logBox").scrollHeight;
    }

    var topPortalBtn = document.getElementById("topOpenPortalBtn");
    if (topPortalBtn) {
      if (portalReady) {
        topPortalBtn.innerHTML = "2. Documentation Portal (" + st.models_count + ") &rarr;";
        topPortalBtn.style.pointerEvents = "auto";
        topPortalBtn.style.color = "#fff";
        topPortalBtn.style.cursor = "pointer";
        topPortalBtn.title = "Open generated Documentation Portal";
      } else {
        topPortalBtn.innerHTML = st.busy ? "2. Documentation Portal (scanning...)" : "2. Documentation Portal (scan first)";
        topPortalBtn.style.pointerEvents = "none";
        topPortalBtn.style.color = "rgba(255,255,255,0.5)";
        topPortalBtn.style.cursor = "default";
        topPortalBtn.title = "Scan at least one workspace or import a local file first";
      }
    }
    var catPill = document.getElementById("activeCatalogPill");
    if (catPill && typeof st.models_count === "number") {
      catPill.textContent = isLegacy
        ? "Catalog: Legacy v1.0 cache (reset recommended)"
        : (hasModels
            ? ("Catalog: " + st.models_count + " model" + (st.models_count === 1 ? "" : "s") + " ready")
            : "Catalog: Empty");
      catPill.className = isLegacy ? "status-pill connecting" : (hasModels ? "status-pill connected" : "status-pill");
    }
    var mcpPill = document.getElementById("mcpReadinessPill");
    var mcpEmptyAct = document.getElementById("mcpEmptyActions");
    if (mcpPill && typeof st.models_count === "number") {
      var rCnt = typeof st.reports_count === "number" ? st.reports_count : 0;
      if (hasModels) {
        mcpPill.className = "status-pill connected";
        mcpPill.textContent = "Catalog ready: " + st.models_count + " model" + (st.models_count === 1 ? "" : "s") + ", " + rCnt + " report" + (rCnt === 1 ? "" : "s") + " indexed";
        if (mcpEmptyAct) mcpEmptyAct.style.display = "none";
      } else {
        mcpPill.className = "status-pill connecting";
        mcpPill.textContent = "Scan a workspace or drop a .pbix first";
        if (mcpEmptyAct) mcpEmptyAct.style.display = "inline-flex";
      }
    }
    var rebuildBtn = document.getElementById("btnRebuildOnly");
    if (rebuildBtn) {
      rebuildBtn.style.display = hasModels ? "" : "none";
      rebuildBtn.disabled = !!st.busy;
    }
    var openStep3 = document.getElementById("btnOpenPortalStep3");
    if (openStep3) openStep3.style.display = portalReady ? "" : "none";
    var openLocal = document.getElementById("btnOpenPortalLocal");
    if (openLocal) openLocal.style.display = portalReady ? "" : "none";
    var exportHint = document.getElementById("portalExportHint");
    if (exportHint) exportHint.style.display = portalReady ? "" : "none";
    var resetCatBtn = document.getElementById("btnResetCatalog");
    if (resetCatBtn) {
      resetCatBtn.style.display = (hasModels || portalReady || isLegacy) ? "" : "none";
      resetCatBtn.disabled = !!st.busy;
    }

    var azBtn = document.getElementById("btnAuthAz");
    if (azBtn && st.auth && st.auth.az_available === false) {
      azBtn.disabled = true;
      azBtn.title = "Optional: requires Microsoft Azure CLI ('az') to be installed on this PC.";
      azBtn.textContent = "Azure CLI (not installed on this PC)";
    }

    updateWsSelectionUi();

    var progCard = document.getElementById("scanProgressCard");
    if (st.busy) {
      wasBusy = true;
      setBanner("scanBanner", "", "");
      if (progCard) {
        progCard.style.display = "block";
        var sp = st.scan_progress || {};
        var pctVal = (typeof sp.percent === "number") ? sp.percent : 1;
        var pctDisp = (pctVal >= 10 ? Math.round(pctVal) : pctVal.toFixed(1)) + "%";
        var pIdx = sp.phase_index || 1;
        var pTot = sp.phase_total || 5;
        var pTitle = sp.phase_title || "Scanning workspaces...";
        document.getElementById("spPhaseTitle").textContent = "Stage " + pIdx + " of " + pTot + ": " + pTitle;
        document.getElementById("spPctBadge").textContent = pctDisp;
        document.getElementById("spBarFill").style.width = Math.max(1, Math.min(100, pctVal)) + "%";

        var elSec = Math.max(0, Math.floor(sp.elapsed_sec || 0));
        var fmtClock = function(sec) {
          var m = Math.floor(sec / 60), s = sec % 60;
          return (m < 10 ? "0" : "") + m + ":" + (s < 10 ? "0" : "") + s;
        };
        var timeStr = "Elapsed " + fmtClock(elSec);
        if (typeof sp.eta_sec === "number" && sp.eta_sec > 0) {
          var etaS = Math.max(1, Math.round(sp.eta_sec));
          var etaTxt = etaS >= 60
            ? ("~" + Math.floor(etaS / 60) + "m " + (etaS % 60 < 10 ? "0" : "") + (etaS % 60) + "s remaining")
            : ("~" + etaS + "s remaining");
          timeStr += " \u2022 " + etaTxt;
        }
        document.getElementById("spTiming").textContent = timeStr;

        var pDone = sp.phase_done || 0;
        var pCnt = sp.phase_count || 0;
        var curIt = sp.current_item || ((st.logs && st.logs.length) ? st.logs[st.logs.length - 1] : "Working...");
        var subLeft = (pCnt > 0 ? ("[" + pDone + " / " + pCnt + "] ") : "") + curIt;
        document.getElementById("spCurrentItem").textContent = subLeft;

        var cts = sp.counts || {};
        var chipParts = [];
        if (cts.models > 0) chipParts.push(cts.models + " model" + (cts.models === 1 ? "" : "s"));
        if (cts.reports > 0) chipParts.push(cts.reports + " report" + (cts.reports === 1 ? "" : "s"));
        if (cts.dataflows > 0) chipParts.push(cts.dataflows + " dataflow" + (cts.dataflows === 1 ? "" : "s"));
        document.getElementById("spTotalsChip").textContent = chipParts.join(" \u2022 ");

        var stages = sp.stages || [];
        var stripEl = document.getElementById("spStageStrip");
        if (stripEl && stages.length) {
          stripEl.innerHTML = stages.map(function(sg) {
            var stCls = sg.status === "done" ? "done" : (sg.status === "active" ? "active" : "pending");
            var ico = sg.status === "done" ? "&#10003;" : (sg.status === "active" ? "&#9679;" : "&#9675;");
            var det = sg.detail ? (" (" + escHtml(sg.detail) + ")") : "";
            return "<span class='scan-stage-pill " + stCls + "'><span>" + ico + "</span><span>" + escHtml(sg.label) + det + "</span></span>";
          }).join("");
        }
      }
    } else if (wasBusy) {
      wasBusy = false;
      if (progCard) progCard.style.display = "none";
      updateWsSelectionUi();
      var doneElapsed = (st.scan_progress && st.scan_progress.elapsed_sec)
        ? (" in " + Math.max(1, Math.round(st.scan_progress.elapsed_sec)) + "s")
        : "";
      if (st.last_scan_error) {
        setBanner("scanBanner", "err", "<span><b>Scan failed:</b> " + escHtml(st.last_scan_error) + "</span>");
      } else {
        setBanner("scanBanner", "ok",
          "<span><b>Portal ready!</b> Documented " + st.models_count + " model(s)" + escHtml(doneElapsed) + ".</span>" +
          "<a class='btn btn-success' style='padding:6px 14px;font-size:12.5px' href='/portal/index.html'>Open Documentation Portal &rarr;</a>"
        );
      }
    } else if (progCard) {
      progCard.style.display = "none";
    }
  } catch (e) {}
}

async function connectAuth(mode) {
  var mySeq = ++_authReqSeq;
  var prevServerSeq = latestServerAuthSeq;
  _lastAuthWaitUrl = "";
  uiConnecting = true;
  setAuthButtonsDisabled(true);

  var clientOpened = false;
  if (mode === "oauth") {
    if (_activeAuthPopup && !_activeAuthPopup.closed) {
      try { _activeAuthPopup.close(); } catch (e) {}
    }
    try {
      var w = 560, h = 700;
      var left = Math.max(40, Math.round((window.screen.width - w) / 2));
      var top = Math.max(40, Math.round((window.screen.height - h) / 2));
      _activeAuthPopup = window.open(
        "about:blank",
        "pbi_ms_oauth_" + mySeq,
        "popup=yes,width=" + w + ",height=" + h + ",left=" + left + ",top=" + top
      );
      if (_activeAuthPopup) {
        try {
          _activeAuthPopup.document.open();
          _activeAuthPopup.document.write(
            "<!DOCTYPE html><html><head><meta charset='utf-8'><title>Sign in with Microsoft</title>" +
            "<style>body{font-family:'Segoe UI',system-ui,sans-serif;background:#f8fafc;color:#0f172a;display:flex;align-items:center;justify-content:center;min-height:90vh;margin:0}" +
            ".box{background:#fff;border:1px solid #e2e8f0;border-radius:14px;padding:32px;max-width:380px;text-align:center;box-shadow:0 6px 20px rgba(15,23,42,0.06)}" +
            ".sp{width:28px;height:28px;border:3px solid #cbd5e1;border-top-color:#0b63ce;border-radius:50%;animation:s .8s linear infinite;margin:0 auto 14px}@keyframes s{to{transform:rotate(360deg)}}</style></head>" +
            "<body><div class='box'><div class='sp'></div><div style='font-weight:650;font-size:15px;margin-bottom:6px'>Opening Microsoft Sign-In...</div>" +
            "<div style='color:#64748b;font-size:13px'>Connecting to your organization's sign-in page.</div></div></body></html>"
          );
          _activeAuthPopup.document.close();
        } catch (e) {}
        try { _activeAuthPopup.focus(); } catch (e) {}
        clientOpened = true;
        (async function() {
          var deadline = Date.now() + 6000;
          while (Date.now() < deadline && mySeq === _authReqSeq && _activeAuthPopup && !_activeAuthPopup.closed) {
            try {
              var st = await (await fetch("/api/status")).json();
              if (st && st.auth && st.auth.pending_auth_url && (st.auth.attempt_seq || 0) > prevServerSeq) {
                _activeAuthPopup.location.replace(st.auth.pending_auth_url);
                return;
              }
            } catch (e) {}
            await new Promise(function(r) { setTimeout(r, 60); });
          }
        })();
      }
    } catch (e) {
      _activeAuthPopup = null;
    }
  }

  var pill = document.getElementById("authStatusPill");
  pill.className = "status-pill connecting";
  pill.innerHTML = "<span class='spin'></span> Connecting...";

  var msg = mode === "oauth"
    ? "Opening Microsoft sign-in window... Select your Power BI account there."
    : (mode === "browser"
        ? "Checking your Power BI Web session (Edge/Chrome)... This takes ~5-15 seconds."
        : "Requesting Power BI token from Azure CLI (`az account get-access-token`)...");

  setBanner("authBanner", "info",
    "<span style='display:flex;align-items:center;gap:10px'><span class='spin'></span><span>" + escHtml(msg) + "</span></span>" +
    ((mode === "oauth" || mode === "browser") ? "<button type='button' class='btn btn-secondary' style='padding:5px 12px;font-size:12px' onclick='cancelAuth()'>Cancel</button>" : "")
  );
  appendLog("Starting sign-in (" + mode + ")...");

  try {
    var data = await apiPost("/api/connect", { mode: mode, open_browser: !clientOpened });
    if (mySeq !== _authReqSeq) return;
    uiConnecting = false;
    if (data.ok) {
      wsLoadedOnce = true;
    }
    await refreshStatus();
    if (data.ok) {
      if (_activeAuthPopup && !_activeAuthPopup.closed) {
        try { _activeAuthPopup.close(); } catch (e) {}
      }
      _activeAuthPopup = null;
      var who = (data.status && data.status.principal) ? data.status.principal : mode;
      setBanner("authBanner", "info",
        "<span style='display:flex;align-items:center;gap:10px'><span class='spin'></span><span><b>Signed in as " + escHtml(who) + "!</b> Fetching your Power BI workspaces...</span></span>"
      );
      var count = await loadWorkspaces(false);
      if (mySeq === _authReqSeq && count !== null) {
        setBanner("authBanner", "ok",
          "<span><b>Connected!</b> " + count + " workspace(s) loaded in Step 2 below.</span>"
        );
      }
    } else {
      if (_activeAuthPopup && !_activeAuthPopup.closed) {
        try { _activeAuthPopup.close(); } catch (e) {}
      }
      _activeAuthPopup = null;
      if (data.cancelled) return;
      var errTxt = data.error || "Unknown sign-in error";
      if (errTxt.toLowerCase().indexOf("cancelled") !== -1) {
        return;
      }
      appendLog("Sign-in error: " + errTxt);
      var altBtn = (mode !== "browser")
        ? "<button type='button' class='btn btn-secondary' style='padding:6px 12px;font-size:12px' onclick=\"connectAuth('browser')\">Try Power BI Web Window &rarr;</button>"
        : "";
      setBanner("authBanner", "err",
        "<span><b>Sign-in failed:</b> " + escHtml(errTxt) + "</span>" + altBtn
      );
      if (mode !== "browser") {
        var det = document.getElementById("altAuthDetails");
        if (det) det.open = true;
      }
    }
  } catch (err) {
    if (mySeq !== _authReqSeq) return;
    uiConnecting = false;
    await refreshStatus();
    setBanner("authBanner", "err", "<span><b>Connection error:</b> " + escHtml(err) + "</span>");
  } finally {
    if (mySeq === _authReqSeq) {
      uiConnecting = false;
      setAuthButtonsDisabled(false);
    }
  }
}

async function loadWorkspaces(showBanner) {
  var btn = document.getElementById("btnRefreshWs");
  if (btn) btn.disabled = true;
  var list = document.getElementById("wsList");
  list.innerHTML = "<div style='padding:10px;color:var(--fg-muted);display:flex;align-items:center;gap:8px'><span class='spin'></span> Loading your Power BI workspaces...</div>";
  try {
    var data = await apiPost("/api/workspaces", {});
    if (!data.ok) {
      appendLog("Could not fetch workspaces: " + data.error);
      list.innerHTML = "<div style='padding:10px;color:var(--bad)'>Could not load workspaces: " + escHtml(data.error) + "</div>";
      if (showBanner) {
        setBanner("authBanner", "err", "<span><b>Could not refresh workspaces:</b> " + escHtml(data.error) + "</span>");
      }
      updateWsSelectionUi();
      return null;
    }
    if (!data.workspaces.length) {
      list.innerHTML = "<div style='padding:8px;color:var(--fg-muted)'>No workspaces returned for this account.</div>";
      updateWsSelectionUi();
      return 0;
    }
    // Auto-select all only on small estates (<= 5 workspaces); on larger tenants let user pick deliberately
    var autoCheck = data.workspaces.length <= 5 ? " checked" : "";
    list.innerHTML = data.workspaces.map(function(w) {
      return '<label class="ws-item" data-wsname="' + escHtml(w.name.toLowerCase()) + '">' +
        '<span style="display:flex;align-items:center;gap:8px"><input type="checkbox" class="ws-chk" value="' + escHtml(w.id) + '"' + autoCheck + ' onchange="updateWsSelectionUi()"> <b>' + escHtml(w.name) + '</b></span>' +
        '<span class="sku-tag">' + escHtml(w.sku) + '</span></label>';
    }).join("");
    updateWsSelectionUi();
    if (showBanner) {
      setBanner("authBanner", "ok", "<span>Refreshed workspace list: <b>" + data.workspaces.length + " workspace(s)</b> available.</span>");
    }
    return data.workspaces.length;
  } finally {
    if (btn) btn.disabled = !latestAuthenticated || latestBusy;
  }
}

function filterWs() {
  var q = (document.getElementById("wsFilter").value || "").toLowerCase();
  document.querySelectorAll("#wsList .ws-item").forEach(function(el) {
    el.style.display = (!q || el.getAttribute("data-wsname").indexOf(q) !== -1) ? "" : "none";
  });
}

function toggleAllWs(val) {
  document.querySelectorAll("#wsList .ws-item").forEach(function(el) {
    if (el.style.display !== "none") el.querySelector(".ws-chk").checked = val;
  });
  updateWsSelectionUi();
}

async function runScanAndBuild() {
  var ids = Array.from(document.querySelectorAll(".ws-chk:checked")).map(function(c) { return c.value; });
  if (!ids.length) {
    setBanner("scanBanner", "err", "<span>Please select at least one workspace in Step 2 before scanning.</span>");
    return;
  }
  var cleanRadio = document.getElementById("radScanClean");
  var modeWrap = document.getElementById("existingCatalogModeWrap");
  var hasExisting = !!(modeWrap && modeWrap.style.display !== "none");
  var cleanSlate = !!(hasExisting && cleanRadio && cleanRadio.checked);
  setBanner("scanBanner", "", "");
  var progCard = document.getElementById("scanProgressCard");
  if (progCard) {
    progCard.style.display = "block";
    document.getElementById("spPhaseTitle").textContent = "Stage 1: Discovering workspace inventory...";
    document.getElementById("spPctBadge").textContent = "1%";
    document.getElementById("spBarFill").style.width = "1%";
    document.getElementById("spTiming").textContent = "Elapsed 00:00";
    document.getElementById("spCurrentItem").textContent = "Starting " + (cleanSlate ? "clean " : "") + "scan for " + ids.length + " workspace(s)...";
    document.getElementById("spTotalsChip").textContent = "";
    document.getElementById("spStageStrip").innerHTML = "";
  }
  appendLog("Launching background scan for " + ids.length + " workspace(s)...");
  var res = await apiPost("/api/scan", {
    workspace_ids: ids,
    clean_catalog: cleanSlate,
    refresh: cleanSlate,
    include_reports: document.getElementById("chkReports") ? document.getElementById("chkReports").checked : true,
    include_dataflows: document.getElementById("chkDataflows") ? document.getElementById("chkDataflows").checked : true,
    follow_outside: document.getElementById("chkFollowOutside") ? document.getElementById("chkFollowOutside").checked : false,
    include_access: document.getElementById("chkAccess").checked,
    pro_export_fallback: document.getElementById("chkProExportFallback") ? document.getElementById("chkProExportFallback").checked : false,
    include_model_size: document.getElementById("chkModelSize") ? document.getElementById("chkModelSize").checked : false,
    anonymous: document.getElementById("chkAnon").checked
  });
  if (!res.ok) {
    if (progCard) progCard.style.display = "none";
    setBanner("scanBanner", "err", "<span><b>Could not start scan:</b> " + escHtml(res.error) + "</span>");
  } else {
    wasBusy = true;
    await refreshStatus();
  }
}

async function startCleanFromLegacy() {
  var btn = document.getElementById("btnStartCleanLegacy");
  if (btn) { btn.disabled = true; btn.textContent = "Clearing v1.0 cache..."; }
  try {
    var res = await apiPost("/api/reset-catalog", { from_legacy: true });
    if (res && res.ok) {
      window._legacyClearedFlash = true;
      _lastLegacyBannerKey = "cleared";
      var incRad = document.getElementById("radScanIncremental");
      if (incRad) incRad.checked = true;
      appendLog("Legacy v1.0 cache archived to catalog_state.v1_0.bak.json and cleared. Ready for clean v1.1 scan.");
      await refreshStatus();
      var legBanner = document.getElementById("legacyUpgradeBanner");
      if (legBanner) {
        legBanner.className = "inline-banner ok";
        legBanner.style.display = "flex";
        legBanner.innerHTML = "<span><b>Clean v1.1 state ready!</b> Previous v1.0 state was backed up to <code>catalog_state.v1_0.bak.json</code> and stale cache was cleared.</span>";
      }
    } else {
      var errMsg = (res && res.error) ? res.error : "Could not reset legacy cache.";
      setBanner("scanBanner", "err", "<span><b>Could not clear legacy cache:</b> " + escHtml(errMsg) + "</span>");
      if (btn) { btn.disabled = false; btn.innerHTML = "Start Clean for v1.1 &rarr;"; }
    }
  } catch (err) {
    setBanner("scanBanner", "err", "<span><b>Could not clear legacy cache:</b> " + escHtml(err) + "</span>");
    if (btn) { btn.disabled = false; btn.innerHTML = "Start Clean for v1.1 &rarr;"; }
  }
}

async function resetCatalogFresh() {
  if (!window.confirm("Reset local catalog? All previously scanned models, reports, and generated HTML portal pages will be cleared.")) {
    return;
  }
  var btn = document.getElementById("btnResetCatalog");
  if (btn) btn.disabled = true;
  try {
    var res = await apiPost("/api/reset-catalog", {});
    if (res.ok) {
      appendLog("Catalog reset: all previously scanned models, reports, and portal files cleared.");
      await refreshStatus();
      setBanner("scanBanner", "ok", "<span><b>Clean slate ready!</b> Local catalog cache cleared (0 models).</span>");
    } else {
      setBanner("scanBanner", "err", "<span><b>Could not reset catalog:</b> " + escHtml(res.error) + "</span>");
    }
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function rebuildPortalOnly() {
  var btn = document.getElementById("btnRebuildOnly");
  if (btn) btn.disabled = true;
  setBanner("scanBanner", "info", "<span style='display:flex;align-items:center;gap:10px'><span class='spin'></span><span>Rebuilding HTML portal from local catalog cache...</span></span>");
  try {
    var res = await apiPost("/api/portal", { anonymous: document.getElementById("chkAnon").checked });
    appendLog(res.ok ? "Portal regenerated: " + res.index : "Error: " + res.error);
    if (res.ok) {
      await refreshStatus();
      setBanner("scanBanner", "ok",
        "<span><b>Portal regenerated!</b> Ready to view.</span>" +
        "<a class='btn btn-success' style='padding:6px 14px;font-size:12.5px' href='/portal/index.html'>Open Documentation Portal &rarr;</a>"
      );
    } else {
      setBanner("scanBanner", "err", "<span><b>Error rebuilding portal:</b> " + escHtml(res.error) + "</span>");
    }
  } finally {
    if (btn) btn.disabled = false;
  }
}

function triggerSiteExport(fmt) {
  var anon = (document.getElementById("chkAnon") && document.getElementById("chkAnon").checked) ? "1" : "0";
  appendLog("Preparing " + (fmt === "zip" ? "Offline Portal Bundle (.zip)" : "SharePoint Single-File (.html)") + " export...");
  window.location.href = "/api/export-site?format=" + encodeURIComponent(fmt) + "&anonymous=" + anon;
}

async function handleNativeFiles(fileList) {
  if (!fileList || !fileList.length) return;
  var files = Array.from(fileList);
  var btn1 = document.getElementById("btnPickFile");
  var btn2 = document.getElementById("btnPickFolder");
  if (btn1) btn1.disabled = true;
  if (btn2) btn2.disabled = true;
  var imported = [];
  try {
    for (var i = 0; i < files.length; i++) {
      var f = files[i];
      setBanner("localBanner", "info", "<span style='display:flex;align-items:center;gap:10px'><span class='spin'></span><span>Importing <b>" + escHtml(f.name) + "</b> (" + (i + 1) + "/" + files.length + ") and building Documentation Portal...</span></span>");
      appendLog("Importing " + f.name + " ...", "localLogBox");
      var resp = await fetch("/api/upload-local-file?name=" + encodeURIComponent(f.name), {
        method: "POST",
        headers: { "Content-Type": "application/octet-stream" },
        body: f
      });
      var res = await resp.json();
      if (!res.ok) {
        appendLog("Error: " + res.error, "localLogBox");
        var extraBtn = res.needs_folder
          ? "<button type='button' class='btn btn-secondary' style='padding:5px 12px;font-size:12px' onclick=\"document.getElementById('nativeFolderPicker').click()\">Select Project Folder...</button>"
          : "";
        setBanner("localBanner", "err", "<span><b>Import failed for " + escHtml(f.name) + ":</b> " + escHtml(res.error) + "</span>" + extraBtn);
        return;
      }
      imported.push(res.model_name || f.name);
      appendLog("Done! Imported '" + (res.model_name || f.name) + "'.", "localLogBox");
    }
    await refreshStatus();
    setBanner("localBanner", "ok",
      "<span><b>Imported " + escHtml(imported.join(", ")) + "!</b> Added to your Documentation &amp; Live Lineage Portal.</span>" +
      "<a class='btn btn-success' style='padding:6px 14px;font-size:12.5px' href='/portal/index.html'>Open Documentation Portal &rarr;</a>"
    );
  } catch (err) {
    setBanner("localBanner", "err", "<span><b>Upload error:</b> " + escHtml(err) + "</span>");
  } finally {
    if (btn1) btn1.disabled = false;
    if (btn2) btn2.disabled = false;
    document.getElementById("nativeFilePicker").value = "";
  }
}

async function handleNativeFolder(fileList) {
  if (!fileList || !fileList.length) return;
  var btn1 = document.getElementById("btnPickFile");
  var btn2 = document.getElementById("btnPickFolder");
  if (btn1) btn1.disabled = true;
  if (btn2) btn2.disabled = true;
  try {
    setBanner("localBanner", "info", "<span style='display:flex;align-items:center;gap:10px'><span class='spin'></span><span>Reading Power BI Project metadata files...</span></span>");
    var payloadFiles = [];
    var allowedExt = [".tmdl", ".pbip", ".pbir", ".pbi", ".bim", ".json", ".m", ".pq", ".py", ".ipynb", ".sql", ".platform"];
    for (var i = 0; i < fileList.length; i++) {
      var f = fileList[i];
      var rel = (f.webkitRelativePath || f.name).replace(/\\/g, "/");
      var low = rel.toLowerCase();
      if (low.indexOf("/.pbi/") !== -1 || low.indexOf("/.git/") !== -1 || low.endsWith(".abf")) continue;
      if (f.size > 15 * 1024 * 1024) continue;
      var keep = allowedExt.some(function(ext) { return low.endsWith(ext); });
      if (!keep) continue;
      var txt = await f.text();
      payloadFiles.push({ path: rel, content: txt });
    }
    if (!payloadFiles.length) {
      setBanner("localBanner", "err", "<span>No Power BI Project (<code>.tmdl</code> / <code>.pbip</code> / <code>model.bim</code>) or Fabric Git (<code>.Notebook</code> / <code>.Lakehouse</code> / <code>.Warehouse</code>) files found in the selected folder.</span>");
      return;
    }
    appendLog("Uploading " + payloadFiles.length + " project metadata files...", "localLogBox");
    var res = await apiPost("/api/upload-local-folder", { files: payloadFiles });
    if (res.ok) {
      await refreshStatus();
      appendLog("Done! Imported '" + res.model_name + "' into Portal.", "localLogBox");
      setBanner("localBanner", "ok",
        "<span><b>Imported '" + escHtml(res.model_name) + "'!</b> Added to your Documentation &amp; Live Lineage Portal.</span>" +
        "<a class='btn btn-success' style='padding:6px 14px;font-size:12.5px' href='/portal/index.html'>Open Documentation Portal &rarr;</a>"
      );
    } else {
      appendLog("Error: " + res.error, "localLogBox");
      setBanner("localBanner", "err", "<span><b>Folder import failed:</b> " + escHtml(res.error) + "</span>");
    }
  } catch (err) {
    setBanner("localBanner", "err", "<span><b>Folder import error:</b> " + escHtml(err) + "</span>");
  } finally {
    if (btn1) btn1.disabled = false;
    if (btn2) btn2.disabled = false;
    document.getElementById("nativeFolderPicker").value = "";
  }
}

(function() {
  var dz = document.getElementById("localDropZone");
  if (!dz) return;
  dz.addEventListener("dragover", function(e) { e.preventDefault(); dz.style.borderColor = "var(--accent)"; dz.style.background = "var(--accent-soft)"; });
  dz.addEventListener("dragleave", function() { dz.style.borderColor = "var(--border)"; dz.style.background = "var(--surface-alt)"; });
  dz.addEventListener("drop", function(e) {
    e.preventDefault();
    dz.style.borderColor = "var(--border)";
    dz.style.background = "var(--surface-alt)";
    if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
      handleNativeFiles(e.dataTransfer.files);
    }
  });
})();

async function importLocalPath() {
  var p = document.getElementById("localPathInput").value.trim();
  if (!p) {
    setBanner("localBanner", "err", "<span>Please select or paste a path to a <code>.pbip</code>, <code>.pbix</code>, or <code>.xlsx</code> file first.</span>");
    return;
  }
  var btn = document.getElementById("btnImportLocal");
  if (btn) btn.disabled = true;
  setBanner("localBanner", "info", "<span style='display:flex;align-items:center;gap:10px'><span class='spin'></span><span>Extracting metadata and building Documentation Portal for <b>" + escHtml(p) + "</b>...</span></span>");
  appendLog("Importing " + p + " into Portal ...", "localLogBox");
  try {
    var res = await apiPost("/api/import-local", { path: p });
    if (res.ok) {
      appendLog("Done! Imported '" + (res.model_name || "") + "' into Portal (" + res.output + ").", "localLogBox");
      setBanner("localBanner", "ok",
        "<span><b>Imported '" + escHtml(res.model_name || p) + "'!</b> Added to your Documentation &amp; Live Lineage Portal.</span>" +
        "<a class='btn btn-success' style='padding:6px 14px;font-size:12.5px' href='/portal/index.html'>Open Documentation Portal &rarr;</a>"
      );
    } else {
      appendLog("Error: " + res.error, "localLogBox");
      setBanner("localBanner", "err", "<span><b>Import failed:</b> " + escHtml(res.error) + "</span>");
    }
  } finally {
    if (btn) btn.disabled = false;
  }
}

(async function studioPollLoop() {
  await refreshStatus();
  setTimeout(studioPollLoop, (latestBusy || uiConnecting) ? 800 : 2000);
})();
</script>
</body>
</html>
""".replace("PBI Doc Generator v1.2", f"PBI Doc Generator v{__version__}")


def _locate_local_pbip_on_disk(filename: str, raw_bytes: bytes, timeout_sec: float = 3.0) -> Path | None:
    """
    Browsers strip the local directory path (`C:\\fakepath\\...`) when a user picks a `.pbip` pointer file.
    Because Studio runs locally on the same machine, locate the exact `.pbip` file via breadth-first `os.scandir`
    verified by exact filename + byte size + SHA-256 hash so its sibling `.SemanticModel` folder can be read directly.
    """
    want_name = filename.lower()
    want_size = len(raw_bytes)
    want_sha = hashlib.sha256(raw_bytes).hexdigest()
    deadline = time.perf_counter() + timeout_sec
    skip_dirs = {
        "appdata", "node_modules", ".git", ".venv", "venv", "__pycache__",
        "$recycle.bin", "windows", "program files", "program files (x86)",
        "programdata", ".gemini", "library", "music", "pictures", "videos",
    }

    home = Path.home()
    seeds: list[Path] = [Path.cwd(), home / "Desktop", home / "Documents", home / "Downloads", home]
    for env_k in ("OneDrive", "OneDriveCommercial", "OneDriveConsumer"):
        val = os.environ.get(env_k)
        if val:
            seeds.append(Path(val))
    if sys.platform == "win32":
        for drv in ("C:\\", "D:\\", "E:\\", "F:\\", "G:\\"):
            dp = Path(drv)
            if dp.exists():
                try:
                    for sub in os.scandir(dp):
                        if sub.is_dir(follow_symlinks=False) and sub.name.lower() not in skip_dirs and not sub.name.startswith("."):
                            seeds.append(Path(sub.path))
                except OSError:
                    pass

    queue: collections.deque[tuple[str, int]] = collections.deque()
    visited: set[str] = set()
    for s in seeds:
        if s.exists():
            nc = os.path.normcase(str(s))
            if nc not in visited:
                visited.add(nc)
                queue.append((str(s), 0))

    while queue:
        if time.perf_counter() > deadline:
            return None
        cur_dir, depth = queue.popleft()
        try:
            with os.scandir(cur_dir) as it:
                for entry in it:
                    name_low = entry.name.lower()
                    if name_low == want_name and entry.is_file(follow_symlinks=False):
                        st = entry.stat(follow_symlinks=False)
                        cand = Path(entry.path)
                        if st.st_size == want_size and hashlib.sha256(cand.read_bytes()).hexdigest() == want_sha:
                            if any(cand.parent.glob("*.SemanticModel")) or any(cand.parent.glob("*.Dataset")):
                                return cand
                    elif depth < 7 and entry.is_dir(follow_symlinks=False):
                        if name_low not in skip_dirs and not name_low.startswith("."):
                            nc = os.path.normcase(entry.path)
                            if nc not in visited:
                                visited.add(nc)
                                queue.append((entry.path, depth + 1))
        except OSError:
            pass
    return None


class _ExclusiveServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = sys.platform != "win32"


def _render_portal_state_html(busy: bool, logs: list[str], models_count: int, requested_path: str, is_legacy: bool = False) -> bytes:
    """Render a clean, themed HTML waiting/empty-state page instead of a naked plain-text 404."""
    import html as _html

    last_log = _html.escape(logs[-1] if logs else "Ready.")
    req_esc = _html.escape(requested_path or "/portal/index.html")
    if busy:
        title = "Generating Documentation Portal..."
        badge = '<span class="pill busy"><span class="spin"></span> Scan in progress</span>'
        body = (
            "<p>Your Power BI workspace scan and interactive HTML portal build are currently running in the background. "
            "This page will open your documentation automatically the moment generation finishes.</p>"
            f'<div class="log-tail" id="liveTail">{last_log}</div>'
            '<div class="actions">'
            '<a class="btn sec" href="/">&larr; View Full Progress in 1. Scanner &amp; Setup</a>'
            "</div>"
        )
    elif is_legacy:
        title = "Clean v1.1 Scan Required (v1.0 Cache Detected)"
        badge = '<span class="pill">Upgrade Notice: v1.0 -> v1.1</span>'
        body = (
            "<p>A local scan cache from <b>Version 1.0</b> was found on this PC. Version 1.1 adds Slide-Over Report X-Ray wireframes, "
            "thin-report DAX measures, Unused Measure detection, and Dataflow Gen1/Gen2 M-lineage, which are not present in v1.0 snapshots.</p>"
            "<p>Open <b>1. Scanner &amp; Setup</b> and click <b>Start Clean for v1.1</b> (or run a fresh scan) to generate your complete v1.1 portal.</p>"
            '<div class="actions">'
            '<a class="btn pri" href="/">&larr; Go to 1. Scanner &amp; Setup (Start Clean)</a>'
            "</div>"
        )
    elif models_count > 0:
        title = "Model Page Moved or Replaced"
        badge = f'<span class="pill ok">{models_count} model(s) ready</span>'
        body = (
            f"<p>The requested page (<code>{req_esc}</code>) is not in the current catalog snapshot, "
            f"but your Documentation Portal has <b>{models_count} documented model(s)</b> ready to explore.</p>"
            '<div class="actions">'
            '<a class="btn pri" href="/portal/index.html">Open Documentation Portal Home &rarr;</a>'
            '<a class="btn sec" href="/">&larr; 1. Scanner &amp; Setup</a>'
            "</div>"
        )
    else:
        title = "No Documentation Portal Generated Yet"
        badge = '<span class="pill">Empty catalog (0 models)</span>'
        body = (
            "<p>Your local catalog is currently empty (clean slate). Sign in and scan one or more Power BI workspaces, "
            "or drop a local <code>.pbix</code> / <code>.pbip</code> / <code>.xlsx</code> file to generate your interactive portal.</p>"
            '<div class="actions">'
            '<a class="btn pri" href="/">&larr; Go to 1. Scanner &amp; Setup</a>'
            "</div>"
        )

    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title} - PBI Doc Generator v{__version__}</title>
  <style>
    :root {{
      --bg:#f4f7fb; --surface:#ffffff; --fg:#0f172a; --muted:#526077;
      --border:#dce3ee; --accent:#0b63ce; --accent-soft:#e8f1fd;
    }}
    [data-theme="dark"] {{
      --bg:#0b1120; --surface:#111827; --fg:#e5e7eb; --muted:#9ca3af;
      --border:#1f2937; --accent:#60a5fa; --accent-soft:rgba(59,130,246,0.16);
    }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; font-family:"Segoe UI",-apple-system,sans-serif; background:var(--bg); color:var(--fg); min-height:100vh; display:flex; flex-direction:column; }}
    header {{ background:linear-gradient(125deg,#072854 0%,#0b63ce 100%); color:#fff; padding:18px 28px; display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px; }}
    header h1 {{ margin:0; font-size:19px; font-weight:750; }}
    .switcher {{ display:inline-flex; background:rgba(255,255,255,0.14); padding:4px; border-radius:10px; border:1px solid rgba(255,255,255,0.24); gap:4px; }}
    .switcher a, .switcher span {{ padding:6px 12px; border-radius:7px; font-size:12.5px; font-weight:650; text-decoration:none; color:#fff; }}
    .switcher .act {{ background:#fff; color:#072854; font-weight:700; }}
    main {{ flex:1; display:flex; align-items:center; justify-content:center; padding:32px 20px; }}
    .card {{ max-width:600px; width:100%; background:var(--surface); border:1px solid var(--border); border-radius:16px; padding:28px 30px; box-shadow:0 8px 30px rgba(15,23,42,0.07); }}
    .card h2 {{ margin:12px 0 8px 0; font-size:21px; }}
    .card p {{ margin:0 0 18px 0; color:var(--muted); font-size:14px; line-height:1.55; }}
    .pill {{ display:inline-flex; align-items:center; gap:7px; padding:4px 11px; border-radius:999px; font-size:12px; font-weight:700; background:var(--accent-soft); color:var(--accent); }}
    .pill.ok {{ background:#dcfce7; color:#15803d; }}
    .spin {{ width:12px; height:12px; border:2px solid currentColor; border-right-color:transparent; border-radius:50%; display:inline-block; animation:sp .75s linear infinite; }}
    @keyframes sp {{ to {{ transform:rotate(360deg); }} }}
    .log-tail {{ font-family:Consolas,monospace; font-size:12px; padding:10px 12px; border-radius:8px; background:#0f172a; color:#e2e8f0; margin-bottom:18px; overflow-wrap:anywhere; }}
    .actions {{ display:flex; gap:10px; flex-wrap:wrap; }}
    .btn {{ display:inline-flex; align-items:center; gap:6px; padding:10px 16px; border-radius:9px; font-size:13.5px; font-weight:650; text-decoration:none; }}
    .btn.pri {{ background:var(--accent); color:#fff; }}
    [data-theme="dark"] .btn.pri {{ color:#0b1120; }}
    [data-theme="dark"] .pill.ok {{ background:#052e16; color:#4ade80; }}
    .btn.sec {{ background:var(--accent-soft); color:var(--accent); }}
  </style>
  <script>
    (function() {{
      try {{ var t = localStorage.getItem("pbidoc-v1-theme"); if (t) document.documentElement.setAttribute("data-theme", t); }} catch(e) {{}}
      var isBusy = {"true" if busy else "false"};
      if (isBusy) {{
        setInterval(async function() {{
          try {{
            var st = await (await fetch("/api/status")).json();
            var tail = document.getElementById("liveTail");
            if (tail && st.logs && st.logs.length) tail.textContent = st.logs[st.logs.length - 1];
            if (!st.busy && st.models_count > 0) {{
              window.location.href = "/portal/index.html";
            }} else if (!st.busy) {{
              window.location.reload();
            }}
          }} catch (e) {{}}
        }}, 1500);
      }}
    }})();
  </script>
</head>
<body>
  <header>
    <h1>Power BI Documentation &amp; Live Lineage Portal</h1>
    <div class="switcher">
      <a href="/">&larr; 1. Scanner &amp; Setup</a>
      <span class="act">2. Documentation Portal</span>
    </div>
  </header>
  <main>
    <div class="card">
      {badge}
      <h2>{title}</h2>
      {body}
    </div>
  </main>
</body>
</html>"""
    return page.encode("utf-8")


_PHASE_META = {
    "inventory": ("Inventory", "Reading Workspace Inventory & Datasource Bindings", 0.15),
    "models": ("Semantic Models", "Reading Semantic Model Definitions (TMDL)", 1.50),
    "reports": ("Report Layouts", "Reading Report Visual Layouts & Thin-Report DAX", 1.00),
    "dataflows": ("Dataflows", "Reading Dataflow Gen1/Gen2 M Definitions", 1.00),
    "fabric": ("Fabric Items", "Reading Fabric Notebooks & Lakehouse Tables", 0.60),
    "refresh": ("Refresh History", "Reading Refresh History & Schedules", 0.35),
    "model_size": ("Model Size", "Reading Model Size (Power BI Service)", 0.50),
    "portal": ("Build Portal", "Building Interactive Documentation & Lineage Portal", 0.08),
}


class StudioState:
    def __init__(self, catalog_dir: str | Path):
        self.store = CatalogStore(catalog_dir)
        self.logs: list[str] = [f"Studio initialized. Catalog directory: {self.store.root}"]
        self.auth = TokenProvider(mode="oauth", log_fn=self.log)
        self.busy = False
        self.last_scan_error = ""
        self._op_lock = threading.Lock()
        self._prog_lock = threading.Lock()
        self._models_mtime: float = -1.0
        self._models_count_cache: int = 0
        self._reports_count_cache: int = 0
        self._prog: dict = {}

    def start_scan_progress(
        self,
        workspaces_count: int,
        include_reports: bool,
        include_dataflows: bool,
        include_model_size: bool = False,
    ) -> None:
        order = ["inventory", "models"]
        if include_reports:
            order.append("reports")
        if include_dataflows:
            order.append("dataflows")
        order.append("fabric")
        order.append("refresh")
        if include_model_size:
            order.append("model_size")
        order.append("portal")
        with self._prog_lock:
            self._prog = {
                "started_at": time.time(),
                "finished_at": 0.0,
                "order": order,
                "current_phase": "inventory",
                "current_item": "Listing Power BI workspaces...",
                "counts_known": False,
                "max_pct": 1.0,
                "counts": {
                    "workspaces": max(1, workspaces_count),
                    "models": 0,
                    "reports": 0,
                    "dataflows": 0,
                },
                "phases": {
                    k: {"done": 0, "total": 1 if k in ("inventory", "portal") else 0, "status": "active" if k == "inventory" else "pending"}
                    for k in order
                },
            }

    def update_scan_progress(self, evt: dict) -> None:
        with self._prog_lock:
            if not self._prog:
                return
            phase = str(evt.get("phase") or self._prog["current_phase"])
            order: list[str] = self._prog["order"]
            phases: dict[str, dict] = self._prog["phases"]

            if evt.get("event") == "counts":
                m_tot = int(evt.get("models_total") or 0)
                r_tot = int(evt.get("reports_total") or 0)
                df_tot = int(evt.get("dataflows_total") or 0)
                ws_tot = int(evt.get("workspaces_total") or self._prog["counts"]["workspaces"])
                self._prog["counts"] = {"workspaces": ws_tot, "models": m_tot, "reports": r_tot, "dataflows": df_tot}
                self._prog["counts_known"] = True
                if "models" in phases and phases["models"]["status"] == "pending":
                    phases["models"]["total"] = m_tot
                if "reports" in phases and phases["reports"]["status"] == "pending":
                    phases["reports"]["total"] = r_tot
                if "dataflows" in phases and phases["dataflows"]["status"] == "pending":
                    phases["dataflows"]["total"] = df_tot
                if "refresh" in phases and phases["refresh"]["status"] == "pending":
                    phases["refresh"]["total"] = m_tot
                if "model_size" in phases and phases["model_size"]["status"] == "pending":
                    phases["model_size"]["total"] = m_tot
                if "portal" in phases and phases["portal"]["status"] == "pending":
                    phases["portal"]["total"] = max(1, m_tot * 2)

            if phase in phases:
                p_idx = order.index(phase)
                for prev_k in order[:p_idx]:
                    prev_p = phases[prev_k]
                    prev_p["status"] = "done"
                    prev_p["done"] = prev_p["total"]
                cur_p = phases[phase]
                cur_p["status"] = "active"
                if "total" in evt and evt["total"] is not None:
                    cur_p["total"] = int(evt["total"])
                if "done" in evt and evt["done"] is not None:
                    cur_p["done"] = min(max(0, int(evt["done"])), max(int(evt["done"]), cur_p["total"]))
                self._prog["current_phase"] = phase

            if evt.get("item"):
                self._prog["current_item"] = str(evt["item"])

    def finish_scan_progress(self, ok: bool = True) -> None:
        with self._prog_lock:
            if not self._prog:
                return
            self._prog["finished_at"] = time.time()
            if ok:
                self._prog["max_pct"] = 100.0
                for p in self._prog["phases"].values():
                    p["status"] = "done"
                    p["done"] = p["total"]

    def get_scan_progress_snapshot(self) -> dict:
        with self._prog_lock:
            if not self._prog:
                return {}
            pr = self._prog
            now = pr["finished_at"] or time.time()
            elapsed = max(0.0, now - pr["started_at"])
            order: list[str] = pr["order"]
            phases: dict[str, dict] = pr["phases"]
            cur_k = pr["current_phase"]
            p_idx = (order.index(cur_k) + 1) if cur_k in order else 1
            _, p_title, _ = _PHASE_META.get(cur_k, ("Scan", "Scanning...", 1.0))

            w_total = 0.0
            w_done = 0.0
            for k in order:
                w = _PHASE_META[k][2]
                tot = max(0, int(phases[k]["total"]))
                dn = max(0, min(tot, int(phases[k]["done"]))) if tot > 0 else 0
                w_total += tot * w
                w_done += dn * w

            eta_sec: int | None = None
            if pr["finished_at"] and pr["max_pct"] >= 100.0:
                pct = 100.0
            elif not pr["counts_known"] or w_total <= 0.0:
                pct = pr["max_pct"]
            else:
                raw_pct = min(99.4, max(1.0, (w_done / w_total) * 100.0))
                pr["max_pct"] = max(pr["max_pct"], round(raw_pct, 1))
                pct = pr["max_pct"]
                if elapsed >= 3.0 and w_done >= 1.2 and w_done < w_total:
                    rate = w_done / elapsed
                    if rate > 0.01:
                        eta_sec = max(1, int(round((w_total - w_done) / rate)))

            stages_out = []
            for k in order:
                lbl = _PHASE_META[k][0]
                ph = phases[k]
                st_s = ph["status"]
                tot_s = ph["total"]
                dn_s = ph["done"]
                if k == "portal":
                    # Portal total is 2x models (analyze + HTML); display model count cleanly
                    disp_tot = max(0, pr["counts"].get("models", 0))
                    disp_dn = min(disp_tot, dn_s // 2) if disp_tot else 0
                    det = f"{disp_dn}/{disp_tot}" if st_s == "active" and disp_tot else (str(disp_tot) if st_s == "done" and disp_tot else "")
                else:
                    det = f"{dn_s}/{tot_s}" if st_s == "active" and tot_s > 0 else (str(tot_s) if tot_s > 0 else "")
                stages_out.append({"key": k, "label": lbl, "status": st_s, "detail": det})

            cur_ph = phases.get(cur_k, {"done": 0, "total": 0})
            p_done = cur_ph["done"]
            p_cnt = cur_ph["total"]
            if cur_k == "portal" and pr["counts"].get("models", 0) > 0:
                p_cnt = pr["counts"]["models"]
                p_done = min(p_cnt, max(1, (cur_ph["done"] + 1) // 2)) if cur_ph["done"] > 0 else 0

            return {
                "percent": pct,
                "elapsed_sec": round(elapsed, 1),
                "eta_sec": eta_sec,
                "phase_index": p_idx,
                "phase_total": len(order),
                "phase_key": cur_k,
                "phase_title": p_title,
                "phase_done": p_done,
                "phase_count": p_cnt,
                "current_item": pr["current_item"],
                "counts": dict(pr["counts"]),
                "stages": stages_out,
            }

    def invalidate_cache(self) -> None:
        self._models_mtime = -1.0
        self._models_count_cache = 0
        self._reports_count_cache = 0

    def _refresh_counts_cache(self) -> None:
        try:
            sf = self.store.state_file
            if not sf.exists():
                self._models_count_cache = 0
                self._reports_count_cache = 0
                self._models_mtime = -1.0
                return
            mt = sf.stat().st_mtime
            if mt != self._models_mtime:
                scoped = self.store.load_scoped()
                self._models_count_cache = len(scoped.get("models", {}))
                self._reports_count_cache = len(scoped.get("reports", {}))
                self._models_mtime = mt
        except Exception:
            pass

    def get_models_count(self) -> int:
        self._refresh_counts_cache()
        return self._models_count_cache

    def get_reports_count(self) -> int:
        self._refresh_counts_cache()
        return self._reports_count_cache

    def log(self, msg: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self.logs.append(f"[{stamp}] {msg}")
        if len(self.logs) > 200:
            self.logs = self.logs[-200:]


def create_studio_server(catalog_dir: str | Path, host: str = "127.0.0.1", port: int = 8765) -> tuple[http.server.ThreadingHTTPServer, StudioState]:
    state = StudioState(catalog_dir)
    init_leg = state.store.legacy_schema_info()
    if init_leg["is_legacy"]:
        state.log(
            f"[v1.1 Upgrade Notice] Detected legacy v{init_leg['schema_version']} catalog cache "
            f"({init_leg['models_count']} model(s)). Start from a clean state before running your first v1.1 scan."
        )
    elif state.store.state_file.exists() and state.get_models_count() > 0:
        try:
            generate_portal(state.store)
        except Exception:
            pass

    def _ensure_clean_if_legacy() -> None:
        leg_now = state.store.legacy_schema_info()
        if leg_now["is_legacy"]:
            bak = state.store.archive_legacy_and_clear()
            state.invalidate_cache()
            state.log(
                f"Archived legacy v{leg_now['schema_version']} state to "
                f"{bak.name if bak else 'backup'} and initialized a clean v1.1 catalog."
            )

    mcp_args = (
        ["mcp", "--catalog", str(state.store.root)]
        if getattr(sys, "frozen", False)
        else ["-m", "pbi_catalog.cli", "mcp", "--catalog", str(state.store.root)]
    )
    vscode_mcp_cfg = json.dumps(
        {
            "servers": {
                "pbi-doc-generator": {
                    "type": "stdio",
                    "command": sys.executable,
                    "args": mcp_args,
                }
            }
        },
        indent=2,
    )
    mcp_servers_cfg = json.dumps(
        {
            "mcpServers": {
                "pbi-doc-generator": {
                    "command": sys.executable,
                    "args": mcp_args,
                }
            }
        },
        indent=2,
    )
    cli_args_quoted = " ".join(f'"{a}"' if " " in a else a for a in mcp_args)
    claude_code_snippet = (
        "# Recommended global CLI install (PyPI):\n"
        "pip install pbi-doc-generator\n"
        f'claude mcp add pbi-doc-generator -- pbi-doc-generator mcp --catalog "{state.store.root}"\n\n'
        "# Or invoke this Studio runtime directly:\n"
        f'claude mcp add pbi-doc-generator -- "{sys.executable}" {cli_args_quoted}'
    )
    mcp_clients_payload = {
        "vscode": {
            "target_path": ".vscode/mcp.json",
            "hint_html": "VS Code Copilot uses top-level <code>servers</code> with <code>type: stdio</code> &bull; Global CLI: <code>pip install pbi-doc-generator</code>",
            "snippet": vscode_mcp_cfg,
        },
        "claude": {
            "target_path": "%APPDATA%\\Claude\\claude_desktop_config.json",
            "hint_html": "macOS: <code>~/Library/Application Support/Claude/claude_desktop_config.json</code> &bull; Global CLI: <code>pip install pbi-doc-generator</code>",
            "snippet": mcp_servers_cfg,
        },
        "cursor": {
            "target_path": "~/.cursor/mcp.json",
            "hint_html": "Restart Cursor or reload MCP servers after saving &bull; Global CLI: <code>pip install pbi-doc-generator</code>",
            "snippet": mcp_servers_cfg,
        },
        "claude_code": {
            "target_path": "Run in terminal (Claude Code CLI)",
            "hint_html": "Install globally with <code>pip install pbi-doc-generator</code> to use <code>pbi-doc-generator mcp</code> anywhere",
            "snippet": claude_code_snippet,
        },
        "antigravity": {
            "target_path": "mcp_config.json",
            "hint_html": "Add under your Antigravity MCP servers config &bull; Global CLI: <code>pip install pbi-doc-generator</code>",
            "snippet": mcp_servers_cfg,
        },
    }
    mcp_clients_json = json.dumps(mcp_clients_payload, ensure_ascii=False).replace("<", "\\u003c")
    mcp_cfg = vscode_mcp_cfg

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def _json(self, payload: dict, code: int = 200) -> None:
            safe_payload = dict(payload)
            if safe_payload.get("ok") is False:
                safe_payload.setdefault("error_code", "ERR_OPERATION")
                if "error" in safe_payload:
                    safe_payload["error"] = mask_secrets(str(safe_payload["error"]))
            raw = json.dumps(safe_payload, ensure_ascii=False).encode("utf-8")
            try:
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            except (ConnectionAbortedError, BrokenPipeError, ConnectionResetError):
                pass

        def _send_html_error(self, err_code: str, message: str, status: int = 500) -> None:
            safe_msg = (
                mask_secrets(message)
                .replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
            )
            page = (
                "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
                "<title>Studio Error</title>"
                "<style>body{font-family:system-ui,-apple-system,sans-serif;background:#f8fafc;color:#0f172a;"
                "display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;padding:24px}"
                ".card{max-width:560px;background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:28px;"
                "box-shadow:0 10px 25px rgba(15,23,42,0.06)}"
                ".code{display:inline-block;background:#fee2e2;color:#991b1b;font-weight:700;font-size:12px;"
                "padding:3px 9px;border-radius:999px;margin-bottom:10px}"
                "a.btn{display:inline-block;margin-top:16px;padding:9px 16px;background:#0b63ce;color:#fff;"
                "text-decoration:none;border-radius:8px;font-weight:600;font-size:13.5px}</style></head>"
                f"<body><div class='card'><span class='code'>{err_code}</span>"
                "<h2 style='margin:0 0 8px 0;font-size:18px'>Something went wrong, but Studio is still running</h2>"
                f"<p style='margin:0;color:#475569;font-size:13.5px;line-height:1.5'>{safe_msg}</p>"
                "<a class='btn' href='/'>&larr; Return to Studio</a></div></body></html>"
            ).encode("utf-8")
            try:
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)
            except (ConnectionAbortedError, BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self) -> None:  # noqa: N802
            try:
                self._handle_get()
            except (ConnectionAbortedError, BrokenPipeError, ConnectionResetError):
                pass
            except Exception as exc:
                err_code = f"ERR_{type(exc).__name__.upper()}"
                state.log(f"Handled GET error [{err_code}] on {self.path}: {mask_secrets(str(exc))}")
                if self.path.startswith("/api/"):
                    self._json({"ok": False, "error_code": err_code, "error": f"[{err_code}] {exc}"}, code=500)
                else:
                    self._send_html_error(err_code, str(exc), status=500)

        def _handle_get(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/favicon.ico":
                svg_ico = (
                    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
                    b'<rect width="32" height="32" rx="7" fill="#0b63ce"/>'
                    b'<rect x="7" y="16" width="4" height="10" rx="1.5" fill="#fff"/>'
                    b'<rect x="14" y="11" width="4" height="15" rx="1.5" fill="#93c5fd"/>'
                    b'<rect x="21" y="6" width="4" height="20" rx="1.5" fill="#fff"/>'
                    b'</svg>'
                )
                self.send_response(200)
                self.send_header("Content-Type", "image/svg+xml")
                self.send_header("Content-Length", str(len(svg_ico)))
                self.end_headers()
                self.wfile.write(svg_ico)
                return

            if parsed.path in ("/", "/index.html"):
                html = (
                    STUDIO_HTML.replace("{{CATALOG_DIR}}", str(state.store.root))
                    .replace("{{MCP_JSON}}", mcp_cfg)
                    .replace("{{MCP_CLIENTS_JSON}}", mcp_clients_json)
                    .replace("{{STUDIO_INTRO_STRIP}}", render_intro_strip_html("studio"))
                    .replace("{{HELP_DATA_JS}}", render_help_data_js())
                )
                raw = html.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if parsed.path == "/guide.html":
                raw_g = render_guide_html(__version__, home_href="/", css_href="/assets/portal.css").encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(raw_g)))
                self.end_headers()
                self.wfile.write(raw_g)
                return

            if parsed.path == "/assets/portal.css":
                raw_css = (PORTAL_CSS + "\n" + V11_WIDGETS_CSS).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/css; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(raw_css)))
                self.end_headers()
                self.wfile.write(raw_css)
                return

            if parsed.path == "/api/mcp-selftest":
                try:
                    from .mcp_server import CatalogMcpEngine, handle_jsonrpc_message

                    engine = CatalogMcpEngine(state.store)
                    init_resp = handle_jsonrpc_message(engine, {"jsonrpc": "2.0", "id": 1, "method": "initialize"})
                    tools_resp = handle_jsonrpc_message(engine, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
                    prompts_resp = handle_jsonrpc_message(engine, {"jsonrpc": "2.0", "id": 3, "method": "prompts/list"})
                    init_res = (init_resp or {}).get("result") or {}
                    tools_list = ((tools_resp or {}).get("result") or {}).get("tools") or []
                    prompts_list = ((prompts_resp or {}).get("result") or {}).get("prompts") or []
                    self._json(
                        {
                            "ok": True,
                            "protocol_version": init_res.get("protocolVersion", ""),
                            "server_info": init_res.get("serverInfo") or {},
                            "tools_count": len(tools_list),
                            "prompts_count": len(prompts_list),
                            "catalog_models": state.get_models_count(),
                            "catalog_reports": state.get_reports_count(),
                        }
                    )
                except Exception as exc:
                    self._json({"ok": False, "error": str(exc)}, code=500)
                return

            if parsed.path == "/api/skill-md":
                qs = urllib.parse.parse_qs(parsed.query)
                want_dl = (qs.get("download", ["0"])[0] or "0").strip() in ("1", "true", "yes")
                meipass = getattr(sys, "_MEIPASS", None)
                candidates = [
                    Path(__file__).resolve().parent / "resources" / "SKILL.md",
                    Path(__file__).resolve().parent.parent / "SKILL.md",
                ]
                if meipass:
                    candidates.insert(0, Path(meipass) / "pbi_catalog" / "resources" / "SKILL.md")
                    candidates.append(Path(meipass) / "SKILL.md")
                chosen_skill = next((p for p in candidates if p.is_file()), None)
                if chosen_skill is None:
                    self._json({"ok": False, "error": "SKILL.md not found in package resources."}, code=404)
                    return
                skill_bytes = chosen_skill.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/markdown; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                if want_dl:
                    self.send_header("Content-Disposition", 'attachment; filename="SKILL.md"')
                self.send_header("Content-Length", str(len(skill_bytes)))
                self.end_headers()
                self.wfile.write(skill_bytes)
                return

            if parsed.path == "/api/status":
                leg_info = state.store.legacy_schema_info()
                m_cnt = state.get_models_count()
                r_cnt = state.get_reports_count()
                portal_ready = bool(not leg_info["is_legacy"] and m_cnt > 0 and (state.store.portal_dir / "index.html").is_file())
                self._json(
                    {
                        "auth": state.auth.status(),
                        "busy": state.busy,
                        "scan_progress": state.get_scan_progress_snapshot(),
                        "last_scan_error": state.last_scan_error,
                        "models_count": m_cnt,
                        "reports_count": r_cnt,
                        "portal_ready": portal_ready,
                        "legacy_catalog": leg_info,
                        "logs": state.logs[-80:],
                    }
                )
                return

            if parsed.path == "/api/export-site":
                qs = urllib.parse.parse_qs(parsed.query)
                fmt = (qs.get("format", ["single"])[0] or "single").strip().lower()
                model_slug = (qs.get("model", [""])[0] or "").strip()
                anon = (qs.get("anonymous", ["0"])[0] or "0").strip() in ("1", "true", "yes")
                inc_aspx = (qs.get("aspx", ["0"])[0] or "0").strip() in ("1", "true", "yes")
                exports_dir = (state.store.root / "_exports").resolve()
                exports_dir.mkdir(parents=True, exist_ok=True)
                stamp = time.strftime("%Y%m%d_%H%M")
                is_single = fmt != "zip"
                ext = ".aspx" if (is_single and inc_aspx) else (".html" if is_single else ".zip")
                if model_slug:
                    safe_slug = "".join(c if c.isalnum() or c in "-_" else "_" for c in model_slug)[:80]
                    fname = f"PBI_Model_{safe_slug}_{stamp}{ext}"
                else:
                    fname = (
                        f"PBI_Documentation_Portal_SharePoint_{stamp}{ext}"
                        if is_single
                        else f"PBI_Documentation_Portal_Bundle_{stamp}.zip"
                    )
                out_file = exports_dir / fname
                try:
                    if model_slug:
                        built = build_single_model_export(
                            state.store,
                            model_slug,
                            out_file,
                            anonymous=anon,
                            as_aspx=inc_aspx,
                            log_fn=state.log,
                        )
                    else:
                        built = build_site_export(
                            state.store,
                            out_file,
                            anonymous=anon,
                            include_aspx=inc_aspx,
                            log_fn=state.log,
                            single_file_only=is_single,
                        )
                    payload_bytes = built.read_bytes()
                    ctype = "text/html; charset=utf-8" if is_single else "application/zip"
                    self.send_response(200)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Disposition", f'attachment; filename="{built.name}"')
                    self.send_header("Content-Length", str(len(payload_bytes)))
                    self.end_headers()
                    self.wfile.write(payload_bytes)
                except Exception as exc:
                    state.log(f"Export error: {exc}")
                    self._json({"ok": False, "error": str(exc)}, code=500)
                finally:
                    try:
                        out_file.unlink(missing_ok=True)
                    except Exception:
                        pass
                return

            if parsed.path == "/portal" or parsed.path.startswith("/portal/"):
                rel = parsed.path[len("/portal"):].lstrip("/") or "index.html"
                leg_portal = state.store.legacy_schema_info()
                portal_root = (state.store.root / "portal").resolve()
                target = (portal_root / rel).resolve()
                if (
                    not leg_portal["is_legacy"]
                    and state.get_models_count() > 0
                    and target.is_relative_to(portal_root)
                    and target.is_file()
                ):
                    ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
                    data = target.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if rel.endswith(".html") or "." not in Path(rel).name:
                    raw_state = _render_portal_state_html(
                        busy=state.busy,
                        logs=state.logs,
                        models_count=state.get_models_count(),
                        requested_path=parsed.path,
                        is_legacy=bool(leg_portal["is_legacy"]),
                    )
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(raw_state)))
                    self.end_headers()
                    self.wfile.write(raw_state)
                    return
                self.send_response(404)
                self.end_headers()
                return

            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:  # noqa: N802
            try:
                self._handle_post()
            except (ConnectionAbortedError, BrokenPipeError, ConnectionResetError):
                pass
            except Exception as exc:
                err_code = f"ERR_{type(exc).__name__.upper()}"
                state.log(f"Handled POST error [{err_code}] on {self.path}: {mask_secrets(str(exc))}")
                self._json({"ok": False, "error_code": err_code, "error": f"[{err_code}] {exc}"}, code=500)

        def _handle_post(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            try:
                length = max(0, int(self.headers.get("Content-Length") or "0"))
            except ValueError:
                self._json({"ok": False, "error_code": "ERR_BAD_CONTENT_LENGTH", "error": "Invalid Content-Length header."}, code=400)
                return

            if parsed.path == "/api/upload-local-file":
                raw_bytes = self.rfile.read(length) if length else b""
                qs = urllib.parse.parse_qs(parsed.query)
                safe_name = Path(qs.get("name", ["model.pbix"])[0]).name

                if safe_name.lower().endswith(".pbip"):
                    real_pbip = _locate_local_pbip_on_disk(safe_name, raw_bytes)
                    if not real_pbip:
                        self._json(
                            {
                                "ok": False,
                                "needs_folder": True,
                                "error": (
                                    f"Could not automatically locate the companion .SemanticModel folder for '{safe_name}' "
                                    "(browser hides network/deep folder paths). Click 'Select Project Folder...' to choose its folder."
                                ),
                            }
                        )
                        return
                    try:
                        _ensure_clean_if_legacy()
                        meta = WorkspaceScanner.register_local_any(state.store, str(real_pbip))
                        state.invalidate_cache()
                        idx = generate_portal(state.store)
                        state.log(f"Imported PBIP '{meta.get('name', safe_name)}' from {real_pbip}: {idx}")
                        self._json({"ok": True, "model_name": meta.get("name", real_pbip.stem), "output": str(idx)})
                    except Exception as exc:
                        state.log(f"PBIP import error: {exc}")
                        self._json({"ok": False, "error": str(exc)})
                    return

                staging_root = (state.store.root / "_staged_imports").resolve()
                staged_file = staging_root / safe_name
                try:
                    if Path(safe_name).suffix.lower() not in (".pbix", ".xlsx", ".xlsm", ".bim", ".tmdl"):
                        raise ValueError(f"Unsupported file format '{safe_name}'. Select a .pbix, .pbip, or .xlsx file.")
                    _ensure_clean_if_legacy()
                    staging_root.mkdir(parents=True, exist_ok=True)
                    staged_file.write_bytes(raw_bytes)
                    meta = WorkspaceScanner.register_local_any(state.store, str(staged_file))
                    state.invalidate_cache()
                    idx = generate_portal(state.store)
                    state.log(f"Imported '{meta.get('name', safe_name)}' into Portal: {idx}")
                    self._json({"ok": True, "model_name": meta.get("name", staged_file.stem), "output": str(idx)})
                except Exception as exc:
                    state.log(f"File upload import error: {exc}")
                    self._json({"ok": False, "error": str(exc)})
                finally:
                    try:
                        staged_file.unlink(missing_ok=True)
                    except Exception:
                        pass
                return

            try:
                raw_post = self.rfile.read(length) if length else b""
                body = json.loads(raw_post.decode("utf-8") or "{}") if raw_post else {}
                if not isinstance(body, dict):
                    raise ValueError("JSON body must be an object")
            except (UnicodeDecodeError, ValueError) as exc:
                self._json({"ok": False, "error_code": "ERR_BAD_JSON", "error": f"Invalid JSON request payload: {exc}"}, code=400)
                return

            if parsed.path == "/api/upload-local-folder":
                files_list = body.get("files") or []
                if not files_list:
                    self._json({"ok": False, "error": "No Power BI project metadata files provided."}, code=400)
                    return
                _ensure_clean_if_legacy()
                staging_root = (state.store.root / "_staged_imports").resolve()
                if staging_root.exists():
                    shutil.rmtree(staging_root, ignore_errors=True)
                staging_root.mkdir(parents=True, exist_ok=True)
                try:
                    top_folder_name = ""
                    for item in files_list:
                        rel_str = str(item.get("path") or "").replace("\\", "/").lstrip("/")
                        if not rel_str or ".." in rel_str.split("/"):
                            continue
                        if not top_folder_name:
                            top_folder_name = rel_str.split("/")[0]
                        dest = (staging_root / rel_str).resolve()
                        if not dest.is_relative_to(staging_root):
                            continue
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_text(str(item.get("content") or ""), encoding="utf-8")

                    target_root = (staging_root / top_folder_name) if top_folder_name else staging_root
                    has_fabric_dirs = bool(
                        target_root.name.endswith((".Notebook", ".Lakehouse", ".Warehouse"))
                        or list(target_root.rglob("*.Notebook"))
                        or list(target_root.rglob("*.Lakehouse"))
                        or list(target_root.rglob("*.Warehouse"))
                    )
                    sem_dirs = sorted(target_root.rglob("*.SemanticModel"))
                    imported_names: list[str] = []
                    if has_fabric_dirs:
                        meta = WorkspaceScanner.register_local_any(state.store, str(target_root))
                        imported_names.append(meta.get("name", target_root.name))
                    elif sem_dirs:
                        for sdir in sem_dirs:
                            meta = WorkspaceScanner.register_local_any(state.store, str(sdir))
                            imported_names.append(meta.get("name", sdir.stem))
                    else:
                        meta = WorkspaceScanner.register_local_any(state.store, str(target_root))
                        imported_names.append(meta.get("name", target_root.name))

                    state.invalidate_cache()
                    idx = generate_portal(state.store)
                    joined = ", ".join(imported_names)
                    state.log(f"Imported '{joined}' into Portal: {idx}")
                    self._json({"ok": True, "model_name": joined, "output": str(idx)})
                except Exception as exc:
                    state.log(f"Folder upload import error: {exc}")
                    self._json({"ok": False, "error": str(exc)})
                finally:
                    shutil.rmtree(staging_root, ignore_errors=True)
                return

            if parsed.path == "/api/reset-catalog":
                with state._op_lock:
                    if state.busy:
                        self._json({"ok": False, "error": "Cannot reset catalog while a scan is running."})
                        return
                    if state.store.legacy_schema_info()["is_legacy"]:
                        bak = state.store.archive_legacy_and_clear()
                        state.log(f"Archived legacy v1.0 catalog to {bak.name if bak else 'backup'} and cleared cache.")
                    else:
                        state.store.clear()
                        state.log("Catalog cleared (clean slate: 0 models).")
                    state.invalidate_cache()
                    state.last_scan_error = ""
                self._json({"ok": True, "models_count": 0})
                return

            if parsed.path == "/api/publish-sharepoint":
                target_url = str(body.get("target_url") or "").strip()
                scope = str(body.get("scope") or "catalog").strip().lower()
                model_slug = str(body.get("model_slug") or "").strip()
                anon = bool(body.get("anonymous"))
                use_aspx = bool(body.get("aspx"))
                if not target_url:
                    self._json({"ok": False, "error": "Please provide a SharePoint Document Library URL."})
                    return
                exports_dir = (state.store.root / "_exports").resolve()
                exports_dir.mkdir(parents=True, exist_ok=True)
                ext = ".aspx" if use_aspx else ".html"
                if scope == "model" and model_slug:
                    safe_slug = "".join(c if c.isalnum() or c in "-_" else "_" for c in model_slug)[:80]
                    out_file = exports_dir / f"{safe_slug}_Documentation{ext}"
                else:
                    out_file = exports_dir / f"PBI_Documentation_Portal{ext}"
                try:
                    if scope == "model" and model_slug:
                        built = build_single_model_export(
                            state.store,
                            model_slug,
                            out_file,
                            anonymous=anon,
                            as_aspx=use_aspx,
                            log_fn=state.log,
                        )
                    else:
                        built = build_site_export(
                            state.store,
                            out_file,
                            anonymous=anon,
                            include_aspx=use_aspx,
                            log_fn=state.log,
                            single_file_only=True,
                        )
                        if use_aspx:
                            aspx_cand = built.with_suffix(".aspx")
                            if aspx_cand.exists():
                                built = aspx_cand
                    res = publish_file_to_sharepoint(built, target_url, log_fn=state.log)
                    self._json(res)
                except Exception as exc:
                    state.log(f"SharePoint publish failed: {exc}")
                    self._json({"ok": False, "error": str(exc)})
                finally:
                    try:
                        out_file.unlink(missing_ok=True)
                        out_file.with_suffix(".aspx").unlink(missing_ok=True)
                    except Exception:
                        pass
                return

            if parsed.path == "/api/sign-out":
                state.auth.sign_out()
                state.log("Signed out from Power BI session.")
                self._json({"ok": True})
                return

            if parsed.path == "/api/cancel-auth":
                state.auth.cancel_pending()
                state.log("Sign-in cancelled by user.")
                self._json({"ok": True})
                return

            if parsed.path == "/api/connect":
                try:
                    req_mode = str(body.get("mode", "oauth") or "oauth").lower()
                    open_br = bool(body.get("open_browser", True))
                    state.auth.get_token(force_refresh=True, mode_override=req_mode, open_browser=open_br)
                    state.log(f"Connected successfully ({state.auth.status().get('principal') or state.auth.mode}).")
                    self._json({"ok": True, "status": state.auth.status()})
                except Exception as exc:
                    msg_txt = str(exc)
                    if "cancelled" in msg_txt.lower():
                        self._json({"ok": False, "cancelled": True, "error": "Sign-in cancelled."})
                        return
                    state.log(f"Sign-in failed: {msg_txt}")
                    self._json({"ok": False, "error": msg_txt})
                return

            if parsed.path == "/api/workspaces":
                try:
                    client = PowerBiReadOnlyClient(state.auth)
                    caps = {}
                    try:
                        for c in client.pbi_get_list("capacities"):
                            caps[c["id"]] = c.get("sku", "")
                    except Exception:
                        pass
                    groups = client.pbi_get_list("groups?$top=5000")
                    ws = [
                        {
                            "id": g["id"],
                            "name": (g.get("name") or ""),
                            "sku": caps.get(g.get("capacityId", ""), "Dedicated" if g.get("isOnDedicatedCapacity") else "Pro"),
                        }
                        for g in sorted(groups, key=lambda x: (x.get("name") or "").lower())
                    ]
                    state.log(f"Loaded {len(ws)} visible workspace(s).")
                    self._json({"ok": True, "workspaces": ws})
                except Exception as exc:
                    self._json({"ok": False, "error": str(exc)})
                return

            if parsed.path == "/api/scan":
                ws_ids = body.get("workspace_ids") or None
                inc_rep = bool(body.get("include_reports", True))
                inc_df = bool(body.get("include_dataflows", True))
                inc_model_size = bool(body.get("include_model_size", False))
                with state._op_lock:
                    if state.busy:
                        self._json({"ok": False, "error": "A scan is already running."})
                        return
                    state.busy = True
                    state.last_scan_error = ""
                    state.start_scan_progress(
                        workspaces_count=len(ws_ids) if ws_ids else 1,
                        include_reports=inc_rep,
                        include_dataflows=inc_df,
                        include_model_size=inc_model_size,
                    )

                def _worker() -> None:
                    scan_ok = False
                    try:
                        if state.store.legacy_schema_info()["is_legacy"]:
                            _ensure_clean_if_legacy()
                        elif body.get("clean_catalog"):
                            state.store.clear()
                            state.invalidate_cache()
                            state.log("Cleared previous catalog cache (clean slate enabled).")
                        client = PowerBiReadOnlyClient(state.auth, log_fn=state.log)
                        scanner = WorkspaceScanner(
                            client,
                            state.store,
                            log_fn=state.log,
                            progress_fn=state.update_scan_progress,
                        )
                        refresh_flag = bool(body.get("refresh"))
                        follow_outside = bool(body.get("follow_outside", False))
                        pro_export_fallback = bool(body.get("pro_export_fallback", False))
                        scanner.scan_inventory(workspace_ids=ws_ids)
                        scanner.scan_model_definitions(
                            workspace_ids=ws_ids,
                            refresh=refresh_flag,
                            include_access=bool(body.get("include_access")),
                            pro_export_fallback=pro_export_fallback,
                        )
                        if inc_rep:
                            scanner.scan_report_definitions(
                                workspace_ids=ws_ids,
                                refresh=refresh_flag,
                                follow_shared_models=follow_outside,
                            )
                        if inc_df:
                            scanner.scan_dataflow_definitions(
                                workspace_ids=ws_ids,
                                refresh=refresh_flag,
                                follow_outside=follow_outside,
                            )
                        try:
                            scanner.scan_fabric_notebooks_and_tables(
                                workspace_ids=ws_ids,
                                refresh=refresh_flag,
                            )
                        except Exception as fab_exc:
                            state.log(f"Fabric notebooks/tables scan skipped: {mask_secrets(str(fab_exc))[:160]}")
                        try:
                            scanner.scan_refresh_telemetry(
                                workspace_ids=ws_ids,
                            )
                        except Exception as ref_exc:
                            state.log(f"Refresh telemetry scan skipped: {mask_secrets(str(ref_exc))[:160]}")
                        if inc_model_size:
                            try:
                                scanner.scan_service_model_sizes(
                                    workspace_ids=ws_ids,
                                )
                            except Exception as sz_exc:
                                state.log(f"Service model size scan skipped: {mask_secrets(str(sz_exc))[:160]}")
                        state.invalidate_cache()
                        state.log("Building interactive HTML documentation & lineage portal...")
                        state.update_scan_progress({"phase": "portal", "done": 0, "item": "Analyzing semantic models..."})
                        idx = generate_portal(
                            state.store,
                            anonymous=bool(body.get("anonymous")),
                            progress_fn=lambda dn, tot, itm: state.update_scan_progress(
                                {"phase": "portal", "done": dn, "total": tot, "item": itm}
                            ),
                        )
                        scan_ok = True
                        state.log(f"Portal ready! Click 'Open Documentation Portal' ({idx})")
                    except Exception as exc:
                        state.last_scan_error = str(exc)
                        state.log(f"Scan error: {exc}")
                    finally:
                        state.finish_scan_progress(ok=scan_ok)
                        state.invalidate_cache()
                        state.busy = False

                threading.Thread(target=_worker, daemon=True).start()
                self._json({"ok": True})
                return

            if parsed.path == "/api/portal":
                try:
                    idx = generate_portal(state.store, anonymous=bool(body.get("anonymous")))
                    self._json({"ok": True, "index": str(idx)})
                except Exception as exc:
                    self._json({"ok": False, "error": str(exc)})
                return

            if parsed.path == "/api/import-local":
                p = Path(body.get("path", "")).expanduser()
                try:
                    if not str(body.get("path", "")).strip() or not p.exists():
                        raise FileNotFoundError(f"Path not found: {p}")
                    _ensure_clean_if_legacy()
                    meta = WorkspaceScanner.register_local_any(state.store, str(p))
                    state.invalidate_cache()
                    idx = generate_portal(state.store)
                    state.log(f"Imported '{meta.get('name', p.name)}' into Portal: {idx}")
                    self._json({"ok": True, "model_name": meta.get("name", p.stem), "output": str(idx)})
                except Exception as exc:
                    state.log(f"Local import error: {exc}")
                    self._json({"ok": False, "error": str(exc)})
                return

            self._json({"ok": False, "error": f"Unknown API endpoint: {parsed.path}"}, code=404)

    httpd: http.server.ThreadingHTTPServer | None = None
    last_err: Exception | None = None
    candidates = [0] if port == 0 else [port + i for i in range(16)]
    for cand in candidates:
        try:
            httpd = _ExclusiveServer((host, cand), Handler)
            break
        except OSError as exc:
            last_err = exc
    if httpd is None:
        raise last_err or OSError(f"Could not bind Studio server near {host}:{port}")
    return httpd, state


def run_web_studio(catalog_dir: str | Path, host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True) -> None:
    httpd, _ = create_studio_server(catalog_dir, host=host, port=port)
    actual_port = httpd.server_address[1]
    url = f"http://{host}:{actual_port}"
    print(f"Power BI Documentation Studio running at {url}")
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down Studio.")
    finally:
        httpd.server_close()
