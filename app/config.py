"""Настройки на проекта: пътища, токен, жанрове, цели и прагове.

Всички настройки на етап 1 са само в този файл. Другите модули ги
импортират оттук, вместо да пишат числа и пътища на ръка.
"""

import os
from pathlib import Path

from dotenv import dotenv_values

# --- Пътища ---------------------------------------------------------------
# Коренът на проекта: папката над app/.
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "watchbymood.db"
REPORT_PATH = DATA_DIR / "catalog_report.json"
CATALOG_JSON_PATH = DATA_DIR / "catalog.json"  # качва се в Git
ENV_PATH = BASE_DIR / ".env"

# --- TMDB заявки ----------------------------------------------------------
TMDB_BASE_URL = "https://api.themoviedb.org/3"
LANGUAGE = "en-US"  # жанровете се разпознават по английско име
INCLUDE_ADULT = False
REQUEST_TIMEOUT = 10.0  # секунди за всяка заявка
REQUEST_PAUSE = 0.1  # секунди пауза между заявките
MAX_ATTEMPTS = 5  # общ брой опити при 429, 5xx и мрежова грешка
BACKOFF_BASE = 1.0  # чакане между опитите: 1, 2, 4, 8 секунди
MAX_RETRY_AFTER = 30.0  # горна граница за Retry-After, в секунди

# --- База -----------------------------------------------------------------
DB_TIMEOUT = 10.0  # секунди чакане, ако базата е заключена

LABEL_STATUSES = ("pending", "ok", "fallback")  # същите като в CHECK на базата

# --- Цели и избор на кандидати --------------------------------------------
KINDS = ("movie", "tv")
TARGET_MOVIES = 1500
TARGET_TV = 1500
PAGES_PER_GENRE = 20
CANDIDATE_MULTIPLIER = 1.3  # около 30 % повече кандидати от целта
DISCOVER_MIN_VOTES = {"movie": 200, "tv": 100}
DISCOVER_MIN_RATING = 5.5

# --- Обработка на данните -------------------------------------------------
KEYWORDS_LIMIT = 20
AGE_RATING_COUNTRY = "US"

# --- Причини за отхвърляне (проверяват се в този ред) ---------------------
MIN_OVERVIEW_LENGTH = 40  # знака
MAX_RUNTIME = 400  # минути
MIN_VOTE_COUNT = 50

# Най-голямото число, което приемаме от TMDB. 2**53 е най-голямото цяло
# число, което float пази точно, и е далеч под границата на SQLite (2**63).
# По-големи стойности са повредени данни и се третират като липсващи.
MAX_EXTERNAL_INT = 2**53
REJECT_REASONS = (
    "adult",
    "no_title",
    "no_overview",
    "no_runtime",
    "too_long",
    "no_genre",
    "few_votes",
)

# --- Жанрове: име в TMDB -> наши жанрове ----------------------------------
# Един жанр от TMDB може да даде два наши (при сериалите).
GENRE_MAP: dict[str, tuple[str, ...]] = {
    "Action": ("action",),
    "Adventure": ("adventure",),
    "Animation": ("animation",),
    "Comedy": ("comedy",),
    "Crime": ("crime",),
    "Documentary": ("documentary",),
    "Drama": ("drama",),
    "Family": ("family",),
    "Fantasy": ("fantasy",),
    "Horror": ("horror",),
    "Mystery": ("mystery",),
    "Romance": ("romance",),
    "Science Fiction": ("scifi",),
    "Thriller": ("thriller",),
    "Action & Adventure": ("action", "adventure"),
    "Sci-Fi & Fantasy": ("scifi", "fantasy"),
}

# Всички наши жанрове, в реда на първата им поява, без повторения.
OUR_GENRES: tuple[str, ...] = tuple(
    dict.fromkeys(genre for genres in GENRE_MAP.values() for genre in genres)
)


class MissingTokenError(RuntimeError):
    """Токенът за TMDB липсва или е празен."""


def get_tmdb_token(env_path: Path = ENV_PATH) -> str:
    """Връща токена за TMDB.

    Първо гледа променливата на средата TMDB_TOKEN, после файла .env.
    Файлът само се чете, без да се записва в os.environ, за да не
    остава токенът в средата на процеса.

    Токенът се чете чак при извикване, за да могат тестовете и другите
    модули да се импортират без .env. Ако токенът липсва, се вдига
    MissingTokenError с ясно съобщение, което не съдържа тайни.
    """
    token = (os.environ.get("TMDB_TOKEN") or "").strip()
    if not token:
        token = (dotenv_values(env_path).get("TMDB_TOKEN") or "").strip()
    if not token:
        raise MissingTokenError(
            "Липсва TMDB_TOKEN. Копирайте .env.example като .env "
            "и впишете своя TMDB Read Access Token."
        )
    return token
