"""Тестове за app.db (Части 3 и 4).

Всички тестове ползват временна база в tmp_path, никога data/.
SQL в този файл има само за проверка на самата схема (CHECK, UNIQUE,
външен ключ); приложението пише в базата само през функциите от app.db.
"""

import sqlite3

import pytest

from app import db

VALID_ROW = {
    "tmdb_id": 1,
    "kind": "movie",
    "title": "Test",
    "overview": "x" * 50,
    "genres": '["drama"]',
    "keywords": "[]",
    "rating": 7.0,
    "vote_count": 100,
    "popularity": 1.0,
    "runtime": 100,
}

INSERT_RAW = """
INSERT INTO titles (tmdb_id, kind, title, overview, genres, keywords,
                    rating, vote_count, popularity, runtime)
VALUES (:tmdb_id, :kind, :title, :overview, :genres, :keywords,
        :rating, :vote_count, :popularity, :runtime)
"""


@pytest.fixture
def db_path(tmp_path):
    """Път до нова, празна тестова база със създадена схема."""
    path = tmp_path / "test.db"
    db.init_db(path)
    return path


def insert_raw(conn, **changes):
    """Вкарва ред директно, за да се провери самата схема."""
    return conn.execute(INSERT_RAW, {**VALID_ROW, **changes}).lastrowid


# --- Схема и init_db ------------------------------------------------------
def test_init_db_creates_tables_index_and_version(db_path):
    with db.get_conn(db_path) as conn:
        names = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table', 'index')"
            )
        }
        assert {"titles", "title_labels", "idx_titles_kind_runtime"} <= names
        assert db.schema_version(conn) == db.SCHEMA_VERSION


def test_schema_version_constants_match():
    assert db._SET_SCHEMA_VERSION == f"PRAGMA user_version = {db.SCHEMA_VERSION}"


def test_init_db_twice_keeps_data(db_path):
    with db.get_conn(db_path) as conn:
        insert_raw(conn)
    db.init_db(db_path)
    db.init_db(db_path)
    with db.get_conn(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM titles").fetchone()[0] == 1


def test_init_db_refuses_newer_schema(db_path):
    with db.get_conn(db_path) as conn:
        conn.execute("PRAGMA user_version = 99")
    with pytest.raises(db.SchemaVersionError):
        db.init_db(db_path)


# --- Връзка ---------------------------------------------------------------
def test_foreign_keys_are_on(db_path):
    with db.get_conn(db_path) as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_rollback_on_error(db_path):
    with pytest.raises(RuntimeError), db.get_conn(db_path) as conn:
        insert_raw(conn)
        raise RuntimeError("нарочна грешка")
    with db.get_conn(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM titles").fetchone()[0] == 0


def test_connection_is_closed_after_block(db_path):
    with db.get_conn(db_path) as conn:
        pass
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")


# --- CHECK ограничения ----------------------------------------------------
@pytest.mark.parametrize(
    "changes",
    [
        {"kind": "anime"},
        {"rating": 10.5},
        {"rating": -1},
        {"runtime": 0},
        {"title": "   "},
        {"tmdb_id": 0},
        {"vote_count": -5},
        {"genres": "not json"},
        {"genres": '{"a": 1}'},
        {"keywords": "[unclosed"},
    ],
)
def test_check_constraints_reject_bad_rows(db_path, changes):
    with pytest.raises(sqlite3.IntegrityError), db.get_conn(db_path) as conn:
        insert_raw(conn, **changes)


def test_label_status_check(db_path):
    with pytest.raises(sqlite3.IntegrityError), db.get_conn(db_path) as conn:
        title_id = insert_raw(conn)
        conn.execute(
            "INSERT INTO title_labels (title_id, status) VALUES (?, ?)",
            (title_id, "done"),
        )


# --- UNIQUE и външен ключ -------------------------------------------------
def test_unique_tmdb_id_and_kind(db_path):
    with pytest.raises(sqlite3.IntegrityError), db.get_conn(db_path) as conn:
        insert_raw(conn)
        insert_raw(conn)


def test_same_tmdb_id_allowed_for_movie_and_tv(db_path):
    with db.get_conn(db_path) as conn:
        insert_raw(conn, kind="movie")
        insert_raw(conn, kind="tv")
        assert conn.execute("SELECT COUNT(*) FROM titles").fetchone()[0] == 2


def test_label_needs_existing_title(db_path):
    with pytest.raises(sqlite3.IntegrityError), db.get_conn(db_path) as conn:
        conn.execute("INSERT INTO title_labels (title_id) VALUES (?)", (999,))


def test_label_deleted_with_title(db_path):
    with db.get_conn(db_path) as conn:
        title_id = insert_raw(conn)
        conn.execute("INSERT INTO title_labels (title_id) VALUES (?)", (title_id,))
        conn.execute("DELETE FROM titles WHERE id = ?", (title_id,))
        assert conn.execute("SELECT COUNT(*) FROM title_labels").fetchone()[0] == 0


def test_label_defaults(db_path):
    with db.get_conn(db_path) as conn:
        title_id = insert_raw(conn)
        conn.execute("INSERT INTO title_labels (title_id) VALUES (?)", (title_id,))
        row = conn.execute("SELECT * FROM title_labels").fetchone()
        assert row["status"] == "pending"
        assert row["moods"] == "[]"
        assert row["description_bg"] is None
