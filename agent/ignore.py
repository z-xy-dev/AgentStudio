"""Project ignore rules: parse .gitignore / .claudeignore plus built-in defaults."""
import os
import fnmatch

BUILTIN = [
    ".git", "node_modules", "__pycache__", ".venv", "venv", "env",
    "dist", "build", ".next", ".nuxt", ".output", "out", "target",
    "*.pyc", "*.pyo", "*.egg-info", ".idea", ".vscode", ".DS_Store",
    "*.min.js", "*.min.css", ".cache", "coverage", ".pytest_cache",
]

DEFAULT_DIR_RULES = {".git", "node_modules", "__pycache__", ".venv", "venv",
                     "env", "vendor", "dist", "build", ".next", ".nuxt",
                     "target", "out",
                     # 工具自产目录：handoff.md / staging diff / checkpoints 等
                     # 混进倒排表会污染检索（2026-09-24 Django 实测：.agentstudio/
                     # handoff.md 排到 "complete version dict" 第 2 名）。注入类文件
                     # （compaction.md / decisions.json）走各自专有路径，不经索引。
                     ".agentstudio"}

# ══════════════════════════════════════════════════════════════════
# ★ 敏感文件必须**同时**不进检索索引（2026-09-23）
# ══════════════════════════════════════════════════════════════════
# 为什么：`fs_access.check_sensitive_path()` 守的是「工具读取」这条路径
# （Read/Write/Grep…），但**代码索引是另一条独立的读取路径** ——
# 它在 build 时把文件读进来切词、建倒排表与向量，之后模型用
# `SearchCodebase` 就能把内容捞回来。实测（2026-09-23）：
#
#     credentials.json / secrets.yaml / .env.json / .env.txt
#
# 内容里的 API Key **真的进了倒排表**（键 `indexleaktk777` 可直接命中），
# 而 `Read credentials.json` 是被拒绝的 —— 于是"下了硬闸"形同虚设：
# 闸门只关了一扇门。**能力边界必须收在"所有进上下文的路径"上，
# 而不是"当前想到的那一个工具"上。**
#
# 判据**复用 fs_access 的权威实现**（`_is_deny_key_name` 等），不另抄一份：
# 抄一份 = 两处判据迟早分叉，且新增敏感名要改两个地方（本项目已踩过
# "两处口径打架、谁小谁说了算"的坑：Read 的 12000 vs 全局 30000）。
#
# 注：这里只在**索引阶段**生效，不影响用户自己用编辑器打开这些文件。
def _sensitive_ignored(rel_path):
    """路径是否属于「不该进 AI 上下文」的敏感文件（复用 fs_access 判据）。"""
    try:
        from . import fs_access
        blocked, _ = fs_access.check_sensitive_path(rel_path)
        return bool(blocked)
    except Exception:
        # 判据本身出错时**不忽略**（= 保持旧行为），避免异常把整库文件都挡在索引外
        return False


def load_ignore(project_dir):
    """Return a matcher function(path) -> True if ignored."""
    patterns = list(BUILTIN)
    for name in (".gitignore", ".claudeignore"):
        fp = os.path.join(project_dir, name)
        if os.path.isfile(fp):
            try:
                with open(fp, "r", encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        line = line.strip()
                        if not line or line.startswith("#"):
                            continue
                        # ★ .gitignore 的行尾注释：`build  # deps` 里的 `# deps`
                        #   不是模式的一部分。旧实现整行当模式，于是 `build  # deps`
                        #   变成一个字面模式，匹配不到任何东西（静默失效）。
                        #   只在 `#` 前面有空白时才当注释（路径里的 # 是合法字符）。
                        _hash = line.find(" #")
                        if _hash > 0:
                            line = line[:_hash].rstrip()
                        if not line:
                            continue
                        patterns.append(line)
            except Exception:
                pass
    # pre-split dir-only and glob patterns
    dir_names = set(DEFAULT_DIR_RULES)
    globs = [p for p in patterns if not p.endswith("/") or True]

    def is_ignored(rel_path):
        parts = rel_path.replace("\\", "/").split("/")
        # directory-level exclusion (any segment matches a default dir name)
        for seg in parts:
            if seg in dir_names:
                return True
        norm = rel_path.replace(os.sep, "/")
        for pat in patterns:
            p = pat.rstrip("/")
            if fnmatch.fnmatch(norm, p) or fnmatch.fnmatch(os.path.basename(norm), p):
                return True
            # directory prefix match: "foo/" ignores everything under foo
            if pat.endswith("/") and (norm == pat.rstrip("/") or norm.startswith(pat.rstrip("/") + "/")):
                return True
        # ★ 最后判敏感文件（放最后 = 只增加拦截、不改动既有语义）
        if _sensitive_ignored(norm):
            return True
        return False

    return is_ignored
