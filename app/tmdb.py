"""Клиент за TMDB API (Част 5) и обработка на отговорите (Част 6).

Сигурност:
- токенът се праща само в заглавката Authorization: Bearer ...,
  никога в URL, лог или съобщение за грешка;
- само HTTPS, проверката на сертификата остава включена (по подразбиране
  в httpx), всяка заявка има timeout;
- отговорът е външни данни и се проверява преди употреба.
"""

import logging
import math
import time
from collections.abc import Callable
from typing import Self

import httpx

from app import config

log = logging.getLogger(__name__)

APPEND_TO_RESPONSE = {
    "movie": "keywords,release_dates",
    "tv": "keywords,content_ratings",
}


class TMDBError(Exception):
    """Грешка при заявка към TMDB."""


class TMDBAuthError(TMDBError):
    """TMDB върна 401: токенът е грешен. Цялото зареждане трябва да спре."""


def _check_kind(kind: str) -> None:
    if kind not in config.KINDS:
        raise ValueError(f"Непознат вид: {kind!r}")


def _is_tmdb_id(value: object) -> bool:
    """Дали стойността е валидно ID от TMDB: цяло положително число.

    bool е подтип на int в Python (True == 1), затова се изключва изрично.
    Горната граница пази от числа, които не се побират в SQLite.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return False
    return 0 < value <= config.MAX_EXTERNAL_INT


def _parse_retry_after(value: str | None) -> float | None:
    """Чете Retry-After в секунди ('2', '1.5'). Невалидно -> None."""
    if value is None:
        return None
    try:
        seconds = float(value.strip())
    except ValueError:
        return None
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return seconds


class TMDBClient:
    """Малък клиент за TMDB с повторни опити и пауза между заявките.

    transport и sleep се подават в тестовете (httpx.MockTransport и
    функция, която не чака наистина).
    """

    def __init__(
        self,
        token: str,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not config.TMDB_BASE_URL.startswith("https://"):
            raise ValueError("TMDB_BASE_URL трябва да е HTTPS.")
        self._sleep = sleep
        self._client = httpx.Client(
            base_url=config.TMDB_BASE_URL,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            },
            timeout=config.REQUEST_TIMEOUT,
            transport=transport,
        )

    def close(self) -> None:
        """Затваря HTTP връзките."""
        self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _backoff(self, attempt: int) -> float:
        """Нарастващо чакане: 1, 2, 4, 8 ... секунди."""
        return config.BACKOFF_BASE * (2 ** (attempt - 1))

    def _get(self, path: str, params: dict | None = None) -> dict:
        """GET заявка с до MAX_ATTEMPTS опита при 429, 5xx и мрежова грешка.

        401 -> TMDBAuthError веднага. Друг 4xx или 3xx -> TMDBError веднага.
        Съобщенията съдържат само пътя (без параметри и без токен).
        """
        last_problem = ""
        for attempt in range(1, config.MAX_ATTEMPTS + 1):
            self._sleep(config.REQUEST_PAUSE)
            try:
                response = self._client.get(path, params=params)
            except httpx.TransportError as error:
                last_problem = f"мрежова грешка ({type(error).__name__})"
                wait = self._backoff(attempt)
            else:
                status = response.status_code
                if status == 401:
                    raise TMDBAuthError(
                        "TMDB отказа достъп (401): токенът е грешен или изтекъл. "
                        "Проверете TMDB_TOKEN в .env."
                    )
                if status == 429 or status >= 500:
                    last_problem = f"HTTP {status}"
                    wait = self._backoff(attempt)
                    if status == 429:
                        retry_after = _parse_retry_after(
                            response.headers.get("Retry-After")
                        )
                        if retry_after is not None:
                            wait = min(retry_after, config.MAX_RETRY_AFTER)
                # Успех е само 2xx. Redirect (3xx) не се следва и тялото му
                # не се чете, за да не приемем чужд JSON за данни от TMDB.
                elif not 200 <= status < 300:
                    raise TMDBError(f"TMDB върна HTTP {status} за {path}")
                else:
                    return self._json_object(response, path)

            if attempt < config.MAX_ATTEMPTS:
                log.warning(
                    "%s: %s, опит %d от %d, чакане %.1f s",
                    path,
                    last_problem,
                    attempt,
                    config.MAX_ATTEMPTS,
                    wait,
                )
                self._sleep(wait)
        raise TMDBError(
            f"{path}: неуспех след {config.MAX_ATTEMPTS} опита ({last_problem})"
        )

    @staticmethod
    def _json_object(response: httpx.Response, path: str) -> dict:
        """Проверява, че отговорът е JSON обект."""
        try:
            data = response.json()
        except ValueError:
            raise TMDBError(f"Невалиден JSON от {path}") from None
        if not isinstance(data, dict):
            raise TMDBError(f"Неочакван отговор от {path}: очаквах JSON обект")
        return data

    # --- Публични методи --------------------------------------------------
    def genre_list(self, kind: str) -> dict[int, str]:
        """Жанровете на TMDB за даден вид: {id: английско име}."""
        _check_kind(kind)
        data = self._get(f"/genre/{kind}/list", {"language": config.LANGUAGE})
        genres = data.get("genres")
        if not isinstance(genres, list):
            raise TMDBError(f"Липсва списък с жанрове за {kind}")
        result = {}
        for genre in genres:
            if (
                isinstance(genre, dict)
                and _is_tmdb_id(genre.get("id"))
                and isinstance(genre.get("name"), str)
            ):
                result[genre["id"]] = genre["name"]
        return result

    def discover(
        self, kind: str, page: int, genre_id: int | None = None
    ) -> tuple[list[int], int]:
        """Една страница от /discover. Връща (tmdb_id-та, общ брой страници)."""
        _check_kind(kind)
        params = {
            "language": config.LANGUAGE,
            "sort_by": "popularity.desc",
            "include_adult": "true" if config.INCLUDE_ADULT else "false",
            "page": page,
            "vote_count.gte": config.DISCOVER_MIN_VOTES[kind],
            "vote_average.gte": config.DISCOVER_MIN_RATING,
        }
        if genre_id is not None:
            params["with_genres"] = genre_id
        data = self._get(f"/discover/{kind}", params)
        results = data.get("results")
        if not isinstance(results, list):
            raise TMDBError(f"Липсва results в /discover/{kind}")
        ids = [
            item["id"]
            for item in results
            if isinstance(item, dict) and _is_tmdb_id(item.get("id"))
        ]
        total_pages = data.get("total_pages")
        # total_pages: true не бива да се чете като 1 страница.
        if isinstance(total_pages, bool) or not isinstance(total_pages, int):
            total_pages = 0
        total_pages = max(total_pages, 0)
        return ids, total_pages

    def details(self, kind: str, tmdb_id: int) -> dict:
        """Детайли за едно заглавие с ЕДНА заявка (append_to_response).

        Невалидно ID се отхвърля веднага, без да се праща заявка.
        """
        _check_kind(kind)
        if not _is_tmdb_id(tmdb_id):
            raise ValueError(f"Невалиден tmdb_id: {tmdb_id!r}")
        return self._get(
            f"/{kind}/{tmdb_id}",
            {
                "language": config.LANGUAGE,
                "append_to_response": APPEND_TO_RESPONSE[kind],
            },
        )


# =========================================================================
# Част 6: обработка на отговорите от TMDB
# =========================================================================
def _positive_int(value: object) -> int | None:
    """Цяло положително число до MAX_EXTERNAL_INT или None.

    bool не се брои за число. Цели числа НЕ се превръщат във float,
    защото огромно число (напр. 10**1000) би хвърлило OverflowError.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        rounded = value
    elif isinstance(value, float) and math.isfinite(value):
        rounded = round(value)
    else:
        return None
    return rounded if 0 < rounded <= config.MAX_EXTERNAL_INT else None


