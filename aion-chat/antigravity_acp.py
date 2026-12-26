"""Persistent ACP worker with priority serial scheduling; one active session at a time."""
import asyncio
import base64
import contextlib
import hashlib
import heapq
import json
import mimetypes
import shutil
import tempfile
import time
from collections import OrderedDict
from pathlib import Path

import antigravity_cli as agy
from agy_session_delta import ReusableSessionState
from antigravity_image_hook import is_allowed_attachment_read
from generation_control import current_generation, terminate_process_tree


# AGY 1.5.9 advertises these chat commands even for a tool-free custom agent.
_COMPANION_COMMANDS = {'plan', 'grill-me', 'learn'}
# ACP advertises no audio prompt support; Gemini hears audio when read_file reads it.
_AUDIO_INSTRUCTION = (
    '[System Instruction]\nThe user supplied these audio attachments. '
    'Use read_file to listen to them before answering; do not read other files. '
    'Listen to the original audio, including tone and non-speech sounds; transcription is only a reference. '
    'Do not include internal file paths or file links in your reply.\n'
)
IDLE_TIMEOUT = 30 * 60
MAX_WORKER_TURNS = 40
MAX_WORKER_AGE = 2 * 3600
REUSE_POOL_MAX_SESSIONS = 3
REUSE_CHAT_MAX_TURNS = 25
REUSE_GAME_MAX_TURNS = 40
REUSE_MAX_INPUT_TOKENS = 70_000
REUSE_SESSION_IDLE_TTL = 2 * 3600
REUSE_MAX_MEDIA_WEIGHT = 5
REUSE_WORKER_MAX_TURNS = 120
REUSE_WORKER_MAX_AGE = 6 * 3600
REUSE_WORKER_IDLE_TIMEOUT = 2 * 3600
BACKGROUND_COOLDOWN = 1.5
STANDARD_BACKGROUND_COOLDOWN = 6.0
CANCEL_WAIT_TIMEOUT = 3.0
SESSION_CLOSE_TIMEOUT = 3.0
COLD_START_RETRY_DELAY = 2.0
_COLD_START_CATALOG_ERROR = 'ACP 冷启动拉取模型列表失败（网络波动），请稍后重试'
MAX_MEDIA_BYTES = 20 * 1024 * 1024

_AUDIO_EXT_MIME = {
    '.webm': 'audio/webm',
    '.mp4': 'audio/mp4',
    '.m4a': 'audio/mp4',
    '.wav': 'audio/wav',
    '.wave': 'audio/wav',
    '.mp3': 'audio/mpeg',
    '.ogg': 'audio/ogg',
    '.opus': 'audio/ogg',
    '.aac': 'audio/aac',
    '.flac': 'audio/flac',
}

_VIDEO_EXT_MIME = {
    '.mp4': 'video/mp4',
    '.webm': 'video/webm',
    '.mov': 'video/quicktime',
}


def _image_mime_type(path: Path) -> str:
    return mimetypes.guess_type(path.name)[0] or 'image/jpeg'


