#!/bin/bash
set -euo pipefail
cd -- "$(dirname -- "$0")"

fail() { printf '%s\n' "$*" >&2; exit 1; }
python_version() {
    command -v "$1" >/dev/null 2>&1 &&
        "$1" -c 'import sys; v = sys.version_info[:2]; print(f"{v[0]}{v[1]}") if v in ((3, 11), (3, 12)) else sys.exit(1)' 2>/dev/null
}

mode="${1:-}"
case "$mode" in
    ""|--check|--setup-only) ;;
    *) fail "用法 bash start.command [--check | --setup-only]" ;;
esac

python="${DANCE_PYTHON:-}"
if [[ -n "$python" ]]; then
    version="$(python_version "$python")" || fail "DANCE_PYTHON 必须指向 Python 3.11 或 3.12。"
else
    for candidate in "${DANCE_VENV:+$DANCE_VENV/bin/python}" \
        .venv/bin/python .venv-py312/bin/python .venv-py311/bin/python \
        python3.12 python3.11 python3 \
        "${HOME:-}/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3"; do
        if [[ -n "$candidate" ]] && version="$(python_version "$candidate")"; then
            python="$candidate"
            break
        fi
    done
    [[ -n "$python" ]] || fail "此项目需要 Python 3.12 或 3.11。请安装后重试，或用 DANCE_PYTHON 指定解释器。"
fi

venv="${DANCE_VENV:-.venv}"
if [[ -z "${DANCE_VENV:-}" && ( -e .venv || -L .venv ) ]]; then
    if [[ "$(python_version .venv/bin/python || true)" != "$version" ]]; then
        venv=".venv-py$version"
        printf '保留现有 .venv，本项目使用 %s。\n' "$venv"
    fi
fi
env_python="$venv/bin/python"
if [[ -e "$venv" || -L "$venv" ]]; then
    [[ "$(python_version "$env_python" || true)" == "$version" ]] ||
        fail "现有环境 $venv 版本不符或不可用。请用 DANCE_VENV 指定一个新目录。"
    python_for_check="$env_python"
else
    python_for_check="$python"
fi
printf 'Python 环境 %s（%s）\n' "$venv" "$("$python_for_check" --version)"
[[ "$mode" != "--check" ]] || exit 0

if [[ ! -x "$env_python" ]]; then
    "$python" -m venv "$venv"
fi

if ! "$env_python" - <<'PY'
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

for line in Path("requirements.txt").read_text().splitlines():
    line = line.strip()
    if not line or line.startswith("#"):
        continue
    package, expected = line.split("==", 1)
    try:
        if version(package) != expected:
            raise SystemExit(1)
    except PackageNotFoundError:
        raise SystemExit(1)
PY
then
    "$env_python" -m pip install -r requirements.txt
fi

"$env_python" -m scripts.setup_model
if [[ ! -f frontend/dist/index.html ]]; then
    command -v npm >/dev/null 2>&1 || fail "缺少已构建的前端。请从下载包启动，或安装 Node.js 22 和 npm。"
    npm ci --prefix frontend
    npm run build --prefix frontend
fi

[[ "$mode" != "--setup-only" ]] || exit 0
port="${DANCE_PORT:-8002}"
printf '浏览器地址 http://127.0.0.1:%s\n' "$port"
exec "$env_python" -m uvicorn backend.app.main:app --host 127.0.0.1 --port "$port"
