import asyncio
from copy import deepcopy
from datetime import datetime, timedelta

import pytest

from engine import built_in_facts, combine_matches, evaluate_condition, feature_value, process_event
from features import FEATURES, get_path
from session import SessionState, submit_ordered
from validation import RequestProblem, canonical_payload, parse_body


CUSTOMER = {
    "id": "C1",
    "segment": "SALARIED",
    "age_band": "26-35",
    "account_age_days": 1200,
    "last_active_days": 1,
    "avg_monthly_out": 30000,
    "home_geo": "Rajshahi",
}


def run(awaitable):
    return asyncio.run(awaitable)


def start_event(accounts=None, capacity=5, gap=100):
    accounts = accounts or [{"account_id": "A1", "customer_id": "C1", "balance": 10000}, {"account_id": "A2", "customer_id": "C2", "balance": 5000}]
    return {
        "session_id": "S1",
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": capacity,
            "gap_timeout_ms": gap,
            "accounts": accounts,
            "rules": {"version": "test", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
        },
    }


def session_state(default=None, capacity=5, balance=10000, rules=None):
    start = start_event(capacity=capacity, accounts=[{"account_id": "A1", "customer_id": "C1", "balance": balance}, {"account_id": "A2", "customer_id": "C2", "balance": 5000}])
    if default is not None:
        start["config"]["rules"]["default"] = default
    state = SessionState.from_start(start)
    state.live_ruleset = start["config"]["rules"]
    state.compiled_rules = rules or []
    return state


def transfer(seq=2, amount=1000, rail="NPSB", account_id="A1", payee="X1", hour=23):
    ts = f"2026-12-10T{hour:02d}:00:00+06:00"
    return {
        "session_id": "S1",
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts,
        "received_at": ts,
        "customer": deepcopy(CUSTOMER),
        "account_id": account_id,
        "amount": amount,
        "rail": rail,
        "device_id": "D1",
        "geo": "Rajshahi",
        "counterparty": {"account_id": payee, "bank": "Other", "name": "Payee", "first_seen": None},
    }


def rule(decision="HOLD", reason="NONE", freeze=False, stop=False, fact="event.amount", op="gte", value=1, rule_id="R1", priority=1):
    return {
        "id": rule_id,
        "priority": priority,
        "enabled": True,
        "when": {"fact": fact, "op": op, "value": value},
        "then": {"decision": decision, "reason": reason, "freeze": freeze},
        "stop": stop,
    }


@pytest.mark.parametrize(
    "condition,facts,expected",
    [
        ({"fact": "x", "op": "eq", "value": 1}, {"x": 1}, True),
        ({"fact": "x", "op": "eq", "value": True}, {"x": True}, True),
        ({"fact": "x", "op": "eq", "value": 1}, {"x": True}, False),
        ({"fact": "x", "op": "neq", "value": "1"}, {"x": 1}, False),
        ({"fact": "x", "op": "neq", "value": 1}, {}, False),
        ({"not": {"fact": "x", "op": "neq", "value": 1}}, {}, True),
        ({"fact": "x", "op": "gt", "value": 1}, {"x": 2}, True),
        ({"fact": "x", "op": "gte", "value": 2}, {"x": 2}, True),
        ({"fact": "x", "op": "lt", "value": 3}, {"x": 2}, True),
        ({"fact": "x", "op": "lte", "value": 2}, {"x": 2}, True),
        ({"fact": "x", "op": "gt", "value": 0}, {"x": True}, False),
        ({"fact": "x", "op": "in", "value": [True]}, {"x": 1}, False),
        ({"fact": "x", "op": "not_in", "value": [True]}, {"x": 1}, True),
        ({"fact": "x", "op": "not_in", "value": [1]}, {}, False),
        ({"fact": "x", "op": "contains_any", "value": ["শুভ"]}, {"x": "শুভ সকাল"}, True),
        ({"fact": "x", "op": "contains_any", "value": ["é"]}, {"x": "e\u0301"}, True),
        ({"fact": "x", "op": "contains_any", "value": [""]}, {"x": ""}, True),
        ({"fact": "x", "op": "contains_any", "value": []}, {"x": "abc"}, False),
        ({"fact": "x", "op": "is_missing"}, {"x": None}, True),
        ({"fact": "x", "op": "is_missing"}, {"x": ""}, False),
        ({"all": []}, {}, True),
        ({"any": []}, {}, False),
    ],
)
def test_rule_operator_semantics(condition, facts, expected):
    assert evaluate_condition(condition, facts) is expected


