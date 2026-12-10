from datetime import datetime, timedelta
from typing import Any

OUT_TYPES = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY_OUT = OUT_TYPES
MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_TYPES = MONEY_OUT | MONEY_IN

def row(events, key, window, agg, value, include=False, filt=None, empty=0):
    return {
        "events": frozenset(events),
        "key": key,
        "window": window,
        "agg": agg,
        "value": value,
        "include": include,
        "filter": filt,
        "empty": empty,
    }

FEATURES = {
    "f.agents_90m": row({"MFS_CASHOUT"}, "account_id", 90, "distinct", "agent_id", True),
    "f.bills_20m": row({"BILL_PAY"}, "account_id", 20, "count", None),
    "f.card_30m": row({"CARD_TXN"}, "card_id", 30, "count", None),
    "f.card_cnt_5m": row({"CARD_TXN"}, "card_id", 5, "count", None),
    "f.card_count_10m": row({"CARD_TXN"}, "card_id", 10, "count", None),
    "f.card_max_120m": row({"CARD_TXN"}, "card_id", 120, "max", "amount", True, empty=None),
    "f.card_max_30m": row({"CARD_TXN"}, "card_id", 30, "max", "amount", empty=None),
    "f.card_txn_15m": row({"CARD_TXN"}, "card_id", 15, "count", None),
    "f.cash_count_60m": row({"MFS_CASHOUT"}, "customer.id", 60, "count", None),
    "f.cash_max_45m": row({"MFS_CASHOUT"}, "account_id", 45, "max", "amount", empty=None),
    "f.cashouts_10m": row({"MFS_CASHOUT"}, "account_id", 10, "count", None),
    "f.cp_senders_30m": row({"TRANSFER"}, "counterparty.account_id", 30, "distinct", "account_id", True),
    "f.cust_amt_60m": row({"TRANSFER", "LOGIN"}, "customer.id", 60, "sum", "amount"),
    "f.dev_big_60m": row({"TRANSFER", "MFS_CASHOUT"}, "device_id", 60, "count", None, filt=("amount", "gte", 10000)),
    "f.dev_fail_30m": row({"LOGIN"}, "device_id", 30, "count", None, filt=("success", "eq", False)),
    "f.dev_people_60m": row({"LOGIN", "TRANSFER"}, "device_id", 60, "distinct", "customer.id"),
    "f.devices_60m": row({"LOGIN"}, "customer.id", 60, "distinct", "device_id"),
    "f.failed_25m": row({"LOGIN"}, "customer.id", 25, "count", None, filt=("success", "eq", False)),
    "f.last_memo": row({"TRANSFER"}, "account_id", None, "last", "memo", empty=None),
    "f.last_out_memo": row({"TRANSFER", "MFS_CASHOUT"}, "account_id", None, "last", "memo", empty=None),
    "f.last_reset_method": row({"PASSWORD_RESET"}, "customer.id", None, "last", "method", empty=None),
    "f.mins_since_device_change": row({"DEVICE_CHANGE"}, "customer.id", None, "minutes", None, empty=None),
    "f.mins_since_fail": row({"LOGIN"}, "customer.id", None, "minutes", None, filt=("success", "eq", False), empty=None),
    "f.mins_since_login": row({"LOGIN"}, "customer.id", None, "minutes", None, filt=("success", "eq", True), empty=None),
    "f.mins_since_out": row(OUT_TYPES, "account_id", None, "minutes", None, empty=None),
    "f.mins_since_reset": row({"PASSWORD_RESET"}, "customer.id", None, "minutes", None, empty=None),
    "f.mins_since_sim_swap": row({"SIM_SWAP"}, "customer.id", None, "minutes", None, empty=None),
    "f.new_device": row({"DEVICE_CHANGE"}, "customer.id", None, "last", "new_device_id", empty=None),
    "f.out_cnt_60m": row(OUT_TYPES, "account_id", 60, "count", None),
    "f.out_new_sum_90m": row({"TRANSFER"}, "account_id", 90, "sum", "amount", filt=("counterparty.first_seen", "missing", None)),
    "f.out_sum_30m_inc": row(OUT_TYPES, "account_id", 30, "sum", "amount", True),
    "f.payers_60m": row({"TRANSFER"}, "counterparty.account_id", 60, "distinct", "account_id"),
    "f.senders_15m": row({"TRANSFER"}, "counterparty.account_id", 15, "distinct", "account_id", True),
    "f.senders_to_cp_60m": row({"TRANSFER"}, "counterparty.account_id", 60, "distinct", "account_id", True),
    "f.small_card_10m": row({"CARD_TXN"}, "card_id", 10, "count", None, filt=("amount", "lte", 100)),
    "f.tr_max_60m": row({"TRANSFER"}, "account_id", 60, "max", "amount", empty=None),
}
for minutes in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{minutes}m"] = row(
        {"LOGIN"}, "customer.id", minutes, "count", None, filt=("success", "eq", False)
    )
