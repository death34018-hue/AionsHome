"""Freehand AI doodle generator and stroke compiler for Windows desktop overlay."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import random
import re
from typing import Any, Awaitable, Callable

from model_json import extract_json_object


log = logging.getLogger("desktop_doodle_ai")

CHROMA_KEY = "#010203"
ACTOR_COLORS: dict[str, str] = {
    "user": "#f2849e",
    "aion": "#4CE09B",
    "connor": "#62B0FF",
}
MAX_STROKES = 28
MAX_POINTS_PER_STROKE = 64

_HEX_COLOR_RE = re.compile(r"^#(?:([0-9a-fA-F]{3})|([0-9a-fA-F]{6}))$")


def _normalize_hex(raw: Any) -> str | None:
    text = str(raw or "").strip()
    match = _HEX_COLOR_RE.match(text)
    if not match:
        return None
    short, full = match.groups()
    if short:
        return "#" + "".join(ch * 2 for ch in short).upper()
    return "#" + full.upper()


def sanitize_doodle_color(raw: Any, default_color: str = "#4CE09B") -> str:
    """Return a bright, chroma-key-safe #RRGGBB color visible over dark outlines."""
    fallback = _normalize_hex(default_color) or "#4CE09B"
    if fallback == CHROMA_KEY:
        fallback = "#4CE09B"

    color = _normalize_hex(raw) or fallback
    if color == CHROMA_KEY:
        color = fallback

    r = int(color[1:3], 16)
    g = int(color[3:5], 16)
    b = int(color[5:7], 16)
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    if lum >= 75.0:
        return color

    if max(r, g, b) - min(r, g, b) < 20:
        return "#E2E8F0"

    if lum > 0.0:
        scale = 125.0 / lum
        sr = min(255.0, r * scale)
        sg = min(255.0, g * scale)
        sb = min(255.0, b * scale)
        slum = 0.299 * sr + 0.587 * sg + 0.114 * sb
        if slum >= 120.0:
            return f"#{int(round(sr)):02X}{int(round(sg)):02X}{int(round(sb)):02X}"
        r, g, b, lum = sr, sg, sb, slum

    t = (125.0 - lum) / max(1.0, 255.0 - lum)
    nr = min(255, max(0, int(round(r + (255.0 - r) * t))))
    ng = min(255, max(0, int(round(g + (255.0 - g) * t))))
    nb = min(255, max(0, int(round(b + (255.0 - b) * t))))
    return f"#{nr:02X}{ng:02X}{nb:02X}"


def _to_float(val: Any) -> float | None:
    if isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    return num


def _clamp_int(val: Any, low: int, high: int, default: int) -> int:
    num = _to_float(val)
    if num is None:
        return default
    return max(low, min(high, int(round(num))))


def _detect_unit_space(raw_strokes: list[Any]) -> bool:
    seen = False
    for item in raw_strokes[:MAX_STROKES]:
        if isinstance(item, dict):
            stype = str(item.get("type") or "").strip().lower()
            if stype in ("ellipse", "circle", "arc"):
                for key in ("cx", "cy", "rx", "ry", "r"):
                    num = _to_float(item.get(key))
                    if num is not None:
                        seen = True
                        if num < -0.2 or num > 1.2:
                            return False
            elif stype == "dot":
                for key in ("x", "y"):
                    num = _to_float(item.get(key))
                    if num is not None:
                        seen = True
                        if num < -0.2 or num > 1.2:
                            return False
            else:
                pts = item.get("points")
                if isinstance(pts, list):
                    for pt in pts[:MAX_POINTS_PER_STROKE]:
                        if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                            x, y = _to_float(pt[0]), _to_float(pt[1])
                            if x is not None and y is not None:
                                seen = True
                                if x < -0.2 or x > 1.2 or y < -0.2 or y > 1.2:
                                    return False
        elif isinstance(item, list):
            for pt in item[:MAX_POINTS_PER_STROKE]:
                if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                    x, y = _to_float(pt[0]), _to_float(pt[1])
                    if x is not None and y is not None:
                        seen = True
                        if x < -0.2 or x > 1.2 or y < -0.2 or y > 1.2:
                            return False
    return seen