def test_combine_matches_assumption():
    combined = combine_matches([
        rule("APPROVE", "NONE", rule_id="a"),
        rule("HOLD", "ACCOUNT_TAKEOVER", rule_id="b"),
        rule("DECLINE", "ACCOUNT_TAKEOVER", True, rule_id="c"),
        rule("DECLINE", "MULE_ACTIVITY", rule_id="d"),
    ], {"decision": "APPROVE", "reason": "NONE"})
    assert combined == {
        "decision": "DECLINE",
        "reason_codes": ["ACCOUNT_TAKEOVER", "MULE_ACTIVITY"],
        "matched_rules": ["a", "b", "c", "d"],
        "freeze": True,
    }


def assign_path(event, path, value):
    parts = path.split(".")
    current = event
    for part in parts[:-1]:
        current = current.setdefault(part, {})
    current[parts[-1]] = value


def remove_path(event, path):
    parts = path.split(".")
    current = event
    for part in parts[:-1]:
        current = current[part]
    del current[parts[-1]]


def feature_event(ts, event_type="TRANSFER"):
    return {
        "type": event_type,
        "seq": 2,
        "ts": ts,
        "account_id": "A1",
        "amount": 100,
        "customer": {"id": "C1"},
        "counterparty": {"account_id": "X1", "first_seen": None},
        "card_id": "CARD1",
        "device_id": "D1",
        "agent_id": "AG1",
        "success": False,
        "memo": "current",
        "method": "current-method",
        "new_device_id": "D2",
    }


def test_feature_window_is_inclusive_and_uses_event_time():
    current = feature_event("2026-12-10T23:20:00+06:00")
    at_edge = feature_event("2026-12-10T23:00:00+06:00", "BILL_PAY")
    outside = feature_event("2026-12-10T22:59:59+06:00", "BILL_PAY")
    assert feature_value("f.bills_20m", current, [at_edge]) == 1
    assert feature_value("f.bills_20m", current, [outside]) == 0


def test_latest_matching_event_missing_value_does_not_search_older_history():
    current = feature_event("2026-12-10T23:10:00+06:00")
    older = feature_event("2026-12-10T23:00:00+06:00")
    latest = feature_event("2026-12-10T23:05:00+06:00")
    older["memo"] = "older memo"
    latest.pop("memo")
    assert feature_value("f.last_memo", current, [older, latest]) is None


@pytest.mark.parametrize("default", [{"decision": "HOLD", "reason": "NONE"}, {"decision": "DECLINE", "reason": "CARD_TESTING"}])
def test_default_hold_and_decline(default):
    state = session_state(default=default)
    result = run(process_event(state, transfer(), None))
    assert result["decision"] == default["decision"]
    assert result["reason_codes"] == [default["reason"]]
    assert result["matched_rules"] == []


def test_money_in_precedes_freeze_and_rules():
    state = session_state(rules=[rule("DECLINE", "MULE_ACTIVITY", True)])
    state.frozen.add("A1")
    event = {
        "session_id": "S1", "seq": 2, "type": "SALARY_CREDIT",
        "ts": "2026-12-10T23:00:00+06:00", "received_at": "2026-12-10T23:00:01+06:00",
        "customer": deepcopy(CUSTOMER), "account_id": "A1", "amount": 2000, "source": "Employer",
    }
    result = run(process_event(state, event, None))
    assert result["decision"] == "APPROVE"
    assert result["balance_after"] == 12000
    assert result["matched_rules"] == []


