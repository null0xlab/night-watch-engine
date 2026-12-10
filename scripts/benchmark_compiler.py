from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from compiler.compiler import RuleCompiler, load_local_env, outcome_from_text


DEFAULT_MODELS = "google/gemini-3.5-flash-lite,qwen/qwen3.6-flash,openai/gpt-oss-20b"


def normalize(value: Any) -> Any:
    if isinstance(value, list):
        return [normalize(item) for item in value]
    if not isinstance(value, dict):
        return value
    if "fact" in value:
        fact = value["fact"]
        if isinstance(fact, str) and fact.startswith("unsupported."):
            fact = "unsupported"
        result = {"fact": fact, "op": value["op"]}
        if "value" in value:
            result["value"] = normalize(value["value"])
        return result
    if "not" in value:
        return {"not": normalize(value["not"])}
    for group in ("all", "any"):
        if group in value:
            children = [normalize(item) for item in value[group]]
            children.sort(key=lambda item: json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
            return {group: children}
    return value


async def evaluate_model(compiler: RuleCompiler, model: str, examples: list[dict[str, Any]]) -> dict[str, Any]:
    correct = 0
    valid = 0
    failures = []
    latencies = []
    unavailable = False
    for index, example in enumerate(examples, 1):
        text = example["text"]
        expected = normalize(example["expected"])
        extracted = outcome_from_text(text)
        retry_error = ""
        started = time.perf_counter()
        actual = None
        for attempt in range(2):
            key = compiler.next_key()
            if key is None:
                retry_error = "no_configured_key"
                break
            try:
                raw = await compiler.request(model, key, text, retry_error if attempt else "")
                parsed = compiler.parse(raw, text, extracted)
                actual = normalize(parsed)
                valid += 1
                break
            except (ValueError, httpx.HTTPError, asyncio.TimeoutError, TypeError, KeyError, IndexError) as error:
                message = str(error)
                retry_error = message[:100] if "provider status" not in message else message
                if message in {"provider status 401", "provider status 402", "provider status 403"}:
                    unavailable = True
                    break
                if attempt == 0:
                    await asyncio.sleep(0.1)
        latencies.append(time.perf_counter() - started)
        if actual == expected:
            correct += 1
        else:
            failures.append(index)
        if unavailable:
            failures.extend(range(index + 1, len(examples) + 1))
            break
    ordered = sorted(latencies)
    median = ordered[len(ordered) // 2] if ordered else 0.0
    p95 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))] if ordered else 0.0
    return {
        "model": model,
        "accuracy": correct / len(examples) if examples else 0.0,
        "correct": correct,
        "total": len(examples),
        "valid_outputs": valid,
        "median_seconds": median,
        "p95_seconds": p95,
        "unavailable": unavailable,
        "failed_cases": failures,
    }


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--models", default=os.getenv("NIGHTWATCH_BENCHMARK_MODELS", DEFAULT_MODELS))
    parser.add_argument("--limit", type=int)
    parser.add_argument("--corpus", type=Path, default=ROOT / "tests" / "golden_compiler.json")
    args = parser.parse_args()
    load_local_env()
    corpus = json.loads(args.corpus.read_text(encoding="utf-8"))
    examples = corpus[:args.limit] if args.limit else corpus
    models = [value.strip() for value in args.models.split(",") if value.strip()]
    client = httpx.AsyncClient(timeout=httpx.Timeout(5.0, connect=1.5))
    compiler = RuleCompiler(client)
    if not compiler.keys:
        print("benchmark_unavailable=no_configured_openrouter_keys")
        await client.aclose()
        return
    results = []
    for model in models:
        result = await evaluate_model(compiler, model, examples)
        results.append(result)
        print(
            f"model={result['model']} accuracy={result['correct']}/{result['total']} "
            f"({result['accuracy']:.1%}) valid={result['valid_outputs']} "
            f"median={result['median_seconds']:.3f}s p95={result['p95_seconds']:.3f}s "
            f"unavailable={result['unavailable']} failed_cases={len(result['failed_cases'])}"
        )
    report_path = ROOT / "tests" / "golden_benchmark.json"
    report_path.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    await client.aclose()


if __name__ == "__main__":
    asyncio.run(main())