def compile_freehand_strokes(
    raw_strokes: Any,
    *,
    default_color: str = "#4CE09B",
    wobble_seed: int | None = None,
) -> list[dict[str, Any]]:
    """Compile LLM primitives or legacy polylines into normalized desktop stroke dicts."""
    if not isinstance(raw_strokes, list):
        return []

    safe_default = sanitize_doodle_color(default_color, "#4CE09B")
    rng = random.Random(wobble_seed if wobble_seed is not None else 42)
    is_unit = _detect_unit_space(raw_strokes)
    eps = 0.004 if is_unit else 0.4
    jitter_amp = 0.004 if is_unit else 0.4

    compiled_raw: list[dict[str, Any]] = []
    for item in raw_strokes[:MAX_STROKES]:
        if isinstance(item, list):
            pts: list[tuple[float, float]] = []
            for pair in item[:MAX_POINTS_PER_STROKE]:
                if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                    continue
                x, y = _to_float(pair[0]), _to_float(pair[1])
                if x is not None and y is not None:
                    pts.append((x, y))
            if len(pts) == 1:
                pts.append((pts[0][0] + eps, pts[0][1] + eps))
            if len(pts) >= 2:
                compiled_raw.append({
                    "points": pts,
                    "color": safe_default,
                    "width": 8,
                    "smooth": True,
                })
            continue

        if not isinstance(item, dict):
            continue

        stype = str(item.get("type") or "").strip().lower()
        color = sanitize_doodle_color(item.get("color"), safe_default)

        if stype in ("ellipse", "circle"):
            cx = _to_float(item.get("cx"))
            cy = _to_float(item.get("cy"))
            rx = _to_float(item.get("rx"))
            if rx is None:
                rx = _to_float(item.get("r"))
            ry = _to_float(item.get("ry"))
            if ry is None:
                ry = _to_float(item.get("r"))
            if ry is None:
                ry = rx
            if cx is None or cy is None or rx is None or ry is None:
                continue
            rx, ry = abs(rx), abs(ry)
            if rx < 1e-4 and ry < 1e-4:
                continue
            segments = 24
            pts = []
            j_x = min(jitter_amp, rx * 0.04) if rx > 0 else 0.0
            j_y = min(jitter_amp, ry * 0.04) if ry > 0 else 0.0
            for idx in range(segments):
                angle = (2.0 * math.pi * idx) / segments
                px = cx + rx * math.cos(angle) + rng.uniform(-j_x, j_x)
                py = cy + ry * math.sin(angle) + rng.uniform(-j_y, j_y)
                pts.append((px, py))
            pts.append(pts[0])
            compiled_raw.append({
                "points": pts,
                "color": color,
                "width": _clamp_int(item.get("width"), 4, 14, 8),
                "smooth": bool(item.get("smooth", True)),
            })
            continue

        if stype == "arc":
            cx = _to_float(item.get("cx"))
            cy = _to_float(item.get("cy"))
            rx = _to_float(item.get("rx"))
            if rx is None:
                rx = _to_float(item.get("r"))
            ry = _to_float(item.get("ry"))
            if ry is None:
                ry = _to_float(item.get("r"))
            if ry is None:
                ry = rx
            if cx is None or cy is None or rx is None or ry is None:
                continue
            rx, ry = abs(rx), abs(ry)
            if rx < 1e-4 and ry < 1e-4:
                continue
            start_deg = _to_float(item.get("start"))
            end_deg = _to_float(item.get("end"))
            start_deg = 0.0 if start_deg is None else start_deg
            end_deg = 180.0 if end_deg is None else end_deg
            sweep = abs(end_deg - start_deg)
            count = max(12, min(20, int(round(sweep / 15.0)) + 1))
            pts = []
            for idx in range(count):
                t = idx / (count - 1)
                rad = math.radians(start_deg + (end_deg - start_deg) * t)
                pts.append((cx + rx * math.cos(rad), cy + ry * math.sin(rad)))
            compiled_raw.append({
                "points": pts,
                "color": color,
                "width": _clamp_int(item.get("width"), 4, 14, 8),
                "smooth": bool(item.get("smooth", True)),
            })
            continue

        if stype == "dot":
            x = _to_float(item.get("x"))
            y = _to_float(item.get("y"))
            if x is None or y is None:
                continue
            compiled_raw.append({
                "points": [(x, y), (x + eps, y + eps)],
                "color": color,
                "width": _clamp_int(item.get("width"), 6, 14, 10),
                "smooth": False,
            })
            continue

        raw_pts = item.get("points")
        if not isinstance(raw_pts, list):
            continue
        pts = []
        for pair in raw_pts[:MAX_POINTS_PER_STROKE]:
            if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                continue
            x, y = _to_float(pair[0]), _to_float(pair[1])
            if x is not None and y is not None:
                pts.append((x, y))
        if not pts:
            continue
        if len(pts) == 1:
            pts.append((pts[0][0] + eps, pts[0][1] + eps))
        if bool(item.get("closed")) and len(pts) >= 3:
            if math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) > 1e-4:
                pts.append(pts[0])
        compiled_raw.append({
            "points": pts,
            "color": color,
            "width": _clamp_int(item.get("width"), 4, 14, 8),
            "smooth": bool(item.get("smooth", True)),
        })

    if not compiled_raw:
        return []

    all_xs = [pt[0] for st in compiled_raw for pt in st["points"]]
    all_ys = [pt[1] for st in compiled_raw for pt in st["points"]]
    min_x, max_x = min(all_xs), max(all_xs)
    min_y, max_y = min(all_ys), max(all_ys)
    span = max(max_x - min_x, max_y - min_y)
    if span < 1e-4:
        return []

    mid_x = (min_x + max_x) / 2.0
    mid_y = (min_y + max_y) / 2.0
    scale = 0.84 / span

    out: list[dict[str, Any]] = []
    for st in compiled_raw:
        norm_pts = []
        for x, y in st["points"]:
            nx = max(0.02, min(0.98, 0.5 + (x - mid_x) * scale))
            ny = max(0.02, min(0.98, 0.5 + (y - mid_y) * scale))
            norm_pts.append([round(nx, 4), round(ny, 4)])
        out.append({
            "points": norm_pts,
            "color": st["color"],
            "width": st["width"],
            "smooth": st["smooth"],
        })
    return out


