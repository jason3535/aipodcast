#!/bin/zsh
set -e
cd /Users/jason/CascadeProjects/aipodcast
OUT=_agent_tmp/og_commit.txt
: > "$OUT"
for v in .venv/bin/python venv/bin/python pipeline/.venv/bin/python /Users/jason/.venv/aipodcast/bin/python; do
  if [[ -x $v ]] && $v -c 'from PIL import Image' 2>/dev/null; then echo FOUND $v >> "$OUT"; PY=$v; break; fi
done
if [[ -z ${PY:-} ]]; then
  /opt/homebrew/bin/python3 -m venv _agent_tmp/pyvenv >>"$OUT" 2>&1
  _agent_tmp/pyvenv/bin/pip install -q Pillow >>"$OUT" 2>&1
  PY=_agent_tmp/pyvenv/bin/python
fi
echo USING $PY >> "$OUT"
set -a; . pipeline/.env; set +a
export HTTPS_PROXY="${HTTPS_PROXY:-http://127.0.0.1:7890}" HTTP_PROXY="${HTTP_PROXY:-http://127.0.0.1:7890}"
$PY pipeline/gen_og_cards.py --site aipodcast >> "$OUT" 2>&1
ls -la og/e/jackclark-skynews-2026.jpg og/pp/jackclark.jpg >> "$OUT" 2>&1
python3 - <<'PY' >> "$OUT" 2>&1
from pathlib import Path
t=Path('pipeline/postingest.sh').read_text(encoding='utf-8')
lines=[(i,ln) for i,ln in enumerate(t.splitlines(),1) if 'push_notify' in ln]
print('push_notify lines', lines)
assert all('--dry-run' not in ln for _,ln in lines)
print('postingest clean')
PY
echo "==== git status ====" >> "$OUT"
git status -sb >> "$OUT"
git check-ignore -v _agent_tmp >/dev/null 2>&1 || echo "_agent_tmp not ignored" >> "$OUT"
git add -u -- app.js data e feed.xml index.html kindle llms.txt mcp-data pipeline/transcripts pp push-latest.json sitemap.xml assets/people og
git add assets/people/jackclark.jpg assets/people/jackclark.webp e/jackclark-skynews-2026/index.html pp/jackclark/index.html mcp-data/ep/jackclark-skynews-2026.json pipeline/transcripts/ep_4JYEDaWYfY0.json og/e/jackclark-skynews-2026.jpg og/pp/jackclark.jpg 2>>"$OUT" || true
git status -sb >> "$OUT"
git diff --cached --stat >> "$OUT"
