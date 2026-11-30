"""Behavioral tests for the shared three-person doodle board and memory wall."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))

import doodle_board as db_mod
import doodle_board_ai as ai_mod
import routes.doodle_board as routes_mod
from main import app


def _make_sample_png_bytes(width: int = 300, height: int = 400, color: tuple[int, int, int] = (250, 240, 225)) -> bytes:
    img = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture()
def store(tmp_path: Path) -> db_mod.DoodleBoardStore:
    return db_mod.DoodleBoardStore(tmp_path / "doodle_board")


def test_initial_board_and_starter_magnets(store: db_mod.DoodleBoardStore):
    board = store.get_or_create_active_board()
    assert board["status"] == "active"
    assert board["width"] == db_mod.BOARD_WIDTH
    assert board["height"] == db_mod.BOARD_HEIGHT

    detail = store.get_board_detail(board["id"])
    assert detail is not None
    assert detail["item_count"] == 0

    magnets = store.list_magnets()
    assert len(magnets) == len(db_mod.STARTER_MAGNETS)
    assert any(m["title"] == "热美式" for m in magnets)


def test_item_crud_undo_and_clear(store: db_mod.DoodleBoardStore):
    board = store.get_or_create_active_board()
    stroke = store.add_item(
        board["id"],
        "stroke",
        "user",
        {"points": [[100, 120], [240, 260]], "color": "#e85d52", "width": 8, "brush": "wobbly"},
    )
    magnet = store.add_item(
        board["id"],
        "pixel_magnet",
        "aion",
        {"title": "小星星", "size": 8, "palette": {"Y": "#ffd447"}, "grid": ["..YY....", ".YYYY..."], "x": 300, "y": 400},
    )
    note = store.add_item(
        board["id"],
        "note",
        "connor",
        {"text": "今晚记得喝水", "x": 500, "y": 600, "style": "sticky"},
    )

    detail = store.get_board_detail(board["id"])
    assert detail["item_count"] == 3
    assert [i["kind"] for i in detail["items"]] == ["stroke", "pixel_magnet", "note"]

    moved = store.update_item(board["id"], magnet["id"], {"x": 360, "rotation": 12})
    assert moved["payload"]["x"] == 360.0
    assert moved["payload"]["rotation"] == 12.0

    undone = store.undo_last_item(board["id"])
    assert undone is not None
    assert undone["id"] == note["id"]
    assert store.get_board_detail(board["id"])["item_count"] == 2

    assert store.delete_item(board["id"], stroke["id"]) is True
    assert store.get_board_detail(board["id"])["item_count"] == 1

    cleared = store.clear_board(board["id"])
    assert cleared == 1
    assert store.get_board_detail(board["id"])["item_count"] == 0


def test_normalization_clamps_and_handles_messy_ai_payloads():
    stroke = db_mod.normalize_stroke_payload(
        {"points": [[-50, 9999], [450, 600]], "width": 999, "brush": "invalid", "wobble": 9.9},
        default_brush="wobbly",
        default_wobble=1.2,
    )
    assert stroke["points"][0] == [0.0, 1200.0]
    assert stroke["width"] == 28.0
    assert stroke["brush"] == "wobbly"
    assert stroke["wobble"] == 2.5

    with pytest.raises(ValueError):
        db_mod.normalize_stroke_payload({"points": [[100, 100]]})

    magnet = db_mod.normalize_pixel_magnet_payload(
        {
            "title": "   测试磁贴   ",
            "size": 10,
            "palette": {},
            "grid": ["..AB..", ".AABB.", "...."],
            "x": -100,
            "y": 5000,
        }
    )
    assert magnet["size"] == 10
    assert len(magnet["grid"]) == 10
    assert all(len(row) == 10 for row in magnet["grid"])
    assert "A" in magnet["palette"] and "B" in magnet["palette"]
    assert magnet["x"] == 48.0
    assert magnet["y"] == 1152.0


def test_archive_restore_and_delete_memory_wall(store: db_mod.DoodleBoardStore):
    board = store.get_or_create_active_board()
    store.add_item(
        board["id"],
        "note",
        "user",
        {"text": "第一张画布留念", "x": 420, "y": 500, "style": "sticky"},
    )

    # Archive without client snapshot -> Pillow fallback renders valid 900x1200 PNG.
    archived_res = store.archive_and_create_board(
        board["id"],
        actor="user",
        archive_title="周日涂鸦",
        archive_note="画得很开心",
        new_title="第二张画布",
        new_theme="warm-cork",
    )
    archived = archived_res["archived_board"]
    new_active = archived_res["active_board"]
    assert archived is not None
    assert archived["status"] == "archived"
    assert archived["title"] == "周日涂鸦"
    assert new_active["status"] == "active"
    assert new_active["theme"] == "warm-cork"

    snap_file = store.snapshot_path(archived["snapshot_filename"])
    assert snap_file is not None and snap_file.is_file()
    with Image.open(snap_file) as img:
        assert img.size == (db_mod.BOARD_WIDTH, db_mod.BOARD_HEIGHT)

    wall = store.list_archived_boards()
    assert wall["total"] == 1

    # Add an item on the new board, then restore the archived one.
    store.add_item(new_active["id"], "stroke", "aion", {"points": [[50, 50], [180, 180]]})
    restored = store.restore_archived_board(archived["id"])
    assert restored["id"] == archived["id"]
    assert restored["status"] == "active"

    # Now the previous active board was archived onto the wall.
    wall_after = store.list_archived_boards()
    assert wall_after["total"] == 1
    assert wall_after["boards"][0]["id"] == new_active["id"]

    # Delete from memory wall and verify snapshot file cleanup.
    old_snap = store.snapshot_path(wall_after["boards"][0]["snapshot_filename"])
    assert store.delete_archived_board(new_active["id"]) is True
    assert store.list_archived_boards()["total"] == 0
    assert old_snap is not None and not old_snap.exists()


def test_summon_both_actors_sequentially_and_new_canvas(store: db_mod.DoodleBoardStore):
    board = store.get_or_create_active_board()
    store.add_item(board["id"], "stroke", "user", {"points": [[200, 200], [320, 340]]})

    seen_calls: list[tuple[str, str]] = []

    async def fake_caller(actor: str, messages: list[dict]) -> str:
        content = messages[-1]["content"]
        seen_calls.append((actor, content))
        if actor == "aion":
            return json.dumps(
                {
                    "comment": "给你补了一颗小星星和热美式",
                    "new_canvas": False,
                    "strokes": [
                        {"points": [[330, 220], [390, 260], [350, 310]], "color": "#5b7bb4", "width": 6}
                    ],
                    "pixel_magnets": [
                        {
                            "title": "蓝莓派",
                            "size": 8,
                            "palette": {"B": "#3a2c26", "U": "#5b7bb4"},
                            "grid": ["..BBBB..", ".BUUUUB.", ".BUUUUB.", "..BBBB.."],
                            "x": 620,
                            "y": 320,
                        }
                    ],
                    "notes": [{"text": "早点休息，小鬣狗", "x": 620, "y": 500}],
                },
                ensure_ascii=False,
            )
        return json.dumps(
            {
                "comment": "画布热闹了，我开一张新的暖木板接着画",
                "new_canvas": True,
                "archive_title": "三人第一版",
                "new_title": "新木板涂鸦",
                "new_theme": "warm-cork",
                "strokes": [{"points": [[120, 120], [220, 180]], "color": "#c97349"}],
                "pixel_magnets": [],
                "notes": [{"text": "新画布第一张便利贴", "x": 400, "y": 350}],
            },
            ensure_ascii=False,
        )

    result = asyncio.run(
        ai_mod.summon_actors(
            "both",
            prompt="一起来画两笔",
            canvas_png_bytes=_make_sample_png_bytes(),
            store=store,
            call_actor_fn=fake_caller,
        )
    )

    assert len(seen_calls) == 2
    assert seen_calls[0][0] == "aion"
    assert seen_calls[1][0] == "connor"
    # Connor must see Aion's newly added magnet & note in the summary.
    assert "蓝莓派" in seen_calls[1][1]
    assert "早点休息" in seen_calls[1][1]

    assert result["turns"][0]["opened_new_canvas"] is False
    assert result["turns"][1]["opened_new_canvas"] is True
    assert result["board"]["title"] == "新木板涂鸦"
    assert result["board"]["theme"] == "warm-cork"
    assert result["board"]["created_by"] == "connor"
    assert result["wall_count"] == 1

    # New magnet from Aion was also saved to the shared magnet library.
    assert any(m["title"] == "蓝莓派" for m in result["magnets"])


def test_ai_new_canvas_on_empty_board_does_not_archive_empty_canvas(store: db_mod.DoodleBoardStore):
    board = store.get_or_create_active_board()

    async def fake_caller(actor: str, messages: list[dict]) -> str:
        return json.dumps(
            {
                "comment": "先换个黑板底色再画",
                "new_canvas": True,
                "new_title": "黑板涂鸦夜",
                "new_theme": "chalk-green",
                "strokes": [{"points": [[150, 200], [300, 250]], "color": "#fff8eb"}],
                "notes": [],
                "pixel_magnets": [],
            },
            ensure_ascii=False,
        )

    res = asyncio.run(ai_mod.summon_actors("aion", store=store, call_actor_fn=fake_caller))
    assert res["board"]["id"] == board["id"]
    assert res["board"]["theme"] == "chalk-green"
    assert res["wall_count"] == 0


def test_http_routes_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    isolated_store = db_mod.DoodleBoardStore(tmp_path / "http_doodle")
    monkeypatch.setattr(routes_mod, "store", isolated_store)

    async def fake_summon(target: str, *, prompt: str = "", canvas_png_bytes=None, store=None):
        active = store.get_or_create_active_board()
        store.add_item(active["id"], "note", target if target != "both" else "aion", {"text": f"收到：{prompt}"})
        return {
            "turns": [{"actor": "aion", "actor_name": "Aion", "comment": "画好啦", "summary": "Aion留了便签"}],
            "board": store.get_board_detail(active["id"]),
            "wall_count": store.list_archived_boards(limit=1)["total"],
            "magnets": store.list_magnets(),
        }

    monkeypatch.setattr(routes_mod, "summon_actors", fake_summon)

    client = TestClient(app)

    page = client.get("/doodle-board")
    assert page.status_code == 200
    assert "小家涂鸦板" in page.text

    state_res = client.get("/api/doodle-board/state")
    assert state_res.status_code == 200
    board_id = state_res.json()["board"]["id"]

    add_res = client.post(
        f"/api/doodle-board/boards/{board_id}/items",
        json={"kind": "stroke", "author": "user", "payload": {"points": [[10, 20], [80, 90]]}},
    )
    assert add_res.status_code == 200
    assert add_res.json()["board"]["item_count"] == 1

    summon_res = client.post(
        "/api/doodle-board/summon",
        json={"target": "aion", "prompt": "画只猫"},
    )
    assert summon_res.status_code == 200
    assert summon_res.json()["board"]["item_count"] == 2

    snap_b64 = base64.b64encode(_make_sample_png_bytes()).decode("ascii")
    arch_res = client.post(
        f"/api/doodle-board/boards/{board_id}/archive-and-new",
        json={
            "actor": "user",
            "archive_title": "测试留念",
            "new_title": "新一页",
            "snapshot_data_url": f"data:image/png;base64,{snap_b64}",
        },
    )
    assert arch_res.status_code == 200
    assert arch_res.json()["wall_count"] == 1
    snap_url = arch_res.json()["archived_board"]["snapshot_url"]

    snap_res = client.get(snap_url)
    assert snap_res.status_code == 200
    assert snap_res.headers["content-type"] == "image/png"

    wall_res = client.get("/api/doodle-board/wall")
    assert wall_res.status_code == 200
    assert wall_res.json()["total"] == 1


def test_eraser_normalization_and_snapshot_erasing(store: db_mod.DoodleBoardStore):
    eraser = db_mod.normalize_stroke_payload(
        {"points": [[200, 300], [400, 300]], "brush": "eraser", "width": 40, "wobble": 2.0, "closed": True, "fill": "#ff0000"}
    )
    assert eraser["brush"] == "eraser"
    assert eraser["width"] == 40.0
    assert eraser["wobble"] == 0.0
    assert eraser["closed"] is False
    assert eraser["fill"] == ""

    board = store.get_or_create_active_board()
    store.add_item(
        board["id"],
        "stroke",
        "user",
        {"points": [[200, 300], [400, 300]], "color": "#000000", "width": 20, "brush": "marker"},
    )
    before_png = db_mod.render_board_snapshot_png(board, store.get_board_detail(board["id"])["items"])
    with Image.open(io.BytesIO(before_png)) as img_before:
        assert max(img_before.getpixel((300, 300))) < 20

    store.add_item(board["id"], "stroke", "user", eraser)
    after_png = db_mod.render_board_snapshot_png(board, store.get_board_detail(board["id"])["items"])
    with Image.open(io.BytesIO(after_png)) as img_after:
        # Center of stroke should now match cream-fridge background (~253,247,238), not dark ink.
        assert min(img_after.getpixel((300, 300))) > 230


def test_undo_delete_and_redo_stack_plus_http(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    isolated = db_mod.DoodleBoardStore(tmp_path / "redo_doodle")
    board = isolated.get_or_create_active_board()

    s1 = isolated.add_item(board["id"], "stroke", "user", {"points": [[10, 10], [80, 80]]})
    connor_note = isolated.add_item(board["id"], "note", "connor", {"text": "Connor的便签", "x": 300, "y": 300})

    # Accidentally delete Connor's note -> redo restores it with original author & id.
    assert isolated.delete_item(board["id"], connor_note["id"]) is True
    detail = isolated.get_board_detail(board["id"])
    assert detail["item_count"] == 1
    assert detail["redo_count"] == 1

    restored = isolated.redo_last_item(board["id"])
    assert restored is not None
    assert restored["id"] == connor_note["id"]
    assert restored["author"] == "connor"
    assert restored["payload"]["text"] == "Connor的便签"
    assert isolated.get_board_detail(board["id"])["redo_count"] == 0

    # Undo then draw a new user stroke -> clears redo stack.
    isolated.undo_last_item(board["id"])
    assert isolated.get_board_detail(board["id"])["redo_count"] == 1
    isolated.add_item(board["id"], "stroke", "user", {"points": [[50, 50], [100, 100]]})
    assert isolated.get_board_detail(board["id"])["redo_count"] == 0
    assert isolated.redo_last_item(board["id"]) is None

    # HTTP /undo and /redo endpoints.
    monkeypatch.setattr(routes_mod, "store", isolated)
    client = TestClient(app)
    undo_res = client.post(f"/api/doodle-board/boards/{board['id']}/undo", json={})
    assert undo_res.status_code == 200
    assert undo_res.json()["board"]["redo_count"] == 1

    redo_res = client.post(f"/api/doodle-board/boards/{board['id']}/redo")
    assert redo_res.status_code == 200
    assert redo_res.json()["restored"] is not None
    assert redo_res.json()["board"]["redo_count"] == 0


def test_autonomous_visit_board_and_autonomy_registration(store: db_mod.DoodleBoardStore):
    import autonomy
    import autonomy_state

    assert "doodle_board" in autonomy_state.ACTION_IDS
    assert "doodle_board" not in autonomy_state.DEFAULT_OFF_ACTIONS
    assert "doodle_board" in autonomy.QUIET_ACTIONS
    assert "doodle_board" in autonomy.ACTION_DEFS

    async def quiet_skip(actor: str, messages: list[dict]) -> str:
        return json.dumps({"acted": False, "comment": "今天画板很可爱，我先不动笔"}, ensure_ascii=False)

    res_skip = asyncio.run(ai_mod.autonomous_visit_board("aion", store=store, call_actor_fn=quiet_skip))
    assert res_skip["acted"] is False
    assert res_skip["added_count"] == 0
    assert store.get_board_detail(res_skip["board_id"])["item_count"] == 0

    async def draw_turn(actor: str, messages: list[dict]) -> str:
        return json.dumps(
            {
                "acted": True,
                "comment": "偷偷给猫猫加个小铃铛",
                "strokes": [{"points": [[400, 400], [450, 440]], "color": "#c97349"}],
                "notes": [{"text": "记得吃晚饭", "x": 200, "y": 800}],
            },
            ensure_ascii=False,
        )

    res_draw = asyncio.run(ai_mod.autonomous_visit_board("connor", store=store, call_actor_fn=draw_turn))
    assert res_draw["acted"] is True
    assert res_draw["added_count"] == 2
    assert store.get_board_detail(res_draw["board_id"])["item_count"] == 2


def test_notify_doodle_board_visit_drops_system_notices(monkeypatch: pytest.MonkeyPatch):
    import database
    import ws

    async def _run():
        await database.init_db()
        async with database.get_db() as db:
            await db.execute("DELETE FROM messages")
            await db.execute("DELETE FROM conversations")
            await db.execute("DELETE FROM chatroom_messages")
            await db.execute("DELETE FROM chatroom_rooms")
            await db.execute(
                "INSERT INTO conversations (id, title, model, created_at, updated_at) VALUES ('conv_1', '私聊', 'm', 1, 1)"
            )
            await db.execute(
                "INSERT INTO messages (id, conv_id, role, content, created_at, attachments) VALUES ('u1', 'conv_1', 'user', 'hi', 2, '[]')"
            )
            await db.execute(
                "INSERT INTO chatroom_rooms (id, title, type, created_at, updated_at) VALUES ('room_g', '小家群聊', 'group', 1, 5)"
            )
            await db.commit()

        monkeypatch.setattr(ws.manager, "get_aion_last_active", lambda: "private")
        monkeypatch.setattr(ws.manager, "get_connor_last_active", lambda: "chatroom:room_g")

        priv_notice = await ai_mod.notify_doodle_board_visit(
            "aion", board_id="db_1", board_title="今日冰箱门", detail_text="画了 2 笔，贴了 1 个像素磁贴"
        )
        assert priv_notice is not None
        assert priv_notice["role"] == "system"
        assert priv_notice["conv_id"] == "conv_1"
        assert "《今日冰箱门》画了 2 笔" in priv_notice["content"]
        assert any(a["type"] == "system_model_context" for a in priv_notice["attachments"])
        assert any(a["type"] == "doodle_board_visit" for a in priv_notice["attachments"])

        connor_notice = await ai_mod.notify_doodle_board_visit(
            "connor", board_id="db_2", board_title="新木板", detail_text="开了新画布《新木板》，留了 1 张便签"
        )
        assert connor_notice is not None
        assert connor_notice["sender"] == "system"
        assert connor_notice["room_id"] == "room_g"
        assert "去涂鸦板开了新画布《新木板》" in connor_notice["content"]

        # When Aion's last active window is group chat, Aion's notice goes to that chatroom.
        monkeypatch.setattr(ws.manager, "get_aion_last_active", lambda: "chatroom:room_g")
        group_notice = await ai_mod.notify_doodle_board_visit(
            "aion", board_id="db_1", board_title="今日冰箱门", detail_text="留了 1 张便签"
        )
        assert group_notice is not None
        assert group_notice["room_id"] == "room_g"
        assert group_notice["sender"] == "system"

    asyncio.run(_run())


def test_autonomy_run_doodle_board_notifies_only_when_acted(monkeypatch: pytest.MonkeyPatch):
    import autonomy

    notified: list[dict] = []

    async def fake_visit(actor: str):
        if actor == "aion":
            return {
                "acted": True,
                "board_id": "db_a",
                "board_title": "今日冰箱门",
                "action_clause": "画了 3 笔",
                "summary": "Aion画了 3 笔",
            }
        return {
            "acted": False,
            "board_id": "db_a",
            "board_title": "今日冰箱门",
            "summary": "Connor去看了看涂鸦板，这次没动笔",
        }

    async def fake_notify(actor: str, **kwargs):
        notified.append({"actor": actor, **kwargs})
        return {"id": "doodle_mock", "content": kwargs["detail_text"]}

    monkeypatch.setattr(ai_mod, "autonomous_visit_board", fake_visit)
    monkeypatch.setattr(ai_mod, "notify_doodle_board_visit", fake_notify)

    res_aion = asyncio.run(autonomy._run_doodle_board("aion"))
    assert res_aion["chat_notice"] is not None
    assert len(notified) == 1
    assert notified[0]["actor"] == "aion"

    res_connor = asyncio.run(autonomy._run_doodle_board("connor"))
    assert "chat_notice" not in res_connor
    assert len(notified) == 1

