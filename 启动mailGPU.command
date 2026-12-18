#!/bin/bash
set -u

fail() {
    printf '%s\n' "$1" >&2
    if [[ -t 0 ]]; then
        read -r -p "按回车键退出。" _
    fi
    exit 1
}

cd "$(dirname "$0")" || fail "无法进入 MAIL-GPU 目录。"
[[ -f server.py && -f static/index.html && -f requirements.txt ]] ||
    fail "请先完整解压 mailGPU.zip，再双击与 server.py 同目录的启动文件。"

echo "正在打开 MAIL-GPU 正式版 ..."
python_bin=""
for candidate in .venv/bin/python /opt/homebrew/bin/python3 /usr/local/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/Current/bin/python3 \
    "$HOME/miniconda3/bin/python3" "$HOME/anaconda3/bin/python3" /opt/anaconda3/bin/python3 python3
do
    if "$candidate" -B -c 'import sys; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1; then
        python_bin="$candidate"
        break
    fi
done
[[ -n "$python_bin" ]] || fail "未找到 Python 3.10 或更高版本。请安装后重新双击启动文件。"

if ! "$python_bin" -B -c 'import fastapi, uvicorn; from pydantic import BaseModel; assert hasattr(BaseModel, "model_validate")' >/dev/null 2>&1; then
    echo "首次运行需要安装依赖，将使用本项目的 .venv 环境。"
    if [[ "$python_bin" != .venv/bin/python ]]; then
        [[ ! -e .venv ]] || fail "项目中的 .venv 无法在此 Mac 上使用。请将项目解压到新目录后重试。"
        "$python_bin" -m venv .venv || fail "无法创建 .venv，请检查项目目录的写入权限和 Python 安装。"
        python_bin=.venv/bin/python
    fi
    "$python_bin" -m pip install -r requirements.txt || fail "依赖安装失败，请检查网络连接和上方提示。"
fi

"$python_bin" -B server.py --open || fail "启动失败，请查看上方提示和 README.md。"
