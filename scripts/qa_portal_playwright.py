"""
Repeatable end-to-end browser QA for the generated portal (Playwright, headless).

Builds a fresh fictional demo in a temp folder outside the repo, a fixture variant with planted texts and
extra broken visuals, an anonymous portal, and single-file SharePoint exports (all through the normal code
paths). Then it clicks through everything at 4 viewports and asserts on the resulting state. It never writes
to docs/ or demo_catalog/.

    python scripts/qa_portal_playwright.py                      full run
    python scripts/qa_portal_playwright.py --only xray,export   part of the matrix
    python scripts/qa_portal_playwright.py --portal docs        test an existing demo portal folder (read-only)
    python scripts/qa_portal_playwright.py --shots C:/temp/qa   where screenshots and summary.json go

Parts: layout, index, model, xray, export, print, links. Exit code 0 = all checks passed, 1 = a check failed, 2 = cannot run.

Two browser behaviours are replaced to keep runs fast and to leave your machine alone: the clipboard is
captured in the page instead of written to the real one, and smooth scrolling jumps straight to its target.
"""

from __future__ import annotations

import argparse
import base64
import csv
import gzip
import io
import json
import re
import shutil
import sys
import tempfile
import time
import traceback
import zlib
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parent.parent
for _p in (str(ROOT), str(ROOT / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

VIEWPORTS = ["1280x720", "1366x768", "1440x900", "1920x1080"]
PARTS = ["layout", "index", "model", "xray", "export", "print", "links"]
MAX_JOBS = 4
NARROW = 640  # a 1280px screen at 200% browser zoom

MAIN_MODEL = "enterprise-core-semantic-models-global-supply-chain-otif-core"
VENDOR_MODEL = "supply-chain-procurement-analytics-regional-vendor-spend-tracker"
LOOK_RED = (220, 38, 38)
LOOK_TINT = (254, 233, 233)
REDACTED_TEXT = "<redacted in anonymous export>"

# Planted in the fixture reports: must show up in a normal portal and nowhere in an anonymous one
SECRETS = {
    "textbox text": "QASECRETTEXTBOX",
    "shape text": "QASECRETSHAPE",
    "subtitle": "QASECRETSUBTITLE",
    "button label": "QASECRETBUTTON",
    "filter value": "QASECRETFILTER",
}
SECRET_THEME = "QASECRETTHEME"

INIT_JS = r"""(() => {
  if (window.__qa) return;
  // Capture the clipboard and skip smooth scrolling (see the module docstring)
  try { Object.defineProperty(navigator, 'clipboard', { configurable: true, value: {
    writeText: t => { window.__qaClip = String(t); return Promise.resolve(); } } }); } catch (e) {}
  const siv = Element.prototype.scrollIntoView;
  Element.prototype.scrollIntoView = function (o) {
    return siv.call(this, o && typeof o === 'object' ? Object.assign({}, o, { behavior: 'instant' }) : o);
  };
  const vis = e => !!e && e.checkVisibility() && e.getBoundingClientRect().width > 0 && e.getBoundingClientRect().height > 0;
  const where = e => { const h = e.closest('section[id], details[id], .xray-drawer') || e.closest('[id]'); return h ? (h.id || h.className) : 'page'; };
  const lum = c => { const v = c.map(x => { x /= 255; return x <= .03928 ? x / 12.92 : Math.pow((x + .055) / 1.055, 2.4); }); return .2126 * v[0] + .7152 * v[1] + .0722 * v[2]; };
  const rgba = s => { const m = (s.match(/[\d.]+/g) || [0, 0, 0, 0]).map(Number); return m.length > 3 ? m : m.concat(1); };
  window.__qa = {
    vis, lum,
    json: id => JSON.parse((document.getElementById(id) || {}).textContent || 'null'),
    visible: sel => [...document.querySelectorAll(sel)].filter(vis),
    count: sel => [...document.querySelectorAll(sel)].filter(vis).length,
    // Page-level horizontal overflow, also inside main containers that hide it
    overflow: () => [document.documentElement, document.body, ...document.querySelectorAll('main, .doc-main, .catalog-wrap, .xray-drawer.is-open')]
      .filter(e => e.scrollWidth > e.clientWidth + 1 && e.clientWidth).map(e => (e.className || e.tagName) + ': ' + e.scrollWidth + ' > ' + e.clientWidth),
    // Every visible table: right edge of the last header and body cell against its scroll wrapper
    tables: () => [...document.querySelectorAll('table')].filter(vis).map(t => {
      const w = t.closest('.table-scroll, .sticky-table-scroll') || t.parentElement;
      const wr = w.getBoundingClientRect(), cs = getComputedStyle(w);
      const inner = wr.left + w.clientLeft + w.clientWidth + 1;
      const cells = [t.querySelector('thead tr > :last-child'), ...[...t.querySelectorAll('tbody tr')].filter(vis).slice(0, 3).map(r => r.lastElementChild)].filter(Boolean);
      return { where: where(t) + ' [' + ((t.querySelector('th') || {}).textContent || '').trim() + ']', over: t.scrollWidth - w.clientWidth,
        clip: Math.max(0, ...cells.map(c => Math.round(c.getBoundingClientRect().right - inner))), ox: cs.overflowX };
    }),
    // Put a long unbroken name in every table: a column may then need scrolling, but may never be cut off
    stress: () => {
      const undo = [], long = 'V_' + 'EXTREMELY_LONG_TECHNICAL_NAME'.repeat(3);
      document.querySelectorAll('table.data-table').forEach(t => { if (!vis(t)) return; const row = [...t.querySelectorAll('tbody tr')].find(vis); if (!row) return;
        [...row.cells].slice(0, 2).forEach(c => { const n = document.createElement('b'); n.textContent = long; undo.push(n); c.appendChild(n); }); });
      const out = __qa.tables(); undo.forEach(n => n.remove()); return out;
    },
    // Words in Description columns (and the summary table headers) that break in the middle
    splits: () => {
      const cells = [...document.querySelectorAll('table.tables-summary-table th')];
      document.querySelectorAll('table.data-table').forEach(t => [...t.querySelectorAll('thead th')].forEach((th, i) => {
        if (/^description$/i.test(th.textContent.trim())) t.querySelectorAll('tbody tr').forEach(r => r.cells[i] && cells.push(r.cells[i]));
      }));
      const out = []; let words = 0;
      cells.filter(vis).forEach(c => {
        const tw = document.createTreeWalker(c, NodeFilter.SHOW_TEXT); let n;
        while ((n = tw.nextNode())) for (const m of n.data.matchAll(/[A-Za-z]{2,}/g)) {
          const r = document.createRange(); r.setStart(n, m.index); r.setEnd(n, m.index + m[0].length); words++;
          if (new Set([...r.getClientRects()].map(q => Math.round(q.top))).size > 1) out.push(m[0]);
        }
      });
      return { words, out };
    },
    // Measured with the placeholder as value: a search field keeps room free for its clear button
    placeholder: sel => {
      const e = document.querySelector(sel), old = e.value;
      e.value = e.placeholder;
      const size = [e.scrollWidth, e.clientWidth];
      e.value = old;
      return size;
    },
    // All label checks of the Report Look canvas in one pass
    labels: () => {
      const svg = document.querySelector('.xray-svg-wrap svg.xray-look-svg'); if (!svg) return null;
      const scale = svg.getBoundingClientRect().width / svg.viewBox.baseVal.width;
      const T = [...svg.querySelectorAll('text')].map(e => ({ e, s: e.textContent, px: parseFloat(getComputedStyle(e).fontSize) * scale, r: e.getBoundingClientRect(), g: e.closest('[data-xray-vis]') }));
      const out = { n: T.length, min: T.length ? Math.min(...T.map(t => t.px)) : 0, outside: [], overlap: [], contrast: [], redacted: T.filter(t => /redacted/i.test(t.s)).map(t => t.s), nan: /NaN|undefined|Infinity/.test(svg.innerHTML) };
      const paint = [...svg.querySelectorAll('rect, ellipse, polygon, text')].filter(e => !e.closest('defs') && !e.closest('g[pointer-events="none"] > g') && !e.classList.contains('xray-look-ring'));
      T.forEach((t, i) => {
        const b = t.g.querySelector('.vis-box').getBoundingClientRect();
        if (t.r.left < b.left - .8 || t.r.right > b.right + .8 || t.r.top < b.top - 1.6 || t.r.bottom > b.bottom + 1.6) out.outside.push(t.s);
        for (const q of T.slice(i + 1)) if (Math.min(t.r.right, q.r.right) - Math.max(t.r.left, q.r.left) > .5 && Math.min(t.r.bottom, q.r.bottom) - Math.max(t.r.top, q.r.top) > .8) out.overlap.push(t.s + ' / ' + q.s);
        if (t.e.closest('[opacity]')) return;
        const x = t.r.left + t.r.width / 2, y = t.r.top + t.r.height / 2; let bg = [255, 255, 255];
        for (const p of paint.slice(0, paint.indexOf(t.e))) {
          if (p.tagName === 'text') continue;
          const r = p.getBoundingClientRect(), cs = getComputedStyle(p);
          if (x < r.left || x > r.right || y < r.top || y > r.bottom || cs.fill === 'none') continue;
          const c = rgba(cs.fill), a = c[3] * parseFloat(cs.fillOpacity); bg = bg.map((v, k) => v + (c[k] - v) * a);
        }
        const f = lum(rgba(getComputedStyle(t.e).fill)), k = lum(bg), ratio = (Math.max(f, k) + .05) / (Math.min(f, k) + .05);
        if (ratio < (t.px < 14 ? 4.45 : 3)) out.contrast.push(t.s + ' ' + ratio.toFixed(2));
      });
      return out;
    },
    // Final colours and texts of the canvas, without the selection ring and hover outline
    painted: () => [...document.querySelectorAll('.xray-look-svg :is(rect, ellipse, polygon, polyline, line, circle, path, text)')].filter(e => !e.closest('defs') && !e.matches('.xray-look-ring')).map(e => {
      const cs = getComputedStyle(e); return [cs.fill, e.matches('.vis-box') ? '' : cs.stroke, e.tagName === 'text' ? e.textContent : ''].join(' '); }).join('|'),
    // A point where a real mouse click lands on this visual, or null when others cover it completely
    hit: i => { const g = document.querySelector('.xray-svg-wrap [data-xray-vis="' + i + '"]'); const b = g.querySelector('.vis-box'); b.scrollIntoView({ block: 'center' });
      const r = b.getBoundingClientRect();
      for (const fy of [.5, .25, .75, .1, .9, .03, .97]) for (const fx of [.5, .25, .75, .1, .9, .02, .98]) {
        const x = r.left + r.width * fx, y = r.top + r.height * fy, e = document.elementFromPoint(x, y);
        if (e && e.closest('[data-xray-vis]') === g) return [x, y];
      } return null; },
    countColor: async (b64, rgb, tol, box) => { const im = new Image(); im.src = 'data:image/png;base64,' + b64; await im.decode();
      const c = document.createElement('canvas'); c.width = im.width; c.height = im.height; const x = c.getContext('2d'); x.drawImage(im, 0, 0);
      const q = box || [0, 0, im.width, im.height], d = x.getImageData(q[0], q[1], q[2], q[3]).data; let n = 0;
      for (let i = 0; i < d.length; i += 4) if (Math.abs(d[i] - rgb[0]) <= tol && Math.abs(d[i + 1] - rgb[1]) <= tol && Math.abs(d[i + 2] - rgb[2]) <= tol) n++;
      return n; }
  };
})();"""


class BrowserMissing(RuntimeError):
    pass


def launch(p: Any, choice: str = "auto") -> tuple[Any, str]:
    """Playwright's own Chromium when installed, else Microsoft Edge. Scrollbars stay visible, as for real users."""
    from playwright.sync_api import Error

    errors = []
    for name, kw in (("chromium", {}), ("msedge", {"channel": "msedge"})):
        if choice not in ("auto", name):
            continue
        try:
            return p.chromium.launch(ignore_default_args=["--hide-scrollbars"], **kw), name
        except Error as exc:
            errors.append(f"{name}: {str(exc).strip().splitlines()[0]}")
    raise BrowserMissing(
        "No browser found. Run 'python -m playwright install chromium' or install Microsoft Edge.\n  " + "\n  ".join(errors)
    )


def contrast(a: str, b: str) -> float:
    def lum(h: str) -> float:
        c = [int(h[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        c = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]

    x, y = lum(a), lum(b)
    return (max(x, y) + 0.05) / (min(x, y) + 0.05)


# ---------------------------------------------------------------- build


def _patch_fixture(defs: Path) -> None:
    """Plant secrets, extra broken visuals, unreadable report colours and an old v4 layout in the copied demo reports."""

    def edit(rid: str, fn: Any) -> None:
        path = defs / f"report__{rid}.json"
        lay = json.loads(path.read_text(encoding="utf-8"))
        fn(lay)
        path.write_text(json.dumps(lay), encoding="utf-8")

    def by_type(pg: dict, *types: str) -> dict:
        return next(v for v in pg["visuals"] if v["type"] in types and not v.get("hidden"))

    def broken(name: str) -> dict:
        return {
            "role": "Values", "binding_kind": "data", "kind": "column", "entity": "Fact Deliveries",
            "property": name, "ref": f"Fact Deliveries[{name}]", "display": name,
        }

    def r1(lay: dict) -> None:
        lay["theme"]["name"] = SECRET_THEME
        p1, p2 = lay["pages"][0], lay["pages"][1]
        by_type(p1, "textbox")["text"] = "Board pack " + SECRETS["textbox text"]
        combo = by_type(p1, "lineClusteredColumnComboChart")
        combo.setdefault("style", {})["subtitle"] = SECRETS["subtitle"]
        flt = f"Dim Plant[Region] = '{SECRETS['filter value']}'"
        combo["filters"] = [flt]
        combo["filter_items"] = [{"ref": "Dim Plant[Region]", "condition": flt, "values": [SECRETS["filter value"]]}]
        bar = by_type(p1, "clusteredBarChart")
        bar["fields"].append(broken("QaDeletedColumn"))
        base = {"decorative": True, "fields": [], "filters": [], "filter_items": [], "filter_fields": []}
        # Opaque shape on top of the broken bar chart
        p1["visuals"].append(dict(
            base, id="qa-cover", type="shape", type_label="Shape", title="", x=bar["x"] - 4, y=bar["y"] - 4,
            width=bar["width"] + 8, height=bar["height"] + 8, z=900, text=SECRETS["shape text"],
            style={"shape_type": "rectangle", "fill_show": True, "fill_color": "#CBD5E1", "fill_alpha": 1.0},
        ))
        p1["visuals"].append(dict(
            base, id="qa-button", type="actionButton", type_label="Action Button", title="", x=600, y=14, width=250, height=36, z=901,
            style={"button_text": SECRETS["button label"], "fill_show": True, "fill_color": "#FFFFFF", "text_color": "#FFFFFF"},
        ))
        by_type(p2, "pivotTable")["fields"].append(broken("QaDeletedMeasure"))

    def r2(lay: dict) -> None:
        lay["version"] = 4
        lay.pop("theme", None)
        for pg in lay["pages"]:
            pg.pop("style", None)
            for v in pg["visuals"]:
                v.pop("style", None)

    def r3(lay: dict) -> None:
        pg = lay["pages"][0]
        head = by_type(pg, "shape")["style"]["fill_color"]
        by_type(pg, "textbox")["style"]["text_color"] = head
        by_type(pg, "clusteredColumnChart")["style"].update(title_bg="#1E3A8A", title_color="#1E40AF")

    edit("r-1", r1)
    edit("r-2", r2)
    edit("r-3", r3)


def build(tmp: Path, portal_arg: Path | None, parts: list[str]) -> dict[str, str]:
    """Create every portal variant that the selected parts need. Returns their paths."""
    from build_demo_portal import build_demo, publish_to_docs
    from pbi_catalog.export_bundle import build_single_file, build_site_export
    from pbi_catalog.portal import generate_portal
    from pbi_catalog.store import CatalogStore

    demo_store = tmp / "demo"
    portal = build_demo(demo_store).parent
    out = {"portal": str(portal_arg or portal)}
    if "index" in parts:
        if portal_arg and 'id="demoMcpModal"' in (portal_arg / "index.html").read_text(encoding="utf-8"):
            out["published"] = str(portal_arg)
        else:
            publish_to_docs(portal, tmp / "published")
            shutil.copy(ROOT / "docs" / "favicon.svg", tmp / "published")  # static file, only Edge asks for it
            out["published"] = str(tmp / "published")
    if "print" in parts:
        out["single"] = str(build_single_file(Path(out["portal"]), tmp / "single.html"))
    if "xray" in parts or "export" in parts:
        shutil.copytree(demo_store, tmp / "fixture", ignore=shutil.ignore_patterns("portal"))
        _patch_fixture(tmp / "fixture" / "definitions")
        fixture = CatalogStore(tmp / "fixture")
        out["fixture"] = str(generate_portal(fixture, output_dir=tmp / "fixture_portal").parent)
        if "export" in parts:
            out["anon"] = str(generate_portal(fixture, output_dir=tmp / "anon_portal", anonymous=True).parent)
            out["single_anon"] = str(build_site_export(fixture, tmp / "single_anonymous.html", anonymous=True, single_file_only=True))
            if portal_arg:
                out["single"] = str(build_single_file(portal_arg, tmp / "single.html"))
            else:
                out["single"] = str(build_site_export(CatalogStore(demo_store), tmp / "single.html", single_file_only=True))
            # SharePoint shows uploaded pages in a sandboxed frame, where localStorage throws
            (tmp / "sandbox.html").write_text(
                '<!DOCTYPE html><title>sandbox</title><body style="margin:0"><iframe id="host" sandbox="allow-scripts" '
                'style="border:0;width:100vw;height:100vh;display:block" src="single.html"></iframe>',
                encoding="utf-8",
            )
            out["sandbox"] = str(tmp / "sandbox.html")
    return out


# ---------------------------------------------------------------- runner


class QA:
    """Collects the checks of one task (one part at one viewport) and owns its pages."""

    def __init__(self, browser: Any, task: dict[str, Any]):
        self.browser = browser
        self.part = task["part"]
        self.viewport = task["viewport"]
        self.width, self.height = (int(n) for n in self.viewport.split("x"))
        self.paths = task["paths"]
        self.shots = Path(task["shots"])
        self.theme = "light"
        self.results: list[dict[str, Any]] = []
        self.page: Any = None
        self.errors: list[str] = []

    def check(self, name: str, ok: Any, detail: Any = "") -> bool:
        ok = bool(ok)
        shot = ""
        if not ok:
            shot = self.shot(f"FAIL_{sum(not r['ok'] for r in self.results) + 1}", failed=True)
        self.results.append({
            "part": self.part, "viewport": self.viewport, "theme": self.theme, "name": name, "ok": ok,
            "detail": "" if detail in ("", None, [], {}) else str(detail)[:600], "screenshot": shot,
        })
        return ok

    def equal(self, name: str, got: Any, want: Any) -> bool:
        return self.check(name, got == want, "" if got == want else f"got {got!r}, expected {want!r}")

    @contextmanager
    def step(self, name: str) -> Iterator[None]:
        """A crash in one step is a failed check; the next steps still run."""
        try:
            yield
        except Exception as exc:
            line = next((f.lineno for f in reversed(traceback.extract_tb(exc.__traceback__)) if f.filename == __file__), 0)
            self.check(f"{name} (step crashed)", False, f"{type(exc).__name__} at line {line}: {' '.join(str(exc).split())[:420]}")
            try:
                self.page.reload()  # an open dialog must not make every next step fail too
            except Exception:
                pass

    def shot(self, name: str, selector: str = "", frame: Any = None, failed: bool = False) -> str:
        path = self.shots / f"{self.part}_{self.viewport}_{self.theme}_{name}.png"
        try:
            if selector:
                (frame or self.page).locator(selector).first.screenshot(path=str(path), timeout=5000)
            else:
                self.page.screenshot(path=str(path), timeout=5000)
        except Exception:
            if not failed:
                raise
            return ""
        return str(path)

    def open(self, target: str, theme: str = "light", ready: str = "body") -> Any:
        """New clean browser profile on a portal page."""
        self.close()
        self.theme = theme
        ctx = self.browser.new_context(viewport={"width": self.width, "height": self.height}, accept_downloads=True)
        ctx.set_default_timeout(6000)
        ctx.add_init_script(INIT_JS)
        if theme == "dark":
            ctx.add_init_script("try { if (!localStorage.getItem('pbidoc-v1-theme')) localStorage.setItem('pbidoc-v1-theme', 'dark'); } catch (e) {}")
        self.page = ctx.new_page()
        self.page.on("pageerror", lambda e: self.errors.append(f"pageerror: {e}"))
        self.page.on("console", lambda m: self.errors.append(f"console: {m.text}") if m.type == "error" else None)
        self.page.on("request", lambda r: self.errors.append(f"network request: {r.url}") if r.url.startswith("http") else None)
        self.goto(target, ready)
        return self.page

    def goto(self, target: str, ready: str = "body") -> None:
        path, _, frag = target.partition("#")
        self.page.goto(Path(path).resolve().as_uri() + (f"#{frag}" if frag else ""))
        self.page.wait_for_selector(ready, state="attached")

    def no_errors(self, scope: str) -> None:
        self.check(f"{scope}: no page errors, console errors or network requests", not self.errors, self.errors[:5])
        self.errors = []

    def close(self) -> None:
        if self.page:
            self.page.context.close()
            self.page = None

    def until(self, frame: Any, expr: str, arg: Any = None, timeout: int = 4000) -> bool:
        from playwright.sync_api import TimeoutError as PwTimeout

        try:
            frame.wait_for_function(expr, arg=arg, timeout=timeout)
            return True
        except PwTimeout:
            return False


def run_task(task: dict[str, Any]) -> dict[str, Any]:
    from playwright.sync_api import sync_playwright

    t0 = time.time()
    with sync_playwright() as p:
        browser, _ = launch(p, task["browser"])
        qa = QA(browser, task)
        with qa.step(task["part"]):
            {"layout": part_layout, "index": part_index, "model": part_model, "xray": part_xray, "export": part_export, "print": part_print, "links": part_links}[task["part"]](qa)
        with qa.step("close browser"):
            qa.close()
        browser.close()
    return {"part": task["part"], "viewport": task["viewport"], "seconds": round(time.time() - t0, 1), "results": qa.results}


# ---------------------------------------------------------------- 8.1 layout


def check_layout(qa: QA, scope: str) -> None:
    q = qa.page
    qa.check(f"{scope}: no page-level horizontal overflow", not (o := q.evaluate("__qa.overflow()")), o)
    tables = q.evaluate("__qa.tables()")
    bad = [f"{t['where']}: last column {t['clip']}px outside, table {t['over']}px too wide" for t in tables if t["clip"] or t["over"] > 1]
    qa.check(f"{scope}: last column of all {len(tables)} visible tables is fully visible", not bad, bad)


def check_narrow(qa: QA, scope: str) -> None:
    qa.page.set_viewport_size({"width": NARROW, "height": qa.height})
    tables = qa.page.evaluate("__qa.stress()")
    lost = [f"{t['where']}: {t['clip']}px of the last column cannot be reached" for t in tables if t["clip"] > 1 and t["ox"] not in ("auto", "scroll")]
    qa.check(f"{scope}: long names in a {NARROW}px window never cut off a column ({len(tables)} tables)", not lost, lost)
    qa.page.set_viewport_size({"width": qa.width, "height": qa.height})


def part_layout(qa: QA) -> None:
    portal = Path(qa.paths["portal"])
    for theme in ("light", "dark"):
        q = qa.open(f"{portal}/index.html", theme)
        qa.equal("requested theme is active", q.evaluate("document.documentElement.getAttribute('data-theme') || 'light'"), theme)
        for tab in q.eval_on_selector_all(".top-tab[data-tab]", "e => e.map(x => x.dataset.tab)"):
            with qa.step(f"index {tab}"):
                q.click(f".top-tab[data-tab='{tab}']")
                q.evaluate("document.querySelectorAll('details').forEach(d => d.open = true)")
                views = ["grid", "list", "workspace"] if tab == "tab-portfolio" else [""]
                for view in views:
                    if view:
                        q.click(f"[data-catalog-view='{view}']")
                    check_layout(qa, f"index {tab} {view}".strip())
                    if tab != "tab-lineage" and view in ("list", ""):
                        check_narrow(qa, f"index {tab} {view}".strip())
        with qa.step("guide"):
            qa.goto(f"{portal}/guide.html")
            check_layout(qa, "guide")
        for path in sorted((portal / "models").glob("*.html")):
            name = "model " + path.stem[-34:]
            with qa.step(name):
                qa.goto(str(path), "#sec-tables")
                q.evaluate("document.querySelectorAll('details').forEach(d => d.open = true)")
                for view in ("list", "cards"):
                    q.click(f"[data-dax-view='{view}']")
                    check_layout(qa, f"{name} (DAX {view})")
                check_narrow(qa, name)
                sp = q.evaluate("__qa.splits()")
                qa.check(f"{name}: no word is split in Description or summary headers ({sp['words']} words)", sp["words"] > 10 and not sp["out"], sp["out"])
                need, room = q.evaluate("__qa.placeholder('#modelQuickFilter')")
                qa.check(f"{name}: sidebar search placeholder fits", need <= room, f"text {need}px, box {room}px")
                last = q.evaluate("""() => { const t = document.querySelector('#sec-tables table.tables-summary-table'); t.scrollIntoView({block: 'center'});
                    const c = t.querySelector('thead th:last-child'), r = c.getBoundingClientRect(); return [c.textContent.trim(), r.left >= 0 && r.right <= innerWidth]; }""")
                qa.check(f"{name}: summary table ends with a visible Share column", "Share" in last[0] and last[1], last)
                if path.stem in (MAIN_MODEL, VENDOR_MODEL):
                    q.evaluate("document.querySelectorAll('details').forEach(d => d.open = false)")
                    q.evaluate("document.getElementById('sec-tables').scrollIntoView()")
                    qa.shot("sec-tables_" + ("main" if path.stem == MAIN_MODEL else "vendor"))
        qa.no_errors(f"layout {theme}")


# ---------------------------------------------------------------- shared controls


def closure(graph: dict[str, Any], start: str) -> tuple[set[str], set[str]]:
    """Upstream and downstream node ids, computed here independently from the widget."""
    hide_kpis = graph.get("scope") == "portfolio"
    ids = {n["id"] for n in graph["nodes"] if not (hide_kpis and n.get("kpiDetail"))}
    out = []
    for src, dst in (("to", "from"), ("from", "to")):
        seen: set[str] = set()
        todo = [start]
        while todo:
            cur = todo.pop()
            for e in graph["edges"]:
                if e[src] == cur and e[dst] in ids and e["from"] in ids and e[dst] not in seen and e[dst] != start:
                    seen.add(e[dst])
                    todo.append(e[dst])
        out.append(seen)
    return out[0], out[1]


def check_lineage(qa: QA, frame: Any, data_id: str) -> None:
    graph = frame.evaluate("id => __qa.json(id)", data_id)
    app = f".lineage-app[data-lineage-id='{data_id}']"
    shown = frame.eval_on_selector_all(f"{app} .lin-node", "e => e.map(x => x.dataset.id)")
    pick = next(n for n in shown if "'" not in n and all(closure(graph, n)))
    frame.click(f"{app} .lin-node[data-id='{pick}']")
    up, down = closure(graph, pick)
    lines = "s => [...document.querySelectorAll('.lineage-app svg.lin-svg path')].some(p => p.getAttribute('stroke') === s)"
    qa.until(frame, lines, "#0f766e", 1500)  # drawn on the next frame
    state = frame.evaluate(
        """a => { const g = c => [...document.querySelectorAll(a + ' .lin-node.' + c)].map(e => e.dataset.id);
        const s = [...document.querySelectorAll(a + ' svg.lin-svg path')].map(p => p.getAttribute('stroke'));
        return { focus: g('is-focus'), up: g('is-upstream'), down: g('is-downstream'), upLines: s.filter(x => x === '#0f766e').length, downLines: s.filter(x => x === '#0b63ce').length,
          title: document.querySelector(a + ' .lin-right').textContent, status: document.querySelector(a + ' .lin-status').textContent }; }""", app)
    label = next(n["label"] for n in graph["nodes"] if n["id"] == pick)
    qa.equal("lineage: clicked node is the only focused node", state["focus"], [pick])
    qa.check(f"lineage: {len(up)} upstream and {len(down)} downstream nodes are highlighted", set(state["up"]) == up and set(state["down"]) == down,
             "" if set(state["up"]) == up and set(state["down"]) == down else f"up {set(state['up']) ^ up}, down {set(state['down']) ^ down}")
    qa.check("lineage: path lines are drawn in both directions", state["upLines"] and state["downLines"], state["upLines"])
    qa.check("lineage: inspector and status name the node", label in state["title"] and f"{len(up)} upstream, {len(down)} downstream" in state["status"], state["status"])
    nxt = frame.eval_on_selector(f"{app} .lin-right .lin-jump", "e => e.dataset.id")
    frame.click(f"{app} .lin-right .lin-jump >> nth=0")
    qa.equal("lineage: inspector link moves the focus", frame.eval_on_selector_all(f"{app} .lin-node.is-focus", "e => e.map(x => x.dataset.id)"), [nxt])
    frame.click(f"{app} .lin-clear-focus")
    qa.equal("lineage: Clear removes the focus", frame.locator(f"{app} .lin-node.is-focus").count(), 0)


def check_theme_toggle(qa: QA, frame: Any) -> None:
    read = "() => [document.documentElement.getAttribute('data-theme') || 'light', __qa.lum(getComputedStyle(document.body).backgroundColor.match(/[\\d.]+/g).slice(0, 3).map(Number))]"
    before = frame.evaluate(read)
    frame.click("[data-toggle-theme]")
    after = frame.evaluate(read)
    qa.check("theme toggle: light to dark changes the page background", before[0] == "light" and after[0] == "dark" and before[1] > 0.7 and after[1] < 0.1, [before, after])
    qa.page.reload()
    frame.wait_for_selector("[data-toggle-theme]")
    qa.equal("theme toggle: dark survives a reload", frame.evaluate(read)[0], "dark")
    frame.click("[data-toggle-theme]")
    qa.equal("theme toggle: back to light", frame.evaluate(read)[0], "light")


def check_help(qa: QA, frame: Any, view: str) -> None:
    btn = frame.locator("[data-open-help]").first
    btn.click()
    title = frame.evaluate("k => PBI_HELP_DATA.views[k].title", view)
    qa.equal(f"help drawer ({view}): opens for this view", frame.locator("#pbiHelpBackdrop.is-open #helpDrawerTitle").inner_text(), f"Help: {title}")
    legends = frame.eval_on_selector_all("#pbiHelpBackdrop .legend-dot", "e => e.filter(__qa.vis).length")
    qa.check(f"help drawer ({view}): legends are filled", legends >= 8, legends)
    qa.page.keyboard.press("Escape")
    closed = frame.locator("#pbiHelpBackdrop.is-open").count() == 0
    qa.check(f"help drawer ({view}): Escape closes it and returns the focus", closed and btn.evaluate("e => e === document.activeElement"))


def check_download(qa: QA, action: Any) -> tuple[str, str]:
    with qa.page.expect_download() as info:
        action()
    return info.value.suggested_filename, Path(info.value.path()).read_text(encoding="utf-8-sig")


# ---------------------------------------------------------------- 8.2.1 index


def part_index(qa: QA) -> None:
    portal = qa.paths["portal"]
    q = qa.open(f"{portal}/index.html")

    with qa.step("tabs"):
        for tab in ("tab-workspaces", "tab-lineage", "tab-health", "tab-portfolio"):
            q.click(f".top-tab[data-tab='{tab}']")
            got = q.evaluate("() => [document.querySelector('.top-tab.active').dataset.tab, __qa.visible('.tab-pane').map(e => e.id), location.hash]")
            qa.equal(f"tab {tab}: only this pane is shown and in the URL", got, [tab, [tab], f"#{tab}"])
            if tab in ("tab-portfolio", "tab-health", "tab-lineage"):
                check_help(qa, q, tab)

    with qa.step("workspace scope"):
        total = q.evaluate("__qa.count('#modelGrid [data-model-item=card]')")
        options = q.eval_on_selector_all("#scopeWsSelect option", "e => e.map(o => o.value).filter(v => v !== 'all')")
        for ws in options:
            q.select_option("#scopeWsSelect", ws)
            got = q.evaluate("""ws => { const cards = __qa.visible('#modelGrid [data-model-item=card]');
                const rows = [...document.querySelectorAll('#tab-workspaces tr[data-wstab-row]')].filter(r => r.style.display !== 'none');
                const reps = rows.filter(r => r.dataset.wstabReport);
                return { cards: cards.length, foreign: cards.concat(rows).filter(e => e.dataset.wsId !== ws).length,
                  kpi: [kpiModelsVal.textContent, kpiReportsVal.textContent, kpiWsVal.textContent], want: [String(cards.length), String(reps.length), '1'], hash: location.hash }; }""", ws)
            qa.check(f"workspace scope {ws}: only its models and reports, KPIs match", got["cards"] and not got["foreign"] and got["kpi"] == got["want"] and f"ws={ws}" in got["hash"], got)
        q.select_option("#scopeWsSelect", "all")
        qa.equal("workspace scope: back to all workspaces", [q.evaluate("__qa.count('#modelGrid [data-model-item=card]')"), q.inner_text("#kpiWsVal")], [total, str(len(options))])

    with qa.step("catalog views"):
        for view, box in (("list", "modelListWrap"), ("workspace", "modelWsGroups"), ("grid", "modelGrid")):
            q.click(f"[data-catalog-view='{view}']")
            qa.equal(f"view {view}: only this layout is shown", q.evaluate("__qa.visible('#modelGrid, #modelListWrap, #modelWsGroups').map(e => e.id)"), [box])
            if view == "list":
                qa.equal("view list: one row per model", q.evaluate("__qa.count('#modelListBody tr')"), total)
                q.reload()
                qa.equal("view list: survives a reload", q.evaluate("__qa.visible('#modelGrid, #modelListWrap, #modelWsGroups').map(e => e.id)"), [box])

    with qa.step("search, status and sort"):
        q.fill("#catalogSearch", "vendor")
        got = q.evaluate("__qa.visible('#modelGrid [data-model-item=card]').map(e => e.dataset.search.includes('vendor'))")
        qa.check("catalog search: only matching models", 0 < len(got) < total and all(got), got)
        q.fill("#catalogSearch", "zz-no-match")
        qa.check("catalog search: empty state is shown", q.evaluate("__qa.vis(catalogEmptyMatch) && __qa.count('#modelGrid [data-model-item=card]') === 0"))
        q.click("#catalogResetBtn")
        qa.equal("catalog search: Reset brings all models back", q.evaluate("__qa.count('#modelGrid [data-model-item=card]')"), total)
        for st in ("ok", "bad", "all"):
            q.click(f"[data-status-chip='{st}']")
            got = q.evaluate("__qa.visible('#modelGrid [data-model-item=card]').map(e => e.dataset.status)")
            qa.check(f"status filter {st}: only that verdict", got and (len(got) == total if st == "all" else set(got) == {st}), got)
        for key in ("name", "measures"):
            q.select_option("#catalogSort", key)
            got = q.evaluate("k => __qa.visible('#modelGrid [data-model-item=card]').map(e => k === 'name' ? e.dataset.name : -e.dataset.measures)", key)
            qa.check(f"sort by {key}: cards are in order", got == sorted(got), got)

    with qa.step("reports tab"):
        q.click(".top-tab[data-tab='tab-workspaces']")
        q.click("[data-details-toggle='tab-workspaces'][data-open='0']")
        shut = q.evaluate("document.querySelectorAll('#tab-workspaces details[open]').length")
        q.click("[data-details-toggle='tab-workspaces'][data-open='1']")
        qa.check("reports tab: Collapse all and Expand all", shut == 0 and not q.evaluate("document.querySelectorAll('#tab-workspaces details:not([open])').length"), shut)
        for chip in ("broken", "cross"):
            q.click(f"[data-wstab-chip='{chip}']")
            got = q.evaluate("c => __qa.visible('#tab-workspaces tr[data-wstab-row]').map(r => r.getAttribute('data-wstab-' + c))", chip)
            qa.check(f"reports tab: filter {chip}", got and set(got) == {"1"}, got)
        q.click("[data-wstab-chip='all']")

    with qa.step("X-Ray drawers from the index"):
        items = q.evaluate("__qa.json('xrayRegistryData').items")
        for kind, prefix in (("report", "rep:"), ("dataflow", "df:"), ("notebook", "nb:")):
            for xid in [k for k in items if k.startswith(prefix)][:2]:
                btn = q.locator(f"#tab-workspaces .xray-trigger-btn[data-open-xray='{xid}']").first
                btn.click()
                got = q.evaluate("""() => { const d = document.querySelector('.xray-drawer.is-open'), r = d.getBoundingClientRect(); return { h: d.querySelector('h3').textContent, code: d.querySelectorAll('pre').length,
                    svg: d.querySelectorAll('.xray-svg-wrap svg').length, fits: r.right <= innerWidth + 1 && r.left >= 0, text: d.textContent.length }; }""")
                want = got["svg"] == 1 if kind == "report" else got["svg"] == 0 and got["text"] > 200
                qa.check(f"{kind} X-Ray {xid}: opens with its own content", got["h"] == items[xid]["name"] and want, got)
                if kind == "notebook":
                    qa.shot("notebook-xray")
                q.keyboard.press("Escape")
                qa.check(f"{kind} X-Ray {xid}: Escape closes it and returns the focus", q.locator(".xray-drawer.is-open").count() == 0 and btn.evaluate("e => e === document.activeElement"))

    with qa.step("lineage tab"):
        q.click(".top-tab[data-tab='tab-lineage']")
        check_lineage(qa, q, "portfolioLineageData")

    with qa.step("governance"):
        q.click(".top-tab[data-tab='tab-health']")
        read = """() => { const rows = __qa.visible('#tab-health tr[data-health-sev]'); const chip = document.querySelector('[data-health-chip].active');
            return { sev: [...new Set(rows.map(r => r.dataset.healthSev))].sort(), n: rows.length, label: +(chip.textContent.match(/\\((\\d+)\\)/) || [])[1], cats: [...new Set(rows.map(r => r.dataset.healthCat))] }; }"""
        for chip, want in (("bad", ["bad"]), ("warn", ["warn"]), ("info", ["info"]), ("all", ["bad", "warn"])):
            q.click(f"[data-health-chip='{chip}']")
            got = q.evaluate(read)
            qa.check(f"governance filter {'Advice' if chip == 'info' else chip}: right severities, count matches the button", got["sev"] == want and got["n"] == got["label"] > 0, got)
        for cat in q.eval_on_selector_all("[data-health-cat-chip]", "e => e.filter(__qa.vis).map(x => x.dataset.healthCatChip)"):
            q.click(f"[data-health-cat-chip='{cat}']")
            got = q.evaluate(read)
            qa.equal(f"governance category {cat}: only that category", got["cats"], [cat])
            q.click(f"[data-health-cat-chip='{cat}']")
        q.click("[data-health-chip='warn']")
        name, text = check_download(qa, lambda: q.click("[data-export-gov-csv]"))
        rows = list(csv.reader(io.StringIO(text)))
        shown = q.evaluate(read)["n"]
        qa.check("governance CSV: contains exactly the filtered findings", name.endswith(".csv") and len(rows) == shown + 1 and all(len(r) == 5 for r in rows), [name, len(rows), shown])
        q.click("[data-health-chip='all']")
        qa.shot("governance")

    with qa.step("export and publish dialog"):
        q.click(".top-tab[data-tab='tab-portfolio']")
        q.click("[data-open-publish-modal]")
        qa.equal("publish dialog: opens with 4 cards", q.evaluate("__qa.count('#pbiPublishModal.is-open .publish-card')"), 4)
        qa.shot("publish_dialog")
        name, text = check_download(qa, lambda: q.click("#pbiPublishModal [data-export-catalog-md]"))
        names = [c.strip() for c in q.eval_on_selector_all("#modelGrid [data-model-item=card] h3", "e => e.map(x => x.textContent)")]
        qa.check("publish dialog: catalog inventory lists every model", name.endswith(".md") and names and all(n in text for n in names), [name, names])
        q.keyboard.press("Escape")
        qa.equal("publish dialog: Escape closes it", q.locator("#pbiPublishModal.is-open").count(), 0)
        q.click("[data-open-publish-modal]")
        q.click("#pbiPublishModal [data-close-publish]")
        qa.equal("publish dialog: Close button closes it", q.locator("#pbiPublishModal.is-open").count(), 0)

    with qa.step("theme"):
        check_theme_toggle(qa, q)
    qa.shot("overview")
    qa.no_errors("index")

    with qa.step("demo Ask AI dialog"):
        q = qa.open(f"{qa.paths['published']}/index.html")
        q.click("#demoTourMcpBtn")
        qa.check("Ask AI dialog: opens", q.locator("#demoMcpModal.is-open").is_visible())
        keys = []
        for tab in ("claude", "vscode"):
            q.click(f"[data-demo-mcp-tab='{tab}']")
            q.click("#demoMcpCopyCfgBtn")
            keys += list(json.loads(q.evaluate("window.__qaClip")))
        qa.equal("Ask AI dialog: both client configs copy as valid JSON", keys, ["mcpServers", "servers"])
        q.keyboard.press("Escape")
        qa.equal("Ask AI dialog: Escape closes it", q.locator("#demoMcpModal.is-open").count(), 0)
        qa.no_errors("published demo")


# ---------------------------------------------------------------- 8.2.2 model page


def part_model(qa: QA) -> None:
    portal = qa.paths["portal"]
    main = f"{portal}/models/{MAIN_MODEL}.html"
    q = qa.open(main, ready="#sec-tables")

    with qa.step("sidebar chapters"):
        links = q.eval_on_selector_all(".toc-list a", "e => e.map(a => a.getAttribute('href'))")
        qa.equal("sidebar: 5 chapters", q.locator(".toc-group-label").count(), 5)
        for href in links:
            q.click(f".toc-list a[href='{href}']")
            got = q.evaluate("""h => { const r = document.querySelector(h).getBoundingClientRect(), d = document.documentElement;
                return { top: Math.round(r.top), end: innerHeight + scrollY >= d.scrollHeight - 4, active: [...document.querySelectorAll('.toc-list a.active')].map(a => a.getAttribute('href')), hash: location.hash }; }""", href)
            qa.check(f"sidebar link {href}: section is in view and marked", (-4 <= got["top"] <= 160 or (got["end"] and got["top"] < qa.height)) and got["active"] == [href] and got["hash"] == href, got)

    with qa.step("sidebar filter"):
        n_all = q.evaluate("[__qa.count('#daxListContainer tr[data-measure-usage]'), document.querySelectorAll('details.table-blueprint').length]")
        q.keyboard.press("Control+k")
        qa.check("sidebar filter: Ctrl+K moves the focus there", q.evaluate("document.activeElement.id === 'modelQuickFilter'"))
        q.keyboard.type("otif")
        got = q.evaluate("""() => { const m = __qa.visible('#daxListContainer tr[data-measure-usage]'), t = [...document.querySelectorAll('details.table-blueprint')].filter(d => d.style.display !== 'none');
            return { m: m.length, ok: m.every(r => r.dataset.searchable.includes('otif')), text: modelFilterCount.textContent, want: t.length + ' table(s), ' + m.length + ' measure(s) matched' }; }""")
        qa.check("sidebar filter: only matching measures, count is right", 0 < got["m"] < n_all[0] and got["ok"] and got["text"] == got["want"], got)
        q.fill("#modelQuickFilter", "")
        qa.equal("sidebar filter: clearing it shows everything", q.evaluate("[__qa.count('#daxListContainer tr[data-measure-usage]'), __qa.count('details.table-blueprint')]"), n_all)

    with qa.step("star schema"):
        star = q.evaluate("__qa.json('starSchemaData')")
        names = {t["name"] for t in star["tables"]}
        modes = q.eval_on_selector_all(".star-pill", "e => e.map(b => b.dataset.mode)")
        qa.check("star schema: a pill per fact table and All Tables", len(modes) == len(star["facts"]) + 1 and "all" in modes, modes)
        for mode in modes:
            rels = [r for r in star["relationships"] if mode == "all" or mode.split(":")[-1] in (r["from_table"], r["to_table"])]
            q.locator(".star-pill").nth(modes.index(mode)).click()
            qa.until(q, "n => document.querySelectorAll('svg.star-svg > path').length === n", len(rels), 1500)  # drawn on the next frame
            got = q.evaluate("() => ({ on: [...document.querySelectorAll('.star-pill.active')].map(b => b.dataset.mode), cards: [...document.querySelectorAll('.star-card')].map(c => c.dataset.tname), lines: document.querySelectorAll('svg.star-svg > path').length })")
            want = names if mode == "all" else {t for r in rels for t in (r["from_table"], r["to_table"])}
            qa.check(f"star schema {mode}: right tables and {len(rels)} relationship lines", got["on"] == [mode] and set(got["cards"]) == want and got["lines"] == len(rels), got)
        pick = star["relationships"][0]["to_table"]
        near = {pick} | {r["from_table"] for r in star["relationships"] if r["to_table"] == pick} | {r["to_table"] for r in star["relationships"] if r["from_table"] == pick}
        q.click(f".star-card[data-tname='{pick}'] .star-card-title")
        got = q.evaluate("() => [[...document.querySelectorAll('.star-card.is-active')].map(c => c.dataset.tname), [...document.querySelectorAll('.star-card.is-muted')].map(c => c.dataset.tname)]")
        qa.check("star schema: clicking a table highlights its neighbours", got[0] == [pick] and set(got[1]) == names - near, got)
        qa.shot("star_schema", ".star-shell")
        q.click(f".star-card[data-tname='{pick}'] .star-jump-link")
        anchor = next(t["anchor"] for t in star["tables"] if t["name"] == pick)
        qa.check("star schema: Blueprint link opens the table", qa.until(q, "a => { const d = document.getElementById(a), r = d.getBoundingClientRect(); return d.open && r.top < innerHeight && r.bottom > 0; }", anchor))

    with qa.step("sources and tables"):
        for mode in ("used", "unused", "all"):
            q.click(f"[data-col-usage='{mode}']")
            q.click("[data-details-toggle='tablesBlueprintContainer'][data-open='1']")
            got = q.evaluate("[[...new Set(__qa.visible('tr[data-column-usage]').map(r => r.dataset.columnUsage))].sort(), __qa.count('tr[data-column-usage]'), document.querySelectorAll('tr[data-column-usage]').length, __qa.vis(colUnusedScopeNote)]")
            want = ["unused", "used"] if mode == "all" else [mode]
            qa.check(f"columns {mode}: only those columns are listed", got[0] == want and (got[1] == got[2]) == (mode == "all") and got[3] == (mode == "unused"), got)
        n_open = "document.querySelectorAll('details.table-blueprint[open]').length"
        qa.equal("tables: Expand All opens every table", q.evaluate(n_open), n_all[1])
        q.click("[data-details-toggle='tablesBlueprintContainer'][data-open='0']")
        qa.equal("tables: Collapse All closes every table", q.evaluate(n_open), 0)

    with qa.step("cleanup dialog"):
        check_cleanup(qa, q)

    with qa.step("DAX catalog"):
        for view, on, off in (("cards", "daxCardsContainer", "daxListContainer"), ("list", "daxListContainer", "daxCardsContainer")):
            q.click(f"[data-dax-view='{view}']")
            qa.equal(f"DAX view {view}: only this view is shown", q.evaluate("a => a.map(i => __qa.vis(document.getElementById(i)))", [on, off]), [True, False])
        for mode in ("unused", "used", "all"):
            q.click(f"[data-dax-usage='{mode}']")
            got = q.evaluate("[...new Set(__qa.visible('#daxListContainer tr[data-measure-usage]').map(r => r.dataset.measureUsage))].sort()")
            qa.equal(f"DAX {mode}: only those measures", got, ["unused", "used"] if mode == "all" else [mode])
        q.click("[data-dax-view='cards']")
        q.click("[data-details-toggle='daxCardsContainer'][data-open='1']")
        q.locator(".measure-card .copy-btn[data-copy]").first.click()
        got = q.evaluate("[window.__qaClip, document.querySelector('.measure-card .copy-btn[data-copy]').parentElement.querySelector('pre').innerText]")
        qa.check("Copy DAX: copies the full expression", got[0] and got[0] == got[1], got)
        mid = q.locator("[data-export-measure-md]").first.get_attribute("data-export-measure-md")
        name, text = check_download(qa, lambda: q.locator("[data-export-measure-md]").first.click())
        qa.check("measure spec (.md): names the measure and has DAX", mid.split("[")[-1] in text and "```dax" in text, name)

    with qa.step("model lineage"):
        check_lineage(qa, q, "modelLineageData")

    with qa.step("info popovers"):
        for key in ("unused", "model_size", "refresh", "verdict"):
            btn = q.locator(f"[data-info-pop='{key}']").first
            btn.click()
            got = q.evaluate("""k => { const c = pbiInfoPopover, r = c.getBoundingClientRect(), i = PBI_HELP_DATA.popovers[k];
                return __qa.vis(c) && c.querySelector('h5').textContent === i.title && c.querySelector('p').textContent === i.body && r.left >= 0 && r.top >= 0 && r.right <= innerWidth && r.bottom <= innerHeight; }""", key)
            qa.check(f"info popover {key}: right text, fully on screen", got and btn.get_attribute("aria-expanded") == "true")
            q.keyboard.press("Escape")
            qa.check(f"info popover {key}: Escape closes it", not q.evaluate("__qa.vis(pbiInfoPopover)") and btn.get_attribute("aria-expanded") == "false")

    with qa.step("help and publish"):
        check_help(qa, q, "model")
        q.click("[data-open-publish-modal]")
        got = q.evaluate("[__qa.count('#pbiPublishModal.is-open .publish-card'), document.querySelectorAll('#pbiPublishModal .pub-ch-chk').length, document.querySelectorAll('main section[id^=\"sec-\"]').length]")
        qa.check("publish dialog: 4 cards and a checkbox per chapter", got[0] == 4 and got[1] == got[2], got)
        name, text = check_download(qa, lambda: q.click("[data-pub-spec='csv']"))
        cols = q.evaluate("document.querySelectorAll('tr[data-column-usage]').length")
        n_cols = sum(1 for r in csv.reader(io.StringIO(text)) if r and r[0] == "Column")
        qa.check("publish dialog: Data Dictionary lists every column", name.endswith(".csv") and n_cols == cols, [name, n_cols, cols])
        q.evaluate("() => { window.print = () => { window.__qaPrint = [document.documentElement.getAttribute('data-theme'), document.getElementById('sec-dax').hasAttribute('data-print-hide')]; }; }")
        q.uncheck(".pub-ch-chk[value='sec-dax']")
        q.click("[data-pub-print='exec']")
        ok = qa.until(q, "window.__qaPrint")
        got = q.evaluate("window.__qaPrint")
        qa.check("publish dialog: print uses light ink and leaves out an unchecked chapter", ok and got == ["light", True], got)
        qa.check("publish dialog: page is restored after printing", qa.until(q, "!document.getElementById('sec-dax').hasAttribute('data-print-hide')"))

    with qa.step("inspect report"):
        check_model_xray(qa, q)

    with qa.step("theme and switcher"):
        check_theme_toggle(qa, q)
        q.select_option(".model-switcher-select", f"{VENDOR_MODEL}.html")
        q.wait_for_url(f"**/{VENDOR_MODEL}.html*")
        qa.equal("model switcher: opens the chosen model", q.inner_text(".doc-brand h2"), "Regional Vendor Spend Tracker")
        qa.check("cleanup: no dialog button without unused fields or with a clear state", q.evaluate("!document.querySelector('[data-open-cleanup-dialog]:not([aria-disabled=true])') || !!document.getElementById('cleanupDialogData')"))

    with qa.step("inspect broken visual"):
        btn = q.locator("[data-open-xray='rep:r-4'][data-xray-jump-broken]").first
        btn.scroll_into_view_if_needed()
        btn.click()
        qa.check("Inspect broken visual: opens on the broken visual", q.locator(".xray-broken-stepper").is_visible() and q.locator(".xray-inspector-pane .xray-field-item.is-broken").count() == 1)
        q.keyboard.press("Escape")

    with qa.step("breadcrumb"):
        q.click(".doc-crumbs [data-crumb-ws]")
        q.wait_for_selector("#scopeWsSelect")
        qa.equal("breadcrumb: returns to the index with this workspace selected", q.input_value("#scopeWsSelect"), "ws-sc")
    qa.no_errors("model page")


def check_cleanup(qa: QA, q: Any) -> None:
    data = q.evaluate("__qa.json('cleanupDialogData')")
    meas = data["measures"]
    guarded = next(i for i, m in enumerate(meas) if m.get("dependents"))
    dep_ref = meas[guarded]["dependents"][0]
    btn = q.locator(".publish-top-btn[data-open-cleanup-dialog]").first
    btn.click()
    warn, copy, confirm = "#cleanupDepWarn", "#cleanupCopyBtn", "#cleanupDeleteConfirmChk"

    def state() -> list[bool]:
        return [q.locator(warn).is_visible(), q.locator(confirm).is_visible(), q.locator(copy).is_enabled()]

    qa.check("cleanup: opens with every unused field and Hide selected", q.locator("#pbiCleanupModal.is-open").is_visible()
             and q.locator("#pbiCleanupModal input[type=checkbox][data-cl-col]:checked, #pbiCleanupModal input[data-cl-meas]:checked").count() == len(data["columns"]) + len(meas)
             and q.is_checked("input[name=cleanupActionRadio][value=hide]"))
    qa.shot("cleanup_dialog")
    q.click(copy)
    clip = q.evaluate("window.__qaClip")
    fields = [m["name"] for m in meas] + [c["name"] for c in data["columns"]]
    qa.check("cleanup Hide: Copy script hides every field and deletes nothing", clip.count("IsHidden = true;") == len(fields) and ".Delete()" not in clip and all(f'"{f}"' in clip for f in fields), clip[:200])
    qa.check("cleanup Hide: status confirms the copy", "Copied HIDE script" in q.inner_text("#cleanupStatus"))
    q.check("input[name=cleanupActionRadio][value=delete]")
    qa.equal("cleanup Delete: needs confirmation before copying", state(), [False, True, False])
    q.click("[data-cl-preset='none']")
    q.check(f"input[data-cl-meas='{guarded}']")
    qa.check("cleanup Delete: dependency guard names the measure that would break", state()[0] and dep_ref in q.inner_text("#cleanupDepList"), q.inner_text(warn))
    q.check(confirm)
    qa.equal("cleanup Delete: guard blocks the script even after confirmation", state(), [True, True, False])
    qa.shot("cleanup_guard")
    q.check("input[name=cleanupActionRadio][value=hide]")
    qa.equal("cleanup: Hide is allowed with the same selection", state(), [False, False, True])
    q.check("input[name=cleanupActionRadio][value=delete]")
    q.click("#cleanupSelectDepsBtn")
    q.check(confirm)
    qa.equal("cleanup Delete: adding the dependent fields unblocks it", state(), [False, True, True])
    q.click(copy)
    clip = q.evaluate("window.__qaClip")
    first, second = (clip.find(f'Measures.Contains("{n}")') for n in (dep_ref.split("[")[1].rstrip("]"), meas[guarded]["name"]))
    qa.check("cleanup Delete: script deletes both, the dependent measure first", clip.count(".Delete();") == 2 and 0 < first < second, [first, second])
    name, text = check_download(qa, lambda: q.click("#cleanupDownloadBtn"))
    qa.check("cleanup Delete: download equals the copied script", name.endswith("_delete.csx") and text.replace("\r\n", "\n") == clip, name)
    q.keyboard.press("Escape")
    qa.check("cleanup: Escape closes it and returns the focus", q.locator("#pbiCleanupModal.is-open").count() == 0 and btn.evaluate("e => e === document.activeElement"))


def check_model_xray(qa: QA, q: Any) -> None:
    rows = q.eval_on_selector_all("#boundReportsBody [data-open-xray^='rep:']", "e => e.filter(__qa.vis).map(b => b.dataset.openXray)")
    qa.check("bound reports: every row has an Inspect button", len(set(rows)) == q.locator("#boundReportsBody tr[data-report-row]").count(), rows)
    items = q.evaluate("__qa.json('xrayRegistryData').items")
    for rid in dict.fromkeys(rows):
        q.locator(f"#boundReportsBody [data-open-xray='{rid}']").first.click()
        qa.equal(f"Inspect Report {rid}: opens that report", q.inner_text(".xray-drawer.is-open h3"), items[rid]["name"])
        q.click("[data-xray-close]")
    # View in Model and Trace to SQL inside the same page
    q.locator("#boundReportsBody [data-open-xray='rep:r-1']").first.click()
    jump = q.locator("[data-xray-jump-anchor]").first
    anchor = jump.get_attribute("data-xray-jump-anchor")
    jump.click()
    qa.check("View in Model (same page): closes the drawer and shows the field", q.locator(".xray-drawer.is-open").count() == 0
             and q.evaluate("h => { const e = document.getElementById(h.slice(1)), r = e.getBoundingClientRect(); return __qa.vis(e) && r.top < innerHeight && r.bottom > 0; }", anchor), anchor)
    q.locator("#boundReportsBody [data-open-xray='rep:r-1']").first.click()
    trace = q.locator(".xray-drawer [data-trace-e2e]").first
    e2e = trace.get_attribute("data-trace-e2e")
    trace.click()
    check_trace(qa, q, e2e, "Trace to SQL (same page)")


def check_trace(qa: QA, q: Any, e2e: str, scope: str) -> None:
    ok = qa.until(q, """id => { const n = document.querySelector('#sec-lineage .lin-node.is-focus'); if (!n) return false; const r = document.getElementById('sec-lineage').getBoundingClientRect();
        const g = __qa.json('modelLineageData').nodes.find(x => x.id === n.dataset.id); return g && g.e2eId === id && r.top < innerHeight && r.bottom > 0; }""", e2e)
    qa.check(f"{scope}: lineage section is focused on that field", ok, e2e)
    sources = q.locator("#sec-lineage .lin-node.is-upstream").count()
    qa.check(f"{scope}: upstream path is shown", sources > 0, sources)


# ---------------------------------------------------------------- 8.2.3 Report X-Ray


def visible_visuals(pg: dict[str, Any], hidden: bool = False) -> list[dict[str, Any]]:
    rows = sorted(pg["visuals"], key=lambda v: (v["type"] != "group", v.get("z") or 0))
    return rows if hidden else [v for v in rows if not v.get("hidden")]


def name_of(v: dict[str, Any]) -> str:
    return v.get("title") or v["type_label"]


def is_broken(v: dict[str, Any]) -> bool:
    return bool(v.get("broken_refs") or any(f.get("broken") for f in v.get("fields") or []))


def open_xray(frame: Any, rid: str, page_idx: int = 0) -> None:
    frame.evaluate("id => PbiOpenXray(id)", rid)
    frame.wait_for_selector(".xray-drawer.is-open .xray-svg-wrap svg")
    if frame.locator("[data-xray-page]").count():
        frame.click(f"[data-xray-page='{page_idx}']")


def check_labels(qa: QA, frame: Any, scope: str) -> None:
    r = frame.evaluate("__qa.labels()")
    if not qa.check(f"{scope}: Report Look canvas is drawn", r and r["n"] > 0 and not r["nan"], r and {"texts": r["n"], "nan": r["nan"]}):
        return
    qa.check(f"{scope}: smallest text is at least 9px", r["min"] >= 9, f"{r['min']:.2f}px, {r['n']} texts")
    qa.check(f"{scope}: no text overlaps", not r["overlap"], r["overlap"])
    qa.check(f"{scope}: no text outside its visual", not r["outside"], r["outside"])
    qa.check(f"{scope}: text contrast is readable", not r["contrast"], r["contrast"])
    qa.check(f"{scope}: no redaction marker is drawn", not r["redacted"], r["redacted"])


def set_mode(frame: Any, mode: str) -> None:
    frame.click(f"[data-xray-view-mode='{mode}']")


def check_broken_marking(qa: QA, frame: Any, idx: int, mode: str, scope: str, selected: bool = False, covered: bool = False) -> None:
    """Count real screenshot pixels, so a covered or removed marking fails whatever the DOM says."""
    sel = f".xray-svg-wrap [data-xray-vis='{idx}'] .vis-box"
    frame.eval_on_selector(sel, "e => e.scrollIntoView({ block: 'center' })")
    # The pulse animation changes the stroke for about 2 seconds
    frame.evaluate("document.getAnimations().forEach(a => { try { a.finish(); } catch (e) { a.cancel(); } })")
    w, h, *xy = (round(frame.locator(sel).bounding_box()[k]) for k in ("width", "height", "x", "y"))
    png = base64.b64encode(qa.page.screenshot(clip={"x": xy[0], "y": xy[1], "width": w, "height": h})).decode()
    red, tint = LOOK_RED, LOOK_TINT
    if mode == "wireframe":
        red, tint = frame.evaluate("""['--bad', '--bad-bg'].map(v => { const h = getComputedStyle(document.documentElement).getPropertyValue(v).trim(); return [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16)); })""")

    def count(rgb: Any, tol: int, box: list[int] | None = None) -> int:
        return frame.evaluate("([b, c, t, q]) => __qa.countColor(b, c, t, q)", [png, rgb, tol, box])

    # Between the border and the red table header
    corner = count(red, 70, [w - 22, 6, 17, 12])
    qa.check(f"{scope}: warning triangle is visible", corner >= 8, f"{corner} red pixels in the corner")
    # The classic wireframe has always shown a selected visual with a blue border
    if mode == "report" or not selected:
        total = count(red, 48)
        qa.check(f"{scope}: red border is visible", total >= w + h, f"{total} red pixels, expected at least {w + h}")
    if not covered:
        area = count(tint, 6) / (w * h)
        qa.check(f"{scope}: red tint is visible", area >= 0.3, f"{area:.0%} of the visual")


def part_xray(qa: QA) -> None:
    portal = qa.paths["portal"]
    canvases: dict[str, dict[str, str]] = {}  # final colours per theme and report page
    for theme in ("light", "dark"):
        q = qa.open(f"{portal}/index.html", theme)
        items = {k: v for k, v in q.evaluate("__qa.json('xrayRegistryData').items").items() if v["kind"] == "report"}
        canvases[theme] = {}
        for rid, item in items.items():
            for i, pg in enumerate(item["pages"]):
                scope = f"{rid} page {i + 1}"
                with qa.step(scope):
                    open_xray(q, rid, i)
                    if not canvases[theme]:
                        qa.equal("default mode is Report Look", q.eval_on_selector_all("[data-xray-view-mode]", "e => e.map(b => [b.dataset.xrayViewMode, b.getAttribute('aria-pressed')])"), [["report", "true"], ["wireframe", "false"]])
                    check_labels(qa, q, scope)
                    canvases[theme][scope] = q.evaluate("__qa.painted()")
                    check_report_style(qa, q, item, pg, scope)
                    qa.check(f"{scope}: drawer has no horizontal overflow", not (o := q.evaluate("__qa.overflow()")), o)
                    qa.shot(f"{rid[4:]}_p{i + 1}_report")
                    if theme == "light" and i == 0:
                        q.keyboard.press("Escape")
        with qa.step("broken stepper"):
            check_stepper(qa, q, "rep:r-4", items["rep:r-4"], f"r-4 {theme}")
            set_mode(q, "report")
        if theme == "light":
            check_xray_controls(qa, q, items)
        qa.no_errors(f"X-Ray {theme}")
    changed = [k for k in canvases["light"] if canvases["light"][k] != canvases["dark"].get(k)]
    qa.check(f"portal dark mode does not change the {len(canvases['light'])} Report Look canvases", len(canvases["light"]) >= 5 and not changed, changed)

    # Fixture reports: covered broken visual, two broken visuals on two pages, v4 layout, unreadable colours
    with qa.step("fixture"):
        q = qa.open(f"{qa.paths['fixture']}/index.html")
        items = {k: v for k, v in q.evaluate("__qa.json('xrayRegistryData').items").items() if v["kind"] == "report"}
        for rid, item in items.items():
            for i in range(len(item["pages"])):
                open_xray(q, rid, i)
                check_labels(qa, q, f"fixture {rid} page {i + 1}")
        qa.check("fixture r-2: old v4 layout has no theme and still renders", "theme" not in items["rep:r-2"] or not items["rep:r-2"]["theme"], items["rep:r-2"].get("theme"))
        qa.check("theme name is not in the registry", all("name" not in (v.get("theme") or {}) for v in items.values()))
        first = visible_visuals(items["rep:r-1"]["pages"][0])
        idx = next(i for i, v in enumerate(first) if is_broken(v))
        open_xray(q, "rep:r-1")
        qa.check("covered broken visual: an opaque shape really covers it", q.evaluate("i => __qa.hit(i)", idx) is None)
        sel = next(i for i, v in enumerate(first) if v["type"] == "slicer")
        q.mouse.click(*q.evaluate("i => __qa.hit(i)", sel))
        check_broken_marking(qa, q, idx, "report", "covered broken visual, not selected", covered=True)
        qa.shot("fixture_covered_broken")
        check_stepper(qa, q, "rep:r-1", items["rep:r-1"], "fixture r-1", covered=True)
        qa.no_errors("fixture")


def check_report_style(qa: QA, q: Any, item: dict[str, Any], pg: dict[str, Any], scope: str) -> None:
    """Theme colours, header banner and readable titles as stored in the metadata."""
    vis = visible_visuals(pg)
    fills = q.evaluate("[...document.querySelectorAll('.xray-look-svg rect[fill]')].map(r => [r.getAttribute('fill').toUpperCase(), r.getBoundingClientRect().width / r.ownerSVGElement.getBoundingClientRect().width])")
    qa.equal(f"{scope}: page background comes from the report", fills[0][0] if fills else "", pg["style"]["bg_color"].upper())
    banner = next(v for v in vis if v["type"] == "shape")
    color = banner["style"]["fill_color"].upper()
    qa.check(f"{scope}: header banner has the report colour", any(f == color and w > 0.98 for f, w in fills), color)
    texts = q.evaluate("Object.fromEntries([...document.querySelectorAll('.xray-look-svg .xray-vis-group')].map(g => [g.dataset.xrayVis, [...g.querySelectorAll('text')].map(t => [t.textContent, t.getAttribute('fill')])]))")
    box = next((i, v) for i, v in enumerate(vis) if v["type"] == "textbox")
    head = texts[str(box[0])]
    qa.check(f"{scope}: heading text is readable on the banner", head and head[0][0][:8] == box[1]["text"][:8] and contrast(head[0][1], color) >= 4.5, head)
    missing = [v["title"] for i, v in enumerate(vis) if v.get("title") and v.get("fields") and not any(t[:4] == v["title"][:4] for t, _ in texts[str(i)])]
    qa.check(f"{scope}: every data visual shows its title", not missing, missing)
    for v in vis:
        hdr = (v.get("style") or {}).get("header_bg")
        if hdr and not is_broken(v):
            qa.check(f"{scope}: table header has the report colour", any(f == hdr.upper() for f, _ in fills), hdr)


def check_stepper(qa: QA, q: Any, rid: str, item: dict[str, Any], scope: str, covered: bool = False) -> None:
    targets = [(p, v) for p, pg in enumerate(item["pages"]) for v in pg["visuals"] if is_broken(v)]
    for mode in ("report", "wireframe"):
        open_xray(q, rid)
        set_mode(q, mode)
        steps = [("Jump", ".xray-header .badge-bad-btn", 0), ("next", "[data-xray-broken-step='1']", 1), ("next", "[data-xray-broken-step='1']", 2), ("previous", "[data-xray-broken-step='-1']", 1)]
        for label, sel, pos in steps:
            q.click(sel)
            pidx, vis = targets[pos % len(targets)]
            pg = item["pages"][pidx]
            idx = visible_visuals(pg).index(vis)
            got = q.evaluate("""() => ({ sel: [...document.querySelectorAll('.xray-svg-wrap .is-selected')].map(e => +e.dataset.xrayVis), pulse: document.querySelectorAll('.xray-svg-wrap .is-broken-pulse').length,
                caption: document.querySelector('.xray-canvas-caption b').textContent, count: document.querySelector('.xray-broken-stepper').textContent, look: !!document.querySelector('.xray-look-svg'),
                bad: [...document.querySelectorAll('.xray-inspector-pane .xray-field-item.is-broken')].map(e => e.textContent) })""")
            ok = got["sel"] == [idx] and got["pulse"] == 1 and got["caption"] == pg["name"] and f"{pos % len(targets) + 1} / {len(targets)}" in got["count"] and got["look"] == (mode == "report")
            qa.check(f"{scope} {mode}: stepper {label} selects broken visual {pos % len(targets) + 1}", ok, got)
            refs = [f["ref"] for f in vis["fields"] if f.get("broken")]
            qa.check(f"{scope} {mode}: inspector highlights the missing field", len(got["bad"]) == len(refs) and all(r in b and "Missing in Model" in b for r, b in zip(refs, got["bad"])), got["bad"])
            # In the classic wireframe a covering shape hides the marking; only Report Look promises an overlay
            if label == "Jump" and (mode == "report" or not covered):
                check_broken_marking(qa, q, idx, mode, f"{scope} {mode}, selected", selected=True, covered=covered)
                qa.shot(f"{'fixture_' if covered else ''}{rid[4:]}_broken_{mode}")
                if not covered:
                    other = next(i for i, v in enumerate(visible_visuals(pg)) if v.get("fields") and i != idx)
                    q.mouse.click(*q.evaluate("i => __qa.hit(i)", other))
                    check_broken_marking(qa, q, idx, mode, f"{scope} {mode}, not selected")


def check_inspector(qa: QA, q: Any, pg: dict[str, Any], hidden: bool, scope: str) -> None:
    """Real mouse click on every visual; the inspector must describe that visual."""
    wrong, covered = [], []
    vis = visible_visuals(pg, hidden)
    for i, v in enumerate(vis):
        pt = q.evaluate("i => __qa.hit(i)", i)
        if pt is None:
            covered.append(v)
            continue
        q.mouse.click(*pt)
        got = q.evaluate("""() => { const p = document.querySelector('.xray-inspector-pane'); return { sel: document.querySelector('.xray-svg-wrap .is-selected').dataset.xrayVis, h: p.querySelector('h4').textContent,
            type: p.querySelector('.badge').textContent, refs: [...p.querySelectorAll('.xray-field-item > div:nth-child(2)')].map(e => e.textContent), text: p.textContent }; }""")
        pos = f"Position: {v['x']}, {v['y']} ({v['width']}\u00d7{v['height']}px)"
        if got["sel"] != str(i) or got["h"] != name_of(v) or got["type"] != v["type_label"] or got["refs"] != [f["ref"] for f in v["fields"]] or pos not in got["text"]:
            wrong.append([name_of(v), got["sel"], got["h"], got["refs"]])
    qa.check(f"{scope}: inspector matches each of {len(vis) - len(covered)} clicked visuals", not wrong, wrong[:3])
    qa.check(f"{scope}: every data visual can be clicked", not [v for v in covered if v["type"] != "group"], [name_of(v) for v in covered])


def check_xray_controls(qa: QA, q: Any, items: dict[str, Any]) -> None:
    r1 = items["rep:r-1"]
    svg = ".xray-svg-wrap svg"
    with qa.step("view mode toggle"):
        open_xray(q, "rep:r-1")
        n_vis = q.locator(f"{svg} .xray-vis-group").count()
        set_mode(q, "wireframe")
        got = q.evaluate("() => [document.querySelectorAll('.xray-look-svg').length, document.querySelector('.xray-svg-wrap svg').getAttribute('viewBox'), document.querySelectorAll('.xray-svg-wrap [data-xray-vis]').length, document.querySelectorAll('.xray-vis-schematic').length > 0, localStorage.getItem('pbi_xray_view_mode')]")
        qa.equal("Wireframe toggle: classic wireframe with the same visuals", got, [0, "0 0 1280 720", n_vis, True, "wireframe"])
        qa.shot("r-1_wireframe")
        q.reload()
        open_xray(q, "rep:r-1")
        qa.equal("Wireframe survives a reload", [q.locator(".xray-look-svg").count(), q.get_attribute("[data-xray-view-mode='wireframe']", "aria-pressed")], [0, "true"])
        check_inspector(qa, q, r1["pages"][0], False, "r-1 wireframe")
        q.click("[data-xray-page='1']")
        sel = q.evaluate("document.querySelector('.is-selected').dataset.xrayVis")
        set_mode(q, "report")
        got = q.evaluate("[document.querySelectorAll('.xray-look-svg').length, document.querySelector('.is-selected').dataset.xrayVis, document.querySelector('.xray-page-btn.active').dataset.xrayPage, localStorage.getItem('pbi_xray_view_mode')]")
        qa.equal("Report Look toggle: returns and keeps page and selection", got, [1, sel, "1", "report"])
        q.reload()
        open_xray(q, "rep:r-1")
        qa.equal("Report Look survives a reload", q.locator(".xray-look-svg").count(), 1)
    with qa.step("pages and inspector"):
        for rid, item in items.items():
            for i, pg in enumerate(item["pages"]):
                open_xray(q, rid, i)
                qa.equal(f"{rid} page {i + 1}: page switch shows that page", q.inner_text(".xray-canvas-caption b"), pg["name"])
                check_inspector(qa, q, pg, False, f"{rid} page {i + 1}")
    with qa.step("hidden visuals"):
        open_xray(q, "rep:r-1")
        pg = r1["pages"][0]
        n_hid = sum(bool(v.get("hidden")) for v in pg["visuals"])
        counts = [q.locator(f"{svg} .xray-vis-group").count()]
        label = q.inner_text("[data-xray-toggle-hidden]")
        q.click("[data-xray-toggle-hidden]")
        counts.append(q.locator(f"{svg} .xray-vis-group").count())
        check_labels(qa, q, "r-1 with hidden visuals")
        check_inspector(qa, q, pg, True, "r-1 with hidden visuals")
        q.click("[data-xray-toggle-hidden]")
        counts.append(q.locator(f"{svg} .xray-vis-group").count())
        qa.check("Show hidden: hidden visuals appear and disappear", label == f"Show hidden ({n_hid})" and counts == [len(pg["visuals"]) - n_hid, len(pg["visuals"]), len(pg["visuals"]) - n_hid], [label, counts])
    with qa.step("window resize"):
        before = q.evaluate("document.querySelector('.xray-look-svg').viewBox.baseVal.width")
        q.set_viewport_size({"width": 900, "height": qa.height})
        ok = qa.until(q, "b => { const s = document.querySelector('.xray-look-svg'); return s.viewBox.baseVal.width !== b && Math.abs(s.viewBox.baseVal.width - s.getBoundingClientRect().width) < 3; }", before)
        qa.check("window resize: canvas is redrawn at the new size", ok, before)
        check_labels(qa, q, "r-1 in a 900px window")
        q.set_viewport_size({"width": qa.width, "height": qa.height})
    with qa.step("report navigation"):
        order = q.evaluate("[...document.querySelectorAll('#tab-workspaces tr[data-wstab-report]')].map(r => r.dataset.reportId)")
        open_xray(q, order[0])
        seen = [q.inner_text(".xray-drawer h3")]
        for _ in order:
            q.click("[data-xray-step='1']")
            seen.append(q.inner_text(".xray-drawer h3"))
        q.click("[data-xray-step='-1']")
        seen.append(q.inner_text(".xray-drawer h3"))
        want = [items[r]["name"] for r in order]
        qa.equal("Next and Prev walk through all reports and wrap around", seen, want + [want[0], want[-1]])
        for how in ("button", "Escape", "backdrop"):
            open_xray(q, order[0])
            if how == "button":
                q.click("[data-xray-close]")
            elif how == "Escape":
                q.keyboard.press("Escape")
            else:
                q.mouse.click(12, qa.height / 2)
            qa.check(f"drawer closes with {how}", q.locator(".xray-drawer.is-open").count() == 0 and not q.evaluate("document.body.classList.contains('xray-open-lock')"))
    with qa.step("View in Model"):
        open_xray(q, "rep:r-1")
        btn = q.locator("[data-xray-jump-anchor]").first
        href = btn.get_attribute("data-xray-jump-anchor")
        btn.click()
        q.wait_for_url(f"**/{href.split('#')[0]}*")
        ok = qa.until(q, "h => { const e = document.getElementById(h); if (!e) return false; const r = e.getBoundingClientRect(); return __qa.vis(e) && r.top < innerHeight && r.bottom > 0; }", href.split("#")[1])
        qa.check("View in Model: opens the model page at that field", ok, href)
        qa.shot("view_in_model")
    with qa.step("Trace to SQL"):
        qa.goto(f"{qa.paths['portal']}/index.html")
        open_xray(q, "rep:r-1")
        btn = q.locator(".xray-drawer [data-trace-e2e]").first
        e2e = btn.get_attribute("data-trace-e2e")
        btn.click()
        q.wait_for_url(f"**/{r1['model_slug']}.html*")
        check_trace(qa, q, e2e, "Trace to SQL")


# ---------------------------------------------------------------- 8.2.4 export


def unpack_single(path: str) -> dict[str, str]:
    html = Path(path).read_text(encoding="utf-8")
    vfs = json.loads(re.search(r'id="pbidoc-vfs">(.*?)</script>', html, re.S).group(1))
    return {k: gzip.decompress(base64.b64decode(v)).decode("utf-8") for k, v in vfs.items()}


def read_folder(path: str) -> dict[str, str]:
    return {f.relative_to(path).as_posix(): f.read_text(encoding="utf-8") for f in Path(path).rglob("*") if f.is_file()}


def registry_of(files: dict[str, str]) -> dict[str, Any]:
    raw = re.search(r'id="xrayRegistryData">(.*?)</script>', files["index.html"], re.S).group(1)
    return {k: v for k, v in json.loads(raw)["items"].items() if v["kind"] == "report"}


def check_redaction(qa: QA) -> None:
    normal = read_folder(qa.paths["fixture"])
    plain_reg = registry_of(normal)
    planted = "\n".join(normal.values())
    qa.check("control: planted texts are in the normal portal", all(s in planted for s in SECRETS.values()), [k for k, s in SECRETS.items() if s not in planted])
    qa.check("theme name is in no portal file", SECRET_THEME not in planted)
    for label, files in (("anonymous portal", read_folder(qa.paths["anon"])), ("anonymous single file", unpack_single(qa.paths["single_anon"]))):
        for kind, secret in {**SECRETS, "theme name": SECRET_THEME, "user e-mail": "@northwind-global.example"}.items():
            hits = [n for n, t in files.items() if secret in t]
            qa.check(f"{label}: {kind} is in none of {len(files)} files", not hits, hits)
        bad, n, colours = [], 0, True
        reg = registry_of(files)
        for rid, item in reg.items():
            for pg, pg0 in zip(item["pages"], plain_reg[rid]["pages"]):
                for v, v0 in zip(pg["visuals"], pg0["visuals"]):
                    st, st0 = v.get("style") or {}, v0.get("style") or {}
                    for got, old, want in ((v.get("text"), v0.get("text"), REDACTED_TEXT), (st.get("subtitle"), st0.get("subtitle"), "<redacted>"), (st.get("button_text"), st0.get("button_text"), "<redacted>")):
                        n += bool(old)
                        if (got or "") != (want if old else ""):
                            bad.append([rid, name_of(v), got])
                    picked = v.get("selection") or []
                    picked = picked if isinstance(picked, list) else picked.get("values") or []
                    n += len(picked)
                    bad += [[rid, name_of(v), x] for x in picked if x != "<redacted>"]
                    colours = colours and {k: x for k, x in st.items() if "color" in k} == {k: x for k, x in st0.items() if "color" in k}
            colours = colours and item.get("theme") == plain_reg[rid].get("theme")
        qa.check(f"{label}: all {n} report texts and slicer selections are redacted", n > 8 and not bad, bad[:4])
        qa.check(f"{label}: theme and visual colours are kept", colours)


def part_export(qa: QA) -> None:
    if qa.viewport == qa.paths["first_viewport"]:
        with qa.step("redaction"):
            check_redaction(qa)

    with qa.step("anonymous portal"):
        q = qa.open(f"{qa.paths['anon']}/index.html")
        items = {k: v for k, v in q.evaluate("__qa.json('xrayRegistryData').items").items() if v["kind"] == "report"}
        for rid, item in items.items():
            for i in range(len(item["pages"])):
                open_xray(q, rid, i)
                check_labels(qa, q, f"anonymous {rid} page {i + 1}")
                qa.shot(f"anonymous_{rid[4:]}_p{i + 1}")
        set_mode(q, "wireframe")
        qa.check("anonymous: wireframe renders too", q.locator(".xray-svg-wrap .xray-vis-group").count() > 0 and q.locator(".xray-look-svg").count() == 0)
        qa.no_errors("anonymous portal")

    for label, key in (("single file", "single"), ("anonymous single file", "single_anon"), ("single file in a sandboxed frame", "sandbox")):
        with qa.step(label):
            check_single_file(qa, label, qa.paths[key], sandbox=key == "sandbox")


def check_single_file(qa: QA, label: str, path: str, sandbox: bool) -> None:
    page = qa.open(path)
    host = page
    if sandbox:
        host = page.wait_for_selector("#host").content_frame()
    f = host.wait_for_selector("#view[data-ready]").content_frame()
    f.wait_for_selector("#scopeWsSelect")
    if sandbox:
        blocked = f.evaluate("() => { try { return !Object.getOwnPropertyDescriptor(window, 'localStorage').get; } catch (e) { return true; } }")
        qa.check(f"{label}: localStorage is replaced by the built-in fallback", blocked)
    ws = f.eval_on_selector_all("#scopeWsSelect option", "e => e.map(o => o.value)")[-1]
    f.select_option("#scopeWsSelect", ws)
    got = f.evaluate("[__qa.visible('#modelGrid [data-model-item=card]').map(e => e.dataset.wsId), kpiModelsVal.textContent, __qa.count('#modelGrid [data-model-item=card]')]")
    qa.check(f"{label}: workspace scope works", ws != "all" and got[0] and set(got[0]) == {ws} and got[1] == str(len(got[0])), got)
    f.select_option("#scopeWsSelect", "all")
    f.click(".top-tab[data-tab='tab-workspaces']")
    f.evaluate("document.querySelectorAll('#tab-workspaces details').forEach(d => d.open = true)")
    f.locator("#tab-workspaces .xray-trigger-btn[data-open-xray='rep:r-1']").first.click()
    check_labels(qa, f, f"{label}, Report X-Ray")
    qa.shot(label.replace(" ", "_") + "_report")
    set_mode(f, "wireframe")
    qa.equal(f"{label}: Wireframe toggle works", [f.locator(".xray-look-svg").count(), f.locator(".xray-svg-wrap .xray-vis-group").count() > 0], [0, True])
    trace = f.locator(".xray-drawer [data-trace-e2e]").first
    e2e = trace.get_attribute("data-trace-e2e")
    trace.click()
    f.wait_for_selector("#sec-lineage")
    check_trace(qa, f, e2e, f"{label}: Trace to SQL")
    f.locator("#boundReportsBody [data-open-xray='rep:r-1']").first.click()
    qa.equal(f"{label}: Wireframe choice is kept on the model page", f.locator(".xray-drawer.is-open .xray-look-svg").count(), 0)
    set_mode(f, "report")
    qa.equal(f"{label}: Report Look toggle works on the model page", f.locator(".xray-look-svg").count(), 1)
    f.click("[data-xray-close]")
    f.click(".doc-crumbs [data-crumb-home]")
    f.wait_for_selector("#scopeWsSelect")
    qa.check(f"{label}: breadcrumb returns to the index", f.evaluate("__qa.count('.top-tab')") == 4)
    qa.no_errors(label)


# ---------------------------------------------------------------- 8.6 print and PDF


PRINT_WIDTH = 718  # A4 minus the 10mm margins, in CSS pixels
# print() is replaced: it reports the state of the page at the moment the paper would be made
PRINT_STUB = r"""window.__prints = []; window.print = function () {
  dispatchEvent(new Event('beforeprint'));
  const shown = s => { const e = document.querySelector(s); return !!e && getComputedStyle(e).display !== 'none'; };
  __prints.push({ theme: document.documentElement.dataset.theme || '', list: shown('#daxListContainer'), cards: shown('#daxCardsContainer'),
    links: [...document.querySelectorAll('a[href]')].map(a => a.getAttribute('href')).filter(h => !/^[a-z][a-z0-9+.-]*:/i.test(h) && !(h[0] === '#' && location.protocol !== 'about:')).length,
    scripts: [document.querySelectorAll('details.m-script-toggle[open]').length, document.querySelectorAll('details.m-script-toggle').length] });
  dispatchEvent(new Event('afterprint'));
}; 0;"""  # the 0: Playwright would call a function that comes back


def pdf_links(data: bytes) -> list[str]:
    raw = [data]
    for m in re.finditer(rb"stream\r?\n(.*?)endstream", data, re.S):
        try:
            raw.append(zlib.decompressobj().decompress(m.group(1)))
        except zlib.error:
            pass
    return [u.decode("latin-1") for u in re.findall(rb"/URI\s*\(([^)]*)\)", b"".join(raw))]


def part_print(qa: QA) -> None:
    if qa.viewport != qa.paths["first_viewport"]:
        return  # paper has one size
    root = qa.paths["portal"]
    models = sorted(p.stem for p in Path(root, "models").glob("*.html"))

    with qa.step("PDF links"):
        q = qa.open(f"{root}/index.html")
        q.click(".top-tab[data-tab='tab-workspaces']")
        before = q.locator("a[href]").count()
        links = pdf_links(q.pdf())
        q.set_viewport_size({"width": PRINT_WIDTH, "height": 1000})
        q.emulate_media(media="print")
        cut = q.evaluate("[...document.querySelectorAll('td .badge')].filter(b => __qa.vis(b) && (b.scrollWidth > b.clientWidth + 1 || b.getBoundingClientRect().right > b.closest('td').getBoundingClientRect().right + 1)).map(b => b.textContent.trim())")
        qa.check("no badge is cut off on paper", not cut, cut[:5])
        qa.check("PDF of Workspaces & Reports holds no local file paths", not [u for u in links if u.lower().startswith("file:")], links[:3])
        qa.equal("links work again after printing", q.locator("a[href]").count(), before)

    for slug in models:
        with qa.step(f"print layout {slug}"):
            q = qa.open(f"{root}/models/{slug}.html", theme="dark")
            # A 52-character technical name is normal in SAP and warehouse models and may not widen the page
            q.evaluate("document.querySelectorAll('table.tables-summary-table tbody tr:first-child td.col-table b').forEach(b => { b.textContent = 'V_FACT_SALES_ORDER_ITEM_DELIVERY_STATUS_SNAPSHOT_DAILY'; })")
            q.evaluate("""() => { document.querySelectorAll('.doc-main details').forEach(d => { d.open = true; });
                document.querySelectorAll('.table-blueprint table, .section-accordion table').forEach(t => { const r = t.querySelector('tbody tr'); if (!r) return;
                    [...r.cells].slice(0, 1).forEach(c => { (c.querySelector('b, code, a') || c).textContent = 'V_FACT_SALES_ORDER_ITEM.MATERIAL_NUMBER_KEY'; }); }); }""")
            q.set_viewport_size({"width": PRINT_WIDTH, "height": 1000})
            q.emulate_media(media="print")
            q.evaluate("dispatchEvent(new Event('beforeprint'))")
            wide = q.evaluate("w => [...document.querySelectorAll('table, .card, .code-block')].filter(e => __qa.vis(e) && !e.closest('.lineage-app') && e.getBoundingClientRect().right > w + 1).map(e => (e.className || e.tagName) + ' ' + Math.round(e.getBoundingClientRect().right))", PRINT_WIDTH)
            qa.check(f"{slug}: no table or card is wider than A4", not wide, wide[:5])
            cut = q.evaluate("[...document.querySelectorAll('td .badge')].filter(b => __qa.vis(b) && (b.scrollWidth > b.clientWidth + 1 || b.getBoundingClientRect().right > b.closest('td').getBoundingClientRect().right + 1)).map(b => b.textContent.trim())")
            qa.check(f"{slug}: no badge is cut off on paper", not cut, cut[:5])
            low = q.evaluate(r"""() => { const out = []; document.querySelectorAll('.doc-main table td, .doc-main h2, .doc-main h3, .doc-main summary, .kpi-card, .code-block pre').forEach(e => {
                if (!__qa.vis(e) || !e.textContent.trim()) return; let b = e, bg = null;
                while (b && !bg) { const m = getComputedStyle(b).backgroundColor.match(/[\d.]+/g).map(Number); if (m.length < 4 || m[3] > .9) bg = m; b = b.parentElement; }
                const fg = getComputedStyle(e).color.match(/[\d.]+/g).map(Number), L = [__qa.lum(fg.slice(0, 3)), __qa.lum((bg || [255, 255, 255]).slice(0, 3))].sort((x, y) => y - x);
                if ((L[0] + .05) / (L[1] + .05) < 4.5) out.push(e.tagName + ' ' + e.textContent.trim().slice(0, 30)); }); return out; }""")
            qa.check(f"{slug}: dark theme prints with readable text", not low, low[:5])
            if slug == MAIN_MODEL:
                qa.shot("dark_theme_on_paper")
            q.evaluate("dispatchEvent(new Event('afterprint'))")

    with qa.step("print with fullscreen lineage"):
        q = qa.open(f"{root}/models/{MAIN_MODEL}.html")
        normal = q.pdf().count(b"/Type /Page\n")
        qa.check("the PDF has several pages", normal > 3, normal)
        q.locator("#sec-lineage .lin-toggle-fs").click()
        q.emulate_media(media="print")
        qa.equal("fullscreen lineage prints once, in its own place", [q.evaluate("getComputedStyle(document.querySelector('.lineage-app')).position"), q.pdf().count(b"/Type /Page\n")], ["static", normal])

    with qa.step("print presets"):
        q = qa.open(f"{root}/models/{MAIN_MODEL}.html", theme="dark")
        q.evaluate(PRINT_STUB)
        q.emulate_media(media="print")
        for preset in ("exec", "full"):
            q.emulate_media(media="screen")
            q.locator("[data-open-publish-modal]").first.click()
            q.emulate_media(media="print")
            q.evaluate("p => document.querySelector(`[data-pub-print='${p}']`).click()", preset)
            qa.check(f"{preset}: print starts", qa.until(q, "n => __prints.length === n", 1 if preset == "exec" else 2))
            got = q.evaluate("__prints[__prints.length - 1]")
            qa.equal(f"{preset}: light theme and no relative links", [got["theme"], got["links"]], ["light", 0])
            qa.equal(f"{preset}: measures as {'a list' if preset == 'exec' else 'full DAX cards'}", [got["list"], got["cards"]], [preset == "exec", preset == "full"])
            if preset == "full":
                qa.check("full: every Power Query script is open", got["scripts"][1] > 0 and got["scripts"][0] == got["scripts"][1], got["scripts"])
            after = q.evaluate("[document.documentElement.dataset.theme, document.documentElement.hasAttribute('data-print-preset'), document.querySelectorAll('details.m-script-toggle[open]').length]")
            qa.equal(f"{preset}: theme, preset and sections are restored", after, ["dark", False, 0])

    with qa.step("Ctrl+P in the single file"):
        page = qa.open(qa.paths["single"])
        f = page.wait_for_selector("#view[data-ready]").content_frame()
        f.wait_for_selector("#scopeWsSelect")
        for w in (page, f):
            w.evaluate(PRINT_STUB)
            w.evaluate("addEventListener('keydown', e => { window.__prevented = e.defaultPrevented; })")
        f.locator(".top-tab").first.focus()
        page.keyboard.press("Control+p")
        qa.equal("Ctrl+P prints the page inside the frame, not the frame", [f.evaluate("[__prints.length, __prevented]"), page.evaluate("__prints.length")], [[1, True], 0])
        qa.equal("no link to the local file is left in that print", f.evaluate("__prints[0].links"), 0)
        f.locator("[data-open-publish-modal]").first.click()
        f.locator("[data-pub-scope='model']").click()
        f.evaluate("() => { const s = document.querySelector('#pubModelSelect'); const v = [...s.options].map(o => o.value).filter(Boolean)[0]; s.value = v; s.dispatchEvent(new Event('change', { bubbles: true })); window.__old = 1; }")
        f.evaluate("document.querySelector(\"[data-pub-print='full']\").click()")
        # The new page gets the stub as soon as it exists, before its own print starts
        ok = False
        for _ in range(200):
            try:
                f = page.query_selector("#view").content_frame()
                if f.evaluate("() => { if (window.__old || !document.body || !document.querySelector('#sec-dax')) return false; if (!window.__prints) { window.__prints = []; window.print = () => { __prints.push(document.documentElement.getAttribute('data-print-preset')); dispatchEvent(new Event('beforeprint')); dispatchEvent(new Event('afterprint')); }; } return __prints.length > 0; }"):
                    ok = True
                    break
            except Exception:  # noqa: BLE001 - the frame is being replaced
                pass
            page.wait_for_timeout(20)
        qa.check("choosing a model on the catalog page opens and prints it", ok and f.evaluate("__prints.join()") == "full")
        f.evaluate("addEventListener('keydown', e => { window.__prevented = e.defaultPrevented; })")
        f.locator("#sec-dax").click(position={"x": 5, "y": 5})
        f.evaluate("window.print = () => {}")  # what a sandboxed viewer does
        page.keyboard.press("Control+p")
        qa.equal("a blocked print leaves Ctrl+P to the browser", f.evaluate("__prevented"), False)
        page.emulate_media(media="print")
        qa.equal("printing from the browser menu gives an explanation", page.evaluate("[__qa.count('#printNote'), __qa.count('#view')]"), [1, 0])
        qa.no_errors("print")


# ---------------------------------------------------------------- 8.7 links, layers and buttons


def part_links(qa: QA) -> None:
    root = qa.paths["portal"]
    in_view = "id => { const e = document.getElementById(id), r = e && e.getBoundingClientRect(); return !!r && r.height > 40 && r.top >= -1 && r.top < innerHeight - 40; }"
    with qa.step("View in Model from the catalog"):
        q = qa.open(f"{root}/index.html")
        items = q.evaluate("__qa.json('xrayRegistryData').items")
        hits = [(rid, p, i, f) for rid, it in items.items() for p, pg in enumerate(it.get("pages") or []) for i, v in enumerate(visible_visuals(pg)) for f in v.get("fields") or [] if "#m-" in (f.get("anchor_href") or "")]
        rid, p, i, fld = next(h for h in hits if "%" in h[3]["display"])
        open_xray(q, rid, p)
        q.locator(f".xray-svg-wrap [data-xray-vis='{i}']").first.dispatch_event("click")
        q.click(f"[data-xray-jump-anchor='{fld['anchor_href']}']")
        q.wait_for_selector("#sec-dax", state="attached")
        anchor = fld["anchor_href"].split("#")[1]
        qa.check(f"View in Model on '{fld['display']}' shows the measure card", qa.until(q, in_view, anchor), anchor)
        qa.shot("view_in_model")
        slug = fld["anchor_href"].split("/")[1].split(".")[0]
        dead = sorted({f["anchor_href"] for *_, f in hits if not re.search(rf'id="{re.escape(f["anchor_href"].split("#")[1])}"', Path(root, f["anchor_href"].split("#")[0]).read_text(encoding="utf-8"))})
        qa.check("every measure link in the X-Ray has a target", not dead, dead[:5])

    with qa.step("deep links"):
        old = re.sub(r"-[0-9a-f]{6}$", "", anchor)  # the id in v1.3.0
        qa.check("the tested name needs a hash", old != anchor, anchor)
        for label, frag, target in (("link saved before v1.3.1", old, anchor), ("table link", "t-dim-calendar", "t-dim-calendar")):
            qa.open(f"{root}/models/{MAIN_MODEL if target.startswith('t-') else slug}.html#{frag}")
            qa.check(f"{label} lands on its target", qa.until(qa.page, in_view, target), frag)
        qa.check("a table link opens the table", qa.page.evaluate("document.getElementById('t-dim-calendar').open"))
        for page in sorted(Path(root, "models").glob("*.html")):
            ids = re.findall(r'\bid="([mt]-[^"]+)"', page.read_text(encoding="utf-8"))
            qa.equal(f"{page.stem}: ids are unique", len(ids), len(set(ids)))

    with qa.step("X-Ray above fullscreen"):
        q = qa.open(f"{root}/models/{MAIN_MODEL}.html")
        q.locator("#sec-lineage .lin-toggle-fs").click()
        q.evaluate("PbiOpenXray('rep:r-1')")
        q.wait_for_selector(".xray-drawer.is-open .xray-svg-wrap svg")
        q.wait_for_timeout(300)  # drawer slide-in
        on_top = "() => { const r = document.querySelector('.xray-drawer').getBoundingClientRect(); return !!document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2).closest('.xray-drawer'); }"
        qa.check("the X-Ray opens above fullscreen lineage", q.evaluate(on_top))
        state = "[document.querySelectorAll('.xray-drawer.is-open').length, document.querySelectorAll('.is-fullscreen').length]"
        q.keyboard.press("Escape")
        qa.equal("first Escape closes only the X-Ray", q.evaluate(state), [0, 1])
        q.keyboard.press("Escape")
        qa.equal("second Escape leaves fullscreen", q.evaluate(state), [0, 0])
        q.locator("#sec-lineage .lin-toggle-fs").click()
        q.evaluate("PbiOpenXray('rep:r-1')")
        q.wait_for_selector(".xray-drawer.is-open .xray-svg-wrap svg")
        q.locator("[data-xray-jump-anchor]").first.evaluate("e => { window.__jump = e.dataset.xrayJumpAnchor.slice(1); e.click(); }")
        qa.check("View in Model from fullscreen shows its target", qa.until(q, in_view, q.evaluate("__jump")) and q.evaluate(state) == [0, 0], q.evaluate(state))
        q.fill("#modelQuickFilter", "zzzz")
        q.wait_for_timeout(300)
        q.evaluate("location.hash = 't-dim-calendar'")
        qa.check("a link to a filtered-out table clears the filter", qa.until(q, in_view, "t-dim-calendar"))
        q.locator("#sec-schema button[data-star-fs]").first.click()
        qa.equal("star schema goes fullscreen", q.evaluate(state), [0, 1])
        q.keyboard.press("Escape")
        qa.equal("Escape leaves star schema fullscreen", q.evaluate(state), [0, 0])

    for theme in ("light", "dark"):
        for name in ("index.html", f"models/{MAIN_MODEL}.html"):
            with qa.step(f"buttons {theme} {name}"):
                q = qa.open(f"{root}/{name}", theme=theme)
                fonts = q.evaluate("[...new Set([...document.querySelectorAll('button, input, select, textarea')].map(e => getComputedStyle(e).fontFamily))].filter(f => /arial/i.test(f) && !/segoe/i.test(f))")
                qa.check(f"{name}: buttons and fields use the portal font", not fonts, fonts)
                low = q.evaluate(r"""() => [...document.querySelectorAll('.chip-btn.active, .lin-pill.active, .star-pill.active, .star-pill.active span, .publish-top-btn')].filter(__qa.vis).map(e => {
                    let b = e; while (/rgba\(0, 0, 0, 0\)/.test(getComputedStyle(b).backgroundColor)) b = b.parentElement;
                    const n = s => s.match(/[\d.]+/g).slice(0, 3).map(Number), L = [__qa.lum(n(getComputedStyle(e).color)), __qa.lum(n(getComputedStyle(b).backgroundColor))].sort((x, y) => y - x);
                    return [e.textContent.trim(), (L[0] + .05) / (L[1] + .05)]; }).filter(r => r[1] < 4.5)""")
                qa.check(f"{name}: text on active buttons is readable", not low, low)
    qa.no_errors("links")


# ---------------------------------------------------------------- main


def _inside(path: Path, parent: Path) -> bool:
    return path == parent or parent in path.parents


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="End-to-end browser QA for the generated portal.")
    ap.add_argument("--only", default=",".join(PARTS), help=f"comma-separated parts: {', '.join(PARTS)}")
    ap.add_argument("--viewports", default=",".join(VIEWPORTS), help="comma-separated, for example 1280x720,1920x1080")
    ap.add_argument("--portal", type=Path, help="existing demo portal folder to test instead of a fresh build (only read)")
    ap.add_argument("--shots", type=Path, help="folder for screenshots and summary.json (default: a temp folder)")
    ap.add_argument("--browser", choices=["auto", "chromium", "msedge"], default="auto")
    ap.add_argument("--jobs", type=int, default=MAX_JOBS, help=f"parallel browsers, at most {MAX_JOBS}")
    ap.add_argument("--keep-build", action="store_true", help="keep the temp portals (always kept after a failure)")
    ns = ap.parse_args(argv)
    parts = [p.strip() for p in ns.only.split(",") if p.strip()]
    viewports = [v.strip() for v in ns.viewports.split(",") if v.strip()]
    if not parts or set(parts) - set(PARTS):
        ap.error(f"--only takes: {', '.join(PARTS)}")
    if not viewports or not all(re.fullmatch(r"\d{3,4}x\d{3,4}", v) for v in viewports):
        ap.error("--viewports takes sizes such as 1280x720")
    portal = ns.portal.resolve() if ns.portal else None
    if portal and not (portal / "index.html").is_file():
        ap.error(f"no index.html in {portal}")
    if ns.shots and any(_inside(ns.shots.resolve(), ROOT / d) for d in ("docs", "demo_catalog")):
        ap.error("--shots must not be inside docs/ or demo_catalog/")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser, name = launch(p, ns.browser)
            version = browser.version
            browser.close()
    except ImportError:
        print("Playwright for Python is not installed: pip install playwright")
        return 2
    except BrowserMissing as exc:
        print(exc)
        return 2

    t0 = time.time()
    tmp = Path(tempfile.mkdtemp(prefix="pbidoc_qa_"))
    shots = (ns.shots or tmp / "shots").resolve()
    shots.mkdir(parents=True, exist_ok=True)
    for part in parts:
        for old in shots.glob(f"{part}_*.png"):
            old.unlink()
    print(f"Browser: {name} {version}\nBuilding portals in {tmp / 'build'}")
    (tmp / "build").mkdir()
    paths = build(tmp / "build", portal, parts)
    paths["first_viewport"] = viewports[0]
    print(f"Build took {time.time() - t0:.1f}s. Testing {paths['portal']}\n")

    tasks = [{"part": part, "viewport": vp, "paths": paths, "shots": str(shots), "browser": name}
             for part in sorted(parts, key=["xray", "export", "model", "layout", "index", "links", "print"].index) for vp in viewports]
    results: list[dict[str, Any]] = []
    timings = []
    with ProcessPoolExecutor(max_workers=max(1, min(ns.jobs, MAX_JOBS, len(tasks)))) as pool:
        futures = {pool.submit(run_task, t): t for t in tasks}
        for fut in as_completed(futures):
            task = futures[fut]
            try:
                done = fut.result()
            except Exception as exc:
                done = {"part": task["part"], "viewport": task["viewport"], "seconds": 0, "results": [{
                    "part": task["part"], "viewport": task["viewport"], "theme": "", "name": "task did not finish", "ok": False,
                    "detail": f"{type(exc).__name__}: {exc}"[:600], "screenshot": ""}]}
            for r in done["results"]:
                print(line_for(r))
            sys.stdout.flush()
            results += done["results"]
            timings.append({k: done[k] for k in ("part", "viewport", "seconds")})

    failed = [r for r in results if not r["ok"]]
    order = {(p, v): i for i, (p, v) in enumerate((p, v) for p in PARTS for v in viewports)}
    results.sort(key=lambda r: order[(r["part"], r["viewport"])])
    summary = {
        "ok": bool(results) and not failed, "passed": len(results) - len(failed), "failed": len(failed),
        "seconds": round(time.time() - t0, 1), "browser": f"{name} {version}", "portal": paths["portal"], "parts": parts, "viewports": viewports,
        "per_part": {p: {"passed": sum(r["ok"] for r in results if r["part"] == p), "failed": sum(not r["ok"] for r in results if r["part"] == p)} for p in parts},
        "timings": timings, "failures": failed, "checks": results, "screenshots": sorted(f.name for f in shots.glob("*.png")),
    }
    (shots / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print(f"\n{'PASS' if summary['ok'] else 'FAIL'}: {summary['passed']} checks passed, {summary['failed']} failed in {summary['seconds']}s")
    for p, c in summary["per_part"].items():
        print(f"  {p:<7} {c['passed']} passed, {c['failed']} failed")
    if failed:
        print("\nFailures:")
        for r in failed:
            print("  " + line_for(r) + (f"\n      screenshot: {r['screenshot']}" if r["screenshot"] else ""))
    print(f"\nScreenshots and summary.json: {shots}")
    if failed or ns.keep_build:
        print(f"Tested portals kept in: {tmp / 'build'}")
    else:
        shutil.rmtree(tmp / "build", ignore_errors=True)
        if not any(tmp.iterdir()):
            tmp.rmdir()
    return 0 if summary["ok"] else 1


def line_for(r: dict[str, Any]) -> str:
    return f"{'PASS' if r['ok'] else 'FAIL'} [{' '.join(x for x in (r['viewport'], r['theme']) if x)}] {r['part']}: {r['name']}" + (f" ({r['detail']})" if r["detail"] and not r["ok"] else "")


if __name__ == "__main__":
    raise SystemExit(main())
