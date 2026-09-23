"""工具输出归档 —— 「转文件而非截断」（对标 Cursor Dynamic Context Discovery）。

═══ 为什么需要这一层（2026-09-23）═══

本模块解决的核心矛盾：

    上下文预算不够时，超大工具输出（读大文件、跑测试、抓网页）必然要瘦身。
    瘦身有两条路：

      A. **截断**（本项目旧做法）—— 直接丢掉中间内容。
         代价：信息**不可逆丢失**。模型事后发现"我需要刚才那段中间的内容"，
         它没有任何办法拿回来，只能重读整个文件（又烧一轮）或干脆猜。
         实测：Read 一个 200KB 的文件 → 单条 ≈5.4 万 token，截到 2000 字符后
         中间的类定义、函数签名全没了。

      B. **转存文件 + 给检索入口**（Cursor 的做法）—— 内容一个字不丢地写到磁盘，
         上下文里只放"头尾预览 + 文件路径 + 怎么按需取回"。
         模型想细看就用 Grep 定位行号、再用 Read 带 offset/limit 精读。

Cursor 的实测结论（Dynamic Context Discovery）：
    "write the output to a file and give the agent the ability to read it ...
     This has resulted in **fewer unnecessary summarizations** when reaching
     context limits."
——因为模型不需要"凭记忆猜"，也就不必为了保险而重跑工具或提前做摘要。

本项目已具备的能力（所以这条路是通的）：
    · Grep 返回 `路径:行号: 内容`，模型能直接定位
    · Read 支持 offset / limit，能精确切片
    · 归档路径落在项目内 → fs_access 白名单允许读取（无需额外放行）

设计原则：
    1. **失败绝不阻断主流程**。归档写不进去（磁盘满/权限/路径非法）就返回 ""，
       调用方原样退回截断路径 —— 宁可丢信息，也不能因为归档失败让整轮任务挂掉。
    2. **不重复归档**。同一份内容（长度 + 内容哈希）只写一次，返回同一路径。
       长会话里同一条输出可能被反复要求瘦身，反复写盘既慢又脏。
    3. **有硬上限**。单份 5MB / 目录总量 200MB，超出就清理最老的文件。
       归档不该变成第二个磁盘黑洞（项目铁律：参数往大配但要有兜底）。
"""

import hashlib
import os
import re
import threading
import time

# 归档目录（项目根下的独立目录，**不能在 .agentstudio/ 里面**）
#
# ★ 2026-09-23 实测踩坑（这个位置是被测试逼出来的，不是随便选的）：
#   最初放在 `.agentstudio/tool_outputs/`，看起来更"整洁"，但**取回路径整个走不通**。
#   原因：`.agentstudio/.gitignore` 里是
#       *
#       !.gitignore
#   于是 `agent.ignore.load_ignore()` 判定 `.agentstudio/` 下所有内容都被忽略，
#   而 `_grep()` 会 `if is_ignored(rel): continue` 跳过被忽略的文件 ——
#   模型拿到归档路径后，用 Grep 去定位**必然"无匹配"**，等于给了个死链接。
#   实测复现：`Grep(pattern='enforce_context_budget', path=归档路径)` → 「无匹配」，
#   而同样的 pattern 不带 path 时能在 agent/loop.py 里正常命中。
#
#   放在项目根下的独立目录就绕开了 `.agentstudio/` 的忽略规则：
#   归档是"运行产物"，但它同时也是**模型必须能读回的工作文件** —— 后者优先级更高。
_ARCHIVE_SUBDIR = "tool_outputs_archive"
# 归档文件名前缀，便于人肉辨认与清理脚本识别
_FILE_PREFIX = "toolout_"

# 单份归档的字符上限：超过就只存头尾（避免一份 500MB 的日志把盘写满）。
# 3MB 字符 ≈ 数十万行日志，足够覆盖绝大多数"跑测试/读大文件"的场景。
MAX_ENTRY_CHARS = 3 * 1024 * 1024
# 目录总量上限 200MB，超过清理最老的文件
MAX_TOTAL_BYTES = 200 * 1024 * 1024
# 低于这个字符数的输出不值得转存（截断本身就能放下，转存反而增加一次读盘）
MIN_ARCHIVE_CHARS = 2000

# 归档目录名里允许的字符（会话 id 可能含各种奇怪字符）
_SAFE = re.compile(r"[^A-Za-z0-9_\-]")

# 进程内去重表：content_hash -> 相对路径。避免同一份内容重复写盘。
_seen_lock = threading.Lock()
_seen = {}


def archive_root(project_dir):
    """归档根目录（绝对路径）。"""
    return os.path.join(project_dir or ".", _ARCHIVE_SUBDIR)


def _rel(project_dir, abs_path):
    try:
        r = os.path.relpath(abs_path, project_dir or ".")
        if not r.startswith(".."):
            return r.replace("\\", "/")
    except Exception:
        pass
    return str(abs_path).replace("\\", "/")


def _sanitize(s, n=48):
    return (_SAFE.sub("_", str(s or "")) or "x")[:n]


def _cleanup_if_needed(root):
    """目录总量超上限时，按修改时间删最老的文件，直到降到 80% 以下。

    刻意不抛异常：清理失败只影响磁盘占用，不该影响当前这次归档。
    """
    try:
        files = []
        total = 0
        for entry in os.scandir(root):
            if not entry.is_file():
                continue
            try:
                st = entry.stat()
            except Exception:
                continue
            files.append((st.st_mtime, st.st_size, entry.path))
            total += st.st_size
        if total <= MAX_TOTAL_BYTES:
            return
        target = int(MAX_TOTAL_BYTES * 0.8)
        for _mt, size, path in sorted(files):
            if total <= target:
                break
            try:
                os.remove(path)
                total -= size
            except Exception:
                continue
    except Exception:
        pass


