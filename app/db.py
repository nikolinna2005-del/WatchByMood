"""Работа със SQLite базата. Целият SQL на проекта е тук.

Правила:
- всички стойности минават през параметри (? или :име), никога f-string;
- всяка връзка включва PRAGMA foreign_keys = ON;
- get_conn() прави commit при успех, rollback при грешка и винаги close.
"""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from app import config

# Версията на схемата се пази в PRAGMA user_version.
# PRAGMA не приема параметри, затова числото е записано и в двата низа.
# Версия 2: moods и suitable_for приемат само JSON масив.
SCHEMA_VERSION = 2
_SET_SCHEMA_VERSION = "PRAGMA user_version = 2"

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
        moods          TEXT NOT NULL DEFAULT '[]'
                       CHECK (json_valid(moods) AND json_type(moods) = 'array'),
        suitable_for   TEXT NOT NULL DEFAULT '[]'
                       CHECK (json_valid(suitable_for)
                              AND json_type(suitable_for) = 'array'),
        description_bg TEXT,
        status         TEXT NOT NULL DEFAULT 'pending'
                       CHECK (status IN ('pending', 'ok', 'fallback'))
    )
    """,
)

# Миграция 1 -> 2. SQLite не може да смени CHECK на съществуваща таблица,
# затова старата се преименува, _SCHEMA създава новата и редовете се копират.
_RENAME_LABELS_V1 = "ALTER TABLE title_labels RENAME TO title_labels_v1"
_COPY_LABELS_V1 = """
INSERT INTO title_labels (title_id, moods, suitable_for, description_bg, status)
SELECT title_id, moods, suitable_for, description_bg, status FROM title_labels_v1
"""
_DROP_LABELS_V1 = "DROP TABLE title_labels_v1"


class SchemaVersionError(RuntimeError):
    """Схемата на базата не може да се ползва или обнови от този код."""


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
    """Създава таблиците, ако ги няма, и обновява стара схема.

    Може да се пуска много пъти и не губи данни. Всичко е в една
    транзакция: при проблем базата остава каквато е била. Ако е от
    по-нова версия, спира със SchemaVersionError, вместо да я повреди.
    """
    with get_conn(db_path) as conn:
        # IMMEDIATE заключва преди четене на версията, за да не мигрират
        # две програми едновременно.
        conn.execute("BEGIN IMMEDIATE")
        current = schema_version(conn)
        if current > SCHEMA_VERSION:
            raise SchemaVersionError(
                f"Базата е версия {current}, а кодът познава до {SCHEMA_VERSION}."
            )
        if current == 1:
            conn.execute(_RENAME_LABELS_V1)
        for statement in _SCHEMA:
            conn.execute(statement)
        if current == 1:
            try:
                conn.execute(_COPY_LABELS_V1)
            except sqlite3.IntegrityError as error:
                # Не трием чужди етикети мълчаливо: спираме с ясна причина.
                raise SchemaVersionError(
                    "Миграцията е спряна, базата не е променена: в title_labels "
                    "има moods или suitable_for, които не са JSON масив."
                ) from error
            conn.execute(_DROP_LABELS_V1)
        conn.execute(_SET_SCHEMA_VERSION)


# --- Запис и четене на заглавия -------------------------------------------
TITLE_COLUMNS = (
    "tmdb_id",
    "kind",
    "title",
    "overview",
    "genres",
    "keywords",
    "rating",
    "vote_count",
    "popularity",
    "runtime",
    "age_rating",
    "year",
    "poster_path",
)

# ON CONFLICT ... DO UPDATE обновява реда на място и пази id-то му,
# затова етикетите в title_labels остават. INSERT OR REPLACE би изтрил
# реда и с него (чрез ON DELETE CASCADE) етикетите на Никол.
_UPSERT_TITLE = """
INSERT INTO titles (
    tmdb_id, kind, title, overview, genres, keywords, rating,
    vote_count, popularity, runtime, age_rating, year, poster_path
) VALUES (
    :tmdb_id, :kind, :title, :overview, :genres, :keywords, :rating,
    :vote_count, :popularity, :runtime, :age_rating, :year, :poster_path
)
ON CONFLICT (tmdb_id, kind) DO UPDATE SET
    title       = excluded.title,
    overview    = excluded.overview,
    genres      = excluded.genres,
    keywords    = excluded.keywords,
    rating      = excluded.rating,
    vote_count  = excluded.vote_count,
    popularity  = excluded.popularity,
    runtime     = excluded.runtime,
    age_rating  = excluded.age_rating,
    year        = excluded.year,
    poster_path = excluded.poster_path
