#!/bin/zsh
cd /Users/jason/CascadeProjects/aipodcast
mkdir -p _agent_tmp
OUT=_agent_tmp/jc_check2.txt
: > "$OUT"
for name in Jack_Clark "Jack_Clark_(entrepreneur)" "Jack_Clark_(British_entrepreneur)"; do
  echo "TRY $name" >> "$OUT"
  code=$(curl -sS -A "AIPodcast/1.0 (personal site)" -o _agent_tmp/jc_wiki.json -w "%{http_code}" --max-time 20 "https://en.wikipedia.org/api/rest_v1/page/summary/$name")
  echo "HTTP $code" >> "$OUT"
  python3 -c 'import json;from pathlib import Path;p=Path("_agent_tmp/jc_wiki.json");print("bytes", p.stat().st_size if p.exists() else None);d=json.loads(p.read_text());print("title", d.get("title"));print("desc", d.get("description"));print("extract", (d.get("extract") or "")[:240]);print("thumb", bool(d.get("thumbnail")));print("type", d.get("type"))' >> "$OUT" 2>&1
done
echo PROXY_TRY >> "$OUT"
curl -sS -A "AIPodcast/1.0" -x http://127.0.0.1:7890 -o _agent_tmp/jc_wiki_proxy.json -w "HTTP %{http_code}\n" --max-time 20 "https://en.wikipedia.org/api/rest_v1/page/summary/Jack_Clark" >> "$OUT" 2>&1
python3 -c 'import json;from pathlib import Path;p=Path("_agent_tmp/jc_wiki_proxy.json");print("proxy bytes", p.stat().st_size if p.exists() else None);
if p.exists() and p.stat().st_size:
  d=json.loads(p.read_text()); print(d.get("title"), d.get("description")); print((d.get("extract") or "")[:200])' >> "$OUT" 2>&1
