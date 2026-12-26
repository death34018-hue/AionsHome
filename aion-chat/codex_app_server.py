"""Request-scoped Codex App Server client over newline-delimited stdio JSON-RPC."""

from __future__ import annotations

from generation_control import terminate_process_tree

import asyncio
import contextlib
import json
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import AsyncIterator, Awaitable, Callable


_TEXT_BATCH_CHARS = 24
_TEXT_BATCH_SECONDS = 0.05
_RECONNECTING_DETAIL_RE = re.compile(
    r"(?:^|\b)(?:reconnecting\.\.\.|falling back from websockets to https transport)",
    re.IGNORECASE,
)


def _normalize_codex_error_detail(detail: str, *, fallback: str) -> str:
    cleaned = str(detail or "").strip()
    if not cleaned:
        return fallback
    if _RECONNECTING_DETAIL_RE.search(cleaned):
        return "连接中断，自动重连未成功"
    return cleaned


class CodexAppServerError(RuntimeError):
    """A bounded, user-safe App Server transport or turn failure."""


@dataclass(frozen=True)
class CodexAppServerEvent:
    kind: str
    text: str = ""
    usage: dict | None = None
    image: dict | None = None


def build_codex_app_server_command(
    node: str,
    script: str,
    overrides: list[str] | tuple[str, ...] = (),
) -> list[str]:
    command = [node, script]
    for override in overrides:
        command.extend(["-c", override])
    command.extend(["app-server", "--stdio"])
    return command


async def _write_json(stdin, message: dict) -> None:
    stdin.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
    await stdin.drain()


