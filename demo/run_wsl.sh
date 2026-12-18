#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")"
export PYTHONDONTWRITEBYTECODE=1
if ! command -v node >/dev/null; then
    for bin in "$HOME"/.local/share/optrsi/deepseek-harness/node-*/bin; do
        if [ -x "$bin/node" ]; then export PATH="$bin:$PATH"; break; fi
    done
fi
if [ -x .venv/bin/python ]; then
    python=.venv/bin/python
else
    python=../../benchmarks/workbuddy-bench/.venv/bin/python
    export PYTHONPATH="$PWD/.local"
    if [ ! -f .local/workbuddy_code_harness/__init__.py ]; then
        "$python" -m pip install --no-deps --no-index --target .local harnesses/*.whl
    fi
fi
exec "$python" run.py "$@"
