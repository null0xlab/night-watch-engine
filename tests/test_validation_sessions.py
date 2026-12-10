import asyncio
import time

import pytest
from fastapi.testclient import TestClient

import app as service
from compiler.compiler import RuleCompiler, fallback_compile, outcome_from_text
from session import SessionState, submit_ordered
from validation import RequestProblem, canonical_payload, parse_body

def start_payload(session_id="S", gap=20):
    return {
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T20:00:00+06:00",
        "received_at": "2026-12-10T20:00:01+06:00",
        "config": {
            "night_start": "2026-12-10T20:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 10,
            "gap_timeout_ms": gap,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
            "rules": {"version": "v1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
        },
    }

def transfer_payload(session_id="S", seq=2):
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "TRANSFER",
        "ts": f"2026-12-10T20:{seq:02d}:00+06:00",
        "received_at": f"2026-12-10T20:{seq:02d}:01+06:00",
        "customer": {
            "id": "C-1", "segment": "GENERAL", "age_band": "26-35",
            "account_age_days": 500, "last_active_days": 2, "avg_monthly_out": 1000,
            "home_geo": "Rajshahi",
        },
        "account_id": "A-1",
        "amount": 100,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "X-1", "bank": "Bank", "name": "Payee", "first_seen": None},
    }

def test_validation_order_and_single_error_codes():
    with pytest.raises(RequestProblem, match="MALFORMED_JSON"):
        parse_body(b"{")
    with pytest.raises(RequestProblem, match="MALFORMED_JSON"):
        parse_body(b"[]")
    with pytest.raises(RequestProblem, match="UNKNOWN_TYPE"):
        parse_body(b'{"type":"NOT_REAL"}')
    with pytest.raises(RequestProblem, match="UNKNOWN_TYPE"):
        parse_body(b'{"type":7}')
    with pytest.raises(RequestProblem, match="MISSING_FIELD"):
        parse_body(b'{"type":"SESSION_END"}')
    value = transfer_payload()
    value["amount"] = True
    with pytest.raises(RequestProblem, match="INVALID_FIELD"):
        parse_body(__import__("json").dumps(value).encode())
    value = transfer_payload()
    value["counterparty"].pop("first_seen")
    with pytest.raises(RequestProblem, match="MISSING_FIELD"):
        parse_body(__import__("json").dumps(value).encode())
    value = transfer_payload()
    assert parse_body(__import__("json").dumps(value).encode())["counterparty"]["first_seen"] is None

