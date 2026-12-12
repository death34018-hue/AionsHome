import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
import re
import time

import pytest

from visitor_lounge.background import (
    BackgroundCoordinator,
    InvalidSummary,
    SUMMARY_BATCH_VISITOR_MESSAGES,
    sanitize_summary,
)
from visitor_lounge.models import GenerationChunk, GenerationRequest, Message
from visitor_lounge.prompts import PromptBuilder
from visitor_lounge.quota import QuotaService
from visitor_lounge.repository import MessageRepository, VisitorRepository
from visitor_lounge.scheduler import GenerationScheduler


NOW = datetime(2026, 8, 6, 12, 0, tzinfo=timezone.utc)
SAFE_HAN_SUMMARY = "访客提到近期安排和后续计划并希望以后继续交流具体进展" * 4


class RecordingSummaryScheduler:
    def __init__(self) -> None:
        self.work_calls = 0

    async def run_low_priority(self, work) -> bool:
        self.work_calls += 1
        await work()
        return True


class LeaseTrackingScheduler:
    def __init__(self) -> None:
        self.active = False
        self.released = asyncio.Event()

    async def run_low_priority(self, work) -> bool:
        self.active = True
        try:
            await work()
            return True
        finally:
            self.active = False
            self.released.set()


class PendingLeaseScheduler:
    def __init__(self) -> None:
        self.waiting = asyncio.Event()
        self.release = asyncio.Event()
        self.cancelled = asyncio.Event()

    async def run_low_priority(self, work) -> bool:
        self.waiting.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        await work()
        return True


class TimeoutAfterGeneratorStarts:
    def __init__(self, started: asyncio.Event) -> None:
        self.started = started
        self.timeouts: list[float] = []

    async def __call__(self, tasks, timeout):
        self.timeouts.append(timeout)
        await self.started.wait()
        return set(), set(tasks)


@dataclass
class SchedulerSettings:
    max_waiting: int = 3
    queue_timeout_seconds: int = 120
    generation_timeout_seconds: int = 30


class ControlledChatAdapter:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def generate(self, request: GenerationRequest):
        del request
        self.started.set()
        await self.release.wait()
        yield GenerationChunk(kind="completed")


def _chat_request(
    quota: QuotaService, visitor_id: str, number: int
) -> GenerationRequest:
    request_id = f"background-chat-request-{number}"
    reservation = quota.reserve(visitor_id, request_id, NOW)
    return GenerationRequest(
        job_id=reservation.job_id,
        request_id=request_id,
        visitor_id=visitor_id,
        message_id=f"background-chat-message-{number}",
        prompt="chat prompt",
    )


@pytest.fixture
def repositories(database):
    database.initialize()
    return VisitorRepository(database), MessageRepository(database)


@pytest.fixture
def visitors(repositories):
    visitor_repository, _ = repositories
    return (
        visitor_repository.create_unclaimed_visitor(),
        visitor_repository.create_unclaimed_visitor(),
    )


@pytest.fixture
def prompt_builder() -> PromptBuilder:
    return PromptBuilder(persona_text="温和接待来访者。", host_display_name="接待人")


@pytest.fixture
def background(database, prompt_builder) -> BackgroundCoordinator:
    return BackgroundCoordinator(database=database, prompt_builder=prompt_builder)


def _add_messages(
    messages: MessageRepository,
    visitor_id: str,
    *,
    visitor_count: int,
    started_at: datetime,
    host_between: bool = False,
):
    visitor_messages = []
    for number in range(visitor_count):
        visitor_messages.append(
            messages.append(
                visitor_id,
                "visitor",
                f"访客消息 {number}",
                created_at=started_at + timedelta(minutes=number),
            )
        )
        if host_between and number < visitor_count - 1:
            messages.append(
                visitor_id,
                "host",
                f"接待回复 {number}",
                created_at=started_at + timedelta(minutes=number, seconds=30),
            )
    return visitor_messages


def test_only_each_visitors_own_idle_timer_can_suspend_them(
    background, repositories, visitors
) -> None:
    visitor_repository, _ = repositories
    visitor_a, visitor_b = visitors
    background.record_activity(visitor_a, NOW - timedelta(minutes=5))
    background.record_activity(visitor_b, NOW - timedelta(minutes=4, seconds=59))

    result = background.tick(NOW)

    assert result.suspended == 1
    assert visitor_repository.visitor(visitor_a).status == "suspended"
    assert visitor_repository.visitor(visitor_b).status == "active"


def test_default_background_scan_checks_idle_lease_within_one_minute(background) -> None:
    assert background._interval_seconds == 60


