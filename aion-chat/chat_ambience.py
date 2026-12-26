"""聊天氛围：日夜模式、天气动效和叠加颜色，用户与 AI 共用一份状态。"""
import json
import re

from fastapi import APIRouter

from config import DATA_DIR
from ws import manager


STATE_PATH = DATA_DIR / 'chat_ambience.json'
AMBIENCE_COMMAND_PATTERN = re.compile(r'\[\s*小家氛围\s*[：:]\s*([^\]]*)\]')
EFFECTS = {
    'none': '无', 'rain': '下雨', 'snow': '下雪', 'wind': '刮风', 'leaves': '落叶',
    'sakura': '樱花', 'sun': '阳光', 'firefly': '萤火虫', 'bubble': '泡泡', 'heart': '飘爱心',
    'dandelion': '蒲公英', 'fog': '晨雾', 'aurora': '极光', 'hearth': '炉火',
}
EFFECT_ALIASES = {
    **{label: key for key, label in EFFECTS.items()},
    '关闭': 'none', '雨': 'rain', '雪': 'snow', '叶': 'leaves', '风': 'wind',
    '落樱': 'sakura', '爱心': 'heart', '雾': 'fog', '壁炉': 'hearth',
}
# 播三十秒左右就结束的瞬间特效，不改变当前氛围
BURSTS = {'撒花': 'confetti', '烟花': 'fireworks', '流星': 'meteor'}
_BURST_LABELS = {value: label for label, value in BURSTS.items()}
TEXT_BURSTS = {'confetti', 'fireworks'}
BURST_TEXT_MAX_LEN = 10
_STRIP_QUOTES = ' \t\r\n"\'“”‘’「」『』《》'
TINT_CLEAR_ALIASES = {'无色', '不叠加', '不叠加颜色', '关闭颜色', '取消叠色'}
TINT_RAINBOW = 'rainbow'
TINT_RAINBOW_ALIASES = {'流光', '跑马灯', '彩虹', '呼吸流光', '七彩', 'rainbow'}
THEMES = {'light': '日间', 'dark': '夜间'}
_TINT_PATTERN = re.compile(r'#[0-9a-f]{6}')
_HEX_TOKEN_PATTERN = re.compile(r'^[#＃]([0-9a-fA-F]{6}|[0-9a-fA-F]{3})$')

router = APIRouter(prefix='/api/chat-ambience', tags=['chat-ambience'])


def _clean(data) -> dict:
    """只保留合法的氛围设置。"""
    cleaned = {}
    if not isinstance(data, dict):
        return cleaned
    if data.get('theme') in ('light', 'dark'):
        cleaned['theme'] = data['theme']
    effect = data.get('effect')
    if isinstance(effect, str) and effect in EFFECTS:
        cleaned['effect'] = effect
    tint = data.get('tint')
    if isinstance(tint, str):
        lower_tint = tint.lower()
        if lower_tint in ('', TINT_RAINBOW) or _TINT_PATTERN.fullmatch(lower_tint):
            cleaned['tint'] = lower_tint
    return cleaned


def load_state() -> dict | None:
    """从未保存过时返回 None，前端据此上报本机设置。"""
    try:
        saved = _clean(json.loads(STATE_PATH.read_text(encoding='utf-8')))
    except (OSError, ValueError):
        return None
    return {'effect': 'none', 'tint': '', **saved}


async def set_state(
    patch: dict, source: str = '', burst: str = '', burst_text: str = '', *, only_missing: bool = False
) -> dict:
    """保存并广播；source 让发起修改的页面忽略自己的回声，burst 是顺带播放的瞬间特效。"""
    cleaned = _clean(patch)
    state = load_state()
    if only_missing and state is not None:
        cleaned = {key: value for key, value in cleaned.items() if key not in state}
        if not cleaned:
            return state
    if cleaned:
        state = {**(state or {'effect': 'none', 'tint': ''}), **cleaned}
        STATE_PATH.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
    data = {**(state or {}), 'source': source}
    if burst:
        data['burst'] = burst
        if burst in TEXT_BURSTS:
            cleaned_text = _clean_burst_text(burst_text)
            if cleaned_text:
                data['burst_text'] = cleaned_text
    await manager.broadcast({'type': 'chat_ambience', 'data': data})
    return state or {'effect': 'none', 'tint': ''}


def _clean_burst_text(value) -> str:
    """规范化撒花/烟花祝词：折叠空白、去引号并限制长度。"""
    if not isinstance(value, str):
        return ''
    collapsed = re.sub(r'\s+', ' ', value).strip(_STRIP_QUOTES)
    return collapsed[:BURST_TEXT_MAX_LEN]


def _parse_tint_token(token: str) -> str | None:
    """把取消叠色别名、流光或 3/6 位十六进制色号规范成存储格式。"""
    if token in TINT_CLEAR_ALIASES:
        return ''
    if token.lower() in TINT_RAINBOW_ALIASES:
        return TINT_RAINBOW
    match = _HEX_TOKEN_PATTERN.fullmatch(token)
    if not match:
        return None
    digits = match.group(1).lower()
    if len(digits) == 3:
        return '#' + ''.join(ch * 2 for ch in digits)
    return '#' + digits


