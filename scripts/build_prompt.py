from pathlib import Path


source_path = Path("E:/BYTECITY_AIHackathon_RUET_CSEFEST_2K27/problem_set/Night_Watch_Rule_Language.md")
source = source_path.read_text(encoding="utf-8")
header = "Compile the supplied spoken-English Night Watch rule into exactly one JSON object with fields when, then, and stop. Use the Rule Language text below as the authority. Map each phrase to exactly one keyword by meaning. Keep every digit number exactly as written and preserve JSON value types exactly, including boolean versus number versus string. Preserve grouping exactly: three things A, B, and either C or D becomes all[A, B, any[C, D]]. Add nothing the text does not say. For anything the table does not define, use a fact name beginning with unsupported. Return one JSON object only. Temperature is zero.\n\nOutput schema: {\"when\": condition, \"then\": {\"decision\": \"APPROVE|HOLD|DECLINE\", \"reason\": \"ACCOUNT_TAKEOVER|MULE_ACTIVITY|SOCIAL_ENGINEERING_SCAM|CARD_TESTING|DORMANT_REACTIVATION|NONE\", \"freeze\": boolean}, \"stop\": boolean}. A condition is one leaf {\"fact\": keyword, \"op\": operator, \"value\": value}, {\"all\": [condition, ...]}, {\"any\": [condition, ...]}, or {\"not\": condition}, nested at most five levels.\n\n"
operators = source[source.index("### 1.4 Operators"):source.index("### 1.5 Facts")]
speech = source[source.index("### 1.7 How the Desk Speaks"):source.index("### 1.8 When a Ruleset Cannot Be Compiled")]
keywords = source[source.index("## 2. Keyword Table"):]
target = Path(__file__).resolve().parents[1] / "compiler" / "prompts.md"
target.write_text(header + operators + "\n" + speech + "\n" + keywords, encoding="utf-8")
