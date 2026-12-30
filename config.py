import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
PROFILE_DIR = BASE_DIR / "google_maps_profile"

# Файлы данных
PLACES_FILE = BASE_DIR / "places.json"                  # Вкладка 3: Импорт в карты
SCRAPED_FILE = BASE_DIR / "scraped_data.json"          # Вкладка 1: Скрейпер (временный буфер)
DB_FILE = BASE_DIR / "travel_master.db"                # База данных SQLite для оценки и архива

# Локальная папка на диске конкретного ПК (не в сетевой шаре), чтобы куки DPAPI не слетали
LOCAL_PROFILES_ROOT = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "maps_automation_profiles"
LOCAL_PROFILES_ROOT.mkdir(parents=True, exist_ok=True)

PROFILE_DIR = LOCAL_PROFILES_ROOT / "maps_profile"
TRIP_PROFILE_DIR = LOCAL_PROFILES_ROOT / "trip_profile"
TRIP_PHOTOS_PROFILE_DIR = LOCAL_PROFILES_ROOT / "trip_photos_profile"

GUIDE_PROMPT_FILE = BASE_DIR / "travel_guide_prompt.md"
AUDIT_PROMPT_FILE = BASE_DIR / "audit_prompt.md"
SCREENSHOTS_DIR = BASE_DIR / "debug_screenshots"
SCREENSHOTS_DIR.mkdir(exist_ok=True)

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY")
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY")

# --- Модели и кэширование ---
# ID модели по умолчанию, которая выбирается при открытии интерфейса и используется при отсутствии явного выбора
DEFAULT_GUIDE_MODEL = os.environ.get("DEFAULT_GUIDE_MODEL", "gemini-3.8-flash")
# Дешёвая и быстрая модель для служебных задач: блиц-оценки, экспресс-аудита, валидации карточек и сжатия текста
UTILITY_MODEL = os.environ.get("UTILITY_MODEL", "gemini-3.5-flash-lite")
# Время жизни (в секундах) серверного Explicit-кэша системного промпта в Google Gemini (2700 сек = 45 минут)
GEMINI_CACHE_TTL_SEC = int(os.environ.get("GEMINI_CACHE_TTL_SEC", "2700"))

LLM_REQUEST_TIMEOUT_SEC = float(os.environ.get("LLM_REQUEST_TIMEOUT_SEC", "45.0"))

# --- Фото-дескриптор (опциональный шаг до скоринга) ---
VISUAL_OBS_ENABLED = False
VISUAL_OBS_PHOTO_COUNT = 3
VISUAL_OBS_MODEL = ""
VISUAL_OBS_DUMP_TO_FILE = True
VISUAL_OBS_MAX_SIDE = 768
VISUAL_OBS_JPEG_QUALITY = 65

# --- Оценка (Медиана) и генерация гайда ---
# Количество независимых прогонов оценки для вычисления медианного балла (чем больше, тем стабильнее, но дороже; макс. 9)
MEDIAN_SCORE_RUNS = int(os.environ.get("MEDIAN_SCORE_RUNS", "5"))
# Пауза в секундах после 1-го прогона перед запуском остальных (даёт время прогреться prompt cache на сервере API)
SCORE_RUN_PAUSE_SEC = float(os.environ.get("SCORE_RUN_PAUSE_SEC", "1.5"))
# Максимум параллельных потоков для выполнения прогонов оценки одного объекта (выше 4 растёт риск упереться в rate limit API)
SCORE_MAX_WORKERS = int(os.environ.get("SCORE_MAX_WORKERS", "4"))
# Максимальная длина готового гайда в символах; если текст длиннее, запускается авто-сжатие (лимит заметки в Google Maps — 4000)
GUIDE_MAX_CHARS = int(os.environ.get("GUIDE_MAX_CHARS", "3990"))
# Лимит выходных токенов при вызове модели для авто-сжатия слишком длинного текста гайда
COMPRESS_MAX_TOKENS = int(os.environ.get("COMPRESS_MAX_TOKENS", "1500"))

