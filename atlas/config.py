import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
ACTIVE_PROFILE = os.environ.get("ATLAS_PROFILE", "").strip()
DATA_DIR = (BASE_DIR / "profiles" / ACTIVE_PROFILE) if ACTIVE_PROFILE else BASE_DIR

DB_PATH = DATA_DIR / "database" / "archive.db"
STORAGE_DIR = DATA_DIR / "storage"
EMBEDDINGS_DIR = DATA_DIR / "embeddings"
REPORTS_DIR = DATA_DIR / "reports"
OBSIDIAN_DIR = DATA_DIR / "exports" / "obsidian"
DOCX_EXPORTS_DIR = DATA_DIR / "exports" / "docx"

for _d in (DB_PATH.parent, STORAGE_DIR, EMBEDDINGS_DIR, REPORTS_DIR, OBSIDIAN_DIR, DOCX_EXPORTS_DIR):
    _d.mkdir(parents=True, exist_ok=True)



BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "database" / "archive.db"
EMBEDDINGS_DIR = BASE_DIR / "index" / "embeddings"
REPORTS_DIR = BASE_DIR / "reports"

OLLAMA_EMBED_URL = "http://localhost:11434/api/embed"
EMBED_MODEL = "bge-m3"

SUPPORTED_TEXT_EXTS = {".docx", ".pdf", ".txt", ".md"}
MIN_BLOCK_CHARS = 120
EXACT_DUP_THRESHOLD = 0.92
REVISED_THRESHOLD = 0.78

# --- Настройки харвестера ---
HARVEST_ROOT = BASE_DIR / "storage" / "originals" / "harvested"
MANIFEST_CSV = REPORTS_DIR / "harvest_manifest.csv"

HARVEST_ALLOWED_EXTS = {".docx", ".doc", ".rtf", ".odt", ".pdf", ".txt", ".md"}
HARVEST_ARCHIVE_EXTS = {".zip", ".rar", ".7z"}

SKIP_DIR_NAMES = {
    "windows", "program files", "program files (x86)", "programdata",
    "appdata", "$recycle.bin", "system volume information", "recovery",
    ".git", ".venv", "venv", "node_modules", "__pycache__", ".idea",
    "intellectual_atlas", "temp", "tmp", "cache", "msocache", "perflogs"
}

MIN_FILE_SIZE = 512
MAX_PDF_INSPECT_BYTES = 100 * 1024 * 1024
MAX_ARCHIVE_INSPECT_BYTES = 2 * 1024 * 1024 * 1024
LLM_MODEL = "gemma4:e4b"

