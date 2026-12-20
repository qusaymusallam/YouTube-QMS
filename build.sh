#!/bin/sh
# YouTube QMS builder launcher (Linux / macOS).
set -eu
cd "$(dirname "$0")"
if command -v python3 >/dev/null 2>&1; then
    exec python3 build.py "$@"
elif command -v python >/dev/null 2>&1; then
    exec python build.py "$@"
else
    echo "Python 3.9+ is required: https://www.python.org/downloads/" >&2
    exit 1
fi
