"""Pure game engine and curated word bank for 「谁是卧底」 (Who is the Undercover)."""

import random
import time
import uuid

ALLOWED_PLAYERS = {"user", "aion", "connor", "seeky"}

CATEGORIES = {
    "all": "全部随机",
    "food": "美食饮品",
    "daily": "生活日常",
    "fun": "兴趣娱乐",
    "nature": "自然萌宠",
    "story": "影视脑洞",
}

WORD_BANK = {
    "food": [
        ("奶茶", "咖啡"),
        ("火锅", "麻辣烫"),
        ("饺子", "包子"),
        ("西瓜", "哈密瓜"),
        ("可乐", "雪碧"),
        ("烤肉", "烧烤"),
        ("芒果", "菠萝"),
        ("冰激凌", "沙冰"),
        ("薯片", "爆米花"),
        ("提拉米苏", "芝士蛋糕"),
        ("寿司", "饭团"),
        ("螺蛳粉", "酸辣粉"),
        ("酸奶", "牛奶"),
        ("草莓", "樱桃"),
        ("热可可", "拿铁"),
        ("蛋挞", "泡芙"),
        ("章鱼烧", "关东煮"),
        ("烤红薯", "糖炒栗子"),
        ("柠檬茶", "橙汁"),
        ("棉花糖", "棒棒糖"),
    ],
    "daily": [
        ("口红", "唇釉"),
        ("蓝牙耳机", "有线耳机"),
        ("雨伞", "雨衣"),
        ("睡衣", "浴袍"),
        ("香水", "护手霜"),
        ("羽绒服", "棉服"),
        ("墨镜", "近视镜"),
        ("手链", "项链"),
        ("抱枕", "靠垫"),
        ("电风扇", "空调"),
        ("扫地机器人", "吸尘器"),
        ("双肩包", "斜挎包"),
        ("拖鞋", "凉鞋"),
        ("口罩", "围巾"),
        ("台灯", "小夜灯"),
        ("平板", "笔记本电脑"),
        ("闹钟", "倒计时"),
        ("日记", "备忘录"),
    ],
    "fun": [
        ("温泉", "桑拿"),
        ("密室逃脱", "剧本杀"),
        ("游乐园", "动物园"),
        ("电影院", "剧院"),
        ("图书馆", "咖啡馆"),
        ("猫咖", "狗咖"),
        ("露营", "野餐"),
        ("滑雪", "滑冰"),
        ("游泳", "潜水"),
        ("摩天轮", "过山车"),
        ("吉他", "钢琴"),
        ("泡泡玛特", "乐高"),
        ("狼人杀", "谁是卧底"),
        ("五子棋", "围棋"),
        ("台球", "保龄球"),
        ("微信", "QQ"),
        ("微博", "小红书"),
        ("外卖", "堂食"),
    ],
    "nature": [
        ("猫", "狗"),
        ("海豚", "鲸鱼"),
        ("月亮", "星星"),
        ("日落", "日出"),
        ("极光", "流星"),
        ("玫瑰", "郁金香"),
        ("仙人掌", "多肉"),
        ("企鹅", "北极熊"),
        ("柴犬", "柯基"),
        ("布偶猫", "橘猫"),
        ("鲸鱼", "鲨鱼"),
        ("烟花", "篝火"),
        ("海洋", "湖泊"),
        ("森林", "草原"),
        ("春天", "秋天"),
    ],
    "story": [
        ("魔术师", "杂技演员"),
        ("吸血鬼", "狼人"),
        ("哈利波特", "指环王"),
        ("柯南", "福尔摩斯"),
        ("孙悟空", "哪吒"),
        ("哆啦A梦", "蜡笔小新"),
        ("王者荣耀", "英雄联盟"),
        ("情书", "明信片"),
        ("戒指", "耳环"),
        ("自拍", "合照"),
        ("地铁", "高铁"),
        ("耳机", "音响"),
    ],
}


def _pair_key(word_a: str, word_b: str) -> str:
    return "|".join(sorted((word_a, word_b)))


