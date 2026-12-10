import json
import hashlib
import re
from datetime import datetime
from typing import Any


EVENT_TYPES = {
    "ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN",
    "DEVICE_CHANGE", "LOGIN", "MFS_CASHOUT", "PASSWORD_RESET",
    "REMITTANCE_IN", "RULES_UPDATE", "SALARY_CREDIT", "SESSION_END",
    "SESSION_START", "SIM_SWAP", "TRANSFER",
}

REQUIRED = {
    "ANALYST_VERDICT": ("ref_seq", "verdict"),
    "BENEFICIARY_ADD": ("customer", "beneficiary"),
    "BILL_PAY": ("customer", "account_id", "amount", "biller_category"),
    "CARD_TXN": ("customer", "account_id", "amount", "card_id", "merchant", "entry_mode"),
    "DEVICE_CHANGE": ("customer", "old_device_id", "new_device_id"),
    "LOGIN": ("customer", "device_id", "geo", "success"),
    "MFS_CASHOUT": ("customer", "account_id", "amount", "agent_id", "geo"),
    "PASSWORD_RESET": ("customer", "device_id", "method"),
    "REMITTANCE_IN": ("customer", "account_id", "amount", "source_country"),
    "RULES_UPDATE": ("rules",),
    "SALARY_CREDIT": ("customer", "account_id", "amount", "source"),
    "SESSION_END": (),
    "SESSION_START": ("config",),
    "SIM_SWAP": ("customer",),
    "TRANSFER": ("customer", "account_id", "amount", "rail", "device_id", "geo", "counterparty"),
}

CUSTOMER_FIELDS = {
    "id": str,
    "segment": str,
    "age_band": str,
    "account_age_days": int,
    "last_active_days": int,
    "avg_monthly_out": int,
    "home_geo": str,
}
CUSTOMER_SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING", "DORMANT_REACTIVATION", "NONE"}
TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class RequestProblem(Exception):
    def __init__(self, code: str, status: int = 400):
        self.code = code
        self.status = status
        super().__init__(code)


def require_fields(obj: Any, names: tuple[str, ...]) -> None:
    if not isinstance(obj, dict):
        raise RequestProblem("INVALID_FIELD")
    for name in names:
        if name not in obj or obj[name] is None:
            raise RequestProblem("MISSING_FIELD")


def require_type(value: Any, kind: type) -> None:
    if kind is int:
        if type(value) is not int:
            raise RequestProblem("INVALID_FIELD")
    elif not isinstance(value, kind):
        raise RequestProblem("INVALID_FIELD")


def require_string(value: Any) -> None:
    require_type(value, str)


def require_int(value: Any, minimum: int | None = None) -> None:
    require_type(value, int)
    if minimum is not None and value < minimum:
        raise RequestProblem("INVALID_FIELD")


def require_timestamp(value: Any) -> None:
    require_string(value)
    if TIMESTAMP_RE.fullmatch(value) is None:
        raise RequestProblem("INVALID_FIELD")
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%S+06:00")
    except ValueError:
        raise RequestProblem("INVALID_FIELD")


def validate_rules(rules: Any) -> None:
    require_fields(rules, ("version", "default", "rules"))
    require_string(rules["version"])
    default = rules["default"]
    require_fields(default, ("decision", "reason"))
    require_string(default["decision"])
    require_string(default["reason"])
    if default["decision"] not in {"APPROVE", "HOLD", "DECLINE"} or default["reason"] not in REASONS:
        raise RequestProblem("INVALID_FIELD")
    if not isinstance(rules["rules"], list):
        raise RequestProblem("INVALID_FIELD")
    for rule in rules["rules"]:
        require_fields(rule, ("id", "priority", "enabled", "text"))
        require_string(rule["id"])
        require_int(rule["priority"])
        if type(rule["enabled"]) is not bool:
            raise RequestProblem("INVALID_FIELD")
        require_string(rule["text"])


def validate_customer(value: Any) -> None:
    require_fields(value, tuple(CUSTOMER_FIELDS))
    for field, kind in CUSTOMER_FIELDS.items():
        require_type(value[field], kind)
        if kind is int and value[field] < 0:
            raise RequestProblem("INVALID_FIELD")
    if value["segment"] not in CUSTOMER_SEGMENTS or value["age_band"] not in AGE_BANDS:
        raise RequestProblem("INVALID_FIELD")


def validate_block(value: Any, fields: tuple[str, ...]) -> None:
    require_fields(value, fields)
    for name in fields:
        require_string(value[name])