RETURNING id
"""

# Нов ред с етикети 'pending'; ако вече има ред, не го пипаме.
_ADD_PENDING_LABEL = """
INSERT INTO title_labels (title_id) VALUES (?)
ON CONFLICT (title_id) DO NOTHING
"""


def _json_text_list(name: str, value: object) -> str:
    """Проверява, че value е списък от текстове, и го връща като JSON.

    Без проверката list("drama") би станало ["d", "r", "a", "m", "a"].
    """
    if not isinstance(value, list | tuple):
        raise TypeError(f"{name} трябва да е списък, а е {type(value).__name__}")
    if not all(isinstance(item, str) for item in value):
        raise TypeError(f"{name} трябва да съдържа само текстове")
    return json.dumps(value, ensure_ascii=False)


def upsert_title(conn: sqlite3.Connection, title: dict) -> int:
    """Записва или обновява заглавие и му осигурява ред в title_labels.

    Двата записа са в една транзакция: ако вторият се провали, първият
    се отменя (SAVEPOINT). Повторен запис не пипа попълнените етикети.
    Не прави commit – това е работа на извикващия (get_conn или commit()).
    genres и keywords трябва да са списъци от текстове, иначе TypeError.
    Връща id на реда в titles.
    """
    params = {column: title.get(column) for column in TITLE_COLUMNS}
    for column in ("genres", "keywords"):
        # Липсващ списък (None) значи празен списък.
        value = [] if params[column] is None else params[column]
        params[column] = _json_text_list(column, value)

    if not conn.in_transaction:
        conn.execute("BEGIN")
    conn.execute("SAVEPOINT upsert_title")
    try:
        title_id = conn.execute(_UPSERT_TITLE, params).fetchone()[0]
        conn.execute(_ADD_PENDING_LABEL, (title_id,))
    except BaseException:
        conn.execute("ROLLBACK TO upsert_title")
        conn.execute("RELEASE upsert_title")
        raise
    conn.execute("RELEASE upsert_title")
    return title_id


def existing_tmdb_ids(conn: sqlite3.Connection, kind: str) -> set[int]:
    """Връща tmdb_id на всички вече заредени заглавия от даден вид."""
    rows = conn.execute("SELECT tmdb_id FROM titles WHERE kind = ?", (kind,))
    return {row[0] for row in rows}


def count_titles(conn: sqlite3.Connection, kind: str | None = None) -> int:
    """Брой заглавия: всички или само от даден вид."""
    if kind is None:
        return conn.execute("SELECT COUNT(*) FROM titles").fetchone()[0]
    return conn.execute(
        "SELECT COUNT(*) FROM titles WHERE kind = ?", (kind,)
    ).fetchone()[0]


def get_title(conn: sqlite3.Connection, tmdb_id: int, kind: str) -> dict | None:
    """Връща заглавие като речник (genres и keywords са списъци) или None."""
    row = conn.execute(
        "SELECT * FROM titles WHERE tmdb_id = ? AND kind = ?", (tmdb_id, kind)
    ).fetchone()
    if row is None:
        return None
    result = dict(row)
    result["genres"] = json.loads(result["genres"])
    result["keywords"] = json.loads(result["keywords"])
    return result


# --- Етикети (попълва ги Част Б) ------------------------------------------
_SET_LABELS = """
INSERT INTO title_labels (title_id, moods, suitable_for, description_bg, status)
VALUES (:title_id, :moods, :suitable_for, :description_bg, :status)
ON CONFLICT (title_id) DO UPDATE SET
    moods          = excluded.moods,
    suitable_for   = excluded.suitable_for,
    description_bg = excluded.description_bg,
    status         = excluded.status
