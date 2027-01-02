"""Зареждане на каталога от TMDB в SQLite (Част 7).

Пускане:
    python -m scripts.load_catalog                       # 1500 филма + 1500 сериала
    python -m scripts.load_catalog --movies 50 --tv 50 --pages 2
    python -m scripts.load_catalog --check               # само проверка на базата
    python -m scripts.load_catalog --export              # база -> data/catalog.json
    python -m scripts.load_catalog --import-json         # data/catalog.json -> база

Вече заредените заглавия се прескачат, затова след Ctrl+C е достатъчно
да се пусне пак. Отчетът се записва в data/catalog_report.json.
"""

import argparse
import json
import logging
import math
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from app import config, db
from app.console import use_utf8_output
from app.tmdb import TMDBAuthError, TMDBClient, TMDBError, parse_details, reject_reason

log = logging.getLogger("load_catalog")

PROGRESS_EVERY = 50  # през колко добавени заглавия да се печата напредък


def collect_candidate_ids(
    client, kind: str, wanted: int, pages: int, skip_ids: set[int]
) -> list[int]:
    """Събира tmdb_id на кандидати по жанрове, на смени (round-robin).

    Страница 1 на всеки жанр, после страница 2 на всеки жанр и т.н.
    Така всички жанрове са представени. Без повторения и без skip_ids.
    Спира при около 30 % повече кандидати от wanted (CANDIDATE_MULTIPLIER).
    """
    if wanted <= 0:
        return []
    limit = math.ceil(wanted * config.CANDIDATE_MULTIPLIER)
    genres = client.genre_list(kind)
    genre_ids = [gid for gid, name in genres.items() if name in config.GENRE_MAP]
    total_pages: dict[int, int | None] = dict.fromkeys(genre_ids)
    seen: set[int] = set(skip_ids)
    candidates: list[int] = []

    for page in range(1, pages + 1):
        active = [
            g for g in genre_ids if total_pages[g] is None or page <= total_pages[g]
        ]
        if not active:
            break
        for genre_id in active:
            try:
                ids, total_pages[genre_id] = client.discover(kind, page, genre_id)
            except TMDBAuthError:
                raise
            except TMDBError as error:
                log.warning(
                    "%s, жанр %s, стр. %d: пропусната (%s)", kind, genre_id, page, error
                )
                continue
            for tmdb_id in ids:
                if tmdb_id not in seen:
                    seen.add(tmdb_id)
                    candidates.append(tmdb_id)
                    if len(candidates) >= limit:
                        return candidates
    return candidates


def load_kind(
    client, conn: sqlite3.Connection, kind: str, target: int, pages: int
) -> dict:
    """Зарежда заглавия от един вид, докато стигне target.

    Всяко добавено заглавие се записва веднага (commit), затова при
    прекъсване нищо добавено не се губи. Грешка в едно заглавие не спира
    останалите; само TMDBAuthError (грешен токен) спира всичко.
    """
    existing = db.existing_tmdb_ids(conn, kind)
    stats = {
        "target": target,
        "before": len(existing),
        "candidates": 0,
        "added": 0,
        "rejected": dict.fromkeys(config.REJECT_REASONS, 0),
        "errors": 0,
        "after": len(existing),
        "shortage": False,
    }
    needed = target - len(existing)
    if needed <= 0:
        log.info("%s: вече има %d от %d, нищо за добавяне", kind, len(existing), target)
        return stats

    candidates = collect_candidate_ids(client, kind, needed, pages, existing)
    stats["candidates"] = len(candidates)
    if len(candidates) < needed:
        stats["shortage"] = True
        log.warning(
            "%s: недостиг на кандидати – намерени %d, а трябват поне %d. "
            "Опитайте с повече страници (--pages).",
            kind,
            len(candidates),
            needed,
        )

    count = len(existing)
    for tmdb_id in candidates:
        if count >= target:
            break
        try:
            parsed = parse_details(kind, client.details(kind, tmdb_id))
            reason = reject_reason(parsed)
            if reason:
                stats["rejected"][reason] += 1
                continue
            db.upsert_title(conn, parsed)
            conn.commit()
        except TMDBAuthError:
            raise
        # OverflowError: огромно число, което не се побира в SQLite.
        except (
            TMDBError,
            sqlite3.Error,
            ValueError,
            TypeError,
            OverflowError,
        ) as error:
            conn.rollback()
            stats["errors"] += 1
            log.warning(
                "%s %s: пропуснато (%s: %s)", kind, tmdb_id, type(error).__name__, error
            )
            continue
        stats["added"] += 1
        count += 1
        if stats["added"] % PROGRESS_EVERY == 0:
            log.info("%s: %d от %d", kind, count, target)

    stats["after"] = count
    if count < target:
        log.warning("%s: целта не е достигната (%d от %d)", kind, count, target)
    return stats


def write_report(report: dict, report_path: Path) -> None:
    """Записва отчета като JSON."""
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def run(
    client,
    db_path: Path | str,
    targets: dict[str, int],
    pages: int,
    report_path: Path,
) -> dict:
    """Цялото зареждане: база, двата вида, отчет.

    Отчет се записва винаги. При Ctrl+C той има interrupted = true, а при
    грешка (и при отварянето на базата) причината е в полето error.
    """
    report = {
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "finished_at": None,
        "interrupted": False,
        "error": None,
        "pages": pages,
        "kinds": {},
    }
    try:
        db.init_db(db_path)  # вътре в try, за да има отчет и при проблем тук
        with db.get_conn(db_path) as conn:
            for kind, target in targets.items():
                report["kinds"][kind] = load_kind(client, conn, kind, target, pages)
    except KeyboardInterrupt:
        report["interrupted"] = True
        raise
    except Exception as error:
        report["error"] = f"{type(error).__name__}: {error}"
        raise
    finally:
        report["finished_at"] = datetime.now().isoformat(timespec="seconds")
        try:
            write_report(report, report_path)
        except OSError as error:
            # Само съобщение: нова грешка тук би скрила истинската причина.
            log.error("Отчетът не може да се запише: %s", error)
    return report