# --- Лимиты токенов и Thinking ---
# Максимальное число выходных токенов (включая размышления) для моделей с включённым режимом thinking/reasoning
GUIDE_MAX_TOKENS_HIGH = int(os.environ.get("GUIDE_MAX_TOKENS_HIGH", "8192"))
# Максимальное число выходных токенов для моделей без размышлений (экономит бюджет и предотвращает «воду»)
GUIDE_MAX_TOKENS_STD = int(os.environ.get("GUIDE_MAX_TOKENS_STD", "4096"))
# Бюджет токенов на внутренние размышления (thinking_budget) для моделей Gemini 3.x (больше — глубже анализ, но медленнее)
GEMINI_THINKING_BUDGET = int(os.environ.get("GEMINI_THINKING_BUDGET", "512"))
# Уровень глубины размышлений для моделей семейства Gemini 4 ("LOW", "MEDIUM", "HIGH")
GEMINI_4_THINKING_LEVEL = os.environ.get("GEMINI_4_THINKING_LEVEL", "LOW")
# Переопределение thinking_effort для DeepSeek ("auto" = из models_catalog.json, либо "none", "low", "medium", "high", "max")
DEEPSEEK_THINKING_EFFORT = os.environ.get("DEEPSEEK_THINKING_EFFORT", "auto")
# Отдельное переопределение thinking_effort для этапа скоринга/медианы ("auto" = база/JSON)
DEEPSEEK_SCORE_THINKING_EFFORT = os.environ.get("DEEPSEEK_SCORE_THINKING_EFFORT", "auto")
# Отдельное переопределение thinking_effort для этапа генерации гайда ("auto" = база/JSON)
DEEPSEEK_GUIDE_THINKING_EFFORT = os.environ.get("DEEPSEEK_GUIDE_THINKING_EFFORT", "auto")
# Лимит выходных токенов для одного запроса блиц-оценки пачки объектов (увеличить, если пачка > 15–20 шт. обрезается)
BLITZ_MAX_TOKENS = int(os.environ.get("BLITZ_MAX_TOKENS", "450"))
# Лимит выходных токенов для быстрого скрининг-аудита (quick_audit_attraction)
AUDIT_MAX_TOKENS = int(os.environ.get("AUDIT_MAX_TOKENS", "240"))

# --- Веб-поиск (DeepSeek Search) ---
# Сколько результатов запрашивать у DeepSeek Search API за один поисковый запрос (от 1 до 50; 8 даёт запас для фильтрации)
SEARCH_API_COUNT = int(os.environ.get("SEARCH_API_COUNT", "8"))
# Минимальный порог релевантности (rerank_score), ниже которого поисковый результат отбрасывается как нерелевантный
SEARCH_RERANK_MIN_SCORE = float(os.environ.get("SEARCH_RERANK_MIN_SCORE", "1.2"))
# Максимальное количество лучших результатов поиска, которые пойдут в сборку контекста для модели
SEARCH_MAX_RESULTS = int(os.environ.get("SEARCH_MAX_RESULTS", "5"))
# Сколько результатов брать, если ни один документ не прошёл порог SEARCH_RERANK_MIN_SCORE
SEARCH_FALLBACK_RESULTS = int(os.environ.get("SEARCH_FALLBACK_RESULTS", "4"))
# Максимальный общий объём (в символах) всех собранных фрагментов веб-поиска, передаваемых в промпт модели
SEARCH_MAX_TOTAL_CHARS = int(os.environ.get("SEARCH_MAX_TOTAL_CHARS", "7000"))
# Максимальный объём (в символах) одного отдельного источника, чтобы первый длинный сайт не вытеснил остальные 4
SEARCH_MAX_PER_ITEM_CHARS = int(os.environ.get("SEARCH_MAX_PER_ITEM_CHARS", "1500"))
# Порог схожести предложений (от 0.0 до 1.0 по Жаккару) для отсева смысловых дублей между разными источниками
SEARCH_DEDUP_THRESHOLD = float(os.environ.get("SEARCH_DEDUP_THRESHOLD", "0.8"))
# Таймаут ожидания ответа от DeepSeek Search API в секундах
SEARCH_TIMEOUT_SEC = float(os.environ.get("SEARCH_TIMEOUT_SEC", "15.0"))
# Запрашивать ли полный текст страниц (True = сниппет + лучшая выжимка из текста до лимита; False = только поисковые сниппеты)
SEARCH_NEED_CONTENT = os.environ.get("SEARCH_NEED_CONTENT", "true").strip().lower() in ("1", "true", "yes")
# Мягкий допуск (в символах) сверх SEARCH_MAX_PER_ITEM_CHARS, чтобы добрать релевантное длинное предложение целиком, не обрезая и не выкидывая его
SEARCH_ITEM_OVERFLOW_MARGIN = int(os.environ.get("SEARCH_ITEM_OVERFLOW_MARGIN", "100"))
# Дамп результатов DeepSeek Search в отдельный файл search_dump.log
SEARCH_DUMP_TO_FILE = True

