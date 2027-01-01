#!/bin/bash
# POSIX shell startup for the single-file offline Linux installer.
set -eu

fail() {
    printf '%s\n' "$1" >&2
    exit 1
}

case $0 in
    /*) installer=$0 ;;
    *) installer=$PWD/$0 ;;
esac

payload_start=@START@
payload_size=@SIZE@
payload_sha256=@SHA256@
for tool in wc tail sha256sum; do
    command -v "$tool" >/dev/null 2>&1 || fail "缺少系统命令：$tool"
done
[ -f "$installer" ] || fail '请在 Linux 上以 sh install.sh 运行本地安装文件。'
length=$(wc -c < "$installer")
[ "$length" -eq "$((payload_start - 1 + payload_size))" ] || fail '文件长度不符，安装已终止。'
sum=$(tail -c "+$payload_start" "$installer" | sha256sum)
[ "${sum%% *}" = "$payload_sha256" ] || fail '安装文件校验失败，安装已终止。'

if [ "${1:-}" = "--verify" ]; then
    [ "$#" -eq 1 ] || fail '--verify 需单独使用。'
    printf '%s\n' '安装文件校验通过。'
    exit 0
fi

command -v python3 >/dev/null 2>&1 || fail '需要 Python 3.11 或更高版本。'
python3 -I -B -c 'import sys; sys.exit(sys.version_info < (3, 11))' ||
    fail '需要 Python 3.11 或更高版本。'

# Hand the original terminal and arguments to the embedded application.
exec python3 -I -B -X utf8 "$installer" "$@"
exit 1