def validate_config(value: Any) -> None:
    fields = ("night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms", "accounts", "rules")
    require_fields(value, fields)
    require_timestamp(value["night_start"])
    require_timestamp(value["night_end"])
    if datetime.strptime(value["night_start"], "%Y-%m-%dT%H:%M:%S+06:00") >= datetime.strptime(value["night_end"], "%Y-%m-%dT%H:%M:%S+06:00"):
        raise RequestProblem("INVALID_FIELD")
    require_int(value["hold_capacity_per_hour"], 0)
    require_int(value["gap_timeout_ms"], 1)
    if not isinstance(value["accounts"], list):
        raise RequestProblem("INVALID_FIELD")
    seen = set()
    for account in value["accounts"]:
        require_fields(account, ("account_id", "customer_id", "balance"))
        require_string(account["account_id"])
        require_string(account["customer_id"])
        require_int(account["balance"], 0)
        if account["account_id"] in seen:
            raise RequestProblem("INVALID_FIELD")
        seen.add(account["account_id"])
    validate_rules(value["rules"])


def validate_event(event: Any) -> dict[str, Any]:
    if not isinstance(event, dict):
        raise RequestProblem("MALFORMED_JSON")
    if "type" not in event or event["type"] is None:
        raise RequestProblem("MISSING_FIELD")
    event_type = event["type"]
    if not isinstance(event_type, str) or event_type not in EVENT_TYPES:
        raise RequestProblem("UNKNOWN_TYPE")
    require_fields(event, ("session_id", "seq", "type", "ts", "received_at", *REQUIRED[event_type]))
    require_string(event["session_id"])
    require_int(event["seq"], 1)
    if event_type == "SESSION_START" and event["seq"] != 1:
        raise RequestProblem("INVALID_FIELD")
    require_timestamp(event["ts"])
    require_timestamp(event["received_at"])
    if event_type == "SESSION_START":
        validate_config(event["config"])
    elif event_type == "RULES_UPDATE":
        validate_rules(event["rules"])
    elif event_type in {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY", "SALARY_CREDIT", "REMITTANCE_IN"}:
        require_string(event["account_id"])
        require_int(event["amount"], 1)
        validate_customer(event["customer"])
        if event_type == "TRANSFER":
            require_string(event["rail"])
            if event["rail"] not in {"NPSB", "BEFTN", "RTGS", "INTERNAL"}:
                raise RequestProblem("INVALID_FIELD")
            require_string(event["device_id"])
            require_string(event["geo"])
            block = event["counterparty"]
            require_fields(block, ("account_id", "bank", "name"))
            if "first_seen" not in block:
                raise RequestProblem("MISSING_FIELD")
            for field in ("account_id", "bank", "name"):
                require_string(block[field])
            first_seen = block["first_seen"]
            if first_seen is not None:
                require_string(first_seen)
                if DATE_RE.fullmatch(first_seen) is None:
                    raise RequestProblem("INVALID_FIELD")
                try:
                    datetime.strptime(first_seen, "%Y-%m-%d")
                except ValueError:
                    raise RequestProblem("INVALID_FIELD")
        elif event_type == "MFS_CASHOUT":
            require_string(event["agent_id"])
            require_string(event["geo"])
        elif event_type == "CARD_TXN":
            require_string(event["card_id"])
            require_string(event["entry_mode"])
            if event["entry_mode"] not in {"ONLINE", "POS"}:
                raise RequestProblem("INVALID_FIELD")
            validate_block(event["merchant"], ("id", "category", "country"))
        elif event_type == "BILL_PAY":
            require_string(event["biller_category"])
        elif event_type == "SALARY_CREDIT":
            require_string(event["source"])
        elif event_type == "REMITTANCE_IN":
            require_string(event["source_country"])
        if event_type in {"TRANSFER", "MFS_CASHOUT"} and "memo" in event and event["memo"] is not None:
            require_string(event["memo"])
    elif event_type == "BENEFICIARY_ADD":
        validate_customer(event["customer"])
        validate_block(event["beneficiary"], ("account_id", "bank", "name"))
    elif event_type == "DEVICE_CHANGE":
        validate_customer(event["customer"])
        require_string(event["old_device_id"])
        require_string(event["new_device_id"])
    elif event_type == "LOGIN":
        validate_customer(event["customer"])
        require_string(event["device_id"])
        require_string(event["geo"])
        if type(event["success"]) is not bool:
            raise RequestProblem("INVALID_FIELD")
    elif event_type == "PASSWORD_RESET":
        validate_customer(event["customer"])
        require_string(event["device_id"])
        require_string(event["method"])
    elif event_type == "SIM_SWAP":
        validate_customer(event["customer"])
    elif event_type == "ANALYST_VERDICT":
        require_int(event["ref_seq"], 1)
        require_string(event["verdict"])
        if event["verdict"] not in {"FRAUD", "LEGIT"}:
            raise RequestProblem("INVALID_FIELD")
    return event


def parse_body(raw: bytes) -> dict[str, Any]:
    def reject_constant(value: str):
        raise ValueError(value)
    try:
        value = json.loads(raw, parse_constant=reject_constant)
    except (json.JSONDecodeError, UnicodeDecodeError, TypeError, ValueError):
        raise RequestProblem("MALFORMED_JSON")
    return validate_event(value)


def canonical_payload(event: dict[str, Any]) -> str:
    filtered = {key: value for key, value in event.items() if key != "received_at"}
    canonical = json.dumps(filtered, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
