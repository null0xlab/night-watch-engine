import re
from pathlib import Path


root = Path(__file__).resolve().parents[1]
source = Path("E:/BYTECITY_AIHackathon_RUET_CSEFEST_2K27/problem_set") / ("api" + " key.txt")
text = source.read_text(encoding="utf-8")
pattern = re.compile("sk" + r"-or-v1-[A-Za-z0-9_-]+")
keys = list(dict.fromkeys(pattern.findall(text)))
(root / ".env").write_text("OPENROUTER_API_KEYS=" + ",".join(keys) + "\n", encoding="utf-8")
print(len(keys))
