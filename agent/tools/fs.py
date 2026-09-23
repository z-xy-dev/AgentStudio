"""AgentStudio agent tools - fs."""
import os
import re
import json
import subprocess
import glob as globlib
import time
import tempfile
import threading
import queue
import uuid
import sys
import difflib
from collections import OrderedDict

from .. import providers
from ..ignore import load_ignore
from .helpers import (
    _tool_log,
    _smart_decode,
    _strip_ansi,
    _extract_preview_url,
)
def _resolve(project_dir, path, require_allowed=True):
    """Resolve a path and check access permissions.

    - Absolute paths are used directly
    - Relative paths are joined with project_dir
    - Paths are validated against the access whitelist

    Returns the resolved absolute path, or None if access is denied.
    """
    from .. import fs_access
    resolved, error = fs_access.resolve_path(path, project_dir, require_allowed=require_allowed)
    if error:
        return None, error
    return resolved, None

def _resolve_or_error(path, project_dir, tool_name="Tool"):
    """Helper: resolve path, return (full_path, error_msg_or_None)."""
    full, err = _resolve(project_dir, path)
    if err:
        return None, f"[{tool_name}] {err}"
    return full, None

def _read(path, project_dir, offset, limit, abort_check=None, read_max_chars=30000):
    """读取文件的一段。

    ═══ 2026-09-23 改造：从"悄悄砍掉"到"给得出取回路径" ═══

    旧实现是 `if len(body) > 12000: body = body[:12000] + "\\n... (内容过长已截断)"`，
    三个问题：

      ① **静默**：模型完全不知道被砍了。它以为拿到的就是全文，于是基于
         "文件里没有这个函数"做出错误判断（真实缺陷：读一个 200KB 的文件，
         命中第 1-2000 行，砍到 12000 字符后模型看不到后面的 1500 行，
         却以为自己看完了）。
      ② **不可取回**：砍掉的部分没有任何回收路径，只能整份重读（再砍一次）。
      ③ **与调用方参数打架**：调用方按预算把单条输出上限放到 30000 字符，
         这里却硬编码 12000 —— 上限被这里偷偷压回 12000，白配。

    现在：
      · 上限改为可配（由 registry 按预算注入 read_max_chars），默认 30000；
      · 超出时把**这一段的完整内容**转存成文件，返回头尾预览 + 归档路径，
        模型可以 Grep 定位后 Read 带 offset 精读,或直接 Read 归档文件；
      · 归档失败（磁盘满等）才退回旧的纯截断，且**明确写清被砍了多少字符**。
    """
    full, err = _resolve_or_error(path, project_dir, "Read")
    if err:
        return err
    if not os.path.isfile(full):
        return f"[Read] 文件不存在: {path}"
    try:
        with open(full, "r", encoding="utf-8", errors="replace") as f:
            # 检查文件大小，大文件逐行读取以便及时响应中止
            if abort_check:
                f.seek(0, 2)
                file_size = f.tell()
                f.seek(0)
                # 大文件读取前检查中止
                if file_size > 1024 * 1024:  # >1MB
                    if abort_check():
                        return "[Read] 操作已被中止"
                    # 逐行读取以便检查中止
                    lines = []
                    for line_num, line in enumerate(f):
                        lines.append(line)
                        if line_num % 100 == 0 and abort_check():
                            return f"[Read] 操作已被中止（已读取 {line_num+1} 行）"
                else:
                    lines = f.readlines()
            else:
                lines = f.readlines()
    except Exception as e:
        return f"[Read] 无法读取: {e}"
    total = len(lines)
    offset = max(1, int(offset or 1))
    limit = int(limit or 2000)
    chunk = lines[offset - 1: offset - 1 + limit]
    body = "".join(chunk)
    shown_to = min(offset - 1 + limit, total)
    head = f"（文件 {path}，共 {total} 行，显示第 {offset}–{shown_to} 行）\n"

    # ★ 内容级密钥脱敏（2026-09-23）：路径闸只能拦"名字像密钥的文件"，而
    #   `config.json` 名字不敏感、内容里却有 20+ 个真 Key。这里按字段名+值形态
    #   打码 —— 文件照读、结构照给，只有密钥值变掩码。
    #   必须在**转存之前**做：否则脱敏后的正文进了归档文件，模型再读归档又把
    #   原文取回来，等于白脱敏。所以先脱敏 body，再走后面的超限分支。
    try:
        from .. import fs_access as _fsa
        body, _masked_n = _fsa.mask_secrets_in_text(body, str(path))
    except Exception:
        _masked_n = 0
    if _masked_n:
        head += f"（已对 {_masked_n} 处密钥字段做脱敏：值显示为前6+后4位，不信真值）\n"

    cap = int(read_max_chars or 30000)
    if len(body) <= cap:
        return head + body

    # ── 超限：转存文件，而不是悄悄砍掉 ──
    from .. import tool_archive
    res = tool_archive.store_tool_output(
        project_dir, conv_id="", tool_name="Read_%s" % os.path.basename(str(path)),
        content=body, tool_id="%s:%d-%d" % (path, offset, limit))
    _hd, _tl = int(cap * 0.6), int(cap * 0.25)
    if res:
        _t = tool_archive.preview(body, head_chars=_hd, tail_chars=_tl)
        # ★ 占位符格式要求（2026-09-23 踩坑）：路径必须单独占一行、行首**没有别的空格或
        #   前缀、并且"完整内容："这个标记在全文里只能出现一次**。
        #   第一版把说明写成「**未截断**：完整内容已存为文件，需要时…」——其中也含
        #   "完整内容" 四个字，而下游（模型 / 脚本）是按 `startswith("完整内容：")`
        #   取路径的，于是先命中了那一行，取到的是「已存为文件，需要时…」这种垃圾尾巴，
        #   实测直接把 Grep 打成了"无匹配"。宁可啰嗦，也要保证**路径行唯一可解析**。
        return (head
                + f"⚠️ 这一段有 {len(body)} 字符，超过单条上限 {cap}。**没有截断任何内容**：\n"
                + f"完整内容：{res['rel']}\n"
                + "取回方式：Grep 在该文件里定位关键词拿行号 → Read 带 offset/limit 精读。\n"
                + "（想继续看这个源文件的后续行，直接加大 offset 重读本文件更直接。）\n"
                + "\n──── 预览（头 %d / 尾 %d 字符）────\n" % (_hd, _tl)
                + _t)

    # 归档失败 → 退回截断，但必须**说清被砍了多少**
    _cut = len(body) - cap
    return (head + body[:cap]
            + f"\n\n…[⚠️ 本段还有 {_cut} 字符被截断（归档失败，无法取回）。"
              f"请用 offset/limit 缩小范围重读。]…")

