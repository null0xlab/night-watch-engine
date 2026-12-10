import copy
from datetime import datetime
import pytest

from engine import evaluate_condition
from features import FEATURES, MONEY_OUT, feature_value, get_path

def set_path(value, path, item):
    parts = path.split(".")
    current = value
    for part in parts[:-1]:
        current = current.setdefault(part, {})
    current[parts[-1]] = item

def event_base(event_type, seq, timestamp):
    return {
        "type": event_type,
        "seq": seq,
        "ts": timestamp,
        "customer": {"id": "C-1"},
        "account_id": "A-1",
        "amount": 20,
        "counterparty": {"account_id": "X-1", "first_seen": None},
        "device_id": "D-1",
        "card_id": "CARD-1",
        "agent_id": "AGENT-1",
        "success": True,
        "memo": "paid",
        "method": "SMS_OTP",
        "new_device_id": "D-2",
    }

def matching_filter(spec, event):
    condition = spec["filter"]
    if condition is None:
        return
    path, op, expected = condition
    if op == "eq":
        set_path(event, path, expected)
    elif op == "gte":
        set_path(event, path, max(expected, 15000))
    elif op == "lte":
        set_path(event, path, min(expected, 50))

def choose_money_type(spec):
    candidates = sorted(spec["events"] & MONEY_OUT)
    priority = ["TRANSFER", "CARD_TXN", "MFS_CASHOUT", "BILL_PAY"]
    return next(kind for kind in priority if kind in candidates) if candidates else "TRANSFER"

@pytest.mark.parametrize("name", sorted(FEATURES))
def test_each_registered_feature_uses_its_definition(name):
    spec = FEATURES[name]
    current = event_base(choose_money_type(spec), 2, "2026-12-10T12:00:00+06:00")
    past_kind = "TRANSFER" if "TRANSFER" in spec["events"] else sorted(spec["events"])[0]
    past = event_base(past_kind, 1, "2026-12-10T11:58:00+06:00")
    matching_filter(spec, past)
    matching_filter(spec, current)
    set_path(current, spec["key"], "shared")
    set_path(past, spec["key"], "shared")
    if spec["value"] == "amount":
        past["amount"] = 15000 if spec["filter"] and spec["filter"][1] == "gte" else 20
        current["amount"] = 50 if spec["filter"] and spec["filter"][1] == "lte" else 25
        matching_filter(spec, past)
        matching_filter(spec, current)
    elif spec["value"] is not None:
        set_path(past, spec["value"], "VALUE")
        set_path(current, spec["value"], "VALUE")
    result = feature_value(name, current, [past])
    include_current = spec["include"] and current["type"] in spec["events"] and (
        spec["filter"] is None or
        (get_path(current, spec["filter"][0]) is not None and (
            (spec["filter"][1] == "eq" and get_path(current, spec["filter"][0]) == spec["filter"][2]) or
            (spec["filter"][1] == "gte" and get_path(current, spec["filter"][0]) >= spec["filter"][2]) or
            (spec["filter"][1] == "lte" and get_path(current, spec["filter"][0]) <= spec["filter"][2])
        ))
    )
    if spec["agg"] == "count":
        assert result == 1 + int(include_current)
    elif spec["agg"] == "sum":
        expected = past.get("amount", 0)
        if include_current:
            expected += current.get("amount", 0)
        assert result == expected
    elif spec["agg"] == "max":
        values = [past["amount"]]
        if include_current:
            values.append(current["amount"])
        assert result == max(values)
    elif spec["agg"] == "distinct":
        assert result == 1
    elif spec["agg"] == "minutes":
        assert result == 2
    elif spec["agg"] == "last":
        assert result == "VALUE"

@pytest.mark.parametrize("name", sorted(FEATURES))
def test_each_registered_feature_is_missing_when_current_key_is_absent(name):
    current = event_base("TRANSFER", 2, "2026-12-10T12:00:00+06:00")
    current.pop(FEATURES[name]["key"].split(".")[0], None)
    assert feature_value(name, current, []) is None

def test_unused_fields_on_wrong_event_type_are_ignored():
    transfer = event_base("TRANSFER", 1, "2026-12-10T12:00:00+06:00")
    transfer["card_id"] = "EXTRA"
    transfer["merchant"] = {"category": "EXTRA"}
    assert get_path(transfer, "card_id") is None
    assert get_path(transfer, "merchant.category") is None

def test_strict_comparisons_missing_values_and_boolean_numeric_separation():
    assert not evaluate_condition({"fact": "x", "op": "eq", "value": 1}, {"x": True})
    assert not evaluate_condition({"fact": "x", "op": "eq", "value": True}, {"x": 1})
    assert not evaluate_condition({"fact": "x", "op": "neq", "value": 1}, {})
    assert not evaluate_condition({"fact": "x", "op": "not_in", "value": []}, {})
    assert evaluate_condition({"fact": "x", "op": "is_missing"}, {"x": None})
    assert evaluate_condition({"not": {"fact": "x", "op": "neq", "value": 1}}, {})
    assert evaluate_condition({"all": []}, {})
    assert not evaluate_condition({"any": []}, {})

def test_lists_use_strict_elements_and_empty_semantics():
    assert not evaluate_condition({"fact": "x", "op": "in", "value": [1]}, {"x": True})
    assert evaluate_condition({"fact": "x", "op": "not_in", "value": []}, {"x": "present"})
    assert evaluate_condition({"fact": "x", "op": "not_in", "value": [True]}, {"x": 1})

def test_contains_any_normalizes_bangla_and_matches_empty_string():
    suffix = chr(0x099a) + chr(0x099f) + chr(0x09cd) + chr(0x099f) + chr(0x0997) + chr(0x09cd) + chr(0x09b0) + chr(0x09be) + chr(0x09ae)
    fact = chr(0x09dc) + suffix
    decomposed = chr(0x09a1) + chr(0x09bc) + suffix
    assert evaluate_condition({"fact": "x", "op": "contains_any", "value": [decomposed]}, {"x": fact})
    assert evaluate_condition({"fact": "x", "op": "contains_any", "value": [""]}, {"x": "present"})
    assert not evaluate_condition({"fact": "x", "op": "contains_any", "value": []}, {"x": "present"})
    assert not evaluate_condition({"fact": "x", "op": "contains_any", "value": ["x"]}, {"x": 1})