def _pick_word_pair(category: str = "all", recent_pairs: list[str] | None = None) -> tuple[str, str, str, str]:
    chosen_cat = category if category in WORD_BANK else "all"
    pool: list[tuple[str, str, str]] = []
    if chosen_cat == "all":
        for cat_name, pairs in WORD_BANK.items():
            for a, b in pairs:
                pool.append((cat_name, a, b))
    else:
        for a, b in WORD_BANK[chosen_cat]:
            pool.append((chosen_cat, a, b))

    recent_set = set(recent_pairs or [])
    fresh = [item for item in pool if _pair_key(item[1], item[2]) not in recent_set]
    candidates = fresh or pool
    actual_cat, word_a, word_b = random.choice(candidates)
    if random.random() < 0.5:
        civilian_word, undercover_word = word_a, word_b
    else:
        civilian_word, undercover_word = word_b, word_a
    return actual_cat, civilian_word, undercover_word, _pair_key(word_a, word_b)


def new_game(
    players: list[str],
    *,
    with_blank: bool = False,
    category: str = "all",
    recent_pairs: list[str] | None = None,
) -> dict:
    if len(players) not in (3, 4) or players[0] != "user":
        raise ValueError("请选择三人或四人局")
    if len(set(players)) != len(players) or not set(players) <= ALLOWED_PLAYERS:
        raise ValueError("玩家配置不正确")
    if category not in CATEGORIES:
        category = "all"

    actual_blank = bool(with_blank and len(players) == 4)
    actual_cat, civilian_word, undercover_word, pair_key = _pick_word_pair(category, recent_pairs)

    shuffled_roles = ["undercover"] + (["blank"] if actual_blank else [])
    shuffled_roles.extend(["civilian"] * (len(players) - len(shuffled_roles)))
    random.shuffle(shuffled_roles)

    roles = dict(zip(players, shuffled_roles))
    words = {
        p: ("" if roles[p] == "blank" else undercover_word if roles[p] == "undercover" else civilian_word)
        for p in players
    }

    speak_order = list(players)
    random.shuffle(speak_order)
    now = time.time()

    return {
        "id": f"uc_{uuid.uuid4().hex[:12]}",
        "revision": 0,
        "players": list(players),
        "alive": list(players),
        "eliminated": [],
        "roles": roles,
        "words": words,
        "civilian_word": civilian_word,
        "undercover_word": undercover_word,
        "pair_key": pair_key,
        "category": actual_cat,
        "selected_category": category,
        "with_blank": actual_blank,
        "round": 1,
        "phase": "speaking",
        "speak_order": speak_order,
        "speak_index": 0,
        "turn": speak_order[0],
        "pk_candidates": [],
        "eligible_voters": [],
        "votes": {},
        "speeches": [],
        "vote_history": [],
        "winner_side": None,
        "winners": [],
        "end_reason": "",
        "reported": False,
        "created_at": now,
        "updated_at": now,
    }


def submit_speech(state: dict, player: str, text: str) -> dict:
    if state.get("phase") not in ("speaking", "pk_speaking"):
        raise ValueError("当前不是发言阶段")
    if state.get("turn") != player:
        raise ValueError("现在还没轮到这位玩家发言")

    cleaned = " ".join(str(text or "").strip().split())
    if not cleaned:
        raise ValueError("描述不能为空")
    if len(cleaned) > 120:
        cleaned = cleaned[:120]

    secret = state["words"].get(player) or ""
    if secret and secret.lower() in cleaned.lower():
        raise ValueError("发言里不能直接说出你拿到的词，请换个说法描述")

    entry = {
        "id": f"uc_sp_{uuid.uuid4().hex[:10]}",
        "round": state["round"],
        "phase": state["phase"],
        "player": player,
        "text": cleaned,
        "ts": time.time(),
    }
    state.setdefault("speeches", []).append(entry)

    next_idx = state["speak_index"] + 1
    if next_idx < len(state["speak_order"]):
        state["speak_index"] = next_idx
        state["turn"] = state["speak_order"][next_idx]
    else:
        state["turn"] = None
        state["votes"] = {}
        if state["phase"] == "speaking":
            state["phase"] = "voting"
            state["eligible_voters"] = list(state["alive"])
        else:
            state["phase"] = "pk_voting"
            pk_set = set(state.get("pk_candidates") or [])
            non_pk = [p for p in state["alive"] if p not in pk_set]
            state["eligible_voters"] = non_pk if non_pk else list(state["alive"])

    state["updated_at"] = time.time()
    return entry


