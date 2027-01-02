"""Тестове за помощния скрипт explore_tmdb.py (без истински TMDB)."""

import json

import httpx
import pytest

import explore_tmdb
from app.tmdb import TMDBError


@pytest.fixture(autouse=True)
def _no_pause(monkeypatch):
    """Без истинско чакане между заявките."""
    monkeypatch.setattr(explore_tmdb.time, "sleep", lambda seconds: None)


def make_client(genres, discover, details):
    """Клиент, който връща подадените отговори според пътя."""

    def handler(request):
        path = request.url.path
        if "/genre/" in path:
            return httpx.Response(200, json=genres)
        if "/discover/" in path:
            return httpx.Response(200, json=discover)
        return details(path)

    return httpx.Client(base_url="https://test", transport=httpx.MockTransport(handler))


@pytest.mark.parametrize(
    "discover", [{}, {"results": []}, {"results": None}, {"results": ["x"]}]
)
def test_empty_or_broken_discover_does_not_crash(tmp_path, capsys, discover):
    client = make_client({"genres": None}, discover, None)
    explore_tmdb.explore_kind(client, "movie", tmp_path)
    assert "Няма заглавия" in capsys.readouterr().out


@pytest.mark.parametrize("kind", ["movie", "tv"])
def test_wrong_types_in_details_do_not_crash(tmp_path, kind):
    broken = {
        "genres": "Drama",
        "keywords": [],
        "release_dates": {"results": ["x", {"iso_3166_1": "US", "release_dates": 5}]},
        "content_ratings": "x",
        "last_episode_to_air": "x",
        "overview": 5,
    }
    client = make_client(
        {"genres": [{"name": "Drama"}, "x", {}]},
        {"results": [{"id": 1}]},
        lambda path: httpx.Response(200, json=broken),
    )
    explore_tmdb.explore_kind(client, kind, tmp_path)
    row = json.loads((tmp_path / f"{kind}_sample.json").read_text(encoding="utf-8"))[0]
    assert row["genres"] == []
    assert row["keywords"] == 0
    assert row["age_rating"] is None


def test_one_failed_title_is_skipped(tmp_path, capsys):
    def details(path):
        if path.endswith("/1"):
            return httpx.Response(404)
        return httpx.Response(200, json={"id": 2, "title": "Good"})

    client = make_client({"genres": []}, {"results": [{"id": 1}, {"id": 2}]}, details)
    explore_tmdb.explore_kind(client, "movie", tmp_path)
    assert "пропуснато" in capsys.readouterr().out
    rows = json.loads((tmp_path / "movie_sample.json").read_text(encoding="utf-8"))
    assert [row["title"] for row in rows] == ["Good"]


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(302),
        httpx.Response(200, text="<html>"),
        httpx.Response(200, json=[1]),
    ],
)
def test_get_turns_bad_responses_into_tmdb_error(response):
    client = httpx.Client(
        base_url="https://test", transport=httpx.MockTransport(lambda request: response)
    )
    with pytest.raises(TMDBError):
        explore_tmdb.get(client, "/x")
