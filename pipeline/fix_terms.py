#!/usr/bin/env python3
"""fix_terms.py — 把自动字幕里 Anthropic 产品名的误听统一改回正确写法。

YouTube 自动字幕把 Claude 听成 Cloud/Claw/Cloth/Clock/Clod 是常态(2026-08 全站攒了
~430 处:cloud code 142、cloud co-work 15、clockcode 12…)。每轮收录后跑一遍,
所以它必须**幂等**且**只动高置信的多词组合**——单独一个 "cloud" 绝不碰
(Google Cloud、cloud computing 都是真的)。

排除:best-in-class code / world-class coding 里的 "class code" 不是误听。

用法:python3 pipeline/fix_terms.py [--check]   --check 只报数不改(给门禁用)
"""
import json, re, sys, glob, os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 误听变体 → 正确产品名。key 是正则(不含边界),value 是替换后的正确写法。
VAR = r"(?:cloud|claw|clawed|cloth|clock|clod|klaude|klaud|glaude|cla)"
# 边界不用 \b:Python 的 \b 把 CJK 当词字符,「与Whimo基础模型」这类中文紧贴场景会漏
# (2026-08-10 实测漏网)。改用「前后不是拉丁字母」的环视。
BL, BR = r"(?<![A-Za-z])", r"(?![A-Za-z])"
# Grock 分流用:命中这些词说明在聊推理芯片,那个 Grock 指的是 Groq 而不是 xAI 的 Grok。
_CHIPCTX = re.compile(r"Cerebr|LPU|chip|芯片|wafer|NVLink|推理芯片", re.I)

