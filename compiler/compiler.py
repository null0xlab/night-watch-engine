import asyncio
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

import httpx
from features import FEATURES

EVENT_FACTS = {
    "event.type": str, "event.amount": int, "event.account_id": str,
    "event.customer.id": str, "event.customer.segment": str, "event.customer.age_band": str,
    "event.customer.account_age_days": int, "event.customer.last_active_days": int,
    "event.customer.avg_monthly_out": int, "event.customer.home_geo": str,
    "event.geo": str, "event.device_id": str, "event.rail": str, "event.memo": str,
    "event.counterparty.account_id": str, "event.counterparty.bank": str,
    "event.counterparty.name": str, "event.counterparty.first_seen": str,
    "event.agent_id": str, "event.card_id": str, "event.merchant.id": str,
    "event.merchant.category": str, "event.merchant.country": str, "event.entry_mode": str,
    "event.biller_category": str, "event.source": str, "event.source_country": str,
    "event.success": bool, "event.old_device_id": str, "event.new_device_id": str,
    "event.method": str, "event.beneficiary.account_id": str,
    "event.beneficiary.bank": str, "event.beneficiary.name": str,
    "event.ref_seq": int, "event.verdict": str,
}
FACT_TYPES = {
    **EVENT_FACTS,
    "account.balance": int, "txn.hour": int, "txn.geo_is_home": bool,
    "txn.amount_pct_of_monthly_avg": int, "counterparty.is_new": bool,
    "counterparty.first_seen_days": int, "counterparty.confirmed_fraud": bool,
    "counterparty.mins_since_beneficiary_add": int,
}
FACT_TYPES.update({name: int for name in FEATURES if name != "f.last_memo" and name != "f.last_out_memo" and name != "f.last_reset_method" and name != "f.new_device"})
FACT_TYPES.update({name: str for name in ("f.last_memo", "f.last_out_memo", "f.last_reset_method", "f.new_device")})
OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING", "DORMANT_REACTIVATION", "NONE"}

def load_local_env() -> None:
    path = Path(__file__).resolve().parents[1] / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            name, value = line.split("=", 1)
            if name and name not in os.environ:
                os.environ[name] = value

def normalize_unknowns(condition: Any) -> None:
    if not isinstance(condition, dict):
        return
    if "fact" in condition:
        name = condition["fact"]
        if isinstance(name, str) and name not in FACT_TYPES:
            condition["fact"] = "unsupported." + name.removeprefix("unsupported.")
        return
    for group in ("all", "any"):
        for child in condition.get(group, []):
            normalize_unknowns(child)
    if "not" in condition:
        normalize_unknowns(condition["not"])

def validate_condition(condition: Any, depth: int = 1) -> None:
    if depth > 5 or not isinstance(condition, dict):
        raise ValueError("condition shape or depth")
    keys = set(condition)
    if keys in ({"all"}, {"any"}):
        if not isinstance(condition[next(iter(keys))], list):
            raise ValueError("group value")
        for child in condition[next(iter(keys))]:
            validate_condition(child, depth + 1)
        return
    if keys == {"not"}:
        validate_condition(condition["not"], depth + 1)
        return
    if not {"fact", "op"} <= keys or keys - {"fact", "op", "value"}:
        raise ValueError("leaf shape")
    fact, op = condition["fact"], condition["op"]
    if not isinstance(fact, str) or not isinstance(op, str) or op not in OPS:
        raise ValueError("fact or operator")
    if fact not in FACT_TYPES and not fact.startswith("unsupported."):
        raise ValueError("unknown fact")
    if op == "is_missing":
        return
    if "value" not in condition:
        raise ValueError("missing value")
    value = condition["value"]
    expected = FACT_TYPES.get(fact)
    if op in {"gt", "gte", "lt", "lte"}:
        if type(value) is not int:
            raise ValueError("numeric type")
    elif op == "contains_any":
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            raise ValueError("contains_any type")
    elif op in {"in", "not_in"}:
        if not isinstance(value, list) or any(item is not None and type(item) not in (str, int, bool) for item in value):
            raise ValueError("list type")
    else:
        if value is not None and type(value) not in (str, int, bool):
            raise ValueError("equality type")

