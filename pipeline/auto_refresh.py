#!/usr/bin/env python3
"""
auto_refresh.py — AI Podcast 内容自动保鲜(无人值守)。

流程:发现各人物最近的新播客 → DeepSeek 选题闸门(替代人工筛) → add_episode 抓取双语全文
     → 重生成 观点演变/议题/MCP索引/分享页 → git 提交推送(Pages 自动部署)。

约束:必须在本机跑(yt-dlp 需住宅 IP;YouTube 封云 IP)。需 DEEPSEEK_API_KEY。
保守策略:每人最多收 1 期最新、全局每轮最多 MAX_ADD 期;没新内容不提交;单人失败不影响整体。

用法:
  export DEEPSEEK_API_KEY=sk-...
  python3 pipeline/auto_refresh.py            # 正式:发现→收录→推送
  python3 pipeline/auto_refresh.py --dry-run  # 只发现+选题,打印将收录什么,不抓取不推送
  python3 pipeline/auto_refresh.py --days 120 --max 6
"""
import argparse, json, os, re, subprocess, sys, time, urllib.request, urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from collections import Counter as _Counter

def _pick(r):
    """取 choices[0] 的 JSON 内容。finish_reason=="length" 说明被 max_tokens 截断,
    此时 content 必然是坏 JSON —— 显式当失败抛出,不能让它伪装成"内容就这么少"
    (2026-08-01 那批 18 期空壳就是这么静默产生的)。"""
    ch = r["choices"][0]
    if ch.get("finish_reason") == "length":
        raise RuntimeError("输出被 max_tokens 截断")
    return json.loads(ch["message"]["content"])


BASE = Path(__file__).resolve().parent
ROOT = BASE.parent
HTML = ROOT / "app.js"  # 2026-07-25 起:数据/逻辑已从 index.html 拆到独立 app.js(首屏瘦身,外链 defer 加载)
LOG = BASE / "auto_refresh.log"
sys.path.insert(0, str(BASE))
import ytauth   # YouTube 登录态(2026-12-24),说明见 pipeline/ytauth.py
# meta() 失败统计:2026-12-23/24 详情抓取全挂却只报「没有新内容」,现在失败要被看见
META_STATS = _Counter()
KEY = os.environ.get("DEEPSEEK_API_KEY")
DS_URL = "https://api.deepseek.com/chat/completions"
HDR = {"User-Agent": "Mozilla/5.0"}
# 搬运/剪辑号:不是原始出处,上传日期是重传日期(karpathy-techxops-2026 把 Stanford 讲座记成 8/19,
# elon-startupt-2026 把 2020 年 Joe Rogan 记成 2026)。人物搜索最容易撞上它们——按频道名一律不收。
REPOST_CHANNELS = {"TechXOps", "philia", "DRM News", "Startup TM", "Motiversity", "PunkAI", "Perfology Clips",
                   "Rob Shocks", "Parker Prompts", "Kaushik Datta", "COAI",
                   # 2026-10-04 补扫时抓到的搬运号(Pet circle 重传 Dwarkesh/No Priors/Cadence 整期,其余是讲座/CNBC 片段搬运)
                   "Pet circle", "UninformedInvestors", "Vampyre Drakul", "LufSec Cyber Security", "BetterDailyLabs"}

MIN_SUBS = 1000   # 人物维度候选频道的最低订阅数,见 discover() 里的注释
# YouTube 订阅少但本身是正规原创节目(主要在音频平台)的白名单 —— 误杀一次加一条。
# 2026-10-09 Pioneers of AI(Rana el Kaliouby 主持,314 订阅)的 Tibo Sottiaux 期被拦 3 天,云端会话手动收了。
SMALL_OK = {"Pioneers of AI", "HR Heretics with Nolan Church and Kelli Dragovich"}

def log(msg):
    line = f"[{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')}Z] {msg}"
    if sys.stdout.isatty(): print(line, flush=True)
    try: LOG.open("a", encoding="utf-8").write(line + "\n")
    except Exception: pass

def ds(system, user, mx=3000):
    """DeepSeek 直连(绕 Clash 系统代理)。"""
    body = json.dumps({"model": "deepseek-chat", "messages": [
        {"role": "system", "content": system}, {"role": "user", "content": user}],
        "response_format": {"type": "json_object"}, "max_tokens": mx, "temperature": 0.1}).encode()
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    last = None
    for a in range(3):
        try:
            req = urllib.request.Request(DS_URL, data=body, headers={
                "Content-Type": "application/json", "Authorization": f"Bearer {KEY}"})
            return _pick(json.load(op.open(req, timeout=90)))
        except Exception as e: last = e; time.sleep(2 + a * 3)
    raise RuntimeError(str(last)[:80])

# ---- 闸门拒收记忆 ----
# 2026-10-17:YC Paper Club《What If We Stopped Using GPUs?》(多人分享)10/3~10/16 被闸门连拒 11 次,
# 第 12 天 LLM 改口「新收」,建了人物档上线,Jason 发现后下架。根因:拒收结果不落盘,同一视频天天重抽一次签,
# 任何边缘候选迟早被收。现在 LLM 闸门的「弃」持久化,之后不再重判。
# 频道维度 key=vid(判断与人物无关);人物维度 key=vid|pid(同一视频对 A 弃不代表对 B 也弃)。
# 只记 LLM 判断;搬运号/原声/时长这类确定性规则本来就稳定,不记。想人工捞回:删条目或直接 add_episode。
import threading
GATE_REJ_F = BASE / "gate_rejected.json"
_gate_lock = threading.Lock()
try:
    GATE_REJ = json.loads(GATE_REJ_F.read_text(encoding="utf-8"))
except Exception:
    GATE_REJ = {}
def gate_rejected(key):
    return key in GATE_REJ
def remember_reject(key, title, why):
    with _gate_lock:
        GATE_REJ[key] = {"t": title[:80], "why": str(why)[:80], "at": datetime.now(timezone.utc).strftime("%Y-%m-%d")}
        GATE_REJ_F.write_text(json.dumps(GATE_REJ, ensure_ascii=False, indent=0), encoding="utf-8")

def excluded_vids():
    """人工下架过的视频 id(pipeline/excluded.json,由 remove_episode.py 写入)。

    判重原本只看 app.js 里已有哪些 vid —— 一期被人工下架后就从 EPISODES 消失了,
    下一轮发现照样搜得到、照样过闸门、照样再收一遍,"删掉"其实删不掉。
    (2026-08-31 下架 Throwing Fits 那期时发现)
    """
    f = BASE / "excluded.json"
    if not f.exists():
        return set()
    try:
        return {x["vid"] for x in json.loads(f.read_text(encoding="utf-8")) if x.get("vid")}
    except Exception as e:
        log(f"  ⚠ excluded.json 读取失败({e}),本轮不做排除")
        return set()


# ---- 从 index.html 取人物 + 已有单集(用 node,避免解析 JS 对象的坑) ----
def load_state():
    js = r'''
    const fs=require('fs');const h=fs.readFileSync(process.argv[1],'utf8');
    const EP=JSON.parse(h.match(/const EPISODES = (\[[\s\S]*?\]);\n\n\/\* ====== REAL/)[1]);
    const P=eval('('+h.match(/const PEOPLE = (\{[\s\S]*?\n\});/)[1]+')');
    const POD=h.match(/const POD_INFO\s*=\s*(\{[\s\S]*?\n\});/);
    const podKeys=POD?Object.keys(JSON.parse(POD[1])):[];
    const vids=EP.map(e=>(e.src||'').split('/').pop());
    const latest={};EP.forEach(e=>{if(!latest[e.pid]||e.date>latest[e.pid])latest[e.pid]=e.date;});
    // ti/bio 是给闸门做**同名核验**用的(2026-08-28 加):光有名字判不出「视频里这个 Ethan
    // 是不是站内那个 Ethan」—— ethanhe 名下曾混进 Ethan Mollick 和 Ethan King 各一期。
    const people=Object.keys(P).map(pid=>({pid,en:P[pid].en,fields:P[pid].fields,latest:latest[pid]||'',
      ti:P[pid].tiEn||'',bio:(P[pid].bioEn||'').slice(0,260)}));
    process.stdout.write(JSON.stringify({people,vids,podKeys}));
    '''
    out = subprocess.run(["node", "-e", js, str(HTML)], capture_output=True, text=True)
    if out.returncode: sys.exit("解析 app.js 失败:" + out.stderr[:200])
    return json.loads(out.stdout)

