# Night Watch

A single-process, in-memory FastAPI service for BYTE CITY AI Hackathon, RUET CSE Fest 2K27, Mission 01.

## Setup

Requires Python 3.11 or newer.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Set `OPENROUTER_API_KEYS` and `NIGHTWATCH_MODELS` in `.env` to enable hosted rule compilation. If the provider is unavailable, a deterministic parser handles common rule forms and skips a rule it cannot safely compile. `.env` and key files are ignored by Git and Docker.

Copy the compiler token list from `.env` to the clipboard without displaying it:

```powershell
(Get-Content .env | Where-Object { $_ -match '^OPENROUTER_API_KEYS=' }) -replace '^OPENROUTER_API_KEYS=', '' | Set-Clipboard
```

Start one worker:

```powershell
python -m uvicorn app:app --host 127.0.0.1 --port 7860 --workers 1
```

Run the replay, unit suite, and stress script:

```powershell
python scripts/replay_night0.py --base-url http://127.0.0.1:7860
pytest -q
python scripts/stress.py --mock-compiler
python scripts/stress.py --base-url http://127.0.0.1:7860
```

## HTTP API

- `GET /health` returns `{"status":"ok"}`.
- `GET /version` reports the deployed Render commit or `GIT_COMMIT`.
- `POST /decide` reads and validates raw JSON bytes and returns one JSON response, including for validation errors.

## Stack and architecture

Python 3.11+, FastAPI, Uvicorn, and HTTPX. Every dependency is pinned in `requirements.txt`. The Docker image pins Python 3.11.14 by digest, honors `PORT`, and starts one Uvicorn worker.

`app.py` parses raw request bytes and applies validation before session lookup. `session.py` serializes each session, parks out-of-order events behind futures, stores first responses for duplicate replay, and advances over missing sequence ranges on timeout. `engine.py` evaluates rules in priority and code-point ID order and applies the bank pipeline. `features.py` is the feature registry; values come from compact event-time history. The compiler starts after session/ruleset events, validates model output, extracts fixed outcomes from text, caches learned compilations by text hash, and has a deterministic fallback.

Sessions are isolated and held in memory. Idle sessions are evicted after six hours. Run exactly one process and one worker; a restart loses session state.

## Assumptions

- **A1 — Match combination:** The specs define rule order and stop behavior but do not specify how multiple continuing matches combine. This implementation chooses the most severe decision (`DECLINE` > `HOLD` > `APPROVE`), returns all matched IDs in evaluation order, and de-duplicates reasons in that order. It removes `NONE` when any other reason is present and returns `NONE` when no other reason remains.
- **A2 — Gap handling:** On timeout, give up the complete missing sequence range below the lowest parked event, advance, and drain consecutive parked requests.
- **A3 — Duplicate fingerprint:** Compare canonical JSON with sorted keys while excluding `received_at`.

## Compiler benchmark

The golden corpus contains 47 hand-written rules and the keyword corpus covers all 93 supported facts. The deterministic fallback exactly compiled 46 of the 47 full rules; it safely skips the remaining dynamic comparison because the text does not provide a literal value and the condition schema compares a fact to a literal.

The chosen primary is `openai/gpt-oss-20b`: 39/47 exact rules (83.0%), 47 valid outputs, 4.657 s median and 19.082 s p95. The secondary is `qwen/qwen3.6-flash`: 1/47 exact (2.1%), one valid output, 7.432 s median and p95; later calls were denied by the provider. `google/gemini-2.5-flash-lite` produced no valid output before provider denial. These provider limits make the results partial for Qwen and Gemini. All three candidates advertised JSON/structured output support. Four configured keys probed as free-tier keys without a reported remaining-credit limit. The service caps compilation wait and falls back when the provider misses its budget.

A live compiler smoke test on the two Night 0 rule texts returned valid, exact compilations for both rules.

## Deployment

The selected host is Render, as a Docker web service with `/health` health checks, one instance, and one worker. The free service can spin down after 15 minutes idle, has ephemeral storage, and may restart. A restart loses in-memory sessions. Use a five-minute uptime monitor to prevent idle spin-down; it cannot prevent platform restarts. The free plan has no persistent disk.

Keep the deployed code and environment unchanged through 14 December 2026 at 22:00 Bangladesh time. Disable auto-deploy after final verification.

## AI tools used

- OpenAI Codex coding assistant wrote the project code during the event.
- OpenRouter compiler models: `openai/gpt-oss-20b` (primary) and `qwen/qwen3.6-flash` (secondary), selected from the measured corpus results above. `google/gemini-2.5-flash-lite` was also shortlisted but provider denial prevented a useful accuracy measurement. Runtime order is set by `NIGHTWATCH_MODELS`.
- Open-source libraries: FastAPI, Uvicorn, HTTPX, Starlette, Pydantic, pydantic-core, AnyIO, annotated-types, annotated-doc, typing-extensions, typing-inspection, h11, httpcore, certifi, idna, sniffio, Click, pytest, colorama, iniconfig, opentelemetry-api, packaging, pluggy, and Pygments.
