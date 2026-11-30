"""
AI 生图模块：订阅 CLI、Flow AI 或 OpenAI 兼容接口，未配置时沿用 Gemini
支持 SELFIE（自拍）和 DRAW（自由绘图），两者均可带人物锚点
"""

import base64, json, re, mimetypes, time
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from config import SETTINGS, get_key, PUBLIC_DIR
from album import save_generated_image
from system_logs import logged_ai_call

# 参考图位置（用于 SELFIE 模式）
REFERENCE_IMAGE_PATH = PUBLIC_DIR / "生图锚点.jpg"
SECONDARY_REFERENCE_IMAGE_PATH = PUBLIC_DIR / "2号机生图锚点.jpg"
IMAGE_GEN_MODEL = "gemini-3.1-flash-lite-image"
IMAGE_GEN_TIMEOUT = 600  # 静图、动图统一等待 10 分钟
GIF_MODELS = {'gpt-image-2.6-flare', 'gpt-image-2.6-sunburst'}
# 代理隧道静默约 60 秒会被掐断：OpenAI 官方图片接口用流式 + 中间预览图保持连接上有数据。
STREAM_IDLE_TIMEOUT = 90
STREAM_PARTIAL_IMAGES = 2


class _ImageStreamError(Exception):
    """流式响应里的失败事件，只带错误码。"""


_retry_selfie_reference = ContextVar('retry_selfie_reference', default=None)


def generated_image_attachment(filename):
    return {'type': 'image', 'url': f'/uploads/{filename}', 'generated_at': time.time()}


def _selfie_reference_path(source_identity: str = "") -> Path:
    """Return the SELFIE anchor by stable internal actor identity, not display name."""
    if (frozen := _retry_selfie_reference.get()) is not None:
        return frozen
    if str(source_identity or "").strip().lower() == "connor":
        return SECONDARY_REFERENCE_IMAGE_PATH
    return REFERENCE_IMAGE_PATH


def supports_gif_generation() -> bool:
    return (
        SETTINGS.get('image_gen_provider') not in ('codex', 'flowai', 'grok')
        and (SETTINGS.get('image_gen_model') or '').strip() in GIF_MODELS
        and bool((SETTINGS.get('image_gen_api_key') or '').strip())
        and bool((SETTINGS.get('image_gen_base_url') or '').strip())
        and not SETTINGS['image_gen_base_url'].rstrip('/').endswith('/chat/completions')
    )


def _openai_image_source(data: dict, *, output_format: str = 'png') -> str | None:
    """兼容图片接口的 data 和聊天接口返回的图片内容。"""
    def extract(value):
        if isinstance(value, list):
            return next((source for item in value if (source := extract(item))), None)
        if isinstance(value, dict):
            if value.get("b64_json"):
                mime = 'image/gif' if data.get('output_format', output_format) == 'gif' else 'image/png'
                return f"data:{mime};base64," + value["b64_json"]
            for key in ("image_urls", "images", "image_url", "url", "content", "text"):
                source = extract(value.get(key))
                if source:
                    return source
        if isinstance(value, str):
            value = value.strip()
            if value.startswith(("https://", "http://", "data:image/")) and not re.search(r"\s", value):
                return value
            match = re.search(r"!\[[^\]]*\]\(\s*<?([^\s>]+?)>?(?:\s+\"[^\"]*\")?\s*\)", value)
            if match:
                return match.group(1)
        return None

    choices = data.get("choices") or []
    return (extract(data.get("data"))
            or extract(choices[0].get("message", {}) if choices else {})
            or extract(data.get("image_urls")))


def _rejection_message(detail: str, code) -> str:
    # Keep the error code, not the raw message (which may echo private inputs).
    if not isinstance(code, str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,79}', code):
        code = ''
    reason = ('生图请求被内容审核拒绝' if code in ('moderation_blocked', 'content_policy_violation')
              else '生图接口请求失败')
    return f'{reason}（{detail}' + (f'，{code}' if code else '') + '）'


