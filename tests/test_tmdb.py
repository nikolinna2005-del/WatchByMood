"""Тестове за app.tmdb (Части 5 и 6).

Без интернет и без истински токен: заявките минават през
httpx.MockTransport, а чакането се записва, вместо да се чака.
"""

import logging

import httpx
import pytest

from app import config, tmdb

FAKE_TOKEN = "fake-secret-token-xyz"


class Recorder:
    """Пази заявките и паузите, за да ги проверим след това."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
        self.sleeps = []

    def handler(self, request):
        self.requests.append(request)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def sleep(self, seconds):
        self.sleeps.append(seconds)

    def client(self):
        return tmdb.TMDBClient(
            FAKE_TOKEN, transport=httpx.MockTransport(self.handler), sleep=self.sleep
        )

    def waits(self):
        """Само чаканията между опитите (без малката пауза преди заявка)."""
        return [s for s in self.sleeps if s != config.REQUEST_PAUSE]


def ok(data=None):
    return httpx.Response(200, json=data if data is not None else {"ok": True})


def assert_no_token_anywhere(rec, error=None, caplog=None):
    for request in rec.requests:
        assert FAKE_TOKEN not in str(request.url)
        assert request.headers["Authorization"] == f"Bearer {FAKE_TOKEN}"
    if error is not None:
        assert FAKE_TOKEN not in str(error)
    if caplog is not None:
        assert FAKE_TOKEN not in caplog.text


# --- _get: успех и повторни опити ----------------------------------------
def test_success_sends_bearer_header_over_https():
    rec = Recorder([ok({"a": 1})])
    with rec.client() as client:
        assert client._get("/test") == {"a": 1}
    request = rec.requests[0]
    assert request.url.scheme == "https"
    assert request.url.host == "api.themoviedb.org"
    assert_no_token_anywhere(rec)


def test_timeout_is_set():
    rec = Recorder([ok()])
    with rec.client() as client:
        client._get("/test")
    assert rec.requests[0].extensions["timeout"]["read"] == config.REQUEST_TIMEOUT


@pytest.mark.parametrize(
    ("header", "expected_wait"),
    [("2", 2.0), ("1.5", 1.5), ("9999", config.MAX_RETRY_AFTER), ("abc", 1.0)],
)
def test_429_respects_retry_after(header, expected_wait):
    rec = Recorder([httpx.Response(429, headers={"Retry-After": header}), ok()])
    with rec.client() as client:
        assert client._get("/test") == {"ok": True}
    assert len(rec.requests) == 2
    assert rec.waits() == [expected_wait]


def test_500_is_retried_with_growing_wait():
    rec = Recorder([httpx.Response(500), httpx.Response(503), ok()])
    with rec.client() as client:
        assert client._get("/test") == {"ok": True}
    assert len(rec.requests) == 3
    assert rec.waits() == [1.0, 2.0]


def test_network_error_is_retried():
    rec = Recorder([httpx.ConnectError("мрежата падна"), ok()])
    with rec.client() as client:
        assert client._get("/test") == {"ok": True}
    assert len(rec.requests) == 2


def test_attempts_exhausted(caplog):
    caplog.set_level(logging.DEBUG)
    rec = Recorder([httpx.Response(500)] * config.MAX_ATTEMPTS)
    with rec.client() as client, pytest.raises(tmdb.TMDBError) as info:
        client._get("/test")
    assert len(rec.requests) == config.MAX_ATTEMPTS
    assert "5 опита" in str(info.value)
    assert_no_token_anywhere(rec, info.value, caplog)


def test_401_stops_without_retry(caplog):
    caplog.set_level(logging.DEBUG)
    rec = Recorder([httpx.Response(401)])
    with rec.client() as client, pytest.raises(tmdb.TMDBAuthError) as info:
        client._get("/test")
    assert len(rec.requests) == 1
    assert "токенът" in str(info.value)
    assert_no_token_anywhere(rec, info.value, caplog)


def test_404_is_error_without_retry():
    rec = Recorder([httpx.Response(404)])
    with rec.client() as client, pytest.raises(tmdb.TMDBError) as info:
        client._get("/movie/1")
    assert not isinstance(info.value, tmdb.TMDBAuthError)
    assert len(rec.requests) == 1


def test_invalid_json_is_error():
    rec = Recorder([httpx.Response(200, text="<html>не е JSON</html>")])
    with rec.client() as client, pytest.raises(tmdb.TMDBError):
        client._get("/test")


def test_json_list_instead_of_object_is_error():
    rec = Recorder([httpx.Response(200, json=[1, 2, 3])])
    with rec.client() as client, pytest.raises(tmdb.TMDBError):
        client._get("/test")


def test_token_not_in_logs_on_retries(caplog):
    caplog.set_level(logging.DEBUG)
    rec = Recorder([httpx.Response(429), httpx.ConnectError("x"), ok()])
    with rec.client() as client:
        client._get("/test", {"page": 1})
    assert caplog.text  # има предупреждения за повторните опити
    assert_no_token_anywhere(rec, caplog=caplog)


# --- Публични методи ------------------------------------------------------
def test_genre_list_skips_bad_items():
    data = {
        "genres": [{"id": 28, "name": "Action"}, {"id": "x"}, "bad", {"name": "No id"}]
    }
    rec = Recorder([ok(data)])
    with rec.client() as client:
        assert client.genre_list("movie") == {28: "Action"}
    assert rec.requests[0].url.path == "/3/genre/movie/list"
    assert rec.requests[0].url.params["language"] == "en-US"


def test_discover_sends_filters_and_returns_ids():
    data = {
        "results": [{"id": 1}, {"id": "2"}, {"id": True}, {}, {"id": 3}],
        "total_pages": 7,
    }
    rec = Recorder([ok(data)])
    with rec.client() as client:
        assert client.discover("tv", page=2, genre_id=18) == ([1, 3], 7)
    params = rec.requests[0].url.params
    assert params["vote_count.gte"] == "100"
    assert params["vote_average.gte"] == "5.5"
    assert params["include_adult"] == "false"
    assert params["with_genres"] == "18"
    assert params["page"] == "2"


def test_discover_without_results_is_error():
    rec = Recorder([ok({"page": 1})])
    with rec.client() as client, pytest.raises(tmdb.TMDBError):
        client.discover("movie", page=1)


def test_details_uses_one_request_with_append():
    rec = Recorder([ok({"id": 5})])
    with rec.client() as client:
        assert client.details("movie", 5) == {"id": 5}
    assert len(rec.requests) == 1
    assert rec.requests[0].url.params["append_to_response"] == "keywords,release_dates"


def test_unknown_kind_is_rejected():
    rec = Recorder([])
    with rec.client() as client, pytest.raises(ValueError):
        client.details("anime", 1)