def legal_vote_targets(state: dict, voter: str) -> list[str]:
    phase = state.get("phase")
    if phase == "voting":
        return [p for p in state["alive"] if p != voter]
    if phase == "pk_voting":
        return [p for p in state.get("pk_candidates", []) if p != voter]
    return []


def _next_speaking_round(state: dict):
    state["round"] += 1
    state["phase"] = "speaking"
    alive = list(state["alive"])
    order = alive[1:] + alive[:1] if len(alive) > 1 else alive
    state["speak_order"] = order
    state["speak_index"] = 0
    state["turn"] = order[0]
    state["pk_candidates"] = []
    state["eligible_voters"] = []
    state["votes"] = {}


def _check_winner(state: dict) -> bool:
    alive_roles = {state["roles"][p] for p in state["alive"]}
    has_undercover = "undercover" in alive_roles
    has_blank = "blank" in alive_roles

    if not has_undercover and not has_blank:
        state["winner_side"] = "civilian"
        state["winners"] = [p for p in state["players"] if state["roles"][p] == "civilian"]
        state["phase"] = "game_over"
        state["turn"] = None
        state["end_reason"] = (
            "卧底与白板已全部出局，平民获胜" if state.get("with_blank") else "卧底已出局，平民获胜"
        )
        return True

    if len(state["alive"]) <= 2:
        if has_blank:
            state["winner_side"] = "blank"
            state["winners"] = [p for p in state["players"] if state["roles"][p] == "blank"]
            state["end_reason"] = "白板成功隐藏到最后，白板逆袭获胜"
        else:
            state["winner_side"] = "undercover"
            state["winners"] = [p for p in state["players"] if state["roles"][p] == "undercover"]
            state["end_reason"] = "卧底成功隐藏到最后，卧底获胜"
        state["phase"] = "game_over"
        state["turn"] = None
        return True

    return False


def _resolve_votes(state: dict):
    is_pk = state["phase"] == "pk_voting"
    candidates = list(state["pk_candidates"] if is_pk else state["alive"])
    tally = {p: 0 for p in candidates}
    for vote_info in state["votes"].values():
        target = vote_info["target"]
        if target in tally:
            tally[target] += 1

    top_count = max(tally.values(), default=0)
    leaders = [p for p, count in tally.items() if count == top_count]
    snapshot = {voter: dict(info) for voter, info in state["votes"].items()}

    if len(leaders) == 1:
        eliminated = leaders[0]
        state["alive"] = [p for p in state["alive"] if p != eliminated]
        state.setdefault("eliminated", []).append(eliminated)
        state.setdefault("vote_history", []).append({
            "round": state["round"],
            "pk": is_pk,
            "votes": snapshot,
            "tally": tally,
            "eliminated": eliminated,
            "tied": [],
            "outcome": "eliminated",
        })
        if not _check_winner(state):
            _next_speaking_round(state)
        else:
            state["pk_candidates"] = []
            state["eligible_voters"] = []
            state["votes"] = {}
        return

    if not is_pk:
        state.setdefault("vote_history", []).append({
            "round": state["round"],
            "pk": False,
            "votes": snapshot,
            "tally": tally,
            "eliminated": None,
            "tied": leaders,
            "outcome": "pk",
        })
        state["phase"] = "pk_speaking"
        state["pk_candidates"] = leaders
        state["speak_order"] = list(leaders)
        state["speak_index"] = 0
        state["turn"] = leaders[0]
        state["eligible_voters"] = []
        state["votes"] = {}
        return

    state.setdefault("vote_history", []).append({
        "round": state["round"],
        "pk": True,
        "votes": snapshot,
        "tally": tally,
        "eliminated": None,
        "tied": leaders,
        "outcome": "tie_skip",
    })
    _next_speaking_round(state)