_CODEXCTX = re.compile(r"OpenAI|Claude Code|Cowork|co-work|agents?|ChatGPT|Grok Bot|Rockbot|coding|GPT-", re.I)
_CODECCTX = re.compile(r"MP3|FFmpeg|video|audio|compression|编解码|视频|音频|decod|encod", re.I)
RULES = [
    (re.compile(BL+r"clockcode"+BR, re.I), "Claude Code"),
    (re.compile(BL+rf"{VAR}\s?(codes)"+BR, re.I), "Claude Codes"),
    (re.compile(BL+rf"{VAR}\s?(coding)"+BR, re.I), "Claude Coding"),
    (re.compile(BL+rf"{VAR}\s?(code)"+BR, re.I), "Claude Code"),
    (re.compile(BL+rf"{VAR}\s?(co-?work)"+BR, re.I), "Claude Cowork"),
    (re.compile(BL+rf"{VAR}\s?(desktop)"+BR, re.I), "Claude Desktop"),
    (re.compile(BL+rf"{VAR}\s?(opus)"+BR, re.I), "Claude Opus"),
    (re.compile(BL+rf"{VAR}\s?(sonnet)"+BR, re.I), "Claude Sonnet"),
    (re.compile(BL+rf"{VAR}\s?(haiku)"+BR, re.I), "Claude Haiku"),
    (re.compile(BL+r"cloud for chrome"+BR, re.I), "Claude for Chrome"),
    (re.compile(BL+rf"{VAR}\s?(tag)"+BR, re.I), "Claude Tag"),                 # 2026-09-29 Thariq 期:cloud tag/claw tag ×10
    (re.compile(BL+rf"{VAR}[\s.]?(md)"+BR, re.I), "CLAUDE.md"),                 # cloud MD / cloud.md / cloud. MD
    (re.compile(BL+rf"{VAR}\s?(mods)"+BR, re.I), "Claude Mods"),
    # 只在明确是误听变体时才碰 agent/skill——"cloud agent" 可能真指云端智能体,故排除 cloud
    (re.compile(BL+r"(?:claw|clawed|cloth|clock|clod|klaude|klaud|glaude)\s?(agents?)"+BR, re.I), "Claude agent"),
    (re.compile(BL+r"(?:claw|clawed|cloth|clock|clod|klaude|klaud|glaude)\s?(skills?)"+BR, re.I), "Claude Skill"),
    (re.compile(r"云代码"), "Claude Code"),                                       # 中文侧:译者把 Cloud Code 直译成「云代码」
    # ---- ChatGPT(2026-10-09 用户报 embiricos 期:chatbt) ----
    (re.compile(BL+r"chat\s?(?:bt|gbt|gtp|jpt|g\.p\.t\.?)"+BR, re.I), "ChatGPT"),
    (re.compile(BL+r"chat\s?(?:bt|gbt|gtp|jpt)s"+BR, re.I), "ChatGPTs"),
    # ---- OpenAI Codex(2026-10-09 用户报 embiricos 期) ----
    # 自动字幕把 Codex 听成 Codeex/codeex,全站 51 处(10 期)。"codecs" 不动:多数真指音视频编解码。
    (re.compile(BL+r"Codeex"+BR, re.I), "Codex"),
    # "codecs" 两可:MP3/FFmpeg/视频编解码是真的;挨着 OpenAI/Claude Code/Cowork/agent/ChatGPT 的才是 Codex 误听。
    (re.compile(BL+r"codecs"+BR, re.I),
     lambda m: "Codex" if (_CODEXCTX.search(m.string[max(0, m.start()-160):m.start()+160])
                           and not _CODECCTX.search(m.string[max(0, m.start()-160):m.start()+160])) else m.group(0)),
    # ---- Grok / Groq / Cerebras(2026-09-14 用户报) ----
    # ⚠️ Grok(xAI 的模型)与 Groq(做 LPU 的推理芯片公司)是**两家**,自动字幕都听成 "Grock",
    # 一律替换必然改错一半。全站扫出 54 处 Grock:50 处指 xAI,4 处指芯片公司
    # (Greg Brockman 聊「Cerebras 或 Groq 这些新玩家」、Sean Lie 说「成千上万个 Groq LPU」)。
    # 所以 bare Grock 用函数式替换,看前后 160 字符有没有芯片语境词再决定。
    # "Grok Bot" 是准确写法;自动字幕把它听成 Grockpot / Grockbot,这两条必须排在 bare 规则前。
    (re.compile(BL+r"Grockpots?"+BR), "Grok Bot"),
    (re.compile(BL+r"Gro(?:[ck]{1,2}k|g)bots"+BR, re.I), "Grok Bots"),  # 2026-10-28 Lauren Tan×Pocock 期听成 Grogbot ×8
    (re.compile(BL+r"Gro(?:[ck]{1,2}k|g)bot"+BR, re.I), "Grok Bot"),
    (re.compile(BL+r"Graph ?bots"+BR), "Grok Bots"),  # 2026-10-28 同期另一种误听 Graphbot ×13(Grok Bot 产品名,没有叫 Graphbot 的东西)
    (re.compile(BL+r"Graph ?bot"+BR), "Grok Bot"),
    # 2026-11-13 Grok Bot 团队补收 6 期又冒出三种:Grobot ×8(Roshan Dev Docs 期)、Grothbot、Grog bots(分写)。
    (re.compile(BL+r"Gro(?:th)?bots"+BR), "Grok Bots"),
    (re.compile(BL+r"Gro(?:th)?bot"+BR), "Grok Bot"),
    # 2026-11-21:Groq 是芯片公司,没有 Groq Bot 产品;laurentan-mattpalm / dhh-lexfridm 里都是 Grok Bot。
    # 术语表早有这条变体,但这里没规则,cron 收录时没修掉、被 check_transcript 拦下。
    (re.compile(BL+r"Groq ?bots"+BR, re.I), "Grok Bots"),
    (re.compile(BL+r"Groq ?bot"+BR, re.I), "Grok Bot"),
    # 同日:Elon 的芯片厂 Terafab 被写成 TerraFab / Terra Fab / terrafab(brettadcock / elon ×2 / aravind)
    (re.compile(BL+r"Terra ?[Ff]ab"+BR, re.I), "Terafab"),
    # 2026-12-05 补收 elon-mattpoci-2026c / paulcopplestone-ycombina-2026b:glossary 早登记、fix_terms 漏规则
    (re.compile(BL+r"Star[ -]Mind"+BR), "StarMind"),
    (re.compile(BL+r"(?:Open[ -]?Clots?|Oculots?|Open[ -]?Claps?)"+BR), "OpenClaw"),
    # 2026-11-21 用户报:Brett Adcock 的 AI 公司 Hark(产品 Hark Pro)被写成 HARQ(brettadcock-peterhdi 「HARQ Pro」),
    # 另有 3 期全大写 HARK。HARQ 只区分大小写匹配(通信术语 HARQ 不会出现在这类节目;真出现也只会是全大写+上下文 ARQ)。
    (re.compile(BL+r"HARQ"+BR), "Hark"),
    (re.compile(BL+r"HARK"+BR), "Hark"),
    (re.compile(BL+r"Gro[gk] bots"+BR), "Grok Bots"),
    (re.compile(BL+r"Grock模型"), "Grok 模型"),
    # 2026-11-15 laurentan-ycombina/aiinside-2026b:大写 B 的 GraphBot、小写 rockbot 漏网(上面两条区分大小写);
    # pstack 又被听成 P Sack / PSAC / Pystack;/poteto-mode 被听成 potato mode。都是连写专名,无正常词撞车。
    (re.compile(BL+r"(?:Graph|graph)Bots"+BR), "Grok Bots"),
    (re.compile(BL+r"(?:Graph|graph)Bot"+BR), "Grok Bot"),
    (re.compile(BL+r"rock ?bots"+BR, re.I), "Grok Bots"),
    (re.compile(BL+r"rock ?bot"+BR, re.I), "Grok Bot"),
    (re.compile(BL+r"(?:P[ -]?Sack|PSAC|Pystack|P[ -][Ss]tack|PP[ -]?stack)"+BR), "pstack"),   # 2026-12-05 laurentan-latentsp:P Stack/P-Stack ×18;2026-12-26 laurentan-mattpalm-2026b 小写 P-stack ×2
    (re.compile(BL+r"(?:GSAC|G[ -][Ss]tack|G[ -]?Sack)"+BR), "gstack"),   # 2026-12-05 garrytan-thebuild:G Stack ×4
    (re.compile(BL+r"Grob ?ots?"+BR), "Grok Bot"),   # 2026-11-15 laurentan-ycombina-2026 中文译文把 Grok Bot 拆成「Grob ot」   # 同期 Garry Tan 的 gstack 听成 GSAC
    (re.compile(BL+r"potato[ -]mode"+BR, re.I), "poteto-mode"),
    (re.compile(r"potato ?模式", re.I), "poteto-mode"),
    (re.compile(BL+r"grock"+BR, re.I),
     lambda m: "Groq" if _CHIPCTX.search(m.string[max(0, m.start()-160):m.start()+160]) else "Grok"),
    # 格洛克 是手枪 Glock 的标准译名,用在 xAI 的模型上会让人看岔(全站 4 处,都在
    # elon-thejoero-2025 的标题和导语里)。站上统一用英文 Grok,不做音译。
    (re.compile(r"格洛克"), "Grok"),
    # Cerebras 同类误听:Cerebrus 22 处 + Cerebra 2 处(vs 正确写法 219 处)。
    (re.compile(BL+r"Cerebrus"+BR, re.I), "Cerebras"),
    (re.compile(BL+r"Cerebra"+r"(?![A-Za-z])"), "Cerebras"),
    # ---- 其他品牌误听(2026-08-10 起) ----
    # Waymo → 自动字幕常听成 Whimo(全站曾攒 58 处,散布在 6 期);"way mo" 只匹配全小写,
    # 防误伤 "the way Mo Gawdat…" 这类句中人名(Mo 大写)与 "way more"(\b 挡住)。
    (re.compile(BL+r"Wh[iy]mo"+BR, re.I), "Waymo"),
    (re.compile(BL+r"Replet"+BR), "Replit"),                                  # 2026-10-06 Amjad×Times 期 ×22,另 4 期残留;Replit=Amjad Masad 的公司
    (re.compile(BL+r"way mo"+BR), "Waymo"),
    # Carl Pei(Nothing 创始人)→ 自动字幕听成 Carl Pay / Pie / Pay-e(2026-08-15 用户报,
    # 该期正确写法有 23 处、误写 4 处,英文与中文正文里都有)。只匹配这几个确定的误写,
    # 不含正确的 "Pei" —— 否则 --check 门禁会永远报"待修 N 处"。
    (re.compile(BL+r"Carl\s+P(?:ay|ie|aye|eh)"+BR), "Carl Pei"),
    # Meizu(魅族)→ 自动字幕听成 Mazu/Matzu/Mazoo(2026-08-18 用户报,carlpei-accesspo-2025
    # 里 6 处,英文正文、中文译文、章节标题都有)。Carl 早年那段「在中国电脑市场买到一台
    # 不输 iPod 的 MP3」讲的就是魅族。
    # 注意:Mazu 也是妈祖/马祖的拼音,本库目前无此语境;若将来收录相关内容需给这条加限定。
    (re.compile(BL+r"Ma(?:tzu|zoo|zu)"+BR), "Meizu"),
    # ---- 2026-08-24 周巡检发现的新人物/新公司名误听(全新嘉宾没有站内先验,全靠音译) ----
    # Anthropic → 听成 Enthropic/Enthropics(dylanpatel-semianal-2026、arvindjain-20vcwith-2026
    # 两期独立出现,同一批系统性误听)。拼写含多余的 h,与真实单词 entropic 不冲突。
    (re.compile(BL+r"Enthropics"+BR, re.I), "Anthropic's"),
    (re.compile(BL+r"Enthropic"+BR, re.I), "Anthropic"),
    # Netic(melisatokmak 创业公司)→ 同一期里听成 NetC / ETIC 两种变体。
    # 注意:ETIC 也是语言学/人类学里 emic-etic 对照的通用词根,若将来收录相关内容需加限定。
    (re.compile(BL+r"NetC"+BR), "Netic"),
    (re.compile(BL+r"ETIC"+BR), "Netic"),
    # Zynga(Mark Pincus 创业公司)→ 听成 Zinga / Zenga(pincus-motleyfo-2026、
    # pincus-ycombina-2026 两期都有,同一期内常与正确写法混杂出现)。
    (re.compile(BL+r"Zinga"+BR), "Zynga"),
    (re.compile(BL+r"Zenga"+BR), "Zynga"),
    # MineDojo(Jim Fan 在 NVIDIA 的项目,Minecraft 里的具身智能体)→ 听成 MindDojo。
    (re.compile(BL+r"MindDojo"+BR), "MineDojo"),
    # Jerry Tworek(Core Automation 创始人,原 OpenAI 研究副总裁)→ 听成 Tourk/Torek/Twerk。
    # 2026-08-26 tworek-mts-2026 里 Tourk 4 次、正确写法仅 2 次。姓氏冷门,音译必错。
    (re.compile(BL+r"Jerry\s+T(?:ourk|orek|werk|urek)"+BR, re.I), "Jerry Tworek"),
    # ---- 嘉宾姓氏误听(2026-08-28 全库扫出 6 处)----
    # 都出现在主持人开场介绍嘉宾的位置,且各自那期里**正确写法零次出现**(不是混用,是全错)。
    # 现有 check_guest_names 判据是「首字母相同且编辑距离≤2」,这 6 个全部超阈值而漏网:
    # Churnney/Cherny 距离 3、Carllo/Crivello 距离 4、Del/Dalrymple 距离 7、Wong/Huang 首字母都不同。
    # 第二批(同日扫出):判据只在**英文正文**上跑、且要求正确姓氏该期零出现,
    # 比在全 json 上扫准得多(全 json 会把中文段和 insights 里的噪音也算进来)。
    (re.compile(BL+r"Fiona\s+Fun"+BR), "Fiona Fung"),
    (re.compile(BL+r"Philip\s+Kyle"+BR), "Philip Kiely"),
    (re.compile(BL+r"Mark\s+Pink(?:inis)?"+BR), "Mark Pincus"),
    (re.compile(BL+r"Travis\s+Kanic"+BR), "Travis Kalanick"),
    (re.compile(BL+r"Jerry\s+Torque"+BR), "Jerry Tworek"),
    (re.compile(BL+r"Matt\s+Sers"+BR), "Matt Sellers"),
    # Baseten(AI 推理平台)→ 听成 "Base 10"。philipkiely 那期主持人介绍时说的就是它。
    # BR 只挡字母不挡数字,"Base 100" 会被替成 "Baseten0" —— 必须显式排除后随数字。
    (re.compile(BL+r"Base\s+10(?![\d.])"+BR), "Baseten"),
    (re.compile(BL+r"Boris\s+Churnn?ey"+BR, re.I), "Boris Cherny"),
    (re.compile(BL+r"Flo\s+Car+l+o"+BR, re.I), "Flo Crivello"),
    (re.compile(BL+r"Noam\s+Seagull"+BR, re.I), "Noam Segal"),
    (re.compile(BL+r"Jensen\s+Wong"+BR, re.I), "Jensen Huang"),
    (re.compile(BL+r"Scott\s+Woo"+BR, re.I), "Scott Wu"),
    # davidad 本名 David Dalrymple,自动字幕听成 "David Del Rimple"/"David Del"
    (re.compile(BL+r"David\s+Del\s*Rimple"+BR, re.I), "David Dalrymple"),
    # Grok Bot(xAI 2026-08-11 发布的常驻 agent 产品)→ 听成 Grockbot/Grokbot/Grock Bot。
    # johnbai-diveclub-2026 整期 38 处全错,官方视频简介与封面均作 "Grok Bot"(两个词)。
    (re.compile(BL+r"Groc?kbot"+BR, re.I), "Grok Bot"),
    (re.compile(BL+r"Grock\s+Bot"+BR, re.I), "Grok Bot"),
    # ---- Codex(OpenAI 编程 agent)→ 自动字幕听成 codec/codecs ----
    # 2026-08-24 用户在 altman-davidsen-2026 报的。全库 49 处 codec 里约 3/4 是误听,
    # 但 **codec 是真词**:MP3 codec、neural audio codec、video codec/FFmpeg、
    # Meta 的 Codec Avatars 都必须留着。试过「排除音视频词」和「整段护栏」两种正则方案:
    # 前者漏掉 "we train the codec…"(neural audio 在上百字符之外),后者又误挡了 4 期合法修正。
    # 结论:**单个 codec 无法用正则可靠判定,只对确定的多词形态动手**,其余靠人工复核。
    (re.compile(BL+r"(GPT[-\s]?5(?:\.\d)?)\s+codecs?"+BR, re.I), lambda m: m.group(1) + " Codex"),
    (re.compile(BL+r"codecs?\s+research"+BR, re.I), "Codex research"),
    (re.compile(BL+r"chachebt\s+codecs?"+BR, re.I), "ChatGPT Codex"),
    # ---- 2026-08-24 收 Brett Adcock(Figure CEO)与 Sam Altman 两期时发现 ----
    # Vettery(Brett Adcock 2013 创办的招聘市场,2018 被 Adecco 以约 1.1 亿美元收购)
    # → 听成 Veterary/Vetterary(brettadcock-myfirstm-2026 里 14 处)。已核实公司名拼写。
    (re.compile(BL+r"Vet+erary"+BR, re.I), "Vettery"),
    # Figure(他现在的公司)→ 同一期里 1 处听成 Figer;正确的 "Figure" 有 40 处,不能误伤,
    # 所以只匹配 Figer 这个确定的错拼。
    (re.compile(BL+r"Figer"+BR), "Figure"),
    # Tobi Lütke(Shopify CEO)→ 听成 Toby Lu(altman-davidsen-2026 里 5 处,连标题都错了)。
    # 右侧环视挡住已正确的 "Tobi Lutke/Lütke",否则 --check 门禁会永远报待修。
    (re.compile(BL+r"Tob(?:ey|[yie])\s+Lu(?![A-Za-z\u00fc])"), "Tobi L\u00fctke"),
    # 顺带把 ASCII 的 Lutke 归一成 Lütke;替换后带 ü,不会再次匹配,--check 保持幂等。
    (re.compile(BL+r"Tob(?:ey|[yie])\s+Lutke"+BR), "Tobi L\u00fctke"),
    # ---- 2026-09-05 查 UV 时顺手在 evilrabbit-diveclub-2026(Vercel 创始设计师)里扫到的系统性误听 ----
    # Vercel → Verscell(该集正确写法 80 处、误写 14 处,连标题 tEn/tZh 都错了)
    (re.compile(BL+r"Verscell"+BR), "Vercel"),
    # Guillermo(Rauch,Vercel CEO)→ Gisharmmo(11 处;全篇没有一处听对)
    (re.compile(BL+r"Gisharmmo"+BR), "Guillermo"),
    # Auth0(他加入 Vercel 之前的公司,读作 auth-zero)→ Odd Zero / Ozero(合计 22 处),
    # 中文译文跟着音译成了「奥泽罗」。上下文「和 Guillermo 的弟弟共事、15 人小团队」与
    # Auth0 早期(阿根廷创始团队)吻合。
    (re.compile(BL+r"Odd Zero"+BR), "Auth0"),
    (re.compile(BL+r"Ozero"+BR), "Auth0"),
    (re.compile(r"奥泽罗"), "Auth0"),
    # 他的名字是 Evil Rabbit(单数),自动字幕多听出一个 s(6 处);所有格 Rabbit's 不受影响
    (re.compile(BL+r"Evil Rabbits"+BR), "Evil Rabbit"),
    # Cristiano Amon(高通 CEO)站内 PEOPLE 登记译名是「安蒙」(2026-10-19 人工定),
    # DeepSeek 默认译成「阿蒙」(批量收录 13 期时 78 处)。排除「阿蒙森」等别的人名。
    (re.compile(r"阿蒙(?!森)"), "安蒙"),
    # 自动字幕把 Amon 听成 Aman(批量收录 13 期里 4 期共 10 处)。Aman 在别人的期里是真人名
    # (davidad/satya/truell 期),所以只在前后 200 字符出现 Qualcomm/Cristiano/高通 的语境里才改。
    (re.compile(BL+r"Aman"+BR),
     lambda m: "Amon" if re.search(r"Qualcomm|Cristiano|高通|Snapdragon|骁龙", m.string[max(0, m.start()-200):m.start()+200]) else m.group(0)),
]
# 这些上下文里的 "class code" 是 best-in-class code,不是误听
GUARD = re.compile(r"(best|world)[- ]in[- ]?class\s*$|(best|world)-class\s*$", re.I)


