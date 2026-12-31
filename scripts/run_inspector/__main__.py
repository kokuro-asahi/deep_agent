"""Run with python scripts/run_inspector from the repo root or python . here."""

import argparse
import os

import uvicorn
from server import app

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Agent 诊断台（只读查询）")
    parser.add_argument(
        "--host",
        choices=["127.0.0.1", "0.0.0.0"],
        default="127.0.0.1",
        help="默认仅本机访问，监听所有网卡时需设置 INSPECTOR_PASSWORD",
    )
    parser.add_argument("--port", type=int, default=8096)
    args = parser.parse_args()
    if args.host == "0.0.0.0":
        password = os.environ.pop("INSPECTOR_PASSWORD", "")
        if not password.strip():
            parser.error("请先设置环境变量 INSPECTOR_PASSWORD 作为诊断台访问密码")
        app.state.remote_password = password
    uvicorn.run(app, host=args.host, port=args.port, access_log=False)
