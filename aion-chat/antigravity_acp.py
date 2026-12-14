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
from pathlib import Path

import antigravity_cli as agy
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
BACKGROUND_COOLDOWN = 1.5
CANCEL_WAIT_TIMEOUT = 3.0
SESSION_CLOSE_TIMEOUT = 3.0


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


class _Session:
    def __init__(self, process, attachments=(), *, next_id=0, initialized=False,
                 supports_images=False, supports_close=False):
        self.process = process
        self.id = None
        self.next_id = next_id
        self.initialized = initialized
        self.supports_images = supports_images
        self.supports_close = supports_close
        self.commands_checked = False
        self.early_commands = {}
        self.attachments = tuple(attachments)
        self.reads = set()
        self.active_prompt_id = None
        self.prompt_done = False
        self.cancelled = False

    def check_tool(self, update):
        call = update.get('toolCallId')
        if is_allowed_attachment_read('read_file', update.get('rawInput'), self.attachments):
            self.reads.add(call)
        if call not in self.reads:
            raise agy.AntigravityError('ACP 陪伴模式出现原生工具调用，已停止')
        if update.get('status') == 'failed':
            raise agy.AntigravityError('AGY 语音附件读取失败')

    def check_commands(self, commands):
        if any(command['name'] not in _COMPANION_COMMANDS for command in commands):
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
        self.supports_images = bool((caps.get('promptCapabilities') or {}).get('image'))
        session_caps = caps.get('sessionCapabilities') or caps.get('session_capabilities') or {}
        self.supports_close = isinstance(session_caps.get('close'), dict)
        self.initialized = True
        return init

    async def configure(self, workspace, model, has_images):
        if not self.initialized:
            await self.initialize()
        if has_images and not self.supports_images:
            raise agy.AntigravityError('当前 ACP 服务不支持图片')
        new = await self.request('session/new', {'cwd': str(workspace), 'mcpServers': []})
        self.id = new['sessionId']
        if self.id in self.early_commands:
            self.check_commands(self.early_commands.pop(self.id))
        family, level = model.rsplit('-', 1)
        options = new['configOptions']
        for key, desired in [('model', family), ('thought_level', level)]:
            if next((o.get('currentValue') for o in options if o['id'] == key), None) != desired:
                response = await self.request('session/set_config_option', {
                    'sessionId': self.id, 'configId': key, 'value': desired})
                options = response['configOptions']
        selected = {o['id']: o.get('currentValue') for o in options}
        if selected.get('model') != family or selected.get('thought_level') != level:
            raise agy.AntigravityError('ACP 未确认所选模型或思考档位')
        while not self.commands_checked:
            await self.read()

    async def reply(self, prompt, image_paths):
        blocks = [{'type': 'text', 'text': prompt}]
        for filename in image_paths:
            path = Path(filename)
            blocks.append({'type': 'image', 'mimeType': mimetypes.guess_type(path.name)[0],
                           'data': base64.b64encode(path.read_bytes()).decode('ascii')})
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

    async def close_session(self):
        if not self.id or not self.supports_close:
            return True
        if self.process.returncode is not None:
            return False
        session_id = self.id
        self.id = None
        try:
            async with asyncio.timeout(SESSION_CLOSE_TIMEOUT):
                await self.request('session/close', {'sessionId': session_id})
            return True
        except (agy.AntigravityError, TimeoutError, OSError, ValueError, KeyError, TypeError):
            return False


class _Worker:
    def __init__(self, binary, workspace, agent, process, stderr_task, loop, profile_hash=''):
        self.binary = binary
        self.workspace = workspace
        self.agent = agent
        self.profile_hash = profile_hash
        self.process = process
        self.stderr_task = stderr_task
        self.loop = loop
        self.next_id = 0
        self.supports_images = False
        self.supports_close = False
        self.idle_handle = None
        self.idle_token = 0
        self.started_at = time.monotonic()
        self.turns = 0

    def matches(self, binary, workspace, agent, profile_hash=''):
        return (
            self.binary == binary
            and self.workspace == workspace
            and self.agent == agent
            and self.profile_hash == profile_hash
        )

    def needs_rotation(self):
        if MAX_WORKER_TURNS > 0 and self.turns >= MAX_WORKER_TURNS:
            return True
        if MAX_WORKER_AGE > 0 and (time.monotonic() - self.started_at) >= MAX_WORKER_AGE:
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
        if IDLE_TIMEOUT <= 0 or not self.is_alive():
            return
        token = self.idle_token
        self.idle_handle = self.loop.call_later(IDLE_TIMEOUT, _schedule_idle_close, self, token)

    async def close(self):
        self.disarm_idle()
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