def test_activity_resumes_suspended_visit_but_never_unlocks_safety_lock(
    background, repositories, visitors
) -> None:
    visitor_repository, _ = repositories
    visitor_a, visitor_b = visitors
    visitor_repository.set_status(visitor_a, "suspended")
    visitor_repository.set_status(visitor_b, "safety_lock")

    background.record_activity(visitor_a, NOW)
    background.record_activity(visitor_b, NOW)

    assert visitor_repository.visitor(visitor_a).status == "active"
    assert visitor_repository.visitor(visitor_b).status == "safety_lock"


def test_summary_freezes_first_ten_visitor_messages_and_keeps_host_context(
    background, repositories, visitors
) -> None:
    _, messages = repositories
    visitor_a, _ = visitors
    visitor_messages = _add_messages(
        messages,
        visitor_a,
        visitor_count=SUMMARY_BATCH_VISITOR_MESSAGES + 1,
        started_at=NOW - timedelta(minutes=40),
        host_between=True,
    )

    jobs = background.enqueue_due_summaries(NOW)

    assert len(jobs) == 1
    job = jobs[0]
    assert job.first_message_id == visitor_messages[0].id
    assert job.last_message_id == visitor_messages[SUMMARY_BATCH_VISITOR_MESSAGES - 1].id
    prompt = background.summary_prompt(job)
    assert f"访客消息 {SUMMARY_BATCH_VISITOR_MESSAGES - 1}" in prompt
    assert f"接待回复 {SUMMARY_BATCH_VISITOR_MESSAGES - 2}" in prompt
    assert f"访客消息 {SUMMARY_BATCH_VISITOR_MESSAGES}" not in prompt

    late = messages.append(visitor_a, "visitor", "生成期间到达", created_at=NOW)
    summary = background.complete_summary(
        job,
        ("访客分享了近期的生活安排，也提到正在处理的一件小事，希望之后继续聊聊进展。"
         "交流整体围绕当下近况、实际计划和仍待展开的话题，接待人给予了简短回应，并保留了下次自然续接的空间。"
         "双方还简要确认了目前没有需要立即处理的事项，之后可以根据新情况继续交流。"),
        usage={"input_tokens": 321, "output_tokens": 88},
        now=NOW + timedelta(minutes=1),
    )

    assert summary.last_message_id == visitor_messages[SUMMARY_BATCH_VISITOR_MESSAGES - 1].id
    assert background.last_summarized_message_id(visitor_a) == visitor_messages[SUMMARY_BATCH_VISITOR_MESSAGES - 1].id
    assert late.id != background.last_summarized_message_id(visitor_a)


def test_summary_requires_ten_visitor_messages_and_that_visitors_own_silence(
    background, repositories, visitors
) -> None:
    _, messages = repositories
    visitor_a, visitor_b = visitors
    _add_messages(
        messages,
        visitor_a,
        visitor_count=SUMMARY_BATCH_VISITOR_MESSAGES,
        started_at=NOW - timedelta(minutes=35),
    )
    _add_messages(
        messages,
        visitor_b,
        visitor_count=20,
        started_at=NOW - timedelta(minutes=19),
    )

    jobs = background.enqueue_due_summaries(NOW)

    assert [job.visitor_id for job in jobs] == [visitor_a]


def test_summary_snapshot_never_reserves_live_chat_quota(
    database, prompt_builder, repositories, visitors
) -> None:
    _, messages = repositories
    visitor_a, _ = visitors
    _add_messages(
        messages,
        visitor_a,
        visitor_count=SUMMARY_BATCH_VISITOR_MESSAGES,
        started_at=NOW - timedelta(minutes=40),
    )
    scheduler = RecordingSummaryScheduler()
    background = BackgroundCoordinator(
        database=database,
        prompt_builder=prompt_builder,
        scheduler=scheduler,
    )

    jobs = background.enqueue_due_summaries(NOW)

    assert len(jobs) == 1
    assert scheduler.work_calls == 0
    with database.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM quota_windows").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM generation_jobs").fetchone()[0] == 0


