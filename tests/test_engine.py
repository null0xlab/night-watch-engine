import asyncio

from engine import activate_rules, combine_matches, process_event
from session import SessionState

class EmptyCompiler:
    async def compile_ruleset(self, ruleset):
        return []

def make_session(balance=1000, hold_capacity=10, default_decision="APPROVE", rules=None, receiver_balance=0):
    ruleset = {"version": "T", "default": {"decision": default_decision, "reason": "NONE"}, "rules": []}
    start = {
        "session_id": "S",
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T20:00:00+06:00",
        "config": {
            "night_start": "2026-12-10T20:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": hold_capacity,
            "gap_timeout_ms": 20,
            "accounts": [
                {"account_id": "A-1", "customer_id": "C-1", "balance": balance},
                {"account_id": "A-2", "customer_id": "C-2", "balance": receiver_balance},
            ],
            "rules": ruleset,
        },
    }
    async def create_session():
        return SessionState.from_start(start)
    session = asyncio.run(create_session())
    session.live_ruleset = ruleset
    session.compiled_rules = rules or []
    return session

def transfer(seq, amount=100, rail="NPSB", target="X-1", ts_minute=1):
    return {
        "session_id": "S",
        "seq": seq,
        "type": "TRANSFER",
        "ts": f"2026-12-10T20:{ts_minute:02d}:00+06:00",
        "customer": {
            "id": "C-1", "segment": "GENERAL", "age_band": "26-35",
            "account_age_days": 500, "last_active_days": 2, "avg_monthly_out": 1000,
            "home_geo": "Rajshahi",
        },
        "account_id": "A-1",
        "amount": amount,
        "rail": rail,
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": target, "bank": "Bank", "name": "Payee", "first_seen": None},
    }

def rule(identifier, condition, decision, reason="ACCOUNT_TAKEOVER", freeze=False, stop=False, priority=1):
    return {
        "id": identifier, "priority": priority, "enabled": True, "when": condition,
        "then": {"decision": decision, "reason": reason, "freeze": freeze}, "stop": stop,
    }

def test_a1_match_severity_reasons_and_stop_evaluation_combine():
    matches = [
        rule("A", {"all": []}, "APPROVE", "NONE", priority=2),
        rule("B", {"all": []}, "HOLD", "ACCOUNT_TAKEOVER", priority=1),
        rule("C", {"all": []}, "DECLINE", "ACCOUNT_TAKEOVER", True, priority=3),
        rule("D", {"all": []}, "HOLD", "MULE_ACTIVITY", priority=4),
    ]
    result = combine_matches(matches, {"decision": "APPROVE", "reason": "NONE"})
    assert result == {
        "decision": "DECLINE",
        "reason_codes": ["ACCOUNT_TAKEOVER", "MULE_ACTIVITY"],
        "matched_rules": ["A", "B", "C", "D"],
        "freeze": True,
    }
    assert combine_matches([], {"decision": "HOLD", "reason": "NONE"})["reason_codes"] == ["NONE"]

