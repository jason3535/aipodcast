#!/usr/bin/env python3
"""
add_episode.py — 一条命令把一期播客做成站内双语全文(含目录、共识/反共识)并写进 app.js。

流程:抓字幕(yt-dlp) → DeepSeek 分块翻译(双语 ts) → DeepSeek 共识/反共识 → 取标题/导语
     → 存 transcripts/ep_<vid>.json → 插入 app.js 的 EPISODES[] 并按日期重排。

依赖: yt-dlp;环境变量 DEEPSEEK_API_KEY。
用法:
  export DEEPSEEK_API_KEY=sk-...
  python add_episode.py --url https://youtu.be/XXXX \
    --pid jensen --guest Jensen \
    --pod-en "Dwarkesh Podcast" --pod-zh "Dwarkesh 播客" \
    --fields deep-learning,robotics
  # 标题/导语/时长/日期不填则自动生成(DeepSeek)或取自 YouTube。
注意:--pid 必须已存在于 app.js 的 PEOPLE 中(新增人物先跑 add_person.py)。
"""
import argparse, json, os, re, subprocess, sys, tempfile, time, urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

BASE = Path(__file__).resolve().parent
HTML = BASE.parent / "app.js"  # 2026-07-25 起:数据/逻辑已从 index.html 拆到独立 app.js
TRANS = BASE / "transcripts"; TRANS.mkdir(exist_ok=True)
GLOSS = json.load(open(BASE / "glossary.json", encoding="utf-8"))
GT = "\n".join(f"  {k} → {v}" for k, v in GLOSS.items() if not k.startswith("_"))
KEY = os.environ.get("DEEPSEEK_API_KEY") or sys.exit("需要环境变量 DEEPSEEK_API_KEY")
URL = "https://api.deepseek.com/chat/completions"


# 模型:2026-07-25 曾从 deepseek-chat 换成 deepseek-v4-flash,2026-08-02 换回。
# v4-flash 是推理模型,reasoning_tokens 也计入 max_tokens(实测单块烧 7-12k),原来的
# max_tokens=12000 只剩约 1.5k 写正文 → finish_reason=length → JSON 截断 → 08-01 那批 18 期变空壳。
# 同一段 7000 字符转录实测:两者产出结构完全相同(4 节/10 turn),chat 24s、v4-flash 71s + 6768
# 推理 token。翻译分节是格式转换任务,推理无增量价值;且全站 490 期里 470 期是 chat 翻的,
# 混用两个模型长期会让译文风格不统一。
#
# 下面两道防护与模型选择正交,换回 chat 也保留:
#   1) mx 默认给到 32000,留足余量(chat 实测接受到 65536)
#   2) finish_reason=="length" 一律当失败重试 —— 截断必然是坏 JSON,不能让它伪装成"内容就这么少"
def call(system, user, mx=32000, retries=3):
    body = json.dumps({"model": "deepseek-chat", "messages": [
        {"role": "system", "content": system}, {"role": "user", "content": user}],
        "response_format": {"type": "json_object"}, "max_tokens": mx, "temperature": 0.3}).encode()
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 绕系统代理直连
    last = None
    for a in range(retries):
        try:
            req = urllib.request.Request(URL, data=body, headers={
                "Content-Type": "application/json", "Authorization": f"Bearer {KEY}"})
            r = json.load(op.open(req, timeout=300))
            ch = r["choices"][0]
            if ch.get("finish_reason") == "length":  # 截断必然是坏 JSON,别让它伪装成"内容就这么少"
                raise RuntimeError(f"输出被 max_tokens={mx} 截断(reasoning={ch.get('usage',{})})")
            return json.loads(ch["message"]["content"])
        except Exception as e:
            last = e; time.sleep(2 + a * 3)
    raise RuntimeError(str(last)[:200])



# yt-dlp 代理:默认走 Clash(7890),YTDLP_PROXY 可覆盖(设为空串 = 直连)。
# 2026-09-16:字幕端点对代理出口 IP 返回 429(前一天 4 路并行拉了 639 期标题),直连却正常——
# 出口 IP 不同,配额是分开算的。get_subs 在代理三次都拿不到时会自动再试一次直连。
def _proxy_args(force_direct=False):
    # 注意:不传 --proxy 并不是直连 —— yt-dlp 会读 HTTP_PROXY/ALL_PROXY 环境变量(本机 Clash),
    # 结果还是走那个被 429 的出口。yt-dlp 的约定是 --proxy "" 才强制直连,所以这里空串也要传。
    px = "" if force_direct else os.environ.get("YTDLP_PROXY", "http://127.0.0.1:7890")
    return ["--proxy", px]

import ytauth   # YouTube 登录态(2026-12-24),说明见 pipeline/ytauth.py

