#!/usr/bin/env python3
"""Insert jackclark into PEOPLE + PHOTOS in app.js. Idempotent."""
from pathlib import Path
import re, sys
APP = Path('/Users/jason/CascadeProjects/aipodcast/app.js')
text = APP.read_text(encoding='utf-8')
if re.search(r"'jackclark'\s*:", text):
    print('PEOPLE already has jackclark')
else:
    entry = (
        "  'jackclark':{en:'Jack Clark',zh:'杰克·克拉克',init:'JC',"
        "tiEn:'Co-founder & Head of Policy, Anthropic',tiZh:'Anthropic 联合创始人兼政策负责人',"
        "fields:['safety','nlp'],\n"
        "    bioEn:'Co-founder of Anthropic and Head of Policy; previously Policy Director at OpenAI. "
        "Author of the Import AI newsletter and a leading voice on AI governance and societal impact.',\n"
        "    bioZh:'Anthropic 联合创始人兼政策负责人；前 OpenAI 政策总监。"
        "《Import AI》通讯作者，AI 治理与社会影响领域的重要声音。'},\n"
    )
    # Insert after opening of PEOPLE = {
    m = re.search(r"const PEOPLE = \{\n", text)
    if not m:
        sys.exit('PEOPLE block not found')
    text = text[:m.end()] + entry + text[m.end():]
    print('inserted PEOPLE entry')

# PHOTOS set
if "'jackclark'" in text[text.find('const PHOTOS'):text.find('const PHOTOS')+5000] if 'const PHOTOS' in text else False:
    # more precise
    pass

m = re.search(r"const PHOTOS\s*=\s*new Set\(\[(.*?)\]\)", text, re.S)
if not m:
    sys.exit('PHOTOS not found')
body = m.group(1)
if "'jackclark'" in body or '"jackclark"' in body:
    print('PHOTOS already has jackclark')
else:
    # insert in alphabetical-ish place near 'jackph' or just before closing
    # find a nearby id to insert after alphabetically: after 'jackph' if present, else append
    if "'jackph'" in body:
        body2 = body.replace("'jackph'", "'jackph','jackclark'", 1)
    else:
        # append before end
        body2 = body.rstrip() + ",'jackclark'"
    text = text[:m.start(1)] + body2 + text[m.end(1):]
    print('inserted PHOTOS jackclark')

APP.write_text(text, encoding='utf-8')
# syntax check later with node
print('done')
# show snippet
t2 = APP.read_text(encoding='utf-8')
i = t2.find("'jackclark'")
print(t2[i:i+450])
