"""Generate through the logged-in Codex CLI and retain named photo references."""
import asyncio
import base64
import io
import json
import shutil
import tempfile
import time
from contextlib import aclosing
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageOps

from ai_providers import (
    _CODEX_SCRIPT, _build_codex_chat_command, _build_codex_chat_environment,
)
from album import save_generated_image
from codex_app_server import CodexAppServerError, stream_codex_app_server

CODEX_IMAGE_AGENT = 'gpt-6.1-sol'
CODEX_IMAGE_MODEL = 'codex/image-generation'
CODEX_IMAGE_TIMEOUT = 210
CODEX_IMAGE_BACKUP_DELAY = 105
REFERENCE_BYTE_LIMIT = 500_000


@lru_cache(maxsize=1)
def _photo_slots(loop):
    return asyncio.Semaphore(2)


def _compress_reference(path):
    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source).convert('RGBA')
    transparent = image.getchannel('A').getextrema()[0] < 255
    if transparent:
        fmt, suffix, options = 'WEBP', '.webp', {}
    else:
        image = image.convert('RGB')
        fmt, suffix, options = 'JPEG', '.jpg', {'subsampling': 0}
    while True:
        output = io.BytesIO()
        image.save(output, fmt, quality=94, **options)
        size = output.tell()
        if size < REFERENCE_BYTE_LIMIT:
            return suffix, output.getvalue()
        scale = 0.95 * (REFERENCE_BYTE_LIMIT / size) ** 0.5
        image = image.resize(tuple(max(1, int(n * scale)) for n in image.size), Image.Resampling.LANCZOS)


async def _prepare_reference_paths(paths, directory):
    prepared = []
    for index, original in enumerate(paths, 1):
        size = Path(original).stat().st_size
        if size < REFERENCE_BYTE_LIMIT:
            prepared.append(original)
            continue
        suffix, data = await asyncio.to_thread(_compress_reference, original)
        copy = Path(directory) / f'reference-{index}{suffix}'
        copy.write_bytes(data)
        prepared.append(str(copy))
        print(f'[image_gen] 参考图 {index}：{size} → {len(data)} 字节')
    return prepared


def image_command(workspace, *, use_http=True):
    command = _build_codex_chat_command(
        shutil.which('node') or 'node', _CODEX_SCRIPT, workspace, CODEX_IMAGE_AGENT)
    # Reuse the small companion profile, but replace its chat-only instructions.
    filtered = []
    index = 0
    while index < len(command):
        if command[index] == '-c' and command[index + 1].split('=', 1)[0] in {
            'model_instructions_file', 'developer_instructions', 'features.image_generation',
        }:
            index += 2
        else:
            filtered.append(command[index])
            index += 1
    instructions = (
        'You are the AionsHome image generator. Generate exactly one image using the built-in '
        'image generation tool. Treat the supplied local images as ordered visual references. '
        'Preserve the explicit mapping between each reference number and character name. '
        'Never substitute a text description for generating an image. Do not use APIs, shell '
        'commands, or external services. The user has requested and authorized this generation.'
    )
    # The built-in provider's transport cannot be overridden in place. An image-only
    # Responses provider uses the CLI's normal ChatGPT login and default endpoint.
    transport = [
        '-c', 'model_provider="aionshome_image_http"',
        '-c', 'model_providers.aionshome_image_http.name="OpenAI"',
        '-c', 'model_providers.aionshome_image_http.requires_openai_auth=true',
        '-c', 'model_providers.aionshome_image_http.supports_websockets=false',
        '-c', 'model_providers.aionshome_image_http.include_internal_metadata=true',
    ] if use_http else []
    return filtered[:-2] + transport + [
        '-c', 'features.image_generation=true',
        '-c', 'forced_login_method="chatgpt"',
        '-c', 'project_doc_max_bytes=0',
        '-c', 'model_reasoning_effort="low"',
        '-c', 'developer_instructions=' + json.dumps(instructions),
    ] + filtered[-2:]


async def _read_generated_image(events, workspace, started):
    explanation = ''
    async for event in events:
        if event.kind == 'text_delta':
            explanation = (explanation + event.text)[:1000]
        elif event.kind == 'image_started':
            print(f'[image_gen] Codex 已进入生图阶段（{time.monotonic()-started:.1f}s）')
        elif event.kind == 'image':
            item = event.image or {}
            if item.get('status') != 'completed' or item.get('failure'):
                failure = item.get('failure')
                detail = json.dumps(failure, ensure_ascii=False) if isinstance(failure, dict) else str(failure or item.get('status') or '')
                raise RuntimeError('Codex 生图未完成：' + detail[:500])
            if item.get('result'):
                return base64.b64decode(item['result'], validate=True)
            if item.get('savedPath'):
                path = Path(item['savedPath']).resolve(strict=True)
                if not path.is_relative_to(Path(workspace).resolve() / 'generated_images'):
                    raise ValueError('Codex 返回了非生图目录的文件')
                image_bytes = path.read_bytes()
                if image_bytes:
                    return image_bytes
    raise RuntimeError('Codex 未返回生成图片' + ('：' + explanation if explanation else ''))


