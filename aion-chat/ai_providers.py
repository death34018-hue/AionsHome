"""
AI 模型调用：硅基流动 / Gemini 流式 + 多模态消息构建
"""

import json, base64, mimetypes, asyncio, shutil, subprocess, os, re, sys, time, uuid
from collections import OrderedDict
from functools import lru_cache
import contextlib
from contextlib import aclosing, nullcontext
from pathlib import Path
from threading import Lock

from generation_control import own_stream, own_process
from system_logs import logged_ai_call, record_cli_prompt, record_sent_messages

import httpx
import tempfile
import hashlib
import io

from config import get_key, MODELS, UPLOADS_DIR, ALBUM_IMAGES_DIR, CODEX_UPLOADS_DIR, SCREENSHOTS_DIR, SETTINGS, get_sentinel_config, DATA_DIR, resolve_model_key, is_model_deprecated
from codex_app_server import (
    CodexAppServerEvent,
    build_codex_app_server_command,
    delete_codex_thread,
    stream_codex_app_server,
)
from codex_chat_profile import prepare_chat_model_catalog
import antigravity_cli
import antigravity_acp
from config import antigravity_model_supports_audio, antigravity_model_supports_video
from config import VERTEX_CREDENTIALS_PATH
from stream_safety import StreamActivity

# CLI 状态前缀：yield 此前缀的 chunk 会被 _bg_generate 拦截为状态事件，不送入 TTS 和正文
CLI_STATUS_PREFIX = "\x00CLI_STATUS:"
_ANTIGRAVITY_DEFAULT_PRINT_TIMEOUT = "10m"
# Let agy's own 10m deadline (+30s transport cleanup) report first. Its
# upstream can stay idle for 5m before retrying; a 5m app cutoff races it.
_ANTIGRAVITY_CHAT_IDLE_TIMEOUT = 660.0
_ANTIGRAVITY_PRINT_TIMEOUT_RE = re.compile(r"\d+(?:ms|s|m|h)?")
MODEL_RAW_RESPONSE_DIR = DATA_DIR / "model_raw_responses"
MODEL_RAW_RESPONSE_RETENTION_SECONDS = 3 * 24 * 60 * 60
THINK_TAG_OPEN = "<think>"
THINK_TAG_CLOSE = "</think>"
_THINK_TAG_RE = re.compile(r"<think>([\s\S]*?)</think>", re.IGNORECASE)


def _tag_prefix_suffix_len(text: str, tag: str) -> int:
    max_len = min(len(text), len(tag) - 1)
    for size in range(max_len, 0, -1):
        if tag.startswith(text[-size:]):
            return size
    return 0


def extract_think_tag_reasoning(text: str, existing_reasoning: str = "") -> tuple[str, str]:
    """Move standard <think>...</think> blocks from visible text into reasoning."""
    original = text or ""
    existing = (existing_reasoning or "").strip()
    if not original or not _THINK_TAG_RE.search(original):
        return original, existing

    reasoning_parts: list[str] = []

    def _remove(match: re.Match) -> str:
        inner = (match.group(1) or "").strip()
        if inner:
            reasoning_parts.append(inner)
        return "\n\n"

    visible = _THINK_TAG_RE.sub(_remove, original)
    visible = re.sub(r"[ \t]+\n", "\n", visible)
    visible = re.sub(r"\n[ \t]+", "\n", visible)
    visible = re.sub(r"\n{3,}", "\n\n", visible).strip()
    extracted = "\n\n".join(part for part in reasoning_parts if part).strip()
    reasoning = "\n\n".join(part for part in (existing, extracted) if part).strip()
    return visible, reasoning


class ThinkTagReasoningFilter:
    """Streaming filter for relay providers that send reasoning as <think> tags."""

    def __init__(self, meta: dict | None = None):
        self.meta = meta
        self.pending = ""
        self.in_think = False

    def _append_reasoning(self, text: str) -> None:
        if self.meta is None or not text:
            return
        current = str(self.meta.get("reasoning_content") or "")
        self.meta["reasoning_content"] = current + text

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""

        buf = self.pending + str(chunk)
        self.pending = ""
        out: list[str] = []

        while buf:
            lower = buf.lower()
            if self.in_think:
                close_idx = lower.find(THINK_TAG_CLOSE)
                if close_idx >= 0:
                    self._append_reasoning(buf[:close_idx])
                    buf = buf[close_idx + len(THINK_TAG_CLOSE):]
                    self.in_think = False
                    continue

                keep = _tag_prefix_suffix_len(lower, THINK_TAG_CLOSE)
                if keep:
                    self._append_reasoning(buf[:-keep])
                    self.pending = buf[-keep:]
                else:
                    self._append_reasoning(buf)
                break

            open_idx = lower.find(THINK_TAG_OPEN)
            if open_idx >= 0:
                out.append(buf[:open_idx])
                buf = buf[open_idx + len(THINK_TAG_OPEN):]
                self.in_think = True
                continue

            keep = _tag_prefix_suffix_len(lower, THINK_TAG_OPEN)
            if keep:
                out.append(buf[:-keep])
                self.pending = buf[-keep:]
            else:
                out.append(buf)
            break

        return "".join(out)

    def flush(self) -> str:
        pending = self.pending
        self.pending = ""
        if not pending:
            return ""
        if self.in_think:
            self._append_reasoning(pending)
            return ""
        return pending


def _decode_relay_body(body: bytes) -> str:
    return (body or b"").decode("utf-8", errors="replace")


def _openai_sse_data(line: str) -> str | None:
    if not line.startswith("data:"):
        return None
    return line.split(":", 1)[1].strip()


# Gemini CLI 内部思考/工具痕迹清洗：
# Gemini 3 在 agent 模式下处理图片时，可能把内部思考链（image_description / thought / Footnote / 系统指令）
# 混进 assistant 消息正文里。这些片段需要在交付给前端/记忆/TTS 之前剥掉，只保留真正的回复。
_GEMINI_CLI_NOISE_PATTERNS = [
    # <image_description>...</image_description>
    re.compile(r'<image_description>[\s\S]*?</image_description>', re.IGNORECASE),
    # <thought>...</thought> 以及 <step:NN>thought ... </step:NN>thought 这种带后缀的变体
    re.compile(r'<thought>[\s\S]*?</thought>', re.IGNORECASE),
    re.compile(r'<[^<>\n]{0,40}>thought[\s\S]*?</[^<>\n]{0,40}>thought', re.IGNORECASE),
    # Footnote{...} / Footnote {content: ...} 形式的对象序列化
    re.compile(r'Footnote\s*\{[\s\S]*?\}\s*', re.IGNORECASE),
    # 残留的整行系统/agent 指令
    re.compile(r'^.*CRITICAL INSTRUCTION\s*\d+\s*:.*$', re.IGNORECASE | re.MULTILINE),
    re.compile(r'^.*Currently no further tools are needed.*$', re.IGNORECASE | re.MULTILINE),
]
_LEADING_CLI_ROLE_HEADER_RE = re.compile(r'^\s*\[(?:Assistant|Model|AI|Aion)\]\s*', re.IGNORECASE)


def _antigravity_print_timeout(meta: dict | None) -> str:
    if not isinstance(meta, dict):
        return _ANTIGRAVITY_DEFAULT_PRINT_TIMEOUT
    value = str(meta.get("antigravity_print_timeout") or "").strip()
    if value and _ANTIGRAVITY_PRINT_TIMEOUT_RE.fullmatch(value):
        return value
    return _ANTIGRAVITY_DEFAULT_PRINT_TIMEOUT


def model_chat_idle_timeout(model_key: str) -> float | None:
    """Override only AGY's chat idle deadline; keep the shared total limit."""
    if not model_key:
        return None
    cfg = MODELS.get(resolve_model_key(model_key), {})
    return _ANTIGRAVITY_CHAT_IDLE_TIMEOUT if cfg.get('provider') in ('antigravity_cli', 'antigravity_acp') else None


def _strip_gemini_cli_noise(text: str) -> str:
    """去除 Gemini CLI agent 模式下泄漏到正文里的思考/工具痕迹。"""
    if not text:
        return text
    cleaned = text
    for pat in _GEMINI_CLI_NOISE_PATTERNS:
        cleaned = pat.sub('', cleaned)
    cleaned = _LEADING_CLI_ROLE_HEADER_RE.sub('', cleaned, count=1)
    # 去除被裁出来后可能剩下的多余空行
    cleaned = re.sub(r'\n{3,}', '\n\n', cleaned)
    return cleaned.strip()


def _extract_gemini_cli_report_error(stderr_text: str) -> tuple[str | None, str | None]:
    """从 Gemini CLI 的临时错误报告里提炼核心错误，并保留报告路径。"""
    if not stderr_text:
        return None, None
    if "UNSUPPORTED_CLIENT" in stderr_text or "IneligibleTierError" in stderr_text:
        return (
            "Gemini CLI 的个人免费/Pro/Ultra 通路已被 Google 停止服务，"
            "当前账号需要改用项目里的 AGY-3.1pro（Antigravity CLI）线路。",
            None,
        )
    match = re.search(r"Full report available at:\s*(.+?\.json)", stderr_text)
    if not match:
        return None, None
    report_path = Path(match.group(1).strip())
    try:
        payload = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, str(report_path)
    err_msg = payload.get("error", {}).get("message")
    cleaned = err_msg.strip() if isinstance(err_msg, str) and err_msg.strip() else None
    return cleaned, str(report_path)


# 流式状态机：噪音块开始 → 闭合 token 列表
# key 是开始触发器（不区分大小写），value 是对应的闭合 token
_NOISE_BLOCK_TRIGGERS = [
    ('<image_description>', '</image_description>'),
    ('<thought>', '</thought>'),
    ('Footnote{', '}'),
    ('Footnote {', '}'),
]
# 行级噪音前缀：整行命中即丢弃
_NOISE_LINE_PREFIXES = (
    'CRITICAL INSTRUCTION',
    'Currently no further tools',
)
# 用于检测 chunk 末尾"可能是噪音开头前缀"的最大窥探长度
_MAX_TRIGGER_LEN = max(len(t[0]) for t in _NOISE_BLOCK_TRIGGERS)


class GeminiCliNoiseFilter:
    """跨 chunk 状态机：检测到噪音标签开始就进入屏蔽态，缓冲后续内容直到对应闭合 token 出现，
    整段噪音直接丢弃。同时识别 'Footnote{' / '<image_description>' 等被切到 chunk 中间的情况。"""

    def __init__(self):
        self.pending = ""        # 暂存可能是触发器开头的尾部碎片
        self.in_block = False    # 当前是否在噪音块内
        self.close_token = ""    # 当前噪音块的闭合 token

    def feed(self, chunk: str) -> str:
        """喂入新 chunk，返回可安全 yield 的干净文本（可能为空）。"""
        if not chunk:
            return ""
        buf = self.pending + chunk
        self.pending = ""
        out_parts: list[str] = []

        i = 0
        n = len(buf)
        while i < n:
            if self.in_block:
                # 在噪音块内：找闭合 token
                idx = buf.find(self.close_token, i)
                if idx == -1:
                    # 闭合还没到，整段丢弃，保留尾部 close_token-1 长度防截断
                    keep = max(0, n - len(self.close_token) + 1)
                    if keep > i:
                        # 中间部分全丢，但保留尾部进 pending 等下次拼接
                        self.pending = buf[keep:]
                    else:
                        self.pending = buf[i:]
                    return "".join(out_parts)
                # 跳过整个噪音块（包括闭合 token）
                i = idx + len(self.close_token)
                self.in_block = False
                self.close_token = ""
                continue

            # 不在噪音块：找最近的触发器
            best_pos = -1
            best_trigger = None
            best_close = None
            lower_buf = buf.lower()
            for trigger, close in _NOISE_BLOCK_TRIGGERS:
                pos = lower_buf.find(trigger.lower(), i)
                if pos != -1 and (best_pos == -1 or pos < best_pos):
                    best_pos = pos
                    best_trigger = trigger
                    best_close = close

            if best_pos == -1:
                # 没有触发器，但末尾可能是触发器的前缀（被切断），保留进 pending
                tail_start = max(i, n - _MAX_TRIGGER_LEN + 1)
                # 检查 buf[tail_start:n] 是否是某个触发器的前缀
                tail = buf[tail_start:].lower()
                is_potential_prefix = False
                for trigger, _ in _NOISE_BLOCK_TRIGGERS:
                    tl = trigger.lower()
                    for k in range(1, min(len(tl), len(tail)) + 1):
                        if tl.startswith(tail[-k:]):
                            is_potential_prefix = True
                            break
                    if is_potential_prefix:
                        break
                if is_potential_prefix and tail_start > i:
                    out_parts.append(buf[i:tail_start])
                    self.pending = buf[tail_start:]
                else:
                    out_parts.append(buf[i:])
                break

            # 输出触发器之前的干净部分
            if best_pos > i:
                out_parts.append(buf[i:best_pos])
            # 进入噪音块
            self.in_block = True
            self.close_token = best_close
            i = best_pos + len(best_trigger)

        cleaned = "".join(out_parts)
        # 行级噪音前缀过滤
        if cleaned and any(p in cleaned for p in _NOISE_LINE_PREFIXES):
            lines = cleaned.split('\n')
            kept = [ln for ln in lines if not any(p in ln for p in _NOISE_LINE_PREFIXES)]
            cleaned = '\n'.join(kept)
        return cleaned

    def flush(self) -> str:
        """流结束时调用，返回 pending 中残留的安全内容。"""
        if self.in_block:
            # 噪音块未闭合，全部丢弃
            self.pending = ""
            self.in_block = False
            return ""
        out = self.pending
        self.pending = ""
        return out