# ---- yt-dlp ----
def flat(q):
    try:
        d = json.loads(subprocess.run(["yt-dlp", *ytauth.args(), "--skip-download", "--no-warnings", "--flat-playlist",
            "--dump-single-json", f"ytsearch10:{q}"], capture_output=True, text=True, timeout=110).stdout) or {}
        return [e for e in (d.get("entries") or []) if e]
    except Exception: return []

def page_subs(vid):
    """yt-dlp 订阅数复核。2026-11 YouTube 新版观看页把订阅写成「⁨5.79M subscribers⁩」(带 Unicode 隔离符),
    yt-dlp(含 2026.10.26)解析成 579 —— Tucker Carlson/Ezra Klein/Decoder/Bloomberg 全被当成几百订阅的
    搬运号丢掉(2026-11-15 日志)。低于门槛时自己抓页面文字再算一次;抓不到返回 None(调用方放行)。"""
    try:
        req = urllib.request.Request(f"https://www.youtube.com/watch?v={vid}",
            headers={"Accept-Language": "en-US,en;q=0.9", "User-Agent": "Mozilla/5.0"})
        html = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "ignore")
        html = re.sub("[\u2066-\u2069\u200e\u200f]", "", html)
        m = re.search(r'([\d.,]+)\s*([KMB])?\s*subscribers', html)
        if not m: return None
        n = float(m.group(1).replace(",", ""))
        return int(n * {"K": 1e3, "M": 1e6, "B": 1e9}.get(m.group(2) or "", 1))
    except Exception:
        return None

def meta(vid):
    try:
        r = subprocess.run(["yt-dlp", *ytauth.args(), "--skip-download", "--no-warnings", "-J",
            f"https://youtu.be/{vid}"], capture_output=True, text=True, timeout=50)
        d = json.loads(r.stdout) if r.stdout.strip() else None
        if not isinstance(d, dict):
            META_STATS[ytauth.classify(r.stderr)] += 1
            return None
        META_STATS["ok"] += 1
        ac = d.get("automatic_captions") or {}
        return {"vid": vid, "date": d.get("upload_date") or "", "ch": (d.get("channel") or "").strip(),
                "dur": d.get("duration") or 0, "t": d.get("title") or "",
                "desc": (d.get("description") or "")[:700],
                "subs": d.get("channel_follower_count"),
                "cap": "en" in ac,
                "origlang": orig_lang(d, ac)}
    except Exception:
        META_STATS["timeout/异常"] += 1
        return None


def orig_lang(d, ac):
    """视频原声语言;判不出返回 ''(判不出一律放行,别学 isascii() 那样静默漏收)。

    `automatic_captions` 里的 `en` 轨可能是 YouTube 从别的语言**机翻**来的 —— 2026-08-23
    收进过一期法语的 À LA FRENCH LeCun 访谈,"英文原文"其实是机翻,中文成了翻译的翻译,
    跟读音频对不上。原声语言看两个信号:`<lang>-orig` 轨(更准),其次 yt-dlp 的 `language`。
    """
    # 2026-09 起 YouTube 给热门频道自动配多语种音轨,automatic_captions 里会同时出现
    # ar-orig / bn-orig / … / en-orig 十几条 -orig 轨(每条配音各算一个"原声")。按字典序取第一条
    # 就是 "ar" —— 2026-09-05 查到 Latent Space / YC / Training Data 三条同日被判成
    # 「原声阿拉伯语」丢弃。多条 -orig 并存时,以 yt-dlp 的 language 为准;有 en-orig 就是英文。
    origs = [k[:-5].split("-")[0].lower() for k in ac if k.endswith("-orig")]
    lang = (d.get("language") or "").split("-")[0].lower()
    if len(origs) == 1:
        return origs[0]
    if len(origs) > 1:
        if lang and lang in origs: return lang
        if "en" in origs: return "en"
        # 2026-09-09 又见 Logan Kilpatrick 一期被判 ar:多条配音轨、没有 en-orig、language 也空。
        # ≥3 条 -orig 就是 YouTube 的自动配音包,只给热门英文频道配;这种情况下原声几乎必是英文,
        # 与其按字典序猜 ar,不如判不出就放行给下游闸门(注释开头说的原则:判不出一律放行)。
        if len(origs) >= 3: return lang or "en"
        return lang or origs[0]
    return lang


def english_audio(m):
    """原声是英文(或判不出)。判不出返回 True —— 宁可交给闸门,也不静默丢。"""
    return (m.get("origlang") or "en") == "en"


# 标题语言判定。**不能用 str.isascii()** —— 排版破折号(–)、弯引号(’)、重音字母(é)都是非 ASCII,
# 而 Dwarkesh 等频道的标准标题格式就是「嘉宾名 – 标题」。2026-08-02 之前用 isascii() 导致这些
# 频道绝大多数单集在进闸门前就被静默跳过(Adam Brown / Imas&Trammell 等都是这么丢的)。
# 正确做法:只在出现 CJK/西里尔/阿拉伯/希伯来/泰/天城文等非拉丁文字时判定为非英文。
NON_LATIN = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\u0400-\u04ff"
                       r"\u0590-\u05ff\u0600-\u06ff\u0e00-\u0e7f\u0900-\u097f]")

def latin_title(t):
    """标题看起来是英文(不含非拉丁文字)。"""
    return not NON_LATIN.search(t or "")

# ---- 选题闸门(DeepSeek 替代人工筛) ----
GATE_SYS = ("你是 AI Podcast 选题编辑。判断给定 YouTube 视频是否值得收录到一个「知名 AI 人物的英文播客双语全文阅读站」。"
    "收录标准:① 指定人物是**主要嘉宾/主讲**(不是被他人提及、不是多人圆桌里只占少量);"
    "② **英文**内容;③ 实质性的 AI/技术访谈、对谈或演讲(不是新闻短片、预告、混剪、纯发布会口播);"
    "④ 必须是**围绕该人物的完整单集**。财经/新闻日播栏目的整档节目(CNBC Squawk Box/Pod、Bloomberg 等,"
    "一集里混多段市场新闻 + 多位不相干嘉宾,该人物只占其中一段)→ 弃,哪怕标题只写了他。"
    "简介里出现当日新闻串场、多位嘉宾并列、栏目日期编号(如 08/17/26)都是这类节目的信号。"
    "⑤ **同名核验**:候选是按人名搜出来的,重名极常见。给出了「档案」时,必须确认视频里的人"
    "就是档案里那一个 —— 比对机构、职务、作品、所在领域。名字一致但身份对不上就弃,"
    "并在 reason 里写明视频里的是谁。宁可漏收,也不能把另一个同名者的访谈挂到这个人名下。"
    "(实例:站内 Ethan He 是 xAI Grok Imagine/前 NVIDIA Cosmos,但搜「Ethan He」搜出来的"
    "Ethan Mollick(沃顿教授)和 Ethan King(面向企业家的 AI 工具讲师)都曾被误收。)"
    "只输出 JSON:{\"keep\":true/false,\"reason\":\"简短中文理由\"}")

def gate(person, m, profile=""):
    try:
        u = f"人物:{person}\n"
        if profile:
            u += f"档案(站内登记,以此核验是否同一人):{profile}\n"
        u += (f"标题:{m['t']}\n频道:{m['ch']}\n时长:{round(m['dur']/60)}分钟\n"
              f"日期:{m['date']}\n简介:{m.get('desc','')[:400]}")
        r = ds(GATE_SYS, u)
        return bool(r.get("keep")), r.get("reason", "")
    except Exception as e:
        return False, "gate 失败:" + str(e)[:40]

# ---- 播客台登记(双语简介 + iTunes logo) ----
def slug(n): return re.sub(r"[^a-z0-9]", "", n.lower())[:14]

