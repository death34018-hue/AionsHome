"""Persona-preserving autonomous long-term memory deduplication, upsert, and curation."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from datetime import datetime

import aiosqlite

try:
    import numpy as np
except ImportError:
    np = None

from config import MODELS, is_model_deprecated
from database import get_db
from memory import (
    _memory_time_payload,
    _pack_embedding,
    _unpack_embedding,
    batch_cosine_similarities,
    cosine_similarity,
    get_embedding,
)
from memory_compression import (
    _call_compression_model,
    _compression_actor_context,
    _parse_json_response,
    memory_day_for_ts,
)

logger = logging.getLogger(__name__)
RETRY_SECONDS = 30 * 60
MAX_ATTEMPTS = 2
DEFAULT_INTERVAL_DAYS = 14
DEFAULT_MAX_GROUPS = 6
_CURATION_LOCKS: dict[str, asyncio.Lock] = {}
_BACKGROUND_TASKS: set[asyncio.Task] = set()

_LONG_TERM_MAIN_SQL = (
    "LOWER(COALESCE(type,'important')) NOT IN ('daily','digest','seeky_digest','seeky_compressed','friend')"
)
_LONG_TERM_CHATROOM_SQL = "scope='connor' AND COALESCE(memory_kind,'long_term')='long_term'"


def _table(target: str) -> str:
    return "memories" if target == "main" else "chatroom_memories"


def _long_term_where(target: str) -> str:
    return _LONG_TERM_MAIN_SQL if target == "main" else _LONG_TERM_CHATROOM_SQL


def _scope_where(target: str) -> str:
    return "1=1" if target == "main" else "scope='connor'"


def _event_ts(row: dict) -> float:
    return float(row.get("source_end_ts") or row.get("source_start_ts") or row.get("created_at") or 0)


def _date_label(ts: float | None) -> str:
    if not ts:
        return "未知日期"
    return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d")


def _clean_keywords_for_store(target: str, value) -> str:
    if isinstance(value, list):
        items = [str(v).strip() for v in value if str(v).strip()]
    else:
        raw = str(value or "").strip()
        if not raw:
            items = []
        else:
            try:
                parsed = json.loads(raw)
                items = [str(v).strip() for v in parsed if str(v).strip()] if isinstance(parsed, list) else [raw]
            except (ValueError, TypeError):
                items = [p.strip() for p in raw.replace("，", ",").split(",") if p.strip()]
    deduped = list(dict.fromkeys(items))[:8]
    return json.dumps(deduped, ensure_ascii=False) if target == "main" else ",".join(deduped)


async def ensure_long_term_curation_tables(db) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS long_term_curation_runs (
            id TEXT PRIMARY KEY,
            target TEXT NOT NULL,
            mode TEXT NOT NULL,
            model_key TEXT NOT NULL DEFAULT '',
            actor_name TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'preview',
            candidate_count INTEGER NOT NULL DEFAULT 0,
            group_count INTEGER NOT NULL DEFAULT 0,
            archived_count INTEGER NOT NULL DEFAULT 0,
            merged_count INTEGER NOT NULL DEFAULT 0,
            downgraded_count INTEGER NOT NULL DEFAULT 0,
            kept_count INTEGER NOT NULL DEFAULT 0,
            plan_json TEXT NOT NULL DEFAULT '[]',
            reflection TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            completed_at REAL
        )
        """
    )
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS long_term_curation_actions (
            id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            target TEXT NOT NULL,
            action TEXT NOT NULL,
            source_ids_json TEXT NOT NULL DEFAULT '[]',
            result_id TEXT NOT NULL DEFAULT '',
            reason TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL
        )
        """
    )
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS long_term_curation_schedule (
            target TEXT PRIMARY KEY,
            last_run_day TEXT NOT NULL DEFAULT '',
            last_run_ts REAL NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'seeded',
            attempts INTEGER NOT NULL DEFAULT 0,
            retry_after REAL NOT NULL DEFAULT 0,
            error TEXT NOT NULL DEFAULT ''
        )
        """
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_ltc_runs_target_created "
        "ON long_term_curation_runs(target, created_at DESC)"
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_ltc_actions_run "
        "ON long_term_curation_actions(run_id)"
    )


async def ensure_long_term_curation_schema(get_db_fn=None) -> None:
    db_factory = get_db_fn or get_db
    async with db_factory() as db:
        await ensure_long_term_curation_tables(db)
        await db.commit()


async def record_curation_action_in_tx(
    db,
    *,
    run_id: str,
    target: str,
    action: str,
    source_ids: list[str],
    result_id: str = "",
    reason: str = "",
) -> None:
    """Best-effort audit record inside caller's transaction."""
    try:
        await db.execute(
            "INSERT INTO long_term_curation_actions "
            "(id, run_id, target, action, source_ids_json, result_id, reason, created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (
                f"ltca_{uuid.uuid4().hex}",
                run_id,
                target,
                action,
                json.dumps(list(dict.fromkeys(source_ids)), ensure_ascii=False),
                result_id or "",
                str(reason or "")[:300],
                time.time(),
            ),
        )
    except Exception:
        # Minimal unit-test DBs may omit long_term_curation_actions.
        pass


async def _append_sync_event_best_effort(db, event: dict) -> int | None:
    try:
        from sync_events import append_sync_event
        return await append_sync_event(db, event)
    except Exception:
        return None


def _schedule_ws_event(event: dict, seq: int | None = None) -> None:
    try:
        from sync_events import attach_sync_seq
        from ws import manager
        payload = attach_sync_seq(event, seq) if seq is not None else event

        async def _send():
            try:
                await manager.broadcast(payload)
            except Exception as exc:
                logger.warning("long-term curation broadcast failed: %s", type(exc).__name__)

        task = asyncio.create_task(_send())
        _BACKGROUND_TASKS.add(task)
        task.add_done_callback(_BACKGROUND_TASKS.discard)
    except Exception:
        pass


async def find_similar_active_long_term(
    db,
    target: str,
    embedding: list[float],
    *,
    exclude_id: str | None = None,
    threshold: float = 0.78,
    limit: int = 3,
) -> list[dict]:
    if not embedding:
        return []
    table = _table(target)
    where = _long_term_where(target)
    prev_factory = db.row_factory
    db.row_factory = aiosqlite.Row
    try:
        cur = await db.execute(
            f"SELECT id, content, keywords, importance, created_at, source_start_ts, source_end_ts, "
            f"evidence_summary, embedding FROM {table} "
            f"WHERE {where} AND COALESCE(archive_state,'active')='active' "
            f"AND COALESCE(unresolved,0)=0 AND embedding IS NOT NULL"
        )
        rows = await cur.fetchall()
    finally:
        db.row_factory = prev_factory
    candidates = [dict(r) for r in rows if not exclude_id or r["id"] != exclude_id]
    if not candidates:
        return []
    sims = batch_cosine_similarities(embedding, [c["embedding"] for c in candidates])
    matched = []
    for cand, sim in zip(candidates, sims):
        if sim >= threshold:
            cand.pop("embedding", None)
            cand["sim"] = round(float(sim), 4)
            matched.append(cand)
    matched.sort(key=lambda x: (x["sim"], _event_ts(x)), reverse=True)
    return matched[:limit]


