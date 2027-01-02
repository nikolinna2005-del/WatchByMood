"""Тестове за scripts.load_catalog (Част 7).

С фалшив клиент вместо TMDB и с временна база в tmp_path.
"""

import json
import logging

import pytest

from app import db
from app.tmdb import TMDBAuthError, TMDBError
from scripts import load_catalog

OVERVIEW = "A perfectly long overview that easily passes the forty character rule."


class FakeClient:
    """Фалшив TMDB клиент: жанрове, страници и детайли от речници."""

    def __init__(self, pages=None, bad=(), short=(), auth_fail=(), interrupt=()):
        # pages: {(genre_id, page): [ids]}
        self.pages = pages or {
            (1, 1): [1, 2, 3],
            (2, 1): [3, 4, 5],
            (1, 2): [6, 7],
            (2, 2): [8, 9],
        }
        self.bad, self.short = set(bad), set(short)
        self.auth_fail, self.interrupt = set(auth_fail), set(interrupt)
        self.discover_calls = []
        self.details_calls = []

    def genre_list(self, kind):
        return {1: "Action", 2: "Drama", 99: "Western"}

    def discover(self, kind, page, genre_id=None):
        self.discover_calls.append((kind, page, genre_id))
        total = (
            max(p for (g, p) in self.pages if g == genre_id)
            if genre_id in (1, 2)
            else 0
        )
        return list(self.pages.get((genre_id, page), [])), total

    def details(self, kind, tmdb_id):
        self.details_calls.append((kind, tmdb_id))
        if tmdb_id in self.auth_fail:
            raise TMDBAuthError("401")
        if tmdb_id in self.interrupt:
            raise KeyboardInterrupt
        if tmdb_id in self.bad:
            raise TMDBError("HTTP 500")
        return {
            "id": tmdb_id,
            "title": f"Movie {tmdb_id}",
            "name": f"Show {tmdb_id}",
            "overview": "short" if tmdb_id in self.short else OVERVIEW,
            "genres": [{"name": "Drama"}],
            "vote_average": 7.0,
            "vote_count": 500,
            "runtime": 100,
            "last_episode_to_air": {"runtime": 45},
        }


@pytest.fixture
def paths(tmp_path):
    return tmp_path / "test.db", tmp_path / "report.json"


def run(client, paths, movies=3, tv=2, pages=2):
    db_path, report_path = paths
    return load_catalog.run(
        client, db_path, {"movie": movies, "tv": tv}, pages, report_path
    )


def counts(paths):
    with db.get_conn(paths[0]) as conn:
        return db.count_titles(conn, "movie"), db.count_titles(conn, "tv")


# --- collect_candidate_ids ------------------------------------------------
def test_candidates_round_robin_without_duplicates():
    client = FakeClient()
    ids = load_catalog.collect_candidate_ids(client, "movie", 100, 2, set())
    assert ids == [1, 2, 3, 4, 5, 6, 7, 8, 9]
    # Western (99) няма съответствие при нас и не се търси.
    assert all(genre != 99 for _, _, genre in client.discover_calls)
    # Първо стр. 1 на всички жанрове, после стр. 2.
    assert [(p, g) for _, p, g in client.discover_calls] == [
        (1, 1),
        (1, 2),
        (2, 1),
        (2, 2),
    ]


def test_candidates_stop_at_about_30_percent_more():
    ids = load_catalog.collect_candidate_ids(FakeClient(), "movie", 3, 2, set())
    assert len(ids) == 4  # ceil(3 * 1.3)


def test_candidates_skip_existing_and_respect_total_pages():
    client = FakeClient(pages={(1, 1): [1, 2], (2, 1): [3]})
    ids = load_catalog.collect_candidate_ids(client, "movie", 100, 5, {2})
    assert ids == [1, 3]
    assert len(client.discover_calls) == 2  # няма заявки след последната страница


def test_candidates_continue_after_discover_error():
    client = FakeClient()
    original = client.discover

    def flaky(kind, page, genre_id=None):
        if (page, genre_id) == (1, 1):
            raise TMDBError("HTTP 500")
        return original(kind, page, genre_id)

    client.discover = flaky
    ids = load_catalog.collect_candidate_ids(client, "movie", 100, 1, set())
    assert ids == [3, 4, 5]


