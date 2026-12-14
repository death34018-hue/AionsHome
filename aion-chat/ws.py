"""
WebSocket 连接管理器
"""

from generation_control import current_generation, generation_event

import asyncio, json, logging, time
from weakref import WeakKeyDictionary
from fastapi import WebSocket
from config import load_worldbook

log = logging.getLogger("ws")


def _offer_wechat_mode_event(event: dict) -> bool:
    """Best-effort handoff to the optional WeChat mirror side channel."""
    try:
        from wechat_mode_dispatcher import (
            extract_wechat_event_route,
            wechat_mode_dispatcher,
        )

        if extract_wechat_event_route(event) is None:
            return False
        return wechat_mode_dispatcher.offer(event)
    except Exception as exc:
        log.warning("WeChat mode event offer failed: %s", type(exc).__name__)
        return False


def _clean_private_ai_name(ai_name: str | None) -> str:
    return (ai_name or "").strip() or "AI"


def _current_private_ai_name() -> str:
    try:
        wb = load_worldbook()
    except Exception:
        return "AI"
    return _clean_private_ai_name(wb.get("ai_name"))


def _with_private_notification_sender(event: dict) -> dict:
    if event.get("type") != "msg_created" or not isinstance(event.get("data"), dict):
        return dict(event)

    data = dict(event["data"])
    enriched = dict(event)
    enriched["data"] = data
    if data.get("role") == "assistant":
        sender_name = _current_private_ai_name()
        data["sender"] = sender_name
        data["sender_name"] = sender_name
    return enriched


