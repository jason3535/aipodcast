#!/bin/zsh
set -e
cd /Users/jason/CascadeProjects/aipodcast
mkdir -p _agent_tmp assets/people
PROXY=http://127.0.0.1:7890

# 0) cross-site reuse check
python3 - <<'PY'
from pathlib import Path
import re, unicodedata
def norm(s):
    s=unicodedata.normalize('NFKD', s)
    return re.sub(r'[^a-z]','', s.lower())
target=norm('Jack Clark')
roots=[Path('/Users/jason/CascadeProjects/aipodcast'), Path('/Users/jason/CascadeProjects/ai-paper-prototype'), Path('/Users/jason/ai-scholar-graph'), Path('/Users/jason/CascadeProjects/aipaper')]
for root in roots:
    if not root.exists():
        print('missing', root); continue
    app=root/'app.js'
    if not app.exists():
        # scholar graph may differ
        print(root, 'no app.js'); continue
    text=app.read_text(encoding='utf-8')
    # crude: find en:'Jack Clark'
    if "en:'Jack Clark'" in text or 'en:"Jack Clark"' in text:
        print('FOUND name in', root)
    photos=root/'assets'/'people'
    if photos.exists():
        for p in photos.glob('*.jpg'):
            pass
    print(root.name, 'ok')
# search exact
for root in roots:
    app=root/'app.js'
    if not app.exists(): continue
    t=app.read_text(encoding='utf-8')
    import re
    for m in re.finditer(r"'([a-z0-9_]+)':{en:'([^']+)'", t):
        if norm(m.group(2))==target:
            print('HIT', root, m.group(1), m.group(2))
PY

# 1) download personal-site photo via proxy and crop 256
curl -sS -x "$PROXY" -A "AIPodcast/1.0" -L --max-time 30   -o _agent_tmp/jack_clark_src.jpg   "https://jack-clark.net/wp-content/uploads/2025/08/jack-clark.jpg"
python3 - <<'PY'
from PIL import Image
from pathlib import Path
src=Path('_agent_tmp/jack_clark_src.jpg')
print('src bytes', src.stat().st_size)
im=Image.open(src).convert('RGB')
print('size', im.size)
w,h=im.size; s=min(w,h)
# bias crop upward a bit for headroom like add_person
im2=im.crop(((w-s)//2, max(0,(h-s)//3), (w-s)//2+s, max(0,(h-s)//3)+s)).resize((256,256), Image.LANCZOS)
out=Path('assets/people/jackclark.jpg')
im2.save(out, quality=90)
print('wrote', out, out.stat().st_size)
PY

# 2) extract eid logic snippet
python3 - <<'PY'
from pathlib import Path
lines=Path('pipeline/add_episode.py').read_text().splitlines()
for i in range(396, 520):
    print(f'{i+1}:{lines[i]}')
PY