# --- run / load_kind ------------------------------------------------------
def test_run_reaches_targets_and_writes_report(paths):
    report = run(FakeClient(), paths)
    assert counts(paths) == (3, 2)
    saved = json.loads(paths[1].read_text(encoding="utf-8"))
    assert saved["interrupted"] is False
    assert saved["kinds"]["movie"]["added"] == 3
    assert saved["kinds"]["tv"]["after"] == 2
    assert report["kinds"]["movie"]["rejected"]["no_overview"] == 0


def test_second_run_does_not_duplicate_and_keeps_labels(paths):
    run(FakeClient(), paths)
    with db.get_conn(paths[0]) as conn:
        title_id = db.get_title(conn, 1, "movie")["id"]
        db.set_labels(
            conn,
            title_id,
            moods=["calm"],
            suitable_for=["alone"],
            description_bg="Тест",
            status="ok",
        )
    client = FakeClient()
    report = run(client, paths)
    assert counts(paths) == (3, 2)
    assert report["kinds"]["movie"]["added"] == 0
    assert client.details_calls == []  # нищо не се тегли наново
    with db.get_conn(paths[0]) as conn:
        assert db.get_labels(conn, title_id)["status"] == "ok"


def test_higher_target_adds_only_missing(paths):
    run(FakeClient(), paths, movies=2, tv=1)
    client = FakeClient()
    run(client, paths, movies=4, tv=1)
    assert counts(paths) == (4, 1)
    assert {i for k, i in client.details_calls if k == "movie"}.isdisjoint({1, 2})


def test_error_in_one_title_does_not_stop_others(paths, caplog):
    report = run(FakeClient(bad={2}), paths)
    assert counts(paths) == (3, 2)
    assert report["kinds"]["movie"]["errors"] == 1
    assert "пропуснато" in caplog.text


def test_rejected_titles_are_counted(paths):
    report = run(FakeClient(short={1}), paths, movies=3)
    assert report["kinds"]["movie"]["rejected"]["no_overview"] == 1
    assert counts(paths)[0] == 3  # 4 кандидата (ceil(3 * 1.3)), 1 отхвърлен


def test_too_many_rejected_warns_target_not_reached(paths, caplog):
    # По заданието кандидатите са около 30 % над целта: при цел 3 -> 4.
    # Ако отпаднат 2 от 4, целта не се достига и има предупреждение.
    caplog.set_level(logging.WARNING)
    report = run(FakeClient(short={1, 2}), paths, movies=3)
    assert report["kinds"]["movie"]["rejected"]["no_overview"] == 2
    assert counts(paths)[0] == 2
    assert "целта не е достигната" in caplog.text


def test_shortage_warning(paths, caplog):
    caplog.set_level(logging.WARNING)
    report = run(FakeClient(), paths, movies=50, tv=1)
    assert report["kinds"]["movie"]["shortage"] is True
    assert "недостиг" in caplog.text
    assert counts(paths)[0] == 9  # колкото кандидати има


def test_auth_error_stops_everything(paths):
    with pytest.raises(TMDBAuthError):
        run(FakeClient(auth_fail={2}), paths)
    assert counts(paths) == (1, 0)


def test_ctrl_c_keeps_progress_and_resumes(paths):
    with pytest.raises(KeyboardInterrupt):
        run(FakeClient(interrupt={3}), paths)
    assert counts(paths) == (2, 0)
    saved = json.loads(paths[1].read_text(encoding="utf-8"))
    assert saved["interrupted"] is True
    run(FakeClient(), paths)
    assert counts(paths) == (3, 2)


# --- Аргументи и main -----------------------------------------------------
def test_default_args():
    args = load_catalog.parse_args([])
    assert (args.movies, args.tv, args.pages) == (1500, 1500, 20)


def test_custom_args():
    args = load_catalog.parse_args(["--movies", "50", "--tv", "40", "--pages", "2"])
    assert (args.movies, args.tv, args.pages) == (50, 40, 2)