class ConnectionManager:
    def __init__(self):
        self.active: list[WebSocket] = []
        self.tts_clients: dict[WebSocket, dict] = {}  # {ws: {"enabled": bool, "voice": str, "can_play": bool, "active_at": float}}
        self._tts_message_clients: dict[str, WebSocket] = {}
        # Keep both speakers on one queue for the lifetime of their reply turn.
        self._tts_generation_clients = WeakKeyDictionary()
        self._tts_handoff_seq_offsets: dict[str, tuple[WebSocket, int]] = {}
        self._tts_handoff_sent: dict[str, set[int]] = {}
        self._tts_handoff_done: dict[str, bool] = {}
        self._pending_background_handoff: list[tuple[float, list[dict]]] = []
        self._tts_fallback: dict = {}  # {"enabled": bool, "voice": str} — 来自 HTTP 请求的备用 TTS 状态
        self.client_ids: dict[WebSocket, str] = {}     # {ws: client_id} — 客户端唯一标识
        self._last_sender_client_id: str | None = None  # 最后发消息的客户端 ID
        self.pet_clients: dict[WebSocket, bool] = {}    # {ws: enabled} — 在线桌宠客户端
        self.desktop_clients: dict[WebSocket, dict] = {}  # {ws: info} — 在线桌面互动客户端
        # ── 各侧用户最后活跃窗口追踪 ──
        # "private" = Aion 私聊, "chatroom:<room_id>" = 群聊/Connor 私聊
        self._aion_last_active: str = "private"        # Aion 侧：用户最后在 Aion 私聊 or 群聊
        self._connor_last_active: str | None = None    # Connor 侧：用户最后在 Connor 私聊 or 群聊的 room_id

    async def connect(self, ws: WebSocket):
        await ws.accept()
        self.active.append(ws)
        log.info("WS connected, total=%d", len(self.active))

    def disconnect(self, ws: WebSocket):
        if ws in self.active:
            self.active.remove(ws)
        self.tts_clients.pop(ws, None)
        self._tts_message_clients = {
            msg_id: owner for msg_id, owner in self._tts_message_clients.items() if owner is not ws
        }
        self._tts_handoff_seq_offsets = {
            msg_id: entry for msg_id, entry in self._tts_handoff_seq_offsets.items() if entry[0] is not ws
        }
        for generation, owner in list(self._tts_generation_clients.items()):
            if owner is ws:
                del self._tts_generation_clients[generation]
        self.client_ids.pop(ws, None)
        self.pet_clients.pop(ws, None)
        self.desktop_clients.pop(ws, None)
        log.info("WS disconnected, total=%d", len(self.active))

    def register_client_id(self, ws: WebSocket, client_id: str):
        self.client_ids[ws] = client_id

    def set_last_sender(self, client_id: str):
        self._last_sender_client_id = client_id

    def set_aion_last_active(self, target: str):
        """设置 Aion 侧用户最后活跃窗口。target: 'private' 或 'chatroom:<room_id>'"""
        self._aion_last_active = target

    def set_connor_last_active(self, room_id: str):
        """设置 Connor 侧用户最后活跃窗口（群聊或 Connor 私聊的 room_id）"""
        self._connor_last_active = room_id

    def get_aion_last_active(self) -> str:
        return self._aion_last_active

    def get_connor_last_active(self) -> str | None:
        return self._connor_last_active

    def set_pet_state(self, ws: WebSocket, enabled: bool):
        if enabled:
            self.pet_clients[ws] = True
        else:
            self.pet_clients.pop(ws, None)

    def has_active_pet(self) -> bool:
        return any(self.pet_clients.values())

    def set_desktop_state(self, ws: WebSocket, state: dict | None):
        if state:
            info = dict(state) if isinstance(state, dict) else {}
            info["updated_at"] = time.time()
            self.desktop_clients[ws] = info
        else:
            self.desktop_clients.pop(ws, None)

    def has_active_desktop(self) -> bool:
        return any(ws in self.active for ws in self.desktop_clients)

    def desktop_client_info(self) -> dict | None:
        latest: dict | None = None
        for ws, info in self.desktop_clients.items():
            if ws not in self.active:
                continue
            if latest is None or float(info.get("updated_at") or 0) >= float(latest.get("updated_at") or 0):
                latest = dict(info)
        return latest

    async def send_to_desktop(self, data: dict) -> int:
        payload = json.dumps(generation_event(data), ensure_ascii=False)
        sent = 0
        for ws in list(self.desktop_clients.keys()):
            if ws not in self.active:
                self.desktop_clients.pop(ws, None)
                continue
            try:
                await asyncio.wait_for(ws.send_text(payload), timeout=2.0)
                sent += 1
            except Exception as e:
                log.warning("WS send_to_desktop failed: %s", e)
                self._drop_dead_ws(ws)
        return sent

    async def send_to_client(self, client_id: str, data: dict) -> bool:
        data = generation_event(data)
        """定向推送消息到指定 client_id 的客户端"""
        msg = json.dumps(data, ensure_ascii=False)
        sent = False
        for ws, cid in list(self.client_ids.items()):
            if cid == client_id:
                try:
                    await ws.send_text(msg)
                    sent = True
                except Exception as e:
                    log.warning("WS send_to_client failed: %s", e)
        return sent

    async def send_to_last_sender(self, data: dict):
        """推送消息到最后发消息的客户端"""
        if self._last_sender_client_id:
            await self.send_to_client(self._last_sender_client_id, data)

    def set_tts_state(
        self,
        ws: WebSocket,
        enabled: bool,
        voice: str = "",
        *,
        can_play: bool = True,
        active_at: float | None = None,
    ):
        if enabled and voice:
            self.tts_clients[ws] = {
                "enabled": True,
                "voice": voice,
                "can_play": bool(can_play),
                "active_at": active_at if active_at is not None else time.time(),
            }
        else:
            # Keep playback presence for optional voice clips even with full TTS off.
            self.tts_clients[ws] = {"enabled": False, "voice": voice,
                "can_play": bool(can_play), "active_at": active_at if active_at is not None else time.time()}

    def set_tts_fallback(self, enabled: bool, voice: str = ""):
        """从 HTTP 请求更新备用 TTS 状态（当 WS tts_state 未送达时的保底）"""
        if enabled and voice:
            self._tts_fallback = {"enabled": True, "voice": voice}
        else:
            self._tts_fallback = {}

    def any_tts_enabled(self) -> bool:
        if any(c.get("enabled") and c.get("can_play", True) for c in self.tts_clients.values()):
            return True
        return bool(self._tts_fallback.get("enabled"))

    def get_tts_voice(self) -> str | None:
        for _, c in self._sorted_tts_clients():
            if c.get("enabled") and c.get("can_play", True):
                return c.get("voice")
        if self._tts_fallback.get("enabled"):
            return self._tts_fallback.get("voice")
        return None

    def _sorted_tts_clients(self) -> list[tuple[WebSocket, dict]]:
        return sorted(
            list(self.tts_clients.items()),
            key=lambda item: float(item[1].get("active_at") or 0),
            reverse=True,
        )

    def _select_tts_client(self) -> tuple[WebSocket, dict] | None:
        for ws, state in self._sorted_tts_clients():
            if ws in self.active and state.get("enabled") and state.get("can_play", True):
                return ws, state
        return None

    def _drop_dead_ws(self, ws: WebSocket) -> None:
        if ws in self.active:
            self.active.remove(ws)
        self.tts_clients.pop(ws, None)
        self._tts_message_clients = {
            msg_id: owner for msg_id, owner in self._tts_message_clients.items() if owner is not ws
        }
        self._tts_handoff_seq_offsets = {
            msg_id: entry for msg_id, entry in self._tts_handoff_seq_offsets.items() if entry[0] is not ws
        }
        for generation, owner in list(self._tts_generation_clients.items()):
            if owner is ws:
                del self._tts_generation_clients[generation]
        self.client_ids.pop(ws, None)
        self.pet_clients.pop(ws, None)
        self.desktop_clients.pop(ws, None)

    @staticmethod
    def _remember_bounded(mapping: dict, key: str, value, limit: int = 256):
        mapping[key] = value
        while len(mapping) > limit:
            mapping.pop(next(iter(mapping)))

    def _find_android_push_ws(self) -> WebSocket | None:
        best_ws = None
        best_score = (-1.0, -1)
        for idx, ws in enumerate(self.active):
            if not self.client_ids.get(ws, "").startswith("android-push:"):
                continue
            active_at = float((self.tts_clients.get(ws) or {}).get("active_at") or 0)
            score = (active_at, idx)
            if score > best_score:
                best_score = score
                best_ws = ws
        return best_ws

    async def handoff_tts_to_background(self, source_ws: WebSocket | None, items: list[dict]) -> bool:
        if not isinstance(items, list) or not items:
            return False
        valid_items = [item for item in items if isinstance(item, dict) and str(item.get("msg_id") or "").strip()]
        if not valid_items:
            return False

        push_ws = self._find_android_push_ws()
        now = time.time()
        if push_ws is None:
            self._pending_background_handoff = [
                (ts, pending) for ts, pending in self._pending_background_handoff if now - ts <= 15.0
            ]
            self._pending_background_handoff.append((now, valid_items))
            if len(self._pending_background_handoff) > 8:
                self._pending_background_handoff = self._pending_background_handoff[-8:]
            return False

        if source_ws is not None:
            for generation, owner in list(self._tts_generation_clients.items()):
                if owner is source_ws:
                    self._tts_generation_clients[generation] = push_ws

        push_state = dict(self.tts_clients.get(push_ws) or {})
        src_state = (self.tts_clients.get(source_ws) or {}) if source_ws is not None else {}
        self.tts_clients[push_ws] = {
            "enabled": bool(push_state.get("enabled") or src_state.get("enabled", False)),
            "voice": push_state.get("voice") or src_state.get("voice", ""),
            "can_play": True,
            "active_at": max(
                float(push_state.get("active_at") or 0),
                float(src_state.get("active_at") or 0),
                now,
            ),
        }

        target_client_id = self.client_ids.get(push_ws, "")
        for item in valid_items:
            msg_id = str(item.get("msg_id") or "").strip()
            raw_chunks = [c for c in (item.get("chunks") or []) if isinstance(c, dict) and str(c.get("url") or "").strip()]
            parsed_chunks: list[tuple[int, str, str]] = []
            for c in raw_chunks:
                try:
                    c_seq = int(c.get("seq"))
                except (TypeError, ValueError):
                    continue
                parsed_chunks.append((c_seq, str(c.get("url")), str(c.get("text") or "")))
            parsed_chunks.sort(key=lambda entry: entry[0])

            existing_entry = self._tts_handoff_seq_offsets.get(msg_id)
            if existing_entry and existing_entry[0] is push_ws:
                offset = existing_entry[1]
            else:
                raw_base = item.get("base_seq")
                if raw_base is not None:
                    try:
                        offset = max(0, int(raw_base))
                    except (TypeError, ValueError):
                        offset = parsed_chunks[0][0] if parsed_chunks else 0
                else:
                    offset = parsed_chunks[0][0] if parsed_chunks else 0
                offset = max(0, offset)
                self._remember_bounded(self._tts_handoff_seq_offsets, msg_id, (push_ws, offset))

            self._remember_bounded(self._tts_message_clients, msg_id, push_ws)
            sent_seqs = self._tts_handoff_sent.get(msg_id)
            if sent_seqs is None:
                sent_seqs = set()
                self._remember_bounded(self._tts_handoff_sent, msg_id, sent_seqs)

            for orig_seq, url, text_str in parsed_chunks:
                mapped_seq = orig_seq - offset
                if mapped_seq < 0 or mapped_seq in sent_seqs:
                    continue
                payload = generation_event({
                    "type": "tts_chunk",
                    "data": {
                        "msg_id": msg_id,
                        "seq": mapped_seq,
                        "url": url,
                        "text": text_str,
                        "expressive": True,
                        "created_at": time.time(),
                        "target_client_id": target_client_id,
                    },
                })
                try:
                    await push_ws.send_text(json.dumps(payload, ensure_ascii=False))
                    sent_seqs.add(mapped_seq)
                except Exception as e:
                    log.warning("WS handoff tts_chunk failed: %s", e)
                    self._drop_dead_ws(push_ws)
                    return False

            if bool(item.get("finished")) and not self._tts_handoff_done.get(msg_id):
                done_payload = generation_event({
                    "type": "tts_done",
                    "data": {
                        "msg_id": msg_id,
                        "created_at": time.time(),
                        "target_client_id": target_client_id,
                    },
                })
                try:
                    await push_ws.send_text(json.dumps(done_payload, ensure_ascii=False))
                    self._remember_bounded(self._tts_handoff_done, msg_id, True)
                    self._tts_message_clients.pop(msg_id, None)
                except Exception as e:
                    log.warning("WS handoff tts_done failed: %s", e)
                    self._drop_dead_ws(push_ws)
                    return False
        return True

    async def flush_pending_background_handoff(self, ws: WebSocket) -> None:
        if not self.client_ids.get(ws, "").startswith("android-push:") or not self._pending_background_handoff:
            return
        now = time.time()
        pending_batches = [
            items for ts, items in self._pending_background_handoff if now - ts <= 15.0
        ]
        self._pending_background_handoff.clear()
        for items in pending_batches:
            await self.handoff_tts_to_background(None, items)

    async def send_tts_event(self, data: dict):
        data = generation_event(data)
        event_data = data.get("data") or {}
        expressive = bool(event_data.get("expressive"))
        msg_id = event_data.get("msg_id", "")
        message_owner = self._tts_message_clients.get(msg_id)
        owner = message_owner
        generation = current_generation()
        if owner is None and generation is not None:
            owner = self._tts_generation_clients.get(generation)
        candidates = self._sorted_tts_clients()
        # Keep every segment and its completion marker on one playback queue.
        # tts_done means synthesis finished, not playback. A focus change between
        # the two speakers must not move the second reply to another phone player.
        candidates.sort(key=lambda item: item[0] is not owner)
        for ws, state in candidates:
            if ws not in self.active or not state.get("can_play", True):
                continue
            # The Android service can finish its current message while the newly
            # foregrounded page publishes its own autoplay setting.
            native_continuation = ws is message_owner and self.client_ids.get(ws, "").startswith("android-push:")
            if not (expressive or state.get("enabled") or native_continuation):
                continue
            payload = json.loads(json.dumps(data, ensure_ascii=False))
            if isinstance(payload.get("data"), dict):
                payload["data"]["target_client_id"] = self.client_ids.get(ws, "")
            handoff_entry = self._tts_handoff_seq_offsets.get(msg_id) if msg_id else None
            mapped_seq_to_record: int | None = None
            is_handoff_done = False
            if handoff_entry and handoff_entry[0] is ws:
                offset = handoff_entry[1]
                event_type = payload.get("type")
                if event_type == "tts_chunk" and isinstance(payload.get("data"), dict) and payload["data"].get("seq") is not None:
                    try:
                        orig_seq = int(payload["data"]["seq"])
                    except (TypeError, ValueError):
                        orig_seq = -1
                    mapped_seq = orig_seq - offset
                    if mapped_seq < 0 or mapped_seq in self._tts_handoff_sent.get(msg_id, ()):
                        return payload
                    payload["data"]["seq"] = mapped_seq
                    payload["data"]["expressive"] = True
                    mapped_seq_to_record = mapped_seq
                elif event_type == "tts_done":
                    if self._tts_handoff_done.get(msg_id):
                        self._tts_message_clients.pop(msg_id, None)
                        return payload
                    is_handoff_done = True

            try:
                await ws.send_text(json.dumps(payload, ensure_ascii=False))
                if generation is not None:
                    self._tts_generation_clients[generation] = ws
                if mapped_seq_to_record is not None:
                    sent_seqs = self._tts_handoff_sent.get(msg_id)
                    if sent_seqs is None:
                        sent_seqs = set()
                        self._remember_bounded(self._tts_handoff_sent, msg_id, sent_seqs)
                    sent_seqs.add(mapped_seq_to_record)
                if is_handoff_done:
                    self._remember_bounded(self._tts_handoff_done, msg_id, True)
                if msg_id and data.get("type") == "tts_chunk":
                    self._remember_bounded(self._tts_message_clients, msg_id, ws)
                elif data.get("type") == "tts_done":
                    self._tts_message_clients.pop(msg_id, None)
                return payload
            except Exception as e:
                log.warning("WS send_tts_event failed: %s", e)
                if ws in self.active:
                    self.active.remove(ws)
                self.tts_clients.pop(ws, None)
                self._tts_message_clients = {
                    mid: owner for mid, owner in self._tts_message_clients.items() if owner is not ws
                }
                self._tts_handoff_seq_offsets = {
                    mid: entry for mid, entry in self._tts_handoff_seq_offsets.items() if entry[0] is not ws
                }
                for generation, owner in list(self._tts_generation_clients.items()):
                    if owner is ws:
                        del self._tts_generation_clients[generation]
                self.client_ids.pop(ws, None)
        if data.get("type") == "tts_done":
            self._tts_message_clients.pop(msg_id, None)
        log.debug("TTS event dropped because no playable client is active: %s", data.get("type"))

    async def broadcast(self, data: dict, exclude: WebSocket = None, *, expressive_autoplay: bool = False):
        if data.get("type") == "debug" and not data["data"].get("provider"):
            try:
                from system_logs import enrich_debug
                data = {**data, "data": enrich_debug(data["data"])}
            except Exception:
                log.exception("Unable to enrich AI system log")
        # Diagnostics must also arrive after a generation has been stopped.
        if data.get("type") != "system_log":
            data = generation_event(data)
        from expressive_voice import prepare_message, start_message
        await prepare_message(data)
        proactive_changed = False
        autonomy_changed = False
        try:
            from proactive_companionship import process_visible_message_event
            data, proactive_changed = await process_visible_message_event(data)
        except Exception as exc:
            log.warning("proactive companionship event hook failed: %s", type(exc).__name__)
        try:
            from autonomy_state import process_persona_message_event
            data, autonomy_changed = await process_persona_message_event(data)
        except Exception as exc:
            log.warning("autonomy state event hook failed: %s", type(exc).__name__)
        payload = _with_private_notification_sender(data)
        if "sync_seq" not in payload:
            try:
                from sync_events import attach_sync_seq, is_sync_event_type, persist_sync_event
                if is_sync_event_type(str(payload.get("type") or "")):
                    payload = attach_sync_seq(payload, await persist_sync_event(payload))
            except Exception as e:
                # Live delivery remains available while startup migrations or a
                # transient SQLite lock are being resolved.
                log.warning("sync event persistence failed: %s", type(e).__name__)
        try:
            _offer_wechat_mode_event(payload)
        except Exception as exc:
            # The WeChat mirror is strictly a side channel: even a broken hook
            # must never interrupt the original WebSocket delivery path.
            log.warning("WeChat mode event hook failed: %s", type(exc).__name__)
        msg = json.dumps(payload, ensure_ascii=False)
        msg_type = payload.get("type", "unknown")
        targets = [ws for ws in self.active.copy() if ws is not exclude]
        sent = 0
        failed = 0

        async def _deliver(ws: WebSocket):
            try:
                await asyncio.wait_for(ws.send_text(msg), timeout=2.0)
                return True
            except Exception as e:
                log.warning("WS send failed: %s", e)
                if ws in self.active:
                    self.active.remove(ws)
                return False

        if targets:
            results = await asyncio.gather(*(_deliver(ws) for ws in targets))
            sent = sum(1 for ok in results if ok)
            failed = len(results) - sent
        log.info("broadcast type=%s sent=%d failed=%d total_clients=%d",
                 msg_type, sent, failed, len(self.active))
        start_message(data, self, autoplay=expressive_autoplay)
        try:
            from sentinel_dispatch import observe_message_event
            observe_message_event(data)
        except Exception as exc:
            log.warning("Sentinel side hook failed: %s", type(exc).__name__)
        if proactive_changed:
            try:
                from proactive_companionship import proactive_status_event
                await self.broadcast(await proactive_status_event())
            except Exception as exc:
                log.warning("proactive companionship status broadcast failed: %s", type(exc).__name__)
        if autonomy_changed:
            try:
                from autonomy_state import autonomy_status_payload
                await self.broadcast({"type": "autonomy_state_changed", "data": await autonomy_status_payload()})
            except Exception as exc:
                log.warning("autonomy status broadcast failed: %s", type(exc).__name__)


manager = ConnectionManager()
