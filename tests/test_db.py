"""Тестове за app.db (Части 3 и 4).

Всички тестове ползват временна база в tmp_path, никога data/.
SQL в този файл има само за проверка на самата схема (CHECK, UNIQUE,
външен ключ); приложението пише в базата само през функциите от app.db.
"""

import sqlite3

import pytest

from app import config, db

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


# --- Част 4: upsert_title и четене -----------------------------------------
def make_title(**changes):
    """Готово за запис заглавие (както го връща parse_details)."""
    title = {
        "tmdb_id": 100,
        "kind": "movie",
        "title": "Inception",
        "overview": "A thief who steals corporate secrets through dream-sharing.",
        "genres": ["action", "scifi"],
        "keywords": ["dream", "heist"],
        "rating": 8.4,
        "vote_count": 30000,
        "popularity": 50.5,
        "runtime": 148,
        "age_rating": "PG-13",
        "year": 2010,
        "poster_path": "/poster.jpg",
    }
    title.update(changes)
    return title


def test_upsert_twice_gives_one_row_and_updates(db_path):
    with db.get_conn(db_path) as conn:
        first_id = db.upsert_title(conn, make_title())
        second_id = db.upsert_title(
            conn, make_title(title="Inception (2010)", rating=8.5)
        )
        assert first_id == second_id
        assert db.count_titles(conn) == 1
        saved = db.get_title(conn, 100, "movie")
        assert saved["title"] == "Inception (2010)"
        assert saved["rating"] == 8.5
        assert saved["genres"] == ["action", "scifi"]


def test_same_tmdb_id_as_movie_and_tv_gives_two_rows(db_path):
    with db.get_conn(db_path) as conn:
        db.upsert_title(conn, make_title(kind="movie"))
        db.upsert_title(conn, make_title(kind="tv"))
        assert db.count_titles(conn) == 2
        assert db.count_titles(conn, "movie") == 1
        assert db.count_titles(conn, "tv") == 1


def test_upsert_creates_pending_label(db_path):
    with db.get_conn(db_path) as conn:
        title_id = db.upsert_title(conn, make_title())
        labels = db.get_labels(conn, title_id)
        assert labels["status"] == "pending"
        assert labels["moods"] == []


def test_reupsert_keeps_filled_labels(db_path):
    with db.get_conn(db_path) as conn:
        title_id = db.upsert_title(conn, make_title())
        db.set_labels(
            conn,
            title_id,
            moods=["tense"],
            suitable_for=["friends"],
            description_bg="Крадец на сънища.",
            status="ok",
        )
    with db.get_conn(db_path) as conn:
        db.upsert_title(conn, make_title(rating=9.0))
        labels = db.get_labels(conn, title_id)
        assert labels == {
            "title_id": title_id,
            "moods": ["tense"],
            "suitable_for": ["friends"],
            "description_bg": "Крадец на сънища.",
            "status": "ok",
        }


def test_sql_injection_title_is_plain_text(db_path):
    evil = "'); DROP TABLE titles;--"
    with db.get_conn(db_path) as conn:
        db.upsert_title(conn, make_title(title=evil))
    with db.get_conn(db_path) as conn:
        assert db.get_title(conn, 100, "movie")["title"] == evil
        assert db.count_titles(conn) == 1


def test_unicode_is_kept(db_path):
    with db.get_conn(db_path) as conn:
        db.upsert_title(conn, make_title(title="Амели", keywords=["Париж", "café"]))
        saved = db.get_title(conn, 100, "movie")
        assert saved["title"] == "Амели"
        assert saved["keywords"] == ["Париж", "café"]


def test_failed_upsert_leaves_nothing_behind(db_path):
    with db.get_conn(db_path) as conn:
        db.upsert_title(conn, make_title(tmdb_id=1))
        with pytest.raises(sqlite3.IntegrityError):
            db.upsert_title(conn, make_title(tmdb_id=2, rating=99))
        # Първото заглавие остава, второто го няма, без "сираци" в етикетите.
        assert db.existing_tmdb_ids(conn, "movie") == {1}
        assert db.get_title(conn, 2, "movie") is None


def test_existing_tmdb_ids_by_kind(db_path):
    with db.get_conn(db_path) as conn:
        db.upsert_title(conn, make_title(tmdb_id=1, kind="movie"))
        db.upsert_title(conn, make_title(tmdb_id=2, kind="movie"))
        db.upsert_title(conn, make_title(tmdb_id=3, kind="tv"))
        assert db.existing_tmdb_ids(conn, "movie") == {1, 2}
        assert db.existing_tmdb_ids(conn, "tv") == {3}


def test_upsert_is_committed_by_get_conn(db_path):
    with db.get_conn(db_path) as conn:
        db.upsert_title(conn, make_title())
    with db.get_conn(db_path) as conn:
        assert db.count_titles(conn) == 1


def test_upsert_rolled_back_with_outer_error(db_path):
    with pytest.raises(RuntimeError), db.get_conn(db_path) as conn:
        db.upsert_title(conn, make_title())
        raise RuntimeError("нарочна грешка")
    with db.get_conn(db_path) as conn:
        assert db.count_titles(conn) == 0


# --- Част 8: catalog_stats ------------------------------------------------
def test_catalog_stats_on_healthy_db(db_path):
    with db.get_conn(db_path) as conn:
        db.upsert_title(conn, make_title(tmdb_id=1, kind="movie", genres=["drama"]))
        db.upsert_title(
            conn,
            make_title(
                tmdb_id=2, kind="tv", genres=["drama", "crime"], age_rating=None
            ),
        )
        stats = db.catalog_stats(conn)
    assert stats["integrity_check"] == ["ok"]
    assert stats["foreign_key_check"] == []
    assert stats["by_kind"] == {"movie": 1, "tv": 1}
    assert stats["by_genre"] == {"movie": {"drama": 1}, "tv": {"drama": 1, "crime": 1}}
    assert stats["duplicates"] == 0
    assert stats["empty_overviews"] == 0
    assert stats["titles_without_labels"] == 0
    assert stats["no_age_rating"] == {"tv": 1}
    assert stats["runtime"]["movie"] == {"min": 148, "avg": 148.0, "max": 148}


