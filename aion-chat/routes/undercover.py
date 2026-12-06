"""API routes and AI turn orchestration for 「谁是卧底」."""

import asyncio
import copy
import json
import logging
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

import undercover
from billiards.companionship import spoken_text
from billiards.reports import save_chat_card
from config import DATA_DIR, DEFAULT_MODEL
from game_seeky import (
    build_seeky_game_messages,
    collect_seeky_text,
    get_cached_seeky_name,
    load_seeky_profile,
)
from routes import doudizhu as companion
from tabletop_reports import last_active_group

router = APIRouter(prefix="/api/undercover", tags=["undercover"])
_lock = asyncio.Lock()
_thinking: tuple[str, int] | None = None
_logger = logging.getLogger(__name__)


class NewUndercover(BaseModel):
    include_seeky: bool = True
    with_blank: bool = False
    category: str = "all"


class SpeakBody(BaseModel):
    game_id: str
    revision: int
    text: str = Field(min_length=1, max_length=120)


class VoteBody(BaseModel):
    game_id: str
    revision: int
    target: str
    reason: str = Field(default="", max_length=100)


class StepBody(BaseModel):
    game_id: str
    revision: int


def _state_path() -> Path:
    return DATA_DIR / "undercover_state.json"


def _recent_path() -> Path:
    return DATA_DIR / "undercover_recent.json"


def _load() -> dict | None:
    path = _state_path()
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _save(state: dict):
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _load_recent_pairs() -> list[str]:
    path = _recent_path()
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return [str(x) for x in data if isinstance(x, str)][-20:]
    except Exception:
        return []


def _record_recent_pair(pair_key: str):
    if not pair_key:
        return
    recent = [p for p in _load_recent_pairs() if p != pair_key]
    recent.append(pair_key)
    recent = recent[-20:]
    path = _recent_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(recent, ensure_ascii=False), encoding="utf-8")


def _sync_names() -> dict[str, str]:
    return {**companion._player_names(), "seeky": get_cached_seeky_name()}


async def _player_names() -> dict[str, str]:
    profile = await load_seeky_profile()
    return {**companion._player_names(), "seeky": profile["name"]}


def _response(state: dict | None, names: dict[str, str] | None = None) -> dict:
    names = names or _sync_names()
    visible = undercover.view(state, "user") if state else None
    if visible and state:
        visible["busy"] = _thinking == (state["id"], state["revision"])
    return {
        "ok": True,
        "state": visible,
        "names": names,
        "categories": undercover.CATEGORIES,
    }


def _current(body) -> dict:
    state = _load()
    if not state or (state["id"], state["revision"]) != (body.game_id, body.revision):
        raise HTTPException(409, "牌局已经更新，请刷新后继续")
    return state


def _result_card_payload(state: dict, names: dict[str, str]) -> tuple[str, list[dict]]:
    role_labels = {"civilian": "平民", "undercover": "卧底", "blank": "白板"}
    winners = set(state.get("winners", []))
    rows = []
    lines = []
    for p in state["players"]:
        role_text = role_labels.get(state["roles"][p], state["roles"][p])
        word_text = state["words"][p] or "（白板）"
        mark = "胜" if p in winners else "负"
        rows.append({
            "actor": p,
            "name": names.get(p, p),
            "won": p in winners,
            "net": role_text,
            "balance": word_text,
        })
        lines.append(f"{names.get(p, p)}：{role_text} · {word_text}（{mark}）")

    outcome = state.get("end_reason") or "本局结束"
    note = f"共 {state['round']} 轮 · 平民词「{state['civilian_word']}」 / 卧底词「{state['undercover_word']}」"
    card = {
        "type": "table_game_result",
        "scope": "table",
        "title": "谁是卧底",
        "round": state["round"],
        "rounds_completed": state["round"],
        "outcome": outcome,
        "netLabel": "身份",
        "balanceLabel": "词语",
        "lines": lines,
        "rows": rows,
        "note": note,
    }
    content = f"【谁是卧底 · 本局结算】\n{outcome}\n" + "\n".join(lines) + f"\n{note}"
    return content, [card, {"type": "system_model_context"}]


async def _maybe_report(state: dict, names: dict[str, str]):
    if state.get("phase") != "game_over" or not state.get("winner_side") or state.get("reported"):
        return
    try:
        target = await last_active_group()
        if not target:
            return
        content, attachments = _result_card_payload(state, names)
        if await save_chat_card(f"uc_result_{state['id']}", content, attachments, target):
            state["reported"] = True
            _save(state)
    except Exception:
        _logger.warning("谁是卧底战报发送失败", exc_info=True)


