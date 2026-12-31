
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