def test_freeze_and_insufficient_funds_precede_rules():
    state = session_state(balance=500, rules=[rule("DECLINE", "MULE_ACTIVITY", True)])
    state.frozen.add("A1")
    frozen = run(process_event(state, transfer(amount=1000), None))
    assert frozen["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert frozen["matched_rules"] == []
    state.frozen.clear()
    funds = run(process_event(state, transfer(seq=3, amount=1000), None))
    assert funds["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert funds["matched_rules"] == []


def test_hold_capacity_is_per_dhaka_hour_and_only_final_holds_count():
    state = session_state(capacity=1, rules=[rule("HOLD", "ACCOUNT_TAKEOVER")])
    first = run(process_event(state, transfer(seq=2, hour=23), None))
    second = run(process_event(state, transfer(seq=3, hour=23), None))
    next_hour = transfer(seq=4, hour=0)
    next_hour["ts"] = "2026-12-11T00:00:00+06:00"
    next_hour["received_at"] = "2026-12-11T00:00:00+06:00"
    third = run(process_event(state, next_hour, None))
    assert first["decision"] == "HOLD"
    assert second["decision"] == "APPROVE"
    assert second["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert second["matched_rules"] == ["R1"]
    assert third["decision"] == "HOLD"


def test_freeze_rule_freezes_permanently_but_incoming_money_still_credits():
    state = session_state(rules=[rule("DECLINE", "ACCOUNT_TAKEOVER", True)])
    declined = run(process_event(state, transfer(), None))
    later = run(process_event(state, transfer(seq=3), None))
    assert declined["actions"] == [{"type": "FREEZE", "account_id": "A1"}]
    assert later["reason_codes"] == ["ACCOUNT_FROZEN"]
    credit = {
        "session_id": "S1", "seq": 4, "type": "REMITTANCE_IN", "ts": "2026-12-10T23:00:00+06:00",
        "received_at": "2026-12-10T23:00:00+06:00", "customer": deepcopy(CUSTOMER), "account_id": "A1",
        "amount": 500, "source_country": "AE",
    }
    incoming = run(process_event(state, credit, None))
    assert incoming["decision"] == "APPROVE"
    assert incoming["balance_after"] == 10500


def test_internal_approved_and_held_transfers_and_verdicts():
    approved_state = session_state()
    approved = run(process_event(approved_state, transfer(rail="INTERNAL", amount=1200, payee="A2"), None))
    assert approved["balance_after"] == 8800
    assert approved_state.balances["A2"] == 6200
    held_state = session_state(rules=[rule("HOLD", "MULE_ACTIVITY")])
    held = run(process_event(held_state, transfer(rail="INTERNAL", amount=1200, payee="A2"), None))
    assert held["balance_after"] == 8800
    assert held_state.balances["A2"] == 5000
    verdict = {"session_id": "S1", "seq": 3, "type": "ANALYST_VERDICT", "ts": "2026-12-10T23:01:00+06:00", "ref_seq": 2, "verdict": "LEGIT"}
    assert run(process_event(held_state, verdict, None))["decision"] == "ACK"
    assert held_state.balances["A2"] == 6200
    run(process_event(held_state, {**verdict, "seq": 4, "verdict": "FRAUD"}, None))
    assert held_state.balances["A1"] == 8800
    assert held_state.confirmed_fraud == {"A2"}


def test_fraud_verdict_releases_hold_and_marks_transfer_payee_for_any_decision():
    state = session_state(rules=[rule("HOLD", "ACCOUNT_TAKEOVER")])
    run(process_event(state, transfer(), None))
    fraud = {"session_id": "S1", "seq": 3, "type": "ANALYST_VERDICT", "ts": "2026-12-10T23:01:00+06:00", "ref_seq": 2, "verdict": "FRAUD"}
    run(process_event(state, fraud, None))
    assert state.balances["A1"] == 10000
    assert state.confirmed_fraud == {"X1"}
    state2 = session_state()
    run(process_event(state2, transfer(), None))
    run(process_event(state2, {**fraud, "seq": 3}, None))
    assert state2.confirmed_fraud == {"X1"}


def test_wrong_future_and_repeated_verdicts_do_not_change_money():
    state = session_state()
    run(process_event(state, transfer(), None))
    fraud = {"session_id": "S1", "seq": 3, "type": "ANALYST_VERDICT", "ts": "2026-12-10T23:01:00+06:00", "ref_seq": 20, "verdict": "FRAUD"}
    run(process_event(state, fraud, None))
    assert state.balances["A1"] == 9000
    assert not state.confirmed_fraud
    for seq, verdict in ((4, "FRAUD"), (5, "FRAUD")):
        run(process_event(state, {**fraud, "seq": seq, "ref_seq": 2, "verdict": verdict}, None))
    assert state.balances["A1"] == 9000
    assert state.confirmed_fraud == {"X1"}


def test_builtin_facts_use_dhaka_calendar_and_pre_event_balance():
    state = session_state(balance=4321)
    add = {
        "session_id": "S1", "seq": 2, "type": "BENEFICIARY_ADD", "ts": "2026-12-10T22:00:00+06:00",
        "customer": deepcopy(CUSTOMER), "beneficiary": {"account_id": "X1", "bank": "Other", "name": "Payee"},
    }
    run(process_event(state, add, None))
    event = transfer(seq=3, amount=1500, payee="X1")
    event["ts"] = "2026-12-10T23:00:00+06:00"
    facts = built_in_facts(state, event)
    assert facts["account.balance"] == 4321
    assert facts["txn.hour"] == 23
    assert facts["txn.geo_is_home"] is True
    assert facts["txn.amount_pct_of_monthly_avg"] == 5
    assert facts["counterparty.mins_since_beneficiary_add"] == 60


def test_validation_error_codes_and_payload_canonicalization():
    with pytest.raises(RequestProblem, match="MALFORMED_JSON"):
        parse_body(b"{")
    with pytest.raises(RequestProblem, match="MALFORMED_JSON"):
        parse_body(b"[]")
    with pytest.raises(RequestProblem, match="UNKNOWN_TYPE"):
        parse_body(b'{"type":"UNKNOWN"}')
    with pytest.raises(RequestProblem, match="MISSING_FIELD"):
        parse_body(b'{"type":"SESSION_END","session_id":"S","seq":1,"ts":"2026-12-10T22:00:00+06:00"}')
    event = transfer()
    event["amount"] = True
    with pytest.raises(RequestProblem, match="INVALID_FIELD"):
        parse_body(__import__("json").dumps(event).encode())
    first = transfer()
    second = {"received_at": "2026-12-10T23:59:59+06:00", **{key: value for key, value in first.items() if key != "received_at"}}
    assert canonical_payload(first) == canonical_payload(second)


def test_session_ordering_duplicates_mismatch_stale_and_gap_expiry():
    async def exercise():
        state = SessionState.from_start(start_event(gap=15))

        async def processor(current, event):
            await asyncio.sleep(0)
            return {"seq": event["seq"]}

        seq3 = {"seq": 3}
        blocked = asyncio.create_task(submit_ordered(state, seq3, "same", processor))
        await asyncio.sleep(0.002)
        repeated = asyncio.create_task(submit_ordered(state, seq3, "same", processor))
        mismatch = await submit_ordered(state, seq3, "other", processor)
        assert mismatch.status == 409
        seq2_response = await submit_ordered(state, {"seq": 2}, "two", processor)
        assert seq2_response.body == {"seq": 2}
        assert (await blocked).body == {"seq": 3}
        assert (await repeated).body == {"seq": 3}
        duplicate = await submit_ordered(state, seq3, "same", processor)
        assert duplicate.status == 200 and duplicate.body == {"seq": 3}
        stale_state = SessionState.from_start(start_event(gap=10))
        parked = asyncio.create_task(submit_ordered(stale_state, {"seq": 4}, "four", processor))
        assert (await parked).body == {"seq": 4}
        late = await submit_ordered(stale_state, {"seq": 3}, "three", processor)
        assert late.status == 409 and late.body == {"error": "STALE_SEQ"}

    run(exercise())


def test_sessions_are_isolated():
    first = session_state(balance=2000)
    second = session_state(balance=15000)
    run(process_event(first, transfer(), None))
    assert first.balances["A1"] == 1000
    assert second.balances["A1"] == 15000
