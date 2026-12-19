#!/usr/bin/env bash
# La misma demo bancaria con voz de Deepgram, por si falla Cartesia. http://127.0.0.1:7871
set -euo pipefail
export BANK_TTS=deepgram
export BANK_AGENT_PORT="${BANK_AGENT_PORT:-7871}"
exec bash "$(dirname "$0")/demo_banco.sh"