def _attachment_file_ref(att) -> str:
    if isinstance(att, str):
        return att.strip()
    if isinstance(att, dict):
        att_type = str(att.get("type") or "").strip()
        if att_type in {"link_preview", "xhs_note_card", "autonomy_activity_card", "taobao_trip", "music", "luckin_payment", "wish_fulfillment", "date_summary", "usage"}:
            return ""
        url = att.get("url")
        return url.strip() if isinstance(url, str) else ""
    return ""


def _resolve_attachment_path(att) -> Path | None:
    """根据附件 URL 路径解析到本地文件"""
    att = _attachment_file_ref(att)
    if not att:
        return None
    if att.startswith('/qq-media/'):
        # Private QQ worker files: this reference is not an HTTP static route.
        name = att[len('/qq-media/'):]
        if not re.fullmatch(r'[a-zA-Z0-9_-]+\.jpg', name):
            return None
        return Path(__file__).resolve().parent / 'data/qq_social/media' / name
    if att.startswith("/cr-uploads/"):
        # /cr-uploads/2026-05-07/xxx.jpg → CODEX_UPLOADS_DIR/2026-05-07/xxx.jpg
        rel = att[len("/cr-uploads/"):]
        return CODEX_UPLOADS_DIR / rel
    elif att.startswith("/uploads/album/"):
        return ALBUM_IMAGES_DIR / Path(att).name
    elif att.startswith("/uploads/"):
        return UPLOADS_DIR / att[len("/uploads/"):]
    elif att.startswith("/screenshots/"):
        return SCREENSHOTS_DIR / att[len("/screenshots/"):]
    else:
        # fallback: 只取文件名去主 uploads 找
        return UPLOADS_DIR / Path(att).name


def prepare_image_context_attachment(attachment) -> str:
    """Cache a small viewing copy shared by API and CLI chat providers."""
    from PIL import Image, ImageOps

    original_url = _attachment_file_ref(attachment)
    source = _resolve_attachment_path(attachment)
    if not source or not source.is_file():
        return original_url
    try:
        stat = source.stat()
        identity = f'{source.resolve()}:{stat.st_mtime_ns}:{stat.st_size}:1280-80-v1'
        filename = hashlib.sha256(identity.encode()).hexdigest() + '.jpg'
        directory = UPLOADS_DIR / 'image-context'
        destination = directory / filename
        url = '/uploads/image-context/' + filename
        if destination.is_file():
            return url
        with Image.open(source) as image:
            image = ImageOps.exif_transpose(image).convert('RGBA')
            image.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
            background = Image.new('RGB', image.size, 'white')
            background.paste(image, mask=image.getchannel('A'))
        while True:
            output = io.BytesIO()
            background.save(output, 'JPEG', quality=80, optimize=True)
            if output.tell() <= 350 * 1024:
                break
            scale = 0.9 * (350 * 1024 / output.tell()) ** 0.5
            background = background.resize(
                tuple(max(1, int(size * scale)) for size in background.size), Image.Resampling.LANCZOS)
        directory.mkdir(parents=True, exist_ok=True)
        # Atomic publication keeps simultaneous readers away from partial JPEGs.
        with tempfile.NamedTemporaryFile(dir=directory, suffix='.tmp', delete=False) as temp:
            pending = Path(temp.name)
            temp.write(output.getvalue())
        try:
            pending.replace(destination)
        finally:
            pending.unlink(missing_ok=True)
        return url
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        print(f'[image_context] 图片压缩失败（{type(exc).__name__}）')
        return original_url


def _ensure_gemini_accessible(fpath: Path) -> Path:
    """如果文件在 Connor-Codex/uploads/ 下（Gemini CLI 无权访问），
    则复制一份到 data/uploads/ 并返回新路径；否则原样返回。"""
    try:
        fpath.resolve().relative_to(CODEX_UPLOADS_DIR.resolve())
    except ValueError:
        return fpath  # 不在 CR 目录下，无需处理
    dest = UPLOADS_DIR / fpath.name
    if not dest.exists():
        shutil.copy2(fpath, dest)
    return dest


# ── 多模态消息构建 ────────────────────────────────
def _parse_message_attachments(raw) -> list:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw else []
        except Exception:
            return []
    return list(raw) if isinstance(raw, list) else []


def _is_audio_attachment(att) -> bool:
    if isinstance(att, dict) and att.get("type") == "voice":
        return True
    fpath = _resolve_attachment_path(att)
    if not fpath:
        return False
    return _attachment_mime_type(att, fpath).startswith("audio/")


def _is_video_attachment(att) -> bool:
    if isinstance(att, dict) and att.get("type") == "voice":
        return False
    if isinstance(att, dict) and att.get("type") == "video_clip":
        return True
    fpath = _resolve_attachment_path(att)
    if not fpath:
        return False
    return _attachment_mime_type(att, fpath).startswith("video/")


def filter_audio_attachments_for_model(messages: list, *, include_audio: bool) -> list:
    """按模型能力裁掉音频附件，不修改调用方传入的消息。"""
    result = []
    for message in messages:
        copied = dict(message)
        attachments = _parse_message_attachments(copied.get("attachments", []))
        if not include_audio and attachments:
            copied["attachments"] = [
                att for att in attachments if not _is_audio_attachment(att)
            ]
        result.append(copied)
    return result


def filter_video_attachments_for_model(messages: list, *, include_video: bool) -> list:
    """按模型能力裁掉视频附件；若用户消息只剩空文本，补一句提示以免空消息报错。"""
    result = []
    for message in messages:
        copied = dict(message)
        attachments = _parse_message_attachments(copied.get("attachments", []))
        if not include_video and attachments:
            filtered = [att for att in attachments if not _is_video_attachment(att)]
            removed_video = len(filtered) < len(attachments)
            copied["attachments"] = filtered
            if (
                removed_video
                and copied.get("role") == "user"
                and not str(copied.get("content") or "").strip()
                and not filtered
            ):
                copied["content"] = "[用户发送了一段视频，当前模型不支持直接观看视频]"
        result.append(copied)
    return result


def _openai_input_audio_format(fpath: Path, mime: str) -> str:
    """返回 OpenAI input_audio 接受的格式；不支持的源格式不内联。"""
    suffix = fpath.suffix.lower()
    if suffix in {".wav", ".wave"} or mime in {"audio/wav", "audio/x-wav"}:
        return "wav"
    if suffix == ".mp3" or mime in {"audio/mpeg", "audio/mp3"}:
        return "mp3"
    return ""


def _attachment_mime_type(att, fpath: Path) -> str:
    mime = mimetypes.guess_type(str(fpath))[0] or "application/octet-stream"
    if isinstance(att, dict) and att.get("type") == "voice":
        # Browser audio-only recordings share containers/extensions with video.
        return {".webm": "audio/webm", ".mp4": "audio/mp4"}.get(fpath.suffix.lower(), mime)
    return mime


