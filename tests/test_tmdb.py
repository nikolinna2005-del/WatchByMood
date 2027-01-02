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


# =========================================================================
# Част 6: обработка на данните
# =========================================================================
OVERVIEW = "Beloved heroes from three distinct universes are set on a collision course."


def movie_details(**changes):
    """Отговор за филм, оформен като истинския от TMDB."""
    data = {
        "adult": False,
        "id": 27205,
        "title": "Inception",
        "overview": OVERVIEW,
        "genres": [
            {"id": 28, "name": "Action"},
            {"id": 878, "name": "Science Fiction"},
            {"id": 10752, "name": "War"},
        ],
        "keywords": {
            "keywords": [{"id": 1, "name": "dream"}, {"id": 2, "name": "heist"}]
        },
        "vote_average": 8.4,
        "vote_count": 37000,
        "popularity": 80.5,
        "runtime": 148,
        "release_date": "2010-07-15",
        "poster_path": "/p.jpg",
        "release_dates": {
            "results": [
                {"iso_3166_1": "BG", "release_dates": [{"certification": "C"}]},
                {
                    "iso_3166_1": "US",
                    "release_dates": [
                        {"certification": ""},
                        {"certification": "PG-13"},
                    ],
                },
            ]
        },
    }
    data.update(changes)
    return data


def tv_details(**changes):
    """Отговор за сериал, оформен като истинския от TMDB."""
    data = {
        "adult": False,
        "id": 1399,
        "name": "Game of Thrones",
        "overview": OVERVIEW,
        "genres": [
            {"id": 10765, "name": "Sci-Fi & Fantasy"},
            {"id": 18, "name": "Drama"},
            {"id": 10759, "name": "Action & Adventure"},
        ],
        "keywords": {"results": [{"id": 1, "name": "dragon"}]},
        "vote_average": 8.5,
        "vote_count": 25000,
        "popularity": 300.0,
        "episode_run_time": [],
        "last_episode_to_air": {"runtime": 80},
        "first_air_date": "2011-04-17",
        "poster_path": "/got.jpg",
        "content_ratings": {
            "results": [
                {"iso_3166_1": "DE", "rating": "16"},
                {"iso_3166_1": "US", "rating": "TV-MA"},
            ]
        },
    }
    data.update(changes)
    return data


# --- map_genres -----------------------------------------------------------
def test_map_genres_order_unique_and_ignored():
    names = ["Action & Adventure", "Action", "Western", "Sci-Fi & Fantasy", "Drama", 5]
    assert tmdb.map_genres(names) == [
        "action",
        "adventure",
        "scifi",
        "fantasy",
        "drama",
    ]


def test_map_genres_bad_input():
    assert tmdb.map_genres(None) == []
    assert tmdb.map_genres("Action") == []


# --- Филм и сериал --------------------------------------------------------
def test_parse_movie():
    parsed = tmdb.parse_details("movie", movie_details())
    assert parsed == {
        "tmdb_id": 27205,
        "kind": "movie",
        "title": "Inception",
        "overview": OVERVIEW,
        "genres": ["action", "scifi"],
        "keywords": ["dream", "heist"],
        "rating": 8.4,
        "vote_count": 37000,
        "popularity": 80.5,
        "runtime": 148,
        "age_rating": "PG-13",
        "year": 2010,
        "poster_path": "/p.jpg",
        "adult": False,
    }
    assert tmdb.reject_reason(parsed) is None


def test_parse_tv_uses_last_episode_when_run_time_empty():
    parsed = tmdb.parse_details("tv", tv_details())
    assert parsed["title"] == "Game of Thrones"
    assert parsed["runtime"] == 80
    assert parsed["age_rating"] == "TV-MA"
    assert parsed["genres"] == ["scifi", "fantasy", "drama", "action", "adventure"]
    assert parsed["keywords"] == ["dragon"]
    assert parsed["year"] == 2011
    assert tmdb.reject_reason(parsed) is None