# POD_INFO 自 2026-08-26 起是标准 JSON(indent=1,双引号)。增删查一律走 json 解析,
# 别做字符串/正则拼接 —— 旧的单引号锚点在新格式上全部静默 miss(查重失效、登记写不进去)。
POD_INFO_RE = re.compile(r"(const POD_INFO\s*=\s*)(\{[\s\S]*?\n\});")
def pod_info_load(h): return json.loads(POD_INFO_RE.search(h).group(2))
def pod_info_save(h, pods):
    return POD_INFO_RE.sub(lambda m: m.group(1) + json.dumps(pods, ensure_ascii=False, indent=1) + ";", h, count=1)

def register_pod(pod_en, desc=""):
    """返回 (pod_zh, 是否新登记)。若已登记返回 (None, False)。
    desc = 该频道某期的视频简介,喂给模型当依据 —— 只给台名会瞎猜:
    "Sourcery with Molly O'Shea"(VC 访谈节目)被先后编成"探索魔法与神秘主义"和"厨师分享食谱"。"""
    pod_en = pod_en.strip()  # 台名首尾空格会分裂节目("MTS" vs "MTS ")
    h = HTML.read_text(encoding="utf-8")
    esc = lambda s: s.replace("\\", "\\\\").replace("'", "\\'")  # 仅 POD_LOGO(仍是单引号格式)用
    pods = pod_info_load(h)
    if pod_en in pods:
        return None, False
    try:
        info = ds("根据播客/频道名和它某一期的视频简介,产出双语简介 JSON:"
                  "{\"zh\":\"中文台名\",\"host\":\"主持/机构\",\"en\":\"≤22词英文简介\",\"cn\":\"≤40字中文简介\"}。"
                  "只依据给出的材料,材料不足就写得笼统些,不要凭台名联想。只输出 JSON。",
                  f"频道名: {pod_en}\n视频简介: {desc[:600] or '(无)'}", mx=300)
    except Exception:
        info = {"zh": pod_en, "host": pod_en, "en": pod_en, "cn": pod_en}
    zh = info.get("zh", pod_en)
    # logo
    logo = None
    try:
        d = json.load(urllib.request.urlopen(urllib.request.Request(
            f"https://itunes.apple.com/search?{urllib.parse.urlencode({'term': pod_en, 'media': 'podcast', 'limit': 1})}",
            headers=HDR), timeout=12))
        if d.get("results"):
            r = d["results"][0]
            if pod_en.split()[0].lower() in (r["collectionName"] + r.get("artistName", "")).lower():
                from PIL import Image
                raw = urllib.request.urlopen(urllib.request.Request(r["artworkUrl600"], headers=HDR), timeout=20).read()
                Image.open(BytesIO(raw)).convert("RGB").resize((256, 256), Image.LANCZOS).save(ROOT / "assets" / "pods" / f"{slug(pod_en)}.jpg", quality=85)
                logo = slug(pod_en)
    except Exception: pass
    pods[pod_en] = {"zh": zh, "host": info.get("host", pod_en),
                    "en": info.get("en", pod_en), "cn": info.get("cn", zh)}
    h = pod_info_save(h, pods)
    if logo:
        h = h.replace("const POD_LOGO={\n", "const POD_LOGO={\n   '" + esc(pod_en) + "':'" + logo + "',\n", 1)
    HTML.write_text(h, encoding="utf-8")
    log(f"  + 登记新台 {pod_en}（{zh}）logo={'有' if logo else '无'}")
    return zh, True

# ---- 频道维度发现:盯重点播客频道的最新上传(与人物维度互补) ----
# handle 已逐一用 yt-dlp 核验(2026-07-03;Dive Club / Latent Space 于 2026-08-02 补入并核验)。
# 左=站内 pod.en 登记名,中=频道 /videos 页,右=是否核心频道。
#
# 核心频道(core=True):站内内容量最大的 8 个来源,**主嘉宾不在站内也收** —— 自动建人物档
# (头像回退字母,pid 记进 pending_avatars.json 供事后补真照)。非核心频道仍只收站内已有人物。
# 这条口子是 2026-08-02 加的:此前 `pid in pid_map` 一刀切,核心频道请新面孔时永远漏收
# (Dwarkesh 7/10 Adam Brown 那期就是这么丢的)。
CHANNELS = [
    ("Dive Club", "https://www.youtube.com/channel/UCkCnraWwlnBw1_i7C9-3p0w/videos", True),
    ("Lenny\u2019s Podcast", "https://www.youtube.com/@LennysPodcast/videos", True),
    ("Lex Fridman Podcast", "https://www.youtube.com/@lexfridman/videos", True),
    ("Dwarkesh Podcast", "https://www.youtube.com/@DwarkeshPatel/videos", True),
    ("Latent Space", "https://www.youtube.com/@LatentSpacePod/videos", True),
    ("Training Data", "https://www.youtube.com/@sequoiacapital/videos", True),
    ("Y Combinator", "https://www.youtube.com/@ycombinator/videos", True),
    ("Unsupervised Learning", "https://www.youtube.com/@RedpointAI/videos", True),
    ("No Priors", "https://www.youtube.com/@NoPriorsPodcast/videos", False),
    ("Machine Learning Street Talk", "https://www.youtube.com/@MachineLearningStreetTalk/videos", False),
    ("Google DeepMind", "https://www.youtube.com/@GoogleDeepMind/videos", False),
    ("The a16z Podcast", "https://www.youtube.com/@a16z/videos", False),
    ("The TWIML AI Podcast", "https://www.youtube.com/@twimlai/videos", False),
    ("20VC", "https://www.youtube.com/@20VC/videos", False),
    # 2026-10-27 加:Craig Smith(前 NYT)的 Eye on AI,企业 AI 厂商访谈居多,偶有 Koch/Sejnowski 这类学者。
    # 只作非核心:站内已有人物才收,新面孔人工挑。
    ("Eye on AI", "https://www.youtube.com/channel/UC-o9u9QL4zXzBwjvT1gmzNg/videos", False),
]
# 电视台的深度专访通常 20-28 分钟(CBS Sunday Morning 的 Dario 那期 24 分钟),被 30 分钟的
# 通用下限一刀切掉;新闻切片才是要挡的东西,而这些台的 20 分钟以上就是完整访谈了。
# 2026-09-15:这几个台放宽到 ≥20 分钟,其余频道下限不变。
TV_LONGFORM = {"CBS Sunday Morning", "Face the Nation", "60 Minutes", "CBS Mornings", "Bloomberg Originals", "The Circuit"}
def min_dur(channel, default):
    return 1200 if (channel or "").strip() in TV_LONGFORM else default

FIELD_KEYS = ["deep-learning", "nlp", "product", "rl", "safety", "robotics", "bio"]

# ---- 集级领域标签:按「这一期讲什么」分类,不继承人物标签 ----
# 2026-08-08 审计:此前每期 fields 直接抄人物档(Elon 谈育儿也带 robotics、Altman 每期都带
# safety),514 期里 82% 与人物标签逐字相同,抽样准确率仅 ~64%。人物标签只作分类失败的回退。
FIELDS_SYS = ("你是 AI Podcast 编辑。根据一期播客的标题和简介,从领域清单里选 1-2 个最贴合**这一期内容**的标签。\n"
    "清单:deep-learning(深度学习/模型研究), nlp(大模型/LLM), product(产品与设计/商业/创业), "
    "rl(强化学习), safety(对齐与安全/AI 风险), robotics(机器人/具身/自动驾驶), "
    "bio(生物医药:蛋白质/药物发现/基因组/临床医疗/神经科学等 AI for bio&medicine)。\n"
    "只看这一期讲什么,不要按嘉宾身份或名气推断(安全研究员谈创业史 → product,不是 safety)。"
    "内容与 AI 技术无关(纯创业史/财报/管理/人生哲学)就只选 product。\n"
    '只输出 JSON:{"fields":["..."]}')

def classify_fields(title, desc, fallback):
    """按这一期的标题+简介选 fields;失败才回退 fallback(人物标签)。"""
    try:
        r = ds(FIELDS_SYS, f"标题:{title}\n简介:{(desc or '')[:500]}", mx=100)
        fl = [x for x in (r.get("fields") or []) if x in FIELD_KEYS][:2]
        if fl:
            return fl
    except Exception:
        pass
    return [x for x in (fallback or []) if x in FIELD_KEYS][:2] or ["nlp"]