async def _generate_with_backup(env, workspace, request, paths):
    async def read_attempt(number):
        start = time.monotonic()
        transport = 'HTTP' if number == 1 else 'CLI 默认连接'
        print(f'[image_gen] Codex 第 {number} 次调用，模型连接：{transport}')
        events = stream_codex_app_server(
            image_command(workspace, use_http=number == 1), env=env, cwd=workspace, model=CODEX_IMAGE_AGENT,
            prompt=request, image_paths=paths, reasoning_summary='none', image_results=True,
        )
        async with aclosing(events):
            data = await _read_generated_image(events, workspace, start)
        print(f'[image_gen] Codex 第 {number} 次调用回图，用时 {time.monotonic() - start:.1f}s')
        return data

    first = asyncio.create_task(read_attempt(1))
    attempts = [first]
    try:
        done, _ = await asyncio.wait(attempts, timeout=CODEX_IMAGE_BACKUP_DELAY)
        if done:
            error = first.exception()
            disconnected = isinstance(error, (ConnectionError, TimeoutError)) or (
                isinstance(error, CodexAppServerError) and (
                    isinstance(error.__cause__, EOFError) or 'stream disconnected' in str(error).lower()
                )
            )
            if not disconnected:
                return first.result()
            print('[image_gen] Codex 首次连接中断，立即使用备用连接')
        else:
            print(f'[image_gen] Codex 已等待 {CODEX_IMAGE_BACKUP_DELAY}s，保留原调用并补发一次')
        attempts.append(asyncio.create_task(read_attempt(2)))
        # A failed peer must not discard a picture still in flight.
        pending = set(attempts)
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if task.exception() is None:
                    return task.result()
        return first.result()  # Both failed. Surface the original error.
    finally:
        for task in attempts:
            if not task.done():
                task.cancel()
        await asyncio.gather(*attempts, return_exceptions=True)


async def generate_codex_image(prompt, is_selfie=False, source_identity='', *, references=None):
    if not _CODEX_SCRIPT:
        raise RuntimeError('未安装 Codex CLI')
    from image_anchors import format_reference_label
    refs = list(references or [])
    reference_bytes = None
    has_character_ref = any(r.get('kind') != 'user_ref' for r in refs)
    if is_selfie and not has_character_ref:
        from image_gen import _selfie_reference_path
        path = _selfie_reference_path(source_identity)
        # A missing anchor must not silently turn a requested portrait into a new face.
        reference_bytes = path.read_bytes()
        refs.insert(0, {'name': '自拍主角', 'path': str(path)})
    paths = []
    labels = []
    for index, ref in enumerate(refs, 1):
        path = Path(ref['path']).resolve(strict=True)
        paths.append(str(path))
        if label := format_reference_label(index, ref):
            labels.append(label)
    constraint = (
        '人物参考照片仅约束各自人物的外貌；附带的用户参考图按其标注的参考重点执行。只画场景要求的出场人物。'
        if any(r.get('kind') == 'user_ref' for r in refs) else
        '参考照片仅约束各自人物的外貌；服饰、场景、动作按下方要求。只画场景要求的出场人物。'
    )
    request = '\n'.join([
        '请使用内置生图工具生成一张图片。',
        *labels,
        constraint,
        prompt,
    ])
    started = time.monotonic()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + CODEX_IMAGE_TIMEOUT
    print(f'[image_gen] Codex 请求开始，参考图 {len(paths)} 张')
    env = _build_codex_chat_environment()
    # Never inherit an API key into this subscription-only route.
    env.pop('OPENAI_API_KEY', None)
    env.pop('CODEX_API_KEY', None)
    workspace = str(Path(env['CODEX_HOME']))
    with tempfile.TemporaryDirectory(prefix='aionshome-image-refs-') as directory:
        async with asyncio.timeout_at(deadline), _photo_slots(loop):
            print(f'[image_gen] Codex 开始处理图片，已等待 {time.monotonic() - started:.1f}s')
            paths = await _prepare_reference_paths(paths, directory)
            image_bytes = await _generate_with_backup(env, workspace, request, paths)
    print(f'[image_gen] Codex 已收到图片（{time.monotonic()-started:.1f}s）')
    return await save_generated_image(
        image_bytes, prompt=prompt, model=CODEX_IMAGE_MODEL, actor=source_identity,
        kind='selfie' if is_selfie else 'draw', reference_bytes=reference_bytes,
    )
