"""yt-dlp 的 YouTube 登录态(2026-12-24 加)。

起因:2026-12-23 起 Clash 出口 IP 被 YouTube 标成机器人,取视频详情一律报
「Sign in to confirm you're not a bot」。ytsearch 还能用,但 auto_refresh 的 meta() 吞掉了错误,
候选在进闸门前被全部丢掉,日志只显示「没有新内容」,连续两天 0 期。

做法:用 Safari 里已登录 YouTube 的 cookie。
- launchd 读不了 Safari 的 cookie(TCC:Operation not permitted),所以先在终端导出一份文件:
  `bash pipeline/refresh_yt_cookies.sh`(只保留 youtube.com / google.com 的条目,chmod 600)
- 文件放在 ~/.config/aipodcast/yt-cookies.txt:不在本仓库里,也被家目录仓库的 .gitignore `/*` 排除。
  **绝不能放进任何 git 仓库**(家目录仓库曾误推过 cookie)。
- yt-dlp 用 --cookies 时会把服务端轮换的新 cookie 写回文件,文件因此能保鲜。
  但多进程并发写同一个文件会写坏,所以:每轮开头由 preflight() 用主文件单独跑一次(顺带写回),
  之后各次调用(含线程池并发)都用本进程的只读快照。
- 有登录态时 YouTube 可能拿不到视频格式(PO token),-J 会因「Requested format is not available」
  整体失败;取元数据/字幕时要加 --ignore-no-formats-error。下载音频/画面的调用别加。
"""
import atexit, os, shutil, subprocess, tempfile
from pathlib import Path

COOKIES = Path(os.environ.get("YTDLP_COOKIES") or Path.home() / ".config/aipodcast/yt-cookies.txt")
_snap = None


def _snapshot():
    global _snap
    if _snap is None and COOKIES.is_file():
        fd, p = tempfile.mkstemp(prefix="ytck-", suffix=".txt")
        os.close(fd)
        shutil.copyfile(COOKIES, p)
        os.chmod(p, 0o600)
        atexit.register(lambda: os.path.exists(p) and os.remove(p))
        _snap = p
    return _snap


def args(meta=True):
    """拼到 yt-dlp 命令里的鉴权参数。meta=True 用于只取元数据/字幕的调用。"""
    snap = _snapshot()
    a = ["--cookies", snap] if snap else []
    if meta:
        a.append("--ignore-no-formats-error")
    return a


def classify(stderr):
    """把 yt-dlp 的报错归类,供告警统计。"""
    s = stderr or ""
    if "confirm you" in s and "not a bot" in s: return "bot"     # 机器人验证 = 登录态失效/IP 被标
    if "429" in s or "Too Many Requests" in s: return "429"
    if "Private video" in s or "unavailable" in s.lower(): return "unavailable"
    return "other"


def preflight(vid="jNQXAC9IVRw"):
    """每轮开头调一次:用主 cookie 文件取一条视频的元数据。
    返回 (ok, 原因)。成功时 yt-dlp 会把轮换后的 cookie 写回主文件,并重做本进程快照。"""
    global _snap
    cmd = ["yt-dlp", "--skip-download", "--no-warnings", "--ignore-no-formats-error",
           "--print", "%(duration)s", f"https://youtu.be/{vid}"]
    if COOKIES.is_file():
        cmd[1:1] = ["--cookies", str(COOKIES)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except Exception as e:
        return False, f"preflight 超时/异常:{str(e)[:60]}"
    if r.returncode == 0 and r.stdout.strip() not in ("", "NA"):
        _snap = None   # 主文件可能刚被写回,下次 args() 重新拍快照
        return True, "ok" if COOKIES.is_file() else "ok(无 cookie 文件)"
    why = classify(r.stderr)
    if why == "bot":
        hint = "cookie 文件不存在" if not COOKIES.is_file() else "cookie 已失效"
        return False, f"YouTube 要求机器人验证({hint}),请在终端运行 bash pipeline/refresh_yt_cookies.sh"
    return False, f"preflight 失败[{why}]:{(r.stderr or '').strip().splitlines()[-1:] or ['?']}"
