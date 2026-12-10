import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

@dataclass(slots=True)
class ServiceResponse:
    status: int
    body: dict[str, Any]

@dataclass(slots=True)
class StoredResponse:
    fingerprint: str
    response: ServiceResponse

@dataclass(slots=True)
class ParkedEvent:
    fingerprint: str
    event: dict[str, Any]
    future: asyncio.Future

@dataclass(slots=True)
class HoldRecord:
    account_id: str
    amount: int
    receiver_id: str | None
    open: bool = True

@dataclass(slots=True)
class SessionState:
    session_id: str
    config: dict[str, Any]
    balances: dict[str, int]
    customer_by_account: dict[str, str]
    next_seq: int = 1
    parked: dict[int, ParkedEvent] = field(default_factory=dict)
    results: dict[int, StoredResponse] = field(default_factory=dict)
    given_up: list[tuple[int, int]] = field(default_factory=list)
    history: list[dict[str, Any]] = field(default_factory=list)
    events_by_seq: dict[int, dict[str, Any]] = field(default_factory=dict)
    frozen: set[str] = field(default_factory=set)
    confirmed_fraud: set[str] = field(default_factory=set)
    holds: dict[int, HoldRecord] = field(default_factory=dict)
    capacity_used: dict[str, int] = field(default_factory=dict)
    requested_ruleset: dict[str, Any] | None = None
    live_ruleset: dict[str, Any] | None = None
    compiled_rules: list[dict[str, Any]] = field(default_factory=list)
    compile_task: asyncio.Task | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    gap_task: asyncio.Task | None = None
    gap_expected: int | None = None
    last_activity: float = 0.0

    @classmethod
    def from_start(cls, event: dict[str, Any]) -> "SessionState":
        config = event["config"]
        balances = {item["account_id"]: item["balance"] for item in config["accounts"]}
        customers = {item["account_id"]: item["customer_id"] for item in config["accounts"]}
        return cls(
            session_id=event["session_id"],
            config=config,
            balances=balances,
            customer_by_account=customers,
            last_activity=time.monotonic(),
        )

    def touch(self) -> None:
        self.last_activity = time.monotonic()

async def submit_ordered(
    session: SessionState,
    event: dict[str, Any],
    fingerprint: str,
    processor: Callable[[SessionState, dict[str, Any]], Awaitable[dict[str, Any]]],
) -> ServiceResponse:
    seq = event["seq"]
    loop = asyncio.get_running_loop()
    async with session.lock:
        session.touch()
        stored = session.results.get(seq)
        if stored is not None:
            if stored.fingerprint != fingerprint:
                return ServiceResponse(409, {"error": "PAYLOAD_MISMATCH"})
            return stored.response
        if seq < session.next_seq or any(start <= seq < end for start, end in session.given_up):
            return ServiceResponse(409, {"error": "STALE_SEQ"})
        parked = session.parked.get(seq)
        if parked is not None:
            if parked.fingerprint != fingerprint:
                return ServiceResponse(409, {"error": "PAYLOAD_MISMATCH"})
            future = parked.future
        else:
            future = loop.create_future()
            session.parked[seq] = ParkedEvent(fingerprint, event, future)
            if seq == session.next_seq:
                await drain_ready_locked(session, processor)
            else:
                refresh_gap_locked(session, processor)
    return await asyncio.shield(future)

async def drain_ready_locked(
    session: SessionState,
    processor: Callable[[SessionState, dict[str, Any]], Awaitable[dict[str, Any]]],
) -> None:
    while session.next_seq in session.parked:
        seq = session.next_seq
        item = session.parked.pop(seq)
        try:
            body = await processor(session, item.event)
            response = ServiceResponse(200, body)
        except Exception:
            response = ServiceResponse(500, {"error": "INTERNAL_ERROR"})
        session.results[seq] = StoredResponse(item.fingerprint, response)
        session.next_seq = seq + 1
        if not item.future.done():
            item.future.set_result(response)
    refresh_gap_locked(session, processor)

def refresh_gap_locked(
    session: SessionState,
    processor: Callable[[SessionState, dict[str, Any]], Awaitable[dict[str, Any]]],
) -> None:
    target = session.next_seq if session.parked and min(session.parked) > session.next_seq else None
    if target is None:
        if session.gap_task is not None:
            session.gap_task.cancel()
            session.gap_task = None
            session.gap_expected = None
        return
    if session.gap_task is not None and session.gap_expected == target:
        return
    if session.gap_task is not None:
        session.gap_task.cancel()
    session.gap_expected = target
    delay = session.config["gap_timeout_ms"] / 1000
    session.gap_task = asyncio.create_task(expire_gap(session, target, delay, processor))

async def expire_gap(
    session: SessionState,
    expected: int,
    delay: float,
    processor: Callable[[SessionState, dict[str, Any]], Awaitable[dict[str, Any]]],
) -> None:
    try:
        await asyncio.sleep(delay)
        async with session.lock:
            if session.gap_expected != expected:
                return
            if not session.parked or min(session.parked) <= session.next_seq:
                return
            first_parked = min(session.parked)
            session.given_up.append((session.next_seq, first_parked))
            session.next_seq = first_parked
            session.gap_task = None
            session.gap_expected = None
            await drain_ready_locked(session, processor)
    except asyncio.CancelledError:
        return
