"""
Metadata-only report styling: theme resolution plus sparse page and visual style extraction.

Everything here is best effort and derived from report metadata only (theme JSON, page and visual
formatting objects). Malformed or unknown input degrades to defaults and never breaks report parsing.
Only validated `#RRGGBB` colors, numbers, booleans, and masked literal text leave this module.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

from .security import mask_secrets

MAX_THEME_JSON_BYTES = 512 * 1024

DEFAULT_REPORT_THEME: dict[str, Any] = {
    "name": "Power BI Default",
    "data_colors": [
        "#118DFF",
        "#12239E",
        "#E66C37",
        "#6B007B",
        "#E044A7",
        "#744EC2",
        "#D9B300",
        "#D64550",
    ],
    "background": "#FFFFFF",
    "foreground": "#252423",
    "table_accent": "#118DFF",
    "page_bg": "#F3F4F6",
    "visual_bg": "#FFFFFF",
    "visual_border": "#E2E8F0",
    "visual_radius": 6,
    "font_family": "Segoe UI",
}

_THEME_PATH_RE = re.compile(
    r"^(?:report/)?staticresources/(?:sharedresources/(?:basethemes|builtinthemes)|registeredresources)/[^/]+\.json$",
    re.I,
)
_HEX_RE = re.compile(r"#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})")
_LONE_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")  # half an emoji cannot be written as UTF-8
# Shape names of Power BI Desktop. Anything else is free text from the file and is left out.
_KNOWN_SHAPES = frozenset(
    """rectangle roundedrectangle rectanglerounded line oval ellipse circle pill triangle triangleisoceles triangleisosceles isoscelestriangle
    triangleright righttriangle pentagon hexagon octagon parallelogram trapezoid diamond arrow arrowpentagon arrowchevron heart
    speechbubblerectangle tabcutcorner tabcuttopcorners tabroundcorner tabroundtopcorners""".split()
)
_NUMBER_RE = re.compile(r"(-?\d+(?:\.\d+)?)[LDM]?")

_SAFE_FONTS = {
    f.lower(): f
    for f in (
        "Segoe UI",
        "Segoe UI Light",
        "Segoe UI Semilight",
        "Segoe UI Semibold",
        "Segoe UI Bold",
        "Segoe UI Black",
        "Arial",
        "Calibri",
        "Cambria",
        "Candara",
        "Consolas",
        "Constantia",
        "Corbel",
        "Courier New",
        "Georgia",
        "Lucida Sans",
        "Tahoma",
        "Times New Roman",
        "Trebuchet MS",
        "Verdana",
        "DIN",
    )
}

_TABLE_TYPES = ("tableEx", "pivotTable", "matrix")
_SHAPE_TYPES = ("shape", "basicShape")
_BUTTON_TYPES = ("actionButton", "pageNavigator", "bookmarkNavigator")
_NO_ACCENT_TYPES = frozenset({*_TABLE_TYPES, *_SHAPE_TYPES, *_BUTTON_TYPES, "textbox", "image", "group"})


def is_theme_resource_path(path: str) -> bool:
    """Return True for JSON files in one of the three theme folders (with or without a `Report/` prefix)."""
    return bool(_THEME_PATH_RE.match(str(path or "").replace("\\", "/").lstrip("/")))


# ----- Property resolvers -----
def _literal(node: Any) -> Any:
    """Unwrap `{"expr": {"Literal": {"Value": ...}}}`; plain scalars (theme JSON) pass through, other expressions give None."""
    if isinstance(node, dict):
        node = node.get("expr", node)
        lit = node.get("Literal") if isinstance(node, dict) else None
        return lit.get("Value") if isinstance(lit, dict) else None
    return node if isinstance(node, (str, int, float)) else None


def _unquote(val: str) -> str:
    if len(val) >= 2 and val[0] == "'" and val[-1] == "'":
        return val[1:-1].replace("''", "'")
    return val


def _sanitize_hex_color(val: Any) -> str:
    """Return a strict `#RRGGBB` color (short forms expanded, alpha dropped) or an empty string."""
    s = val.strip() if isinstance(val, str) else ""
    if not _HEX_RE.fullmatch(s):
        return ""
    if len(s) in (4, 5):
        return "#" + "".join(ch * 2 for ch in s[1:4])
    return s[:7]


def _blend(base: str, over: str, amount: float) -> str:
    """Mix two `#RRGGBB` colors: 0 returns `base`, 1 returns `over`."""
    pairs = ((int(base[i : i + 2], 16), int(over[i : i + 2], 16)) for i in (1, 3, 5))
    return "#" + "".join(f"{math.floor(b + (o - b) * amount + 0.5):02X}" for b, o in pairs)


def _resolve_pbi_color(node: Any, theme: dict[str, Any]) -> str:
    """Resolve hex, literal, and `ThemeDataColor` color nodes. Dynamic expressions give an empty string."""
    for _ in range(6):
        if not isinstance(node, dict):
            break
        tdc = node.get("ThemeDataColor")
        if isinstance(tdc, dict):
            return _resolve_theme_data_color(tdc, theme)
        if "Literal" in node:
            node = _literal(node)
            break
        node = next((node[k] for k in ("solid", "color", "expr") if k in node), None)
    return _sanitize_hex_color(_unquote(node.strip())) if isinstance(node, str) else ""


def _resolve_theme_data_color(tdc: dict[str, Any], theme: dict[str, Any]) -> str:
    color_id = _resolve_pbi_number(tdc.get("ColorId"))
    if color_id is None or color_id < 0:
        return ""
    if color_id < 2:
        base = theme["background"] if int(color_id) == 0 else theme["foreground"]
    else:
        colors = theme.get("_all_colors") or theme["data_colors"]
        base = colors[(int(color_id) - 2) % len(colors)]
    pct = max(-1.0, min(1.0, _resolve_pbi_number(tdc.get("Percent")) or 0.0))
    return _blend(base, "#FFFFFF" if pct > 0 else "#000000", abs(pct)) if pct else base


def _resolve_pbi_bool(node: Any) -> bool | None:
    val = _literal(node)
    if isinstance(val, bool):
        return val
    return {"true": True, "false": False}.get(val.strip().lower()) if isinstance(val, str) else None


def _resolve_pbi_number(node: Any) -> float | None:
    val = _literal(node)
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val) if math.isfinite(val) else None
    m = _NUMBER_RE.fullmatch(_unquote(val.strip())) if isinstance(val, str) else None
    return float(m.group(1)) if m else None


def _resolve_pbi_text(node: Any, limit: int = 120) -> str:
    """Return masked literal text; measure- or column-driven text gives an empty string."""
    val = _literal(node)
    if not isinstance(val, str) or val == "null":
        return ""
    return _LONE_SURROGATE_RE.sub("", mask_secrets(_unquote(val))).strip()[:limit]


def _transparency_to_alpha(node: Any) -> float | None:
    val = _resolve_pbi_number(node)
    return None if val is None else round(max(0.0, min(1.0, 1.0 - val / 100.0)), 2)


def _clamped_int(node: Any, low: int, high: int) -> int | None:
    val = _resolve_pbi_number(node)
    return None if val is None else int(round(max(low, min(high, val))))


def _font_size(node: Any) -> float | int | None:
    val = _resolve_pbi_number(node)
    if val is None or val <= 0:
        return None
    val = round(min(val, 200.0), 1)
    return int(val) if val == int(val) else val


def _alignment(node: Any) -> str:
    val = _resolve_pbi_text(node).lower()
    return val if val in ("left", "center", "right") else ""


def _base_props(objs: Any, name: str) -> dict[str, Any]:
    """Merge the base-state entries of a formatting object.

    Shapes and buttons spread one object over several entries (`show` without selector, text and colors
    under selector id "default"). Hover, pressed, selected, and per-data-point entries are ignored.
    """
    entries = objs.get(name) if isinstance(objs, dict) else None
    plain: dict[str, Any] = {}
    default: dict[str, Any] = {}
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict) or not isinstance(entry.get("properties"), dict):
            continue
        selector = entry.get("selector")
        if not selector:
            plain.update(entry["properties"])
        elif isinstance(selector, dict) and selector.get("id") == "default" and len(selector) == 1:
            default.update(entry["properties"])
    return {**plain, **default}


def _compact(style: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in style.items() if v is not None and v != ""}


# ----- Theme -----
def _theme_props(layers: list[dict[str, Any]], visual_types: tuple[str, ...], name: str) -> dict[str, Any]:
    """Merge `visualStyles[type]["*"][name]` over the theme layers; later types win over earlier ones."""
    out: dict[str, Any] = {}
    for vtype in visual_types:
        for layer in layers:
            node: Any = layer.get("visualStyles")
            for key in (vtype, "*", name):
                node = node.get(key) if isinstance(node, dict) else None
            for entry in node if isinstance(node, list) else []:
                if isinstance(entry, dict) and entry.get("$id", "default") == "default":
                    out.update(entry)
    return out


def _load_theme(text: Any) -> dict[str, Any] | None:
    if not isinstance(text, str) or len(text) > MAX_THEME_JSON_BYTES:
        return None
    try:
        data = json.loads(text.lstrip("\ufeff"))
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _stem(path: Any) -> str:
    name = str(path or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name[:-5] if name.endswith(".json") else name


def _find_theme(ref: Any, packages: Any, files: dict[str, str]) -> dict[str, Any] | None:
    """Find the theme file a `themeCollection` entry points to, by file name or via its resource package item."""
    name = _stem(ref.get("name")) if isinstance(ref, dict) else ""
    if not name:
        return None
    wanted = [name]
    for pkg in packages if isinstance(packages, list) else []:
        pkg = pkg.get("resourcePackage", pkg) if isinstance(pkg, dict) else None
        items = pkg.get("items") if isinstance(pkg, dict) else None
        for item in items if isinstance(items, list) else []:
            if isinstance(item, dict) and _stem(item.get("name")) == name and item.get("path"):
                wanted.append(_stem(item["path"]))
    for stem in wanted:
        for path in sorted(files):
            if _stem(path) == stem:
                theme = _load_theme(files[path])
                if theme is not None:
                    return theme
    return None


def _only_theme(files: dict[str, str], folder: str) -> dict[str, Any] | None:
    """Return the single real theme JSON in `folder`. Several candidates give None: no theme beats a wrong guess."""
    found = [t for p, txt in files.items() if f"/{folder}/" in p.lower() and (t := _load_theme(txt)) and isinstance(t.get("dataColors"), list)]
    return found[0] if len(found) == 1 else None


def _theme_layers(theme_collection: Any, packages: Any, theme_files: dict[str, str] | None) -> list[dict[str, Any]]:
    files = {str(k).replace("\\", "/"): v for k, v in (theme_files or {}).items() if is_theme_resource_path(k)}
    if not files:
        return []
    coll = theme_collection if isinstance(theme_collection, dict) else {}
    base = _find_theme(coll.get("baseTheme"), packages, files) or _only_theme(files, "basethemes")
    custom = _find_theme(coll.get("customTheme"), packages, files)
    # A collection that names only a base theme means a leftover registered theme file is not in use.
    if custom is None and (coll.get("customTheme") or not coll.get("baseTheme")):
        custom = _only_theme(files, "registeredresources")
    return [layer for layer in (base, custom) if layer]


def _font_family(layers: list[dict[str, Any]], title: dict[str, Any]) -> str:
    candidates: list[Any] = []
    for text_class in ("title", "label"):
        for layer in reversed(layers):
            classes = layer.get("textClasses")
            node = classes.get(text_class) if isinstance(classes, dict) else None
            candidates.append(node.get("fontFace") if isinstance(node, dict) else None)
    candidates.append(title.get("fontFamily"))
    for cand in candidates:
        if isinstance(cand, str):
            font = _SAFE_FONTS.get(cand.split(",")[0].strip().strip("'\"").strip().lower())
            if font:
                return font
    return DEFAULT_REPORT_THEME["font_family"]


def _merge_theme(layers: list[dict[str, Any]]) -> dict[str, Any]:
    theme = default_theme_context()
    for layer in layers:
        name = layer.get("name")
        if isinstance(name, str) and name.strip():
            theme["name"] = _LONE_SURROGATE_RE.sub("", mask_secrets(name.strip()))[:60]
        raw_colors = layer.get("dataColors")
        colors = [c for c in map(_sanitize_hex_color, raw_colors) if c] if isinstance(raw_colors, list) else []
        if colors:
            theme["_all_colors"] = colors
            theme["data_colors"] = colors[:8]
            theme["table_accent"] = colors[0]
        for src, dst in (
            ("background", "background"),
            ("foreground", "foreground"),
            ("tableAccent", "table_accent"),
            ("good", "good"),
            ("bad", "bad"),
            ("neutral", "neutral"),
        ):
            color = _sanitize_hex_color(layer.get(src))
            if color:
                theme[dst] = color

    background = theme["background"]
    is_dark = sum(int(background[i : i + 2], 16) for i in (1, 3, 5)) < 384
    page = _theme_props(layers, ("page",), "background")
    outspace = _theme_props(layers, ("page",), "outspace")
    page_color = _resolve_pbi_color(page.get("color"), theme)
    page_alpha = _transparency_to_alpha(page.get("transparency"))
    out_color = "" if _transparency_to_alpha(outspace.get("transparency")) == 0 else _resolve_pbi_color(outspace.get("color"), theme)
    page_bg = _blend(out_color or background, page_color, 1.0 if page_alpha is None else page_alpha) if page_color and page_alpha != 0 else out_color
    if not page_bg:
        page_bg = _blend(background, "#FFFFFF", 0.08) if is_dark else _blend(background, "#000000", 0.04)
        page_bg = DEFAULT_REPORT_THEME["page_bg"] if background.upper() == "#FFFFFF" else page_bg

    card = _theme_props(layers, ("*",), "background")
    card_alpha = _transparency_to_alpha(card.get("transparency"))
    if _resolve_pbi_bool(card.get("show")) is False:
        card_alpha = 0.0
    visual_bg = _blend(page_bg, _resolve_pbi_color(card.get("color"), theme) or background, 1.0 if card_alpha is None else card_alpha)
    # White cards on a white page would lose their frame.
    if page_bg.upper() == visual_bg.upper() == "#FFFFFF":
        page_bg = DEFAULT_REPORT_THEME["page_bg"]
    theme["page_bg"] = page_bg
    theme["visual_bg"] = visual_bg

    border = _theme_props(layers, ("*",), "border")
    border_color = _resolve_pbi_color(border.get("color"), theme) if _resolve_pbi_bool(border.get("show")) else ""
    if border_color or background.upper() != "#FFFFFF":
        theme["visual_border"] = border_color or _blend(visual_bg, theme["foreground"], 0.15)
    radius = _clamped_int(border.get("radius"), 0, 20)
    if radius is not None:
        theme["visual_radius"] = radius
    theme["font_family"] = _font_family(layers, _theme_props(layers, ("*",), "title"))
    theme["_page_alpha"] = page_alpha
    theme["_headers"] = {vt: _theme_props(layers, ("*", vt), "columnHeaders") for vt in _TABLE_TYPES}
    return theme


def default_theme_context() -> dict[str, Any]:
    return {**DEFAULT_REPORT_THEME, "data_colors": list(DEFAULT_REPORT_THEME["data_colors"])}


def resolve_theme_context(theme_collection: Any, resource_packages: Any, theme_files: dict[str, str] | None) -> dict[str, Any]:
    """Resolve the active base and custom theme into one flat theme (defaults on any failure).

    Keys with a leading underscore only help resolving page and visual styles; `public_theme` drops them.
    """
    try:
        return _merge_theme(_theme_layers(theme_collection, resource_packages, theme_files))
    except Exception:
        return default_theme_context()


def public_theme(ctx: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in ctx.items() if not k.startswith("_")}


# ----- Page and visual style -----
def extract_page_style(objs: Any, theme: dict[str, Any]) -> dict[str, Any]:
    """Return sparse `{bg_color, bg_alpha}` from the page background, or from the wallpaper when that is invisible."""
    try:
        for name, default_alpha in (("background", theme.get("_page_alpha")), ("outspace", None)):
            props = _base_props(objs, name)
            color = _resolve_pbi_color(props.get("color"), theme)
            alpha = _transparency_to_alpha(props.get("transparency"))
            if alpha is None:
                alpha = 1.0 if default_alpha is None else default_alpha
            if color and alpha > 0:
                return {"bg_color": color, "bg_alpha": alpha}
    except Exception:
        pass
    return {}


def _container_style(vc_objs: Any, theme: dict[str, Any]) -> dict[str, Any]:
    style: dict[str, Any] = {}
    background = _base_props(vc_objs, "background")
    style["bg_show"] = _resolve_pbi_bool(background.get("show"))
    if style["bg_show"] is not False:
        style["bg_color"] = _resolve_pbi_color(background.get("color"), theme)
        style["bg_alpha"] = _transparency_to_alpha(background.get("transparency"))
    border = _base_props(vc_objs, "border")
    style["border_show"] = _resolve_pbi_bool(border.get("show"))
    if style["border_show"] is not False:
        style["border_color"] = _resolve_pbi_color(border.get("color"), theme)
    style["border_radius"] = _clamped_int(border.get("radius"), 0, 24)
    style["shadow"] = _resolve_pbi_bool(_base_props(vc_objs, "dropShadow").get("show"))
    divider = _base_props(vc_objs, "divider")
    if _resolve_pbi_bool(divider.get("show")):
        style["divider_show"] = True
        style["divider_color"] = _resolve_pbi_color(divider.get("color"), theme)
    title = _base_props(vc_objs, "title")
    style["title_show"] = _resolve_pbi_bool(title.get("show"))
    if style["title_show"] is not False:
        style["title_color"] = _resolve_pbi_color(title.get("fontColor"), theme)
        style["title_bg"] = _resolve_pbi_color(title.get("background"), theme)
        style["title_align"] = _alignment(title.get("alignment"))
        style["title_size"] = _font_size(title.get("fontSize"))
        style["title_bold"] = _resolve_pbi_bool(title.get("bold")) or None
    subtitle = _base_props(vc_objs, "subTitle")
    if _resolve_pbi_bool(subtitle.get("show")) is not False:
        style["subtitle"] = _resolve_pbi_text(subtitle.get("text"))
    return style


def _shape_style(vtype: str, objs: Any, theme: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Return `(style, literal_text)` for shapes, buttons, and navigators."""
    style: dict[str, Any] = {}
    if vtype == "basicShape":
        kind = _resolve_pbi_text(_base_props(objs, "general").get("shapeType"))
        line = _base_props(objs, "line")
        style["shape_round"] = _clamped_int(line.get("roundEdge"), 0, 100) or None
    else:
        shape = _base_props(objs, "shape")
        kind = _resolve_pbi_text(shape.get("tileShape"))
        round_node = shape.get("roundEdge") if shape.get("roundEdge") is not None else shape.get("rectangleRoundedCurve")
        style["shape_round"] = _clamped_int(round_node, 0, 100) or None
        line = _base_props(objs, "outline")
    if kind.lower() in _KNOWN_SHAPES:
        style["shape_type"] = "roundedRectangle" if kind == "rectangleRounded" else kind

    fill = _base_props(objs, "fill")
    style["fill_show"] = _resolve_pbi_bool(fill.get("show"))
    if style["fill_show"] is not False:
        style["fill_color"] = _resolve_pbi_color(fill.get("fillColor"), theme)
        style["fill_alpha"] = _transparency_to_alpha(fill.get("transparency"))

    weight = _resolve_pbi_number(line.get("weight"))
    style["line_show"] = _resolve_pbi_bool(line.get("show"))
    if weight == 0 or _transparency_to_alpha(line.get("transparency")) == 0:
        style["line_show"] = False
    if style["line_show"] is not False:
        style["line_color"] = _resolve_pbi_color(line.get("lineColor"), theme)
        style["line_weight"] = _clamped_int(line.get("weight"), 1, 40)

    text_props = _base_props(objs, "text")
    text = _resolve_pbi_text(text_props.get("text"), limit=500) if _resolve_pbi_bool(text_props.get("show")) is not False else ""
    if text:
        style["text_color"] = _resolve_pbi_color(text_props.get("fontColor"), theme)
        style["text_size"] = _font_size(text_props.get("fontSize"))
        style["text_bold"] = _resolve_pbi_bool(text_props.get("bold")) or None
        style["text_align"] = _alignment(text_props.get("horizontalAlignment") or text_props.get("alignment"))
    return style, text


