#!/bin/zsh
set -e
cd /Users/jason/CascadeProjects/aipodcast
PROXY=http://127.0.0.1:7890
mkdir -p _agent_tmp assets/people

# find python with PIL
for py in python3 /opt/homebrew/bin/python3 /usr/bin/python3; do
  echo TRY_PY $py
  $py -c 'from PIL import Image; print("PIL OK", Image.__version__)' && PY=$py && break
done
# venv?
if [[ -z ${PY:-} ]]; then
  ls -d .venv venv pipeline/.venv 2>/dev/null || true
  for v in .venv/bin/python venv/bin/python pipeline/.venv/bin/python; do
    if [[ -x $v ]]; then
      $v -c 'from PIL import Image; print("PIL OK venv")' && PY=$v && break
    fi
  done
fi
echo USING ${PY:-NONE}

curl -sS -x "$PROXY" -A "AIPodcast/1.0" -L --max-time 30   -o _agent_tmp/jack_clark_src.jpg   "https://jack-clark.net/wp-content/uploads/2025/08/jack-clark.jpg"
ls -la _agent_tmp/jack_clark_src.jpg

if [[ -n ${PY:-} ]]; then
  $PY - <<'PY'
from PIL import Image
from pathlib import Path
src=Path('_agent_tmp/jack_clark_src.jpg')
im=Image.open(src).convert('RGB'); print('size', im.size)
w,h=im.size; s=min(w,h)
im2=im.crop(((w-s)//2, max(0,(h-s)//3), (w-s)//2+s, max(0,(h-s)//3)+s)).resize((256,256), Image.LANCZOS)
out=Path('assets/people/jackclark.jpg'); im2.save(out, quality=90); print('wrote', out, out.stat().st_size)
PY
else
  # macOS sips fallback: square center-ish then resize
  sips -g pixelWidth -g pixelHeight _agent_tmp/jack_clark_src.jpg
  # crop to square using sips --cropToHeightWidth
  /usr/bin/sips -c 800 800 _agent_tmp/jack_clark_src.jpg --out _agent_tmp/jack_clark_sq.jpg >/dev/null
  /usr/bin/sips -z 256 256 _agent_tmp/jack_clark_sq.jpg --out assets/people/jackclark.jpg >/dev/null
  ls -la assets/people/jackclark.jpg
fi

# dump eid section
$PY - <<'PY' 2>/dev/null || python3 - <<'PY'
from pathlib import Path
lines=Path('pipeline/add_episode.py').read_text().splitlines()
for i in range(396, min(560, len(lines))):
    print(f'{i+1}:{lines[i]}')
PY
