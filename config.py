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

GUIDE_PROMPT_FILE = BASE_DIR / "travel_guide_prompt.md"
AUDIT_PROMPT_FILE = BASE_DIR / "audit_prompt.md"
SCREENSHOTS_DIR = BASE_DIR / "debug_screenshots"
SCREENSHOTS_DIR.mkdir(exist_ok=True)

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY")
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY")

