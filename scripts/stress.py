import argparse
import asyncio
import math
import random
import statistics
import time
import secrets
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

def make_start(session_id, live_compiler):
    rule_list = []
    if live_compiler:
        rule_list = [{
            "id": "STRESS-COMPILE",
            "priority": 10,
            "enabled": True,
            "text": "If the amount is more than 999999 Taka, decline it as card testing, and keep checking the rest.",
        }]
    return {
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T20:00:00+06:00",
        "received_at": "2026-12-10T20:00:01+06:00",
        "config": {
            "night_start": "2026-12-10T20:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 20,
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000}],
            "rules": {"version": "stress", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": rule_list},
        },
    }

def make_transfer(session_id, seq):
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "TRANSFER",
        "ts": f"2026-12-10T20:{seq:02d}:00+06:00",
        "received_at": f"2026-12-10T20:{seq:02d}:01+06:00",
        "customer": {
            "id": "C-1", "segment": "GENERAL", "age_band": "26-35",
            "account_age_days": 500, "last_active_days": 1, "avg_monthly_out": 30000,
            "home_geo": "Rajshahi",
        },
        "account_id": "A-1",
        "amount": 1,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-1", "bank": "Bank", "name": "Payee", "first_seen": None},
    }

async def run(base_url, sessions, per_session, live_compiler, mock_compiler=False):
    limits = httpx.Limits(max_connections=max(100, sessions * per_session + sessions), max_keepalive_connections=50)
    timeout = httpx.Timeout(8.0)
    latencies = []
    failures = []
    by_session = {}
    run_tag = secrets.token_hex(5)
    if mock_compiler:
        import app as app_module

        class FakeCompiler:
            async def compile_ruleset(self, ruleset):
                return [
                    {
                        "id": rule["id"],
                        "priority": rule["priority"],
                        "enabled": True,
                        "when": {"fact": "event.amount", "op": "gt", "value": 999999},
                        "then": {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": False},
                        "stop": False,
                    }
                    for rule in ruleset.get("rules", []) if rule.get("enabled") is True
                ]

        app_module.sessions.clear()
        app_module.rule_compiler = FakeCompiler()
        transport = httpx.ASGITransport(app=app_module.app)
        client_context = httpx.AsyncClient(transport=transport, base_url="http://nightwatch.test", timeout=timeout, limits=limits)
        url = "http://nightwatch.test"
    else:
        client_context = httpx.AsyncClient(timeout=timeout, limits=limits)
        url = base_url
    async with client_context as client:
        async def post(event):
            started = time.perf_counter()
            try:
                response = await client.post(url.rstrip("/") + "/decide", json=event)
                duration = time.perf_counter() - started
                latencies.append(duration)
                body = response.json()
                if response.status_code != 200:
                    failures.append((event["session_id"], event["seq"], response.status_code, body))
                return event, response.status_code, body
            except Exception as error:
                duration = time.perf_counter() - started
                latencies.append(duration)
                failures.append((event["session_id"], event["seq"], type(error).__name__))
                return event, 0, {}
        starts = [make_start(f"STRESS-{run_tag}-{i}", live_compiler or mock_compiler) for i in range(sessions)]
        start_results = await asyncio.gather(*(post(event) for event in starts))
        for event, status, body in start_results:
            if status != 200 or body.get("decision") != "ACK":
                failures.append((event["session_id"], 1, "bad session start"))
            by_session[event["session_id"]] = []
        rng = random.Random(20261210)
        requests = []
        for index in range(sessions):
            session_id = f"STRESS-{run_tag}-{index}"
            seqs = list(range(2, per_session + 2))
            rng.shuffle(seqs)
            requests.extend(make_transfer(session_id, seq) for seq in seqs)
        results = await asyncio.gather(*(post(event) for event in requests))
        for event, status, body in results:
            if body.get("decision") not in {"APPROVE", "DECLINE", "HOLD"}:
                failures.append((event["session_id"], event["seq"], "missing decision"))
            balance = body.get("balance_after")
            if type(balance) is not int or balance < 0:
                failures.append((event["session_id"], event["seq"], "negative or missing balance"))
            by_session[event["session_id"]].append((event["seq"], body))
    ordered = sorted(latencies)
    p99 = ordered[min(len(ordered) - 1, math.ceil(len(ordered) * 0.99) - 1)] if ordered else 0.0
    for session_id, items in by_session.items():
        if len(items) != per_session:
            failures.append((session_id, "response count", len(items), per_session))
            continue
        final_seq, final_body = max(items, key=lambda item: item[0])
        expected_balance = 100000 - per_session
        if final_body.get("balance_after") != expected_balance:
            failures.append((session_id, "final balance", final_body.get("balance_after"), expected_balance))
    print(f"sessions={sessions} burst_per_session={per_session} requests={len(latencies)} p99={p99:.3f}s max={max(latencies, default=0):.3f}s")
    compiler_mode = "mocked" if mock_compiler else "live ruleset" if live_compiler else "empty ruleset"
    print(f"compiler={compiler_mode} failures={len(failures)}")
    for failure in failures[:20]:
        print("  ", failure)
    return 1 if failures or p99 >= 7.5 else 0

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:7860")
    parser.add_argument("--sessions", type=int, default=8)
    parser.add_argument("--per-session", type=int, default=30)
    parser.add_argument("--live-compiler", action="store_true")
    parser.add_argument("--mock-compiler", action="store_true")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run(args.base_url, args.sessions, args.per_session, args.live_compiler, args.mock_compiler)))

if __name__ == "__main__":
    main()