async def _acquire_worker(binary, workspace, agent, profile_hash=''):
    global _worker, _worker_loop
    loop = asyncio.get_running_loop()
    if _worker is not None:
        if (
            agent == agy.AGENT_NAME
            and _worker.matches(binary, workspace, agent, profile_hash)
            and _worker.is_alive()
            and not _worker.needs_rotation()
        ):
            _worker.disarm_idle()
            return _worker, True
        await _close_worker()

    process = await asyncio.create_subprocess_exec(
        binary, 'acp', '--stdio', '--disable-telemetry', '--agent', agent,
        '--include-default-customizations=false',
        cwd=workspace, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, limit=8 * 1024 * 1024, **agy._process_options(),
    )
    stderr_task = asyncio.create_task(agy._read_stderr(process.stderr))
    worker = _Worker(binary, workspace, agent, process, stderr_task, loop, profile_hash=profile_hash)
    try:
        init_session = _Session(process)
        async with asyncio.timeout(45):
            await init_session.initialize()
        worker.next_id = init_session.next_id
        worker.supports_images = init_session.supports_images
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


async def stream(prompt, model, image_paths=(), audio_paths=(), *, timeout=600, system_identity=''):
    binary = agy.find_binary()
    if not binary:
        raise agy.AntigravityError('未找到 agy CLI')
    agy.require_chat_permissions()
    priority = 0 if current_generation() is not None else 1
    async with _gate.hold(priority), contextlib.AsyncExitStack() as stack:
        loop = asyncio.get_running_loop()
        if priority and _last_completed_at > 0 and _last_completed_loop is loop:
            delay = BACKGROUND_COOLDOWN - (time.monotonic() - _last_completed_at)
            if delay > 0:
                await asyncio.sleep(delay)
        if system_identity:
            workspace = agy.prepare_chat_workspace(
                vision=bool(audio_paths), system_identity=system_identity
            ).resolve()
        else:
            workspace = agy.prepare_chat_workspace(vision=bool(audio_paths)).resolve()
        agent, staged = agy.AGENT_NAME, ()
        if audio_paths:
            staged = _stage_audio(stack, workspace, audio_paths)
            agent = agy.VISION_AGENT_NAME
            prompt = (_AUDIO_INSTRUCTION + ''.join(f'音频{index}：{path}\n' for index, path in enumerate(staged, 1))
                      + '\n' + prompt)
        profile_path = workspace / '.agents' / 'agents' / f'{agent}.md'
        profile_hash = hashlib.sha256(profile_path.read_bytes()).hexdigest() if profile_path.is_file() else ''
        from system_logs import record_cli_prompt
        await record_cli_prompt(prompt, instructions_file=profile_path,
                                images=(*image_paths, *audio_paths))
        worker, reused = await _acquire_worker(binary, workspace, agent, profile_hash=profile_hash)
        session = _Session(
            worker.process, staged,
            next_id=worker.next_id, initialized=True,
            supports_images=worker.supports_images, supports_close=worker.supports_close,
        )
        keep_worker = False
        try:
            async with asyncio.timeout(45):
                try:
                    await session.configure(workspace, model, bool(image_paths))
                except (agy.AntigravityError, OSError) as exc:
                    if not (
                        reused
                        and session.id is None
                        and (isinstance(exc, OSError) or 'ACP 连接已关闭' in str(exc))
                    ):
                        raise
                    await _close_worker()
                    worker, _ = await _acquire_worker(binary, workspace, agent, profile_hash=profile_hash)
                    session = _Session(
                        worker.process, staged,
                        next_id=worker.next_id, initialized=True,
                        supports_images=worker.supports_images, supports_close=worker.supports_close,
                    )
                    await session.configure(workspace, model, bool(image_paths))
            async with asyncio.timeout(timeout):
                async for event in session.reply(prompt, image_paths):
                    yield event
            worker.next_id = session.next_id
            worker.turns += 1
            closed = await session.close_session()
            worker.next_id = session.next_id
            keep_worker = (agent == agy.AGENT_NAME and closed and worker.is_alive() and not worker.needs_rotation())
        except (asyncio.CancelledError, GeneratorExit):
            if await session.cancel():
                worker.turns += 1
                closed = await session.close_session()
                worker.next_id = session.next_id
                keep_worker = (agent == agy.AGENT_NAME and closed and worker.is_alive() and not worker.needs_rotation())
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
