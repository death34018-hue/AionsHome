"""Lifecycle and bounded presentation of the shared profile (no model or I/O)."""
from datetime import datetime
import math
import re
import time

CATEGORIES = {'recent': '近期生活与待办'}
SUBCATEGORIES = {'recent': {'plans': '待办与安排', 'projects': '正在进行', 'state': '近期状态',
                            'preferences': '近期偏好', 'ideas': '想做的事'}}
KINDS = {'context': '近期情况', 'project': '正在进行', 'task': '明确待办', 'idea': '尚未着手'}
STATUSES = {'active': '当前关注', 'stale': '久未确认', 'unknown': '结果未确认',
            'done': '已完成', 'cancelled': '已取消', 'retired': '已淡出'}
PHASES = {'planned': '计划', 'ongoing': '进行中', 'finished': '已结束', 'unknown': '未确认'}
STATE_MAX_CHARS = 160
PROMPT_LIMIT = 800
MAX_ENTRIES = 10
MAX_SAVED_CHARS = 1200
DAY = 86400
STATE_DAYS = 5
STATE_MAX_DAYS = 7
PROJECT_DAYS = 14
TASK_ACTIVE_DAYS = 7
GRACE_DAYS = 3
LEGACY_CATEGORIES = {}
SUBJECT_RE = re.compile(r'(?<!其他)(?<!其它)(?<!每个)(?<!每位)(?<!所有)(?<!多)用户'
                        r'(?!画像|体验|界面|账号|账户|权限|认证|登录|注册|管理|数据|设置|配置|消息|名称|姓名)')


def personalize_text(text, user_name):
    """Name the profile subject while preserving product terms and other people."""
    name = user_name.strip() or '你'
    # Preserve an already configured name even if it contains the word 用户.
    return name.join(SUBJECT_RE.sub(lambda _: name, part) for part in text.split(name))


def personalize_document(document, user_name):
    """Cosmetic cleanup only: do not advance confirmation times or change locks."""
    count = 0
    for entry in document['entries'].values():
        if entry.get('deleted'):
            continue
        changed = False
        for field in ('content', 'topic'):
            text = entry.get(field, '')
            renamed = personalize_text(text, user_name)
            if renamed != text:
                entry[field] = renamed
                changed = True
        count += changed
    state = document.get('current_state')
    state_changed = False
    if state:
        renamed = personalize_text(state['text'], user_name)
        state_changed = renamed != state['text']
        state['text'] = renamed
    return count, state_changed


def remove_manual_protection(document):
    """Keep deletion barriers, but every visible fact and activity can evolve."""
    changed = False
    values = [e for e in document['entries'].values() if not e.get('deleted')]
    if document.get('current_state'):
        values.append(document['current_state'])
    for value in values:
        if value.get('locked'):
            value['locked'] = False
            changed = True
    return changed


def unfinished_task(entry):
    return entry.get('kind') == 'task' and entry.get('status', 'active') not in ('done', 'cancelled', 'retired')


def category(value):
    if value in LEGACY_CATEGORIES:
        return LEGACY_CATEGORIES[value]
    if value not in CATEGORIES:
        raise ValueError('画像分类无效')
    return value


def timestamp(value):
    if value in (None, ''):
        return None
    try:
        result = float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else datetime.fromisoformat(value).timestamp()
    except (ValueError, TypeError, OverflowError):
        raise ValueError('时间请使用有效日期或时间戳') from None
    if not math.isfinite(result):
        raise ValueError('时间无效')
    return result


def normalize(entry):
    result = dict(entry)
    result['category'] = category(entry.get('category'))
    result.setdefault('topic', '')
    result.setdefault('kind', 'context')
    result.setdefault('status', 'active')
    result.setdefault('sustained', False)
    result['subcategory'] = subcategory(result)
    result.setdefault('importance', 0.6)
    result.setdefault('certainty', 'fact')
    result.setdefault('keywords', [])
    return result


def subcategory(entry):
    value = entry.get('subcategory')
    if value in SUBCATEGORIES['recent']:
        return value
    return {'task': 'plans', 'project': 'projects', 'idea': 'ideas'}.get(entry.get('kind'), 'state')


def estimate_tokens(text):
    """Conservative, dependency-free estimate; deliberately labelled approximate in the UI."""
    return math.ceil(sum(0.3 if ord(c) < 128 else 1.5 for c in text))


def relevant_fact(entry, query):
    query = query.casefold().strip()
    if not query:
        return False
    terms = entry.get('keywords') or []
    topic = entry.get('topic', '').strip()
    if topic:
        terms = [*terms, topic]
    if any(len(term.strip()) >= 2 and term.casefold().strip() in query for term in terms):
        return True
    # Legacy facts without retrieval keywords remain discoverable by specific shared phrases.
    phrases = re.findall(r'[\u4e00-\u9fff]{3,}|[a-zA-Z0-9_]{3,}', query)
    text = entry.get('content', '').casefold()
    return any(p in text for p in phrases)


