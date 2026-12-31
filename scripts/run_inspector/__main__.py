"""Run from the repository root with python scripts/run_inspector."""

import argparse

import uvicorn
from server import app

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Agent 诊断台（本机只读）")
    parser.add_argument("--port", type=int, default=8096)
    args = parser.parse_args()
    uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False)
