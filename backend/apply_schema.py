"""Apply backend/sql migrations using SUPABASE_DB_URL.

This is optional. The preferred path is to paste the SQL into Supabase's SQL
Editor, which does not require storing a database password locally.

Without arguments every migration runs in filename order (which is only safe
on a fresh database). Pass file names to apply just the missing ones, e.g.:

    python -m backend.apply_schema 004_round3_proctoring.sql \\
        005_security_and_constraints.sql 006_round3_question_bank.sql \\
        007_signup_otps.sql
"""

import sys
from pathlib import Path

import psycopg2

from backend.core.config import get_settings

SQL_DIR = Path(__file__).resolve().parent / "sql"


def select_migrations(argv: list[str]) -> list[Path]:
    available = sorted(SQL_DIR.glob("*.sql"))
    if not argv:
        return available
    selected: list[Path] = []
    for name in argv:
        path = SQL_DIR / Path(name).name
        if not path.is_file():
            print(f"Unknown migration '{name}'.")
            print("Available:")
            for candidate in available:
                print(f"  {candidate.name}")
            raise SystemExit(2)
        selected.append(path)
    return selected


def main(argv: list[str] | None = None) -> None:
    migrations = select_migrations(list(sys.argv[1:] if argv is None else argv))
    settings = get_settings()
    if not settings.supabase_db_url:
        print("SUPABASE_DB_URL is not set in .env.")
        print(f"Open Supabase Dashboard -> SQL Editor and run the files in {SQL_DIR} instead:")
        for path in migrations:
            print(f"  {path.name}")
        sys.exit(1)

    with psycopg2.connect(settings.supabase_db_url) as connection:
        with connection.cursor() as cursor:
            for path in migrations:
                print(f"Applying {path.name}…")
                cursor.execute(path.read_text(encoding="utf-8"))
        connection.commit()
    print(f"Schema applied ({len(migrations)} migration(s)).")


if __name__ == "__main__":
    main()
