#!/usr/bin/env bash
# 运行核心自测（需先安装依赖：python3 -m pip install -r requirements.txt）
# 也可用 PYTHON=/path/to/python ./scripts/selftest.sh 指定解释器
set -euo pipefail
cd "$(dirname "$0")/.."
exec "${PYTHON:-python3}" -m unittest discover -s tests -v "$@"