async def _post_image_stream(client, url: str, api_key: str, request: dict) -> dict:
    """流式请求图片接口，返回与非流式相同结构的结果；连接中断或长时间没有数据时重试一次。"""
    timeout = httpx.Timeout(IMAGE_GEN_TIMEOUT, read=STREAM_IDLE_TIMEOUT)
    for attempt in (1, 2):
        try:
            async with client.stream('POST', url, headers={"Authorization": f"Bearer {api_key}"},
                                     timeout=timeout, **request) as response:
                if response.status_code >= 400 or 'text/event-stream' not in response.headers.get('content-type', ''):
                    await response.aread()
                    response.raise_for_status()
                    return response.json()
                async for line in response.aiter_lines():
                    if not line.startswith('data:'):
                        continue
                    try:
                        event = json.loads(line[5:])
                    except ValueError:
                        continue
                    kind = str(event.get('type') or '')
                    if kind.endswith('.completed') and event.get('b64_json'):
                        return {'data': [{'b64_json': event['b64_json']}],
                                'output_format': event.get('output_format', 'png')}
                    if kind == 'error' or kind.endswith('.failed'):
                        error = event.get('error') if isinstance(event.get('error'), dict) else event
                        raise _ImageStreamError(error.get('code') or error.get('type') or '')
                raise httpx.RemoteProtocolError('image stream ended before completion')
        except httpx.TransportError as exc:
            if attempt == 2:
                raise
            print(f"[image_gen] 流式生图连接中断（{type(exc).__name__}），重试一次")