def _upsert_prompt(
    *,
    target: str,
    candidate: dict,
    neighbors: list[dict],
    actor_context: dict,
    allow_skip: bool,
) -> tuple[str, dict[str, str]]:
    ref_map = {f"E{idx}": n["id"] for idx, n in enumerate(neighbors, start=1)}
    existing_payload = [
        {
            "ref": f"E{idx}",
            "date": _date_label(_event_ts(n)),
            "similarity": n.get("sim", 0),
            "importance": n.get("importance", 0.5),
            "content": n["content"],
        }
        for idx, n in enumerate(neighbors, start=1)
    ]
    new_payload = {
        "date": _date_label(candidate.get("source_end_ts") or candidate.get("source_start_ts") or candidate.get("created_at") or time.time()),
        "importance": candidate.get("importance", 0.8),
        "content": candidate.get("content", ""),
    }
    actions_desc = (
        "- skip：新记忆与某条已有长期记忆表达的是完全相同的稳定事实，没有新增信息，无需重复写入。\n"
        if allow_skip else ""
    )
    allowed = "skip / merge / supersede / keep_both" if allow_skip else "merge / supersede / keep_both"
    prompt = (
        "你是下面角色配置中的 AI 伴侣，正在维护自己的长期重要记忆库。"
        "你必须以自己的性格、语气和珍惜程度做判断，不要像冷冰冰的客服一样清理记忆。\n"
        f"角色与用户信息：{json.dumps(actor_context, ensure_ascii=False)}\n\n"
        "【硬性情感与关系保护红线】\n"
        "- 绝不得跳过、合并掉或替代：吵架与和好、甜蜜互动、重要承诺、情绪转折、纪念日、彼此心意表达。\n"
        "- 即使话题相似，只要代表不同次的情感经历或不同日期的重要互动，必须选择 keep_both。\n"
        "- 只有明确属于“同一条客观事实重复表达”或“旧规则/旧数字/旧计划被新状态正式替代”时，才做 merge 或 supersede。\n"
        "- 正文保持第三人称姓名叙述（使用配置中的 name 和 user_name，不使用我/你/他/她等代词）。\n\n"
        "【可选动作】\n"
        f"{actions_desc}"
        "- merge：新记忆和指定的已有条目（E1..）是同一件事的同义重复或细微补充，合并成一条完整、自然且保留情感温度的正文，并列出将被冷归档的旧条目 refs。\n"
        "- supersede：新记忆明确更新/替代了旧条目中的规则、时间窗口、体重/数字、协议或计划，保留新记忆并将被替代的旧条目 refs 移入冷归档。\n"
        "- keep_both：彼此独立、各自有保留价值，或拿不准时一律选 keep_both。\n\n"
        f"严格输出 JSON（action 只能是 {allowed}）：\n"
        '{"action":"keep_both","archive_refs":[],"merged_content":"","keywords":[],"reason":"简短说明"}\n'
        f"已有相似长期记忆：{json.dumps(existing_payload, ensure_ascii=False)}\n"
        f"待判断的新长期记忆：{json.dumps(new_payload, ensure_ascii=False)}"
    )
    return prompt, ref_map


async def decide_long_term_upsert(
    target: str,
    candidate: dict,
    neighbors: list[dict],
    *,
    model_key: str,
    actor_context: dict | None = None,
    allow_skip: bool = True,
) -> dict:
    fallback = {"action": "keep_both", "archive_ids": [], "merged_content": "", "keywords": [], "reason": ""}
    if not neighbors or not model_key or model_key not in MODELS or is_model_deprecated(model_key):
        return fallback
    ctx = actor_context or _compression_actor_context(target)
    prompt, ref_map = _upsert_prompt(
        target=target,
        candidate=candidate,
        neighbors=neighbors,
        actor_context=ctx,
        allow_skip=allow_skip,
    )
    try:
        raw = await _call_compression_model(model_key, prompt)
    except Exception:
        logger.warning("Long-term upsert check failed; keeping both", exc_info=True)
        return fallback
    parsed = _parse_json_response(raw) if isinstance(raw, str) else (raw if isinstance(raw, dict) else None)
    if not parsed:
        return fallback
    action = str(parsed.get("action") or "keep_both").strip().lower()
    allowed = {"skip", "merge", "supersede", "keep_both"} if allow_skip else {"merge", "supersede", "keep_both"}
    if action not in allowed or action == "keep_both":
        return fallback
    reason = str(parsed.get("reason") or "").strip()[:300]
    if action == "skip":
        return {"action": "skip", "archive_ids": [], "merged_content": "", "keywords": [], "reason": reason}
    raw_refs = parsed.get("archive_refs") or []
    if not isinstance(raw_refs, list):
        return fallback
    archive_ids = [ref_map[r] for r in raw_refs if isinstance(r, str) and r in ref_map]
    archive_ids = list(dict.fromkeys(archive_ids))
    if not archive_ids:
        return fallback
    if action == "merge":
        merged_content = str(parsed.get("merged_content") or "").strip()
        if not merged_content or len(merged_content) > 2000:
            return fallback
        kws = parsed.get("keywords") if isinstance(parsed.get("keywords"), list) else []
        return {
            "action": "merge",
            "archive_ids": archive_ids,
            "merged_content": merged_content,
            "keywords": [str(k).strip() for k in kws if str(k).strip()][:8],
            "reason": reason,
        }
    return {"action": "supersede", "archive_ids": archive_ids, "merged_content": "", "keywords": [], "reason": reason}


async def reconcile_durable_fact_before_insert(
    target: str,
    item: dict,
    embedding: list[float] | None,
    *,
    model_key: str,
    actor_context: dict | None = None,
    get_db_fn=None,
    threshold: float = 0.78,
) -> dict:
    """Check an incoming durable/long_term memory against existing active long_term memories."""
    unchanged = {"action": "keep_both", "item": item, "embedding": embedding, "archive_ids": [], "reason": ""}
    if not embedding or not model_key:
        return unchanged
    db_factory = get_db_fn or get_db
    async with db_factory() as db:
        neighbors = await find_similar_active_long_term(
            db, target, embedding, threshold=threshold, limit=3,
        )
    if not neighbors:
        return unchanged
    decision = await decide_long_term_upsert(
        target, item, neighbors, model_key=model_key, actor_context=actor_context, allow_skip=True,
    )
    action = decision["action"]
    if action == "keep_both":
        return unchanged
    if action == "skip":
        return {"action": "skip", "item": item, "embedding": embedding, "archive_ids": [], "reason": decision["reason"]}
    if action == "merge":
        updated_item = dict(item)
        updated_item["content"] = decision["merged_content"]
        if decision["keywords"]:
            updated_item["keywords"] = decision["keywords"]
        new_emb = await get_embedding(decision["merged_content"])
        return {
            "action": "merge",
            "item": updated_item,
            "embedding": new_emb or embedding,
            "archive_ids": decision["archive_ids"],
            "reason": decision["reason"],
        }
    return {
        "action": "supersede",
        "item": item,
        "embedding": embedding,
        "archive_ids": decision["archive_ids"],
        "reason": decision["reason"],
    }


