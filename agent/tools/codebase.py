"""AgentStudio agent tools - codebase."""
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
def _truncation_warning(trunc):
    """把索引裁剪情况翻译成一句人话；没被裁剪返回空串。

    纯函数（dict -> str），单测直接喂 CodeIndex.truncation_info() 的返回值。
    存在的理由：检索"看着正常、其实是残缺的"最难被发现，模型会拿不完整的
    证据下结论——所以必须同时进 notice（用户看得见、且会落盘）和工具返回
    （模型看得见）。
    """
    if not trunc:
        return ""
    parts = []
    if trunc.get("walk_truncated"):
        parts.append("只索引了 %d/%d 个文件（上限 %d，丢弃 %d 个）" % (
            trunc.get("files_kept", 0), trunc.get("files_total", 0),
            trunc.get("max_files", 0), trunc.get("files_dropped", 0)))
    if trunc.get("chunks_truncated"):
        parts.append("切块数已达上限 %d" % trunc.get("max_chunks", 0))
    if not parts:
        return ""
    return ("⚠️ 检索结果可能不完整：" + "；".join(parts) +
            "。未覆盖的文件不会命中本次搜索；要全量请调大 agent.code_index_max_files / "
            "code_index_max_chunks，或把无关目录写进 .agentstudioignore。")


def _search_codebase(query, top_k, project_dir, emit=None, config=None):
    """SearchCodebase: hybrid BM25 + vector semantic search across the project.

    配置了可用的 embedding 后端时走 BM25 + 向量 RRF 融合（能命中同义/描述性
    查询）；否则自动退化为纯 BM25，行为与之前一致。
    """
    from .. import codeindex
    try:
        idx = codeindex.get_index(project_dir, config=config)
        # 建索引可能要几秒，先吭一声，别让用户对着空白干等
        if emit and not getattr(idx, "_built", False):
            emit({"type": "notice", "text": "⏳ 首次搜索，正在建立代码索引…"})
        # 顺序不能反：必须先搜索（内部会触发 build），裁剪台账才有意义
        results = idx.search(query, top_k=top_k)
        trunc = idx.truncation_info()
        warn = _truncation_warning(trunc)
        if emit:
            stats = idx.stats()
            vec = stats.get("vectors") or {}
            if vec.get("count"):
                extra = f"，向量 {vec['count']} 条"
            else:
                extra = "（纯关键词模式）"
            text = (f"🔍 搜索代码库：\"{query[:60]}\"（索引 {stats.get('num_docs', 0)} 片段，"
                    f"{stats.get('vocab_size', 0)} 词汇{extra}）")
            emit({"type": "notice", "text": (text + "\n" + warn) if warn else text})
        if not results:
            base = f"[SearchCodebase] 无匹配结果。查询：\"{query}\""
            return (warn + "\n" + base) if warn else base
        out = [f"[SearchCodebase] 找到 {len(results)} 个相关代码片段：\n"]
        if warn:
            out.append(warn)
            out.append("")
        for i, r in enumerate(results):
            score_bar = "█" * int(r['score'] * 10) + "░" * (10 - int(r['score'] * 10))
            out.append(f"{'─' * 60}")
            out.append(f"{i+1}. {r['path']}:{r['start_line']} (相关度: {r['score']} {score_bar})")
            if r.get('preview'):
                # Truncate preview for readability
                preview = r['preview'][:500]
                out.append(preview)
            out.append("")
        return "\n".join(out)
    except Exception as e:
        return f"[SearchCodebase] 搜索失败: {type(e).__name__}: {e}"