def vid_of(url):
    m = re.search(r"(?:v=|youtu\.be/|/shorts/|/embed/)([\w-]{11})", url)
    return m.group(1) if m else url


def yt_meta(url):
    # YouTube 会对密集请求限流,-J 返回空/`null` 会让旧代码 d.get 崩溃。重试 + 兜底(非致命)。
    for a in range(3):
        try:
            out = subprocess.run(["yt-dlp", *_proxy_args(), *ytauth.args(), "--skip-download", "--no-warnings", "-J", url],
                                 capture_output=True, text=True, timeout=90).stdout
            d = json.loads(out) if out.strip() else None
            if isinstance(d, dict):
                return d.get("title", ""), round((d.get("duration") or 0) / 60), (d.get("upload_date") or "")
        except Exception:
            pass
        if a < 2:
            time.sleep(15 + a * 20)
    print("  ⚠️ yt_meta 抓取失败(限流?),标题/时长改由 CLI 参数或 DeepSeek 兜底", file=sys.stderr)
    return "", 0, ""


SUB_END_MIN = 0   # 最后一条字幕的结束时刻(分钟);yt_meta 被限流拿不到时长时用它推算

def get_subs(url):
    # 字幕端点同样会被限流返回空;重试 + 退避 + --sleep-subtitles,尽量拿到自动字幕。
    # --write-subs 是 2026-08-14 补的:部分频道(如 WIRED)只上传**人工**英文字幕,自动字幕那栏
    # 只有 "en-en"(从英文机翻回英文)这种轨,--write-auto-subs --sub-lang en 一条都匹配不到 →
    # 拿到 0 字符直接判失败。两个开关一起给,yt-dlp 有人工就用人工(质量还更高),没有才退自动。
    global SUB_END_MIN
    for attempt in range(4):   # 第 4 次(attempt==3)绕过代理直连
        with tempfile.TemporaryDirectory() as td:
            subprocess.run(["yt-dlp", *_proxy_args(force_direct=(attempt == 3)), *ytauth.args(), "--skip-download", "--ignore-errors", "--write-subs", "--write-auto-subs", "--sub-lang", "en-US-orig,en-orig,en-US,en-GB,en",   # 2026-09-24:各语言轨走不同端点,en 被 429 时 en-US-orig 往往仍可下。必须 --ignore-errors:yt-dlp 默认一条轨失败就中止整个视频,后面的轨轮不到
                "--sub-format", "vtt", "--sleep-subtitles", "2", "-o", f"{td}/s.%(ext)s", url],
                capture_output=True, timeout=180)
            v = list(Path(td).glob("*.vtt"))
            if v:
                out, prev, last_ts = [], None, 0
                for ln in v[0].read_text(encoding="utf-8").splitlines():
                    ln = ln.strip()
                    if "-->" in ln:   # 记住最后一条时间轴的结束时刻,用于推算时长
                        mt = re.search(r"-->\s*(?:(\d+):)?(\d{2}):(\d{2})", ln)
                        if mt:
                            last_ts = max(last_ts, int(mt.group(1) or 0) * 3600 + int(mt.group(2)) * 60 + int(mt.group(3)))
                        continue
                    if not ln or ln == "WEBVTT" or ln.isdigit() or re.match(r"^\d{2}:\d{2}", ln):
                        continue
                    if ln.startswith(("Kind:", "Language:")):
                        continue
                    ln = re.sub(r"<[^>]+>", "", ln); ln = re.sub(r"\[[^\]]*\]", "", ln).strip()
                    if ln and ln != prev:
                        out.append(ln); prev = ln
                text = re.sub(r"\s+", " ", " ".join(out)).strip()
                if len(text) >= 2000:
                    SUB_END_MIN = round(last_ts / 60)
                    return text
        if attempt < 2:
            time.sleep(20 + attempt * 25)
    return ""


