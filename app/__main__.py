"""支持 `python -m app` 直接启动开发服务器（本地自测用）。"""

import os

from . import create_app

app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    app.run(host="0.0.0.0", port=port, debug=False)
