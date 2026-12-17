#!/bin/zsh
set -e
cd /Users/jason/CascadeProjects/aipodcast
OUT=_agent_tmp/prep_out.txt
: > "$OUT"

python3 - <<'PY' >> "$OUT" 2>&1
from pathlib import Path
import json, re
app_path=Path('app.js')
text=app_path.read_text(encoding='utf-8')
m=re.search(r'(const POD_INFO\s*=\s*)(\{[\s\S]*?\n\});', text)
pods=json.loads(m.group(2))
print('Sky News in POD_INFO?', 'Sky News' in pods)
if 'Sky News' not in pods:
    pods['Sky News']={
        'zh':'天空新闻',
        'host':'Rowland Manthorpe / Sky News',
        'en':"Sky News technology coverage and long-form interviews with leaders shaping AI and tech policy.",
        'cn':'天空新闻科技报道与深度访谈，对话塑造 AI 与科技政策的关键人物。'
    }
    new=m.group(1)+json.dumps(pods, ensure_ascii=False, indent=1)+';'
    text=text[:m.start()]+new+text[m.end():]
    app_path.write_text(text, encoding='utf-8')
    print('registered Sky News POD_INFO')
else:
    print('POD_INFO Sky News:', pods['Sky News'])
eps=json.loads(re.search(r'const EPISODES = (\[.*\]);', text).group(1))
ep=[e for e in eps if e['id']=='jackclark-skynews-2026'][0]
print('EP', json.dumps({k:ep[k] for k in ['id','pid','date','min','tEn','tZh','sEn','sZh','src','pod']}, ensure_ascii=False, indent=2))
tr=json.load(open('pipeline/transcripts/ep_4JYEDaWYfY0.json', encoding='utf-8'))
ts=tr['ts']
print('sections', len(ts))
missing_zh=0; turns=0
for sec in ts:
    for t in sec.get('turns',[]):
        turns+=1
        zh=(t.get('zh') or '').strip(); en=(t.get('en') or '').strip()
        if en and not zh:
            missing_zh+=1
            print('missing zh', sec.get('title'), t.get('spk'), en[:80])
print('turns', turns, 'missing_zh', missing_zh)
print('--- sec13 context ---')
sec=ts[12] if len(ts)>12 else None
if sec:
    print('title', sec.get('tEn') or sec.get('title') or sec.get('tZh'))
    for i,t in enumerate(sec.get('turns',[])[:8]):
        print(i, t.get('spk'), (t.get('zh') or '')[:140])
PY

python3 - <<'PY' >> "$OUT" 2>&1
from pathlib import Path
p=Path('pipeline/postingest.sh')
t=p.read_text(encoding='utf-8')
needle='python3 pipeline/push_notify.py --site aipodcast --ids "${ids[@]}"'
if 'push_notify.py --site aipodcast --ids "${ids[@]}" --dry-run' in t:
    print('already dry-run patched')
elif needle + ' ||' in t or needle in t:
    t2=t.replace(needle, needle + ' --dry-run', 1)
    p.write_text(t2, encoding='utf-8')
    print('patched push_notify --dry-run')
else:
    print('ERROR push_notify line not found')
    for i,line in enumerate(t.splitlines(),1):
        if 'push_notify' in line: print(i, repr(line))
PY
rg -n 'push_notify' pipeline/postingest.sh >> "$OUT"
