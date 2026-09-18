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
def _search_codebase(query, top_k, project_dir, emit=None, config=None):
    """SearchCodebase: hybrid BM25 + vector semantic search across the project.

    配置了可用的 embedding 后端时走 BM25 + 向量 RRF 融合（能命中同义/描述性
    查询）；否则自动退化为纯 BM25，行为与之前一致。
    """
    from .. import codeindex
    try:
        stats = codeindex.get_stats(project_dir, config=config)
        if emit:
            vec = stats.get("vectors") or {}
            if vec.get("count"):
                extra = f"，向量 {vec['count']} 条"
            else:
                extra = "（纯关键词模式）"
            emit({"type": "notice", "text": f"🔍 搜索代码库：\"{query[:60]}\"（索引 {stats.get('num_docs', 0)} 片段，{stats.get('vocab_size', 0)} 词汇{extra}）"})
        results = codeindex.search_codebase(project_dir, query, top_k=top_k, config=config)
        if not results:
            return f"[SearchCodebase] 无匹配结果。查询：\"{query}\""
        out = [f"[SearchCodebase] 找到 {len(results)} 个相关代码片段：\n"]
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