def fetch_transcript(url):
    """从网页速记稿取正文(财报电话会等**无字幕但有权威文字稿**的场合)。

    2026-08-28 加:NVIDIA Q2 FY2027 财报会只有 Benzinga 的转播视频且**没有任何字幕轨**,
    但存在带发言人标记的完整速记稿。此前 Apple Q3 那期(Six Colors 稿)是手工做的,
    这是第 5 期财报会 —— 与其再写一次性脚本,不如把这条入口固化下来。

    与自动字幕的本质区别:速记稿**自带发言人标记**,比模型猜的准得多,必须原样保留
    (财报会有 CFO + IR + 接线员 + 8-9 位分析师,靠 Host/Guest 二分法必然标错)。
    """
    # r.jina.ai 国内直连被重置,必须走 Clash(与 yt-dlp 同;DeepSeek 反过来要绕代理)。
    # 不能依赖环境变量:macOS 上 urllib 的 getproxies() 会优先读系统配置,export 未必生效。
    px = os.environ.get("HTTPS_PROXY") or "http://127.0.0.1:7890"
    op = urllib.request.build_opener(urllib.request.ProxyHandler({"http": px, "https": px}))
    raw = op.open(urllib.request.Request(
        "https://r.jina.ai/" + url, headers={"User-Agent": "Mozilla/5.0"}), timeout=120).read().decode("utf8", "ignore")
    i = raw.find("Markdown Content:")
    body = raw[i + len("Markdown Content:"):] if i > 0 else raw

    # 只取正文段:速记稿站点在正文前有「参会者名单」(每行都长得像发言人行,会产出一堆空块)、
    # 正文后有免责声明与推荐位。有 Presentation/Prepared Remarks 锚点就从那里开始。
    for anchor in ("## Presentation", "## Prepared Remarks", "Read the full transcript"):
        j = body.find(anchor)
        if j > 0:
            body = body[j + len(anchor):]
            break

    out, cur = [], None
    for ln in body.splitlines():
        ln = ln.strip()
        if not ln:
            continue
        # 广告位/导航/免责声明:插在正文里,不剔除会被当成发言内容翻译。命中后 cur 置空,
        # 免得它后面的推荐文章标题被挂到最后一位发言人名下。
        if re.match(r"^\*{0,2}(Advertisement|Discover more|Sponsored|Related|Share this|Disclaimer|"
                    r"Latest posts|Recommended|Categories|Search this site|Follow us|Follow on X|"
                    r"If you appreciate)\b", ln, re.I):
            cur = None; continue
        if re.match(r"^[*\-]\s*Report a typo\b", ln, re.I):   # Six Colors 文末链接
            cur = None; continue
        # Six Colors 版式(2026-11-04 Apple Q4 加):开场白是 `## John Ternus’s opening remarks` 小标题,
        # 问答是发言人与正文同一行 `**Michael Ng, Goldman Sachs**: 正文` → 记成 `Michael Ng (Goldman Sachs)`,
        # 与 Q3 那期手工稿的分析师写法一致。
        m = re.match(r"^#{2,3}\s+([A-Z][A-Za-z .'\-]{2,40}?)[’']s? (?:opening|prepared) remarks\s*$", ln, re.I)
        if m:
            cur = m.group(1).strip()
            out.append(f"\n[{cur}]: ")
            continue
        m = re.match(r"^\*\*([A-Z][A-Za-z .'’\-]{2,40})(?:,\s*([^*\n]{2,50}))?\*\*\s*:\s*(.+)$", ln)
        if m:
            cur = m.group(1).strip() + (f" ({m.group(2).strip()})" if m.group(2) else "")
            body_ln = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", m.group(3)).replace("**", "").replace("__", "")
            out.append(f"\n[{cur}]: {body_ln} ")
            continue
        # 发言人行的两种变体(同一份稿里混用):
        #   `**Colette Kress** — _Executive Vice President..._`  破折号前有空格、头衔带下划线
        #   `**Jensen Huang**— President and Chief Executive Officer`  紧跟破折号、头衔裸文本
        # 2026-08-28 只写了第一种,结果 Jensen 的 8 段回答全被并进上一位分析师的 turn ——
        # 正是站点最忌讳的「把两个人的话合并」。加新来源前务必把该稿所有 ** 开头行打印一遍。
        #   `**Sundar Pichai (CEO)**`  2026-10-29 Benzinga 新版式:头衔放括号里、在 ** 内 —— 不放行的话
        #   整场只剩 OPERATOR 一个发言人,CEO/CFO/分析师全并进接线员的 turn。
        m = re.match(r"^\*\*([A-Z][A-Za-z .'’\-]{2,40})(?:\s*\([^)\n]{1,70}\))?\*\*\s*[—–-]?\s*_?[^_\n]{0,80}_?\s*$", ln)
        if m:
            cur = m.group(1).strip()
            out.append(f"\n[{cur}]: ")
            continue
        if ln.startswith("#") or ln.startswith("!["):
            continue
        ln = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", ln)   # 去 markdown 链接,留锚文本
        ln = ln.replace("**", "").replace("__", "")
        if cur:
            out.append(ln + " ")
    text = re.sub(r"[ \t]+", " ", "".join(out)).strip()
    text = re.sub(r"\n{2,}", "\n", text)
    # 去掉没有正文的空发言块(名单残留/连续两个发言人行)
    text = re.sub(r"\n\[[^\]]+\]:\s*(?=\n|$)", "", text)
    return text


