"""AgentStudio agent tools - shared helpers (decode / ANSI / preview URL)."""
import re
import sys
import time

def _tool_log(msg):
    """打印工具执行日志到 stderr。"""
    ts = time.strftime("%H:%M:%S", time.localtime())
    print(f"[tools {ts}] {msg}", file=sys.stderr, flush=True)

def _smart_decode(b):
    """Smart decode bytes to string.
    Tries UTF-8 first, then GBK (Windows Chinese), then latin-1 as fallback.
    Works correctly on all platforms, especially Windows where CMD defaults to GBK.
    """
    if not b:
        return ""
    if isinstance(b, str):
        return b
    for enc in ("utf-8", "gbk", "cp936", "big5", "latin-1"):
        try:
            return b.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return b.decode("utf-8", errors="replace")

# ---- 本地预览地址识别 -----------------------------------------------------
# dev server（node / vite / next / express …）的启动输出常带 ANSI 彩色、光标控制
# 等转义序列；若直接贪婪匹配，转义字节会被一起吃进 URL，导致预览地址"乱码"。
# 正确做法：先剥 ANSI，再匹配，最后去掉查询串/片段与尾部杂标点。
_ANSI_RE = re.compile(
    r"\x1b\[[0-9;?]*[ -/]*[@-~]"              # CSI：颜色、光标移动等
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"     # OSC：终端标题等
    r"|\x1b[@-Z\\-_]"                         # 其它两字节转义
)

_PREVIEW_URL_RE = re.compile(
    r"https?://(?:localhost|127\.0\.0\.1)(?::\d+)?(?:/[^\s\x22'<>\x60|^\\]*)?",
    re.IGNORECASE,
)

def _strip_ansi(text):
    """剥掉 ANSI 转义序列（彩色输出 / 光标控制等）。"""
    if not text:
        return ""
    return _ANSI_RE.sub("", text)

def _extract_preview_url(text):
    """从进程输出里提取本地预览地址。

    先剥 ANSI，再匹配 http(s)://localhost|127.0.0.1[:port][/path]，
    最后去掉查询串/片段与尾部杂标点（`).,;:'"` 等）。找不到返回 None。
    """
    clean = _strip_ansi(text)
    if not clean:
        return None
    m = _PREVIEW_URL_RE.search(clean)
    if not m:
        return None
    url = m.group(0).split("?", 1)[0].split("#", 1)[0]
    url = url.rstrip(").,;:'\"!]}>")
    url = url.rstrip("/")
    return url or None