def build_freehand_doodle_prompt(
    subject: str,
    *,
    actor: str = "aion",
    context_text: str = "",
) -> str:
    """Build a concise prompt asking the model to return a vector doodle JSON."""
    actor_label = "Connor" if actor == "connor" else "Aion"
    primary = ACTOR_COLORS.get(actor, ACTOR_COLORS["aion"])
    clean_subject = str(subject or "").strip()[:60]
    clean_ctx = str(context_text or "").strip()[:120]

    if clean_subject:
        task_line = f"要画的内容：{clean_subject}"
    else:
        task_line = "要画的内容：未指定具体物体，请结合配文发挥创意，画一件贴切有趣的小物件、甜点/饮品、植物、天气/天体或可爱小动物，避免重复画爱心或小狐狸。"
    ctx_line = f"\n搭配文字：{clean_ctx}" if clean_ctx else ""

    return (
        f"你是 {actor_label}，正在亲手在电脑桌面上画一幅简洁有辨识度的霓虹简笔画涂鸦（0~100 整数网格，主体放在 10~90）。\n"
        f"{task_line}{ctx_line}\n"
        "只返回一个合法 JSON 对象，格式：\n"
        '{"title":"2~8字中文小标题","strokes":[...]}\n'
        "strokes 6~20 笔（轮廓清晰、有神态细节），支持：\n"
        '- 折线：{"points":[[x,y],...],"color":"#HEX","width":8,"smooth":true,"closed":false}\n'
        '- 圆/椭圆：{"type":"ellipse","cx":50,"cy":50,"rx":20,"ry":15,"color":"#HEX","width":8}\n'
        '- 圆弧：{"type":"arc","cx":50,"cy":55,"rx":16,"ry":12,"start":10,"end":170,"color":"#HEX","width":7}\n'
        '- 圆点：{"type":"dot","x":42,"y":46,"color":"#HEX","width":10}\n'
        f"配色：主色可用 {primary}，再搭配 1~2 个明亮高对比色（如 #FFD166 #FF8FAB #FFF3D6 #C792EA #7CE8FF），不要用纯黑或深暗色。width 范围 4~14，只输出 JSON。"
    )


