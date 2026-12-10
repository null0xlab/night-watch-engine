import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

import httpx


SOURCE = Path("E:/BYTECITY_AIHackathon_RUET_CSEFEST_2K27/problem_set/Night_Watch_Night_0.json")
GRADED_FIELDS = ("decision", "reason_codes", "matched_rules", "actions", "balance_after")


def compare(expected: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    differences = []
    for field in GRADED_FIELDS:
        if expected.get(field) != actual.get(field):
            differences.append(f"{field}: expected {expected.get(field)!r}, received {actual.get(field)!r}")
    expected_facts = expected.get("facts", {})
    actual_facts = actual.get("facts", {})
    if expected_facts != actual_facts:
        for name in sorted(set(expected_facts) | set(actual_facts)):
            if expected_facts.get(name) != actual_facts.get(name) or (name in expected_facts) != (name in actual_facts):
                differences.append(f"facts.{name}: expected {expected_facts.get(name)!r}, received {actual_facts.get(name)!r}")
    if expected.get("error") != actual.get("error"):
        if "error" in expected or "error" in actual:
            differences.append(f"error: expected {expected.get('error')!r}, received {actual.get('error')!r}")
    return differences


async def run(base_url: str, source: Path) -> int:
    night = json.loads(source.read_text(encoding="utf-8"))
    deliveries = night["deliveries"]
    ooo_blocks: dict[int, dict[int, dict[str, Any]]] = {}
    for delivery in deliveries:
        if delivery.get("wave") == "ooo":
            ooo_blocks.setdefault(delivery.get("block", 0), {})[delivery["event"]["seq"]] = delivery
    wave_orders = [wave["order"] for wave in night.get("waves", []) if wave.get("kind") == "ooo"]
    block_order = {block: wave_orders[index] if index < len(wave_orders) else sorted(events) for index, (block, events) in enumerate(ooo_blocks.items())}
    compared: set[int] = set()
    failures = 0
    async with httpx.AsyncClient(timeout=8.0) as client:
        async def send(delivery):
            response = await client.post(base_url.rstrip("/") + "/decide", json=delivery["event"])
            try:
                body = response.json()
            except ValueError:
                body = {"non_json_body": response.text[:200]}
            return response.status_code, body

        async def check(delivery, result):
            nonlocal failures
            status, body = result
            differences = []
            if status != delivery["status"]:
                differences.append(f"status: expected {delivery['status']}, received {status}")
            if isinstance(body, dict):
                differences.extend(compare(delivery["body"], body))
            else:
                differences.append("response body is not an object")
            seq = delivery["event"]["seq"]
            compared.add(seq)
            if differences:
                failures += 1
                print(f"seq {seq}: FAIL")
                for difference in differences:
                    print("  " + difference)
            else:
                print(f"seq {seq}: PASS")

        for delivery in deliveries:
            if delivery["event"]["seq"] in compared:
                continue
            if delivery.get("wave") == "seq":
                await check(delivery, await send(delivery))
                continue
            block = delivery.get("block", 0)
            group = ooo_blocks.get(block, {})
            order = block_order.get(block, sorted(group))
            tasks = []
            for position, seq in enumerate(order):
                item = group.get(seq)
                if item is None or seq in compared:
                    continue
                if tasks:
                    await asyncio.sleep(0.05)
                tasks.append((item, asyncio.create_task(send(item))))
            for item, task in tasks:
                await check(item, await task)
    if failures:
        print(f"NIGHT0_FAIL failures={failures} deliveries={len(compared)}")
        return 1
    print(f"NIGHT0_PASS deliveries={len(compared)}")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:7860")
    parser.add_argument("--source", type=Path, default=SOURCE)
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run(args.base_url, args.source)))


if __name__ == "__main__":
    main()