@pytest.mark.anyio
async def test_tick_dispatches_summary_through_atomic_low_priority_lease(
    database, prompt_builder, repositories, visitors
) -> None:
    _, messages = repositories
    visitor_a, _ = visitors
    _add_messages(
        messages,
        visitor_a,
        visitor_count=SUMMARY_BATCH_VISITOR_MESSAGES,
        started_at=NOW - timedelta(minutes=40),
    )
    scheduler = RecordingSummaryScheduler()

    async def generate(job, prompt):
        assert job.visitor_id == visitor_a
        assert f"访客消息 {SUMMARY_BATCH_VISITOR_MESSAGES - 1}" in prompt
        return (
            "访客分享了近期的生活安排，也提到正在处理的一件小事，希望之后继续聊聊进展。"
            "交流整体围绕当下近况、实际计划和仍待展开的话题，接待人给予了简短回应，并保留了下次自然续接的空间。"
            "双方还简要确认了目前没有需要立即处理的事项，之后可以根据新情况继续交流。",
            {"input_tokens": 300, "output_tokens": 100},
        )

    background = BackgroundCoordinator(
        database=database,
        prompt_builder=prompt_builder,
        scheduler=scheduler,
        summary_generator=generate,
        clock=lambda: NOW,
    )

    tick = background.tick(NOW)
    await background.drain()

    assert len(tick.summary_jobs) == 1
    assert scheduler.work_calls == 1
    assert background.last_summarized_message_id(visitor_a) == (
        tick.summary_jobs[0].last_message_id
    )
    with database.connection() as connection:
        attempt = connection.execute(
            """
            SELECT summary_job_id, visitor_id, status, usage_reported,
                   input_tokens, output_tokens, started_at, finished_at
            FROM summary_generation_attempts
            """
        ).fetchone()
    assert attempt[:6] == (
        tick.summary_jobs[0].id,
        visitor_a,
        "completed",
        1,
        300,
        100,
    )
    assert attempt[6] == attempt[7] == NOW.isoformat()


@pytest.mark.anyio
async def test_stop_cancels_dispatch_waiting_to_acquire_low_priority_lease(
    database, prompt_builder, repositories, visitors
) -> None:
    _, messages = repositories
    visitor_a, _ = visitors
    _add_messages(
        messages,
        visitor_a,
        visitor_count=SUMMARY_BATCH_VISITOR_MESSAGES,
        started_at=NOW - timedelta(minutes=40),
    )
    scheduler = PendingLeaseScheduler()
    generator_started = asyncio.Event()

    async def generate(job, prompt):
        del job, prompt
        generator_started.set()
        return SAFE_HAN_SUMMARY, {}

    background = BackgroundCoordinator(
        database=database,
        prompt_builder=prompt_builder,
        scheduler=scheduler,
        summary_generator=generate,
        clock=lambda: NOW,
        stop_cleanup_timeout_seconds=0,
    )

    background.tick(NOW)
    await asyncio.wait_for(scheduler.waiting.wait(), timeout=5.0)
    await background.stop()
    scheduler.release.set()
    await background.drain()

    assert scheduler.cancelled.is_set()
    assert not generator_started.is_set()
    assert background.last_summarized_message_id(visitor_a) is None


@pytest.mark.anyio
async def test_manual_tick_after_stop_does_not_start_new_generation(
    database, prompt_builder, repositories, visitors
) -> None:
    _, messages = repositories
    visitor_a, _ = visitors
    _add_messages(
        messages,
        visitor_a,
        visitor_count=SUMMARY_BATCH_VISITOR_MESSAGES,
        started_at=NOW - timedelta(minutes=40),
    )
    scheduler = RecordingSummaryScheduler()
    generator_started = asyncio.Event()

    async def generate(job, prompt):
        del job, prompt
        generator_started.set()
        return SAFE_HAN_SUMMARY, {}

    background = BackgroundCoordinator(
        database=database,
        prompt_builder=prompt_builder,
        scheduler=scheduler,
        summary_generator=generate,
        clock=lambda: NOW,
    )

    await background.stop()
    tick = background.tick(NOW)
    await asyncio.sleep(0)
    await background.drain()

    assert len(tick.summary_jobs) == 1
    assert scheduler.work_calls == 0
    assert not generator_started.is_set()


@pytest.mark.anyio
async def test_old_epoch_stubborn_result_is_not_persisted_after_restart(
    database, prompt_builder, repositories, visitors
) -> None:
    _, messages = repositories
    visitor_a, _ = visitors
    _add_messages(
        messages,
        visitor_a,
        visitor_count=SUMMARY_BATCH_VISITOR_MESSAGES,
        started_at=NOW - timedelta(minutes=40),
    )
    scheduler = RecordingSummaryScheduler()
    generator_started = asyncio.Event()
    cancellation_suppressed = asyncio.Event()
    release_generator = asyncio.Event()

    async def stubborn_generator(job, prompt):
        del job, prompt
        generator_started.set()
        while not release_generator.is_set():
            try:
                await release_generator.wait()
            except asyncio.CancelledError:
                cancellation_suppressed.set()
        return SAFE_HAN_SUMMARY, {}

    background = BackgroundCoordinator(
        database=database,
        prompt_builder=prompt_builder,
        scheduler=scheduler,
        summary_generator=stubborn_generator,
        clock=lambda: NOW,
        stop_cleanup_timeout_seconds=0,
    )

    background.tick(NOW)
    await asyncio.wait_for(generator_started.wait(), timeout=5.0)
    try:
        await background.stop()
        await asyncio.wait_for(cancellation_suppressed.wait(), timeout=5.0)
        await background.start()
        release_generator.set()
        await background.drain()

        assert background.last_summarized_message_id(visitor_a) is None
        with database.connection() as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM summaries"
            ).fetchone()[0]
        assert count == 0
    finally:
        release_generator.set()
        await background.stop()
        await background.drain()


