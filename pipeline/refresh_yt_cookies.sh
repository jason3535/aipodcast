#!/bin/bash
# 从 Safari 重新导出 YouTube 登录态给流水线用(说明见 pipeline/ytauth.py)。
# 必须在「终端」里手动运行:终端有完全磁盘访问权限,launchd 没有,读不了 Safari 的 cookie。
# 前提:Safari 里已登录 YouTube。
set -euo pipefail
OUT="$HOME/.config/aipodcast/yt-cookies.txt"
mkdir -p "$(dirname "$OUT")"
TMP="$(mktemp)"; trap 'rm -f "$TMP"' EXIT
yt-dlp --cookies-from-browser safari --cookies "$TMP" --ignore-no-formats-error \
  --skip-download --no-warnings --print "%(duration)s" "https://youtu.be/jNQXAC9IVRw" >/dev/null
# 只留 YouTube/Google 的条目,别把 Safari 里所有站点的 cookie 都落盘
{ grep '^# ' "$TMP" | head -2
  grep -E '^(#HttpOnly_)?(\.youtube\.com|www\.youtube\.com|\.google\.com|accounts\.google\.com)[[:space:]]' "$TMP"; } > "$OUT.new"
chmod 600 "$OUT.new"; mv "$OUT.new" "$OUT"
n=$(grep -c youtube "$OUT" || true)
[ "$n" -gt 0 ] || { echo "✗ 导出的文件里没有 youtube.com 的 cookie,Safari 里登录 YouTube 了吗?"; exit 1; }
echo "✓ 已导出 $n 条 YouTube cookie → $OUT"
