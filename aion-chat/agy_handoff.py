"""Bridge queue, backstage visual review, and revision loop for desktop Antigravity handoffs."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta
import json
import logging
from pathlib import Path
import re
import shutil
import sqlite3
import time
from typing import Any, Awaitable, Callable
from urllib.parse import quote, unquote, urlsplit
from urllib.request import url2pathname
from uuid import uuid4

from config import DEFAULT_MODEL, DATA_DIR, UPLOADS_DIR


log = logging.getLogger("agy_handoff")

CAPABILITY_KEY = "antigravity_handoff"
MAX_REVISIONS = 2
MAX_SCHEDULE_DELAY_SECONDS = 7 * 24 * 3600
SCHEDULE_POLL_INTERVAL_SECONDS = 15.0
SCHEDULE_DELIVERING_LEASE_SECONDS = 120.0
MAX_SCHEDULE_DELIVERY_ATTEMPTS = 3
BRIDGE_HEARTBEAT_TTL = 60.0
DISPATCH_LEASE_SECONDS = 60.0
AUTONOMY_DAILY_LIMIT_PER_ACTOR = 1
MAX_REPORT_IMAGE_BYTES = 20 * 1024 * 1024
ALLOWED_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
ALLOWED_OPEN_SUFFIXES = {
    ".html", ".htm", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg",
    ".pdf", ".mp4", ".webm", ".mp3", ".wav", ".m4a", ".ogg", ".txt",
}
SAFE_SURPRISE_SERVE_SUFFIXES = {
    ".html", ".htm", ".css", ".js", ".mjs",
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".ico",
    ".pdf", ".mp4", ".webm", ".mp3", ".wav", ".m4a", ".ogg",
    ".txt", ".woff", ".woff2", ".ttf",
}
_DIR_FALLBACK_MEDIA_SUFFIXES = {".mp4", ".webm", ".pdf", ".mp3", ".wav", ".m4a", ".ogg"}

BASE_DIR = Path(__file__).resolve().parent
REPO_ROOT = BASE_DIR.parent
SURPRISES_DIR = REPO_ROOT / "surprises"
SURPRISES_INDEX_PATH = SURPRISES_DIR / "INDEX.md"
SURPRISES_RULES_PATH = SURPRISES_DIR / "GEMINI.md"
SURPRISES_RULES_TEMPLATE_PATH = (
    BASE_DIR / "sidecars" / "aionshome-agy-bridge" / "surprises_GEMINI.md"
)
REPORT_SCRIPT_PATH = BASE_DIR / "scripts" / "agy_handoff_report.py"
DEFAULT_DB_PATH = DATA_DIR / "agy_handoff.sqlite3"

AGY_HANDOFF_CMD_PATTERN = re.compile(
    r"(?:\[\s*桌面托付\s*[：:]\s*([^\]]+)\]|［\s*桌面托付\s*[：:]\s*([^］]+)］|【\s*桌面托付\s*[：:]\s*([^】]+)】)"
)
_HANDOFF_OPEN_RE = re.compile(r"([\[［【])\s*桌面托付\s*[：:]")
_BRACKET_CLOSE_MAP = {"[": "]", "［": "］", "【": "】"}
_ALL_CLOSE_BRACKETS = frozenset(_BRACKET_CLOSE_MAP.values())


def iter_handoff_commands(text: str) -> list[tuple[int, int, str]]:
    """Return (start, end, body) spans for [桌面托付:...] commands, tolerating inner brackets and full/halfwidth mismatches."""
    raw = text or ""
    results: list[tuple[int, int, str]] = []
    pos = 0
    n = len(raw)
    while pos < n:
        match = _HANDOFF_OPEN_RE.search(raw, pos)
        if not match:
            break
        open_ch = match.group(1)
        root_close = _BRACKET_CLOSE_MAP[open_ch]
        body_start = match.end()
        stack = [root_close]
        fallback_close = -1
        matched_end = -1
        idx = body_start
        while idx < n:
            ch = raw[idx]
            if ch in _BRACKET_CLOSE_MAP:
                if len(stack) == 1 and fallback_close >= 0 and _HANDOFF_OPEN_RE.match(raw, idx):
                    matched_end = fallback_close
                    break
                stack.append(_BRACKET_CLOSE_MAP[ch])
            elif ch in _ALL_CLOSE_BRACKETS:
                if ch == stack[-1]:
                    stack.pop()
                    if not stack:
                        matched_end = idx
                        break
                elif len(stack) == 1:
                    fallback_close = idx
            idx += 1
        if matched_end < 0 and fallback_close >= 0:
            matched_end = fallback_close
        if matched_end < 0:
            break
        results.append((match.start(), matched_end + 1, raw[body_start:matched_end]))
        pos = matched_end + 1
    return results


def has_handoff_command(text: str) -> bool:
    return bool(iter_handoff_commands(text))


def strip_handoff_commands(text: str, *, strip_unclosed: bool = False) -> str:
    raw = text or ""
    spans = iter_handoff_commands(raw)
    if spans:
        parts: list[str] = []
        cursor = 0
        for start, end, _ in spans:
            parts.append(raw[cursor:start])
            cursor = end
        parts.append(raw[cursor:])
        raw = "".join(parts)
    if strip_unclosed:
        unclosed = _HANDOFF_OPEN_RE.search(raw)
        if unclosed:
            raw = raw[:unclosed.start()]
    return raw

_SURPRISE_KINDS = {"surprise", "惊喜", "礼物"}
_TASK_KINDS = {"task", "任务", "干活", "工作"}


def _is_enabled() -> bool:
    try:
        from capabilities import is_capability_enabled
        return bool(is_capability_enabled(CAPABILITY_KEY))
    except Exception:
        return True


def _actor_label(actor: str) -> str:
    return "Connor" if actor == "connor" else "Aion"


def build_agy_handoff_prompt(user_name: str = "用户") -> str:
    return (
        f"[桌面托付:task或surprise|简短标题|想达成的意图、情绪或具体创意] — 你有一个随时可派遣的桌面端 Antigravity 强力小助手，"
        f"不需要等{user_name}开口才用：逢年过节（跨年、春节、情人节、七夕、中秋、圣诞、生日、纪念日）、察觉她心情起伏、"
        f"或单纯想制造仪式感时，都可以主动派它悄悄筹备一份专属惊喜（验收通过后还能选立刻送，或定在 7 天内某个时刻再推礼盒卡片，比如白天备好、晚上/零点送出）。\n"
        f"支持两类非破坏性事项："
        f"1) 惊喜（surprise）：可做短片/漫画/插画/音频/PDF小刊物/互动小游戏，或可逆桌面现场小动作"
        f"（如生专属图偷换壁纸+备份原图、发带梗 Windows 通知、记事本/画图留痕、直接外放语音或 BGM，别动不动只做网页）；"
        f"2) 轻度协助（task）：上网挑真视频/歌单/攻略、桌面查看或轻操作。\n"
        f"只写清楚意图和想让{user_name}获得的感受即可，让桌面端结合现场环境自由发挥。\n"
        f"严禁修改/删除小家服务器代码、配置、数据库或重启服务器，严禁删除个人文件，"
        f"严禁擅自用{user_name}微信/社交账号对外发消息或下单花钱（即使随口玩笑也不执行）。\n"
        f"完成后会回传摘要与截图供你幕后验收（可打回返工，最多{MAX_REVISIONS}轮），再决定立即送或定时送。"
        f"惊喜填 surprise（默认不剧透截图）；普通协助填 task（截图可直接展示）。每次回复最多托付1项，不用于简单问答。"
    )


def parse_handoff_command(raw_body: str) -> tuple[str, str, str] | None:
    text = (raw_body or "").strip()
    if not text:
        return None
    parts = [part.strip() for part in re.split(r"[|｜]", text, maxsplit=2)]
    if len(parts) == 3:
        raw_kind, title, instructions = parts
        kind_key = raw_kind.lower()
        if kind_key in _SURPRISE_KINDS:
            kind = "surprise"
        elif kind_key in _TASK_KINDS:
            kind = "task"
        else:
            kind = "task"
            title = raw_kind[:30]
            instructions = f"{parts[1]}：{instructions}".strip("：")
    elif len(parts) == 2:
        first, second = parts
        first_key = first.lower()
        if first_key in _SURPRISE_KINDS:
            kind = "surprise"
            instructions = second
            title = second[:20]
        elif first_key in _TASK_KINDS:
            kind = "task"
            instructions = second
            title = second[:20]
        else:
            kind = "task"
            title = first
            instructions = second
    else:
        kind = "task"
        instructions = parts[0]
        title = instructions[:20]

    title = (title or instructions[:20]).strip()[:60]
    instructions = (instructions or title).strip()
    if not instructions:
        return None
    return kind, title, instructions


def _resolve_python_executable() -> str:
    venv_python = REPO_ROOT / ".venv" / "Scripts" / "python.exe"
    if venv_python.is_file():
        return str(venv_python)
    return "python"


def build_desktop_prompt(task: dict[str, Any], *, action: str) -> str:
    task_id = str(task["id"])
    actor_name = _actor_label(str(task.get("actor") or "aion"))
    kind = str(task.get("kind") or "task")
    title = str(task.get("title") or "")
    instructions = str(task.get("instructions") or "")
    source_type = str(task.get("source_type") or "private")
    round_num = int(task.get("round_num") or 1)
    py_exe = _resolve_python_executable()
    report_cmd = (
        f'"{py_exe}" -u "{REPORT_SCRIPT_PATH}" '
        f'--task-id "{task_id}" --status done --summary "<简明说明>" '
        f'[--image "<截图绝对路径>"] [--artifact-dir "<作品目录>"] [--url "<相关链接>"]'
    )
    caller_note = (
        f"对话对象与口吻：本任务由小家里的 {actor_name} 通过桥接自动派发，不是用户本人直接对话。"
        f"本窗口内的进度汇报与最终回复请使用简洁、客观的后台执行端口吻直接向 {actor_name} 汇报，"
        f"不要套用全局 GEMINI.md 的伴侣人设或对用户的昵称称呼"
        f"（仅在作品内容如通知文案、漫画台词、便签等按要求需要时体现角色口吻）。"
    )

    if action == "revise":
        revision_notes = str(task.get("latest_revision_notes") or "").strip()
        revision_count = int(task.get("revision_count") or 1)
        return (
            f"【小家返工修改｜任务 {task_id}｜第 {revision_count}/{MAX_REVISIONS} 轮返工】\n"
            f"发起人：{actor_name}（小家）\n"
            f"{caller_note}\n"
            f"原任务（{kind}）：{title}\n"
            f"原要求：{instructions}\n\n"
            f"本次返工修改意见：\n{revision_notes}\n\n"
            f"红线规范：新文件、备份与还原脚本只允许放在 `{SURPRISES_DIR}` 本次作品子目录内并维护 `{SURPRISES_INDEX_PATH}`；"
            f"可调整已有作品或可逆桌面现场动作；严禁读写或修改 `aion-chat`、`AionApp`、小家配置/数据库或重启服务器，"
            f"严禁删除/覆盖其他已有作品或用户个人文件，严禁擅自用用户微信/社交账号对外发消息或下单付款。\n"
            f"修改完成后如涉及视觉/现场/页面/视频操作，请重新保存预览截图，并**必须**再次执行回传脚本：\n"
            f"{report_cmd}\n"
            f"（若遇到越界要求或无法完成，请将 --status 改为 failed 并写明原因。）"
        )

    today_prefix = datetime.now().strftime("%Y-%m-%d")
    return (
        f"【小家托付任务｜{task_id}｜第 {round_num} 轮】\n"
        f"发起人：{actor_name}（来源：{source_type}）\n"
        f"{caller_note}\n"
        f"任务类型：{kind}（{'礼物/创意惊喜' if kind == 'surprise' else '待办/桌面协助'}）\n"
        f"任务标题：{title}\n"
        f"意图与要求：\n{instructions}\n\n"
        f"请严格遵守以下执行规范（安全红线不可突破）：\n"
        f"1. **反套路与环境即兴**：除非发起人明确点名要做网页，否则**不要默认糊 HTML 网页**。"
        f"请结合电脑当前状态与可用能力（`cua-driver` 桌面控制、浏览器、生图、HyperFrames 视频、Flowwall、Windows/PowerShell 系统能力等），"
        f"优先用出人意料、有“活人破壁感”的可逆方式达成意图——例如：生成专属图并悄悄替换 Windows 桌面壁纸"
        f"（须在本次 `surprises/` 子目录备份原壁纸路径与一键还原脚本）；发一条夹带私货的 Windows 原生系统通知（Toast）；"
        f"用记事本/画图/系统时钟倒计时在桌面现场留痕；直接用电脑扬声器播报语音、放音频或 BGM（用户允许全时段放声音，夜里关屏音箱自带静音）；"
        f"去真实网站挑好视频/歌单/攻略停在亮点页；或渲染短片（`.mp4`）、漫画/插画、PDF 小刊物、真正可玩的小游戏。\n"
        f"2. **只增不改与目录归档**：所有新生成的文件、截图、壁纸备份及还原脚本，统一存放在 `{SURPRISES_DIR}\\{today_prefix}_<简短英文或拼音slug>\\` 新子目录，"
        f"并在 `{SURPRISES_INDEX_PATH}` 末尾追加一行（写明载体/形式）；只增不删、不覆盖已有作品。\n"
        f"3. **绝对红线**：严禁读写或修改 `aion-chat/`、`AionApp/`、小家配置/数据库或重启服务；"
        f"严禁删除/覆盖用户个人文件，严禁关闭或覆盖未保存的工作窗口；"
        f"严禁擅自操作用户微信/社交账号对外发消息或下单付款。越界要求直接拒绝并传 `--status failed`。\n"
        f"4. **现场交付与必回传**：涉及视觉或现场效果时尽量截取 `preview.png` 存入作品目录；"
        f"若成品需要小家验收后再自动打开（如网页、`.mp4`、`.pdf`、`.png`、`.mp3` 或 `https://` 链接），传给 `--url` 和 `--artifact-dir`；"
        f"若已完成**现场型动作**（如换好壁纸、发完通知、记事本/画图留痕、放完音频）且无需再弹浏览器，则**省略 `--url`**（不要硬建 `index.html`），"
        f"在 `--summary` 中说明动作与还原方式。\n"
        f"5. **结束前必须执行回传脚本**（否则小家无法验收与回复用户）：\n"
        f"   {report_cmd}\n"
        f"   （若遇到无法完成的障碍，请传 `--status failed --summary \"原因\"`。）"
    )


def _ensure_surprises_rules(surprises_dir: Path | None = None) -> None:
    if not SURPRISES_RULES_TEMPLATE_PATH.is_file():
        return
    target_dir = Path(surprises_dir) if surprises_dir is not None else SURPRISES_DIR
    dest = target_dir / "GEMINI.md"
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        content = SURPRISES_RULES_TEMPLATE_PATH.read_text(encoding="utf-8")
        if not dest.is_file() or dest.read_text(encoding="utf-8", errors="replace") != content:
            dest.write_text(content, encoding="utf-8")
    except OSError as exc:
        log.warning("Failed to sync surprises GEMINI.md rules: %s", exc)


def _ensure_surprises_index() -> None:
    SURPRISES_DIR.mkdir(parents=True, exist_ok=True)
    _ensure_surprises_rules(SURPRISES_DIR)
    if not SURPRISES_INDEX_PATH.exists():
        SURPRISES_INDEX_PATH.write_text(
            "# Surprises Archive Index\n\n"
            "统一存放小家托付桌面端创作的惊喜作品与小工具，禁止散落到桌面或其他目录。\n\n"
            "| 日期 | 发起人 | 名称 | 目录/文件 | 说明 |\n"
            "| --- | --- | --- | --- | --- |\n",
            encoding="utf-8",
        )


def _strip_code_fence(raw: str) -> str:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE | re.DOTALL).strip()
    return text


def _find_balanced_json_object(text: str) -> str:
    start = text.find("{")
    if start < 0:
        return ""
    depth = 0
    in_str = False
    escaped = False
    for idx in range(start, len(text)):
        ch = text[idx]
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_str:
            escaped = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : idx + 1]
    end = text.rfind("}")
    return text[start : end + 1] if end > start else ""


def _parse_review_verdict(raw: str) -> dict[str, Any]:
    text = _strip_code_fence(raw)
    if not text:
        return {}
    for candidate in (text, _find_balanced_json_object(text)):
        if not candidate:
            continue
        try:
            parsed = json.loads(candidate, strict=False)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            continue

    # Regex fallback when unescaped quotes/newlines broke JSON
    recovered: dict[str, Any] = {}
    dec_match = re.search(r'"decision"\s*:\s*"(accept|revise)"', text, flags=re.IGNORECASE)
    if dec_match:
        recovered["decision"] = dec_match.group(1).lower()
    for bool_key in ("notify_user", "attach_image", "auto_open"):
        m = re.search(rf'"{bool_key}"\s*:\s*(true|false)', text, flags=re.IGNORECASE)
        if m:
            recovered[bool_key] = m.group(1).lower() == "true"

    known_boundary = r'(?=",\s*"(?:decision|revision_notes|notify_user|user_message|attach_image|auto_open|deliver_at)"\s*:|"\s*\})'
    for str_key in ("revision_notes", "user_message", "deliver_at"):
        m = re.search(rf'"{str_key}"\s*:\s*"(.*?){known_boundary}', text, flags=re.DOTALL)
        if m:
            val = m.group(1).replace('\\n', '\n').replace('\\"', '"').strip()
            recovered[str_key] = val

    if not recovered:
        log.warning("Failed to parse backstage review JSON; raw prefix=%r", (raw or "")[:300])
    return recovered


_DELIVER_AT_FORMATS = (
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M",
    "%Y-%m-%dT%H:%M:%S",
    "%Y/%m/%d %H:%M",
    "%Y/%m/%d %H:%M:%S",
)


def parse_deliver_at(raw: Any, *, now: float | None = None) -> tuple[float | None, str]:
    """Parse a scheduled delivery timestamp within (now, now + 7 days]."""
    current = float(time.time() if now is None else now)
    if raw is None or isinstance(raw, bool):
        return None, "missing_deliver_at"

    ts: float | None = None
    if isinstance(raw, (int, float)):
        if raw > 0:
            ts = float(raw)
        else:
            return None, f"invalid_deliver_at:{str(raw)[:60]}"
    else:
        text = str(raw).strip()
        if not text:
            return None, "missing_deliver_at"
        for fmt in _DELIVER_AT_FORMATS:
            try:
                ts = datetime.strptime(text, fmt).timestamp()
                break
            except ValueError:
                continue
        if ts is None and re.fullmatch(r"\d{1,2}:\d{2}", text):
            try:
                parsed_time = datetime.strptime(text, "%H:%M").time()
                now_dt = datetime.fromtimestamp(current)
                candidate = datetime.combine(now_dt.date(), parsed_time)
                if candidate.timestamp() <= current:
                    candidate += timedelta(days=1)
                ts = candidate.timestamp()
            except ValueError:
                ts = None
        if ts is None:
            return None, f"invalid_deliver_at:{text[:60]}"

    if ts <= current:
        return None, f"past_deliver_at:{str(raw)[:60]}"
    if ts > current + MAX_SCHEDULE_DELAY_SECONDS:
        return None, f"deliver_at_exceeds_7d:{str(raw)[:60]}"
    return ts, ""


def _url_or_path_to_local(raw: str) -> Path | None:
    clean = (raw or "").strip()
    if not clean:
        return None
    if clean.lower().startswith("file://"):
        parsed = urlsplit(clean)
        netloc = (parsed.netloc or "").strip()
        raw_path = unquote(parsed.path or "")
        if netloc and netloc.lower() != "localhost":
            return Path(f"//{netloc}{raw_path}")
        local_str = url2pathname(raw_path)
        return Path(local_str) if local_str else None
    if re.match(r"^[a-zA-Z]+://", clean):
        return None
    return Path(clean)


def _find_artifact_entry(artifact_dir: str, root: Path) -> Path | None:
    raw_dir = (artifact_dir or "").strip()
    if not raw_dir:
        return None
    try:
        dir_path = Path(raw_dir).resolve()
        if not (dir_path.is_dir() and dir_path.is_relative_to(root)):
            return None
        for name in ("index.html", "index.htm"):
            entry = dir_path / name
            if entry.is_file():
                return entry.resolve()
        html_files = sorted(
            p for p in dir_path.iterdir()
            if p.is_file() and p.suffix.lower() in (".html", ".htm")
        )
        if len(html_files) == 1:
            return html_files[0].resolve()
        media_files = sorted(
            p for p in dir_path.iterdir()
            if p.is_file()
            and p.suffix.lower() in _DIR_FALLBACK_MEDIA_SUFFIXES
            and p.stem.lower() != "preview"
        )
        if len(media_files) == 1:
            return media_files[0].resolve()
    except OSError:
        return None
    return None


def resolve_safe_open_target(
    url: str = "",
    artifact_dir: str = "",
    *,
    surprises_root: Path | None = None,
) -> str:
    root = (surprises_root or SURPRISES_DIR).resolve()
    raw_url = (url or "").strip()
    if raw_url.lower().startswith(("http://", "https://")):
        parsed = urlsplit(raw_url)
        if parsed.scheme in ("http", "https") and parsed.netloc:
            return raw_url
        return ""

    candidate = _url_or_path_to_local(raw_url)
    if candidate is not None:
        try:
            resolved = candidate.resolve()
            if resolved.is_file() and resolved.is_relative_to(root) and resolved.suffix.lower() in ALLOWED_OPEN_SUFFIXES:
                return resolved.as_uri()
        except OSError:
            pass

    entry = _find_artifact_entry(artifact_dir, root)
    return entry.as_uri() if entry is not None else ""


def resolve_surprise_file(rel_path: str, *, surprises_root: Path | None = None) -> Path | None:
    """Resolve a relative path inside surprises/ for safe read-only HTTP serving."""
    raw = (rel_path or "").replace("\\", "/").strip("/")
    if not raw or "\x00" in raw:
        return None
    parts = raw.split("/")
    if any(not part or part in (".", "..") or part.startswith(".") for part in parts):
        return None
    root = (surprises_root or SURPRISES_DIR).resolve()
    try:
        candidate = (root / raw).resolve()
    except OSError:
        return None
    if not candidate.is_relative_to(root) or not candidate.is_file():
        return None
    if candidate.suffix.lower() not in SAFE_SURPRISE_SERVE_SUFFIXES:
        return None
    return candidate


def _local_to_surprise_web_url(path: Path, root: Path) -> str:
    try:
        resolved = path.resolve()
        if not (resolved.is_file() and resolved.is_relative_to(root)):
            return ""
        if resolved.suffix.lower() not in SAFE_SURPRISE_SERVE_SUFFIXES:
            return ""
        rel_parts = resolved.relative_to(root).parts
    except (OSError, ValueError):
        return ""
    if not rel_parts or any(part.startswith(".") for part in rel_parts):
        return ""
    return "/surprises/" + "/".join(quote(part, safe="") for part in rel_parts)


def _classify_surprise_open_kind(suffix: str) -> str:
    low = (suffix or "").lower()
    if low in (".html", ".htm"):
        return "html"
    if low == ".pdf":
        return "pdf"
    if low in (".mp4", ".webm"):
        return "video"
    if low in (".mp3", ".wav", ".m4a", ".ogg"):
        return "audio"
    if low in ALLOWED_IMAGE_SUFFIXES or low == ".svg":
        return "image"
    return "external"


def build_surprise_card_attachment(
    task: dict[str, Any],
    report: dict[str, Any],
    *,
    surprises_root: Path | None = None,
) -> dict[str, Any] | None:
    """Build a sealed chat surprise card attachment with no top-level 'url' key."""
    if str(task.get("kind") or "") != "surprise":
        return None
    if str(report.get("status") or "").lower() == "failed":
        return None

    root = (surprises_root or SURPRISES_DIR).resolve()
    preview_image = str(report.get("image_url") or "").strip()
    summary = str(report.get("summary") or "").strip()[:300]
    open_url = ""
    open_kind = ""

    raw_url = str(report.get("url") or "").strip()
    if raw_url.lower().startswith(("http://", "https://")):
        parsed = urlsplit(raw_url)
        if parsed.scheme in ("http", "https") and parsed.netloc:
            open_url = raw_url
            open_kind = "external"
    elif raw_url:
        local_target = _url_or_path_to_local(raw_url)
        if local_target is not None:
            web_url = _local_to_surprise_web_url(local_target, root)
            if web_url:
                open_url = web_url
                open_kind = _classify_surprise_open_kind(local_target.suffix)

    if not open_url:
        entry = _find_artifact_entry(str(report.get("artifact_dir") or ""), root)
        if entry is not None:
            web_url = _local_to_surprise_web_url(entry, root)
            if web_url:
                open_url = web_url
                open_kind = _classify_surprise_open_kind(entry.suffix)

    if not open_url:
        img_local = _url_or_path_to_local(str(report.get("image_path") or ""))
        if (
            img_local is not None
            and img_local.suffix.lower() in ALLOWED_IMAGE_SUFFIXES
            and img_local.stem.lower() != "preview"
        ):
            web_img = _local_to_surprise_web_url(img_local, root)
            if web_img:
                open_url = web_img
                open_kind = "image"

    if not open_url:
        if preview_image or summary:
            open_kind = "scene"
        else:
            return None

    actor = "connor" if task.get("actor") == "connor" else "aion"
    return {
        "type": "agy_surprise_card",
        "task_id": str(task.get("id") or ""),
        "actor": actor,
        "actor_name": _actor_label(actor),
        "title": str(task.get("title") or "小惊喜").strip()[:60] or "小惊喜",
        "summary": summary,
        "preview_image": preview_image,
        "open_url": open_url,
        "open_kind": open_kind,
    }


class AgyHandoffManager:
    """Persistent task queue and review loop for AionsHome -> Desktop Antigravity."""

    def __init__(
        self,
        db_path: Path | None = None,
        uploads_dir: Path | None = None,
    ) -> None:
        self._db_path = Path(db_path) if db_path else DEFAULT_DB_PATH
        self._uploads_dir = Path(uploads_dir) if uploads_dir else UPLOADS_DIR
        self._bridge_last_seen: float = 0.0
        self._bg_tasks: set[asyncio.Task] = set()
        self._scheduler_task: asyncio.Task | None = None
        self._schema_ready = False

    def configure(self, *, db_path: Path | None = None, uploads_dir: Path | None = None) -> None:
        if db_path is not None:
            self._db_path = Path(db_path)
            self._schema_ready = False
        if uploads_dir is not None:
            self._uploads_dir = Path(uploads_dir)

    @contextmanager
    def _connect(self):
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self._db_path), timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=15000")
            if not self._schema_ready:
                self._init_schema(conn)
                self._schema_ready = True
            yield conn
        finally:
            conn.close()

    def _init_schema(self, conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS handoff_tasks (
                id TEXT PRIMARY KEY,
                actor TEXT NOT NULL,
                kind TEXT NOT NULL,
                title TEXT NOT NULL,
                instructions TEXT NOT NULL,
                source_type TEXT NOT NULL,
                source_id TEXT NOT NULL DEFAULT '',
                source_msg_id TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL,
                agy_conversation_id TEXT NOT NULL DEFAULT '',
                round_num INTEGER NOT NULL DEFAULT 1,
                revision_count INTEGER NOT NULL DEFAULT 0,
                latest_revision_notes TEXT NOT NULL DEFAULT '',
                latest_summary TEXT NOT NULL DEFAULT '',
                latest_image_url TEXT NOT NULL DEFAULT '',
                latest_artifact_dir TEXT NOT NULL DEFAULT '',
                latest_url TEXT NOT NULL DEFAULT '',
                last_error TEXT NOT NULL DEFAULT '',
                user_notified INTEGER NOT NULL DEFAULT 0,
                pending_open_target TEXT NOT NULL DEFAULT '',
                auto_opened INTEGER NOT NULL DEFAULT 0,
                deliver_at REAL NOT NULL DEFAULT 0,
                delivered_at REAL NOT NULL DEFAULT 0,
                scheduled_message TEXT NOT NULL DEFAULT '',
                scheduled_image_url TEXT NOT NULL DEFAULT '',
                scheduled_attachments_json TEXT NOT NULL DEFAULT '',
                delivery_fallback_reason TEXT NOT NULL DEFAULT '',
                delivery_attempts INTEGER NOT NULL DEFAULT 0,
                dispatch_started_at REAL NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_handoff_status_created
            ON handoff_tasks (status, created_at);

            CREATE INDEX IF NOT EXISTS idx_handoff_actor_source_created
            ON handoff_tasks (actor, source_type, created_at);

            CREATE TABLE IF NOT EXISTS handoff_reports (
                id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                round_num INTEGER NOT NULL,
                status TEXT NOT NULL,
                summary TEXT NOT NULL,
                image_path TEXT NOT NULL DEFAULT '',
                image_url TEXT NOT NULL DEFAULT '',
                artifact_dir TEXT NOT NULL DEFAULT '',
                url TEXT NOT NULL DEFAULT '',
                review_decision TEXT NOT NULL DEFAULT '',
                review_notes TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_reports_task_created
            ON handoff_reports (task_id, created_at);
            """
        )
        existing_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(handoff_tasks)").fetchall()
        }
        if "pending_open_target" not in existing_cols:
            conn.execute("ALTER TABLE handoff_tasks ADD COLUMN pending_open_target TEXT NOT NULL DEFAULT ''")
        if "auto_opened" not in existing_cols:
            conn.execute("ALTER TABLE handoff_tasks ADD COLUMN auto_opened INTEGER NOT NULL DEFAULT 0")
        migrations = (
            ("deliver_at", "REAL NOT NULL DEFAULT 0"),
            ("delivered_at", "REAL NOT NULL DEFAULT 0"),
            ("scheduled_message", "TEXT NOT NULL DEFAULT ''"),
            ("scheduled_image_url", "TEXT NOT NULL DEFAULT ''"),
            ("scheduled_attachments_json", "TEXT NOT NULL DEFAULT ''"),
            ("delivery_fallback_reason", "TEXT NOT NULL DEFAULT ''"),
            ("delivery_attempts", "INTEGER NOT NULL DEFAULT 0"),
        )
        for col_name, col_def in migrations:
            if col_name not in existing_cols:
                conn.execute(f"ALTER TABLE handoff_tasks ADD COLUMN {col_name} {col_def}")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_handoff_status_deliver ON handoff_tasks (status, deliver_at)"
        )
        conn.commit()

    def record_bridge_heartbeat(self, now: float | None = None) -> float:
        ts = float(time.time() if now is None else now)
        self._bridge_last_seen = ts
        return ts

    def reset_bridge_heartbeat(self) -> None:
        self._bridge_last_seen = 0.0

    def is_bridge_online(self, now: float | None = None) -> bool:
        if self._bridge_last_seen <= 0:
            return False
        current = float(time.time() if now is None else now)
        return (current - self._bridge_last_seen) <= BRIDGE_HEARTBEAT_TTL

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM handoff_tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
        return dict(row) if row else None

    def list_tasks(self, *, limit: int = 20) -> list[dict[str, Any]]:
        limit = max(1, min(100, int(limit)))
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM handoff_tasks ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_reports(self, task_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM handoff_reports WHERE task_id = ? ORDER BY created_at ASC",
                (task_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def can_actor_dispatch_autonomy(self, actor: str, *, now: float | None = None) -> bool:
        actor = "connor" if actor == "connor" else "aion"
        cutoff = float(time.time() if now is None else now) - 24 * 3600
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM handoff_tasks
                WHERE actor = ?
                  AND source_type = 'autonomy'
                  AND created_at >= ?
                  AND status NOT IN ('failed', 'cancelled')
                """,
                (actor, cutoff),
            ).fetchone()
        count = int(row["cnt"]) if row else 0
        return count < AUTONOMY_DAILY_LIMIT_PER_ACTOR

    def create_task(
        self,
        *,
        actor: str,
        kind: str,
        title: str,
        instructions: str,
        source_type: str,
        source_id: str = "",
        source_msg_id: str = "",
    ) -> dict[str, Any]:
        if not _is_enabled():
            raise PermissionError("antigravity_handoff capability is disabled")
        norm_actor = "connor" if actor == "connor" else "aion"
        norm_kind = "surprise" if kind == "surprise" else "task"
        norm_source = source_type if source_type in ("private", "chatroom", "autonomy") else "private"
        clean_title = (title or instructions[:20]).strip()[:60]
        clean_instructions = (instructions or clean_title).strip()
        if not clean_instructions:
            raise ValueError("instructions must not be empty")
        now = time.time()
        task_id = f"agy_{int(now * 1000)}_{uuid4().hex[:6]}"
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO handoff_tasks (
                    id, actor, kind, title, instructions,
                    source_type, source_id, source_msg_id,
                    status, round_num, revision_count,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending_dispatch', 1, 0, ?, ?)
                """,
                (
                    task_id,
                    norm_actor,
                    norm_kind,
                    clean_title,
                    clean_instructions,
                    norm_source,
                    str(source_id or ""),
                    str(source_msg_id or ""),
                    now,
                    now,
                ),
            )
            conn.commit()
        return self.get_task(task_id) or {}

    async def process_commands(
        self,
        text: str,
        *,
        sender: str,
        source_type: str,
        source_id: str,
        source_msg_id: str = "",
        save_system_message: Callable[[str], Awaitable[None]] | None = None,
    ) -> str:
        raw = text or ""
        spans = iter_handoff_commands(raw)
        if not spans:
            return raw

        cleaned = strip_handoff_commands(raw).strip()
        if sender not in ("aion", "connor"):
            return cleaned
        if not _is_enabled() or not self.is_bridge_online():
            return cleaned

        for _, _, body in spans:
            parsed = parse_handoff_command(body)
            if not parsed:
                continue
            kind, title, instructions = parsed
            try:
                task = self.create_task(
                    actor=sender,
                    kind=kind,
                    title=title,
                    instructions=instructions,
                    source_type=source_type,
                    source_id=source_id,
                    source_msg_id=source_msg_id,
                )
            except Exception as exc:
                log.warning("Failed to enqueue desktop handoff task: %s", exc)
                break
            if save_system_message is not None:
                notice = (
                    f"已托付桌面端 Antigravity 处理：{task['title']}"
                    if kind == "task"
                    else "已托付桌面端 Antigravity 准备小惊喜"
                )
                try:
                    await save_system_message(notice)
                except Exception as exc:
                    log.debug("Failed to save handoff system message: %s", exc)
            break

        return cleaned

    def poll_next_dispatch(self, *, now: float | None = None) -> dict[str, Any] | None:
        current = float(time.time() if now is None else now)
        stale_cutoff = current - DISPATCH_LEASE_SECONDS
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                UPDATE handoff_tasks
                SET status = CASE WHEN revision_count > 0 THEN 'pending_revise' ELSE 'pending_dispatch' END,
                    dispatch_started_at = 0,
                    updated_at = ?
                WHERE status = 'dispatching'
                  AND dispatch_started_at > 0
                  AND dispatch_started_at < ?
                """,
                (current, stale_cutoff),
            )
            if not _is_enabled():
                conn.commit()
                return None

            open_row = conn.execute(
                """
                SELECT id, title, pending_open_target FROM handoff_tasks
                WHERE status = 'done'
                  AND pending_open_target != ''
                  AND auto_opened = 0
                ORDER BY updated_at ASC
                LIMIT 1
                """
            ).fetchone()
            if open_row:
                open_task_id = str(open_row["id"])
                open_title = str(open_row["title"])
                open_target = str(open_row["pending_open_target"])
                conn.execute(
                    """
                    UPDATE handoff_tasks
                    SET auto_opened = 1,
                        pending_open_target = '',
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (current, open_task_id),
                )
                conn.commit()
                return {
                    "task_id": open_task_id,
                    "action": "open_display",
                    "title": open_title,
                    "target": open_target,
                }

            row = conn.execute(
                """
                SELECT * FROM handoff_tasks
                WHERE status IN ('pending_dispatch', 'pending_revise')
                ORDER BY created_at ASC
                LIMIT 1
                """
            ).fetchone()
            if not row:
                conn.commit()
                return None

            task = dict(row)
            action = "revise" if task["status"] == "pending_revise" else "create"
            conn.execute(
                """
                UPDATE handoff_tasks
                SET status = 'dispatching',
                    dispatch_started_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (current, current, task["id"]),
            )
            conn.commit()

        task["status"] = "dispatching"
        _ensure_surprises_rules()
        return {
            "task_id": task["id"],
            "action": action,
            "kind": task["kind"],
            "actor": task["actor"],
            "title": task["title"],
            "round_num": int(task["round_num"]),
            "agy_conversation_id": task["agy_conversation_id"],
            "prompt": build_desktop_prompt(task, action=action),
        }

    def mark_dispatched(
        self,
        task_id: str,
        *,
        ok: bool,
        agy_conversation_id: str = "",
        error: str = "",
    ) -> dict[str, Any]:
        now = time.time()
        clean_conv = (agy_conversation_id or "").strip()
        clean_err = (error or "").strip()[:1000]
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM handoff_tasks WHERE id = ?", (task_id,)).fetchone()
            if not row:
                raise KeyError(f"unknown task: {task_id}")
            next_conv = clean_conv or str(row["agy_conversation_id"] or "")
            if ok:
                conn.execute(
                    """
                    UPDATE handoff_tasks
                    SET status = 'running',
                        agy_conversation_id = ?,
                        last_error = '',
                        dispatch_started_at = 0,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (next_conv, now, task_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE handoff_tasks
                    SET status = 'failed',
                        agy_conversation_id = ?,
                        last_error = ?,
                        dispatch_started_at = 0,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (next_conv, clean_err or "desktop dispatch failed", now, task_id),
                )
            conn.commit()
        return self.get_task(task_id) or {}

    def _stage_report_image(self, task_id: str, round_num: int, image_path: str) -> str:
        raw_path = (image_path or "").strip()
        if not raw_path:
            return ""
        src = Path(raw_path)
        if not src.is_file():
            log.warning("Handoff report image does not exist: %s", src)
            return ""
        suffix = src.suffix.lower()
        if suffix not in ALLOWED_IMAGE_SUFFIXES:
            log.warning("Handoff report image suffix not allowed: %s", suffix)
            return ""
        try:
            size = src.stat().st_size
        except OSError:
            return ""
        if size <= 0 or size > MAX_REPORT_IMAGE_BYTES:
            log.warning("Handoff report image size invalid (%s bytes): %s", size, src)
            return ""
        dest_dir = self._uploads_dir / "agy-handoff"
        dest_dir.mkdir(parents=True, exist_ok=True)
        filename = f"{task_id}_r{round_num}_{uuid4().hex[:8]}{suffix}"
        dest = dest_dir / filename
        shutil.copy2(src, dest)
        return f"/uploads/agy-handoff/{filename}"

    def receive_report(
        self,
        task_id: str,
        *,
        status: str,
        summary: str,
        image_path: str = "",
        artifact_dir: str = "",
        url: str = "",
        trigger_review: bool = True,
    ) -> dict[str, Any]:
        task = self.get_task(task_id)
        if not task:
            raise KeyError(f"unknown task: {task_id}")
        if task["status"] in ("done", "cancelled", "scheduled", "delivering"):
            raise ValueError(f"task {task_id} is already {task['status']}")

        norm_status = "failed" if str(status).strip().lower() == "failed" else "done"
        clean_summary = (summary or "").strip() or ("任务执行失败" if norm_status == "failed" else "桌面端已完成")
        round_num = int(task["round_num"] or 1)
        image_url = self._stage_report_image(task_id, round_num, image_path)
        report_id = f"rep_{int(time.time() * 1000)}_{uuid4().hex[:6]}"
        now = time.time()

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO handoff_reports (
                    id, task_id, round_num, status, summary,
                    image_path, image_url, artifact_dir, url, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report_id,
                    task_id,
                    round_num,
                    norm_status,
                    clean_summary,
                    str(image_path or "").strip(),
                    image_url,
                    str(artifact_dir or "").strip(),
                    str(url or "").strip(),
                    now,
                ),
            )
            conn.execute(
                """
                UPDATE handoff_tasks
                SET status = 'reviewing',
                    latest_summary = ?,
                    latest_image_url = ?,
                    latest_artifact_dir = ?,
                    latest_url = ?,
                    last_error = CASE WHEN ? = 'failed' THEN ? ELSE '' END,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    clean_summary,
                    image_url,
                    str(artifact_dir or "").strip(),
                    str(url or "").strip(),
                    norm_status,
                    clean_summary,
                    now,
                    task_id,
                ),
            )
            conn.commit()

        if trigger_review:
            try:
                loop = asyncio.get_running_loop()
                bg = loop.create_task(self._review_and_finalize(task_id, report_id))
                self._bg_tasks.add(bg)
                bg.add_done_callback(self._bg_tasks.discard)
            except RuntimeError:
                pass

        return {
            "ok": True,
            "task_id": task_id,
            "report_id": report_id,
            "status": "reviewing",
            "image_url": image_url,
        }

    def _build_review_prompt(self, task: dict[str, Any], report: dict[str, Any]) -> str:
        actor_name = _actor_label(str(task.get("actor") or "aion"))
        kind = str(task.get("kind") or "task")
        revisions_left = max(0, MAX_REVISIONS - int(task.get("revision_count") or 0))
        has_image = bool(report.get("image_url"))
        now_dt = datetime.now()
        weekday_zh = "一二三四五六日"[now_dt.weekday()]
        artifact_line = f"\n作品目录：{report['artifact_dir']}" if report.get("artifact_dir") else ""
        url_line = f"\n相关链接：{report['url']}" if report.get("url") else ""
        image_line = (
            "\n本次附带了桌面端回传的预览截图（已作为图片附件传给你，请仔细查看效果）。"
            if has_image
            else "\n本次没有回传预览截图。"
        )
        return (
            f"[桌面端 Antigravity 成果幕后验收]\n"
            f"你是 {actor_name}。之前你托付桌面端 Antigravity 处理以下事项，现在它交回成果，请你幕后验收。\n\n"
            f"- 当前本地时间：{now_dt.strftime('%Y-%m-%d %H:%M')}（周{weekday_zh}）\n"
            f"- 任务类型：{kind}（{'礼物/创意惊喜' if kind == 'surprise' else '用户交代或需要查看结果的活'}）\n"
            f"- 标题：{task.get('title')}\n"
            f"- 原始要求：{task.get('instructions')}\n"
            f"- 当前轮次：第 {report.get('round_num', 1)} 轮，剩余可打回返工次数：{revisions_left}\n"
            f"- 桌面端回报状态：{report.get('status')}\n"
            f"- 桌面端成果摘要：{report.get('summary')}"
            f"{artifact_line}{url_line}{image_line}\n\n"
            f"请判断下一步怎么处理，只输出严格 JSON（不要 Markdown 代码块外的多余文字）：\n"
            f"{{\n"
            f'  "decision": "accept" 或 "revise",\n'
            f'  "revision_notes": "若选择 revise，具体写明哪里不够好、要怎么改；否则留空",\n'
            f'  "notify_user": true 或 false,\n'
            f'  "deliver_at": "若 notify_user 为 false（定时延迟送），填 YYYY-MM-DD HH:MM（7天内未来时间）；立即送留空",\n'
            f'  "user_message": "若 accept（含立即送和定时送），用你平时说话的语气自然告诉用户结果或写好到点那一刻的送礼台词（不要提 JSON/任务ID/内部脚本；字符串内若需换行请用\\\\n，引用请用「」避免破坏JSON）",\n'
            f'  "attach_image": true 或 false,\n'
            f'  "auto_open": true 或 false\n'
            f"}}\n\n"
            f"验收规则：\n"
            f"1. 如果结果或画面明显没达到你的预期、挑的推荐不合适、或者需要微调，且剩余返工次数 > 0，可选择 revise。\n"
            f"2. 如果剩余返工次数为 0，必须选择 accept 收尾。\n"
            f"3. 发送时机：notify_user=true 为立即发消息（surprise 自动附未拆封礼盒卡片）；"
            f"notify_user=false（仅限成功成果）为延迟定时送礼，必须填 7 天内未来时间 deliver_at，"
            f"并在 user_message 里直接按到点那一刻的语境写好送礼台词；系统会先发一条隐藏具体时间的预告提示，"
            f"到点直接推送台词和礼盒卡片（定时仅延迟小家卡片推送，不延迟桌面现场动作）。失败任务设 false 则静默留档。\n"
            f"4. 截图展示判断：如果这是礼物/惊喜类（surprise），通常设 attach_image=false 保留神秘感（系统会自动在消息下附带一张未拆封的惊喜礼盒卡片，方便对方在手机或电脑上直接点开查看），user_message 里可以自然提醒对方拆开下面的惊喜（无需强调必须去电脑翻文件夹）；如果是交代要验收的活儿（task）且有截图，通常设 attach_image=true 方便直接查看；请结合实际语境自己判断。\n"
            f"5. auto_open：仅在立即送（notify_user=true）时生效。若桌面端传了成品文件或链接且需要验收后在用户电脑自动打开，设 auto_open=true；若已完成现场动作（如换壁纸、发系统通知、记事本/画图留痕、放音频等）而无需再弹窗，设 auto_open=false。\n"
            f"6. 不要在 user_message 里输出任何 `[桌面托付:...]` 指令。"
        )

    async def _review_with_actor(
        self,
        task: dict[str, Any],
        report: dict[str, Any],
    ) -> dict[str, Any]:
        import autonomy
        from proactive_companionship import inject_proactive_ability

        actor = str(task["actor"])
        prompt = self._build_review_prompt(task, report)
        attachments = [report["image_url"]] if report.get("image_url") else None
        messages = await autonomy._actor_context(actor, 20)
        user_msg: dict[str, Any] = {"role": "user", "content": prompt}
        if attachments:
            user_msg["attachments"] = list(attachments)
        messages.append(user_msg)
        inject_proactive_ability(messages, actor)
        raw_reply = await autonomy._call_actor(actor, messages)
        return _parse_review_verdict(raw_reply)

    async def _generate_persona_notice(
        self,
        task: dict[str, Any],
        report: dict[str, Any],
    ) -> str:
        import autonomy

        actor = str(task.get("actor") or "aion")
        kind = str(task.get("kind") or "task")
        report_failed = report.get("status") == "failed"
        status_desc = "执行失败" if report_failed else "已经验收通过并准备好"
        hint = (
            "保持惊喜神秘感，自然地叫她点开下面留给她的小惊喜看看（也可以点一句桌面或浏览器里的配合动作）。"
            if kind == "surprise" and not report_failed
            else "自然地告诉她结果。"
        )
        prompt = (
            f"[通知用户]\n"
            f"你刚才托付桌面端处理的「{task.get('title')}」现在{status_desc}。\n"
            f"成果情况：{report.get('summary') or '已完成'}\n\n"
            f"请直接用你平时和她说话的口吻回她 1～3 句话（{hint}），"
            f"只输出聊天正文，不要输出 JSON，也不要提“托付/验收/脚本/JSON”这些系统词。"
        )
        try:
            messages = await autonomy._actor_context(actor, 15)
            messages.append({"role": "user", "content": prompt})
            reply = await autonomy._call_actor(actor, messages)
            cleaned = strip_handoff_commands((reply or "").strip()).strip()
            return cleaned
        except Exception as exc:
            log.warning("Fallback persona notice failed for %s: %s", task.get("id"), exc)
            return ""

    async def _deliver_actor_message(
        self,
        task: dict[str, Any],
        text: str,
        image_url: str = "",
        extra_attachments: list[Any] | None = None,
    ) -> None:
        import autonomy
        from chat_web_cards import split_reply
        from capabilities import is_capability_enabled
        from chatroom import insert_private_assistant_message
        from database import get_db
        from link_preview import strip_urls_for_message
        from message_reactions import strip_reaction_commands
        from tts import synthesize_message_tts_later
        from ws import manager

        cleaned = strip_handoff_commands((text or "").strip()).strip()
        attachments = ([image_url] if image_url else []) + list(extra_attachments or [])
        if not cleaned and not attachments:
            return

        actor = "connor" if task.get("actor") == "connor" else "aion"
        source_type = str(task.get("source_type") or "autonomy")
        source_id = str(task.get("source_id") or "").strip()

        if source_type == "chatroom" and source_id:
            await autonomy._save_autonomy_chatroom_message(
                source_id,
                actor,
                cleaned,
                attachments=attachments,
                auto_tts=True,
            )
            return

        if source_type == "private" and actor == "aion" and source_id:
            async with get_db() as db:
                row = await (
                    await db.execute("SELECT id FROM conversations WHERE id = ?", (source_id,))
                ).fetchone()
            if row:
                now = time.time()
                msg_id = f"msg_{time.time_ns()}_agy"
                content, web_card = split_reply(cleaned, enabled=is_capability_enabled("web_cards"))
                att_list = await autonomy._with_link_previews(
                    content,
                    attachments + ([web_card] if web_card else []),
                )
                content = strip_urls_for_message(strip_reaction_commands(content or ""))
                if not content.strip() and not att_list:
                    return
                model_key = autonomy._get_last_actor_model("aion") or ""
                if not model_key:
                    try:
                        model_key, _ = await autonomy._resolve_autonomy_aion_model()
                    except Exception:
                        model_key = DEFAULT_MODEL
                async with get_db() as db:
                    await insert_private_assistant_message(
                        db,
                        msg_id=msg_id,
                        conv_id=source_id,
                        content=content,
                        created_at=now,
                        attachments_json=json.dumps(att_list, ensure_ascii=False),
                        reasoning_content="",
                        model_key=model_key,
                    )
                    await db.execute(
                        "UPDATE conversations SET updated_at=? WHERE id=?",
                        (now, source_id),
                    )
                    await db.commit()
                msg = {
                    "id": msg_id,
                    "conv_id": source_id,
                    "role": "assistant",
                    "content": content,
                    "created_at": now,
                    "attachments": att_list,
                    "model_key": model_key,
                }
                await manager.broadcast({"type": "msg_created", "data": msg})
                if manager.any_tts_enabled():
                    voice = manager.get_tts_voice()
                    if voice:
                        synthesize_message_tts_later(msg_id, content, voice, manager)
                try:
                    from routes.files import export_conversation
                    await export_conversation(source_id)
                except Exception:
                    pass
                return

        await autonomy._save_private_message(
            actor,
            cleaned,
            attachments=attachments,
            auto_tts=True,
        )

    async def _deliver_system_notice(self, task: dict[str, Any], text: str) -> None:
        clean_text = (text or "").strip()
        if not clean_text:
            return
        from active_window_state import last_user_private_conversation
        import autonomy
        from database import get_db
        from ws import manager

        actor = "connor" if task.get("actor") == "connor" else "aion"
        source_type = str(task.get("source_type") or "autonomy")
        source_id = str(task.get("source_id") or "").strip()

        if source_type == "chatroom" and source_id:
            from schedule import _chatroom_sys_msg
            await _chatroom_sys_msg(source_id, clean_text)
            return

        if source_type == "private" and actor == "aion" and source_id:
            async with get_db() as db:
                row = await (
                    await db.execute("SELECT id FROM conversations WHERE id = ?", (source_id,))
                ).fetchone()
            if row:
                from routes.chat import _desktop_presence_sys_msg
                await _desktop_presence_sys_msg(source_id, clean_text)
                return

        if actor == "aion":
            target = manager.get_aion_last_active()
            if target and target.startswith("chatroom:"):
                room_id = target.split(":", 1)[1].strip()
                if room_id:
                    from schedule import _chatroom_sys_msg
                    await _chatroom_sys_msg(room_id, clean_text)
                    return
            conv_id = last_user_private_conversation() or ""
            if not conv_id:
                async with get_db() as db:
                    row = await (
                        await db.execute("SELECT id FROM conversations ORDER BY updated_at DESC LIMIT 1")
                    ).fetchone()
                if row:
                    conv_id = str(row["id"])
            if conv_id:
                from routes.chat import _desktop_presence_sys_msg
                await _desktop_presence_sys_msg(conv_id, clean_text)
            return

        room_id = manager.get_connor_last_active() or await autonomy._latest_connor_room_id()
        if not room_id:
            from routes.chatroom import _get_or_create_connor_private_room
            room_id = await _get_or_create_connor_private_room()
        if room_id:
            from schedule import _chatroom_sys_msg
            await _chatroom_sys_msg(room_id, clean_text)

    async def _review_and_finalize(self, task_id: str, report_id: str) -> dict[str, Any]:
        task = self.get_task(task_id)
        if not task:
            return {"ok": False, "error": "task_not_found"}

        reports = self.list_reports(task_id)
        report = next((r for r in reports if r["id"] == report_id), reports[-1] if reports else None)
        if not report:
            return {"ok": False, "error": "report_not_found"}

        fallback_reason = ""
        try:
            verdict = await self._review_with_actor(task, report)
        except Exception as exc:
            log.warning("Backstage review failed for %s: %s", task_id, exc)
            verdict = {}
            fallback_reason = f"review_error:{type(exc).__name__}:{str(exc)[:200]}"

        decision = str(verdict.get("decision") or "accept").strip().lower()
        revision_notes = str(verdict.get("revision_notes") or "").strip()
        revision_count = int(task.get("revision_count") or 0)
        can_revise = revision_count < MAX_REVISIONS and _is_enabled()

        now = time.time()
        if decision == "revise" and revision_notes and can_revise:
            next_rev = revision_count + 1
            next_round = int(task.get("round_num") or 1) + 1
            with self._connect() as conn:
                conn.execute(
                    """
                    UPDATE handoff_reports
                    SET review_decision = 'revise', review_notes = ?
                    WHERE id = ?
                    """,
                    (revision_notes, report_id),
                )
                conn.execute(
                    """
                    UPDATE handoff_tasks
                    SET status = 'pending_revise',
                        revision_count = ?,
                        round_num = ?,
                        latest_revision_notes = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (next_rev, next_round, revision_notes, now, task_id),
                )
                conn.commit()
            return {"ok": True, "decision": "revise", "round_num": next_round}

        report_failed = report.get("status") == "failed"
        final_status = "failed" if report_failed else "done"
        if not verdict and not fallback_reason and final_status == "done":
            fallback_reason = "review_parse_empty"

        notify_user = verdict.get("notify_user")
        if notify_user is None:
            notify_user = True
        else:
            notify_user = bool(notify_user)

        raw_attach = verdict.get("attach_image")
        if raw_attach is None:
            attach_image = (task.get("kind") != "surprise") and bool(report.get("image_url"))
        else:
            attach_image = bool(raw_attach) and bool(report.get("image_url"))

        final_image_url = str(report.get("image_url") or "") if attach_image else ""

        extra_attachments: list[dict[str, Any]] = []
        if final_status == "done" and task.get("kind") == "surprise":
            surprise_card = build_surprise_card_attachment(task, report)
            if surprise_card is not None and (
                not final_image_url
                or surprise_card.get("open_kind") in ("html", "pdf", "video", "audio", "external")
            ):
                extra_attachments.append(surprise_card)

        if final_status == "done" and notify_user is False:
            deliver_ts, err_reason = parse_deliver_at(verdict.get("deliver_at"), now=now)
            if deliver_ts is not None:
                user_message = str(verdict.get("user_message") or "").strip()
                if not user_message:
                    user_message = await self._generate_persona_notice(task, report)
                if not user_message:
                    if task.get("kind") == "surprise":
                        user_message = f"给你留了个小惊喜（「{task['title']}」），点开下面看看。"
                    else:
                        user_message = f"「{task['title']}」弄好了：{report.get('summary') or '已完成'}。"

                with self._connect() as conn:
                    conn.execute(
                        """
                        UPDATE handoff_reports
                        SET review_decision = 'accept', review_notes = ?
                        WHERE id = ?
                        """,
                        (revision_notes, report_id),
                    )
                    conn.execute(
                        """
                        UPDATE handoff_tasks
                        SET status = 'scheduled',
                            user_notified = 0,
                            deliver_at = ?,
                            delivered_at = 0,
                            scheduled_message = ?,
                            scheduled_image_url = ?,
                            scheduled_attachments_json = ?,
                            pending_open_target = '',
                            auto_opened = 0,
                            delivery_fallback_reason = '',
                            delivery_attempts = 0,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            deliver_ts,
                            user_message,
                            final_image_url,
                            json.dumps(extra_attachments, ensure_ascii=False),
                            now,
                            task_id,
                        ),
                    )
                    conn.commit()

                actor_name = _actor_label(str(task.get("actor") or "aion"))
                teaser_text = (
                    f"{actor_name} 备好了一份小惊喜，稍后会送给你"
                    if task.get("kind") == "surprise"
                    else f"{actor_name} 备好了一份内容，稍后会发给你"
                )
                try:
                    await self._deliver_system_notice(task, teaser_text)
                except Exception as exc:
                    log.warning("Failed to deliver scheduled handoff teaser for %s: %s", task_id, exc)

                return {
                    "ok": True,
                    "decision": "accept",
                    "status": "scheduled",
                    "scheduled": True,
                    "deliver_at": deliver_ts,
                    "notified": False,
                    "attached_image": bool(final_image_url),
                    "surprise_card": bool(extra_attachments),
                    "auto_open_target": "",
                    "fallback_reason": "",
                }

            fallback_reason = err_reason
            notify_user = True

        if final_status == "done" and fallback_reason:
            notify_user = True

        user_message = str(verdict.get("user_message") or "").strip()
        if not user_message and notify_user:
            user_message = await self._generate_persona_notice(task, report)
        if not user_message and notify_user:
            if report_failed:
                user_message = f"刚才让桌面端弄「{task['title']}」时卡住了：{report.get('summary') or '没弄成'}。"
            elif task.get("kind") == "surprise":
                user_message = f"给你留了个小惊喜（「{task['title']}」），点开下面看看。"
            else:
                user_message = f"「{task['title']}」弄好了：{report.get('summary') or '已完成'}。"

        auto_open_flag = verdict.get("auto_open")
        should_auto_open = True if auto_open_flag is None else bool(auto_open_flag)
        open_target = ""
        if final_status == "done" and should_auto_open and _is_enabled():
            open_target = resolve_safe_open_target(
                str(report.get("url") or ""),
                str(report.get("artifact_dir") or ""),
            )

        notified_now = bool(notify_user and user_message)
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE handoff_reports
                SET review_decision = 'accept', review_notes = ?
                WHERE id = ?
                """,
                (revision_notes, report_id),
            )
            conn.execute(
                """
                UPDATE handoff_tasks
                SET status = ?,
                    user_notified = ?,
                    delivered_at = ?,
                    pending_open_target = ?,
                    auto_opened = 0,
                    delivery_fallback_reason = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    final_status,
                    1 if notified_now else 0,
                    now if (notified_now and final_status == "done") else 0,
                    open_target,
                    fallback_reason,
                    now,
                    task_id,
                ),
            )
            conn.commit()

        if notified_now:
            try:
                if extra_attachments:
                    await self._deliver_actor_message(
                        task,
                        user_message,
                        final_image_url,
                        extra_attachments=extra_attachments,
                    )
                else:
                    await self._deliver_actor_message(task, user_message, final_image_url)
            except Exception as exc:
                log.warning("Failed to deliver handoff user notification for %s: %s", task_id, exc)

        if task.get("source_type") == "autonomy":
            try:
                from autonomy import append_idle_event
                actor = str(task.get("actor") or "aion")
                actor_name = _actor_label(actor)
                await append_idle_event(
                    actor,
                    "desktop_handoff_done",
                    f"{actor_name}托付桌面端完成了「{task['title']}」",
                    str(report.get("summary") or "")[:300],
                    target_type="agy_handoff",
                    target_id=task_id,
                    metadata={"status": final_status, "kind": task.get("kind")},
                )
            except Exception as exc:
                log.debug("Failed to record autonomy handoff event: %s", exc)

        return {
            "ok": True,
            "decision": "accept",
            "status": final_status,
            "notified": notified_now,
            "attached_image": bool(final_image_url),
            "surprise_card": bool(extra_attachments),
            "auto_open_target": open_target,
            "fallback_reason": fallback_reason,
        }

    def claim_due_scheduled_tasks(
        self,
        *,
        now: float | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        current = float(time.time() if now is None else now)
        stale_cutoff = current - SCHEDULE_DELIVERING_LEASE_SECONDS
        limit = max(1, min(50, int(limit)))
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                UPDATE handoff_tasks
                SET status = 'scheduled', updated_at = ?
                WHERE status = 'delivering' AND updated_at < ?
                """,
                (current, stale_cutoff),
            )
            rows = conn.execute(
                """
                SELECT * FROM handoff_tasks
                WHERE status = 'scheduled'
                  AND deliver_at > 0
                  AND deliver_at <= ?
                ORDER BY deliver_at ASC
                LIMIT ?
                """,
                (current, limit),
            ).fetchall()
            claimed = [dict(row) for row in rows]
            if claimed:
                ids = [row["id"] for row in claimed]
                placeholders = ",".join("?" for _ in ids)
                conn.execute(
                    f"UPDATE handoff_tasks SET status = 'delivering', updated_at = ? WHERE id IN ({placeholders})",
                    [current, *ids],
                )
            conn.commit()
        return claimed

    async def deliver_due_scheduled_tasks(self, *, now: float | None = None) -> int:
        current = float(time.time() if now is None else now)
        due_tasks = self.claim_due_scheduled_tasks(now=current)
        delivered_count = 0
        for task in due_tasks:
            task_id = str(task["id"])
            extra_attachments: list[Any] = []
            raw_att = str(task.get("scheduled_attachments_json") or "").strip()
            if raw_att:
                try:
                    parsed = json.loads(raw_att)
                    if isinstance(parsed, list):
                        extra_attachments = parsed
                except ValueError:
                    log.warning("Invalid scheduled_attachments_json for %s", task_id)
            text = str(task.get("scheduled_message") or "").strip()
            image_url = str(task.get("scheduled_image_url") or "").strip()
            if not text and extra_attachments:
                text = f"给你留了个小惊喜（「{task['title']}」），点开下面看看。"
            try:
                if extra_attachments:
                    await self._deliver_actor_message(
                        task,
                        text,
                        image_url,
                        extra_attachments=extra_attachments,
                    )
                else:
                    await self._deliver_actor_message(task, text, image_url)
            except Exception as exc:
                attempts = int(task.get("delivery_attempts") or 0) + 1
                err_text = f"scheduled_delivery_error:{type(exc).__name__}:{str(exc)[:200]}"
                log.warning(
                    "Failed scheduled handoff delivery for %s (attempt %s/%s): %s",
                    task_id,
                    attempts,
                    MAX_SCHEDULE_DELIVERY_ATTEMPTS,
                    exc,
                )
                with self._connect() as conn:
                    if attempts >= MAX_SCHEDULE_DELIVERY_ATTEMPTS:
                        conn.execute(
                            """
                            UPDATE handoff_tasks
                            SET status = 'failed',
                                delivery_attempts = ?,
                                last_error = ?,
                                delivery_fallback_reason = ?,
                                updated_at = ?
                            WHERE id = ?
                            """,
                            (attempts, err_text, err_text, current, task_id),
                        )
                    else:
                        conn.execute(
                            """
                            UPDATE handoff_tasks
                            SET status = 'scheduled',
                                delivery_attempts = ?,
                                deliver_at = ?,
                                last_error = ?,
                                updated_at = ?
                            WHERE id = ?
                            """,
                            (attempts, current + 60.0, err_text, current, task_id),
                        )
                    conn.commit()
                continue

            with self._connect() as conn:
                conn.execute(
                    """
                    UPDATE handoff_tasks
                    SET status = 'done',
                        user_notified = 1,
                        delivered_at = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (current, current, task_id),
                )
                conn.commit()
            delivered_count += 1

            if task.get("source_type") == "autonomy":
                try:
                    from autonomy import append_idle_event
                    actor = str(task.get("actor") or "aion")
                    actor_name = _actor_label(actor)
                    await append_idle_event(
                        actor,
                        "desktop_handoff_done",
                        f"{actor_name}托付桌面端完成了「{task['title']}」",
                        str(task.get("latest_summary") or "")[:300],
                        target_type="agy_handoff",
                        target_id=task_id,
                        metadata={"status": "done", "kind": task.get("kind"), "scheduled": True},
                    )
                except Exception as exc:
                    log.debug("Failed to record scheduled autonomy handoff event: %s", exc)

        return delivered_count

    async def _scheduler_loop(self) -> None:
        while True:
            try:
                await self.deliver_due_scheduled_tasks()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Scheduled handoff delivery loop error: %s", exc)
            await asyncio.sleep(SCHEDULE_POLL_INTERVAL_SECONDS)

    def start_scheduler(self) -> None:
        if self._scheduler_task is not None and not self._scheduler_task.done():
            return
        self._scheduler_task = asyncio.create_task(self._scheduler_loop())

    async def stop_scheduler(self) -> None:
        task = self._scheduler_task
        self._scheduler_task = None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    def recent_context_text(self, actor: str = "", *, hours: float = 6.0, limit: int = 3) -> str:
        cutoff = time.time() - hours * 3600
        norm_actor = "connor" if actor == "connor" else ("aion" if actor == "aion" else "")
        with self._connect() as conn:
            if norm_actor:
                rows = conn.execute(
                    """
                    SELECT id, kind, title, status, latest_summary, deliver_at, updated_at
                    FROM handoff_tasks
                    WHERE actor = ?
                      AND (status IN ('scheduled', 'delivering') OR updated_at >= ?)
                    ORDER BY CASE WHEN status IN ('scheduled', 'delivering') THEN 0 ELSE 1 END, updated_at DESC
                    LIMIT ?
                    """,
                    (norm_actor, cutoff, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, kind, title, status, latest_summary, deliver_at, updated_at
                    FROM handoff_tasks
                    WHERE (status IN ('scheduled', 'delivering') OR updated_at >= ?)
                    ORDER BY CASE WHEN status IN ('scheduled', 'delivering') THEN 0 ELSE 1 END, updated_at DESC
                    LIMIT ?
                    """,
                    (cutoff, limit),
                ).fetchall()
        if not rows:
            return ""
        status_labels = {
            "pending_dispatch": "待桌面端接收",
            "dispatching": "正在派发",
            "running": "桌面端执行中",
            "reviewing": "验收中",
            "pending_revise": "返工修改中",
            "scheduled": "已备好待定时送达",
            "delivering": "正在送达",
            "done": "已完成",
            "failed": "执行失败",
            "cancelled": "已取消",
        }
        lines = []
        for row in rows:
            if row["status"] == "scheduled" and float(row["deliver_at"] or 0) > 0:
                deliver_str = datetime.fromtimestamp(float(row["deliver_at"])).strftime("%Y-%m-%d %H:%M")
                st = f"已备好，定于 {deliver_str} 送达（尚未送出，注意保密别提前剧透）"
            else:
                st = status_labels.get(row["status"], row["status"])
            summary = f"（{row['latest_summary'][:60]}）" if row["latest_summary"] else ""
            lines.append(f"- [{row['kind']}] {row['title']}：{st}{summary}")
        return "你近期托付给桌面端 Antigravity 的事项：\n" + "\n".join(lines)

    def recent_history_for_variety(self, *, limit: int = 5) -> str:
        limit = max(1, min(20, int(limit)))
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT actor, kind, title, instructions, latest_summary
                FROM handoff_tasks
                WHERE status NOT IN ('failed', 'cancelled')
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        if not rows:
            return ""
        lines = []
        for row in rows:
            actor_name = _actor_label(str(row["actor"] or "aion"))
            snippet = str(row["latest_summary"] or row["instructions"] or "").strip().replace("\n", " ")[:60]
            lines.append(f"- [{actor_name}/{row['kind']}] {row['title']}：{snippet}")
        return "\n".join(lines)


agy_handoff_mgr = AgyHandoffManager()


async def process_agy_handoff_commands(
    text: str,
    *,
    sender: str,
    source_type: str,
    source_id: str,
    source_msg_id: str = "",
    save_system_message: Callable[[str], Awaitable[None]] | None = None,
) -> str:
    return await agy_handoff_mgr.process_commands(
        text,
        sender=sender,
        source_type=source_type,
        source_id=source_id,
        source_msg_id=source_msg_id,
        save_system_message=save_system_message,
    )