for minutes in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{minutes}m"] = row(OUT_TYPES, "account_id", minutes, "count", None)
for minutes in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{minutes}m"] = row(OUT_TYPES, "account_id", minutes, "sum", "amount")

EVENT_FIELD_TYPES = {
    "type": frozenset({"ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE", "LOGIN", "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN", "RULES_UPDATE", "SALARY_CREDIT", "SESSION_END", "SESSION_START", "SIM_SWAP", "TRANSFER"}),
    "customer": frozenset({"BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE", "LOGIN", "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN", "SALARY_CREDIT", "SIM_SWAP", "TRANSFER"}),
    "account_id": frozenset(MONEY_TYPES),
    "amount": frozenset(MONEY_TYPES),
    "counterparty": frozenset({"TRANSFER"}),
    "merchant": frozenset({"CARD_TXN"}),
    "beneficiary": frozenset({"BENEFICIARY_ADD"}),
    "geo": frozenset({"TRANSFER", "MFS_CASHOUT", "LOGIN"}),
    "device_id": frozenset({"TRANSFER", "LOGIN", "PASSWORD_RESET"}),
    "rail": frozenset({"TRANSFER"}),
    "memo": frozenset({"TRANSFER", "MFS_CASHOUT"}),
    "agent_id": frozenset({"MFS_CASHOUT"}),
    "card_id": frozenset({"CARD_TXN"}),
    "entry_mode": frozenset({"CARD_TXN"}),
    "biller_category": frozenset({"BILL_PAY"}),
    "source": frozenset({"SALARY_CREDIT"}),
    "source_country": frozenset({"REMITTANCE_IN"}),
    "success": frozenset({"LOGIN"}),
    "old_device_id": frozenset({"DEVICE_CHANGE"}),
    "new_device_id": frozenset({"DEVICE_CHANGE"}),
    "method": frozenset({"PASSWORD_RESET"}),
    "ref_seq": frozenset({"ANALYST_VERDICT"}),
    "verdict": frozenset({"ANALYST_VERDICT"}),
}

def get_path(value: Any, path: str) -> Any:
    parts = path.split(".")
    if isinstance(value, dict) and isinstance(value.get("type"), str):
        allowed = EVENT_FIELD_TYPES.get(parts[0])
        if allowed is not None and value["type"] not in allowed:
            return None
    current = value
    for part in parts:
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current

def event_time(event: dict[str, Any]) -> datetime:
    return datetime.strptime(event["ts"], "%Y-%m-%dT%H:%M:%S+06:00")

def type_equal(left: Any, right: Any) -> bool:
    return type(left) is type(right) and left == right

def filter_matches(event: dict[str, Any], condition) -> bool:
    if condition is None:
        return True
    path, op, expected = condition
    actual = get_path(event, path)
    if op == "missing":
        return actual is None
    if actual is None or type(actual) is not type(expected):
        return False
    if op == "eq":
        return actual == expected
    if op == "gte":
        return type(actual) is int and actual >= expected
    if op == "lte":
        return type(actual) is int and actual <= expected
    return False

def feature_value(name: str, current: dict[str, Any], history: list[dict[str, Any]]) -> Any:
    spec = FEATURES.get(name)
    if spec is None or current.get("type") not in MONEY_OUT:
        return None
    key_value = get_path(current, spec["key"])
    if key_value is None:
        return None
    current_time = event_time(current)
    lower = current_time - timedelta(minutes=spec["window"]) if spec["window"] is not None else None
    candidates = []
    for past in history:
        if past.get("type") not in spec["events"]:
            continue
        past_key = get_path(past, spec["key"])
        if past_key is None or not type_equal(past_key, key_value):
            continue
        if not filter_matches(past, spec["filter"]):
            continue
        past_time = event_time(past)
        if lower is not None and not (lower <= past_time <= current_time):
            continue
        candidates.append(past)
    if spec["include"] and current.get("type") in spec["events"] and filter_matches(current, spec["filter"]):
        candidates.append(current)
    agg = spec["agg"]
    if agg == "last":
        if not candidates:
            return None
        return get_path(candidates[-1], spec["value"])
    if agg == "minutes":
        if not candidates:
            return None
        elapsed = current_time - event_time(candidates[-1])
        return int(elapsed.total_seconds() // 60)
    if agg == "count":
        return len(candidates)
    values = [get_path(item, spec["value"]) for item in candidates]
    values = [value for value in values if type(value) is int and type(value) is not bool] if agg in {"sum", "max"} else [value for value in values if value is not None]
    if agg == "sum":
        return sum(values) if values else spec["empty"]
    if agg == "max":
        return max(values) if values else spec["empty"]
    if agg == "distinct":
        distinct = []
        for value in values:
            if not any(type_equal(value, prior) for prior in distinct):
                distinct.append(value)
        return len(distinct)
    return spec["empty"]