# --- Блиц-опрос, воркеры и БД ---
# Количество объектов, отправляемых в одном запросе к ИИ при фоновой блиц-оценке (меньше — быстрее первый отклик, больше — дешевле)
BLITZ_CHUNK_SIZE = int(os.environ.get("BLITZ_CHUNK_SIZE", "15"))
# Количество объектов, которые можно оценивать параллельно в основном интерфейсе
AI_EXECUTOR_WORKERS = int(os.environ.get("AI_EXECUTOR_WORKERS", "4"))
# Таймаут (в секундах) ожидания разблокировки файла SQLite при одновременной записи из нескольких потоков
DB_TIMEOUT_SEC = float(os.environ.get("DB_TIMEOUT_SEC", "30.0"))

# --- Гео-фильтры и автоматизация Google Maps ---
# Максимально допустимое расстояние (в км) между исходными координатами объекта и найденной карточкой в Google Maps
GEO_MAX_DISTANCE_KM = float(os.environ.get("GEO_MAX_DISTANCE_KM", "15.0"))
# Радиус (в метрах) для определения дубликатов при переносе объектов из скрейпера в основную таблицу
DEDUP_DISTANCE_METERS = float(os.environ.get("DEDUP_DISTANCE_METERS", "50.0"))
# Радиус (в км) по умолчанию для поиска соседних объектов в карточке достопримечательности
NEARBY_DEFAULT_RADIUS_KM = float(os.environ.get("NEARBY_DEFAULT_RADIUS_KM", "100.0"))
# Минимальный рейтинг соседних объектов, которые показываются в блоке «Рядом» (неоценённые показываются всегда)
NEARBY_MIN_RATING = float(os.environ.get("NEARBY_MIN_RATING", "5.0"))
# Минимальный рейтинг объекта для автоматического дублирования в список «World Must See» при импорте в Google Maps
WORLD_MUST_SEE_MIN_RATING = float(os.environ.get("WORLD_MUST_SEE_MIN_RATING", "9.0"))
# Минимальная пауза (в секундах) между запросами к публичному API Nominatim (OpenStreetMap), чтобы не получить бан за спам
NOMINATIM_RATE_LIMIT_SEC = float(os.environ.get("NOMINATIM_RATE_LIMIT_SEC", "1.0"))

# --- Прокси (базовые значения; переопределения хранятся в БД / вкладке «Настройки») ---
PROXY_ENABLED = True              # Включает или отключает использование прокси в приложении
PROXY_SERVER = "192.168.1.57"                  # Адрес прокси-сервера, например http://127.0.0.1:10808 или socks5://host:port
PROXY_USERNAME = ""                # Логин для авторизации на прокси (если требуется)
PROXY_PASSWORD = ""                # Пароль для авторизации на прокси (если требуется)
PROXY_APPLY_TO_SCRAPERS = True     # Пускать через прокси браузерные скрейперы (не только Trip.com)
PROXY_APPLY_TO_MAPS = True         # Пускать через прокси автоматизацию импорта в Карты
PROXY_APPLY_TO_HTTP = False        # Пускать через прокси прямые HTTP-запросы (фото, гео, API вне браузера)

# --- Скрейпер и галереи (базовые значения) ---
TRIP_DEFAULT_LIMIT = 300           # Целевой лимит объектов при сборе по умолчанию
TRIP_MAX_STUCK = 6                 # Сколько пустых шагов скролла подряд считать концом списка
TRIP_PHOTO_LIMIT = 20              # Максимум фотографий, собираемых на один объект