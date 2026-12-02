"""老照片依据核查台 —— Flask 应用包。"""

import os

from flask import Flask

from .config import SAMPLES_DIR, STATIC_DIR, TEMPLATES_DIR, default_db_path
from .db import close_db, init_db
from .web import bp as web_bp


def create_app(config: dict | None = None) -> Flask:
    """应用工厂：测试与 gunicorn 共用。"""
    app = Flask(
        __name__,
        template_folder=str(TEMPLATES_DIR),
        static_folder=str(STATIC_DIR),
    )
    app.config.update(
        DB_PATH=default_db_path(),
        SAMPLES_DIR=str(SAMPLES_DIR),
        SECRET_KEY=os.environ.get("SECRET_KEY", "archive-checker-dev-key"),
        MAX_CONTENT_LENGTH=16 * 1024 * 1024,  # 上传 CSV 上限 16MB
        JSON_AS_ASCII=False,
    )
    if config:
        app.config.update(config)

    init_db(app.config["DB_PATH"])
    app.teardown_appcontext(close_db)
    app.register_blueprint(web_bp)
    return app
