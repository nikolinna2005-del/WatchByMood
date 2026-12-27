"""Работа със SQLite базата. Целият SQL на проекта е тук.

Правила:
- всички стойности минават през параметри (? или :име), никога f-string;
- всяка връзка включва PRAGMA foreign_keys = ON;
- get_conn() прави commit при успех, rollback при грешка и винаги close.
"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from app import config

# Версията на схемата се пази в PRAGMA user_version.
# PRAGMA не приема параметри, затова числото е записано и в двата низа.
SCHEMA_VERSION = 1
_SET_SCHEMA_VERSION = "PRAGMA user_version = 1"

_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS titles (
        id          INTEGER PRIMARY KEY,
        tmdb_id     INTEGER NOT NULL CHECK (tmdb_id > 0),
        kind        TEXT    NOT NULL CHECK (kind IN ('movie', 'tv')),
        title       TEXT    NOT NULL CHECK (length(trim(title)) > 0),
        overview    TEXT    NOT NULL,
        genres      TEXT    NOT NULL DEFAULT '[]'
                    CHECK (json_valid(genres) AND json_type(genres) = 'array'),
        keywords    TEXT    NOT NULL DEFAULT '[]'
                    CHECK (json_valid(keywords) AND json_type(keywords) = 'array'),
        rating      REAL    NOT NULL CHECK (rating BETWEEN 0 AND 10),
        vote_count  INTEGER NOT NULL DEFAULT 0 CHECK (vote_count >= 0),
        popularity  REAL    NOT NULL DEFAULT 0 CHECK (popularity >= 0),
        runtime     INTEGER NOT NULL CHECK (runtime > 0),
        age_rating  TEXT,
        year        INTEGER,
        poster_path TEXT,
        UNIQUE (tmdb_id, kind)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_titles_kind_runtime
        ON titles (kind, runtime)
    """,
    """
    CREATE TABLE IF NOT EXISTS title_labels (
        title_id       INTEGER PRIMARY KEY
                       REFERENCES titles (id) ON DELETE CASCADE,
        moods          TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(moods)),
        suitable_for   TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(suitable_for)),
        description_bg TEXT,
        status         TEXT NOT NULL DEFAULT 'pending'
                       CHECK (status IN ('pending', 'ok', 'fallback'))
    )
    """,
)


class SchemaVersionError(RuntimeError):
    """Базата е от по-нова версия, отколкото този код познава."""


@contextmanager
def get_conn(db_path: Path | str | None = None) -> Iterator[sqlite3.Connection]:
    """Отваря връзка към базата.

    При успех прави commit, при грешка (и при Ctrl+C) прави rollback,
    а накрая винаги затваря връзката. Без аргумент ползва config.DB_PATH.
    """
    path = Path(db_path) if db_path is not None else config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=config.DB_TIMEOUT)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def schema_version(conn: sqlite3.Connection) -> int:
    """Връща версията на схемата от PRAGMA user_version."""
    return conn.execute("PRAGMA user_version").fetchone()[0]


def init_db(db_path: Path | str | None = None) -> None:
    """Създава таблиците, ако ги няма. Може да се пуска много пъти.

    Не трие и не променя съществуващи данни. Ако базата е от по-нова
    версия, спира със SchemaVersionError, вместо да я повреди.
    """
    with get_conn(db_path) as conn:
        current = schema_version(conn)
        if current > SCHEMA_VERSION:
            raise SchemaVersionError(
                f"Базата е версия {current}, а кодът познава до {SCHEMA_VERSION}."
            )
        conn.execute("BEGIN")
        for statement in _SCHEMA:
            conn.execute(statement)
        conn.execute(_SET_SCHEMA_VERSION)