def fix_text(s):
    if not isinstance(s, str) or not s:
        return s, 0
    n = 0
    for rule in RULES:
        pat, good = rule[0], rule[1]
        ctx = rule[2] if len(rule) > 2 else None   # 可选:上下文护栏,命中则不替换
        def rep(m):
            nonlocal n
            if GUARD.search(s[max(0, m.start() - 16):m.start()]):
                return m.group(0)
            # 护栏查**整段文本**而非窗口:同一段里 "neural audio codec" 与后文的 "the codec"
            # 可能隔了上百字符,窗口会漏。宁可整段不动,也不能把真 codec 改成 Codex。
            if ctx and ctx.search(s):
                return m.group(0)
            # 原文若是 "Claude Code" 本身不会进来(变体表里没有 claude)
            # good 允许是函数:需要保留原文片段(如版本号)时用,普通规则仍是字符串。
            # 注意不能用 r"\1" 反向引用 —— 这里是函数式替换,sub 不会展开它。
            out = good(m) if callable(good) else good
            # 函数式规则可能判定"不改"而原样返回(如真 codecs):不算一处待修,否则 --check 永远红
            if out != m.group(0):
                n += 1
            return out
        s = pat.sub(rep, s)
    return s, n


def walk(o):
    """递归修所有字符串值,返回 (新对象, 修改处数)。"""
    if isinstance(o, str):
        return fix_text(o)
    if isinstance(o, list):
        out, n = [], 0
        for x in o:
            y, k = walk(x); out.append(y); n += k
        return out, n
    if isinstance(o, dict):
        out, n = {}, 0
        for k, v in o.items():
            y, c = walk(v); out[k] = y; n += c
        return out, n
    return o, 0


