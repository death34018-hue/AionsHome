"""Desktop presence engine: frosted board, screen doodle, CloudMusic mutex, and mouse tug."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
import json
import logging
import os
import re
import time
from typing import Any
from uuid import uuid4

from config import DATA_DIR
from database import get_db
from music import search_songs
from ws import manager


log = logging.getLogger("desktop_presence")

CAPABILITY_KEY = "desktop_presence"
DESKTOP_PRESENCE_CMD_PATTERN = re.compile(r"\[\s*桌面互动\s*[：:]\s*([^\]]+)\]")
STATE_PATH = DATA_DIR / "desktop_presence.json"

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled_actions": {
        "board": True,
        "doodle": True,
        "netease": True,
        "mouse_tug": True,
    },
    "quiet_until": 0.0,
    "dnd_processes": [
        "wemeetapp.exe",
        "zoom.exe",
        "obs64.exe",
        "obs32.exe",
        "dingtalk.exe",
        "feishu.exe",
        "teams.exe",
        "mstsc.exe",
    ],
}

ACTOR_COLORS = {
    "user": "#f2849e",
    "aion": "#4CE09B",
    "connor": "#62B0FF",
}

PRESET_SHAPES: dict[str, list[list[list[float]]]] = {
    "heart": [[
        [0.50, 0.30], [0.43, 0.21], [0.34, 0.16], [0.24, 0.17], [0.16, 0.24],
        [0.14, 0.35], [0.18, 0.48], [0.26, 0.60], [0.37, 0.72], [0.50, 0.84],
        [0.63, 0.72], [0.74, 0.60], [0.82, 0.48], [0.86, 0.35], [0.84, 0.24],
        [0.76, 0.17], [0.66, 0.16], [0.57, 0.21], [0.50, 0.30],
    ]],
    "fox": [
        [
            [0.26, 0.42], [0.21, 0.25], [0.22, 0.14], [0.33, 0.22], [0.42, 0.31],
            [0.50, 0.30], [0.58, 0.31], [0.67, 0.22], [0.78, 0.14], [0.79, 0.25],
            [0.74, 0.42], [0.81, 0.56], [0.71, 0.69], [0.50, 0.82], [0.29, 0.69],
            [0.19, 0.56], [0.26, 0.42],
        ],
        [[0.36, 0.49], [0.40, 0.47], [0.43, 0.49]],
        [[0.57, 0.49], [0.60, 0.47], [0.64, 0.49]],
        [[0.46, 0.66], [0.50, 0.70], [0.54, 0.66]],
    ],
    "star": [[
        [0.50, 0.12], [0.60, 0.38], [0.88, 0.39], [0.66, 0.56],
        [0.74, 0.84], [0.50, 0.67], [0.26, 0.84], [0.34, 0.56],
        [0.12, 0.39], [0.40, 0.38], [0.50, 0.12],
    ]],
    "cat": [
        [
            [0.24, 0.46], [0.23, 0.28], [0.27, 0.18], [0.36, 0.28], [0.43, 0.34],
            [0.57, 0.34], [0.64, 0.28], [0.73, 0.18], [0.77, 0.28], [0.76, 0.46],
            [0.80, 0.60], [0.74, 0.73], [0.62, 0.81], [0.50, 0.83], [0.38, 0.81],
            [0.26, 0.73], [0.20, 0.60], [0.24, 0.46],
        ],
        [[0.37, 0.53], [0.40, 0.52]],
        [[0.60, 0.52], [0.63, 0.53]],
        [[0.43, 0.63], [0.47, 0.66], [0.50, 0.62], [0.53, 0.66], [0.57, 0.63]],
        [[0.12, 0.56], [0.25, 0.57]],
        [[0.13, 0.64], [0.26, 0.62]],
        [[0.75, 0.57], [0.88, 0.56]],
        [[0.74, 0.62], [0.87, 0.64]],
    ],
    "wave": [[
        [0.08, 0.50], [0.14, 0.41], [0.20, 0.38], [0.26, 0.42], [0.32, 0.51],
        [0.38, 0.59], [0.44, 0.62], [0.50, 0.58], [0.56, 0.49], [0.62, 0.41],
        [0.68, 0.38], [0.74, 0.42], [0.80, 0.51], [0.86, 0.58], [0.92, 0.52],
    ]],
    "clock": [
        [
            [0.50, 0.15], [0.59, 0.16], [0.68, 0.20], [0.75, 0.25], [0.80, 0.33],
            [0.84, 0.41], [0.85, 0.50], [0.84, 0.59], [0.80, 0.68], [0.75, 0.75],
            [0.68, 0.80], [0.59, 0.84], [0.50, 0.85], [0.41, 0.84], [0.32, 0.80],
            [0.25, 0.75], [0.20, 0.68], [0.16, 0.59], [0.15, 0.50], [0.16, 0.41],
            [0.20, 0.33], [0.25, 0.25], [0.32, 0.20], [0.41, 0.16], [0.50, 0.15],
        ],
        [[0.50, 0.50], [0.50, 0.29]],
        [[0.50, 0.50], [0.67, 0.58]],
    ],
    "arrow": [
        [[0.16, 0.72], [0.46, 0.46], [0.78, 0.24]],
        [[0.56, 0.22], [0.78, 0.24], [0.72, 0.46]],
    ],
}

SHAPE_ALIASES = {
    "heart": "heart", "爱心": "heart", "心": "heart", "比心": "heart",
    "fox": "fox", "狐狸": "fox", "小狐狸": "fox",
    "star": "star", "星星": "star", "星": "star",
    "cat": "cat", "猫": "cat", "小猫": "cat",
    "wave": "wave", "波浪": "wave", "涂鸦": "wave",
    "clock": "clock", "时钟": "clock", "时间": "clock", "闹钟": "clock",
    "arrow": "arrow", "箭头": "arrow",
}

SHAPE_LABELS = {
    "heart": "爱心",
    "fox": "小狐狸",
    "star": "星星",
    "cat": "小猫",
    "wave": "波浪",
    "clock": "时钟",
    "arrow": "箭头",
}

_ACTION_ALIASES = {
    "弹板": "board", "便签": "board", "留言": "board", "桌面板": "board", "board": "board",
    "涂鸦": "doodle", "屏幕涂鸦": "doodle", "画画": "doodle", "doodle": "doodle",
    "放歌": "netease_play", "听歌": "netease_play", "网易云": "netease_play", "music": "netease_play", "netease": "netease_play",
    "抢鼠标": "mouse_tug", "拔河": "mouse_tug", "鼠标": "mouse_tug", "mouse": "mouse_tug", "mouse_tug": "mouse_tug",
}


def build_desktop_presence_prompt(user_name: str = "用户") -> str:
    target = (user_name or "").strip() or "用户"
    return (
        f"[桌面互动:动作|参数] — 直接在{target}电脑屏幕上制造惊喜或互动，每次回复最多一条：\n"
        "- 糊屏大字：[桌面互动:弹板|文字]（可加 |涂鸦:任意想画的画面或小物件 或 |休息:提醒语）\n"
        "- 屏幕涂鸦：[桌面互动:涂鸦|想画的任意画面|可选短话]（不限预设，想画什么随手写，系统会实时手绘）\n"
        "- 轻抢鼠标：[桌面互动:抢鼠标|拉拽/拔河|一句短话]（只移动不点击）\n"
        f"适用时机：{target}久坐电脑前不肯休息/喝水/睡觉、刚离开去做饭或忙完回来、撒娇要惊喜、或想隔着屏幕逗{target}时可主动用。"
    )


def resolve_shape_name(raw: str) -> str:
    token = str(raw or "").strip().lower()
    return SHAPE_ALIASES.get(token, "")


_DOODLE_PREFIXES = (
    "涂鸦:", "涂鸦：", "画:", "画：", "shape:", "shape：", "doodle:", "doodle：",
)


def _strip_doodle_prefix(item: str) -> tuple[bool, str]:
    text = str(item or "").strip()
    lower = text.lower()
    for prefix in _DOODLE_PREFIXES:
        if lower.startswith(prefix):
            return True, text[len(prefix):].strip()
    return False, text


def _actor_display_name(actor: str) -> str:
    from chatroom import get_chatroom_names
    user_name, ai_name, companion_name = get_chatroom_names()
    if actor == "user":
        return user_name
    if actor == "connor":
        return companion_name
    return ai_name


def _is_enabled() -> bool:
    from capabilities import is_capability_enabled
    return is_capability_enabled(CAPABILITY_KEY)


def parse_desktop_command(raw_arg: str) -> dict[str, Any] | None:
    raw = str(raw_arg or "").strip()
    if not raw:
        return None
    parts = [part.strip() for part in raw.split("|") if part.strip()]
    if not parts:
        return None
    action = _ACTION_ALIASES.get(parts[0].lower())
    if not action:
        return None

    rest = parts[1:]
    if action == "board":
        text_parts: list[str] = []
        shape = ""
        doodle_subject = ""
        rest_mode = False
        rest_message = ""
        for item in rest:
            lower = item.lower()
            has_doodle_prefix, doodle_val = _strip_doodle_prefix(item)
            if has_doodle_prefix:
                doodle_subject = doodle_val[:60] or doodle_subject
                shape = resolve_shape_name(doodle_val) or doodle_val[:40] or shape
            elif lower.startswith(("休息:", "休息：", "rest:", "rest：")):
                val = item.split(":", 1)[1] if ":" in item else item.split("：", 1)[1]
                rest_mode = True
                rest_message = val.strip() or rest_message
            elif item in ("休息", "rest"):
                rest_mode = True
            else:
                text_parts.append(item)
        text = " ".join(text_parts).strip() or rest_message
        if not text and not shape and not doodle_subject and not rest_mode:
            return None
        return {
            "action": "board",
            "payload": {
                "text": text[:220],
                "shape": shape,
                "subject": doodle_subject,
                "rest_mode": rest_mode,
                "rest_message": rest_message[:140],
            },
        }

    if action == "doodle":
        subject = ""
        text = ""
        if len(rest) == 1:
            _, subject = _strip_doodle_prefix(rest[0])
            subject = subject[:60]
        elif len(rest) >= 2:
            first_has_prefix, first_val = _strip_doodle_prefix(rest[0])
            if first_has_prefix:
                subject = first_val[:60]
                text = " ".join(rest[1:]).strip()[:120]
            elif (
                resolve_shape_name(rest[0]) == ""
                and resolve_shape_name(rest[1]) != ""
                and len(rest[1]) <= 10
            ):
                subject = rest[1][:60]
                text = " ".join([rest[0], *rest[2:]]).strip()[:120]
            else:
                subject = rest[0][:60]
                text = " ".join(rest[1:]).strip()[:120]
        canonical = resolve_shape_name(subject)
        return {
            "action": "doodle",
            "payload": {
                "subject": subject,
                "shape": canonical or subject[:40],
                "text": text,
            },
        }

    if action == "netease_play":
        keyword = " ".join(rest).strip()
        if not keyword:
            return None
        return {"action": "netease_play", "payload": {"keyword": keyword[:120]}}

    if action == "mouse_tug":
        mode = "tug_of_war"
        msg_parts: list[str] = []
        for item in rest:
            if item in ("拉拽", "单人", "tug"):
                mode = "tug"
            elif item in ("拔河", "双人", "tug_of_war"):
                mode = "tug_of_war"
            else:
                msg_parts.append(item)
        return {
            "action": "mouse_tug",
            "payload": {
                "mode": mode,
                "message": " ".join(msg_parts).strip()[:100],
            },
        }
    return None


async def _append_board_reply_to_chat(text: str, *, has_strokes: bool) -> dict[str, Any]:
    now = time.time()
    msg_id = f"dbreply_{uuid4().hex}"
    summary = text.strip() if text.strip() else "（在桌面留痕板上画了一笔回信）"
    if text.strip() and has_strokes:
        summary = f"{text.strip()}（顺手还在桌面板上涂鸦了一笔）"
    attachments = [{"type": "desktop_board_reply", "has_strokes": has_strokes}]

    async with get_db() as db:
        cur = await db.execute(
            "SELECT id, type FROM chatroom_rooms WHERE type='group' ORDER BY updated_at DESC LIMIT 1"
        )
        room = await cur.fetchone()
        if room:
            room_id = room[0]
            await db.execute(
                "INSERT INTO chatroom_messages (id, room_id, sender, content, created_at, attachments) "
                "VALUES (?,?,?,?,?,?)",
                (msg_id, room_id, "user", summary, now, json.dumps(attachments, ensure_ascii=False)),
            )
            await db.execute("UPDATE chatroom_rooms SET updated_at=? WHERE id=?", (now, room_id))
            await db.commit()
            message = {
                "id": msg_id,
                "room_id": room_id,
                "sender": "user",
                "content": summary,
                "created_at": now,
                "attachments": attachments,
            }
            await manager.broadcast({"type": "chatroom_msg_created", "data": message})
            return {"scope": "chatroom", "target_id": room_id, "msg_id": msg_id}

        cur = await db.execute("SELECT id FROM conversations ORDER BY updated_at DESC LIMIT 1")
        conv = await cur.fetchone()
        if conv:
            conv_id = conv[0]
            await db.execute(
                "INSERT INTO messages (id, conv_id, role, content, created_at, attachments) "
                "VALUES (?,?,?,?,?,?)",
                (msg_id, conv_id, "user", summary, now, json.dumps(attachments, ensure_ascii=False)),
            )
            await db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, conv_id))
            await db.commit()
            message = {
                "id": msg_id,
                "conv_id": conv_id,
                "role": "user",
                "content": summary,
                "created_at": now,
                "attachments": attachments,
            }
            await manager.broadcast({"type": "msg_created", "data": message})
            return {"scope": "private", "target_id": conv_id, "msg_id": msg_id}

    return {"scope": "none", "target_id": "", "msg_id": ""}


class DesktopPresenceManager:
    def __init__(
        self,
        state_path=STATE_PATH,
        doodle_generator: Callable[..., Awaitable[dict[str, Any]]] | None = None,
    ):
        self.state_path = state_path
        self._doodle_generator = doodle_generator
        self.telemetry: dict[str, Any] = {
            "idle_seconds": 0.0,
            "active_work_seconds": 0.0,
            "foreground_process": "",
            "foreground_title": "",
            "is_fullscreen": False,
            "cloudmusic_playing": False,
            "updated_at": 0.0,
        }
        self.recent_events: deque[dict[str, Any]] = deque(maxlen=20)
        self.desktop_music_active: bool = False
        self.last_desktop_music_ts: float = 0.0
        self.last_desktop_song: dict[str, Any] | None = None
        self._config_cache: dict[str, Any] | None = None

    def _default_config(self) -> dict[str, Any]:
        return {
            "enabled_actions": dict(DEFAULT_CONFIG["enabled_actions"]),
            "quiet_until": float(DEFAULT_CONFIG["quiet_until"]),
            "dnd_processes": list(DEFAULT_CONFIG["dnd_processes"]),
        }

    def get_config(self) -> dict[str, Any]:
        cfg = self._default_config()
        try:
            if self.state_path.exists():
                raw = json.loads(self.state_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    if isinstance(raw.get("enabled_actions"), dict):
                        for key in cfg["enabled_actions"]:
                            if key in raw["enabled_actions"]:
                                cfg["enabled_actions"][key] = bool(raw["enabled_actions"][key])
                    if "quiet_until" in raw:
                        try:
                            cfg["quiet_until"] = max(0.0, float(raw["quiet_until"]))
                        except (TypeError, ValueError):
                            pass
                    if isinstance(raw.get("dnd_processes"), list):
                        cleaned = [str(p).strip().lower() for p in raw["dnd_processes"] if str(p).strip()]
                        if cleaned:
                            cfg["dnd_processes"] = cleaned[:50]
        except Exception:
            pass
        self._config_cache = cfg
        return cfg

    def save_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        cfg = self.get_config()
        if isinstance(patch.get("enabled_actions"), dict):
            for key in cfg["enabled_actions"]:
                if key in patch["enabled_actions"]:
                    cfg["enabled_actions"][key] = bool(patch["enabled_actions"][key])
        if "quiet_until" in patch:
            cfg["quiet_until"] = max(0.0, float(patch["quiet_until"]))
        if isinstance(patch.get("dnd_processes"), list):
            cleaned = [str(p).strip().lower() for p in patch["dnd_processes"] if str(p).strip()]
            cfg["dnd_processes"] = cleaned[:50]

        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.state_path)
        self._config_cache = cfg
        return cfg

    def is_dnd_active(self, cfg: dict[str, Any] | None = None) -> bool:
        cfg = cfg or self.get_config()
        if bool(self.telemetry.get("is_fullscreen")):
            return True
        proc = str(self.telemetry.get("foreground_process") or "").strip().lower()
        dnd_list = {str(p).strip().lower() for p in cfg.get("dnd_processes", [])}
        return bool(proc and proc in dnd_list)

    def _record_event(
        self,
        kind: str,
        *,
        actor: str,
        summary: str,
        detail: str = "",
    ) -> dict[str, Any]:
        item = {
            "id": f"dp_{uuid4().hex[:10]}",
            "kind": kind,
            "actor": actor,
            "summary": summary,
            "detail": detail,
            "ts": time.time(),
        }
        self.recent_events.append(item)
        return item

    def handle_heartbeat(self, data: dict[str, Any]) -> None:
        if not isinstance(data, dict):
            return
        idle_s = max(0.0, float(data.get("idle_seconds") or 0.0))
        work_s = max(0.0, float(data.get("active_work_seconds") or 0.0))
        self.telemetry = {
            "idle_seconds": idle_s,
            "active_work_seconds": work_s,
            "foreground_process": str(data.get("foreground_process") or "").strip(),
            "foreground_title": str(data.get("foreground_title") or "").strip()[:140],
            "is_fullscreen": bool(data.get("is_fullscreen", False)),
            "cloudmusic_playing": bool(data.get("cloudmusic_playing", False)),
            "updated_at": time.time(),
        }

    async def handle_desktop_event(self, data: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(data, dict):
            return {"ok": False}
        kind = str(data.get("kind") or "").strip()
        actor = str(data.get("actor") or "user").strip()
        if kind == "rest_accepted":
            self._record_event("rest_accepted", actor="user", summary="用户点了“马上去歇会儿”，乖乖答应去休息了。")
        elif kind == "mouse_escaped":
            self._record_event("mouse_escaped", actor="user", summary="用户按了 Esc 或猛甩鼠标抢回了控制权。")
        elif kind == "quiet_enabled":
            minutes = max(1, min(720, int(data.get("minutes") or 60)))
            self.save_config({"quiet_until": time.time() + minutes * 60})
            self._record_event("quiet_enabled", actor="user", summary=f"用户开启了桌面老实模式 {minutes} 分钟。")
        elif kind == "quiet_disabled":
            self.save_config({"quiet_until": 0.0})
            self._record_event("quiet_disabled", actor="user", summary="用户解除了桌面老实模式。")
        elif kind == "action_done":
            summary = str(data.get("summary") or "").strip()
            if summary:
                self._record_event(kind, actor=actor, summary=summary)
        return {"ok": True}

    async def handle_web_music_playing(self, source: str = "web") -> dict[str, Any]:
        self.desktop_music_active = False
        sent = await manager.send_to_desktop({
            "type": "desktop_command",
            "data": {"action": "netease_pause", "source": source},
        })
        return {"ok": True, "delivered": sent}

    async def handle_board_reply(
        self,
        *,
        text: str = "",
        strokes: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        clean_text = str(text or "").strip()[:240]
        if not clean_text:
            return {"ok": True, "desktop_only": True}

        self._record_event(
            "board_reply",
            actor="user",
            summary=f"用户在桌面涂鸦回信：{clean_text}",
            detail=clean_text,
        )
        chat_sync = await _append_board_reply_to_chat(clean_text, has_strokes=False)
        return {"ok": True, "desktop_only": True, "chat": chat_sync}

    async def set_quiet_mode(self, minutes: int) -> dict[str, Any]:
        mins = max(0, int(minutes))
        quiet_until = time.time() + mins * 60 if mins > 0 else 0.0
        cfg = self.save_config({"quiet_until": quiet_until})
        if mins > 0:
            await manager.send_to_desktop({"type": "desktop_command", "data": {"action": "stop_active"}})
        await manager.send_to_desktop({"type": "desktop_presence_config_changed", "data": cfg})
        return cfg

    async def _resolve_doodle_strokes(
        self,
        *,
        subject: str,
        shape: str,
        actor: str,
        context_text: str,
        explicit_strokes: Any = None,
    ) -> tuple[list[dict[str, Any]], str, str, str]:
        from desktop_doodle_ai import compile_freehand_strokes, generate_freehand_doodle

        raw_subject = str(subject or shape or "").strip()
        canonical = resolve_shape_name(raw_subject)
        default_color = ACTOR_COLORS.get(actor, "#4CE09B")

        if isinstance(explicit_strokes, list) and explicit_strokes:
            compiled = compile_freehand_strokes(explicit_strokes, default_color=default_color)
            if compiled:
                out_shape = canonical or raw_subject[:40] or "freehand"
                label = SHAPE_LABELS.get(canonical) or raw_subject[:36] or "随手涂鸦"
                return compiled, out_shape, label, canonical

        gen = self._doodle_generator or generate_freehand_doodle
        result = await gen(
            subject=raw_subject,
            actor=actor,
            context_text=context_text,
            canonical_shape=canonical,
            preset_shapes=PRESET_SHAPES,
        )
        raw_out = result.get("strokes") if isinstance(result, dict) else None
        strokes = compile_freehand_strokes(raw_out, default_color=default_color)
        doodle_title = str((result or {}).get("title") or "").strip()[:36]
        if canonical:
            out_shape = canonical
            if not doodle_title:
                doodle_title = SHAPE_LABELS.get(canonical, canonical)
        else:
            out_shape = doodle_title or raw_subject[:40] or "freehand"
            if not doodle_title:
                doodle_title = raw_subject[:36] or "随手涂鸦"
        return strokes, out_shape, doodle_title, canonical

    async def execute_action(
        self,
        action: str,
        *,
        actor: str = "aion",
        payload: dict[str, Any] | None = None,
        source: str = "chat",
        force: bool = False,
    ) -> dict[str, Any]:
        payload = dict(payload or {})
        cfg = self.get_config()
        now = time.time()

        if not force and not _is_enabled():
            return {"ok": False, "skipped": "capability_disabled"}
        if not manager.has_active_desktop():
            return {"ok": False, "skipped": "desktop_offline"}
        if not force and float(cfg.get("quiet_until") or 0.0) > now:
            return {"ok": False, "skipped": "quiet_mode"}

        action_key_map = {
            "board": "board",
            "doodle": "doodle",
            "netease_play": "netease",
            "mouse_tug": "mouse_tug",
        }
        toggle_key = action_key_map.get(action)
        if not toggle_key:
            return {"ok": False, "error": f"unknown action: {action}"}
        if not force and not cfg["enabled_actions"].get(toggle_key, True):
            return {"ok": False, "skipped": "action_disabled"}
        if not force and action == "mouse_tug" and self.is_dnd_active(cfg):
            return {"ok": False, "skipped": "dnd_active"}

        actor = actor if actor in ("aion", "connor") else "aion"
        actor_name = _actor_display_name(actor)
        partner = "connor" if actor == "aion" else "aion"
        partner_name = _actor_display_name(partner)

        if action == "board":
            entries = payload.get("entries")
            text = str(payload.get("text") or "").strip()
            raw_subject = str(payload.get("subject") or payload.get("shape") or "").strip()
            explicit_strokes = payload.get("strokes")
            rest_mode = bool(payload.get("rest_mode", False))
            rest_message = str(payload.get("rest_message") or text or "别硬撑了，站起来去喝口水活动两分钟。").strip()
            if not entries:
                entries = [{"actor": actor, "name": actor_name, "text": text or rest_message}]
            else:
                for entry in entries:
                    entry.setdefault("name", _actor_display_name(str(entry.get("actor") or actor)))

            summary_text = " / ".join(str(e.get("text") or "")[:36] for e in entries if e.get("text"))
            strokes: list[dict[str, Any]] = []
            shape = ""
            doodle_title = ""
            canonical = ""
            if explicit_strokes or raw_subject:
                strokes, shape, doodle_title, canonical = await self._resolve_doodle_strokes(
                    subject=raw_subject,
                    shape=str(payload.get("shape") or ""),
                    actor=actor,
                    context_text=summary_text or rest_message,
                    explicit_strokes=explicit_strokes,
                )

            cmd = {
                "action": "board",
                "actor": actor,
                "actor_name": actor_name,
                "entries": entries,
                "shape": shape,
                "doodle_title": doodle_title,
                "strokes": strokes,
                "rest_mode": rest_mode,
                "rest_message": rest_message,
            }
            delivered = await manager.send_to_desktop({"type": "desktop_command", "data": cmd})
            shape_label = SHAPE_LABELS.get(canonical) or doodle_title or raw_subject or "涂鸦"
            if rest_mode:
                notice = f"🖥️ {actor_name}在电脑屏幕上弹了休息提醒：「{summary_text}」" if summary_text else f"🖥️ {actor_name}在电脑屏幕上弹了休息提醒"
            elif summary_text and strokes:
                notice = f"🖥️ {actor_name}在电脑屏幕上甩了大字：「{summary_text}」（附带{shape_label}涂鸦）"
            elif summary_text:
                notice = f"🖥️ {actor_name}在电脑屏幕上甩了大字：「{summary_text}」"
            else:
                notice = f"🖥️ {actor_name}在电脑屏幕上画了个{shape_label}"
            self._record_event(
                "board",
                actor=actor,
                summary=f"{actor_name}在屏幕上涂了大字：{summary_text or shape_label}",
            )
            return {
                "ok": delivered > 0,
                "delivered": delivered,
                "action": "board",
                "notice": notice if delivered > 0 else "",
            }

        if action == "doodle":
            raw_subject = str(payload.get("subject") or payload.get("shape") or "").strip()
            text = str(payload.get("text") or "").strip()
            duration_sec = max(4.0, min(20.0, float(payload.get("duration_sec") or 12.0)))
            strokes, shape, doodle_title, canonical = await self._resolve_doodle_strokes(
                subject=raw_subject,
                shape=str(payload.get("shape") or ""),
                actor=actor,
                context_text=text,
                explicit_strokes=payload.get("strokes"),
            )
            cmd = {
                "action": "doodle",
                "actor": actor,
                "actor_name": actor_name,
                "shape": shape,
                "doodle_title": doodle_title,
                "strokes": strokes,
                "text": text,
                "color": ACTOR_COLORS.get(actor, "#4CE09B"),
                "duration_sec": duration_sec,
            }
            delivered = await manager.send_to_desktop({"type": "desktop_command", "data": cmd})
            if canonical in SHAPE_LABELS:
                notice = f"🎨 {actor_name}在电脑屏幕上画了个{SHAPE_LABELS[canonical]}" + (f"：「{text[:60]}」" if text else "")
            else:
                label = doodle_title or raw_subject or "随手涂鸦"
                notice = f"🎨 {actor_name}在电脑屏幕上画了「{label}」" + (f"：「{text[:60]}」" if text else "")
            self._record_event(
                "doodle",
                actor=actor,
                summary=f"{actor_name}在屏幕顶层画了 {doodle_title or shape or '随手涂鸦'}" + (f"（{text[:24]}）" if text else ""),
            )
            return {
                "ok": delivered > 0,
                "delivered": delivered,
                "action": "doodle",
                "notice": notice if delivered > 0 else "",
            }

        if action == "netease_play":
            preset_song = payload.get("song") if isinstance(payload.get("song"), dict) else None
            if preset_song and (
                preset_song.get("id") is not None or str(preset_song.get("name") or "").strip()
            ):
                song_info = {
                    "id": preset_song.get("id"),
                    "name": str(preset_song.get("name") or payload.get("keyword") or "").strip(),
                    "artist": str(preset_song.get("artist") or "").strip(),
                }
                keyword = f"{song_info['name']} {song_info['artist']}".strip() or str(song_info.get("id") or "")
            else:
                keyword = str(payload.get("keyword") or "").strip()
                if not keyword:
                    return {"ok": False, "error": "missing song keyword"}
                song_info = {"id": None, "name": keyword, "artist": ""}
                try:
                    results = await asyncio.to_thread(search_songs, keyword, 3)
                    if results:
                        top = results[0]
                        song_info = {
                            "id": top.get("id"),
                            "name": top.get("name") or keyword,
                            "artist": top.get("artist") or "",
                        }
                except Exception as exc:
                    log.warning("NetEase song search failed for %r: %s", keyword, exc)

            # Audio mutex: always tell web players to pause before launching desktop NetEase.
            await manager.broadcast({
                "type": "desktop_music_takeover",
                "data": {
                    "actor": actor,
                    "actor_name": actor_name,
                    "song": song_info,
                    "ts": now,
                },
            })
            self.desktop_music_active = True
            self.last_desktop_music_ts = now
            self.last_desktop_song = song_info

            cmd = {
                "action": "netease_play",
                "actor": actor,
                "actor_name": actor_name,
                "song_id": song_info.get("id"),
                "title": song_info.get("name"),
                "artist": song_info.get("artist"),
                "keyword": keyword,
            }
            delivered = await manager.send_to_desktop({"type": "desktop_command", "data": cmd})
            label = f"《{song_info['name']}》" + (f"- {song_info['artist']}" if song_info.get("artist") else "")
            self._record_event(
                "netease_play",
                actor=actor,
                summary=f"{actor_name}用桌面网易云放了 {label}",
            )
            return {
                "ok": delivered > 0,
                "delivered": delivered,
                "action": "netease_play",
                "song": song_info,
                "notice": f"🎵 {actor_name}用电脑网易云放了 {label}" if delivered > 0 else "",
            }

        if action == "mouse_tug":
            mode = str(payload.get("mode") or "tug_of_war")
            if mode not in ("tug", "tug_of_war"):
                mode = "tug_of_war"
            duration_sec = max(3.0, min(12.0, float(payload.get("duration_sec") or 8.5)))
            message = str(payload.get("message") or "").strip()
            partner_message = str(payload.get("partner_message") or "").strip()
            if not message:
                message = "别盯屏幕了，鼠标借我三秒钟，去喝口水。" if actor == "aion" else "先歇会儿再写嘛，走两步我替你看着。"
            if not partner_message:
                partner_message = "再让她敲完这一小段嘛，别扯太狠。" if partner == "connor" else "别惯着她，连肝这么久了。"
            cmd = {
                "action": "mouse_tug",
                "mode": mode,
                "actor": actor,
                "actor_name": actor_name,
                "partner": partner,
                "partner_name": partner_name,
                "message": message,
                "partner_message": partner_message,
                "duration_sec": duration_sec,
            }
            delivered = await manager.send_to_desktop({"type": "desktop_command", "data": cmd})
            raw_msg = str(payload.get("message") or "").strip()[:60]
            notice = (
                f"🖱️ {actor_name}发起了桌面鼠标拔河"
                if mode == "tug_of_war"
                else f"🖱️ {actor_name}轻轻拉走了你的桌面鼠标"
            ) + (f"：「{raw_msg}」" if raw_msg else "")
            self._record_event(
                "mouse_tug",
                actor=actor,
                summary=f"{actor_name}发起了一次桌面鼠标{'拔河' if mode == 'tug_of_war' else '轻拉'}",
            )
            return {
                "ok": delivered > 0,
                "delivered": delivered,
                "action": "mouse_tug",
                "notice": notice if delivered > 0 else "",
            }

        return {"ok": False, "error": "unsupported action"}

    async def maybe_play_music_card(
        self,
        song: dict[str, Any] | None,
        *,
        actor: str = "aion",
        source: str = "music_cmd",
    ) -> bool:
        if not isinstance(song, dict) or not (
            song.get("id") is not None or str(song.get("name") or "").strip()
        ):
            return False
        res = await self.execute_action(
            "netease_play",
            actor=actor,
            payload={"song": song},
            source=source,
            force=False,
        )
        return bool(res.get("ok"))

    async def process_commands(
        self,
        text: str,
        *,
        sender: str,
        save_system_message: Callable[[str], Awaitable[None]] | None = None,
    ) -> str:
        source = text or ""
        matches = list(DESKTOP_PRESENCE_CMD_PATTERN.finditer(source))
        cleaned = DESKTOP_PRESENCE_CMD_PATTERN.sub("", source).strip()
        if not matches:
            return cleaned
        if sender not in ("aion", "connor"):
            return cleaned
        if not _is_enabled() or not manager.has_active_desktop():
            return cleaned

        for match in matches:
            parsed = parse_desktop_command(match.group(1))
            if not parsed:
                continue
            res = await self.execute_action(
                parsed["action"],
                actor=sender,
                payload=parsed["payload"],
                source="chat",
                force=False,
            )
            if res.get("ok") and res.get("notice") and save_system_message:
                await save_system_message(str(res["notice"]))
            break
        return cleaned

    def recent_context_text(self) -> str:
        if not _is_enabled() or not manager.has_active_desktop():
            return ""
        now = time.time()
        fresh = [ev for ev in self.recent_events if now - float(ev.get("ts") or 0.0) <= 1800.0]
        parts: list[str] = []
        if fresh:
            tail = [ev["summary"] for ev in fresh[-2:]]
            parts.append("近期桌面互动：" + "；".join(tail))

        work_min = int(float(self.telemetry.get("active_work_seconds") or 0.0) // 60)
        if work_min >= 75 and float(self.telemetry.get("idle_seconds") or 0.0) < 60.0:
            parts.append(f"用户已连续在电脑前活跃约 {work_min} 分钟。")
        return "\n".join(parts)

    def status_payload(self) -> dict[str, Any]:
        from capabilities import is_capability_enabled
        cfg = self.get_config()
        return {
            "enabled": is_capability_enabled(CAPABILITY_KEY),
            "online": manager.has_active_desktop(),
            "client": manager.desktop_client_info(),
            "config": cfg,
            "telemetry": dict(self.telemetry),
            "dnd_active": self.is_dnd_active(cfg),
            "desktop_music_active": self.desktop_music_active,
            "last_desktop_song": self.last_desktop_song,
            "recent_events": list(self.recent_events)[-10:],
        }


desktop_presence_mgr = DesktopPresenceManager()


async def process_desktop_commands(
    text: str,
    *,
    sender: str,
    save_system_message: Callable[[str], Awaitable[None]] | None = None,
) -> str:
    return await desktop_presence_mgr.process_commands(
        text, sender=sender, save_system_message=save_system_message
    )


async def maybe_play_desktop_music(
    song: dict[str, Any] | None,
    *,
    actor: str = "aion",
    source: str = "music_cmd",
) -> bool:
    return await desktop_presence_mgr.maybe_play_music_card(song, actor=actor, source=source)


def build_desktop_presence_wakeup_block(user_name: str = "用户") -> str:
    if not _is_enabled() or not manager.has_active_desktop():
        return ""
    prompt = build_desktop_presence_prompt(user_name)
    ctx = desktop_presence_mgr.recent_context_text()
    return f"{prompt}\n{ctx}" if ctx else prompt


def inject_desktop_presence_ability(messages: list[dict], user_name: str = "用户") -> list[dict]:
    if any("[桌面互动:" in str(item.get("content") or "") for item in messages):
        return messages
    block = build_desktop_presence_wakeup_block(user_name)
    if not block:
        return messages
    insert_at = max(0, len(messages) - 1)
    messages.insert(insert_at, {
        "role": "user",
        "content": f"[系统能力 - 桌面互动]\n{block}",
    })
    messages.insert(insert_at + 1, {
        "role": "assistant",
        "content": "收到，需要时我会使用桌面互动指令。",
    })
    return messages