def _textbox_style(objs: Any, theme: dict[str, Any]) -> dict[str, Any]:
    """Style of the first non-empty text run, which is the heading in practice. Sizes are in points (1 px = 0.75 pt)."""
    paragraphs = _base_props(objs, "general").get("paragraphs")
    for para in paragraphs if isinstance(paragraphs, list) else []:
        runs = para.get("textRuns") if isinstance(para, dict) else None
        for run in runs if isinstance(runs, list) else []:
            if not isinstance(run, dict) or not str(run.get("value") or "").strip():
                continue
            font = run.get("textStyle") if isinstance(run.get("textStyle"), dict) else {}
            size = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(pt|px)?\s*", str(font.get("fontSize") or ""))
            weight = str(font.get("fontWeight") or "").strip().lower()
            return {
                "text_color": _resolve_pbi_color(font.get("color"), theme),
                "text_size": _font_size(float(size.group(1)) * (0.75 if size.group(2) == "px" else 1)) if size else None,
                "text_bold": True if weight in ("bold", "bolder") or (weight.isdigit() and int(weight) >= 600) else None,
                "text_align": _alignment(para.get("horizontalTextAlignment")),
            }
    return {}


def _slicer_mode(vtype: str, objs: Any) -> str:
    if vtype == "advancedSlicerVisual":
        return "tiles"
    if vtype == "listSlicer":
        return "list"
    mode = _resolve_pbi_text(_base_props(objs, "data").get("mode")).lower()
    if mode == "basic":
        orientation = _base_props(objs, "general").get("orientation")
        horizontal = _resolve_pbi_number(orientation) == 1 or _resolve_pbi_text(orientation).lower() == "horizontal"
        return "tiles" if horizontal else "list"
    return {"dropdown": "dropdown", "between": "range", "before": "range", "after": "range", "relative": "range"}.get(mode, "")