def chunks_scripted(t, size=7000):
    """速记稿分块:只在发言人边界切,且每块开头补上当前发言人。

    2026-08-28 事故:NVIDIA 那期 CFO 的陈述有 2906 词,被通用 chunks() 从中间切开,
    后续块开头没有 `[Colette Kress]:` 标记 → 模型从正文里的产品名 "Vera" 幻觉出一个
    叫 "Vero" 的发言人,7 节全部归错人。发言人标记是速记稿唯一的权威信息,不能被切没。
    """
    lines = [l for l in t.split("\n") if l.strip()]
    out, cur, cur_spk, carry = [], "", None, None
    for ln in lines:
        m = re.match(r"^\[([^\]]+)\]:\s*(.*)$", ln, re.S)
        if m:
            cur_spk = m.group(1)
        # 单个发言过长:内部按句子切,每片都重新冠上发言人名
        piece = ln
        while len(piece) > size:
            k = piece.rfind(". ", size // 2, size)
            k = k + 1 if k != -1 else size
            head, piece = piece[:k], piece[k:]
            if cur:
                out.append(cur); cur = ""
            out.append((f"[{cur_spk}]: " if not head.lstrip().startswith("[") else "") + head)
            piece = f"[{cur_spk}]: (continued) " + piece.lstrip()
        if len(cur) + len(piece) + 1 > size and cur:
            out.append(cur)
            cur = (f"[{cur_spk}]: (continued) " if not piece.lstrip().startswith("[") else "") + piece
        else:
            cur = (cur + "\n" + piece) if cur else piece
    if cur.strip():
        out.append(cur)
    return out


def chunks(t, size=7000):
    out, i, n = [], 0, len(t)
    while i < n:
        j = min(i + size, n)
        if j < n:
            k = t.rfind('. ', i + size // 2, j)
            if k == -1:
                k = t.rfind(' ', i + size // 2, j)
            if k != -1:
                j = k + 1
        out.append(t[i:j]); i = j
    return out


def guest_labels(guest):
    """guest 可以是 "Cat" 也可以是 "Cat,Thariq" —— 三人场(一主持 + 两嘉宾)按两个标签给,
    否则模型只有 Host/<guest> 两个格子,第二位嘉宾必然被塞进其中一个。
    2026-09-11 catwu-aiengine-2026 就是这么错的:Thariq 的话一半进 Host 一半进 Cat。"""
    return [g.strip() for g in str(guest).split(",") if g.strip()]


def translate(text, guest, scripted=False):
    if scripted:
        # 速记稿模式:输入自带 [发言人]: 标记。自动字幕那套「猜说话人」的规则在这里全是负作用
        # —— 财报会有 CFO/IR/接线员/8-9 位分析师,套 Host-Guest 二分法必然把 CFO 标成主持人。
        sec_sys = (f"""你是 AI Podcast 的转录编辑兼译者。输入是**带发言人标记的正式速记稿**
(格式 `[发言人姓名]: 正文`),常见于财报电话会。整理成按主题分节的中英对照阅读稿,输出 JSON。
- 【发言人铁律】spk **原样沿用方括号里的姓名**,绝不改写、绝不猜、绝不合并成 Host/Guest。
  姓名要写全(如 "Joseph Moore" 不能简写成 "Joe");标了 (continued) 的是同一人上一块的延续,
  沿用该姓名,**绝不能从正文里的产品名或公司名臆造一个发言人**。
  分析师提问保留其本名。接线员保留 "Operator"。速记稿的标记是权威的,不要用语气去推翻它。
- 不改原意、不杜撰、不省略;可清理重复语气词与口播噪音,合并同一人被拆碎的句子。
- 按主题切小节(如财务摘要、数据中心业务、供应链、分析师问答等),sec 用简短英文短语。
- 每个 turn 同时给 en(清理后英文)和 zh(地道中文)。严格用术语表。
- 财务数字、产品代号、公司名必须逐字保真,数字不得改写或换算。
- zh 一律使用全角中文标点（，。？！；：、弯引号“”、括号（））,不得混用半角 , ; : ? ! ( ) 或直引号 ";中英文之间、中文与数字之间加一个半角空格（如「营收 960 亿美元」）。
- 只输出 JSON:{{"ts":[{{"sec":"...","turns":[{{"spk":"...","en":"...","zh":"..."}}]}}]}}
术语表:
{GT}""")
        cks = chunks_scripted(text)
        ts = [None] * len(cks)
        errs = {}
        with ThreadPoolExecutor(max_workers=5) as ex:
            futs = {ex.submit(call, sec_sys, "速记稿:\n" + c): i for i, c in enumerate(cks)}
            for f in as_completed(futs):
                i = futs[f]
                try: ts[i] = f.result().get("ts", [])
                except Exception as e: ts[i] = []; errs[i] = str(e)[:160]
        if errs:
            for i in sorted(errs): print(f"  ✗ 第 {i+1}/{len(cks)} 块失败:{errs[i]}", file=sys.stderr)
            raise RuntimeError(f"{len(errs)}/{len(cks)} 块翻译失败,中止(不写入任何文件)")
        empty = [i for i, p in enumerate(ts) if not p]
        if empty:
            raise RuntimeError(f"第 {[i+1 for i in empty]} 块翻译返回空,中止(不写入任何文件)")
        return [s for part in ts for s in (part or [])]

    _gs = guest_labels(guest)
    if len(_gs) > 1:
        SPK_RULE = ('本场是**多位嘉宾**:' + "、".join(f'"{g}"' for g in _gs)
                    + ',主持人用 "Host"。**每位嘉宾各用自己的标签,绝不合并成一个人**——'
                      '两位嘉宾会互相补充、互相接话,谁说的就标谁;分不清是哪位嘉宾时,'
                      '按上下文里他们各自负责的领域和被点名的称呼判断,不要一律归给第一位。')
    else:
        SPK_RULE = f'嘉宾发言用 "{_gs[0] if _gs else guest}",主持人用 "Host"。'
    sec_sys = (f"""你是 AI Podcast 的播客转录编辑兼译者。输入是 AI 人物访谈的英文自动字幕。
整理成「按主题分节、按发言人分段」的中英对照阅读稿,输出 JSON。
- 清理口语、修自动字幕错词、合并碎句;不改原意,不杜撰。
- 按主题切小节,sec 用简短英文短语。节内 spk:{SPK_RULE}
- 【说话人判定铁律】主持人=提问方:向对方发问(「你觉得/你怎么看/请讲讲/我很好奇你…」)、引导话题、念赞助广告、开场结尾致谢;嘉宾=被问的人,用第一人称讲亲身经历与自己公司内部("我在 Apple 时/我们团队")。称呼对方为「你」并向其提问的一定是主持人。
- 长问题会被自动字幕切碎:提问的延续部分仍属主持人,绝不能把问题后半段并进嘉宾的 turn。若一个 turn 前半是提问、后半是回答,必须拆成两个 turn 分属两人。逐 turn 自检 spk 与内容是否矛盾。
- 【禁止合并两人的话】自动字幕没有说话人标记,一段连续文字里往往藏着两个人。以下四种必须拆成独立 turn(en 与 zh 同步在句边界切):
  ① **短插话**:「什么数据？」「真的吗？」「什么时候？」「多少？」这类突然打断的短问句,是对方插话,不能并进说话人的长句里。典型错误:「数据也反驳了你的说法。什么数据？所有关于犯罪的数据。」——中间那句是对方问的。
  ② **附和后反驳**:「我同意……但那不是我要说的」之后若立场反转为维护对方被质疑的对象,则反转处开始换人。没人会对自己刚说完的话说「我同意」。
  ③ **提议与接受**:发出邀请(「我们可以去 X 转转」)与接受邀请(「当然，很乐意」)必然是两个人。
  ④ **一问一答被并轮**:「最后一次是什么时候？」+「就是几年前」+ 之后的长篇论述,是「问—答—新论述」三段,分属两人。
- 【对制作方说的话属嘉宾】「这段请保留」「别剪掉」「keep this part in」是受访者对编辑提的要求,一定是嘉宾;主持人的对应回应是「我们会全部保留」。
- 【事实一致性自检】通篇核对谁是谁:谁住在哪、谁没去过哪、谁的公司是哪家、谁在为哪家媒体工作,前后不能互相矛盾。例:同一个人不能既说「我一直住在英国」又被问「你几年没去过英国了」;说「《经济学人》的缺点和我们世界观的缺点」的只能是该媒体的人。发现矛盾就是说话人标错了,回头改正。
- 每个 turn 同时给 en(清理后英文)和 zh(地道中文)。严格用术语表。
- zh 一律使用全角中文标点（，。？！；：、弯引号“”、括号（））,不得混用半角 , ; : ? ! ( ) 或直引号 ";中英文之间、中文与数字之间加一个半角空格（如「营收 17 亿」「用 Claude Code 开发」）。
- 只输出 JSON:{{"ts":[{{"sec":"...","turns":[{{"spk":"...","en":"...","zh":"..."}}]}}]}}
术语表:
{GT}""")
    cks = chunks(text)
    ts = [None] * len(cks)
    errs = {}
    with ThreadPoolExecutor(max_workers=5) as ex:
        futs = {ex.submit(call, sec_sys, "英文转录:\n" + c): i for i, c in enumerate(cks)}
        for f in as_completed(futs):
            i = futs[f]
            try: ts[i] = f.result().get("ts", [])
            except Exception as e: ts[i] = []; errs[i] = str(e)[:160]
    # 提交门禁:任何一块翻译失败都会让全文缺一段,但页面上看不出来。宁可整期不收,也不写半截稿。
    if errs:
        for i in sorted(errs): print(f"  ✗ 第 {i+1}/{len(cks)} 块失败:{errs[i]}", file=sys.stderr)
        raise RuntimeError(f"{len(errs)}/{len(cks)} 块翻译失败,中止(不写入任何文件)")
    empty = [i for i, p in enumerate(ts) if not p]
    if empty:
        raise RuntimeError(f"第 {[i+1 for i in empty]} 块翻译返回空,中止(不写入任何文件)")
    return [s for part in ts for s in (part or [])]


def insights(text):
    ins_sys = (f"""你是 AI Podcast 编辑。读访谈英文转录,提炼两组要点,输出 JSON:
{{"consensus":[{{"en":"...","zh":"..."}}],"contrarian":[{{"en":"...","zh":"..."}}]}}
- consensus(核心观点):嘉宾在本期最重要、最值得记住的主张与判断,4-6 条。
- contrarian(反共识):与主流/普遍预期相左的逆向、反直觉观点,4-6 条。
每条 en≤22 词 + 地道中文 zh,基于真实内容不杜撰。严格用术语表。只输出 JSON。
术语表:
{GT}""")
    return call(ins_sys, "英文转录:\n" + text[:120000])  # mx 用默认 32000:推理模型下 7000 会被 reasoning 吃光


def meta(text, guest, ytitle=""):
    """自动标题/导语。2026-09-14/15 连出两种失败,这里一并堵上:
    - dario-cbssunda-2026:模型多吐了一个 "type":"json_object" 键,四个字段全空,却照常写库上线
      → 只取四个键、逐个校验非空,不合格重试一次,仍不行就抛错(转录已先落盘,不会白翻)。
    - elon-allinpod-2026:只看转录前 6000 字符,开场是 Gwynne 在讲,标题写成「Gwynne Shotwell on…」
      Elon 一字未提 → 把嘉宾名单与 YouTube 原标题喂给模型,多嘉宾时标题/导语必须覆盖每一位,
      取样也改成开头 + 中段两截,并校验每位嘉宾的名字出现在 tEn 或 sEn 里。"""
    gs = guest_labels(guest)
    multi = len(gs) > 1
    m_sys = (f"""你是 AI Podcast 编辑。基于访谈转录,产出元信息 JSON:
{{"tEn":"英文标题(精炼)","tZh":"中文标题","sEn":"英文一句话导语","sZh":"中文一句话导语"}}。
- 本期嘉宾:{"、".join(gs)}{f"(共 {len(gs)} 位,标题与导语必须同时点到每一位,不能只写其中一人)" if multi else ""}
- YouTube 原标题:{ytitle or "(无)"} —— 主题以它为准;转录节选可能只是其中一人在讲的片段
- 四个字段都不能为空;只输出这四个键,不要任何多余字段。只输出 JSON。""")
    if multi and len(text) > 12000:
        mid = len(text) // 2
        sample = text[:5000] + "\n…(中略)…\n" + text[mid:mid + 4000]
    else:
        sample = text[:6000]
    err = ""
    for attempt in range(2):
        r = call(m_sys, "英文转录:\n" + sample) or {}
        m = {k: str(r.get(k) or "").strip() for k in ("tEn", "tZh", "sEn", "sZh")}
        missing = [k for k, v in m.items() if not v]
        hay = (m["tEn"] + " " + m["sEn"]).lower()
        uncovered = [g for g in gs if multi and g.lower() not in hay]
        if not missing and not uncovered:
            return m
        err = f"缺字段 {missing} / 未覆盖嘉宾 {uncovered}"
        print(f"  自动标题/导语第 {attempt + 1} 次不合格:{err},重试", file=sys.stderr)
    raise RuntimeError(f"自动标题/导语两次都不合格({err}),中止。转录已缓存,可用 --title-en/--title-zh/--sub-en/--sub-zh 手动给定后重跑")


def load_episodes(html):
    a = html.index("const EPISODES = ")
    b = html.index("/* ====== REAL ASSETS")
    arr = html[a + len("const EPISODES = "):b].rstrip().rstrip(";").rstrip()
    return json.loads(arr), a, b


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--pid", required=True)
    ap.add_argument("--guest", required=True, help="嘉宾名(spk 用,如 Jensen)")
    ap.add_argument("--pod-en", required=True); ap.add_argument("--pod-zh", required=True)
    ap.add_argument("--fields", required=True, help="逗号分隔,如 deep-learning,robotics")
    ap.add_argument("--date", default=""); ap.add_argument("--min", type=int, default=0)
    ap.add_argument("--title-en", default=""); ap.add_argument("--title-zh", default="")
    ap.add_argument("--sub-en", default=""); ap.add_argument("--sub-zh", default="")
    ap.add_argument("--transcript-url", default="",
                    help="从网页速记稿取正文(无字幕的财报电话会等)。给了它就不走 yt-dlp,"
                         "--url 仍作为读者可回溯的来源链接;--date/--min 此时必须显式给。")
    a = ap.parse_args()
    a.pod_en = a.pod_en.strip(); a.pod_zh = a.pod_zh.strip()  # 台名首尾空格会分裂节目

    scripted = bool(a.transcript_url)
    if scripted:
        vid = re.sub(r"[^a-z0-9]+", "", a.pid.lower())[:12] + "-" + re.sub(r"[^a-z0-9]+", "", a.pod_en.lower())[:10]
        print(f"[1/5] 速记稿 {a.transcript_url}", file=sys.stderr)
        ytitle, ymin, ydate = "", 0, ""
        text = fetch_transcript(a.transcript_url)
        if len(text) < 2000:
            sys.exit(f"速记稿正文不足({len(text)} 字符),无法生成。")
        if text.count("[") < 4:
            sys.exit(f"速记稿里只解析出 {text.count('[')} 个发言人标记,格式不符预期,中止。")
    else:
        vid = vid_of(a.url)
        print(f"[1/5] 元数据 + 字幕 {vid}", file=sys.stderr)
        ytitle, ymin, ydate = yt_meta(a.url)
        text = get_subs(a.url)
        if len(text) < 2000:
            sys.exit(f"字幕不足({len(text)} 字符),无法生成。")

    # 后面还有 fields 白名单等门禁,挂了就得重跑;翻译是最贵的一步(整期 8 块 × DeepSeek),
    # 已有缓存就直接复用。2026-08-28:NVIDIA 那期正因 --fields 未登记被拦,翻译白烧一次。
    cache = TRANS / f"ep_{vid}.json"
    cached = None
    if cache.exists():
        try:
            c = json.load(open(cache, encoding="utf-8"))
            if c.get("ts") and c.get("insights"):
                # 缓存里的说话人标签必须覆盖本次要求的每一位嘉宾。2026-09-15 kokotajlo-mts-2026
                # 用 --guest "Daniel,Thomas" 重收,直接复用了单嘉宾时代的缓存,多嘉宾提示词根本没跑。
                have = {t.get("spk") for sec in c["ts"] for t in sec.get("turns", [])}
                lack = [g for g in guest_labels(a.guest) if g not in have]
                if lack:
                    print(f"[2/5] 缓存 {cache.name} 缺说话人标签 {lack},弃用重翻", file=sys.stderr)
                else:
                    cached = c
        except Exception:
            pass
    if cached:
        print(f"[2/5] 复用已有翻译缓存 {cache.name}({len(cached['ts'])} 节)", file=sys.stderr)
        ts, ins = cached["ts"], cached["insights"]
    else:
        print(f"[2/5] 翻译({len(text)} 字符)", file=sys.stderr)
        ts = translate(text, a.guest, scripted=scripted)
        print(f"[3/5] 共识/反共识", file=sys.stderr)
        ins = insights(text)
    json.dump({"ts": ts, "insights": ins}, open(TRANS / f"ep_{vid}.json", "w"), ensure_ascii=False)  # 先落盘:下面 meta 抛错也不丢翻译

    tEn, tZh, sEn, sZh = a.title_en, a.title_zh, a.sub_en, a.sub_zh
    if not (tEn and tZh and sEn and sZh):
        print(f"[3.5] 自动标题/导语", file=sys.stderr)
        m = meta(text, a.guest, ytitle)
        tEn = tEn or m["tEn"]; tZh = tZh or m["tZh"]
        sEn = sEn or m["sEn"]; sZh = sZh or m["sZh"]

    eid = f"{a.pid}-{re.sub(r'[^a-z0-9]+','',a.pod_en.lower())[:8]}-{(a.date or (ydate[:4] if ydate else ''))[:4]}"
    # 同人同播客同年会撞 id;撞了自动加后缀 b/c/d…,绝不静默替换旧集(2026-07 naval 曾因此丢过一期)
    _existing = HTML.read_text(encoding="utf-8")
    if f'"id": "{eid}"' in _existing:
        for suf in "bcdefgh":
            if f'"id": "{eid}{suf}"' not in _existing:
                eid += suf
                print(f"  id 撞车,改用:{eid}", file=sys.stderr)
                break
        else:
            sys.exit(f"id {eid} 后缀 b-h 全被占用,请手工指定")
    edate = a.date or (f"{ydate[:4]}-{ydate[4:6]}-{ydate[6:]}" if ydate else "")
    # yt_meta 被限流时 ydate/ymin 会是空:日期空会让这期排到列表最底、id 变成 `xxx-` 尾巴,必须显式补
    if not edate:
        sys.exit("日期为空(yt_meta 被限流且未传 --date),请补 --date YYYY-MM-DD 后重跑")
    emin = a.min or ymin or SUB_END_MIN   # 限流拿不到时长时,用字幕末尾时间戳推算(误差通常 <1 分钟)
    if not emin:
        sys.exit("时长为空(yt_meta 被限流、未传 --min,且字幕没有可用时间轴),请补 --min <分钟> 后重跑")
    if not (a.min or ymin):
        print(f"  ⚠️ yt_meta 无时长,按字幕末尾时间轴推算为 {emin} 分钟", file=sys.stderr)
    pod = {"en": a.pod_en, "zh": a.pod_zh}
    fields = [f.strip() for f in a.fields.split(",") if f.strip()]
    # 领域必须是站内已登记的 key,否则前端 fdot 渲染会挂(2026-07-02 曾因 efficiency 白屏)
    valid_fields = set(re.findall(r"'([a-z-]+)':\{en:", re.search(r"const FIELDS = \{(.*?)\n\};", open(BASE.parent / "app.js", encoding="utf-8").read(), re.S).group(1)))
    bad = [f for f in fields if f not in valid_fields]
    if bad:
        sys.exit(f"--fields 含未登记领域 {bad},可用: {sorted(valid_fields)}")
    # 速记稿模式没有视频 id(vid 是 pid+台名拼的),来源必须用 --url,否则会生成不存在的 youtu.be 链接
    src = a.url if scripted else f"https://youtu.be/{vid}"

    # 逐字稿权威源:写 mcp-data/ep/<id>.json(网页懒加载 + MCP 都用它);内联只存元数据,首屏才不臃肿
    epdir = BASE.parent / "mcp-data" / "ep"; epdir.mkdir(parents=True, exist_ok=True)
    json.dump({"id": eid, "pid": a.pid, "podEn": a.pod_en, "podZh": a.pod_zh,
               "date": edate, "min": emin, "fields": fields, "tEn": tEn, "tZh": tZh, "sEn": sEn, "sZh": sZh,
               "src": src, "insights": ins, "transcript": ts},
              open(epdir / f"{eid}.json", "w"), ensure_ascii=False)

    # 内联 EPISODES 只存元数据 + insights(不含 ts),保持 index.html 轻量
    ep = {"id": eid, "pid": a.pid, "pod": pod, "date": edate, "min": emin,
          "fields": fields, "src": src, "tEn": tEn, "tZh": tZh, "sEn": sEn, "sZh": sZh, "insights": ins,
          "addedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}   # 收录时间戳(UTC,精确到秒;最近上新按此精确排序)

    print(f"[4/5] 写入 app.js(元数据)+ mcp-data/ep(全文)", file=sys.stderr)
    html = HTML.read_text(encoding="utf-8")
    if a.pid not in html:
        print(f"  ⚠️ 提醒:PEOPLE 里似乎没有 '{a.pid}',请先用 add_person.py 新增人物+照片。", file=sys.stderr)
    eps, ai, bi = load_episodes(html)
    eps = [e for e in eps if e.get("id") != ep["id"]] + [ep]
    eps.sort(key=lambda e: e.get("date", ""), reverse=True)
    html = html[:ai] + "const EPISODES = " + json.dumps(eps, ensure_ascii=False) + ";\n\n" + html[bi:]
    HTML.write_text(html, encoding="utf-8")
    try:  # 保持首页轻量:把 insights/brief 抽到 data/ep-extra.json(首屏后前端非阻塞回填)
        subprocess.run(["python3", str(Path(__file__).parent / "split_extra.py")], check=False)
    except Exception as _e:
        print(f"  ⚠️ split_extra 未跑:{_e}", file=sys.stderr)
    try:  # 说话人错标质检(只报告不改;见 diarization-check skill)
        subprocess.run(["python3", str(Path(__file__).parent / "check_diarization.py"), eid], check=False)
    except Exception as _e:
        print(f"  ⚠️ check_diarization 未跑:{_e}", file=sys.stderr)
    print(f"[5/5] 完成:{eid} | {len(ts)} 章 + 共识{len(ins.get('consensus',[]))}/反{len(ins.get('contrarian',[]))}", file=sys.stderr)
    print(f"  提示:跑 `node pipeline/build_mcp_data.js` 刷新 MCP 检索索引,然后 git add mcp-data && push")


if __name__ == "__main__":
    main()