@pytest.mark.parametrize("bad", [["--pages", "0"], ["--movies", "-1"], ["--tv", "abc"]])
def test_only_positive_numbers(bad):
    with pytest.raises(SystemExit):
        load_catalog.parse_args(bad)


def test_main_without_token_stops_with_clear_message(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(load_catalog.config, "ENV_PATH", tmp_path / "missing.env")
    monkeypatch.setattr(
        load_catalog.config.get_tmdb_token, "__defaults__", (tmp_path / "missing.env",)
    )
    assert load_catalog.main([]) == 2
    assert "TMDB_TOKEN" in caplog.text


def test_check_catalog_on_loaded_db(paths, capsys):
    run(FakeClient(), paths)
    assert load_catalog.check_catalog(paths[0]) == 0
    assert '"integrity_check"' in capsys.readouterr().out


def test_check_flag_needs_no_token(monkeypatch, tmp_path):
    monkeypatch.setattr(load_catalog.config, "DB_PATH", tmp_path / "empty.db")
    assert load_catalog.main(["--check"]) == 0


# --- Износ и внос в JSON --------------------------------------------------
def test_export_writes_sorted_json_with_attribution(paths, tmp_path):
    run(FakeClient(), paths)
    out = tmp_path / "catalog.json"
    assert load_catalog.export_catalog(paths[0], out) == 5
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["count"] == 5
    assert "not endorsed or certified by TMDB" in data["attribution"]
    keys = [(t["kind"], t["tmdb_id"]) for t in data["titles"]]
    assert keys == sorted(keys)
    assert "id" not in data["titles"][0]  # локалното id не се изнася
    assert data["titles"][0]["genres"] == ["drama"]


def test_export_then_import_rebuilds_same_catalog(paths, tmp_path):
    run(FakeClient(), paths)
    out = tmp_path / "catalog.json"
    load_catalog.export_catalog(paths[0], out)
    new_db = tmp_path / "rebuilt.db"
    stats = load_catalog.import_catalog(new_db, out)
    assert stats == {"added_or_updated": 5, "skipped": 0}
    with db.get_conn(paths[0]) as a, db.get_conn(new_db) as b:
        assert db.all_titles(a) == db.all_titles(b)
        assert db.catalog_stats(b)["titles_without_labels"] == 0


def test_import_skips_bad_records(tmp_path):
    good = {
        "tmdb_id": 1,
        "kind": "movie",
        "title": "Good",
        "overview": OVERVIEW,
        "genres": ["drama"],
        "keywords": [],
        "rating": 7.0,
        "vote_count": 100,
        "popularity": 1.0,
        "runtime": 90,
    }
    items = [
        good,
        "not a dict",
        {**good, "tmdb_id": 2, "kind": "anime"},
        {**good, "tmdb_id": 3, "runtime": None},
        {**good, "tmdb_id": 4, "rating": 50},
        {**good, "tmdb_id": 5, "title": "'); DROP TABLE titles;--"},
    ]
    src = tmp_path / "catalog.json"
    src.write_text(json.dumps({"titles": items}), encoding="utf-8")
    stats = load_catalog.import_catalog(tmp_path / "x.db", src)
    assert stats == {"added_or_updated": 2, "skipped": 4}


def test_import_rejects_file_without_titles(tmp_path):
    src = tmp_path / "catalog.json"
    src.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(TypeError):
        load_catalog.import_catalog(tmp_path / "x.db", src)


def test_main_import_missing_file_gives_clear_error(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(load_catalog.config, "DB_PATH", tmp_path / "x.db")
    monkeypatch.setattr(
        load_catalog.config, "CATALOG_JSON_PATH", tmp_path / "missing.json"
    )
    assert load_catalog.main(["--import-json"]) == 2
    assert "невъзможен" in caplog.text


# --- Поправка 1: огромно число в едно заглавие не спира зареждането -------
def test_overflow_in_one_title_does_not_stop_others(paths, monkeypatch):
    client = FakeClient()
    original = client.details

    def details(kind, tmdb_id):
        data = original(kind, tmdb_id)
        if tmdb_id == 2:
            data["vote_count"] = 10**1000
        return data

    client.details = details
    # Симулираме и препълване при запис, за да проверим защитата в load_kind.
    real_upsert = load_catalog.db.upsert_title

    def upsert(conn, title):
        if title["tmdb_id"] == 3:
            raise OverflowError("Python int too large to convert to SQLite INTEGER")
        return real_upsert(conn, title)

    monkeypatch.setattr(load_catalog.db, "upsert_title", upsert)
    report = run(client, paths, movies=3, tv=1)
    movie = report["kinds"]["movie"]
    # 4 кандидата: 1 записан, 2 с огромен vote_count -> 0 гласа -> few_votes,
    # 3 с препълване при запис -> грешка, 4 записан. Зареждането продължава.
    assert movie["rejected"]["few_votes"] == 1
    assert movie["errors"] == 1
    assert counts(paths)[0] == 2


def test_import_skips_record_with_huge_number(tmp_path):
    item = {
        "tmdb_id": 1,
        "kind": "movie",
        "title": "Huge",
        "overview": OVERVIEW,
        "genres": ["drama"],
        "keywords": [],
        "rating": 7.0,
        "vote_count": 10**30,
        "popularity": 1.0,
        "runtime": 90,
    }
    src = tmp_path / "catalog.json"
    src.write_text(json.dumps({"titles": [item]}), encoding="utf-8")
    assert load_catalog.import_catalog(tmp_path / "x.db", src) == {
        "added_or_updated": 0,
        "skipped": 1,
    }


# --- Поправка 8: отчет има и при грешка в самото начало -------------------
def test_report_is_written_when_init_db_fails(paths):
    with db.get_conn(paths[0]) as conn:
        conn.execute("PRAGMA user_version = 99")  # база от бъдеща версия
    with pytest.raises(db.SchemaVersionError):
        run(FakeClient(), paths)
    saved = json.loads(paths[1].read_text(encoding="utf-8"))
    assert saved["error"].startswith("SchemaVersionError")
    assert saved["finished_at"] is not None
    assert saved["kinds"] == {}


def test_report_is_written_on_ctrl_c_during_init_db(paths, monkeypatch):
    def interrupted(db_path):
        raise KeyboardInterrupt

    monkeypatch.setattr(load_catalog.db, "init_db", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run(FakeClient(), paths)
    saved = json.loads(paths[1].read_text(encoding="utf-8"))
    assert saved["interrupted"] is True
    assert saved["error"] is None


def test_report_failure_does_not_hide_real_error(paths, monkeypatch, caplog):
    def no_space(report, report_path):
        raise OSError("няма място на диска")

    monkeypatch.setattr(load_catalog, "write_report", no_space)
    with pytest.raises(TMDBAuthError):  # истинската причина, а не OSError
        run(FakeClient(auth_fail={1}), paths)
    assert "няма място" in caplog.text


def test_main_reports_database_problem_clearly(paths, monkeypatch, caplog):
    with db.get_conn(paths[0]) as conn:
        conn.execute("PRAGMA user_version = 99")
    monkeypatch.setenv("TMDB_TOKEN", "fake-token")
    monkeypatch.setattr(load_catalog.config, "DB_PATH", paths[0])
    monkeypatch.setattr(load_catalog.config, "REPORT_PATH", paths[1])
    assert load_catalog.main([]) == 3
    assert "Проблем с базата" in caplog.text
    assert "fake-token" not in caplog.text + paths[1].read_text(encoding="utf-8")


# --- Поправка 12: запис с грешни типове не отменя целия внос --------------
def test_import_skips_records_with_wrong_types(paths, tmp_path):
    run(FakeClient(), paths, movies=3, tv=1)
    out = tmp_path / "catalog.json"
    load_catalog.export_catalog(paths[0], out)
    data = json.loads(out.read_text(encoding="utf-8"))
    data["titles"][0]["overview"] = 5
    data["titles"][1]["genres"] = "drama"
    out.write_text(json.dumps(data), encoding="utf-8")
    stats = load_catalog.import_catalog(tmp_path / "new.db", out)
    assert stats == {"added_or_updated": 2, "skipped": 2}
