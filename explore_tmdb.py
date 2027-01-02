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
from app.console import use_utf8_output
from app.tmdb import TMDBError, age_rating

SAMPLE_SIZE = 20  # за колко заглавия от всеки вид да вземем детайли
APPEND = {"movie": "keywords,release_dates", "tv": "keywords,content_ratings"}


def as_dict(value):
    """Самата стойност, ако е речник, иначе празен речник."""
    return value if isinstance(value, dict) else {}


def as_list(value):
    """Самата стойност, ако е списък, иначе празен списък."""
    return value if isinstance(value, list) else []


def names_of(items):
    """Имената от списък с обекти {"name": ...}; грешните се прескачат."""
    names = [as_dict(item).get("name") for item in as_list(items)]
    return [name for name in names if isinstance(name, str)]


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
    """Една GET заявка с малка пауза. Токенът е само в заглавката.

    Мрежова грешка, статус извън 2xx или неочакван JSON -> TMDBError.
    """
    time.sleep(config.REQUEST_PAUSE)
    try:
        response = client.get(path, params=params)
    except httpx.TransportError as error:
        raise TMDBError(f"{path}: мрежова грешка ({type(error).__name__})") from None
    if response.status_code == 401:
        sys.exit("TMDB отказа достъп (401): токенът в .env е грешен.")
    if not response.is_success:
        raise TMDBError(f"{path}: HTTP {response.status_code}")
    try:
        data = response.json()
    except ValueError:
        raise TMDBError(f"{path}: отговорът не е JSON") from None
    if not isinstance(data, dict):
        raise TMDBError(f"{path}: очаквах JSON обект")
    return data


def runtime_info(kind, details):
    """Каква информация за продължителност има в отговора."""
    if kind == "movie":
        return {"runtime": details.get("runtime")}
    last = as_dict(details.get("last_episode_to_air"))
    return {
        "episode_run_time": details.get("episode_run_time"),
        "last_episode_runtime": last.get("runtime"),
    }


def explore_kind(client, kind, out_dir):
    """Проучва един вид: жанрове, discover, детайли и статистика."""
    print(f"\n{'=' * 70}\n{kind.upper()}\n{'=' * 70}")

    genres = get(client, f"/genre/{kind}/list", language=config.LANGUAGE)
    names = names_of(genres.get("genres"))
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
    # Само обекти: TMDB е външен източник и results може да липсва.
    results = [item for item in as_list(discover.get("results")) if as_dict(item)]
    print(
        f"\ndiscover: total_results={discover.get('total_results')}, "
        f"total_pages={discover.get('total_pages')}, на страница={len(results)}"
    )
    if not results:
        print("Няма заглавия за показване.")
        return
    print_fields("Едно заглавие от discover", results[0])

    rows = []
    for item in results[:SAMPLE_SIZE]:
        try:
            details = get(
                client,
                f"/{kind}/{item.get('id')}",
                language=config.LANGUAGE,
                append_to_response=APPEND[kind],
            )
        except TMDBError as error:
            print(f"  пропуснато: {error}")  # едно лошо заглавие не спира другите
            continue
        if not rows:  # първото успешно заглавие е примерът
            print_fields("Детайли (append_to_response)", details)
            (out_dir / f"{kind}_details_example.json").write_text(
                json.dumps(details, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        kw_key = "keywords" if kind == "movie" else "results"
        rows.append(
            {
                "title": details.get("title") or details.get("name"),
                **runtime_info(kind, details),
                "age_rating": age_rating(kind, details),
                "keywords": len(names_of(as_dict(details.get("keywords")).get(kw_key))),
                "genres": names_of(details.get("genres")),
                "overview_len": len(str(details.get("overview") or "")),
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
    use_utf8_output()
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
            try:
                explore_kind(client, kind, out_dir)
            except TMDBError as error:
                sys.exit(f"Проучването спря: {error}")
    print(f"\nПълните отговори са в {out_dir}")


if __name__ == "__main__":
    main()
