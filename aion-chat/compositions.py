"""Saved Strudel scores and the small chat cards that accompany them."""

import hashlib
import json
import math
import re
import time

import aiosqlite

from database import get_db
from model_json import extract_json_object
from sync_events import append_sync_event, broadcast_synced
from ws import manager


COMPOSE_CMD_PATTERN = re.compile(r'\[COMPOSE\]([\s\S]*?)(?:\[/COMPOSE\]|$)', re.I)

COMPOSE_PROMPT = (
    '你可以用精简 JSON 写器乐小曲（由前端 Web Audio 柔音钢琴/弦乐/钢片琴/低音合成引擎演奏）。'
    '用户点曲或合适情境时输出 [COMPOSE]JSON[/COMPOSE]，块外只写简短介绍。'
    'JSON 格式：{"format":"nocturne-v1","title":"曲名","subtitle":"副标题","key":"Db","bpm":74,"meter":"4/4",'
    '"timbre":"ensemble","sections":[{"name":"段名","texture":"arpeggio","layers":["piano","pad"],'
    '"dynamics":0.85,"bars":[{"c":"Dbmaj9","m":[[0,"Ab4",1.5],[1.5,"Bb4",0.5],[2,"Db5",2]]}]}]}。'
    '字段说明：meter 支持 4/4|3/4|6/8；bpm 30-240；timbre 支持 ensemble|piano|musicbox；'
    'texture 支持 arpeggio|waltz|alberti|chords|minimal|coda-roll；layers 可选 piano/pad/bass/celesta；'
    '每小节 c 为和弦名（如 Fmaj7/C、Bbm9）或半小节切换数组 ["Ebm9","Ab13sus4"]，'
    'm 为主旋律 [[拍点(0起),音名,时值拍,可选力度0.2-0.9]]，可选 spark 钢片琴点缀、rit 渐慢倍率、pedal 低音持续。'
    '系统会自动展开伴奏织体、声部导音、混响与动态谱面，无需手写伴奏音符。'
)

_VALID_METERS = {'4/4', '3/4', '6/8'}
_VALID_TIMBRES = {'ensemble', 'piano', 'musicbox'}
_MAX_NOCTURNE_JSON_CHARS = 12_000


async def ensure_schema(db):
    await db.execute('''CREATE TABLE IF NOT EXISTS compositions (
        id TEXT PRIMARY KEY, title TEXT NOT NULL, code TEXT NOT NULL,
        bpm REAL NOT NULL, cycles INTEGER NOT NULL, actor TEXT NOT NULL,
        actor_name TEXT NOT NULL, source_type TEXT NOT NULL, source_id TEXT NOT NULL,
        source_msg_id TEXT NOT NULL, favorite INTEGER NOT NULL DEFAULT 0,
        created_at REAL NOT NULL, updated_at REAL NOT NULL
    )''')


def _parse_nocturne_dict(data):
    if not isinstance(data, dict):
        return None
    candidate = data
    if isinstance(data.get('code'), str) and data['code'].strip().startswith('{'):
        inner = extract_json_object(data['code'])
        if isinstance(inner, dict):
            candidate = inner
    fmt = candidate.get('format')
    has_sections = isinstance(candidate.get('sections'), list) and len(candidate['sections']) > 0
    has_bars = isinstance(candidate.get('bars'), list) and len(candidate['bars']) > 0
    if fmt not in ('nocturne-v1', 'score-v1') and not has_sections and not has_bars:
        return None
    sections = candidate.get('sections')
    if not has_sections and has_bars:
        sections = [{'name': '主题', 'bars': candidate['bars']}]
    if not isinstance(sections, list) or not 1 <= len(sections) <= 16:
        return None
    try:
        bpm = float(candidate.get('bpm', data.get('bpm', 76)))
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(bpm) or not 30 <= bpm <= 240:
        return None
    meter = str(candidate.get('meter', '4/4')).strip()
    if meter not in _VALID_METERS:
        return None
    timbre = str(candidate.get('timbre', 'ensemble')).strip()
    if timbre not in _VALID_TIMBRES:
        return None
    total_bars = 0
    normalized_sections = []
    for idx, sec in enumerate(sections):
        if not isinstance(sec, dict):
            return None
        bars = sec.get('bars')
        if not isinstance(bars, list) or not bars:
            return None
        for bar in bars:
            if isinstance(bar, str):
                if not bar.strip():
                    return None
            elif isinstance(bar, dict):
                chord = bar.get('c') if bar.get('c') is not None else bar.get('chord')
                melody = bar.get('m') if bar.get('m') is not None else bar.get('melody')
                spark = bar.get('spark') if bar.get('spark') is not None else bar.get('celesta')
                has_chord = (isinstance(chord, str) and bool(chord.strip())) or (
                    isinstance(chord, list) and len(chord) > 0
                )
                if not has_chord and not (isinstance(melody, list) and melody) and not (isinstance(spark, list) and spark):
                    return None
            else:
                return None
            total_bars += 1
            if total_bars > 128:
                return None
        sec_copy = dict(sec)
        sec_copy['name'] = str(sec.get('name') or f'段落 {idx + 1}').strip()[:40] or f'段落 {idx + 1}'
        normalized_sections.append(sec_copy)

    title = str(candidate.get('title') or data.get('title') or '写给你的小曲').strip()[:100] or '写给你的小曲'
    subtitle = str(candidate.get('subtitle') or '').strip()[:80]
    key = str(candidate.get('key') or '').strip()[:16]
    normalized = {
        'format': 'nocturne-v1',
        'title': title,
        'bpm': round(bpm, 1),
        'meter': meter,
        'timbre': timbre,
        'sections': normalized_sections,
    }
    if subtitle:
        normalized['subtitle'] = subtitle
    if key:
        normalized['key'] = key
    if candidate.get('style'):
        normalized['style'] = str(candidate['style']).strip()[:24]
    if candidate.get('tail') is not None:
        try:
            tail = float(candidate['tail'])
            if math.isfinite(tail):
                normalized['tail'] = max(1.0, min(6.0, tail))
        except (TypeError, ValueError):
            pass
    canonical = json.dumps(normalized, ensure_ascii=False, separators=(',', ':'))
    if len(canonical) > _MAX_NOCTURNE_JSON_CHARS:
        return None
    return {
        'format': 'nocturne-v1',
        'title': title,
        'subtitle': subtitle,
        'key': key,
        'timbre': timbre,
        'code': canonical,
        'bpm': normalized['bpm'],
        'cycles': total_bars,
    }


