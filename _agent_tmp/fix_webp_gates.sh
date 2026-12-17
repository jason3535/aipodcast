#!/bin/zsh
cd /Users/jason/CascadeProjects/aipodcast
OUT=_agent_tmp/fix_webp.txt
: > "$OUT"
echo "search py" >> "$OUT"
which -a python3 >> "$OUT"
command -v cwebp >> "$OUT"; command -v magick >> "$OUT"; command -v convert >> "$OUT"
PY=
for cand in /opt/homebrew/bin/python3.12 /opt/homebrew/bin/python3.11 /opt/homebrew/bin/python3.13 /opt/homebrew/bin/python3 /usr/bin/python3; do
  if [[ -x $cand ]]; then
    if $cand -c 'from PIL import Image' 2>/dev/null; then PY=$cand; break; fi
  fi
done
echo "PIL_PY=$PY" >> "$OUT"
if [[ -z $PY ]]; then
  /opt/homebrew/bin/python3 -m pip install --user Pillow >>"$OUT" 2>&1 || true
  if /opt/homebrew/bin/python3 -c 'from PIL import Image' 2>/dev/null; then PY=/opt/homebrew/bin/python3; fi
fi
echo "FINAL_PY=$PY" >> "$OUT"
if [[ -n $PY ]]; then
  $PY pipeline/webp_avatars.py >> "$OUT" 2>&1
  $PY pipeline/gen_og_cards.py --site aipodcast >> "$OUT" 2>&1
else
  if command -v cwebp >/dev/null; then
    cwebp -q 85 assets/people/jackclark.jpg -o assets/people/jackclark.webp >> "$OUT" 2>&1
  else
    echo "NO PIL AND NO cwebp" >> "$OUT"
  fi
fi
ls -la assets/people/jackclark.jpg assets/people/jackclark.webp og/e/jackclark-skynews-2026.jpg og/pp/jackclark.jpg 2>>"$OUT" | tee -a "$OUT"
python3 - <<'PY' >> "$OUT" 2>&1
from pathlib import Path
p=Path('pipeline/postingest.sh')
t=p.read_text(encoding='utf-8')
bad='python3 pipeline/push_notify.py --site aipodcast --ids "${ids[@]}" --dry-run'
good='python3 pipeline/push_notify.py --site aipodcast --ids "${ids[@]}"'
if bad in t:
    p.write_text(t.replace(bad, good, 1), encoding='utf-8')
    print('restored postingest (removed --dry-run)')
else:
    print('dry-run marker not found; lines:')
    for i,line in enumerate(t.splitlines(),1):
        if 'push_notify' in line: print(i, repr(line))
PY
rg -n 'push_notify' pipeline/postingest.sh >> "$OUT"
set -a; . pipeline/.env; set +a
export HTTPS_PROXY="${HTTPS_PROXY:-http://127.0.0.1:7890}" HTTP_PROXY="${HTTP_PROXY:-http://127.0.0.1:7890}"
node pipeline/build_share_pages.js | tee -a "$OUT" | tail -1
node -e 'new Function(require("fs").readFileSync("app.js","utf8")); console.log("app.js syntax OK")' >> "$OUT"
python3 pipeline/fix_terms.py --check >> "$OUT" 2>&1
node pipeline/check_es_compat.js app.js >> "$OUT" 2>&1
python3 pipeline/check_guest_names.py --check >> "$OUT" 2>&1
node pipeline/check_index_ep_sync.js >> "$OUT" 2>&1
node pipeline/check_artifacts.js >> "$OUT" 2>&1
node pipeline/audit_completeness.js jackclark-skynews-2026 >> "$OUT" 2>&1
echo GATES_DONE >> "$OUT"