@pytest.mark.anyio
async def test_hanging_summary_times_out_but_retains_lease_until_generator_ends(
    database, prompt_builder, repositories, visitors
) -> None:
    _, messages = repositories
    visitor_a, _ = visitors
    _add_messages(
        messages,
        visitor_a,
        visitor_count=SUMMARY_BATCH_VISITOR_MESSAGES,
        started_at=NOW - timedelta(minutes=40),
    )
    scheduler = LeaseTrackingScheduler()
    generator_started = asyncio.Event()
    waiter = TimeoutAfterGeneratorStarts(generator_started)
    cancellation_suppressed = asyncio.Event()
    release_generator = asyncio.Event()

    async def hanging_generator(job, prompt):
        del job, prompt
        generator_started.set()
        while not release_generator.is_set():
            try:
                await release_generator.wait()
            except asyncio.CancelledError:
                cancellation_suppressed.set()
        return (
            "不会保存的超时结果",
            {"input_tokens": 333, "output_tokens": 77},
        )

    background = BackgroundCoordinator(
        database=database,
        prompt_builder=prompt_builder,
        scheduler=scheduler,
        summary_generator=hanging_generator,
        clock=lambda: NOW,
        task_waiter=waiter,
    )

    tick = background.tick(NOW)
    try:
        await asyncio.wait_for(cancellation_suppressed.wait(), timeout=5.0)

        assert waiter.timeouts == [120]
        assert scheduler.active is True
        assert not scheduler.released.is_set()
        assert background.last_summarized_message_id(visitor_a) is None
        with database.connection() as connection:
            status, attempts, retry_at = connection.execute(
                """
                SELECT status, attempt_count, next_retry_at
                FROM summary_jobs WHERE id = ?
                """,
                (tick.summary_jobs[0].id,),
            ).fetchone()
            attempt = connection.execute(
                """
                SELECT status, usage_reported, input_tokens, output_tokens,
                       failure_reason
                FROM summary_generation_attempts
                """
            ).fetchone()
        assert (status, attempts) == ("failed", 1)
        assert retry_at is None
        assert attempt[:4] == ("timed_out", 0, 0, 0)
        assert attempt[4] == "timeout"
    finally:
        release_generator.set()
        await background.drain()
    assert scheduler.active is False
    assert scheduler.released.is_set()
    with database.connection() as connection:
        attempt = connection.execute(
            """
            SELECT status, usage_reported, input_tokens, output_tokens
            FROM summary_generation_attempts
            """
        ).fetchone()
        summary_count = connection.execute("SELECT COUNT(*) FROM summaries").fetchone()[0]
    assert attempt == ("timed_out", 1, 333, 77)
    assert summary_count == 0
    assert background.last_summarized_message_id(visitor_a) is None


@pytest.mark.anyio
async def test_stop_marks_attempt_interrupted_before_late_result_adds_usage(
    database, prompt_builder, repositories, visitors
) -> None:
    _, messages = repositories
    visitor_a, _ = visitors
    _add_messages(
        messages,
        visitor_a,
        visitor_count=SUMMARY_BATCH_VISITOR_MESSAGES,
        started_at=NOW - timedelta(minutes=40),
    )
    scheduler = RecordingSummaryScheduler()
    generator_started = asyncio.Event()
    cancellation_suppressed = asyncio.Event()
    release_generator = asyncio.Event()

    async def cancellation_resistant_generator(job, prompt):
        del job, prompt
        generator_started.set()
        while not release_generator.is_set():
            try:
                await release_generator.wait()
            except asyncio.CancelledError:
                cancellation_suppressed.set()
        return SAFE_HAN_SUMMARY, {"input_tokens": 222, "output_tokens": 66}

    background = BackgroundCoordinator(
        database=database,
        prompt_builder=prompt_builder,
        scheduler=scheduler,
        summary_generator=cancellation_resistant_generator,
        clock=lambda: NOW,
        stop_cleanup_timeout_seconds=0,
    )

    background.tick(NOW)
    await asyncio.wait_for(generator_started.wait(), timeout=5.0)
    try:
        await background.stop()
        await asyncio.wait_for(cancellation_suppressed.wait(), timeout=5.0)
        with database.connection() as connection:
            before_release = connection.execute(
                """
                SELECT status, usage_reported, input_tokens, output_tokens
                FROM summary_generation_attempts
                """
            ).fetchone()
        assert before_release == ("interrupted", 0, 0, 0)

        release_generator.set()
        await background.drain()

        with database.connection() as connection:
            after_release = connection.execute(
                """
                SELECT status, usage_reported, input_tokens, output_tokens
                FROM summary_generation_attempts
                """
            ).fetchone()
            summary_count = connection.execute(
                "SELECT COUNT(*) FROM summaries"
            ).fetchone()[0]
        assert after_release == ("interrupted", 1, 222, 66)
        assert summary_count == 0
        assert background.last_summarized_message_id(visitor_a) is None
    finally:
        release_generator.set()
        await background.stop()
        await background.drain()


