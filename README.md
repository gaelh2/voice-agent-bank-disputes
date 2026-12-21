# Voice AI agent for card disputes (demo)

[![CI](https://github.com/gaelh2/voice-agent-bank-disputes/actions/workflows/ci.yml/badge.svg)](https://github.com/gaelh2/voice-agent-bank-disputes/actions/workflows/ci.yml)

A Spanish-speaking (Mexico) phone agent for a fictional bank. It verifies the caller, finds the disputed card charge, opens the dispute, reads back a case number and hands off to a human when it should. Bank, customer and charges are fictional.

- **Video of a full call:** _[link pending]_
- **Measured latency** (end of caller speech to first agent audio, real browser calls): P50 _[X]_ ms, P95 _[Y]_ ms over _[N]_ turns. The demo page shows this live (`/api/latency`), along with the per-stage split: STT, end-of-turn detection, LLM first token and TTS first audio.

```mermaid
flowchart LR
  mic[Caller microphone] -- WebRTC --> vad[Silero VAD<br/>0.5 s pause]
  vad --> stt[Deepgram nova-3<br/>streaming STT, es-419]
  stt --> llm[Claude Haiku<br/>tool calling]
  llm <--> tools[Bank tools<br/>identity, charges, dispute, handoff]
  llm --> tts[Cartesia Sonic<br/>Deepgram Aura-2 as fallback]
  tts -- WebRTC --> spk[Caller speaker]
  tools --> panel[Live case panel<br/>and latency table]
```

**Built with:** Python 3.11+, Pipecat, FastAPI, SmallWebRTC, Deepgram, Anthropic Claude, Cartesia, pytest, ruff, mypy and GitHub Actions.

## Guardrails live in code, not in the prompt

See `src/voice_ai_agent/bank/tools.py`.

- No account data or dispute before identity is verified; three failed attempts lock verification.
- On a mismatch the agent reads back what it heard (name, last 4 digits, birth date) without saying which field failed.
- A dispute can only be opened for a charge the caller already looked up; opening it twice returns the same case number.
- When the caller repeats the case number, the code compares digits, not the model (the model miscorrected 15 of 40 correct numbers in text tests).
- Handoff to a human with a structured summary for amounts from MXN 20,000, lost or stolen cards, charges past the 90-day window, failed identity, an explicit request, or anything the agent can't solve.
- Calls stay in memory only, and identity data is masked in the tool log.

## What broke in real calls and what I changed

- Deepgram transcribed the birth year 1980 instead of 1990 three times in one call and nobody could tell. A mismatch now reads back all three fields and asks what to correct, without saying which one failed.
- The model miscorrected 15 of 40 correct case numbers in text tests. The digit comparison now happens in code (`check_folio`), not in the model.
- Deepgram Aura-2 starts every reply with 0.4 to 1.2 s of silence. A trimmer removes it before playback and before measurement.

## Testing

- `pytest` runs offline with no API keys: tool rules, prompt, latency math, silence trimming and the web app. Tests that need Postgres are skipped unless `DATABASE_URL` is set.
- `python scripts/evaluar_banco.py 5` replays seven conversation scenarios against the real model and checks how each one ends (uses Anthropic credits).
- CI runs ruff, mypy and pytest with Postgres on every pull request.

## Interruptions

The bank pipeline uses Silero VAD with `stop_secs` 0.5 in `src/voice_ai_agent/bank/pipeline.py`, and Pipecat's barge-in on the user aggregator.

## Run it

Linux, macOS or Ubuntu on WSL, with Python 3.11+. You need API keys for Deepgram, Anthropic and Cartesia.

```bash
python3 -m venv ~/.venvs/voice-ai-agent
source ~/.venvs/voice-ai-agent/bin/activate
pip install -e ".[dev]"
cp .env.example .env   # fill in DEEPGRAM_API_KEY, ANTHROPIC_API_KEY, CARTESIA_API_KEY, CARTESIA_VOICE_ID
bash scripts/demo_banco.sh             # http://127.0.0.1:7861
bash scripts/demo_banco_respaldo.sh    # same demo with Deepgram Aura-2 voice, http://127.0.0.1:7871
```

Or run the bank demo in Docker after filling `.env`:

```bash
docker compose up bank    # http://127.0.0.1:7861
```

Open the page in Chrome or Edge, allow the microphone and start the call. The page lists the fictional customer's details and charges, and what each charge demonstrates.

On Windows 11 with Smart App Control on, native audio modules are blocked, so run it inside WSL and open the page from the Windows browser.

## Repository layout

- `src/voice_ai_agent/bank/` — the card-dispute agent: data, tools with guardrails, prompt, voice setup, pipeline, latency summary and web page.
- `src/voice_ai_agent/voice/` — shared voice pipeline pieces (Pipecat + SmallWebRTC), per-turn latency metrics, call duration cap and call store. It also runs a simpler spa receptionist agent (`python -m voice_ai_agent.voice.app`, port 7860).
- `src/voice_ai_agent/domain/`, `crm/`, `config/` — domain models, a fake CRM and the spa catalog used by the receptionist agent.
- `docs/adr/` — architecture decision records (in Spanish). The bank demo is `0010`.

## En español

Agente telefónico en español de México para aclaraciones de cargos con tarjeta. Las decisiones de diseño están en `docs/adr/` y la de esta demo en `0010-demo-aclaraciones-bancarias.md`. Para correrla, sigue la sección "Run it": los comandos son los mismos.
