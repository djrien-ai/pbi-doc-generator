
(function () {
    function escHtml(s) {
        return String(s || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
    }
    function midTrunc(s, maxLen) {
        s = String(s || "");
        if (s.length <= maxLen) return s;
        var keep = Math.max(8, maxLen - 3);
        var head = Math.floor(keep * 0.56);
        return s.slice(0, head) + "..." + s.slice(-(keep - head));
    }

    var registry = {};
    var reportOrder = [];
    var activeItemId = null;
    var activePageIdx = 0;
    var activeVisIdx = 0;
    var activeBrokenCursor = -1;
    var pulseBrokenOnce = false;
    var showHiddenVisuals = false;
    var pageFilter = "";
    var backdropEl = null;
    var drawerEl = null;
    var lastTriggerEl = null;

    function getActiveReportOrder() {
        if (typeof window.PbiGetVisibleReportIds === "function") {
            var vis = window.PbiGetVisibleReportIds();
            if (Array.isArray(vis) && vis.length) return vis;
        }
        return reportOrder;
    }

    function visualTag(vtype) {
        var t = String(vtype || "").toLowerCase();
        if (t === "group") return "GRP";
        if (t.indexOf("slicer") !== -1) return "SLC";
        if (t.indexOf("card") !== -1) return "CARD";
        if (t.indexOf("kpi") !== -1) return "KPI";
        if (t.indexOf("matrix") !== -1 || t.indexOf("pivot") !== -1) return "MTX";
        if (t.indexOf("table") !== -1) return "TBL";
        if (t.indexOf("combo") !== -1) return "CMB";
        if (t.indexOf("line") !== -1 || t.indexOf("area") !== -1) return "LINE";
        if (t.indexOf("bar") !== -1 || t.indexOf("column") !== -1 || t.indexOf("waterfall") !== -1) return "BAR";
        if (t.indexOf("pie") !== -1 || t.indexOf("donut") !== -1) return "PIE";
        if (t.indexOf("map") !== -1) return "MAP";
        if (t.indexOf("gauge") !== -1) return "GAU";
        if (t.indexOf("text") !== -1) return "TXT";
        return "VIS";
    }

    function visualGlyphSvg(vtype, gx, gy, hasBroken) {
        var t = String(vtype || "").toLowerCase();
        var paths = "";
        if (t === "group") {
            paths = '<rect x="1.5" y="2" width="11" height="10" rx="1.5" stroke-dasharray="2.5,2"/>';
        } else if (t.indexOf("slicer") !== -1 || t.indexOf("filter") !== -1) {
            paths = '<path d="M2 2.5h10L8 7.2v3.8L6 12V7.2Z"/>';
        } else if (t.indexOf("card") !== -1 || t.indexOf("kpi") !== -1) {
            paths = '<rect x="1.5" y="2.5" width="11" height="9" rx="2"/><path d="M4.2 6.5h5.6M4.2 9h3.4"/>';
        } else if (t.indexOf("matrix") !== -1 || t.indexOf("pivot") !== -1 || t.indexOf("table") !== -1) {
            paths = '<rect x="1.5" y="2" width="11" height="10" rx="1.5"/><path d="M1.5 5.4h11M1.5 8.6h11M5.3 2v10"/>';
        } else if (t.indexOf("combo") !== -1) {
            paths = '<path d="M2.5 12V7.5M7 12V5M11.5 12V8.5"/><path d="M2 6.5L7 3.5L12 5.5"/>';
        } else if (t.indexOf("line") !== -1 || t.indexOf("area") !== -1) {
            paths = '<path d="M1.5 11L5 6.8L8.4 8.6L12.5 3.2"/><path d="M1.5 12.2h11"/>';
        } else if (t.indexOf("bar") !== -1) {
            paths = '<path d="M2 3.2h8.5M2 7h10.5M2 10.8h6"/>';
        } else if (t.indexOf("column") !== -1 || t.indexOf("waterfall") !== -1 || t.indexOf("ribbon") !== -1) {
            paths = '<rect x="2" y="6.5" width="2.4" height="5.5" rx="0.5"/><rect x="5.8" y="3" width="2.4" height="9" rx="0.5"/><rect x="9.6" y="5" width="2.4" height="7" rx="0.5"/>';
        } else if (t.indexOf("pie") !== -1 || t.indexOf("donut") !== -1) {
            paths = '<circle cx="7" cy="7" r="5"/><path d="M7 2v5h5"/>';
        } else if (t.indexOf("map") !== -1) {
            paths = '<path d="M7 12.5C7 12.5 11 8.8 11 5.7A4 4 0 1 0 3 5.7C3 8.8 7 12.5 7 12.5Z"/><circle cx="7" cy="5.7" r="1.3"/>';
        } else if (t.indexOf("gauge") !== -1) {
            paths = '<path d="M2 10.5A5 5 0 0 1 12 10.5"/><path d="M7 10.5L9.8 6.2"/>';
        } else if (t.indexOf("text") !== -1 || t.indexOf("button") !== -1) {
            paths = '<path d="M3 3.2h8M7 3.2v8.2"/>';
        } else {
            paths = '<rect x="2" y="2.5" width="10" height="9" rx="1.8"/><circle cx="5.2" cy="5.8" r="1"/><path d="M3.5 10l2.8-2.4 2.2 1.8 2-1.4"/>';
        }
        var pillFill = hasBroken ? "var(--bad-bg)" : "var(--accent-soft)";
        var pillStroke = hasBroken ? "var(--bad)" : "var(--accent)";
        return '<g class="xray-vis-glyph" transform="translate(' + gx + ',' + gy + ')">' +
            '<rect x="0" y="0" width="24" height="24" rx="5" fill="' + pillFill + '" stroke="' + pillStroke + '" stroke-width="1.2" opacity="0.92"/>' +
            '<g transform="translate(2.2,2.2) scale(1.4)" stroke="' + pillStroke + '" stroke-width="1.65" fill="none" stroke-linecap="round" stroke-linejoin="round">' + paths + '</g>' +
            '</g>';
    }

    function visualSchematicSvg(vtype, x, y, w, h, hasBroken) {
        var t = String(vtype || "").toLowerCase();
        if (t === "group" || w < 120 || h < 88) return "";
        var sx = x + 16;
        var sy = y + 66;
        var sw = Math.max(40, w - 32);
        var sh = Math.max(20, h - 78);
        if (sh < 22) return "";
        var col = hasBroken ? "var(--bad)" : "var(--accent)";
        var out = '<g class="xray-vis-schematic" opacity="0.28" pointer-events="none">';
        if (t.indexOf("column") !== -1 || t.indexOf("waterfall") !== -1 || t.indexOf("ribbon") !== -1 || t.indexOf("combo") !== -1) {
            var nBars = Math.min(7, Math.max(4, Math.floor(sw / 52)));
            var gap = 10;
            var bw = Math.max(10, Math.min(44, (sw - gap * (nBars - 1)) / nBars));
            var totalW = nBars * bw + (nBars - 1) * gap;
            var startX = sx + Math.max(0, (sw - totalW) / 2);
            var heights = [0.52, 0.86, 0.68, 0.95, 0.61, 0.78, 0.46];
            for (var i = 0; i < nBars; i++) {
                var bh = Math.max(8, sh * heights[i % heights.length]);
                out += '<rect x="' + (startX + i * (bw + gap)).toFixed(1) + '" y="' + (sy + sh - bh).toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + bh.toFixed(1) + '" rx="3" fill="' + col + '"/>';
            }
            out += '<line x1="' + sx + '" y1="' + (sy + sh) + '" x2="' + (sx + sw) + '" y2="' + (sy + sh) + '" stroke="' + col + '" stroke-width="2"/>';
        } else if (t.indexOf("bar") !== -1) {
            var nRows = Math.min(5, Math.max(3, Math.floor(sh / 26)));
            var rgap = 8;
            var rh = Math.max(8, Math.min(22, (sh - rgap * (nRows - 1)) / nRows));
            var widths = [0.88, 0.64, 0.94, 0.48, 0.73];
            for (var r = 0; r < nRows; r++) {
                out += '<rect x="' + sx + '" y="' + (sy + r * (rh + rgap)).toFixed(1) + '" width="' + (sw * widths[r % widths.length]).toFixed(1) + '" height="' + rh.toFixed(1) + '" rx="3" fill="' + col + '"/>';
            }
        } else if (t.indexOf("line") !== -1 || t.indexOf("area") !== -1) {
            var pts = [
                [sx, sy + sh * 0.78],
                [sx + sw * 0.25, sy + sh * 0.46],
                [sx + sw * 0.5, sy + sh * 0.60],
                [sx + sw * 0.75, sy + sh * 0.24],
                [sx + sw, sy + sh * 0.14]
            ];
            var poly = pts.map(function (p) { return p[0].toFixed(1) + "," + p[1].toFixed(1); }).join(" ");
            out += '<polyline points="' + poly + '" fill="none" stroke="' + col + '" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/>';
            pts.forEach(function (p) {
                out += '<circle cx="' + p[0].toFixed(1) + '" cy="' + p[1].toFixed(1) + '" r="4" fill="' + col + '"/>';
            });
            out += '<line x1="' + sx + '" y1="' + (sy + sh) + '" x2="' + (sx + sw) + '" y2="' + (sy + sh) + '" stroke="' + col + '" stroke-width="1.8"/>';
        } else if (t.indexOf("pie") !== -1 || t.indexOf("donut") !== -1) {
            var rad = Math.max(14, Math.min(sw, sh) * 0.42);
            var cx = sx + sw / 2;
            var cy = sy + sh / 2;
            out += '<circle cx="' + cx.toFixed(1) + '" cy="' + cy.toFixed(1) + '" r="' + rad.toFixed(1) + '" fill="none" stroke="' + col + '" stroke-width="' + Math.max(6, rad * 0.36).toFixed(1) + '"/>';
            out += '<line x1="' + cx.toFixed(1) + '" y1="' + (cy - rad).toFixed(1) + '" x2="' + cx.toFixed(1) + '" y2="' + cy.toFixed(1) + '" stroke="var(--surface)" stroke-width="3"/>';
        } else if (t.indexOf("matrix") !== -1 || t.indexOf("pivot") !== -1 || t.indexOf("table") !== -1) {
            var gh = Math.min(sh, 150);
            out += '<rect x="' + sx + '" y="' + sy + '" width="' + sw + '" height="' + gh + '" rx="4" fill="none" stroke="' + col + '" stroke-width="1.8"/>';
            out += '<rect x="' + sx + '" y="' + sy + '" width="' + sw + '" height="' + Math.min(22, gh * 0.26) + '" rx="3" fill="' + col + '"/>';
            for (var gr = 1; gr <= 3; gr++) {
                var gyLine = sy + (gh * gr) / 4;
                out += '<line x1="' + sx + '" y1="' + gyLine.toFixed(1) + '" x2="' + (sx + sw) + '" y2="' + gyLine.toFixed(1) + '" stroke="' + col + '" stroke-width="1.3"/>';
            }
            out += '<line x1="' + (sx + sw * 0.36).toFixed(1) + '" y1="' + sy + '" x2="' + (sx + sw * 0.36).toFixed(1) + '" y2="' + (sy + gh) + '" stroke="' + col + '" stroke-width="1.3"/>';
            out += '<line x1="' + (sx + sw * 0.68).toFixed(1) + '" y1="' + sy + '" x2="' + (sx + sw * 0.68).toFixed(1) + '" y2="' + (sy + gh) + '" stroke="' + col + '" stroke-width="1.3"/>';
        } else if (t.indexOf("card") !== -1 || t.indexOf("kpi") !== -1) {
            var kh = Math.min(20, sh * 0.42);
            out += '<rect x="' + sx + '" y="' + (sy + 4) + '" width="' + Math.min(130, sw * 0.55).toFixed(1) + '" height="' + kh.toFixed(1) + '" rx="4" fill="' + col + '"/>';
            if (sh >= 38) {
                out += '<rect x="' + sx + '" y="' + (sy + kh + 10).toFixed(1) + '" width="' + Math.min(84, sw * 0.35).toFixed(1) + '" height="8" rx="3" fill="' + col + '" opacity="0.65"/>';
            }
        } else if (t.indexOf("slicer") !== -1 || t.indexOf("filter") !== -1) {
            var dh = Math.min(26, sh * 0.65);
            out += '<rect x="' + sx + '" y="' + sy + '" width="' + sw + '" height="' + dh.toFixed(1) + '" rx="4" fill="none" stroke="' + col + '" stroke-width="1.8"/>';
            var ax = sx + sw - 16;
            var ay = sy + dh / 2 - 2;
            out += '<path d="M' + (ax - 5) + ' ' + ay + 'L' + ax + ' ' + (ay + 5) + 'L' + (ax + 5) + ' ' + ay + '" fill="none" stroke="' + col + '" stroke-width="2" stroke-linecap="round"/>';
        }
        out += '</g>';
        return out;
    }

    function getBrokenTargets(item) {
        if (!item || item.kind !== "report") return [];
        var out = [];
        (item.pages || []).forEach(function (pg, pIdx) {
            (pg.visuals || []).forEach(function (v) {
                var brCnt = (v.broken_refs || []).length;
                if (!brCnt && v.fields) {
                    brCnt = v.fields.filter(function (f) { return f.broken; }).length;
                }
                if (brCnt > 0) {
                    out.push({
                        pageIdx: pIdx,
                        visRef: v,
                        visId: v.id,
                        hidden: !!v.hidden,
                        fieldCount: brCnt,
                        pageName: pg.name || ("Page " + (pIdx + 1)),
                        visTitle: v.title || v.type_label || "Visual"
                    });
                }
            });
        });
        return out;
    }

    function jumpToBrokenIndex(idx) {
        var item = registry[activeItemId];
        var targets = getBrokenTargets(item);
        if (!targets.length) return;
        var normIdx = ((idx % targets.length) + targets.length) % targets.length;
        var t = targets[normIdx];
        activeBrokenCursor = normIdx;
        if (t.hidden) showHiddenVisuals = true;
        activePageIdx = t.pageIdx;
        var pg = (item.pages || [])[activePageIdx];
        var visList = getVisibleVisuals(pg);
        var foundVisIdx = visList.indexOf(t.visRef);
        if (foundVisIdx === -1 && t.visId) {
            foundVisIdx = visList.findIndex(function (cand) { return cand.id === t.visId; });
        }
        activeVisIdx = foundVisIdx >= 0 ? foundVisIdx : 0;
        pulseBrokenOnce = true;
        renderDrawerContent();
        setTimeout(function () {
            var activePgBtn = drawerEl && drawerEl.querySelector(".xray-page-btn.active");
            if (activePgBtn && activePgBtn.scrollIntoView) activePgBtn.scrollIntoView({ block: "nearest" });
            var brokenFld = drawerEl && drawerEl.querySelector(".xray-inspector-pane .xray-field-item.is-broken");
            if (brokenFld && brokenFld.scrollIntoView) brokenFld.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }, 35);
    }

    function ensureDrawerDom() {
        if (drawerEl) return;
        var dataTag = document.getElementById("xrayRegistryData");
        if (dataTag) {
            try {
                var parsed = JSON.parse(dataTag.textContent || "{}");
                registry = parsed.items || {};
                reportOrder = parsed.reportOrder || [];
            } catch (e) { registry = {}; }
        }
        backdropEl = document.createElement("div");
        backdropEl.className = "xray-backdrop";
        drawerEl = document.createElement("aside");
        drawerEl.className = "xray-drawer";
        drawerEl.setAttribute("role", "dialog");
        drawerEl.setAttribute("aria-modal", "true");
        document.body.appendChild(backdropEl);
        document.body.appendChild(drawerEl);

        backdropEl.addEventListener("click", closeDrawer);
        document.addEventListener("keydown", function (e) {
            if (e.key === "Escape" && drawerEl.classList.contains("is-open")) closeDrawer();
        });

        drawerEl.addEventListener("click", function (e) {
            if (e.target.closest("[data-xray-close]")) { closeDrawer(); return; }
            var brGo = e.target.closest("[data-xray-broken-go]");
            if (brGo) {
                var targetK = parseInt(brGo.getAttribute("data-xray-broken-go"), 10) || 0;
                jumpToBrokenIndex(targetK);
                return;
            }
            var brStep = e.target.closest("[data-xray-broken-step]");
            if (brStep) {
                var stepDir = parseInt(brStep.getAttribute("data-xray-broken-step"), 10) || 1;
                var nextK = activeBrokenCursor < 0 ? 0 : activeBrokenCursor + stepDir;
                jumpToBrokenIndex(nextK);
                return;
            }
            var modeBtn = e.target.closest("[data-xray-view-mode]");
            if (modeBtn) { setViewMode(modeBtn.getAttribute("data-xray-view-mode")); return; }
            var hidBtn = e.target.closest("[data-xray-toggle-hidden]");
            if (hidBtn) {
                showHiddenVisuals = !showHiddenVisuals;
                activeVisIdx = 0;
                renderDrawerContent();
                return;
            }
            var navBtn = e.target.closest("[data-xray-step]");
            if (navBtn) {
                var activeOrder = getActiveReportOrder();
                if (activeOrder.length > 1) {
                    var dir = parseInt(navBtn.getAttribute("data-xray-step"), 10);
                    var idx = activeOrder.indexOf(activeItemId);
                    if (idx !== -1) {
                        var nxt = (idx + dir + activeOrder.length) % activeOrder.length;
                        openDrawer(activeOrder[nxt], false, lastTriggerEl);
                    }
                }
                return;
            }
            var pgBtn = e.target.closest("[data-xray-page]");
            if (pgBtn) {
                activePageIdx = parseInt(pgBtn.getAttribute("data-xray-page"), 10) || 0;
                var curItem = registry[activeItemId];
                activeVisIdx = defaultVisIndex(curItem && curItem.pages ? curItem.pages[activePageIdx] : null);
                renderDrawerContent();
                return;
            }
            var openPgBtn = e.target.closest("[data-xray-open-page]");
            if (openPgBtn) {
                var pIdxOpen = parseInt(openPgBtn.getAttribute("data-xray-open-page"), 10);
                if (!isNaN(pIdxOpen) && pIdxOpen >= 0) {
                    activePageIdx = pIdxOpen;
                    var curIt2 = registry[activeItemId];
                    activeVisIdx = defaultVisIndex(curIt2 && curIt2.pages ? curIt2.pages[activePageIdx] : null);
                    renderDrawerContent();
                }
                return;
            }
            var visGrp = e.target.closest("[data-xray-vis]");
            if (visGrp) {
                activeVisIdx = parseInt(visGrp.getAttribute("data-xray-vis"), 10) || 0;
                renderDrawerContent();
                return;
            }
            var navModelBtn = e.target.closest("[data-xray-nav-model]");
            if (navModelBtn) {
                var mHref = navModelBtn.getAttribute("data-xray-nav-model");
                closeDrawer();
                if (mHref) {
                    var ctxM = (window.PbiGetReturnHashParams ? window.PbiGetReturnHashParams() : "");
                    var fullMHref = ctxM ? (mHref + (mHref.indexOf("#") === -1 ? "#sec-overview" : "") + ctxM) : mHref;
                    if (window.PbiNavigate) window.PbiNavigate(fullMHref);
                    else window.location.href = fullMHref;
                }
                return;
            }
            var traceBtn = e.target.closest("[data-trace-e2e]");
            if (traceBtn) {
                var e2eId = traceBtn.getAttribute("data-trace-e2e");
                var curRep = registry[activeItemId] || {};
                closeDrawer();
                if (window.PbiExitFullscreen) window.PbiExitFullscreen(true);
                if (e2eId && curRep.from_index && curRep.model_slug) {
                    var ctxSuffix = (window.PbiGetReturnHashParams ? window.PbiGetReturnHashParams() : "");
                    var targetUrl = "models/" + curRep.model_slug + ".html#sec-lineage&focus=" + encodeURIComponent(e2eId) + ctxSuffix;
                    if (window.PbiNavigate) window.PbiNavigate(targetUrl);
                    else window.location.href = targetUrl;
                } else if (window.PbiFocusLineage && e2eId) {
                    window.PbiFocusLineage(e2eId);
                }
                return;
            }
            var mJump = e.target.closest("[data-xray-jump-anchor]");
            if (mJump) {
                var href = mJump.getAttribute("data-xray-jump-anchor");
                closeDrawer();
                if (window.PbiExitFullscreen) window.PbiExitFullscreen();
                if (href && href.charAt(0) === "#") {
                    var cardsBtn = document.querySelector('[data-dax-view="cards"]');
                    if (cardsBtn && !cardsBtn.classList.contains("active")) cardsBtn.click();
                    var target = document.getElementById(href.slice(1));
                    if (target) {
                        var parentDet = target.closest("details.dax-folder-details");
                        if (parentDet) parentDet.open = true;
                        var hostDet = target.closest("details.dax-table-group");
                        if (hostDet) hostDet.open = true;
                        if (target.tagName === "DETAILS") target.open = true;
                        target.scrollIntoView({ behavior: "smooth", block: "center" });
                    }
                } else if (href) {
                    var ctxJ = (window.PbiGetReturnHashParams ? window.PbiGetReturnHashParams() : "");
                    var finalHref = (ctxJ && href.indexOf("#") !== -1) ? (href + ctxJ) : href;
                    if (window.PbiNavigate) window.PbiNavigate(finalHref);
                    else window.location.href = finalHref;
                }
            }
        });

        drawerEl.addEventListener("input", function (e) {
            if (e.target.matches("[data-xray-page-search]")) {
                pageFilter = e.target.value || "";
                renderPagesListOnly();
            }
        });
    }

    function closeDrawer() {
        if (!drawerEl) return;
        backdropEl.classList.remove("is-open");
        drawerEl.classList.remove("is-open");
        document.body.classList.remove("xray-open-lock");
        if (lastTriggerEl && typeof lastTriggerEl.focus === "function") {
            try { lastTriggerEl.focus(); } catch (e) {}
        }
        lastTriggerEl = null;
    }

    function defaultVisIndex(pg) {
        var list = getVisibleVisuals(pg);
        var brkIdx = list.findIndex(function (v) { return v.type !== "group" && ((v.broken_refs || []).length > 0 || (v.fields && v.fields.some(function (f) { return f.broken; }))); });
        if (brkIdx >= 0) return brkIdx;
        var idx = list.findIndex(function (v) { return v.type !== "group" && !v.decorative && v.fields && v.fields.length > 0; });
        if (idx >= 0) return idx;
        var nonGrp = list.findIndex(function (v) { return v.type !== "group"; });
        return nonGrp >= 0 ? nonGrp : 0;
    }

    function openDrawer(itemId, autoJumpBroken, triggerEl) {
        ensureDrawerDom();
        if (!registry[itemId]) return;
        if (triggerEl !== undefined) lastTriggerEl = triggerEl;
        activeItemId = itemId;
        activePageIdx = 0;
        var firstPg = (registry[itemId].pages || [])[0] || null;
        activeVisIdx = defaultVisIndex(firstPg);
        activeBrokenCursor = -1;
        pulseBrokenOnce = false;
        pageFilter = "";
        renderDrawerContent();
        backdropEl.classList.add("is-open");
        drawerEl.classList.add("is-open");
        document.body.classList.add("xray-open-lock");
        fitPageCanvas(false);
        if (autoJumpBroken) {
            jumpToBrokenIndex(0);
        }
    }

    function getVisibleVisuals(pg) {
        var all = (pg && pg.visuals) ? pg.visuals.slice() : [];
        all.sort(function (a, b) {
            var ga = a.type === "group" ? 0 : 1;
            var gb = b.type === "group" ? 0 : 1;
            if (ga !== gb) return ga - gb;
            return (a.z || 0) - (b.z || 0);
        });
        if (showHiddenVisuals) return all;
        return all.filter(function (v) { return !v.hidden; });
    }

    function renderPagesListOnly() {
        var item = registry[activeItemId];
        if (!item || item.kind !== "report") return;
        var listWrap = drawerEl.querySelector(".xray-pages-list");
        if (!listWrap) return;
        var pages = item.pages || [];
        var q = pageFilter.toLowerCase().trim();
        listWrap.innerHTML = pages.map(function (pg, i) {
            if (q && pg.name.toLowerCase().indexOf(q) === -1) return "";
            var brokenCnt = (pg.visuals || []).reduce(function (acc, v) { return acc + ((v.broken_refs || []).length ? 1 : 0); }, 0);
            var cleanPgName = /^\d+[\.\)\s-]/.test(pg.name || "") ? pg.name : ((i + 1) + ". " + pg.name);
            return '<button type="button" class="xray-page-btn ' + (i === activePageIdx ? "active" : "") + '" data-xray-page="' + i + '">' +
                '<div style="display:flex;justify-content:space-between;align-items:center;gap:6px">' +
                  '<span title="' + escHtml(pg.name) + '" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">' + escHtml(cleanPgName) + '</span>' +
                  (brokenCnt ? '<span class="badge badge-bad" style="font-size:10px;padding:1px 5px;flex-shrink:0">' + brokenCnt + '!</span>' : '') +
                '</div>' +
                '<span style="font-size:10.5px;color:var(--fg-muted)">' + (pg.visuals || []).length + ' visuals' + (pg.hidden ? ' &bull; Hidden' : '') + '</span>' +
            '</button>';
        }).join("");
    }

    function renderWireframeSvg(pg, visuals) {
        var pw = Math.max(320, pg.width || 1280);
        var ph = Math.max(200, pg.height || 720);
        var defs = [];
        var shapes = [];

        visuals.forEach(function (v, idx) {
            var x = Math.max(0, Math.min(pw - 24, v.x || 0));
            var y = Math.max(0, Math.min(ph - 20, v.y || 0));
            var w = Math.max(36, Math.min(pw - x, v.width || 160));
            var h = Math.max(26, Math.min(ph - y, v.height || 100));
            var clipId = "xrclip-" + activePageIdx + "-" + idx;
            defs.push('<clipPath id="' + clipId + '"><rect x="' + (x + 6) + '" y="' + (y + 4) + '" width="' + Math.max(10, w - 12) + '" height="' + Math.max(10, h - 8) + '"/></clipPath>');

            var isGroup = v.type === "group";
            var hasBroken = (v.broken_refs || []).length > 0 || !!(v.fields && v.fields.some(function (f) { return f.broken; }));
            var fill = hasBroken ? "var(--bad-bg)" : (isGroup ? "rgba(148,163,184,0.07)" : (v.decorative ? "var(--surface-alt)" : "var(--surface)"));
            var stroke = hasBroken ? "var(--bad)" : (idx === activeVisIdx ? "var(--accent)" : "var(--border)");
            var sw = (idx === activeVisIdx || hasBroken) ? "2.5" : "1.4";
            var dashAttr = (isGroup || v.hidden) ? ' stroke-dasharray="6,4"' : '';
            var opAttr = v.hidden ? ' opacity="0.68"' : '';
            var selCls = idx === activeVisIdx ? " is-selected" : "";
            if (idx === activeVisIdx && hasBroken && pulseBrokenOnce) {
                selCls += " is-broken-pulse";
            }

            if (isGroup) {
                shapes.push(
                    '<g class="xray-vis-group' + selCls + '" data-xray-vis="' + idx + '" data-vtype="group"' + opAttr + '>' +
                      '<title>' + escHtml("Visual Group: " + (v.title || "Group")) + '</title>' +
                      '<rect class="vis-box" x="' + x + '" y="' + y + '" width="' + w + '" height="' + h + '" rx="7" fill="rgba(148,163,184,0.04)" stroke="' + stroke + '" stroke-width="1.2" stroke-dasharray="6,4"/>' +
                    '</g>'
                );
                return;
            }

            var showLeadGlyph = (w >= 72 && h >= 32);
            var textX = showLeadGlyph ? (x + 38) : (x + 10);
            var rightPad = hasBroken ? 36 : 12;
            var maxChars = Math.max(5, Math.floor((w - (textX - x) - rightPad) / 6.9));
            var hdrLbl = midTrunc(v.title || v.type_label || "Visual", maxChars);
            var subLbl = midTrunc(v.type_label + (v.fields && v.fields.length ? " (" + v.fields.length + ")" : ""), maxChars + 3);
            var glyphMarkup = showLeadGlyph ? visualGlyphSvg(v.type, x + 8, y + 7, hasBroken) : "";
            var brokenBadgeSvg = (hasBroken && w >= 96 && h >= 32)
                ? ('<g transform="translate(' + (x + w - 30) + ',' + (y + 8) + ')" stroke="var(--bad)" stroke-width="2" fill="var(--bad-bg)" stroke-linecap="round" stroke-linejoin="round">' +
                   '<path d="M11 2.5L20 18.5H2Z"/><path d="M11 8.5v4.5M11 15.8h0.02"/></g>')
                : "";
            var schematicMarkup = visualSchematicSvg(v.type, x, y, w, h, hasBroken);

            var textLines = '<text x="' + textX + '" y="' + (y + 23) + '" font-size="13" font-weight="700" fill="var(--fg)">' + escHtml(hdrLbl) + '</text>';
            if (h >= 50) {
                textLines += '<text x="' + (x + 10) + '" y="' + (y + 44) + '" font-size="11.5" fill="var(--fg-muted)">' + escHtml(subLbl) + '</text>';
            }
            if (h >= 76 && v.fields && v.fields.length) {
                var f0 = v.fields[0];
                textLines += '<text x="' + (x + 10) + '" y="' + (y + 61) + '" font-size="11" font-family="Consolas,monospace" fill="var(--accent)">' + escHtml(midTrunc(f0.display || f0.property, maxChars + 4)) + '</text>';
            }

            shapes.push(
                '<g class="xray-vis-group' + selCls + '" data-xray-vis="' + idx + '" data-vtype="' + escHtml(v.type || "") + '"' + opAttr + '>' +
                  '<title>' + escHtml((v.title || v.type_label) + (v.hidden ? " [Hidden]" : "") + (hasBroken ? " [Broken Field Binding!]" : "") + " - Click to inspect bindings") + '</title>' +
                  '<rect class="vis-box" x="' + x + '" y="' + y + '" width="' + w + '" height="' + h + '" rx="6" fill="' + fill + '" stroke="' + stroke + '" stroke-width="' + sw + '"' + dashAttr + '/>' +
                  schematicMarkup +
                  glyphMarkup +
                  brokenBadgeSvg +
                  '<g clip-path="url(#' + clipId + ')">' + textLines + '</g>' +
                '</g>'
            );
        });
        pulseBrokenOnce = false;

        return '<svg viewBox="0 0 ' + pw + ' ' + ph + '" xmlns="http://www.w3.org/2000/svg">' +
            '<defs>' + defs.join("") + '</defs>' +
            '<rect width="' + pw + '" height="' + ph + '" fill="var(--surface-alt)" opacity="0.45"/>' +
            shapes.join("") +
        '</svg>';
    }

    // Report Look: a metadata-only page canvas. The viewBox is in screen pixels, so font sizes below are real pixels.
    var VIEW_MODE_KEY = "pbi_xray_view_mode";
    var viewMode = "report";
    try { if (window.localStorage.getItem(VIEW_MODE_KEY) === "wireframe") viewMode = "wireframe"; } catch (e) {}
    var canvasPx = { multi: 532, single: 722 };
    var lastLookPx = 0;
    var lastLookPulse = false;
    var resizeTimer = null;
    var measureCtx = null;
    var LOOK_FONTS = "'Segoe UI', system-ui, -apple-system, Roboto, sans-serif";
    var LOOK_COLORS = ["#118DFF", "#12239E", "#E66C37", "#6B007B", "#E044A7", "#744EC2", "#D9B300", "#D64550"];
    var LOOK_BAD = "#DC2626";
    var LOOK_BAD_BG = "#FEE9E9";
    var LOOK_BAD_COLORS = ["#DC2626", "#F87171", "#B91C1C", "#FCA5A5"];
    // Shape outlines as percentages of the visual box
    var LOOK_POLYGONS = {
        triangle: "50,0 100,100 0,100", isoscelestriangle: "50,0 100,100 0,100", triangleisoceles: "50,0 100,100 0,100", triangleisosceles: "50,0 100,100 0,100",
        righttriangle: "0,0 100,100 0,100", triangleright: "0,0 100,100 0,100",
        pentagon: "50,0 100,38 82,100 18,100 0,38", hexagon: "25,0 75,0 100,50 75,100 25,100 0,50",
        octagon: "30,0 70,0 100,30 100,70 70,100 30,100 0,70 0,30", parallelogram: "22,0 100,0 78,100 0,100",
        trapezoid: "20,0 80,0 100,100 0,100", diamond: "50,0 100,50 50,100 0,50",
        arrow: "0,25 62,25 62,0 100,50 62,100 62,75 0,75", arrowpentagon: "0,0 78,0 100,50 78,100 0,100",
        arrowchevron: "0,0 78,0 100,50 78,100 0,100 22,50"
    };

    function lookNum(v, dflt) { var n = parseFloat(v); return isFinite(n) ? n : dflt; }
    function clampNum(n, lo, hi) { return Math.max(lo, Math.min(hi, n)); }
    function rnd(n) { return Math.round(n * 100) / 100; }
    function safeHex(c, fallback) {
        var s = String(c || "").trim();
        if (/^#[0-9a-fA-F]{3}$/.test(s)) return "#" + s[1] + s[1] + s[2] + s[2] + s[3] + s[3];
        return /^#[0-9a-fA-F]{6}$/.test(s) ? s : fallback;
    }
    function hexToRgb(hex) {
        var n = parseInt(String(hex).slice(1), 16);
        return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
    }
    // t = 0 returns a, t = 1 returns b; also blends a colour with alpha t over background a
    function mixHex(a, b, t) {
        var ca = hexToRgb(a), cb = hexToRgb(b);
        return "#" + ca.map(function (c, i) {
            return ("0" + Math.round(c + (cb[i] - c) * t).toString(16)).slice(-2);
        }).join("");
    }
    function relLuminance(hex) {
        var c = hexToRgb(hex).map(function (v) {
            v /= 255;
            return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
        });
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
    }
    function contrastRatio(hexA, hexB) {
        var a = relLuminance(hexA), b = relLuminance(hexB);
        return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
    }
    // Keep the report colour when readable, nudge it when close, otherwise use the best neutral
    function pickContrastText(bgHex, preferredHex, minRatio) {
        var need = minRatio || 4.5;
        var pref = safeHex(preferredHex, "");
        if (pref) {
            var ratio = contrastRatio(bgHex, pref);
            if (ratio >= need) return pref;
            if (ratio >= 3) {
                var pole = relLuminance(pref) > relLuminance(bgHex) ? "#FFFFFF" : "#000000";
                for (var t = 0.15; t <= 1; t += 0.15) {
                    var cand = mixHex(pref, pole, t);
                    if (contrastRatio(bgHex, cand) >= need) return cand;
                }
            }
        }
        if (contrastRatio(bgHex, "#1E293B") >= need) return "#1E293B";
        return contrastRatio(bgHex, "#FFFFFF") >= contrastRatio(bgHex, "#000000") ? "#FFFFFF" : "#000000";
    }
    // Keep bars and lines visible when a theme colour is almost the same as the card behind it
    function visibleFill(bgHex, hex) {
        for (var t = 0; t < 1; t += 0.2) {
            var cand = mixHex(hex, relLuminance(bgHex) < 0.3 ? "#FFFFFF" : "#000000", t);
            if (contrastRatio(bgHex, cand) >= 1.45) return cand;
        }
        return relLuminance(bgHex) < 0.3 ? "#FFFFFF" : "#1E293B";
    }

    function lookTheme(theme) {
        var t = theme || {};
        var colors = (Array.isArray(t.data_colors) ? t.data_colors : []).map(function (c) { return safeHex(c, ""); }).filter(Boolean);
        if (!colors.length) colors = LOOK_COLORS.slice();
        for (var i = 0; colors.length < 4; i++) colors.push(mixHex(colors[i], "#FFFFFF", 0.4));
        var bg = safeHex(t.background, "#FFFFFF");
        var fam = /^[A-Za-z][A-Za-z0-9 \-]{1,39}$/.test(t.font_family || "") ? "'" + t.font_family + "', " + LOOK_FONTS : LOOK_FONTS;
        return {
            colors: colors,
            fg: safeHex(t.foreground, "#252423"),
            accent: safeHex(t.table_accent, colors[0]),
            pageBg: safeHex(t.page_bg, bg.toUpperCase() === "#FFFFFF" ? "#F3F4F6" : bg),
            visualBg: safeHex(t.visual_bg, bg),
            border: safeHex(t.visual_border, "#E2E8F0"),
            radius: clampNum(lookNum(t.visual_radius, 6), 0, 24),
            font: fam
        };
    }

    // Metadata text for labels: single-spaced, and empty when an anonymous export redacted it
    function lookText(s) {
        s = String(s || "").trim();
        return s.toLowerCase().indexOf("<redacted") === 0 ? "" : s.replace(/[ \t\r\u00a0]+/g, " ");
    }
    function textWidth(s, px, weight, font) {
        if (measureCtx === null) {
            try { measureCtx = document.createElement("canvas").getContext("2d") || false; } catch (e) { measureCtx = false; }
        }
        if (!measureCtx) return s.length * px * 0.6;
        measureCtx.font = weight + " " + px + "px " + font;
        return measureCtx.measureText(s).width;
    }
    function fitLabel(s, maxW, px, weight, font, endCut) {
        s = String(s || "").replace(/\s+/g, " ").trim();
        if (!s) return "";
        var full = textWidth(s, px, weight, font);
        if (full <= maxW) return s;
        for (var n = Math.min(s.length - 1, Math.ceil(s.length * maxW / full) + 2); n >= 3; n--) {
            var cand = n >= 26 && !endCut ? midTrunc(s, n).replace(/[\uD800-\uDBFF](?![\uDC00-\uDFFF])/g, "").replace(/(^|[^\uD800-\uDBFF])[\uDC00-\uDFFF]/g, "$1") : s.slice(0, n).replace(/[\s\uD800-\uDBFF]+$/, "") + "\u2026";
            if (textWidth(cand, px, weight, font) <= maxW) return cand;
        }
        return "";
    }
    function wrapLabel(s, maxW, px, weight, font, maxLines) {
        var out = [];
        String(s || "").split("\n").forEach(function (para) {
            var words = para.trim().split(/\s+/).filter(Boolean);
            while (words.length && out.length < maxLines) {
                var line = words[0], k = 1;
                while (k < words.length && textWidth(line + " " + words[k], px, weight, font) <= maxW) line += " " + words[k++];
                if (out.length === maxLines - 1) { line = words.join(" "); k = words.length; }
                line = fitLabel(line, maxW, px, weight, font, maxLines > 1);
                if (line) out.push(line);
                words = words.slice(k);
            }
        });
        return out;
    }

    function lookKind(v) {
        var t = String(v.type || "").toLowerCase();
        if (t === "group") return "group";
        if (t === "shape" || t === "basicshape") return "shape";
        if (t === "textbox") return "textbox";
        if (t === "image") return "image";
        if (t === "actionbutton") return "button";
        if (t === "pagenavigator" || t === "bookmarknavigator") return "nav";
        var kinds = [
            ["slicer", "slicer"], ["scorecard", "table"], ["card", "card"], ["kpi", "kpi"], ["gauge", "gauge"],
            ["matrix", "matrix"], ["pivot", "matrix"], ["table", "table"], ["combo", "combo"], ["waterfall", "waterfall"],
            ["funnel", "funnel"], ["treemap", "treemap"], ["tree", "tree"], ["scatter", "scatter"], ["bubble", "scatter"], ["map", "map"],
            ["donut", "donut"], ["pie", "pie"], ["ribbon", "column"], ["column", "column"], ["bar", "bar"], ["gantt", "bar"],
            ["area", "area"], ["line", "line"], ["qna", "slicer"], ["narrative", "narrative"]
        ];
        for (var i = 0; i < kinds.length; i++) if (t.indexOf(kinds[i][0]) !== -1) return kinds[i][1];
        return v.is_custom_visual || (v.fields && v.fields.length) ? "generic" : "blank";
    }

    function lookFields(v) {
        var out = { all: [], cats: [], vals: [], series: [] };
        (v.fields || []).forEach(function (f) {
            if (f.binding_kind === "sort" || f.binding_kind === "formatting" || f.leftover) return;
            var role = String(f.role || "").toLowerCase();
            if (role.indexOf("tooltip") !== -1) return;
            var name = lookText(f.display || f.property);
            if (!name) return;
            out.all.push(name);
            if (/^(series|legend|columns)$/.test(role)) out.series.push(name);
            else if (/categor|axis|rows|group|details|location|stage/.test(role)) out.cats.push(name);
            else out.vals.push(name);
        });
        return out;
    }

    function lookTitle(v, st, kind, flds) {
        var own = lookText(v.title);
        var isLabel = kind === "slicer" || kind === "card" || kind === "kpi";
        if (st.title_show === false && !isLabel) return { text: "", own: false };
        if (own && st.title_show !== false) return { text: own, own: true };
        var txt = "";
        if (kind === "card" && flds.all.length > 1) txt = "";
        else if ((isLabel || kind === "gauge") && flds.all.length) txt = flds.all[0];
        else if ((kind === "table" || kind === "matrix") && flds.all.length) txt = "";
        else if (flds.vals.length && flds.cats.length) txt = flds.vals.slice(0, 2).join(" and ") + " by " + flds.cats[0];
        else txt = flds.all[0] || own || v.type_label || "Visual";
        return { text: txt, own: false };
    }

    function warnTriangle(x, y, size) {
        return '<g transform="translate(' + rnd(x) + ',' + rnd(y) + ') scale(' + rnd(size / 20) + ')" stroke="' + LOOK_BAD + '" stroke-width="2.4" fill="#FFFFFF" stroke-linecap="round" stroke-linejoin="round">' +
            '<path d="M10 1.5L19 18H1Z"/><path d="M10 7.5v4.8M10 15.2h0.02"/></g>';
    }

    // Generic chart shapes with a fixed pattern: they show the visual type, never values
    function lookSchematic(kind, type, p, c, eff, flds, slicerMode) {
        var x = p.x, y = p.y, w = p.w, h = p.h, i, s;
        if (w < 12 || h < 6) return "";
        var grid = mixHex(eff, pickContrastText(eff), 0.13);
        var soft = mixHex(eff, c[0], 0.22);
        function rect(rx, ry, rw, rh, fill, r, extra) {
            return '<rect x="' + rnd(rx) + '" y="' + rnd(ry) + '" width="' + rnd(Math.max(0.5, rw)) + '" height="' + rnd(Math.max(0.5, rh)) + '"' +
                (r ? ' rx="' + rnd(Math.max(0, Math.min(r, rw / 2, rh / 2))) + '"' : '') + ' fill="' + fill + '"' + (extra || '') + '/>';
        }
        function line(x1, y1, x2, y2, col, sw) {
            return '<line x1="' + rnd(x1) + '" y1="' + rnd(y1) + '" x2="' + rnd(x2) + '" y2="' + rnd(y2) + '" stroke="' + col + '" stroke-width="' + (sw || 0.8) + '"/>';
        }
        function curve(ys, col, dots) {
            var pts = ys.map(function (f, k) { return [x + 3 + (w - 6) * k / (ys.length - 1), y + 3 + (h - 6) * f]; });
            var str = pts.map(function (q) { return rnd(q[0]) + "," + rnd(q[1]); }).join(" ");
            return '<polyline points="' + str + '" fill="none" stroke="' + col + '" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/>' +
                (dots ? pts.map(function (q) { return '<circle cx="' + rnd(q[0]) + '" cy="' + rnd(q[1]) + '" r="2.1" fill="' + col + '"/>'; }).join("") : "");
        }
        function hGrid() {
            var g = "", nl = h >= 90 ? 4 : (h >= 34 ? 3 : 0);
            for (var k = 1; k < nl + 1; k++) g += line(x, y + h - h * k / (nl + 0.4), x + w, y + h - h * k / (nl + 0.4), grid);
            return g;
        }
        var out = "";
        var t = String(type || "").toLowerCase();
        var nSer = clampNum(flds.series.length ? 3 : flds.vals.length, 1, 3);
        var pattern = [0.52, 0.86, 0.68, 0.95, 0.61, 0.78, 0.46, 0.72];

        if (kind === "column" || kind === "combo" || kind === "generic") {
            var isCombo = kind === "combo";
            if (isCombo) nSer = Math.max(1, nSer - 1);
            var clustered = t.indexOf("clustered") !== -1 || kind === "generic";
            var hundred = t.indexOf("hundred") !== -1;
            var n = clampNum(Math.floor(w / (clustered && nSer > 1 ? 34 : 26)), 3, 8);
            var slot = w / n, bw = Math.min(slot * 0.68, 46);
            out += hGrid();
            for (i = 0; i < n; i++) {
                var bx = x + slot * i + (slot - bw) / 2;
                var bh = h * (hundred ? 0.96 : pattern[i]) * (isCombo ? 0.72 : 1);
                if (nSer === 1) { out += rect(bx, y + h - bh, bw, bh, c[0], 1.2); continue; }
                if (clustered) {
                    for (s = 0; s < nSer; s++) {
                        var ch = bh * [1, 0.78, 0.6][s];
                        out += rect(bx + s * bw / nSer, y + h - ch, bw / nSer - 0.8, ch, c[s], 1);
                    }
                } else {
                    var at = y + h, part = nSer === 2 ? [0.6, 0.4] : [0.48, 0.3, 0.22];
                    for (s = 0; s < nSer; s++) { at -= bh * part[s]; out += rect(bx, at, bw, bh * part[s] - 0.6, c[s]); }
                }
            }
            out += line(x, y + h, x + w, y + h, mixHex(eff, c[0], 0.6), 1);
            if (isCombo) out += curve([0.42, 0.2, 0.32, 0.08, 0.16], c[nSer], h >= 24);
        } else if (kind === "bar") {
            var nr = clampNum(Math.floor(h / 14), 2, 8), rs = h / nr, rh = Math.min(rs * 0.68, 20);
            var wid = [0.88, 0.64, 0.94, 0.48, 0.73, 0.57, 0.8, 0.4];
            for (i = 0; i < nr; i++) {
                var ry0 = y + rs * i + (rs - rh) / 2, rw = w * (t.indexOf("hundred") !== -1 ? 0.96 : wid[i]);
                if (nSer === 1) { out += rect(x, ry0, rw, rh, c[0], 1.2); continue; }
                if (t.indexOf("clustered") !== -1) {
                    for (s = 0; s < nSer; s++) out += rect(x, ry0 + s * rh / nSer, rw * [1, 0.78, 0.6][s], rh / nSer - 0.6, c[s], 1);
                } else {
                    var bx0 = x, seg = nSer === 2 ? [0.6, 0.4] : [0.48, 0.3, 0.22];
                    for (s = 0; s < nSer; s++) { out += rect(bx0, ry0, rw * seg[s] - 0.6, rh, c[s]); bx0 += rw * seg[s]; }
                }
            }
        } else if (kind === "line" || kind === "area") {
            var curves = [[0.82, 0.5, 0.62, 0.26, 0.14], [0.6, 0.66, 0.46, 0.5, 0.38], [0.94, 0.84, 0.88, 0.72, 0.66]];
            out += hGrid() + line(x, y + h, x + w, y + h, mixHex(eff, c[0], 0.6), 1);
            for (s = nSer - 1; s >= 0; s--) {
                if (kind === "area") {
                    out += '<polygon points="' + curves[s].map(function (f, k) { return rnd(x + 3 + (w - 6) * k / 4) + "," + rnd(y + 3 + (h - 6) * f); }).join(" ") +
                        " " + rnd(x + w - 3) + "," + rnd(y + h) + " " + rnd(x + 3) + "," + rnd(y + h) + '" fill="' + c[s] + '" fill-opacity="0.24"/>';
                }
                out += curve(curves[s], c[s], kind === "line" && h >= 24);
            }
        } else if (kind === "waterfall") {
            var steps = [[0.35, 0], [0.6, 0.35], [0.75, 0.6], [0.55, 0.75], [0.9, 0.55], [0.9, 0]];
            out += hGrid();
            steps.forEach(function (st, k) {
                var hi = Math.max(st[0], st[1]), lo = Math.min(st[0], st[1]), sl = w / steps.length;
                out += rect(x + sl * k + sl * 0.14, y + h - h * hi, sl * 0.72, h * (hi - lo), k === 0 || k === 5 ? c[0] : (st[0] > st[1] ? c[1] : c[2]), 1);
            });
            out += line(x, y + h, x + w, y + h, mixHex(eff, c[0], 0.6), 1);
        } else if (kind === "pie" || kind === "donut" || kind === "gauge") {
            var gauge = kind === "gauge";
            var keyed = !gauge && w > h * 1.7 && h >= 34;
            var r = gauge ? Math.min(w / 2, h) * 0.94 : Math.min(w, h) / 2;
            var thick = gauge ? r * 0.34 : (kind === "donut" ? r * 0.42 : r);
            var cx = keyed ? x + w * 0.4 : x + w / 2, cy = gauge ? y + (h + r) / 2 : y + h / 2;
            var mid = r - thick / 2;
            var parts = gauge ? [[0.62, c[0]], [0.38, grid]] : [[0.38, c[0]], [0.27, c[1]], [0.2, c[2]], [0.15, c[3]]];
            var ang = gauge ? Math.PI : -Math.PI / 2;
            parts.forEach(function (q) {
                var to = ang + q[0] * (gauge ? Math.PI : 2 * Math.PI);
                out += '<path d="M' + rnd(cx + mid * Math.cos(ang)) + ' ' + rnd(cy + mid * Math.sin(ang)) + 'A' + rnd(mid) + ' ' + rnd(mid) + ' 0 0 1 ' +
                    rnd(cx + mid * Math.cos(to)) + ' ' + rnd(cy + mid * Math.sin(to)) + '" fill="none" stroke="' + q[1] + '" stroke-width="' + rnd(thick) + '"/>';
                ang = to;
            });
            if (keyed) for (i = 0; i < 4; i++) {
                var ky = cy - 21 + i * 11;
                if (h >= 46 || i < 3) out += rect(cx + r + 12, ky, 5, 5, c[i], 1) + rect(cx + r + 21, ky + 0.5, [26, 20, 30, 16][i], 4, grid, 2);
            }
        } else if (kind === "treemap") {
            out += rect(x, y, w * 0.48, h, c[0], 1.5) + rect(x + w * 0.48 + 1.5, y, w * 0.52 - 1.5, h * 0.52, c[1], 1.5) +
                rect(x + w * 0.48 + 1.5, y + h * 0.52 + 1.5, w * 0.3, h * 0.48 - 1.5, c[2], 1.5) +
                rect(x + w * 0.78 + 3, y + h * 0.52 + 1.5, w * 0.22 - 3, h * 0.48 - 1.5, c[3], 1.5);
        } else if (kind === "funnel") {
            var nf = clampNum(Math.floor(h / 13), 3, 5);
            for (i = 0; i < nf; i++) {
                var fw = w * [0.92, 0.7, 0.52, 0.34, 0.2][i];
                out += rect(x + (w - fw) / 2, y + h / nf * i, fw, h / nf * 0.8, mixHex(c[0], eff, i * 0.12), 1.2);
            }
        } else if (kind === "scatter" || kind === "map") {
            if (kind === "map") {
                out += rect(x, y, w, h, mixHex(eff, "#93C5FD", 0.28), 2);
                [[0.06, 0.12, 0.3, 0.44], [0.2, 0.5, 0.16, 0.4], [0.46, 0.1, 0.24, 0.34], [0.5, 0.4, 0.2, 0.46], [0.68, 0.14, 0.28, 0.44], [0.8, 0.68, 0.14, 0.2]].forEach(function (q) {
                    out += rect(x + w * q[0], y + h * q[1], w * q[2], h * q[3], mixHex(eff, "#64748B", 0.24), Math.min(w, h) * 0.12);
                });
            } else {
                out += hGrid() + line(x, y, x, y + h, grid, 1) + line(x, y + h, x + w, y + h, grid, 1);
            }
            [[0.16, 0.62, 1], [0.3, 0.34, 1.7], [0.44, 0.52, 1.2], [0.58, 0.24, 1.4], [0.72, 0.42, 2], [0.86, 0.72, 1.1], [0.52, 0.78, 0.9]].forEach(function (q, k) {
                out += '<circle cx="' + rnd(x + w * q[0]) + '" cy="' + rnd(y + h * q[1]) + '" r="' + rnd(clampNum(Math.min(w, h) * 0.035, 1.4, 6) * q[2]) + '" fill="' + c[flds.series.length ? k % 3 : 0] + '" fill-opacity="0.85"/>';
            });
        } else if (kind === "tree") {
            var tx = [x, x + w * 0.36, x + w * 0.72], tw = w * 0.22, th = Math.min(6, h * 0.12);
            [0.2, 0.5, 0.8].forEach(function (fy, k) {
                out += '<path d="M' + rnd(tx[0] + tw) + ' ' + rnd(y + h / 2) + 'C' + rnd(tx[0] + tw + w * 0.07) + ' ' + rnd(y + h / 2) + ' ' + rnd(tx[1] - w * 0.07) + ' ' + rnd(y + h * fy) + ' ' + rnd(tx[1]) + ' ' + rnd(y + h * fy) + '" fill="none" stroke="' + grid + '" stroke-width="1.4"/>';
                out += rect(tx[1], y + h * fy - th / 2, tw, th, soft, 2) + rect(tx[1], y + h * fy - th / 2, tw * [0.9, 0.6, 0.35][k], th, c[0], 2);
                if (k < 2) out += '<path d="M' + rnd(tx[1] + tw) + ' ' + rnd(y + h * 0.2) + 'L' + rnd(tx[2]) + ' ' + rnd(y + h * [0.2, 0.44][k]) + '" stroke="' + grid + '" stroke-width="1.4"/>' + rect(tx[2], y + h * [0.2, 0.44][k] - th / 2, tw * [0.7, 0.4][k], th, c[0], 2);
            });
            out += rect(tx[0], y + h / 2 - th / 2, tw, th, c[0], 2);
        } else if (kind === "narrative") {
            for (i = 0; i < Math.min(7, Math.floor(h / 9)); i++) out += rect(x, y + i * 9, w * [0.96, 0.9, 0.98, 0.62, 0.94, 0.88, 0.5][i], 3.6, grid, 2);
        } else if (kind === "slicer") {
            var box = relLuminance(eff) > 0.4 ? "#FFFFFF" : mixHex(eff, "#FFFFFF", 0.08);
            var edge = mixHex(eff, pickContrastText(eff), 0.34);
            var mode = slicerMode || (/advancedslicer|chiclet/.test(t) ? "tiles" : "") || (h >= 44 ? "list" : "dropdown");
            if (mode === "list" && h < 22) mode = "dropdown";
            var frame = ' stroke="' + edge + '" stroke-width="0.9"';
            if (mode === "tiles") {
                var upright = h > w && h >= 40, nt = upright ? clampNum(Math.floor(h / 20), 2, 6) : clampNum(Math.floor(w / 44), 2, 5);
                for (i = 0; i < nt; i++) {
                    var tw0 = upright ? w : (w - 4 * (nt - 1)) / nt, th0 = upright ? Math.min(18, h / nt - 4) : Math.min(20, h);
                    out += rect(x + (upright ? 0 : i * (tw0 + 4)), y + (upright ? i * (h / nt) : (h > 30 ? 0 : (h - th0) / 2)), tw0, th0, i ? box : c[0], 3, i ? frame : "") +
                        rect(x + (upright ? 0 : i * (tw0 + 4)) + tw0 * 0.25, y + (upright ? i * (h / nt) : (h > 30 ? 0 : (h - th0) / 2)) + th0 / 2 - 1.5, tw0 * 0.5, 3, i ? edge : mixHex(c[0], "#FFFFFF", 0.7), 1.5);
                }
            } else if (mode === "list") {
                var nl = clampNum(Math.floor(h / 13), 1, 12);
                for (i = 0; i < nl; i++) {
                    out += rect(x + 0.5, y + i * 13 + 2, 7.5, 7.5, i ? box : c[0], 1.5, i ? frame : "") + rect(x + 13, y + i * 13 + 4, Math.min(w - 14, [46, 34, 54, 40][i % 4]), 3.6, grid, 1.8);
                }
            } else if (mode === "range") {
                var ty = h >= 30 ? y + 24 : y + h / 2;
                if (h >= 30) out += rect(x, y, w / 2 - 3, 14, box, 2, frame) + rect(x + w / 2 + 3, y, w / 2 - 3, 14, box, 2, frame);
                out += line(x + 4, ty, x + w - 4, ty, edge, 1.4) + line(x + w * 0.2, ty, x + w * 0.8, ty, c[0], 2);
                [0.2, 0.8].forEach(function (f) { out += '<circle cx="' + rnd(x + w * f) + '" cy="' + rnd(ty) + '" r="3.2" fill="' + box + '" stroke="' + c[0] + '" stroke-width="1.4"/>'; });
            } else {
                var dh = Math.min(16, h);
                var dy = h > 30 ? y : y + (h - dh) / 2, ax = x + w - 9, ay = dy + dh / 2 - 1.3;
                out += rect(x, dy, w, dh, box, 2, frame) +
                    '<path d="M' + rnd(ax - 2.8) + ' ' + rnd(ay) + 'l2.8 2.8l2.8 -2.8" fill="none" stroke="' + pickContrastText(box) + '" stroke-width="1.2" stroke-linecap="round" stroke-linejoin="round"/>';
            }
        }
        return out;
    }

    function renderReportLookSvg(pg, visuals, theme, unitsPerPx) {
        var u = unitsPerPx > 0 ? unitsPerPx : Math.max(320, lookNum(pg.width, 1280)) / canvasPx.multi;
        var PW = Math.max(320, lookNum(pg.width, 1280)) / u;
        var PH = Math.max(200, lookNum(pg.height, 720)) / u;
        var th = lookTheme(theme);
        var pst = pg.style || {};
        var pageBg = mixHex(th.pageBg, safeHex(pst.bg_color, th.pageBg), clampNum(lookNum(pst.bg_alpha, 1), 0, 1));
        var defs = [], groups = [], overlay = [], layers = [], jobs = [];

        var boxes = visuals.map(function (v) {
            var kind = lookKind(v);
            var thin = kind === "shape" || kind === "textbox" || kind === "image" || kind === "button";
            var x0 = clampNum(lookNum(v.x, 0) / u, 0, PW - 15), y0 = clampNum(lookNum(v.y, 0) / u, 0, PH - 11);
            var x1 = Math.min(PW, (lookNum(v.x, 0) + lookNum(v.width, 160)) / u), y1 = Math.min(PH, (lookNum(v.y, 0) + lookNum(v.height, 100)) / u);
            return { v: v, kind: kind, x: x0, y: y0, w: Math.max(thin ? 1 : 15, x1 - x0), h: Math.max(thin ? 1 : 11, y1 - y0) };
        });

        // Colour that is really behind a point: the page plus every filled layer below it
        function sampleBg(px, py) {
            return layers.reduce(function (acc, l) {
                var inside = px >= l.x && px <= l.x + l.w && py >= l.y && py <= l.y + l.h;
                if (inside && l.oval) inside = Math.pow((px - l.x - l.w / 2) / (l.w / 2), 2) + Math.pow((py - l.y - l.h / 2) / (l.h / 2), 2) <= 1;
                return inside ? mixHex(acc, l.color, l.alpha) : acc;
            }, pageBg);
        }

        boxes.forEach(function (b, idx) {
            var v = b.v, kind = b.kind, st = v.style || {};
            var x = b.x, y = b.y, w = b.w, h = b.h, cx = x + w / 2, cy = y + h / 2;
            var hasBroken = (v.broken_refs || []).length > 0 || !!(v.fields && v.fields.some(function (f) { return f.broken; }));
            var selected = idx === activeVisIdx;
            var clipId = "xrlook-" + activePageIdx + "-" + idx;
            var parts = [], under = sampleBg(cx, cy), eff = under;
            var boxFill = "transparent", boxAlpha = 1, boxStroke = "none", boxSw = 1, boxRx = 0, boxFilter = "";
            var flds = lookFields(v);
            var hiddenPrio = v.hidden ? 10 : 0;

            // Text is placed after all visuals are laid out, so overlapping or covered labels can be left out
            function putText(str, ax, base, size, weight, fill, anchor, prio) {
                if (!str) return;
                var tw = textWidth(str, size, weight, th.font);
                var left = anchor === "middle" ? ax - tw / 2 : (anchor === "end" ? ax - tw : ax);
                var job = {
                    idx: idx, prio: selected ? -1 : prio + hiddenPrio, x: left, y: base - size * 1.08, w: tw, h: size * 1.34,
                    svg: '<text x="' + rnd(ax) + '" y="' + rnd(base) + '" font-size="' + rnd(size) + '" font-weight="' + weight + '" fill="' + fill + '"' +
                        (anchor && anchor !== "start" ? ' text-anchor="' + anchor + '"' : '') + '>' + escHtml(str) + '</text>'
                };
                jobs.push(job);
                parts.push(job);
            }
            // Multi-line block for textboxes, shapes and buttons
            function putBlock(str, o) {
                var pad = Math.min(6, w * 0.06), rPad = triSize ? Math.max(pad, triSize + 6) : pad, maxW = w - pad - rPad;
                var size = clampNum(o.size, 10, 17);
                var fitLines = Math.floor((h + 3) / (size * 1.34));
                if (!fitLines && h >= 11) { size = 9.5; fitLines = 1; }
                if (fitLines && size > 11 && wrapLabel(str, maxW, size, o.weight, th.font, 9).length > fitLines) {
                    size = 11;
                    fitLines = Math.max(1, Math.floor((h + 3) / (size * 1.34)));
                }
                var lines = fitLines ? wrapLabel(str, maxW, size, o.weight, th.font, Math.min(fitLines, o.maxLines || 4)) : [];
                if (!lines.length) return;
                var lh = size * 1.34, total = lines.length * lh;
                var top = o.center || h < size * 3 || h < total + 6 ? cy - total / 2 : y + 3;
                var anchor = o.align === "center" ? "middle" : (o.align === "right" ? "end" : "start");
                var mid = (x + pad + x + w - rPad) / 2;
                var ax = anchor === "middle" ? mid : (anchor === "end" ? x + w - rPad : x + pad);
                var tw = Math.max.apply(null, lines.map(function (l) { return textWidth(l, size, o.weight, th.font); }));
                lines.forEach(function (l, k) {
                    // Per line: a see-through box can cross the edge of a banner
                    var bg = o.bg || sampleBg(anchor === "middle" ? mid : (anchor === "end" ? ax - tw / 2 : ax + tw / 2), top + lh * (k + 0.5));
                    var fill = pickContrastText(bg, o.muted ? mixHex(pickContrastText(bg, th.fg), bg, 0.3) : (o.color || th.fg), size < 14 ? 4.5 : 3);
                    putText(l, ax, top + lh * k + size * 1.06, size, o.weight, fill, anchor, o.prio || 0);
                });
            }
            function naturalPx(pt, dflt) { return pt > 0 ? pt * 1.333 / u : dflt; }

            if (kind === "group") {
                // Hit area only; the outline shows on hover or selection
            } else if (kind === "shape") {
                var stype = String(st.shape_type || "").toLowerCase().replace(/[^a-z]/g, "");
                var lineCol = st.line_show === false ? "" : safeHex(st.line_color, st.line_show === true ? th.border : "");
                var lineW = clampNum(lookNum(st.line_weight, 1) / u, 0.7, 8);
                if (stype === "line") {
                    var lc = lineCol || safeHex(st.fill_color, mixHex(under, th.fg, 0.35));
                    parts.push(w >= h
                        ? '<line x1="' + rnd(x) + '" y1="' + rnd(cy) + '" x2="' + rnd(x + w) + '" y2="' + rnd(cy) + '" stroke="' + lc + '" stroke-width="' + rnd(lineW) + '"/>'
                        : '<line x1="' + rnd(cx) + '" y1="' + rnd(y) + '" x2="' + rnd(cx) + '" y2="' + rnd(y + h) + '" stroke="' + lc + '" stroke-width="' + rnd(lineW) + '"/>');
                } else {
                    var known = safeHex(st.fill_color, st.fill_show === true ? th.colors[0] : "");
                    var sAlpha = st.fill_show === false ? 0 : (known ? clampNum(lookNum(st.fill_alpha, 1), 0, 1) : 0.5);
                    var sFill = known || mixHex(pageBg, th.fg, 0.1);
                    var paint = ' fill="' + (sAlpha ? sFill : "none") + '" fill-opacity="' + rnd(sAlpha) + '"' + (lineCol ? ' stroke="' + lineCol + '" stroke-width="' + rnd(lineW) + '"' : '');
                    if (stype === "oval" || stype === "ellipse" || stype === "circle") {
                        parts.push('<ellipse cx="' + rnd(cx) + '" cy="' + rnd(cy) + '" rx="' + rnd(w / 2) + '" ry="' + rnd(h / 2) + '"' + paint + '/>');
                    } else if (LOOK_POLYGONS[stype]) {
                        parts.push('<polygon points="' + LOOK_POLYGONS[stype].split(" ").map(function (q) {
                            var xy = q.split(",");
                            return rnd(x + w * xy[0] / 100) + "," + rnd(y + h * xy[1] / 100);
                        }).join(" ") + '"' + paint + '/>');
                    } else {
                        var round = lookNum(st.shape_round, 0);
                        var sr = stype === "pill" ? h / 2 : (round ? Math.min(w, h) / 2 * clampNum(round, 0, 100) / 100 : (stype.indexOf("round") !== -1 ? 10 / u : lookNum(st.border_radius, 0) / u));
                        parts.push('<rect x="' + rnd(x) + '" y="' + rnd(y) + '" width="' + rnd(w) + '" height="' + rnd(h) + '" rx="' + rnd(Math.min(sr, w / 2, h / 2)) + '"' + paint + '/>');
                    }
                    if (sAlpha) layers.push({ idx: idx, x: x, y: y, w: w, h: h, color: sFill, alpha: sAlpha, hidden: v.hidden, oval: stype === "oval" || stype === "ellipse" || stype === "circle" });
                    eff = mixHex(under, sFill, sAlpha);
                }
            } else if (kind === "image") {
                var isPageBg = w * h >= PW * PH * 0.7;
                if (!isPageBg && !hasBroken) {
                    var imgInk = mixHex(under, pickContrastText(under), 0.38);
                    boxStroke = mixHex(under, pickContrastText(under), 0.24);
                    boxRx = 2;
                    var ic = clampNum(Math.min(w, h) * 0.5, 0, 26);
                    if (ic >= 7) {
                        parts.push('<g transform="translate(' + rnd(cx - ic / 2) + ',' + rnd(cy - ic / 2) + ') scale(' + rnd(ic / 20) + ')" fill="none" stroke="' + imgInk + '" stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round" pointer-events="none">' +
                            '<rect x="1.5" y="3.5" width="17" height="13" rx="2"/><circle cx="6.6" cy="8" r="1.5"/><path d="M3 15l4.6-4 3 2.4 3.4-3.4 3.6 3.4"/></g>');
                    }
                }
            } else if (kind === "textbox" || kind === "button") {
                var bAlpha = kind === "textbox"
                    ? (st.bg_show === true ? clampNum(lookNum(st.bg_alpha, 1), 0, 1) : 0)
                    : (st.fill_show === false ? 0 : (safeHex(st.fill_color, "") ? clampNum(lookNum(st.fill_alpha, 1), 0, 1) : 1));
                var bFill = kind === "textbox" ? safeHex(st.bg_color, th.visualBg) : safeHex(st.fill_color, mixHex(under, pickContrastText(under), 0.07));
                if (bAlpha) {
                    boxFill = bFill; boxAlpha = bAlpha;
                    layers.push({ idx: idx, x: x, y: y, w: w, h: h, color: bFill, alpha: bAlpha, hidden: v.hidden });
                }
                eff = mixHex(under, bFill, bAlpha);
                boxStroke = kind === "textbox"
                    ? (st.border_show === true ? safeHex(st.border_color, th.border) : "none")
                    : (st.line_show === false ? "none" : safeHex(st.line_color, st.border_show === true ? safeHex(st.border_color, th.border) : (bAlpha && !safeHex(st.fill_color, "") ? mixHex(under, pickContrastText(under), 0.2) : "none")));
                boxRx = kind === "textbox" ? lookNum(st.border_radius, 0) / u : Math.min(lookNum(st.border_radius, 6) / u + 1, h / 2);
            } else if (kind !== "nav") {
                // Data visuals: card chrome
                var shown = st.bg_show !== false;
                boxAlpha = hasBroken ? 1 : (shown ? clampNum(lookNum(st.bg_alpha, 1), 0, 1) : 0);
                boxFill = hasBroken ? LOOK_BAD_BG : safeHex(st.bg_color, th.visualBg);
                eff = mixHex(under, boxFill, boxAlpha);
                if (boxAlpha) layers.push({ idx: idx, x: x, y: y, w: w, h: h, color: boxFill, alpha: boxAlpha, hidden: v.hidden });
                boxRx = lookNum(st.border_radius, th.radius) / u;
                var softEdge = mixHex(eff, pickContrastText(eff), 0.14);
                if (st.border_show === true) boxStroke = safeHex(st.border_color, th.border);
                else if (boxAlpha >= 0.05 && st.border_show !== false) boxStroke = contrastRatio(th.border, eff) < 2.2 ? th.border : softEdge;
                else if (boxAlpha >= 0.05 && contrastRatio(eff, under) < 1.06) boxStroke = softEdge;
                if (!hasBroken && boxAlpha > 0.9 && (st.shadow === true || (st.shadow !== false && relLuminance(pageBg) > 0.5))) boxFilter = ' filter="url(#xrayCardShadow)"';
            }
            if (hasBroken) {
                if (v.decorative || kind === "textbox" || kind === "button" || kind === "shape" || kind === "image" || kind === "nav") {
                    boxFill = LOOK_BAD_BG; boxAlpha = 1; eff = LOOK_BAD_BG; parts = [];
                    layers.push({ idx: idx, x: x, y: y, w: w, h: h, color: LOOK_BAD_BG, alpha: 1, hidden: v.hidden });
                }
                boxStroke = LOOK_BAD;
                boxSw = 1.6;
            }
            if (v.hidden && boxStroke === "none" && kind !== "group") boxStroke = mixHex(eff, pickContrastText(eff), 0.45);

            var ink = pickContrastText(eff, hasBroken ? "#1E293B" : th.fg);
            var muted = pickContrastText(eff, mixHex(ink, eff, 0.28));
            // A see-through visual can cross a banner, so text is matched to what lies behind that text
            function inkAt(px, py, pref) { return boxAlpha < 1 ? pickContrastText(sampleBg(px, py), pref) : pref; }
            var colors = hasBroken ? LOOK_BAD_COLORS : th.colors.slice(0, 4).map(function (q, k) {
                return mixHex(eff, visibleFill(eff, k === 0 ? safeHex(st.accent_color, q) : q), 0.92);
            });
            var triSize = hasBroken ? clampNum(Math.min(w, h) * 0.34, 8, 14) : 0;

            if (kind === "textbox") {
                var body = lookText(v.text), heading = lookText(v.title);
                var oneLine = body.indexOf("\n") === -1 && body.length <= 70;
                if (body || heading) {
                    putBlock(body || heading, {
                        size: Math.max(oneLine || st.text_size >= 14 ? 11 : 10, naturalPx(st.text_size, oneLine ? Math.min(h * 0.46, 13) : 10)),
                        weight: st.text_bold || (st.text_bold === undefined && oneLine && h * u <= 64) ? 600 : 400,
                        color: hasBroken ? "#1E293B" : st.text_color, align: st.text_align, bg: hasBroken || boxAlpha === 1 && boxFill !== "transparent" ? eff : ""
                    });
                } else {
                    putBlock("Text Box", { size: 10, weight: 400, muted: true, align: st.text_align, prio: 6 });
                }
            } else if (kind === "shape") {
                putBlock(lookText(v.text), {
                    size: Math.max(11, naturalPx(st.text_size, 11)), weight: st.text_bold ? 700 : 500,
                    color: hasBroken ? "#1E293B" : st.text_color, align: st.text_align || "center", center: true, bg: eff
                });
            } else if (kind === "button") {
                var label = lookText(st.button_text) || lookText(v.title);
                var blank = !label && st.fill_show === false;
                if (!blank) {
                    putBlock(label || "Button", {
                        size: clampNum(naturalPx(st.text_size, 10), 10, 13), weight: 600, maxLines: 2, muted: !label,
                        color: hasBroken ? "#1E293B" : st.text_color, align: st.text_align || "center", center: true, bg: eff, prio: label ? 0 : 6
                    });
                }
            } else if (kind === "nav") {
                drawNavigator();
            } else if (kind !== "group" && kind !== "image") {
                drawDataVisual();
            }

            function drawNavigator() {
                var item = registry[activeItemId] || {};
                var names = String(v.type).toLowerCase() === "pagenavigator"
                    ? (item.pages || []).map(function (p, i) { return { name: lookText(p.name), on: i === activePageIdx, hidden: p.hidden }; }).filter(function (p) { return !p.hidden || p.on; })
                    : [];
                if (names.length < 2) names = [{ on: true }, {}, {}, {}];
                var upright = h > w, navW = upright || !triSize ? w : Math.max(24, w - triSize - 7);
                var n = clampNum(names.length, 2, Math.max(2, Math.floor(upright ? h / 17 : navW / 46)));
                var at = names.findIndex(function (p) { return p.on; });
                if (at >= n) names.splice(n - 1, 0, names[at]);
                var gap = 3, pw = upright ? w : (navW - gap * (n - 1)) / n, ph = upright ? (h - gap * (n - 1)) / n : h;
                var off = mixHex(under, pickContrastText(under), 0.08);
                for (var i = 0; i < n; i++) {
                    var nx = upright ? x : x + i * (pw + gap), ny = upright ? y + i * (ph + gap) : y;
                    var nf = names[i].on ? (hasBroken ? LOOK_BAD : safeHex(st.fill_color, th.colors[0])) : off;
                    parts.push('<rect x="' + rnd(nx) + '" y="' + rnd(ny) + '" width="' + rnd(pw) + '" height="' + rnd(ph) + '" rx="' + rnd(Math.min(4, ph / 2)) + '" fill="' + nf + '" pointer-events="none"/>');
                    var nLbl = ph >= 13 ? fitLabel(names[i].name, pw - 8, 9.5, 600, th.font) : "";
                    if (nLbl) putText(nLbl, nx + pw / 2, ny + ph / 2 + 3.4, 9.5, 600, pickContrastText(nf, names[i].on ? "" : th.fg), "middle", 3);
                    else parts.push('<rect x="' + rnd(nx + pw * 0.25) + '" y="' + rnd(ny + ph / 2 - 1.5) + '" width="' + rnd(pw * 0.5) + '" height="3" rx="1.5" fill="' + mixHex(nf, pickContrastText(nf), 0.4) + '" pointer-events="none"/>');
                }
            }

            function drawDataVisual() {
                var pad = clampNum(w * 0.06, 3, 7), padY = clampNum(h * 0.08, 3, 7);
                var ttl = lookTitle(v, st, kind, flds);
                var right = x + w - pad - (triSize ? triSize + 3 : 0);
                var top = y + clampNum(h * 0.06, 2, 6);
                var bandBg = !hasBroken && safeHex(st.title_bg, "");
                var headX = st.title_align === "right" ? right - 2 : (st.title_align === "center" ? cx : x + pad + 2);
                function titleInk(ty) { return pickContrastText(bandBg || (boxAlpha < 1 ? sampleBg(headX, ty) : eff), hasBroken ? "#1E293B" : safeHex(st.title_color, bandBg ? "" : th.fg)); }
                var tInk = titleInk(top + 7);

                if (v.is_custom_visual && w >= 118 && h >= 30) {
                    var tag = w >= 200 ? "Custom Visual" : "Custom", tagW = textWidth(tag, 9.5, 600, th.font) + 10;
                    var tagBg = mixHex(eff, colors[0], 0.16);
                    parts.push('<rect x="' + rnd(right - tagW) + '" y="' + rnd(top) + '" width="' + rnd(tagW) + '" height="14" rx="7" fill="' + tagBg + '"/>');
                    putText(tag, right - tagW / 2, top + 10.4, 9.5, 600, pickContrastText(tagBg, colors[0]), "middle", 2);
                    right -= tagW + 5;
                    if (!ttl.text) top += 17;
                }

                // Leave room for a textbox that sits on top of this visual, usually as its heading
                var inset = 0;
                boxes.forEach(function (o) {
                    if (o.kind !== "textbox" || !lookText(o.v.text) || (o.v.hidden && !v.hidden)) return;
                    if (o.x < x + w - 4 && o.x + o.w > x + 4 && o.y >= y - 4 && o.y + o.h > y + 4 && o.y + o.h <= y + h * 0.6) {
                        inset = Math.max(inset, o.y + o.h);
                        if (!ttl.own && o.y < y + 14) ttl.text = "";
                    }
                });

                var font = th.font, weight = st.title_bold ? 700 : 600;
                var align = st.title_align === "center" ? "middle" : (st.title_align === "right" ? "end" : "start");
                var size = clampNum(naturalPx(st.title_size, 14 * 1.333 / u), 11, 14);
                var flat = h < 34;
                var mode = st.slicer_mode;

                if (kind === "slicer" && flat && w >= 50 && ttl.text) {
                    // Short and wide: label on the left, control on the right
                    var lblW = fitLabel(ttl.text, Math.max((w - pad * 2) * 0.54, Math.min(w - pad * 2 - 26, 48)), 11, weight, font);
                    if (lblW && h >= 14) putText(lblW, x + pad, cy + 3.9, 11, weight, tInk, "start", ttl.own ? 1 : 2);
                    var used = lblW && h >= 14 ? Math.max(textWidth(lblW, 11, weight, font) + 8, (w - pad * 2) * 0.42) : 0;
                    parts.push(lookSchematic(kind, v.type, { x: x + pad + used, y: y + 3, w: right - x - pad - used, h: h - 6 }, colors, eff, flds, mode === "list" ? "dropdown" : mode));
                    return;
                }

                var maxW = right - x - pad, lines = [];
                if (ttl.text && h >= 15 && maxW > 14) {
                    var full = ttl.text.replace(/\s+/g, " ");
                    if (textWidth(full, size, weight, font) > maxW) size = 11;
                    if (textWidth(full, size, weight, font) > maxW) size = 10;
                    var twoLines = h >= 50 || (h >= 34 && kind === "card");
                    if (textWidth(full, size, weight, font) > maxW && twoLines) lines = wrapLabel(full, maxW, h >= 50 ? 11 : 10, weight, font, 2);
                    else lines = [fitLabel(full, maxW, size, weight, font)].filter(Boolean);
                    if (lines.length === 2) size = h >= 50 ? 11 : 10;
                }
                var lh = size * 1.34;
                if (lines.length && h < 24) top = cy - lh / 2;
                if (bandBg && lines.length) {
                    var bandH = top - y + lines.length * lh + 1;
                    parts.push('<rect x="' + rnd(x) + '" y="' + rnd(y) + '" width="' + rnd(w) + '" height="' + rnd(Math.min(bandH, h)) + '" fill="' + bandBg + '"/>');
                }
                lines.forEach(function (l, k) {
                    var ax = align === "middle" ? (x + pad + right) / 2 : (align === "end" ? right : x + pad);
                    putText(l, ax, top + lh * k + size * 1.06, size, weight, titleInk(top + lh * (k + 0.5)), align, ttl.own ? 1 : 2);
                });
                if (lines.length) top += lines.length * lh + (bandBg ? 2 : 0);
                var sub = lookText(st.subtitle);
                if (sub && y + h - top >= 40) {
                    var subR = lines.length ? x + w - pad : right;
                    putText(fitLabel(sub, subR - x - pad, 9.5, 400, font), align === "middle" ? (x + pad + subR) / 2 : (align === "end" ? subR : x + pad), top + 10, 9.5, 400, inkAt(headX, top + 7, muted), align, 4);
                    top += 13;
                }
                if (st.divider_show === true && lines.length) {
                    top += 2;
                    parts.push('<line x1="' + rnd(x + pad) + '" y1="' + rnd(top) + '" x2="' + rnd(x + w - pad) + '" y2="' + rnd(top) + '" stroke="' + safeHex(st.divider_color, th.border) + '" stroke-width="0.8"/>');
                }
                top = Math.max(top, inset) + 3;
                var p = { x: x + pad, y: top, w: w - pad * 2, h: y + h - padY - top };
                if (triSize && !lines.length && kind !== "card") { p.y = Math.max(p.y, y + triSize + 5); p.h = y + h - padY - p.y; }

                if (kind === "card" || kind === "kpi") {
                    var names = !ttl.text || flds.all.length > 1 ? flds.all : [];
                    if (kind === "kpi") names = [];
                    if (names.length < 2 || p.h < 22) names = [];
                    var perRow = clampNum(Math.floor(p.w / 66), 1, Math.max(1, names.length));
                    var rowsK = names.length ? clampNum(Math.floor(p.h / 26), 1, Math.ceil(names.length / perRow)) : 1;
                    var cells = Math.max(1, Math.min(names.length, perRow * rowsK));
                    var cw = p.w / perRow, ch = p.h / rowsK;
                    for (var i = 0; i < cells; i++) {
                        var kx = p.x + cw * (i % perRow), cellY = p.y + ch * Math.floor(i / perRow), ky = cellY;
                        if (names.length) {
                            putText(fitLabel(names[i], cw - 8, 10, 600, font), kx, ky + 10.6, 10, 600, inkAt(kx + 4, ky + 7, ink), "start", 2);
                            ky += 15;
                            if (i % perRow) parts.push('<line x1="' + rnd(kx - 5) + '" y1="' + rnd(cellY + 1) + '" x2="' + rnd(kx - 5) + '" y2="' + rnd(cellY + Math.min(ch, 32) - 2) + '" stroke="' + mixHex(eff, ink, 0.14) + '" stroke-width="0.8"/>');
                        }
                        var left = cellY + ch - ky;
                        var barW = Math.max(2, Math.min((cw - (names.length ? 10 : 0)) * 0.58, 110));
                        var barH = clampNum(left * 0.55, 3.5, 13);
                        if (align === "middle" && !names.length) kx = cx - barW / 2;
                        else if (align === "end" && !names.length) kx = x + w - pad - barW;
                        if (left >= 3) parts.push('<rect x="' + rnd(kx) + '" y="' + rnd(ky + 1) + '" width="' + rnd(barW) + '" height="' + rnd(barH) + '" rx="' + rnd(Math.min(2.5, barH / 2)) + '" fill="' + colors[0] + '"/>');
                        p.used = ky + 1 + barH;
                    }
                    if (kind === "kpi" && y + h - p.used >= 22) {
                        parts.push(lookSchematic("area", "", { x: p.x, y: p.used + 6, w: p.w, h: y + h - padY - p.used - 6 }, [mixHex(eff, colors[0], 0.6)].concat(colors.slice(1)), eff, { series: [], vals: [] }));
                    }
                } else if (kind === "table" || kind === "matrix") {
                    drawGrid(p);
                } else if (kind === "blank") {
                    if (p.h >= 16) parts.push('<g pointer-events="none">' + lookSchematic("narrative", "", { x: p.x, y: p.y, w: p.w * 0.6, h: Math.min(p.h, 27) }, colors, eff, flds) + '</g>');
                } else {
                    // Measure names as legend for multi-measure charts
                    if (flds.vals.length > 1 && !flds.series.length && p.h >= 52 && p.w >= 110 && /^(column|bar|line|area|combo)$/.test(kind)) {
                        var lx = p.x;
                        flds.vals.slice(0, 3).forEach(function (nm, k) {
                            var lt = fitLabel(nm, Math.min(120, p.x + p.w - lx - 9), 9.5, 400, font);
                            if (!lt) { lx = p.x + p.w; return; }
                            parts.push('<rect x="' + rnd(lx) + '" y="' + rnd(p.y + 4) + '" width="5.5" height="5.5" rx="1.2" fill="' + colors[k] + '"/>');
                            putText(lt, lx + 8.5, p.y + 10, 9.5, 400, inkAt(lx + 10, p.y + 7, muted), "start", 4);
                            lx += textWidth(lt, 9.5, 400, font) + 20;
                        });
                        p.y += 17; p.h -= 17;
                    }
                    parts.push(lookSchematic(kind, v.type, p, colors, eff, flds, mode));
                }
            }

            function drawGrid(p) {
                if (p.w < 16 || p.h < 6) return;
                var hdr = hasBroken ? LOOK_BAD : safeHex(st.header_bg, "") || visibleFill(eff, th.accent);
                // A mid-tone accent gets slightly darker so white column names stay readable
                if (!st.header_bg && contrastRatio(hdr, "#FFFFFF") >= 3) while (contrastRatio(hdr, "#FFFFFF") < 4.55) hdr = mixHex(hdr, "#000000", 0.08);
                var names = kind === "matrix" ? flds.cats.slice(0, 1).concat(flds.vals) : flds.all;
                var hh = p.h >= 26 && names.length ? 16 : clampNum(p.h * 0.22, 3, 9);
                var cols = [], total = 0;
                names.every(function (nm) {
                    var need = clampNum(textWidth(nm, 9.5, 600, th.font) + 10, 30, 92);
                    if (cols.length && total + need > p.w * 1.1) return false;
                    cols.push({ name: nm, w: need });
                    total += need;
                    return cols.length < 8;
                });
                if (!cols.length) { cols = [{ w: 36 }, { w: 32 }, { w: 32 }]; total = 100; }
                cols.forEach(function (q) { q.w = q.w * p.w / total; });
                var grid = mixHex(eff, ink, 0.14), bone = mixHex(eff, ink, 0.17), rowH = 13;
                var rows = Math.floor((p.h - hh) / rowH);
                var gh = rows ? hh + rows * rowH : p.h;
                parts.push('<rect x="' + rnd(p.x) + '" y="' + rnd(p.y) + '" width="' + rnd(p.w) + '" height="' + rnd(hh) + '" rx="1.5" fill="' + hdr + '"/>');
                if (contrastRatio(hdr, eff) < 1.25) parts.push('<line x1="' + rnd(p.x) + '" y1="' + rnd(p.y + hh) + '" x2="' + rnd(p.x + p.w) + '" y2="' + rnd(p.y + hh) + '" stroke="' + colors[0] + '" stroke-width="1.2"/>');
                var svg = "", r, cxL = p.x;
                for (r = 0; r < rows; r++) {
                    if (r % 2) svg += '<rect x="' + rnd(p.x) + '" y="' + rnd(p.y + hh + r * rowH) + '" width="' + rnd(p.w) + '" height="' + rowH + '" fill="' + mixHex(eff, colors[0], 0.06) + '"/>';
                    svg += '<line x1="' + rnd(p.x) + '" y1="' + rnd(p.y + hh + (r + 1) * rowH) + '" x2="' + rnd(p.x + p.w) + '" y2="' + rnd(p.y + hh + (r + 1) * rowH) + '" stroke="' + grid + '" stroke-width="0.7"/>';
                }
                cols.forEach(function (q, k) {
                    if (k) svg += '<line x1="' + rnd(cxL) + '" y1="' + rnd(p.y + hh) + '" x2="' + rnd(cxL) + '" y2="' + rnd(p.y + gh) + '" stroke="' + grid + '" stroke-width="0.7"/>';
                    for (r = 0; r < rows; r++) {
                        var indent = kind === "matrix" && k === 0 && r % 3 ? 7 : 0;
                        svg += '<rect x="' + rnd(cxL + 5 + indent) + '" y="' + rnd(p.y + hh + r * rowH + 4.8) + '" width="' + rnd(Math.max(4, Math.min(q.w - 12 - indent, 60) * [0.72, 0.55, 0.84, 0.62][(r + k) % 4])) + '" height="3.4" rx="1.7" fill="' + bone + '"/>';
                    }
                    if (hh === 16 && q.name) putText(fitLabel(q.name, q.w - 6, 9.5, 600, th.font), cxL + 5, p.y + 11.4, 9.5, 600, pickContrastText(hdr, hasBroken ? "#FFFFFF" : safeHex(st.header_color, "#FFFFFF")), "start", 3);
                    cxL += q.w;
                });
                parts.push(svg);
            }

            var hitH = Math.max(h, 6), hitW = Math.max(w, 6);
            defs.push('<clipPath id="' + clipId + '"><rect x="' + rnd(x) + '" y="' + rnd(y) + '" width="' + rnd(w) + '" height="' + rnd(h) + '" rx="' + rnd(Math.min(boxRx, w / 2, h / 2)) + '"/></clipPath>');
            var cls = selected ? " is-selected" : "";
            if (selected && hasBroken && pulseBrokenOnce) cls += " is-broken-pulse";
            var opAttr = v.hidden ? ' opacity="0.68"' : '';
            var dash = v.hidden || kind === "image" || kind === "group" ? ' stroke-dasharray="4,3"' : '';
            var tip = kind === "group" ? "Visual Group: " + (v.title || "Group")
                : (v.title || v.type_label) + (v.hidden ? " [Hidden]" : "") + (hasBroken ? " [Broken Field Binding!]" : "") + " - Click to inspect bindings";
            groups.push({
                open: '<g class="xray-vis-group' + cls + '" data-xray-vis="' + idx + '" data-vtype="' + escHtml(v.type || "") + '"' + opAttr + '><title>' + escHtml(tip) + '</title>' +
                    '<rect class="vis-box" x="' + rnd(cx - hitW / 2) + '" y="' + rnd(cy - hitH / 2) + '" width="' + rnd(hitW) + '" height="' + rnd(hitH) + '" rx="' + rnd(Math.min(boxRx, w / 2, h / 2)) + '" fill="' + boxFill + '"' +
                    (boxAlpha < 1 ? ' fill-opacity="' + rnd(boxAlpha) + '"' : '') + ' stroke="' + boxStroke + '" stroke-width="' + boxSw + '"' + dash + boxFilter + '/><g clip-path="url(#' + clipId + ')">',
                parts: parts
            });

            // Warnings and selection go in a last layer, so a covering shape or image never hides them
            if (hasBroken) {
                var inset = selected ? 2.6 : 0;
                overlay.push('<g' + opAttr + '><rect class="xray-look-broken' + (selected && pulseBrokenOnce ? " is-pulse" : "") + '" x="' + rnd(x + inset) + '" y="' + rnd(y + inset) + '" width="' + rnd(Math.max(4, w - inset * 2)) + '" height="' + rnd(Math.max(4, h - inset * 2)) + '" rx="' + rnd(Math.min(boxRx, 6)) + '" fill="none" stroke="' + LOOK_BAD + '" stroke-width="1.7"' + dash + '/>' +
                    (triSize ? '<g data-xray-vis="' + idx + '" pointer-events="all" style="cursor:pointer">' + warnTriangle(Math.max(1, x + w - triSize - 4 - inset / 2), y + 3.5 + inset / 2, triSize) + '</g>' : '') + '</g>');
            }
            if (selected) {
                overlay.push('<rect class="xray-look-ring" x="' + rnd(cx - hitW / 2) + '" y="' + rnd(cy - hitH / 2) + '" width="' + rnd(hitW) + '" height="' + rnd(hitH) + '" rx="' + rnd(Math.min(boxRx, hitW / 2, hitH / 2)) + '" fill="none" stroke="var(--accent)" stroke-width="2.6"/>');
            }
        });
        lastLookPulse = pulseBrokenOnce;
        pulseBrokenOnce = false;

        // Place labels by priority; skip one that an opaque visual covers or that would touch a placed label
        function hit(a, b) {
            var ox = Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x), oy = Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y);
            return ox > 0.3 && oy > 0.3 ? ox * oy : 0;
        }
        var placed = [];
        jobs.slice().sort(function (a, b) { return a.prio - b.prio || b.idx - a.idx; }).forEach(function (j) {
            var covered = layers.some(function (l) { return l.idx > j.idx && !l.hidden && l.alpha >= 0.85 && hit(j, l) > j.w * j.h * 0.12; });
            if (covered || placed.some(function (q) { return hit(j, q) > 0; })) { j.svg = ""; return; }
            placed.push(j);
        });

        return '<svg class="xray-look-svg" viewBox="0 0 ' + rnd(PW) + ' ' + rnd(PH) + '" xmlns="http://www.w3.org/2000/svg" font-family="' + escHtml(th.font) + '">' +
            '<defs><filter id="xrayCardShadow" x="-10%" y="-10%" width="120%" height="130%"><feDropShadow dx="0" dy="0.8" stdDeviation="1.1" flood-color="#0F172A" flood-opacity="0.1"/></filter>' + defs.join("") + '</defs>' +
            '<rect class="xray-look-page" width="' + rnd(PW) + '" height="' + rnd(PH) + '" fill="' + pageBg + '"/>' +
            groups.map(function (g) {
                return g.open + g.parts.map(function (q) { return typeof q === "string" ? q : q.svg; }).join("") + '</g></g>';
            }).join("") +
            '<g pointer-events="none">' + overlay.join("") + '</g>' +
        '</svg>';
    }

    function canvasKey(item) { return (item.pages || []).length <= 1 ? "single" : "multi"; }

    function renderPageCanvasSvg(pg, visuals, item) {
        if (viewMode === "wireframe") return renderWireframeSvg(pg, visuals);
        lastLookPx = canvasPx[canvasKey(item)];
        return renderReportLookSvg(pg, visuals, item.theme, Math.max(320, lookNum(pg.width, 1280)) / lastLookPx);
    }

    // The canvas width is only known after layout: measure it and redraw the canvas when the estimate was off
    function fitPageCanvas(force) {
        var item = registry[activeItemId], repulse = !force && lastLookPulse;
        var wrap = drawerEl && drawerEl.classList.contains("is-open") && drawerEl.querySelector(".xray-svg-wrap");
        if (!wrap || !item || item.kind !== "report") return;
        lastLookPulse = false;
        if (wrap.clientWidth > 0) canvasPx[canvasKey(item)] = wrap.clientWidth;
        if (!force && (viewMode === "wireframe" || !lastLookPx || Math.abs(wrap.clientWidth / lastLookPx - 1) <= 0.04)) return;
        var pg = item.pages[Math.min(activePageIdx, item.pages.length - 1)];
        pulseBrokenOnce = repulse;
        wrap.innerHTML = renderPageCanvasSvg(pg, getVisibleVisuals(pg), item);
        lastLookPulse = false;
    }

    function setViewMode(mode) {
        viewMode = mode === "wireframe" ? "wireframe" : "report";
        try { window.localStorage.setItem(VIEW_MODE_KEY, viewMode); } catch (e) {}
        drawerEl.querySelectorAll("[data-xray-view-mode]").forEach(function (b) {
            b.setAttribute("aria-pressed", b.getAttribute("data-xray-view-mode") === viewMode ? "true" : "false");
        });
        fitPageCanvas(true);
    }

    window.addEventListener("resize", function () {
        clearTimeout(resizeTimer);
        resizeTimer = setTimeout(function () { fitPageCanvas(false); }, 150);
    });

    function renderDrawerContent() {
        var item = registry[activeItemId];
        if (!item) return;

        if (item.kind === "notebook") {
            var nbLang = String(item.language || "pyspark").toLowerCase();
            var nbLangLbl = nbLang === "sql" ? "Fabric Notebook (Spark SQL)" : "Fabric Notebook (PySpark)";
            var defLhBadge = item.default_lakehouse
                ? '<span class="badge badge-accent">Default Lakehouse: ' + escHtml(item.default_lakehouse) + '</span>'
                : '';
            var readsArr = item.reads || [];
            var writesArr = item.writes || [];
            var readsHtml = readsArr.length
                ? readsArr.map(function (r) {
                    var q = r.qualified || r.table || r.raw || "";
                    return '<span class="dep-chip">' + escHtml(q) + '</span>';
                }).join("")
                : '<span style="color:var(--fg-muted);font-size:12px">No upstream Delta tables detected</span>';
            var writesHtml = writesArr.length
                ? writesArr.map(function (w) {
                    var q = w.qualified || w.table || w.raw || "";
                    return '<span class="dep-chip" style="border-color:var(--accent);color:var(--accent)">' + escHtml(q) + '</span>';
                }).join("")
                : '<span style="color:var(--fg-muted);font-size:12px">No target Delta table writes detected</span>';
            var codeBodyHtml = item.code_html
                ? '<div class="code-block"><button type="button" class="copy-btn" data-copy="1">Copy Code</button><pre>' + item.code_html + '</pre></div>'
                : (item.code_preview
                    ? '<div class="code-block"><button type="button" class="copy-btn" data-copy="1">Copy Code</button><pre>' + escHtml(item.code_preview) + '</pre></div>'
                    : '<p style="margin:0;color:var(--fg-muted);font-size:12.5px">No notebook code preview stored.</p>');

            drawerEl.innerHTML =
                '<div class="xray-header">' +
                  '<div>' +
                    '<div class="model-meta"><span class="badge badge-dim">' + escHtml(nbLangLbl) + '</span><span class="badge">Workspace: ' + escHtml(item.workspace || "Fabric") + '</span>' + defLhBadge + '</div>' +
                    '<h3>' + escHtml(item.name) + '</h3>' +
                  '</div>' +
                  '<div class="xray-header-controls">' +
                    '<button type="button" class="lin-btn" data-xray-close="1">Close (Esc)</button>' +
                  '</div>' +
                '</div>' +
                '<div class="xray-body">' +
                  '<div class="card" style="padding:14px 16px;display:grid;gap:10px">' +
                    '<div><div style="font-size:11.5px;font-weight:700;color:var(--fg-muted);margin-bottom:5px">Reads From (' + readsArr.length + ')</div><div class="lin-list">' + readsHtml + '</div></div>' +
                    '<div><div style="font-size:11.5px;font-weight:700;color:var(--fg-muted);margin-bottom:5px">Writes To (' + writesArr.length + ')</div><div class="lin-list">' + writesHtml + '</div></div>' +
                  '</div>' +
                  '<div class="card" style="padding:14px 16px">' +
                    '<div style="font-size:12.5px;font-weight:700;margin-bottom:8px">Notebook Code Preview (' + escHtml(nbLang.toUpperCase()) + ')</div>' +
                    codeBodyHtml +
                  '</div>' +
                '</div>';
            return;
        }

        if (item.kind === "dataflow") {
            var genLbl = String(item.generation || "Gen1").replace(/^Gen/i, "");
            var genBadgeTxt = genLbl === "2" ? "Fabric Dataflow Gen2" : "Power BI Dataflow Gen1";
            var entHtml = (item.entities || []).length
                ? (item.entities || []).map(function (ent) {
                    var rolePill = ent.role ? '<span class="badge">' + escHtml(ent.role) + '</span>' : '';
                    return '<div class="card" style="padding:14px 16px">' +
                        '<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">' +
                          '<b>Query / Entity: <code>' + escHtml(ent.name) + '</code></b>' +
                          '<div class="model-meta">' + rolePill + '<span class="badge badge-dim">' + ent.columns_count + ' columns</span><span class="badge">' + ent.pq_steps + ' PQ steps</span></div>' +
                        '</div>' +
                        (ent.description ? '<div style="font-size:12px;color:var(--fg-muted);margin-top:4px">' + escHtml(ent.description) + '</div>' : '') +
                        (ent.pq_block_html || ent.pipeline_html || '') +
                        (!ent.pq_block_html ? (ent.m_html || '') : '') +
                    '</div>';
                }).join("")
                : '<div class="card"><p style="margin:0;color:var(--fg-muted)">Entity-level M definition was not returned by the workspace API (metadata-only Dataflow entry).</p></div>';

            drawerEl.innerHTML =
                '<div class="xray-header">' +
                  '<div>' +
                    '<div class="model-meta"><span class="badge badge-dim">' + escHtml(genBadgeTxt) + '</span><span class="badge">Workspace: ' + escHtml(item.workspace) + '</span></div>' +
                    '<h3>' + escHtml(item.name) + '</h3>' +
                    (item.description ? '<div style="font-size:12.5px;color:var(--fg-muted)">' + escHtml(item.description) + '</div>' : '') +
                  '</div>' +
                  '<div class="xray-header-controls">' +
                    '<button type="button" class="lin-btn" data-xray-close="1">Close (Esc)</button>' +
                  '</div>' +
                '</div>' +
                '<div class="xray-body">' + entHtml + '</div>';
            return;
        }

        // Report X-Ray Drawer
        var activeOrder = getActiveReportOrder();
        var posIdx = activeOrder.indexOf(activeItemId);
        var navHtml = activeOrder.length > 1 && posIdx !== -1
            ? '<button type="button" class="lin-btn" data-xray-step="-1" title="Previous report">&larr; Prev</button>' +
              '<span style="font-size:11.5px;color:var(--fg-muted);padding:0 4px">' + (posIdx + 1) + ' / ' + activeOrder.length + '</span>' +
              '<button type="button" class="lin-btn" data-xray-step="1" title="Next report">Next &rarr;</button>'
            : '';

        var pages = item.pages || [];
        var bodyInner = "";

        if (!pages.length) {
            bodyInner = '<div class="card"><p style="margin:0;color:var(--fg-muted)">Visual page layout is not stored yet for this report. Re-scan with Contributor+ workspace permissions or import the <code>.pbix</code> / <code>.pbip</code> file locally to inspect visual bindings.</p></div>';
        } else {
            var pg = pages[Math.min(activePageIdx, pages.length - 1)];
            var totalHidden = (pg.visuals || []).filter(function (v) { return v.hidden; }).length;
            var visuals = getVisibleVisuals(pg);
            var selVis = visuals[Math.min(activeVisIdx, Math.max(0, visuals.length - 1))] || null;

            var hidToggleHtml = totalHidden > 0
                ? '<button type="button" class="lin-btn ' + (showHiddenVisuals ? "active" : "") + '" data-xray-toggle-hidden="1">' +
                  (showHiddenVisuals ? "Hide" : "Show") + ' hidden (' + totalHidden + ')</button>'
                : '';

            var inspHtml = "";
            if (selVis) {
                var flds = selVis.fields || [];
                var fldsHtml = flds.length
                    ? flds.map(function (f) {
                        var pillParts = [];
                        if (f.broken) {
                            pillParts.push('<span class="badge badge-bad">Missing in Model</span>');
                        } else if (f.leftover) {
                            pillParts.push('<span class="badge badge-dim">Leftover (missing in model)</span>');
                        } else if (f.is_report_measure) {
                            pillParts.push('<span class="badge badge-warn">Report-Level DAX</span>');
                        }
                        if (f.is_implicit_measure) {
                            pillParts.push('<span class="badge badge-warn" title="Column aggregated directly on visual instead of explicit DAX measure">Implicit Agg</span>');
                        }
                        var statusPill = pillParts.length ? '<span style="display:inline-flex;gap:4px;flex-wrap:wrap">' + pillParts.join("") + '</span>' : '';
                        var btnRow = [];
                        if (!f.broken && !f.leftover && f.anchor_href) {
                            btnRow.push('<button type="button" class="lin-btn" style="padding:2px 7px;font-size:10.5px" data-xray-jump-anchor="' + escHtml(f.anchor_href) + '">View in Model &rarr;</button>');
                        }
                        if (!f.broken && !f.leftover && f.e2e_id && (!item.from_index || item.model_slug)) {
                            btnRow.push('<button type="button" class="lin-btn" style="padding:2px 7px;font-size:10.5px;border-color:var(--accent);color:var(--accent)" data-trace-e2e="' + escHtml(f.e2e_id) + '">Trace to SQL &rarr;</button>');
                        }
                        var btnsMarkup = btnRow.length ? '<div style="display:flex;gap:5px;flex-wrap:wrap;margin-top:5px">' + btnRow.join("") + '</div>' : '';
                        var itemCls = f.broken ? "is-broken" : (f.leftover ? "is-leftover" : "");
                        return '<div class="xray-field-item ' + itemCls + '">' +
                            '<div style="display:flex;justify-content:space-between;align-items:center;gap:4px">' +
                              '<span style="font-weight:650;color:var(--fg-muted);font-size:10.5px">' + escHtml(f.role) + '</span>' +
                              statusPill +
                            '</div>' +
                            '<div style="font-family:Consolas,monospace;font-weight:650;margin-top:2px">' + escHtml(f.ref) + '</div>' +
                            btnsMarkup +
                        '</div>';
                    }).join("")
                    : '<div style="color:var(--fg-muted)">Decorative / container visual (0 bound data fields).</div>';

                var selMarkup = "";
                if (selVis.selection) {
                    var selTxt = Array.isArray(selVis.selection)
                        ? selVis.selection.join(", ")
                        : (selVis.selection.condition || (Array.isArray(selVis.selection.values) ? selVis.selection.values.join(", ") : String(selVis.selection)));
                    if (selTxt) {
                        selMarkup = '<div style="margin-top:4px"><b style="font-size:11px;color:var(--fg-muted)">Slicer Selection:</b>' +
                            '<div style="margin-top:3px"><span class="dep-chip" style="border-color:var(--accent)">' + escHtml(selTxt) + '</span></div></div>';
                    }
                }
                var txtMarkup = "";
                if (selVis.text) {
                    txtMarkup = '<div style="margin-top:4px;font-size:11.5px;color:var(--fg-muted)"><b>Text:</b> ' + escHtml(midTrunc(selVis.text, 140)) + '</div>';
                }

                var seenFlt = {};
                var filterChips = [];
                function addHiddenFilters(arr, prefix) {
                    (arr || []).forEach(function (hf) {
                        var refPart = hf.ref || "";
                        var condPart = hf.condition || (hf.values && hf.values.length ? ("= " + hf.values.join(", ")) : "");
                        var bodyTxt = refPart && condPart && condPart.indexOf(refPart) === -1 ? (refPart + " " + condPart) : (condPart || refPart);
                        if (!bodyTxt) return;
                        var key = (prefix + ":" + bodyTxt).toLowerCase();
                        if (seenFlt[key]) return;
                        seenFlt[key] = 1;
                        seenFlt[(prefix + ": " + refPart).toLowerCase()] = 1;
                        var tag = (hf.hidden && hf.locked) ? "[Hidden/Locked]" : (hf.hidden ? "[Hidden]" : "[Locked]");
                        filterChips.push('<span class="dep-chip xray-filter-hidden" title="Hardcoded hidden or locked filter restricting viewer figures">' + escHtml(prefix + " " + tag + ": " + bodyTxt) + '</span>');
                    });
                }
                addHiddenFilters(selVis.hidden_hardcoded_filters, "Visual");
                addHiddenFilters(pg.hidden_hardcoded_filters, "Page");
                addHiddenFilters(item.hidden_hardcoded_filters, "Report");

                (selVis.broken_active_filters || []).forEach(function (bf) {
                    var bTxt = bf.ref + (bf.condition && bf.condition.indexOf(bf.ref) === -1 ? (" (" + bf.condition + ")") : "");
                    var bKey = ("active-missing:" + bTxt).toLowerCase();
                    if (!seenFlt[bKey]) {
                        seenFlt[bKey] = 1;
                        filterChips.push('<span class="dep-chip xray-filter-hidden" title="Active visual filter with condition on a missing model field">Visual [Missing Field]: ' + escHtml(bTxt) + '</span>');
                    }
                });

                (selVis.filters || []).forEach(function (x) {
                    var lbl = "Visual: " + x;
                    var lk = lbl.toLowerCase();
                    if (!seenFlt[lk]) { seenFlt[lk] = 1; filterChips.push('<span class="dep-chip">' + escHtml(lbl) + '</span>'); }
                });
                (pg.filters || []).forEach(function (x) {
                    var lbl = "Page: " + x;
                    var lk = lbl.toLowerCase();
                    if (!seenFlt[lk]) { seenFlt[lk] = 1; filterChips.push('<span class="dep-chip">' + escHtml(lbl) + '</span>'); }
                });
                (item.report_filters || []).forEach(function (x) {
                    var lbl = "Report: " + x;
                    var lk = lbl.toLowerCase();
                    if (!seenFlt[lk]) { seenFlt[lk] = 1; filterChips.push('<span class="dep-chip">' + escHtml(lbl) + '</span>'); }
                });
                var filtHtml = filterChips.length
                    ? '<div style="margin-top:6px"><b style="font-size:11px;color:var(--fg-muted)">Active Visual, Page &amp; Report Filters:</b><div class="lin-list" style="margin-top:4px">' +
                      filterChips.join("") + '</div></div>'
                    : '';

                var extraLeftovers = (selVis.leftover_refs || []).filter(function (lo) {
                    return lo && lo.kind !== "sort" && lo.kind !== "formatting";
                });
                var leftoverHtml = extraLeftovers.length
                    ? '<div class="xray-leftover-note"><b>Leftover filter reference (no condition):</b> ' +
                      extraLeftovers.map(function (lo) { return escHtml(lo.ref || ""); }).join(", ") +
                      '</div>'
                    : '';

                var staleBmHtml = "";
                if (item.stale_bookmarks && item.stale_bookmarks.length) {
                    var bmNames = item.stale_bookmarks.map(function (b) { return b.display_name || b.name || "Bookmark"; });
                    staleBmHtml =
                        '<div class="xray-stale-bm-note">' +
                          '<b>Filter-Restoring / Stale Bookmark' + (bmNames.length === 1 ? '' : 's') + ' (' + bmNames.length + '):</b> ' +
                          escHtml(bmNames.slice(0, 4).join(", ")) + (bmNames.length > 4 ? (' +' + (bmNames.length - 4) + ' more') : '') +
                        '</div>';
                }

                inspHtml =
                    '<div style="display:flex;gap:5px;flex-wrap:wrap">' +
                      '<span class="badge badge-accent">' + escHtml(selVis.type_label) + '</span>' +
                      (selVis.is_custom_visual ? '<span class="badge badge-warn">Custom Visual</span>' : '') +
                      (selVis.hidden ? '<span class="badge badge-warn">Hidden</span>' : '') +
                      (selVis.parent ? '<span class="badge">In group</span>' : '') +
                    '</div>' +
                    '<h4>' + escHtml(selVis.title || selVis.type_label) + '</h4>' +
                    '<div style="font-size:11px;color:var(--fg-muted)">Position: ' + selVis.x + ', ' + selVis.y + ' (' + selVis.width + '&times;' + selVis.height + 'px)</div>' +
                    txtMarkup +
                    selMarkup +
                    '<div style="font-weight:650;font-size:11.5px;margin-top:4px">Bound Fields (' + flds.length + ')</div>' +
                    fldsHtml +
                    filtHtml +
                    leftoverHtml +
                    staleBmHtml;
            } else {
                inspHtml = '<div style="color:var(--fg-muted)">No visible visuals on this page.</div>';
            }

            var singlePage = pages.length <= 1;
            var overloadedBadge = pg.is_overloaded
                ? ' <span class="badge badge-warn">High visual count (' + (pg.data_visuals_count || visuals.length) + ')</span>'
                : '';
            bodyInner =
                '<div class="xray-explorer' + (singlePage ? ' single-page' : '') + '">' +
                  (singlePage ? '' : (
                    '<div class="xray-pages-pane">' +
                      '<div class="xray-pages-hdr">' +
                        '<span>Report Pages (' + pages.length + ')</span>' +
                        (pages.length > 5 ? '<input type="search" data-xray-page-search="1" value="' + escHtml(pageFilter) + '" placeholder="Filter ' + pages.length + ' pages...">' : '') +
                      '</div>' +
                      '<div class="xray-pages-list"></div>' +
                    '</div>'
                  )) +
                  '<div class="xray-canvas-pane">' +
                    '<div class="xray-canvas-caption">' +
                      '<span>Page: <b>' + escHtml(pg.name) + '</b> (' + Math.round(pg.width || 1280) + '&times;' + Math.round(pg.height || 720) + 'px)' + overloadedBadge + '</span>' +
                      '<div class="xray-canvas-tools">' +
                        '<span class="xray-canvas-hint">Click any visual to inspect bindings</span>' +
                        hidToggleHtml +
                        '<div class="xray-mode-toggle" role="group" aria-label="Page canvas view">' +
                          [["report", "Report Look", "Theme colors and readable labels from report metadata, without report data"],
                           ["wireframe", "Wireframe", "Classic structural wireframe with visual types and bound fields"]].map(function (m) {
                              return '<button type="button" data-xray-view-mode="' + m[0] + '" aria-pressed="' + (viewMode === m[0]) + '" title="' + m[2] + '">' + m[1] + '</button>';
                          }).join("") +
                        '</div>' +
                      '</div>' +
                    '</div>' +
                    '<div class="xray-svg-wrap">' + renderPageCanvasSvg(pg, visuals, item) + '</div>' +
                    (function () {
                        var lg = window.PBI_HELP_DATA && window.PBI_HELP_DATA.legends && window.PBI_HELP_DATA.legends.xray;
                        if (!lg || !lg.items) return '';
                        return '<div class="inline-legend-bar" data-legend-kind="xray" style="margin:8px 0 0 0">' +
                            '<span class="inline-legend-title">' + escHtml(lg.title) + ':</span>' +
                            lg.items.map(function (it) {
                                return '<span class="inline-legend-item" title="' + escHtml(it.desc) + '"><span class="legend-dot is-' + escHtml(it.swatch) + '"></span><b>' + escHtml(it.label) + '</b></span>';
                            }).join("") +
                            '<span class="xray-look-note">Drawn from metadata: chart shapes are examples, not data</span>' +
                        '</div>';
                    })() +
                  '</div>' +
                  '<div class="xray-inspector-pane">' + inspHtml + '</div>' +
                '</div>';
        }

        if (item.report_measures_html) {
            bodyInner += item.report_measures_html;
        }

        var crossBadge = item.cross_workspace ? '<span class="badge badge-accent">Cross-Workspace Thin Report</span>' : '<span class="badge badge-ok">Same-Workspace Report</span>';
        var brokenTargets = getBrokenTargets(item);
        var activeWarnRefs = (item.broken_active_filters || []).concat(item.broken_report_dax || []);
        var brokenBadge = "";
        var warnRefsBadge = "";
        var brokenStripHtml = "";
        if (brokenTargets.length > 0) {
            if (activeBrokenCursor >= 0 && activeBrokenCursor < brokenTargets.length) {
                brokenBadge =
                    '<span class="xray-broken-stepper">' +
                    '<button type="button" data-xray-broken-step="-1" title="Previous broken visual">&larr;</button>' +
                    '<span data-xray-broken-go="' + activeBrokenCursor + '" style="cursor:pointer">! Broken visual ' + (activeBrokenCursor + 1) + ' / ' + brokenTargets.length + '</span>' +
                    '<button type="button" data-xray-broken-step="1" title="Next broken visual">&rarr;</button>' +
                    '</span>';
            } else {
                brokenBadge =
                    '<button type="button" class="badge-bad-btn" data-xray-broken-go="0" title="Click to jump straight to broken visual #1">' +
                    '! ' + brokenTargets.length + ' broken visual' + (brokenTargets.length === 1 ? '' : 's') + ' &bull; Jump &rarr;' +
                    '</button>';
            }
            brokenStripHtml +=
                '<div style="padding:8px 14px;border-radius:9px;background:var(--bad-bg);border:1px solid rgba(185,28,28,0.28);display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:12px">' +
                '<b style="color:var(--bad)">Broken Visuals (' + brokenTargets.length + '):</b>' +
                brokenTargets.slice(0, 12).map(function (bt, bi) {
                    var activeStyle = bi === activeBrokenCursor ? 'border-color:var(--bad);background:var(--surface);font-weight:700' : '';
                    return '<button type="button" class="dep-chip" style="cursor:pointer;' + activeStyle + '" data-xray-broken-go="' + bi + '">' +
                        escHtml(midTrunc(bt.pageName, 18) + ' > ' + midTrunc(bt.visTitle, 22)) + ' (' + bt.fieldCount + ')' +
                        '</button>';
                }).join("") +
                '</div>';
        }
        if (activeWarnRefs.length > 0) {
            warnRefsBadge = '<span class="badge badge-warn">' + activeWarnRefs.length + ' active filter / DAX warning' + (activeWarnRefs.length === 1 ? '' : 's') + '</span>';
            var pageIdxByName = {};
            (item.pages || []).forEach(function (pgObj, pIdx2) {
                if (pgObj && pgObj.name) pageIdxByName[String(pgObj.name).toLowerCase()] = pIdx2;
            });
            brokenStripHtml +=
                '<div style="padding:8px 14px;border-radius:9px;background:var(--warn-bg);border:1px solid rgba(180,83,9,0.28);display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:12px">' +
                '<b style="color:var(--warn)">Active Filters &amp; Unused Report DAX on Missing Fields (' + activeWarnRefs.length + '):</b>' +
                activeWarnRefs.slice(0, 12).map(function (br) {
                    var pgNm = br.page || "Report";
                    var condPart = br.condition ? (" [" + br.condition + "]") : "";
                    var whereLbl = pgNm + " > " + (br.visual || "Filter") + ": " + (br.ref || "") + condPart;
                    var matchedPgIdx = pageIdxByName[String(pgNm).toLowerCase()];
                    if (typeof matchedPgIdx === "number") {
                        return '<button type="button" class="dep-chip" style="cursor:pointer;border-color:var(--warn);color:var(--warn);background:var(--surface)" data-xray-open-page="' + matchedPgIdx + '" title="Open page ' + escHtml(pgNm) + '">' +
                            escHtml(whereLbl) + ' &rarr;</button>';
                    }
                    return '<span class="dep-chip" style="border-color:var(--warn);color:var(--warn);background:var(--surface)">' +
                        escHtml(whereLbl) +
                        '</span>';
                }).join("") +
                '</div>';
        }
        var shadowBadge = item.report_measures_count ? '<span class="badge badge-warn">' + item.report_measures_count + ' report-level DAX</span>' : '';
        var modelLinkHtml = (item.from_index && item.model_slug)
            ? '<button type="button" class="lin-btn" style="padding:1px 7px;font-size:11.5px;border-color:var(--accent);color:var(--accent);font-weight:700" data-xray-nav-model="models/' + escHtml(item.model_slug) + '.html">' + escHtml(item.model_name) + ' &rarr;</button>'
            : '<b>' + escHtml(item.model_name) + '</b>';

        drawerEl.innerHTML =
            '<div class="xray-header">' +
              '<div>' +
                '<div class="model-meta">' + crossBadge + '<span class="badge">Workspace: ' + escHtml(item.workspace) + '</span>' + brokenBadge + warnRefsBadge + shadowBadge + '</div>' +
                '<h3>' + escHtml(item.name) + '</h3>' +
                '<div style="font-size:12px;color:var(--fg-muted);display:flex;align-items:center;gap:6px;flex-wrap:wrap">Bound Semantic Model: ' + modelLinkHtml + ' <span>(' + escHtml(item.model_workspace) + ')</span></div>' +
              '</div>' +
              '<div class="xray-header-controls">' +
                navHtml +
                '<button type="button" class="lin-btn" data-xray-close="1">Close (Esc)</button>' +
              '</div>' +
            '</div>' +
            '<div class="xray-body">' + brokenStripHtml + bodyInner + '</div>';

        renderPagesListOnly();
        fitPageCanvas(false);
    }

    // Interactive Clickable Power Query M Step-Through (UTF-16 range highlighter)
    document.addEventListener("click", function (e) {
        var stepBtn = e.target.closest("button.pq-step-btn[data-pq-step]");
        if (stepBtn) {
            var wrap = stepBtn.closest(".pq-interactive-wrap");
            if (!wrap) return;
            var metaEl = wrap.querySelector("script.pq-meta-json");
            var inspEl = wrap.querySelector(".pq-step-inspector");
            var preEl = wrap.querySelector("pre.pq-m-pre");
            var detEl = wrap.querySelector("details.m-script-toggle");
            if (!metaEl || !inspEl || !preEl) return;

            var meta;
            try { meta = JSON.parse(metaEl.textContent || "{}"); } catch (err) { return; }
            var idx = parseInt(stepBtn.getAttribute("data-pq-step"), 10);
            var steps = meta.steps || [];
            var raw = String(meta.raw || "");
            if (isNaN(idx) || !steps[idx]) return;

            if (!preEl._origHtml) preEl._origHtml = preEl.innerHTML;

            var wasActive = stepBtn.classList.contains("is-active");
            wrap.querySelectorAll("button.pq-step-btn").forEach(function (b) { b.classList.remove("is-active"); });
            if (wasActive) {
                inspEl.style.display = "none";
                preEl.innerHTML = preEl._origHtml;
                return;
            }

            stepBtn.classList.add("is-active");
            var st = steps[idx];
            var detChips = (st.details || []).map(function (d) {
                return '<span class="dep-chip" style="background:var(--surface)">' + escHtml(d) + '</span>';
            }).join(" ");
            inspEl.innerHTML =
                '<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">' +
                  '<span><b>Step ' + st.index + ': ' + escHtml(st.name) + '</b> <span class="badge">' + escHtml(st.op) + '</span></span>' +
                  '<span style="font-size:11px;color:var(--fg-muted)">Click step again to clear highlight</span>' +
                '</div>' +
                '<div style="margin-top:4px">' + escHtml(st.summary || st.op) + '</div>' +
                (detChips ? '<div style="display:flex;flex-wrap:wrap;gap:5px;margin-top:6px">' + detChips + '</div>' : '');
            inspEl.style.display = "";

            if (typeof st.start === "number" && typeof st.end === "number" && st.end > st.start && st.end <= raw.length) {
                preEl.innerHTML =
                    escHtml(raw.slice(0, st.start)) +
                    '<mark class="pq-span-mark">' + escHtml(raw.slice(st.start, st.end)) + '</mark>' +
                    escHtml(raw.slice(st.end));
                if (detEl) detEl.open = true;
                var mk = preEl.querySelector("mark.pq-span-mark");
                if (mk && mk.scrollIntoView) {
                    setTimeout(function () { mk.scrollIntoView({ behavior: "smooth", block: "nearest" }); }, 30);
                }
            }
            return;
        }

        var btn = e.target.closest("[data-open-xray]");
        if (!btn) return;
        e.preventDefault();
        openDrawer(btn.getAttribute("data-open-xray"), btn.hasAttribute("data-xray-jump-broken"), btn);
    });

    window.PbiOpenXray = openDrawer;
})();
