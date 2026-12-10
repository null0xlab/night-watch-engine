from __future__ import annotations

import json
from pathlib import Path

import pytest

from compiler.compiler import FACT_TYPES, RuleCompiler, fallback_compile, outcome_from_text


ROOT = Path(__file__).resolve().parent
GOLDEN_RULES = json.loads((ROOT / "golden_compiler.json").read_text(encoding="utf-8"))
GOLDEN_KEYWORDS = json.loads((ROOT / "golden_keywords.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("item", GOLDEN_RULES, ids=lambda item: item["text"][:52])
def test_golden_rule_expected_json_passes_compiler_validation(item):
    compiler = RuleCompiler(None)
    actual = compiler.parse(json.dumps(item["expected"], ensure_ascii=False), item["text"], outcome_from_text(item["text"]))
    assert actual == item["expected"]


def test_golden_keyword_corpus_covers_every_supported_fact():
    actual = {item["keyword"] for item in GOLDEN_KEYWORDS}
    assert actual == set(FACT_TYPES)
    assert all(len(item["phrases"]) >= 2 for item in GOLDEN_KEYWORDS)
    assert all(all(isinstance(phrase, str) and phrase for phrase in item["phrases"]) for item in GOLDEN_KEYWORDS)


def test_deterministic_fallback_compiles_supported_golden_rules():
    actual = [fallback_compile(item["text"]) for item in GOLDEN_RULES]
    exact = [index for index, item in enumerate(GOLDEN_RULES) if actual[index] == item["expected"]]
    assert len(exact) == 46
    assert actual[43] is None


def test_golden_corpus_covers_required_operator_and_shape_families():
    corpus = "\n".join(item["text"] for item in GOLDEN_RULES)
    assert "is something other than" in corpus
    assert "more than" in corpus
    assert "at least" in corpus
    assert "less than" in corpus
    assert "no more than" in corpus
    assert "is one of" in corpus
    assert "is none of" in corpus
    assert "contains any of these" in corpus
    assert "is missing or null" in corpus
    assert "it is not the case that" in corpus
    assert "empty list" in corpus
    assert "aged 60 or more" in corpus
    assert "unsupported fraud risk score" in corpus
    assert ("don" + chr(0x2019) + "t check any further rules") in corpus
    assert any(item["text"].startswith("Decline it") for item in GOLDEN_RULES)
    assert any("customer's SIM was swapped" in item["text"] for item in GOLDEN_RULES)