@pytest.mark.anyio
async def test_late_generator_exception_keeps_timeout_usage_unknown(
    database, prompt_builder, repositories, visitors, caplog
) -> None:
    _, messages = repositories
    visitor_a, _ = visitors
    _add_messages(
        messages,
        visitor_a,
        visitor_count=SUMMARY_BATCH_VISITOR_MESSAGES,
        started_at=NOW - timedelta(minutes=40),
    )
    scheduler = RecordingSummaryScheduler()
    generator_started = asyncio.Event()
    waiter = TimeoutAfterGeneratorStarts(generator_started)
    cancellation_suppressed = asyncio.Event()
    release_generator = asyncio.Event()

    async def late_failure(job, prompt):
        del job, prompt
        generator_started.set()
        while not release_generator.is_set():
            try:
                await release_generator.wait()
            except asyncio.CancelledError:
                cancellation_suppressed.set()
        raise RuntimeError("private generated content must not be logged")

    background = BackgroundCoordinator(
        database=database,
        prompt_builder=prompt_builder,
        scheduler=scheduler,
        summary_generator=late_failure,
        clock=lambda: NOW,
        task_waiter=waiter,
    )

    background.tick(NOW)
    try:
        await asyncio.wait_for(cancellation_suppressed.wait(), timeout=5.0)
    finally:
        release_generator.set()
        await background.drain()

    with database.connection() as connection:
        attempt = connection.execute(
            """
            SELECT status, usage_reported, input_tokens, output_tokens
            FROM summary_generation_attempts
            """
        ).fetchone()
    assert attempt == ("timed_out", 0, 0, 0)
    assert "private generated content" not in caplog.text


@pytest.mark.anyio
async def test_stop_is_bounded_but_stubborn_summary_keeps_chat_queued(
    database, prompt_builder, repositories, visitors
) -> None:
    _, messages = repositories
    visitor_a, visitor_b = visitors
    _add_messages(
        messages,
        visitor_a,
        visitor_count=SUMMARY_BATCH_VISITOR_MESSAGES,
        started_at=NOW - timedelta(minutes=40),
    )
    quota = QuotaService(database)
    adapter = ControlledChatAdapter()
    scheduler = GenerationScheduler(
        database=database,
        quota=quota,
        adapter=adapter,
        settings=SchedulerSettings(),
    )
    await scheduler.start()
    generator_started = asyncio.Event()
    waiter = TimeoutAfterGeneratorStarts(generator_started)
    cancellation_suppressed = asyncio.Event()
    release_generator = asyncio.Event()

    async def cancellation_resistant_generator(job, prompt):
        del job, prompt
        generator_started.set()
        while not release_generator.is_set():
            try:
                await release_generator.wait()
            except asyncio.CancelledError:
                cancellation_suppressed.set()
        return ("不会保存的结果", {})

    background = BackgroundCoordinator(
        database=database,
        prompt_builder=prompt_builder,
        scheduler=scheduler,
        summary_generator=cancellation_resistant_generator,
        clock=lambda: NOW,
        task_waiter=waiter,
        stop_cleanup_timeout_seconds=0,
    )

    background.tick(NOW)
    try:
        await asyncio.wait_for(cancellation_suppressed.wait(), timeout=5.0)
        stop_task = asyncio.create_task(background.stop())
        await stop_task

        assert waiter.timeouts == [120, 0]
        chat = await scheduler.submit(_chat_request(quota, visitor_b, 1))
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(adapter.started.wait(), timeout=0.05)

        release_generator.set()
        await background.drain()
        await asyncio.wait_for(adapter.started.wait(), timeout=1)
        adapter.release.set()
        assert (await asyncio.wait_for(chat.final(), timeout=1)).state == "completed"
    finally:
        release_generator.set()
        adapter.release.set()
        await background.drain()
        await scheduler.shutdown()


