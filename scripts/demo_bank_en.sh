#!/usr/bin/env bash
# Runs the US English bank demo at http://127.0.0.1:7862 (Linux or Ubuntu on WSL).
set -euo pipefail
export BANK_LOCALE=en-US
export BANK_AGENT_PORT="${BANK_AGENT_PORT:-7862}"
exec bash "$(dirname "$0")/demo_banco.sh"