def _audio_mime_type(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in _AUDIO_EXT_MIME:
        return _AUDIO_EXT_MIME[suffix]
    guessed = mimetypes.guess_type(path.name)[0] or 'audio/wav'
    if guessed.startswith('video/'):
        return 'audio/' + guessed[len('video/'):]
    return guessed


def _video_mime_type(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in _VIDEO_EXT_MIME:
        return _VIDEO_EXT_MIME[suffix]
    return mimetypes.guess_type(path.name)[0] or 'video/mp4'


def _read_media_bytes(path: Path, *, label: str) -> bytes:
    if path.stat().st_size > MAX_MEDIA_BYTES:
        raise agy.AntigravityError(f'{label}超过 ACP 20MB 上限，请压缩后再发送')
    raw = path.read_bytes()
    if len(raw) > MAX_MEDIA_BYTES:
        raise agy.AntigravityError(f'{label}超过 ACP 20MB 上限，请压缩后再发送')
    return raw


class _ColdStartModelCatalogError(agy.AntigravityError):
    """Raised when ACP cold-started without loading its upstream model catalog."""


def _inspect_model_catalog(new_result) -> str:
    """Return 'empty', 'populated', or 'unknown' for a session/new payload."""
    if not isinstance(new_result, dict):
        return 'unknown'
    options = new_result.get('configOptions')
    if not isinstance(options, list):
        options = []
    models_block = new_result.get('models')
    available_models = (
        models_block.get('availableModels')
        if isinstance(models_block, dict) and isinstance(models_block.get('availableModels'), list)
        else None
    )
    model_opt = next((o for o in options if isinstance(o, dict) and o.get('id') == 'model'), None)
    model_choices = (
        model_opt.get('options')
        if isinstance(model_opt, dict) and isinstance(model_opt.get('options'), list)
        else None
    )
    if (
        (available_models is not None and len(available_models) == 0)
        or model_opt is None
        or (model_choices is not None and len(model_choices) == 0)
    ):
        return 'empty'
    if (
        (available_models is not None and len(available_models) > 0)
        or (model_choices is not None and len(model_choices) > 0)
    ):
        return 'populated'
    return 'unknown'


class _PriorityGate:
    """Serialize ACP turns while letting foreground chat/game turns jump ahead."""

    def __init__(self):
        self._loop = None
        self._busy = False
        self._waiters = []
        self._seq = 0

    def _sync_loop(self):
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._loop = loop
            self._busy = False
            self._waiters.clear()
            self._seq = 0
        return loop

    async def acquire(self, priority):
        loop = self._sync_loop()
        if not self._busy:
            self._busy = True
            return
        self._seq += 1
        future = loop.create_future()
        heapq.heappush(self._waiters, (priority, self._seq, future))
        try:
            await future
        except BaseException:
            if future.done() and not future.cancelled():
                self.release()
            raise

    def release(self):
        self._sync_loop()
        while self._waiters:
            _, _, future = heapq.heappop(self._waiters)
            if not future.done():
                future.set_result(None)
                return
        self._busy = False

    @contextlib.asynccontextmanager
    async def hold(self, priority):
        await self.acquire(priority)
        try:
            yield
        finally:
            self.release()


_gate = _PriorityGate()
_worker = None
_worker_loop = None
_last_completed_at = 0.0
_last_completed_loop = None
_global_config_epoch = 0
_session_epochs: dict[str, int] = {}


def bump_session_epoch(session_key: str) -> int:
    """Synchronously invalidate a reusable session key so its next turn resets."""
    if not session_key:
        return 0
    next_val = _session_epochs.get(session_key, 0) + 1
    _session_epochs[session_key] = next_val
    return next_val


def bump_all_chat_epochs() -> int:
    """Synchronously invalidate all reusable sessions."""
    global _global_config_epoch
    _global_config_epoch += 1
    return _global_config_epoch


def current_session_epoch(session_key: str) -> tuple[int, int]:
    return (_global_config_epoch, _session_epochs.get(session_key, 0))


async def _close_pooled_session(worker, session_id: str) -> bool:
    if not session_id or not worker.supports_close or not worker.is_alive():
        return False
    helper = _Session(
        worker.process,
        next_id=worker.next_id,
        initialized=True,
        supports_close=worker.supports_close,
        strict_companion=worker.strip_prompt,
    )
    ok = await helper.close_session_id(session_id)
    worker.next_id = helper.next_id
    return ok


async def invalidate_session(session_key: str) -> None:
    """Bump epoch and best-effort close an active pooled session for session_key."""
    if not session_key:
        return
    bump_session_epoch(session_key)
    worker = _worker
    if worker is None or session_key not in worker.reusable_sessions:
        return
    try:
        running_loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if worker.loop is not running_loop or not worker.is_alive():
        worker.reusable_sessions.pop(session_key, None)
        return
    async with _gate.hold(1):
        current = _worker
        if current is None or not current.is_alive():
            return
        state = current.reusable_sessions.pop(session_key, None)
        if state is not None:
            await _close_pooled_session(current, state.session_id)
            current.arm_idle()


async def invalidate_all_sessions() -> None:
    """Bump global epoch and best-effort close all active pooled sessions."""
    bump_all_chat_epochs()
    worker = _worker
    if worker is None or not worker.reusable_sessions:
        return
    try:
        running_loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if worker.loop is not running_loop or not worker.is_alive():
        worker.reusable_sessions.clear()
        return
    async with _gate.hold(1):
        current = _worker
        if current is None or not current.is_alive():
            return
        items = list(current.reusable_sessions.values())
        current.reusable_sessions.clear()
        for state in items:
            await _close_pooled_session(current, state.session_id)
        current.arm_idle()


class _Session:
    def __init__(self, process, attachments=(), *, next_id=0, initialized=False,
                 supports_images=False, supports_audio=False,
                 supports_embedded_context=False, supports_close=False, strict_companion=True):
        self.process = process
        self.id = None
        self.next_id = next_id
        self.initialized = initialized
        self.supports_images = supports_images
        self.supports_audio = supports_audio
        self.supports_embedded_context = supports_embedded_context
        self.supports_close = supports_close
        self.strict_companion = strict_companion
        self.commands_checked = False
        self.early_commands = {}
        self.attachments = tuple(attachments)
        self.reads = set()
        self.active_prompt_id = None
        self.prompt_done = False
        self.cancelled = False
        self.config_options: list[dict] = []

    def check_tool(self, update):
        call = update.get('toolCallId')
        if is_allowed_attachment_read('read_file', update.get('rawInput'), self.attachments):
            self.reads.add(call)
        if call in self.reads:
            if update.get('status') == 'failed':
                raise agy.AntigravityError('AGY 语音附件读取失败')
            return
        if self.strict_companion:
            raise agy.AntigravityError('ACP 陪伴模式出现原生工具调用，已停止')

    def check_commands(self, commands):
        if self.strict_companion and any(command['name'] not in _COMPANION_COMMANDS for command in commands):
            raise agy.AntigravityError('ACP 未加载精简陪伴配置，已停止调用')
        self.commands_checked = True

    async def write(self, fields):
        self.process.stdin.write((json.dumps({'jsonrpc': '2.0', **fields}, ensure_ascii=False) + '\n').encode())
        await self.process.stdin.drain()

    async def send_request(self, method, params):
        self.next_id += 1
        await self.write({'id': self.next_id, 'method': method, 'params': params})
        return self.next_id

    async def read(self):
        line = await self.process.stdout.readline()
        if not line:
            raise agy.AntigravityError('ACP 连接已关闭，请检查 agy 版本和登录状态')
        message = json.loads(line)
        method = message.get('method')
        if method and 'id' in message:
            if method == 'session/request_permission':
                await self.write({'id': message['id'], 'result': {'outcome': {'outcome': 'cancelled'}}})
            else:
                await self.write({'id': message['id'], 'error': {'code': -32601, 'message': 'Unsupported method'}})
            return {}
        if method == 'session/update':
            params = message['params']
            update = params['update']
            kind = update.get('sessionUpdate')
            if self.id is None or params.get('sessionId') != self.id:
                if self.id is None and kind == 'available_commands_update':
                    self.early_commands[params['sessionId']] = update['availableCommands']
                return {}
            if kind == 'available_commands_update':
                self.check_commands(update['availableCommands'])
            elif kind in ('tool_call', 'tool_call_update'):
                self.check_tool(update)
            return update
        if method:
            return {}
        if 'error' in message:
            raise agy.AntigravityError(str(message['error'].get('message') or 'ACP 请求失败'))
        return message

    async def request(self, method, params):
        req_id = await self.send_request(method, params)
        while True:
            message = await self.read()
            if message.get('id') == req_id:
                return message['result']

    async def initialize(self):
        init = await self.request('initialize', {'protocolVersion': 1, 'clientCapabilities': {}})
        if init.get('protocolVersion') != 1:
            raise agy.AntigravityError('ACP 协议版本不兼容')
        caps = init.get('agentCapabilities') or {}
        prompt_caps = caps.get('promptCapabilities') or {}
        self.supports_images = bool(prompt_caps.get('image'))
        self.supports_audio = bool(prompt_caps.get('audio'))
        self.supports_embedded_context = bool(prompt_caps.get('embeddedContext'))
        session_caps = caps.get('sessionCapabilities') or caps.get('session_capabilities') or {}
        self.supports_close = isinstance(session_caps.get('close'), dict)
        self.initialized = True
        return init

    async def configure(self, workspace, model, has_images, has_videos=False):
        if not self.initialized:
            await self.initialize()
        if has_images and not self.supports_images:
            raise agy.AntigravityError('当前 ACP 服务不支持图片')
        if has_videos and not self.supports_embedded_context:
            raise agy.AntigravityError('当前 ACP 服务不支持视频附件，请升级 agy CLI 至 1.5.27 及以上')
        new = await self.request('session/new', {'cwd': str(workspace), 'mcpServers': []})
        self.id = new['sessionId']
        if self.id in self.early_commands:
            self.check_commands(self.early_commands.pop(self.id))
        catalog_state = _inspect_model_catalog(new)
        if catalog_state == 'empty':
            raise _ColdStartModelCatalogError(_COLD_START_CATALOG_ERROR)
        family, level = model.rsplit('-', 1)
        options = new['configOptions']
        for key, desired in [('model', family), ('thought_level', level)]:
            if next((o.get('currentValue') for o in options if o['id'] == key), None) != desired:
                try:
                    response = await self.request('session/set_config_option', {
                        'sessionId': self.id, 'configId': key, 'value': desired})
                except agy.AntigravityError as exc:
                    if key == 'model' and catalog_state != 'populated' and 'unknown model id' in str(exc).lower():
                        raise _ColdStartModelCatalogError(_COLD_START_CATALOG_ERROR) from exc
                    raise
                options = response['configOptions']
        selected = {o['id']: o.get('currentValue') for o in options}
        if selected.get('model') != family or selected.get('thought_level') != level:
            raise agy.AntigravityError('ACP 未确认所选模型或思考档位')
        self.config_options = list(options)
        while not self.commands_checked:
            await self.read()

    async def attach_existing(self, session_id: str, model: str, config_options: list[dict],
                              has_images: bool, has_videos: bool = False):
        if not self.initialized:
            await self.initialize()
        if has_images and not self.supports_images:
            raise agy.AntigravityError('当前 ACP 服务不支持图片')
        if has_videos and not self.supports_embedded_context:
            raise agy.AntigravityError('当前 ACP 服务不支持视频附件，请升级 agy CLI 至 1.5.27 及以上')
        self.id = session_id
        self.commands_checked = True
        options = list(config_options or [])
        family, level = model.rsplit('-', 1)
        for key, desired in [('model', family), ('thought_level', level)]:
            current_val = next((o.get('currentValue') for o in options if o.get('id') == key), None)
            if current_val != desired:
                response = await self.request('session/set_config_option', {
                    'sessionId': self.id, 'configId': key, 'value': desired})
                options = response['configOptions']
        selected = {o.get('id'): o.get('currentValue') for o in options}
        if selected.get('model') != family or selected.get('thought_level') != level:
            raise agy.AntigravityError('ACP 未确认所选模型或思考档位')
        self.config_options = list(options)

    async def reply(self, prompt, image_paths, audio_paths=(), video_paths=()):
        blocks = [{'type': 'text', 'text': prompt}]
        for filename in image_paths:
            path = Path(filename)
            blocks.append({'type': 'image', 'mimeType': _image_mime_type(path),
                           'data': base64.b64encode(path.read_bytes()).decode('ascii')})
        for filename in audio_paths:
            path = Path(filename)
            raw = _read_media_bytes(path, label='音频附件')
            blocks.append({'type': 'audio', 'mimeType': _audio_mime_type(path),
                           'data': base64.b64encode(raw).decode('ascii')})
        for filename in video_paths:
            path = Path(filename)
            raw = _read_media_bytes(path, label='视频附件')
            blocks.append({
                'type': 'resource',
                'resource': {
                    'uri': path.resolve().as_uri(),
                    'mimeType': _video_mime_type(path),
                    'blob': base64.b64encode(raw).decode('ascii'),
                },
            })
        self.active_prompt_id = await self.send_request('session/prompt', {'sessionId': self.id, 'prompt': blocks})
        self.prompt_done = False
        has_text = False
        while True:
            event = await self.read()
            if event.get('id') == self.active_prompt_id:
                self.prompt_done = True
                result = event['result']
                if result.get('stopReason') != 'end_turn' or not has_text:
                    raise agy.AntigravityError(f"ACP 回复未完成（{result.get('stopReason')}）")
                yield 'usage', result.get('usage') or {}
                return
            kind = event.get('sessionUpdate')
            content = event.get('content')
            text = (
                content.get('text')
                if kind in ('agent_message_chunk', 'agent_thought_chunk')
                and isinstance(content, dict)
                and content.get('type') == 'text'
                else None
            )
            if text:
                if kind == 'agent_message_chunk':
                    has_text = True
                    yield 'text', text
                else:
                    yield 'thought', text
            else:
                yield 'activity', None

    async def cancel(self):
        if not self.id or self.prompt_done or self.active_prompt_id is None or self.process.returncode is not None:
            return False
        self.cancelled = True
        try:
            await self.write({'method': 'session/cancel', 'params': {'sessionId': self.id}})
            async with asyncio.timeout(CANCEL_WAIT_TIMEOUT):
                while True:
                    event = await self.read()
                    if event.get('id') == self.active_prompt_id:
                        self.prompt_done = True
                        return True
        except (agy.AntigravityError, TimeoutError, OSError, ValueError, KeyError, TypeError):
            return False

    async def close_session_id(self, session_id: str):
        if not session_id or not self.supports_close:
            return True
        if self.process.returncode is not None:
            return False
        try:
            async with asyncio.timeout(SESSION_CLOSE_TIMEOUT):
                await self.request('session/close', {'sessionId': session_id})
            return True
        except (agy.AntigravityError, TimeoutError, OSError, ValueError, KeyError, TypeError):
            return False

    async def close_session(self):
        if not self.id or not self.supports_close:
            return True
        if self.process.returncode is not None:
            return False
        session_id = self.id
        self.id = None
        return await self.close_session_id(session_id)


class _Worker:
    def __init__(self, binary, workspace, agent, process, stderr_task, loop, profile_hash='', *, strip_prompt=False):
        self.binary = binary
        self.workspace = workspace
        self.agent = agent
        self.profile_hash = profile_hash
        self.strip_prompt = strip_prompt
        self.process = process
        self.stderr_task = stderr_task
        self.loop = loop
        self.next_id = 0
        self.supports_images = False
        self.supports_audio = False
        self.supports_embedded_context = False
        self.supports_close = False
        self.idle_handle = None
        self.idle_token = 0
        self.started_at = time.monotonic()
        self.turns = 0
        self.reusable_sessions: OrderedDict[str, ReusableSessionState] = OrderedDict()

    def matches(self, binary, workspace, agent, profile_hash='', *, strip_prompt=False):
        return (
            self.binary == binary
            and self.workspace == workspace
            and self.agent == agent
            and self.profile_hash == profile_hash
            and self.strip_prompt == strip_prompt
        )

    def needs_rotation(self):
        max_turns = REUSE_WORKER_MAX_TURNS if self.reusable_sessions else MAX_WORKER_TURNS
        max_age = REUSE_WORKER_MAX_AGE if self.reusable_sessions else MAX_WORKER_AGE
        if max_turns > 0 and self.turns >= max_turns:
            return True
        if max_age > 0 and (time.monotonic() - self.started_at) >= max_age:
            return True
        return False

    def is_alive(self):
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        return (
            self.process.returncode is None
            and not self.process.stdout.at_eof()
            and self.loop is running_loop
            and not self.loop.is_closed()
        )

    def disarm_idle(self):
        self.idle_token += 1
        if self.idle_handle is not None:
            self.idle_handle.cancel()
            self.idle_handle = None

    def arm_idle(self):
        self.disarm_idle()
        timeout_sec = REUSE_WORKER_IDLE_TIMEOUT if self.reusable_sessions else IDLE_TIMEOUT
        if timeout_sec <= 0 or not self.is_alive():
            return
        token = self.idle_token
        self.idle_handle = self.loop.call_later(timeout_sec, _schedule_idle_close, self, token)

    async def close(self):
        self.disarm_idle()
        self.reusable_sessions.clear()
        try:
            self.process.stdin.close()
        except Exception:
            pass
        await terminate_process_tree(self.process)
        if self.stderr_task is not None:
            if not self.stderr_task.done():
                self.stderr_task.cancel()
            try:
                running_loop = asyncio.get_running_loop()
            except RuntimeError:
                running_loop = None
            if running_loop is not None and self.stderr_task.get_loop() is running_loop:
                await asyncio.gather(self.stderr_task, return_exceptions=True)


def _schedule_idle_close(target, token):
    if _worker is target and target.idle_token == token:
        asyncio.create_task(_close_idle_worker(target, token))


async def _close_idle_worker(target, token):
    async with _gate.hold(1):
        if _worker is target and target.idle_token == token:
            await _close_worker()


async def _close_worker():
    global _worker, _worker_loop
    worker = _worker
    _worker = None
    _worker_loop = None
    if worker is not None:
        await worker.close()


async def _acquire_worker(binary, workspace, agent, profile_hash='', *, strip_prompt=False):
    global _worker, _worker_loop
    loop = asyncio.get_running_loop()
    if _worker is not None:
        if (
            agent in (agy.AGENT_NAME, agy.STANDARD_AGENT_NAME)
            and _worker.matches(binary, workspace, agent, profile_hash, strip_prompt=strip_prompt)
            and _worker.is_alive()
            and not _worker.needs_rotation()
        ):
            _worker.disarm_idle()
            return _worker, True
        await _close_worker()

    cmd = (
        [binary, 'acp', '--stdio', '--disable-telemetry', '--agent', agent,
         '--include-default-customizations=false']
        if strip_prompt
        else [binary, 'acp', '--stdio', '--agent', agent]
    )
    process = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=workspace, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, limit=8 * 1024 * 1024, **agy._process_options(),
    )
    stderr_task = asyncio.create_task(agy._read_stderr(process.stderr))
    worker = _Worker(
        binary, workspace, agent, process, stderr_task, loop,
        profile_hash=profile_hash, strip_prompt=strip_prompt,
    )
    try:
        init_session = _Session(process)
        async with asyncio.timeout(45):
            await init_session.initialize()
        worker.next_id = init_session.next_id
        worker.supports_images = init_session.supports_images
        worker.supports_audio = init_session.supports_audio
        worker.supports_embedded_context = init_session.supports_embedded_context
        worker.supports_close = init_session.supports_close
    except TimeoutError as exc:
        await worker.close()
        raise agy.AntigravityError('ACP 握手或回复超时') from exc
    except (ValueError, KeyError, TypeError) as exc:
        await worker.close()
        raise agy.AntigravityError(f'ACP 响应格式不符合预期（{type(exc).__name__}）') from exc
    except BaseException:
        await worker.close()
        raise
    _worker = worker
    _worker_loop = loop
    return worker, False


def _record_completion():
    global _last_completed_at, _last_completed_loop
    _last_completed_at = time.monotonic()
    _last_completed_loop = asyncio.get_running_loop()


async def shutdown():
    global _last_completed_at, _last_completed_loop
    if _worker is not None:
        if _worker.loop is asyncio.get_running_loop():
            async with _gate.hold(0):
                await _close_worker()
        else:
            await _close_worker()
    _last_completed_at = 0.0
    _last_completed_loop = None


def _stage_audio(stack, workspace, audio_paths):
    """Copy this turn's audio into the only read-allowed directory."""
    images = workspace / 'images'
    images.mkdir(parents=True, exist_ok=True)
    directory = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='turn-', dir=images)))
    staged = []
    for index, path in enumerate(audio_paths, 1):
        target = directory / f'audio-{index}{Path(path).suffix.lower()}'
        shutil.copyfile(path, target)
        staged.append(str(target.resolve()))
    manifest = workspace / '.agents/image-input.json'
    manifest.write_text(json.dumps(staged, ensure_ascii=False), encoding='utf-8')
    stack.callback(manifest.unlink, missing_ok=True)
    return tuple(staged)