EDIT_FUZZY_THRESHOLD = 0.70  # 模糊匹配接受阈值

def _norm_for_edit(s):
    """归一化文本以便容错匹配。

    返回 (norm_text, offsets)，offsets[i] = norm_text[i] 对应的原始下标（末尾带哨兵）。
    处理：CRLF/CR → LF、制表符 → 空格、删除行尾空白。
    """
    out, offsets = [], []
    i, n = 0, len(s)
    at_line_start = True  # 行首缩进统一成一个空格（tab 与任意数量空格等价）
    while i < n:
        ch = s[i]
        if ch == "\r":
            out.append("\n")
            offsets.append(i)
            i += 2 if (i + 1 < n and s[i + 1] == "\n") else 1
            at_line_start = True
            continue
        if ch == "\n":
            out.append("\n")
            offsets.append(i)
            i += 1
            at_line_start = True
            continue
        if ch in " \t":
            j = i
            while j < n and s[j] in " \t":
                j += 1
            if j >= n or s[j] in "\r\n":
                i = j  # 行尾空白，丢弃
                continue
            if at_line_start:
                out.append(" ")
                offsets.append(i)
                i = j  # 整段缩进只记一个空格
            else:
                out.append(" ")
                offsets.append(i)
                i += 1
            continue
        out.append(ch)
        offsets.append(i)
        i += 1
        at_line_start = False
    offsets.append(n)
    return "".join(out), offsets

