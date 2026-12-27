"""Разглежда какви полета и данни връща TMDB за филми и сериали.

Пуска се с:  python explore_tmdb.py
Печата резюме в конзолата и записва пълните отговори в data/explore/.
Това е помощен скрипт за проучване, а не част от зареждането.
"""

import json
import sys
import time

import httpx

from app import config

SAMPLE_SIZE = 20  # за колко заглавия от всеки вид да вземем детайли
APPEND = {"movie": "keywords,release_dates", "tv": "keywords,content_ratings"}


def short(value, limit=60):
    """Кратко описание на стойност: тип и пример, без дълги текстове."""
    if isinstance(value, list):
        if value and isinstance(value[0], dict):
            return f"list[{len(value)}] от обекти с ключове {list(value[0])}"
        return f"list[{len(value)}] {value[:5]}"
    if isinstance(value, dict):
        return f"обект с ключове {list(value)}"
    text = repr(value)
    return text if len(text) <= limit else text[:limit] + "...'"


def print_fields(heading, obj):
    """Печата всички ключове на обекта с тип и примерна стойност."""
    print(f"\n--- {heading} ({len(obj)} полета)")
    for key, value in obj.items():
        print(f"  {key:<24} {type(value).__name__:<6} {short(value)}")


def get(client, path, **params):
    """Една GET заявка с малка пауза. Токенът е само в заглавката."""
    time.sleep(config.REQUEST_PAUSE)
    response = client.get(path, params=params)
    if response.status_code == 401:
        sys.exit("TMDB отказа достъп (401): токенът в .env е грешен.")
    response.raise_for_status()
    return response.json()


def us_age_rating(kind, details):
    """Възрастов рейтинг за САЩ, ако има."""
    if kind == "movie":
        for country in details.get("release_dates", {}).get("results", []):
            if country.get("iso_3166_1") == "US":
                for release in country.get("release_dates", []):
                    if release.get("certification"):
                        return release["certification"]
        return None
    for country in details.get("content_ratings", {}).get("results", []):
        if country.get("iso_3166_1") == "US" and country.get("rating"):
            return country["rating"]
    return None


def runtime_info(kind, details):
    """Каква информация за продължителност има в отговора."""
    if kind == "movie":
        return {"runtime": details.get("runtime")}
    last = details.get("last_episode_to_air") or {}
    return {
        "episode_run_time": details.get("episode_run_time"),
        "last_episode_runtime": last.get("runtime"),
    }


def explore_kind(client, kind, out_dir):
    """Проучва един вид: жанрове, discover, детайли и статистика."""
    print(f"\n{'=' * 70}\n{kind.upper()}\n{'=' * 70}")

    genres = get(client, f"/genre/{kind}/list", language=config.LANGUAGE)["genres"]
    names = [g["name"] for g in genres]
    print(f"\nЖанрове в TMDB ({len(names)}): {names}")
    print(
        f"Без съответствие при нас: {[n for n in names if n not in config.GENRE_MAP]}"
    )

    discover = get(
        client,
        f"/discover/{kind}",
        language=config.LANGUAGE,
        sort_by="popularity.desc",
        include_adult="false",
        page=1,
        **{
            "vote_count.gte": config.DISCOVER_MIN_VOTES[kind],
            "vote_average.gte": config.DISCOVER_MIN_RATING,
        },
    )
    print(
        f"\ndiscover: total_results={discover['total_results']}, "
        f"total_pages={discover['total_pages']}, на страница={len(discover['results'])}"
    )
    print_fields("Едно заглавие от discover", discover["results"][0])

    rows = []
    for index, item in enumerate(discover["results"][:SAMPLE_SIZE]):
        details = get(
            client,
            f"/{kind}/{item['id']}",
            language=config.LANGUAGE,
            append_to_response=APPEND[kind],
        )
        if index == 0:
            print_fields("Детайли (append_to_response)", details)
            (out_dir / f"{kind}_details_example.json").write_text(
                json.dumps(details, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        kw_key = "keywords" if kind == "movie" else "results"
        rows.append(
            {
                "title": details.get("title") or details.get("name"),
                **runtime_info(kind, details),
                "age_rating": us_age_rating(kind, details),
                "keywords": len(details.get("keywords", {}).get(kw_key, [])),
                "genres": [g["name"] for g in details.get("genres", [])],
                "overview_len": len(details.get("overview") or ""),
            }
        )

    print(f"\n--- Първите {len(rows)} заглавия: продължителност, рейтинг, ключови думи")
    for row in rows:
        print("  " + ", ".join(f"{k}={v}" for k, v in row.items()))
    (out_dir / f"{kind}_sample.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def main():
    """Вход на скрипта."""
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        token = config.get_tmdb_token()
    except config.MissingTokenError as error:
        sys.exit(str(error))

    out_dir = config.DATA_DIR / "explore"
    out_dir.mkdir(parents=True, exist_ok=True)
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    with httpx.Client(
        base_url=config.TMDB_BASE_URL, headers=headers, timeout=config.REQUEST_TIMEOUT
    ) as client:
        for kind in config.KINDS:
            explore_kind(client, kind, out_dir)
    print(f"\nПълните отговори са в {out_dir}")


if __name__ == "__main__":
    main()
