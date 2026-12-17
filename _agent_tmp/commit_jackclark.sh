#!/bin/zsh
set -e
cd /Users/jason/CascadeProjects/aipodcast
OUT=_agent_tmp/commit_out.txt
: > "$OUT"
ls -la kindle/api/sources/jackclark/ >> "$OUT"
git add kindle/api/sources/jackclark/
git add og/e/bosworth-poweron-2026.jpg og/e/johnternus-omrpodca-2026.jpg 2>>"$OUT" || true
python3 - <<'PY' >> "$OUT" 2>&1
from pathlib import Path
import json, re
roots=[Path('/Users/jason/ai-scholar-graph'), Path('/Users/jason/CascadeProjects/ai-scholar-graph'), Path.home()/'ai-scholar-graph']
for r in roots:
    print('root', r, r.exists())
    if r.exists():
        for p in r.rglob('*'):
            if p.is_file() and p.suffix in {'.json','.js','.html'} and p.stat().st_size < 5_000_000:
                try: t=p.read_text(encoding='utf-8', errors='ignore')
                except Exception: continue
                if 'Jack Clark' in t or 'jackclark' in t:
                    print('HIT', p)
PY
rg -n 'jackclark|Jack Clark' /Users/jason/CascadeProjects/ai* /Users/jason/*graph* 2>/dev/null | head -40 >> "$OUT" || true
ls /Users/jason/CascadeProjects | rg -i 'graph|ai-|scholar' >> "$OUT" || true
ls /Users/jason | rg -i 'graph|ai-|scholar' >> "$OUT" || true
python3 - <<'PY' >> "$OUT" 2>&1
from pathlib import Path
import re, json
t=Path('app.js').read_text(encoding='utf-8')
m=re.search(r'const PERSON_ORG=(\{.*?\});', t)
org=json.loads(m.group(1))
print('PERSON_ORG jackclark', org.get('jackclark'))
assert org.get('jackclark')=='Anthropic'
PY
echo "==== staged ====" >> "$OUT"
git status -sb >> "$OUT"
git diff --cached --stat >> "$OUT"
GIT_AUTHOR_NAME='jason3535' GIT_AUTHOR_EMAIL='jason3535@users.noreply.github.com' \
GIT_COMMITTER_NAME='jason3535' GIT_COMMITTER_EMAIL='jason3535@users.noreply.github.com' \
git commit -m "$(cat <<'EOF'
content: 收录 Anthropic 联合创始人 Jack Clark × Sky News《Get Some Sleep》(2026-12-15,25min)——16章双语;新登记人物 jackclark + Sky News;跳过订阅推送
EOF
)" >> "$OUT" 2>&1
echo "==== after commit ====" >> "$OUT"
git log -1 --format="%H%n%an <%ae>%n%cn <%ce>%n%s" >> "$OUT"
git status -sb >> "$OUT"
test -f e/jackclark-skynews-2026/index.html && echo SHARE_PAGE_OK >> "$OUT"
