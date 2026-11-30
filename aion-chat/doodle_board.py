"""Shared three-person home doodle board storage, normalization, and snapshot rendering."""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import random
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

from config import DATA_DIR, _is_test_process


BOARD_WIDTH = 900
BOARD_HEIGHT = 1200

VALID_AUTHORS = ("user", "aion", "connor")
VALID_KINDS = ("stroke", "pixel_magnet", "note")
VALID_BRUSHES = ("marker", "pencil", "crayon", "highlighter", "wobbly", "eraser")
VALID_MAGNET_STYLES = ("fridge", "sticker", "pin")
VALID_NOTE_STYLES = ("sticky", "tape", "ink")

BOARD_THEMES: dict[str, dict[str, Any]] = {
    "cream-fridge": {
        "label": "奶油冰箱门",
        "bg": "#fdf7ee",
        "accent": "#f1dec8",
        "ink": "#3d312a",
    },
    "warm-cork": {
        "label": "暖木软木板",
        "bg": "#dfba8c",
        "accent": "#c89b66",
        "ink": "#332318",
    },
    "linen-note": {
        "label": "方格手账纸",
        "bg": "#f8f4ea",
        "accent": "#e3dccd",
        "ink": "#3a3530",
    },
    "chalk-green": {
        "label": "复古小黑板",
        "bg": "#2b4238",
        "accent": "#3b594c",
        "ink": "#f6f1e4",
    },
}

DEFAULT_THEME = "cream-fridge"

_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_FALLBACK_PIXEL_COLORS = [
    "#ff6b6b",
    "#ff9f43",
    "#feca57",
    "#5cd68d",
    "#48dbfb",
    "#7c8cff",
    "#c084fc",
    "#4a3b32",
]
_FONT_CANDIDATES = (
    "C:/Windows/Fonts/simkai.ttf",
    "C:/Windows/Fonts/simfang.ttf",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
)

STARTER_MAGNETS: list[dict[str, Any]] = [
    {
        "id": "starter_heart",
        "title": "红心",
        "author": "user",
        "size": 16,
        "palette": {"B": "#3a2626", "R": "#ef5350", "P": "#ff8a80", "W": "#fff5f5"},
        "grid": [
            "................",
            "................",
            "...BBB....BBB...",
            "..BRRRB..BRRRB..",
            ".BRPPPRBBRRRRRB.",
            ".BRPPRRRRRRRRRB.",
            ".BRPRRRRRRRRRRB.",
            ".BRRRRRRRRRRRRB.",
            "..BRRRRRRRRRRB..",
            "...BRRRRRRRRB...",
            "....BRRRRRRB....",
            ".....BRRRRB.....",
            "......BRRB......",
            ".......BB.......",
            "................",
            "................",
        ],
    },
    {
        "id": "starter_coffee",
        "title": "热美式",
        "author": "aion",
        "size": 16,
        "palette": {
            "B": "#3b2c25",
            "C": "#fff8f0",
            "S": "#e8dccf",
            "K": "#6f4428",
            "L": "#a66c44",
            "W": "#d9cfc4",
        },
        "grid": [
            "......W....W....",
            ".....W....W.....",
            "......W....W....",
            "................",
            "..BBBBBBBBBB....",
            ".BCKKKKKKKKCB...",
            ".BCKLLLLLLKCB...",
            ".BCCCCCCCCCCBBB.",
            ".BCSSSSSSSSCB.CB",
            ".BCSSSSSSSSCB.CB",
            ".BCSSSSSSSSCB.CB",
            "..BCSSSSSSCB.BB.",
            "..BCSSSSSSCB....",
            "...BBBBBBBB.....",
            ".BBBBBBBBBBBB...",
            "................",
        ],
    },
    {
        "id": "starter_strawberry",
        "title": "小草莓",
        "author": "user",
        "size": 16,
        "palette": {
            "B": "#3c2824",
            "G": "#4caf50",
            "L": "#81c784",
            "R": "#ef476f",
            "H": "#ff8fa3",
            "Y": "#ffe599",
        },
        "grid": [
            ".......BB.......",
            ".....BBGGBB.....",
            "....BGLLLLGB....",
            "...BGGGBBGGGB...",
            "...BRRRRRRRRB...",
            "..BRRHRYRRRRRB..",
            "..BRHRRRRRRYRB..",
            "..BRRRYRRRRRRB..",
            "...BRRRRRRYRB...",
            "...BRRYRRRRRB...",
            "....BRRRRRRB....",
            "....BRRYRRRB....",
            ".....BRRRRB.....",
            "......BRRB......",
            ".......BB.......",
            "................",
        ],
    },
    {
        "id": "starter_cat",
        "title": "小猫咪",
        "author": "connor",
        "size": 16,
        "palette": {
            "B": "#382c26",
            "O": "#f7b267",
            "C": "#fde2b8",
            "P": "#ff8fa3",
            "E": "#2a201d",
        },
        "grid": [
            "................",
            "..BB........BB..",
            ".BPOB......BOPB.",
            ".BOOBBBBBBBBOOB.",
            ".BOOOOOOOOOOOOB.",
            ".BOOOCCOOCCOOOB.",
            ".BOOECOOOOCEOOB.",
            ".BOOOCCPPCCOOOB.",
            ".BBOOOOOOOOOOBB.",
            "..BOOOCCCCOOOB..",
            "..BOCCCCCCCCOB..",
            "..BOCCCCCCCCOB..",
            "...BOOOOOOOOB...",
            "...BB.BBBB.BB...",
            "................",
            "................",
        ],
    },
    {
        "id": "starter_sun",
        "title": "小太阳",
        "author": "connor",
        "size": 16,
        "palette": {"O": "#f9844a", "Y": "#ffd166", "L": "#fff3b0", "E": "#5c3d2e"},
        "grid": [
            ".......OO.......",
            "..O....OO....O..",
            "...O..YYYY..O...",
            "....OYYYYYYO....",
            "...OYYLLYYYYO...",
            "..OYYLYYYYYYYO..",
            "OOYYYYEYYYYEYYOO",
            "OOYYYYYYYYYYYYOO",
            "..OYYYYEEYYYYO..",
            "..OYYYYYYYYYYO..",
            "...OYYYYYYYYO...",
            "....OYYYYYYO....",
            "...O..YYYY..O...",
            "..O....OO....O..",
            ".......OO.......",
            "................",
        ],
    },
    {
        "id": "starter_star",
        "title": "星星",
        "author": "aion",
        "size": 16,
        "palette": {"B": "#6b4c1e", "Y": "#ffd447", "L": "#fff6b3", "O": "#f4a261"},
        "grid": [
            ".......BB.......",
            "......BYYB......",
            "......BYYB......",
            ".....BYLLYB.....",
            ".BBBBYLLLYBBBBB.",
            "BYYYYYYYYYYYYYYB",
            ".BYYYYYYYYYYYYB.",
            "..BYYYYYYYYYYB..",
            "...BYYYYYYYYB...",
            "...BYYYOYYYYB...",
            "..BYYYO.OYYYYB..",
            "..BYYB...BYYYB..",
            ".BYYB.....BYYB..",
            ".BBB.......BBB..",
            "................",
            "................",
        ],
    },
    {
        "id": "starter_plant",
        "title": "小花盆",
        "author": "connor",
        "size": 16,
        "palette": {
            "B": "#382c26",
            "G": "#4caf50",
            "L": "#8ce08a",
            "T": "#d97b52",
            "D": "#b55d38",
            "P": "#ff8fa3",
        },
        "grid": [
            "......BPPB......",
            ".....BPPPPB.....",
            "......BPPB......",
            "...BB..BB..BB...",
            "..BGGB.BG.BGGB..",
            "..BGLGBBGBGLGB..",
            "...BGGBGGBGGB...",
            ".....BBBBBB.....",
            "...BTTTTTTTTB...",
            "...BTTTTTTTTB...",
            "....BDDDDDDB....",
            "....BTTTTTTB....",
            "....BTTTTTTB....",
            ".....BTTTTB.....",
            ".....BBBBBB.....",
            "................",
        ],
    },
    {
        "id": "starter_moon",
        "title": "弯月亮",
        "author": "aion",
        "size": 16,
        "palette": {"B": "#383558", "Y": "#ffe27a", "L": "#fff7cc", "S": "#9db4ff"},
        "grid": [
            "......BBBB......",
            "....BBYYYYB.....",
            "...BYYLLYYB.....",
            "..BYYLYYYB......",
            "..BYYYYYB.......",
            ".BYYYYYB........",
            ".BYYYYYB.....S..",
            ".BYYYYYB....SSS.",
            ".BYYYYYB.....S..",
            ".BYYYYYYB.......",
            "..BYYYYYYB......",
            "..BYYYYYYYBB....",
            "...BYYYYYYYYB...",
            "....BBYYYYYB....",
            "......BBBBBB....",
            "................",
        ],
    },
]


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _safe_float(value: Any, default: float) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    return num if math.isfinite(num) else default