def _format_history_for_prompt(view: dict, names: dict[str, str]) -> dict:
    speeches = [
        {
            "round": s["round"],
            "phase": "PK辩解" if s["phase"] == "pk_speaking" else "轮流描述",
            "player": s["player"],
            "name": names.get(s["player"], s["player"]),
            "text": s["text"],
        }
        for s in view["speeches"]
    ]
    votes = []
    for entry in view["vote_history"]:
        votes.append({
            "round": entry["round"],
            "pk": entry["pk"],
            "votes": [
                {
                    "voter": names.get(v, v),
                    "target": names.get(info["target"], info["target"]),
                    "reason": info.get("reason", ""),
                }
                for v, info in entry["votes"].items()
            ],
            "eliminated": names.get(entry["eliminated"], entry["eliminated"]) if entry.get("eliminated") else None,
            "outcome": entry["outcome"],
        })
    return {"speeches": speeches, "vote_history": votes}


def _prompt(state: dict, player: str, names: dict[str, str]) -> str:
    view = undercover.view(state, player)
    history = _format_history_for_prompt(view, names)
    alive_names = [{"id": p, "name": names.get(p, p)} for p in view["alive"]]
    persona_line = (
        f"保持你的 {names.get('seeky', 'Seeky')} 人设。"
        if player == "seeky"
        else "保持你原本的人设和口吻。"
    )

    if view["your_is_blank"]:
        word_note = "你抽到的是【白板】（没有任何词语）。请根据前面其他玩家的描述猜测大概主题，装作自己也有词，自然接上一句描述来隐藏身份。"
    else:
        word_note = (
            f"你的秘密词牌是：「{view['your_word']}」。"
            "注意：游戏过程中你并不知道自己是平民还是卧底；你只能根据大家的描述去判断。"
        )

    if view["phase"] in ("speaking", "pk_speaking"):
        is_pk = view["phase"] == "pk_speaking"
        phase_hint = (
            "当前是【平票 PK 辩解】环节，请补充一句更有辨识度或为自己辩解的描述。"
            if is_pk
            else "当前是【轮流描述】环节，请给出你的线索描述。"
        )
        rules = (
            "用 1～2 句自然口语描述（建议 12～45 字），绝不能在 speech 里直接出现你的词语原文，"
            "也尽量不要拆字照念；描述要让人似懂非懂，既别太直白送卧底猜出平民词，也别偏题让同伴误投你。"
        )
        schema = {"speech": "一句符合人设的线索描述或辩解（12~50字，绝不包含原词）"}
    else:
        phase_hint = "当前是【投票】环节，请根据发言找出最像卧底或白板的人。"
        targets = [{"id": p, "name": names.get(p, p)} for p in view["legal_targets"]]
        rules = (
            f"只能从 legal_targets 中选择一个 target ID（不能投自己）：{json.dumps(targets, ensure_ascii=False)}。"
            "reason 用一句符合人设的简短口吻说明怀疑理由（35字以内）。"
        )
        schema = {"target": "legal_targets 中的玩家 id", "reason": "一句简短怀疑理由（35字以内）"}

    payload = {
        "round": view["round"],
        "phase": view["phase"],
        "alive": alive_names,
        "speeches": history["speeches"],
        "vote_history": history["vote_history"],
    }
    return (
        f"【谁是卧底】你是 {names.get(player, player)}（座位 {player}）。{persona_line}\n"
        f"{word_note}\n{phase_hint}\n"
        "禁止调用任何工具、读取文件或打探别人词牌；你只能看到自己的词牌与公开记录。\n"
        "只输出一个合法 JSON 对象，不要 Markdown 代码块，不要思考过程。\n"
        f"规则：{rules}\n"
        f"JSON 格式：{json.dumps(schema, ensure_ascii=False)}\n"
        f"当前公开局势：{json.dumps(payload, ensure_ascii=False)}"
    )


def _apply_ai_decision(state: dict, player: str, decision: dict) -> dict:
    probe = copy.deepcopy(state)
    if state["phase"] in ("speaking", "pk_speaking"):
        text = spoken_text(str(decision.get("speech") or ""))[:120]
        undercover.submit_speech(probe, player, text)
        return {"action": "speak", "text": text}
    target = str(decision.get("target") or "").strip()
    reason = spoken_text(str(decision.get("reason") or ""))[:100]
    undercover.submit_vote(probe, player, target, reason)
    return {"action": "vote", "target": target, "reason": reason}