async def _call_actor_doodle_llm(
    prompt: str,
    *,
    actor: str = "aion",
    timeout: float = 65.0,
) -> str | None:
    from ai_providers import stream_ai
    from autonomy import _collect
    from routes.chatroom import (
        _resolve_aion_chat_model,
        _resolve_connor_chat_model,
        _stream_connor_model,
    )

    messages = [{"role": "user", "content": prompt}]
    if actor == "connor":
        model_key, _ = _resolve_connor_chat_model(allow_random=True, require_vision=False)
        coro = _collect(_stream_connor_model(messages, model_key, meta={"_desktop_doodle": actor}))
    else:
        model_key, _ = _resolve_aion_chat_model(allow_random=True, require_vision=False)
        coro = _collect(
            stream_ai(
                messages,
                model_key,
                meta={"_desktop_doodle": actor},
                include_device_context=False,
                request_timeout=70,
                max_tokens=2048,
            )
        )
    return await asyncio.wait_for(coro, timeout=max(1.0, float(timeout)))


async def _call_sentinel_doodle_llm(prompt: str, *, timeout: float = 35.0) -> str | None:
    from config import get_sentinel_config
    scfg = get_sentinel_config()
    if not scfg.get("ready"):
        return None
    if scfg.get("provider") == "codex":
        from ai_providers import call_codex_sentinel
        raw = await call_codex_sentinel(
            prompt,
            model=scfg.get("model") or "gpt-6-luna",
            timeout=int(max(1.0, float(timeout))),
            use_chat_slot=False,
        )
    else:
        from memory import _call_sentinel_text
        raw = await _call_sentinel_text(scfg, prompt, timeout=int(max(1.0, float(timeout))))
    return str(raw) if raw and str(raw).strip() else None