def test_pipeline_checks_insufficient_funds_before_rules_and_credits_money_in_when_frozen():
    always_decline = rule("R", {"all": []}, "DECLINE", freeze=True, stop=True)
    session = make_session(balance=50, rules=[always_decline])
    session.compiled_rules = [always_decline]
    result = asyncio.run(process_event(session, transfer(2, amount=100), EmptyCompiler()))
    assert result["decision"] == "DECLINE"
    assert result["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert result["matched_rules"] == []
    session.frozen.add("A-1")
    credit = {
        "session_id": "S", "seq": 3, "type": "SALARY_CREDIT",
        "ts": "2026-12-10T20:03:00+06:00", "customer": transfer(3)["customer"],
        "account_id": "A-1", "amount": 40, "source": "Employer",
    }
    credited = asyncio.run(process_event(session, credit, EmptyCompiler()))
    assert credited["decision"] == "APPROVE"
    assert credited["balance_after"] == 90

def test_default_hold_capacity_and_freeze_pipeline():
    session = make_session(balance=1000, hold_capacity=1, default_decision="HOLD")
    first = asyncio.run(process_event(session, transfer(2, 100, ts_minute=1), EmptyCompiler()))
    second = asyncio.run(process_event(session, transfer(3, 100, ts_minute=2), EmptyCompiler()))
    assert first["decision"] == "HOLD"
    assert first["balance_after"] == 900
    assert second["decision"] == "APPROVE"
    assert second["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert second["balance_after"] == 800
    freeze_rule = rule("F", {"fact": "event.amount", "op": "gt", "value": 10}, "DECLINE", freeze=True, stop=True)
    frozen_session = make_session(balance=1000, rules=[freeze_rule])
    frozen_session.compiled_rules = [freeze_rule]
    declined = asyncio.run(process_event(frozen_session, transfer(2, 100), EmptyCompiler()))
    later = asyncio.run(process_event(frozen_session, transfer(3, 100, ts_minute=2), EmptyCompiler()))
    assert declined["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
    assert later["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert later["matched_rules"] == []

def test_internal_approved_transfer_and_held_legit_or_fraud_verdicts():
    approved = make_session(balance=1000, receiver_balance=50)
    reply = asyncio.run(process_event(approved, transfer(2, 100, rail="INTERNAL", target="A-2"), EmptyCompiler()))
    assert reply["balance_after"] == 900
    assert approved.balances["A-2"] == 150
    held = make_session(balance=1000, receiver_balance=50, default_decision="HOLD")
    asyncio.run(process_event(held, transfer(2, 100, rail="INTERNAL", target="A-2"), EmptyCompiler()))
    verdict = {"session_id": "S", "seq": 3, "type": "ANALYST_VERDICT", "ts": "2026-12-10T20:03:00+06:00", "ref_seq": 2, "verdict": "LEGIT"}
    asyncio.run(process_event(held, verdict, EmptyCompiler()))
    assert held.balances["A-1"] == 900
    assert held.balances["A-2"] == 150
    asyncio.run(process_event(held, {**verdict, "seq": 4, "ts": "2026-12-10T20:04:00+06:00"}, EmptyCompiler()))
    assert held.balances["A-2"] == 150
    fraud_hold = make_session(balance=1000, receiver_balance=50, default_decision="HOLD")
    asyncio.run(process_event(fraud_hold, transfer(2, 100, rail="INTERNAL", target="A-2"), EmptyCompiler()))
    fraud = {**verdict, "seq": 3, "ts": "2026-12-10T20:03:00+06:00", "verdict": "FRAUD"}
    asyncio.run(process_event(fraud_hold, fraud, EmptyCompiler()))
    assert fraud_hold.balances["A-1"] == 1000
    assert fraud_hold.balances["A-2"] == 50
    assert "A-2" in fraud_hold.confirmed_fraud

def test_fraud_verdict_marks_approved_transfer_payee_and_confirmed_fraud_is_rule_fact():
    fact_rule = rule("CF", {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True}, "DECLINE", stop=True)
    session = make_session(balance=1000, rules=[fact_rule])
    session.compiled_rules = [fact_rule]
    asyncio.run(process_event(session, transfer(2, target="X-9"), EmptyCompiler()))
    verdict = {"session_id": "S", "seq": 3, "type": "ANALYST_VERDICT", "ts": "2026-12-10T20:03:00+06:00", "ref_seq": 2, "verdict": "FRAUD"}
    asyncio.run(process_event(session, verdict, EmptyCompiler()))
    next_transfer = transfer(4, ts_minute=4, target="X-9")
    result = asyncio.run(process_event(session, next_transfer, EmptyCompiler()))
    assert result["decision"] == "DECLINE"
    assert result["facts"]["counterparty.confirmed_fraud"] is True


def test_compile_timeout_cancels_llm_and_freezes_deterministic_fallback(monkeypatch):
    import engine

    class SlowCompiler:
        async def compile_ruleset(self, ruleset):
            await asyncio.sleep(1)
            return []

    text = "If the amount is more than 999999 Taka, decline it as card testing, and keep checking the rest."
    ruleset = {
        "version": "v2",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "R", "priority": 1, "enabled": True, "text": text}],
    }
    session = make_session()
    monkeypatch.setattr(engine, "COMPILE_WAIT_SECONDS", 0.01)

    async def exercise():
        session.compile_task = asyncio.create_task(SlowCompiler().compile_ruleset(ruleset))
        session.requested_ruleset = ruleset
        await activate_rules(session)

    asyncio.run(exercise())
    assert session.live_ruleset is ruleset
    assert session.compiled_rules[0]["id"] == "R"
    assert session.compiled_rules[0]["then"]["decision"] == "DECLINE"
    assert session.compile_task is None
