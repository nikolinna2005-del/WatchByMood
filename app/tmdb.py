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

        401 -> TMDBAuthError веднага. Друг 4xx -> TMDBError веднага.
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
                elif status >= 400:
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
                and isinstance(genre.get("id"), int)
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
            if isinstance(item, dict)
            and isinstance(item.get("id"), int)
            and not isinstance(item.get("id"), bool)
        ]
        total_pages = data.get("total_pages")
        if not isinstance(total_pages, int) or total_pages < 0:
            total_pages = 0
        return ids, total_pages

    def details(self, kind: str, tmdb_id: int) -> dict:
        """Детайли за едно заглавие с ЕДНА заявка (append_to_response)."""
        _check_kind(kind)
        return self._get(
            f"/{kind}/{int(tmdb_id)}",
            {
                "language": config.LANGUAGE,
                "append_to_response": APPEND_TO_RESPONSE[kind],
            },
        )
