#!/usr/bin/env bash
# Same US English bank demo with Deepgram Aura voice as fallback. http://127.0.0.1:7872
set -euo pipefail
export BANK_TTS=deepgram
export BANK_AGENT_PORT="${BANK_AGENT_PORT:-7872}"
exec bash "$(dirname "$0")/demo_bank_en.sh"