def test_catalog_stats_finds_title_without_label(db_path):
    with db.get_conn(db_path) as conn:
        insert_raw(conn)  # директно, без ред в title_labels
        assert db.catalog_stats(conn)["titles_without_labels"] == 1


# --- Поправка 4: moods и suitable_for са само JSON масиви -----------------
# Таблицата така, както я създаваше версия 1 на схемата.
OLD_LABELS_TABLE = """
CREATE TABLE title_labels (
    title_id       INTEGER PRIMARY KEY REFERENCES titles (id) ON DELETE CASCADE,
    moods          TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(moods)),
    suitable_for   TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(suitable_for)),
    description_bg TEXT,
    status         TEXT NOT NULL DEFAULT 'pending'
                   CHECK (status IN ('pending', 'ok', 'fallback'))
)
"""


def make_v1_db(db_path, moods):
    """Връща тестовата база към версия 1 с едно заглавие и етикет."""
    with db.get_conn(db_path) as conn:
        conn.execute("DROP TABLE title_labels")
        conn.execute(OLD_LABELS_TABLE)
        title_id = insert_raw(conn)
        conn.execute(
            "INSERT INTO title_labels VALUES (?, ?, ?, ?, ?)",
            (title_id, moods, '["friends"]', "Описание", "ok"),
        )
        conn.execute("PRAGMA user_version = 1")
    return title_id


@pytest.mark.parametrize("column", ["moods", "suitable_for"])
@pytest.mark.parametrize(
    "value", ['{"tense": true}', '"tense"', "5", "null", "not json"]
)
def test_labels_must_be_json_arrays(db_path, column, value):
    row = {"moods": "[]", "suitable_for": "[]", column: value}
    with pytest.raises(sqlite3.IntegrityError), db.get_conn(db_path) as conn:
        row["title_id"] = insert_raw(conn)
        conn.execute(
            "INSERT INTO title_labels (title_id, moods, suitable_for) "
            "VALUES (:title_id, :moods, :suitable_for)",
            row,
        )


def test_migration_from_v1_keeps_labels_and_adds_check(db_path):
    title_id = make_v1_db(db_path, '["tense"]')
    db.init_db(db_path)
    with db.get_conn(db_path) as conn:
        assert db.schema_version(conn) == db.SCHEMA_VERSION
        assert db.get_labels(conn, title_id) == {
            "title_id": title_id,
            "moods": ["tense"],
            "suitable_for": ["friends"],
            "description_bg": "Описание",
            "status": "ok",
        }
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE title_labels SET moods = ?", ('{"a": 1}',))
        # ON DELETE CASCADE работи и след миграцията.
        conn.execute("DELETE FROM titles WHERE id = ?", (title_id,))
        assert db.get_labels(conn, title_id) is None


def test_failed_migration_leaves_db_unchanged(db_path):
    title_id = make_v1_db(db_path, '{"tense": true}')
    with pytest.raises(db.SchemaVersionError, match="не е променена"):
        db.init_db(db_path)
    with db.get_conn(db_path) as conn:
        assert db.schema_version(conn) == 1
        assert db.get_labels(conn, title_id)["moods"] == {"tense": True}


# --- Поправка 12: проверка на входа преди запис ---------------------------
@pytest.mark.parametrize("column", ["genres", "keywords"])
@pytest.mark.parametrize("bad", ["drama", {"drama": 1}, 5, ["drama", 5], [None]])
def test_upsert_rejects_non_text_lists(db_path, column, bad):
    with db.get_conn(db_path) as conn:
        with pytest.raises(TypeError, match=column):
            db.upsert_title(conn, make_title(**{column: bad}))
        assert db.count_titles(conn) == 0


def test_upsert_treats_missing_lists_as_empty(db_path):
    with db.get_conn(db_path) as conn:
        db.upsert_title(conn, make_title(genres=None, keywords=None))
        saved = db.get_title(conn, 100, "movie")
        assert (saved["genres"], saved["keywords"]) == ([], [])


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"moods": "tense"}, TypeError),
        ({"moods": {"tense": True}}, TypeError),
        ({"suitable_for": [1]}, TypeError),
        ({"description_bg": 5}, TypeError),
        ({"status": "done"}, ValueError),
        ({"status": None}, ValueError),
    ],
)
def test_set_labels_rejects_bad_input_and_keeps_old(db_path, changes, error):
    good = {
        "moods": ["calm"],
        "suitable_for": [],
        "description_bg": "Т",
        "status": "ok",
    }
    with db.get_conn(db_path) as conn:
        title_id = db.upsert_title(conn, make_title())
        db.set_labels(conn, title_id, **good)
        with pytest.raises(error):
            db.set_labels(conn, title_id, **{**good, **changes})
        assert db.get_labels(conn, title_id) == {"title_id": title_id, **good}


def test_all_config_statuses_are_allowed_by_schema(db_path):
    # Пази config.LABEL_STATUSES и CHECK в базата да не се разминат.
    with db.get_conn(db_path) as conn:
        title_id = db.upsert_title(conn, make_title())
        for status in config.LABEL_STATUSES:
            db.set_labels(
                conn,
                title_id,
                moods=[],
                suitable_for=[],
                description_bg=None,
                status=status,
            )
            assert db.get_labels(conn, title_id)["status"] == status