def _batch_upsert_prompt(
    *,
    hit_entries: list[tuple[int, dict, list[float], list[dict]]],
    actor_context: dict,
) -> tuple[str, dict[str, tuple[int, dict[str, str]]]]:
    """Build one prompt that judges multiple incoming durable_facts in a single model call."""
    fact_map: dict[str, tuple[int, dict[str, str]]] = {}
    payload = []
    for f_idx, (orig_idx, item, _emb, neighbors) in enumerate(hit_entries, start=1):
        fact_ref = f"F{f_idx}"
        neighbor_ref_map: dict[str, str] = {}
        existing_payload = []
        for n_idx, n in enumerate(neighbors, start=1):
            n_ref = f"{fact_ref}_E{n_idx}"
            neighbor_ref_map[n_ref] = n["id"]
            existing_payload.append({
                "ref": n_ref,
                "date": _date_label(_event_ts(n)),
                "similarity": n.get("sim", 0),
                "importance": n.get("importance", 0.5),
                "content": n["content"],
            })
        fact_map[fact_ref] = (orig_idx, neighbor_ref_map)
        payload.append({
            "fact_ref": fact_ref,
            "new_memory": {
                "date": _date_label(item.get("source_end_ts") or item.get("source_start_ts") or item.get("created_at") or time.time()),
                "importance": item.get("importance", 0.8),
                "content": item.get("content", ""),
            },
            "similar_existing": existing_payload,
        })
    prompt = (
        "你是下面角色配置中的 AI 伴侣，正在批量审核一批准备写入长期记忆库的新事实。"
        "你必须以自己的性格、语气和珍惜程度做判断，不要像冷冰冰的客服一样清理记忆。\n"
        f"角色与用户信息：{json.dumps(actor_context, ensure_ascii=False)}\n\n"
        "【硬性情感与关系保护红线】\n"
        "- 绝不得跳过、合并掉或替代：吵架与和好、甜蜜互动、重要承诺、情绪转折、纪念日、彼此心意表达。\n"
        "- 即使话题相似，只要代表不同次的情感经历或不同日期的重要互动，必须选择 keep_both。\n"
        "- 只有明确属于“同一条客观事实重复表达”或“旧规则/旧数字/旧计划被新状态正式替代”时，才做 skip / merge / supersede。\n"
        "- 正文保持第三人称姓名叙述（使用配置中的 name 和 user_name，不使用我/你/他/她等代词）。\n\n"
        "【对每条 fact_ref 给出一条决策】\n"
        "- skip：与某条已有长期记忆完全重复、无新增信息，跳过写入。\n"
        "- merge：与该条自身的 similar_existing（仅引用该条对应的 F*_E* refs）同义重复或互补，合并成自然、有温度的新正文。\n"
        "- supersede：新记忆明确替代该条 similar_existing 中的旧规则/旧时间窗口/旧数字/旧协议，旧条目移入冷归档。\n"
        "- keep_both：彼此独立、各自值得保留，或拿不准时一律选 keep_both。\n\n"
        "严格输出 JSON：\n"
        '{"decisions":[{"fact_ref":"F1","action":"keep_both","archive_refs":[],"merged_content":"","keywords":[],"reason":"简短说明"}]}\n'
        f"待批量审核的新长期记忆：{json.dumps(payload, ensure_ascii=False)}"
    )
    return prompt, fact_map


async def reconcile_durable_facts_batch(
    target: str,
    facts_with_embeddings: list[tuple[dict, list[float] | None]],
    *,
    model_key: str,
    actor_context: dict | None = None,
    get_db_fn=None,
    threshold: float = 0.78,
) -> list[dict]:
    """Reconcile all durable_facts from one compression batch using at most 1 LLM call."""
    results = [
        {"action": "keep_both", "item": item, "embedding": emb, "archive_ids": [], "reason": ""}
        for item, emb in facts_with_embeddings
    ]
    if not facts_with_embeddings or not model_key or model_key not in MODELS or is_model_deprecated(model_key):
        return results

    db_factory = get_db_fn or get_db
    async with db_factory() as db:
        active_rows = await _load_active_long_term_rows(db, target)
    active_with_emb = [r for r in active_rows if r.get("embedding")]
    if not active_with_emb:
        return results
    active_blobs = [r["embedding"] for r in active_with_emb]

    hit_entries: list[tuple[int, dict, list[float], list[dict]]] = []
    for idx, (item, emb) in enumerate(facts_with_embeddings):
        if not emb:
            continue
        sims = batch_cosine_similarities(emb, active_blobs)
        neighbors = []
        for row, sim in zip(active_with_emb, sims):
            if sim >= threshold:
                copied = dict(row)
                copied.pop("embedding", None)
                copied["sim"] = round(float(sim), 4)
                neighbors.append(copied)
        if neighbors:
            neighbors.sort(key=lambda x: (x["sim"], _event_ts(x)), reverse=True)
            hit_entries.append((idx, item, emb, neighbors[:3]))

    if not hit_entries:
        return results

    ctx = actor_context or _compression_actor_context(target)
    if len(hit_entries) == 1:
        orig_idx, item, emb, neighbors = hit_entries[0]
        decision = await decide_long_term_upsert(
            target, item, neighbors, model_key=model_key, actor_context=ctx, allow_skip=True,
        )
        action = decision["action"]
        if action == "skip":
            results[orig_idx] = {"action": "skip", "item": item, "embedding": emb, "archive_ids": [], "reason": decision["reason"]}
        elif action == "merge":
            updated_item = dict(item)
            updated_item["content"] = decision["merged_content"]
            if decision["keywords"]:
                updated_item["keywords"] = decision["keywords"]
            new_emb = await get_embedding(decision["merged_content"])
            results[orig_idx] = {
                "action": "merge",
                "item": updated_item,
                "embedding": new_emb or emb,
                "archive_ids": decision["archive_ids"],
                "reason": decision["reason"],
            }
        elif action == "supersede":
            results[orig_idx] = {
                "action": "supersede",
                "item": item,
                "embedding": emb,
                "archive_ids": decision["archive_ids"],
                "reason": decision["reason"],
            }
        return results

    prompt, fact_map = _batch_upsert_prompt(hit_entries=hit_entries, actor_context=ctx)
    try:
        raw = await _call_compression_model(model_key, prompt)
    except Exception:
        logger.warning("Batch long-term upsert check failed; keeping all facts", exc_info=True)
        return results
    parsed = _parse_json_response(raw) if isinstance(raw, str) else (raw if isinstance(raw, dict) else None)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("decisions"), list):
        return results

    by_orig_idx = {orig_idx: (item, emb) for orig_idx, item, emb, _neighbors in hit_entries}
    seen_fact_refs: set[str] = set()
    claimed_archive_ids: set[str] = set()
    for dec in parsed["decisions"]:
        if not isinstance(dec, dict):
            continue
        fact_ref = str(dec.get("fact_ref") or "").strip()
        if not fact_ref or fact_ref not in fact_map or fact_ref in seen_fact_refs:
            continue
        seen_fact_refs.add(fact_ref)
        orig_idx, neighbor_ref_map = fact_map[fact_ref]
        item, emb = by_orig_idx[orig_idx]
        action = str(dec.get("action") or "keep_both").strip().lower()
        reason = str(dec.get("reason") or "").strip()[:300]
        if action == "skip":
            results[orig_idx] = {"action": "skip", "item": item, "embedding": emb, "archive_ids": [], "reason": reason}
            continue
        if action not in {"merge", "supersede"}:
            continue
        raw_refs = dec.get("archive_refs") or []
        if not isinstance(raw_refs, list):
            continue
        archive_ids = list(dict.fromkeys(
            neighbor_ref_map[r] for r in raw_refs
            if isinstance(r, str) and r in neighbor_ref_map and neighbor_ref_map[r] not in claimed_archive_ids
        ))
        if not archive_ids:
            continue
        if action == "merge":
            merged_content = str(dec.get("merged_content") or "").strip()
            if not merged_content or len(merged_content) > 2000:
                continue
            updated_item = dict(item)
            updated_item["content"] = merged_content
            kws = dec.get("keywords") if isinstance(dec.get("keywords"), list) else []
            clean_kws = [str(k).strip() for k in kws if str(k).strip()][:8]
            if clean_kws:
                updated_item["keywords"] = clean_kws
            new_emb = await get_embedding(merged_content)
            claimed_archive_ids.update(archive_ids)
            results[orig_idx] = {
                "action": "merge",
                "item": updated_item,
                "embedding": new_emb or emb,
                "archive_ids": archive_ids,
                "reason": reason,
            }
        else:
            claimed_archive_ids.update(archive_ids)
            results[orig_idx] = {
                "action": "supersede",
                "item": item,
                "embedding": emb,
                "archive_ids": archive_ids,
                "reason": reason,
            }
    return results


