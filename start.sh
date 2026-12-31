#!/usr/bin/env bash
set -euo pipefail

cd /opt/Workspace/CRX/deepagent_interface
conda run --no-capture-output -n deepagent_0758 python -m uvicorn app.main:app --host 0.0.0.0 --port 8089

export GIT_DIR=.git-local
export GIT_WORK_TREE=.