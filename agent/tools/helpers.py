"""AgentStudio agent tools - shared helpers (decode / ANSI / preview URL)."""
import codecs
import re
import sys
import time

def _tool_log(msg):
    """打印工具执行日志到 stderr。"""
    ts = time.strftime("%H:%M:%S", time.localtime())
    print(f"[tools {ts}] {msg}", file=sys.stderr, flush=True)

def _utf8_blemish_count(seg, cap=2):
    """按 UTF-8 逐字节喂增量解码器，数"卡住的次数"（坏点），最多数到 cap。

    真 GBK 中文几乎每一步都卡（实测 511 行真实 GBK 样本：79% 的行坏点 ≥4）；
    而"本来是 UTF-8、只被砍坏了一个字符"的行只有 1 个坏点（实测样例：
    会话 8fb7eac34d65 msg150 的 `...的自写渲染器...` 行 = 1）。
    """
    dec = codecs.getincrementaldecoder("utf-8")()
    n = 0
    for byte in seg:
        try:
            dec.decode(bytes((byte,)))
        except UnicodeDecodeError:
            n += 1
            if n >= cap:
                return n
    return n


def _utf8_valid_ratio(seg):
    """非 ASCII 字节里，能组成**合法 UTF-8 多字节序列**的比例。

    实测（511 行真实 GBK 中文行 vs 580 行真实 UTF-8 中文行）：
      真 UTF-8 行 ratio 全部 = 1.00；真 GBK 行中位数 0.19、p95 仍 < 0.9。
    """
    good = total = 0
    i, n = 0, len(seg)
    while i < n:
        b = seg[i]
        if b < 0x80:
            i += 1
            continue
        total += 1
        L = 2 if 0xC2 <= b <= 0xDF else 3 if 0xE0 <= b <= 0xEF else 4 if 0xF0 <= b <= 0xF4 else 0
        if L and i + L <= n:
            try:
                seg[i:i + L].decode("utf-8")
                good += 1
                i += L
                continue
            except UnicodeDecodeError:
                pass
        i += 1
    return (good / total) if total else 0.0


# 「本来就是 UTF-8，只被砍坏了一个字符」的判定门槛。
# 三个条件同时满足才生效，为的是**不误伤真 GBK 行**：
#   · 坏点恰好 1 个（真 GBK 行 79% 坏点 ≥4）；
#   · 非 ASCII 字节 ≥ 12（太短的片段证据不足，实测唯一的 badspot==1 真 GBK 行
#     是 `>编辑</`，只有 4 个非 ASCII 字节 —— 靠这条挡掉）；
#   · UTF-8 合法比 ≥ 0.8。
# 实测误判面：真实 GBK 行 0/511。
_UTF8_BLEMISH_MIN_NONASCII = 12
_UTF8_BLEMISH_MIN_RATIO = 0.8


def _looks_like_utf8_with_one_blemish(seg):
    if sum(1 for b in seg if b >= 0x80) < _UTF8_BLEMISH_MIN_NONASCII:
        return False
    if _utf8_blemish_count(seg, cap=2) != 1:
        return False
    return _utf8_valid_ratio(seg) >= _UTF8_BLEMISH_MIN_RATIO


def _decode_segment(seg):
    """单段（通常是一行）字节 → str。绝不让"整段变乱码"。

    严格解码按 utf-8 → gbk → big5 依次尝试。但在**信 GBK 之前**先排一次雷：
    GBK 能"成功"解码绝大多数 UTF-8 字节（`鐨勮嚜鍐欐覆鏌撳櫒` 就是这么来的），
    所以若这段其实是"UTF-8 里混进了一个坏字节"，宁可走 utf-8 + replace，
    让**那一个坏字节**变成替换符，而不是让整行变成另一种乱码。
    都判不出来时，各自带 replace 解一遍，取替换字符更少的那个。
    """
    try:
        return seg.decode("utf-8")          # 快路径：本来就是 UTF-8（最常见）
    except UnicodeDecodeError:
        pass
    if _looks_like_utf8_with_one_blemish(seg):
        return seg.decode("utf-8", errors="replace")
    for enc in ("gbk", "big5"):
        try:
            return seg.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    best = None
    for enc in ("utf-8", "gbk"):
        s = seg.decode(enc, errors="replace")
        n = s.count("\ufffd")
        if best is None or n < best[0]:
            best = (n, s)
    return best[1]


def _smart_decode(b):
    """Smart decode bytes to string（2026-09-19 重写，见下）。

    ★★ 为什么不能"整段猜一个编码"：
      子进程的输出**天然是混合编码**——我们给 Python 设了 PYTHONIOENCODING=utf-8，
      node 本来就写 UTF-8，而 cmd 内置命令（echo / type / findstr / dir）走控制台
      代码页 CP936（GBK）。只要一条命令里既有 `echo 中文` 又有 node/python 打印，
      这段字节就**同时**含 GBK 与 UTF-8。

      旧实现是"整段级联猜测 + latin-1 兜底"，而 latin-1 **永不抛异常**：
      整段 utf-8 失败、gbk 失败后必然落到 latin-1 → 于是只要有**一个**任何编码
      都解不了的字节（或一处 GBK/UTF-8 混排），**整段输出**（可能上万行、
      整份测试报告）100% 变成 `å¤±è´¥` 这种乱码。
      实锤：2026-09-19 会话 8fb7eac34d65 里 25 条 tool 结果是这样整段乱码的，
      连模型自己都读不懂「通过 8 / 失败 0 / 跳过 7」汇总行，转而去"修"并不存在的
      汇总缺失问题——乱码不只是难看，它直接污染模型看到的证据。

    ★ 新策略（不变量：单行出错最多毁这一行，绝不牵连整段）：
      1) 快路径：整段 utf-8 / gbk / big5 能严格解开就直接返回（与旧行为一致，
         纯 UTF-8 与纯 GBK 结果**逐字节不变**）；
      2) 都不行 → 按行切分，**逐行**独立解码（一行通常只出自一个写入者）；
      3) 彻底去掉 latin-1 兜底——它是"整段乱码发生器"，没有任何正当用途。
    """
    if not b:
        return ""
    if isinstance(b, str):
        return b
    for enc in ("utf-8", "gbk", "big5"):
        try:
            return b.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    out = []
    for i, seg in enumerate(b.split(b"\n")):
        if i:
            out.append("\n")
        if seg:
            out.append(_decode_segment(seg))
    return "".join(out)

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
