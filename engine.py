import asyncio
import math
import unicodedata
from datetime import date, datetime
from typing import Any

from compiler.compiler import fallback_compile
from features import FEATURES, feature_value, get_path
from session import HoldRecord, SessionState

MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
SEVERITY = {"APPROVE": 1, "HOLD": 2, "DECLINE": 3}
COMPILE_WAIT_SECONDS = 5.3

def combine_matches(matches: list[dict[str, Any]], default: dict[str, Any]) -> dict[str, Any]:
    if not matches:
        return {
            "decision": default["decision"],
            "reason_codes": [default["reason"]],
            "matched_rules": [],
            "freeze": False,
        }
    decision = max((rule["then"]["decision"] for rule in matches), key=lambda name: SEVERITY[name])
    reasons = []
    for rule in matches:
        reason = rule["then"]["reason"]
        if reason not in reasons:
            reasons.append(reason)
    if any(reason != "NONE" for reason in reasons):
        reasons = [reason for reason in reasons if reason != "NONE"]
    if not reasons:
        reasons = ["NONE"]
    return {
        "decision": decision,
        "reason_codes": reasons,
        "matched_rules": [rule["id"] for rule in matches],
        "freeze": any(rule["then"]["decision"] == "DECLINE" and rule["then"].get("freeze") is True for rule in matches),
    }

def strict_equal(left: Any, right: Any) -> bool:
    return type(left) is type(right) and left == right

def evaluate_condition(condition: dict[str, Any], facts: dict[str, Any]) -> bool:
    if "all" in condition:
        return all(evaluate_condition(child, facts) for child in condition["all"])
    if "any" in condition:
        return any(evaluate_condition(child, facts) for child in condition["any"])
    if "not" in condition:
        return not evaluate_condition(condition["not"], facts)
    fact = condition["fact"]
    op = condition["op"]
    value = condition.get("value")
    actual = facts.get(fact)
    if op == "is_missing":
        return actual is None
    if actual is None:
        return False
    if op in {"eq", "neq"}:
        if type(actual) not in {str, int, bool} or type(value) is not type(actual):
            return False
        same = strict_equal(actual, value)
        return same if op == "eq" else not same
    if op in {"gt", "gte", "lt", "lte"}:
        if type(actual) is not int or type(value) is not int:
            return False
        return {"gt": actual > value, "gte": actual >= value, "lt": actual < value, "lte": actual <= value}[op]
    if op in {"in", "not_in"}:
        if not isinstance(value, list) or type(actual) not in {str, int, bool}:
            return False
        found = any(strict_equal(actual, item) for item in value if type(item) in {str, int, bool})
        return found if op == "in" else not found
    if op == "contains_any":
        if not isinstance(actual, str) or not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            return False
        normalized = unicodedata.normalize("NFC", actual).lower()
        return any(unicodedata.normalize("NFC", item).lower() in normalized for item in value)
    return False

def referenced_facts(rules: list[dict[str, Any]]) -> list[str]:
    result = []
    def walk(condition: dict[str, Any]) -> None:
        if "fact" in condition:
            fact = condition["fact"]
            if fact not in result:
                result.append(fact)
            return
        for group in ("all", "any"):
            for child in condition.get(group, []):
                walk(child)
        if "not" in condition:
            walk(condition["not"])
    for rule in rules:
        if rule.get("enabled") is True:
            walk(rule["when"])
    return result

def used_facts(rules: list[dict[str, Any]]) -> list[str]:
    return [name for name in referenced_facts(rules) if not name.startswith(("event.", "unsupported."))]