def condition_values(condition: Any) -> tuple[list[Any], list[str]]:
    if not isinstance(condition, dict):
        return [], []
    if "fact" in condition:
        value = condition.get("value")
        values = value if isinstance(value, list) else [value] if "value" in condition else []
        return values, [condition["fact"]]
    values, facts = [], []
    for group in ("all", "any"):
        for child in condition.get(group, []):
            child_values, child_facts = condition_values(child)
            values.extend(child_values)
            facts.extend(child_facts)
    if "not" in condition:
        child_values, child_facts = condition_values(condition["not"])
        values.extend(child_values)
        facts.extend(child_facts)
    return values, facts

def validate_literals(text: str, condition: Any) -> None:
    values, facts = condition_values(condition)
    sources = [str(value) for value in values if type(value) is int]
    sources.extend(value for value in values if isinstance(value, str))
    sources.extend(facts)
    for token in re.findall(r"(?<![\w.])\d+(?![\w.])", text):
        if not any(re.search(r"(?<!\d)" + re.escape(token) + r"(?!\d)", source) for source in sources):
            raise ValueError("numeric literal omitted")
    strings = {value for value in values if isinstance(value, str)}
    for token in re.findall(r'"([^"]*)"', text):
        if token not in strings:
            raise ValueError("quoted literal omitted")

def outcome_from_text(text: str):
    normalized = text.replace(chr(0x2019), "'").replace(chr(0x2018), "'")
    decisions = re.findall(r"\b(approve|hold|decline) it\b", normalized, re.IGNORECASE)
    reason_matches = list(re.finditer(r"\bas (?:an? )?(account takeover|mule activity|social engineering scam|card testing|dormant reactivation)\b|\bwith no fraud reason\b", normalized, re.IGNORECASE))
    stops = re.findall(r"\b(don't check any further rules|keep checking the rest)\b", normalized, re.IGNORECASE)
    if len(decisions) != 1 or len(reason_matches) != 1 or len(stops) != 1:
        return None
    reason_text = reason_matches[0].group(1)
    reason = "NONE" if reason_text is None else reason_text.lower().replace(" ", "_").upper()
    then = {
        "decision": decisions[0].upper(),
        "reason": reason,
        "freeze": bool(re.search(r"\bfreeze the account\b", normalized, re.IGNORECASE)),
    }
    return then, stops[0].lower().startswith("don't")

def leaf(fact: str, op: str, value: Any) -> dict[str, Any]:
    return {"fact": fact, "op": op, "value": value}