def submit_vote(state: dict, voter: str, target: str, reason: str = "") -> dict:
    if state.get("phase") not in ("voting", "pk_voting"):
        raise ValueError("当前不是投票阶段")
    if voter not in state.get("eligible_voters", []):
        raise ValueError("该玩家本轮不参与投票")
    if voter in state.get("votes", {}):
        raise ValueError("该玩家本轮已经投过票了")
    allowed = legal_vote_targets(state, voter)
    if target not in allowed:
        raise ValueError("投票目标不在本轮候选人范围内")

    vote_info = {
        "target": target,
        "reason": " ".join(str(reason or "").strip().split())[:100],
        "ts": time.time(),
    }
    state.setdefault("votes", {})[voter] = vote_info
    if set(state["votes"].keys()) >= set(state["eligible_voters"]):
        _resolve_votes(state)
    state["updated_at"] = time.time()
    return vote_info


def next_pending_ai(state: dict) -> str | None:
    phase = state.get("phase")
    if phase in ("speaking", "pk_speaking"):
        turn = state.get("turn")
        return turn if turn and turn != "user" else None
    if phase in ("voting", "pk_voting"):
        eligible = state.get("eligible_voters", [])
        votes = state.get("votes", {})
        if "user" in eligible and "user" not in votes:
            return None
        for p in eligible:
            if p != "user" and p not in votes:
                return p
    return None


def end_early(state: dict):
    if state.get("phase") == "game_over":
        return
    state["phase"] = "game_over"
    state["turn"] = None
    state["winner_side"] = None
    state["winners"] = []
    state["end_reason"] = "提前结束并揭晓词牌"
    state["pk_candidates"] = []
    state["eligible_voters"] = []
    state["votes"] = {}
    state["updated_at"] = time.time()


def view(state: dict, player: str = "user") -> dict:
    """Strictly isolate secret words, roles, and unrevealed votes per player."""
    is_over = state.get("phase") == "game_over"
    phase = state.get("phase")
    eligible = list(state.get("eligible_voters", []))
    votes = state.get("votes", {})
    can_vote = phase in ("voting", "pk_voting") and player in eligible and player not in votes

    public = {
        "id": state["id"],
        "revision": state["revision"],
        "players": list(state["players"]),
        "alive": list(state["alive"]),
        "eliminated": list(state.get("eliminated", [])),
        "round": state["round"],
        "phase": phase,
        "speak_order": list(state.get("speak_order", [])),
        "speak_index": state.get("speak_index", 0),
        "turn": state.get("turn"),
        "pk_candidates": list(state.get("pk_candidates", [])),
        "eligible_voters": eligible,
        "voted_players": [p for p in eligible if p in votes],
        "your_vote": dict(votes[player]) if player in votes else None,
        "legal_targets": legal_vote_targets(state, player) if can_vote else [],
        "pending_ai": next_pending_ai(state),
        "speeches": [dict(s) for s in state.get("speeches", [])],
        "vote_history": list(state.get("vote_history", [])),
        "category": state.get("category", "all"),
        "selected_category": state.get("selected_category", "all"),
        "with_blank": bool(state.get("with_blank")),
        "your_word": state["words"].get(player, ""),
        "your_is_blank": state["roles"].get(player) == "blank",
        "your_role": state["roles"].get(player) if is_over else ("blank" if state["roles"].get(player) == "blank" else None),
        "reveal": None,
        "created_at": state.get("created_at"),
        "updated_at": state.get("updated_at"),
    }
    if is_over:
        public["reveal"] = {
            "civilian_word": state["civilian_word"],
            "undercover_word": state["undercover_word"],
            "roles": dict(state["roles"]),
            "words": dict(state["words"]),
            "winner_side": state.get("winner_side"),
            "winners": list(state.get("winners", [])),
            "end_reason": state.get("end_reason", ""),
        }
    return public