def _payload(raw):
    data = raw if isinstance(raw, dict) else extract_json_object(raw)
    if not data:
        return None
    nocturne = _parse_nocturne_dict(data)
    if nocturne:
        return nocturne
    if not isinstance(data.get('code'), str) or not data['code'].strip():
        return None
    code = data['code'].strip()
    if len(code) > 6000:
        return None
    try:
        bpm = data.get('bpm')
        if bpm is None:
            match = re.search(r'setcpm\(\s*([\d.]+)\s*(?:/\s*([\d.]+))?\s*\)', code, re.I)
            bpm = float(match[1]) * 4 / float(match[2] or 1) if match else 80
        bpm = float(bpm)
        cycles = int(data.get('cycles', 8))
    except (TypeError, ValueError, OverflowError, ZeroDivisionError):
        return None
    if not math.isfinite(bpm) or not 1 <= bpm <= 400 or not 1 <= cycles <= 256:
        return None
    return {'format': 'strudel',
            'title': str(data.get('title') or '写给你的小曲').strip()[:100],
            'code': code, 'bpm': bpm, 'cycles': cycles}


def _piece(row):
    piece = dict(row)
    piece['favorite'] = bool(piece['favorite'])
    code = piece.get('code') or ''
    if code.lstrip().startswith('{'):
        try:
            parsed = json.loads(code)
        except Exception:
            parsed = None
        if isinstance(parsed, dict) and (
            parsed.get('format') in ('nocturne-v1', 'score-v1')
            or isinstance(parsed.get('sections'), list)
            or isinstance(parsed.get('bars'), list)
        ):
            piece['format'] = 'nocturne-v1'
            if parsed.get('subtitle'):
                piece['subtitle'] = parsed['subtitle']
            if parsed.get('key'):
                piece['key'] = parsed['key']
            if parsed.get('timbre'):
                piece['timbre'] = parsed['timbre']
            return piece
    piece['format'] = 'strudel'
    return piece


async def save_composition(raw_or_dict, *, actor='aion', actor_name=None, source_type='manual', source_id='music-box'):
    from chatroom import get_chatroom_names

    payload = _payload(raw_or_dict)
    if not payload:
        raise ValueError('乐谱格式无效，请检查 JSON 里的 bpm、sections 和 bars。')
    role = actor if actor in ('aion', 'connor', 'user') else 'aion'
    if not actor_name:
        names = dict(zip(('user', 'aion', 'connor'), get_chatroom_names()))
        actor_name = names.get(role, role)
    digest = hashlib.sha256(f'{source_type}:{role}:{payload["title"]}:{payload["code"]}'.encode()).hexdigest()[:24]
    piece_id = 'composition_' + digest
    now = time.time()
    async with get_db() as db:
        await ensure_schema(db)
        await db.execute('''
            INSERT INTO compositions (id,title,code,bpm,cycles,actor,actor_name,source_type,source_id,source_msg_id,created_at,updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET title=excluded.title,code=excluded.code,bpm=excluded.bpm,
                cycles=excluded.cycles,actor=excluded.actor,actor_name=excluded.actor_name,updated_at=excluded.updated_at
        ''', (piece_id, payload['title'], payload['code'], payload['bpm'], payload['cycles'], role,
              actor_name, source_type, source_id, piece_id, now, now))
        await db.commit()
        db.row_factory = aiosqlite.Row
        row = await (await db.execute('SELECT * FROM compositions WHERE id=?', (piece_id,))).fetchone()
        return _piece(row)