def fallback_condition(text: str):
    atoms = []
    patterns = [
        (r"(?:the customer'?s (?:latest )?(?:sim swap|sim)|their sim(?: card)?(?: was)? swapped|sim swap) (?:was )?(?:swapped )?(\d+) minutes? ago or less", lambda m: leaf("f.mins_since_sim_swap", "lte", int(m.group(1)))),
        (r"(?:the customer has )?failed to log in (\d+) or more times in (?:the )?(\d+) minutes?", lambda m: leaf(f"f.failed_logins_{m.group(2)}m", "gte", int(m.group(1)))),
        (r"(?:the )?amount (?:is )?(?:at least )?(\d+) taka or more", lambda m: leaf("event.amount", "gte", int(m.group(1)))),
        (r"(?:the )?amount (?:is )?at least (\d+)(?: taka)?", lambda m: leaf("event.amount", "gte", int(m.group(1)))),
        (r"(?:the )?amount (?:is )?more than (\d+)(?: taka)?", lambda m: leaf("event.amount", "gt", int(m.group(1)))),
        (r"(?:the )?amount (?:is )?(\d+) taka or less", lambda m: leaf("event.amount", "lte", int(m.group(1)))),
        (r"(?:the )?amount (?:is )?no more than (\d+)(?: taka)?", lambda m: leaf("event.amount", "lte", int(m.group(1)))),
        (r"(?:the )?amount (?:is )?less than (\d+)(?: taka)?", lambda m: leaf("event.amount", "lt", int(m.group(1)))),
    ]
    for pattern, make in patterns:
        atoms.extend((m.start(), m.end(), make(m)) for m in re.finditer(pattern, text, re.IGNORECASE))
    out_patterns = [
        r"(?:already (?:sent|made) )?(?:at least )?(\d+) or more outgoing payments? .*? in (?:the )?(\d+) minutes? before",
        r"already (?:sent|made) at least (\d+) outgoing payments? .*? in (?:the )?(\d+) minutes? before",
        r"at least (\d+) outgoing payments? .*? in (?:the )?(\d+) minutes? before",
    ]
    for pattern in out_patterns:
        for match in re.finditer(pattern, text, re.IGNORECASE):
            atoms.append((match.start(), match.end(), leaf(f"f.out_count_{match.group(2)}m", "gte", int(match.group(1)))))
    for pattern in (r"payee they have never paid before", r"payee this customer has never paid before"):
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            atoms.append((match.start(), match.end(), leaf("counterparty.is_new", "eq", True)))
            break
    atoms.sort(key=lambda item: item[0])
    unique = []
    for atom in atoms:
        if not unique or atom[0] >= unique[-1][1]:
            unique.append(atom)
    conditions = [item[2] for item in unique]
    if not conditions:
        return None
    if len(conditions) == 1:
        return conditions[0]
    if len(conditions) == 2:
        between = text[unique[0][1]:unique[1][0]].lower()
        if "either" in text[:unique[0][0]].lower() and "or" in between:
            return {"any": conditions}
        return {"all": conditions}
    if len(conditions) == 4:
        between = text[unique[2][1]:unique[3][0]].lower()
        if "either" in text[:unique[2][0]].lower() and "or" in between:
            return {"all": [conditions[0], conditions[1], {"any": [conditions[2], conditions[3]]}]}
    return {"all": conditions}

def fallback_compile(text: str):
    outcome = outcome_from_text(text)
    condition = fallback_condition(text)
    if outcome is None or condition is None:
        return None
    try:
        validate_condition(condition)
        validate_literals(text, condition)
    except ValueError:
        return None
    then, stop = outcome
    return {"when": condition, "then": then, "stop": stop}