@pytest.mark.anyio
async def test_start_recovers_abandoned_running_summary_with_retry_backoff(
    database, prompt_builder, repositories, visitors
) -> None:
    _, messages = repositories
    visitor_a, _ = visitors
    original = _add_messages(
        messages,
        visitor_a,
        visitor_count=SUMMARY_BATCH_VISITOR_MESSAGES,
        started_at=NOW - timedelta(minutes=40),
    )
    first_process = BackgroundCoordinator(
        database=database,
        prompt_builder=prompt_builder,
        clock=lambda: NOW,
    )
    job = first_process.enqueue_due_summaries(NOW)[0]
    attempt_id = first_process.repository.start_summary_attempt(
        job.id, job.visitor_id, NOW - timedelta(minutes=5)
    )

    restarted = BackgroundCoordinator(
        database=database,
        prompt_builder=prompt_builder,
        clock=lambda: NOW,
    )
    await restarted.start()

    with database.connection() as connection:
        status, attempts, retry_at = connection.execute(
            """
            SELECT status, attempt_count, next_retry_at
            FROM summary_jobs WHERE id = ?
            """,
            (job.id,),
        ).fetchone()
    assert (status, attempts) == ("failed", 1)
    assert retry_at is None
    with database.connection() as connection:
        attempt_status, finished_at, failure_reason = connection.execute(
            """
            SELECT status, finished_at, failure_reason
            FROM summary_generation_attempts WHERE id = ?
            """,
            (attempt_id,),
        ).fetchone()
    assert attempt_status == "interrupted"
    assert finished_at == NOW.isoformat()
    assert failure_reason == "coordinator_restart"
    assert restarted.last_summarized_message_id(visitor_a) is None
    assert restarted.enqueue_due_summaries(NOW + timedelta(minutes=1)) == []
    await restarted.stop()


@pytest.mark.anyio
async def test_start_recovers_one_backfilled_legacy_running_attempt(
    database, prompt_builder, repositories, visitors
) -> None:
    _, messages = repositories
    visitor_a, _ = visitors
    original = _add_messages(
        messages,
        visitor_a,
        visitor_count=SUMMARY_BATCH_VISITOR_MESSAGES,
        started_at=NOW - timedelta(minutes=40),
    )
    with database.transaction(immediate=True) as connection:
        connection.execute(
            """
            INSERT INTO summary_jobs
                (id, visitor_id, first_message_id, last_message_id, status,
                 input_tokens, output_tokens, created_at, started_at)
            VALUES ('legacy-running-job', ?, ?, ?, 'running', 55, 12, ?, ?)
            """,
            (
                visitor_a,
                original[0].id,
                original[-1].id,
                (NOW - timedelta(minutes=6)).isoformat(),
                (NOW - timedelta(minutes=5)).isoformat(),
            ),
        )
    database.initialize()
    restarted = BackgroundCoordinator(
        database=database,
        prompt_builder=prompt_builder,
        clock=lambda: NOW,
    )

    await restarted.start()
    try:
        with database.connection() as connection:
            attempts = connection.execute(
                """
                SELECT id, status, failure_reason, usage_reported,
                       input_tokens, output_tokens
                FROM summary_generation_attempts
                WHERE summary_job_id = 'legacy-running-job'
                """
            ).fetchall()
            job_state = connection.execute(
                """
                SELECT status, attempt_count FROM summary_jobs
                WHERE id = 'legacy-running-job'
                """
            ).fetchone()
        assert attempts == [
            (
                "legacy-summary-attempt:legacy-running-job",
                "interrupted",
                "coordinator_restart",
                1,
                55,
                12,
            )
        ]
        assert job_state == ("failed", 1)
        assert restarted.last_summarized_message_id(visitor_a) is None
    finally:
        await restarted.stop()


@pytest.mark.anyio
async def test_each_real_summary_retry_creates_a_separate_attempt(
    database, prompt_builder, repositories, visitors
) -> None:
    _, messages = repositories
    visitor_a, _ = visitors
    _add_messages(
        messages,
        visitor_a,
        visitor_count=SUMMARY_BATCH_VISITOR_MESSAGES,
        started_at=NOW - timedelta(minutes=40),
    )
    scheduler = RecordingSummaryScheduler()
    current = [NOW]
    calls = 0

    async def generate(job, prompt):
        nonlocal calls
        del job, prompt
        calls += 1
        if calls == 1:
            raise RuntimeError("temporary summary failure")
        return SAFE_HAN_SUMMARY, {"input_tokens": 320, "output_tokens": 90}

    background = BackgroundCoordinator(
        database=database,
        prompt_builder=prompt_builder,
        scheduler=scheduler,
        summary_generator=generate,
        clock=lambda: current[0],
    )

    job = background.tick(current[0]).summary_jobs[0]
    await background.drain()
    assert background.enqueue_due_summaries(current[0] + timedelta(minutes=1)) == []
    current[0] += timedelta(minutes=1)
    with database.transaction(immediate=True) as connection:
        connection.execute(
            "UPDATE summary_jobs SET next_retry_at = ? WHERE id = ?",
            (current[0].isoformat(), job.id),
        )
    retry = background.tick(current[0]).summary_jobs[0]
    await background.drain()

    assert retry.id == job.id
    with database.connection() as connection:
        attempts = connection.execute(
            """
            SELECT status, usage_reported, input_tokens, output_tokens,
                   failure_reason
            FROM summary_generation_attempts
            ORDER BY started_at, rowid
            """
        ).fetchall()
    assert attempts == [
        ("failed", 0, 0, 0, "RuntimeError"),
        ("completed", 1, 320, 90, None),
    ]