async def delete_composition(piece_id):
    async with get_db() as db:
        await ensure_schema(db)
        cursor = await db.execute('DELETE FROM compositions WHERE id=?', (piece_id,))
        await db.commit()
        return bool(cursor.rowcount)


async def list_compositions():
    async with get_db() as db:
        await ensure_schema(db)
        db.row_factory = aiosqlite.Row
        cursor = await db.execute('SELECT * FROM compositions ORDER BY created_at DESC')
        return [_piece(row) for row in await cursor.fetchall()]


async def get_composition(piece_id):
    async with get_db() as db:
        await ensure_schema(db)
        db.row_factory = aiosqlite.Row
        row = await (await db.execute('SELECT * FROM compositions WHERE id=?', (piece_id,))).fetchone()
        return _piece(row) if row else None


async def set_favorite(piece_id, favorite):
    async with get_db() as db:
        await ensure_schema(db)
        cursor = await db.execute('UPDATE compositions SET favorite=?,updated_at=? WHERE id=?',
                                  (int(favorite), time.time(), piece_id))
        await db.commit()
        return bool(cursor.rowcount)


async def process_compositions(text, *, source_type, source_id, sender, source_msg_id, on_saved=None):
    from chatroom import get_chatroom_names

    raw = text or ''
    matches = list(COMPOSE_CMD_PATTERN.finditer(raw))
    cleaned = COMPOSE_CMD_PATTERN.sub('', raw).strip()
    if not matches or sender not in ('aion', 'connor'):
        return cleaned
    # The capability switch controls prompt injection only. Old scores and
    # commands already in flight keep working when it is turned off.
    payload = None
    for match in matches:
        if match[0].upper().endswith('[/COMPOSE]'):
            payload = _payload(match[1])
        if payload:
            break
    if not payload:
        return cleaned
    names = dict(zip(('user', 'aion', 'connor'), get_chatroom_names()))
    identity = hashlib.sha256(f'{source_type}:{source_id}:{source_msg_id}'.encode()).hexdigest()[:24]
    piece_id = 'composition_' + identity
    message_id = 'composition_card_' + identity
    private = source_type == 'private'
    table, key, role = ('messages', 'conv_id', 'role') if private else ('chatroom_messages', 'room_id', 'sender')
    parent = 'conversations' if private else 'chatroom_rooms'
    now = time.time()
    attachment = {'type': 'composition', 'id': piece_id, 'actor': sender, 'actor_name': names[sender],
                  'title': payload['title'], 'bpm': payload['bpm'], 'cycles': payload['cycles'],
                  'format': payload.get('format', 'strudel'), 'created_at': now}
    for extra in ('subtitle', 'key', 'timbre'):
        if payload.get(extra):
            attachment[extra] = payload[extra]
    message = {
        'id': message_id, key: source_id, role: 'system',
        'content': f'{names[sender]}写了一首《{payload["title"]}》。', 'created_at': now,
        'attachments': [attachment, {'type': 'system_model_context'},
                        {'type': 'system_notice_order', 'after_msg_id': source_msg_id}],
    }
    async with get_db() as db:
        await ensure_schema(db)
        if not await (await db.execute(f'SELECT id FROM {parent} WHERE id=?', (source_id,))).fetchone():
            return cleaned
        existed = await (await db.execute(f'SELECT created_at FROM {table} WHERE id=?', (message_id,))).fetchone()
        cursor = await db.execute('''
            INSERT INTO compositions (id,title,code,bpm,cycles,actor,actor_name,source_type,source_id,source_msg_id,created_at,updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET title=excluded.title,code=excluded.code,bpm=excluded.bpm,
                cycles=excluded.cycles,updated_at=excluded.updated_at
            WHERE compositions.code!=excluded.code OR compositions.title!=excluded.title
                OR compositions.bpm!=excluded.bpm OR compositions.cycles!=excluded.cycles
        ''', (piece_id, payload['title'], payload['code'], payload['bpm'], payload['cycles'], sender,
              names[sender], source_type, source_id, source_msg_id, now, now))
        if not cursor.rowcount:
            await db.commit()
            return cleaned
        if existed:
            message['created_at'] = existed[0]
        await db.execute(f'''
            INSERT INTO {table} (id,{key},{role},content,created_at,attachments) VALUES (?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET content=excluded.content,attachments=excluded.attachments
        ''', (message_id, source_id, 'system', message['content'], message['created_at'],
              json.dumps(message['attachments'], ensure_ascii=False)))
        await db.execute(f'UPDATE {parent} SET updated_at=? WHERE id=?', (now, source_id))
        event_type = ('msg_updated' if existed else 'msg_created') if private else (
            'chatroom_msg_updated' if existed else 'chatroom_msg_created')
        event = {'type': event_type, 'data': message}
        seq = await append_sync_event(db, event)
        await db.commit()
    await broadcast_synced(manager, event, seq)
    if on_saved:
        await on_saved(message)
    return cleaned