CH_GATE_SYS = ("你是 AI Podcast 选题编辑。给定一个播客视频与站内人物名单,判断:"
    "① 视频的**主要嘉宾**是否为名单中的某个人(必须是主嘉宾/主讲,不是多人圆桌一员、不是被提及);"
    "② 英文、实质性 AI/技术访谈(不是新闻短片、预告、混剪、发布会口播)。"
    '只输出 JSON:{"keep":true/false,"pid":"名单中匹配的 pid,无则空串","guest":"嘉宾英文名","reason":"简短中文理由"}')

# 核心频道用的闸门:允许新人物,但要求模型连同人物档一起产出。
# 身份闸门比话题闸门重要 —— 本站收的是"这个人的思考",所以 DeepMind 的物理学家谈广义相对论要收,
# 历史学家谈马基雅维利、地缘政治学者谈普京不收(嘉宾本身不是 AI/技术/设计从业者)。
CORE_GATE_SYS = ("你是 AI Podcast 选题编辑。站点收录「AI/技术/产品设计领域知名人物」的英文长访谈,做双语全文。\n"
    "给定一个视频 + 站内已有人物名单,判断是否收录。\n"
    "**收录标准(全部满足)**:\n"
    "① 有明确的**单一主嘉宾**(主讲/被访者)。多人圆桌、纯主持人独白、无嘉宾的教程 → 弃。\n"
    "② 嘉宾**身份**属于:AI/ML 研究者、实验室或模型团队建设者、技术工程师、AI 产品/设计从业者。\n"
    "   → 纯财经投资人、纯媒体人、历史学家、政治/地缘学者、临床医生等非技术身份 → 弃(哪怕很有名)。\n"
    "③ 英文内容,实质性访谈/对谈/演讲(不是新闻短片、预告、混剪、发布会口播、直播切片)。\n"
    "**话题不设限**:只要嘉宾身份合格,他谈物理、数学、组织管理都收。\n\n"
    "若嘉宾已在名单中:pid 填其 pid、isNew=false、person 填 null。\n"
    "若嘉宾不在名单中且符合标准:pid 留空、isNew=true,并补全 person 人物档:\n"
    "  en=英文全名; zh=中文译名; tiEn=≤6 词英文头衔(职务, 机构); tiZh=对应中文头衔;\n"
    "  fields=从 [deep-learning, nlp, product, rl, safety, robotics] 里选 1-2 个最贴切的;\n"
    "  bioEn=1-2 句英文简介; bioZh=对应中文简介(中英文/数字之间加空格)。\n"
    '只输出 JSON:{"keep":true/false,"pid":"","guest":"嘉宾英文全名","isNew":true/false,'
    '"person":{"en":"","zh":"","tiEn":"","tiZh":"","fields":[],"bioEn":"","bioZh":""},"reason":"简短中文理由"}')


def make_pid(name, taken):
    """英文全名 → pid(小写去非字母数字)。撞车则依次追加字母/数字。"""
    base = re.sub(r"[^a-z0-9]", "", (name or "").lower()) or "person"
    pid = base[:20]
    if pid not in taken:
        return pid
    for suf in list("abcdefghijklmnopqrstuvwxyz") + [str(i) for i in range(2, 10)]:
        if pid + suf not in taken:
            return pid + suf
    return pid + str(int(time.time()))[-4:]


def ensure_person(pid, p):
    """把新人物写进 app.js 的 PEOPLE{}。**不加进 PHOTOS** —— 头像回退字母,
    pid 记进 pipeline/pending_avatars.json,事后由 avatar-hunting 流程补真照。"""
    h = HTML.read_text(encoding="utf-8")
    if "'" + pid + "':{en:" in h:
        return False
    esc = lambda s: str(s or "").replace("\\", "\\\\").replace("'", "\\'").replace("\n", " ")
    fields = [x for x in (p.get("fields") or []) if x in FIELD_KEYS] or ["nlp"]
    init = "".join(w[0] for w in str(p.get("en") or pid).split()[:2]).upper()
    entry = ("  '" + pid + "':{en:'" + esc(p.get("en")) + "',zh:'" + esc(p.get("zh") or p.get("en")) +
             "',init:'" + esc(init) + "',tiEn:'" + esc(p.get("tiEn")) + "',tiZh:'" + esc(p.get("tiZh")) +
             "',fields:" + json.dumps(fields) + ",bioEn:'" + esc(p.get("bioEn")) +
             "',bioZh:'" + esc(p.get("bioZh")) + "'},\n")
    h = h.replace("const PEOPLE = {\n", "const PEOPLE = {\n" + entry, 1)
    HTML.write_text(h, encoding="utf-8")
    log(f"  + 新建人物 {pid}（{p.get('en')} / {p.get('zh')}）头像=字母 {init}，待补真照")
    return True


def note_pending_avatar(pid, p, pod_en):
    """记一笔待补头像,供事后批量补真照。"""
    fp = BASE / "pending_avatars.json"
    try:
        cur = json.loads(fp.read_text(encoding="utf-8"))
    except Exception:
        cur = []
    if any(x.get("pid") == pid for x in cur):
        return
    cur.append({"pid": pid, "en": p.get("en"), "zh": p.get("zh"), "tiEn": p.get("tiEn"),
                "from": pod_en, "added": datetime.now(timezone.utc).strftime("%Y-%m-%d")})
    fp.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")


def drop_person(pid):
    """回滚:把刚建的人物条目从 app.js 移除(收录失败时用,避免留下 0 期的空人物页)。"""
    h = HTML.read_text(encoding="utf-8")
    pat = re.compile(r"^  '" + re.escape(pid) + r"':\{en:.*?\},\n", re.S | re.M)
    h2, n = pat.subn("", h, count=1)
    if n:
        HTML.write_text(h2, encoding="utf-8")
        log(f"  ↩ 回滚新建人物 {pid}（该期收录失败）")
    fp = BASE / "pending_avatars.json"
    try:
        cur = [x for x in json.loads(fp.read_text(encoding="utf-8")) if x.get("pid") != pid]
        fp.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass


def drop_pod(pod_en):
    """回滚:把刚登记的节目从 app.js 移除(收录失败时用)。
    人物档早有 drop_person(),节目登记一直没有 —— 2026-08-08 那轮 cron 就登记了
    「My First Million」但该期收录失败,留下一条 0 单集、简介还是猜的僵尸登记。"""
    esc = lambda x: x.replace("\\", "\\\\").replace("'", "\\'")
    h = HTML.read_text(encoding="utf-8")
    e = re.escape(esc(pod_en))
    h2 = re.sub(r"^\s*'" + e + r"':'[^']*',\n", "", h, flags=re.M)                      # POD_LOGO
    pods = pod_info_load(h2)                                                             # POD_INFO
    if pod_en in pods:
        del pods[pod_en]
        h2 = pod_info_save(h2, pods)
    if h2 != h:
        HTML.write_text(h2, encoding="utf-8")
        log(f"  ↩ 回滚新登记节目 {pod_en}（该期收录失败）")
    # 台标按 slug 命名,不同台名可能撞同一个 slug("MTS" 与频道名自带尾空格的 "MTS " 都是 mts)。
    # 2026-09-09:撤回一期时把仍在用的 mts.jpg/webp 一起删了,3 期 MTS 的台标全空。
    # 只有当剩下的 POD_LOGO 里没人再指向这个 slug 时才删。
    sg = slug(pod_en)
    if not re.search(r"':'" + re.escape(sg) + r"',", h2):
        for ext in ("jpg", "webp"):
            try: (ROOT / "assets" / "pods" / f"{sg}.{ext}").unlink()
            except Exception: pass