def main():
    check = "--check" in sys.argv
    targets = (sorted(glob.glob(os.path.join(ROOT, "mcp-data", "ep", "*.json")))
               + sorted(glob.glob(os.path.join(ROOT, "mcp-data", "*.json")))
               + sorted(glob.glob(os.path.join(ROOT, "pipeline", "transcripts", "*.json")))
               + sorted(glob.glob(os.path.join(ROOT, "data", "*.json"))))
    total, files = 0, 0
    for f in targets:
        try:
            d = json.load(open(f, encoding="utf-8"))
        except Exception:
            continue
        d2, n = walk(d)
        if n:
            total += n; files += 1
            if not check:
                json.dump(d2, open(f, "w", encoding="utf-8"), ensure_ascii=False)
    # app.js 是源码,只改字符串字面量里的出现(整文件按文本处理即可,变体不会出现在代码标识符里)
    appjs = os.path.join(ROOT, "app.js")
    s = open(appjs, encoding="utf-8").read()
    s2, n = fix_text(s)
    if n:
        total += n; files += 1
        if not check:
            open(appjs, "w", encoding="utf-8").write(s2)
    verb = "待修" if check else "已修"
    print(f"fix_terms: {verb} {total} 处 / {files} 个文件", file=sys.stderr)
    if check and total:
        sys.exit(1)


if __name__ == "__main__":
    main()