def positive_int(text: str) -> int:
    """Тип за argparse: само цяло положително число."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"не е цяло число: {text!r}") from None
    if value <= 0:
        raise argparse.ArgumentTypeError(f"трябва да е положително: {value}")
    return value


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Чете аргументите от командния ред."""
    parser = argparse.ArgumentParser(description="Зарежда каталога от TMDB в SQLite.")
    parser.add_argument("--movies", type=positive_int, default=config.TARGET_MOVIES)
    parser.add_argument("--tv", type=positive_int, default=config.TARGET_TV)
    parser.add_argument("--pages", type=positive_int, default=config.PAGES_PER_GENRE)
    parser.add_argument(
        "--check",
        action="store_true",
        help="само проверка на базата, без заявки към TMDB",
    )
    parser.add_argument(
        "--export",
        action="store_true",
        help="записва каталога от базата в data/catalog.json",
    )
    parser.add_argument(
        "--import-json",
        action="store_true",
        help="създава базата от data/catalog.json, без заявки към TMDB",
    )
    return parser.parse_args(argv)


ATTRIBUTION = "This product uses the TMDB API but is not endorsed or certified by TMDB."


def export_catalog(db_path: Path | str, json_path: Path) -> int:
    """Записва всички заглавия от базата в JSON файл. Връща броя им."""
    db.init_db(db_path)
    with db.get_conn(db_path) as conn:
        titles = db.all_titles(conn)
    payload = {
        "source": "TMDB (https://www.themoviedb.org)",
        "attribution": ATTRIBUTION,
        "count": len(titles),
        "titles": titles,
    }
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    log.info("Записани %d заглавия в %s", len(titles), json_path)
    return len(titles)


def import_catalog(db_path: Path | str, json_path: Path) -> dict:
    """Зарежда заглавия от JSON файл в базата (upsert, етикетите се пазят).

    Файлът се проверява: всеки запис минава през същите правила за
    отхвърляне и през CHECK ограниченията на базата. Лош запис се
    пропуска и се брои, без да спира останалите.
    """
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    items = payload.get("titles") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        raise TypeError(f"{json_path}: липсва списък titles")
    db.init_db(db_path)
    stats = {"added_or_updated": 0, "skipped": 0}
    with db.get_conn(db_path) as conn:
        for item in items:
            if not isinstance(item, dict) or item.get("kind") not in config.KINDS:
                stats["skipped"] += 1
                continue
            try:
                # Вътре в try: грешен тип (напр. overview: 5) хвърля TypeError.
                if reject_reason(item) is not None:
                    stats["skipped"] += 1
                    continue
                db.upsert_title(conn, item)
            except (sqlite3.Error, TypeError, ValueError, OverflowError) as error:
                stats["skipped"] += 1
                log.warning("Пропуснат запис %s: %s", item.get("tmdb_id"), error)
                continue
            stats["added_or_updated"] += 1
    log.info("Внос от %s: %s", json_path, stats)
    return stats


def check_catalog(db_path: Path | str) -> int:
    """Печата проверките на базата. Връща 0, ако всичко е наред, иначе 1."""
    db.init_db(db_path)
    with db.get_conn(db_path) as conn:
        stats = db.catalog_stats(conn)
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    healthy = (
        stats["integrity_check"] == ["ok"]
        and not stats["foreign_key_check"]
        and stats["duplicates"] == 0
        and stats["empty_overviews"] == 0
        and stats["titles_without_labels"] == 0
    )
    log.info("Базата е %s", "наред" if healthy else "с ПРОБЛЕМИ")
    return 0 if healthy else 1


def main(argv: list[str] | None = None) -> int:
    """Вход на скрипта. Връща код за изход."""
    use_utf8_output()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # без ред за всяка заявка

    args = parse_args(argv)
    if args.check:
        return check_catalog(config.DB_PATH)
    if args.export:
        export_catalog(config.DB_PATH, config.CATALOG_JSON_PATH)
        return 0
    if args.import_json:
        try:
            stats = import_catalog(config.DB_PATH, config.CATALOG_JSON_PATH)
        except (OSError, ValueError, TypeError) as error:
            log.error("Вносът е невъзможен: %s", error)
            return 2
        return 0 if stats["skipped"] == 0 else 1
    try:
        token = config.get_tmdb_token()
    except config.MissingTokenError as error:
        log.error("%s", error)
        return 2

    targets = {"movie": args.movies, "tv": args.tv}
    try:
        with TMDBClient(token) as client:
            report = run(
                client, config.DB_PATH, targets, args.pages, config.REPORT_PATH
            )
    except TMDBAuthError as error:
        log.error("%s Зареждането е спряно.", error)
        return 1
    except (db.SchemaVersionError, sqlite3.Error, OSError) as error:
        log.error("Проблем с базата или диска: %s", error)
        return 3
    except KeyboardInterrupt:
        log.warning(
            "Прекъснато. Добавеното е запазено – пуснете пак, за да продължите."
        )
        return 130

    for kind, stats in report["kinds"].items():
        rejected = {k: v for k, v in stats["rejected"].items() if v}
        log.info(
            "%s: %d -> %d (добавени %d, отхвърлени %s, грешки %d)",
            kind,
            stats["before"],
            stats["after"],
            stats["added"],
            rejected or "няма",
            stats["errors"],
        )
    log.info("Отчет: %s", config.REPORT_PATH)
    return 0


if __name__ == "__main__":
    sys.exit(main())
