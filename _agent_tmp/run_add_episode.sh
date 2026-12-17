#!/bin/zsh
set -e
cd /Users/jason/CascadeProjects/aipodcast
set -a; . pipeline/.env; set +a
export HTTPS_PROXY="${HTTPS_PROXY:-http://127.0.0.1:7890}" HTTP_PROXY="${HTTP_PROXY:-http://127.0.0.1:7890}"

# syntax check after person insert
node -e 'new Function(require("fs").readFileSync("app.js","utf8")); console.log("app.js syntax OK")'

# confirm jackclark in PEOPLE and PHOTOS
python3 - <<'PY'
from pathlib import Path
import re
t=Path('app.js').read_text(encoding='utf-8')
assert "'jackclark':" in t
m=re.search(r"const PHOTOS\s*=\s*new Set\(\[(.*?)\]\)", t, re.S)
assert m and "'jackclark'" in m.group(1)
print('person+photo registered')
print('avatar exists', Path('assets/people/jackclark.jpg').exists())
PY

echo "START add_episode $(date)"
python3 pipeline/add_episode.py \
  --url "https://www.youtube.com/watch?v=4JYEDaWYfY0" \
  --pid jackclark \
  --guest "Jack" \
  --pod-en "Sky News" \
  --pod-zh "天空新闻" \
  --fields safety,nlp \
  --date 2026-12-15 \
  --min 25 \
  --title-en "Get Some Sleep: Anthropic Co-founder Jack Clark on What is Coming Next in AI" \
  --title-zh "先去睡一觉：Anthropic 联合创始人杰克·克拉克谈 AI 下一步" \
  > _agent_tmp/add_episode.out 2> _agent_tmp/add_episode.err
echo "END add_episode $(date) exit:$?"
