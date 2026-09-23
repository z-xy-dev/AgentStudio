# -*- coding: utf-8 -*-
"""Aider 式 repo map：给大代码库注入"结构骨架"（长任务瓶颈 #3，2026-09-23）。

问题：大库里 agent 只有两种手段定位代码 —— 语义搜索（要命中的概念恰好有词）
和 agentic grep（要关键词猜得准）。两者都缺"这个项目有哪些核心模块、
每个模块暴露哪些类/函数"的**结构感**，于是大量轮次浪费在"盲搜定向"上。

方案（调研见 docs/industry-research-long-task-bottlenecks.md）：Aider 的
repo map 在 SWE-bench Lite 上拿到过当时 SOTA 的 26.3%，核心是
「符号抽取 → 引用图 PageRank → 预算适配」，纯本地、零服务端。

═══ 与 codeindex.py 的关系（刻意不另抄）═══

铁律："复用判据调权威实现，绝不另抄（两处必分叉）"。本模块**只补缺的两块**：
  · 符号抽取（def/class/fn 签名）—— 全项目此前没有
  · 预算适配输出 —— 全项目此前没有
其余全部复用权威实现：
  · 文件遍历 / ignore / 容量上限 → ``CodeIndex._walk_files``
  · 依赖图 + PageRank 重要度 → ``CodeIndex.build()`` 内已算好的
    ``_file_importance``（import 解析驱动的文件级 PageRank，含增量+磁盘缓存）

代价权衡：import 图比 Aider 的"标识符引用图"粗（A 连 B 不一定通过 import），
但它已经存在、已经带缓存。先落这个版本，符号级引用图留给实测证明需要时再做。

预算：默认输出上限 ``_DEFAULT_MAX_CHARS``（≈1k token），每轮请求都重发，
超预算是大项目的持续税，必须卡死。config ``agent.repo_map_enabled`` 可关。

失败安全：任何异常返回空串（大项目丢了骨架只是退回旧行为，绝不能影响主流程）。
"""

import os
import re
import threading
import time

_DEFAULT_MAX_CHARS = 2200
_MAX_SYMBOLS_PER_FILE = 8
_MAX_FILES_IN_MAP = 60
_SYMBOL_LINE_CAP = 100
# 单文件符号抽取的时间预算（秒）。超时停止该项目后续文件，宁可骨架不全。
_TIME_BUDGET_S = 2.0

# ──────────────────────────────────────────────
# 符号抽取（零依赖：regex 而非 tree-sitter。tree-sitter 质量更高但要装
# 原生依赖，与本机"系统 Python 直跑"的部署形态冲突；regex 对 def/class/
# function 这类顶层声明足够。接口按 tree-sitter 可替换设计。）
# ──────────────────────────────────────────────

# 每种语言一条编译好的正则。分组：1=声明名。行首缩进不限制（类方法也算），
# 但输出时靠 _MAX_SYMBOLS_PER_FILE 卡数量。
_SYMBOL_RES = {
    ".py": re.compile(r"^\s*(?:async\s+)?(def|class)\s+([A-Za-z_]\w*)"),
    ".js": re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?"
                      r"(function\*?|class)\s+([A-Za-z_$][\w$]*)"),
    ".jsx": None,   # 与 .js 同（见 _sym_regex）
    ".ts": None,
    ".tsx": None,
    ".mjs": None,
    ".go": re.compile(r"^func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)"),
    ".rs": re.compile(r"^\s*(?:pub\s+)?(?:fn|struct|enum|trait)\s+([A-Za-z_]\w*)"),
    ".java": re.compile(r"^\s*(?:public|private|protected|static|final|abstract|"
                        r"synchronized|\s)*(?:class|interface|enum)\s+([A-Za-z_]\w*)"),
}

# TS 家族在 JS 规则基础上多认 interface / type / enum 声明
_TS_EXTRA = re.compile(r"^\s*(?:export\s+)?(?:interface|enum)\s+([A-Za-z_$][\w$]*)")


def _sym_regex(ext):
    """返回该扩展名的 (主正则, 附加正则)。统一在这里做家族归并。"""
    if ext in (".ts", ".tsx", ".mjs", ".jsx"):
        return _SYMBOL_RES[".js"], _TS_EXTRA
    r = _SYMBOL_RES.get(ext)
    return (r, None) if r else (None, None)


def extract_symbols(ext, content):
    """从源码文本抽取 (声明名, 原始行) 列表，保持出现顺序、按文件内去重。

    公开符号优先（Aider 对私有名降权 0.1x 的同款考量）：文件头部的
    _私有工具函数对"这个模块暴露什么"是噪声，占着 8 个名额会把
    真正的对外接口挤出骨架。规则：公开名按出现顺序先占满名额，
    私有名只用来补空位（组内仍按出现顺序）。
    """
    main, extra = _sym_regex(ext)
    if not main:
        return []
    public, private = [], []
    seen = set()
    for line in content.split("\n"):
        m = main.match(line)
        name = None
        if m:
            # py: (kind, name)；其他: (kind, name) 或 (name)（go/rs 只有名字组）
            name = m.group(2) if m.lastindex and m.lastindex >= 2 else m.group(1)
        elif extra:
            m2 = extra.match(line)
            if m2:
                name = m2.group(1)
        if not name or name in seen:
            continue
        seen.add(name)
        text = line.strip()
        if len(text) > _SYMBOL_LINE_CAP:
            text = text[:_SYMBOL_LINE_CAP] + "…"
        (private if name.startswith("_") else public).append((name, text))
        if len(public) + len(private) >= _MAX_SYMBOLS_PER_FILE * 4:
            break  # 上限后不再扫，防超大文件拖时间
    out = public[:_MAX_SYMBOLS_PER_FILE]
    if len(out) < _MAX_SYMBOLS_PER_FILE:
        out += private[:_MAX_SYMBOLS_PER_FILE - len(out)]
    return out


