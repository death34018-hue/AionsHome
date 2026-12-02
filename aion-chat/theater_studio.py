"""Small, persisted novel workspace and opt-in streaming speech for the theater."""
import asyncio
import json
import re
import time
import uuid
from contextvars import ContextVar
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field, ValidationError

from config import THEATER_TTS_CACHE_DIR, UPLOADS_DIR
from database import get_db
from ai_providers import stream_ai, CLI_STATUS_PREFIX
from stream_safety import consume_safe_stream, StreamActivity, THEATER_STREAM_POLICY
from tts import _request_tts_audio, _find_cut_position_for_text, _strip_tags

router = APIRouter(prefix="/studio")
_locks = {}
_writing = {}
_speech = {}
_pictures = {}
_finishing = set()
_live = {}
_progress = {}
# Lets the chapter writer observe raw provider chunks of its own request only.
_upstream = ContextVar('theater_studio_upstream', default=None)


def uid(prefix):
    return prefix + uuid.uuid4().hex


def lock(key):
    return _locks.setdefault(key, asyncio.Lock())


async def setup(db):
    await db.execute("CREATE TABLE IF NOT EXISTS theater_studio (id TEXT PRIMARY KEY, kind TEXT NOT NULL, conv_id TEXT NOT NULL, data TEXT NOT NULL)")
    await db.execute("CREATE INDEX IF NOT EXISTS theater_studio_conv ON theater_studio(conv_id, kind)")


async def load(key):
    async with get_db() as db:
        await setup(db)
        cur = await db.execute("SELECT data FROM theater_studio WHERE id=?", (key,))
        row = await cur.fetchone()
    return json.loads(row[0]) if row else None


async def save(doc):
    async with get_db() as db:
        await setup(db)
        await db.execute("INSERT INTO theater_studio VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
                         (doc['id'], doc['kind'], doc.get('conv_id', ''), json.dumps(doc, ensure_ascii=False)))
        await db.commit()
    return doc


async def change(key, **fields):
    async with lock(key):
        doc = await load(key)
        if not doc:
            raise HTTPException(404, '内容不存在')
        doc.update(fields)
        await save(doc)
        return doc


async def rows(conv_id=None, kind=None):
    async with get_db() as db:
        await setup(db)
        cur = await db.execute("SELECT data FROM theater_studio WHERE (? IS NULL OR conv_id=?) AND (? IS NULL OR kind=?)", (conv_id, conv_id, kind, kind))
        return [json.loads(r[0]) for r in await cur.fetchall()]


async def conversation(cid):
    async with get_db() as db:
        cur = await db.execute("SELECT title,model,persona_id FROM theater_conversations WHERE id=?", (cid,))
        row = await cur.fetchone()
    if not row:
        raise HTTPException(404, '故事不存在')
    return row


class BookPatch(BaseModel):
    mode: str = 'dialogue'
    premise: str = ''
    outline: str = ''
    style: str = '温柔细腻，有画面感的小说插画'
    target_chars: int = Field(6500, ge=1000, le=16000)
    min_chars: int | None = Field(None, ge=1000, le=30000)
    max_chars: int | None = Field(None, ge=1000, le=30000)
    anchors: list[str] = Field(default_factory=list)
    illustrations: bool = True
    auxiliary_model: str = ''
    consensus: str | None = None


def chapter_limits(book, chapter=None):
    legacy = book.get('target_chars', 6500)
    chapter = chapter or {}
    return chapter.get('min_chars') or book.get('min_chars') or legacy, chapter.get('max_chars') or book.get('max_chars') or legacy


def prose_length(text):
    return sum(not ch.isspace() for ch in text)


def chapter_constraints(book, existing='', chapter=None):
    lower, upper = chapter_limits(book, chapter)
    used = prose_length(existing)
    prompt = (f'本章完整正文须在{lower}至{upper}字之间（含标点，不计空白），按本章内容选择长短，不必写满上限。'
              f'在预算内展开场景和对话，不得为凑字数重复或挪用后续章节剧情。'
              f'接近上限前主动收束，在本章计划的结束节点停笔。\n'
              f'本次只执行当前章节计划，写完本章结束节点即停笔；'
              f'计划中提及的后章边界只用于限定本章范围，不得继续展开后续章节。\n')
    if existing:
        prompt += (f'本章已有{used}字，本次新增预算为{max(0, lower-used)}至{max(0, upper-used)}字，'
                   f'这是整章合计范围，不是再写一章。从已有正文末尾继续，不重复前文。\n')
    return prompt


@router.get('/books')
async def list_books():
    return await rows(kind='book')


@router.get('/books/{cid}')
async def get_book(cid: str, chapter: str = ''):
    await conversation(cid)
    book = await load(cid)
    if not book:
        book = await save(dict(id=cid, kind='book', conv_id=cid, **BookPatch().model_dump()))
    from theater_planning import state, persona_for, discussion
    book, chapters = await state(cid)
    from theater_reading import get_link
    reading_link = await get_link(cid)
    book = dict(book, reading_book_id=reading_link['book_id'] if reading_link else None)
    person = await persona_for(cid)
    book = dict(book, writer_name=person.get('name', '') if person else '', writer_ready=bool(person and person.get('persona', '').strip()))
    for i, c in enumerate(chapters):
        if c.get('needs_review'):
            c = await change(c['id'], needs_review=False)
            chapters[i] = c
        if c.get('status') == 'writing' and c['id'] not in _writing:
            c = await change(c['id'], status='interrupted', error='写作已中断，可续写本章')
            chapters[i] = c
        c['writing'] = c['id'] in _writing
        # Always present so a finished chapter clears the client's last value.
        c['progress'] = write_progress(c['id']) if c['writing'] else None
        c['processing'] = c['id'] in _finishing or c['id'] in _pictures
        c['word_count'] = prose_length(c.get('content', ''))
        if chapter and c['id'] != chapter:
            chapters[i] = {k: v for k, v in c.items() if k not in ('content', 'summary', 'images', 'versions')}
    draft = await load('outline_draft_'+cid)
    return {'book': book, 'chapters': chapters, 'discussion': await discussion(cid),
            'outline_draft': draft if draft and not draft.get('confirmed_conversation') else None,
            'progress': await reading_progress(cid)}