def _line_no(text, idx):
    """下标 → 行号（1 起）。"""
    return text.count("\n", 0, idx) + 1

def _fuzzy_candidates(content_lines, old_lines, limit=300):
    """挑出值得比较的窗口起点：先用首行/最长行快速筛选，避免 O(n×m) 全扫。"""
    n = len(old_lines)
    first = old_lines[0].strip()
    cands = []
    if first:
        cands = [i for i, ln in enumerate(content_lines) if ln.strip() == first]
    if not cands:
        key = max(old_lines, key=lambda x: len(x.strip())).strip()
        if key:
            cands = [i for i, ln in enumerate(content_lines) if key in ln]
    if not cands:
        cands = list(range(max(0, len(content_lines) - n + 1)))
    return cands[:limit]

def _locate_old_string(content, old):
    """在 content 中定位 old，带三级容错。

    返回 dict：
      status : 'ok' | 'multiple' | 'notfound'
      mode   : 'exact' | 'normalized' | 'fuzzy'   (仅 ok)
      start / end / matched                        (仅 ok)
      count / occurrences [(行号, 片段)]           (仅 multiple)
      best {'start_line','end_line','similarity','snippet'}  (仅 notfound)
    """
    # 1) 精确匹配
    idx = content.find(old)
    if idx >= 0:
        if content.find(old, idx + 1) < 0:
            return {"status": "ok", "mode": "exact", "start": idx,
                    "end": idx + len(old), "matched": old}
        occ, pos = [], idx
        while pos >= 0 and len(occ) < 5:
            occ.append((_line_no(content, pos), content[pos:pos + len(old)].split("\n")[0][:80]))
            pos = content.find(old, pos + 1)
        return {"status": "multiple", "count": content.count(old), "occurrences": occ}

    # 2) 归一化匹配（行尾空白 / 制表符 / CRLF）
    norm_content, offsets = _norm_for_edit(content)
    norm_old = _norm_for_edit(old)[0]
    if norm_old:
        nidx = norm_content.find(norm_old)
        if nidx >= 0:
            if norm_content.find(norm_old, nidx + 1) < 0:
                start, end = offsets[nidx], offsets[nidx + len(norm_old)]
                return {"status": "ok", "mode": "normalized", "start": start,
                        "end": end, "matched": content[start:end]}
            return {"status": "multiple", "count": norm_content.count(norm_old),
                    "occurrences": [(_line_no(content, offsets[nidx]),
                                     content[offsets[nidx]:offsets[nidx] + 80].split("\n")[0])]}

    # 3) 行级模糊匹配
    content_lines = content.split("\n")
    old_lines = old.replace("\r\n", "\n").split("\n")
    while old_lines and not old_lines[0].strip():
        old_lines.pop(0)
    while old_lines and not old_lines[-1].strip():
        old_lines.pop()
    if not old_lines:
        return {"status": "notfound", "best": None}

    n = len(old_lines)
    target = "\n".join(old_lines)
    scored = []
    for i in _fuzzy_candidates(content_lines, old_lines):
        window = "\n".join(content_lines[i:i + n])
        if not window.strip():
            continue
        scored.append((difflib.SequenceMatcher(None, window, target).ratio(), i))
    if not scored:
        return {"status": "notfound", "best": None}

    scored.sort(reverse=True)
    best_ratio, best_i = scored[0]
    snippet = "\n".join(content_lines[best_i:best_i + n])
    if best_ratio < EDIT_FUZZY_THRESHOLD:
        return {"status": "notfound", "best": {
            "start_line": best_i + 1, "end_line": best_i + n,
            "similarity": best_ratio, "snippet": snippet}}

    runner_ratio, runner_i = scored[1] if len(scored) > 1 else (0.0, -1)
    if runner_ratio >= EDIT_FUZZY_THRESHOLD and best_ratio - runner_ratio < 0.03:
        # 两处都高度相似 → 有歧义，宁可让模型补上下文也不要替它乱选
        return {"status": "multiple", "count": 2, "occurrences": [
            (best_i + 1, content_lines[best_i][:80]),
            (runner_i + 1, content_lines[runner_i][:80])]}

    start = len("\n".join(content_lines[:best_i])) + (1 if best_i > 0 else 0)
    return {"status": "ok", "mode": "fuzzy", "start": start,
            "end": start + len(snippet), "matched": snippet,
            "similarity": best_ratio}

