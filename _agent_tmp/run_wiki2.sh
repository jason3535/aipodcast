#!/bin/zsh
cd /Users/jason/CascadeProjects/aipodcast
OUT=_agent_tmp/jc_check3.txt
: > "$OUT"
PROXY=http://127.0.0.1:7890
for name in "Jack_Clark_(journalist)" "Import_AI" "Anthropic" "Jack_Clark_(disambiguation)"; do
  echo "TRY $name" >> "$OUT"
  code=$(curl -sS -A "AIPodcast/1.0" -x "$PROXY" -o _agent_tmp/jc_wiki.json -w "%{http_code}" --max-time 20 "https://en.wikipedia.org/api/rest_v1/page/summary/$name")
  echo "HTTP $code" >> "$OUT"
  python3 -c 'import json;from pathlib import Path;d=json.loads(Path("_agent_tmp/jc_wiki.json").read_text());print("title",d.get("title"));print("desc",d.get("description"));print("extract",(d.get("extract") or "")[:300]);print("thumb",bool(d.get("thumbnail")));print("---")' >> "$OUT" 2>&1
done
# search API
curl -sS -A "AIPodcast/1.0" -x "$PROXY" --max-time 20 --get "https://en.wikipedia.org/w/api.php" --data-urlencode "action=opensearch" --data-urlencode "search=Jack Clark Anthropic" --data-urlencode "limit=10" --data-urlencode "format=json" >> "$OUT"
echo >> "$OUT"