def _safe_int(value: Any, default: int) -> int:
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return default


def _safe_hex_color(value: Any, default: str = "#3d312a") -> str:
    text = str(value or "").strip()
    if _HEX_COLOR_RE.fullmatch(text):
        if len(text) == 4:
            return "#" + "".join(ch * 2 for ch in text[1:]).lower()
        return text.lower()
    return default


def _hex_to_rgba(color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    hex_str = _safe_hex_color(color, "#3d312a")[1:]
    r = int(hex_str[0:2], 16)
    g = int(hex_str[2:4], 16)
    b = int(hex_str[4:6], 16)
    return (r, g, b, max(0, min(255, int(alpha))))


def normalize_author(author: Any, default: str = "user") -> str:
    val = str(author or "").strip().lower()
    return val if val in VALID_AUTHORS else default


def normalize_theme(theme: Any, default: str = DEFAULT_THEME) -> str:
    val = str(theme or "").strip()
    return val if val in BOARD_THEMES else default


def normalize_stroke_payload(
    raw: dict[str, Any] | None,
    *,
    default_brush: str = "marker",
    default_wobble: float = 0.0,
) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    raw_points = data.get("points")
    if not isinstance(raw_points, list):
        raise ValueError("笔画缺少坐标点")

    points: list[list[float]] = []
    for pt in raw_points:
        if isinstance(pt, (list, tuple)) and len(pt) >= 2:
            x = _clamp(_safe_float(pt[0], -1), 0.0, float(BOARD_WIDTH))
            y = _clamp(_safe_float(pt[1], -1), 0.0, float(BOARD_HEIGHT))
            if x >= 0 and y >= 0:
                points.append([round(x, 1), round(y, 1)])
        elif isinstance(pt, dict) and "x" in pt and "y" in pt:
            x = _clamp(_safe_float(pt.get("x"), -1), 0.0, float(BOARD_WIDTH))
            y = _clamp(_safe_float(pt.get("y"), -1), 0.0, float(BOARD_HEIGHT))
            if x >= 0 and y >= 0:
                points.append([round(x, 1), round(y, 1)])
        if len(points) >= 600:
            break

    if len(points) < 2:
        raise ValueError("笔画至少需要两个坐标点")

    brush = str(data.get("brush") or default_brush).strip().lower()
    if brush not in VALID_BRUSHES:
        brush = default_brush if default_brush in VALID_BRUSHES else "marker"

    wobble_default = default_wobble
    if brush == "wobbly" and wobble_default <= 0:
        wobble_default = 1.2
    wobble = 0.0 if brush == "eraser" else round(_clamp(_safe_float(data.get("wobble"), wobble_default), 0.0, 2.5), 2)

    max_width = 48.0 if brush == "eraser" else 28.0
    width = _clamp(_safe_float(data.get("width"), 22.0 if brush == "eraser" else 6.0), 2.0, max_width)
    color = _safe_hex_color(data.get("color"), "#3d312a")
    closed = False if brush == "eraser" else bool(data.get("closed", False))
    fill_raw = "" if brush == "eraser" else str(data.get("fill") or "").strip()
    fill = _safe_hex_color(fill_raw, "") if _HEX_COLOR_RE.fullmatch(fill_raw) else ""
    seed = _safe_int(data.get("seed"), random.randint(1, 999999))
    if seed <= 0:
        seed = abs(seed) + 1

    return {
        "points": points,
        "color": color,
        "width": round(width, 1),
        "brush": brush,
        "wobble": wobble,
        "seed": seed,
        "closed": closed,
        "fill": fill,
    }


def normalize_pixel_magnet_payload(raw: dict[str, Any] | None) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    raw_grid = data.get("grid")
    if not isinstance(raw_grid, list) or not raw_grid:
        raise ValueError("像素磁贴缺少网格数据")

    rows: list[str] = []
    max_row_len = 0
    for row in raw_grid[:16]:
        if isinstance(row, list):
            row_str = "".join(str(ch or ".")[:1] for ch in row)
        else:
            row_str = str(row or "")
        row_str = row_str.rstrip("\r\n")[:16]
        rows.append(row_str)
        max_row_len = max(max_row_len, len(row_str))

    requested_size = _safe_int(data.get("size"), max(len(rows), max_row_len, 16))
    size = int(_clamp(float(requested_size), 8.0, 16.0))
    if max(len(rows), max_row_len) > size:
        size = min(16, max(len(rows), max_row_len))

    normalized_grid: list[str] = []
    for idx in range(size):
        row = rows[idx] if idx < len(rows) else ""
        cleaned = "".join("." if ch in (" ", "\t", ".", "_") else ch for ch in row[:size])
        if len(cleaned) < size:
            cleaned += "." * (size - len(cleaned))
        normalized_grid.append(cleaned)

    raw_palette = data.get("palette") if isinstance(data.get("palette"), dict) else {}
    palette: dict[str, str] = {}
    for k, v in raw_palette.items():
        key = str(k or "").strip()[:1]
        if not key or key == ".":
            continue
        palette[key] = _safe_hex_color(v, "#ff6b6b")

    # Auto-assign colors for any symbol used in the grid but omitted from palette.
    fallback_idx = 0
    has_visible_pixel = False
    for row in normalized_grid:
        for ch in row:
            if ch == ".":
                continue
            has_visible_pixel = True
            if ch not in palette:
                palette[ch] = _FALLBACK_PIXEL_COLORS[fallback_idx % len(_FALLBACK_PIXEL_COLORS)]
                fallback_idx += 1

    if not has_visible_pixel:
        raise ValueError("像素磁贴不能是全空的")

    magnet_style = str(data.get("magnet_style") or "fridge").strip().lower()
    if magnet_style not in VALID_MAGNET_STYLES:
        magnet_style = "fridge"

    title = " ".join(str(data.get("title") or "像素磁贴").split())[:24] or "像素磁贴"
    return {
        "title": title,
        "size": size,
        "palette": palette,
        "grid": normalized_grid,
        "x": round(_clamp(_safe_float(data.get("x"), BOARD_WIDTH / 2), 48.0, float(BOARD_WIDTH - 48)), 1),
        "y": round(_clamp(_safe_float(data.get("y"), BOARD_HEIGHT / 2), 48.0, float(BOARD_HEIGHT - 48)), 1),
        "scale": _safe_int(_clamp(_safe_float(data.get("scale"), 6.0), 4.0, 12.0), 6),
        "rotation": round(_clamp(_safe_float(data.get("rotation"), 0.0), -25.0, 25.0), 1),
        "magnet_style": magnet_style,
    }


def normalize_note_payload(raw: dict[str, Any] | None, *, author: str = "user") -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    text = str(data.get("text") or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise ValueError("便签内容不能为空")
    text = text[:160]

    style = str(data.get("style") or "sticky").strip().lower()
    if style not in VALID_NOTE_STYLES:
        style = "sticky"

    font_style = normalize_author(data.get("font_style"), default=normalize_author(author))
    default_papers = {
        "user": "#fff3b8",
        "aion": "#e7effd",
        "connor": "#fde6d8",
    }
    default_inks = {
        "user": "#3d312a",
        "aion": "#24324a",
        "connor": "#4c3024",
    }
    paper_color = _safe_hex_color(data.get("paper_color"), default_papers.get(font_style, "#fff3b8"))
    ink_color = _safe_hex_color(data.get("ink_color"), default_inks.get(font_style, "#3d312a"))

    return {
        "text": text,
        "x": round(_clamp(_safe_float(data.get("x"), BOARD_WIDTH / 2), 70.0, float(BOARD_WIDTH - 70)), 1),
        "y": round(_clamp(_safe_float(data.get("y"), BOARD_HEIGHT / 2), 60.0, float(BOARD_HEIGHT - 60)), 1),
        "rotation": round(_clamp(_safe_float(data.get("rotation"), 0.0), -18.0, 18.0), 1),
        "style": style,
        "paper_color": paper_color,
        "ink_color": ink_color,
        "font_style": font_style,
        "font_size": _safe_int(_clamp(_safe_float(data.get("font_size"), 18.0), 14.0, 28.0), 18),
        "max_width": _safe_int(_clamp(_safe_float(data.get("max_width"), 165.0), 100.0, 240.0), 165),
    }


def normalize_item_payload(kind: str, raw: dict[str, Any] | None, *, author: str = "user") -> dict[str, Any]:
    if kind == "stroke":
        return normalize_stroke_payload(raw)
    if kind == "pixel_magnet":
        return normalize_pixel_magnet_payload(raw)
    if kind == "note":
        return normalize_note_payload(raw, author=author)
    raise ValueError(f"不支持的元素类型: {kind}")


def _mulberry32(seed: int):
    state = (int(seed) & 0xFFFFFFFF) or 1

    def _next() -> float:
        nonlocal state
        state = (state + 0x6D2B79F5) & 0xFFFFFFFF
        t = state
        t = ((t ^ (t >> 15)) * (t | 1)) & 0xFFFFFFFF
        t ^= (t + ((t ^ (t >> 7)) * (t | 61))) & 0xFFFFFFFF
        return ((t ^ (t >> 14)) & 0xFFFFFFFF) / 4294967296.0

    return _next


@lru_cache(maxsize=16)
def _load_cjk_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in _FONT_CANDIDATES:
        if os.path.exists(candidate):
            try:
                return ImageFont.truetype(candidate, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _wobbly_polyline(
    points: list[list[float]],
    wobble: float,
    seed: int,
    *,
    closed: bool = False,
) -> list[tuple[float, float]]:
    if len(points) < 2:
        return [(float(p[0]), float(p[1])) for p in points]
    pts = [list(p) for p in points]
    if closed and (pts[0][0] != pts[-1][0] or pts[0][1] != pts[-1][1]):
        pts.append(pts[0])
    if wobble <= 0.01:
        return [(float(p[0]), float(p[1])) for p in pts]

    rng = _mulberry32(seed)
    out: list[tuple[float, float]] = []
    amp = min(6.0, wobble * 2.2)
    for i in range(len(pts) - 1):
        x0, y0 = pts[i]
        x1, y1 = pts[i + 1]
        dist = math.hypot(x1 - x0, y1 - y0)
        steps = max(1, min(14, int(dist / 22.0) + 1))
        for s in range(steps):
            t = s / steps
            px = x0 + (x1 - x0) * t
            py = y0 + (y1 - y0) * t
            if not (i == 0 and s == 0):
                px += (rng() - 0.5) * 2.0 * amp
                py += (rng() - 0.5) * 2.0 * amp
            out.append((px, py))
    out.append((float(pts[-1][0]), float(pts[-1][1])))
    return out


def _draw_board_background(img: Image.Image, theme_key: str) -> None:
    theme = BOARD_THEMES.get(theme_key, BOARD_THEMES[DEFAULT_THEME])
    draw = ImageDraw.Draw(img, "RGBA")
    bg_rgba = _hex_to_rgba(theme["bg"], 255)
    draw.rectangle((0, 0, BOARD_WIDTH, BOARD_HEIGHT), fill=bg_rgba)

    if theme_key == "linen-note":
        grid_color = _hex_to_rgba(theme["accent"], 150)
        for x in range(36, BOARD_WIDTH, 36):
            draw.line((x, 0, x, BOARD_HEIGHT), fill=grid_color, width=1)
        for y in range(36, BOARD_HEIGHT, 36):
            draw.line((0, y, BOARD_WIDTH, y), fill=grid_color, width=1)
    elif theme_key == "warm-cork":
        rng = _mulberry32(20261129)
        speck_dark = _hex_to_rgba("#9c7244", 42)
        speck_light = _hex_to_rgba("#f4d6ae", 38)
        for _ in range(420):
            cx = rng() * BOARD_WIDTH
            cy = rng() * BOARD_HEIGHT
            r = 1.5 + rng() * 3.0
            draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=speck_dark if rng() > 0.45 else speck_light)
    elif theme_key == "chalk-green":
        rng = _mulberry32(88421)
        dust = _hex_to_rgba("#ffffff", 10)
        for _ in range(90):
            cx = rng() * BOARD_WIDTH
            cy = rng() * BOARD_HEIGHT
            rx = 18 + rng() * 65
            ry = 10 + rng() * 40
            draw.ellipse((cx - rx, cy - ry, cx + rx, cy + ry), fill=dust)
    else:
        # Subtle fridge panel highlight
        draw.rectangle((0, 0, 18, BOARD_HEIGHT), fill=_hex_to_rgba("#ffffff", 110))
        draw.line((18, 0, 18, BOARD_HEIGHT), fill=_hex_to_rgba("#e8d9c5", 160), width=2)


def _draw_stroke(canvas: Image.Image, payload: dict[str, Any]) -> None:
    brush = payload.get("brush", "marker")
    wobble = float(payload.get("wobble", 0.0) or 0.0)
    seed = int(payload.get("seed", 1) or 1)
    width = max(2, int(round(float(payload.get("width", 6.0) or 6.0))))
    color = str(payload.get("color") or "#3d312a")
    closed = bool(payload.get("closed", False))
    fill = str(payload.get("fill") or "")

    alpha = 110 if brush == "highlighter" else (215 if brush in ("pencil", "crayon") else 248)
    stroke_rgba = _hex_to_rgba(color, alpha)

    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay, "RGBA")

    pts = _wobbly_polyline(payload.get("points") or [], wobble, seed, closed=closed)
    if closed and fill and len(pts) >= 3:
        draw.polygon(pts, fill=_hex_to_rgba(fill, 175))

    if len(pts) >= 2:
        draw.line(pts, fill=stroke_rgba, width=width, joint="curve")
        r = width / 2.0
        for px, py in (pts[0], pts[-1]):
            draw.ellipse((px - r, py - r, px + r, py + r), fill=stroke_rgba)
        if brush in ("wobbly", "crayon") and wobble > 0.2:
            pts2 = _wobbly_polyline(
                payload.get("points") or [],
                max(0.5, wobble * 0.75),
                seed + 7919,
                closed=closed,
            )
            draw.line(pts2, fill=_hex_to_rgba(color, max(70, alpha // 2)), width=max(1, width // 2), joint="curve")

    canvas.alpha_composite(overlay)


def _draw_pixel_magnet(canvas: Image.Image, payload: dict[str, Any]) -> None:
    size = int(payload.get("size", 16))
    scale = int(payload.get("scale", 6))
    grid = payload.get("grid") or []
    palette = payload.get("palette") or {}
    pad = 8
    inner_px = size * scale
    box_px = inner_px + pad * 2

    tile = Image.new("RGBA", (box_px, box_px), (0, 0, 0, 0))
    tdraw = ImageDraw.Draw(tile, "RGBA")

    # Soft sticker backing silhouette
    for r_idx, row in enumerate(grid[:size]):
        for c_idx, ch in enumerate(row[:size]):
            if ch == "." or ch not in palette:
                continue
            x0 = pad + c_idx * scale
            y0 = pad + r_idx * scale
            tdraw.rectangle((x0 - 3, y0 - 3, x0 + scale + 3, y0 + scale + 3), fill=(255, 255, 255, 235))

    # Crisp pixel blocks
    for r_idx, row in enumerate(grid[:size]):
        for c_idx, ch in enumerate(row[:size]):
            if ch == "." or ch not in palette:
                continue
            x0 = pad + c_idx * scale
            y0 = pad + r_idx * scale
            tdraw.rectangle((x0, y0, x0 + scale - 1, y0 + scale - 1), fill=_hex_to_rgba(palette[ch], 255))

    rotation = float(payload.get("rotation", 0.0) or 0.0)
    if abs(rotation) > 0.1:
        tile = tile.rotate(-rotation, resample=Image.Resampling.BICUBIC, expand=True)

    shadow = Image.new("RGBA", tile.size, (0, 0, 0, 0))
    alpha_mask = tile.getchannel("A").point(lambda a: int(a * 0.22))
    shadow.paste((42, 28, 20, 255), (0, 0), alpha_mask)

    cx = int(round(float(payload.get("x", BOARD_WIDTH / 2))))
    cy = int(round(float(payload.get("y", BOARD_HEIGHT / 2))))
    paste_x = cx - tile.width // 2
    paste_y = cy - tile.height // 2
    canvas.alpha_composite(shadow, (paste_x + 3, paste_y + 5))
    canvas.alpha_composite(tile, (paste_x, paste_y))


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_width: int) -> list[str]:
    lines: list[str] = []
    for paragraph in text.split("\n"):
        if not paragraph:
            lines.append("")
            continue
        current = ""
        for ch in paragraph:
            candidate = current + ch
            bbox = draw.textbbox((0, 0), candidate, font=font)
            if (bbox[2] - bbox[0]) > max_width and current:
                lines.append(current)
                current = ch
            else:
                current = candidate
        if current:
            lines.append(current)
    return lines or [""]


def _draw_note(canvas: Image.Image, payload: dict[str, Any]) -> None:
    text = str(payload.get("text") or "").strip()
    if not text:
        return
    style = payload.get("style", "sticky")
    font_size = min(22, int(payload.get("font_size", 18) or 18))
    max_width = min(185, int(payload.get("max_width", 165) or 165))
    font = _load_cjk_font(font_size)

    probe = ImageDraw.Draw(canvas, "RGBA")
    lines = _wrap_text(probe, text, font, max_width)
    line_heights: list[int] = []
    text_w = 0
    for line in lines:
        bbox = probe.textbbox((0, 0), line or " ", font=font)
        text_w = max(text_w, bbox[2] - bbox[0])
        line_heights.append(max(font_size + 4, (bbox[3] - bbox[1]) + 6))

    pad_x = 12 if style != "ink" else 8
    pad_y = 10 if style != "ink" else 6
    card_w = max(72, text_w + pad_x * 2)
    card_h = max(40, sum(line_heights) + pad_y * 2)
    extra_top = 12 if style == "sticky" else 0

    card = Image.new("RGBA", (card_w + 16, card_h + extra_top + 16), (0, 0, 0, 0))
    cdraw = ImageDraw.Draw(card, "RGBA")
    bx, by = 8, extra_top + 4

    if style == "sticky":
        cdraw.rounded_rectangle((bx + 2, by + 4, bx + card_w + 2, by + card_h + 4), radius=8, fill=(45, 30, 20, 36))
        cdraw.rounded_rectangle(
            (bx, by, bx + card_w, by + card_h),
            radius=8,
            fill=_hex_to_rgba(payload.get("paper_color", "#fff3b8"), 248),
            outline=(160, 136, 108, 120),
            width=1,
        )
        tape_w = min(52, max(30, card_w // 3))
        tx = bx + (card_w - tape_w) // 2
        cdraw.rectangle((tx, by - 7, tx + tape_w, by + 6), fill=(246, 224, 186, 195))
    elif style == "tape":
        cdraw.rounded_rectangle((bx + 2, by + 3, bx + card_w + 2, by + card_h + 3), radius=5, fill=(45, 30, 20, 28))
        cdraw.rounded_rectangle(
            (bx, by, bx + card_w, by + card_h),
            radius=5,
            fill=_hex_to_rgba(payload.get("paper_color", "#f7e6cf"), 225),
            outline=(180, 156, 126, 110),
            width=1,
        )

    ink_rgba = _hex_to_rgba(payload.get("ink_color", "#3d312a"), 255)
    y_cursor = by + pad_y
    for idx, line in enumerate(lines):
        cdraw.text((bx + pad_x, y_cursor), line, font=font, fill=ink_rgba)
        y_cursor += line_heights[idx]

    rotation = float(payload.get("rotation", 0.0) or 0.0)
    if abs(rotation) > 0.1:
        card = card.rotate(-rotation, resample=Image.Resampling.BICUBIC, expand=True)

    cx = int(round(float(payload.get("x", BOARD_WIDTH / 2))))
    cy = int(round(float(payload.get("y", BOARD_HEIGHT / 2))))
    canvas.alpha_composite(card, (cx - card.width // 2, cy - card.height // 2))


def _erase_stroke_layer(stroke_layer: Image.Image, payload: dict[str, Any]) -> None:
    pts = [(float(p[0]), float(p[1])) for p in (payload.get("points") or [])]
    if len(pts) < 2:
        return
    width = max(2, int(round(float(payload.get("width", 22.0) or 22.0))))
    erase_mask = Image.new("L", stroke_layer.size, 0)
    mdraw = ImageDraw.Draw(erase_mask)
    mdraw.line(pts, fill=255, width=width, joint="curve")
    r = width / 2.0
    for px, py in (pts[0], pts[-1]):
        mdraw.ellipse((px - r, py - r, px + r, py + r), fill=255)
    alpha = ImageChops.subtract(stroke_layer.getchannel("A"), erase_mask)
    stroke_layer.putalpha(alpha)


def render_board_snapshot_png(board: dict[str, Any], items: list[dict[str, Any]]) -> bytes:
    """Render a full-resolution PNG snapshot of a doodle board."""
    img = Image.new("RGBA", (BOARD_WIDTH, BOARD_HEIGHT), (253, 247, 238, 255))
    _draw_board_background(img, str(board.get("theme") or DEFAULT_THEME))

    stroke_layer = Image.new("RGBA", (BOARD_WIDTH, BOARD_HEIGHT), (0, 0, 0, 0))
    for item in items:
        if item.get("kind") != "stroke":
            continue
        payload = item.get("payload") or {}
        if payload.get("brush") == "eraser":
            _erase_stroke_layer(stroke_layer, payload)
        else:
            _draw_stroke(stroke_layer, payload)
    img.alpha_composite(stroke_layer)

    for item in items:
        kind = item.get("kind")
        payload = item.get("payload") or {}
        if kind == "pixel_magnet":
            _draw_pixel_magnet(img, payload)
        elif kind == "note":
            _draw_note(img, payload)

    out = io.BytesIO()
    img.convert("RGB").save(out, format="PNG", optimize=True)
    return out.getvalue()


def overlay_reference_grid_jpeg(image_bytes: bytes) -> bytes:
    """Overlay a subtle 100px coordinate reference grid for vision models."""
    with Image.open(io.BytesIO(image_bytes)) as src:
        img = ImageOps.exif_transpose(src).convert("RGBA")
        if img.size != (BOARD_WIDTH, BOARD_HEIGHT):
            img = img.resize((BOARD_WIDTH, BOARD_HEIGHT), Image.Resampling.LANCZOS)

    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay, "RGBA")
    line_color = (70, 95, 160, 58)
    label_bg = (255, 255, 255, 195)
    label_fg = (50, 72, 130, 230)
    font = _load_cjk_font(16)

    for x in range(100, BOARD_WIDTH, 100):
        draw.line((x, 0, x, BOARD_HEIGHT), fill=line_color, width=1)
        draw.rectangle((x - 16, 4, x + 16, 22), fill=label_bg)
        draw.text((x - 13, 5), str(x), font=font, fill=label_fg)

    for y in range(100, BOARD_HEIGHT, 100):
        draw.line((0, y, BOARD_WIDTH, y), fill=line_color, width=1)
        draw.rectangle((4, y - 9, 44, y + 10), fill=label_bg)
        draw.text((6, y - 8), str(y), font=font, fill=label_fg)

    img.alpha_composite(overlay)
    out = io.BytesIO()
    img.convert("RGB").save(out, format="JPEG", quality=86)
    return out.getvalue()


def validate_snapshot_image_bytes(raw_bytes: bytes) -> bytes:
    """Verify uploaded snapshot bytes and normalize to PNG."""
    if not raw_bytes or len(raw_bytes) > 15 * 1024 * 1024:
        raise ValueError("画布快照大小无效")
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            if img.format not in ("PNG", "JPEG", "WEBP"):
                raise ValueError("不支持的快照格式")
            img.load()
            normalized = ImageOps.exif_transpose(img)
            if normalized.size != (BOARD_WIDTH, BOARD_HEIGHT):
                normalized = normalized.resize((BOARD_WIDTH, BOARD_HEIGHT), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            normalized.convert("RGB").save(out, format="PNG", optimize=True)
            return out.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("无法读取画布快照") from exc


class DoodleBoardStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.snapshots_dir = self.root / "snapshots"
        self.root.mkdir(parents=True, exist_ok=True)
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / "doodle_board.sqlite3"
        self._init_schema()

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.db_path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def _init_schema(self) -> None:
        with self._connect() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS boards (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    theme TEXT NOT NULL DEFAULT 'cream-fridge',
                    width INTEGER NOT NULL DEFAULT 900,
                    height INTEGER NOT NULL DEFAULT 1200,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_by TEXT NOT NULL DEFAULT 'user',
                    archived_by TEXT NOT NULL DEFAULT '',
                    archived_note TEXT NOT NULL DEFAULT '',
                    snapshot_filename TEXT NOT NULL DEFAULT '',
                    revision INTEGER NOT NULL DEFAULT 1,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    archived_at REAL
                );
                CREATE INDEX IF NOT EXISTS idx_boards_status_time
                    ON boards(status, archived_at DESC, updated_at DESC);

                CREATE TABLE IF NOT EXISTS board_items (
                    id TEXT PRIMARY KEY,
                    board_id TEXT NOT NULL REFERENCES boards(id) ON DELETE CASCADE,
                    kind TEXT NOT NULL,
                    author TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    z_index INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_board_items_board_z
                    ON board_items(board_id, z_index ASC, created_at ASC);

                CREATE TABLE IF NOT EXISTS pixel_magnet_library (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    author TEXT NOT NULL,
                    size INTEGER NOT NULL DEFAULT 16,
                    palette TEXT NOT NULL,
                    grid TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_magnets_created
                    ON pixel_magnet_library(created_at DESC);

                CREATE TABLE IF NOT EXISTS board_activity (
                    id TEXT PRIMARY KEY,
                    board_id TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    comment TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_board_activity_board_time
                    ON board_activity(board_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS board_redo_items (
                    redo_id TEXT PRIMARY KEY,
                    board_id TEXT NOT NULL REFERENCES boards(id) ON DELETE CASCADE,
                    item_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    author TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    z_index INTEGER NOT NULL DEFAULT 0,
                    original_created_at REAL NOT NULL,
                    removed_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_board_redo_board_time
                    ON board_redo_items(board_id, removed_at DESC);
                """
            )
            count = db.execute("SELECT COUNT(*) FROM pixel_magnet_library").fetchone()[0]
            if count == 0:
                now = time.time()
                for idx, preset in enumerate(STARTER_MAGNETS):
                    db.execute(
                        """
                        INSERT OR IGNORE INTO pixel_magnet_library
                        (id, title, author, size, palette, grid, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            preset["id"],
                            preset["title"],
                            preset["author"],
                            preset["size"],
                            json.dumps(preset["palette"], ensure_ascii=False),
                            json.dumps(preset["grid"], ensure_ascii=False),
                            now - (len(STARTER_MAGNETS) - idx),
                        ),
                    )

    @staticmethod
    def _row_to_board(row: sqlite3.Row) -> dict[str, Any]:
        board = dict(row)
        filename = str(board.get("snapshot_filename") or "").strip()
        board["snapshot_url"] = f"/api/doodle-board/snapshots/{filename}" if filename else ""
        return board

    @staticmethod
    def _row_to_item(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        try:
            item["payload"] = json.loads(item["payload"])
        except (TypeError, ValueError):
            item["payload"] = {}
        return item

    @staticmethod
    def _row_to_magnet(row: sqlite3.Row) -> dict[str, Any]:
        magnet = dict(row)
        try:
            magnet["palette"] = json.loads(magnet["palette"])
        except (TypeError, ValueError):
            magnet["palette"] = {}
        try:
            magnet["grid"] = json.loads(magnet["grid"])
        except (TypeError, ValueError):
            magnet["grid"] = []
        return magnet

    def _create_board_record(
        self,
        db: sqlite3.Connection,
        *,
        title: str = "",
        theme: str | None = None,
        created_by: str = "user",
    ) -> dict[str, Any]:
        now = time.time()
        board_id = f"db_{uuid.uuid4().hex[:16]}"
        clean_title = " ".join(str(title or "").split())[:40] or "小家涂鸦板"
        clean_theme = normalize_theme(theme)
        clean_author = normalize_author(created_by)
        db.execute(
            """
            INSERT INTO boards
            (id, title, theme, width, height, status, created_by, revision, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 'active', ?, 1, ?, ?)
            """,
            (board_id, clean_title, clean_theme, BOARD_WIDTH, BOARD_HEIGHT, clean_author, now, now),
        )
        row = db.execute("SELECT * FROM boards WHERE id=?", (board_id,)).fetchone()
        return self._row_to_board(row)

    def get_or_create_active_board(self) -> dict[str, Any]:
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM boards WHERE status='active' ORDER BY updated_at DESC, created_at DESC LIMIT 1"
            ).fetchone()
            if row is not None:
                return self._row_to_board(row)
            return self._create_board_record(db, title="今日冰箱门", theme=DEFAULT_THEME, created_by="user")

    def get_board_detail(self, board_id: str) -> dict[str, Any] | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM boards WHERE id=?", (board_id,)).fetchone()
            if row is None:
                return None
            items = [
                self._row_to_item(r)
                for r in db.execute(
                    "SELECT * FROM board_items WHERE board_id=? ORDER BY z_index ASC, created_at ASC, id ASC",
                    (board_id,),
                ).fetchall()
            ]
            activity = [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM board_activity WHERE board_id=? ORDER BY created_at DESC LIMIT 30",
                    (board_id,),
                ).fetchall()
            ]
            redo_count = int(
                db.execute("SELECT COUNT(*) FROM board_redo_items WHERE board_id=?", (board_id,)).fetchone()[0]
                or 0
            )
        board = self._row_to_board(row)
        board["items"] = items
        board["item_count"] = len(items)
        board["activity"] = activity
        board["redo_count"] = redo_count
        return board

    def update_board(
        self,
        board_id: str,
        *,
        title: str | None = None,
        theme: str | None = None,
    ) -> dict[str, Any]:
        with self._connect() as db:
            row = db.execute("SELECT * FROM boards WHERE id=?", (board_id,)).fetchone()
            if row is None:
                raise ValueError("画布不存在")
            next_title = row["title"] if title is None else (" ".join(str(title).split())[:40] or "小家涂鸦板")
            next_theme = row["theme"] if theme is None else normalize_theme(theme, default=row["theme"])
            now = time.time()
            db.execute(
                "UPDATE boards SET title=?, theme=?, revision=revision+1, updated_at=? WHERE id=?",
                (next_title, next_theme, now, board_id),
            )
            updated = db.execute("SELECT * FROM boards WHERE id=?", (board_id,)).fetchone()
        return self._row_to_board(updated)

    def add_item(
        self,
        board_id: str,
        kind: str,
        author: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        items = self.add_items_batch(board_id, [{"kind": kind, "author": author, "payload": payload}])
        return items[0]

    def add_items_batch(self, board_id: str, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not entries:
            return []
        normalized_rows: list[tuple[str, str, dict[str, Any]]] = []
        for entry in entries:
            kind = str(entry.get("kind") or "").strip()
            if kind not in VALID_KINDS:
                raise ValueError(f"不支持的元素类型: {kind}")
            author = normalize_author(entry.get("author"))
            payload = normalize_item_payload(kind, entry.get("payload"), author=author)
            normalized_rows.append((kind, author, payload))

        created: list[dict[str, Any]] = []
        with self._connect() as db:
            board = db.execute("SELECT * FROM boards WHERE id=?", (board_id,)).fetchone()
            if board is None:
                raise ValueError("画布不存在")
            max_z = db.execute(
                "SELECT COALESCE(MAX(z_index), 0) FROM board_items WHERE board_id=?",
                (board_id,),
            ).fetchone()[0]
            now = time.time()
            for offset, (kind, author, payload) in enumerate(normalized_rows, start=1):
                item_id = f"di_{uuid.uuid4().hex[:16]}"
                z_index = int(max_z) + offset
                ts = now + offset * 1e-4
                db.execute(
                    """
                    INSERT INTO board_items
                    (id, board_id, kind, author, payload, z_index, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (item_id, board_id, kind, author, json.dumps(payload, ensure_ascii=False), z_index, ts, ts),
                )
                created.append(
                    {
                        "id": item_id,
                        "board_id": board_id,
                        "kind": kind,
                        "author": author,
                        "payload": payload,
                        "z_index": z_index,
                        "created_at": ts,
                        "updated_at": ts,
                    }
                )
            if any(author == "user" for _, author, _ in normalized_rows):
                db.execute("DELETE FROM board_redo_items WHERE board_id=?", (board_id,))
            db.execute(
                "UPDATE boards SET revision=revision+1, updated_at=? WHERE id=?",
                (now, board_id),
            )
        return created

    def update_item(self, board_id: str, item_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM board_items WHERE id=? AND board_id=?",
                (item_id, board_id),
            ).fetchone()
            if row is None:
                raise ValueError("画布元素不存在")
            existing = self._row_to_item(row)
            merged_payload = {**(existing.get("payload") or {}), **(patch.get("payload") if isinstance(patch.get("payload"), dict) else patch)}
            normalized = normalize_item_payload(existing["kind"], merged_payload, author=existing["author"])
            z_index = existing["z_index"]
            if "z_index" in patch:
                z_index = _safe_int(patch["z_index"], z_index)
            now = time.time()
            db.execute(
                "UPDATE board_items SET payload=?, z_index=?, updated_at=? WHERE id=? AND board_id=?",
                (json.dumps(normalized, ensure_ascii=False), z_index, now, item_id, board_id),
            )
            db.execute(
                "UPDATE boards SET revision=revision+1, updated_at=? WHERE id=?",
                (now, board_id),
            )
            updated = db.execute("SELECT * FROM board_items WHERE id=?", (item_id,)).fetchone()
        return self._row_to_item(updated)

    def _push_redo_item(self, db: sqlite3.Connection, row: sqlite3.Row) -> None:
        now = time.time()
        db.execute(
            """
            INSERT INTO board_redo_items
            (redo_id, board_id, item_id, kind, author, payload, z_index, original_created_at, removed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"dr_{uuid.uuid4().hex[:16]}",
                row["board_id"],
                row["id"],
                row["kind"],
                row["author"],
                row["payload"],
                int(row["z_index"] or 0),
                float(row["created_at"] or now),
                now,
            ),
        )
        stale_ids = [
            r[0]
            for r in db.execute(
                "SELECT redo_id FROM board_redo_items WHERE board_id=? ORDER BY removed_at DESC LIMIT -1 OFFSET 40",
                (row["board_id"],),
            ).fetchall()
        ]
        if stale_ids:
            db.execute(
                f"DELETE FROM board_redo_items WHERE redo_id IN ({','.join('?' for _ in stale_ids)})",
                tuple(stale_ids),
            )

    def delete_item(self, board_id: str, item_id: str) -> bool:
        with self._connect() as db:
            row = db.execute("SELECT * FROM board_items WHERE id=? AND board_id=?", (item_id, board_id)).fetchone()
            if row is None:
                return False
            self._push_redo_item(db, row)
            db.execute("DELETE FROM board_items WHERE id=? AND board_id=?", (item_id, board_id))
            db.execute(
                "UPDATE boards SET revision=revision+1, updated_at=? WHERE id=?",
                (time.time(), board_id),
            )
            return True

    def undo_last_item(self, board_id: str, *, author: str | None = None) -> dict[str, Any] | None:
        with self._connect() as db:
            if author:
                row = db.execute(
                    "SELECT * FROM board_items WHERE board_id=? AND author=? ORDER BY z_index DESC, created_at DESC LIMIT 1",
                    (board_id, normalize_author(author)),
                ).fetchone()
            else:
                row = db.execute(
                    "SELECT * FROM board_items WHERE board_id=? ORDER BY z_index DESC, created_at DESC LIMIT 1",
                    (board_id,),
                ).fetchone()
            if row is None:
                return None
            item = self._row_to_item(row)
            self._push_redo_item(db, row)
            db.execute("DELETE FROM board_items WHERE id=?", (item["id"],))
            db.execute(
                "UPDATE boards SET revision=revision+1, updated_at=? WHERE id=?",
                (time.time(), board_id),
            )
            return item

    def redo_last_item(self, board_id: str) -> dict[str, Any] | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM board_redo_items WHERE board_id=? ORDER BY removed_at DESC LIMIT 1",
                (board_id,),
            ).fetchone()
            if row is None:
                return None
            now = time.time()
            db.execute(
                """
                INSERT OR REPLACE INTO board_items
                (id, board_id, kind, author, payload, z_index, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["item_id"],
                    row["board_id"],
                    row["kind"],
                    row["author"],
                    row["payload"],
                    int(row["z_index"] or 0),
                    float(row["original_created_at"] or now),
                    now,
                ),
            )
            db.execute("DELETE FROM board_redo_items WHERE redo_id=?", (row["redo_id"],))
            db.execute(
                "UPDATE boards SET revision=revision+1, updated_at=? WHERE id=?",
                (now, board_id),
            )
            restored = db.execute("SELECT * FROM board_items WHERE id=?", (row["item_id"],)).fetchone()
        return self._row_to_item(restored) if restored else None

    def clear_board(self, board_id: str) -> int:
        with self._connect() as db:
            board = db.execute("SELECT id FROM boards WHERE id=?", (board_id,)).fetchone()
            if board is None:
                raise ValueError("画布不存在")
            cur = db.execute("DELETE FROM board_items WHERE board_id=?", (board_id,))
            db.execute("DELETE FROM board_redo_items WHERE board_id=?", (board_id,))
            db.execute(
                "UPDATE boards SET revision=revision+1, updated_at=? WHERE id=?",
                (time.time(), board_id),
            )
            return cur.rowcount

    def _write_snapshot_file(self, board_id: str, png_bytes: bytes) -> str:
        filename = f"{board_id}_{uuid.uuid4().hex[:8]}.png"
        target = self.snapshots_dir / filename
        tmp = self.snapshots_dir / f".{filename}.tmp"
        tmp.write_bytes(png_bytes)
        os.replace(tmp, target)
        return filename

    def _delete_snapshot_file(self, filename: str) -> None:
        name = Path(str(filename or "")).name
        if not name:
            return
        path = self.snapshots_dir / name
        if path.is_file():
            try:
                path.unlink()
            except OSError:
                pass

    def refresh_board_snapshot(self, board_id: str, *, snapshot_bytes: bytes | None = None) -> str:
        detail = self.get_board_detail(board_id)
        if detail is None:
            raise ValueError("画布不存在")
        png_bytes = (
            validate_snapshot_image_bytes(snapshot_bytes)
            if snapshot_bytes
            else render_board_snapshot_png(detail, detail["items"])
        )
        old_filename = str(detail.get("snapshot_filename") or "")
        new_filename = self._write_snapshot_file(board_id, png_bytes)
        with self._connect() as db:
            db.execute(
                "UPDATE boards SET snapshot_filename=? WHERE id=?",
                (new_filename, board_id),
            )
        if old_filename and old_filename != new_filename:
            self._delete_snapshot_file(old_filename)
        return new_filename

    def archive_and_create_board(
        self,
        board_id: str,
        *,
        actor: str = "user",
        archive_title: str | None = None,
        archive_note: str = "",
        new_title: str = "",
        new_theme: str | None = None,
        snapshot_bytes: bytes | None = None,
    ) -> dict[str, Any]:
        clean_actor = normalize_author(actor)
        detail = self.get_board_detail(board_id)
        if detail is None:
            raise ValueError("画布不存在")

        # Avoid cluttering the Memory Wall with an empty canvas when AI asks for a new canvas.
        if detail["item_count"] == 0 and clean_actor in ("aion", "connor"):
            updated = self.update_board(
                board_id,
                title=new_title or detail["title"],
                theme=new_theme or detail["theme"],
            )
            return {"archived_board": None, "active_board": self.get_board_detail(updated["id"])}

        if snapshot_bytes:
            png_bytes = validate_snapshot_image_bytes(snapshot_bytes)
        else:
            png_bytes = render_board_snapshot_png(detail, detail["items"])

        filename = self._write_snapshot_file(board_id, png_bytes)
        old_filename = str(detail.get("snapshot_filename") or "")
        now = time.time()
        final_archive_title = (
            " ".join(str(archive_title).split())[:40]
            if archive_title is not None and str(archive_title).strip()
            else detail["title"]
        )
        clean_note = " ".join(str(archive_note or "").split())[:160]

        with self._connect() as db:
            db.execute(
                """
                UPDATE boards
                SET title=?, status='archived', archived_by=?, archived_note=?,
                    snapshot_filename=?, archived_at=?, updated_at=?
                WHERE id=?
                """,
                (final_archive_title, clean_actor, clean_note, filename, now, now, board_id),
            )
            created = self._create_board_record(
                db,
                title=new_title or "新涂鸦板",
                theme=new_theme or detail["theme"],
                created_by=clean_actor,
            )

        if old_filename and old_filename != filename:
            self._delete_snapshot_file(old_filename)

        return {
            "archived_board": self.get_board_detail(board_id),
            "active_board": self.get_board_detail(created["id"]),
        }

    def list_archived_boards(self, *, limit: int = 60, offset: int = 0) -> dict[str, Any]:
        lim = max(1, min(100, int(limit)))
        off = max(0, int(offset))
        with self._connect() as db:
            total = db.execute("SELECT COUNT(*) FROM boards WHERE status='archived'").fetchone()[0]
            rows = db.execute(
                """
                SELECT b.*, (SELECT COUNT(*) FROM board_items i WHERE i.board_id = b.id) AS item_count
                FROM boards b
                WHERE b.status='archived'
                ORDER BY b.archived_at DESC, b.updated_at DESC
                LIMIT ? OFFSET ?
                """,
                (lim, off),
            ).fetchall()
        boards = []
        for row in rows:
            item = self._row_to_board(row)
            item["item_count"] = int(row["item_count"] or 0)
            boards.append(item)
        return {"boards": boards, "total": int(total)}

    def restore_archived_board(self, board_id: str, *, actor: str = "user") -> dict[str, Any]:
        target = self.get_board_detail(board_id)
        if target is None or target.get("status") != "archived":
            raise ValueError("纪念墙记录不存在")

        current = self.get_or_create_active_board()
        if current["id"] != board_id:
            current_detail = self.get_board_detail(current["id"])
            if current_detail and current_detail["item_count"] > 0:
                png_bytes = render_board_snapshot_png(current_detail, current_detail["items"])
                filename = self._write_snapshot_file(current["id"], png_bytes)
                now = time.time()
                with self._connect() as db:
                    db.execute(
                        """
                        UPDATE boards
                        SET status='archived', archived_by=?, snapshot_filename=?, archived_at=?, updated_at=?
                        WHERE id=?
                        """,
                        (normalize_author(actor), filename, now, now, current["id"]),
                    )
            else:
                with self._connect() as db:
                    db.execute("DELETE FROM boards WHERE id=?", (current["id"],))

        with self._connect() as db:
            db.execute(
                "UPDATE boards SET status='active', archived_at=NULL, updated_at=?, revision=revision+1 WHERE id=?",
                (time.time(), board_id),
            )
        return self.get_board_detail(board_id)  # type: ignore[return-value]

    def delete_archived_board(self, board_id: str) -> bool:
        with self._connect() as db:
            row = db.execute(
                "SELECT snapshot_filename, status FROM boards WHERE id=?",
                (board_id,),
            ).fetchone()
            if row is None or row["status"] != "archived":
                return False
            filename = str(row["snapshot_filename"] or "")
            db.execute("DELETE FROM board_activity WHERE board_id=?", (board_id,))
            db.execute("DELETE FROM boards WHERE id=?", (board_id,))
        self._delete_snapshot_file(filename)
        return True

    def list_magnets(self) -> list[dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM pixel_magnet_library ORDER BY created_at DESC, id ASC"
            ).fetchall()
        return [self._row_to_magnet(r) for r in rows]

    def save_magnet(
        self,
        *,
        title: str,
        author: str,
        size: int,
        palette: dict[str, str],
        grid: list[str],
    ) -> dict[str, Any]:
        normalized = normalize_pixel_magnet_payload(
            {"title": title, "size": size, "palette": palette, "grid": grid}
        )
        clean_author = normalize_author(author)
        magnet_id = f"pm_{uuid.uuid4().hex[:14]}"
        now = time.time()
        with self._connect() as db:
            # Avoid duplicating an identical magnet grid by the same title
            existing_rows = db.execute(
                "SELECT * FROM pixel_magnet_library WHERE title=? ORDER BY created_at DESC LIMIT 5",
                (normalized["title"],),
            ).fetchall()
            grid_json = json.dumps(normalized["grid"], ensure_ascii=False)
            palette_json = json.dumps(normalized["palette"], ensure_ascii=False)
            for row in existing_rows:
                if row["grid"] == grid_json and row["palette"] == palette_json:
                    return self._row_to_magnet(row)

            db.execute(
                """
                INSERT INTO pixel_magnet_library
                (id, title, author, size, palette, grid, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    magnet_id,
                    normalized["title"],
                    clean_author,
                    normalized["size"],
                    palette_json,
                    grid_json,
                    now,
                ),
            )
            saved = db.execute("SELECT * FROM pixel_magnet_library WHERE id=?", (magnet_id,)).fetchone()
        return self._row_to_magnet(saved)

    def delete_magnet(self, magnet_id: str) -> bool:
        with self._connect() as db:
            cur = db.execute("DELETE FROM pixel_magnet_library WHERE id=?", (magnet_id,))
            return cur.rowcount > 0

    def add_activity(self, board_id: str, actor: str, summary: str, comment: str = "") -> dict[str, Any]:
        act_id = f"da_{uuid.uuid4().hex[:14]}"
        now = time.time()
        clean_actor = normalize_author(actor)
        clean_summary = " ".join(str(summary or "").split())[:140]
        clean_comment = " ".join(str(comment or "").split())[:240]
        with self._connect() as db:
            db.execute(
                """
                INSERT INTO board_activity (id, board_id, actor, summary, comment, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (act_id, board_id, clean_actor, clean_summary, clean_comment, now),
            )
        return {
            "id": act_id,
            "board_id": board_id,
            "actor": clean_actor,
            "summary": clean_summary,
            "comment": clean_comment,
            "created_at": now,
        }

    def list_activity(self, board_id: str, limit: int = 30) -> list[dict[str, Any]]:
        lim = max(1, min(100, int(limit)))
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM board_activity WHERE board_id=? ORDER BY created_at DESC LIMIT ?",
                (board_id, lim),
            ).fetchall()
        return [dict(r) for r in rows]

    def snapshot_path(self, filename: str) -> Path | None:
        clean_name = Path(str(filename or "")).name
        if not clean_name or clean_name != filename or not re.fullmatch(r"[a-zA-Z0-9_.-]+\.png", clean_name):
            return None
        path = (self.snapshots_dir / clean_name).resolve()
        if path.parent != self.snapshots_dir.resolve() or not path.is_file():
            return None
        return path


def _default_store_dir() -> Path:
    if _is_test_process():
        from config import DB_PATH

        return DB_PATH.parent / "doodle_board"
    return DATA_DIR / "doodle_board"


doodle_board_store = DoodleBoardStore(_default_store_dir())