def _openai_input_audio(fpath: Path, mime: str) -> dict:
    audio_format = _openai_input_audio_format(fpath, mime)
    if audio_format:
        data = fpath.read_bytes()
    else:
        ffmpeg = shutil.which('ffmpeg')
        if not ffmpeg:
            raise ValueError('此音频格式需要 FFmpeg 转为 WAV，请安装 FFmpeg 并加入 PATH 后重启服务')
        result = subprocess.run(
            [ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-i', str(fpath),
             '-vn', '-c:a', 'pcm_s16le', '-f', 'wav', 'pipe:1'],
            capture_output=True, timeout=30,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        if result.returncode or not result.stdout:
            raise ValueError('音频转换失败，请重新录音或上传 WAV/MP3 文件')
        data, audio_format = result.stdout, 'wav'
    return {"data": base64.b64encode(data).decode(), "format": audio_format}


def build_multimodal_messages(history: list, *, include_audio: bool = False, include_video: bool = False):
    """将带附件的历史记录转换为 OpenAI 兼容多模态格式"""
    result = []
    for m in history:
        attachments = m.get("attachments", [])
        if isinstance(attachments, str):
            try: attachments = json.loads(attachments) if attachments else []
            except: attachments = []
        if attachments and m["role"] == "user":
            parts = []
            if m["content"]:
                parts.append({"type": "text", "text": m["content"]})
            has_file_parts = False
            for att in attachments:
                fpath = _resolve_attachment_path(att)
                if fpath and fpath.exists():
                    mime = _attachment_mime_type(att, fpath)
                    if mime.startswith("image/"):
                        b64 = base64.b64encode(fpath.read_bytes()).decode()
                        parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
                        has_file_parts = True
                    elif mime.startswith("audio/"):
                        if include_audio:
                            parts.append({
                                "type": "input_audio",
                                "input_audio": _openai_input_audio(fpath, mime),
                            })
                            has_file_parts = True
                    elif mime.startswith("video/"):
                        if include_video:
                            b64 = base64.b64encode(fpath.read_bytes()).decode()
                            parts.append({
                                "type": "video_url",
                                "video_url": {"url": f"data:{mime};base64,{b64}"},
                            })
                            has_file_parts = True
                    else:
                        parts.append({
                            "type": "text",
                            "text": (
                                f"[Attachment not sent inline: {fpath.name} ({mime}). "
                                "OpenAI-compatible relay payloads only include text and image_url parts.]"
                            ),
                        })
                        has_file_parts = True
            result.append({"role": m["role"], "content": parts if has_file_parts else m["content"]})
        else:
            result.append({"role": m["role"], "content": m["content"]})
    return result


def build_gemini_contents(history: list, *, include_audio: bool = False, include_video: bool = True):
    """将对话转换为 Gemini 格式；system 由调用方放入 systemInstruction。"""
    contents = []
    for m in history:
        if m["role"] == "system":
            continue
        role = "user" if m["role"] == "user" else "model"
        attachments = m.get("attachments", [])
        if isinstance(attachments, str):
            try: attachments = json.loads(attachments) if attachments else []
            except: attachments = []
        parts = []
        if m["content"]:
            parts.append({"text": m["content"]})
        if attachments and m["role"] == "user":
            for att in attachments:
                fpath = _resolve_attachment_path(att)
                if fpath and fpath.exists():
                    mime = _attachment_mime_type(att, fpath)
                    if mime.startswith("audio/") and not include_audio:
                        continue
                    if mime.startswith("video/") and not include_video:
                        continue
                    b64 = base64.b64encode(fpath.read_bytes()).decode()
                    parts.append({"inline_data": {"mime_type": mime, "data": b64}})
        contents.append({"role": role, "parts": parts if parts else [{"text": m["content"]}]})
    return contents


# ── 硅基流动 ──────────────────────────────────────
@logged_ai_call("siliconflow")
async def call_siliconflow(messages: list, model: str, meta: dict | None = None, temperature: float | None = None, max_tokens: int | None = None):
    normal_stop_seen = False
    url = "https://api.siliconflow.cn/v1/chat/completions"
    headers = {"Authorization": f"Bearer {get_key('siliconflow')}", "Content-Type": "application/json"}
    api_messages = build_multimodal_messages(messages)
    await record_sent_messages(api_messages)
    payload = {"model": model, "messages": api_messages, "stream": True,
               "stream_options": {"include_usage": True}}
    if max_tokens is not None:
        payload["max_tokens"] = max_tokens
    async with httpx.AsyncClient(timeout=120) as client:
        async with client.stream("POST", url, json=payload, headers=headers) as resp:
            own_stream(resp)
            if resp.status_code != 200:
                body = await resp.aread()
                try:
                    err = json.loads(body).get("error", {}).get("message", body.decode())
                except:
                    err = body.decode(errors="replace")[:500]
                yield f"[硅基流动错误 {resp.status_code}] {err}"
                return
            async for line in resp.aiter_lines():
                if line.startswith("data: "):
                    data = line[6:]
                    if data.strip() == "[DONE]":
                        return
                    try:
                        chunk = json.loads(data)
                        if meta is not None and "usage" in chunk and chunk["usage"]:
                            u = chunk["usage"]
                            meta["prompt_tokens"] = u.get("prompt_tokens", 0)
                            meta["completion_tokens"] = u.get("completion_tokens", 0)
                            meta["total_tokens"] = u.get("total_tokens", 0)
                            meta["raw"] = u  # 保留原始 usage 数据
                        choice = chunk["choices"][0] if chunk.get("choices") else {}
                        normal_stop_seen = normal_stop_seen or choice.get("finish_reason") == "stop"
                        delta = choice.get("delta", {})
                        reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                        if meta is not None and reasoning:
                            meta["reasoning_content"] = meta.get("reasoning_content", "") + str(reasoning)
                        if reasoning:
                            yield StreamActivity()
                        if "content" in delta and delta["content"]:
                            yield delta["content"]
                        if normal_stop_seen and isinstance(chunk.get("usage"), dict) and chunk["usage"]:
                            return
                    except:
                        pass


# ── Gemini 安全设置（全局关闭内容过滤）─────────────
GEMINI_SAFETY_SETTINGS = [
    {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_NONE"},
    {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_NONE"},
]

# ── Gemini ────────────────────────────────────────
@logged_ai_call("gemini")
async def call_gemini(
    messages: list, model: str, meta: dict | None = None, temperature: float | None = None,
    max_tokens: int | None = None, include_audio: bool = False, include_thoughts: bool = False,
    *, thinking_level: str | None = None, include_video: bool = True,
):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:streamGenerateContent?alt=sse&key={get_key('gemini')}"
    async for chunk in _stream_gemini(messages, url, {}, meta, temperature, max_tokens, include_audio, include_thoughts, thinking_level, include_video):
        yield chunk


_vertex_refresh_lock = Lock()
_VERTEX_REFRESH_RETRY_DELAY = 0.6


@lru_cache(maxsize=1)
def _vertex_credentials():
    from google.oauth2.service_account import Credentials

    return Credentials.from_service_account_file(
        str(VERTEX_CREDENTIALS_PATH),
        scopes=["https://www.googleapis.com/auth/cloud-platform"],
    )


def _vertex_endpoint(model: str):
    from google.auth.exceptions import TransportError
    from google.auth.transport.requests import Request

    with _vertex_refresh_lock:
        credentials = _vertex_credentials()
        if not credentials.valid:
            try:
                credentials.refresh(Request())
            except TransportError as first_error:
                print(
                    f"[vertex] 认证刷新失败（{type(first_error).__name__}: {first_error}），"
                    f"{_VERTEX_REFRESH_RETRY_DELAY:.1f}s 后重试一次",
                    file=sys.stderr,
                )
                time.sleep(_VERTEX_REFRESH_RETRY_DELAY)
                credentials.refresh(Request())
        url = (
            f"https://aiplatform.googleapis.com/v1/projects/{credentials.project_id}/locations/global/"
            f"publishers/google/models/{model}:streamGenerateContent?alt=sse"
        )
        return url, {"Authorization": f"Bearer {credentials.token}"}


@logged_ai_call("vertex")
async def call_vertex(
    messages: list, model: str, meta: dict | None = None, temperature: float | None = None,
    max_tokens: int | None = None, include_audio: bool = False, include_thoughts: bool = False,
    *, thinking_level: str | None = None, include_video: bool = True,
):
    try:
        url, headers = await asyncio.to_thread(_vertex_endpoint, model)
    except Exception as error:
        print(f"[vertex] 认证失败: {type(error).__name__}: {error}", file=sys.stderr)
        yield f"[Gemini错误] Vertex 认证失败（{type(error).__name__}），请检查本机凭证和到 Google 的网络连接。"
        return
    async for chunk in _stream_gemini(messages, url, headers, meta, temperature, max_tokens, include_audio, include_thoughts, thinking_level, include_video):
        yield chunk


async def _stream_gemini(messages, url, headers, meta, temperature, max_tokens, include_audio, include_thoughts=False, thinking_level=None, include_video=True):
    normal_stop_seen = False
    contents = build_gemini_contents(messages, include_audio=include_audio, include_video=include_video)
    payload = {"contents": contents, "safetySettings": GEMINI_SAFETY_SETTINGS}
    system_parts = [
        {"text": m["content"]} for m in messages
        if m["role"] == "system" and m.get("content")
    ]
    if system_parts:
        payload["systemInstruction"] = {"parts": system_parts}
    await record_sent_messages(([{"role":"system","parts":system_parts}] if system_parts else []) + contents)
    gen_config = {}
    if max_tokens is not None:
        gen_config["maxOutputTokens"] = max_tokens
    thinking_config = {}
    if include_thoughts:
        # Request thought summaries when available; they are not a periodic heartbeat.
        thinking_config["includeThoughts"] = True
    thinking_level = (thinking_level or "").strip().upper()
    if thinking_level:
        thinking_config["thinkingLevel"] = thinking_level
    if thinking_config:
        gen_config["thinkingConfig"] = thinking_config
    if gen_config:
        payload["generationConfig"] = gen_config
    async with httpx.AsyncClient(timeout=300) as client:
        async with client.stream("POST", url, headers=headers, json=payload) as resp:
            own_stream(resp)
            if resp.status_code != 200:
                body = await resp.aread()
                try:
                    err = json.loads(body).get("error", {}).get("message", body.decode())
                except:
                    err = body.decode(errors="replace")[:500]
                yield f"[Gemini错误 {resp.status_code}] {err}"
                return
            async for line in resp.aiter_lines():
                if line.startswith("data: "):
                    try:
                        chunk = json.loads(line[6:])
                        if meta is not None and "usageMetadata" in chunk:
                            u = chunk["usageMetadata"]
                            meta["prompt_tokens"] = u.get("promptTokenCount", 0)
                            meta["completion_tokens"] = u.get("candidatesTokenCount", 0)
                            meta["total_tokens"] = u.get("totalTokenCount", 0)
                            if u.get("cachedContentTokenCount"):
                                meta["cached_input_tokens"] = int(u["cachedContentTokenCount"])
                            meta["raw"] = u  # 保留原始 usageMetadata 数据
                        candidate = (chunk.get("candidates") or [{}])[0]
                        normal_stop_seen = normal_stop_seen or candidate.get("finishReason") == "STOP"
                        parts = candidate.get("content", {}).get("parts", [])
                        for part in parts:
                            text = part.get("text", "") if isinstance(part, dict) else ""
                            if not text:
                                continue
                            if part.get("thought"):
                                if meta is not None:
                                    meta["reasoning_content"] = meta.get("reasoning_content", "") + text
                                yield StreamActivity()
                            else:
                                yield text
                        if normal_stop_seen and isinstance(chunk.get("usageMetadata"), dict) and chunk["usageMetadata"]:
                            return
                    except:
                        pass

# ── AiPro 中转站  ────────────────────────────────────────https://vip.aipro.love
@logged_ai_call("aipro")
async def call_aipro(messages: list, model: str, meta: dict | None = None, temperature: float | None = None, max_tokens: int | None = None):
    normal_stop_seen = False
    url = "https://shufulei.net/v1/chat/completions"	
    headers = {"Authorization": f"Bearer {get_key('aipro')}", "Content-Type": "application/json"}
    api_messages = build_multimodal_messages(messages)
    await record_sent_messages(api_messages)
    payload = {"model": model, "messages": api_messages, "stream": True}
    if max_tokens is not None:
        payload["max_tokens"] = max_tokens
    async with httpx.AsyncClient(timeout=120) as client:
        async with client.stream("POST", url, json=payload, headers=headers) as resp:
            own_stream(resp)
            if resp.status_code != 200:
                body = await resp.aread()
                if meta is not None:
                    meta["provider_error"] = f"HTTP {resp.status_code}: {_decode_relay_body(body)}"
                yield _decode_relay_body(body)
                return
            async for line in resp.aiter_lines():
                data = _openai_sse_data(line)
                if data is None:
                    continue
                if data == "[DONE]":
                    return
                try:
                    chunk = json.loads(data)
                    if isinstance(chunk, dict) and chunk.get("error"):
                        yield data
                        return
                    if meta is not None and "usage" in chunk and chunk["usage"]:
                        u = chunk["usage"]
                        meta["prompt_tokens"] = u.get("prompt_tokens", 0)
                        meta["completion_tokens"] = u.get("completion_tokens", 0)
                        meta["total_tokens"] = u.get("total_tokens", 0)
                        meta["raw"] = u
                    choice = chunk["choices"][0] if chunk.get("choices") else {}
                    normal_stop_seen = normal_stop_seen or choice.get("finish_reason") == "stop"
                    delta = choice.get("delta", {})
                    reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                    if meta is not None and reasoning:
                        meta["reasoning_content"] = meta.get("reasoning_content", "") + str(reasoning)
                    if reasoning:
                        yield StreamActivity()
                    if "content" in delta and delta["content"]:
                        yield delta["content"]
                    if normal_stop_seen and isinstance(chunk.get("usage"), dict) and chunk["usage"]:
                        return
                except:
                    pass


def _openai_chat_completions_url(base_url: str) -> str:
    base = (base_url or "").strip().rstrip("/")
    if not base:
        return ""
    if base.endswith("/chat/completions"):
        return base
    if base.endswith("/v1"):
        return f"{base}/chat/completions"
    return f"{base}/v1/chat/completions"


# ── 自定义 OpenAI 兼容中转站 ─────────────────────────
@logged_ai_call("custom_openai")
async def call_custom_openai(messages: list, cfg: dict, meta: dict | None = None, temperature: float | None = None, max_tokens: int | None = None, request_timeout: float = 120):
    normal_stop_seen = False
    model = (cfg.get("model") or "").strip()
    url = _openai_chat_completions_url(cfg.get("base_url", ""))
    if not url or not model:
        yield "[自定义中转站错误] 缺少 API 地址或模型名称"
        return
    headers = {"Content-Type": "application/json"}
    api_key = (cfg.get("api_key") or "").strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        # Audio conversion must not block other chats on the event loop.
        api_messages = await asyncio.to_thread(
            build_multimodal_messages, messages,
            include_audio=bool(cfg.get("audio", False)),
            include_video=bool(cfg.get("video", False)),
        )
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        yield f"[自定义中转站错误] 附件处理失败：{error}"
        return
    await record_sent_messages(api_messages)
    payload = {"model": model, "messages": api_messages, "stream": True}
    if max_tokens is not None:
        token_field = "max_completion_tokens" if httpx.URL(url).host == "api.openai.com" else "max_tokens"
        payload[token_field] = max_tokens
    if cfg.get("use_default_reasoning_effort") is False:
        payload["reasoning_effort"] = cfg.get("reasoning_effort", "high")
    reasoning_status_sent = False
    content_started = False
    try:
        async with httpx.AsyncClient(timeout=request_timeout) as client:
            async with client.stream("POST", url, json=payload, headers=headers) as resp:
                own_stream(resp)
                if resp.status_code != 200:
                    body = await resp.aread()
                    if meta is not None:
                        meta["provider_error"] = f"HTTP {resp.status_code}: {_decode_relay_body(body)}"
                    yield _decode_relay_body(body)
                    return
                async for line in resp.aiter_lines():
                    data = _openai_sse_data(line)
                    if data is None:
                        continue
                    if data == "[DONE]":
                        return
                    try:
                        chunk = json.loads(data)
                        if isinstance(chunk, dict) and chunk.get("error"):
                            if meta is not None:
                                meta["provider_error"] = data
                            yield data
                            return
                        if meta is not None and chunk.get("usage"):
                            u = chunk["usage"]
                            meta["prompt_tokens"] = u.get("prompt_tokens", 0)
                            meta["completion_tokens"] = u.get("completion_tokens", 0)
                            meta["total_tokens"] = u.get("total_tokens", 0)
                            meta["raw"] = u
                        choice = chunk["choices"][0] if chunk.get("choices") else {}
                        normal_stop_seen = normal_stop_seen or choice.get("finish_reason") == "stop"
                        delta = choice.get("delta", {})
                        reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                        if reasoning:
                            if meta is not None:
                                meta["reasoning_content"] = meta.get("reasoning_content", "") + str(reasoning)
                            if not reasoning_status_sent and not content_started:
                                yield f"{CLI_STATUS_PREFIX}正在思考..."
                                reasoning_status_sent = True
                            # Reasoning is real stream activity even before visible text.
                            yield StreamActivity()
                        if delta.get("content"):
                            content_started = True
                            yield delta["content"]
                        # Only current, nonempty usage after a normal stop is final.
                        # Keep the last delta and usage before closing a held-open SSE.
                        if normal_stop_seen and isinstance(chunk.get("usage"), dict) and chunk["usage"]:
                            return
                    except Exception:
                        pass
    except httpx.TimeoutException:
        if meta is not None:
            meta["provider_timeout"] = request_timeout
        raise

# ── Gemini CLI ────────────────────────────────────
def _find_gemini_script() -> str | None:
    """定位全局安装的 gemini CLI 脚本路径"""
    # 方式1: npm root -g
    try:
        npm_root = subprocess.check_output(
            ["npm", "root", "-g"], encoding="utf-8", stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).strip()
        script = Path(npm_root) / "@google" / "gemini-cli" / "bundle" / "gemini.js"
        if script.exists():
            return str(script)
    except Exception:
        pass
    # 方式2: 从 gemini.cmd 位置推导
    try:
        gemini_cmd = shutil.which("gemini")
        if gemini_cmd:
            prefix = Path(gemini_cmd).parent
            script = prefix / "node_modules" / "@google" / "gemini-cli" / "bundle" / "gemini.js"
            if script.exists():
                return str(script)
    except Exception:
        pass
    return None

_GEMINI_SCRIPT: str | None = _find_gemini_script()

def _find_antigravity_binary() -> str | None:
    return antigravity_cli.find_binary()


def _strip_replacement_chars(text: str) -> str:
    """Drop U+FFFD replacement chars introduced by lossy console capture.

    This cannot reconstruct the original emoji/byte, but it prevents the
    visible � marker from being persisted or re-injected into later prompts.
    """
    if not text:
        return text
    return text.replace("\ufffd", "")


def _build_cli_prompt(
    messages: list,
    *,
    copy_cr_uploads: bool = False,
    include_image_refs: bool = True,
    include_audio_refs: bool = True,
) -> str:
    """将 messages 列表拼成供 CLI stdin 使用的完整 prompt。
    图片/音频附件转为本地绝对路径，由 CLI 自行读取文件（避免 base64 超长）。

    优化要点（避免触发 Gemini 3 的 thinking/agent 模式）：
    1. **自动收编伪系统回执对**：项目里历史习惯把人设/能力/记忆等系统配置塞成
       `[user(配置内容)] + [assistant("收到，我会...")]` 的伪对答对。这种结构会让
       Gemini 误以为是 agent 框架的 step-by-step 配置确认，进而开 thinking 模式。
       这里在开头自动识别，与显式 system 消息合并为 [System Instruction] 文本块。
       这是 CLI prompt 内的分区，不等同于 API 原生的 system 角色。
    2. 连续同角色消息合并到同一个 [User]/[Assistant] 块，不重复发标签头
       —— 否则会出现连续 `[Assistant]` 这种伪 multi-turn 结构。
    3. 默认将图片/音频附件转换为 CLI 的 @路径语法；调用方可关闭图片引用，
       改用对应 CLI 的原生图片参数。
       CLI 在输入层直接当多模态附件处理，不走 agent tool-use，不触发思考链。
       路径统一转正斜杠，规避 Windows 反斜杠 \\u \\a \\t 被误读为转义。
    """
    # ── 第 0 步：自动收编开头的"伪系统回执对" ──
    # 模板回执话特征（assistant 内容若以这些前缀开头即视为伪回执）
    _FAKE_ACK_PREFIXES = (
        "收到，我会",
        "好的，需要时我会",
        "好的，我会",
        "明白了，我会",
        "收到，我会自然",
        "收到，我会按照",
    )
    system_chunks: list[str] = []
    consume_until = 0
    i = 0
    while i < len(messages):
        m1 = messages[i]
        if m1.get("role") == "system":
            content = (m1.get("content", "") or "").strip()
            if content:
                system_chunks.append(content)
            i += 1
            consume_until = i
            continue
        if i + 1 >= len(messages):
            break
        m2 = messages[i + 1]
        if (m1.get("role") == "user"
                and m2.get("role") in ("assistant", "model")):
            ack_text = (m2.get("content", "") or "").strip()
            if any(ack_text.startswith(p) for p in _FAKE_ACK_PREFIXES):
                cfg = (m1.get("content", "") or "").strip()
                if cfg:
                    system_chunks.append(cfg)
                consume_until = i + 2
                i += 2
                continue
        break  # 一旦不匹配就停（只收编开头连续的伪对答）

    real_messages = messages[consume_until:]

    # 第一步：拼出每条消息的"角色 + 内容"，先不加标签
    items: list[tuple[str, str]] = []  # (role, text)

    # 先把收编出来的系统块作为单条 system 消息
    if system_chunks:
        items.append(("system", "\n\n".join(system_chunks)))

    for m in real_messages:
        role = m["role"]
        content = _strip_replacement_chars((m.get("content", "") or "")).strip()

        # 处理附件：将图片/音频附件解析为本地绝对路径
        # 关键：不能用 `[图片附件] 路径` 这种 tag 风格的元数据标注，Gemini 会识别为
        # agent/工具调用上下文，触发 thinking 模式输出大段内心戏。
        # 必须把图片提示伪装成用户对话的自然延续，让模型走正常对话路径（实测：
        # 用户直接说"帮我读一下 xxx.jpg"完全干净，但机器拼的 `[图片附件] xxx` 必触发思考）。
        att_image_paths: list[str] = []
        att_audio_paths: list[str] = []
        if role == "user":
            attachments = m.get("attachments", [])
            if isinstance(attachments, str):
                try:
                    attachments = json.loads(attachments) if attachments else []
                except Exception:
                    attachments = []
            for att in attachments:
                if isinstance(att, dict):
                    continue  # 跳过 voice/video 等结构化附件（已有 transcript 文本）
                fpath = _resolve_attachment_path(att)
                if not fpath:
                    continue
                if copy_cr_uploads:
                    fpath = _ensure_gemini_accessible(fpath)
                if fpath and fpath.exists():
                    mime = mimetypes.guess_type(str(fpath))[0] or ""
                    if mime.startswith("image/"):
                        att_image_paths.append(str(fpath.resolve()))
                    elif mime.startswith("audio/"):
                        att_audio_paths.append(str(fpath.resolve()))

        if role in ("assistant", "model"):
            # 历史 assistant 消息防御性清洗：如果数据库里残留了之前未过滤干净的
            # <image_description>/<thought>/Footnote{...}/CRITICAL INSTRUCTION 痕迹，
            # 必须剥掉再喂给 CLI。否则 Gemini 会把它当作"标准回复格式"持续模仿。
            content = _strip_gemini_cli_noise(content)
            unified_role = "assistant"
        elif role == "system":
            unified_role = "system"
        else:
            unified_role = "user"

        text = content
        if att_image_paths and include_image_refs:
            # Gemini CLI 原生 @路径 语法：直接在文本末尾追加 @绝对路径，
            # CLI 会在输入层当作多模态附件处理，不经过 agent tool-use，不触发思考链。
            # 路径统一转正斜杠，防止 Windows 反斜杠 \u \a \t 等被误读为转义。
            safe_paths = [p.replace("\\", "/") for p in att_image_paths]
            at_refs = " ".join(f"@{p}" for p in safe_paths)
            text = (text + "\n" + at_refs).strip() if text else at_refs
        if att_audio_paths and include_audio_refs:
            safe_paths = [p.replace("\\", "/") for p in att_audio_paths]
            at_refs = " ".join(f"@{p}" for p in safe_paths)
            text = (text + "\n" + at_refs).strip() if text else at_refs

        if not text:
            continue
        items.append((unified_role, text))

    # 第二步：连续同角色合并
    merged: list[tuple[str, str]] = []
    for role, text in items:
        if merged and merged[-1][0] == role:
            merged[-1] = (role, merged[-1][1] + "\n\n" + text)
        else:
            merged.append((role, text))

    # 第三步：拼最终 prompt
    parts = []
    for role, text in merged:
        if role == "system":
            parts.append(f"[System Instruction]\n{text}")
        elif role == "assistant":
            parts.append(f"[Assistant]\n{text}")
        else:
            parts.append(f"[User]\n{text}")
    parts.append("[Assistant]")
    return "\n\n".join(parts)


def _collect_cli_image_paths(messages: list) -> tuple[str, ...]:
    """收集用户消息中的本地图片，供支持原生图片参数的 CLI 使用。"""
    return _collect_cli_media_paths(messages, "image/")


def _collect_cli_media_paths(messages: list, mime_prefix: str) -> tuple[str, ...]:
    """Collect unique local user attachments, including structured voice messages."""
    found: dict[str, str] = {}
    for message in messages:
        if message.get("role") != "user":
            continue
        attachments = message.get("attachments", [])
        if isinstance(attachments, str):
            try:
                attachments = json.loads(attachments) if attachments else []
            except Exception:
                attachments = []
        for attachment in attachments:
            fpath = _resolve_attachment_path(attachment)
            if not fpath or not fpath.exists():
                continue
            mime = _attachment_mime_type(attachment, fpath)
            if not mime.startswith(mime_prefix):
                continue
            resolved = str(fpath.resolve())
            found[os.path.normcase(resolved)] = resolved
    return tuple(found.values())


async def _spawn_cli_process(cmd: list[str], prompt: str, env: dict | None = None):
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.PIPE,
        env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        limit=8 * 1024 * 1024,
    )
    own_process(proc)
    proc.stdin.write(prompt.encode("utf-8"))
    await proc.stdin.drain()
    proc.stdin.close()
    await proc.stdin.wait_closed()
    return proc

# Gemini CLI tool_name → 中文状态标签映射
_CLI_TOOL_LABELS = {
    "google_web_search": "🔍 联网搜索",
    "web_search":        "🔍 联网搜索",
    "web_fetch":         "🌐 抓取网页",
    "read_file":         "📄 读取文件",
    "read_many_files":   "📄 批量读取文件",
    "write_file":        "📝 写入文件",
    "edit_file":         "✏️ 编辑文件",
    "list_directory":    "📂 列出目录",
    "grep":              "🔎 搜索文本",
    "glob":              "🔎 搜索文件",
    "run_shell_command": "⚙️ 执行命令",
    "shell":             "⚙️ 执行命令",
}

@logged_ai_call("gemini_cli")
async def call_gemini_cli(messages: list, model: str, meta: dict | None = None,
                          temperature: float | None = None, max_tokens: int | None = None):
    """通过 gemini CLI 子进程流式获取响应（stream-json 模式，支持 token 统计）"""
    prompt = _build_cli_prompt(messages, copy_cr_uploads=True)

    # 构建命令
    node = shutil.which("node") or "node"
    if _GEMINI_SCRIPT:
        cmd = [node, _GEMINI_SCRIPT]
    else:
        gemini_bin = shutil.which("gemini")
        if not gemini_bin:
            yield "[GeminiCLI错误] 未找到 gemini CLI，请先运行 npm install -g @google/gemini-cli"
            return
        cmd = [gemini_bin]

    if model:
        cmd.extend(["-m", model])
    # --skip-trust 跳过目录信任检查；-p " " 触发非交互模式，实际 prompt 通过 stdin 传入
    # -o stream-json 启用 JSONL 流模式，每行一个 JSON 事件：
    #   init / message(user) / tool_use / tool_result / message(assistant,delta) / result(stats)
    # 好处：结构化解析只提取 assistant 正文，tool_use/tool_result 转为状态事件，
    # 不再需要 GeminiCliNoiseFilter 噪音过滤；result 事件自带 token 统计。
    # --approval-mode yolo 允许 CLI 自动执行文件读写和工具调用（如下载图片存盘），
    # plan 模式下非交互模式 write_file 等工具默认被拒绝。
    # 通过前端「允许调用工具」开关控制。
    approval = "yolo" if SETTINGS.get("gemini_cli_tools_enabled", False) else "plan"
    cmd.extend(["--skip-trust", "--approval-mode", approval, "-o", "stream-json", "-p", " "])

    try:
        await record_cli_prompt(prompt)
        proc = await _spawn_cli_process(cmd, prompt)

        # 调试日志
        debug_log = None
        if os.environ.get("GEMINI_CLI_DEBUG") == "1":
            from datetime import datetime
            log_dir = Path(__file__).parent / "data" / "cli_debug"
            log_dir.mkdir(parents=True, exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            debug_log = log_dir / f"gemini_{ts}.log"
            with open(debug_log, "w", encoding="utf-8") as f:
                f.write("=== PROMPT ===\n")
                f.write(prompt)
                f.write("\n\n=== RAW JSONL ===\n")

        # stream-json 模式：按块读取后再切 JSONL。
        # 不能直接 `async for line in proc.stdout`，否则超长 JSON 行会触发
        # asyncio StreamReader 的行缓冲上限，报：
        # `Separator is not found, and chunk exceed the limit`
        line_buf = ""
        while True:
            chunk = await proc.stdout.read(64 * 1024)
            if not chunk:
                break
            text = chunk.decode("utf-8", errors="replace")
            if not text:
                continue
            if debug_log:
                with open(debug_log, "a", encoding="utf-8") as f:
                    f.write(text)
            line_buf += text
            while "\n" in line_buf:
                line, line_buf = line_buf.split("\n", 1)
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue

                etype = event.get("type", "")

                if etype == "message":
                    # 只提取 assistant 的增量文本 (delta=true)
                    if event.get("role") == "assistant" and event.get("delta"):
                        content = event.get("content", "")
                        if content:
                            yield content

                elif etype == "tool_use":
                    tool_name = event.get("tool_name", "")
                    params = event.get("parameters", {})
                    label = _CLI_TOOL_LABELS.get(tool_name, f"🔧 {tool_name}")
                    # 构造简洁的状态描述
                    detail = ""
                    if "query" in params:
                        detail = f"：{params['query'][:60]}"
                    elif "command" in params:
                        cmd_str = params["command"]
                        detail = f"：{cmd_str[:60]}{'…' if len(cmd_str) > 60 else ''}"
                    elif "path" in params:
                        detail = f"：{params['path']}"
                    elif "pattern" in params:
                        detail = f"：{params['pattern']}"
                    yield f"{CLI_STATUS_PREFIX}{label}{detail}…"

                elif etype == "tool_result":
                    status = event.get("status", "")
                    tool_id = event.get("tool_id", "")
                    # tool_id 格式如 "google_web_search_1234_0"，提取 tool_name
                    parts = tool_id.rsplit("_", 2)
                    tname = "_".join(parts[:-2]) if len(parts) >= 3 else tool_id
                    label = _CLI_TOOL_LABELS.get(tname, f"🔧 {tname}")
                    if status == "success":
                        yield f"{CLI_STATUS_PREFIX}✅ {label} 完成"
                    else:
                        yield f"{CLI_STATUS_PREFIX}❌ {label} 失败"

                elif etype == "result":
                    # 提取 token 统计
                    stats = event.get("stats", {})
                    if meta is not None and stats:
                        meta["prompt_tokens"] = stats.get("input_tokens", 0)
                        meta["completion_tokens"] = stats.get("output_tokens", 0)
                        meta["total_tokens"] = stats.get("total_tokens", 0)
                        meta["raw"] = stats

                elif etype == "error":
                    err_msg = event.get("message", "") or event.get("error", "")
                    if err_msg:
                        yield f"\n[GeminiCLI错误] {err_msg[:500]}"
        if line_buf.strip():
            try:
                event = json.loads(line_buf.strip())
            except json.JSONDecodeError:
                event = None
            if event and event.get("type") == "error":
                err_msg = event.get("message", "") or event.get("error", "")
                if err_msg:
                    yield f"\n[GeminiCLI错误] {err_msg[:500]}"

        if debug_log:
            with open(debug_log, "a", encoding="utf-8") as f:
                f.write("\n\n=== END ===\n")

        await proc.wait()
        if proc.returncode and proc.returncode != 0:
            stderr_out = await proc.stderr.read()
            err = stderr_out.decode("utf-8", errors="replace").strip()
            report_err, report_path = _extract_gemini_cli_report_error(err)
            if report_err:
                detail = f"\n完整报告：{report_path}" if report_path else ""
                yield f"\n[GeminiCLI错误] {report_err[:500]}{detail}"
            elif err:
                yield f"\n[GeminiCLI错误 code={proc.returncode}] {err[:500]}"

    except FileNotFoundError:
        yield "[GeminiCLI错误] 无法启动 gemini CLI 进程"
    except Exception as e:
        yield f"[GeminiCLI错误] {e}"


# ── Antigravity CLI ───────────────────────────────

@logged_ai_call("antigravity_cli")
async def call_antigravity_cli(messages: list, model: str, meta: dict | None = None,
                               temperature: float | None = None, max_tokens: int | None = None):
    """Use the official stream with scoped image/audio attachment access."""
    binary = _find_antigravity_binary()
    if not binary:
        yield "[AntigravityCLI错误] 未找到 agy CLI，请先安装官方 Antigravity CLI"
        return
    system_identity, stripped_messages = antigravity_cli.extract_persona_identity_core(messages)
    image_paths = _collect_cli_image_paths(stripped_messages)
    audio_paths = _collect_cli_media_paths(stripped_messages, "audio/") if antigravity_model_supports_audio(model) else ()
    image_numbers = {path: index for index, path in enumerate(image_paths, 1)}
    audio_numbers = {path: index for index, path in enumerate(audio_paths, 1)}
    prompt_messages = []
    for message in stripped_messages:
        paths = _collect_cli_image_paths([message])
        if paths:
            labels = "、".join(f"图片{image_numbers[path]}" for path in paths)
            message = {**message, "content": (message.get("content") or "") + f"\n（图片附件：{labels}）"}
        paths = _collect_cli_media_paths([message], "audio/") if audio_paths else ()
        if paths:
            labels = "、".join(f"音频{audio_numbers[path]}" for path in paths)
            message = {**message, "content": (message.get("content") or "") + f"\n（语音附件：{labels}）"}
        prompt_messages.append(message)
    prompt = _build_cli_prompt(prompt_messages, include_image_refs=False, include_audio_refs=False)
    yield f"{CLI_STATUS_PREFIX}正在回复🚀…"
    try:
        stream_kwargs = {
            "timeout": _antigravity_print_timeout(meta),
            "image_paths": image_paths,
            "audio_paths": audio_paths,
        }
        if system_identity:
            stream_kwargs["system_identity"] = system_identity
        async for event in antigravity_cli.stream_chat(
            binary, prompt, model, **stream_kwargs,
        ):
            if event["kind"] == "text":
                yield event["text"]
            else:
                if event["kind"] == "completed" and meta is not None:
                    usage = event.get("usage", {})
                    meta["prompt_tokens"] = usage.get("input_tokens", 0)
                    meta["completion_tokens"] = usage.get("output_tokens", 0)
                    meta["total_tokens"] = usage.get("total_tokens", 0)
                    meta["raw"] = {
                        "prompt_tokens_details": {"cached_tokens": usage.get("cache_read_tokens", 0)},
                        "completion_tokens_details": {"reasoning_tokens": usage.get("thinking_tokens", 0)},
                    }
                yield StreamActivity()
    except (antigravity_cli.AntigravityError, OSError) as error:
        yield f"[AntigravityCLI错误] {error}"


@logged_ai_call("antigravity_acp")
async def call_antigravity_acp(messages, model, meta=None):
    from config import is_agy_strip_prompt_enabled, is_agy_reuse_session_enabled

    strip_prompt = is_agy_strip_prompt_enabled()
    if strip_prompt:
        system_identity, stripped_messages = antigravity_cli.extract_persona_identity_core(messages)
    else:
        system_identity, stripped_messages = "", list(messages)

    supports_audio = antigravity_model_supports_audio(model)
    supports_video = antigravity_model_supports_video(model)

    def _collect_media(msgs):
        imgs = _collect_cli_image_paths(msgs)
        auds = _collect_cli_media_paths(msgs, "audio/") if supports_audio else ()
        vids = _collect_cli_media_paths(msgs, "video/") if supports_video else ()
        return imgs, auds, vids

    def _label_media_messages(msgs, imgs, auds, vids):
        labeled = []
        for message in msgs:
            out = message
            paths = _collect_cli_image_paths([message]) if imgs else ()
            if paths:
                labels = "、".join(f"图片{imgs.index(path) + 1}" for path in paths)
                out = {**out, "content": f"{out.get('content') or ''}\n（图片附件：{labels}）"}
            paths = _collect_cli_media_paths([message], "audio/") if auds else ()
            if paths:
                labels = "、".join(f"音频{auds.index(path) + 1}" for path in paths)
                out = {**out, "content": f"{out.get('content') or ''}\n（语音附件：{labels}）"}
            paths = _collect_cli_media_paths([message], "video/") if vids else ()
            if paths:
                labels = "、".join(f"视频{vids.index(path) + 1}" for path in paths)
                out = {**out, "content": f"{out.get('content') or ''}\n（视频附件：{labels}）"}
            labeled.append(out)
        return labeled

    def _build_full_prompt(msgs):
        imgs, auds, vids = _collect_media(msgs)
        return _build_cli_prompt(
            _label_media_messages(msgs, imgs, auds, vids),
            include_image_refs=False, include_audio_refs=False,
        )

    session_spec = meta.get("_agy_session") if isinstance(meta, dict) else None
    use_reuse = (
        isinstance(session_spec, dict)
        and bool(str(session_spec.get("key") or "").strip())
        and is_agy_reuse_session_enabled()
    )
    if use_reuse:
        import agy_session_delta

        session_key = str(session_spec["key"]).strip()
        session_kind = str(session_spec.get("kind") or "chat")
        pending_ai_msg_id = str(session_spec.get("pending_ai_msg_id") or "")
        # Pop reset so multi-round callbacks (e.g. kitchen_stream Round 2) don't reset twice.
        force_reset = bool(session_spec.pop("reset", False))

        def _prepare_turn(existing):
            if session_kind == "game":
                return agy_session_delta.prepare_game_turn(
                    stripped_messages,
                    existing=existing,
                    build_full_prompt=_build_full_prompt,
                    collect_media=_collect_media,
                    label_messages=_label_media_messages,
                )
            return agy_session_delta.prepare_chat_turn(
                stripped_messages,
                existing=existing,
                build_full_prompt=_build_full_prompt,
                collect_media=_collect_media,
                label_messages=_label_media_messages,
                pending_ai_msg_id=pending_ai_msg_id,
            )

        image_paths, audio_paths, video_paths = _collect_media(stripped_messages)
        prompt = ""
    else:
        image_paths, audio_paths, video_paths = _collect_media(stripped_messages)
        prompt = _build_cli_prompt(
            _label_media_messages(stripped_messages, image_paths, audio_paths, video_paths),
            include_image_refs=False, include_audio_refs=False,
        )

    yield f"{CLI_STATUS_PREFIX}正在回复🚀…"
    try:
        timeout = antigravity_cli._timeout_seconds(_antigravity_print_timeout(meta))
        stream_kwargs = {"timeout": timeout, "strip_prompt": strip_prompt}
        if video_paths:
            stream_kwargs["video_paths"] = video_paths
        if system_identity:
            stream_kwargs["system_identity"] = system_identity
        if use_reuse:
            stream_kwargs["session_key"] = session_key
            stream_kwargs["session_kind"] = session_kind
            stream_kwargs["force_reset"] = force_reset
            stream_kwargs["prepare_turn"] = _prepare_turn
        async with aclosing(antigravity_acp.stream(
            prompt, model, image_paths, audio_paths, **stream_kwargs,
        )) as events:
            async for kind, data in events:
                if kind == 'text':
                    yield data
                    continue
                if kind == 'thought' and meta is not None:
                    meta['reasoning_content'] = meta.get('reasoning_content', '') + data
                elif kind == 'usage' and data:
                    _apply_codex_usage_meta(meta, {
                        **data, 'input_tokens': data.get('inputTokens'), 'output_tokens': data.get('outputTokens'),
                        'total_tokens': data.get('totalTokens'), 'cached_input_tokens': data.get('cachedReadTokens'),
                        'reasoning_output_tokens': data.get('thoughtTokens'),
                    })
                yield StreamActivity()
    except (antigravity_cli.AntigravityError, OSError) as error:
        yield f"[AntigravityCLI错误] ACP：{error}"


# ── Codex CLI ─────────────────────────────────────
def _find_codex_script() -> str | None:
    """定位 Codex CLI 脚本路径"""
    # Connor-Codex 项目内的本地安装
    local = Path(__file__).parent.parent / "Connor-Codex" / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
    if local.exists():
        return str(local)
    # 全局安装
    try:
        npm_root = subprocess.check_output(
            ["npm", "root", "-g"], encoding="utf-8", stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).strip()
        script = Path(npm_root) / "@openai" / "codex" / "bin" / "codex.js"
        if script.exists():
            return str(script)
    except Exception:
        pass
    return None

_CODEX_SCRIPT: str | None = _find_codex_script()
_CODEX_WORKSPACE: str = str(Path(__file__).parent.parent)
_CODEX_HOME: str = os.environ.get("CODEX_HOME") or str(Path.home() / ".codex")
_CODEX_CHAT_HOME: str = str(
    Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    / "AionsHome"
    / "codex-chat"
)
_CODEX_SENTINEL_HOME: str = str(
    Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    / "AionsHome"
    / "codex-sentinel"
)
_CODEX_COMPANION_INSTRUCTIONS_FILE = (
    Path(__file__).parent / "prompts" / "codex_companion_base.md"
).resolve()
_CODEX_CHAT_DEVELOPER_INSTRUCTIONS = (
    "用户已持续授权你按需主动调用上下文[系统能力]中的能力，无需提前确认。"
    "调用时在回复中原样输出对应协议指令，由系统拦截执行，不要只口头承诺；"
    "需要返回结果的先输出指令，等系统返回后再回应。"
)


_CODEX_ABILITY_FOOTER = (
    "<meta>标签内为消息元数据，不是对话内容的一部分，你的回复中不要包含任何<meta>标签或时间信息。</meta>"
)
_CODEX_ABILITY_ACK_PREFIXES = (
    "好的，需要时我会",
    "收到，我会",
)
_CODEX_CACHE_MIN_DEV_CHARS = 1200
_CODEX_THREAD_POOL_MAX_SIZE = 8
_CODEX_THREAD_POOL_TTL_SECONDS = 3600.0
_CODEX_CLEANUP_TASKS: set[asyncio.Task] = set()


class _CodexChatThreadPool:
    """In-memory LRU pool mapping (model, developer_hash, summary) to reusable thread IDs."""

    def __init__(
        self,
        max_size: int = _CODEX_THREAD_POOL_MAX_SIZE,
        ttl_seconds: float = _CODEX_THREAD_POOL_TTL_SECONDS,
    ) -> None:
        self._max_size = max_size
        self._ttl_seconds = ttl_seconds
        self._entries: OrderedDict[tuple[str, str, str], dict] = OrderedDict()

    def acquire(
        self,
        key: tuple[str, str, str],
        now: float | None = None,
    ) -> tuple[bool, str | None, list[str]]:
        current = time.monotonic() if now is None else now
        stale_tids: list[str] = []
        expired_keys = [
            k for k, entry in self._entries.items()
            if not entry["in_use"] and current - entry["last_used"] > self._ttl_seconds
        ]
        for expired_key in expired_keys:
            entry = self._entries.pop(expired_key)
            if entry.get("thread_id"):
                stale_tids.append(entry["thread_id"])

        existing = self._entries.get(key)
        if existing is not None:
            if existing["in_use"]:
                return False, None, stale_tids
            existing["in_use"] = True
            existing["last_used"] = current
            self._entries.move_to_end(key)
            return True, existing.get("thread_id"), stale_tids

        while len(self._entries) >= self._max_size:
            evict_key = next(
                (k for k, entry in self._entries.items() if not entry["in_use"]),
                None,
            )
            if evict_key is None:
                return False, None, stale_tids
            evicted = self._entries.pop(evict_key)
            if evicted.get("thread_id"):
                stale_tids.append(evicted["thread_id"])

        self._entries[key] = {"thread_id": None, "in_use": True, "last_used": current}
        return True, None, stale_tids

    def mark_clean(
        self,
        key: tuple[str, str, str],
        thread_id: str,
        now: float | None = None,
    ) -> None:
        entry = self._entries.get(key)
        if entry is None:
            return
        entry["thread_id"] = thread_id
        entry["last_used"] = time.monotonic() if now is None else now
        self._entries.move_to_end(key)

    def mark_broken(
        self,
        key: tuple[str, str, str],
        thread_id: str | None = None,
    ) -> str | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        current_tid = entry.get("thread_id")
        if thread_id is not None and current_tid and current_tid != thread_id:
            return thread_id
        entry["thread_id"] = None
        return current_tid or thread_id

    def release(self, key: tuple[str, str, str]) -> None:
        entry = self._entries.get(key)
        if entry is None:
            return
        entry["in_use"] = False
        if not entry.get("thread_id"):
            self._entries.pop(key, None)

    def reset(self) -> None:
        self._entries.clear()


_CODEX_CHAT_THREAD_POOL = _CodexChatThreadPool()


def _schedule_codex_thread_delete(
    command: list[str],
    env: dict,
    cwd: str,
    thread_id: str,
) -> None:
    if not thread_id or not _CODEX_SCRIPT or not Path(_CODEX_SCRIPT).is_file():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def _cleanup() -> None:
        with contextlib.suppress(Exception):
            await delete_codex_thread(command, env=env, cwd=cwd, thread_id=thread_id)

    task = loop.create_task(_cleanup())
    _CODEX_CLEANUP_TASKS.add(task)
    task.add_done_callback(_CODEX_CLEANUP_TASKS.discard)


def _split_codex_chat_messages(messages: list) -> tuple[str, list]:
    """Lift leading system messages and static [系统能力] prefix into Codex developerInstructions."""
    system_parts: list[str] = []
    idx = 0
    while idx < len(messages) and messages[idx].get("role") == "system":
        text = _strip_replacement_chars((messages[idx].get("content", "") or "")).strip()
        if text:
            system_parts.append(text)
        idx += 1

    remaining = messages[idx:]
    if remaining:
        candidate = remaining[0]
        if (
            candidate.get("role") == "user"
            and not candidate.get("attachments")
        ):
            raw_text = _strip_replacement_chars((candidate.get("content", "") or "")).strip()
            if raw_text.startswith("[系统能力]") and _CODEX_ABILITY_FOOTER in raw_text:
                split_at = raw_text.index(_CODEX_ABILITY_FOOTER) + len(_CODEX_ABILITY_FOOTER)
                static_ability = raw_text[:split_at].strip()
                dynamic_tail = raw_text[split_at:].strip()
                if static_ability:
                    system_parts.append(static_ability)
                if dynamic_tail:
                    remaining = [{**candidate, "content": dynamic_tail}, *remaining[1:]]
                else:
                    next_idx = 1
                    if next_idx < len(remaining):
                        ack = remaining[next_idx]
                        ack_text = _strip_replacement_chars((ack.get("content", "") or "")).strip()
                        if (
                            ack.get("role") in ("assistant", "model")
                            and ack_text.startswith(_CODEX_ABILITY_ACK_PREFIXES)
                        ):
                            next_idx += 1
                    remaining = remaining[next_idx:]

    if remaining:
        candidate = remaining[0]
        if candidate.get("role") == "user" and not candidate.get("attachments"):
            raw_text = _strip_replacement_chars((candidate.get("content", "") or "")).strip()
            if raw_text.startswith(("[群聊说明]", "[私聊说明]")):
                next_idx = 1
                if next_idx < len(remaining):
                    ack = remaining[next_idx]
                    ack_text = _strip_replacement_chars((ack.get("content", "") or "")).strip()
                    if ack.get("role") in ("assistant", "model") and ack_text.startswith("明白了"):
                        next_idx += 1
                system_parts.append(raw_text)
                remaining = remaining[next_idx:]

    developer_parts = list(system_parts)
    if _CODEX_CHAT_DEVELOPER_INSTRUCTIONS:
        developer_parts.append(_CODEX_CHAT_DEVELOPER_INSTRUCTIONS)
    return "\n\n".join(developer_parts), remaining


def _normalized_path(value: str | Path) -> str:
    path = Path(value).expanduser()
    try:
        return str(path.resolve(strict=False))
    except OSError:
        return str(path.absolute())


def _build_disabled_skills_override(skill_files) -> str:
    normalized = sorted(
        {_normalized_path(skill_file) for skill_file in skill_files},
        key=os.path.normcase,
    )
    entries = ", ".join(
        f"{{ path = {json.dumps(path, ensure_ascii=False)}, enabled = false }}"
        for path in normalized
    )
    return f"skills.config=[{entries}]"


def _codex_skill_search_roots() -> tuple[Path, ...]:
    codex_home = Path(_CODEX_HOME)
    chat_home = Path(_CODEX_CHAT_HOME)
    user_codex_home = Path.home() / ".codex"
    workspace = Path(_CODEX_WORKSPACE)
    return (
        chat_home / "skills",
        chat_home / "plugins" / "cache",
        codex_home / "skills",
        codex_home / "plugins" / "cache",
        user_codex_home / "skills",
        user_codex_home / "plugins" / "cache",
        Path.home() / ".agents" / "skills",
        workspace / ".codex" / "skills",
        workspace / ".agents" / "skills",
    )


def _find_codex_skill_files(search_roots) -> tuple[str, ...]:
    found: dict[str, str] = {}
    for root_value in search_roots:
        root = Path(root_value)
        try:
            if not root.is_dir():
                continue
            for skill_file in root.rglob("SKILL.md"):
                normalized = _normalized_path(skill_file)
                found[os.path.normcase(normalized)] = normalized
        except OSError:
            continue
    return tuple(found[key] for key in sorted(found))


@lru_cache(maxsize=1)
def _discover_codex_skill_files() -> tuple[str, ...]:
    return _find_codex_skill_files(_codex_skill_search_roots())


def _build_codex_chat_environment(
    base_env: dict | None = None,
    *,
    codex_home: str | Path | None = None,
    prepare_catalog: bool = True,
) -> dict:
    """Create a minimal Codex home for the companion-chat subprocess."""
    chat_home = Path(codex_home) if codex_home is not None else Path(_CODEX_CHAT_HOME)
    chat_home.mkdir(parents=True, exist_ok=True)
    desktop_auth = Path(_CODEX_HOME) / "auth.json"
    chat_auth = chat_home / "auth.json"

    if desktop_auth.is_file():
        if not chat_auth.exists() or desktop_auth.stat().st_mtime_ns > chat_auth.stat().st_mtime_ns:
            shutil.copy2(desktop_auth, chat_auth)

    # Do not inherit desktop task tools/identity when the home server was
    # launched from a Codex terminal. Repair has its own environment builder.
    excluded = {
        "CODEX_APP_TOOLS_PIPE_PATH", "CODEX_THREAD_ID", "CODEX_SESSION_ID",
        "CODEX_INTERNAL_ORIGINATOR_OVERRIDE", "CODEX_PERMISSION_PROFILE",
    }
    environment = {
        key: value for key, value in (base_env if base_env is not None else os.environ).items()
        if key not in excluded
    }
    if prepare_catalog and _CODEX_SCRIPT:
        prepare_chat_model_catalog(
            chat_home, shutil.which("node") or "node", _CODEX_SCRIPT,
            source_cache=Path(_CODEX_HOME) / "models_cache.json",
        )
    # Keep the growing skill list off argv: Windows limits command lines to 32K.
    config_path = chat_home / "config.toml"
    config_text = _build_disabled_skills_override(_discover_codex_skill_files()) + "\n"
    if not config_path.is_file() or config_path.read_text(encoding="utf-8") != config_text:
        temporary = chat_home / f"config-{uuid.uuid4().hex}.tmp"
        temporary.write_text(config_text, encoding="utf-8")
        temporary.replace(config_path)
    chat_profile_root = str(chat_home.parent)
    return {
        **environment,
        "NO_COLOR": "1",
        "CODEX_HOME": str(chat_home),
        "HOME": chat_profile_root,
        "USERPROFILE": chat_profile_root,
    }


def _build_codex_chat_command(
    node: str,
    script: str,
    workspace: str,
    model: str,
    image_paths=None,
    *,
    reasoning_summary: str | None = None,
) -> list[str]:
    summary = (
        reasoning_summary
        if reasoning_summary in _CODEX_REASONING_SUMMARIES
        else _codex_reasoning_summary()
    )
    overrides = [
        'model_verbosity="high"',
        'model_reasoning_effort="high"',
        f"model_reasoning_summary={json.dumps(summary)}",
        f"model_instructions_file={json.dumps(str(_CODEX_COMPANION_INSTRUCTIONS_FILE), ensure_ascii=False)}",
        f"model_catalog_json={json.dumps(str(Path(_CODEX_CHAT_HOME) / 'companion-models.json'), ensure_ascii=False)}",
        "features.shell_tool=false",
        "features.multi_agent=false",
        "features.multi_agent_v2=false",
        "features.code_mode=false",
        "features.code_mode_only=false",
        "features.goals=false",
        "features.sleep_tool=false",
        "features.plugins=false",
        "features.apps=false",
        "features.image_generation=false",
        "features.skill_search=false",
        "features.skill_mcp_dependency_install=false",
        "features.view_image=true",
        "features.tool_suggest=false",
        'web_search="disabled"',
        "tools.experimental_request_user_input.enabled=false",
        "tools.update_plan.enabled=false",
        "features.remote_plugin=false",
        "include_apps_instructions=false",
        "include_permissions_instructions=false",
        "include_collaboration_mode_instructions=false",
        "include_environment_context=false",
    ]
    return build_codex_app_server_command(node, script, overrides)


_CODEX_SENTINEL_INSTRUCTIONS = "You are the AionsHome sentinel classifier. Follow the user prompt exactly and return only the requested result. Do not use tools."


def _build_codex_sentinel_command(
    node: str,
    script: str,
) -> list[str]:
    """Build a small, tool-free Codex profile for latency-sensitive patrols."""
    overrides = [
        'model_reasoning_effort="none"',
        'model_verbosity="low"',
        f"developer_instructions={json.dumps(_CODEX_SENTINEL_INSTRUCTIONS)}",
        "features.shell_tool=false",
        "features.multi_agent=false",
        'features.multi_agent_v2={ root_agent_usage_hint_text = "", multi_agent_mode_hint_text = "" }',
        "features.remote_plugin=false",
        "include_apps_instructions=false",
        "include_permissions_instructions=false",
        "include_collaboration_mode_instructions=false",
        "include_environment_context=false",
    ]
    return build_codex_app_server_command(node, script, overrides)


_CODEX_REASONING_SUMMARIES = {"auto", "concise", "detailed", "none"}
_CODEX_SEMAPHORE_LOOP = None
_CODEX_SEMAPHORE_LIMIT = 0
_CODEX_SEMAPHORE: asyncio.Semaphore | None = None


def _codex_reasoning_summary(settings: dict | None = None) -> str:
    value = str((settings if settings is not None else SETTINGS).get(
        "codex_reasoning_summary", "auto"
    ) or "auto").strip().lower()
    return value if value in _CODEX_REASONING_SUMMARIES else "auto"


def _codex_max_concurrency(settings: dict | None = None) -> int:
    raw = (settings if settings is not None else SETTINGS).get(
        "codex_max_concurrent_requests", 2
    )
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = 2
    return min(8, max(1, value))


def _codex_semaphore() -> asyncio.Semaphore:
    global _CODEX_SEMAPHORE_LOOP, _CODEX_SEMAPHORE_LIMIT, _CODEX_SEMAPHORE
    loop = asyncio.get_running_loop()
    limit = _codex_max_concurrency()
    if (
        _CODEX_SEMAPHORE is None
        or _CODEX_SEMAPHORE_LOOP is not loop
        or _CODEX_SEMAPHORE_LIMIT != limit
    ):
        _CODEX_SEMAPHORE_LOOP = loop
        _CODEX_SEMAPHORE_LIMIT = limit
        _CODEX_SEMAPHORE = asyncio.Semaphore(limit)
    return _CODEX_SEMAPHORE


def _normalize_codex_app_server_usage(usage: dict | None) -> dict:
    usage = usage or {}
    return {
        "input_tokens": usage.get("inputTokens", usage.get("input_tokens", 0)),
        "cached_input_tokens": usage.get(
            "cachedInputTokens", usage.get("cached_input_tokens", 0)
        ),
        "output_tokens": usage.get("outputTokens", usage.get("output_tokens", 0)),
        "reasoning_output_tokens": usage.get(
            "reasoningOutputTokens", usage.get("reasoning_output_tokens", 0)
        ),
        "total_tokens": usage.get("totalTokens", usage.get("total_tokens", 0)),
    }


def _usage_int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _apply_codex_usage_meta(meta: dict | None, usage: dict | None) -> None:
    if meta is None or not usage:
        return

    input_tokens = _usage_int(usage.get("input_tokens"))
    output_tokens = _usage_int(usage.get("output_tokens"))
    total_tokens = _usage_int(usage.get("total_tokens")) or input_tokens + output_tokens
    cached_tokens = _usage_int(usage.get("cached_input_tokens"))
    reasoning_tokens = _usage_int(usage.get("reasoning_output_tokens"))

    meta["prompt_tokens"] = input_tokens
    meta["completion_tokens"] = output_tokens
    meta["total_tokens"] = total_tokens

    raw = dict(usage)
    raw.setdefault("prompt_tokens", input_tokens)
    raw.setdefault("completion_tokens", output_tokens)
    raw.setdefault("total_tokens", total_tokens)

    if cached_tokens:
        prompt_details = dict(raw.get("prompt_tokens_details") or {})
        prompt_details.setdefault("cached_tokens", cached_tokens)
        raw["prompt_tokens_details"] = prompt_details

    if reasoning_tokens:
        completion_details = dict(raw.get("completion_tokens_details") or {})
        completion_details.setdefault("reasoning_tokens", reasoning_tokens)
        raw["completion_tokens_details"] = completion_details

    meta["raw"] = raw


@logged_ai_call("codex_cli")
async def call_codex_cli(messages: list, model: str, meta: dict | None = None,
                         temperature: float | None = None, max_tokens: int | None = None,
                         *, include_audio: bool = False):
    """通过请求级 Codex App Server 会话增量返回正文与可读推理摘要。"""
    image_paths = _collect_cli_image_paths(messages)
    audio_paths = _collect_cli_media_paths(messages, "audio/") if include_audio else ()
    developer_instructions, remaining_messages = _split_codex_chat_messages(messages)
    prompt = _build_cli_prompt(remaining_messages, include_image_refs=False, include_audio_refs=False)

    node = shutil.which("node") or "node"
    if not _CODEX_SCRIPT:
        yield "[CodexCLI错误] 未找到 Codex CLI，请检查 Connor-Codex/node_modules/@openai/codex 是否已安装"
        return

    if not _CODEX_COMPANION_INSTRUCTIONS_FILE.is_file():
        yield "[CodexCLI错误] 陪伴模式基础指令文件缺失，已停止启动 Codex CLI"
        return

    reasoning_summary = _codex_reasoning_summary()
    cmd = _build_codex_chat_command(
        node,
        _CODEX_SCRIPT,
        _CODEX_WORKSPACE,
        model,
        image_paths=image_paths,
        reasoning_summary=reasoning_summary,
    )

    try:
        env = _build_codex_chat_environment()
        cwd = env.get("CODEX_HOME") or _CODEX_CHAT_HOME
        acquired = False
        resume_tid: str | None = None
        pool_key: tuple[str, str, str] | None = None
        use_pool = bool(model) and len(developer_instructions) >= _CODEX_CACHE_MIN_DEV_CHARS
        if use_pool:
            dev_hash = hashlib.sha256(developer_instructions.encode("utf-8")).hexdigest()[:16]
            pool_key = (model, dev_hash, reasoning_summary)
            acquired, resume_tid, stale_tids = _CODEX_CHAT_THREAD_POOL.acquire(pool_key)
            for stale_tid in stale_tids:
                _schedule_codex_thread_delete(cmd, env, cwd, stale_tid)

        try:
            async with _codex_semaphore():
                await record_cli_prompt(
                    prompt,
                    instructions_file=_CODEX_COMPANION_INSTRUCTIONS_FILE,
                    developer=developer_instructions,
                    images=(*image_paths, *audio_paths),
                )
                stream_kwargs: dict = {
                    "env": env,
                    "cwd": cwd,
                    "model": model,
                    "prompt": prompt,
                    "image_paths": list(image_paths),
                    "audio_paths": list(audio_paths),
                    "reasoning_summary": reasoning_summary,
                    "developer_instructions": developer_instructions,
                }
                if acquired and pool_key is not None:
                    def _on_thread_clean(tid: str, _key=pool_key) -> None:
                        _CODEX_CHAT_THREAD_POOL.mark_clean(_key, tid)

                    def _on_thread_broken(tid: str, _key=pool_key) -> None:
                        broken_tid = _CODEX_CHAT_THREAD_POOL.mark_broken(_key, tid)
                        if broken_tid:
                            _schedule_codex_thread_delete(cmd, env, cwd, broken_tid)

                    stream_kwargs.update(
                        persist_thread=True,
                        resume_thread_id=resume_tid,
                        on_thread_clean=_on_thread_clean,
                        on_thread_broken=_on_thread_broken,
                    )

                async for event in own_stream(stream_codex_app_server(cmd, **stream_kwargs)):
                    if event.kind == "text_delta" and event.text:
                        yield event.text
                    elif event.kind == "reasoning_delta" and event.text:
                        if meta is not None:
                            current = str(meta.get("reasoning_content") or "")
                            meta["reasoning_content"] = current + event.text
                        yield StreamActivity()
                    elif event.kind == "usage":
                        _apply_codex_usage_meta(
                            meta,
                            _normalize_codex_app_server_usage(event.usage),
                        )
                        yield StreamActivity()
                    elif event.kind == "activity":
                        yield StreamActivity()
        finally:
            if acquired and pool_key is not None:
                _CODEX_CHAT_THREAD_POOL.release(pool_key)
    except FileNotFoundError as error:
        yield f"[CodexCLI错误] 无法启动 Codex CLI 进程：{error}"
    except Exception as e:
        yield f"[CodexCLI错误] {e}"


@logged_ai_call("codex_sentinel")
async def call_codex_sentinel(
    prompt: str,
    *,
    model: str = "gpt-6-luna",
    image_b64: str | None = None,
    mime_type: str = "image/jpeg",
    timeout: int = 60,
    use_chat_slot: bool = True,
) -> str:
    """Run one isolated Luna sentinel turn through the local Codex login."""
    if not _CODEX_SCRIPT:
        raise RuntimeError("未找到 Codex CLI，无法使用 GPT-6 Luna 哨兵线路")

    node = shutil.which("node") or "node"
    command = _build_codex_sentinel_command(node, _CODEX_SCRIPT)
    env = _build_codex_chat_environment(
        codex_home=_CODEX_SENTINEL_HOME,
        prepare_catalog=False,
    )

    async def _run(workspace: str, image_paths: list[str]) -> str:
        chunks: list[str] = []
        # The post-sentinel has its own serial worker and must not reserve a
        # foreground chat slot. Existing callers retain their original limit.
        async with (_codex_semaphore() if use_chat_slot else nullcontext()):
            await record_cli_prompt(prompt, developer=_CODEX_SENTINEL_INSTRUCTIONS, images=image_paths)
            async for event in stream_codex_app_server(
                command,
                env=env,
                cwd=workspace,
                model=model,
                prompt=prompt,
                image_paths=image_paths,
                reasoning_summary="none",
            ):
                if event.kind == "text_delta" and event.text:
                    chunks.append(event.text)
        return "".join(chunks).strip()

    with tempfile.TemporaryDirectory(prefix="aionshome-sentinel-") as temp_dir:
        image_paths: list[str] = []
        if image_b64:
            suffix = mimetypes.guess_extension(mime_type) or ".jpg"
            image_path = Path(temp_dir) / f"sentinel_input{suffix}"
            image_path.write_bytes(base64.b64decode(image_b64))
            image_paths.append(str(image_path))
        try:
            return await asyncio.wait_for(
                _run(temp_dir, image_paths),
                timeout=max(1, int(timeout)),
            )
        except TimeoutError as error:
            raise RuntimeError(f"GPT-6 Luna 哨兵调用超过 {timeout} 秒") from error


# ── 非流式调用（收集流式输出） ────────────────────
def _cleanup_model_raw_responses(log_dir: Path = MODEL_RAW_RESPONSE_DIR, now: float | None = None) -> int:
    """删除超过三天的非流式模型原始响应日志。"""
    cutoff = float(now if now is not None else time.time()) - MODEL_RAW_RESPONSE_RETENTION_SECONDS
    if not log_dir.exists():
        return 0
    removed = 0
    for path in log_dir.glob("*.json"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def _save_model_raw_response(
    *,
    messages: list,
    model_key: str,
    trace_label: str,
    raw_response: str,
    filtered_response: str,
    error: str = "",
    started_at: float,
    finished_at: float,
    usage: dict | None = None,
    log_dir: Path = MODEL_RAW_RESPONSE_DIR,
) -> Path | None:
    """保存模型调用的原始返回和请求上下文，供近三天故障追踪。"""
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        _cleanup_model_raw_responses(log_dir, finished_at)
        safe_label = re.sub(r"[^0-9A-Za-z_.-]+", "_", trace_label or "simple_ai_call").strip("_")[:60]
        stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(started_at))
        path = log_dir / f"{stamp}_{safe_label or 'simple_ai_call'}_{uuid.uuid4().hex[:8]}.json"
        payload = {
            "started_at": started_at,
            "finished_at": finished_at,
            "duration_seconds": round(max(0.0, finished_at - started_at), 3),
            "trace_label": trace_label or "simple_ai_call",
            "model_key": model_key,
            "provider": (MODELS.get(model_key) or {}).get("provider", "unknown"),
            "request_messages": messages,
            "raw_response": raw_response,
            "filtered_response": filtered_response,
            "error": error,
            "usage": usage or {},
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        return path
    except Exception as exc:
        print(f"[model_raw_response] 保存失败: {exc}")
        return None


# 服务启动时也执行一次，避免长时间没有新调用时遗留过期日志。
_cleanup_model_raw_responses()


async def simple_ai_call(
    messages: list,
    model_key: str,
    temperature: float | None = None,
    *,
    trace_label: str = "simple_ai_call",
    include_device_context: bool = False,
    usage: dict | None = None,
) -> str:
    """收集 stream_ai 的全部 chunk并留存三天原始响应，返回过滤状态行后的正文。"""
    model_key = resolve_model_key(model_key)
    started_at = time.time()
    full_text = ""
    raw_chunks = []
    error = ""
    try:
        async for chunk in stream_ai(
            messages,
            model_key,
            meta=usage,
            temperature=temperature,
            include_device_context=include_device_context,
        ):
            raw_chunks.append(chunk)
            if chunk.startswith(CLI_STATUS_PREFIX):
                continue
            full_text += chunk
        return full_text
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        _save_model_raw_response(
            messages=messages,
            model_key=model_key,
            trace_label=trace_label,
            raw_response="".join(raw_chunks),
            filtered_response=full_text,
            error=error,
            started_at=started_at,
            finished_at=time.time(),
            usage=usage,
        )


# ── 哨兵代看：为不支持视觉的模型描述图片 ─────────────
_IMAGE_MIME_PREFIXES = ("image/",)

def _messages_have_images(messages: list) -> bool:
    """检查消息列表中是否存在图片附件"""
    for m in messages:
        if m.get("role") != "user":
            continue
        atts = m.get("attachments", [])
        if isinstance(atts, str):
            try: atts = json.loads(atts) if atts else []
            except: atts = []
        for att in atts:
            fpath = _resolve_attachment_path(att)
            if fpath and fpath.exists():
                mime = mimetypes.guess_type(str(fpath))[0] or ""
                if mime.startswith("image/"):
                    return True
    return False


async def _sentinel_describe_images(messages: list) -> list:
    """用哨兵模型识别消息中的图片，将描述注入文本并剥离图片附件。
    优先使用用户配置的哨兵模型，失败则回退到 gemini-3.1-flash-lite。"""
    from memory import _call_sentinel_vision
    scfg = get_sentinel_config()

    result = []
    for m in messages:
        nm = dict(m)
        atts = nm.get("attachments", [])
        if isinstance(atts, str):
            try: atts = json.loads(atts) if atts else []
            except: atts = []

        if nm.get("role") != "user" or not atts:
            result.append(nm)
            continue

        img_descs = []
        non_img_atts = []
        for att in atts:
            fpath = _resolve_attachment_path(att)
            if not fpath or not fpath.exists():
                non_img_atts.append(att)
                continue
            mime = mimetypes.guess_type(str(fpath))[0] or ""
            if not mime.startswith("image/"):
                non_img_atts.append(att)
                continue
            # 识图
            img_b64 = base64.b64encode(fpath.read_bytes()).decode()
            prompt = "请详细描述这张图片的内容，包括画面中的人物、物体、文字、场景、颜色、构图等关键信息。用中文回答，尽量简洁但不遗漏重要细节。"
            desc = None
            try:
                desc = await _call_sentinel_vision(scfg, prompt, img_b64, mime, timeout=30)
            except Exception as e:
                print(f"[Vision Fallback] 哨兵模型识图失败: {e}，尝试回退 gemini-3.1-flash-lite")
                # 回退到 Gemini flash-lite
                fallback_cfg = {
                    "base_url": "",
                    "api_key": get_key("gemini_free"),
                    "model": "gemini-3.1-flash-lite",
                    "use_openai": False,
                }
                try:
                    desc = await _call_sentinel_vision(fallback_cfg, prompt, img_b64, mime, timeout=30)
                except Exception as e2:
                    print(f"[Vision Fallback] 回退模型也失败: {e2}")
            if desc:
                img_descs.append(f"[图片内容：{desc}]")
            else:
                img_descs.append("[图片内容：识别失败]")

        # 将图片描述注入到消息文本前面
        if img_descs:
            desc_text = "\n".join(img_descs)
            nm["content"] = f"{desc_text}\n{nm.get('content', '')}".strip()
        nm["attachments"] = non_img_atts
        result.append(nm)
    return result


# ── 统一调度 ──────────────────────────────────────
def with_current_device_context(
    messages: list,
    *,
    insert_at: int | None = None,
    add_acknowledgement: bool = False,
) -> list:
    prepared = [dict(message) for message in messages]
    if any(
        "【设备当前状态】" in str(message.get("content") or "")
        for message in prepared
    ):
        return prepared
    try:
        from activity import get_device_context_for_prompt
        device_context = get_device_context_for_prompt()
    except Exception:
        device_context = ""
    if not device_context:
        return prepared

    if insert_at is not None:
        index = max(0, min(len(prepared), int(insert_at)))
        prepared.insert(index, {"role": "user", "content": device_context})
        if add_acknowledgement:
            prepared.insert(index + 1, {
                "role": "assistant",
                "content": "收到，我会结合当前设备状态判断。",
            })
        return prepared

    for index in range(len(prepared) - 1, -1, -1):
        if prepared[index].get("role") in ("user", "cam_user", "cam_trigger"):
            content = str(prepared[index].get("content") or "").rstrip()
            prepared[index]["content"] = f"{content}\n\n{device_context}".strip()
            return prepared
    prepared.append({"role": "user", "content": device_context})
    return prepared


async def stream_ai(messages: list, model_key: str, meta: dict | None = None, temperature: float | None = None, max_tokens: int | None = None, cancel_event=None, *, include_device_context: bool = True, request_timeout: float = 120, include_thoughts: bool = False):
    # Older callers may still supply temperature; all routes use model defaults.
    temperature = None
    if include_device_context:
        messages = with_current_device_context(messages)
    model_key = resolve_model_key(model_key)
    normalized = []
    for m in messages:
        nm = dict(m)
        if nm["role"] in ("cam_user", "cam_trigger"):
            nm["role"] = "user"
        elif nm["role"] == "cam_log":
            nm["role"] = "assistant"
        normalized.append(nm)
    cfg = MODELS.get(model_key)
    if not cfg:
        yield f"[错误] 未知模型: {model_key}"
        return
    if is_model_deprecated(model_key):
        yield f"[错误] 模型线路已停用: {model_key}"
        return

    normalized = filter_audio_attachments_for_model(
        normalized,
        include_audio=bool(cfg.get("audio", False)),
    )
    normalized = filter_video_attachments_for_model(
        normalized,
        include_video=bool(cfg.get("video", False)),
    )

    # 非视觉模型 + 消息含图片 → 哨兵代看
    if not cfg.get("vision", True) and _messages_have_images(normalized):
        yield f"{CLI_STATUS_PREFIX}哨兵模型正在识别图片内容..."
        normalized = await _sentinel_describe_images(normalized)
        yield f"{CLI_STATUS_PREFIX}图片处理完成，正在等待模型回复..."
    async def _raw_chunks():
        if cfg["provider"] == "siliconflow":
            async for chunk in call_siliconflow(normalized, cfg["model"], meta, temperature, max_tokens):
                yield chunk
        elif cfg["provider"] in ("gemini", "vertex"):
            gemini_call = call_vertex if cfg["provider"] == "vertex" else call_gemini
            async for chunk in gemini_call(
                normalized, cfg["model"], meta, temperature, max_tokens,
                include_audio=bool(cfg.get("audio", False)),
                include_thoughts=include_thoughts,
                thinking_level=cfg.get("thinking_level"),
                include_video=bool(cfg.get("video", False)),
            ):
                yield chunk
        elif cfg["provider"] == "aipro":
            async for chunk in call_aipro(normalized, cfg["model"], meta, temperature, max_tokens):
                yield chunk
        elif cfg["provider"] == "custom_openai":
            async for chunk in call_custom_openai(normalized, cfg, meta, temperature, max_tokens, request_timeout=request_timeout):
                yield chunk
        elif cfg["provider"] == "gemini_cli":
            async for chunk in call_gemini_cli(normalized, cfg["model"], meta, temperature, max_tokens):
                yield chunk
        elif cfg["provider"] == "antigravity_cli":
            async for chunk in call_antigravity_cli(normalized, cfg["model"], meta, temperature, max_tokens):
                yield chunk
        elif cfg["provider"] == "antigravity_acp":
            async for chunk in call_antigravity_acp(normalized, cfg["model"], meta):
                yield chunk
        elif cfg["provider"] == "codex_cli":
            async for chunk in call_codex_cli(
                normalized, cfg["model"], meta, temperature, max_tokens,
                include_audio=bool(cfg.get("audio", False)),
            ):
                yield chunk
        else:
            yield f"[閿欒] 鏈煡 provider: {cfg.get('provider')}"

    think_filter = ThinkTagReasoningFilter(meta)
    async for chunk in _raw_chunks():
        if cancel_event and cancel_event.is_set():
            return
        if isinstance(chunk, StreamActivity):
            yield chunk
            continue
        if isinstance(chunk, str) and chunk.startswith(CLI_STATUS_PREFIX):
            yield chunk
            continue
        visible = think_filter.feed(chunk)
        if visible:
            yield visible
        elif chunk:
            # A real content chunk can be entirely hidden inside <think> tags.
            yield StreamActivity()

    tail = think_filter.flush()
    if tail and not (cancel_event and cancel_event.is_set()):
        yield tail