def store_tool_output(project_dir, conv_id, tool_name, content, tool_id="",
                      head_chars=1500, tail_chars=800):
    """把一份超大工具输出转存成项目内文件。

    返回 `{path, rel, chars, truncated}`；失败返回 `None`
    （调用方必须能处理 None —— 归档失败时退回截断，不让任务失败）。

    参数
    ----
    content     : 原始完整输出（字符串）
    tool_name   : 工具名，进文件名与页眉，便于人肉辨认
    tool_id     : 同一次调用的稳定 id（可选，用于多次瘦身同一份内容时命中同一文件）
    head_chars  : 写进"预览尾巴"的头字符数（供调用方拼占位符，不影响落盘内容）
    tail_chars  : 同上，尾字符数

    落盘内容是**完整原文**（除极端大小保护）。返回值里的 path/rel 给模型用来读回。
    """
    if not isinstance(content, str) or not content.strip():
        return None
    try:
        root = archive_root(project_dir)
        raw = content[:MAX_ENTRY_CHARS]
        clipped = len(content) > MAX_ENTRY_CHARS

        digest = hashlib.sha1(
            ("%d:%s" % (len(content), raw[:4096])).encode("utf-8", "replace")
        ).hexdigest()[:12]

        # 进程内去重：同一会话里同一份内容只落一次盘
        cb = _sanitize(conv_id, 32)
        key = (cb, digest)
        with _seen_lock:
            hit = _seen.get(key)
        if hit and os.path.isfile(os.path.join(project_dir or ".", hit)):
            return {"path": os.path.join(project_dir or ".", hit), "rel": hit,
                    "chars": len(content), "truncated": clipped, "reused": True}

        os.makedirs(root, exist_ok=True)
        _cleanup_if_needed(root)

        ts = time.strftime("%Y%m%d-%H%M%S")
        fname = "%s%s_%s_%s_%s.txt" % (_FILE_PREFIX, ts, _sanitize(tool_name, 24),
                                       cb, digest)
        path = os.path.join(root, fname)

        header_lines = [
            "# 工具输出归档（原始完整内容）",
            "",
            "- 工具：%s" % (tool_name or "-"),
            "- 会话：%s" % (conv_id or "-"),
            "- 时间：%s" % time.strftime("%Y-%m-%d %H:%M:%S"),
            "- 原始字符数：%d" % len(content),
        ]
        if tool_id:
            header_lines.append("- 调用 id：%s" % tool_id)
        if clipped:
            header_lines.append(
                "- ⚠️ 超出单份上限 %d 字符，本文件只保留了**开头部分**" % MAX_ENTRY_CHARS)
        header_lines += [
            "",
            "> 该内容因体积过大被移出上下文，但**完整保留在这里**。",
            "> 要定位具体内容：用 Grep（pattern + path 指向本文件）",
            "> 拿到行号后，再用 Read 带 offset/limit 精读那一段。",
            "",
            "──────── 以下是原始输出 ────────",
            "",
        ]

        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8", errors="replace") as f:
            f.write("\n".join(header_lines))
            f.write(raw)
        os.replace(tmp, path)

        rel = _rel(project_dir, path)
        with _seen_lock:
            _seen[key] = rel
            # 去重表也加个上限，避免长会话无限增长（只是缓存，丢了不影响正确性）
            if len(_seen) > 500:
                for k in list(_seen.keys())[:200]:
                    _seen.pop(k, None)

        return {"path": path, "rel": rel, "chars": len(content),
                "truncated": clipped, "reused": False}
    except Exception:
        # ★ 归档失败必须静默降级（返回 None 让调用方退回截断），
        #   但**不能在这里吞掉整个任务** —— 磁盘满 / 权限不足都不该让用户的任务挂掉。
        return None


def preview(content, head_chars=1500, tail_chars=800):
    """生成"头 + 尾"预览，供占位符正文使用（中间不保留，因为全文已落盘）。"""
    if not isinstance(content, str):
        return ""
    if len(content) <= head_chars + tail_chars:
        return content
    return (content[:head_chars]
            + "\n\n……[中间 %d 字符不在上下文里，但已完整存盘，见下方路径]……\n\n"
              % (len(content) - head_chars - tail_chars)
            + content[-tail_chars:])


def build_stub(rel_path, content, head_chars=1500, tail_chars=800, note=""):
    """构造替换进上下文的占位符：明确告诉模型"完整内容在哪、怎么取回来"。

    ★ 措辞要点（别写成"已截断"）：
      说"已截断"会让模型以为内容真的没了，于是倾向于重跑工具或放弃深挖；
      说"完整内容存放在 X，用 Grep/Read 可取回"才会让它按需精读。
    """
    head_tail = preview(content, head_chars, tail_chars)
    lines = [
        "[输出已转存为文件；完整内容随时可取回]",
        "完整原文：%s" % rel_path,
    ]
    if note:
        lines.append(note)
    lines += [
        "",
        "取回方式：Grep 在该文件里定位关键词拿行号 → Read 带 offset/limit 精读那一段。",
        "（不要重跑原工具来取回内容，直接读上面的文件更省 token。）",
        "",
        "──── 预览（头 %d / 尾 %d 字符）────" % (head_chars, tail_chars),
        head_tail,
    ]
    return "\n".join(lines)
