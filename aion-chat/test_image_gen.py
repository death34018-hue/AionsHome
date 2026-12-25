import base64
import io
import json
import sys
import tempfile
import unittest
from email.parser import BytesParser
from email.policy import default
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from PIL import Image

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import image_gen
from album import AlbumStore
from test_album import sample_image
from test_chat_image_delivery import setup_drawing_history
from database import get_db
from routes import chatroom as chatroom_routes


class FakeImageGenResponse:
    status_code = 200

    def raise_for_status(self):
        return None

    def json(self):
        image_data = base64.b64encode(sample_image()).decode("ascii")
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "inlineData": {
                                    "mimeType": "image/png",
                                    "data": image_data,
                                }
                            }
                        ]
                    }
                }
            ]
        }


class FakeAsyncClient:
    def __init__(self, *args, **kwargs):
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return FakeImageGenResponse()


class ImageGenerationModelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(image_gen.SETTINGS, {}, clear=True))

    async def test_h3_content_checks_use_sanitized_rejection_reason(self):
        standard, fast = 'MiniMax-H3-Image', 'MiniMax-H3-Image-Highspeed'
        error_type = 'unprocessable_entity_error'
        hidden = 'private response detail'
        cases = [
            (standard, 'cn', hidden + ' (1026)', [], 'content_policy_violation'),
            (fast, 'io', hidden, [{'error': {'code': '1027', 'message': hidden}}], 'content_policy_violation'),
            (fast, 'io', hidden + ' (1000)', [], error_type),
            ('custom-model', 'io', hidden + ' (1026)', [], error_type),
        ]
        for model, region, message, items, expected in cases:
            with self.subTest(model=model, message=message):
                url = f'https://api.minimax.{region}/v1/images/generations'
                body = {'type': 'error', 'error': {'type': error_type, 'http_code': '422', 'message': message}}
                if items:
                    body['data'] = items
                requests = []

                def respond(request):
                    requests.append(request)
                    return httpx.Response(422, json=body)

                client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
                with (
                    patch.dict(image_gen.SETTINGS, image_gen_base_url=url, image_gen_model=model,
                               image_gen_api_key='test-key'),
                    patch('image_gen.httpx.AsyncClient', return_value=client),
                    patch('builtins.print') as output,
                    patch('system_logs._publish', new=AsyncMock()) as publish,
                    self.assertRaises(ValueError) as raised,
                ):
                    await image_gen.generate_image('A lighthouse', raise_errors=True)

                self.assertIn(expected, str(raised.exception))
                self.assertIn('HTTP 422', str(raised.exception))
                self.assertNotIn(hidden, str(raised.exception) + str(output.call_args_list)
                                 + publish.await_args.args[0]['error_text'])
                self.assertEqual([(req.method, str(req.url)) for req in requests], [('POST', url)])

    async def test_gif_chat_command_preserves_animation_and_reference_retry(self):
        frames = [Image.new('RGB', (16, 16), color) for color in ('red', 'blue')]
        output = io.BytesIO()
        frames[0].save(output, 'GIF', save_all=True, append_images=frames[1:], duration=200, loop=0)
        gif = output.getvalue()
        for with_reference in (False, True):
            with self.subTest(with_reference=with_reference), tempfile.TemporaryDirectory() as tmpdir:
                root = Path(tmpdir)
                store = AlbumStore(root / 'album')
                reference = root / 'reference.png'
                reference.write_bytes(sample_image())
                cast = [{'id': 'anchor_test', 'name': '角色甲', 'aliases': '', 'identity': '',
                         'appearance': '', 'image': '/uploads/reference.png'}]
                requests, snapshots = [], []

                def respond(request):
                    requests.append(request)
                    return httpx.Response(200, json={'output_format': 'gif', 'data': [
                        {'b64_json': base64.b64encode(gif).decode('ascii')}]})

                client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
                with (
                    patch.dict(image_gen.SETTINGS, image_gen_provider='existing',
                               image_gen_base_url='https://api.openai.com/v1',
                               image_gen_api_key='test-key', image_gen_model='gpt-image-2.6-sunburst'),
                    patch('image_gen.httpx.AsyncClient', return_value=client),
                    patch('album.get_album_store', return_value=store),
                    patch('image_anchors.load_anchors', AsyncMock(return_value=cast)),
                    patch('image_anchors.UPLOADS_DIR', root),
                ):
                    filename = await image_gen.generate_chat_image(
                        'format=gif | characters=' + ('anchor_test' if with_reference else 'none')
                        + ' | Blink slowly in a seamless loop.', source_identity='connor',
                        on_prepared=snapshots.append if with_reference else None)

                request = requests[0]
                if with_reference:
                    self.assertEqual(request.url.path, '/v1/images/edits')
                    mime = BytesParser(policy=default).parsebytes(
                        ('Content-Type: ' + request.headers['content-type'] + '\r\n\r\n').encode() + request.content)
                    fields = {part.get_param('name', header='content-disposition'): part.get_payload(decode=True).decode()
                              for part in mime.iter_parts() if not part.get_filename()}
                    self.assertTrue(snapshots)
                    self.assertIn(sample_image(), request.content)
                else:
                    self.assertEqual(request.url.path, '/v1/images/generations')
                    fields = json.loads(request.content)
                self.assertEqual(fields['output_format'], 'gif')
                self.assertEqual(int(fields['frame_count']), 9)
                self.assertEqual(int(fields['frame_duration_ms']), 200)
                self.assertNotIn('format=gif', fields['prompt'])
                self.assertTrue(filename.endswith('.gif'))
                saved = store.images_dir / Path(filename).name
                self.assertEqual(saved.read_bytes(), gif)
                with Image.open(saved) as animation:
                    self.assertEqual(animation.n_frames, 2)

    async def test_relay_gpt_image_uses_generations_and_saves_base64(self):
        requests = []
        model = '[图-次-0.02￥]gpt-image-2.5-flare'

        def respond(request):
            requests.append(request)
            return httpx.Response(200, json={'data': [
                {'b64_json': base64.b64encode(sample_image()).decode('ascii')}]})

        with tempfile.TemporaryDirectory() as tmpdir:
            store = AlbumStore(Path(tmpdir))
            client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
            with (
                patch.dict(image_gen.SETTINGS, image_gen_provider='existing',
                           image_gen_base_url='https://relay.invalid/v1/',
                           image_gen_api_key='test-key', image_gen_model=model),
                patch('image_gen.httpx.AsyncClient', return_value=client),
                patch('album.get_album_store', return_value=store),
            ):
                filename = await image_gen.generate_image('画一盏小灯')

            self.assertEqual(str(requests[0].url), 'https://relay.invalid/v1/images/generations')
            self.assertEqual(json.loads(requests[0].content), {'model': model, 'prompt': '画一盏小灯', 'n': 1})
            self.assertEqual(len(requests), 1)
            self.assertTrue(filename)
            self.assertEqual((store.images_dir / Path(filename).name).read_bytes(), sample_image())

    async def test_official_openai_streams_partial_images_and_retries_dropped_connection(self):
        final = base64.b64encode(sample_image()).decode('ascii')
        events = (
            'event: image_generation.partial_image\n'
            'data: {"type": "image_generation.partial_image", "b64_json": "cGFydGlhbA==", "partial_image_index": 0}\n\n'
            'event: image_generation.completed\n'
            'data: ' + json.dumps({'type': 'image_generation.completed', 'b64_json': final}) + '\n\n'
        )
        requests = []

        def respond(request):
            requests.append(request)
            if len(requests) == 1:
                raise httpx.RemoteProtocolError('dropped', request=request)
            return httpx.Response(200, headers={'content-type': 'text/event-stream; charset=utf-8'}, content=events)

        with tempfile.TemporaryDirectory() as tmpdir:
            store = AlbumStore(Path(tmpdir))
            client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
            with (
                patch.dict(image_gen.SETTINGS, image_gen_provider='existing',
                           image_gen_base_url='https://api.openai.com/v1',
                           image_gen_api_key='test-key', image_gen_model='gpt-image-2.6-sunburst'),
                patch('image_gen.httpx.AsyncClient', return_value=client),
                patch('album.get_album_store', return_value=store),
            ):
                filename = await image_gen.generate_image('画一盏小灯')

            self.assertEqual(len(requests), 2)
            self.assertEqual(json.loads(requests[1].content), {
                'model': 'gpt-image-2.6-sunburst', 'prompt': '画一盏小灯', 'n': 1,
                'stream': True, 'partial_images': 2})
            self.assertEqual(requests[1].extensions['timeout']['read'], 90)
            self.assertEqual((store.images_dir / Path(filename).name).read_bytes(), sample_image())

    async def test_retry_from_codex_to_relay_edits_uploads_original_anchors_in_order(self):
        import chatroom_image_retry as retry
        requests = []
        model = '[图-次-0.02￥]gpt-image-2.5-flare'

        def respond(request):
            requests.append(request)
            if request.method == 'POST':
                return httpx.Response(200, json={'data': [{'url': 'https://cdn.invalid/result.png'}]})
            return httpx.Response(200, content=sample_image())

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            store = AlbumStore(root / 'album')
            refs = []
            for index, name in enumerate(['角色甲', '角色乙']):
                path = root / f'{index}.png'
                path.write_bytes(name.encode('utf-8'))
                refs.append({'name': name, 'path': str(path)})
            with patch.dict(image_gen.SETTINGS, image_gen_provider='codex'):
                payload = await retry.snapshot('两人在窗边喝茶', refs, False, 'connor')
            for ref in refs:
                Path(ref['path']).unlink()
            client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
            with (
                patch.dict(image_gen.SETTINGS, image_gen_provider='existing',
                           image_gen_base_url='https://relay.invalid',
                           image_gen_api_key='test-key', image_gen_model=model),
                patch('image_gen.httpx.AsyncClient', return_value=client),
                patch('album.get_album_store', return_value=store),
            ):
                filename = await retry.generate(payload)

            self.assertEqual(str(requests[0].url), 'https://relay.invalid/v1/images/edits')
            mime = BytesParser(policy=default).parsebytes(
                ('Content-Type: ' + requests[0].headers['content-type'] + '\r\n\r\n').encode() + requests[0].content)
            fields, images = {}, []
            for part in mime.iter_parts():
                name = part.get_param('name', header='content-disposition')
                value = part.get_payload(decode=True)
                if part.get_filename():
                    images.append((name, value))
                else:
                    fields[name] = value.decode('utf-8')
            self.assertEqual(images, [('image[]', '角色甲'.encode()), ('image[]', '角色乙'.encode())])
            self.assertEqual(fields['model'], model)
            self.assertIn('参考图 1 对应人物：角色甲', fields['prompt'])
            self.assertIn('参考图 2 对应人物：角色乙', fields['prompt'])
            self.assertTrue(fields['prompt'].endswith('两人在窗边喝茶'))
            self.assertEqual(len(requests), 2)
            self.assertNotIn('authorization', requests[1].headers)
            self.assertTrue(filename)
            self.assertEqual((store.images_dir / Path(filename).name).read_bytes(), sample_image())
            self.assertEqual(store.list_photos()['photos'][0]['prompt'], '两人在窗边喝茶')

    async def test_generate_image_uses_gemini_flash_lite_image_endpoint(self):
        clients = []

        def client_factory(*args, **kwargs):
            client = FakeAsyncClient(*args, **kwargs)
            clients.append(client)
            return client

        with tempfile.TemporaryDirectory() as tmpdir:
            store = AlbumStore(Path(tmpdir))
            with (
                patch("image_gen.get_key", return_value="test-key"),
                patch("album.get_album_store", return_value=store),
                patch("image_gen.httpx.AsyncClient", new=client_factory),
            ):
                filename = await image_gen.generate_image("draw a tiny lantern")

            self.assertTrue(filename.startswith("album/"))
            self.assertEqual((store.images_dir / Path(filename).name).read_bytes(), sample_image())
            self.assertEqual(store.list_photos()["photos"][0]["prompt"], "draw a tiny lantern")

        url, kwargs = clients[0].calls[0]
        self.assertIn(
            "/v1beta/models/gemini-3.1-flash-lite-image:generateContent",
            url,
        )
        self.assertEqual(kwargs["json"]["contents"][0]["parts"], [{"text": "draw a tiny lantern"}])

    async def test_connor_selfie_uses_secondary_reference_image(self):
        clients = []

        def client_factory(*args, **kwargs):
            client = FakeAsyncClient(*args, **kwargs)
            clients.append(client)
            return client

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            default_ref = tmp_path / "default.jpg"
            secondary_ref = tmp_path / "secondary.jpg"
            default_ref.write_bytes(b"default reference")
            secondary_ref.write_bytes(b"secondary reference")

            with (
                patch("image_gen.get_key", return_value="test-key"),
                patch("album.get_album_store", return_value=AlbumStore(tmp_path)),
                patch("image_gen.REFERENCE_IMAGE_PATH", default_ref),
                patch("image_gen.SECONDARY_REFERENCE_IMAGE_PATH", secondary_ref),
                patch("image_gen.httpx.AsyncClient", new=client_factory),
            ):
                await image_gen.generate_image(
                    "take a warm selfie",
                    is_selfie=True,
                    source_identity="connor",
                )

        parts = clients[0].calls[0][1]["json"]["contents"][0]["parts"]
        self.assertEqual(parts[0], {"text": "take a warm selfie"})
        self.assertEqual(
            parts[1]["inlineData"]["data"],
            base64.b64encode(b"secondary reference").decode("ascii"),
        )

    async def test_connor_selfie_does_not_fall_back_to_default_reference_image(self):
        clients = []

        def client_factory(*args, **kwargs):
            client = FakeAsyncClient(*args, **kwargs)
            clients.append(client)
            return client

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            default_ref = tmp_path / "default.jpg"
            missing_secondary_ref = tmp_path / "missing-secondary.jpg"
            default_ref.write_bytes(b"default reference")

            with (
                patch("image_gen.get_key", return_value="test-key"),
                patch("album.get_album_store", return_value=AlbumStore(tmp_path)),
                patch("image_gen.REFERENCE_IMAGE_PATH", default_ref),
                patch("image_gen.SECONDARY_REFERENCE_IMAGE_PATH", missing_secondary_ref),
                patch("image_gen.httpx.AsyncClient", new=client_factory),
            ):
                await image_gen.generate_image(
                    "take a warm selfie",
                    is_selfie=True,
                    source_identity="connor",
                )

        parts = clients[0].calls[0][1]["json"]["contents"][0]["parts"]
        self.assertEqual(parts, [{"text": "take a warm selfie"}])


class ChatroomImageGenerationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.dict(image_gen.SETTINGS, {}, clear=True))
        self.delivery_events = await setup_drawing_history(self)

    async def retry_inputs(self, message):
        async with get_db() as db:
            row = await (await db.execute('SELECT snapshot FROM chatroom_image_retries WHERE message_id=?',
                                          (message['id'],))).fetchone()
        return row[0]

    async def test_api_rejection_shows_reason_without_response_secrets(self):
        for code, visible in (('moderation_blocked', '内容审核拒绝'), ('invalid_value', 'invalid_value')):
            with self.subTest(code=code):
                client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(
                    400, json={'error': {'code': code, 'message': 'private prompt and secret-test-key'}})))
                with (
                    patch.dict(image_gen.SETTINGS, {
                        'image_gen_provider': 'existing',
                        'image_gen_base_url': 'https://api.openai.com/v1',
                        'image_gen_api_key': 'secret-test-key',
                        'image_gen_model': 'gpt-image-2.6-sunburst',
                    }, clear=True),
                    patch('image_gen.httpx.AsyncClient', return_value=client),
                    patch('image_anchors.resolve_chat_references', AsyncMock(return_value=('Blink slowly.', []))),
                    patch('builtins.print') as output,
                    patch('system_logs._publish', new=AsyncMock()) as publish,
                ):
                    await chatroom_routes._chatroom_image_gen('room', 'aion', 'format=gif | Blink slowly.', False)

                delivered = self.delivery_events.await_args.args[0]['data']
                message = delivered['content']
                self.assertIn('HTTP 400', message)
                self.assertIn(visible, message)
                self.assertTrue(await self.retry_inputs(delivered))
                diagnostics = message + str(output.call_args_list) + publish.call_args.args[0]['error_text']
                self.assertNotIn('private prompt', diagnostics)
                self.assertNotIn('secret-test-key', diagnostics)

    async def test_api_timeout_waits_ten_minutes_and_keeps_retry_reason(self):
        import chatroom_image_retry as retry
        client_type = httpx.AsyncClient
        requests = []

        def respond(request):
            requests.append(request)
            raise httpx.ReadTimeout('test timeout', request=request)

        def client_factory(*args, **kwargs):
            return client_type(*args, transport=httpx.MockTransport(respond), **kwargs)

        for prefix in ('', 'format=gif | '):
            with (
                self.subTest(format='gif' if prefix else 'png'),
                patch.dict(image_gen.SETTINGS, {
                    'image_gen_provider': 'existing',
                    'image_gen_base_url': 'https://api.openai.com/v1',
                    'image_gen_api_key': 'test-key',
                    'image_gen_model': 'gpt-image-2.6-sunburst',
                }, clear=True),
                patch('image_gen.httpx.AsyncClient', new=client_factory),
                patch('image_anchors.resolve_chat_references', AsyncMock(return_value=('Blink slowly.', []))),
            ):
                await chatroom_routes._chatroom_image_gen('room', 'connor', prefix + 'Blink slowly.', False)

                # GIF 走普通请求等 10 分钟；静图走流式，90 秒没有数据即重试一次。
                wait, attempts = (600, 1) if prefix else (90, 2)
                delivered = self.delivery_events.await_args.args[0]['data']
                self.assertEqual(delivered['content'], '图片生成超时')
                self.assertEqual(requests[-1].extensions['timeout']['read'], wait)
                self.assertEqual(len(requests), attempts)
                payload = await self.retry_inputs(delivered)
                with self.assertRaisesRegex(TimeoutError, str(wait)):
                    await retry.generate(payload)
                requests.clear()

    async def test_chatroom_image_gen_forwards_internal_sender_identity(self):
        calls = []

        async def fake_generate_image(prompt, is_selfie=False, source_identity="", *, raise_errors=False):
            calls.append({
                "prompt": prompt,
                "is_selfie": is_selfie,
                "source_identity": source_identity,
            })
            return None

        with patch.dict(image_gen.SETTINGS, {'image_gen_provider': 'existing'}), \
                patch("image_gen.generate_image", new=fake_generate_image):
            await chatroom_routes._chatroom_image_gen(
                "room-1",
                "connor",
                "take a warm selfie",
                True,
            )

        self.assertEqual(calls, [{
            "prompt": "take a warm selfie",
            "is_selfie": True,
            "source_identity": "connor",
        }])

    async def test_user_reference_keeps_distinct_bytes_and_labels_across_providers(self):
        import codex_image_gen
        import flowai_image_gen
        from contextlib import asynccontextmanager

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            store = AlbumStore(root / 'album')
            selfie_ref = root / 'selfie.jpg'
            user_ref = root / 'pose.jpg'
            selfie_ref.write_bytes(b'selfie-face-bytes')
            user_ref.write_bytes(b'user-pose-bytes')
            user_refs = [{'kind': 'user_ref', 'name': '', 'purpose': 'pose only', 'path': str(user_ref)}]

            # 1. OpenAI /v1/images/edits
            openai_requests = []
            def openai_respond(request):
                openai_requests.append(request)
                return httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(sample_image()).decode('ascii')}]})

            client = httpx.AsyncClient(transport=httpx.MockTransport(openai_respond))
            with (
                patch.dict(image_gen.SETTINGS, image_gen_provider='existing',
                           image_gen_base_url='https://relay.invalid/v1',
                           image_gen_api_key='test-key', image_gen_model='gpt-image-2.6-flare'),
                patch('image_gen.httpx.AsyncClient', return_value=client),
                patch('album.get_album_store', return_value=store),
                patch('image_gen.SECONDARY_REFERENCE_IMAGE_PATH', selfie_ref),
            ):
                await image_gen.generate_image('kneeling', is_selfie=True, source_identity='connor', references=user_refs)

            mime = BytesParser(policy=default).parsebytes(
                ('Content-Type: ' + openai_requests[0].headers['content-type'] + '\r\n\r\n').encode()
                + openai_requests[0].content
            )
            fields, images = {}, []
            for part in mime.iter_parts():
                name = part.get_param('name', header='content-disposition')
                val = part.get_payload(decode=True)
                if part.get_filename():
                    images.append(val)
                else:
                    fields[name] = val.decode('utf-8')
            self.assertEqual(images, [b'selfie-face-bytes', b'user-pose-bytes'])
            self.assertIn('用户参考图', fields['prompt'])
            self.assertIn('pose only', fields['prompt'])

            # 1b. OpenAI /v1/chat/completions
            chat_requests = []
            def chat_respond(request):
                chat_requests.append(request)
                b64 = base64.b64encode(sample_image()).decode('ascii')
                return httpx.Response(200, json={'choices': [{'message': {'content': f'![img](data:image/png;base64,{b64})'}}]})
            chat_client = httpx.AsyncClient(transport=httpx.MockTransport(chat_respond))
            with (
                patch.dict(image_gen.SETTINGS, image_gen_provider='existing',
                           image_gen_base_url='https://relay.invalid/v1/chat/completions',
                           image_gen_api_key='test-key', image_gen_model='gemini-image'),
                patch('image_gen.httpx.AsyncClient', return_value=chat_client),
                patch('album.get_album_store', return_value=store),
                patch('image_gen.SECONDARY_REFERENCE_IMAGE_PATH', selfie_ref),
            ):
                await image_gen.generate_image('kneeling', is_selfie=True, source_identity='connor', references=user_refs)
            msg_content = json.loads(chat_requests[0].content)['messages'][0]['content']
            img_urls = [p['image_url']['url'] for p in msg_content if p.get('type') == 'image_url']
            self.assertEqual(
                [base64.b64decode(u.split(',', 1)[1]) for u in img_urls],
                [b'selfie-face-bytes', b'user-pose-bytes'],
            )
            self.assertTrue(any('pose only' in p.get('text', '') for p in msg_content if p.get('type') == 'text'))

            # 2. Gemini native
            gemini_clients = []
            def client_factory(*args, **kwargs):
                c = FakeAsyncClient(*args, **kwargs)
                gemini_clients.append(c)
                return c
            with (
                patch.dict(image_gen.SETTINGS, {}, clear=True),
                patch('image_gen.get_key', return_value='test-key'),
                patch('album.get_album_store', return_value=store),
                patch('image_gen.SECONDARY_REFERENCE_IMAGE_PATH', selfie_ref),
                patch('image_gen.httpx.AsyncClient', new=client_factory),
            ):
                await image_gen.generate_image('kneeling', is_selfie=True, source_identity='connor', references=user_refs)
            parts = gemini_clients[0].calls[0][1]['json']['contents'][0]['parts']
            inline_blobs = [base64.b64decode(p['inlineData']['data']) for p in parts if 'inlineData' in p]
            self.assertEqual(inline_blobs, [b'selfie-face-bytes', b'user-pose-bytes'])
            self.assertTrue(any('pose only' in p.get('text', '') for p in parts))

            # 3. FlowAI / Codex prepend selfie anchor instead of overwriting user_ref
            call = AsyncMock(side_effect=[
                {'generation_id': 'job-1'},
                {'status': 'completed', 'urls': ['https://www.flowwall.ai/out.jpg']},
            ])
            @asynccontextmanager
            async def flow_session():
                yield call
            with (
                patch('image_gen.SECONDARY_REFERENCE_IMAGE_PATH', selfie_ref),
                patch.object(flowai_image_gen, '_flow_session', flow_session),
                patch.object(flowai_image_gen, '_upload_references', AsyncMock(return_value=['u1', 'u2'])) as up,
                patch.object(flowai_image_gen, '_download_image', AsyncMock(return_value=sample_image())),
                patch.object(flowai_image_gen, 'save_generated_image', AsyncMock(return_value='album/f.png')),
            ):
                await flowai_image_gen.generate_flowai_image(
                    'kneeling', True, 'connor', model='gpt_image2_5_flare', references=user_refs,
                )
            self.assertEqual(len(up.call_args.args[2]), 2)
            req_prompt = call.await_args_list[0].args[1]['prompt']
            self.assertIn('自拍主角', req_prompt)
            self.assertIn('pose only', req_prompt)

            from codex_app_server import CodexAppServerEvent
            codex_captured = {}
            async def fake_stream(*args, prompt, image_paths, **kwargs):
                codex_captured['prompt'] = prompt
                codex_captured['image_paths'] = image_paths
                yield CodexAppServerEvent('image', image={'status': 'completed', 'result': base64.b64encode(sample_image()).decode()})
            with (
                patch('image_gen.SECONDARY_REFERENCE_IMAGE_PATH', selfie_ref),
                patch.object(codex_image_gen, '_CODEX_SCRIPT', 'codex'),
                patch.object(codex_image_gen, '_build_codex_chat_environment', return_value={'CODEX_HOME': str(root)}),
                patch.object(codex_image_gen, 'stream_codex_app_server', fake_stream),
                patch.object(codex_image_gen, 'save_generated_image', AsyncMock(return_value='album/c.png')),
            ):
                await codex_image_gen.generate_codex_image('kneeling', True, 'connor', references=user_refs)
            self.assertEqual([Path(p).resolve() for p in codex_captured['image_paths']], [selfie_ref.resolve(), user_ref.resolve()])
            self.assertIn('pose only', codex_captured['prompt'])

    async def test_private_and_chatroom_routes_forward_user_references(self):
        from routes import chat as chat_routes
        with (
            patch('image_gen.generate_chat_image', AsyncMock(return_value=None)) as gen,
        ):
            await chat_routes._do_image_gen('conv-1', 'msg-1', 'ref=pose | Scene', False, user_references=['/uploads/p.png'])
            await chatroom_routes._chatroom_image_gen('room-1', 'aion', 'ref=scene | Scene', True, user_references=['/cr-uploads/s.png'])
        self.assertEqual(gen.await_args_list[0].kwargs['user_references'], ['/uploads/p.png'])
        self.assertEqual(gen.await_args_list[1].kwargs['user_references'], ['/cr-uploads/s.png'])

    async def test_multiple_openai_presets_switch_and_fallback_to_gemini(self):
        requests = []

        def respond(request):
            requests.append(request)
            return httpx.Response(200, json={'data': [
                {'b64_json': base64.b64encode(sample_image()).decode('ascii')}
            ]})

        presets = [
            {
                'id': 'p_minimax',
                'name': 'MiniMax H3',
                'base_url': 'https://api.minimax.cn/v1',
                'api_key': 'mm-secret-key',
                'model': 'MiniMax-H3-Image',
            },
            {
                'id': 'p_gpt',
                'name': 'GPT Relay',
                'base_url': 'https://relay.invalid/v1',
                'api_key': 'gpt-secret-key',
                'model': 'gpt-image-2.6-sunburst',
            },
        ]
        real_async_client = httpx.AsyncClient
        with tempfile.TemporaryDirectory() as tmpdir:
            store = AlbumStore(Path(tmpdir))
            with (
                patch.dict(image_gen.SETTINGS, {
                    'image_gen_provider': 'existing',
                    'image_gen_api_presets': presets,
                    'image_gen_active_preset_id': 'p_minimax',
                }, clear=True),
                patch('image_gen.httpx.AsyncClient',
                      side_effect=lambda *a, **kw: real_async_client(transport=httpx.MockTransport(respond))),
                patch('album.get_album_store', return_value=store),
            ):
                await image_gen.generate_image('draw cat')
                image_gen.SETTINGS['image_gen_active_preset_id'] = 'p_gpt'
                await image_gen.generate_image('draw dog')

            self.assertEqual(len(requests), 2)
            self.assertEqual(str(requests[0].url), 'https://api.minimax.cn/v1/images/generations')
            self.assertEqual(requests[0].headers['authorization'], 'Bearer mm-secret-key')
            self.assertEqual(json.loads(requests[0].content)['model'], 'MiniMax-H3-Image')
            self.assertEqual(str(requests[1].url), 'https://relay.invalid/v1/images/generations')
            self.assertEqual(requests[1].headers['authorization'], 'Bearer gpt-secret-key')
            self.assertEqual(json.loads(requests[1].content)['model'], 'gpt-image-2.6-sunburst')

            gemini_clients = []
            def gemini_factory(*args, **kwargs):
                c = FakeAsyncClient(*args, **kwargs)
                gemini_clients.append(c)
                return c

            with (
                patch.dict(image_gen.SETTINGS, {
                    'image_gen_provider': 'existing',
                    'image_gen_api_presets': [],
                    'image_gen_active_preset_id': '',
                    'gemini_key': 'gem-fallback-key',
                }, clear=True),
                patch('album.get_album_store', return_value=store),
                patch('image_gen.httpx.AsyncClient', new=gemini_factory),
            ):
                filename = await image_gen.generate_image('fallback moon')
            self.assertTrue(filename)
            self.assertIn('gemini-3.1-flash-lite-image:generateContent', gemini_clients[0].calls[0][0])

    async def test_gemini_provider_preserves_presets_and_uses_gemini(self):
        gemini_clients = []
        def gemini_factory(*args, **kwargs):
            c = FakeAsyncClient(*args, **kwargs)
            gemini_clients.append(c)
            return c

        with tempfile.TemporaryDirectory() as tmpdir:
            store = AlbumStore(Path(tmpdir))
            with (
                patch.dict(image_gen.SETTINGS, {
                    'image_gen_provider': 'gemini',
                    'image_gen_api_presets': [{
                        'id': 'p1',
                        'name': 'MiniMax',
                        'base_url': 'https://api.minimax.cn/v1',
                        'api_key': 'mm-key',
                        'model': 'MiniMax-H3-Image',
                    }],
                    'image_gen_active_preset_id': 'p1',
                    'gemini_key': 'gem-key',
                }, clear=True),
                patch('album.get_album_store', return_value=store),
                patch('image_gen.httpx.AsyncClient', new=gemini_factory),
            ):
                filename = await image_gen.generate_image('starry sky')
                self.assertTrue(filename)
                self.assertEqual(len(image_gen.SETTINGS['image_gen_api_presets']), 1)
            self.assertIn('gemini-3.1-flash-lite-image:generateContent', gemini_clients[0].calls[0][0])

    async def test_minimax_h3_image_v1_uses_generations_and_edits(self):
        requests = []

        def respond(request):
            requests.append(request)
            return httpx.Response(200, json={'data': [
                {'b64_json': base64.b64encode(sample_image()).decode('ascii')}
            ]})

        real_async_client = httpx.AsyncClient
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            store = AlbumStore(root / 'album')
            selfie_ref = root / 'selfie.jpg'
            selfie_ref.write_bytes(b'selfie-anchor-bytes')
            with (
                patch.dict(image_gen.SETTINGS, {
                    'image_gen_provider': 'existing',
                    'image_gen_api_presets': [{
                        'id': 'mm_h3',
                        'name': 'MiniMax H3',
                        'base_url': 'https://api.minimax.cn/v1',
                        'api_key': 'mm-key',
                        'model': 'MiniMax-H3-Image',
                    }],
                    'image_gen_active_preset_id': 'mm_h3',
                }, clear=True),
                patch('image_gen.httpx.AsyncClient',
                      side_effect=lambda *a, **kw: real_async_client(transport=httpx.MockTransport(respond))),
                patch('album.get_album_store', return_value=store),
                patch('image_gen.REFERENCE_IMAGE_PATH', selfie_ref),
            ):
                await image_gen.generate_image('a warm sunset', is_selfie=False)
                await image_gen.generate_image('smiling at cafe', is_selfie=True, source_identity='aion')

            self.assertEqual(str(requests[0].url), 'https://api.minimax.cn/v1/images/generations')
            self.assertEqual(json.loads(requests[0].content)['model'], 'MiniMax-H3-Image')
            self.assertEqual(str(requests[1].url), 'https://api.minimax.cn/v1/images/edits')
            mime = BytesParser(policy=default).parsebytes(
                ('Content-Type: ' + requests[1].headers['content-type'] + '\r\n\r\n').encode() + requests[1].content
            )
            file_parts = [p for p in mime.iter_parts() if p.get_filename()]
            self.assertEqual(len(file_parts), 1)
            self.assertEqual(file_parts[0].get_param('name', header='content-disposition'), 'image[]')
            self.assertEqual(file_parts[0].get_payload(decode=True), b'selfie-anchor-bytes')

    def test_settings_api_migrates_legacy_and_switches_presets(self):
        from fastapi.testclient import TestClient
        import main
        from routes import settings as settings_routes

        shared_settings = {
            'image_gen_provider': 'existing',
            'image_gen_base_url': 'https://legacy.invalid/v1',
            'image_gen_api_key': 'legacy-key',
            'image_gen_model': 'gpt-image-2.5-flare',
        }
        with (
            patch.dict(image_gen.SETTINGS, shared_settings, clear=True),
            patch.object(settings_routes, 'SETTINGS', image_gen.SETTINGS),
            patch('routes.settings.save_settings'),
        ):
            client = TestClient(main.app)
            got = client.get('/api/settings')
            self.assertEqual(got.status_code, 200)
            data = got.json()
            self.assertEqual(len(data['image_gen_api_presets']), 1)
            self.assertEqual(data['image_gen_active_preset_id'], 'default')
            self.assertEqual(data['image_gen_api_presets'][0]['model'], 'gpt-image-2.5-flare')

            put_res = client.put('/api/settings', json={
                'image_gen_provider': 'existing',
                'image_gen_api_presets': [
                    {
                        'id': 'mm',
                        'name': 'MiniMax',
                        'base_url': 'https://api.minimax.cn/v1',
                        'api_key': 'mm-key',
                        'model': 'MiniMax-H3-Image',
                    },
                    {
                        'id': 'relay',
                        'name': '中转',
                        'base_url': 'https://relay.invalid/v1',
                        'api_key': 'relay-key',
                        'model': 'gpt-image-2.6-flare',
                    },
                ],
                'image_gen_active_preset_id': 'mm',
            })
            self.assertEqual(put_res.status_code, 200)
            self.assertEqual(put_res.json()['image_gen_active_preset_id'], 'mm')
            self.assertEqual(image_gen.SETTINGS['image_gen_model'], 'MiniMax-H3-Image')

            switch_res = client.put('/api/settings', json={'image_gen_active_preset_id': 'relay'})
            self.assertEqual(switch_res.status_code, 200)
            self.assertEqual(switch_res.json()['image_gen_active_preset_id'], 'relay')
            self.assertEqual(image_gen.SETTINGS['image_gen_base_url'], 'https://relay.invalid/v1')
            self.assertEqual(image_gen.SETTINGS['image_gen_model'], 'gpt-image-2.6-flare')

            bad_incomplete = client.put('/api/settings', json={
                'image_gen_api_presets': [{'id': 'bad', 'name': 'Bad', 'base_url': 'https://a.com/v1', 'api_key': '', 'model': 'm'}]
            })
            self.assertEqual(bad_incomplete.status_code, 400)

            bad_url = client.put('/api/settings', json={
                'image_gen_api_presets': [{'id': 'bad', 'name': 'Bad', 'base_url': 'ftp://a.com/v1', 'api_key': 'k', 'model': 'm'}]
            })
            self.assertEqual(bad_url.status_code, 400)
            self.assertNotIn('grok_models', data)

    def test_grok_channel_removed_from_models_and_image_routes(self):
        import config

        self.assertFalse(any(cfg.get('provider') == 'grok_cli' for cfg in config.MODELS.values()))
        self.assertFalse(any(cfg.get('provider') == 'grok_cli' for _, cfg in config.iter_visible_models()))
        fallback = config.resolve_model_key('Grok · 4.7')
        self.assertIn(fallback, config.MODELS)
        self.assertNotEqual(config.MODELS[fallback].get('provider'), 'grok_cli')
        route_ids = {r['id'] for r in image_gen.describe_image_routes()['routes']}
        self.assertNotIn('grok', route_ids)


if __name__ == "__main__":
    unittest.main()