def discover_channels(people, vids, days, per_channel_cap=2):
    """每频道拉最近 10 条上传。
    核心频道(core=True):主嘉宾是站外新人也收 —— 闸门连同人物档一起产出,收录前自动建档;
    非核心频道:仍只收站内已有人物(新面孔留给人物维度/人工)。"""
    from datetime import timedelta
    exist = set(vids) | excluded_vids()   # 已下架的绝不再收
    floor = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y%m%d")
    roster = "\n".join(f"{p['pid']}: {p['en']}" for p in people)
    pid_map = {p["pid"]: p for p in people}
    taken = set(pid_map)          # 已占用 pid(含本轮新建的),防撞车
    plan = []
    for pod_en, url, core in CHANNELS:
        try:
            d = json.loads(subprocess.run(["yt-dlp", *ytauth.args(), "--skip-download", "--no-warnings", "--flat-playlist",
                "--playlist-end", "10", "--dump-single-json", url],
                capture_output=True, text=True, timeout=110).stdout) or {}
            entries = [e for e in (d.get("entries") or []) if e]
        except Exception as e:
            log(f"  [频道] {pod_en} 拉取失败:{str(e)[:40]}"); continue
        kept = 0
        for e in entries:
            vid = e.get("id"); dur = e.get("duration") or 0
            if not vid or vid in exist or (dur and dur < min_dur(pod_en, 1500)): continue
            m = meta(vid)
            if not m or not m["cap"] or m["date"] < floor: continue
            if m.get("ch") in REPOST_CHANNELS:
                log(f"  [频道] {pod_en[:20]:20} {m['date']} {m['t'][:44]} → 弃(搬运号 {m['ch']})"); continue
            if not latin_title(m["t"]): continue
            if not english_audio(m):
                log(f"  [频道] {pod_en[:20]:20} {m['date']} {m['t'][:44]} → 弃(原声 {m['origlang']},en 字幕是机翻)")
                continue
            if gate_rejected(vid):
                continue                     # 闸门以前拒过,不再重抽签
            payload = (f"频道:{pod_en}\n标题:{m['t']}\n时长:{round(m['dur']/60)}分钟\n日期:{m['date']}\n"
                       f"视频简介(判断嘉宾身份主要靠它):\n{m.get('desc','')}\n\n"
                       f"站内人物名单(pid: 姓名):\n{roster}")
            try:
                r = ds(CORE_GATE_SYS if core else CH_GATE_SYS, payload, mx=900 if core else 300)
            except Exception as ex:
                log(f"  [频道] {pod_en} gate 失败:{str(ex)[:40]}"); continue

            pid = (r.get("pid") or "").strip()
            keep = bool(r.get("keep"))
            newp = None
            if keep and core and (r.get("isNew") or pid not in pid_map):
                # 新人物:闸门给的人物档必须字段齐全才敢自动建,缺就弃(不留半张档)
                cand = r.get("person") or {}
                if cand.get("en") and cand.get("zh") and cand.get("tiEn"):
                    pid = make_pid(cand["en"], taken)
                    newp = cand
                else:
                    keep = False
                    r["reason"] = "新人物但人物档不全"
            ok = keep and (newp is not None or pid in pid_map)

            if not ok and r.get("reason") != "新人物但人物档不全":
                remember_reject(vid, m["t"], r.get("reason", ""))
            tag = ("新收:" + pid if newp else "收:" + pid) if ok else "弃"
            log(f"  [频道] {pod_en[:20]:20} {m['date']} [{round(m['dur']/60)}m] {m['t'][:44]} → {tag}({str(r.get('reason',''))[:26]})")
            if ok:
                if newp:
                    pfields = [x for x in (newp.get("fields") or []) if x in FIELD_KEYS] or ["nlp"]
                    guest = newp["en"].split()[0]
                    taken.add(pid)
                else:
                    p = pid_map[pid]; pfields = p["fields"]; guest = p["en"].split()[0]
                fields = classify_fields(m["t"], m.get("desc", ""), pfields)
                plan.append({"pid": pid, "vid": m["vid"], "date": f"{m['date'][:4]}-{m['date'][4:6]}-{m['date'][6:]}",
                             "podEn": pod_en, "min": round(m["dur"] / 60),
                             "fields": ",".join(fields), "guest": guest, "newPerson": newp})
                exist.add(vid); kept += 1
                if kept >= per_channel_cap: break
    return plan

# ---- 主流程 ----
def discover(people, vids, days, per_person_cap=1):
    """每人发现 ≤per_person_cap 期:近 days 天、比在站最新更新、英文长访谈、过选题闸门。"""
    exist = set(vids) | excluded_vids()   # 已下架的绝不再收
    cutoff = (datetime.now(timezone.utc).strftime("%Y%m%d"))
    from datetime import timedelta
    floor = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y%m%d")

    def per(p):
        pid, name = p["pid"], p["en"]
        key = name.split()[-1]  # 姓氏(粗筛;精筛交给闸门)
        cands = []
        for e in flat(f"{name} AI podcast interview"):
            vid = e.get("id"); dur = e.get("duration") or 0; t = e.get("title") or ""
            if not vid or vid in exist or dur < min_dur(e.get("channel") or e.get("uploader"), 1800): continue
            if key.lower() not in t.lower(): continue
            cands.append(vid)
        picks = []
        for vid in cands[:6]:
            m = meta(vid)
            if not m or not m["cap"] or not latin_title(m["t"]): continue
            if m.get("ch") in REPOST_CHANNELS:
                log(f"  {pid:12} {m['date']} {m['t'][:44]} → 弃(搬运号 {m['ch']})"); continue
            # 黑名单只能事后补、永远慢一拍。2026-10-07 The Mukuls(113 订阅)把 Karpathy 2025-02 的
            # 《How I use LLMs》讲座改标题成「on Agents, Loops…」按 8/25 重传,过了闸门被收。
            # 人物维度搜到的小频道几乎都是搬运/剪辑号:订阅 <MIN_SUBS 一律不收(取不到订阅数则放行)。
            if not english_audio(m):
                log(f"  {pid:12} {m['date']} {m['t'][:44]} → 弃(原声 {m['origlang']},en 字幕是机翻)")
                continue
            if not (floor <= m["date"] <= cutoff): continue
            # 订阅门槛放在日期之后:否则每天把 2020-2024 的旧视频「弃(小频道)」刷满日志(2026-10-08~11)
            if m.get("subs") is not None and m["subs"] < MIN_SUBS and m.get("ch") not in SMALL_OK:
                ps = page_subs(vid)
                if ps is None or ps >= MIN_SUBS:   # yt-dlp 读错(或复核失败)→ 以页面为准/放行
                    m["subs"] = ps
            if m.get("subs") is not None and m["subs"] < MIN_SUBS and m.get("ch") not in SMALL_OK:
                log(f"  {pid:12} {m['date']} {m['t'][:44]} → 弃(小频道 {m['ch']} {m['subs']} 订阅,疑似搬运)"); continue
            on = p["latest"].replace("-", "")
            # 只挡**比在站最新更旧**的;同日放行 —— 2026-09-24 扎克伯格同日两期(Joanna Stern + The Next Big Thing),
            # 原来的 <= 把第二期静默挡了 10 天,人工补扫才发现。同日已收的那期靠 exist(vid)去重,不会重收。
            if on and m["date"] < on: continue   # 不比在站的旧(同日放行)
            picks.append(m)
        picks.sort(key=lambda x: x["date"], reverse=True)
        kept = []
        for m in picks:
            prof = "；".join(x for x in [p.get("ti", ""), p.get("bio", "")] if x)
            rk = f"{m['vid']}|{pid}"
            if gate_rejected(rk):
                continue                     # 闸门以前对此人拒过这条,不再重抽签
            ok, why = gate(name, m, prof)
            log(f"  {pid:12} {m['date']} [{round(m['dur']/60)}m] {m['t'][:48]} → {'收' if ok else '弃'}({why[:30]})")
            if not ok and not str(why).startswith(("gate","HTTP","Error")):
                remember_reject(rk, m["t"], why)
            if ok:
                kept.append({"pid": pid, "vid": m["vid"], "date": f"{m['date'][:4]}-{m['date'][4:6]}-{m['date'][6:]}",
                             "podEn": m["ch"], "min": round(m["dur"] / 60),
                             "fields": ",".join(classify_fields(m["t"], m.get("desc", ""), p["fields"])),
                             "guest": name.split()[0]})
                if len(kept) >= per_person_cap: break
        return kept

    plan = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        for res in ex.map(per, people):
            plan.extend(res)
    return plan

def run_cmd(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=str(ROOT), env={**os.environ})
    return r.returncode, (r.stderr or "") + (r.stdout or "")