def _number(value: object, default: float = 0.0) -> float:
    """Число с плаваща запетая или default, ако стойността не е разумно число.

    Проверяваме размера преди float(), за да няма OverflowError, и
    отхвърляме стойности над MAX_EXTERNAL_INT (те не се побират в SQLite).
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return default
    if isinstance(value, float) and not math.isfinite(value):
        return default
    if abs(value) > config.MAX_EXTERNAL_INT:
        return default
    return float(value)


def _text(value: object) -> str:
    """Текст без интервали в краищата или празен низ."""
    return value.strip() if isinstance(value, str) else ""


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value: object) -> list:
    return value if isinstance(value, list) else []


def map_genres(names: list) -> list[str]:
    """Превръща имената на жанрове от TMDB в наши.

    Непознатите се игнорират, редът се пази, без повторения.
    """
    result: list[str] = []
    for name in _list(names):
        if not isinstance(name, str):
            continue
        for ours in config.GENRE_MAP.get(name, ()):
            if ours not in result:
                result.append(ours)
    return result


def age_rating(kind: str, details: dict) -> str | None:
    """Възрастов рейтинг за САЩ или None.

    Филм: първият непразен certification от release_dates.
    Сериал: rating от content_ratings.
    """
    country = config.AGE_RATING_COUNTRY
    if kind == "movie":
        for entry in _list(_dict(details.get("release_dates")).get("results")):
            entry = _dict(entry)
            if entry.get("iso_3166_1") != country:
                continue
            for release in _list(entry.get("release_dates")):
                certification = _text(_dict(release).get("certification"))
                if certification:
                    return certification
        return None
    for entry in _list(_dict(details.get("content_ratings")).get("results")):
        entry = _dict(entry)
        if entry.get("iso_3166_1") == country:
            rating = _text(entry.get("rating"))
            if rating:
                return rating
    return None


def runtime_minutes(kind: str, details: dict) -> int | None:
    """Продължителност в минути.

    Филм: целият филм (runtime).
    Сериал: ЕДИН епизод – средното на episode_run_time без нулите,
    а ако липсва – runtime на last_episode_to_air.
    """
    if kind == "movie":
        return _positive_int(details.get("runtime"))
    times = [
        minutes
        for minutes in map(_positive_int, _list(details.get("episode_run_time")))
        if minutes is not None
    ]
    if times:
        return round(sum(times) / len(times))
    return _positive_int(_dict(details.get("last_episode_to_air")).get("runtime"))


def _keywords(kind: str, details: dict) -> list[str]:
    """До KEYWORDS_LIMIT ключови думи, без повторения."""
    key = "keywords" if kind == "movie" else "results"
    result: list[str] = []
    for item in _list(_dict(details.get("keywords")).get(key)):
        name = _text(_dict(item).get("name"))
        if name and name not in result:
            result.append(name)
        if len(result) >= config.KEYWORDS_LIMIT:
            break
    return result


def _year(date_text: object) -> int | None:
    """Година от дата 'YYYY-MM-DD' или None."""
    text = _text(date_text)
    if len(text) >= 4 and text[:4].isdigit():
        year = int(text[:4])
        if 1870 <= year <= 2100:
            return year
    return None


def parse_details(kind: str, details: dict) -> dict:
    """Превръща отговора от details() в речник за upsert_title().

    Грешни или липсващи полета стават празни стойности, вместо да
    чупят зареждането. Решението дали заглавието влиза е в reject_reason().
    """
    _check_kind(kind)
    if not isinstance(details, dict):
        raise TMDBError("Детайлите не са JSON обект")
    tmdb_id = details.get("id")
    if not _is_tmdb_id(tmdb_id):
        raise TMDBError("Липсва валиден id в детайлите")

    genre_names = [_dict(genre).get("name") for genre in _list(details.get("genres"))]
    poster = details.get("poster_path")
    return {
        "tmdb_id": tmdb_id,
        "kind": kind,
        "title": _text(details.get("title" if kind == "movie" else "name")),
        "overview": _text(details.get("overview")),
        "genres": map_genres(genre_names),
        "keywords": _keywords(kind, details),
        "rating": min(max(_number(details.get("vote_average")), 0.0), 10.0),
        "vote_count": max(int(_number(details.get("vote_count"))), 0),
        "popularity": max(_number(details.get("popularity")), 0.0),
        "runtime": runtime_minutes(kind, details),
        "age_rating": age_rating(kind, details),
        "year": _year(
            details.get("release_date" if kind == "movie" else "first_air_date")
        ),
        "poster_path": poster if isinstance(poster, str) and poster else None,
        "adult": details.get("adult") is True,
    }


def reject_reason(title: dict) -> str | None:
    """Причина заглавието да НЕ влезе в каталога или None, ако е наред.

    Проверките са в реда от config.REJECT_REASONS.
    """
    runtime = title.get("runtime")
    if title.get("adult"):
        return "adult"
    if not title.get("title"):
        return "no_title"
    if len(title.get("overview") or "") < config.MIN_OVERVIEW_LENGTH:
        return "no_overview"
    if not runtime:
        return "no_runtime"
    if runtime > config.MAX_RUNTIME:
        return "too_long"
    if not title.get("genres"):
        return "no_genre"
    if (title.get("vote_count") or 0) < config.MIN_VOTE_COUNT:
        return "few_votes"
    return None
