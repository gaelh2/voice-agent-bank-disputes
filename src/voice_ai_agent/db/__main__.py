"""Punto de entrada para `python -m voice_ai_agent.db`."""

from voice_ai_agent.db.migrations import main

if __name__ == "__main__":
    raise SystemExit(main())