@pytest.mark.parametrize(
    "phrase,reason",
    [
        ("as an account takeover", "ACCOUNT_TAKEOVER"),
        ("as mule activity", "MULE_ACTIVITY"),
        ("as a social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
        ("as card testing", "CARD_TESTING"),
        ("as a dormant reactivation", "DORMANT_REACTIVATION"),
        ("with no fraud reason", "NONE"),
    ],
)
def test_outcome_extraction_covers_fixed_reason_phrases(phrase, reason):
    outcome = outcome_from_text(f"If the amount is more than 10, decline it {phrase} and keep checking the rest.")
    assert outcome is not None
    assert outcome[0]["reason"] == reason
    assert outcome[1] is False


def test_outcome_extraction_handles_curly_apostrophe_and_freeze():
    outcome = outcome_from_text("Decline it as card testing, freeze the account, and don" + chr(0x2019) + "t check any further rules.")
    assert outcome == ({"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": True}, True)


def test_unlisted_extra_fields_are_ignored():
    event = {
        "session_id": "S", "seq": 2, "type": "LOGIN",
        "ts": "2026-12-10T20:01:00+06:00", "received_at": "2026-12-10T20:01:01+06:00",
        "customer": {"id": "C", "segment": "GENERAL", "age_band": "26-35", "account_age_days": 1,
                     "last_active_days": 0, "avg_monthly_out": 0, "home_geo": "Dhaka"},
        "device_id": "D", "geo": "Dhaka", "success": True, "memo": 7,
    }
    assert parse_body(__import__("json").dumps(event).encode())["memo"] == 7

def test_timestamp_and_integer_validation_rejects_bool_and_wrong_zone():
    value = transfer_payload()
    value["seq"] = True
    with pytest.raises(RequestProblem, match="INVALID_FIELD"):
        parse_body(__import__("json").dumps(value).encode())
    value = transfer_payload()
    value["ts"] = "2026-12-10T20:02:00Z"
    with pytest.raises(RequestProblem, match="INVALID_FIELD"):
        parse_body(__import__("json").dumps(value).encode())

def test_duplicate_fingerprint_ignores_only_received_at():
    first = transfer_payload()
    second = {**first, "received_at": "2026-12-10T23:59:59+06:00"}
    assert canonical_payload(first) == canonical_payload(second)
    second["memo"] = "different"
    first["memo"] = "first"
    assert canonical_payload(first) != canonical_payload(second)

def test_compiler_fallback_compiles_night0_rules_without_cached_answers():
    from pathlib import Path
    import json
    path = Path(r"E:\BYTECITY_AIHackathon_RUET_CSEFEST_2K27\problem_set\Night_Watch_Night_0.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    texts = []
    for delivery in data["deliveries"]:
        event = delivery["event"]
        ruleset = event.get("rules") or event.get("config", {}).get("rules")
        if ruleset:
            texts.extend(rule["text"] for rule in ruleset["rules"])
    assert texts
    assert all(fallback_compile(text) is not None for text in texts)

def test_ordered_queue_reorders_deduplicates_and_rejects_mismatch():
    async def run():
        session = SessionState.from_start(start_payload())
        processed = []
        async def processor(state, event):
            processed.append(event["seq"])
            await asyncio.sleep(0)
            return {"decision": "ACK", "seq": event["seq"]}
        third = asyncio.create_task(submit_ordered(session, {"seq": 3, "received_at": "3"}, "p3", processor))
        await asyncio.sleep(0)
        first = await submit_ordered(session, {"seq": 1, "received_at": "1"}, "p1", processor)
        assert first.body["seq"] == 1
        duplicate_pending = asyncio.create_task(submit_ordered(session, {"seq": 3, "received_at": "other"}, "p3", processor))
        mismatch = await submit_ordered(session, {"seq": 3}, "different", processor)
        assert mismatch.status == 409 and mismatch.body == {"error": "PAYLOAD_MISMATCH"}
        second = await submit_ordered(session, {"seq": 2}, "p2", processor)
        assert second.body["seq"] == 2
        assert (await duplicate_pending).status == 200
        assert (await third).body["seq"] == 3
        assert processed == [1, 2, 3]
        duplicate = await submit_ordered(session, {"seq": 1}, "p1", processor)
        assert duplicate.body == {"decision": "ACK", "seq": 1}
    asyncio.run(run())

def test_gap_timeout_gives_up_whole_missing_range_and_late_event_is_stale():
    async def run():
        session = SessionState.from_start(start_payload(gap=10))
        async def processor(state, event):
            return {"seq": event["seq"]}
        await submit_ordered(session, {"seq": 1}, "p1", processor)
        future = asyncio.create_task(submit_ordered(session, {"seq": 4}, "p4", processor))
        response = await asyncio.wait_for(future, timeout=0.5)
        assert response.body == {"seq": 4}
        assert session.given_up == [(2, 4)]
        stale = await submit_ordered(session, {"seq": 2}, "p2", processor)
        assert stale.status == 409 and stale.body == {"error": "STALE_SEQ"}
    asyncio.run(run())

@pytest.fixture
def client(monkeypatch):
    async def mock_compile(self, ruleset):
        return []
    monkeypatch.setattr(RuleCompiler, "compile_ruleset", mock_compile)
    with TestClient(service.app) as test_client:
        yield test_client

def test_http_errors_have_json_and_unknown_session_account_codes(client):
    malformed = client.post("/decide", content=b"{")
    assert malformed.status_code == 400 and malformed.json() == {"error": "MALFORMED_JSON"}
    unknown_type = client.post("/decide", json={"type": "BAD"})
    assert unknown_type.status_code == 400 and unknown_type.json() == {"error": "UNKNOWN_TYPE"}
    missing = client.post("/decide", json={"type": "SESSION_END"})
    assert missing.status_code == 400 and missing.json() == {"error": "MISSING_FIELD"}
    invalid = transfer_payload()
    invalid["amount"] = True
    response = client.post("/decide", json=invalid)
    assert response.status_code == 400 and response.json() == {"error": "INVALID_FIELD"}
    unknown_session = client.post("/decide", json={**transfer_payload("absent"), "seq": 2})
    assert unknown_session.status_code == 400 and unknown_session.json() == {"error": "UNKNOWN_SESSION"}
    client.post("/decide", json=start_payload("S"))
    unknown_account = {**transfer_payload("S"), "account_id": "A-missing"}
    response = client.post("/decide", json=unknown_account)
    assert response.status_code == 400 and response.json() == {"error": "UNKNOWN_ACCOUNT"}
    assert "application/json" in response.headers["content-type"]

def test_duplicates_survive_rules_update_and_gap_late_copy_is_stale(client):
    assert client.post("/decide", json=start_payload("S")).json()["decision"] == "ACK"
    first = transfer_payload("S", 2)
    initial = client.post("/decide", json=first)
    assert initial.status_code == 200
    changed_receive = {**first, "received_at": "2026-12-10T23:59:59+06:00"}
    assert client.post("/decide", json=changed_receive).json() == initial.json()
    update = {
        "session_id": "S", "seq": 3, "type": "RULES_UPDATE",
        "ts": "2026-12-10T20:03:00+06:00", "received_at": "2026-12-10T20:03:01+06:00",
        "rules": {"version": "v2", "default": {"decision": "DECLINE", "reason": "NONE"}, "rules": []},
    }
    assert client.post("/decide", json=update).json()["decision"] == "ACK"
    assert client.post("/decide", json=first).json() == initial.json()
    future = transfer_payload("S", 5)
    future["ts"] = "2026-12-10T20:05:00+06:00"
    future["received_at"] = "2026-12-10T20:05:01+06:00"
    assert client.post("/decide", json=future).status_code == 200
    stale = {**transfer_payload("S", 4), "ts": "2026-12-10T20:04:00+06:00"}
    assert client.post("/decide", json=stale).status_code == 409
    assert client.post("/decide", json=stale).json() == {"error": "STALE_SEQ"}