@router.put('/books/{cid}')
async def put_book(cid: str, body: BookPatch):
    await conversation(cid)
    if body.mode not in ('dialogue', 'novel'):
        raise HTTPException(400, '未知模式')
    async with lock('planning_'+cid):
        old = await load(cid) or dict(id=cid, kind='book', conv_id=cid)
        fields = body.model_dump(exclude_none=True)
        lower, upper = chapter_limits({**old, **fields})
        if lower > upper:
            raise HTTPException(422, '字数下限不能大于上限')
        changed = any(k in fields and fields[k] != old.get(k, '') for k in ('premise', 'outline', 'consensus'))
        if changed:
            from theater_planning import idle
            await idle(cid)
        old.update(fields)
        if changed and old.get('outline'):
            old['phase'] = 'review'
        return await save(old)


class BookPlace(BaseModel):
    chapter: str | None = Field(None, max_length=80)
    view: Literal['reader', 'discussion'] | None = None
    t: float


class ReadPlace(BaseModel):
    offset: int = Field(ge=0)
    frac: float = Field(0, ge=0, le=1)
    t: float


class ListenPlace(BaseModel):
    seq: int = Field(ge=0)
    at: float = Field(0, ge=0)
    t: float


class ProgressPatch(BaseModel):
    book: BookPlace | None = None
    positions: dict[str, ReadPlace] = Field(default_factory=dict, max_length=50)
    listen: dict[str, ListenPlace] = Field(default_factory=dict, max_length=50)


PLACE_LIMIT = 200


def _newer(old, new):
    return new if not old or not isinstance(old.get('t'), (int, float)) or new['t'] >= old['t'] else old


async def reading_progress(cid):
    doc = await load('progress_'+cid) or {}
    book = doc.get('book')
    return {
        'book': book if isinstance(book, dict) and isinstance(book.get('t'), (int, float)) else None,
        'positions': doc.get('positions') or {},
        'listen': doc.get('listen') or {},
    }


@router.put('/books/{cid}/progress')
async def put_progress(cid: str, body: ProgressPatch):
    """Reading and listening places are shared by every address of the home server."""
    await conversation(cid)
    patch = body.model_dump(exclude_none=True)
    key = 'progress_'+cid
    async with lock(key):
        doc = await load(key) or dict(id=key, kind='progress', conv_id=cid)
        if 'book' in patch:
            doc['book'] = _newer(doc.get('book'), patch['book'])
        for field in ('positions', 'listen'):
            places = doc.get(field) or {}
            for name, value in patch[field].items():
                places[name] = _newer(places.get(name), value)
            doc[field] = dict(sorted(places.items(), key=lambda kv: kv[1]['t'])[-PLACE_LIMIT:])
        await save(doc)
    if 'book' in patch:
        async with lock('progress_last'):
            last = await load('progress_last')
            if _newer(last, patch['book']) is patch['book']:
                await save(dict(id='progress_last', kind='progress_last', conv_id='', conv=cid, t=patch['book']['t']))
    return {'ok': True}


@router.get('/progress/last')
async def last_progress():
    last = await load('progress_last')
    return {'conv_id': last['conv'] if last else None}



class CopyOutlineRequest(BaseModel):
    title: str = Field(default='', max_length=200)
    model: str = ''


@router.post('/books/{cid}/copy-outline')
async def copy_outline(cid: str, body: CopyOutlineRequest):
    async with lock('planning_'+cid):
        await conversation(cid)
        source = await load(cid)
        chapters = sorted(await rows(cid, 'chapter'), key=lambda c: c['number'])
        if not source or source.get('mode') != 'novel' or not source.get('outline', '').strip() or not chapters:
            raise HTTPException(409, '请先生成全书大纲和章节计划，再复制')
        return await create_outline_copy(cid, source, chapters, body)


async def create_outline_copy(cid, source, chapters, body, confirmation=None):
    """Caller holds the planning lock; confirmation and copy commit together."""
    original_conv = await conversation(cid)
    new_id, now = uid('tc_'), time.time()
    conv = dict(id=new_id, title=body.title.strip() or original_conv[0]+'（大纲副本）',
                    model=body.model.strip() or original_conv[1], persona_id=original_conv[2],
                    created_at=now, updated_at=now)
    book = dict(id=new_id, kind='book', conv_id=new_id,
                    **BookPatch(**source).model_dump(exclude_none=True), phase='writing', outline_versions=[])
    copies = []
    for number, c in enumerate(chapters, 1):
        copies.append(dict(id=uid('nc_'), kind='chapter', conv_id=new_id, number=number,
                               title=c['title'], plan=c['plan'],
                               **{k: c[k] for k in ('min_chars', 'max_chars') if c.get(k) is not None},
                               content='', summary='', status='planned', revision=1, images=[], versions=[], audio=None))
    # Create the sidebar entry and all empty chapters together, without copying prose or history.
    async with get_db() as db:
        await setup(db)
        await db.execute(
                'INSERT INTO theater_conversations (id,title,model,persona_id,created_at,updated_at) VALUES (?,?,?,?,?,?)',
                (new_id,conv['title'],conv['model'],conv['persona_id'],now,now))
        for doc in [book, *copies]:
            await db.execute('INSERT INTO theater_studio VALUES (?,?,?,?)',
                                 (doc['id'],doc['kind'],new_id,json.dumps(doc,ensure_ascii=False)))
        if confirmation:
            confirmation = dict(confirmation, confirmed_conversation=conv)
            await db.execute('UPDATE theater_studio SET data=? WHERE id=?',
                             (json.dumps(confirmation,ensure_ascii=False),confirmation['id']))
        await db.commit()
    from ws import manager
    await manager.broadcast({'type':'theater_conv_created','data':conv})
    return conv


