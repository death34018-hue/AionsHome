import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import database
from chatroom_image_retry import init_storage


async def setup_drawing_history(test):
    root = test.enterContext(tempfile.TemporaryDirectory())
    test.enterContext(patch.object(database, 'DB_PATH', Path(root) / 'drawing.db'))
    test.enterContext(patch('routes.chat.export_conversation', new_callable=AsyncMock))
    async with database.get_db() as db:
        await db.executescript("""
            CREATE TABLE messages(id PRIMARY KEY,conv_id,role,created_at,content,attachments);
            CREATE TABLE chatroom_messages(id PRIMARY KEY,room_id,sender,created_at,content,attachments);
            CREATE TABLE conversations(id PRIMARY KEY,updated_at);
            CREATE TABLE chatroom_rooms(id PRIMARY KEY,type,updated_at);
            CREATE TABLE sync_events(seq INTEGER PRIMARY KEY,event_type,entity_type,entity_id,payload,created_at);
        """)
        await init_storage(db)
        await db.commit()
    return test.enterContext(patch('ws.manager.broadcast', new_callable=AsyncMock))


class DrawingHistoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_two_drawings_finish_independently_and_remain_in_history(self):
        from routes import chat
        events = await setup_drawing_history(self)
        started, release = asyncio.Event(), asyncio.Event()

        async def generate(prompt, **kwargs):
            if prompt == 'first':
                started.set()
                await release.wait()
                return 'album/first.png'
            return None

        with patch('image_gen.generate_chat_image', generate):
            first = asyncio.create_task(chat._do_image_gen('private', 'one', 'first', False))
            await asyncio.wait_for(started.wait(), 2)
            try:
                await chat._do_image_gen('private', 'two', 'second', False)
                pending, failed = await chat.list_messages('private', limit=10, before=None)
                self.assertEqual(pending['attachments'], [{'type': 'image_generation_pending'}])
                self.assertIn('没有返回图片', failed['content'])
            finally:
                release.set()
                await first
        finished, still_failed = await chat.list_messages('private', limit=10, before=None)
        self.assertEqual(still_failed, failed)
        self.assertEqual(finished['id'], pending['id'])
        self.assertEqual(finished['attachments'][0]['url'], '/uploads/album/first.png')
        self.assertEqual([call.args[0]['type'] for call in events.await_args_list],
                         ['msg_updated', 'msg_updated', 'msg_created', 'msg_created'])

    async def test_unresponsive_provider_ends_with_visible_timeout(self):
        from routes import chat
        await setup_drawing_history(self)
        wait_forever = asyncio.Event()
        async def generate(*args, **kwargs):
            await wait_forever.wait()
        with patch('image_gen.generate_chat_image', generate), patch('image_gen.IMAGE_GEN_TIMEOUT', 0.02):
            await asyncio.wait_for(chat._do_image_gen('private', 'one', 'a drawing', False), 2)
        message, = await chat.list_messages('private', limit=10, before=None)
        self.assertIn('超时', message['content'])
        self.assertEqual(message['attachments'], [])

    async def test_restart_marks_only_pending_drawings_as_interrupted(self):
        from chat_image_delivery import PENDING_JSON, recover_interrupted_drawings
        await setup_drawing_history(self)
        async with database.get_db() as db:
            for table in ('messages', 'chatroom_messages'):
                await db.executemany(f'INSERT INTO {table}(id,content,attachments) VALUES (?,?,?)',
                                     [('done', '', json.dumps([{'type': 'image', 'url': '/photo'}])),
                                      ('pending', '', PENDING_JSON)])
            await recover_interrupted_drawings(db)
            for table in ('messages', 'chatroom_messages'):
                rows = await (await db.execute(f'SELECT content,attachments FROM {table} ORDER BY id')).fetchall()
                self.assertEqual(json.loads(rows[0][1])[0]['url'], '/photo')
                self.assertIn('中断', rows[1][0])
                self.assertEqual(json.loads(rows[1][1]), [])
            replay = await (await db.execute('SELECT event_type,payload FROM sync_events ORDER BY seq')).fetchall()
            self.assertEqual([kind for kind, _ in replay], ['msg_updated', 'chatroom_msg_updated'])
            self.assertTrue(all('中断' in json.loads(payload)['content'] for _, payload in replay))
