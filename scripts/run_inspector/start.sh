#!/usr/bin/env bash
# Start the standalone inspector on a trusted network.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
port=${INSPECTOR_PORT:-8096}
log="$PWD/inspector.log"
if ! [[ $port =~ ^[1-9][0-9]{0,4}$ ]] || (( port > 65535 )); then
    echo "INSPECTOR_PORT 必须在 1 到 65535 之间" >&2
    exit 1
fi
command -v curl >/dev/null || { echo "启动检查需要 curl" >&2; exit 1; }

inspector_ready() {
    curl -q --noproxy '*' --max-time 1 -s -D - -o /dev/null "http://127.0.0.1:$port/" |
        awk 'NR == 1 { unauthorized = ($2 == 401) }
             tolower($0) ~ /^www-authenticate: basic realm="inspector"/ { challenge = 1 }
             END { exit !(unauthorized && challenge) }'
}

if inspector_ready; then
    echo "诊断台已在端口 $port 运行，无需重复启动。"
    exit 0
fi

python_bin=""
for candidate in .venv_inspector/bin/python ../../.venv_inspector/bin/python \
    "${VIRTUAL_ENV:-.venv}/bin/python" ../../.venv/bin/python python3; do
    if "$candidate" -c 'import sys, fastapi, uvicorn, psycopg, pydantic, dotenv; sys.exit(sys.version_info < (3, 11) or pydantic.VERSION.split(".")[0] != "2")' 2>/dev/null; then
        python_bin=$candidate
        break
    fi
done
if [[ -z $python_bin ]]; then
    echo "未找到装好依赖的 Python 3.11+ 环境。请在 $PWD 执行以下命令后重试。" >&2
    echo "python3 -m venv .venv_inspector" >&2
    echo ".venv_inspector/bin/python -m pip install fastapi uvicorn 'psycopg[binary]' 'pydantic>=2' python-dotenv" >&2
    exit 1
fi

"$python_bin" - "$port" <<'PY'
import socket
import sys

port = int(sys.argv[1])
# macOS can allow a wildcard bind alongside a loopback listener. The latter
# would receive our readiness probes instead of the newly launched server.
for host in ("127.0.0.1", "0.0.0.0"):
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
            sock.listen()
        except OSError as exc:
            sys.exit(f"启动失败，无法监听 {host}:{port}（{exc}）。"
                     "请检查已有的本机服务，或用 INSPECTOR_PORT 指定其他端口。")
PY

password_file="$HOME/.config/deep_agent/inspector.password"
if [[ -z ${INSPECTOR_PASSWORD:-} ]]; then
    if [[ -f $password_file ]]; then
        INSPECTOR_PASSWORD=$(<"$password_file")
    else
        if [[ ! -t 0 ]]; then
            echo "首次启动请在终端中运行，或设置 INSPECTOR_PASSWORD。" >&2
            exit 1
        fi
        read -r -s -p "设置诊断台登录密码（保存至 ${password_file}）: " INSPECTOR_PASSWORD
        echo
        if [[ ! $INSPECTOR_PASSWORD =~ [^[:space:]] ]]; then
            echo "密码不能为空。" >&2
            exit 1
        fi
        mkdir -p "$(dirname "$password_file")"
        (set -C; printf '%s\n' "$INSPECTOR_PASSWORD" > "$password_file")
    fi
fi

INSPECTOR_PASSWORD="$INSPECTOR_PASSWORD" nohup "$python_bin" . --host 0.0.0.0 --port "$port" \
    >> "$log" 2>&1 < /dev/null &
pid=$!
unset INSPECTOR_PASSWORD
for ((i=0; i<50; i++)); do
    if ! kill -0 "$pid" 2>/dev/null; then
        echo "诊断台启动失败，最近的日志如下" >&2
        tail -n 15 "$log" >&2
        exit 1
    fi
    if inspector_ready; then
        echo "诊断台已启动，PID ${pid}，用户名 inspector"
        echo "访问 http://服务器IP:$port/ （仅限可信内网或 VPN）"
        echo "日志 $log"
        exit 0
    fi
    sleep 0.2
done
echo "未能确认诊断台就绪，请检查 PID $pid 和 $log" >&2
exit 1