async def reconcile_saved_long_term_memory(
    target: str,
    mem_id: str,
    *,
    model_key: str | None = None,
    get_db_fn=None,
    threshold: float = 0.78,
) -> dict:
    """Post-save reconciliation for live [MEMORY] writes. Never hides the newly saved row."""
    db_factory = get_db_fn or get_db
    table = _table(target)
    scope = _scope_where(target)
    async with db_factory() as db:
        db.row_factory = aiosqlite.Row
        row = await (await db.execute(
            f"SELECT id, content, keywords, importance, created_at, source_start_ts, source_end_ts, embedding "
            f"FROM {table} WHERE id=? AND {scope} AND COALESCE(archive_state,'active')='active'",
            (mem_id,),
        )).fetchone()
        if not row or not row["embedding"]:
            return {"ok": True, "action": "noop"}
        candidate = dict(row)
        emb = _unpack_embedding(candidate.pop("embedding"))
        neighbors = await find_similar_active_long_term(
            db, target, emb, exclude_id=mem_id, threshold=threshold, limit=3,
        )
    if not neighbors:
        return {"ok": True, "action": "keep_both"}
    if not model_key:
        try:
            from memory_compression_scheduler import _compression_model_for_target
            model_key = await _compression_model_for_target(target)
        except Exception:
            return {"ok": True, "action": "keep_both"}
    actor_context = _compression_actor_context(target)
    decision = await decide_long_term_upsert(
        target, candidate, neighbors, model_key=model_key, actor_context=actor_context, allow_skip=False,
    )
    action = decision["action"]
    archive_ids = [aid for aid in decision["archive_ids"] if aid != mem_id]
    if action not in {"merge", "supersede"} or not archive_ids:
        return {"ok": True, "action": "keep_both"}

    merged_emb_blob = None
    if action == "merge":
        new_emb = await get_embedding(decision["merged_content"])
        if new_emb:
            merged_emb_blob = _pack_embedding(new_emb)

    now = time.time()
    run_id = f"ltcr_{time.time_ns()}"
    placeholders = ",".join("?" for _ in archive_ids)
    seq = None
    async with db_factory() as db:
        await db.execute("BEGIN IMMEDIATE")
        if action == "merge":
            kw_value = _clean_keywords_for_store(target, decision["keywords"]) if decision["keywords"] else candidate.get("keywords")
            if merged_emb_blob is not None:
                await db.execute(
                    f"UPDATE {table} SET content=?, keywords=?, embedding=? WHERE id=? AND {scope}",
                    (decision["merged_content"], kw_value, merged_emb_blob, mem_id),
                )
            else:
                await db.execute(
                    f"UPDATE {table} SET content=?, keywords=? WHERE id=? AND {scope}",
                    (decision["merged_content"], kw_value, mem_id),
                )
        # Preserve embeddings on cold-archived long_term rows for instant restore.
        cur = await db.execute(
            f"UPDATE {table} SET archive_state='cold', archived_at=? "
            f"WHERE {scope} AND id IN ({placeholders}) AND COALESCE(archive_state,'active')='active'",
            (now, *archive_ids),
        )
        archived_count = cur.rowcount or 0
        try:
            await db.execute(
                "INSERT INTO long_term_curation_runs ("
                "id, target, mode, model_key, actor_name, status, candidate_count, group_count, "
                "archived_count, merged_count, downgraded_count, kept_count, plan_json, created_at, completed_at"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    run_id, target, "auto_on_write", model_key or "", actor_context.get("name", ""),
                    "completed", len(neighbors) + 1, 1,
                    archived_count, 1 if action == "merge" else 0, 0, 1,
                    json.dumps([{
                        "action": action,
                        "source_ids": archive_ids,
                        "keep_id": mem_id,
                        "reason": decision["reason"],
                    }], ensure_ascii=False),
                    now, now,
                ),
            )
        except Exception:
            pass
        await record_curation_action_in_tx(
            db, run_id=run_id, target=target, action=action,
            source_ids=archive_ids, result_id=mem_id, reason=decision["reason"],
        )
        seq = await _append_sync_event_best_effort(db, {
            "type": "memory_collection_changed",
            "data": {"reason": "long_term_on_write", "target": target, "id": mem_id},
        })
        await db.commit()
    _schedule_ws_event({
        "type": "memory_collection_changed",
        "data": {"reason": "long_term_on_write", "target": target, "id": mem_id},
    }, seq)
    return {"ok": True, "action": action, "archived_ids": archive_ids, "run_id": run_id}


def schedule_post_save_reconcile(target: str, mem_id: str) -> asyncio.Task | None:
    """Schedule background reconciliation without delaying the live chat response."""
    if not mem_id:
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None

    async def _runner():
        try:
            await reconcile_saved_long_term_memory(target, mem_id)
        except Exception:
            logger.warning("Post-save long-term reconcile failed for %s:%s", target, mem_id, exc_info=True)

    task = loop.create_task(_runner())
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)
    return task


async def _load_active_long_term_rows(db, target: str) -> list[dict]:
    table = _table(target)
    where = _long_term_where(target)
    db.row_factory = aiosqlite.Row
    cur = await db.execute(
        f"SELECT id, content, keywords, importance, created_at, source_start_ts, source_end_ts, "
        f"period_kind, evidence_summary, embedding FROM {table} "
        f"WHERE {where} AND COALESCE(archive_state,'active')='active' AND COALESCE(unresolved,0)=0 "
        f"ORDER BY COALESCE(source_end_ts, source_start_ts, created_at) ASC, id ASC"
    )
    return [dict(r) for r in await cur.fetchall()]