# ---------------- 推送 / 合并 / 告警 ----------------
# 2026-10-22~24:三天 push 全部失败、18 期滞留,日志里写了但没人看。两个原因叠加:
#  ① launchd 环境没有 https_proxy,git(libcurl)不读 macOS 系统代理,直连 GitHub 经常超时
#     ——yt-dlp/urllib 会读系统代理所以收录正常,只有 push 挂;
#  ② 云端会话同时在往远端提交,app.js 那一行 EPISODES 必然文本冲突,rebase 只能 abort。
# 对策:git 网络操作显式走 Clash + 退避重试;启动先同步远端;分叉用 merge_driver 按 key 合并
# 后重跑生成链;任何「没上线」的结局都弹 macOS 通知,不再只写日志。
CLASH = "http://127.0.0.1:7890"
STATUS = BASE / ".push_status.json"

def _clash_up():
    import socket
    try:
        socket.create_connection(("127.0.0.1", 7890), timeout=1).close(); return True
    except OSError: return False

def git_net(args, tries=3):
    """fetch/push/pull:有 Clash 就走代理;网络类错误退避重试(20s、60s)。"""
    pre = ["git"] + (["-c", f"http.proxy={CLASH}"] if _clash_up() else [])
    for i in range(tries):
        rc, out = run_cmd(pre + args)
        net_err = re.search(r"unable to access|无法访问|timed out|Empty reply|Could not resolve|Connection (reset|refused)|SSL", out)
        if rc == 0 or not net_err or i == tries - 1: return rc, out
        log(f"  git {args[0]} 网络失败({out.strip().splitlines()[-1][-80:]}),{(20, 60)[i]}s 后重试…")
        time.sleep((20, 60)[i])
    return rc, out

def fail(msg):
    """门禁类失败:写日志 + 弹通知(改动留在工作区供人工检查)。"""
    log(msg); notify("本轮未提交", msg.splitlines()[0][:120])

def notify(title, msg):
    """macOS 通知中心弹窗 + 状态文件(cron 无人值守,失败必须让人看见)。"""
    log(f"🔔 {title}:{msg}")
    try:
        STATUS.write_text(json.dumps({"ts": datetime.now().isoformat(timespec="seconds"),
                                      "title": title, "msg": msg}, ensure_ascii=False), encoding="utf-8")
    except Exception: pass
    esc = lambda x: x.replace("\\", "\\\\").replace('"', '\\"')
    subprocess.run(["osascript", "-e", f'display notification "{esc(msg[:200])}" with title "AI Podcast" '
                    f'subtitle "{esc(title)}" sound name "Basso"'], capture_output=True)

def ensure_merge_drivers():
    """注册 .gitattributes 里用到的合并驱动(本机 git config,幂等)。"""
    py = sys.executable or "python3"
    for k, v in [("merge.aipod-appjs.name", "AI Podcast app.js 按 key 合并"),
                 ("merge.aipod-appjs.driver", f"{py} pipeline/merge_driver.py appjs %O %A %B"),
                 ("merge.aipod-html.name", "index.html 生成段取本地"),
                 ("merge.aipod-html.driver", f"{py} pipeline/merge_driver.py html %O %A %B"),
                 ("merge.aipod-json.name", "AI Podcast JSON 按 key 合并"),
                 ("merge.aipod-json.driver", f"{py} pipeline/merge_driver.py json %O %A %B"),
                 ("merge.aipod-ours.name", "生成物取本地(合并后重跑生成)"),
                 ("merge.aipod-ours.driver", "true")]:
        run_cmd(["git", "config", k, v])

def ahead_behind():
    rc, out = run_cmd(["git", "rev-list", "--left-right", "--count", "HEAD...origin/master"])
    a, b = (int(x) for x in out.split()) if rc == 0 else (0, 0)
    return a, b

def merge_remote():
    """把 origin/master 合进来;成功返回 True,冲突则 abort 返回 False。"""
    rc, out = run_cmd(["git", "merge", "--no-edit", "-m", "merge: 自动合并远端(云端会话)提交", "origin/master"])
    if rc == 0: return True
    run_cmd(["git", "merge", "--abort"])
    log("  合并冲突,已 abort:" + out.strip()[-300:])
    return False

def sync_start():
    """启动时先跟远端对齐:把云端会话的新提交合进来,并补推上次滞留的本地提交。"""
    ensure_merge_drivers()
    rc, out = git_net(["fetch", "-q", "origin", "master"])
    if rc != 0:
        notify("fetch 失败", "连不上 GitHub,本轮照常收录,推送时再试:" + out.strip()[-100:]); return
    ahead, behind = ahead_behind()
    rc_d, dirty = run_cmd(["git", "status", "--porcelain", "--untracked-files=no"])
    if behind and dirty.strip():
        notify("工作区有未提交改动", "远端有新提交但本地有未提交改动,跳过启动同步(可能是上次门禁拦下的半成品)")
    elif behind:
        if merge_remote(): log(f"  启动同步:合入远端 {behind} 个提交")
        else: notify("启动同步冲突", "本地与远端冲突,需人工合并;本轮仍收录,推送大概率失败")
    ahead, behind = ahead_behind()
    if ahead and not behind:
        rc, out = git_net(["push", "-q", "origin", "master"])
        log(f"  补推上次滞留的 {ahead} 个提交:{'✓' if rc == 0 else '✗ ' + out.strip()[-100:]}")

def site_verify(ids):
    """站点验证:与工作 Mac 的 pre-push 门禁(gate_prepush.sh)同一套检查,只验本轮新收的集。
    Mac mini 不装 pre-push 钩子(无人值守被拦会停摆),所以由这里自己把关:没过就不进 master。
    返回 (ok, 原因)。找不到 Playwright 等环境问题也算没过(宁可不推,也不推没验过的)。"""
    if not ids: return True, ""
    bad = []
    rc, out = run_cmd(["node", "pipeline/verify_site.js", "--quiet", "--smoke", ","] + ids)
    if rc != 0:
        bad.append(f"verify_site rc={rc}")
        log("  ✗ verify_site.js:\n" + out.strip()[-600:])
    else: log(f"  ✓ verify_site.js {len(ids)} 期通过")
    rc, out = run_cmd(["python3", "pipeline/check_transcript.py", "--check", "--quiet"] + ids)
    if rc != 0:
        bad.append(f"check_transcript rc={rc}")
        log("  ✗ check_transcript.py:\n" + out.strip()[-600:])
    else: log(f"  ✓ check_transcript.py {len(ids)} 期通过")
    return (not bad), ", ".join(bad)

def divert_to_fix_branch(base, why, msg, ids):
    """站点验证没过:把本轮成果(含未提交改动/本地新提交)提交到 fix/auto-<日期> 分支,
    master 退回本轮开始前的提交 base,不推送任何东西;写一行失败记录到日志 + 弹通知。
    下次 cron 仍从干净的 master 起跑;修好后人工在工作 Mac 上把分支合进 master 再推(走 pre-push 门禁)。"""
    rc, cur = run_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"])
    cur = cur.strip() if rc == 0 else "master"
    br = "fix/auto-" + datetime.now().strftime("%Y%m%d")
    if run_cmd(["git", "rev-parse", "--verify", "-q", "refs/heads/" + br])[0] == 0:
        br += datetime.now().strftime("-%H%M%S")   # 同一天第二次失败
    rc, out = run_cmd(["git", "checkout", "-q", "-b", br])
    if rc != 0:
        fail(f"⚠️ 站点验证未通过,且建分支 {br} 失败(改动留在工作区):{out.strip()[-120:]}"); return
    run_cmd(["git", "add", "-A"])
    if run_cmd(["git", "diff", "--cached", "--quiet"])[0] != 0:
        run_cmd(["git", "commit", "-q", "-m", msg + "(站点验证未通过,待人工修)",
                 "-m", f"失败项:{why}\n由 pipeline/auto_refresh.py 自动提交到修复分支,未推送 master\n\n"
                       "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"])
    run_cmd(["git", "checkout", "-q", cur])
    run_cmd(["git", "reset", "--hard", "-q", base])
    one = re.sub(r"\s+", " ", why)[:200]
    log(f"✗ GATE-FAIL branch={br} ids={','.join(ids) or '-'} why={one} (master 未推送,已退回 {base[:8]})")
    notify("站点验证未通过,没上线", f"本轮成果在本地分支 {br}:{one[:80]}")