async def _generate_openai_image(prompt: str, is_selfie: bool, source_identity: str,
                                 base_url: str, api_key: str, model: str, references=None,
                                 *, output_format: str | None = None, raise_errors=False) -> str | None:
    stream = False
    try:
        from image_anchors import format_reference_label
        refs = list(references or [])
        reference_bytes = None
        has_character_ref = any(r.get('kind') != 'user_ref' for r in refs)
        if is_selfie and not has_character_ref:
            reference = _selfie_reference_path(source_identity)
            if reference.exists():
                reference_bytes = reference.read_bytes()
                refs.insert(0, {'name': '', 'path': reference})
            else:
                print(f"[image_gen] 参考图不存在: {reference}，降级为 DRAW 模式")

        url = base_url.rstrip("/")
        # Relays often prefix GPT Image IDs with their billing labels.
        image_endpoint = url.endswith(("/images/generations", "/images/edits"))
        use_images = (image_endpoint
                      or ("gpt-image" in model.lower() and not url.endswith("/chat/completions")))
        content = [{"type": "text", "text": prompt}]
        files, labels = [], []
        for index, ref in enumerate(refs, 1):
            path = Path(ref['path'])
            mime = mimetypes.guess_type(path.name)[0] or 'image/jpeg'
            data = reference_bytes if (reference_bytes is not None and index == 1) else path.read_bytes()
            label = format_reference_label(index, ref, inline=not use_images)
            if use_images:
                files.append(('image[]', (f'anchor-{index}{path.suffix}', data, mime)))
                if label:
                    labels.append(label)
            else:
                if label:
                    content.append({'type': 'text', 'text': label})
                encoded = base64.b64encode(data).decode('ascii')
                content.append({'type': 'image_url', 'image_url': {'url': f'data:{mime};base64,{encoded}'}})

        if use_images:
            url = url.removesuffix("/images/generations").removesuffix("/images/edits")
            if not image_endpoint and not url.endswith("/v1"):
                url += "/v1"
            if files:
                url += "/images/edits"
                request = {'data': {'model': model, 'prompt': '\n'.join([*labels, prompt]), 'n': '1'},
                           'files': files}
            else:
                url += "/images/generations"
                request = {'json': {'model': model, 'prompt': prompt, 'n': 1}}
            if output_format == 'gif':
                animation = {'output_format': 'gif', 'frame_count': 9,
                             'frame_duration_ms': 200, 'size': 'auto'}
                if files:
                    request['data'].update({key: str(value) for key, value in animation.items()})
                else:
                    request['json'].update(animation)
            elif urlsplit(url).hostname == 'api.openai.com':
                stream = True
                if files:
                    request['data'].update(stream='true', partial_images=str(STREAM_PARTIAL_IMAGES))
                else:
                    request['json'].update(stream=True, partial_images=STREAM_PARTIAL_IMAGES)
        else:
            if not url.endswith("/chat/completions"):
                url += "/chat/completions" if url.endswith("/v1") else "/v1/chat/completions"
            request = {'json': {"model": model, "stream": False, "messages": [{"role": "user", "content": content}]}}
        async with httpx.AsyncClient(timeout=IMAGE_GEN_TIMEOUT) as client:
            print(f"[image_gen] 使用自定义生图模型: {model}")
            if stream:
                body = await _post_image_stream(client, url, api_key, request)
            else:
                response = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {api_key}"},
                    **request,
                )
                response.raise_for_status()
                body = response.json()
            source = _openai_image_source(body, output_format=output_format or 'png')
            if not source:
                print("[image_gen] 自定义接口响应中未找到图片")
                return None
            if source.startswith("data:image/"):
                header, encoded = source.split(",", 1)
                if ";base64" not in header:
                    raise ValueError("图片数据不是 Base64 格式")
                image_bytes = base64.b64decode(encoded, validate=True)
            elif source.startswith(("https://", "http://")):
                # 图片通常位于独立 CDN，不向下载地址传递中转站的 Key。
                image_response = await client.get(source, follow_redirects=True)
                image_response.raise_for_status()
                image_bytes = image_response.content
            else:
                raise ValueError("不支持的图片地址格式")

        return await save_generated_image(image_bytes, prompt=prompt, model=model,
                                          actor=source_identity, kind="selfie" if is_selfie else "draw",
                                          reference_bytes=reference_bytes)
    except httpx.TimeoutException as exc:
        if stream:
            print(f"[image_gen] 自定义生图超时（{type(exc).__name__}，{STREAM_IDLE_TIMEOUT} 秒没有收到数据，已重试一次），未切换至 Gemini")
            if raise_errors:
                raise TimeoutError(f"生图请求超时（{STREAM_IDLE_TIMEOUT} 秒没有收到数据，已重试一次），请稍后重试") from exc
            return None
        print(f"[image_gen] 自定义生图超时（{type(exc).__name__}，等待上限 {IMAGE_GEN_TIMEOUT} 秒），未切换至 Gemini")
        if raise_errors:
            raise TimeoutError(f"生图请求超时（等待上限 {IMAGE_GEN_TIMEOUT} 秒），请稍后重试") from exc
    except httpx.HTTPStatusError as exc:
        code = ''
        try:
            body = exc.response.json()
            error = body.get('error') if isinstance(body, dict) else None
            if isinstance(error, dict):
                code = error.get('code') or error.get('type') or ''
        except ValueError:
            pass
        message = _rejection_message(f'HTTP {exc.response.status_code}', code)
        print(f"[image_gen] {message}，未切换至 Gemini")
        if raise_errors:
            raise ValueError(message) from None
    except _ImageStreamError as exc:
        message = _rejection_message('生成中途失败', exc.args[0])
        print(f"[image_gen] {message}，未切换至 Gemini")
        if raise_errors:
            raise ValueError(message) from None
    except Exception as exc:
        # 不打印请求 URL、响应正文等可能包含凭据的内容。
        print(f"[image_gen] 自定义生图失败（{type(exc).__name__}），未切换至 Gemini")
        if raise_errors:
            raise ValueError(f"图片服务连接或响应异常（{type(exc).__name__}）") from None
    return None


