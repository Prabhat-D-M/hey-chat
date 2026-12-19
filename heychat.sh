#!/usr/bin/env bash
set -eu
cd "$(dirname "$(readlink -f "$0")")"
export OPENBLAS_NUM_THREADS=1
exec .venv/bin/python -m heychat.app "$@"
