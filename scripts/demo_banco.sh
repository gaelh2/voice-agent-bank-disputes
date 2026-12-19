#!/usr/bin/env bash
# Levanta la demo bancaria en http://127.0.0.1:7861 (Linux o Ubuntu en WSL). Ctrl+C para apagarla.
# Usa el entorno virtual activo; si no hay uno, intenta ~/.venvs/voice-ai-agent.
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
export VOICE_ENV_FILE="${VOICE_ENV_FILE:-$repo/.env}"
if [ ! -f "$VOICE_ENV_FILE" ]; then
  echo "No encuentro el archivo de claves: $VOICE_ENV_FILE (copia .env.example a .env)" >&2
  exit 1
fi
if [ -z "${VIRTUAL_ENV:-}" ] && [ -f "$HOME/.venvs/voice-ai-agent/bin/activate" ]; then
  source "$HOME/.venvs/voice-ai-agent/bin/activate"
fi
export PYTHONPATH="$repo/src"
cd "$repo"
echo "Demo bancaria: abre http://127.0.0.1:${BANK_AGENT_PORT:-7861} en Chrome o Edge"
exec python -m voice_ai_agent.bank.app
