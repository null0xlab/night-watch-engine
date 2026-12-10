import asyncio
import os
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from compiler.compiler import RuleCompiler
from engine import MONEY_IN, MONEY_OUT, process_event
from session import SessionState, ServiceResponse, submit_ordered
from validation import RequestProblem, canonical_payload, parse_body


IDLE_SECONDS = 6 * 60 * 60
sessions: dict[str, SessionState] = {}
sessions_lock = asyncio.Lock()
provider_client: httpx.AsyncClient | None = None
rule_compiler: RuleCompiler | None = None


@asynccontextmanager
async def lifespan(application: FastAPI):
    global provider_client, rule_compiler
    provider_client = httpx.AsyncClient(timeout=httpx.Timeout(4.2, connect=1.0))
    rule_compiler = RuleCompiler(provider_client)
    yield
    await provider_client.aclose()
    provider_client = None
    rule_compiler = None


app = FastAPI(lifespan=lifespan)


@app.exception_handler(Exception)
async def unexpected_error(request: Request, exception: Exception):
    return JSONResponse(status_code=500, content={"error": "INTERNAL_ERROR"})


def error_response(code: str, status: int = 400) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": code})


async def evict_idle_sessions(now: float) -> None:
    expired = [session_id for session_id, state in sessions.items() if now - state.last_activity > IDLE_SECONDS]
    for session_id in expired:
        state = sessions.pop(session_id)
        if state.gap_task is not None:
            state.gap_task.cancel()
        if state.compile_task is not None:
            state.compile_task.cancel()
        for item in state.parked.values():
            if not item.future.done():
                item.future.set_result(ServiceResponse(409, {"error": "STALE_SEQ"}))


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/version")
async def version() -> dict[str, str]:
    commit = os.getenv("RENDER_GIT_COMMIT") or os.getenv("GIT_COMMIT") or "unknown"
    return {"commit": commit}


@app.post("/decide")
async def decide(request: Request):
    try:
        event = parse_body(await request.body())
    except RequestProblem as problem:
        return error_response(problem.code, problem.status)
    session_id = event["session_id"]
    event_type = event["type"]
    async with sessions_lock:
        await evict_idle_sessions(time.monotonic())
        state = sessions.get(session_id)
        if state is None:
            if event_type != "SESSION_START":
                return error_response("UNKNOWN_SESSION")
            state = SessionState.from_start(event)
            sessions[session_id] = state
    if event_type in MONEY_IN | MONEY_OUT:
        if event["account_id"] not in state.balances:
            return error_response("UNKNOWN_ACCOUNT")
        if event_type == "TRANSFER" and event["rail"] == "INTERNAL":
            if event["counterparty"]["account_id"] not in state.balances:
                return error_response("UNKNOWN_ACCOUNT")
    fingerprint = canonical_payload(event)
    if rule_compiler is None:
        return JSONResponse(status_code=503, content={"error": "SERVICE_STARTING"})

    async def processor(current_session, current_event):
        return await process_event(current_session, current_event, rule_compiler)

    response = await submit_ordered(state, event, fingerprint, processor)
    return JSONResponse(status_code=response.status, content=response.body)
