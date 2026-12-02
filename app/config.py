"""路径与运行配置。"""

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
APP_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = APP_DIR / "templates"
STATIC_DIR = APP_DIR / "static"
SAMPLES_DIR = PROJECT_ROOT / "samples"


def default_db_path() -> str:
    """SQLite 数据库路径：优先环境变量 DB_PATH，否则放在项目 data/ 下。"""
    return os.environ.get("DB_PATH", str(PROJECT_ROOT / "data" / "archive.db"))