def _cluster_similar_indices(
    rows: list[dict],
    sim_threshold: float,
    *,
    max_cluster_size: int = 6,
) -> tuple[list[dict], dict[int, float]]:
    """Greedy complete-linkage clustering: every pair inside a cluster has cos >= sim_threshold."""
    n = len(rows)
    if n < 2:
        return [], {}
    valid_indices: list[int] = []
    vectors: list[bytes] = []
    dim = None
    for idx, row in enumerate(rows):
        blob = row.get("embedding")
        if not blob or not isinstance(blob, (bytes, bytearray)) or len(blob) % 4 != 0:
            continue
        vec_dim = len(blob) // 4
        if dim is None:
            dim = vec_dim
        if vec_dim != dim:
            continue
        valid_indices.append(idx)
        vectors.append(bytes(blob))
    m = len(valid_indices)
    if m < 2 or not dim:
        return [], {}

    if np is not None:
        mat = np.frombuffer(b"".join(vectors), dtype=np.float32).reshape(m, dim)
        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        norms = np.where(norms > 0, norms, 1.0)
        unit = mat / norms
        sim_mat = unit @ unit.T
        iu, ju = np.triu_indices(m, k=1)
        mask = sim_mat[iu, ju] >= sim_threshold
        pairs = sorted(
            zip(sim_mat[iu, ju][mask].tolist(), iu[mask].tolist(), ju[mask].tolist()),
            reverse=True,
        )
    else:
        unpacked = [_unpack_embedding(b) for b in vectors]
        sim_mat = [[1.0 if i == j else 0.0 for j in range(m)] for i in range(m)]
        pairs = []
        for pi in range(m):
            for pj in range(pi + 1, m):
                score = cosine_similarity(unpacked[pi], unpacked[pj])
                sim_mat[pi][pj] = score
                sim_mat[pj][pi] = score
                if score >= sim_threshold:
                    pairs.append((score, pi, pj))
        pairs.sort(reverse=True)

    assigned: set[int] = set()
    clusters: list[dict] = []
    node_max_sim: dict[int, float] = {}

    for _score, pi, pj in pairs:
        if pi in assigned or pj in assigned:
            continue
        group = [pi, pj]
        assigned.add(pi)
        assigned.add(pj)
        while len(group) < max_cluster_size:
            best_k = None
            best_min_s = sim_threshold - 1e-9
            if np is not None:
                min_to_group = sim_mat[group].min(axis=0)
                for pk in range(m):
                    if pk not in assigned:
                        val = float(min_to_group[pk])
                        if val >= sim_threshold and val > best_min_s:
                            best_min_s = val
                            best_k = pk
            else:
                for pk in range(m):
                    if pk not in assigned:
                        val = min(sim_mat[g][pk] for g in group)
                        if val >= sim_threshold and val > best_min_s:
                            best_min_s = val
                            best_k = pk
            if best_k is None:
                break
            group.append(best_k)
            assigned.add(best_k)

        pair_scores = [
            float(sim_mat[group[a]][group[b]])
            for a in range(len(group))
            for b in range(a + 1, len(group))
        ]
        min_s = min(pair_scores)
        max_s = max(pair_scores)
        for g in group:
            others = [float(sim_mat[g][h]) for h in group if h != g]
            node_max_sim[valid_indices[g]] = max(others) if others else max_s
        clusters.append({
            "indices": [valid_indices[g] for g in group],
            "min_sim": round(min_s, 3),
            "max_sim": round(max_s, 3),
        })

    clusters.sort(key=lambda c: (c["max_sim"], c["min_sim"]), reverse=True)
    return clusters, node_max_sim


