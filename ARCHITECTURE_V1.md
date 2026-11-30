# PBI Doc Generator v1.2 - Technical Architecture

## 1. Product Vision
**PBI Doc Generator v1.2** is a **Zero-Admin Power BI & Microsoft Fabric Architecture Portal, Report X-Ray Inspector & Local AI (MCP) Studio**:

- **No manual `.pbix` downloads required:** Reads semantic models, thin & embedded reports, Dataflows Gen1, Fabric Dataflows Gen2, Direct Lake bindings, Fabric Notebooks/Lakehouse tables, and workspace permissions directly via the official Power BI REST API and Microsoft Fabric `getDefinition` APIs (plus an opt-in read-only `.pbix` export fallback for restricted Pro tenants).
- **No Tenant Admin or Entra App Registration required:** Works immediately inside corporate tenants using the user's own read-only Microsoft session in memory (OAuth2 PKCE with auto-refresh, corporate SSO browser fallback, Azure CLI, or Service Principal).
- **Zero-Install Windows Portable `.zip` + Official PyPI Package:** Ships both as a standalone Windows Portable `.zip` (`PyInstaller --onedir --noupx`, verified on clean Windows VMs in CI) and as an official PyPI package (`pip install pbi-doc-generator`) across Windows, macOS, and Linux.
- **Built-in 14-Tool Local MCP Server (`2025-03-26`) + 4 Slash Prompts + `SKILL.md`:** Exposes your scanned Power BI & Fabric estate safely (with automatic secret redaction, `DEV` vs. `PROD` diffing, and safe Tabular Editor `.csx` cleanup scripts) to VS Code GitHub Copilot, Claude Desktop, Claude Code, Cursor, and Antigravity via standard JSON-RPC 2.0 over `stdio`.
- **100% Offline Local File Mode Included:** Supports local `.pbip` / `.SemanticModel` directories, `.pbix` archives, Excel PowerPivot `.xlsx` files, and synced Fabric Git workspace folders (`*.Notebook`, `*.Lakehouse`, `*.Warehouse`) without network access.

---

## 2. Package Architecture (`pbi_catalog/`)

```text
pbi-doc-generator/
├── SKILL.md                     # Bundled agent playbook for Copilot, Claude, Cursor & Antigravity
├── pbi_catalog/
│   ├── __init__.py              # Package version (1.2.0) & public API
│   ├── __main__.py              # Module entrypoint (`python -m pbi_catalog`)
│   ├── security.py              # Secret redaction, Dataflow storage URL stripping & anonymization
│   ├── auth.py                  # In-memory OAuth2 PKCE (with auto-refresh), Web SSO, Azure CLI & SPN auth
│   ├── api.py                   # Strict read-only Power BI & Fabric LRO client + opt-in Pro PBIX export
│   ├── store.py                 # Incremental local JSON + TMDL/PBIR/Dataflow/Fabric state manager
│   ├── scanner.py               # Parallel 5-stage workspace, model, report, dataflow & Fabric orchestrator
│   ├── analyzer.py              # Lossless TMDL parser, Direct Lake, RLS-bypass, unused & Broken Visual audits
│   ├── report_parser.py         # Cloud/local PBIR & report.json parser (visuals, hidden filters, bookmarks, custom visuals)
│   ├── dataflows.py             # Multi-layer Dataflow Gen1 (model.json) & Fabric Gen2 (mashup.pq + destinations)
│   ├── fabric_notebooks.py      # Static PySpark AST + CTE-aware Spark SQL parser & local Fabric Git scanner
│   ├── mparse.py                # Power Query M section/let AST tokenizer & identifier resolver
│   ├── pq_steps.py              # Plain-English Power Query step translator
│   ├── sql_format.py            # Embedded Native SQL extractor & formatter
│   ├── e2e_lineage.py           # End-to-end Bronze -> Notebook -> Lakehouse -> Model -> DAX -> Visual tracer
│   ├── portal.py                # Zero-CDN 4-tab HTML catalog, Star-Schema Explorer & Slide-Over X-Ray UI
│   ├── portal_widgets.py        # Native SVG Star-Schema, 16:9 report wireframes & Notebook/Dataflow drawers
│   ├── export_bundle.py         # Scoped PDF, standalone HTML, .zip, SharePoint single-file & Data Dictionary export
│   ├── sharepoint_publisher.py  # Opt-in 1-click SharePoint Online Document Library uploader
│   ├── mcp_tools.py             # Pure reusable engines: inspect_table, unused_fields, .csx generator, model diff
│   ├── mcp_server.py            # Pure-Python stdio JSON-RPC 2.0 MCP server (14 tools, 4 prompts, 2025-03-26)
│   ├── resources/SKILL.md       # Packaged copy of SKILL.md for pip wheels & PyInstaller frozen EXE
│   ├── web_ui.py                # Guided 3-mode localhost Web Studio (http://127.0.0.1:8765)
│   └── cli.py                   # Unified CLI entrypoint (`pbi-doc-generator`)
├── launcher.py                  # Studio & Portable Windows launcher entrypoint
├── extract.py                   # Standalone single-file extractor (.pbip, .pbix, .xlsx)
├── pbip_adapter.py              # Local PBIP / TMDL directory adapter
├── tmdl_parser.py               # Standalone TMDL parser
├── dax_parser.py                # DAX lexer, multi-line DAX formatter & dependency analyzer
├── excel_extractor.py           # Excel Power Query & PowerPivot DataModel extractor
├── html_template.py             # Standalone single-file HTML renderer
└── tests/
    └── test_v1_suite.py         # 20-test automated verification & UI contract harness
```

---

## 3. Security & Privacy Guarantees
1. **Read-Only Power BI & Fabric API Contract:** Only `GET` requests, read-only Fabric `POST .../getDefinition` metadata calls (`semanticModels`, `reports`, `dataflows`, `notebooks`), and the opt-in read-only `.pbix` export bridge (`Export?downloadType=IncludeModel`, immediately deleted after parsing) are permitted. Mutating HTTP verbs against Power BI / Fabric are blocked at the transport layer.
2. **Ephemeral In-Memory Tokens:** Access tokens live strictly in process memory (`RAM`), are passed to `curl` via `stdin` (`-H @-`) rather than command-line arguments when corporate proxy fallback is active, and are never written to disk.
3. **Automatic Secret & Path Redaction:** Every HTML page, search index, and MCP tool response passes through `mask_secrets()` and `strip_data_locations()`, scrubbing API keys, bearer tokens, SAS signatures, passwords, internal storage URLs, and local filesystem paths.
4. **One-Flag Anonymization (`--anonymous`):** Replaces personal names, email addresses, RLS-bypass principal names, saved bookmark literals, and report filter values with generic labels for safe sharing and architecture reviews.
