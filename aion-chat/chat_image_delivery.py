"""One chat message follows a drawing from dispatch through delivery."""
import asyncio
import contextvars
import json
import time
import uuid

import aiosqlite

from database import get_db
from ws import manager


PENDING = [{'type': 'image_generation_pending'}]
PENDING_JSON = json.dumps(PENDING)


async def recover_interrupted_drawings(db):
    from sync_events import append_sync_event
    for table, event in (('messages', 'msg_updated'), ('chatroom_messages', 'chatroom_msg_updated')):
        cur = await db.execute(f"UPDATE {table} SET content=?, attachments='[]' WHERE attachments=? RETURNING *",
                               ('服务已重启，这次画图已中断', PENDING_JSON))
        cur.row_factory = aiosqlite.Row
        for row in await cur.fetchall():
            await append_sync_event(db, {'type': event, 'data': {**dict(row), 'attachments': []}})


async def image_result(generation):
    from image_gen import IMAGE_GEN_TIMEOUT
    try:
        async with asyncio.timeout(IMAGE_GEN_TIMEOUT):
            filename = await generation
        return filename, '' if filename else '图片没有生成：生图服务没有返回图片'
    except TimeoutError:
        return None, '图片生成超时'
    except ValueError as exc:
        return None, f'图片没有生成：{exc}'
    except Exception as exc:
        print(f'[image_gen] 生图异常：{type(exc).__name__}')
        return None, '图片生成失败，请稍后重试'


async def deliver_chat_image(target, prompt, is_selfie, *, sender=None, user_references=None):
    from image_gen import generate_chat_image, generated_image_attachment
    import chatroom_image_retry as retry

    if sender:
        table, parent, field, actor_field = 'chatroom_messages', 'chatroom_rooms', 'room_id', 'sender'
        event_prefix, id_prefix = 'chatroom_msg', 'cm'
    else:
        table, parent, field, actor_field = 'messages', 'conversations', 'conv_id', 'role'
        event_prefix, id_prefix = 'msg', 'msg'
    msg_id = f'{id_prefix}_{uuid.uuid4().hex}_img'
    now = time.time()
    message = {'id': msg_id, field: target, actor_field: sender or 'assistant', 'created_at': now,
               'content': '', 'attachments': PENDING}

    async def finish(content, attachments, snapshot=None, *, event='created'):
        async with get_db() as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(f'UPDATE {table} SET content=?,attachments=? WHERE id=? AND attachments=?',
                                   (content, json.dumps(attachments), msg_id, PENDING_JSON))
            if not cur.rowcount:
                return  # The pending message was deleted.
            if snapshot is not None:
                await db.execute('INSERT INTO chatroom_image_retries(message_id,snapshot) VALUES (?,?)',
                                 (msg_id, snapshot))
            await db.execute(f'UPDATE {parent} SET updated_at=? WHERE id=?', (time.time(), target))
            row = dict(await (await db.execute(f'SELECT * FROM {table} WHERE id=?', (msg_id,))).fetchone())
            await db.commit()
        row['attachments'] = attachments
        await manager.broadcast({'type': f'{event_prefix}_{event}', 'data': row})
        return row

    try:
        async with get_db() as db:
            await db.execute(f'INSERT INTO {table}(id,{field},{actor_field},created_at,content,attachments)'
                             ' VALUES (?,?,?,?,?,?)', (msg_id, target, sender or 'assistant', now, '', PENDING_JSON))
            await db.commit()
        # Only the finished message should trigger incoming-message notifications and mirrors.
        await manager.broadcast({'type': f'{event_prefix}_updated', 'data': message})
        prepared = []
        options = {'is_selfie': is_selfie}
        if sender:
            options.update(source_identity=sender, on_prepared=prepared.append)
        if user_references:
            options['user_references'] = user_references
        filename, error = await image_result(generate_chat_image(prompt, **options))
        snapshot = prepared[-1] if prepared and not filename else None
        attachments = [generated_image_attachment(filename)] if filename else []
        if snapshot is not None:
            attachments = [retry.marker()]
        return await finish(error, attachments, snapshot)
    except asyncio.CancelledError:
        # Deliver the terminal update outside the stopped turn's WS event filter.
        await asyncio.create_task(finish('画图已取消', [], event='updated'), context=contextvars.Context())
        raise
