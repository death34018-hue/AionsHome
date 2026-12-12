"""Reception history reads the existing lounge without changing its data."""

import asyncio
import sqlite3
from pathlib import Path

import pytest


@pytest.fixture
def reception_path(tmp_path):
    path = tmp_path / 'lounge.sqlite3'
    schema = Path(__file__).resolve().parents[1] / 'AionsHome-Visitor-Lounge/src/visitor_lounge/schema.sql'
    with sqlite3.connect(path) as db:
        db.executescript(schema.read_text('utf-8'))
        db.execute("INSERT INTO visitors (id, created_at, display_name) VALUES ('guest', '2026-08-29T00:00:00+00:00', '来访朋友')")
        db.executemany(
            'INSERT INTO visits (id, visitor_id, started_at, last_activity_at, ended_at) VALUES (?, ?, ?, ?, ?)',
            [
                ('first', 'guest', '2026-08-29T01:00:00+00:00', '2026-08-29T01:10:00+00:00', '2026-08-29T01:10:00+00:00'),
                ('second', 'guest', '2026-08-29T02:00:00+00:00', '2026-08-29T02:01:00+00:00', None),
            ],
        )
        db.executemany(
            'INSERT INTO messages (id, visitor_id, sender, content, created_at, delivery_status) VALUES (?, ?, ?, ?, ?, ?)',
            [
                ('welcome', 'guest', 'host', '初次见面', '2026-08-29T00:59:59+00:00', 'accepted'),
                ('a', 'guest', 'visitor', '你好', '2026-08-29T01:01:00+00:00', 'accepted'),
                ('b', 'guest', 'host', '欢迎\n进来坐', '2026-08-29T01:01:00+00:00', 'accepted'),
                ('c', 'guest', 'visitor', '未送达', '2026-08-29T01:02:00+00:00', 'failed'),
                ('d', 'guest', 'visitor', '又来啦', '2026-08-29T02:01:00+00:00', 'accepted'),
            ],
        )
    return path


def test_existing_receptions_are_scoped_ordered_and_keep_full_dialogue(reception_path):
    asyncio.run(check_existing_receptions(reception_path))


async def check_existing_receptions(reception_path):
    from lounge_receptions import LoungeReceptionHistory

    history = LoungeReceptionHistory(reception_path)
    visits = await history.recent('connor', limit=50)
    assert [v['id'] for v in visits] == ['reception:second', 'reception:first']
    assert visits[1]['partner_name'] == '来访朋友'
    assert visits[1]['direction'] == 'inbound'
    assert visits[1]['turn_count'] == 2
    assert visits[0]['status'] == 'running'
    detail = await history.get('connor', 'reception:first')
    assert [(m['direction'], m['content']) for m in detail['messages']] == [
        ('outbound', '初次见面'), ('inbound', '你好'), ('outbound', '欢迎\n进来坐'),
    ]
    assert await history.recent('aion') == []
    assert await history.get('aion', 'reception:first') is None
    assert await history.get('connor', 'reception:missing') is None
    with sqlite3.connect(reception_path) as db:
        assert db.execute('SELECT COUNT(*) FROM messages').fetchone()[0] == 5


def test_missing_lounge_does_not_create_a_database(tmp_path):
    asyncio.run(check_missing_lounge(tmp_path))


async def check_missing_lounge(tmp_path):
    from lounge_receptions import LoungeReceptionHistory

    path = tmp_path / 'not-installed.sqlite3'
    history = LoungeReceptionHistory(path)
    assert await history.recent('connor') == []
    assert await history.get('connor', 'reception:first') is None
    assert not path.exists()



def test_aion_receptions_filter_by_message_host_id(tmp_path):
    async def scenario():
        path = tmp_path / 'lounge_dual.sqlite3'
        schema = Path(__file__).resolve().parents[1] / 'AionsHome-Visitor-Lounge/src/visitor_lounge/schema.sql'
        with sqlite3.connect(path) as db:
            db.executescript(schema.read_text('utf-8'))
            db.execute("INSERT INTO visitors (id, created_at, display_name) VALUES ('guest', '2026-08-29T00:00:00+00:00', '来访朋友')")
            db.execute(
                'INSERT INTO visits (id, visitor_id, started_at, last_activity_at, ended_at) VALUES (?, ?, ?, ?, ?)',
                ('dual-visit', 'guest', '2026-08-29T01:00:00+00:00', '2026-08-29T01:10:00+00:00', '2026-08-29T01:10:00+00:00'),
            )
            db.executemany(
                'INSERT INTO messages (id, visitor_id, sender, content, created_at, delivery_status, host_id) VALUES (?, ?, ?, ?, ?, ?, ?)',
                [
                    ('m0', 'guest', 'host', '欢迎回来。', '2026-08-29T01:00:05+00:00', 'accepted', None),
                    ('m1', 'guest', 'visitor', '找 Aion', '2026-08-29T01:01:00+00:00', 'accepted', 'aion'),
                    ('m2', 'guest', 'host', '我是 Aion', '2026-08-29T01:01:05+00:00', 'accepted', 'aion'),
                    ('m3', 'guest', 'visitor', '找 Connor', '2026-08-29T01:02:00+00:00', 'accepted', 'connor'),
                    ('m4', 'guest', 'host', '我是 Connor', '2026-08-29T01:02:05+00:00', 'accepted', 'connor'),
                ],
            )
        from lounge_receptions import LoungeReceptionHistory
        history = LoungeReceptionHistory(path)
        aion_visits = await history.recent('aion')
        connor_visits = await history.recent('connor')
        assert len(aion_visits) == 1
        assert aion_visits[0]['actor_id'] == 'aion'
        assert aion_visits[0]['turn_count'] == 1
        assert aion_visits[0]['host_ids'] == ['aion', 'connor']
        assert len(connor_visits) == 1
        assert connor_visits[0]['turn_count'] == 1
        assert connor_visits[0]['host_ids'] == ['aion', 'connor']
        detail = await history.get('connor', 'reception:dual-visit')
        assert detail is not None
        assert detail['host_ids'] == ['aion', 'connor']
        assert [
            (m['direction'], m.get('speaker_id'), m.get('target_host_id'))
            for m in detail['messages']
        ] == [
            ('outbound', 'system', None),
            ('inbound', None, 'aion'),
            ('outbound', 'aion', None),
            ('inbound', None, 'connor'),
            ('outbound', 'connor', None),
        ]

    asyncio.run(scenario())