def retires_at(entry):
    if entry.get('deleted') or entry.get('category') != 'recent':
        return None
    if entry.get('status', 'active') in ('done', 'cancelled', 'retired'):
        return None
    confirmed = entry.get('source_ts') or entry.get('updated_at') or 0
    expiry = entry.get('expires_at')
    kind = entry.get('kind', 'context')
    if kind == 'task':
        due = entry.get('due_at')
        if due:
            return due + GRACE_DAYS * DAY
        return (confirmed + (TASK_ACTIVE_DAYS + GRACE_DAYS) * DAY) if confirmed else None
    if kind == 'project':
        if expiry:
            return expiry + GRACE_DAYS * DAY
        return (confirmed + PROJECT_DAYS * DAY) if confirmed else None
    if not confirmed and not expiry:
        return None
    base = confirmed or expiry
    return min(expiry or base + STATE_DAYS * DAY, base + STATE_MAX_DAYS * DAY)


def lifecycle(entry, now):
    status = entry.get('status', 'active')
    if entry.get('deleted') or entry.get('category') != 'recent':
        return 'retired'
    if status in ('done', 'cancelled', 'retired'):
        return status
    confirmed = entry.get('source_ts', now)
    age = max(0, now - confirmed)
    expiry = entry.get('expires_at')
    kind = entry.get('kind', 'context')
    if kind == 'task':
        due = entry.get('due_at')
        if due:
            if now >= due + GRACE_DAYS * DAY:
                return 'retired'
            return 'unknown' if now >= due else status
        if age >= (TASK_ACTIVE_DAYS + GRACE_DAYS) * DAY:
            return 'retired'
        return 'unknown' if age >= TASK_ACTIVE_DAYS * DAY else status
    if kind == 'project':
        if expiry:
            if now >= expiry + GRACE_DAYS * DAY:
                return 'retired'
            return 'unknown' if now >= expiry else status
        return 'retired' if age >= PROJECT_DAYS * DAY else status
    cutoff = min(expiry or confirmed + STATE_DAYS * DAY, confirmed + STATE_MAX_DAYS * DAY)
    return 'retired' if now >= cutoff else status


def active_entries(document, now=None):
    now = time.time() if now is None else now
    return [e for e in document['entries'].values()
            if not e.get('deleted') and lifecycle(e, now) not in ('done', 'cancelled', 'retired')]


def live_current_state(document, now=None):
    now = time.time() if now is None else now
    state = document.get('current_state')
    if state and state.get('expires_at', 0) > now and state.get('phase') != 'finished':
        return state
    return None


def maintain(document, now=None):
    now = time.time() if now is None else now
    changed = False
    for key, entry in list(document['entries'].items()):
        if entry.get('deleted'):
            del document['entries'][key]
            changed = True
            continue
        status = lifecycle(entry, now)
        if status in ('done', 'cancelled', 'retired'):
            del document['entries'][key]
            changed = True
            continue
        if status != entry.get('status', 'active'):
            entry['status'] = status
            changed = True
    state = document.get('current_state')
    if state and not live_current_state(document, now):
        document['current_state'] = None
        changed = True
    return changed


def ranked(entries, now):
    return sorted((e for e in entries if lifecycle(e, now) not in ('done', 'cancelled', 'retired')
                   and ('manual' in e.get('sources', []) or
                        (e.get('kind') != 'idea' and subcategory(e) not in ('ideas', 'preferences')))),
                  key=lambda e: (e.get('kind') != 'task', -e.get('source_ts', 0)))


def fact_line(entry, now):
    status = lifecycle(entry, now)
    ts = entry.get('source_ts')
    tag = '/'.join(filter(None, (entry.get('topic', ''),
                  datetime.fromtimestamp(ts).strftime('%m-%d') if ts else '',
                  '待确认' if status == 'unknown' else '')))
    text = entry['content']
    if entry.get('next_step'):
        text += ' 下一步：' + entry['next_step']
    if ts and entry.get('kind') in ('project', 'task'):
        silent_days = int(max(0, now - ts) // DAY)
        if silent_days >= 2:
            text += f'（{silent_days}天未提）'
    for field, label in (('available_at', '可开始'), ('due_at', '截止')):
        if entry.get(field):
            text += '（' + label + datetime.fromtimestamp(entry[field]).strftime('%m-%d %H:%M') + '）'
    return '- ' + (tag + '：' if tag else '') + text


def render_context(document, user_name='你', now=None, *, query='', include_state=True):
    """Render all valid recent items. Writes enforce the budget, not silent selection."""
    now = time.time() if now is None else now
    items = ranked(document['entries'].values(), now)
    state = live_current_state(document, now) if include_state else None
    live_state = state is not None
    if not items and not live_state:
        return '', set()
    lines = [f'以下是{user_name[:40]}近期正在专注/跟进的事项与短期状态（未召回记忆时可在相关话题或聊天空档自然关心进度，避免机械催促）：']
    for sub, label in SUBCATEGORIES['recent'].items():
        group = sorted((e for e in items if subcategory(e) == sub),
                       key=lambda e: -(e.get('source_ts') or e.get('updated_at', 0)))
        if group:
            lines.append(f'【{label}】')
            lines.extend(fact_line(e, now) for e in group)
    if live_state:
        lines.extend(['【此刻活动】', f'- {PHASES[state["phase"]]}：{state["text"]}'])
    return '\n'.join(lines), {e['key'] for e in items}