def parse_command(value: str) -> dict:
    """按名称识别效果、十六进制色号、模式与撒花/烟花祝词，允许只提供其中一项。"""
    patch = {}
    extras = []
    for part in re.split(r'[|｜丨]', value or ''):
        token = part.strip()
        if not token:
            continue
        if token in THEMES.values():
            patch['theme'] = 'light' if token == '日间' else 'dark'
        elif token in BURSTS:
            patch['burst'] = BURSTS[token]
        elif token in EFFECT_ALIASES:
            patch['effect'] = EFFECT_ALIASES[token]
        else:
            tint = _parse_tint_token(token)
            if tint is not None:
                patch['tint'] = tint
            elif not token.startswith(('#', '＃')):
                extras.append(token)
    if patch.get('burst') in TEXT_BURSTS and extras:
        for token in extras:
            cleaned = _clean_burst_text(token)
            if cleaned:
                patch['burst_text'] = cleaned
                break
    return patch


def state_text() -> str:
    """把界面模式、动效和实际叠色放进本轮 prompt。"""
    state = load_state() or {'effect': 'none', 'tint': ''}
    tint = state['tint']
    color = '流光' if tint == TINT_RAINBOW else (tint or '无色')
    theme = THEMES.get(state.get('theme'), '模式待同步')
    return f'当前小家氛围：{theme}｜{EFFECTS[state["effect"]]}｜{color}'


def rules_text(user_name: str) -> str:
    return (
        f'[小家氛围：效果|颜色|模式] — 调整{user_name}的聊天界面，只写要改的项。'
        '效果：' + '、'.join(EFFECTS.values()) + '；'
        '颜色：任意6位十六进制色号 #RRGGBB、流光（慢速色谱过渡），取消叠色写 无色；'
        '模式：日间、夜间。例如 [小家氛围：夜间] 或 [小家氛围：萤火虫|#45a8ff|夜间]。'
        '聊天的情绪或场景变化时自行切换，氛围合适就不用动。'
        '另有播三十秒左右就结束、不改变当前氛围的瞬间特效：' + '、'.join(BURSTS) + '，'
        '留给值得庆祝或许愿的时刻。撒花、烟花可顺带写一句简短祝词（2～8字，4字左右最佳，禁写长句），'
        '如 [小家氛围：烟花|生日快乐] 或 [小家氛围：撒花|恭贺新春]，流星不带文字。每次回复最多切换一次、放一个特效。'
    )


def ability_text(user_name: str) -> str:
    return rules_text(user_name) + '\n' + state_text()


def _resolve_actor_name(sender: str) -> str:
    try:
        from chatroom import get_chatroom_names
        _user_name, ai_name, connor_name = get_chatroom_names()
        if sender == 'aion':
            return ai_name or 'Aion'
        if sender == 'connor':
            return connor_name or 'Connor'
    except Exception:
        pass
    return 'Aion' if sender == 'aion' else ('Connor' if sender == 'connor' else sender or 'AI')


def format_ambience_notice(
    sender: str,
    patch: dict,
    *,
    burst: str = '',
    burst_text: str = '',
    actor_name: str = '',
) -> str:
    name = (actor_name or _resolve_actor_name(sender)).strip()
    clauses = []
    if 'theme' in patch:
        if patch['theme'] == 'dark':
            clauses.append('切换了夜间模式')
        elif patch['theme'] == 'light':
            clauses.append('切换了日间模式')
    if 'effect' in patch:
        effect = patch['effect']
        if effect == 'none':
            clauses.append('关闭了氛围动效')
        elif effect in EFFECTS:
            clauses.append(f'打开{EFFECTS[effect]}氛围')
    if 'tint' in patch:
        tint = patch['tint']
        if tint == '':
            clauses.append('取消了叠色')
        elif tint == TINT_RAINBOW:
            clauses.append('开启流光叠色')
        else:
            clauses.append(f'叠加了 {tint} 色调')
    if burst and burst in _BURST_LABELS:
        label = _BURST_LABELS[burst]
        cleaned_text = _clean_burst_text(burst_text) if burst in TEXT_BURSTS else ''
        if cleaned_text:
            clauses.append(f'放了{label}特效「{cleaned_text}」')
        else:
            clauses.append(f'放了{label}特效')
    if not clauses:
        return ''
    return f"{name}{'，'.join(clauses)}"


async def process_ambience_commands(text: str, *, sender: str, save_system_message=None) -> str:
    from capabilities import is_capability_enabled

    matches = AMBIENCE_COMMAND_PATTERN.findall(text or '')
    cleaned = AMBIENCE_COMMAND_PATTERN.sub('', text or '').strip()
    if not matches or sender not in ('aion', 'connor') or not is_capability_enabled('chat_ambience'):
        return cleaned
    patch = {}
    for value in matches:
        parsed = parse_command(value)
        if 'burst' in parsed:
            patch.pop('burst_text', None)
        patch.update(parsed)
    burst = patch.pop('burst', '')
    burst_text = patch.pop('burst_text', '')
    if patch or burst:
        await set_state(patch, burst=burst, burst_text=burst_text)
        if save_system_message is not None:
            notice = format_ambience_notice(sender, patch, burst=burst, burst_text=burst_text)
            if notice:
                try:
                    await save_system_message(notice)
                except Exception as exc:
                    print(f'[chat_ambience] save_system_message failed: {exc}')
    return cleaned


@router.get('')
async def api_get_state():
    return {'ok': True, 'state': load_state()}


@router.put('')
async def api_set_state(body: dict):
    state = await set_state(body, str(body.get('source') or '')[:32], only_missing=body.get('only_missing') is True)
    return {'ok': True, 'state': state}