def push_with_merge(regen, verify=lambda: (True, "")):
    """推送;被拒(远端有新提交)则合并 → 重跑生成链 → 门禁 + 站点验证 → 再推。
    返回 (ok, 说明, 是否站点验证失败)——第三项为 True 时调用方要把成果转去 fix 分支。"""
    rc, out = git_net(["push", "-q", "origin", "master"])
    if rc == 0: return True, "", False
    if not re.search(r"rejected|non-fast-forward|fetch first|更新被拒绝", out):
        return False, out.strip()[-150:], False
    log("  push 被拒(远端有新提交),fetch + 按 key 合并…")
    rc, out = git_net(["fetch", "-q", "origin", "master"])
    if rc != 0: return False, "fetch 失败:" + out.strip()[-120:], False
    if not merge_remote(): return False, "合并冲突,需人工处理", False
    regen()                                    # 生成物在合并里取的本地,按合并后的数据重跑
    if not gates_ok([]):
        run_cmd(["git", "reset", "--hard", "-q", "HEAD"]); return False, "合并后门禁未通过", False
    ok_v, why_v = verify()                     # 合并后重跑过生成链,页面要再验一次
    if not ok_v: return False, "合并后站点验证未通过:" + why_v, True
    run_cmd(["git", "add", "-A"])
    run_cmd(["git", "commit", "-q", "-m", "chore: 合并远端后重跑生成链"])
    rc, out = git_net(["push", "-q", "origin", "master"])
    return rc == 0, out.strip()[-150:], False

def regen_chain(new_ids):
    """收录后的整条生成链;合并远端后也重跑一遍(此时 new_ids=[],跳过推送提醒)。"""
    log("重生成 公司归属 / 观点演变 / 议题 / MCP 索引 / 分享页 …")
    for cmd in [["node", "pipeline/build_person_org.js"],
                ["python3", "pipeline/gen_views.py"], ["python3", "pipeline/gen_topics.py"],
                ["python3", "pipeline/gen_brief.py"], ["python3", "pipeline/gen_sectitles.py"],
                ["python3", "pipeline/mark_ads.py"],   # 赞助段标记(去广告用;只补没 ads 字段的新期)
                ["python3", "pipeline/fix_spacing.py"], ["python3", "pipeline/fix_terms.py"],
                ["python3", "pipeline/split_data.py"],
                # 新人物补头像(用其单集封面人脸裁剪,消化 pending_avatars)+ 转 webp。
                # 个人 Mac 若没装 cv2,fill 会安全落空、条目留在 pending,不影响链路。
                ["python3", "pipeline/fill_pending_avatars.py"], ["python3", "pipeline/webp_avatars.py"],
                ["node", "pipeline/build_mcp_data.js"],
                # 嘉宾名误听:自动字幕把冷门姓氏音译错(Carl Pei→Carl Pay、Liam Fedus→Liam Fetus),
                # 以站内登记名为权威改回去;只动「名+近似姓」的组合,不碰单独出现的词。
                # **必须排在 build_mcp_data 之后**:检测读的是 mcp-data/index.json + ep/*.json,
                # 本轮新收那期在此之前还不存在 —— 放在前面等于对每一期新集永远空跑。
                # 2026-08-31 Tara Seshan 全期被写成 Tara Sash/Sean/Station 发到线上,
                # 就是这个顺序错误;人工链路 postingest.sh 顺序本来是对的,所以从没暴露。
                # 改完再跑一次 build_mcp_data,把 index.json 里的标题也带正。
                ["python3", "pipeline/check_guest_names.py", "--apply"],
                ["node", "pipeline/build_mcp_data.js"],
                ["python3", "pipeline/gen_og_cards.py", "--site", "aipodcast"],   # 新收单集/人物的分享卡(幂等)
                ["node", "pipeline/build_share_pages.js"],
                # RSS:2026-08-13 才发现这一步从没进过任何链条,feed.xml 停更两周半
                ["python3", "pipeline/gen_feed.py"],
                # Kindle 上 SimpleUI 插件的「播客」列表(kindle/api/*,读 mcp-data,须在 build_mcp_data 之后)
                ["python3", "pipeline/gen_kindle_api.py"],
                # 站群互链:只写本仓库 app.js 的 map(新收人物若已在图谱/纸站,当天就挂上互链按钮);
                # 其他仓库的缺口只进日志,由人工会话跑 --apply 收口(cron 不跨仓库留未提交改动)
                ["python3", "pipeline/build_crosslinks.py", "--apply", "--write-pod-only"],
                # 更新提醒:只对本轮收录成功的集发(new_ids 是 add_episode 回报的真实 id,
                # 不是 added 那个计数器 —— 别拿计数器当列表)
                # 2026-11-21:这里只写 push-latest.json(--dry-run 不发);真正发提醒挪到 push 成功之后(main 末尾)
                # ——以前在门禁前就发,门禁一拦,订阅者点开是 404(11-20/21 两轮)
                ["python3", "pipeline/push_notify.py", "--site", "aipodcast", "--dry-run", "--ids"] + new_ids]:
        rc, outp = run_cmd(cmd)
        log(f"  {'✓' if rc == 0 else '✗'} {cmd[1].split('/')[-1]} {('' if rc==0 else outp[-120:])}")