def _edit_multiple_message(path, old, loc):
    """old_string 不唯一时的提示：给出位置，让模型补上下文。"""
    occ = loc.get("occurrences") or []
    pos = "、".join(f"第 {ln} 行" for ln, _ in occ[:5])
    extra = "（仅列出前 5 处）" if len(occ) >= 5 else ""
    return (f"[Edit] old_string 在 {path} 中出现 {loc.get('count', '多')} 次，无法确定改哪一处：{pos}{extra}\n"
            f"  请在 old_string 前后多带几行上下文让它唯一，或改用 MultiEdit 一次性改多处。")

def _edit_notfound_message(path, content, old, best):
    """未命中时的自纠提示：指出最接近的位置和差异，而不是干巴巴一句"未找到"。"""
    head = (f"[Edit] 未在 {path} 中找到 old_string。已尝试容错匹配"
            f"（忽略行尾空白/制表符/换行符差异、模糊匹配）仍未命中。\n")
    if not best:
        return head + "  该文件可能不含你描述的内容，请先用 Read 查看真实内容再改。"

    sim = f"{best['similarity'] * 100:.0f}%"
    snippet = best["snippet"]
    if len(snippet) > 800:
        snippet = snippet[:800] + "\n  ...(已截断)"
    quoted = "\n".join("  | " + l for l in snippet.split("\n")[:20])
    old_first = old.replace("\r\n", "\n").split("\n")[0]
    return (head
            + f"  最接近的位置：第 {best['start_line']}–{best['end_line']} 行（相似度 {sim}）\n"
            + "  文件里该处实际是：\n"
            + quoted + "\n"
            + f"  你给出的原文首行是：{old_first[:80]}\n"
            + f"  请重新 Read {path} 的第 {max(1, best['start_line'] - 3)}–{best['end_line'] + 3} 行，"
              "然后完全照抄文件里的原文（含缩进与空行）作为 old_string 再改一次；"
              "不要凭记忆复述原文。")

