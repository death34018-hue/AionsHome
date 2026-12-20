"""Physical spare-phone Xiaohongshu automation engine (strictly zero web-login)."""

from __future__ import annotations

import asyncio
import hashlib
import random
import re
import time
from typing import Any

import phone_adb
from phone_adb import UiNode

XHS_PACKAGE = "com.xingin.xhs"
ALLOWED_PACKAGES = frozenset({XHS_PACKAGE})

_DISMISS_LABELS = ("稍后再说", "以后再说", "跳过", "我知道了", "暂不开启", "关闭", "取消")
_LOGIN_WALL_TOKENS = ("手机号登录", "一键登录", "登录/注册", "短信验证码登录", "密码登录", "登录后查看更多")

_FEED_CARD_RE = re.compile(
    r"^(笔记|视频)[,\s]+(?:(你的关注|互相关注)[,\s]+)?(.+?)[,\s]+来自\s*(.+?)[,\s]+([0-9.]+万?\s*赞.*)$"
)
_FEED_CARD_LOOSE_RE = re.compile(r"^(笔记|视频)[,\s]+(?:(你的关注|互相关注)[,\s]+)?(.+)$")
_RED_ID_RE = re.compile(r"小红书号[:：]\s*([A-Za-z0-9_.-]+)")
_COMMENT_META_RE = re.compile(r"(?:刚刚|前天|\d+\s*(?:秒|分钟|小时|天)前|\d{1,2}-\d{1,2}|今天|昨天).*回复")
_MENTION_TIME_RE = re.compile(
    r"^(?:刚刚|今天|昨天|前天|\d+\s*(?:秒|分钟|小时|天)前|\d{1,2}-\d{1,2}|\d{4}-\d{1,2}-\d{1,2}|\d{1,2}月\d{1,2}日|(?:今天|昨天|前天)?\s*\d{1,2}:\d{2})$"
)
_LIKES_COUNT_RE = re.compile(r"(?:已?点赞|赞)\s*([0-9.]+万?)")
_COMMENTS_TOTAL_RE = re.compile(r"共\s*(\d+)\s*条评论")
_FOLLOWING_COUNT_RE = re.compile(r"^(\d+)\s*关注$")
_DATE_META_RE = re.compile(r"^(?:\d{1,2}月\d{1,2}日|\d{4}-\d{1,2}-\d{1,2}|昨天|今天)$")
_MENTION_ACTION_HINTS = ("回复了", "评论了", "@了你", "提到", "赞了你的评论")
_PROVINCE_NAMES = {
    "北京", "上海", "广东", "浙江", "江苏", "四川", "湖北", "湖南", "山东", "河南",
    "福建", "安徽", "河北", "陕西", "辽宁", "黑龙江", "吉林", "重庆", "天津", "云南",
    "贵州", "广西", "山西", "江西", "海南", "甘肃", "青海", "宁夏", "新疆", "西藏",
    "内蒙古", "台湾", "香港", "澳门",
}
_BADGE_TEXTS = frozenset({
    "回复",
    "赞",
    "作者",
    "你的好友",
    "你的关注",
    "互关",
    "互相关注",
    "回关",
    "首评",
    "置顶评论",
    "作者赞过",
    "神评",
})
_UI_NOISE_TEXTS = {
    "关注",
    "已关注",
    "互相关注",
    "立即关注",
    "精选视频",
    "去看看",
    "可能含AI生成内容",
    "猜你想搜",
    "ai画风参考",
    "不喜欢",
    "作者",
    "赞",
    "说点什么...",
    "爱评论的人运气都不差",
    "展开更多回复",
    "留下你的想法吧",
    "赞和收藏",
} | _BADGE_TEXTS


def _find_node(
    nodes: list[UiNode],
    *,
    exact_labels: tuple[str, ...] = (),
    prefix_labels: tuple[str, ...] = (),
    contains_labels: tuple[str, ...] = (),
    min_x: int | None = None,
    min_y: int | None = None,
    max_y: int | None = None,
    require_clickable: bool = False,
) -> UiNode | None:
    for node in nodes:
        if require_clickable and not node.clickable:
            continue
        cx, cy = node.center
        if min_x is not None and cx < min_x:
            continue
        if min_y is not None and cy < min_y:
            continue
        if max_y is not None and cy > max_y:
            continue
        candidates = [v for v in (node.text, node.content_desc) if v]
        if not candidates:
            continue
        if exact_labels and any(c in exact_labels for c in candidates):
            return node
        if prefix_labels and any(c.startswith(p) for c in candidates for p in prefix_labels):
            return node
        if contains_labels and any(sub in c for c in candidates for sub in contains_labels):
            return node
    return None


def _is_login_wall(nodes: list[UiNode]) -> bool:
    for node in nodes:
        for val in (node.text, node.content_desc):
            if val and any(tok in val for tok in _LOGIN_WALL_TOKENS):
                return True
    return False


def find_dismiss_popup_node(nodes: list[UiNode]) -> UiNode | None:
    """Identify safe dismiss buttons on transient dialogs without ever accepting installs/logins."""
    return _find_node(nodes, exact_labels=_DISMISS_LABELS)


def parse_me_profile(nodes: list[UiNode]) -> dict[str, Any]:
    """Parse Xiaohongshu 'Me' page UI nodes into login status, nickname, and red_id."""
    red_id = ""
    nickname = ""
    following_count = ""

    for node in nodes:
        if node.content_desc.startswith("头像,"):
            nickname = node.content_desc.split(",", 1)[1].strip()
        if node.text:
            m = _RED_ID_RE.search(node.text)
            if m:
                red_id = m.group(1).strip()
        if node.content_desc:
            fm = _FOLLOWING_COUNT_RE.match(node.content_desc)
            if fm:
                following_count = fm.group(1)

    if not nickname and red_id:
        for node in nodes:
            if (
                node.text
                and "小红书号" not in node.text
                and node.bounds[1] >= 250
                and node.bounds[3] <= 500
                and node.bounds[0] >= 250
            ):
                nickname = node.text.strip()
                break

    has_edit_profile = _find_node(nodes, exact_labels=("编辑主页",)) is not None
    logged_in = bool((red_id or nickname or has_edit_profile) and not _is_login_wall(nodes))
    return {
        "logged_in": logged_in,
        "nickname": nickname if logged_in else "",
        "red_id": red_id if logged_in else "",
        "user_id": red_id if logged_in else "",
        "following_count": following_count,
    }


def _card_note_id(title: str, author: str) -> str:
    digest = hashlib.sha1(f"{title.strip()}|{author.strip()}".encode("utf-8")).hexdigest()[:16]
    return f"phone_{digest}"


def _box_contains(outer: tuple[int, int, int, int], inner: tuple[int, int, int, int]) -> bool:
    return (
        inner[0] >= outer[0] - 8
        and inner[1] >= outer[1] - 8
        and inner[2] <= outer[2] + 8
        and inner[3] <= outer[3] + 8
    )


def parse_feed_cards(nodes: list[UiNode]) -> list[dict[str, Any]]:
    """Parse visible two-column waterfall note cards from Xiaohongshu feed or profile grids."""
    pinned_boxes = [n.bounds for n in nodes if n.text == "置顶"]
    cards: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for node in nodes:
        cd = node.content_desc
        if not cd or not (cd.startswith("笔记") or cd.startswith("视频")):
            continue
        x1, y1, x2, y2 = node.bounds
        if (x2 - x1) < 260 or (y2 - y1) < 260 or y1 < 220 or y2 > 2490:
            continue

        note_type = "video" if cd.startswith("视频") else "normal"
        is_following = False
        title = ""
        author = ""
        likes = "0"

        m = _FEED_CARD_RE.match(cd)
        if m:
            is_following = bool(m.group(2))
            title = (m.group(3) or "").strip(" ,，")
            author = (m.group(4) or "").strip(" ,，")
            likes_raw = (m.group(5) or "").strip()
            likes = re.sub(r"[，,\s]*\d*阅读.*$", "", likes_raw).replace("赞", "").strip() or "0"
        else:
            lm = _FEED_CARD_LOOSE_RE.match(cd)
            if not lm:
                continue
            is_following = bool(lm.group(2))
            rest = (lm.group(3) or "").strip(" ,，")
            if "来自" in rest:
                title, author = rest.rsplit("来自", 1)
                title = title.strip(" ,，")
                author = author.strip(" ,，")
            else:
                title = rest

        if not title:
            continue
        nid = _card_note_id(title, author)
        if nid in seen_ids:
            continue
        seen_ids.add(nid)

        is_pinned = any(_box_contains(node.bounds, pb) for pb in pinned_boxes)
        tap_x = (x1 + x2) // 2
        tap_y = y1 + max(80, int((y2 - y1) * 0.38))
        cards.append(
            {
                "note_id": nid,
                "title": title,
                "author": author,
                "likes": likes,
                "type": note_type,
                "is_following": is_following,
                "is_pinned": is_pinned,
                "bounds": list(node.bounds),
                "tap": [tap_x, tap_y],
            }
        )
    return cards