# ──────────────────────────────────────────────
# mtime 符号缓存（大项目每轮请求都调，不能每次重读全部文件）
# ──────────────────────────────────────────────

_SYM_CACHE = {}
_SYM_CACHE_LOCK = threading.Lock()
_SYM_CACHE_MAX = 5000


def _cached_symbols(fp, ext):
    """带 mtime 缓存的符号抽取。读失败/解析异常一律返回空列表。"""
    try:
        st = os.stat(fp)
        with _SYM_CACHE_LOCK:
            hit = _SYM_CACHE.get(fp)
        if hit and hit[0] == (st.st_mtime, st.st_size):
            return hit[1]
        with open(fp, "r", encoding="utf-8", errors="replace") as f:
            content = f.read(512 * 1024)  # 超大文件只看前 512KB（符号都在头部）
        syms = extract_symbols(ext, content)
        with _SYM_CACHE_LOCK:
            if len(_SYM_CACHE) >= _SYM_CACHE_MAX:
                _SYM_CACHE.clear()  # 简单粗暴防膨胀；重建成本 = 一次重扫，可接受
            _SYM_CACHE[fp] = ((st.st_mtime, st.st_size), syms)
        return syms
    except Exception:
        return []


# ──────────────────────────────────────────────
# 主入口
# ──────────────────────────────────────────────

def build_repo_map(project_dir, config=None, max_chars=_DEFAULT_MAX_CHARS):
    """生成预算内的代码库骨架文本。没有可显示内容时返回空串（零影响）。

    重要度来源：codeindex 的文件级 PageRank（import 依赖图驱动）。
    index 还没建时这里会触发一次 build（与 auto-context 搜索同源、
    共享同一份磁盘缓存，不会白付第二次成本）。
    """
    try:
        if config and not (config.get("agent") or {}).get("repo_map_enabled", True):
            return ""
        setup_t0 = time.monotonic()

        from . import codeindex
        idx = codeindex.get_index(project_dir, config=config)
        try:
            if not idx._built:
                idx.build()
        except Exception:
            pass  # index 建不起来就退化为"无重要度"，骨架照常输出

        # 文件清单：索引已建时直接复用索引清单（增量维护过），零 walk 成本。
        # 全量 walk 在 2 万文件就要 ~1.8s、10 万文件 ~9s，每请求都走一遍
        # 会把 _TIME_BUDGET_S 整个吃光 → 骨架恒空（2026-09-23 规模探针实测）。
        # 只有索引不可用时才退回 walk（新项目首次请求，一次性成本）。
        if idx._built and idx._file_mtimes:
            root = idx.project_dir
            files = [(os.path.join(root, rel), rel) for rel in idx._file_mtimes]
        else:
            files = idx._walk_files()  # [(abs, rel)]，ignore/上限都在权威实现里
        if not files:
            return ""
        importance = dict(getattr(idx, "_file_importance", {}) or {})
        # 有重要度的按分值降序；没分的（新项目/解析不出 import）按文件名稳定排序垫底
        def _rank(item):
            return (importance.get(item[1], 0.0), item[1])
        ranked = sorted(files, key=_rank, reverse=True)

        # 时间预算只管符号循环：前置成本（索引加载/兜底 walk）不该挤占
        # 骨架本身的额度。实测 top60 符号抽取只要 ~12ms（2 万文件仓库）。
        t0 = time.monotonic()
        lines = []
        used = 0
        for fp, rel in ranked[:_MAX_FILES_IN_MAP]:
            if time.monotonic() - t0 > _TIME_BUDGET_S:
                break  # 时间预算到了：宁可骨架不全，不能拖慢每轮请求
            ext = os.path.splitext(fp)[1].lower()
            syms = _cached_symbols(fp, ext)
            if not syms:
                continue
            joined = " | ".join(name for name, _ in syms)
            line = "%s: %s" % (rel, joined)
            if used + len(line) + 1 > max_chars:
                break
            lines.append(line)
            used += len(line) + 1
        if not lines:
            # 静默降级必须留痕（项目铁律）：输出为空且前置成本异常高时打日志，
            # 否则"骨架没了"永远查不到原因。
            setup_cost = time.monotonic() - setup_t0
            if setup_cost > _TIME_BUDGET_S:
                print("[repomap] 骨架输出为空：前置成本 %.1fs 已超预算 %.1fs"
                      "（索引加载/兜底 walk 过重），请检查索引状态"
                      % (setup_cost, _TIME_BUDGET_S), flush=True)
            return ""
        return ("【代码库骨架（repo map，按重要度排序；改前先看这里定方向，"
                "细节用 Grep/Read）】\n" + "\n".join(lines))
    except Exception:
        return ""
