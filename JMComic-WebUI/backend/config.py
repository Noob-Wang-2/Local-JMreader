from __future__ import annotations

import os
from pathlib import Path

from backend.platform_support import venv_python_path


PROJECT_DIR = Path(__file__).resolve().parents[2]
ROOT_DIR = PROJECT_DIR.parent
DOWNLOADS_DIR = Path(os.getenv("JM_WEBUI_DOWNLOADS_DIR", str(PROJECT_DIR / "downloads"))).expanduser().resolve()
WEBUI_DIR = PROJECT_DIR / "JMComic-WebUI"
DATA_DIR = Path(os.getenv("JM_WEBUI_DATA_DIR", str(WEBUI_DIR / "data"))).expanduser().resolve()
AUTH_DIR = DATA_DIR / "auth"
DB_PATH = DATA_DIR / "library.db"
THUMBNAIL_DIR = DATA_DIR / "thumbnails"
DISCOVER_COVER_DIR = DATA_DIR / "discover_covers"
BACKUP_DIR = DATA_DIR / "backups"
LOG_DIR = DATA_DIR / "logs"
EXPORTS_DIR = Path(os.getenv("JM_WEBUI_EXPORTS_DIR", str(PROJECT_DIR / "exports"))).expanduser().resolve()
OPTION_FILE = PROJECT_DIR / "option.yml"
CRAWLER_DIR = PROJECT_DIR / "JMComic-Crawler-Python"
CRAWLER_PYTHON = Path(os.getenv("JM_WEBUI_PYTHON", str(venv_python_path(CRAWLER_DIR))))

HOST = os.getenv("JM_WEBUI_HOST", "127.0.0.1")
PORT = int(os.getenv("JM_WEBUI_PORT", "8765"))
ALLOWED_NETWORKS = os.getenv("JM_WEBUI_ALLOWED_NETWORKS", "127.0.0.0/8,::1/128")
MAX_EXPORT_WORKERS = 1
MAX_DOWNLOAD_WORKERS = 1

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
METADATA_EXTENSIONS = {".json", ".yaml", ".yml", ".txt"}


def ensure_directories() -> None:
    for path in (DOWNLOADS_DIR, DOWNLOADS_DIR / ".incoming", DATA_DIR, AUTH_DIR, THUMBNAIL_DIR, DISCOVER_COVER_DIR, BACKUP_DIR, LOG_DIR, EXPORTS_DIR):
        path.mkdir(parents=True, exist_ok=True)
    AUTH_DIR.chmod(0o700)