@pytest.mark.anyio
async def test_invalid_generated_summary_fails_attempt_after_model_usage_is_recorded(
    database, prompt_builder, repositories, visitors
) -> None:
    _, messages = repositories
    visitor_a, _ = visitors
    _add_messages(
        messages,
        visitor_a,
        visitor_count=SUMMARY_BATCH_VISITOR_MESSAGES,
        started_at=NOW - timedelta(minutes=40),
    )

    async def generate_invalid(job, prompt):
        del job, prompt
        return "   ", {"input_tokens": 123, "output_tokens": 4}

    background = BackgroundCoordinator(
        database=database,
        prompt_builder=prompt_builder,
        scheduler=RecordingSummaryScheduler(),
        summary_generator=generate_invalid,
        clock=lambda: NOW,
    )

    job = background.tick(NOW).summary_jobs[0]
    await background.drain()

    with database.connection() as connection:
        attempt = connection.execute(
            """
            SELECT status, failure_reason, usage_reported,
                   input_tokens, output_tokens
            FROM summary_generation_attempts
            """
        ).fetchone()
        job_state = connection.execute(
            "SELECT status, attempt_count FROM summary_jobs WHERE id = ?",
            (job.id,),
        ).fetchone()
        summary_count = connection.execute(
            "SELECT COUNT(*) FROM summaries"
        ).fetchone()[0]
    assert attempt == ("failed", "empty_summary", 1, 123, 4)
    assert job_state == ("failed", 1)
    assert summary_count == 0
    assert background.last_summarized_message_id(visitor_a) is None


def test_complete_summary_persists_trimmed_text_and_emits_one_local_notification(
    background, database, repositories, visitors
) -> None:
    _, messages = repositories
    visitor_a, _ = visitors
    _add_messages(
        messages,
        visitor_a,
        visitor_count=SUMMARY_BATCH_VISITOR_MESSAGES,
        started_at=NOW - timedelta(minutes=40),
    )
    job = background.enqueue_due_summaries(NOW)[0]

    summary = background.complete_summary(
        job, f"  {SAFE_HAN_SUMMARY}  ", usage={}, now=NOW
    )

    assert summary.text == SAFE_HAN_SUMMARY
    assert background.last_summarized_message_id(visitor_a) == job.last_message_id
    with database.connection() as conn:
        notifications = conn.execute(
            "SELECT kind, visitor_id FROM notification_events"
        ).fetchall()
    assert notifications == [("summary_ready", visitor_a)]


@pytest.mark.parametrize(
    ("raw_text", "expected"),
    [
        ("  太短也能记住  ", "太短也能记住"),
        ("  Plain English summary text.  ", "Plain English summary text."),
        ("  重点，保留标点！？  ", "重点，保留标点！？"),
        ("字" * 600, "字" * 600),
    ],
)
def test_sanitize_summary_strips_and_accepts_non_empty_text(
    raw_text: str, expected: str
) -> None:
    assert sanitize_summary(raw_text) == expected


@pytest.mark.parametrize("blank_text", ["", "   \n\t  "])
def test_sanitize_summary_rejects_blank_text(blank_text: str) -> None:
    with pytest.raises(InvalidSummary, match="empty_summary"):
        sanitize_summary(blank_text)


@pytest.mark.parametrize("invalid_type", [None, 123])
def test_sanitize_summary_rejects_non_text(invalid_type: object) -> None:
    with pytest.raises(TypeError):
        sanitize_summary(invalid_type)  # type: ignore[arg-type]


def test_complete_summary_rejects_empty_summary_without_advancing_cursor(
    background, database, repositories, visitors
) -> None:
    _, messages = repositories
    visitor_a, _ = visitors
    _add_messages(
        messages,
        visitor_a,
        visitor_count=SUMMARY_BATCH_VISITOR_MESSAGES,
        started_at=NOW - timedelta(minutes=40),
    )
    job = background.enqueue_due_summaries(NOW)[0]

    with pytest.raises(InvalidSummary, match="empty_summary"):
        background.complete_summary(job, "   ", usage={}, now=NOW)

    assert background.last_summarized_message_id(visitor_a) is None
    with database.connection() as connection:
        row = connection.execute(
            "SELECT status, attempt_count, next_retry_at FROM summary_jobs WHERE id = ?",
            (job.id,),
        ).fetchone()
    assert row == ("failed", 1, None)


