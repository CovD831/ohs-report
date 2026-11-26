#!/usr/bin/env python3
"""启动 EHS 8步人机协同预评价工作台本地 Web 服务。

用法示例：
  .venv/bin/python scripts/run_workbench.py
  .venv/bin/python scripts/run_workbench.py --host 127.0.0.1 --port 8000
"""
from __future__ import annotations

import argparse

import uvicorn

from ehs_eval.config import load_dotenv_file


def main() -> None:
    parser = argparse.ArgumentParser(description="启动 EHS 8步人机协同工作台服务端")
    parser.add_argument("--host", default="127.0.0.1", help="监听主机地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=8000, help="监听端口（默认 8000）")
    parser.add_argument("--reload", action="store_true", help="开启开发热重载模式")
    args = parser.parse_args()

    load_dotenv_file()
    print(f"🚀 EHS 8步人机协同工作台启动中 -> http://{args.host}:{args.port}", flush=True)
    uvicorn.run(
        "ehs_eval.web.app:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
    )


if __name__ == "__main__":
    main()