async def _read_json_line(stdout) -> dict:
    while True:
        raw = await stdout.readline()
        if not raw:
            raise EOFError("Codex App Server closed its output stream")
        try:
            message = json.loads(raw.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            continue
        if isinstance(message, dict):
            return message


async def _request(
    process,
    request_id: int,
    method: str,
    params: dict,
    pending: list[dict],
) -> dict:
    await _write_json(
        process.stdin,
        {"method": method, "id": request_id, "params": params},
    )
    while True:
        message = await _read_json_line(process.stdout)
        if message.get("id") != request_id:
            pending.append(message)
            continue
        error = message.get("error")
        if error:
            detail = error.get("message") if isinstance(error, dict) else str(error)
            raise CodexAppServerError(f"{method} failed: {detail}")
        result = message.get("result")
        return result if isinstance(result, dict) else {}


async def _capture_stderr(stderr, limit: int = 64 * 1024) -> str:
    collected = bytearray()
    while len(collected) < limit:
        chunk = await stderr.read(min(8192, limit - len(collected)))
        if not chunk:
            break
        collected.extend(chunk)
    return collected.decode("utf-8", errors="replace").strip()


async def _close_process(process, *, interrupt_turn: tuple[str, str] | None) -> None:
    if interrupt_turn and process.returncode is None:
        thread_id, turn_id = interrupt_turn
        with contextlib.suppress(Exception):
            await _write_json(
                process.stdin,
                {
                    "method": "turn/interrupt",
                    "id": 99_999,
                    "params": {"threadId": thread_id, "turnId": turn_id},
                },
            )

    if getattr(process, "stdin", None) is not None:
        with contextlib.suppress(Exception):
            process.stdin.close()
            wait_closed = getattr(process.stdin, "wait_closed", None)
            if wait_closed is not None:
                await wait_closed()

    if process.returncode is None:
        try:
            await asyncio.wait_for(process.wait(), timeout=1.5)
        except TimeoutError:
            await terminate_process_tree(process)
            try:
                await asyncio.wait_for(process.wait(), timeout=1.5)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                with contextlib.suppress(Exception):
                    await process.wait()
    else:
        with contextlib.suppress(Exception):
            await process.wait()


def _final_agent_text(message: dict) -> str:
    if message.get("method") != "item/completed":
        return ""
    item = (message.get("params") or {}).get("item") or {}
    if item.get("type") != "agentMessage":
        return ""
    return str(item.get("text") or "")


def codex_quota_groups(report: dict) -> list[dict]:
    shared = (report.get("rateLimitsByLimitId") or {}).get("codex") or report.get("rateLimits") or {}
    if shared.get("limitId") not in (None, "codex"):
        raise ValueError("缺少 Codex 账号额度")
    buckets = []
    for key in ("primary", "secondary"):
        limit = shared.get(key)
        if not limit:
            continue
        used = limit.get("usedPercent")
        if type(used) not in (int, float) or not 0 <= used <= 100:
            raise ValueError("Codex 额度格式错误")
        minutes = limit.get("windowDurationMins")
        label = {300: "5h", 10080: "weekly"}.get(minutes)
        if not label:
            label = f"{minutes} 分钟" if minutes else {"primary": "主周期", "secondary": "次周期"}[key]
        reset = limit.get("resetsAt")
        buckets.append({"window": label, "remaining": 100 - used,
                        "reset_at": datetime.fromtimestamp(reset, timezone.utc).isoformat() if reset else None})
    if not buckets:
        raise ValueError("Codex 尚未提供账号额度")
    return [{"name": "Codex", "buckets": buckets}]


async def query_codex_quota():
    from ai_providers import _CODEX_SCRIPT, _build_codex_chat_environment
    from agy_usage import UsageError

    if not _CODEX_SCRIPT:
        raise UsageError("小家服务器未找到 Codex CLI")
    env = await asyncio.to_thread(_build_codex_chat_environment)
    command = build_codex_app_server_command(shutil.which("node") or "node", _CODEX_SCRIPT)
    process = await asyncio.create_subprocess_exec(
        *command, cwd=env["CODEX_HOME"], env=env, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        async with asyncio.timeout(35):
            await _request(process, 1, "initialize", {"clientInfo": {
                "name": "aionshome_usage", "title": "AionsHome Usage", "version": "1.0",
            }}, [])
            await _write_json(process.stdin, {"method": "initialized", "params": {}})
            report = await _request(process, 2, "account/rateLimits/read", {}, [])
            return codex_quota_groups(report)
    except TimeoutError:
        raise UsageError("Codex 额度查询超时") from None
    except (CodexAppServerError, EOFError):
        raise UsageError("Codex 额度查询失败，请检查 CLI 的登录和网络") from None
    except ValueError as exc:
        raise UsageError(str(exc)) from None
    finally:
        await _close_process(process, interrupt_turn=None)


async def delete_codex_thread(
    command: list[str],
    *,
    env: dict,
    cwd: str,
    thread_id: str,
    timeout: float = 8.0,
    spawn: Callable[..., Awaitable[object]] | None = None,
) -> bool:
    """Best-effort cleanup for a persisted companion-chat thread."""
    if not thread_id:
        return False
    spawn_process = spawn or asyncio.create_subprocess_exec
    try:
        process = await spawn_process(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=cwd,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            limit=4 * 1024 * 1024,
        )
    except Exception:
        return False
    pending: list[dict] = []
    try:
        async with asyncio.timeout(timeout):
            await _request(
                process,
                1,
                "initialize",
                {
                    "clientInfo": {
                        "name": "aionshome_chat",
                        "title": "AionsHome Chat",
                        "version": "1.0.0",
                    },
                    "capabilities": {"experimentalApi": True},
                },
                pending,
            )
            await _write_json(process.stdin, {"method": "initialized", "params": {}})
            await _request(
                process,
                2,
                "thread/delete",
                {"threadId": thread_id},
                pending,
            )
            return True
    except Exception:
        return False
    finally:
        await _close_process(process, interrupt_turn=None)


async def stream_codex_app_server(
    command: list[str],
    *,
    env: dict,
    cwd: str,
    model: str,
    prompt: str,
    image_paths: list[str] | tuple[str, ...],
    reasoning_summary: str,
    developer_instructions: str | None = None,
    image_results: bool = False,
    audio_paths: list[str] | tuple[str, ...] = (),
    resume_thread_id: str | None = None,
    persist_thread: bool = False,
    on_thread_ready: Callable[[str], None] | None = None,
    on_thread_clean: Callable[[str], None] | None = None,
    on_thread_broken: Callable[[str], None] | None = None,
    spawn: Callable[..., Awaitable[object]] | None = None,
) -> AsyncIterator[CodexAppServerEvent]:
    """Start one App Server turn (ephemeral or reusable) and stream normalized events."""

    spawn_process = spawn or asyncio.create_subprocess_exec
    process = await spawn_process(
        *command,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=cwd,
        env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        limit=(64 if image_results else 8) * 1024 * 1024,
    )
    stderr_task = asyncio.create_task(_capture_stderr(process.stderr))
    pending: list[dict] = []
    thread_id = ""
    turn_id = ""
    turn_completed = False
    reverted_cleanly = False
    reported_broken = False
    next_request_id = 2
    assembled_text = ""
    text_buffer = ""
    emitted_text = False
    last_text_flush = time.monotonic()
    final_text = ""
    reasoning_started = False

    def _next_id() -> int:
        nonlocal next_request_id
        rid = next_request_id
        next_request_id += 1
        return rid

    def _mark_broken(tid: str) -> None:
        nonlocal reported_broken
        if not tid or reported_broken or on_thread_broken is None:
            return
        reported_broken = True
        with contextlib.suppress(Exception):
            on_thread_broken(tid)

    try:
        init_params: dict = {
            "clientInfo": {
                "name": "aionshome_chat",
                "title": "AionsHome Chat",
                "version": "1.0.0",
            }
        }
        if persist_thread:
            init_params["capabilities"] = {"experimentalApi": True}
        await _request(
            process,
            1,
            "initialize",
            init_params,
            pending,
        )
        await _write_json(process.stdin, {"method": "initialized", "params": {}})

        thread_params = {
            "model": model,
            "cwd": cwd,
            "approvalPolicy": "never",
            "sandbox": "read-only",
        }
        if developer_instructions:
            thread_params["developerInstructions"] = developer_instructions
        if persist_thread and resume_thread_id:
            try:
                thread_result = await _request(
                    process,
                    _next_id(),
                    "thread/resume",
                    {**thread_params, "threadId": resume_thread_id},
                    pending,
                )
            except CodexAppServerError:
                _mark_broken(resume_thread_id)
                reported_broken = False
                thread_result = await _request(
                    process,
                    _next_id(),
                    "thread/start",
                    {**thread_params, "ephemeral": False},
                    pending,
                )
        else:
            thread_result = await _request(
                process,
                _next_id(),
                "thread/start",
                {**thread_params, "ephemeral": not persist_thread},
                pending,
            )
        thread_id = str((thread_result.get("thread") or {}).get("id") or "")
        if not thread_id:
            raise CodexAppServerError("thread/start returned no thread id")
        if on_thread_ready is not None:
            with contextlib.suppress(Exception):
                on_thread_ready(thread_id)

        inputs = [{"type": "text", "text": prompt}]
        inputs.extend(
            {"type": "localImage", "path": str(path)}
            for path in image_paths
        )
        inputs.extend(
            {"type": "localAudio", "path": str(path)}
            for path in audio_paths
        )
        turn_result = await _request(
            process,
            _next_id(),
            "turn/start",
            {
                "threadId": thread_id,
                "input": inputs,
                "summary": reasoning_summary,
            },
            pending,
        )
        turn_id = str((turn_result.get("turn") or {}).get("id") or "")
        if not turn_id:
            raise CodexAppServerError("turn/start returned no turn id")

        while True:
            message = pending.pop(0) if pending else await _read_json_line(process.stdout)
            method = str(message.get("method") or "")
            params = message.get("params") or {}

            if image_results and method in ("item/started", "item/completed"):
                item = params.get("item") or {}
                if item.get("type") == "imageGeneration":
                    kind = "image_started" if method == "item/started" else "image"
                    yield CodexAppServerEvent(kind, image=item)
                    continue

            if method == "item/agentMessage/delta":
                delta = str(params.get("delta") or "")
                if delta:
                    assembled_text += delta
                    text_buffer += delta
                    now = time.monotonic()
                    if (
                        len(text_buffer) >= _TEXT_BATCH_CHARS
                        or now - last_text_flush >= _TEXT_BATCH_SECONDS
                    ):
                        emitted_text = True
                        yield CodexAppServerEvent("text_delta", text=text_buffer)
                        text_buffer = ""
                        last_text_flush = now
                    else:
                        # Keep the idle watchdog alive while tiny fragments are
                        # coalesced into fewer downstream UI/TTS updates.
                        yield CodexAppServerEvent("activity")
                continue

            if method == "item/reasoning/summaryPartAdded":
                if reasoning_started:
                    yield CodexAppServerEvent("reasoning_delta", text="\n\n")
                yield CodexAppServerEvent("activity")
                continue

            if method == "item/reasoning/summaryTextDelta":
                delta = str(params.get("delta") or "")
                if delta:
                    reasoning_started = True
                    yield CodexAppServerEvent("reasoning_delta", text=delta)
                continue

            if method == "thread/tokenUsage/updated":
                token_usage = params.get("tokenUsage") or {}
                usage = token_usage.get("total") or token_usage
                if isinstance(usage, dict):
                    yield CodexAppServerEvent("usage", usage=usage)
                yield CodexAppServerEvent("activity")
                continue

            completed_text = _final_agent_text(message)
            if completed_text:
                final_text = completed_text

            if method == "error":
                if params.get("willRetry") is True:
                    if image_results or not emitted_text:
                        assembled_text = ""
                        text_buffer = ""
                        final_text = ""
                        yield CodexAppServerEvent("activity")
                        continue
                    raise CodexAppServerError("回复流连接中断，请重试")
                error = params.get("error") or params
                raw_detail = error.get("message") if isinstance(error, dict) else str(error)
                raise CodexAppServerError(
                    _normalize_codex_error_detail(raw_detail, fallback="Codex App Server error")
                )

            if method == "turn/completed":
                turn = params.get("turn") or {}
                status = str(turn.get("status") or "")
                if status != "completed":
                    error = turn.get("error") or {}
                    raw_detail = error.get("message") if isinstance(error, dict) else str(error)
                    raise CodexAppServerError(
                        _normalize_codex_error_detail(
                            raw_detail,
                            fallback=f"Codex turn {status or 'failed'}",
                        )
                    )
                if final_text.startswith(assembled_text):
                    suffix = final_text[len(assembled_text):]
                    if suffix:
                        assembled_text += suffix
                        text_buffer += suffix
                if text_buffer:
                    emitted_text = True
                    yield CodexAppServerEvent("text_delta", text=text_buffer)
                    text_buffer = ""
                turn_completed = True
                if persist_thread and thread_id and turn_id:
                    try:
                        await asyncio.wait_for(
                            _request(
                                process,
                                _next_id(),
                                "thread/revert",
                                {"threadId": thread_id, "beforeTurnId": turn_id},
                                pending,
                            ),
                            timeout=10.0,
                        )
                    except Exception:
                        with contextlib.suppress(Exception):
                            await asyncio.wait_for(
                                _request(
                                    process,
                                    _next_id(),
                                    "thread/delete",
                                    {"threadId": thread_id},
                                    pending,
                                ),
                                timeout=3.0,
                            )
                        _mark_broken(thread_id)
                    else:
                        reverted_cleanly = True
                        if on_thread_clean is not None:
                            with contextlib.suppress(Exception):
                                on_thread_clean(thread_id)
                yield CodexAppServerEvent("completed")
                break

            if method:
                yield CodexAppServerEvent("activity")

    except EOFError as error:
        detail = ""
        if stderr_task.done():
            with contextlib.suppress(Exception):
                detail = stderr_task.result()
        raise CodexAppServerError(
            _normalize_codex_error_detail(detail, fallback=str(error))
        ) from error
    finally:
        if persist_thread and thread_id and not reverted_cleanly:
            _mark_broken(thread_id)
        await _close_process(
            process,
            interrupt_turn=(thread_id, turn_id) if turn_id and not turn_completed else None,
        )
        if not stderr_task.done():
            stderr_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await stderr_task
