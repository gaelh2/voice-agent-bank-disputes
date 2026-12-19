"""Ejecutor mínimo e idempotente de migraciones SQL en Postgres."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import psycopg

_REPO_MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "migrations"
_BUNDLED_MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "_bundled" / "migrations"
DEFAULT_MIGRATIONS_DIR = (
    _REPO_MIGRATIONS_DIR if _REPO_MIGRATIONS_DIR.is_dir() else _BUNDLED_MIGRATIONS_DIR
)


def apply_migrations(
    database_url: str,
    migrations_dir: Path | str | None = None,
) -> list[str]:
    """Aplica archivos .sql pendientes en orden alfabético y devuelve los recién aplicados."""
    directory = Path(migrations_dir) if migrations_dir is not None else DEFAULT_MIGRATIONS_DIR
    if not directory.is_dir():
        raise FileNotFoundError(f"Directorio de migraciones no encontrado: {directory}")
    sql_files = sorted(directory.glob("*.sql"))
    if not sql_files:
        raise FileNotFoundError(f"No se encontraron archivos .sql en: {directory}")
    applied_now: list[str] = []

    with psycopg.connect(database_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version TEXT PRIMARY KEY,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
        conn.commit()

        with conn.cursor() as cur:
            cur.execute("SELECT version FROM schema_migrations")
            already_applied = {row[0] for row in cur.fetchall()}

        for sql_file in sql_files:
            version = sql_file.name
            if version in already_applied:
                continue
            sql_text = sql_file.read_text(encoding="utf-8")
            with conn.cursor() as cur:
                cur.execute(sql_text)
                cur.execute(
                    "INSERT INTO schema_migrations (version) VALUES (%s)",
                    (version,),
                )
            conn.commit()
            applied_now.append(version)

    return applied_now


def main() -> int:
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        print("Error: define la variable de entorno DATABASE_URL.", file=sys.stderr)
        return 1

    applied = apply_migrations(database_url)
    if applied:
        print(f"Migraciones aplicadas: {', '.join(applied)}")
    else:
        print("Sin migraciones pendientes.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
