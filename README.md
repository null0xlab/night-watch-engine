# Night Watch

A single-process, in-memory FastAPI service for BYTE CITY AI Hackathon, RUET CSE Fest 2K27, Mission 01.

## Setup

Requires Python 3.11 or newer.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
python -m uvicorn app:app --host 127.0.0.1 --port 7860 --workers 1
```

Set `OPENROUTER_API_KEYS` and `NIGHTWATCH_MODELS` in `.env` to enable live rule compilation. When the provider is unavailable, the service uses its deterministic compiler and skips only rules it cannot compile. The `.env` file is ignored by Git and Docker.

Copy the compiler token list from `.env` to the clipboard without displaying it:

```powershell
(Get-Content .env | Where-Object { $_ -match '^OPENROUTER_API_KEYS=' }) -replace '^OPENROUTER_API_KEYS=', '' | Set-Clipboard
```

## HTTP

- `GET /health` returns exactly `{"status":"ok"}`.
- `GET /version` reports the Render commit variable or `GIT_COMMIT`.
- `POST /decide` reads raw request bytes, validates manually, and returns JSON for valid and invalid requests.

Run the Night 0 replay and tests:

```powershell
python scripts/replay_night0.py --base-url http://127.0.0.1:7860
pytest -q
python scripts/stress.py --base-url http://127.0.0.1:7860
```

## Stack

Python 3.11+, FastAPI, Uvicorn, and HTTPX. All packages are version-pinned in `requirements.txt`. Docker uses a digest-pinned Python 3.11.14 slim image and runs one Uvicorn worker while honoring `PORT`.

## Architecture

`app.py` reads raw bytes and applies validation before session lookup. `session.py` serializes each session, parks out-of-order events behind futures, returns saved responses for duplicates, and advances over missing sequence ranges after the configured gap. `bank.py` mechanics are implemented in `engine.py`: balances, holds, freezes, analyst verdicts, and the decision pipeline. `features.py` defines features in one registry and computes them from compact, sequence-ordered history using event timestamps.

The rule engine evaluates rules by priority and code-point ID order with strict JSON types. `compiler/compiler.py` starts asynchronous ruleset compilation, validates model output, extracts fixed outcomes deterministically, uses a bounded SHA-256 cache, and falls back to a deterministic parser. The compiler prompt contains the event's rule-language semantics, worked examples, and keyword table.

The service must run as one process and one worker because session, bank, and ordering state are in memory. Sessions idle for more than six hours are evicted.

## Assumptions

- **A1 ? Match combination:** If evaluation continues after a match, choose the most severe decision (`DECLINE` > `HOLD` > `APPROVE`), list matched IDs in evaluation order, and de-duplicate reasons in that order. Remove `NONE` when any non-`NONE` reason exists; otherwise return `NONE`.
- **A2 ? Gap handling:** On timeout, give up the complete missing range before the lowest parked sequence, advance, and drain consecutive parked requests.
- **A3 ? Duplicate fingerprint:** Compare canonical JSON with sorted keys while excluding only `received_at`.

## Deployment

The selected host is Render as a Docker web service with health check `/health`, one instance, and one worker. A free service has a 15-minute idle spin-down, an ephemeral filesystem, and may restart; a restart loses in-memory sessions. A five-minute uptime monitor can prevent idle spin-down but cannot prevent platform restarts. The free plan has no persistent disk.

Keep the deployed code and environment unchanged through 14 December 2026 at 22:00 Bangladesh time. Disable auto-deploy after final verification.

## AI tools used

- OpenAI Codex coding assistant wrote the project code during the event.
- OpenRouter models configured for benchmarking and compilation: `google/gemini-3.5-flash-lite` and `qwen/qwen3.6-flash`. Both advertise structured-output support in the OpenRouter model list. The chosen primary and measured golden-corpus results will be recorded after benchmarking.
- Open-source libraries: FastAPI, Uvicorn, HTTPX, Starlette, Pydantic, pydantic-core, AnyIO, annotated-types, annotated-doc, typing-extensions, typing-inspection, h11, httpcore, certifi, idna, sniffio, Click, pytest, colorama, iniconfig, opentelemetry-api, packaging, pluggy, Pygments.