def _accent_color(objs: Any, theme: dict[str, Any]) -> str:
    """Series color of a single-color chart. Several per-series or per-category colors are not one accent."""
    color = _resolve_pbi_color(_base_props(objs, "dataPoint").get("fill"), theme)
    entries = objs.get("dataPoint") if isinstance(objs, dict) else None
    if not color and isinstance(entries, list) and len(entries) == 1 and isinstance(entries[0], dict):
        selector, props = entries[0].get("selector"), entries[0].get("properties")
        if isinstance(selector, dict) and set(selector) == {"metadata"} and isinstance(props, dict):
            color = _resolve_pbi_color(props.get("fill"), theme)
    return color


def extract_visual_style(vtype: str, objs: Any, vc_objs: Any, theme: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Return `(sparse_style, shape_text)`. `shape_text` is only set for shapes with literal text."""
    try:
        style = _container_style(vc_objs, theme)
        shape_text = ""
        if vtype in _SHAPE_TYPES:
            extra, shape_text = _shape_style(vtype, objs, theme)
            style.update(extra)
        elif vtype in _BUTTON_TYPES:
            extra, label = _shape_style(vtype, objs, theme)
            style.update(extra, button_text=label[:120])
        elif vtype == "textbox":
            style.update(_textbox_style(objs, theme))
        elif vtype in _TABLE_TYPES:
            headers = {**((theme.get("_headers") or {}).get(vtype) or {}), **_base_props(objs, "columnHeaders")}
            style["header_bg"] = _resolve_pbi_color(headers.get("backColor"), theme)
            style["header_color"] = _resolve_pbi_color(headers.get("fontColor"), theme)
        elif "slicer" in vtype.lower():
            style["slicer_mode"] = _slicer_mode(vtype, objs)
        elif vtype not in _NO_ACCENT_TYPES:
            style["accent_color"] = _accent_color(objs, theme)
        return _compact(style), shape_text
    except Exception:
        return {}, ""


def redact_style_literals(layout: dict[str, Any]) -> None:
    """Redact text carried by theme and visual styles in place; colors and sizes hold no business data."""
    theme = layout.get("theme")
    if isinstance(theme, dict) and theme.get("name") and theme["name"] != DEFAULT_REPORT_THEME["name"]:
        theme["name"] = "Custom theme"
    for page in layout.get("pages") or []:
        for vis in page.get("visuals") or []:
            style = vis.get("style")
            for key in ("subtitle", "button_text") if isinstance(style, dict) else ():
                if style.get(key):
                    style[key] = "<redacted>"
