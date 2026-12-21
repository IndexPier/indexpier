#!/usr/bin/env bash
# Build outside the editable install so that normal tests still use -O3.
set -euo pipefail
stage=$(mktemp -d)
trap 'unset LD_PRELOAD; rm -rf -- "$stage"' EXIT
cp -R src/indexpier "$stage/"
suffix=$(python -c 'import sysconfig; print(sysconfig.get_config_var("EXT_SUFFIX"))')
include=$(python -c 'import sysconfig; print(sysconfig.get_path("include"))')
g++ -std=c++17 -g -O1 -ffp-contract=off -fPIC -shared -fno-omit-frame-pointer \
    -fsanitize=address,undefined -fno-sanitize-recover=all -I"$include" \
    src/indexpier/_native.cpp -o "$stage/indexpier/_native$suffix"
export PYTHONPATH="$stage" PYTHONMALLOC=malloc
export ASAN_OPTIONS="${ASAN_OPTIONS:-detect_leaks=0:halt_on_error=1}"
export UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1
export LD_PRELOAD="$(g++ -print-file-name=libasan.so):$(g++ -print-file-name=libstdc++.so.6)"
python -c 'import os, indexpier._native as n; print(n.__file__); assert n.__file__.startswith(os.environ["PYTHONPATH"] + "/")'
python -m unittest discover -s tests -v