def test_failure_keeps_cursor_and_snapshot_with_persisted_bounded_backoff(
    background, repositories, visitors
) -> None:
    _, messages = repositories
    visitor_a, _ = visitors
    original = _add_messages(
        messages,
        visitor_a,
        visitor_count=SUMMARY_BATCH_VISITOR_MESSAGES,
        started_at=NOW - timedelta(minutes=40),
    )
    job = background.enqueue_due_summaries(NOW)[0]

    retry_at = background.repository.fail_summary(job, NOW, maximum_attempts=5)

    assert background.last_summarized_message_id(visitor_a) is None
    assert retry_at == NOW + timedelta(minutes=1)
    assert background.enqueue_due_summaries(retry_at - timedelta(seconds=1)) == []
    retry = background.enqueue_due_summaries(retry_at)[0]
    assert retry.id == job.id
    assert retry.first_message_id == original[0].id
    assert retry.last_message_id == original[SUMMARY_BATCH_VISITOR_MESSAGES - 1].id

    current = retry_at
    for _ in range(3):
        next_retry = background.repository.fail_summary(
            job, current, maximum_attempts=5
        )
        assert next_retry is not None
        assert timedelta(0) < next_retry - current <= timedelta(hours=1)
        current = next_retry
    assert (
        background.repository.fail_summary(job, current, maximum_attempts=5)
        is None
    )
    assert background.enqueue_due_summaries(current + timedelta(days=1)) == []


@pytest.mark.anyio
async def test_start_ticks_immediately_and_stop_is_idempotent(
    database, prompt_builder, repositories, visitors
) -> None:
    visitor_repository, _ = repositories
    visitor_a, _ = visitors
    background = BackgroundCoordinator(
        database=database,
        prompt_builder=prompt_builder,
        clock=lambda: NOW,
        interval_seconds=30,
    )
    background.record_activity(visitor_a, NOW - timedelta(minutes=11))

    await background.start()
    await background.start()
    await asyncio.sleep(0)

    assert visitor_repository.visitor(visitor_a).status == "suspended"
    await background.stop()
    await background.stop()
    assert background.running is False


@pytest.mark.anyio
async def test_periodic_run_logs_one_tick_failure_and_continues_scanning(
    database, prompt_builder, repositories, caplog
) -> None:
    del repositories
    background = BackgroundCoordinator(
        database=database,
        prompt_builder=prompt_builder,
        clock=lambda: NOW,
        interval_seconds=0.001,
    )
    original_suspend = background.suspend_idle_visits
    second_scan = asyncio.Event()
    calls = 0

    def flaky_suspend(now):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("private visitor text must not be logged")
        second_scan.set()
        return original_suspend(now)

    background.suspend_idle_visits = flaky_suspend
    with caplog.at_level(logging.ERROR, logger="visitor_lounge.background"):
        await background.start()
        try:
            await asyncio.wait_for(second_scan.wait(), timeout=1)
        finally:
            await background.stop()

    assert calls >= 2
    assert "visitor lounge background tick failed" in caplog.text
    assert "RuntimeError" in caplog.text
    assert "private visitor text" not in caplog.text


@pytest.mark.anyio
async def test_idle_visit_suspension_triggers_report_only_for_real_host_replies(
    database, prompt_builder, repositories, visitors
) -> None:
    _visitor_repo, messages = repositories
    visitor_a, visitor_b = visitors
    started = NOW - timedelta(minutes=10)
    reported: list[dict[str, object]] = []

    async def on_idle(item: dict[str, object]) -> None:
        reported.append(item)

    coordinator = BackgroundCoordinator(
        database=database,
        prompt_builder=prompt_builder,
        clock=lambda: NOW,
        on_idle_visit_ended=on_idle,
    )
    coordinator.repository.record_login(visitor_a, started, returning_greeting="欢迎回来。")
    coordinator.repository.record_login(visitor_b, started, returning_greeting="欢迎回来。")
    messages.append(visitor_a, "visitor", "找 Aion", created_at=started + timedelta(seconds=10), host_id="aion")
    messages.append(visitor_a, "host", "Aion 在这", created_at=started + timedelta(seconds=20), host_id="aion")
    messages.append(visitor_a, "visitor", "找 Connor", created_at=started + timedelta(seconds=30), host_id="connor")
    messages.append(visitor_a, "host", "Connor 也来了", created_at=started + timedelta(seconds=40), host_id="connor")
    coordinator.repository.record_activity(visitor_a, started + timedelta(seconds=40))
    coordinator.repository.record_activity(visitor_b, started)

    tick = coordinator.tick(NOW)
    await asyncio.sleep(0)

    assert tick.suspended == 2
    assert len(reported) == 1
    assert reported[0]["visitor_id"] == visitor_a
    assert reported[0]["participating_hosts"] == ["aion", "connor"]
    assert reported[0]["turn_counts"] == {"aion": 1, "connor": 1}

    second_tick = coordinator.tick(NOW + timedelta(minutes=1))
    await asyncio.sleep(0)
    assert second_tick.suspended == 0
    assert len(reported) == 1