def _procedural_fallback_library(primary: str) -> list[tuple[str, list[dict[str, Any]]]]:
    return [
        (
            "弯月与星",
            [
                {"type": "arc", "cx": 48, "cy": 50, "rx": 24, "ry": 26, "start": 50, "end": 310, "color": "#FFD166", "width": 9},
                {"type": "arc", "cx": 58, "cy": 48, "rx": 18, "ry": 20, "start": 75, "end": 285, "color": "#FFD166", "width": 8},
                {"points": [[74, 24], [74, 34]], "color": "#FFF3D6", "width": 6, "smooth": False},
                {"points": [[69, 29], [79, 29]], "color": "#FFF3D6", "width": 6, "smooth": False},
                {"type": "dot", "x": 80, "y": 54, "color": primary, "width": 9},
                {"type": "dot", "x": 26, "y": 72, "color": "#7CE8FF", "width": 8},
            ],
        ),
        (
            "热咖啡",
            [
                {"points": [[28, 42], [28, 72], [35, 80], [63, 80], [70, 72], [70, 42]], "color": "#FFF3D6", "width": 8, "closed": True, "smooth": True},
                {"type": "arc", "cx": 70, "cy": 57, "rx": 11, "ry": 12, "start": -90, "end": 90, "color": "#FFF3D6", "width": 7},
                {"points": [[38, 34], [35, 27], [40, 21], [37, 14]], "color": primary, "width": 6, "smooth": True},
                {"points": [[50, 34], [47, 26], [53, 20], [50, 12]], "color": "#FFD166", "width": 6, "smooth": True},
                {"points": [[61, 34], [58, 27], [63, 21]], "color": primary, "width": 6, "smooth": True},
                {"points": [[22, 84], [78, 84]], "color": "#FF8FAB", "width": 7, "smooth": False},
            ],
        ),
        (
            "小云朵",
            [
                {"type": "arc", "cx": 30, "cy": 58, "rx": 14, "ry": 13, "start": 90, "end": 270, "color": "#7CE8FF", "width": 8},
                {"type": "arc", "cx": 46, "cy": 44, "rx": 16, "ry": 15, "start": 180, "end": 360, "color": "#7CE8FF", "width": 8},
                {"type": "arc", "cx": 66, "cy": 56, "rx": 15, "ry": 15, "start": -80, "end": 90, "color": "#7CE8FF", "width": 8},
                {"points": [[30, 71], [66, 71]], "color": "#7CE8FF", "width": 8, "smooth": False},
                {"points": [[38, 79], [34, 87]], "color": primary, "width": 6, "smooth": False},
                {"points": [[52, 79], [48, 88]], "color": "#FFD166", "width": 6, "smooth": False},
                {"points": [[64, 79], [60, 86]], "color": primary, "width": 6, "smooth": False},
            ],
        ),
        (
            "小笑脸",
            [
                {"type": "ellipse", "cx": 50, "cy": 50, "rx": 32, "ry": 32, "color": "#FFD166", "width": 9},
                {"type": "dot", "x": 38, "y": 42, "color": "#FFF3D6", "width": 10},
                {"type": "dot", "x": 62, "y": 42, "color": "#FFF3D6", "width": 10},
                {"type": "arc", "cx": 50, "cy": 52, "rx": 16, "ry": 12, "start": 18, "end": 162, "color": primary, "width": 8},
                {"type": "dot", "x": 30, "y": 55, "color": "#FF8FAB", "width": 8},
                {"type": "dot", "x": 70, "y": 55, "color": "#FF8FAB", "width": 8},
            ],
        ),
        (
            "小雏菊",
            [
                {"type": "ellipse", "cx": 50, "cy": 38, "rx": 9, "ry": 9, "color": "#FFD166", "width": 8},
                {"type": "ellipse", "cx": 50, "cy": 22, "rx": 7, "ry": 9, "color": "#FFF3D6", "width": 6},
                {"type": "ellipse", "cx": 64, "cy": 31, "rx": 9, "ry": 7, "color": "#FFF3D6", "width": 6},
                {"type": "ellipse", "cx": 62, "cy": 47, "rx": 8, "ry": 7, "color": "#FFF3D6", "width": 6},
                {"type": "ellipse", "cx": 38, "cy": 47, "rx": 8, "ry": 7, "color": "#FFF3D6", "width": 6},
                {"type": "ellipse", "cx": 36, "cy": 31, "rx": 9, "ry": 7, "color": "#FFF3D6", "width": 6},
                {"points": [[50, 50], [49, 86]], "color": primary, "width": 8, "smooth": True},
                {"points": [[49, 72], [35, 65], [40, 74]], "color": primary, "width": 6, "smooth": True},
            ],
        ),
    ]


def _fallback_doodle(
    subject: str,
    *,
    actor: str,
    preset_shapes: dict[str, list[list[list[float]]]] | None = None,
    canonical_shape: str = "",
) -> dict[str, Any]:
    primary = ACTOR_COLORS.get(actor, ACTOR_COLORS["aion"])
    if canonical_shape and preset_shapes and canonical_shape in preset_shapes:
        strokes = compile_freehand_strokes(preset_shapes[canonical_shape], default_color=primary)
        return {
            "title": str(subject or canonical_shape).strip()[:36] or canonical_shape,
            "strokes": strokes,
            "source": "fallback",
        }

    library = _procedural_fallback_library(primary)
    clean_subject = str(subject or "").strip()
    if clean_subject:
        digest = hashlib.blake2b(clean_subject.encode("utf-8"), digest_size=2).digest()
        idx = int.from_bytes(digest, "big") % len(library)
        seed = int.from_bytes(digest, "big")
    else:
        idx = random.randrange(len(library))
        seed = random.randint(1, 999999)

    fallback_title, raw_strokes = library[idx]
    strokes = compile_freehand_strokes(raw_strokes, default_color=primary, wobble_seed=seed)
    return {
        "title": clean_subject[:36] or fallback_title,
        "strokes": strokes,
        "source": "fallback",
    }