def find_search_button(nodes: list[UiNode]) -> UiNode | None:
    """Locate the top-right search icon button on Xiaohongshu Home Discover screen."""
    return (
        _find_node(nodes, exact_labels=("搜索",), max_y=340, min_x=880)
        or _find_node(nodes, contains_labels=("搜索",), max_y=340, min_x=880)
    )


_SEARCH_NOISE_TEXTS = {
    "全部",
    "用户",
    "商品",
    "图片",
    "视频",
    "问点点",
    "进店",
    "广告",
    "赞助",
    "搜索后支持下拉刷新",
    "置顶",
}
_SEARCH_COUNT_OR_DATE_RE = re.compile(
    r"^(?:\d+(?:\.\d+)?万?|\d{1,2}-\d{1,2}|\d{4}-\d{1,2}-\d{1,2}|刚刚|今天|昨天|前天|\d+\s*(?:秒|分钟|小时|天)前)$"
)


def parse_search_cards(nodes: list[UiNode]) -> list[dict[str, Any]]:
    """Parse two-column Xiaohongshu search result cards into feed card dicts."""
    direct = parse_feed_cards(nodes)
    if direct:
        return direct

    left_nodes: list[UiNode] = []
    right_nodes: list[UiNode] = []
    for node in nodes:
        txt = node.text.strip()
        if not txt or txt in _UI_NOISE_TEXTS:
            continue
        x1, y1, x2, y2 = node.bounds
        if y1 < 420 or y2 > 2460:
            continue
        if x1 < 500 and x2 > 700:
            continue
        if x2 <= 615:
            left_nodes.append(node)
        elif x1 >= 585:
            right_nodes.append(node)

    cards: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for col_nodes in (
        sorted(left_nodes, key=lambda n: (n.bounds[1], n.bounds[0])),
        sorted(right_nodes, key=lambda n: (n.bounds[1], n.bounds[0])),
    ):
        for idx, title_node in enumerate(col_nodes):
            title = re.sub(r"\s+", " ", title_node.text).strip()
            if (
                title_node.clickable
                or len(title) < 4
                or title_node.width < 180
                or title in _SEARCH_NOISE_TEXTS
                or _SEARCH_COUNT_OR_DATE_RE.match(title)
                or "¥" in title
                or "已售" in title
            ):
                continue

            author_node: UiNode | None = None
            for cand in col_nodes[idx + 1:]:
                gap = cand.bounds[1] - title_node.bounds[3]
                if gap < 0:
                    continue
                if gap > 120:
                    break
                cand_txt = cand.text.strip()
                if (
                    not cand_txt
                    or cand_txt in _SEARCH_NOISE_TEXTS
                    or _SEARCH_COUNT_OR_DATE_RE.match(cand_txt)
                    or "¥" in cand_txt
                    or "已售" in cand_txt
                ):
                    continue
                if cand.clickable or cand.bounds[0] >= title_node.bounds[0] + 35:
                    author_node = cand
                    break

            if not author_node:
                continue

            has_shop_marker = any(
                (title_node.bounds[1] - 60 <= n.bounds[1] <= author_node.bounds[3] + 80)
                and (
                    n.text.strip() in {"进店", "广告", "赞助"}
                    or "¥" in n.text
                    or "已售" in n.text
                )
                for n in col_nodes
            )
            if has_shop_marker:
                continue

            author = author_node.text.strip()
            likes = "0"
            for cand in col_nodes:
                if cand is author_node:
                    continue
                if (
                    abs(cand.bounds[1] - author_node.bounds[1]) <= 65
                    and cand.bounds[0] > author_node.bounds[2]
                    and re.match(r"^\d+(?:\.\d+)?万?$", cand.text.strip())
                ):
                    likes = cand.text.strip()
                    break

            nid = _card_note_id(title, author)
            if nid in seen_ids:
                continue
            seen_ids.add(nid)
            cards.append(
                {
                    "note_id": nid,
                    "title": title,
                    "author": author,
                    "likes": likes,
                    "type": "normal",
                    "is_following": False,
                    "is_pinned": False,
                    "bounds": list(title_node.bounds),
                    "tap": list(title_node.center),
                }
            )
    return cards


def find_like_button_state(nodes: list[UiNode]) -> tuple[UiNode | None, bool]:
    """Locate the bottom like button on a note detail page and return (node, already_liked)."""
    for node in nodes:
        if node.bounds[1] < 2350:
            continue
        cd = node.content_desc
        if cd and (cd.startswith("点赞") or cd.startswith("已点赞") or cd.startswith("赞")):
            already = ("已点赞" in cd) or ("取消赞" in cd) or node.selected
            return node, already
    return None, False


def find_share_button(nodes: list[UiNode]) -> UiNode | None:
    """Locate the top-right share / more-options button on a note detail page."""
    for node in nodes:
        if node.resource_id.endswith("moreOperateIV"):
            return node
    by_label = _find_node(nodes, contains_labels=("分享",), max_y=320, min_x=900)
    if by_label:
        return by_label
    for node in nodes:
        if node.clickable and node.bounds[0] >= 1020 and node.bounds[1] >= 120 and node.bounds[3] <= 310:
            return node
    return None