def _edit(path, project_dir, old, new, abort_check=None):
    full, err = _resolve_or_error(path, project_dir, "Edit")
    if err:
        return err
    if not os.path.isfile(full):
        return f"[Edit] 文件不存在: {path}"
    if old == new:
        return "[Edit] old_string 与 new_string 相同，未改动"
    
    # 检查中止信号
    if abort_check and abort_check():
        return "[Edit] 操作已被中止"
    
    try:
        with open(full, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
    except Exception as e:
        return f"[Edit] 读取失败: {e}"
    
    # 再次检查中止信号
    if abort_check and abort_check():
        return "[Edit] 操作已被中止"
    
    loc = _locate_old_string(content, old)
    if loc["status"] == "multiple":
        return _edit_multiple_message(path, old, loc)
    if loc["status"] == "notfound":
        return _edit_notfound_message(path, content, old, loc.get("best"))

    start, end = loc["start"], loc["end"]
    matched = loc["matched"]
    mode = loc["mode"]

    # 计算起始行号和行数变化
    old_lines = matched.count("\n") + 1
    new_lines = new.count("\n") + 1
    start_line = _line_no(content, start)
    end_line_old = start_line + old_lines - 1
    end_line_new = start_line + new_lines - 1
    line_diff = new_lines - old_lines
    diff_str = f"+{line_diff}" if line_diff > 0 else str(line_diff)
    # 写入前检查中止信号
    if abort_check and abort_check():
        return "[Edit] 操作已被中止"
    
    content = content[:start] + new + content[end:]
    with open(full, "w", encoding="utf-8") as f:
        f.write(content)

    note = ""
    if mode == "normalized":
        note = "\n  ⚠️ 容错匹配：原文与文件存在行尾空白/制表符/换行符差异，已按文件实际内容定位"
    elif mode == "fuzzy":
        note = (f"\n  ⚠️ 容错匹配：原文与文件不完全一致（相似度 "
                f"{loc.get('similarity', 0) * 100:.0f}%），已按最接近位置替换，请确认结果符合预期")

    return (f"[Edit] 已在 {path} 完成替换{note}\n"
            f"  位置：第 {start_line} 行\n"
            f"  原内容：{old_lines} 行（第 {start_line}–{end_line_old} 行）\n"
            f"  新内容：{new_lines} 行（第 {start_line}–{end_line_new} 行）\n"
            f"  行数变化：{diff_str} 行\n"
            f"  影响 {old_lines}→{new_lines} 行")

def _write(path, project_dir, content, abort_check=None):
    full, err = _resolve_or_error(path, project_dir, "Write")
    if err:
        return err
    
    # 检查中止信号
    if abort_check and abort_check():
        return "[Write] 操作已被中止"
    try:
        os.makedirs(os.path.dirname(full), exist_ok=True)
        is_new = not os.path.isfile(full)

        old_lines = old_chars = 0
        enc = "utf-8"
        if not is_new:
            with open(full, "rb") as f:
                raw = f.read()
            old_chars = len(raw)
            old_lines = raw.count(b"\n") + (1 if raw else 0)
            # 原文件不是 UTF-8（多为 GBK）时按其原编码写回，避免整文件变乱码
            try:
                raw.decode("utf-8")
            except UnicodeDecodeError:
                enc = "gbk"
            # 整文件清空不可逆：宁可拒绝，也不要让一次误调用抹掉内容
            if old_chars > 0 and not (content or "").strip():
                return (f"[Write] 拒绝执行：{path} 已存在且非空（{old_lines} 行），"
                        f"而新内容为空。整文件清空无法从 diff 里找回，"
                        f"请提供真实内容；若确实要删除请改用 DeleteFile。")

        with open(full, "w", encoding=enc) as f:
            f.write(content)
        lines = content.count("\n") + 1 if content else 0
        action = "创建" if is_new else "覆盖写入"
        msg = f"[Write] 已{action}文件: {path} ({lines} 行, {len(content)} 字符)"
        if not is_new:
            msg += f"\n  原文件: {old_lines} 行, {old_chars} 字符"
            # 模型用 Write 重写大文件时很容易只吐出一部分，这里显式告警
            if old_lines >= 30 and lines < old_lines * 0.4:
                msg += (f"\n  ⚠️ 内容大幅减少（{old_lines} → {lines} 行），"
                        f"请确认没有漏写；如有问题可用快照回滚。")
            if enc != "utf-8":
                msg += f"\n  ⚠️ 原文件非 UTF-8，已按 {enc} 编码写回，避免整文件乱码。"
        return msg
    except Exception as e:
        return f"[Write] 写入失败: {e}"

def _glob(pattern, subpath, project_dir):
    base = project_dir
    if subpath:
        base, err = _resolve_or_error(subpath, project_dir, "Glob")
        if err:
            return err
    # Check that pattern doesn't escape via .. etc.
    # Resolve the first match and verify it's allowed (we filter results)
    matches = []
    for m in globlib.glob(os.path.join(base, pattern), recursive=True):
        # Check each match against whitelist
        from .. import fs_access
        allowed, _ = fs_access.is_path_allowed(m, project_dir)
        if not allowed:
            continue
        # ★ 敏感文件也不进结果（2026-09-23）：Glob 只泄露**文件名**、不泄露内容，
        #   危害低于 Read/Grep，但它会告诉模型"这个项目里有哪些密钥文件"
        #   —— 足以引导它去猜 .env 的真实值，或去读备份形态。
        #   实测修复前 `credentials.json` / `server.pem` 会出现在 Glob 结果里，
        #   而 `credentials.json` 的**内容**当时还被索引收进去了（见 ignore.py）。
        #   收口在同一判据上，避免"只堵了 Read 这一扇门"。
        _blocked, _ = fs_access.check_sensitive_path(m)
        if _blocked:
            continue
        if os.path.isfile(m):
            try:
                rel = os.path.relpath(m, project_dir)
            except ValueError:
                rel = m  # On different drive, show full path
            matches.append(rel)
        if len(matches) >= 200:
            break
    if not matches:
        return f"（Glob '{pattern}' 无匹配）"
    return "\n".join(matches[:200])

def _rel_of(path, project_dir):
    """把绝对路径转成相对项目根的显示形式（跨盘符时退回绝对路径）。"""
    try:
        rel = os.path.relpath(path, project_dir)
        if not rel.startswith(".."):
            return rel
    except ValueError:
        pass
    return path


def _is_retrievable_rel(rel):
    """判断某个相对路径是否属于"**必须能被检索**的运行产物"。

    ★ 为什么需要这个判据（2026-09-23 实测，两次踩同一个坑）：
      项目 `.gitignore` 会把运行产物目录整体忽略，而 `_grep` 里
      `if is_ignored(rel): continue` 会跳过被忽略的文件。问题是**有些产物
      是模型的工作文件** —— 我们主动把路径给了模型、让它去检索：
        · `tool_outputs_archive/` —— 超大工具输出的转存（上下文压缩时写出）
        · `data/compaction_archive/` —— 压缩前的完整对话原文归档
      实测两次都是"给了路径但 Grep 永远无匹配"：
        · 第一次：`.agentstudio/.gitignore` 是 `*`+`!.gitignore` → 整个目录被吞
        · 第二次：项目根 `.gitignore` 里有 `data/` → 压缩归档被吞
      注意 `Read` 不套 ignore 规则，所以症状很隐蔽：**能读、不能搜**。
      模型拿不到行号就只能整份读（大文件等于没省），取回通道形同虚设。

      边界：这里只放行**明确属于这两类归档**的路径，不是无差别放行整个
      `data/`（那里还有会话、trace、索引等真正的产物，搜索时仍应跳过）。
    """
    if not rel:
        return False
    r = str(rel).replace("\\", "/").lstrip("./")
    return (r.startswith("tool_outputs_archive/")
            or "/tool_outputs_archive/" in r
            or r.startswith("data/compaction_archive/")
            or "/data/compaction_archive/" in r)


def _grep(pattern, glob_filter, subpath, project_dir):
    try:
        rx = re.compile(pattern, re.IGNORECASE)
    except Exception as e:
        return f"[Grep] 正则错误: {e}"
    base = project_dir
    if subpath:
        base, err = _resolve_or_error(subpath, project_dir, "Grep")
        if err:
            return err
        # ★ 路径不存在必须**直说**（2026-09-23）：以前 os.walk 空跑 → 落到
        #   「Grep 'x' 无匹配」，用户/AI 会以为"搜过了但真没有"，
        #   而真相是"你给的路径根本不存在"——两者排查方向完全不同。
        if not os.path.exists(base):
            return f"[Grep] 路径不存在: {subpath}"
    is_ignored = load_ignore(project_dir)
    from .. import fs_access
    results = []
    # ★ subpath 指向单个文件时必须单独处理（2026-09-23 修，实测真缺陷）：
    #   `os.walk(文件路径)` 什么都不产出（它只遍历**目录**），于是
    #   `Grep(pattern, path="某个文件.txt")` 永远返回「无匹配」——
    #   明明文件里就有这个字符串。实测：全项目搜 'L01500' 能命中
    #   `tool_outputs_archive\a.txt:2`，但同一 pattern 加上 path 指向该文件就"无匹配"。
    #   这条路径正好是"工具输出转存"给模型的取回说明（用 Grep 定位归档文件里的行号），
    #   卡在这里等于转存了个拿不回来的文件 —— 所以必须修。
    if os.path.isfile(base):
        _rel_f = _rel_of(base, project_dir)
        # 这里**不套 ignore 规则**：调用方已用明确路径点名了这个文件
        # （ignore 的本意是"别在搜索里带上产物文件"，不是"禁止点名读取"）。
        try:
            with open(base, "r", encoding="utf-8", errors="ignore") as f:
                for i, line in enumerate(f, 1):
                    if rx.search(line):
                        # ★ 内容级密钥脱敏（2026-09-23）：命中行里如果有
                        #   `"api_key": "sk-真值"` 这种，返回前打码。
                        #   点名单文件的路径闸只管"名字像密钥的文件"，
                        #   `config.json` 这类名字不敏感的配置文件要靠这一层。
                        line, _ = fs_access.mask_secrets_in_text(line, base)
                        results.append("%s:%d: %s" % (_rel_f, i, line.rstrip()))
                        if len(results) >= 100:
                            break
        except Exception as e:
            return f"[Grep] 读取失败: {e}"
        if not results:
            return f"（Grep '{pattern}' 在 {_rel_f} 中无匹配）"
        return "\n".join(results[:100])
    for root, dirs, files in os.walk(base):
        # Filter directories by whitelist
        allowed_dirs = []
        for d in dirs:
            dp = os.path.join(root, d)
            allowed, _ = fs_access.is_path_allowed(dp, project_dir)
            if allowed:
                allowed_dirs.append(d)
        dirs[:] = allowed_dirs
        for fn in files:
            fp = os.path.join(root, fn)
            # Check file is in allowed path
            allowed, _ = fs_access.is_path_allowed(fp, project_dir)
            if not allowed:
                continue
            # ★ 敏感文件闸（2026-09-23 修，实测真缺陷）：
            #   旧实现只查了 is_path_allowed，**从没调 check_sensitive_path** ——
            #   于是点名读单个文件那条路有闸、目录遍历这条没有。
            #   实测：`.env` 点名叫会被拦，但 `Grep(pattern, path='含 .env 的目录')`
            #   直接把 `.env` 里的密钥带回上下文；全项目 Grep 同理。
            #   两条路必须收口在同一个判据上，否则等于只堵了半扇门。
            _blk, _ = fs_access.check_sensitive_path(fp)
            if _blk:
                continue
            try:
                rel = os.path.relpath(fp, project_dir)
            except ValueError:
                rel = fp
            if is_ignored(rel) and not _is_retrievable_rel(rel):
                continue
            if glob_filter and not fn.lower().endswith(glob_filter.lower().lstrip("*")):
                continue
            try:
                with open(fp, "r", encoding="utf-8", errors="ignore") as f:
                    for i, line in enumerate(f, 1):
                        if rx.search(line):
                            # ★ 内容级脱敏（2026-09-23）：与点名分支同一判据，
                            #   否则"换个 path 走遍历"就能把密钥读回来。
                            line, _ = fs_access.mask_secrets_in_text(line, fp)
                            results.append(f"{rel}:{i}: {line.rstrip()}")
                            if len(results) >= 100:
                                break
            except Exception:
                continue
            if len(results) >= 100:
                break
        if len(results) >= 100:
            break
    if not results:
        return f"（Grep '{pattern}' 无匹配）"
    return "\n".join(results[:100])

def _multi_edit(path, project_dir, edits, atomic=True, abort_check=None):
    """MultiEdit: apply multiple edits to the same file in one call.

    atomic=True（默认）：先把所有替换在一个副本上试算，只有全部命中才落盘。
    否则模型常常一次发 5 处改，其中 2 处没匹配上，结果文件被改成"改了一半"的
    不一致状态，人类还不一定看得出来。部分成功必须显式要求（atomic=false）。
    """
    # 检查中止信号
    if abort_check and abort_check():
        return "[MultiEdit] 操作已被中止"
    
    full, err = _resolve_or_error(path, project_dir, "MultiEdit")
    if err:
        return err
    if not os.path.isfile(full):
        return f"[MultiEdit] 文件不存在: {path}"
    
    # 再次检查中止信号
    if abort_check and abort_check():
        return "[MultiEdit] 操作已被中止"
    
    try:
        with open(full, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
    except Exception as e:
        return f"[MultiEdit] 读取失败: {e}"
    if not isinstance(edits, list) or not edits:
        return "[MultiEdit] 错误：edits 不能为空"

    results = []
    success_count = 0
    failure_count = 0
    work = content  # 在副本上试算，成功才写回
    for i, edit in enumerate(edits):
        # 检查中止信号（每处理几个编辑检查一次）
        if abort_check and (i % 5 == 0) and abort_check():
            return f"[MultiEdit] 操作已被中止（已处理 {i} 个编辑）"
        if not isinstance(edit, dict):
            results.append(f"  编辑{i+1}: ❌ 格式错误（应为含 old_string / new_string 的对象）")
            failure_count += 1
            continue
        old = edit.get("old_string", "")
        new = edit.get("new_string", "")
        if old == new:
            results.append(f"  编辑{i+1}: ⏭️ 跳过（新旧相同）")
            continue
        loc = _locate_old_string(work, old)
        if loc["status"] == "multiple":
            results.append(f"  编辑{i+1}: ❌ 原文不唯一（{loc.get('count', '多')} 处匹配），请多带几行上下文")
            failure_count += 1
            continue
        if loc["status"] == "notfound":
            best = loc.get("best")
            where = (f"，最接近第 {best['start_line']} 行"
                     f"（相似度 {best['similarity'] * 100:.0f}%）") if best else ""
            results.append(f"  编辑{i+1}: ❌ 未找到原文{where}")
            failure_count += 1
            continue
        start, end = loc["start"], loc["end"]
        start_line = _line_no(work, start)
        work = work[:start] + new + work[end:]
        success_count += 1
        tag = "✅" if loc["mode"] == "exact" else "✅（容错）"
        results.append(f"  编辑{i+1}: {tag} 已替换（第 {start_line} 行起）")

    head = f"[MultiEdit] 在 {path} 完成 {success_count}/{len(edits)} 处编辑："
    if atomic and failure_count:
        return (head + "\n" + "\n".join(results)
                + f"\n  ⛔ atomic 模式：有 {failure_count} 处未命中，文件未做任何改动。"
                  f"请修正上面的失败项后重试；若这些改动互不相关、确实可以只应用一部分，"
                  f"可再次调用并传 atomic=false。")
    if atomic:
        head = f"[MultiEdit] 在 {path} 完成 {success_count}/{len(edits)} 处编辑（atomic，全部成功）："

    # 写入前检查中止信号
    if abort_check and abort_check():
        return "[MultiEdit] 操作已被中止（编辑已计算但未写入文件）"
    
    with open(full, "w", encoding="utf-8") as f:
        f.write(work)
    return head + "\n" + "\n".join(results)

def _delete_file(paths, project_dir, recursive=True, abort_check=None):
    """DeleteFile: delete files or directories (batch).

    Each path is validated against the access whitelist before deletion.
    Returns a summary of results.
    """
    # 检查中止信号
    if abort_check and abort_check():
        return "[DeleteFile] 操作已被中止"
    
    if not paths:
        return "[DeleteFile] 错误：paths 不能为空"

    results = []
    success_count = 0
    fail_count = 0

    for i, path in enumerate(paths):
        # 检查中止信号
        if abort_check and (i % 5 == 0) and abort_check():
            return f"[DeleteFile] 操作已被中止（已处理 {i} 个路径）"
        full, err = _resolve_or_error(path, project_dir, "DeleteFile")
        if err:
            results.append(f"❌ {path}: 访问被拒绝")
            fail_count += 1
            continue

        if not os.path.exists(full):
            results.append(f"⚠️  {path}: 路径不存在")
            fail_count += 1
            continue

        try:
            if os.path.isfile(full) or os.path.islink(full):
                os.remove(full)
                results.append(f"✅ {path}: 已删除文件")
                success_count += 1
            elif os.path.isdir(full):
                if recursive:
                    shutil.rmtree(full)
                    results.append(f"✅ {path}: 已删除目录（递归）")
                    success_count += 1
                else:
                    # Non-recursive: only delete if empty
                    try:
                        os.rmdir(full)
                        results.append(f"✅ {path}: 已删除空目录")
                        success_count += 1
                    except OSError:
                        results.append(f"❌ {path}: 目录非空，需 recursive=true")
                        fail_count += 1
            else:
                results.append(f"❌ {path}: 未知文件类型")
                fail_count += 1
        except Exception as e:
            results.append(f"❌ {path}: 删除失败 - {type(e).__name__}: {e}")
            fail_count += 1

    header = f"[DeleteFile] 完成：成功 {success_count}，失败 {fail_count}"
    return header + "\n" + "\n".join(results)