"""


def set_labels(
    conn: sqlite3.Connection,
    title_id: int,
    *,
    moods: list[str],
    suitable_for: list[str],
    description_bg: str | None,
    status: str,
) -> None:
    """Записва етикетите на заглавие (за Никол и за тестовете).

    Грешен тип -> TypeError, непознат status -> ValueError, преди да се
    стигне до базата. Така съобщението казва точно какво не е наред.
    """
    if status not in config.LABEL_STATUSES:
        raise ValueError(f"Непознат status: {status!r}")
    if description_bg is not None and not isinstance(description_bg, str):
        raise TypeError("description_bg трябва да е текст или None")
    conn.execute(
        _SET_LABELS,
        {
            "title_id": title_id,
            "moods": _json_text_list("moods", moods),
            "suitable_for": _json_text_list("suitable_for", suitable_for),
            "description_bg": description_bg,
            "status": status,
        },
    )


def get_labels(conn: sqlite3.Connection, title_id: int) -> dict | None:
    """Връща етикетите на заглавие (moods и suitable_for са списъци) или None."""
    row = conn.execute(
        "SELECT * FROM title_labels WHERE title_id = ?", (title_id,)
    ).fetchone()
    if row is None:
        return None
    result = dict(row)
    result["moods"] = json.loads(result["moods"])
    result["suitable_for"] = json.loads(result["suitable_for"])
    return result


# --- Проверка на каталога (Част 8) ----------------------------------------
def catalog_stats(conn: sqlite3.Connection) -> dict:
    """Проверки за здравето на базата и броене по вид и по жанр.

    integrity_check трябва да е ["ok"], а foreign_key_check, duplicates,
    empty_overviews и titles_without_labels трябва да са празни или 0.
    """
    integrity = [row[0] for row in conn.execute("PRAGMA integrity_check")]
    foreign_keys = [tuple(row) for row in conn.execute("PRAGMA foreign_key_check")]
    by_kind = {
        row["kind"]: row["n"]
        for row in conn.execute("SELECT kind, COUNT(*) AS n FROM titles GROUP BY kind")
    }
    by_genre: dict[str, dict[str, int]] = {}
    for row in conn.execute(
        """
        SELECT t.kind, g.value AS genre, COUNT(*) AS n
        FROM titles AS t, json_each(t.genres) AS g
        GROUP BY t.kind, g.value
        ORDER BY t.kind, n DESC
        """
    ):
        by_genre.setdefault(row["kind"], {})[row["genre"]] = row["n"]
    duplicates = conn.execute(
        """
        SELECT COUNT(*) FROM (
            SELECT tmdb_id, kind FROM titles
            GROUP BY tmdb_id, kind HAVING COUNT(*) > 1
        )
        """
    ).fetchone()[0]
    empty_overviews = conn.execute(
        "SELECT COUNT(*) FROM titles WHERE length(trim(overview)) = 0"
    ).fetchone()[0]
    without_labels = conn.execute(
        """
        SELECT COUNT(*) FROM titles AS t
        LEFT JOIN title_labels AS l ON l.title_id = t.id
        WHERE l.title_id IS NULL
        """
    ).fetchone()[0]
    runtime = {
        row["kind"]: {"min": row["lo"], "avg": row["avg"], "max": row["hi"]}
        for row in conn.execute(
            """
            SELECT kind, MIN(runtime) AS lo, ROUND(AVG(runtime), 1) AS avg,
                   MAX(runtime) AS hi
            FROM titles GROUP BY kind
            """
        )
    }
    no_age_rating = {
        row["kind"]: row["n"]
        for row in conn.execute(
            """
            SELECT kind, COUNT(*) AS n FROM titles
            WHERE age_rating IS NULL GROUP BY kind
            """
        )
    }
    return {
        "integrity_check": integrity,
        "foreign_key_check": foreign_keys,
        "by_kind": by_kind,
        "by_genre": by_genre,
        "duplicates": duplicates,
        "empty_overviews": empty_overviews,
        "titles_without_labels": without_labels,
        "runtime": runtime,
        "no_age_rating": no_age_rating,
    }


# --- Износ на каталога ----------------------------------------------------
def all_titles(conn: sqlite3.Connection) -> list[dict]:
    """Всички заглавия, подредени по вид и tmdb_id (без локалното id).

    Подредбата е стабилна, за да се виждат ясно промените в Git.
    """
    result = []
    for row in conn.execute("SELECT * FROM titles ORDER BY kind, tmdb_id"):
        item = {column: row[column] for column in TITLE_COLUMNS}
        item["genres"] = json.loads(item["genres"])
        item["keywords"] = json.loads(item["keywords"])
        result.append(item)
    return result