class Anchor(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    aliases: str = ''
    appearance: str = ''
    image: str = ''
    identity: Literal['', 'user', 'aion', 'connor'] | None = None


def reference_path(url):
    from image_anchors import reference_path as shared_reference_path
    try:
        return shared_reference_path(url, UPLOADS_DIR)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get('/anchors')
async def get_anchors():
    from image_anchors import load_anchors
    return await load_anchors(db_factory=get_db)


@router.get('/anchor-identities')
async def get_anchor_identities():
    from image_anchors import identity_names
    return identity_names()


@router.put('/anchors/{aid}')
async def put_anchor(aid: str, body: Anchor):
    return await _save_anchor(aid, body)


@router.put('/anchors/{aid}/photo')
async def put_anchor_photo(aid: str, fields: str = Form(...), file: UploadFile = File(...)):
    try:
        body = Anchor.model_validate_json(fields)
    except ValidationError as exc:
        raise HTTPException(422, '请检查人物名字和身份') from exc
    data = await file.read(100 * 1024 * 1024 + 1)
    if len(data) > 100 * 1024 * 1024:
        raise HTTPException(413, '锚点照片最大 100 MB')
    return await _save_anchor(aid, body, data)


async def _save_anchor(aid, body, photo=None):
    from image_anchors import store_anchor_image
    if not re.fullmatch(r'[\w-]{1,80}', aid):
        raise HTTPException(400, '无效角色编号')
    key = 'anchor_' + aid
    async with lock(key):
        existing = await load(key) or {}
        values = body.model_dump(exclude_none=True)
        if body.identity is None:
            values['identity'] = existing.get('identity', '')
        if photo is None and body.image:
            path = reference_path(body.image)
            if body.image.startswith('/uploads/'):
                photo = path.read_bytes()
        if photo is not None:
            try:
                values['image'] = store_anchor_image(body.name, photo)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
        return await save(dict(id=key, kind='anchor', conv_id='', **values))


class ModelRequestError(RuntimeError):
    def __init__(self, label, response):
        super().__init__('模型接口返回错误：'+label)
        self.response = response


def _provider_error_detail(raw):
    text = str(raw or '').strip()
    prefix = ''
    if text.startswith('HTTP '):
        prefix, _, text = text.partition(':')
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            detail = parsed.get('error') or parsed.get('message') or parsed.get('detail')
            if isinstance(detail, dict):
                detail = detail.get('message') or detail.get('detail') or detail.get('code')
            if detail:
                text = str(detail)
    except (ValueError, TypeError):
        pass
    return (prefix + ('：' if prefix and text else '') + ' '.join(text.split()))[:400]


async def generate_text(cid, prompt, on_chunk=None, *, max_tokens=None, messages=None, auxiliary=False):
    conv = await conversation(cid)
    book = await load(cid) if auxiliary else None
    model = (book or {}).get('auxiliary_model', '').strip() or conv[1]
    from routes.theater import _load_personas, _load_prompt_modules, compose_persona_text
    person = next((p for p in _load_personas() if p['id'] == conv[2]), None)
    persona = compose_persona_text(person, _load_prompt_modules())
    history = [{'role': 'user', 'content': (f'你以以下人设陪用户讨论和创作，保留自己的性格、情感与说话方式。故事角色的身份和关系遵守平行宇宙设定，不把现实关系强加给初识剧情。\n{persona}\n\n' if persona else '') + prompt}]
    if messages is not None:
        history[0]['role'] = 'system'
        history.extend({'role': m['role'], 'content': m['content']} for m in messages)
    provider_error = None
    provider_meta = {}
    heard = _upstream.get()
    async def source():
        nonlocal provider_error
        async for chunk in stream_ai(history, model, meta=provider_meta, max_tokens=max_tokens if max_tokens is not None else (24000 if on_chunk else 6000), include_device_context=False, request_timeout=300, include_thoughts=True):
            if heard:
                heard(chunk)
            if provider_meta.get('provider_error'):
                provider_error = ModelRequestError(_provider_error_detail(provider_meta['provider_error']), str(chunk))
                raise provider_error
            marker = re.match(r'\s*(\[(?:(?:硅基流动|Gemini(?:CLI)?|CodexCLI|AntigravityCLI|自定义中转站)?错误)[^\]]*\])', chunk)
            if marker:
                provider_error = ModelRequestError(_provider_error_detail(chunk), chunk)
                raise provider_error
            if not chunk.startswith(CLI_STATUS_PREFIX):
                yield chunk
    parts = []
    async def commit(chunk):
        parts.append(chunk)
        if on_chunk:
            await on_chunk(chunk)
    result = await consume_safe_stream(source(), THEATER_STREAM_POLICY, commit)
    if provider_error:
        raise provider_error
    if provider_meta.get('provider_timeout'):
        raise RuntimeError('本次等待 5 分钟仍未收到回复' if not parts else '模型连接等待超过 5 分钟，已停止生成')
    if result.stop_reason:
        if result.stop_reason == 'transport' and result.diagnostic_error:
            raise RuntimeError('模型连接中断：' + _provider_error_detail(result.diagnostic_error))
        raise RuntimeError(result.notice or '生成中断')
    return ''.join(parts)


def parse_json(text):
    start, end = text.find('{'), text.rfind('}')
    return json.loads(text[start:end+1])


async def cast_text(book):
    cast = [a for a in await get_anchors() if a['id'] in book.get('anchors', [])]
    return cast, '\n'.join(f"{a['name']}（别名：{a['aliases']}）：{a['appearance']}" for a in cast)


@router.post('/books/{cid}/outline')
async def make_outline(cid: str):
    from theater_planning import make_outline as plan
    return await plan(cid)


class ChapterPatch(BaseModel):
    min_chars: int | None = Field(None, ge=1000, le=100000)
    max_chars: int | None = Field(None, ge=1000, le=100000)
    title: str | None = None
    plan: str | None = None
    content: str | None = None


async def stop_audio(key):
    task = _speech.pop(key, None)
    if task:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@router.patch('/chapters/{key}')
async def edit_chapter(key: str, body: ChapterPatch):
    initial = await load(key)
    if not initial or initial['kind'] != 'chapter':
        raise HTTPException(404, '章节不存在')
    async with lock('planning_'+initial['conv_id']), lock('operation_'+key):
        if key in _writing:
            raise HTTPException(409, '请先停止写作，再编辑正文或计划')
        c = await load(key)
        if not c or c['kind'] != 'chapter':
            raise HTTPException(404, '章节不存在')
        fields = body.model_dump(exclude_none=True)
        book = await load(c['conv_id'])
        lower, upper = chapter_limits(book, {**c, **fields})
        if lower > upper:
            raise HTTPException(422, '本章字数下限不能大于上限')
        if any(k in fields and fields[k] != c.get(k) for k in ('title', 'plan')):
            from theater_planning import idle
            await idle(c['conv_id'])
            await change(c['conv_id'], phase='review')
        if body.content is not None and body.content != c['content']:
            await stop_audio(key)
            _live.pop(key, None)
            # Editing a partial draft must not silently mark the chapter finished.
            fields.update(revision=c['revision']+1, summary='', images=[], image_error='', audio=None,
                          status='draft' if c['status'] == 'ready' else 'interrupted', error='',
                          versions=(c.get('versions', [])+[snapshot(c)])[-3:])
        return await change(key, **fields)


def snapshot(c):
    return {k: c.get(k) for k in ('content', 'summary', 'images', 'image_plan_revision', 'audio', 'revision', 'status')}


@router.post('/chapters/{key}/restore')
async def restore_chapter(key: str):
    async with lock('operation_'+key):
        if key in _writing:
            raise HTTPException(409, '请先停止写作')
        c = await load(key)
        if not c or not c.get('versions'):
            raise HTTPException(400, '没有上一版')
        await stop_audio(key)
        _live.pop(key, None)
        old = c['versions'][-1]
        # New revision prevents late illustration/audio jobs from attaching.
        if old.get('image_plan_revision') == old.get('revision'):
            old['image_plan_revision'] = c['revision']+1
        old.update(revision=c['revision']+1, audio=None, versions=c['versions'][:-1]+[snapshot(c)])
        return await change(key, **old)


class WriteRequest(BaseModel):
    instruction: str = ''
    rewrite: bool = False


class ChapterSummary(BaseModel):
    revision: int
    summary: str


@router.put('/chapters/{key}/summary')
async def put_chapter_summary(key: str, body: ChapterSummary):
    summary = body.summary.strip()
    if not summary:
        raise HTTPException(422, '请填写本章摘要')
    async with lock('operation_'+key), lock(key):
        c = await load(key)
        if not c or c.get('kind') != 'chapter':
            raise HTTPException(404, '章节不存在')
        if c['revision'] != body.revision or key in _writing:
            raise HTTPException(409, '正文已变化，请重新打开本章摘要')
        if not c.get('content', '').strip():
            raise HTTPException(409, '本章还没有正文')
        c['summary'] = summary
        await save(c)
        return {'summary': summary}


ILLUSTRATION_GUIDANCE = (
    '选一个主光源，交代光从哪里来、是什么颜色、哪里留暗。'
    '用两三种主色呼应这幕情绪，选能突出动作或视线的景别和机位。'
)


def chapter_image_plan(content, scenes, cast):
    images = []
    positions = set()
    for scene in scenes:
        if not isinstance(scene, dict):
            continue
        quote, prompt = scene.get('quote'), scene.get('prompt')
        if not isinstance(quote, str) or not quote.strip() or not isinstance(prompt, str) or not prompt.strip():
            continue
        start = content.find(quote)
        after = start + len(quote)
        if start < 0 or after in positions or content.find(quote, start+1) >= 0:
            continue
        characters = scene.get('characters')
        images.append(dict(id=uid('pic_'), after=after, prompt=prompt.strip(),
                           characters=characters if isinstance(characters, list) else [], status='pending', url=''))
        positions.add(after)
        if len(images) == 4:
            break
    if not images:
        # An empty list or a paraphrased quote still gets a scene grounded in the prose.
        paragraph = max((p.strip() for p in content.splitlines()), key=len, default='')
        if not paragraph:
            raise ValueError('本章还没有正文可配图')
        excerpt = paragraph[:600]
        characters = [a['name'] for a in cast if any(name.strip() and name.strip() in excerpt
                      for name in [a['name'], *a.get('aliases', '').split(',')])]
        images.append(dict(id=uid('pic_'), after=content.index(paragraph)+len(paragraph),
                           prompt=f'为这段正文画一幅场景插画。{ILLUSTRATION_GUIDANCE}\n正文：{excerpt}',
                           characters=characters, status='pending', url=''))
    return images


async def summarize(c, *, include_images=False):
    # Backfilling for the next chapter shares the in-flight postprocessing result.
    async with lock('summary_'+c['id']):
        current = await load(c['id'])
        if not current or current['revision'] != c['revision']:
            return ''
        c = current
        book = await load(c['conv_id'])
        plan_images = include_images and book.get('illustrations') and not c.get('images')
        if c.get('summary') and not plan_images:
            return c['summary']
        prompt = '仅根据已写正文，记录已发生事件、人物当前关系/位置/知情范围、未解伏笔，600字以内。'
        if plan_images:
            cast, names = await cast_text(book)
            prompt += (f'同时按正文顺序选择1至4个不同场景配图。人物：{names}\n'
                       f'写每张图的 prompt 时，{ILLUSTRATION_GUIDANCE}\n'
                       '只返回JSON：{"summary":"剧情摘要","scenes":[{"quote":"正文中连续且唯一的一句原文",'
                       '"prompt":"场景、服饰、人物位置与动作，明确名字","characters":["人物名字"]}]}。')
        else:
            prompt += '只输出摘要。'
        text = await generate_text(c['conv_id'], prompt+'\n正文：'+c['content'], auxiliary=True)
        fields = {}
        if plan_images:
            result = parse_json(text)
            text = result.get('summary')
            scenes = result.get('scenes')
            images = chapter_image_plan(c['content'], scenes if isinstance(scenes, list) else [], cast)
            fields.update(images=images, image_plan_revision=c['revision'], image_error='')
        async with lock(c['id']):
            current = await load(c['id'])
            if not current or current['revision'] != c['revision']:
                return ''
            summary = current.get('summary') or (text.strip() if isinstance(text, str) else '')
            if not summary:
                raise ValueError('没有生成剧情摘要')
            current.update(summary=summary, **fields)
            await save(current)
        return summary


def new_progress():
    return dict(started=time.monotonic(), requested=None, first=None, last=None, chars=0, thinking=False)


def write_progress(key):
    """Seconds waited and upstream data seen for a chapter being written."""
    p = _progress.get(key)
    if not p:
        return None
    now = time.monotonic()
    since = lambda moment: None if moment is None else round(now-moment, 1)
    return dict(elapsed=since(p['started']), waited=since(p['requested']), idle=since(p['last']),
                first_after=None if p['first'] is None else round(p['first']-p['requested'], 1),
                chars=p['chars'], thinking=p['thinking'])


async def write_chapter(key, instruction):
    c = await load(key)
    text = c['content']
    last_save = 0
    progress = _progress.setdefault(key, new_progress())

    def heard(chunk):
        # Status lines can be produced locally before the provider answers.
        if chunk.startswith(CLI_STATUS_PREFIX):
            return
        progress['last'] = time.monotonic()
        if progress['first'] is None:
            progress['first'] = progress['last']
        if isinstance(chunk, StreamActivity):
            progress['thinking'] = True
        else:
            progress['chars'] += len(chunk)

    try:
        book = await load(c['conv_id'])
        all_chapters = sorted(await rows(c['conv_id'], 'chapter'), key=lambda p: p['number'])
        previous = [p for p in all_chapters if p['number'] < c['number']]
        memories = []
        for p in previous:
            memories.append(f"第{p['number']}章："+(p.get('summary') or await summarize(p)))
        _, cast = await cast_text(book)
        target = f"第{c['number']}章《{c['title']}》"
        prompt = f'本次只写{target}，不得跳章或改写成其他章节。只输出本章正文，不输出解释、配图提示或总结。\n'
        prompt += chapter_constraints(book, text, c)
        prompt += '本章计划若标明期望字数及场景预算，按其详略分配推进；字数范围以上面的当前设置为准，过时预算超出范围时按比例调整。略写场景不要扩成完整支线；核心变化与结束节点完成后收尾，不为填满上限重复动作、对白或情绪解释。\n'
        prompt += f"【背景参考，不代表剧情已经发生】\n已确认的故事共识：{book.get('consensus') or ''}\n人物：{cast}\n"
        prompt += f"【前章已发生剧情】\n{chr(10).join(memories) if previous else '无前章，尚无已发生剧情。这是故事的第一章。'}\n"
        prompt += f"【当前唯一写作任务】\n当前{target}计划（待执行，不是已写正文）：\n{c['plan']}\n用户本次指导：{instruction}\n"
        if text:
            prompt += f"本次续写{target}，从下面已有正文末尾继续，不重写开头，也不进入下一章。\n本章已有正文（从末尾继续，不重复，写至本章结束）：\n{text}"
        else:
            prompt += f"现在从头写{target}。本章尚无正文，从本章计划的第一个场景开始，依次展开至本章结束节点；不得把本章计划当作已经发生的剧情，再接着写下一章。\n"
        from routes.theater import _load_prompt_modules, compose_persona_text
        from theater_planning import persona_for
        person = await persona_for(c['conv_id'], required=True)
        await change(key, context_characters={
            '角色人设': len(compose_persona_text(person, _load_prompt_modules())), '故事共识': len(book.get('consensus') or ''),
            '人物外貌文字': len(cast), '全书大纲': 0,
            '前章剧情摘要': len(chr(10).join(memories)), '本章计划': len(c['plan']),
            '本次指导': len(instruction), '上一章结尾': 0,
            '本章已有正文': len(c['content']), '历史讨论原文': 0,
        })
        async def commit(chunk):
            nonlocal text, last_save
            text += chunk
            _live[key] = {'content': text, 'done': False, 'revision': c['revision'], 'conv_id': c['conv_id']}
            if time.monotonic()-last_save > .5:
                await change(key, content=text)
                last_save = time.monotonic()
        progress['requested'] = time.monotonic()
        listening = _upstream.set(heard)
        try:
            await generate_text(c['conv_id'], prompt, commit)
        finally:
            _upstream.reset(listening)
        if not text.strip():
            raise RuntimeError('未生成正文，请重试')
        # A clean transport end does not establish that the story chapter is complete.
        await change(key, content=text, status='draft', error='', needs_review=False)
    except asyncio.CancelledError:
        await change(key, content=text, status='interrupted', error='已停止写作，可续写')
    except Exception as e:
        await change(key, content=text, status='interrupted', error=str(e)[:500])
    finally:
        _live[key] = {'content': text, 'done': True, 'revision': c['revision'], 'conv_id': c['conv_id']}
        _finishing.add(key)
        _writing.pop(key, None)
        _progress.pop(key, None)
    try:
        current = await load(key)
        if current and current['status'] in ('draft', 'ready'):
            try:
                await summarize(current, include_images=True)
            except Exception:
                book = await load(c['conv_id'])
                if book and book.get('illustrations'):
                    await save_chapter_images(key, current['revision'], image_error='摘要与配图规划未完成，可重试')
                # Missing summaries are rebuilt before writing the next chapter.
            else:
                await illustrate(key)
    finally:
        _finishing.discard(key)


@router.post('/chapters/{key}/write')
async def start_writing(key: str, body: WriteRequest):
    initial = await load(key)
    if not initial or initial['kind'] != 'chapter':
        raise HTTPException(404, '章节不存在')
    async with lock('planning_'+initial['conv_id']), lock('operation_'+key):
        c = await load(key)
        if not c or c['kind'] != 'chapter':
            raise HTTPException(404, '章节不存在')
        from theater_planning import state, persona_for
        book, _ = await state(c['conv_id'])
        if book['phase'] != 'writing':
            raise HTTPException(409, '请先确认大纲，再开始写正文')
        await persona_for(c['conv_id'], required=True)
        if key in _writing or any(p['id'] in _writing for p in await rows(c['conv_id'], 'chapter')):
            raise HTTPException(409, '这本故事已有章节正在写')
        previous = [p for p in await rows(c['conv_id'], 'chapter') if p['number'] < c['number']]
        if any(p['status'] != 'ready' for p in previous):
            raise HTTPException(409, '请先完成前面的章节')
        if c.get('status') == 'ready' and c['content'] and not body.rewrite:
            raise HTTPException(409, '本章已确认完成；如需续写，请先选择「本章还没写完」')
        if not body.rewrite and prose_length(c['content']) >= chapter_limits(book, c)[1]:
            raise HTTPException(409, '本章已达到字数上限；请在菜单「章节计划」中调高本章上限后再续写')
        await stop_audio(key)
        updates = dict(status='writing', error='', image_error='')
        if body.instruction.strip():
            updates['plan'] = c['plan']+'\n本次创作指导：'+body.instruction.strip()
        if body.rewrite:
            updates.update(content='', summary='', images=[], audio=None, revision=c['revision']+1,
                           versions=(c.get('versions', [])+[snapshot(c)])[-3:])
        elif c['content']:
            updates.update(summary='', images=[], revision=c['revision']+1,
                           versions=(c.get('versions', [])+[snapshot(c)])[-3:])
        # Continuing a partial chapter also starts a fresh audio session on request.
        updates['audio'] = None
        c = await change(key, **updates)
        _live[key] = dict(content=c['content'], done=False, revision=c['revision'], conv_id=c['conv_id'])
        _progress[key] = new_progress()
        _writing[key] = asyncio.create_task(write_chapter(key, body.instruction))
        return c


@router.post('/chapters/{key}/stop')
async def stop_writing(key: str):
    task = _writing.get(key)
    if task:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        _writing.pop(key, None)
        _progress.pop(key, None)
        c = await load(key)
        if c and c['status'] == 'writing':
            await change(key, status='interrupted', error='已停止写作，可续写')
        finish_live(key)
    return {'ok': True}


@router.post('/chapters/{key}/confirm')
async def confirm_chapter(key: str):
    return await change(key, needs_review=False)


class ChapterCompletion(BaseModel):
    completed: bool


@router.post('/books/{cid}/reading')
async def add_to_reading(cid: str):
    from theater_reading import add_book
    return await add_book(cid)


@router.get('/books/{cid}/export')
async def export_novel(cid: str, format: Literal['docx', 'txt'] = 'docx', include_drafts: bool = False):
    from urllib.parse import quote
    from config import ALBUM_IMAGES_DIR
    from theater_export import build_export, filename, ExportError
    async with lock('planning_'+cid):
        title, _, _ = await conversation(cid)
        book = await load(cid)
        if not book or book.get('mode') != 'novel':
            raise HTTPException(409, '请在小说模式中导出')
        chapters = await rows(cid, 'chapter')
        if include_drafts and any(c['id'] in _writing for c in chapters):
            raise HTTPException(409, '请先停止正在进行的写作，再导出未完成正文')
    try:
        content = await asyncio.to_thread(build_export, title, chapters, format, include_drafts,
            {'/uploads/album/': ALBUM_IMAGES_DIR, '/uploads/': UPLOADS_DIR})
    except ExportError as exc:
        raise HTTPException(409, str(exc)) from exc
    media = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' if format == 'docx' else 'text/plain'
    return Response(content, media_type=media, headers={
        'Content-Disposition': f"attachment; filename*=UTF-8''{quote(filename(title, format))}",
        'Cache-Control': 'no-store',
    })


@router.get('/chapters/{key}/reading')
async def get_chapter_reading(key: str):
    from theater_reading import chapter_link
    return await chapter_link(key)


@router.post('/chapters/{key}/reading')
async def start_chapter_reading(key: str):
    from theater_reading import add_book, chapter_link
    chapter = await load(key)
    if not chapter or chapter.get('kind') != 'chapter':
        raise HTTPException(404, '章节不存在')
    await add_book(chapter['conv_id'], chapter_id=key)
    return await chapter_link(key)


@router.post('/chapters/{key}/completion')
async def set_chapter_completion(key: str, body: ChapterCompletion):
    initial = await load(key)
    if not initial or initial.get('kind') != 'chapter':
        raise HTTPException(404, '章节不存在')
    async with lock('planning_'+initial['conv_id']), lock('operation_'+key):
        if any(c['id'] in _writing for c in await rows(initial['conv_id'], 'chapter')):
            raise HTTPException(409, '请先停止正在进行的章节写作')
        c = await load(key)
        if not c or c.get('kind') != 'chapter':
            raise HTTPException(404, '章节不存在')
        if not c.get('content', '').strip():
            raise HTTPException(409, '本章还没有正文')
        from theater_reading import complete
        completed = await complete(key, body.completed)
        if body.completed and c['status'] != 'ready' and not completed.get('images') and not completed.get('image_error'):
            book = await load(c['conv_id'])
            if book.get('illustrations') and key not in _finishing and key not in _pictures:
                queue_illustrations(key, completed['revision'])
        return completed


async def illustrate(key, *, retry=False, revision=None, scene_id=None):
    # A rewritten chapter must wait for, rather than be skipped by, an old job.
    async with lock('pictures_'+key):
        await _illustrate(key, revision=revision, scene_id=scene_id)


async def save_chapter_images(key, revision, **fields):
    async with lock(key):
        current = await load(key)
        if not current or current['revision'] != revision:
            return False
        current.update(fields)
        await save(current)
        return True


def scene_prompt(scene, book, names):
    return scene.get('render_prompt') or f"统一画风：{book['style']}\n人物固定外貌：{names}\n{scene['prompt']}"


@router.get('/chapters/{key}/images/{scene_id}/prompt')
async def get_scene_prompt(key: str, scene_id: str):
    chapter = await load(key)
    scene = next((s for s in (chapter or {}).get('images', []) if s.get('id') == scene_id), None)
    if not scene:
        raise HTTPException(404, '配图不存在')
    book = await load(chapter['conv_id'])
    _, names = await cast_text(book)
    return {'prompt': scene_prompt(scene, book, names), 'revision': chapter['revision']}


async def _illustrate(key, *, revision=None, scene_id=None):
    _pictures[key] = True
    c = None
    try:
        c = await load(key)
        if (not c or c.get('status') not in ('draft', 'ready')
                or (revision is not None and c['revision'] != revision)):
            return
        book = await load(c['conv_id'])
        if not book or not book.get('illustrations'):
            return
        cast, names = await cast_text(book)
        scenes = c.get('images') or []
        if not scenes:
            await summarize(c, include_images=True)
            current = await load(key)
            if not current or current['revision'] != c['revision']:
                return
            scenes = current.get('images') or []
        targets = [s for s in scenes if s.get('status') != 'ready' and (scene_id is None or s['id'] == scene_id)]
        for s in targets:
            s.update(status='pending', error='')
        if not await save_chapter_images(key, c['revision'], images=scenes, image_error=''):
            return
        for s in targets:
            current = await load(key)
            if not current or current['revision'] != c['revision']:
                return
            from image_gen import generate_image
            try:
                s['render_prompt'] = scene_prompt(s, book, names)
                refs = [{'name': a['name'], 'path': str(reference_path(a['image']))} for a in cast if a['image'] and (a['name'] in s['characters'] or any(alias.strip() in s['characters'] for alias in a['aliases'].split(',') if alias.strip()))]
                filename = await generate_image(s['render_prompt'], references=refs, raise_errors=True)
                s.update(status='ready' if filename else 'failed', url=('/uploads/'+filename.lstrip('/')) if filename else '',
                         error='' if filename else '生图未返回图片，可重试')
            except TimeoutError as exc:
                s.update(status='failed', url='', error=str(exc)[:500] or '生图等待超时，可稍后重试')
            except Exception as exc:
                s.update(status='failed', url='', error=(str(exc) or type(exc).__name__)[:500])
            if await save_chapter_images(key, c['revision'], images=scenes):
                from theater_reading import sync_images
                await sync_images(key)
    except Exception:
        if c:
            await save_chapter_images(key, c['revision'], image_error='配图未完成，可重试')
    finally:
        _pictures.pop(key, None)


def queue_illustrations(key, revision, scene_id=None):
    _pictures[key] = True
    asyncio.create_task(illustrate(key, revision=revision, scene_id=scene_id))


class SceneRetry(BaseModel):
    revision: int
    prompt: str


async def retryable_chapter(key):
    c = await load(key)
    if not c or c.get('kind') != 'chapter' or c.get('status') not in ('draft', 'ready'):
        raise HTTPException(409, '请先完成本章正文')
    book = await load(c['conv_id'])
    if not book.get('illustrations'):
        raise HTTPException(409, '请先在创作设置中开启配图')
    return c


@router.post('/chapters/{key}/illustrate')
async def retry_images(key: str):
    async with lock(key):
        c = await retryable_chapter(key)
        if key not in _pictures and key not in _finishing:
            queue_illustrations(key, c['revision'])
    return {'ok': True}


@router.post('/chapters/{key}/images/{scene_id}/retry')
async def retry_scene(key: str, scene_id: str, body: SceneRetry):
    prompt = body.prompt.strip()
    if not prompt:
        raise HTTPException(422, '请填写配图提示词')
    async with lock(key):
        c = await retryable_chapter(key)
        if c['revision'] != body.revision:
            raise HTTPException(409, '正文已变化，请重新打开配图')
        if key in _pictures or key in _finishing:
            raise HTTPException(409, '本章正在配图，请等本轮完成后重试')
        scene = next((s for s in c.get('images', []) if s['id'] == scene_id), None)
        if not scene or scene.get('status') == 'ready':
            raise HTTPException(409, '这张配图已变化，请刷新后查看')
        scene.update(render_prompt=prompt, status='pending', error='')
        await save(c)
        queue_illustrations(key, c['revision'], scene_id)
    return {'ok': True}


# Dialogue feeds the same opt-in speech source without changing its SSE protocol.
def begin_live(key, cid):
    _live[key] = dict(content='', done=False, revision=1, conv_id=cid)


def append_live(key, chunk):
    if key in _live:
        _live[key]['content'] += chunk


def finish_live(key):
    if key in _live:
        _live[key]['done'] = True


async def source_state(key):
    if key in _live:
        return _live[key]
    doc = await load(key)
    if doc and doc['kind'] == 'chapter':
        return dict(content=doc['content'], done=True, revision=doc['revision'], conv_id=doc['conv_id'])
    async with get_db() as db:
        cur = await db.execute("SELECT content,conv_id FROM theater_messages WHERE id=? AND role='assistant'", (key,))
        row = await cur.fetchone()
    if row:
        return dict(content=row[0], done=True, revision=1, conv_id=row[1])
    raise HTTPException(404, '正文不存在')


async def invalidate_message(key):
    await stop_audio(key)
    _live.pop(key, None)
    docs = [a for a in await rows(kind='audio') if a['source'] == key]
    await delete_recording_files(docs)
    async with get_db() as db:
        await setup(db)
        for a in docs:
            await db.execute('DELETE FROM theater_studio WHERE id=?', (a['id'],))
        await db.commit()
    from theater_tts_cache import delete_message_audio_files
    await asyncio.to_thread(delete_message_audio_files, [key], THEATER_TTS_CACHE_DIR)


async def delete_recording_files(docs):
    from theater_tts_cache import delete_message_audio_files, delete_studio_audio_files
    await asyncio.to_thread(delete_studio_audio_files, [a['id'] for a in docs], THEATER_TTS_CACHE_DIR)
    legacy_sources = [a['source'] for a in docs if a.get('legacy')]
    if legacy_sources:
        await asyncio.to_thread(delete_message_audio_files, legacy_sources, THEATER_TTS_CACHE_DIR)


class SpeechRequest(BaseModel):
    voice: str = ''
    prefer_cached: bool = True
    allow_generation: bool = False


_durations = {}


def _segment_seconds(path):
    """Duration of one recorded file, cached by size and modification time."""
    from theater_tts_cache import mp3_duration
    try:
        stat = path.stat()
    except OSError:
        return 0
    key = (stat.st_size, stat.st_mtime_ns)
    cached = _durations.get(path)
    if cached and cached[0] == key:
        return cached[1]
    seconds = round(mp3_duration(path.read_bytes()), 3)
    _durations[path] = (key, seconds)
    return seconds


async def with_durations(doc):
    """Players need each segment's length without downloading every file."""
    missing = [s for s in doc.get('segments', []) if not s.get('duration')]
    if not missing:
        return doc
    root = Path(THEATER_TTS_CACHE_DIR)
    def paths():
        for s in missing:
            name = s['url'].rsplit('/', 1)[-1] + '.mp3' if doc.get('legacy') else f"{doc['id']}_{s['seq']}.mp3"
            yield s, root/name
    found = await asyncio.to_thread(lambda: {s['seq']: _segment_seconds(p) for s, p in paths()})
    return dict(doc, segments=[dict(s, duration=found[s['seq']]) if found.get(s['seq']) else s
                               for s in doc['segments']])


async def legacy_message_audio(key, src):
    """Link existing message recordings without copying files or guessing their voice."""
    from theater_tts_cache import list_message_audio_segments
    if not re.fullmatch(r'[\w-]+', key):
        return None
    root = Path(THEATER_TTS_CACHE_DIR)
    merged = root / f'{key}.mp3'
    files = [merged] if merged.is_file() and merged.stat().st_size else [
        path for _, path in list_message_audio_segments(key, root) if path.stat().st_size]
    if not files:
        return None
    doc = dict(id='legacy_'+key, kind='audio', conv_id=src['conv_id'], source=key,
               revision=src['revision'], voice='', legacy=True, offset=len(src['content']),
               segments=[dict(seq=i, url=f'/api/theater/tts/audio/{path.stem}', chars=0)
                         for i, path in enumerate(files)], status='ready')
    if await load(doc['id']) != doc:
        await save(doc)
    return doc


async def run_speech(key, aid):
    try:
        while True:
            audio = await load(aid)
            src = await source_state(key)
            if src['revision'] != audio['revision']:
                break
            remaining = src['content'][audio['offset']:]
            cut = _find_cut_position_for_text(remaining, 300, 500) if len(remaining) >= 300 else None
            if cut is None and src['done'] and remaining:
                cut = min(len(remaining), 500)-1
            if cut is None:
                if src['done']:
                    await change(aid, status='ready')
                    return
                await asyncio.sleep(.3)
                continue
            raw = remaining[:cut+1]
            text = _strip_tags(raw).strip()
            if not text:
                await change(aid, offset=audio['offset']+len(raw))
                continue
            seq = len(audio['segments'])
            data = await _request_tts_audio(text, audio['voice'], seq=seq)
            if not data:
                await change(aid, status='failed', error=f'第{seq+1}段合成失败，点击重试继续')
                return
            path = Path(THEATER_TTS_CACHE_DIR) / f'{aid}_{seq}.mp3'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            from theater_tts_cache import mp3_duration
            segment = dict(seq=seq, url=f'/api/theater/studio/audio/{aid}/{seq}',
                           chars=len(raw), start=audio['offset'], end=audio['offset']+len(raw))
            if seconds := round(mp3_duration(data), 3):
                segment['duration'] = seconds
            audio['segments'].append(segment)
            await change(aid, segments=audio['segments'], offset=audio['offset']+len(raw))
    except asyncio.CancelledError:
        await change(aid, status='stopped')
    except Exception:
        await change(aid, status='failed', error='语音合成中断，可重试继续')
    finally:
        if _speech.get(key) is asyncio.current_task():
            _speech.pop(key, None)


@router.post('/speech/{key}')
async def start_speech(key: str, body: SpeechRequest):
    async with lock('speech_'+key):
        src = await source_state(key)
        source_doc = await load(key)
        existing = await rows(src['conv_id'], 'audio')
        is_chapter = source_doc and source_doc.get('kind') == 'chapter'
        if body.prefer_cached:
            cached = None if is_chapter else await legacy_message_audio(key, src)
            if not cached:
                candidates = [a for a in existing if a['source'] == key and a['revision'] == src['revision']
                              and not a.get('legacy') and (a.get('segments') or
                                  (a['status'] == 'running' and key in _speech))]
                # Finished recordings win in any voice; otherwise the one being synthesized, then the selected voice.
                linked_id = source_doc.get('audio') if is_chapter else None
                cached = max(candidates, key=lambda a: (a['status'] == 'ready', a['status'] == 'running' and key in _speech,
                                                       a['voice'] == body.voice, a.get('offset', 0),
                                                       a['id'] == linked_id), default=None)
                if cached and not all((p := Path(THEATER_TTS_CACHE_DIR)/f"{cached['id']}_{seg['seq']}.mp3").is_file()
                                      and p.stat().st_size for seg in cached['segments']):
                    raise HTTPException(409, '已有语音记录的文件缺失，请检查缓存；未重新生成')
            if cached:
                if cached['status'] != 'running':
                    await stop_audio(key)
                cached = await audio_status(cached['id'])
                if is_chapter and source_doc.get('audio') != cached['id']:
                    await change(key, audio=cached['id'])
                return cached
            if any(a['source'] == key and a.get('legacy') for a in existing):
                raise HTTPException(409, '旧语音文件暂时找不到，请检查缓存；未重新生成')
        if not body.allow_generation:
            return {'needs_confirmation': True}
        if not body.voice.strip():
            raise HTTPException(400, '没有可重听的语音，请先选择音色再生成')
        audio = next((a for a in reversed(existing) if a['source'] == key and a['revision'] == src['revision'] and a['voice'] == body.voice), None)
        if key in _speech:
            running = next((a for a in existing if a['source'] == key and a['status'] == 'running'), None)
            if running and running['voice'] == body.voice:
                return await with_durations(running)
            await stop_audio(key)
        if not audio:
            # Explicit new-voice requests retain a separate cache; old recordings stay intact.
            audio = await save(dict(id=uid('na_'), kind='audio', conv_id=src['conv_id'], source=key, revision=src['revision'], voice=body.voice,
                                    offset=0, segments=[], status='running'))
        if audio['status'] != 'ready' or audio['offset'] < len(src['content']) or not src['done']:
            audio = await change(audio['id'], status='running', error='')
            _speech[key] = asyncio.create_task(run_speech(key, audio['id']))
        doc = await load(key)
        if doc and doc['kind'] == 'chapter':
            await change(key, audio=audio['id'])
        return await with_durations(audio)


@router.get('/speech/status/{aid}')
async def audio_status(aid: str):
    doc = await load(aid)
    if not doc or doc['kind'] != 'audio':
        raise HTTPException(404, '语音不存在')
    if doc['status'] == 'running' and doc['source'] not in _speech:
        doc = await change(aid, status='stopped')
    return await with_durations(doc)


@router.post('/speech/{key}/stop')
async def cancel_speech(key: str):
    await stop_audio(key)
    return {'ok': True}


@router.get('/audio/{aid}/{seq}')
async def audio_file(aid: str, seq: int):
    if not re.fullmatch(r'na_[a-f0-9]{32}', aid) or seq < 0:
        raise HTTPException(404)
    path = Path(THEATER_TTS_CACHE_DIR) / f'{aid}_{seq}.mp3'
    if not path.is_file():
        raise HTTPException(404)
    # A recording ID and segment number always name the same audio.
    return FileResponse(path, media_type='audio/mpeg',
                        headers={'Cache-Control': 'private, max-age=31536000, immutable'})


async def cleanup_conversation(cid):
    from theater_planning import cleanup
    await cleanup(cid)
    docs = await rows(cid)
    for doc in docs:
        key = doc['id']
        if key in _writing:
            await stop_writing(key)
        await stop_audio(doc['source'] if doc['kind'] == 'audio' else key)
    for key, state in list(_live.items()):
        if state['conv_id'] == cid:
            await stop_audio(key)
            _live.pop(key, None)
    # Re-read after stopping synthesis to include the last persisted recording/chunk.
    await delete_recording_files(await rows(cid, 'audio'))
    # Generated illustrations remain in the album even after their story is deleted.
    async with get_db() as db:
        await setup(db)
        await db.execute('DELETE FROM theater_studio WHERE conv_id=?', (cid,))
        await db.commit()


from theater_planning import router as planning_router
router.include_router(planning_router)
