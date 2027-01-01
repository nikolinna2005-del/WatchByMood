"""Тестове за app.config (Част 2)."""

import os

import pytest

from app import config

FAKE_TOKEN = "fake-test-token-123"


# --- Токен ----------------------------------------------------------------
def test_token_from_env_file(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(f"TMDB_TOKEN={FAKE_TOKEN}\n", encoding="utf-8")
    assert config.get_tmdb_token(env_file) == FAKE_TOKEN


def test_reading_env_file_does_not_leak_into_environment(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(f"TMDB_TOKEN={FAKE_TOKEN}\n", encoding="utf-8")
    config.get_tmdb_token(env_file)
    assert "TMDB_TOKEN" not in os.environ


def test_environment_wins_over_env_file(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("TMDB_TOKEN=from-file\n", encoding="utf-8")
    monkeypatch.setenv("TMDB_TOKEN", FAKE_TOKEN)
    assert config.get_tmdb_token(env_file) == FAKE_TOKEN


def test_token_from_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("TMDB_TOKEN", FAKE_TOKEN)
    assert config.get_tmdb_token(tmp_path / "missing.env") == FAKE_TOKEN


def test_token_spaces_are_trimmed(tmp_path, monkeypatch):
    monkeypatch.setenv("TMDB_TOKEN", f"  {FAKE_TOKEN}  ")
    assert config.get_tmdb_token(tmp_path / "missing.env") == FAKE_TOKEN


def test_missing_token_raises_clear_error(tmp_path):
    with pytest.raises(config.MissingTokenError, match="TMDB_TOKEN"):
        config.get_tmdb_token(tmp_path / "missing.env")


@pytest.mark.parametrize("content", ["TMDB_TOKEN=\n", "TMDB_TOKEN=   \n", ""])
def test_empty_token_raises(tmp_path, content):
    env_file = tmp_path / ".env"
    env_file.write_text(content, encoding="utf-8")
    with pytest.raises(config.MissingTokenError):
        config.get_tmdb_token(env_file)


def test_env_example_has_only_empty_token():
    text = (config.BASE_DIR / ".env.example").read_text(encoding="utf-8")
    assert text.strip() == "TMDB_TOKEN="


# --- Пътища ---------------------------------------------------------------
def test_paths_point_inside_project():
    assert (config.BASE_DIR / "pytest.ini").is_file()
    assert config.DATA_DIR == config.BASE_DIR / "data"
    assert config.DB_PATH.parent == config.DATA_DIR
    assert config.REPORT_PATH == config.DATA_DIR / "catalog_report.json"
    assert config.ENV_PATH == config.BASE_DIR / ".env"


# --- TMDB и прагове -------------------------------------------------------
def test_tmdb_settings():
    assert config.TMDB_BASE_URL == "https://api.themoviedb.org/3"
    assert config.LANGUAGE == "en-US"
    assert config.INCLUDE_ADULT is False
    assert config.REQUEST_TIMEOUT > 0
    assert config.REQUEST_PAUSE > 0
    assert config.MAX_ATTEMPTS == 5
    assert 0 < config.MAX_RETRY_AFTER <= 60


def test_targets_and_discover_thresholds():
    assert config.KINDS == ("movie", "tv")
    assert config.TARGET_MOVIES == 1500
    assert config.TARGET_TV == 1500
    assert config.PAGES_PER_GENRE == 20
    assert config.CANDIDATE_MULTIPLIER == pytest.approx(1.3)
    assert config.DISCOVER_MIN_VOTES == {"movie": 200, "tv": 100}
    assert config.DISCOVER_MIN_RATING == 5.5


def test_reject_thresholds_and_order():
    assert config.MIN_OVERVIEW_LENGTH == 40
    assert config.MAX_RUNTIME == 400
    assert config.MIN_VOTE_COUNT == 50
    assert config.KEYWORDS_LIMIT == 20
    assert config.AGE_RATING_COUNTRY == "US"
    assert config.REJECT_REASONS == (
        "adult",
        "no_title",
        "no_overview",
        "no_runtime",
        "too_long",
        "no_genre",
        "few_votes",
    )


# --- Жанрове --------------------------------------------------------------
@pytest.mark.parametrize(
    ("tmdb_name", "ours"),
    [
        ("Action", ("action",)),
        ("Science Fiction", ("scifi",)),
        ("Action & Adventure", ("action", "adventure")),
        ("Sci-Fi & Fantasy", ("scifi", "fantasy")),
    ],
)
def test_genre_map_examples(tmdb_name, ours):
    assert config.GENRE_MAP[tmdb_name] == ours


def test_genre_map_has_exactly_16_tmdb_genres():
    assert len(config.GENRE_MAP) == 16
    # Жанрове, които не са в заданието, не се разпознават.
    for ignored in ("Western", "War", "Music", "History", "Kids", "Reality"):
        assert ignored not in config.GENRE_MAP


def test_our_genres_unique_and_complete():
    assert config.OUR_GENRES == (
        "action",
        "adventure",
        "animation",
        "comedy",
        "crime",
        "documentary",
        "drama",
        "family",
        "fantasy",
        "horror",
        "mystery",
        "romance",
        "scifi",
        "thriller",
    )
    for ours in config.GENRE_MAP.values():
        assert set(ours) <= set(config.OUR_GENRES)


def test_catalog_json_path():
    assert config.CATALOG_JSON_PATH == config.DATA_DIR / "catalog.json"