def test_tv_runtime_average_without_zeros():
    details = tv_details(
        episode_run_time=[0, 40, 51], last_episode_to_air={"runtime": 99}
    )
    assert tmdb.runtime_minutes("tv", details) == 46  # (40 + 51) / 2 = 45.5 -> 46


def test_tv_runtime_missing_everywhere():
    details = tv_details(episode_run_time=[0], last_episode_to_air=None)
    assert tmdb.runtime_minutes("tv", details) is None


def test_age_rating_missing_us_is_none():
    details = movie_details(release_dates={"results": [{"iso_3166_1": "BG"}]})
    assert tmdb.age_rating("movie", details) is None
    assert tmdb.age_rating("tv", tv_details(content_ratings={})) is None


def test_keywords_limited_to_20_without_duplicates():
    words = [{"name": f"w{i}"} for i in range(30)] + [{"name": "w0"}]
    parsed = tmdb.parse_details("movie", movie_details(keywords={"keywords": words}))
    assert parsed["keywords"] == [f"w{i}" for i in range(20)]


# --- Липсващи и грешни полета ---------------------------------------------
def test_missing_fields_become_empty_values():
    parsed = tmdb.parse_details("movie", {"id": 7})
    assert parsed["title"] == ""
    assert parsed["overview"] == ""
    assert parsed["genres"] == []
    assert parsed["keywords"] == []
    assert parsed["rating"] == 0.0
    assert parsed["vote_count"] == 0
    assert parsed["runtime"] is None
    assert parsed["age_rating"] is None
    assert parsed["year"] is None
    assert parsed["poster_path"] is None


def test_wrong_types_do_not_crash():
    details = movie_details(
        title=123,
        genres="Action",
        keywords={"keywords": None},
        vote_average="9.9",
        vote_count=True,
        runtime="148",
        release_date="unknown",
        release_dates=[],
        poster_path=42,
        adult="yes",
    )
    parsed = tmdb.parse_details("movie", details)
    assert parsed["title"] == ""
    assert parsed["genres"] == []
    assert parsed["rating"] == 0.0
    assert parsed["vote_count"] == 0
    assert parsed["runtime"] is None
    assert parsed["year"] is None
    assert parsed["poster_path"] is None
    assert parsed["adult"] is False  # само истинско True означава adult


def test_rating_is_clamped_to_0_10():
    assert tmdb.parse_details("movie", movie_details(vote_average=11))["rating"] == 10.0
    assert tmdb.parse_details("movie", movie_details(vote_average=-3))["rating"] == 0.0


@pytest.mark.parametrize(
    "bad", [None, [], "text", {"id": "5"}, {"id": 0}, {"id": True}]
)
def test_parse_details_rejects_bad_payload(bad):
    with pytest.raises(tmdb.TMDBError):
        tmdb.parse_details("movie", bad)


# --- reject_reason --------------------------------------------------------
@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"adult": True}, "adult"),
        ({"title": "  "}, "no_title"),
        ({"overview": "Too short."}, "no_overview"),
        ({"runtime": None}, "no_runtime"),
        ({"runtime": 401}, "too_long"),
        ({"genres": [{"name": "Western"}]}, "no_genre"),
        ({"vote_count": 49}, "few_votes"),
    ],
)
def test_each_reject_reason(changes, reason):
    parsed = tmdb.parse_details("movie", movie_details(**changes))
    assert tmdb.reject_reason(parsed) == reason


def test_reject_reasons_follow_order():
    parsed = tmdb.parse_details(
        "movie", movie_details(adult=True, title="", runtime=None, vote_count=1)
    )
    assert tmdb.reject_reason(parsed) == "adult"
    parsed = tmdb.parse_details("movie", movie_details(overview="", runtime=500))
    assert tmdb.reject_reason(parsed) == "no_overview"


def test_boundaries_are_accepted():
    parsed = tmdb.parse_details(
        "movie", movie_details(overview="x" * 40, runtime=400, vote_count=50)
    )
    assert tmdb.reject_reason(parsed) is None


@pytest.mark.parametrize(
    ("value", "expected"), [(0.4, None), (0.6, 1), (-5, None), (90.0, 90)]
)
def test_runtime_rounding_never_gives_zero(value, expected):
    assert tmdb.runtime_minutes("movie", movie_details(runtime=value)) == expected