def _session_needs_reset(state: ReusableSessionState, *, epoch: tuple[int, int], model: str,
                         kind: str, force_reset: bool, now: float) -> bool:
    if force_reset:
        return True
    if state.epoch != epoch:
        return True
    if REUSE_SESSION_IDLE_TTL > 0 and (now - state.last_used_at) >= REUSE_SESSION_IDLE_TTL:
        return True
    max_turns = REUSE_GAME_MAX_TURNS if kind == 'game' else REUSE_CHAT_MAX_TURNS
    if max_turns > 0 and state.turns >= max_turns:
        return True
    if REUSE_MAX_INPUT_TOKENS > 0 and state.last_input_tokens >= REUSE_MAX_INPUT_TOKENS:
        return True
    if REUSE_MAX_MEDIA_WEIGHT > 0 and state.media_weight >= REUSE_MAX_MEDIA_WEIGHT:
        return True
    if state.has_audio_or_video and not model.startswith('gemini-'):
        return True
    return False


async def stream(prompt, model, image_paths=(), audio_paths=(), video_paths=(), *, timeout=600,
                 system_identity='', strip_prompt=None, session_key: str | None = None,
                 session_kind: str = 'chat', force_reset: bool = False, prepare_turn=None):
    binary = agy.find_binary()
    if not binary:
        raise agy.AntigravityError('未找到 agy CLI')
    agy.require_chat_permissions()
    image_paths = tuple(image_paths)
    audio_paths = tuple(audio_paths)
    video_paths = tuple(video_paths)
    if strip_prompt is None:
        from config import is_agy_strip_prompt_enabled
        strip_prompt = is_agy_strip_prompt_enabled()
    else:
        strip_prompt = bool(strip_prompt)
    priority = 0 if current_generation() is not None else 1
    cooldown = BACKGROUND_COOLDOWN if strip_prompt else STANDARD_BACKGROUND_COOLDOWN
    async with _gate.hold(priority), contextlib.AsyncExitStack() as stack:
        loop = asyncio.get_running_loop()
        if priority and _last_completed_at > 0 and _last_completed_loop is loop:
            delay = cooldown - (time.monotonic() - _last_completed_at)
            if delay > 0:
                await asyncio.sleep(delay)
        if strip_prompt:
            if system_identity:
                workspace = agy.prepare_chat_workspace(
                    vision=False, system_identity=system_identity
                ).resolve()
            else:
                workspace = agy.prepare_chat_workspace(vision=False).resolve()
            agent = agy.AGENT_NAME
        else:
            workspace = agy.prepare_standard_chat_workspace().resolve()
            agent = agy.STANDARD_AGENT_NAME
        profile_path = workspace / '.agents' / 'agents' / f'{agent}.md'
        profile_hash = hashlib.sha256(profile_path.read_bytes()).hexdigest() if profile_path.is_file() else ''
        worker, reused = await _acquire_worker(
            binary, workspace, agent, profile_hash=profile_hash, strip_prompt=strip_prompt,
        )
        # Check whether reusable session mode can run on this turn.
        use_reuse = bool(session_key and prepare_turn is not None)
        if use_reuse and audio_paths and not worker.supports_audio and strip_prompt:
            use_reuse = False

        if use_reuse:
            now = time.monotonic()
            epoch = current_session_epoch(session_key)
            existing = worker.reusable_sessions.get(session_key)
            if existing is not None and _session_needs_reset(
                existing, epoch=epoch, model=model, kind=session_kind, force_reset=force_reset, now=now,
            ):
                worker.reusable_sessions.pop(session_key, None)
                await _close_pooled_session(worker, existing.session_id)
                existing = None

            turn = prepare_turn(existing)
            if existing is not None and not turn.use_existing:
                worker.reusable_sessions.pop(session_key, None)
                await _close_pooled_session(worker, existing.session_id)
                existing = None

            turn_images = tuple(turn.image_paths)
            turn_audios = tuple(turn.audio_paths)
            turn_videos = tuple(turn.video_paths)
            inline_audio_paths = ()
            staged = ()
            turn_prompt = turn.prompt
            if turn_audios:
                if worker.supports_audio:
                    inline_audio_paths = turn_audios
                elif not strip_prompt:
                    staged = _stage_audio(stack, workspace, turn_audios)
                    turn_prompt = (_AUDIO_INSTRUCTION + ''.join(f'音频{index}：{path}\n' for index, path in enumerate(staged, 1))
                                   + '\n' + turn_prompt)
                else:
                    # Legacy stripped CLI audio needs VISION_AGENT_NAME which cannot share the chat worker.
                    use_reuse = False

            if use_reuse:
                from system_logs import record_cli_prompt
                await record_cli_prompt(turn_prompt, instructions_file=profile_path,
                                        images=(*turn_images, *turn_audios, *turn_videos))
                session = None
                keep_worker = False
                try:
                    last_input_tokens = 0
                    emitted_text = False
                    if existing is not None:
                        session = _Session(
                            worker.process, staged,
                            next_id=worker.next_id, initialized=True,
                            supports_images=worker.supports_images,
                            supports_audio=worker.supports_audio,
                            supports_embedded_context=worker.supports_embedded_context,
                            supports_close=worker.supports_close,
                            strict_companion=strip_prompt,
                        )
                        try:
                            async with asyncio.timeout(45):
                                await session.attach_existing(
                                    existing.session_id, model, existing.config_options,
                                    bool(turn_images), bool(turn_videos),
                                )
                            async with asyncio.timeout(timeout):
                                async for event_kind, event_data in session.reply(
                                    turn_prompt, turn_images, inline_audio_paths, turn_videos,
                                ):
                                    if event_kind == 'text':
                                        emitted_text = True
                                    elif event_kind == 'usage' and isinstance(event_data, dict):
                                        last_input_tokens = int(event_data.get('inputTokens') or 0)
                                    yield event_kind, event_data
                            worker.next_id = session.next_id
                        except agy.AntigravityError:
                            if emitted_text:
                                raise
                            # Transparent stale-session recovery before any text was yielded.
                            worker.reusable_sessions.pop(session_key, None)
                            if session is not None:
                                worker.next_id = session.next_id
                                await _close_pooled_session(worker, existing.session_id)
                            existing = None
                            turn = prepare_turn(None)
                            turn_images = tuple(turn.image_paths)
                            turn_audios = tuple(turn.audio_paths)
                            turn_videos = tuple(turn.video_paths)
                            turn_prompt = turn.prompt
                            inline_audio_paths = turn_audios if (turn_audios and worker.supports_audio) else ()
                            staged = ()
                            if turn_audios and not worker.supports_audio and not strip_prompt:
                                staged = _stage_audio(stack, workspace, turn_audios)
                                turn_prompt = (_AUDIO_INSTRUCTION + ''.join(f'音频{index}：{path}\n' for index, path in enumerate(staged, 1))
                                               + '\n' + turn_prompt)
                            await record_cli_prompt(turn_prompt, instructions_file=profile_path,
                                                    images=(*turn_images, *turn_audios, *turn_videos))

                    if existing is None:
                        while len(worker.reusable_sessions) >= REUSE_POOL_MAX_SESSIONS:
                            _, evicted = worker.reusable_sessions.popitem(last=False)
                            await _close_pooled_session(worker, evicted.session_id)
                        session = _Session(
                            worker.process, staged,
                            next_id=worker.next_id, initialized=True,
                            supports_images=worker.supports_images,
                            supports_audio=worker.supports_audio,
                            supports_embedded_context=worker.supports_embedded_context,
                            supports_close=worker.supports_close,
                            strict_companion=strip_prompt,
                        )
                        try:
                            async with asyncio.timeout(45):
                                await session.configure(workspace, model, bool(turn_images), bool(turn_videos))
                        except (agy.AntigravityError, OSError) as exc:
                            is_dead_reused = (
                                reused
                                and session.id is None
                                and (isinstance(exc, OSError) or 'ACP 连接已关闭' in str(exc))
                            )
                            is_cold_catalog_failure = isinstance(exc, _ColdStartModelCatalogError)
                            if not (is_dead_reused or is_cold_catalog_failure):
                                raise
                            await _close_worker()
                            if is_cold_catalog_failure and COLD_START_RETRY_DELAY > 0:
                                await asyncio.sleep(COLD_START_RETRY_DELAY)
                            worker, _ = await _acquire_worker(
                                binary, workspace, agent, profile_hash=profile_hash, strip_prompt=strip_prompt,
                            )
                            if inline_audio_paths and not worker.supports_audio:
                                raise agy.AntigravityError('当前 ACP 服务不支持原生音频') from exc
                            session = _Session(
                                worker.process, staged,
                                next_id=worker.next_id, initialized=True,
                                supports_images=worker.supports_images,
                                supports_audio=worker.supports_audio,
                                supports_embedded_context=worker.supports_embedded_context,
                                supports_close=worker.supports_close,
                                strict_companion=strip_prompt,
                            )
                            async with asyncio.timeout(45):
                                await session.configure(workspace, model, bool(turn_images), bool(turn_videos))
                        async with asyncio.timeout(timeout):
                            async for event_kind, event_data in session.reply(
                                turn_prompt, turn_images, inline_audio_paths, turn_videos,
                            ):
                                if event_kind == 'text':
                                    emitted_text = True
                                elif event_kind == 'usage' and isinstance(event_data, dict):
                                    last_input_tokens = int(event_data.get('inputTokens') or 0)
                                yield event_kind, event_data
                        worker.next_id = session.next_id

                    worker.turns += 1
                    media_add = len(turn_images) + len(turn_audios) + 3 * len(turn_videos)
                    if existing is None:
                        entry = ReusableSessionState(
                            key=session_key,
                            kind=session_kind,
                            session_id=session.id,
                            model=model,
                            static_hash=turn.static_hash,
                            epoch=epoch,
                            config_options=list(session.config_options),
                            turns=1,
                            last_input_tokens=last_input_tokens,
                            media_weight=media_add,
                            has_audio_or_video=bool(turn_audios or turn_videos),
                            last_used_at=time.monotonic(),
                        )
                    else:
                        entry = existing
                        entry.model = model
                        entry.static_hash = turn.static_hash
                        entry.epoch = epoch
                        entry.config_options = list(session.config_options)
                        entry.turns += 1
                        entry.last_input_tokens = last_input_tokens
                        entry.media_weight += media_add
                        entry.has_audio_or_video = entry.has_audio_or_video or bool(turn_audios or turn_videos)
                        entry.last_used_at = time.monotonic()
                    turn.commit_state(entry)
                    worker.reusable_sessions[session_key] = entry
                    worker.reusable_sessions.move_to_end(session_key)
                    keep_worker = worker.is_alive() and not worker.needs_rotation()
                except (asyncio.CancelledError, GeneratorExit):
                    worker.reusable_sessions.pop(session_key, None)
                    if session is not None:
                        cancelled_ok = await session.cancel()
                        closed = await session.close_session()
                        worker.next_id = session.next_id
                        keep_worker = bool(cancelled_ok and closed and worker.is_alive() and not worker.needs_rotation())
                    raise
                except TimeoutError as exc:
                    worker.reusable_sessions.pop(session_key, None)
                    if session is not None:
                        await session.cancel()
                        await session.close_session()
                        worker.next_id = session.next_id
                    raise agy.AntigravityError('ACP 握手或回复超时') from exc
                except (ValueError, KeyError, TypeError) as exc:
                    worker.reusable_sessions.pop(session_key, None)
                    if session is not None:
                        await session.close_session()
                        worker.next_id = session.next_id
                    raise agy.AntigravityError(f'ACP 响应格式不符合预期（{type(exc).__name__}）') from exc
                except BaseException:
                    worker.reusable_sessions.pop(session_key, None)
                    if session is not None and worker.is_alive():
                        await session.close_session()
                        worker.next_id = session.next_id
                    raise
                finally:
                    _record_completion()
                    if keep_worker:
                        worker.arm_idle()
                    else:
                        await _close_worker()
                return

        inline_audio_paths = ()
        staged = ()
        if audio_paths:
            if worker.supports_audio:
                inline_audio_paths = audio_paths
            else:
                if strip_prompt:
                    if system_identity:
                        workspace = agy.prepare_chat_workspace(
                            vision=True, system_identity=system_identity
                        ).resolve()
                    else:
                        workspace = agy.prepare_chat_workspace(vision=True).resolve()
                    agent = agy.VISION_AGENT_NAME
                    profile_path = workspace / '.agents' / 'agents' / f'{agent}.md'
                    profile_hash = hashlib.sha256(profile_path.read_bytes()).hexdigest() if profile_path.is_file() else ''
                    staged = _stage_audio(stack, workspace, audio_paths)
                    worker, reused = await _acquire_worker(
                        binary, workspace, agent, profile_hash=profile_hash, strip_prompt=strip_prompt,
                    )
                else:
                    staged = _stage_audio(stack, workspace, audio_paths)
                prompt = (_AUDIO_INSTRUCTION + ''.join(f'音频{index}：{path}\n' for index, path in enumerate(staged, 1))
                          + '\n' + prompt)
        from system_logs import record_cli_prompt
        await record_cli_prompt(prompt, instructions_file=profile_path,
                                images=(*image_paths, *audio_paths, *video_paths))
        session = _Session(
            worker.process, staged,
            next_id=worker.next_id, initialized=True,
            supports_images=worker.supports_images,
            supports_audio=worker.supports_audio,
            supports_embedded_context=worker.supports_embedded_context,
            supports_close=worker.supports_close,
            strict_companion=strip_prompt,
        )
        keep_worker = False
        try:
            try:
                async with asyncio.timeout(45):
                    await session.configure(workspace, model, bool(image_paths), bool(video_paths))
            except (agy.AntigravityError, OSError) as exc:
                is_dead_reused = (
                    reused
                    and session.id is None
                    and (isinstance(exc, OSError) or 'ACP 连接已关闭' in str(exc))
                )
                is_cold_catalog_failure = isinstance(exc, _ColdStartModelCatalogError)
                if not (is_dead_reused or is_cold_catalog_failure):
                    raise
                await _close_worker()
                if is_cold_catalog_failure and COLD_START_RETRY_DELAY > 0:
                    await asyncio.sleep(COLD_START_RETRY_DELAY)
                worker, _ = await _acquire_worker(
                    binary, workspace, agent, profile_hash=profile_hash, strip_prompt=strip_prompt,
                )
                if inline_audio_paths and not worker.supports_audio:
                    raise agy.AntigravityError('当前 ACP 服务不支持原生音频') from exc
                session = _Session(
                    worker.process, staged,
                    next_id=worker.next_id, initialized=True,
                    supports_images=worker.supports_images,
                    supports_audio=worker.supports_audio,
                    supports_embedded_context=worker.supports_embedded_context,
                    supports_close=worker.supports_close,
                    strict_companion=strip_prompt,
                )
                async with asyncio.timeout(45):
                    await session.configure(workspace, model, bool(image_paths), bool(video_paths))
            async with asyncio.timeout(timeout):
                async for event in session.reply(prompt, image_paths, inline_audio_paths, video_paths):
                    yield event
            worker.next_id = session.next_id
            worker.turns += 1
            closed = await session.close_session()
            worker.next_id = session.next_id
            keep_worker = (
                (not strip_prompt or agent == agy.AGENT_NAME)
                and closed and worker.is_alive() and not worker.needs_rotation()
            )
        except (asyncio.CancelledError, GeneratorExit):
            if await session.cancel():
                worker.turns += 1
                closed = await session.close_session()
                worker.next_id = session.next_id
                keep_worker = (
                    (not strip_prompt or agent == agy.AGENT_NAME)
                    and closed and worker.is_alive() and not worker.needs_rotation()
                )
            raise
        except TimeoutError as exc:
            raise agy.AntigravityError('ACP 握手或回复超时') from exc
        except (ValueError, KeyError, TypeError) as exc:
            raise agy.AntigravityError(f'ACP 响应格式不符合预期（{type(exc).__name__}）') from exc
        finally:
            _record_completion()
            if keep_worker:
                worker.arm_idle()
            else:
                await _close_worker()