def gates_ok(new_ids):
    """提交前门禁,任何一道没过都不提交并告警。"""
    # JS 校验,过了才提交
    chk = subprocess.run(["node", "-e",
        "const fs=require('fs');const h=fs.readFileSync('app.js','utf8');"
        "new Function(h);"
        # 数据校验:领域 key 必须已登记(2026-07-02 曾因 efficiency 白屏)、id 不重复
        "const eps=JSON.parse(h.match(/const EPISODES = (\\[[\\s\\S]*?\\]);/)[1]);"
        "const fk=new Set([...h.match(/const FIELDS = \\{([\\s\\S]*?)\\n\\};/)[1].matchAll(/'([a-z-]+)':\\{en:/g)].map(m=>m[1]));"
        "const badf=eps.filter(e=>(e.fields||[]).some(f=>!fk.has(f)));"
        "if(badf.length)throw new Error('未登记领域:'+badf.map(e=>e.id).join(','));"
        "const ids=eps.map(e=>e.id);if(new Set(ids).size!==ids.length)throw new Error('重复 id');"
        "console.log('ok')"], capture_output=True, text=True, cwd=str(ROOT))
    if "ok" not in chk.stdout:
        fail("⚠️ JS 校验失败,放弃提交(保留改动供人工检查):" + chk.stderr[:150]); return False

    # 完整性审计门禁:只审本轮新收的集(全库有存量损坏,不能让它挡住每次自动运行)。
    # 2026-08-01 那批"空壳"集就是缺这道闸门才上线的 —— 语法是对的,内容是空的。
    if new_ids:
        rc_a, out_a = run_cmd(["node", "pipeline/audit_completeness.js"] + new_ids)
        if rc_a != 0:
            fail("⚠️ 完整性审计不通过,放弃提交(保留改动供人工检查):\n" + out_a[-600:]); return False
        log(f"  ✓ 完整性审计 {len(new_ids)} 期通过")

    # 术语门禁:fix_terms 跑过之后不该再有 Claude 误听残留(自动字幕把 Claude 听成
    # Cloud/Claw/Cloth/Clock 是常态,漏网就会一路发到线上)。
    rc_t, out_t = run_cmd(["python3", "pipeline/fix_terms.py", "--check"])
    if rc_t != 0:
        fail("⚠️ 术语检查未通过(仍有 Claude 误听残留),放弃提交:\n" + out_t[-300:]); return False

    # 嘉宾名门禁:与 postingest.sh 对齐。上面的 --apply 之后不该再有残留;还有残留说明
    # 登记名本身可能就是错的(--apply 拿登记名当权威,改不动这种),必须人工看一眼。
    rc_g, out_g = run_cmd(["python3", "pipeline/check_guest_names.py", "--check"])
    if rc_g != 0:
        fail("⚠️ 嘉宾名检查未通过(误听残留或登记名有误),放弃提交:\n" + out_g[-300:]); return False

    # index/ep 一致性门禁:与 postingest.sh 对齐。列表页读 index、详情页读 ep/<id>.json,
    # 标题存两份;build_mcp_data 对已剥离逐字稿的 ep 文件曾长期不回写,导致两处标题打架
    # (2026-09-04 查出 24 处,altman-davidsen-2026 详情页挂错标题十天)。
    rc_s, out_s = run_cmd(["node", "pipeline/check_index_ep_sync.js"])
    if rc_s != 0:
        fail("⚠️ index/ep 一致性未通过,放弃提交:\n" + out_s[-600:]); return False
    return True

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--days", type=int, default=120)
    ap.add_argument("--max", type=int, default=6)
    ap.add_argument("--channels-only", action="store_true",
                    help="只跑频道维度(跳过慢的人物维度 ytsearch),用于定向补收核心频道")
    a = ap.parse_args()
    if not KEY: sys.exit("需要 DEEPSEEK_API_KEY")
    log(f"=== auto_refresh 启动 (days={a.days} max={a.max} dry={a.dry_run}) ===")

    if not a.dry_run: sync_start()
    base = run_cmd(["git", "rev-parse", "HEAD"])[1].strip()   # 站点验证失败时 master 退回这里
    # 先确认 YouTube 抓得动(顺带让 yt-dlp 把轮换后的 cookie 写回主文件)。抓不动就别跑 20 分钟再报「没有新内容」
    ok, why = ytauth.preflight()
    log(f"YouTube 预检:{why}")
    if not ok:
        notify("YouTube 抓取不可用,本轮跳过", why); return
    st = load_state()
    log(f"在站:{len(st['people'])} 人 / {len(st['vids'])} 期")
    if a.channels_only:
        plan = []
        log("--channels-only:跳过人物维度")
    else:
        plan = discover(st["people"], st["vids"], a.days)
        log(f"人物维度:{len(plan)} 期;开始频道维度…")
    plan += discover_channels(st["people"], st["vids"], a.days)
    # 双维度去重(同视频) + 每人最多 2 期 + 全局限量(优先最新)
    from collections import Counter
    seen, cnt, uniq = set(), Counter(), []
    for x in sorted(plan, key=lambda x: x["date"], reverse=True):
        if x["vid"] in seen or cnt[x["pid"]] >= 2: continue
        seen.add(x["vid"]); cnt[x["pid"]] += 1; uniq.append(x)
    plan = uniq[:a.max]
    tried = sum(META_STATS.values()); bad = tried - META_STATS["ok"]
    log(f"视频详情抓取:{tried} 次,失败 {bad}" + (f"({dict((k, v) for k, v in META_STATS.items() if k != 'ok')})" if bad else ""))
    if bad >= 5 and bad > tried * 0.5:
        # 失败过半时「计划收录 0 期」不可信 —— 不是没有新内容,是抓不动
        notify("YouTube 详情抓取大面积失败", f"{bad}/{tried} 次失败 {dict(META_STATS)},本轮结果不可信;"
               "若是 bot 类,在终端运行 bash pipeline/refresh_yt_cookies.sh")
    log(f"选题闸门通过、计划收录 {len(plan)} 期:" + ", ".join(f"{x['pid']}({x['date']})" for x in plan))

    if a.dry_run:
        log("dry-run:不抓取不推送。"); print(json.dumps(plan, ensure_ascii=False, indent=1)); return
    if not plan:
        log("没有新内容,结束(不提交)。"); return

    added = 0
    new_ids = []   # 收录成功的集 id,供后面做完整性审计门禁
    new_people = []          # 本轮自动建档的新人物 pid,供提交信息/待补头像清单
    for x in plan:
        np = x.get("newPerson")
        if np:
            if ensure_person(x["pid"], np):
                note_pending_avatar(x["pid"], np, x["podEn"])
                new_people.append(x["pid"])
        pod_zh, new_pod = register_pod(x["podEn"], (meta(x["vid"]) or {}).get("desc", ""))
        if pod_zh is None:  # 已登记:取其 zh 名
            h = HTML.read_text(encoding="utf-8")
            mm = re.search(r"'" + re.escape(x["podEn"].replace("'", "\\'")) + r"':\{zh:'((?:[^'\\]|\\.)*)'", h)
            pod_zh = mm.group(1) if mm else x["podEn"]
        cmd = ["python3", "pipeline/add_episode.py", "--url", f"https://youtu.be/{x['vid']}",
               "--pid", x["pid"], "--guest", x["guest"], "--pod-en", x["podEn"], "--pod-zh", pod_zh,
               "--fields", x["fields"], "--date", x["date"]]
        rc, outp = run_cmd(cmd)
        if rc == 0 and "完成" in outp:
            added += 1; log(f"  ✓ 收录 {x['pid']} {x['date']}")
            m_eid = re.search(r"完成:(\S+)", outp)
            if m_eid: new_ids.append(m_eid.group(1))
        else:
            log(f"  ✗ 失败 {x['pid']}: {outp.strip().splitlines()[-1][:80] if outp.strip() else rc}")
            if np and x["pid"] in new_people:      # 人物是为这期新建的,这期没成 → 回滚,别留空人物页
                drop_person(x["pid"]); new_people.remove(x["pid"])
            if new_pod: drop_pod(x["podEn"])

    if not added:
        log("无成功收录,不提交。"); return

    regen_chain(new_ids)

    # 2026-09-09:此前按 plan 前 added 位拼人名,单集中途失败回滚时会把失败的人写进标题(romanugarte 失败却上了 commit)
    msg = f"chore: 自动保鲜 +{added} 期（{', '.join(i.split('-')[0] for i in new_ids) if new_ids else ''}）"
    if new_people:
        msg += f" +{len(new_people)} 新人物"
        log(f"本轮新建人物 {len(new_people)} 位（头像待补）:{', '.join(new_people)}")
    # 2026-11-21:门禁没过以前是「放弃提交、改动留在工作区」——第二天 cron 在脏工作区上接着收,
    # 两天的 12 期混成一堆都没上线(嘉宾名检查误报 Cool→Coxon)。现在与站点验证失败同样处理:转 fix 分支、master 退回。
    if not gates_ok(new_ids):
        divert_to_fix_branch(base, "提交前门禁未通过(详见上一条日志)", msg, new_ids); return

    # 站点验证(verify_site.js + check_transcript.py):过了才进 master;没过 → fix/auto-<日期> 分支,不推
    ok_v, why_v = site_verify(new_ids)
    if not ok_v:
        divert_to_fix_branch(base, why_v, msg, new_ids); return

    run_cmd(["git", "add", "-A"])
    rc, outp = run_cmd(["git", "commit", "-q", "-m", msg,
        "-m", "由 pipeline/auto_refresh.py 自动收录\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"])
    ok, why, bad_verify = push_with_merge(lambda: regen_chain([]), lambda: site_verify(new_ids))
    if bad_verify:
        divert_to_fix_branch(base, why, msg, new_ids); return
    rc2, outp2 = (0, "") if ok else (1, why)
    if ok and new_ids:
        rc_n, out_n = run_cmd(["python3", "pipeline/push_notify.py", "--site", "aipodcast", "--send-only", "--ids"] + new_ids)
        log(f"  {'✓' if rc_n == 0 else '✗'} push_notify.py 发送" + ("" if rc_n == 0 else " " + out_n.strip()[-120:]))
    if not ok:
        notify(f"{added} 期已收录但没上线", f"push 失败:{why[-100:]}。本地已提交,下次 cron 启动会自动补推")
    # 新收录 URL 即时推给 Bing 系(失败不影响主流程)。2026-09-05 前这里没传 --site,脚本直接报
    # 「需要 --site 或 --all」退出,cron 日志里的 ✗ indexnow 其实一天都没成功过。
    ix_cmd = ["python3", "pipeline/indexnow.py", "--site", "aipodcast"]
    if new_ids: ix_cmd += ["--urls"] + [f"https://aipodcast.jasonlin.tech/e/{i}/" for i in new_ids]
    rc_ix, out_ix = run_cmd(ix_cmd)
    log(f"  {'✓' if rc_ix == 0 else '✗'} indexnow" + ("" if rc_ix == 0 else " " + out_ix.strip()[-120:]))
    log(f"提交推送:{'✓ 已上线 +' + str(added) + ' 期' if rc2 == 0 else '✗ push 失败:' + outp2[-120:]}")
    log("=== 完成 ===")

if __name__ == "__main__":
    main()