# --- Поправка 1: огромни числа от TMDB не бива да сриват обработката ------
@pytest.mark.parametrize(
    "field", ["runtime", "vote_count", "vote_average", "popularity"]
)
def test_huge_integers_do_not_crash(field):
    parsed = tmdb.parse_details("movie", movie_details(**{field: 10**1000}))
    assert parsed["runtime"] in (None, 148)
    assert 0 <= parsed["vote_count"] <= config.MAX_EXTERNAL_INT
    assert 0.0 <= parsed["rating"] <= 10.0
    assert 0.0 <= parsed["popularity"] <= config.MAX_EXTERNAL_INT


def test_huge_runtime_is_treated_as_missing():
    parsed = tmdb.parse_details("movie", movie_details(runtime=10**1000))
    assert parsed["runtime"] is None
    assert tmdb.reject_reason(parsed) == "no_runtime"


def test_values_above_limit_are_rejected_but_limit_is_ok():
    limit = config.MAX_EXTERNAL_INT
    assert (
        tmdb.parse_details("movie", movie_details(vote_count=limit))["vote_count"]
        == limit
    )
    assert (
        tmdb.parse_details("movie", movie_details(vote_count=limit + 1))["vote_count"]
        == 0
    )
    assert (
        tmdb.parse_details("movie", movie_details(popularity=1e300))["popularity"]
        == 0.0
    )


# --- Поправка 2: bool не е валидно ID (True == 1 в Python) ----------------
def test_genre_list_ignores_bool_ids():
    rec = Recorder(
        [ok({"genres": [{"id": True, "name": "Action"}, {"id": 18, "name": "Drama"}]})]
    )
    with rec.client() as client:
        assert client.genre_list("movie") == {18: "Drama"}


def test_discover_ignores_bool_ids_and_bool_total_pages():
    rec = Recorder([ok({"results": [{"id": True}, {"id": 5}], "total_pages": True})])
    with rec.client() as client:
        assert client.discover("movie", page=1) == ([5], 0)


@pytest.mark.parametrize("bad_id", [True, False, "5", 5.0, None])
def test_details_rejects_non_integer_id_without_request(bad_id):
    rec = Recorder([])
    with rec.client() as client, pytest.raises(ValueError):
        client.details("movie", bad_id)
    assert rec.requests == []  # не е пратена нито една заявка


# --- Поправка 3: ID-тата трябва да са положителни -------------------------
def test_genre_list_ignores_non_positive_ids():
    genres = [
        {"id": 0, "name": "Action"},
        {"id": -5, "name": "Crime"},
        {"id": 18, "name": "Drama"},
    ]
    rec = Recorder([ok({"genres": genres})])
    with rec.client() as client:
        assert client.genre_list("movie") == {18: "Drama"}


def test_discover_ignores_non_positive_and_huge_ids():
    results = [{"id": 0}, {"id": -1}, {"id": 10**30}, {"id": 7}]
    rec = Recorder([ok({"results": results, "total_pages": 1})])
    with rec.client() as client:
        assert client.discover("movie", page=1) == ([7], 1)


@pytest.mark.parametrize("bad_id", [0, -1, 10**30])
def test_details_rejects_out_of_range_id_without_request(bad_id):
    rec = Recorder([])
    with rec.client() as client, pytest.raises(ValueError):
        client.details("movie", bad_id)
    assert rec.requests == []


# --- Поправка 5: redirect не е успех --------------------------------------
@pytest.mark.parametrize("status", [301, 302, 303, 307, 308, 304])
def test_redirect_is_error_and_is_not_followed(status):
    response = httpx.Response(
        status, json={"id": 1}, headers={"Location": "https://other.example/"}
    )
    rec = Recorder([response])
    with rec.client() as client, pytest.raises(tmdb.TMDBError, match=str(status)):
        client._get("/movie/1")
    assert len(rec.requests) == 1  # нито повторен опит, нито заявка към другия адрес