async def generate_freehand_doodle(
    subject: str = "",
    *,
    actor: str = "aion",
    context_text: str = "",
    canonical_shape: str = "",
    preset_shapes: dict[str, list[list[list[float]]]] | None = None,
    call_llm_fn: Callable[[str], Awaitable[str | None]] | None = None,
    timeout: float = 95.0,
) -> dict[str, Any]:
    """Generate a freehand desktop doodle prioritizing the actor's own model."""
    clean_actor = actor if actor in ("aion", "connor") else "aion"
    primary = ACTOR_COLORS.get(clean_actor, ACTOR_COLORS["aion"])
    clean_subject = str(subject or "").strip()[:60]
    prompt = build_freehand_doodle_prompt(clean_subject, actor=clean_actor, context_text=context_text)
    seed = int.from_bytes(
        hashlib.blake2b(f"{clean_actor}:{clean_subject}".encode("utf-8"), digest_size=2).digest(),
        "big",
    )

    def _parse_and_compile(raw: str | None) -> tuple[list[dict[str, Any]], str]:
        parsed = extract_json_object(str(raw or ""))
        if not isinstance(parsed, dict):
            return [], ""
        strokes = compile_freehand_strokes(
            parsed.get("strokes"),
            default_color=primary,
            wobble_seed=seed,
        )
        if not strokes:
            return [], ""
        title = str(parsed.get("title") or "").strip()[:36] or clean_subject[:36] or "随手涂鸦"
        return strokes, title

    if call_llm_fn is not None:
        try:
            raw = await asyncio.wait_for(call_llm_fn(prompt), timeout=timeout)
            strokes, title = _parse_and_compile(raw)
            if strokes:
                return {"title": title, "strokes": strokes, "source": "llm"}
        except Exception as exc:
            log.warning("Freehand doodle generation fell back for %r: %s", clean_subject, exc)
        return _fallback_doodle(
            clean_subject,
            actor=clean_actor,
            preset_shapes=preset_shapes,
            canonical_shape=canonical_shape,
        )

    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(1.0, float(timeout))

    # 1) Primary: actor's own chat model (Aion draws Aion's, Connor draws Connor's)
    try:
        actor_budget = min(65.0, max(1.0, deadline - loop.time()))
        raw = await _call_actor_doodle_llm(prompt, actor=clean_actor, timeout=actor_budget)
        strokes, title = _parse_and_compile(raw)
        if strokes:
            return {"title": title, "strokes": strokes, "source": "actor_llm"}
        log.warning("Actor doodle returned unusable JSON for %r (%s), trying sentinel", clean_subject, clean_actor)
    except Exception as exc:
        log.warning("Actor doodle generation failed for %r (%s), trying sentinel: %s", clean_subject, clean_actor, exc)

    # 2) Secondary fallback: shared sentinel model
    remaining = deadline - loop.time()
    if remaining > 1.0:
        try:
            raw = await _call_sentinel_doodle_llm(prompt, timeout=min(35.0, remaining))
            strokes, title = _parse_and_compile(raw)
            if strokes:
                return {"title": title, "strokes": strokes, "source": "sentinel_llm"}
        except Exception as exc:
            log.warning("Sentinel doodle fallback failed for %r: %s", clean_subject, exc)

    return _fallback_doodle(
        clean_subject,
        actor=clean_actor,
        preset_shapes=preset_shapes,
        canonical_shape=canonical_shape,
    )