async def _generate_codex_image(prompt, is_selfie, source_identity, *, references=None, raise_errors=False):
    from codex_image_gen import generate_codex_image
    started = time.monotonic()
    try:
        return await generate_codex_image(prompt, is_selfie, source_identity, references=references)
    except Exception as exc:
        print(f"[image_gen] Codex 生图失败（{type(exc).__name__}，{time.monotonic()-started:.1f}s），未切换至其他接口")
        if raise_errors:
            raise
        return None


def image_model_label():
    provider = SETTINGS.get('image_gen_provider')
    if provider == 'codex':
        return 'codex/image-generation'
    if provider == 'grok':
        return 'grok/imagine'
    if provider == 'flowai':
        return 'flowai/' + SETTINGS.get('flowai_image_model', 'gpt_image2_5_flare')
    return SETTINGS.get('image_gen_model') or IMAGE_GEN_MODEL


@logged_ai_call("image", model=image_model_label)
async def generate_image(prompt: str, is_selfie: bool = False, source_identity: str = "", *, references=None,
                         raise_errors=False, flow_job_id=None, on_flow_job=None, flow_model=None,
                         output_format: str | None = None) -> str | None:
    """
    调用设置中的生图来源，未配置时使用 Gemini；保存到相册并返回 uploads 相对路径。
    is_selfie=True 时自动附带参考图。
    失败默认返回 None；聊天调用可保留超时等异常以展示失败原因。
    """
    if output_format == 'gif' and (flow_model or not supports_gif_generation()):
        raise ValueError('当前生图线路不支持 GIF，请使用 GPT Image 2.6 的图片 API。')
    if flow_model or SETTINGS.get('image_gen_provider') == 'flowai':
        from flowai_image_gen import generate_flowai_image, FLARE
        try:
            return await generate_flowai_image(prompt, is_selfie, source_identity, references=references,
                                               model=flow_model or SETTINGS.get('flowai_image_model', FLARE),
                                               flow_job_id=flow_job_id, on_flow_job=on_flow_job)
        except Exception as exc:
            print(f'[image_gen] Flow AI 生图失败（{type(exc).__name__}）')
            if raise_errors:
                raise
            return None
    if SETTINGS.get('image_gen_provider') == 'grok':
        from grok_image_gen import generate_grok_image
        try:
            return await generate_grok_image(prompt, is_selfie, source_identity, references=references)
        except Exception as exc:
            print(f'[image_gen] Grok 生图失败（{type(exc).__name__}）')
            if raise_errors:
                raise
            return None
    if SETTINGS.get('image_gen_provider') == 'codex':
        if raise_errors:
            return await _generate_codex_image(prompt, is_selfie, source_identity, references=references, raise_errors=True)
        return await _generate_codex_image(prompt, is_selfie, source_identity, references=references)
    custom = [(SETTINGS.get(key) or "").strip() for key in
              ("image_gen_base_url", "image_gen_api_key", "image_gen_model")]
    if any(custom):
        if not all(custom):
            if raise_errors:
                raise ValueError("请在设置里补全生图 API 地址、Key 和模型名")
            print("[image_gen] 请完整填写生图 API 地址、Key 和模型名，或全部清空以使用 Gemini")
            return None
        options = {}
        if raise_errors:
            options['raise_errors'] = True
        if references:
            options['references'] = references
        if output_format:
            options['output_format'] = output_format
        return await _generate_openai_image(prompt, is_selfie, source_identity, *custom, **options)

    api_key = get_key("gemini")
    if not api_key:
        if raise_errors:
            raise ValueError("尚未配置 Gemini 生图 API Key")
        print("[image_gen] 没有 Gemini API Key，无法生图")
        return None

    # 构建请求内容
    from image_anchors import format_reference_label
    refs = list(references or [])
    ref_bytes = None
    has_character_ref = any(r.get('kind') != 'user_ref' for r in refs)
    if is_selfie and not has_character_ref:
        reference_image_path = _selfie_reference_path(source_identity)
        if reference_image_path.exists():
            ref_bytes = reference_image_path.read_bytes()
            refs.insert(0, {'name': '', 'path': reference_image_path})
            print(f"[image_gen] SELFIE 模式，已附带参考图: {reference_image_path}")
        else:
            print(f"[image_gen] 参考图不存在: {reference_image_path}，降级为 DRAW 模式")

    parts = [{"text": prompt}]
    for index, ref in enumerate(refs, 1):
        path = Path(ref['path'])
        label = format_reference_label(index, ref, inline=True)
        if label:
            parts.append({'text': label})
        data = ref_bytes if (ref_bytes is not None and index == 1) else path.read_bytes()
        mime = 'image/jpeg' if (ref_bytes is not None and index == 1) else (mimetypes.guess_type(path.name)[0] or 'image/jpeg')
        parts.append({'inlineData': {'mimeType': mime,
                                     'data': base64.b64encode(data).decode('ascii')}})

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{IMAGE_GEN_MODEL}:generateContent?key={api_key}"

    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "responseModalities": ["IMAGE", "TEXT"],
        },
        "safetySettings": [
            {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_NONE"},
            {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_NONE"},
            {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_NONE"},
            {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_NONE"},
        ]
    }

    try:
        async with httpx.AsyncClient(timeout=IMAGE_GEN_TIMEOUT) as client:
            print(f"[image_gen] 开始生图... prompt: {prompt[:80]}")
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()

            # 解析响应，提取图片
            candidates = data.get("candidates", [])
            if not candidates:
                error_msg = data.get("error", {}).get("message", "未知错误")
                print(f"[image_gen] API 返回空 candidates: {error_msg}")
                return None

            content_parts = candidates[0].get("content", {}).get("parts", [])
            image_data = None

            for part in content_parts:
                inline = part.get("inlineData")
                if inline and inline.get("mimeType", "").startswith("image/"):
                    image_data = inline["data"]
                    break

            if not image_data:
                print("[image_gen] 响应中未找到图片数据")
                return None

            return await save_generated_image(base64.b64decode(image_data), prompt=prompt,
                                              model=IMAGE_GEN_MODEL, actor=source_identity,
                                              kind="selfie" if is_selfie else "draw", reference_bytes=ref_bytes)

    except httpx.TimeoutException:
        if raise_errors:
            raise TimeoutError('Gemini 生图请求超时') from None
        print("[image_gen] Gemini 生图请求超时")
        return None
    except httpx.HTTPStatusError as e:
        message = f"Gemini 生图请求失败（HTTP {e.response.status_code}）"
        print(f"[image_gen] {message}")
        if raise_errors:
            raise ValueError(message) from None
        return None
    except Exception as e:
        message = f"Gemini 生图连接或响应异常（{type(e).__name__}）"
        print(f"[image_gen] {message}")
        if raise_errors:
            raise ValueError(message) from None
        return None


async def generate_chat_image(prompt: str, is_selfie: bool = False, source_identity: str = '', *, on_prepared=None, user_references=None):
    """Resolve the chat command's cast before dispatching to any image provider."""
    from image_anchors import resolve_chat_references
    options = {}
    animation = re.match(r'^\s*format\s*=\s*gif\s*\|\s*(.+)$', prompt, flags=re.I | re.S)
    if animation:
        prompt = animation.group(1)
        options['output_format'] = 'gif'
    if user_references:
        prompt, references = await resolve_chat_references(prompt, is_selfie, source_identity, user_references=user_references)
    else:
        prompt, references = await resolve_chat_references(prompt, is_selfie, source_identity)
    if on_prepared is not None:
        import chatroom_image_retry as retry
        payload = await retry.snapshot(prompt, references, is_selfie, source_identity, **options)
        on_prepared(payload)
        async def remember(updated):
            on_prepared(updated)
        return await retry.generate(payload, on_snapshot=remember)
    kwargs = {'is_selfie': is_selfie, 'source_identity': source_identity, 'raise_errors': True, **options}
    if references:
        kwargs['references'] = references
    return await generate_image(prompt, **kwargs)
