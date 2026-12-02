#!/bin/sh
# 容器入口：确保数据库目录与表结构就绪；首次启动且 AUTO_SEED_SAMPLE=1 时载入内置样例。
set -e

DB_PATH="${DB_PATH:-/data/archive.db}"
DB_DIR="$(dirname "$DB_PATH")"
mkdir -p "$DB_DIR"

python -m app.cli init-db

if [ "${AUTO_SEED_SAMPLE:-0}" = "1" ]; then
  python -m app.cli seed-sample --if-empty --batch sample_basis.csv
fi

exec "$@"