async def build_long_term_curation_groups(
    target: str,
    *,
    now_ts: float | None = None,
    sim_threshold: float = 0.85,
    stale_days: int = 90,
    max_groups: int = DEFAULT_MAX_GROUPS,
    get_db_fn=None,
) -> dict:
    target = "chatroom" if target == "chatroom" else "main"
    now = float(now_ts if now_ts is not None else time.time())
    db_factory = get_db_fn or get_db
    async with db_factory() as db:
        rows = await _load_active_long_term_rows(db, target)
    clusters, max_sim = _cluster_similar_indices(rows, sim_threshold)
    clustered_indices = {idx for c in clusters for idx in c["indices"]}
    cutoff = now - stale_days * 86400.0
    stale_indices = [
        idx for idx, row in enumerate(rows)
        if idx not in clustered_indices and _event_ts(row) > 0 and _event_ts(row) <= cutoff
    ]

    all_clusters: list[dict] = []
    for c in clusters[:100]:
        ordered = sorted(c["indices"], key=lambda idx: (_event_ts(rows[idx]), rows[idx]["id"]), reverse=True)
        preview_items = []
        for pos, idx in enumerate(ordered):
            ts = _event_ts(rows[idx])
            preview_items.append({
                "id": rows[idx]["id"],
                "date": _date_label(ts),
                "age_days": max(0, int((now - ts) // 86400)) if ts > 0 else None,
                "is_newest": pos == 0,
                "content": rows[idx]["content"],
                "importance": rows[idx].get("importance", 0.5),
                "period_kind": rows[idx].get("period_kind") or "",
                "max_sim": round(max_sim.get(idx, 0.0), 3),
            })
        all_clusters.append({
            "min_sim": c["min_sim"],
            "max_sim": c["max_sim"],
            "items": preview_items,
        })

    all_stale_items: list[dict] = []
    for idx in stale_indices[:300]:
        ts = _event_ts(rows[idx])
        all_stale_items.append({
            "id": rows[idx]["id"],
            "date": _date_label(ts),
            "age_days": max(0, int((now - ts) // 86400)) if ts > 0 else None,
            "content": rows[idx]["content"],
            "importance": rows[idx].get("importance", 0.5),
            "period_kind": rows[idx].get("period_kind") or "",
        })

    groups: list[dict] = []
    for c in clusters:
        if len(groups) >= max_groups:
            break
        group_rows = []
        for idx in c["indices"]:
            r = dict(rows[idx])
            r.pop("embedding", None)
            r["max_sim"] = round(max_sim.get(idx, 0.0), 3)
            group_rows.append(r)
        groups.append({
            "kind": "similarity_cluster",
            "min_sim": c["min_sim"],
            "max_sim": c["max_sim"],
            "memory_ids": [r["id"] for r in group_rows],
            "rows": group_rows,
        })

    for start in range(0, len(stale_indices), 8):
        if len(groups) >= max_groups:
            break
        chunk = stale_indices[start:start + 8]
        group_rows = []
        for idx in chunk:
            r = dict(rows[idx])
            r.pop("embedding", None)
            group_rows.append(r)
        groups.append({
            "kind": "stale_batch",
            "memory_ids": [r["id"] for r in group_rows],
            "rows": group_rows,
        })

    return {
        "target": target,
        "active_long_term_count": len(rows),
        "cluster_count": len(clusters),
        "stale_count": len(stale_indices),
        "group_count": len(groups),
        "max_groups": max_groups,
        "candidate_count": sum(len(g["memory_ids"]) for g in groups),
        "estimated_calls": len(groups),
        "can_run": bool(groups),
        "sim_threshold": sim_threshold,
        "stale_days": stale_days,
        "groups": groups,
        "clusters": all_clusters,
        "stale_items": all_stale_items,
    }


async def curation_preview(target: str, *, now_ts: float | None = None, get_db_fn=None) -> dict:
    target = "chatroom" if target == "chatroom" else "main"
    await ensure_long_term_curation_schema(get_db_fn=get_db_fn)
    built = await build_long_term_curation_groups(target, now_ts=now_ts, get_db_fn=get_db_fn)
    db_factory = get_db_fn or get_db
    schedule = None
    latest_run = None
    async with db_factory() as db:
        db.row_factory = aiosqlite.Row
        srow = await (await db.execute(
            "SELECT * FROM long_term_curation_schedule WHERE target=?", (target,)
        )).fetchone()
        if srow:
            schedule = dict(srow)
        rrow = await (await db.execute(
            "SELECT id, target, mode, model_key, actor_name, status, candidate_count, group_count, "
            "archived_count, merged_count, downgraded_count, kept_count, created_at, completed_at "
            "FROM long_term_curation_runs WHERE target=? ORDER BY created_at DESC LIMIT 1",
            (target,),
        )).fetchone()
        if rrow:
            latest_run = dict(rrow)
    return {
        **{k: v for k, v in built.items() if k != "groups"},
        "interval_days": DEFAULT_INTERVAL_DAYS,
        "schedule": schedule,
        "latest_run": latest_run,
    }


def _curation_group_prompt(group: dict, actor_context: dict) -> tuple[str, dict[str, str]]:
    ref_map = {f"L{idx}": row["id"] for idx, row in enumerate(group["rows"], start=1)}
    items_payload = [
        {
            "ref": f"L{idx}",
            "date": _date_label(_event_ts(row)),
            "importance": row.get("importance", 0.5),
            "origin": "压缩提炼fact" if row.get("period_kind") == "fact" else "直接写入",
            "content": row["content"],
        }
        for idx, row in enumerate(group["rows"], start=1)
    ]
    kind_desc = (
        "这组是高度相似的长期记忆（可能包含同义复读，或新旧状态更新）。"
        if group["kind"] == "similarity_cluster"
        else "这组是距今超过 90 天的旧长期记忆（可能包含已过期的阶段性规则/目标，或被误标为长期的一次性日常）。"
    )
    prompt = (
        "你是下面角色配置中的 AI 伴侣，正在亲自整理自己的长期重要记忆库。"
        "你必须保持自己的性格、在乎的点与情感浓度，绝不能像冷冰冰的客服一样清理记忆。\n"
        f"你的角色信息与用户信息：{json.dumps(actor_context, ensure_ascii=False)}\n"
        f"本组说明：{kind_desc}\n\n"
        "【硬性情感与关系保护红线】\n"
        "- 绝不得归档、冲淡或合并掉：吵架与和好、甜蜜互动、重要承诺、情绪转折、纪念日、身体安全/严重过敏、核心性格与关系边界。\n"
        "- 拿不准时宁可保留，不要误伤有温度的回忆。\n"
        "- 合并正文统一使用第三人称姓名叙述（使用配置中的 name 和 user_name，不使用我/你/他/她等代词）。\n\n"
        "【允许的整理动作（所有被移出的旧条目只会进入冷归档，不会物理删除）】\n"
        "- merge：多条同义重复的长期事实合并为一条完整、自然的新记忆；列出 source_refs（>=2），给出 merged_content、keywords。\n"
        "- supersede：明确被新状态取代的旧规则/旧时间窗口/旧数字/旧协议；指定 keep_ref（保留的那条）和 archive_refs（将被冷归档的旧条目）。\n"
        "- downgrade_daily：明显属于一次性日常记录（如单次吃药、单日称重），降回 daily 参与正常的日/周/月压缩；列出 target_refs。\n"
        "- retire_cold：明确已结束或失效的短期规则/临时计划（非情感记忆），移入冷归档；列出 target_refs。\n"
        "- 不需要动的记忆直接忽略不输出（视为保留）。每条记忆最多出现在一个动作里。\n\n"
        "严格输出 JSON：\n"
        '{"actions":['
        '{"action":"merge","source_refs":["L1","L2"],"merged_content":"...","keywords":["词"],"reason":"..."},'
        '{"action":"supersede","keep_ref":"L2","archive_refs":["L1"],"reason":"..."},'
        '{"action":"downgrade_daily","target_refs":["L3"],"reason":"..."},'
        '{"action":"retire_cold","target_refs":["L4"],"reason":"..."}'
        '],"reflection":"可选，一句符合人设的整理感想，<=80字"}\n'
        f"本组记忆：{json.dumps(items_payload, ensure_ascii=False)}"
    )
    return prompt, ref_map


def _validate_group_actions(parsed: dict | None, group: dict, ref_map: dict[str, str], consumed_ids: set[str]) -> list[dict]:
    if not isinstance(parsed, dict):
        return []
    raw_actions = parsed.get("actions")
    if not isinstance(raw_actions, list):
        return []
    rows_by_id = {r["id"]: r for r in group["rows"]}
    validated: list[dict] = []
    for raw in raw_actions:
        if not isinstance(raw, dict):
            continue
        action = str(raw.get("action") or "").strip().lower()
        reason = str(raw.get("reason") or "").strip()[:300]
        if action == "merge":
            refs = raw.get("source_refs") or []
            src_ids = list(dict.fromkeys(ref_map[r] for r in refs if isinstance(r, str) and r in ref_map))
            merged_content = str(raw.get("merged_content") or "").strip()
            if len(src_ids) < 2 or not merged_content or len(merged_content) > 2000:
                continue
            if any(sid in consumed_ids for sid in src_ids):
                continue
            consumed_ids.update(src_ids)
            kws = raw.get("keywords") if isinstance(raw.get("keywords"), list) else []
            validated.append({
                "id": f"act_{uuid.uuid4().hex[:10]}",
                "action": "merge",
                "source_ids": src_ids,
                "source_previews": [{"id": sid, "content": rows_by_id[sid]["content"], "date": _date_label(_event_ts(rows_by_id[sid]))} for sid in src_ids],
                "merged_content": merged_content,
                "keywords": [str(k).strip() for k in kws if str(k).strip()][:8],
                "importance": max(float(rows_by_id[sid].get("importance") or 0.5) for sid in src_ids),
                "reason": reason,
            })
        elif action == "supersede":
            keep_ref = raw.get("keep_ref")
            archive_refs = raw.get("archive_refs") or []
            if not isinstance(keep_ref, str) or keep_ref not in ref_map:
                continue
            keep_id = ref_map[keep_ref]
            archive_ids = list(dict.fromkeys(
                ref_map[r] for r in archive_refs if isinstance(r, str) and r in ref_map and ref_map[r] != keep_id
            ))
            if not archive_ids or keep_id in consumed_ids or any(aid in consumed_ids for aid in archive_ids):
                continue
            consumed_ids.add(keep_id)
            consumed_ids.update(archive_ids)
            validated.append({
                "id": f"act_{uuid.uuid4().hex[:10]}",
                "action": "supersede",
                "keep_id": keep_id,
                "keep_preview": {"id": keep_id, "content": rows_by_id[keep_id]["content"], "date": _date_label(_event_ts(rows_by_id[keep_id]))},
                "source_ids": archive_ids,
                "source_previews": [{"id": aid, "content": rows_by_id[aid]["content"], "date": _date_label(_event_ts(rows_by_id[aid]))} for aid in archive_ids],
                "reason": reason,
            })
        elif action in {"downgrade_daily", "retire_cold"}:
            refs = raw.get("target_refs") or []
            target_ids = list(dict.fromkeys(ref_map[r] for r in refs if isinstance(r, str) and r in ref_map))
            target_ids = [tid for tid in target_ids if tid not in consumed_ids]
            if not target_ids:
                continue
            consumed_ids.update(target_ids)
            validated.append({
                "id": f"act_{uuid.uuid4().hex[:10]}",
                "action": action,
                "source_ids": target_ids,
                "source_previews": [{"id": tid, "content": rows_by_id[tid]["content"], "date": _date_label(_event_ts(rows_by_id[tid]))} for tid in target_ids],
                "reason": reason,
            })
    return validated


async def generate_curation_plan(
    target: str,
    model_key: str,
    *,
    now_ts: float | None = None,
    mode: str = "preview",
    get_db_fn=None,
) -> dict:
    target = "chatroom" if target == "chatroom" else "main"
    if not model_key or model_key not in MODELS or is_model_deprecated(model_key):
        return {"ok": False, "reason": "invalid_model", "message": "请选择有效的整理模型。"}
    lock = _CURATION_LOCKS.setdefault(target, asyncio.Lock())
    async with lock:
        await ensure_long_term_curation_schema(get_db_fn=get_db_fn)
        built = await build_long_term_curation_groups(target, now_ts=now_ts, get_db_fn=get_db_fn)
        if not built["can_run"]:
            return {"ok": False, "reason": "no_candidates", "message": "目前没有需要整理的相似或超期长期记忆。", "preview": {k: v for k, v in built.items() if k != "groups"}}

        actor_context = _compression_actor_context(target)
        plan: list[dict] = []
        consumed_ids: set[str] = set()
        reflections: list[str] = []
        for group in built["groups"]:
            prompt, ref_map = _curation_group_prompt(group, actor_context)
            try:
                raw = await _call_compression_model(model_key, prompt)
            except Exception as exc:
                logger.warning("Long-term curation group call failed: %s", type(exc).__name__)
                continue
            parsed = _parse_json_response(raw) if isinstance(raw, str) else (raw if isinstance(raw, dict) else None)
            if isinstance(parsed, dict) and str(parsed.get("reflection") or "").strip():
                reflections.append(str(parsed["reflection"]).strip()[:80])
            plan.extend(_validate_group_actions(parsed, group, ref_map, consumed_ids))

        run_id = f"ltcr_{time.time_ns()}"
        now = float(now_ts if now_ts is not None else time.time())
        db_factory = get_db_fn or get_db
        async with db_factory() as db:
            await db.execute(
                "INSERT INTO long_term_curation_runs ("
                "id, target, mode, model_key, actor_name, status, candidate_count, group_count, "
                "plan_json, reflection, created_at"
                ") VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    run_id, target, mode, model_key, actor_context.get("name", ""), "preview",
                    built["candidate_count"], built["group_count"],
                    json.dumps(plan, ensure_ascii=False),
                    reflections[0] if reflections else "",
                    now,
                ),
            )
            await db.commit()
        return {
            "ok": True,
            "run_id": run_id,
            "target": target,
            "model_key": model_key,
            "actor_name": actor_context.get("name", ""),
            "candidate_count": built["candidate_count"],
            "group_count": built["group_count"],
            "action_count": len(plan),
            "reflection": reflections[0] if reflections else "",
            "actions": plan,
        }


async def apply_curation_run(
    run_id: str,
    *,
    excluded_action_ids: list[str] | None = None,
    get_db_fn=None,
) -> dict:
    db_factory = get_db_fn or get_db
    excluded = set(excluded_action_ids or [])
    async with db_factory() as db:
        db.row_factory = aiosqlite.Row
        row = await (await db.execute(
            "SELECT * FROM long_term_curation_runs WHERE id=?", (run_id,)
        )).fetchone()
        if not row:
            return {"ok": False, "reason": "not_found", "message": "整理预览不存在。"}
        run = dict(row)
    if run["status"] != "preview":
        return {"ok": False, "reason": "already_applied", "message": "这条整理预览已处理过。"}
    target = run["target"]
    table = _table(target)
    scope = _scope_where(target)
    plan = json.loads(run.get("plan_json") or "[]")
    selected = [a for a in plan if a.get("id") not in excluded]

    # Pre-compute embeddings for merged entries before taking the write lock.
    merge_embeddings: dict[str, bytes | None] = {}
    for act in selected:
        if act.get("action") == "merge":
            vec = await get_embedding(act["merged_content"])
            merge_embeddings[act["id"]] = _pack_embedding(vec) if vec else None

    now = time.time()
    archived_count = merged_count = downgraded_count = 0
    seq = None
    async with db_factory() as db:
        db.row_factory = aiosqlite.Row
        await db.execute("BEGIN IMMEDIATE")
        for act in selected:
            kind = act.get("action")
            src_ids = [str(s) for s in (act.get("source_ids") or []) if s]
            if not src_ids:
                continue
            placeholders = ",".join("?" for _ in src_ids)
            if kind == "merge":
                active_rows = await (await db.execute(
                    f"SELECT * FROM {table} WHERE {scope} AND id IN ({placeholders}) AND COALESCE(archive_state,'active')='active'",
                    src_ids,
                )).fetchall()
                if len(active_rows) < 2:
                    continue
                valid_ids = [r["id"] for r in active_rows]
                v_ph = ",".join("?" for _ in valid_ids)
                start_candidates = [float(r["source_start_ts"] or r["created_at"]) for r in active_rows if r["source_start_ts"] or r["created_at"]]
                end_candidates = [float(r["source_end_ts"] or r["created_at"]) for r in active_rows if r["source_end_ts"] or r["created_at"]]
                p_start = min(start_candidates) if start_candidates else now
                p_end = max(end_candidates) if end_candidates else now
                new_id = f"memlt_{time.time_ns()}_{merged_count}"
                kw_val = _clean_keywords_for_store(target, act.get("keywords") or [])
                importance = float(act.get("importance") or 0.8)
                emb_blob = merge_embeddings.get(act["id"])
                if target == "main":
                    await db.execute(
                        "INSERT INTO memories ("
                        "id, content, type, created_at, source_conv, embedding, keywords, importance, "
                        "source_start_ts, source_end_ts, unresolved, source_msg_id, compression_stage, "
                        "evidence_summary, evidence_detail_level, archive_state, period_kind, source_memory_ids"
                        ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            new_id, act["merged_content"], "important", now, "long_term_curation",
                            emb_blob, kw_val, importance, p_start, p_end, 0, "[]", 0,
                            "由长期记忆自主整理合并，旧条目保存在冷归档。", "summary", "active", "fact",
                            json.dumps(valid_ids, ensure_ascii=False),
                        ),
                    )
                else:
                    first = dict(active_rows[0])
                    await db.execute(
                        "INSERT INTO chatroom_memories ("
                        "id, room_id, scope, content, keywords, importance, embedding, "
                        "source_start_ts, source_end_ts, created_at, unresolved, source_msg_id, "
                        "memory_kind, compression_stage, evidence_summary, evidence_detail_level, "
                        "archive_state, period_kind, source_memory_ids"
                        ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            new_id, first.get("room_id") or "connor_unified", "connor",
                            act["merged_content"], kw_val, importance, emb_blob,
                            p_start, p_end, now, 0, "[]", "long_term", 0,
                            "由长期记忆自主整理合并，旧条目保存在冷归档。", "summary", "active", "fact",
                            json.dumps(valid_ids, ensure_ascii=False),
                        ),
                    )
                # Preserve embeddings on cold-archived long_term rows.
                cur = await db.execute(
                    f"UPDATE {table} SET archive_state='cold', archived_at=? "
                    f"WHERE {scope} AND id IN ({v_ph}) AND COALESCE(archive_state,'active')='active'",
                    (now, *valid_ids),
                )
                archived_count += cur.rowcount or 0
                merged_count += 1
                await record_curation_action_in_tx(
                    db, run_id=run_id, target=target, action="merge",
                    source_ids=valid_ids, result_id=new_id, reason=act.get("reason", ""),
                )
            elif kind in {"supersede", "retire_cold"}:
                cur = await db.execute(
                    f"UPDATE {table} SET archive_state='cold', archived_at=? "
                    f"WHERE {scope} AND id IN ({placeholders}) AND COALESCE(archive_state,'active')='active'",
                    (now, *src_ids),
                )
                archived_count += cur.rowcount or 0
                await record_curation_action_in_tx(
                    db, run_id=run_id, target=target, action=kind,
                    source_ids=src_ids, result_id=str(act.get("keep_id") or ""), reason=act.get("reason", ""),
                )
            elif kind == "downgrade_daily":
                if target == "main":
                    cur = await db.execute(
                        f"UPDATE {table} SET type='daily', period_kind=CASE WHEN period_kind='fact' THEN '' ELSE period_kind END "
                        f"WHERE {scope} AND id IN ({placeholders}) AND COALESCE(archive_state,'active')='active'",
                        src_ids,
                    )
                else:
                    cur = await db.execute(
                        f"UPDATE {table} SET memory_kind='daily', period_kind=CASE WHEN period_kind='fact' THEN '' ELSE period_kind END "
                        f"WHERE {scope} AND id IN ({placeholders}) AND COALESCE(archive_state,'active')='active'",
                        src_ids,
                    )
                downgraded_count += cur.rowcount or 0
                await record_curation_action_in_tx(
                    db, run_id=run_id, target=target, action="downgrade_daily",
                    source_ids=src_ids, reason=act.get("reason", ""),
                )

        kept_count = max(0, int(run.get("candidate_count") or 0) - archived_count - downgraded_count)
        await db.execute(
            "UPDATE long_term_curation_runs SET status='completed', archived_count=?, merged_count=?, "
            "downgraded_count=?, kept_count=?, completed_at=? WHERE id=?",
            (archived_count, merged_count, downgraded_count, kept_count, now, run_id),
        )
        await db.execute(
            "INSERT INTO long_term_curation_schedule (target, last_run_day, last_run_ts, status, attempts, retry_after, error) "
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT(target) DO UPDATE SET "
            "last_run_day=excluded.last_run_day, last_run_ts=excluded.last_run_ts, "
            "status=excluded.status, attempts=0, retry_after=0, error=''",
            (target, memory_day_for_ts(now), now, "completed", 0, 0, ""),
        )
        seq = await _append_sync_event_best_effort(db, {
            "type": "memory_collection_changed",
            "data": {"reason": "long_term_curation", "target": target, "run_id": run_id},
        })
        await db.commit()

    _schedule_ws_event({
        "type": "memory_collection_changed",
        "data": {"reason": "long_term_curation", "target": target, "run_id": run_id},
    }, seq)
    return {
        "ok": True,
        "run_id": run_id,
        "target": target,
        "archived_count": archived_count,
        "merged_count": merged_count,
        "downgraded_count": downgraded_count,
        "kept_count": kept_count,
    }


async def run_long_term_curation(
    target: str,
    model_key: str,
    *,
    now_ts: float | None = None,
    mode: str = "auto_scheduled",
    get_db_fn=None,
) -> dict:
    planned = await generate_curation_plan(target, model_key, now_ts=now_ts, mode=mode, get_db_fn=get_db_fn)
    if not planned.get("ok"):
        return planned
    return await apply_curation_run(planned["run_id"], get_db_fn=get_db_fn)


async def list_curation_history(target: str, *, limit: int = 15, get_db_fn=None) -> dict:
    target = "chatroom" if target == "chatroom" else "main"
    await ensure_long_term_curation_schema(get_db_fn=get_db_fn)
    db_factory = get_db_fn or get_db
    async with db_factory() as db:
        db.row_factory = aiosqlite.Row
        rows = await (await db.execute(
            "SELECT id, target, mode, model_key, actor_name, status, candidate_count, group_count, "
            "archived_count, merged_count, downgraded_count, kept_count, reflection, error, "
            "created_at, completed_at FROM long_term_curation_runs "
            "WHERE target=? ORDER BY created_at DESC LIMIT ?",
            (target, max(1, min(100, int(limit)))),
        )).fetchall()
    return {"items": [dict(r) for r in rows]}


async def run_due_long_term_curation(
    now_ts: float | None = None,
    *,
    interval_days: int = DEFAULT_INTERVAL_DAYS,
    get_db_fn=None,
) -> dict:
    """Biweekly long-term memory curation hooked after the 05:00 daily/weekly check."""
    now = float(now_ts if now_ts is not None else time.time())
    await ensure_long_term_curation_schema(get_db_fn=get_db_fn)
    db_factory = get_db_fn or get_db
    interval_sec = interval_days * 86400.0
    results: dict[str, dict] = {}
    for target in ("main", "chatroom"):
        async with db_factory() as db:
            db.row_factory = aiosqlite.Row
            row = await (await db.execute(
                "SELECT * FROM long_term_curation_schedule WHERE target=?", (target,)
            )).fetchone()
            if row is None:
                # Seed safely on first boot so restarting never fires unexpected bulk LLM calls.
                await db.execute(
                    "INSERT INTO long_term_curation_schedule "
                    "(target, last_run_day, last_run_ts, status, attempts, retry_after, error) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (target, memory_day_for_ts(now), now, "seeded", 0, 0, ""),
                )
                await db.commit()
                results[target] = {"ok": True, "action": "seeded"}
                continue
            last_run_ts = float(row["last_run_ts"] or 0)
            status = str(row["status"] or "")
            attempts = int(row["attempts"] or 0)
            retry_after = float(row["retry_after"] or 0)
            if status != "failed" and (now - last_run_ts) < interval_sec:
                continue
            if status == "failed" and (attempts >= MAX_ATTEMPTS or retry_after > now):
                continue
            next_attempts = (attempts if status == "failed" else 0) + 1
            await db.execute(
                "UPDATE long_term_curation_schedule SET status='running', attempts=?, retry_after=?, error='' "
                "WHERE target=?",
                (next_attempts, now + RETRY_SECONDS, target),
            )
            await db.commit()

        try:
            from memory_compression_scheduler import _compression_model_for_target
            model_key = await _compression_model_for_target(target)
            res = await run_long_term_curation(target, model_key, now_ts=now, mode="auto_scheduled", get_db_fn=db_factory)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Scheduled long-term curation failed for %s", target)
            res = {"ok": False, "message": str(exc)}

        if res.get("ok") or res.get("reason") == "no_candidates":
            async with db_factory() as db:
                await db.execute(
                    "UPDATE long_term_curation_schedule SET last_run_day=?, last_run_ts=?, status='completed', "
                    "attempts=0, retry_after=0, error='' WHERE target=?",
                    (memory_day_for_ts(now), now, target),
                )
                await db.commit()
        else:
            async with db_factory() as db:
                await db.execute(
                    "UPDATE long_term_curation_schedule SET status='failed', retry_after=?, error=? WHERE target=?",
                    (now + RETRY_SECONDS, str(res.get("message") or "整理失败")[:300], target),
                )
                await db.commit()
        results[target] = res
    return results
