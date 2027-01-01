#!/bin/bash
# Source checkout entry point. No embedded images or installation archives.
set -eu

root=$(CDPATH='' cd -P -- "$(dirname -- "$0")" && pwd)
if [ ! -f "$root/scripts/source_install.py" ]; then
    printf '%s\n' '请在完整的 linux-AIOps 源码目录中运行 install.sh。' >&2
    exit 1
fi
if ! command -v python3 >/dev/null 2>&1 ||
   ! python3 -I -B -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    printf '%s\n' '需要 Python 3.11 或更高版本。' >&2
    exit 1
fi
exec python3 -I -B -X utf8 "$root/scripts/source_install.py" "$@"