def parse_time(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S+06:00")

def built_in_facts(session: SessionState, event: dict[str, Any]) -> dict[str, Any]:
    facts = {}
    event_type = event["type"]
    if event_type not in MONEY_OUT:
        return facts
    account_id = event["account_id"]
    facts["account.balance"] = session.balances[account_id]
    timestamp = parse_time(event["ts"])
    facts["txn.hour"] = timestamp.hour
    customer = event["customer"]
    if event_type in {"TRANSFER", "MFS_CASHOUT"}:
        facts["txn.geo_is_home"] = event["geo"] == customer["home_geo"]
    if "amount" in event:
        facts["txn.amount_pct_of_monthly_avg"] = event["amount"] * 100 // max(1, customer["avg_monthly_out"])
    if event_type == "TRANSFER":
        counterparty = event["counterparty"]
        first_seen = counterparty["first_seen"]
        facts["counterparty.is_new"] = first_seen is None
        if first_seen is not None:
            facts["counterparty.first_seen_days"] = (timestamp.date() - date.fromisoformat(first_seen)).days
        payee = counterparty["account_id"]
        facts["counterparty.confirmed_fraud"] = payee in session.confirmed_fraud
        customer_id = customer["id"]
        for prior in reversed(session.history):
            if prior.get("type") == "BENEFICIARY_ADD" and prior.get("customer", {}).get("id") == customer_id:
                if prior.get("beneficiary", {}).get("account_id") == payee:
                    facts["counterparty.mins_since_beneficiary_add"] = int((timestamp - parse_time(prior["ts"])).total_seconds() // 60)
                    break
    return facts

def compute_facts(session: SessionState, event: dict[str, Any], rules: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    raw = built_in_facts(session, event)
    names = referenced_facts(rules)
    for name in names:
        if name.startswith("event."):
            raw[name] = get_path(event, name.removeprefix("event."))
        elif name in FEATURES:
            raw[name] = feature_value(name, event, session.history)
        elif name not in raw:
            raw[name] = None
    echoed = {name: raw.get(name) for name in used_facts(rules)}
    return raw, echoed

def evaluate_rules(rules: list[dict[str, Any]], default: dict[str, Any], facts: dict[str, Any]) -> dict[str, Any]:
    matches = []
    ordered = sorted((rule for rule in rules if rule.get("enabled") is True), key=lambda rule: (rule["priority"], rule["id"]))
    for rule in ordered:
        if evaluate_condition(rule["when"], facts):
            matches.append(rule)
            if rule["stop"]:
                break
    return combine_matches(matches, default)

def ack_body() -> dict[str, Any]:
    return {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}

async def safely_compile(compiler, ruleset):
    try:
        return await compiler.compile_ruleset(ruleset)
    except Exception:
        return None

def start_compile(session: SessionState, ruleset: dict[str, Any], compiler) -> None:
    if session.compile_task is not None and not session.compile_task.done():
        session.compile_task.cancel()
    session.requested_ruleset = ruleset
    session.compile_task = asyncio.create_task(safely_compile(compiler, ruleset))

def deterministic_ruleset(ruleset: dict[str, Any]) -> list[dict[str, Any]]:
    compiled = []
    for rule in ruleset.get("rules", []):
        if rule.get("enabled") is not True:
            continue
        item = fallback_compile(rule["text"])
        if item is not None:
            compiled.append({"id": rule["id"], "priority": rule["priority"], "enabled": True, **item})
    return compiled

async def activate_rules(session: SessionState) -> None:
    task = session.compile_task
    requested = session.requested_ruleset
    if task is None or requested is None:
        return
    try:
        compiled = await asyncio.wait_for(asyncio.shield(task), timeout=COMPILE_WAIT_SECONDS)
    except asyncio.TimeoutError:
        if task is not None:
            task.cancel()
        compiled = deterministic_ruleset(requested)
    except asyncio.CancelledError:
        compiled = deterministic_ruleset(requested)
    except Exception:
        compiled = deterministic_ruleset(requested)
    if compiled is None:
        compiled = deterministic_ruleset(requested)
    session.live_ruleset = requested
    session.compiled_rules = compiled
    if session.compile_task is task:
        session.compile_task = None
        session.requested_ruleset = None

def append_history(session: SessionState, event: dict[str, Any]) -> None:
    compact = {key: event[key] for key in ("seq", "type", "ts", "account_id", "amount", "device_id", "card_id", "agent_id", "success", "memo", "method", "new_device_id") if key in event}
    if "customer" in event:
        compact["customer"] = {"id": event["customer"]["id"]}
    if "counterparty" in event:
        compact["counterparty"] = {key: event["counterparty"][key] for key in ("account_id", "first_seen") if key in event["counterparty"]}
    if "beneficiary" in event:
        compact["beneficiary"] = {"account_id": event["beneficiary"]["account_id"]}
    session.history.append(compact)
    session.events_by_seq[event["seq"]] = compact

async def process_event(session: SessionState, event: dict[str, Any], compiler) -> dict[str, Any]:
    event_type = event["type"]
    if event_type == "SESSION_START":
        ruleset = event["config"]["rules"]
        start_compile(session, ruleset, compiler)
        append_history(session, event)
        return ack_body()
    if event_type == "RULES_UPDATE":
        start_compile(session, event["rules"], compiler)
        append_history(session, event)
        return ack_body()
    if event_type == "ANALYST_VERDICT":
        ref_seq = event["ref_seq"]
        original = session.events_by_seq.get(ref_seq)
        hold = session.holds.get(ref_seq)
        if original is not None and original.get("type") == "TRANSFER" and event["verdict"] == "FRAUD":
            session.confirmed_fraud.add(original["counterparty"]["account_id"])
        if hold is not None and hold.open:
            if event["verdict"] == "FRAUD":
                session.balances[hold.account_id] += hold.amount
            elif event["verdict"] == "LEGIT" and hold.receiver_id is not None:
                session.balances[hold.receiver_id] += hold.amount
            hold.open = False
        append_history(session, event)
        return ack_body()
    if event_type in MONEY_IN:
        account_id = event["account_id"]
        session.balances[account_id] += event["amount"]
        balance = session.balances[account_id]
        append_history(session, event)
        return money_response("APPROVE", ["NONE"], [], [], balance, {}, "Money in was credited.")
    if event_type in MONEY_OUT:
        account_id = event["account_id"]
        amount = event["amount"]
        if account_id in session.frozen:
            result = money_response("DECLINE", ["ACCOUNT_FROZEN"], [], [], session.balances[account_id], {}, "The source account is frozen.")
            append_history(session, event)
            return result
        if session.balances[account_id] < amount:
            result = money_response("DECLINE", ["INSUFFICIENT_FUNDS"], [], [], session.balances[account_id], {}, "Available funds are below the requested amount.")
            append_history(session, event)
            return result
        await activate_rules(session)
        ruleset = session.live_ruleset or session.config["rules"]
        default = ruleset["default"]
        facts, echoed = compute_facts(session, event, session.compiled_rules)
        decision = evaluate_rules(session.compiled_rules, default, facts)
        action_list = []
        final_decision = decision["decision"]
        reasons = decision["reason_codes"]
        capacity_key = event["ts"][:13]
        if final_decision == "HOLD":
            used = session.capacity_used.get(capacity_key, 0)
            if used >= session.config["hold_capacity_per_hour"]:
                final_decision = "APPROVE"
                reasons = ["HOLD_CAPACITY_EXCEEDED"]
            else:
                session.capacity_used[capacity_key] = used + 1
        if final_decision == "DECLINE" and decision["freeze"]:
            session.frozen.add(account_id)
            action_list = [{"type": "FREEZE", "account_id": account_id}]
        receiver = event.get("counterparty", {}).get("account_id") if event_type == "TRANSFER" and event.get("rail") == "INTERNAL" else None
        if final_decision in {"APPROVE", "HOLD"}:
            session.balances[account_id] -= amount
            if final_decision == "APPROVE" and receiver is not None:
                session.balances[receiver] += amount
            if final_decision == "HOLD":
                session.holds[event["seq"]] = HoldRecord(account_id, amount, receiver)
        balance = session.balances[account_id]
        ids = ", ".join(decision["matched_rules"]) or "the default"
        explanation = f"{final_decision} by {ids}; reasons: {', '.join(reasons)}."
        result = money_response(final_decision, reasons, decision["matched_rules"], action_list, balance, echoed, explanation)
        append_history(session, event)
        return result
    append_history(session, event)
    return ack_body()

def money_response(decision, reasons, matched, actions, balance, facts, explanation):
    return {
        "decision": decision,
        "reason_codes": reasons,
        "matched_rules": matched,
        "actions": actions,
        "balance_after": balance,
        "facts": facts,
        "explanation": explanation,
    }