class RuleCompiler:
    def __init__(self, client: httpx.AsyncClient):
        load_local_env()
        self.client = client
        self.keys = [value.strip() for value in os.getenv("OPENROUTER_API_KEYS", "").split(",") if value.strip()]
        self.models = [value.strip() for value in os.getenv("NIGHTWATCH_MODELS", "google/gemini-3.5-flash-lite,qwen/qwen3.6-flash").split(",") if value.strip()]
        self.key_cursor = 0
        self.semaphore = asyncio.Semaphore(4)
        self.cache: dict[str, dict[str, Any] | None] = {}
        self.inflight: dict[str, asyncio.Task] = {}
        self.system_prompt = Path(__file__).with_name("prompts.md").read_text(encoding="utf-8")

    def next_key(self):
        if not self.keys:
            return None
        value = self.keys[self.key_cursor % len(self.keys)]
        self.key_cursor += 1
        return value

    async def compile_ruleset(self, ruleset):
        rules = [rule for rule in ruleset.get("rules", []) if rule.get("enabled") is True]
        items = await asyncio.gather(*(self.compile_rule(rule) for rule in rules))
        return [{"id": rule["id"], "priority": rule["priority"], "enabled": True, **item}
                for rule, item in zip(rules, items) if item is not None]

    async def compile_rule(self, rule):
        text = rule["text"]
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if digest in self.cache:
            return self.cache[digest]
        task = self.inflight.get(digest)
        if task is None:
            task = asyncio.create_task(self.compile_rule_uncached(text, digest))
            self.inflight[digest] = task
            task.add_done_callback(lambda completed, key=digest: self.clear_inflight(key, completed))
        try:
            return await asyncio.shield(task)
        finally:
            if task.done() and self.inflight.get(digest) is task:
                self.inflight.pop(digest, None)

    def clear_inflight(self, digest, task):
        if self.inflight.get(digest) is task:
            self.inflight.pop(digest, None)

    async def compile_rule_uncached(self, text, digest):
        fallback = fallback_compile(text)
        extracted = outcome_from_text(text)
        last_error = ""
        for model_index, model in enumerate(self.models[:2]):
            for attempt in range(2 if model_index == 0 else 1):
                key = self.next_key()
                if key is None:
                    break
                try:
                    raw = await self.request(model, key, text, last_error if attempt else "")
                    result = self.parse(raw, text, extracted)
                    self.put_cache(digest, result)
                    return result
                except (ValueError, httpx.HTTPError, asyncio.TimeoutError, TypeError, KeyError, IndexError) as error:
                    last_error = str(error)[:120]
                    if attempt == 0:
                        await asyncio.sleep(0.12)
        self.put_cache(digest, fallback)
        return fallback

    def put_cache(self, digest, value):
        if len(self.cache) >= 4000:
            self.cache.pop(next(iter(self.cache)))
        self.cache[digest] = value

    async def request(self, model, key, text, error):
        body = {
            "model": model,
            "messages": [
                {"role": "system", "content": self.system_prompt},
                {"role": "user", "content": json.dumps({"text": text, "retry_error": error}, ensure_ascii=False)},
            ],
            "temperature": 0,
            "max_tokens": 1800,
            "response_format": {"type": "json_object"},
        }
        headers = {
            "Authorization": "Bearer " + key,
            "HTTP-Referer": "https://github.com/null0xlab/night-watch-engine",
            "X-Title": "Night Watch Rule Compiler",
        }
        async with self.semaphore:
            response = await self.client.post("https://openrouter.ai/api/v1/chat/completions", json=body, headers=headers, timeout=4.2)
        if response.status_code in {401, 402, 403, 429} or response.status_code >= 500:
            raise ValueError("provider status " + str(response.status_code))
        response.raise_for_status()
        return response.json()["choices"][0]["message"]["content"]

    def parse(self, raw, text, extracted):
        if isinstance(raw, list):
            raw = "".join(part.get("text", "") for part in raw if isinstance(part, dict))
        if not isinstance(raw, str):
            raise ValueError("response content type")
        fence = chr(96) * 3
        content = raw.strip()
        if content.startswith(fence):
            content = content[len(fence):]
            if content.lower().startswith("json"):
                content = content[4:]
            if content.strip().endswith(fence):
                content = content.strip()[:-len(fence)]
        try:
            value = json.loads(content)
        except json.JSONDecodeError:
            start, end = content.find("{"), content.rfind("}")
            if start < 0 or end <= start:
                raise ValueError("missing JSON object")
            value = json.loads(content[start:end + 1])
        if not isinstance(value, dict) or "when" not in value:
            raise ValueError("missing condition")
        condition = value["when"]
        normalize_unknowns(condition)
        validate_condition(condition)
        validate_literals(text, condition)
        if extracted is not None:
            then, stop = extracted
        else:
            then = value.get("then")
            stop = value.get("stop")
            if not isinstance(then, dict) or then.get("decision") not in DECISIONS or then.get("reason") not in REASONS:
                raise ValueError("outcome schema")
            if type(then.get("freeze", False)) is not bool or type(stop) is not bool:
                raise ValueError("outcome type")
            then = {"decision": then["decision"], "reason": then["reason"], "freeze": then.get("freeze", False)}
        return {"when": condition, "then": then, "stop": stop}