def parse_note_detail(
    nodes: list[UiNode],
    *,
    fallback_title: str = "",
    fallback_author: str = "",
    fallback_likes: str = "0",
    fallback_note_type: str = "normal",
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Extract note author, title, body, likes, and visible comments from detail UI nodes."""
    author = fallback_author
    likes = fallback_likes or "0"
    note_type = fallback_note_type or "normal"
    image_count = 0

    for node in nodes:
        if node.resource_id.endswith("nickNameTV") and node.text:
            author = node.text.strip()
        if node.content_desc.startswith("图片,"):
            cm = re.search(r"共\s*(\d+)\s*张", node.content_desc)
            if cm:
                image_count = max(image_count, int(cm.group(1)))
        if node.content_desc and node.bounds[1] >= 2350:
            lm = _LIKES_COUNT_RE.search(node.content_desc)
            if lm:
                likes = lm.group(1)
        if "视频" in node.content_desc and node.bounds[1] >= 250 and node.bounds[3] <= 2000:
            note_type = "video"

    comments_anchor_y = 2460
    for node in nodes:
        if node.text and _COMMENTS_TOTAL_RE.search(node.text):
            comments_anchor_y = min(comments_anchor_y, node.bounds[1])

    body_candidates: list[tuple[int, str]] = []
    comment_nodes: list[UiNode] = []
    for node in nodes:
        y1 = node.bounds[1]
        if y1 < 270 or y1 >= 2460:
            continue
        t = node.text.strip()
        if not t:
            continue
        if y1 < comments_anchor_y:
            if (
                t == author
                or t in _UI_NOISE_TEXTS
                or _DATE_META_RE.match(t)
                or (len(t) <= 3 and t in _PROVINCE_NAMES)
                or re.match(r"^\d+/\d+$", t)
            ):
                continue
            body_candidates.append((y1, t))
        elif y1 > comments_anchor_y + 40:
            comment_nodes.append(node)

    body_candidates.sort(key=lambda item: item[0])
    ordered_body: list[str] = []
    for _, text_val in body_candidates:
        if not ordered_body or ordered_body[-1] != text_val:
            ordered_body.append(text_val)

    title = fallback_title
    desc = ""
    if ordered_body:
        if not title or ordered_body[0] == title or title in ordered_body[0]:
            title = ordered_body[0]
            desc = "\n".join(ordered_body[1:]).strip()
        else:
            desc = "\n".join(ordered_body).strip()

    comments: list[dict[str, Any]] = []
    pending_texts: list[str] = []
    for node in sorted(comment_nodes, key=lambda n: (n.bounds[1], n.bounds[0])):
        t = node.text.strip()
        if not t or t in _UI_NOISE_TEXTS or t.startswith("展开 "):
            continue
        if _COMMENT_META_RE.search(t):
            if len(pending_texts) >= 2:
                comments.append(
                    {
                        "author": pending_texts[-2],
                        "content": pending_texts[-1],
                        "likes": "0",
                        "tap_y": node.bounds[1] - 30,
                    }
                )
            pending_texts.clear()
        elif t.isdigit() and comments and comments[-1]["likes"] == "0" and not pending_texts:
            comments[-1]["likes"] = t
        else:
            pending_texts.append(t)

    detail = {
        "title": (title or "小红书笔记")[:120],
        "author": author,
        "desc": desc[:1400],
        "likes": likes,
        "note_type": note_type,
        "image_count": image_count,
    }
    return detail, comments


def _nickname_matches(candidate: str, target_nickname: str) -> bool:
    cand = (candidate or "").strip().lower()
    target = (target_nickname or "").strip().lower()
    if not target:
        return True
    if not cand:
        return False
    if cand == target:
        return True
    if ":" not in target and "：" not in target and (":" in cand or "：" in cand):
        return False
    if not target.startswith("@") and cand.startswith("@"):
        return False
    if cand.endswith(("...", "…")):
        prefix = cand.rstrip(".…").strip()
        return len(prefix) >= 3 and target.startswith(prefix)
    if target in cand:
        extra_punct = any(ch in cand and ch not in target for ch in "。！？!?")
        return not extra_punct and len(cand) <= max(len(target) + 12, 24)
    return len(cand) >= 4 and target.startswith(cand)


def parse_comment_mentions(
    nodes: list[UiNode],
    *,
    target_nickname: str = "",
) -> list[dict[str, Any]]:
    """Parse notification cards from Xiaohongshu '收到的评论和@' page, strictly whitelisting target_nickname."""
    if _find_node(nodes, contains_labels=("暂无消息",)):
        return []

    rows: list[UiNode] = []
    for node in nodes:
        if node.bounds[1] < 240 or node.bounds[3] > 2520:
            continue
        if node.clickable and node.width >= 700 and node.height >= 120:
            rows.append(node)

    # Fallback: group texts by horizontal bands if container nodes are non-clickable
    items: list[dict[str, Any]] = []
    seen_mids: set[str] = set()
    for row in rows:
        inner_texts = [
            n.text.strip()
            for n in sorted(nodes, key=lambda item: (item.bounds[1], item.bounds[0]))
            if n.text and _box_contains(row.bounds, n.bounds)
        ]
        if not inner_texts and row.content_desc:
            inner_texts = [p.strip() for p in re.split(r"[，,]+", row.content_desc) if p.strip()]
        if not inner_texts:
            continue

        action_idx = next((i for i, t in enumerate(inner_texts) if any(h in t for h in _MENTION_ACTION_HINTS)), -1)
        action_label = inner_texts[action_idx] if action_idx >= 0 else "评论 / @"
        header_slice = inner_texts[:action_idx] if action_idx > 0 else inner_texts[:1]
        header_candidates = [
            t
            for t in header_slice
            if t not in _BADGE_TEXTS and t not in _UI_NOISE_TEXTS and not _MENTION_TIME_RE.match(t)
        ]
        sender_name = header_candidates[0] if header_candidates else inner_texts[0]

        if action_idx < 0 and not (target_nickname and _nickname_matches(sender_name, target_nickname)):
            continue
        if target_nickname and not _nickname_matches(sender_name, target_nickname):
            continue

        body_parts = [
            t
            for t in inner_texts
            if t != sender_name
            and t != action_label
            and t not in _BADGE_TEXTS
            and t not in _UI_NOISE_TEXTS
            and not _MENTION_TIME_RE.match(t)
        ]
        content_text = body_parts[0] if body_parts else " ".join(inner_texts)
        note_title = body_parts[1] if len(body_parts) > 1 else ""
        mid = "phone_at_" + hashlib.sha1(f"{sender_name}|{action_label}|{content_text}".encode("utf-8")).hexdigest()[:16]
        if mid in seen_mids:
            continue
        seen_mids.add(mid)

        items.append(
            {
                "message_id": mid,
                "type": "comment/comment" if "回复" in action_label else "comment/@",
                "title": action_label,
                "time": int(time.time()),
                "sender": {"user_id": "", "nickname": sender_name},
                "note": {"note_id": "", "title": note_title or sender_name, "author": sender_name},
                "comment": {"comment_id": mid, "content": content_text},
                "tap": list(row.center),
                "handled_by": [],
            }
        )

    if not items and not rows and target_nickname:
        # Loose fallback if XHS collapsed row container without clickable flag
        for node in nodes:
            if node.bounds[1] < 240 or node.bounds[3] > 2520:
                continue
            val = node.text or node.content_desc
            if val and _nickname_matches(val, target_nickname):
                mid = "phone_at_" + hashlib.sha1(val.encode("utf-8")).hexdigest()[:16]
                if mid not in seen_mids:
                    seen_mids.add(mid)
                    items.append(
                        {
                            "message_id": mid,
                            "type": "comment/@",
                            "title": "互动提醒",
                            "time": int(time.time()),
                            "sender": {"user_id": "", "nickname": target_nickname},
                            "note": {"note_id": "", "title": val[:60], "author": target_nickname},
                            "comment": {"comment_id": mid, "content": val},
                            "tap": list(node.center),
                            "handled_by": [],
                        }
                    )
    return items


def _safe_comment_tap_point(node: UiNode) -> tuple[int, int]:
    """Return a safe tap point inside a comment node, avoiding left @mentions and search links."""
    if node.width >= 500 and ("@" in node.text or node.height >= 90):
        x = min(node.bounds[2] - 48, max(node.center[0] + 180, int(node.bounds[0] + node.width * 0.78)))
        y = max(node.bounds[1] + 24, node.bounds[3] - 24)
        return (x, y)
    return node.center


def _find_target_comment_nodes(
    nodes: list[UiNode],
    *,
    target_nickname: str = "",
    comment_content: str = "",
) -> tuple[UiNode | None, UiNode | None, list[UiNode]]:
    """Locate target (body_node, author_node, all_candidates) in the comment section."""
    min_y = 320
    for node in nodes:
        if node.text and _COMMENTS_TOTAL_RE.search(node.text):
            min_y = max(min_y, node.bounds[3])

    raw_needle = re.sub(r"\s+", " ", (comment_content or "")).strip()
    if raw_needle and (_MENTION_TIME_RE.match(raw_needle) or raw_needle in _BADGE_TEXTS or raw_needle in _UI_NOISE_TEXTS):
        raw_needle = ""
    short_needle = raw_needle[:14] if len(raw_needle) >= 12 else ""

    comment_candidates: list[UiNode] = []
    for node in sorted(nodes, key=lambda n: (n.bounds[1], n.bounds[0])):
        if node.bounds[1] < min_y or node.bounds[3] > 2430:
            continue
        if node.resource_id.endswith("nickNameTV"):
            continue
        txt = node.text.strip()
        if not txt or txt in _BADGE_TEXTS or txt in _UI_NOISE_TEXTS or _MENTION_TIME_RE.match(txt):
            continue
        comment_candidates.append(node)

    author_nodes = [
        n for n in comment_candidates
        if target_nickname and _nickname_matches(n.text.strip(), target_nickname)
    ]

    if raw_needle:
        matched_nodes: list[UiNode] = []
        for node in comment_candidates:
            if node in author_nodes:
                continue
            norm_txt = re.sub(r"\s+", " ", node.text).strip()
            if (
                raw_needle in norm_txt
                or (short_needle and short_needle in norm_txt)
                or (len(norm_txt) >= 6 and norm_txt in raw_needle)
            ):
                matched_nodes.append(node)
        if matched_nodes:
            for cand in matched_nodes:
                near_author = next((a for a in author_nodes if 0 <= cand.bounds[1] - a.bounds[1] <= 220), None)
                if near_author is not None:
                    return cand, near_author, comment_candidates
            return matched_nodes[0], (author_nodes[0] if author_nodes else None), comment_candidates

    for author_node in author_nodes:
        for cand in comment_candidates:
            if cand is author_node:
                continue
            if cand.bounds[1] < author_node.bounds[3] - 10:
                continue
            if author_node.bounds[3] - 10 <= cand.bounds[1] <= author_node.bounds[3] + 220:
                txt = cand.text.strip()
                if txt in _BADGE_TEXTS or txt in _UI_NOISE_TEXTS or _COMMENT_META_RE.search(txt):
                    continue
                return cand, author_node, comment_candidates
        return None, author_node, comment_candidates

    return None, None, comment_candidates


def find_target_comment_tap_point(
    nodes: list[UiNode],
    *,
    target_nickname: str = "",
    comment_content: str = "",
) -> tuple[int, int] | None:
    """Locate the comment body tap coordinate for threaded reply, never tapping the author link."""
    body_node, author_node, _ = _find_target_comment_nodes(
        nodes,
        target_nickname=target_nickname,
        comment_content=comment_content,
    )
    if body_node is not None:
        return _safe_comment_tap_point(body_node)
    if author_node is not None:
        return (max(420, author_node.center[0]), min(2360, author_node.bounds[3] + 45))
    return None


def find_target_comment_tap_points(
    nodes: list[UiNode],
    *,
    target_nickname: str = "",
    comment_content: str = "",
) -> list[tuple[int, int]]:
    """Return up to 3 ordered, deduplicated reply tap candidates (safe zone, center, meta row)."""
    body_node, author_node, candidates = _find_target_comment_nodes(
        nodes,
        target_nickname=target_nickname,
        comment_content=comment_content,
    )
    points: list[tuple[int, int]] = []
    if body_node is not None:
        points.append(_safe_comment_tap_point(body_node))
        cx, cy = body_node.center
        if all(abs(cx - px) + abs(cy - py) > 40 for px, py in points):
            points.append((cx, cy))
    elif author_node is not None:
        points.append((max(420, author_node.center[0]), min(2360, author_node.bounds[3] + 45)))

    anchor = body_node or author_node
    if anchor is not None:
        for cand in candidates:
            if cand.bounds[1] >= anchor.bounds[3] - 10 and cand.bounds[1] <= anchor.bounds[3] + 180:
                if _COMMENT_META_RE.search(cand.text.strip()):
                    mx = min(cand.bounds[2] - 60, max(360, cand.bounds[0] + 260))
                    my = cand.center[1]
                    if all(abs(mx - px) + abs(my - py) > 30 for px, py in points):
                        points.append((mx, my))
                    break

    return points[:3]


def parse_mentions_preview(nodes: list[UiNode]) -> list[dict[str, Any]]:
    """Parse outer 'Messages' tab summary items (read-only fallback)."""
    items: list[dict[str, Any]] = []
    for node in nodes:
        cd = node.content_desc
        if not cd or not node.clickable:
            continue
        if cd in ("首页", "市集", "发布", "我", "创建按钮", "赞和收藏按钮", "新增关注按钮", "评论和@按钮"):
            continue
        if cd.startswith("消息"):
            continue
        parts = [p.strip() for p in cd.split("，") if p.strip()]
        sender_name = parts[0] if parts else "互动提醒"
        body = " ".join(parts[1:]) if len(parts) > 1 else cd
        mid = hashlib.sha1(cd.encode("utf-8")).hexdigest()[:16]
        items.append(
            {
                "message_id": f"phone_msg_{mid}",
                "type": "phone_message",
                "title": "消息提醒",
                "time": int(time.time()),
                "sender": {"user_id": "", "nickname": sender_name},
                "note": {"note_id": "", "title": sender_name, "author": sender_name},
                "comment": {"comment_id": "", "content": body},
                "tap": list(node.center),
                "handled_by": [],
            }
        )
    return items


async def _human_sleep(
    base_seconds: float,
    *,
    low_ratio: float = 0.8,
    high_ratio: float = 1.45,
    min_seconds: float = 0.35,
) -> None:
    """Sleep with randomized jitter so UI navigation cadence looks natural."""
    delay = max(min_seconds, random.uniform(base_seconds * low_ratio, base_seconds * high_ratio))
    await asyncio.sleep(delay)


async def _dismiss_popups(serial: str, nodes: list[UiNode], *, use_libusb: bool) -> list[UiNode]:
    current = nodes
    for _ in range(3):
        btn = find_dismiss_popup_node(current)
        if not btn:
            break
        await phone_adb.tap(serial, *btn.center, use_libusb=use_libusb)
        await _human_sleep(1.0)
        current = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)
    return current


async def _open_xhs_ready(serial: str, *, use_libusb: bool) -> list[UiNode]:
    await phone_adb.ensure_awake_unlocked(serial, use_libusb=use_libusb)
    await phone_adb.launch_app(
        serial,
        XHS_PACKAGE,
        allowed_packages=ALLOWED_PACKAGES,
        use_libusb=use_libusb,
    )
    await _human_sleep(3.5, low_ratio=0.85, high_ratio=1.35)
    nodes = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)
    nodes = await _dismiss_popups(serial, nodes, use_libusb=use_libusb)
    if _is_login_wall(nodes):
        raise RuntimeError("备用机上的小红书尚未登录（遇到登录弹窗），请先在手机端手动登录后再试")
    return nodes


async def _ensure_root_tabs(serial: str, nodes: list[UiNode], *, use_libusb: bool) -> list[UiNode]:
    """Press Back up to 4 times until the bottom tab bar (首页 / 我) is visible."""
    current = nodes
    for _ in range(4):
        if _find_node(current, exact_labels=("首页", "我"), min_y=2450, require_clickable=True):
            return current
        await phone_adb.press_back(serial, use_libusb=use_libusb)
        await _human_sleep(1.0)
        current = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)
        current = await _dismiss_popups(serial, current, use_libusb=use_libusb)
    return current


async def _ensure_home_discover(serial: str, nodes: list[UiNode], *, use_libusb: bool) -> list[UiNode]:
    current = await _ensure_root_tabs(serial, nodes, use_libusb=use_libusb)
    home_tab = _find_node(current, exact_labels=("首页",), min_y=2450, require_clickable=True)
    if home_tab:
        if not home_tab.selected:
            await phone_adb.tap(serial, *home_tab.center, use_libusb=use_libusb)
            await _human_sleep(1.5)
            current = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)
            current = await _dismiss_popups(serial, current, use_libusb=use_libusb)
        discover_tab = _find_node(current, exact_labels=("发现",), max_y=320, require_clickable=True)
        if discover_tab and not discover_tab.selected:
            await phone_adb.tap(serial, *discover_tab.center, use_libusb=use_libusb)
            await _human_sleep(1.5)
            current = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)
    return current


async def _extract_current_note_share_url(
    serial: str,
    detail_nodes: list[UiNode],
    *,
    use_libusb: bool,
) -> str:
    """Tap Share -> Copy Link on the open note detail screen and read the real URL via PhoneBridge."""
    import xhs_lite

    share_btn = find_share_button(detail_nodes)
    if not share_btn:
        return ""
    await phone_adb.tap(serial, *share_btn.center, use_libusb=use_libusb)
    await _human_sleep(1.4)
    sheet_nodes = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)
    copy_btn = _find_node(sheet_nodes, exact_labels=("复制链接",)) or _find_node(sheet_nodes, contains_labels=("复制链接",))
    if not copy_btn:
        await phone_adb.press_back(serial, use_libusb=use_libusb)
        return ""

    await phone_adb.tap(serial, *copy_btn.center, use_libusb=use_libusb)
    await _human_sleep(0.8)
    clip = await phone_adb.get_clipboard_text(serial, use_libusb=use_libusb)
    if not clip:
        # Cold-start IME fallback: briefly focus the comment box so Android grants IME clipboard access
        cmt_box = _find_node(detail_nodes, contains_labels=("说点什么", "评论框"), min_y=2350)
        if cmt_box:
            await phone_adb.tap(serial, *cmt_box.center, use_libusb=use_libusb)
            await _human_sleep(0.8)
            clip = await phone_adb.get_clipboard_text(serial, use_libusb=use_libusb)
            await phone_adb.press_back(serial, use_libusb=use_libusb)
    urls = xhs_lite.extract_xhs_urls(clip, limit=1)
    return urls[0] if urls else ""


async def _post_comment_on_open_note(
    serial: str,
    detail_nodes: list[UiNode],
    comment_text: str,
    *,
    target_reply_y: int | None = None,
    target_reply_point: tuple[int, int] | None = None,
    fallback_reply_points: list[tuple[int, int]] | None = None,
    allow_top_level_fallback: bool = True,
    use_libusb: bool,
) -> bool:
    """Tap comment trigger (or target comment body), enter UTF-8 Chinese text, and tap Send."""
    text = (comment_text or "").strip()
    if not text:
        return False

    reply_pt = target_reply_point
    if reply_pt is None and target_reply_y is not None:
        reply_pt = (420, target_reply_y)

    candidates: list[tuple[int, int]] = []
    for pt in [reply_pt, *(fallback_reply_points or [])]:
        if pt is None:
            continue
        px, py = int(pt[0]), int(pt[1])
        if 40 <= px <= 1160 and 320 <= py <= 2400 and (px, py) not in candidates:
            candidates.append((px, py))

    opened = False
    box_nodes: list[UiNode] = []
    for px, py in candidates:
        await phone_adb.tap(serial, px, py, use_libusb=use_libusb)
        await _human_sleep(1.2)
        box_nodes = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)
        if _find_node(box_nodes, exact_labels=("发送",)):
            opened = True
            break
        popup_reply = _find_node(box_nodes, exact_labels=("回复",), min_y=300, max_y=2350)
        if popup_reply:
            await phone_adb.tap(serial, *popup_reply.center, use_libusb=use_libusb)
            await _human_sleep(1.0)
            box_nodes = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)
            if _find_node(box_nodes, exact_labels=("发送",)):
                opened = True
                break
        # Only press Back if the tap navigated away from the note detail screen.
        still_on_detail = _find_node(box_nodes, contains_labels=("说点什么", "评论框"), min_y=2350) is not None
        if not still_on_detail:
            await phone_adb.press_back(serial, use_libusb=use_libusb)
            await _human_sleep(0.6)

    if not opened:
        if not allow_top_level_fallback:
            return False
        cmt_box = _find_node(detail_nodes, contains_labels=("说点什么", "评论框"), min_y=2350)
        if not cmt_box:
            return False
        await phone_adb.tap(serial, *cmt_box.center, use_libusb=use_libusb)
        await _human_sleep(1.2)
        box_nodes = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)

    send_btn = _find_node(box_nodes, exact_labels=("发送",))
    if not send_btn:
        return False

    ok = await phone_adb.input_text_unicode(serial, text, use_libusb=use_libusb)
    if not ok:
        await phone_adb.press_back(serial, use_libusb=use_libusb)
        return False
    await _human_sleep(0.9)
    await phone_adb.tap(serial, *send_btn.center, use_libusb=use_libusb)
    await _human_sleep(1.5)
    return True


def _save_screenshot_card_image(jpeg_bytes: bytes, note_id: str) -> dict[str, str]:
    import xhs_lite

    xhs_lite.XHS_CARD_IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    xhs_lite._prune_xhs_image_cache(xhs_lite.XHS_CARD_IMAGES_DIR, max_files=300, max_age_seconds=None)
    filename = f"{note_id}_{int(time.time())}.jpg"
    dest = xhs_lite.XHS_CARD_IMAGES_DIR / filename
    dest.write_bytes(jpeg_bytes)
    return {"type": "image", "url": f"/uploads/xhs-cards/{filename}"}


def _merge_detail_results(
    first_detail: dict[str, Any],
    first_comments: list[dict[str, Any]],
    second_detail: dict[str, Any],
    second_comments: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    desc_parts = [p for p in (first_detail.get("desc"), second_detail.get("desc")) if p]
    merged_desc = desc_parts[0] if desc_parts else ""
    if len(desc_parts) > 1 and desc_parts[1] not in desc_parts[0]:
        merged_desc = f"{desc_parts[0]}\n{desc_parts[1]}"

    merged_detail = {
        "title": second_detail.get("title") or first_detail.get("title") or "小红书笔记",
        "author": first_detail.get("author") or second_detail.get("author") or "",
        "desc": merged_desc[:1400],
        "likes": first_detail.get("likes") or second_detail.get("likes") or "0",
        "note_type": first_detail.get("note_type") or second_detail.get("note_type") or "normal",
    }

    seen_comments: set[tuple[str, str]] = set()
    merged_comments: list[dict[str, Any]] = []
    for item in [*first_comments, *second_comments]:
        key = (str(item.get("author") or ""), str(item.get("content") or ""))
        if key in seen_comments or not key[1]:
            continue
        seen_comments.add(key)
        merged_comments.append(item)
    return merged_detail, merged_comments[:18]


async def check_phone_login(cfg: dict[str, Any]) -> dict[str, Any]:
    """Wake the spare phone, open Xiaohongshu 'Me' tab, and inspect live login state."""
    serial_cfg = str(cfg.get("phone_serial") or "").strip()
    use_libusb = bool(cfg.get("phone_adb_libusb", True))
    return_home = bool(cfg.get("phone_return_home_after", True))

    async with phone_adb.phone_session():
        dev = await phone_adb.resolve_device(serial_cfg, use_libusb=use_libusb)
        serial = dev["serial"]
        try:
            await phone_adb.ensure_awake_unlocked(serial, use_libusb=use_libusb)
            await phone_adb.launch_app(
                serial,
                XHS_PACKAGE,
                allowed_packages=ALLOWED_PACKAGES,
                use_libusb=use_libusb,
            )
            await _human_sleep(3.5, low_ratio=0.85, high_ratio=1.35)
            nodes = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)
            nodes = await _dismiss_popups(serial, nodes, use_libusb=use_libusb)
            if _is_login_wall(nodes):
                return {
                    "logged_in": False,
                    "nickname": "",
                    "user_id": "",
                    "red_id": "",
                    "device_serial": serial,
                    "device_model": dev.get("model") or "",
                    "backend": "phone_adb",
                }
            me_tab = _find_node(nodes, exact_labels=("我",), min_y=2450, require_clickable=True)
            if me_tab:
                await phone_adb.tap(serial, *me_tab.center, use_libusb=use_libusb)
                await _human_sleep(1.8)
                nodes = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)
                nodes = await _dismiss_popups(serial, nodes, use_libusb=use_libusb)
            parsed = parse_me_profile(nodes)
            return {
                **parsed,
                "device_serial": serial,
                "device_model": dev.get("model") or "",
                "backend": "phone_adb",
            }
        finally:
            if return_home:
                try:
                    await phone_adb.press_home(serial, use_libusb=use_libusb)
                except Exception:
                    pass


async def _open_mentions_subpage(serial: str, *, use_libusb: bool) -> list[UiNode]:
    nodes = await _open_xhs_ready(serial, use_libusb=use_libusb)
    nodes = await _ensure_root_tabs(serial, nodes, use_libusb=use_libusb)
    msg_tab = _find_node(nodes, prefix_labels=("消息",), min_y=2450, require_clickable=True)
    if msg_tab:
        await phone_adb.tap(serial, *msg_tab.center, use_libusb=use_libusb)
        await _human_sleep(1.8)
        nodes = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)
    comment_at_btn = _find_node(nodes, contains_labels=("评论和@",), max_y=700)
    if comment_at_btn:
        await phone_adb.tap(serial, *comment_at_btn.center, use_libusb=use_libusb)
        await _human_sleep(1.8)
        nodes = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)
    return nodes


async def check_phone_mentions(cfg: dict[str, Any]) -> dict[str, Any]:
    """Read whitelisted '评论和@' notifications from the physical phone (read-only)."""
    import xhs_lite

    serial_cfg = str(cfg.get("phone_serial") or "").strip()
    use_libusb = bool(cfg.get("phone_adb_libusb", True))
    return_home = bool(cfg.get("phone_return_home_after", True))
    target_nickname = str(cfg.get("target_nickname") or "").strip()

    async with phone_adb.phone_session():
        dev = await phone_adb.resolve_device(serial_cfg, use_libusb=use_libusb)
        serial = dev["serial"]
        try:
            nodes = await _open_mentions_subpage(serial, use_libusb=use_libusb)
            matched = parse_comment_mentions(nodes, target_nickname=target_nickname)
        finally:
            if return_home:
                try:
                    await phone_adb.press_home(serial, use_libusb=use_libusb)
                except Exception:
                    pass

    state = xhs_lite.load_mentions_state()
    processed = state.get("processed") or {}
    enriched = []
    for item in matched[:10]:
        entry = processed.get(item["message_id"]) or {}
        enriched.append(
            {
                **item,
                "handled_by": list(entry.get("handled_by") or []),
                "handled_status": str(entry.get("status") or ""),
            }
        )

    return {
        "account": {
            "nickname": str(cfg.get("logged_in_nickname") or ""),
            "user_id": str(cfg.get("logged_in_user_id") or ""),
            "red_id": str(cfg.get("logged_in_red_id") or ""),
        },
        "unread_count": len(enriched),
        "total_fetched": len(matched),
        "total_matched": len(matched),
        "display_limit": 10,
        "matched": enriched,
        "resolved_target_user_id": str(cfg.get("target_user_id") or ""),
        "backend": "phone_adb",
    }


async def run_phone_mention_reply(
    actor: str,
    cfg: dict[str, Any],
    *,
    message_id: str = "",
    manual: bool = True,
) -> dict[str, Any]:
    """Open '评论和@', enter the whitelisted mention post, read context, and reply in Chinese."""
    import xhs_lite

    started = time.time()
    actor_name = xhs_lite.actor_label(actor)
    target_nickname = str(cfg.get("target_nickname") or "").strip()
    serial_cfg = str(cfg.get("phone_serial") or "").strip()
    use_libusb = bool(cfg.get("phone_adb_libusb", True))
    return_home = bool(cfg.get("phone_return_home_after", True))
    target_mid = str(message_id or "").strip()

    state = xhs_lite.load_mentions_state()
    exclude_ids = set() if target_mid else set(xhs_lite._exclude_ids_for_actor(state, actor, manual=manual))

    async with phone_adb.phone_session():
        dev = await phone_adb.resolve_device(serial_cfg, use_libusb=use_libusb)
        serial = dev["serial"]
        try:
            async with phone_adb.bridge_ime_session(serial, use_libusb=use_libusb):
                mention_nodes = await _open_mentions_subpage(serial, use_libusb=use_libusb)
                matched = parse_comment_mentions(mention_nodes, target_nickname=target_nickname)
                selected = None
                if target_mid:
                    selected = next((m for m in matched if m["message_id"] == target_mid), None)
                if selected is None:
                    selected = next((m for m in matched if m["message_id"] not in exclude_ids), None)

                if not selected:
                    result: dict[str, Any] = {
                        "mode": "mention",
                        "backend": "phone_adb",
                        "actor": actor,
                        "actor_name": actor_name,
                        "status": "no_mentions",
                        "wrote": False,
                        "manual": manual,
                        "mentions_total": len(matched),
                        "matched_count": len(matched),
                        "elapsed_seconds": round(time.time() - started, 2),
                    }
                    xhs_lite.append_log({"created_at": time.time(), **result})
                    return result

                await phone_adb.tap(serial, *selected["tap"], use_libusb=use_libusb)
                await _human_sleep(3.2)
                d1_nodes = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)
                d1, c1 = parse_note_detail(
                    d1_nodes,
                    fallback_title=str(selected["note"].get("title") or ""),
                    fallback_author=str(selected["note"].get("author") or target_nickname),
                )
                image_atts: list[dict[str, str]] = []
                try:
                    jpeg_bytes = await phone_adb.capture_screenshot_jpeg(
                        serial, max_height=1024, quality=80, use_libusb=use_libusb
                    )
                    att = _save_screenshot_card_image(jpeg_bytes, selected["message_id"])
                    if int(cfg.get("max_images_for_prompt", 3) or 0) > 0:
                        image_atts = [att]
                except Exception:
                    pass

                active_nodes = d1_nodes
                target_reply_points = find_target_comment_tap_points(
                    d1_nodes,
                    target_nickname=target_nickname,
                    comment_content=str(selected["comment"].get("content") or ""),
                )
                if not target_reply_points:
                    await phone_adb.swipe(serial, 600, 1800, 600, 750, duration_ms=420, use_libusb=use_libusb)
                    await _human_sleep(1.4)
                    d2_nodes = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)
                    d2, c2 = parse_note_detail(
                        d2_nodes,
                        fallback_title=d1["title"],
                        fallback_author=d1["author"],
                        fallback_likes=d1["likes"],
                        fallback_note_type=d1["note_type"],
                    )
                    detail_note, comments = _merge_detail_results(d1, c1, d2, c2)
                    active_nodes = d2_nodes
                    target_reply_points = find_target_comment_tap_points(
                        d2_nodes,
                        target_nickname=target_nickname,
                        comment_content=str(selected["comment"].get("content") or ""),
                    )
                else:
                    detail_note, comments = d1, c1

                decision = await xhs_lite._ask_actor_mention_decision(
                    actor,
                    selected,
                    detail_note,
                    comments,
                    cfg,
                    image_attachments=image_atts,
                )
                action = str(decision.get("action") or "observe").strip().lower()
                if action not in {"reply", "comment", "observe"}:
                    action = "observe"

                comment_text = xhs_lite._ensure_signature(
                    str(decision.get("comment") or ""),
                    actor_name,
                    str(cfg.get("comment_signature_template") or " ——{actor_name}"),
                )
                write_enabled = bool(cfg.get("allow_write_comments"))
                risk = xhs_lite.get_risk_status(cfg)

                wrote = False
                status = "observed"
                err_msg = ""
                if action == "observe" or not comment_text:
                    status = "observed"
                    xhs_lite.mark_mention_handled(selected["message_id"], actor, status="observed")
                elif not write_enabled:
                    status = "drafted"
                    err_msg = "写评论开关未开启，已生成草稿但未发送"
                elif risk["writes_today"] >= risk["max_writes_per_day"]:
                    status = "observed"
                    err_msg = f"已达到今日小红书写入上限（{risk['max_writes_per_day']} 次），本次仅观察"
                else:
                    await asyncio.sleep(max(3.0, float(cfg.get("write_delay_seconds") or 8.0) * 0.5) + random.uniform(0.5, 2.0))
                    reply_points = list(target_reply_points)
                    if action == "reply" and not reply_points:
                        needle = str(selected["comment"].get("content") or "").strip()[:12]
                        hit = next(
                            (c for c in comments if _nickname_matches(c.get("author", ""), target_nickname) or (needle and needle in c.get("content", ""))),
                            None,
                        )
                        if hit and hit.get("tap_y"):
                            reply_points = [(420, int(hit["tap_y"]))]
                    sent_ok = await _post_comment_on_open_note(
                        serial,
                        active_nodes,
                        comment_text,
                        target_reply_point=reply_points[0] if (action == "reply" and reply_points) else None,
                        fallback_reply_points=reply_points[1:] if (action == "reply" and len(reply_points) > 1) else None,
                        allow_top_level_fallback=(action != "reply"),
                        use_libusb=use_libusb,
                    )
                    if sent_ok:
                        wrote = True
                        status = "replied" if action == "reply" else "commented"
                        xhs_lite._record_daily_count("writes")
                        xhs_lite.mark_mention_handled(selected["message_id"], actor, status=status)
                    else:
                        status = "failed"
                        err_msg = "未能在手机界面定位评论输入框或发送按钮"
        finally:
            if return_home:
                try:
                    await phone_adb.press_home(serial, use_libusb=use_libusb)
                except Exception:
                    pass

    result = {
        "mode": "mention",
        "backend": "phone_adb",
        "actor": actor,
        "actor_name": actor_name,
        "device_serial": serial,
        "target": {
            "user_id": str(cfg.get("target_user_id") or ""),
            "nickname": selected["sender"]["nickname"],
            "source": "phone_mentions",
        },
        "note": {
            "note_id": selected["message_id"],
            "title": detail_note.get("title") or selected["note"].get("title") or "小红书笔记",
            "author": detail_note.get("author") or target_nickname,
        },
        "mention": {
            "message_id": selected["message_id"],
            "type": selected["type"],
            "title": selected["title"],
            "comment_id": str(selected["comment"].get("comment_id") or selected["message_id"]),
            "comment_content": selected["comment"]["content"],
            "time": selected["time"],
        },
        "comments_seen": len(comments),
        "images_seen": len(image_atts),
        "decision": {k: decision.get(k) for k in ("action", "comment_id", "reason")},
        "comment_text": comment_text,
        "write_enabled": write_enabled,
        "wrote": wrote,
        "manual": manual,
        "status": status,
        "elapsed_seconds": round(time.time() - started, 2),
    }
    if err_msg:
        result["error"] = err_msg
    xhs_lite.append_log({"created_at": time.time(), **result})
    return result


async def _perform_phone_search(
    serial: str,
    home_nodes: list[UiNode],
    keyword: str,
    *,
    scroll_times: int,
    use_libusb: bool,
) -> list[dict[str, Any]]:
    """Open Xiaohongshu search from Home Discover, type keyword, submit, and parse visible result cards."""
    kw = (keyword or "").strip()[:24]
    if not kw:
        return []
    search_btn = find_search_button(home_nodes)
    if not search_btn:
        return []

    await phone_adb.tap(serial, *search_btn.center, use_libusb=use_libusb)
    await _human_sleep(1.8)
    in_nodes = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)

    edit_node = next(
        (n for n in in_nodes if n.class_name.endswith("EditText") and n.bounds[3] <= 420),
        None,
    )
    if not edit_node:
        await phone_adb.press_back(serial, use_libusb=use_libusb)
        return []

    submit_btn = _find_node(in_nodes, exact_labels=("搜索",), max_y=360, min_x=850)
    await phone_adb.tap(serial, *edit_node.center, use_libusb=use_libusb)
    await _human_sleep(0.6)
    ok = await phone_adb.input_text_unicode(serial, kw, use_libusb=use_libusb)
    if not ok:
        await phone_adb.press_back(serial, use_libusb=use_libusb)
        await _human_sleep(0.5)
        await phone_adb.press_back(serial, use_libusb=use_libusb)
        return []

    await _human_sleep(0.8)
    if submit_btn:
        await phone_adb.tap(serial, *submit_btn.center, use_libusb=use_libusb)
    else:
        await phone_adb.adb_shell("input keyevent 66", serial=serial, use_libusb=use_libusb, timeout=10.0)
    await _human_sleep(3.2, low_ratio=0.9, high_ratio=1.35)

    res_nodes = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)
    res_nodes = await _dismiss_popups(serial, res_nodes, use_libusb=use_libusb)
    visible_cards = parse_search_cards(res_nodes)
    if len(visible_cards) < 2 and scroll_times >= 1:
        await phone_adb.swipe(serial, 600, 1850, 600, 760, duration_ms=440, use_libusb=use_libusb)
        await _human_sleep(1.6)
        scrolled_nodes = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)
        scrolled_nodes = await _dismiss_popups(serial, scrolled_nodes, use_libusb=use_libusb)
        scrolled_cards = parse_search_cards(scrolled_nodes)
        if scrolled_cards:
            visible_cards = scrolled_cards
    return visible_cards


async def run_phone_free_roam(
    actor: str,
    cfg: dict[str, Any],
    *,
    manual: bool,
    started: float,
    deliver_outputs: bool = False,
    search_keyword: str = "",
) -> dict[str, Any]:
    """Browse Xiaohongshu (active keyword search or home feed) on spare phone, extract link, reflect & optionally share."""
    import xhs_lite

    actor_name = xhs_lite.actor_label(actor)
    serial_cfg = str(cfg.get("phone_serial") or "").strip()
    use_libusb = bool(cfg.get("phone_adb_libusb", True))
    return_home = bool(cfg.get("phone_return_home_after", True))
    scroll_times = max(1, min(4, int(cfg.get("phone_browse_scrolls") or 2)))
    read_min = float(cfg.get("read_delay_min_seconds") or 2.0)
    read_max = max(read_min + 0.5, float(cfg.get("read_delay_max_seconds") or 4.5))
    clean_kw = (search_keyword or "").strip()[:24]

    roam_state = xhs_lite.load_roam_state()
    seen_ids = {str(t.get("note_id") or "") for t in (roam_state.get("recent_topics") or []) if t.get("note_id")}
    seen_titles = {str(t.get("title") or "").strip() for t in (roam_state.get("recent_topics") or []) if t.get("title")}

    async with phone_adb.phone_session():
        dev = await phone_adb.resolve_device(serial_cfg, use_libusb=use_libusb)
        serial = dev["serial"]
        share_url = ""
        active_keyword = "手机首页推荐"
        route_tag = "phone_feed"
        pick_prompt_topic = "小红书手机首页推荐"
        try:
            async with phone_adb.bridge_ime_session(serial, use_libusb=use_libusb):
                nodes = await _open_xhs_ready(serial, use_libusb=use_libusb)
                nodes = await _ensure_home_discover(serial, nodes, use_libusb=use_libusb)

                visible_cards: list[dict[str, Any]] = []
                if clean_kw:
                    visible_cards = await _perform_phone_search(
                        serial,
                        nodes,
                        clean_kw,
                        scroll_times=scroll_times,
                        use_libusb=use_libusb,
                    )
                    if visible_cards:
                        active_keyword = clean_kw
                        route_tag = "phone_search"
                        pick_prompt_topic = f"小红书搜索「{clean_kw}」"
                    else:
                        nodes = await _ensure_home_discover(
                            serial,
                            await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb),
                            use_libusb=use_libusb,
                        )

                if not visible_cards:
                    visible_cards = parse_feed_cards(nodes)
                    for _ in range(scroll_times):
                        await asyncio.sleep(random.uniform(min(read_min, 2.5), min(read_max, 4.0)))
                        await phone_adb.swipe(serial, 600, 1850, 600, 760, duration_ms=440, use_libusb=use_libusb)
                        await _human_sleep(1.6)
                        nodes = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)
                        nodes = await _dismiss_popups(serial, nodes, use_libusb=use_libusb)
                        visible_cards = parse_feed_cards(nodes)

                candidates = [
                    c
                    for c in visible_cards
                    if c["note_id"] not in seen_ids and c["title"] not in seen_titles
                ] or visible_cards

                if not candidates:
                    result = {
                        "mode": "free_search",
                        "backend": "phone_adb",
                        "actor": actor,
                        "actor_name": actor_name,
                        "keyword": active_keyword,
                        "status": "observed",
                        "wrote": False,
                        "manual": manual,
                        "device_serial": serial,
                        "note": {},
                        "reflection": "打开手机刷了一圈小红书，这屏刚好没解析到合适的笔记卡片。",
                        "elapsed_seconds": round(time.time() - started, 2),
                    }
                    xhs_lite.append_log({"created_at": time.time(), **result})
                    return result

                normal_candidates = [c for c in candidates if c.get("type") == "normal"]
                pick_pool = normal_candidates if len(normal_candidates) >= 2 else candidates
                pick = await xhs_lite._ask_actor_pick_search_note(actor, pick_prompt_topic, pick_pool[:8])
                chosen_id = str(pick.get("note_id") or "").strip()
                chosen = next((c for c in pick_pool if c["note_id"] == chosen_id), None)
                if not chosen and chosen_id:
                    chosen = pick_pool[0]
                if not chosen:
                    result = {
                        "mode": "free_search",
                        "backend": "phone_adb",
                        "actor": actor,
                        "actor_name": actor_name,
                        "keyword": active_keyword,
                        "status": "observed",
                        "wrote": False,
                        "manual": manual,
                        "device_serial": serial,
                        "note": {},
                        "reflection": str(pick.get("reason") or "在手机上逛了一圈小红书，没看到特别想点开的帖子。"),
                        "elapsed_seconds": round(time.time() - started, 2),
                    }
                    xhs_lite.append_log({"created_at": time.time(), **result})
                    return result

                tap_x, tap_y = chosen["tap"]
                await phone_adb.tap(serial, tap_x, tap_y, jitter=6, use_libusb=use_libusb)
                await _human_sleep(max(3.5, read_min), low_ratio=1.0, high_ratio=1.65)

                detail_nodes_1 = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)
                detail_1, comments_1 = parse_note_detail(
                    detail_nodes_1,
                    fallback_title=chosen["title"],
                    fallback_author=chosen["author"],
                    fallback_likes=chosen["likes"],
                    fallback_note_type=chosen["type"],
                )

                max_images = max(0, min(1, int(cfg.get("max_images_for_prompt", 3) or 0)))
                image_atts: list[dict[str, str]] = []
                local_urls: list[str] = []
                try:
                    jpeg_bytes = await phone_adb.capture_screenshot_jpeg(
                        serial, max_height=1024, quality=80, use_libusb=use_libusb
                    )
                    att = _save_screenshot_card_image(jpeg_bytes, chosen["note_id"])
                    local_urls = [att["url"]]
                    if max_images > 0:
                        image_atts = [att]
                except Exception:
                    pass

                await phone_adb.swipe(serial, 600, 1800, 600, 750, duration_ms=420, use_libusb=use_libusb)
                await _human_sleep(max(2.0, read_min * 0.7), low_ratio=0.9, high_ratio=1.5)
                detail_nodes_2 = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)
                detail_2, comments_2 = parse_note_detail(
                    detail_nodes_2,
                    fallback_title=chosen["title"],
                    fallback_author=chosen["author"],
                    fallback_likes=chosen["likes"],
                    fallback_note_type=chosen["type"],
                )
                detail_note, comments = _merge_detail_results(detail_1, comments_1, detail_2, comments_2)

                share_url = await _extract_current_note_share_url(serial, detail_nodes_1, use_libusb=use_libusb)
                await phone_adb.press_back(serial, use_libusb=use_libusb)
        finally:
            if return_home:
                try:
                    await _human_sleep(0.5)
                    await phone_adb.press_home(serial, use_libusb=use_libusb)
                except Exception:
                    pass

    card = xhs_lite.build_xhs_note_card(
        note_id=chosen["note_id"],
        url=share_url,
        source_url=share_url or "phone://xiaohongshu",
        title=str(detail_note.get("title") or chosen["title"]),
        author=str(detail_note.get("author") or chosen["author"]),
        author_id="",
        note_type=str(detail_note.get("note_type") or chosen["type"]),
        desc=str(detail_note.get("desc") or "").strip(),
        images=local_urls,
        likes=detail_note.get("likes") or chosen["likes"] or "0",
        comments=comments,
        shared_by=actor,
        fetched=True,
    )
    refl_data = await xhs_lite._ask_actor_browse_reflection(
        actor,
        active_keyword,
        card,
        cfg,
        image_attachments=image_atts,
    )
    reflection = str(refl_data.get("reflection") or "").strip() or f"在备用机刷小红书看了《{card['title']}》。"
    share_allowed = bool(cfg.get("share_interesting_to_chat", True))
    share_message = str(refl_data.get("share_message") or "").strip()
    share_to_chat = bool(share_allowed and refl_data.get("share_to_chat") and share_message)
    tags = [str(t).strip() for t in (refl_data.get("tags") or []) if str(t).strip()][:3] or ["小红书", "手机巡游"]

    xhs_lite._record_recent_topic(
        {
            "route": route_tag,
            "actor": actor,
            "keyword": active_keyword,
            "note_id": chosen["note_id"],
            "title": card["title"],
        }
    )

    result: dict[str, Any] = {
        "mode": "free_search",
        "backend": "phone_adb",
        "actor": actor,
        "actor_name": actor_name,
        "keyword": active_keyword,
        "device_serial": serial,
        "target": {"user_id": "", "nickname": card["author"] or "小红书推荐", "source": route_tag},
        "note": {
            "note_id": chosen["note_id"],
            "title": card["title"],
            "author": card["author"],
            "likes": card["likes"],
            "url": share_url,
        },
        "comments_seen": len(comments),
        "images_seen": len(image_atts),
        "reflection": reflection,
        "share_to_chat": share_to_chat,
        "share_message": share_message if share_to_chat else "",
        "tags": tags,
        "xhs_note_card": card,
        "wrote": False,
        "manual": manual,
        "status": "shared" if share_to_chat else "browsed",
    }

    if deliver_outputs:
        try:
            from autonomy import deliver_xhs_roam_outputs

            delivered = await deliver_xhs_roam_outputs(actor, result)
            result.update(delivered)
        except Exception as exc:
            result["deliver_error"] = str(exc)

    result["elapsed_seconds"] = round(time.time() - started, 2)
    xhs_lite.append_log({"created_at": time.time(), **result})
    return result


async def run_phone_profile_roam(
    actor: str,
    cfg: dict[str, Any],
    *,
    manual: bool,
    started: float,
) -> dict[str, Any]:
    """Visit whitelisted target profile on the physical phone, optionally like & comment on her post."""
    import xhs_lite

    actor_name = xhs_lite.actor_label(actor)
    target_nickname = str(cfg.get("target_nickname") or "").strip()
    if not target_nickname:
        raise RuntimeError("实体备用机模式逛目标主页需要配置 target_nickname（目标账号昵称）")

    serial_cfg = str(cfg.get("phone_serial") or "").strip()
    use_libusb = bool(cfg.get("phone_adb_libusb", True))
    return_home = bool(cfg.get("phone_return_home_after", True))
    read_min = float(cfg.get("read_delay_min_seconds") or 2.0)
    roam_state = xhs_lite.load_roam_state()
    commented_notes = roam_state.get("commented_notes") or {}

    async with phone_adb.phone_session():
        dev = await phone_adb.resolve_device(serial_cfg, use_libusb=use_libusb)
        serial = dev["serial"]
        share_url = ""
        liked = False
        wrote = False
        status = "observed"
        err_msg = ""
        try:
            async with phone_adb.bridge_ime_session(serial, use_libusb=use_libusb):
                nodes = await _open_xhs_ready(serial, use_libusb=use_libusb)
                nodes = await _ensure_root_tabs(serial, nodes, use_libusb=use_libusb)
                me_tab = _find_node(nodes, exact_labels=("我",), min_y=2450, require_clickable=True)
                if not me_tab:
                    raise RuntimeError("未在小红书界面找到“我”入口")
                await phone_adb.tap(serial, *me_tab.center, use_libusb=use_libusb)
                await _human_sleep(1.8)
                nodes = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)

                following_node = None
                for attempt in range(2):
                    for node in nodes:
                        if node.content_desc and _FOLLOWING_COUNT_RE.match(node.content_desc):
                            following_node = node
                            break
                    if following_node or attempt == 1:
                        break
                    await phone_adb.swipe(serial, 600, 750, 600, 1850, duration_ms=350, use_libusb=use_libusb)
                    await _human_sleep(1.2)
                    nodes = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)
                if not following_node:
                    raise RuntimeError("未在“我”页面找到关注列表入口")
                await phone_adb.tap(serial, *following_node.center, use_libusb=use_libusb)
                await _human_sleep(2.0)
                nodes = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)

                target_node = _find_node(nodes, contains_labels=(target_nickname,))
                if not target_node:
                    raise RuntimeError(f"在关注列表中未找到「{target_nickname}」，请先用副机账号关注她")
                await phone_adb.tap(serial, *target_node.center, use_libusb=use_libusb)
                await _human_sleep(2.5)
                nodes = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)

                profile_cards = parse_feed_cards(nodes)
                non_pinned = [c for c in profile_cards if not c.get("is_pinned")]
                if not non_pinned:
                    await phone_adb.swipe(serial, 600, 1750, 600, 800, duration_ms=400, use_libusb=use_libusb)
                    await _human_sleep(1.5)
                    nodes = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)
                    more_cards = parse_feed_cards(nodes)
                    if more_cards:
                        profile_cards = more_cards
                        non_pinned = [c for c in profile_cards if not c.get("is_pinned")]
                if not profile_cards:
                    raise RuntimeError(f"在「{target_nickname}」主页暂未读取到笔记卡片")

                pick_pool = non_pinned or profile_cards
                fresh = [
                    c
                    for c in pick_pool
                    if actor not in ((commented_notes.get(c["note_id"]) or {}).get("actors") or [])
                ]
                latest = fresh[0] if fresh else pick_pool[0]
                already_commented = actor in ((commented_notes.get(latest["note_id"]) or {}).get("actors") or [])

                await phone_adb.tap(serial, *latest["tap"], jitter=6, use_libusb=use_libusb)
                await _human_sleep(max(3.2, read_min), low_ratio=1.0, high_ratio=1.55)
                d1_nodes = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)
                d1, c1 = parse_note_detail(
                    d1_nodes,
                    fallback_title=latest["title"],
                    fallback_author=target_nickname,
                    fallback_likes=latest["likes"],
                    fallback_note_type=latest["type"],
                )
                image_atts: list[dict[str, str]] = []
                try:
                    jpeg_bytes = await phone_adb.capture_screenshot_jpeg(
                        serial, max_height=1024, quality=80, use_libusb=use_libusb
                    )
                    att = _save_screenshot_card_image(jpeg_bytes, latest["note_id"])
                    if int(cfg.get("max_images_for_prompt", 3) or 0) > 0:
                        image_atts = [att]
                except Exception:
                    pass

                await phone_adb.swipe(serial, 600, 1800, 600, 750, duration_ms=420, use_libusb=use_libusb)
                await _human_sleep(1.4)
                d2_nodes = await phone_adb.dump_ui_nodes(serial, use_libusb=use_libusb)
                d2, c2 = parse_note_detail(
                    d2_nodes,
                    fallback_title=latest["title"],
                    fallback_author=target_nickname,
                    fallback_likes=latest["likes"],
                    fallback_note_type=latest["type"],
                )
                detail_note, comments = _merge_detail_results(d1, c1, d2, c2)

                target = {"user_id": str(cfg.get("target_user_id") or ""), "nickname": target_nickname, "source": "phone_profile"}
                decision = await xhs_lite._ask_actor_decision(
                    actor,
                    target,
                    latest,
                    detail_note,
                    comments,
                    cfg,
                    image_attachments=image_atts,
                    recent_titles=[f"{c['title']}{'(置顶)' if c.get('is_pinned') else ''}" for c in profile_cards[:5]],
                    already_commented=already_commented,
                    allow_like=True,
                )
                action = str(decision.get("action") or "observe").strip().lower()
                if action not in {"reply", "comment", "observe"}:
                    action = "observe"
                want_like = bool(decision.get("like")) or action in {"comment", "reply"}
                comment_text = xhs_lite._ensure_signature(
                    str(decision.get("comment") or ""),
                    actor_name,
                    str(cfg.get("comment_signature_template") or " ——{actor_name}"),
                )

                write_enabled = bool(cfg.get("allow_write_comments"))
                risk = xhs_lite.get_risk_status(cfg)

                if write_enabled and want_like:
                    like_btn, already_liked = find_like_button_state(d1_nodes)
                    if like_btn and not already_liked:
                        await phone_adb.tap(serial, *like_btn.center, use_libusb=use_libusb)
                        await _human_sleep(0.8)
                        liked = True

                if action == "observe" or not comment_text:
                    status = "observed"
                elif not write_enabled:
                    status = "drafted"
                    err_msg = "写评论开关未开启，已生成草稿但未发送"
                elif risk["writes_today"] >= risk["max_writes_per_day"]:
                    status = "observed"
                    err_msg = f"已达到今日小红书写入上限（{risk['max_writes_per_day']} 次），本次仅观察"
                else:
                    await asyncio.sleep(max(3.0, float(cfg.get("write_delay_seconds") or 8.0) * 0.5) + random.uniform(0.5, 2.0))
                    sent_ok = await _post_comment_on_open_note(
                        serial,
                        d2_nodes,
                        comment_text,
                        use_libusb=use_libusb,
                    )
                    if sent_ok:
                        wrote = True
                        status = "replied" if action == "reply" else "commented"
                        xhs_lite._record_daily_count("writes")
                        xhs_lite._record_commented_note(latest["note_id"], actor, str(detail_note.get("title") or latest["title"]))
                    else:
                        status = "failed"
                        err_msg = "未能在手机界面定位评论输入框或发送按钮"

                share_url = await _extract_current_note_share_url(serial, d1_nodes, use_libusb=use_libusb)
                await phone_adb.press_back(serial, use_libusb=use_libusb)
        finally:
            if return_home:
                try:
                    await _human_sleep(0.5)
                    await phone_adb.press_home(serial, use_libusb=use_libusb)
                except Exception:
                    pass

    result: dict[str, Any] = {
        "mode": "target_profile",
        "backend": "phone_adb",
        "actor": actor,
        "actor_name": actor_name,
        "device_serial": serial,
        "target": target,
        "note": {
            "note_id": latest["note_id"],
            "title": detail_note.get("title") or latest["title"],
            "author": detail_note.get("author") or target_nickname,
            "likes": detail_note.get("likes") or latest["likes"],
            "is_pinned": bool(latest.get("is_pinned")),
            "url": share_url,
        },
        "comments_seen": len(comments),
        "images_seen": len(image_atts),
        "decision": {k: decision.get(k) for k in ("action", "comment_id", "reason")},
        "comment_text": comment_text,
        "write_enabled": write_enabled,
        "liked": liked,
        "wrote": wrote,
        "manual": manual,
        "status": status,
        "elapsed_seconds": round(time.time() - started, 2),
    }
    if err_msg:
        result["error"] = err_msg
    xhs_lite._record_recent_topic(
        {"route": "target_profile", "actor": actor, "note_id": latest["note_id"], "title": result["note"]["title"]}
    )
    xhs_lite.append_log({"created_at": time.time(), **result})
    return result