async def _ask_ai(state: dict, player: str, names: dict[str, str]) -> dict:
    prompt_text = _prompt(state, player, names)
    if player == "seeky":
        profile = await load_seeky_profile()
        messages = build_seeky_game_messages(profile, prompt_text)
        for attempt in range(2):
            raw = await collect_seeky_text(messages, profile["model"])
            try:
                decision = companion._extract_json_object(raw)
                return _apply_ai_decision(state, player, decision)
            except (ValueError, TypeError) as exc:
                if attempt:
                    raise ValueError("Seeky 连续返回了不合法的内容，请重试这一步") from exc
                messages += [
                    {"role": "assistant", "content": raw[:1200]},
                    {"role": "user", "content": f"内容不合规：{exc}。请重新只输出一个合法 JSON 对象。"},
                ]

    room_id, room, history = await companion._latest_group_context()
    builder = companion.build_aion_group_context if player == "aion" else companion.build_connor_group_context
    messages, _ = await builder(room_id, history, room.get("context_minutes", 30), "谁是卧底游戏 JSON 决策")
    messages = list(messages) + [{"role": "user", "content": prompt_text}]
    for attempt in range(2):
        raw = await companion._collect_ai_text(messages, player, state.get("model") or DEFAULT_MODEL)
        try:
            decision = companion._extract_json_object(raw)
            return _apply_ai_decision(state, player, decision)
        except (ValueError, TypeError) as exc:
            if attempt:
                raise ValueError("AI 连续返回了不合法的内容，请重试这一步") from exc
            messages += [
                {"role": "assistant", "content": raw[:1200]},
                {"role": "user", "content": f"内容不合规：{exc}。请重新只输出一个合法 JSON 对象。"},
            ]


@router.get("/state")
async def get_state():
    names = await _player_names()
    async with _lock:
        return _response(_load(), names)


@router.post("/new")
async def new_game(body: NewUndercover):
    players = ["user", "aion", "connor"] + (["seeky"] if body.include_seeky else [])
    names = await _player_names()
    async with _lock:
        recent = _load_recent_pairs()
        state = undercover.new_game(
            players,
            with_blank=body.with_blank,
            category=body.category,
            recent_pairs=recent,
        )
        state["model"] = companion.load_chatroom_config().get("aion_model") or DEFAULT_MODEL
        _save(state)
        _record_recent_pair(state["pair_key"])
        return _response(state, names)


@router.post("/speak")
async def user_speak(body: SpeakBody):
    names = await _player_names()
    async with _lock:
        state = _current(body)
        try:
            undercover.submit_speech(state, "user", body.text)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        state["revision"] += 1
        _save(state)
        return _response(state, names)


@router.post("/vote")
async def user_vote(body: VoteBody):
    names = await _player_names()
    async with _lock:
        state = _current(body)
        try:
            undercover.submit_vote(state, "user", body.target, body.reason)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        state["revision"] += 1
        _save(state)
    await _maybe_report(state, names)
    async with _lock:
        latest = _load()
        return _response(latest if latest and latest["id"] == state["id"] else state, names)


@router.post("/ai-step")
async def ai_step(body: StepBody):
    global _thinking
    names = await _player_names()
    async with _lock:
        state = _current(body)
        actor = undercover.next_pending_ai(state)
        if not actor:
            raise HTTPException(400, "当前不是 AI 行动")
        token = (state["id"], state["revision"])
        if _thinking == token:
            raise HTTPException(409, "这一步正在思考，请稍候")
        _thinking = token

    try:
        decision = await asyncio.wait_for(_ask_ai(state, actor, names), timeout=240)
        async with _lock:
            current = _current(body)
            if undercover.next_pending_ai(current) != actor:
                raise HTTPException(409, "牌局已经更新，请刷新后继续")
            if decision["action"] == "speak":
                undercover.submit_speech(current, actor, decision["text"])
            else:
                undercover.submit_vote(current, actor, decision["target"], decision.get("reason", ""))
            current["revision"] += 1
            _save(current)
    except HTTPException:
        raise
    except asyncio.TimeoutError as exc:
        raise HTTPException(504, "AI 思考超时，牌局已保留，请重试这一步") from exc
    except Exception as exc:
        raise HTTPException(502, str(exc) or "AI 暂时没有给出合法回应，请重试") from exc
    finally:
        if _thinking == token:
            _thinking = None

    await _maybe_report(current, names)
    async with _lock:
        latest = _load()
        return _response(latest if latest and latest["id"] == current["id"] else current, names)


@router.post("/end")
async def end_game(body: StepBody):
    names = await _player_names()
    async with _lock:
        state = _current(body)
        undercover.end_early(state)
        state["revision"] += 1
        _save(state)
        return _response(state, names)
