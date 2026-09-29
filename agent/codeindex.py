"""
Local code semantic search engine with BM25 ranking.

Key improvements over basic TF-IDF:
  - Smart tokenization: splits camelCase, snake_case, PascalCase, kebab-case
  - Lightweight stemming (suffix stripping) for morphological matching
  - Multi-field weighting: function/class names > variables > comments > strings
  - BM25 ranking with saturation + document-length normalization
  - Fuzzy matching via Levenshtein distance for typo tolerance
  - Query expansion via stem + prefix matching
  - Better chunk boundaries across multiple languages
  - Persistent index storage with incremental update support
"""
import os
import re
import math
import time
import json
import pickle
import threading
from collections import defaultdict
import heapq
from .ignore import load_ignore

# ── 搜索热点局部化（2026-09-24，100k 规模探针实测驱动）──
# importance boost 只在 bm25 头部做：池外文档 final ≤ 0.15（importance 上限），
# 挤不进真实命中头部。候选数 ≤ 池时全量 boost，行为与旧实现完全一致。
_BOOST_POOL = 1000
# 查询扩展缓存条数上限（词表一变即清空，见 _vocab_version）
_EXPANSION_CACHE_MAX = 128
# 语义向量库目标容量（agent.embedding_max_chunks 可覆盖）。
# 语义检索的价值在"按概念找代码"，预算内按文件重要度（PageRank）优先覆盖，
# 每次 build 向全覆盖收敛；按 embedding-3 计费 ~0.5 元/百万 token，
# 5000 chunks ≈ 2M token ≈ 1 元一次性成本（中小项目足够覆盖核心文件）。
# 大项目可通过 AGENTSTUDIO_EMB_MAX_CHUNKS 环境变量或 agent.embedding_max_chunks 调大。
_EMB_BUDGET_DEFAULT = int(os.environ.get("AGENTSTUDIO_EMB_MAX_CHUNKS", "5000"))
# 语义查询向量缓存条数（相同查询不重复打 API）
# 256 条 ≈ 256KB 内存（假设 1024 维 float32），几乎零成本但命中率翻倍。
_SEM_QUERY_CACHE_MAX = 256

# 语义检索的最小有效块长度（去空白后的字符数）。短于此的 chunk 不参与向量检索：
# 13 字节的 fixture（如内容只有 "django/django"）的嵌入向量会漂向嵌入空间中心
# （hubness 现象），跟任何查询的余弦都偏高——2026-09-24 Django 实测能以 0.55
# 压过真代码块的 0.44，把垃圾文件顶到 top1。建向量与查询两处共用同一判据。
_SEM_MIN_CHARS = 32

# ──────────────────────────────────────────────
# Configuration
# ──────────────────────────────────────────────

INDEXABLE_EXT = {
    '.py', '.js', '.ts', '.tsx', '.jsx', '.java', '.kt', '.go', '.rs',
    '.c', '.cpp', '.h', '.hpp', '.cs', '.rb', '.php', '.swift', '.m',
    '.vue', '.svelte', '.html', '.css', '.scss', '.less',
    '.json', '.yaml', '.yml', '.toml', '.ini', '.cfg',
    '.md', '.txt', '.rst',
    '.sql', '.sh', '.bat', '.ps1',
}

# Natural-language stopwords only (NOT code keywords — `self`, `return`, `class`
# carry semantic meaning in code and should be retained)
STOPWORDS = frozenset({
    'the', 'a', 'an', 'and', 'or', 'but', 'not', 'is', 'are', 'was',
    'were', 'be', 'been', 'being', 'have', 'has', 'had', 'do', 'does',
    'did', 'will', 'would', 'could', 'should', 'may', 'might', 'must',
    'can', 'this', 'that', 'these', 'those', 'i', 'you', 'he', 'she',
    'it', 'we', 'they', 'what', 'which', 'who', 'when', 'where', 'why',
    'how', 'all', 'each', 'every', 'some', 'any', 'no', 'nor', 'only',
    'own', 'same', 'so', 'than', 'too', 'very', 'just', 'also',
})

# BM25 parameters
BM25_K1 = 1.5
BM25_B = 0.75

# Multi-field weight multipliers
FIELD_WEIGHTS = {
    'func_name':   3.0,   # function / method definitions
    'class_name':  3.0,   # class / struct / interface definitions
    'var_name':    2.0,   # variable / parameter names
    'comment':     1.5,   # comments, docstrings, JSDoc
    'string_lit':  0.5,   # string literals
    'code':        1.0,   # everything else
}

# ──────────────────────────────────────────────
# Smart tokenization
# ──────────────────────────────────────────────

# Pattern to split identifiers: camelCase, PascalCase, snake_case, kebab-case, SCREAMING_CASE
_SPLIT_PATTERN = re.compile(r'[a-z]+(?=[A-Z])|[A-Z][a-z]+|[A-Z]+(?=[A-Z][a-z]|\b)|[a-zA-Z0-9]+')

# Patterns to identify code structure elements
_FUNC_PATTERNS = [
    re.compile(r'^\s*(?:def|func|fun|fn|function|sub|method)\s+(\w+)', re.MULTILINE),
    re.compile(r'^\s*(?:public|private|protected|static|final|abstract|override|virtual)?\s*(?:void|int|str|string|bool|boolean|float|double|auto|var|let|const)?\s+(\w+)\s*\([^)]*\)\s*(?:\{|=>|{)', re.MULTILINE),
]
_CLASS_PATTERNS = [
    re.compile(r'^\s*(?:class|struct|interface|enum|trait|module|impl)\s+(\w+)', re.MULTILINE),
]
_VAR_PATTERNS = [
    re.compile(r'(?:const|let|var|final|static)\s+(\w+)'),
    re.compile(r'^\s*(\w+)\s*[:=]', re.MULTILINE),
]

# String literal pattern (single/double/backtick quoted)
_STRING_PATTERN = re.compile(r'(["\'])(?:(?!\1).)*?\1|`[^`]*`', re.DOTALL)
# Comment patterns for various languages
_COMMENT_PATTERNS = [
    re.compile(r'#.*$', re.MULTILINE),                       # Python/Ruby/Shell
    re.compile(r'//.*$', re.MULTILINE),                      # JS/TS/Java/C/etc.
    re.compile(r'/\*.*?\*/', re.DOTALL),                     # Block comments
    re.compile(r'""".*?"""', re.DOTALL),                      # Python docstrings
    re.compile(r"'''.*?'''", re.DOTALL),                     # Python docstrings
]


def _split_identifier(name):
    """Split a compound identifier into sub-tokens.
    e.g. 'SearchCodebase' -> ['search', 'code', 'base']
         'search_codebase' -> ['search', 'code', 'base']
         'HTTPRequestHandler' -> ['http', 'request', 'handler']
         'user-id' -> ['user', 'id']
    """
    # Replace non-alphanumeric with space, then split camelCase
    cleaned = re.sub(r'[^a-zA-Z0-9]', ' ', name)
    # Split camelCase boundaries
    parts = _SPLIT_PATTERN.findall(cleaned)
    return [p.lower() for p in parts if len(p) >= 2]


def _stem(word):
    """Lightweight suffix stripping for English morphological matching.
    Not a full Porter stemmer — just enough to match search/searching/searched.
    """
    if len(word) <= 3:
        return word
    # Order matters: try longer suffixes first
    suffixes = [
        'ements', 'ement', 'ing', 'tion', 'tions', 'sion', 'sions',
        'ness', 'ment', 'tion', 'able', 'ible', 'alism', 'ality',
        'ively', 'ivity', 'ously', 'fulness', 'fulness',
        'ies', 'ied', 'ier', 'iest', 'ers', 'est', 'ed', 'er',
        'est', 'ly', 's', 'es', 'en', 'ing',
    ]
    # Remove duplicates while preserving order
    seen = set()
    unique_suffixes = []
    for s in suffixes:
        if s not in seen:
            seen.add(s)
            unique_suffixes.append(s)

    for suffix in unique_suffixes:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[:-len(suffix)]
    return word


def _tokenize_with_fields(text):
    """Tokenize text, returning a list of (token, field_type) tuples.

    Multi-field extraction:
    - Identifies function names, class names, variable names, comments, string
      literals, and regular code, assigning weight multipliers.
    """
    tokens_with_fields = []

    # Extract and mask string literals (mark them, remove from code text)
    string_spans = []
    def _mask_strings(m):
        string_spans.append((m.start(), m.end(), m.group()))
        return '\x00' * (m.end() - m.start())
    masked_text = _STRING_PATTERN.sub(_mask_strings, text)

    # Extract and mask comments
    comment_spans = []
    for pat in _COMMENT_PATTERNS:
        for m in pat.finditer(masked_text):
            if m.group().strip():
                comment_spans.append((m.start(), m.end(), m.group()))
                masked_text = masked_text[:m.start()] + '\x01' * (m.end() - m.start()) + masked_text[m.end():]

    # Extract function names
    func_names = set()
    for pat in _FUNC_PATTERNS:
        for m in pat.finditer(text):
            name = m.group(1)
            if name and name.lower() not in STOPWORDS:
                func_names.add(name)
                for sub in _split_identifier(name):
                    tokens_with_fields.append((sub, 'func_name'))

    # Extract class/type names
    class_names = set()
    for pat in _CLASS_PATTERNS:
        for m in pat.finditer(text):
            name = m.group(1)
            if name and name.lower() not in STOPWORDS:
                class_names.add(name)
                for sub in _split_identifier(name):
                    tokens_with_fields.append((sub, 'class_name'))

    # Extract variable names
    var_names = set()
    for pat in _VAR_PATTERNS:
        for m in pat.finditer(text):
            name = m.group(1)
            if name and name.lower() not in STOPWORDS:
                var_names.add(name)
                for sub in _split_identifier(name):
                    tokens_with_fields.append((sub, 'var_name'))

    # Tokenize comments
    for _, _, comment_text in comment_spans:
        comment_tokens = _SPLIT_PATTERN.findall(comment_text)
        for t in comment_tokens:
            t_lower = t.lower()
            if len(t_lower) >= 2 and t_lower not in STOPWORDS:
                tokens_with_fields.append((_stem(t_lower), 'comment'))

    # Tokenize string literals
    for _, _, str_text in string_spans:
        str_tokens = _SPLIT_PATTERN.findall(str_text)
        for t in str_tokens:
            t_lower = t.lower()
            if len(t_lower) >= 2 and t_lower not in STOPWORDS:
                tokens_with_fields.append((_stem(t_lower), 'string_lit'))

    # Tokenize remaining code (masked text = code without strings/comments)
    code_tokens = _SPLIT_PATTERN.findall(masked_text)
    for t in code_tokens:
        t_lower = t.lower()
        if len(t_lower) >= 2 and t_lower not in STOPWORDS:
            stemmed = _stem(t_lower)
            # Don't double-count if already appeared in func/class/var names
            tokens_with_fields.append((stemmed, 'code'))

    return tokens_with_fields


def _tokenize_simple(text):
    """Simple tokenization for query strings (natural language)."""
    tokens = _SPLIT_PATTERN.findall(text.lower())
    result = []
    for t in tokens:
        if len(t) >= 2 and t not in STOPWORDS:
            result.append(_stem(t))
    return result


# ──────────────────────────────────────────────
# Better chunk splitting
# ──────────────────────────────────────────────

# Detection patterns for multiple languages
_CHUNK_BOUNDARY = re.compile(
    r'^\s*(?:'
    r'(?:def |class |async def )'           # Python
    r'|(?:function |export\s+(?:default\s+)?function |export\s+const )' # JS/TS
    r'|(?:public|private|protected)?\s*(?:static\s+)?(?:\w+\s+)+\w+\s*\([^)]*\)\s*(?:\{|=>)' # Java/C#/C++
    r'|(?:func\s+\w+)'                       # Swift/Go
    r'|(?:fn\s+\w+)'                         # Rust
    r'|(?:class\s+\w+|struct\s+\w+|interface\s+\w+|enum\s+\w+|impl\s+\w+)' # Rust/TS
    r'|(?:module\s+\w+)'                     # Ruby/JS
    r'|(?:export\s+class|export\s+interface|export\s+enum)' # TS
    r')',
    re.MULTILINE
)

_IMPORT_BOUNDARY = re.compile(
    r'^\s*(?:import\s|from\s+\S+\s+import|export\s+\{|require\(|#include\s)',
    re.MULTILINE
)


def _split_into_chunks(text, max_lines=60):
    """Split file content into chunks at semantic boundaries.

    Improvements:
    - Detects function/class/method definitions across Python, JS/TS, Java,
      C#, C/C++, Go, Rust, Swift, Ruby
    - Avoids splitting inside import blocks
    - Respects max chunk size with overflow handling
    """
    lines = text.split('\n')
    chunks = []
    current = []
    in_import_block = False

    for i, line in enumerate(lines):
        # Track import blocks — don't split mid-import
        if _IMPORT_BOUNDARY.match(line):
            in_import_block = True
        elif in_import_block and line.strip() and not _IMPORT_BOUNDARY.match(line):
            # Non-empty, non-import line ends the block
            in_import_block = False

        current.append(line)

        should_split = False
        if not in_import_block and len(current) >= 10:
            # Split at semantic boundary
            if _CHUNK_BOUNDARY.match(line):
                should_split = True
            # Also split when chunk gets too large
            elif len(current) >= max_lines * 2:
                should_split = True

        if should_split:
            chunks.append('\n'.join(current))
            current = []

    if current:
        chunks.append('\n'.join(current))
    return chunks


# ──────────────────────────────────────────────
# Levenshtein distance for fuzzy matching
# ──────────────────────────────────────────────

def _levenshtein(a, b, max_dist=None):
    """Compute Levenshtein distance with early exit if exceeds max_dist."""
    if abs(len(a) - len(b)) > (max_dist or 999):
        return max_dist or 999
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        best = i
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            cur.append(min(cur[-1] + 1, prev[j] + 1, prev[j-1] + cost))
            best = min(best, cur[-1])
        if max_dist and best > max_dist:
            return max_dist
        prev = cur
    return prev[-1]


def _fuzzy_match(query_term, vocab, max_dist=2):
    """Find vocab terms within max_dist Levenshtein distance of query_term.
    Returns list of (term, distance) sorted by distance.
    """
    # First try prefix match (cheaper)
    prefix_matches = [t for t in vocab if t.startswith(query_term[:3]) and t != query_term]
    if prefix_matches:
        # Return closest prefix matches
        scored = [(t, _levenshtein(query_term, t, max_dist)) for t in prefix_matches]
        scored = [(t, d) for t, d in scored if d <= max_dist]
        scored.sort(key=lambda x: x[1])
        if scored:
            return scored[:3]

    # Full fuzzy match (slower, but limited to terms sharing first char)
    candidates = [t for t in vocab if abs(len(t) - len(query_term)) <= max_dist and t != query_term]
    scored = [(t, _levenshtein(query_term, t, max_dist)) for t in candidates[:500]]
    scored = [(t, d) for t, d in scored if d <= max_dist]
    scored.sort(key=lambda x: x[1])
    return scored[:3]


# ──────────────────────────────────────────────
# CodeIndex
# ──────────────────────────────────────────────

# ── 索引容量预算（2026-09-22 改：企业级长项目不再按文件数硬砍）──
#
# 旧默认值 2000 会在 _walk_files() 里被静默截断，而且是按 os.walk 的遍历顺序砍
# —— 表现为"某个子目录凭空消失"，检索看起来正常、其实残缺，模型拿着不完整的
# 证据下结论。现在拆成两层各自独立的预算：
#   ① max_files：参与索引的文件数上限（兜底级，默认 20000）
#   ② max_chunks：切块总数上限（真正的内存约束，默认 60000）
# 任一命中都必须记进 truncation_info() 并对用户吭声 —— 绝不静默。
# 覆盖方式：环境变量，或 config.json 的 agent.code_index_max_files / code_index_max_chunks。
DEFAULT_MAX_FILES = int(os.environ.get("AGENTSTUDIO_INDEX_MAX_FILES", "20000"))
DEFAULT_MAX_CHUNKS = int(os.environ.get("AGENTSTUDIO_INDEX_MAX_CHUNKS", "60000"))

# 收集路径阶段的绝对上限（只遍历目录项、不读文件内容，很便宜）。
# 这是防病态仓库（比如忘了 ignore 的 node_modules）把扫描拖死的保险丝。
DEFAULT_SCAN_LIMIT = int(os.environ.get("AGENTSTUDIO_INDEX_SCAN_LIMIT", "100000"))

# 增量重建的触发上限：变更文件数超过这个比例就走全量（增量反而更慢更复杂）
INCREMENTAL_MAX_CHANGE_RATIO = 0.3
INCREMENTAL_MAX_CHANGE_FILES = 200

# ── 并行分词（2026-09-23，企业级冷启动优化）──
# 实测冷建 ~10ms/文件，20k 文件 ≈ 200s，首次搜索被阻塞三分钟。
# 分词是纯函数（模块级 _tokenize_with_fields），天然可进程池并行；
# 走 ProcessPoolExecutor 而非线程池是因为 regex 分词是 CPU 密集，GIL 吃满。
# 三道保险：① 小批量走串行（spawn 开销 ~1-2s，小项目不值得）；
# ② 环境变量 AGENTSTUDIO_INDEX_PARALLEL=0 一键关闭；
# ③ 池创建/提交任何异常都退回串行 —— 绝不能让并行把索引建挂了。
_PARALLEL_TOKENIZE_MIN_CHUNKS = 600  # 实际值在 _resolve_int 定义后解析（见下方）
_PARALLEL_DISABLED = os.environ.get("AGENTSTUDIO_INDEX_PARALLEL", "1") == "0"
# 每批并行的 chunk 数：既控制子进程返回结果的峰值内存，也让进度尽快落盘
_PARALLEL_BATCH = 800

_TOK_POOL = None          # None=未建 / False=确认不可用 / Executor
_TOK_POOL_LOCK = threading.Lock()


def _get_token_pool():
    """懒创建分词进程池；创建失败记 False，之后不再反复重试。"""
    global _TOK_POOL
    with _TOK_POOL_LOCK:
        if _TOK_POOL is None:
            try:
                from concurrent.futures import ProcessPoolExecutor
                workers = min(8, max(2, (os.cpu_count() or 4) - 1))
                _TOK_POOL = ProcessPoolExecutor(max_workers=workers)
            except Exception:
                _TOK_POOL = False
        return _TOK_POOL if _TOK_POOL else None


def _tokenize_many(texts):
    """批量分词：够大走进程池，否则串行。任何异常退回串行，结果与串行严格一致。"""
    if not texts:
        return []
    if not _PARALLEL_DISABLED and len(texts) >= _PARALLEL_TOKENIZE_MIN_CHUNKS:
        try:
            pool = _get_token_pool()
        except Exception:
            pool = None
        if pool is not None:
            try:
                return list(pool.map(_tokenize_with_fields, texts, chunksize=16))
            except Exception:
                pass  # 池坏了（子进程崩/序列化失败）→ 串行兜底
    return [_tokenize_with_fields(t) for t in texts]


def _file_fingerprint(fp):
    """文件指纹 = (mtime, size)。

    旧实现只有 mtime：同 mtime 的内容变更（批量脚本写盘、某些同步工具保 mtime
    拷贝）会漏检 —— 索引"看着新鲜"其实内容是旧的，比截断更隐蔽。size 来自
    同一次 os.stat，零额外成本。
    """
    st = os.stat(fp)
    return (st.st_mtime, st.st_size)


def _norm_fingerprint(v):
    """把持久化里的指纹值归一成 tuple；旧格式（纯 mtime float）返回 None。

    None 意味着"无法与新指纹比对"→ 调用方按"已变更"处理（一次性全量重建），
    而不是崩溃或误判新鲜。
    """
    if isinstance(v, (list, tuple)) and len(v) == 2:
        try:
            return (float(v[0]), float(v[1]))
        except (TypeError, ValueError):
            return None
    return None

# ── 截断时"保留谁"的启发式 ──
# 按遍历顺序砍会整目录消失；按分数砍至少能保住主干源码。
_PRIORITY_BOOST_DIRS = (
    "src/", "lib/", "app/", "core/", "pkg/", "packages/", "internal/",
    "server/", "api/", "service/", "services/", "model/", "models/",
    "controller/", "controllers/", "domain/", "usecase/", "usecases/",
)
# 轻惩罚：有语义只是优先级低（测试、文档、示例）—— 丢了可惜，但可丢
_PRIORITY_PENALTY_PARTS = (
    "test", "tests", "spec", "specs", "__tests__", "docs", "doc",
    "examples", "example", "demo", "demos", "fixtures", "mocks", "migrations",
)
# 重惩罚：生成物与第三方代码 —— 检索它们几乎没有价值，最先丢
_PRIORITY_JUNK_PARTS = (
    "vendor", "third_party", "thirdparty", "dist", "build", "generated",
    "node_modules", "__pycache__", ".cache", "coverage", "site-packages",
)
_PRIORITY_PENALTY_SUFFIX = (".min.js", ".min.css", ".lock", ".map", ".snap")


def _resolve_int(value, default, minimum=1):
    """把配置值解析成 >= minimum 的整数；None / 空串 / 非法值一律回落 default。

    刻意不用 `value or default`：`0` 与 `'0'` 会被 or 吞掉，静默变成默认值，
    这种"配了却不生效"最伤信任。
    """
    if value is None or value == "":
        return default
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return n if n >= minimum else default


# ★ 这里才能解析：_resolve_int 定义在其使用点之后会被 import 时的 NameError 咬。
#   显式判 None/空串而不是 `or 600`：env 配 "0"（任何批量都并行）是合法值，不能被吞。
_PARALLEL_TOKENIZE_MIN_CHUNKS = _resolve_int(
    os.environ.get("AGENTSTUDIO_INDEX_PARALLEL_MIN"), 600)


def _file_priority(rel):
    """索引预算不足时决定保留哪些文件，分数高的先保留。

    刻意做成纯函数（无 IO、无状态）以便单测。判据只依赖路径本身——walk 阶段
    还没读文件内容，用大小/内容做判据会让收集过程变贵。
    """
    low = rel.lower()
    score = 1.0
    if "/" + low in _PRIORITY_BOOST_DIRS or any(
        low.startswith(d) or ("/" + d) in low for d in _PRIORITY_BOOST_DIRS
    ):
        score += 0.6
    parts = low.split("/")
    penalty_hits = sum(1 for p in parts if p in _PRIORITY_PENALTY_PARTS)
    if penalty_hits:
        score -= 0.3 * penalty_hits
    junk_hits = sum(1 for p in parts if p in _PRIORITY_JUNK_PARTS)
    if junk_hits:
        score -= 0.8 * junk_hits
    if low.endswith(_PRIORITY_PENALTY_SUFFIX):
        score -= 0.8
    # 同分时浅路径优先：贴着根目录的通常是主干，嵌套极深的常是生成物
    score -= 0.02 * min(low.count("/"), 20)
    return score


class CodeIndex:
    """BM25-based in-memory code search index with multi-field weighting."""

    def __init__(self, project_dir, max_files=None, config=None):
        self.project_dir = os.path.abspath(project_dir)
        # 配置快照（含 embedding 后端信息）。为空时纯 BM25，功能不受影响。
        self._config = config or {}
        _cfg_agent = (self._config.get("agent") or {})
        # 优先级：显式参数 > config.json > 环境变量/内置默认
        self.max_files = _resolve_int(
            max_files if max_files is not None else _cfg_agent.get("code_index_max_files"),
            DEFAULT_MAX_FILES)
        self.max_chunks = _resolve_int(_cfg_agent.get("code_index_max_chunks"),
                                       DEFAULT_MAX_CHUNKS)
        self.scan_limit = _resolve_int(_cfg_agent.get("code_index_scan_limit"),
                                       DEFAULT_SCAN_LIMIT)

        # ── 截断台账：任何一次裁剪都要能事后查到，绝不静默 ──
        self._files_total = 0      # 扫描到的候选文件数
        self._files_dropped = 0    # 因超预算被丢掉的文件数
        self._scan_truncated = False   # 扫描阶段就撞到 scan_limit
        self._walk_truncated = False   # 参与索引的文件不全
        self._chunks_truncated = False # 切块数撞到 max_chunks
        self._built = False
        self._build_time = 0
        # 下一个可用的 doc_id（增量重建时不能从 0 开始，否则会覆盖已有 doc）
        self._next_doc_id = 0

        # doc_id -> doc metadata
        # doc includes: path, start_line, num_lines, field_tokens (dict of field -> {term: tf}),
        #              doc_len (total weighted tokens), size
        self._docs = {}

        # Inverted index: term -> {doc_id: {field: tf}}
        self._inverted = defaultdict(dict)

        # term -> document frequency
        self._df = defaultdict(int)

        # Total number of docs
        self._num_docs = 0

        # Average doc length (for BM25 normalization)
        self._avg_doc_len = 0

        # Vocabulary set (for fuzzy matching)
        self._vocab = set()

        # Cache of file mtimes
        self._file_mtimes = {}

        # path(rel) -> [doc_id,...]：增量重建删文件时 O(该文件) 定位，
        # 旧实现每个变更文件都全扫 _docs（60k chunks × 200 文件 ≈ 15s 纯扫描）
        self._path_doc_ids = defaultdict(list)

        # 单次 build 内复用的指纹快照（is_index_fresh 采集 → _try_incremental 复用，
        # 省一次全量 walk）；_build_impl 入口清空，跨 build 不复用
        self._fp_cache = None

        # ── 搜索热点局部化（2026-09-24）──
        # 词表版本号：任何增删 +1，驱动前缀桶/扩展缓存失效
        self._vocab_version = 0
        # 查询扩展缓存：key=tuple(sorted(query_tokens))；词表一变（_vocab_version）即清空
        self._expansion_cache = {}
        # 前缀桶缓存：模糊匹配不再全词表扫描；同上按 _vocab_version 失效
        self._prefix_cache = None
        self._prefix_cache_key = None
        # PageRank 暖启动：上次原始 rank 向量（未归一化），增量重算时起步用
        self._last_rank = None
        # 指纹顺路采集：_collect_file_fingerprints 置位后 walk 时顺路 stat
        self._stats_collect = False
        self._stats_stash = None
        # 语义查询向量缓存：相同查询不再打 embedding API
        self._sem_query_cache = {}
        # 负缓存：账上有指纹、库里确认无 chunk 的文件（残缺索引自愈期间防重复全扫）
        self._chunkless_files = set()

        # ★ 构建锁（2026-09-23）：同一项目的 index 是进程内单例（get_index 缓存），
        #   用户开多个会话窗口时，repo map / auto-context 会在各自线程同时触发
        #   build() —— 没锁就是并发构建竞态（重复全量重建、半成品索引互相覆盖）。
        #   实例级锁即可：同 key 拿到的是同一实例。
        self._build_lock = threading.Lock()

        # Dependency graph: file_rel -> set of file_rel it imports/depends on
        self._file_deps = {}  # file -> set of files it imports
        self._file_reverse_deps = defaultdict(set)  # file -> set of files that import it
        self._file_importance = {}  # file -> importance score (PageRank-like)
        self._persisted = False

        # ── 语义向量（可选层）──
        # doc_id -> 已 L2 归一化的向量；无可用 embedding 后端时保持空字典，
        # 检索自动退化为纯 BM25。
        self._vectors = {}
        self._emb_dim = 0
        self._emb_backend = ""

        # 向量矩阵缓存（2026-09-24 性能实测）：_semantic_scores 每查询把
        # N×1024 的 Python 浮点列表重建 numpy 矩阵，3 万 chunks 实测 ~750ms/
        # 查询——占搜索耗时的 99%（BM25 打分本体只要 7ms）。缓存打包矩阵，
        # 用版本号失效：任何 _vectors 变更点 _bump_vec_version()。
        self._vec_mat = None          # np.ndarray (n, dim) float32
        self._vec_mat_ids = None      # 与矩阵行序一致的 doc_id 列表
        self._vec_version = 0

    def _bump_vec_version(self):
        """_vectors 任何变更后调用：作废打包矩阵缓存。"""
        self._vec_version += 1
        self._vec_mat = None
        self._vec_mat_ids = None

        # 预期无 chunk 的文件数（空文件/不可读/切不出块的文件——它们被记了
        # 指纹但天然没有 chunk，不是残缺）。2026-09-24 实测：Django 有 622 个
        # 这类文件（大量空 __init__.py），旧账实核对把"chunked_files < 指纹数"
        # 一律当意外残缺 → 每次重启后首次检索都全量重建+全量重编码
        # （26 分钟 + ~¥9.5 API 费，烧真钱）。构建时记下这个数，核对时计入健康账。
        self._no_content_files = None
    def _should_index(self, filepath):
        ext = os.path.splitext(filepath)[1].lower()
        return ext in INDEXABLE_EXT

    def _walk_files(self):
        is_ignored = load_ignore(self.project_dir)
        index_dir_abs = os.path.normpath(os.path.join(self.project_dir, ".agentstudio", "index"))
        files = []
        # 指纹顺路采集（2026-09-24）：置位后 walk 的同时用 scandir 的
        # entry.stat() 拿 (mtime, size)。Windows 上目录枚举数据里就带着
        # stat，不用逐文件再进一次文件系统——10 万文件从 10 万次独立
        # os.stat（实测 ~8s）降到顺路拿（~2s）。语义与旧"walk 后逐文件
        # os.stat"逐字节一致（同一次 stat 来源）。
        collect = self._stats_collect
        stash = {} if collect else None

        def _scan(dir_path, rel_dir):
            """递归扫描目录。返回 False 表示已撞 scan_limit，上层立即停。"""
            try:
                entries = list(os.scandir(dir_path))
            except OSError:
                return True
            subdirs = []
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        subdirs.append(entry)
                        continue
                    # 符号链接对齐 os.walk(followlinks=False)：指向目录的
                    # 软链不递归也不索引；指向文件的软链照常索引（stat 走目标）
                    if entry.is_symlink() and entry.is_dir(follow_symlinks=True):
                        continue
                    if not entry.is_file(follow_symlinks=True):
                        continue
                except OSError:
                    continue
                rel = (rel_dir + "/" + entry.name) if rel_dir else entry.name
                if is_ignored(rel) or not self._should_index(entry.path):
                    continue
                if collect:
                    try:
                        st = (entry.stat(follow_symlinks=True) if entry.is_symlink()
                              else entry.stat(follow_symlinks=False))
                        stash[rel] = (st.st_mtime, st.st_size)
                    except OSError:
                        pass
                files.append((entry.path, rel))
                # 只在扫描阶段撞上限时才停。这一档比索引预算高得多，目的是
                # "先摸清全貌再决定留谁"，而不是像旧实现那样"遍历到哪算哪"——
                # 后者会按目录遍历顺序把整个子目录砍掉，且毫无提示。
                if len(files) >= self.scan_limit:
                    self._scan_truncated = True
                    return False
            for sd in subdirs:
                srel = (rel_dir + "/" + sd.name) if rel_dir else sd.name
                if is_ignored(srel):
                    continue
                # 自产目录（.agentstudio/index）：pickle/meta.json 都是索引自己的产物，
                # 绝不能当项目源码索引。曾经只靠"pickle 扩展名恰好不可索引"挡住，
                # meta.json（.json 在可索引白名单里）一加进来就破防：
                # 每次保存 meta 都变指纹 → 永久增量churn + meta JSON 混进检索结果。
                if os.path.normpath(sd.path) == index_dir_abs:
                    continue
                if not _scan(sd.path, srel):
                    return False
            return True

        _scan(self.project_dir, "")
        self._files_total = len(files)
        if len(files) > self.max_files:
            files.sort(key=lambda item: (-_file_priority(item[1]), item[1]))
            files = files[:self.max_files]
        self._files_dropped = max(0, self._files_total - len(files))
        self._walk_truncated = bool(self._files_dropped or self._scan_truncated)
        if collect and stash is not None:
            # 与旧实现对齐：指纹只保留预算裁剪后幸存的文件（多出的键会让
            # is_index_fresh 的集合比对永远不等 → 增量 churn）
            kept = {rel for _fp, rel in files}
            self._stats_stash = {rel: v for rel, v in stash.items() if rel in kept}
        return files

    # ──────────────────────────────────────────────
    # Dependency graph + PageRank-style importance
    # ──────────────────────────────────────────────

    def _extract_imports(self, filepath, content):
        """Extract imported module/file names from source code.

        Supports Python, JS/TS, Go, Java, Rust, C/C++. Returns list of
        raw import strings that we'll try to resolve to local files.
        """
        ext = os.path.splitext(filepath)[1].lower()
        imports = []
        lines = content.split('\n')

        if ext == '.py':
            for line in lines:
                stripped = line.strip()
                # from X.Y import Z
                m = re.match(r'from\s+([\w\.]+)\s+import', stripped)
                if m:
                    imports.append(m.group(1))
                # import X.Y
                m = re.match(r'import\s+([\w\.]+)', stripped)
                if m and not stripped.startswith('from'):
                    imports.append(m.group(1))

        elif ext in ('.js', '.ts', '.jsx', '.tsx', '.mjs', '.cjs', '.vue'):
            for line in lines:
                stripped = line.strip()
                # import ... from 'path'
                m = re.match(r"import\s+.*?from\s+['\"]([^'\"]+)['\"]", stripped)
                if m:
                    imports.append(m.group(1))
                # require('path')
                m = re.match(r"const\s+.*?=\s*require\(\s*['\"]([^'\"]+)['\"]\s*\)", stripped)
                if m:
                    imports.append(m.group(1))

        elif ext == '.go':
            for line in lines:
                stripped = line.strip()
                if stripped.startswith('import'):
                    continue
                m = re.match(r'"([^"]+)"', stripped)
                if m:
                    imports.append(m.group(1))

        elif ext == '.java':
            for line in lines:
                stripped = line.strip()
                m = re.match(r'import\s+([\w\.]+)\s*;', stripped)
                if m:
                    imports.append(m.group(1))

        elif ext in ('.rs',):
            for line in lines:
                stripped = line.strip()
                m = re.match(r'use\s+([\w:]+)\s*;', stripped)
                if m:
                    imports.append(m.group(1))

        return imports

    def _resolve_import_to_file(self, import_str, source_file, all_files):
        """Try to resolve an import string to a local project file.

        Returns the matching relative file path, or None if not a local import.
        """
        base_dir = os.path.dirname(source_file)
        imp = import_str.strip()

        # Definitely external if starts with known package names
        external_prefixes = {
            'npm': {'react', 'vue', 'lodash', 'next', 'express', 'node:'},
            'py': {'os', 'sys', 'json', 're', 'math', 'time', 'datetime',
                   'collections', 'typing', 'pathlib', 'subprocess', 'unittest',
                   'pytest', 'flask', 'django', 'numpy', 'pandas', 'torch', 'requests'},
            'go': {'fmt', 'os', 'io', 'net', 'http', 'strings', 'time', 'context',
                   'encoding/json', 'errors', 'sync', 'math', 'sort'},
            'java': {'java.', 'javax.', 'jakarta.', 'org.junit', 'org.apache'},
        }

        # Relative imports (start with . or .. or /)
        if imp.startswith('.') or imp.startswith('/'):
            # Compute candidate path
            if imp.startswith('/'):
                candidate_base = imp[1:]  # absolute from project root
            else:
                # Count dots for level up: . = same dir, .. = parent, ../.. = grandparent
                dots = 0
                i = 0
                while i < len(imp) and imp[i] == '.':
                    dots += 1
                    i += 1
                rest = imp[i:]
                # Go up (dots-1) levels from base_dir
                parts = base_dir.split('/') if '/' in base_dir else base_dir.split('\\')
                levels_up = dots - 1
                if levels_up > len(parts):
                    return None
                new_base = '/'.join(parts[:len(parts)-levels_up]) if levels_up < len(parts) else ''
                if new_base and rest:
                    candidate_base = new_base + '/' + rest
                elif rest:
                    candidate_base = rest
                else:
                    candidate_base = new_base

            # Try various extensions
            ext_candidates = ['', '.py', '.js', '.ts', '.tsx', '.jsx', '.mjs',
                              '/index.js', '/index.ts', '/index.tsx',
                              '/__init__.py', '.go', '.java', '.rs']
            for ext in ext_candidates:
                candidate = candidate_base + ext
                candidate = candidate.lstrip('/')
                if candidate in all_files:
                    return candidate
            return None

        # Non-relative: could be a local package (like a folder with index)
        # Check if it matches a top-level directory/file in the project
        imp_as_path = imp.replace('.', '/')
        ext_candidates = ['.py', '.js', '.ts', '/index.js', '/index.ts',
                          '/__init__.py', '.go']
        for ext in ext_candidates:
            candidate = imp_as_path + ext
            if candidate in all_files:
                return candidate

        return None  # Likely an external dependency

    def _build_dependency_graph(self, file_contents):
        """Build file-level dependency graph from import statements.

        Populates self._file_deps[file] = set of files it depends on,
        and self._file_reverse_deps[file] = set of files that depend on it.
        """
        all_files = set(file_contents.keys())
        self._file_deps = {}
        self._file_reverse_deps = defaultdict(set)

        for rel, content in file_contents.items():
            deps = set()
            imports = self._extract_imports(rel, content)
            for imp in imports:
                resolved = self._resolve_import_to_file(imp, rel, all_files)
                if resolved and resolved != rel:  # skip self-references
                    deps.add(resolved)
            self._file_deps[rel] = deps
            for dep in deps:
                self._file_reverse_deps[dep].add(rel)

    def _compute_file_importance(self, damping=0.85, iterations=20, dirty=None):
        """Compute PageRank-style importance score for each file.

        Files that are imported by many other files get higher importance.
        Used to boost search results for "core" files.

        暖启动（2026-09-24，增量 16.6s→秒级的关键）：从上次原始 rank 向量起步
        （新增文件用 1/n 兜底）。PageRank 不动点唯一、与初值无关，暖启动只影响
        收敛速度不影响结果；稀疏图上 200/10 万文件增量 2-3 轮即收敛。
        收敛阈 1e-5：rank 最终会 min-max 归一化到 0-1，1e-5 的原始差在归一化
        后完全不可见，却能把轮数砍半以上。

        局部重排（2026-09-24）：传 dirty=变动文件集合时，只迭代"受影响子图"
        ——rank 的影响沿反向边每轮传播一跳，t 轮迭代后 t 跳外的文件 rank 不变，
        所以受影响集 = dirty 沿 reverse_deps 的 ≤iterations 跳闭包。闭包外文件
        rank 冻结为暖启动值（数学上就是它们 t 轮后的值）；闭包内的文件照常
        迭代，src 在闭包外时用冻结 rank 计贡献。无暖启动（冷启动）时忽略
        dirty 走全图——冻结值不存在，局部化无意义。
        """
        all_files = set(self._file_deps.keys()) | set(self._file_reverse_deps.keys())
        if not all_files:
            return

        n = len(all_files)
        warm = self._last_rank
        if warm:
            # Initialize: warm start from last rank, new files get uniform rank
            rank = {f: warm.get(f, 1.0 / n) for f in all_files}
        else:
            rank = {f: 1.0 / n for f in all_files}
            dirty = None  # 冷启动没有冻结值可用，回退全图

        # 受影响子图：dirty 沿反向依赖的 ≤iterations 跳闭包
        if dirty:
            affected = set(dirty) & all_files
            frontier = set(affected)
            for _ in range(iterations):
                nxt = set()
                for f in frontier:
                    nxt |= self._file_reverse_deps.get(f, set())
                nxt -= affected
                nxt &= all_files
                if not nxt:
                    break
                affected |= nxt
                frontier = nxt
            if not affected:
                return
        else:
            affected = all_files

        rev = self._file_reverse_deps
        deps = self._file_deps
        for _ in range(iterations):
            new_rank = {}
            for f in affected:
                # Base rank from damping factor
                rank_sum = (1 - damping) / n
                # Add contributions from files that link TO this file (reverse deps)
                for src in rev.get(f, set()):
                    out_degree = len(deps.get(src, set()))
                    if out_degree > 0:
                        rank_sum += damping * rank[src] / out_degree
                new_rank[f] = rank_sum
            # Check convergence（只看受影响子图；冻结区不变，差值恒 0）
            max_diff = max(abs(new_rank[f] - rank[f]) for f in affected)
            rank.update(new_rank)
            if max_diff < 1e-5:
                break

        # Normalize to 0-1 range
        if rank:
            self._last_rank = dict(rank)  # 原始向量留给下次暖启动（先于归一化保存）
            max_r = max(rank.values())
            min_r = min(rank.values())
            spread = max_r - min_r
            if spread > 0:
                self._file_importance = {
                    f: (r - min_r) / spread for f, r in rank.items()
                }
            else:
                self._file_importance = {f: 0.5 for f in rank}

    def build(self, force=False, progress_cb=None):
        """Build / refresh the index, with persistent cache + incremental update.

        force=True 时强制全量重建。否则：
          1) 索引仍新鲜 → 直接加载；
          2) 只有少量文件变动 → 增量重建（只重索引变动的文件）；
          3) 变动过大 → 全量重建。

        progress_cb：可选回调，签名 ``cb(msg: str) -> None``，用于向前端
        推送冷建索引的实时进度（walk→读取→分词→向量化四阶段）。
        """
        with self._build_lock:
            self._build_impl(force=force, progress_cb=progress_cb)

    def _build_impl(self, force=False, progress_cb=None):
        self._fp_cache = None  # 指纹快照只在单次 build 内有效
        if not force and self.is_index_fresh():
            if self.load_from_disk():
                if self._check_ledger_consistency():
                    # 索引新鲜也要补向量：刚开启语义检索/换过后端/预算调大时，
                    # 新鲜索引否则永远不编码。已满覆盖时零 API 调用，零成本。
                    self._backfill_vectors()
                    return
                # 账实不符：旧格式 meta 没有 chunked_files 字段，meta 层发现
                # 不了的残缺在这里兜住 → 落到增量/全量路径自愈

        if not force and self._try_incremental():
            return

        self._full_build(progress_cb=progress_cb)

    def _backfill_vectors(self):
        """向量覆盖不足预算时补齐（纯补齐模式，不重建索引）。"""
        try:
            budget = int((self._config or {}).get("agent", {}).get(
                "embedding_max_chunks", _EMB_BUDGET_DEFAULT))
        except Exception:
            budget = _EMB_BUDGET_DEFAULT
        if len(self._vectors) >= min(budget, len(self._docs)):
            return  # 已满覆盖：直接短路，不打 API
        self._build_vectors(pending=[], force=True)

    def _check_ledger_consistency(self):
        """load 后账实核对：指纹账上的文件都真的有 chunk 吗？

        纯指纹比对发现不了"记指纹、不建 chunk"型残缺（撞过 chunks 上限的
        索引实测 73% 文件盲区）。健康时 O(docs) 一遍 set；发现残缺时顺手
        填好 _chunkless_files 负缓存。
        返回 True=健康或"预算内已知截断"（台账已吭声，视为最大努力）；
        False=意外残缺（无截断记录却缺 chunk），调用方应转全量自愈。
        """
        paths = set()
        for d in self._docs.values():
            p = d.get("path")
            if p is not None:
                paths.add(p)
        self._chunkless_files = {r for r in self._file_mtimes if r not in paths}
        if not self._chunkless_files:
            return True
        # no_content_files 优先取进程内值；旧 pickle 没存这个字段时回退 meta
        # 边车（meta 和 pickle 同批写盘，账目一致）。
        no_content = self._no_content_files
        if no_content is None:
            no_content = (self._read_meta() or {}).get("no_content_files")
        return self._ledger_healthy(
            chunked=len(paths),
            total=len(self._file_mtimes),
            no_content=no_content,
            truncated=bool(self._chunks_truncated))

    @staticmethod
    def _ledger_healthy(chunked, total, no_content, truncated):
        """账实核对的权威判据（is_index_fresh / _try_incremental /
        _check_ledger_consistency 三处共用，绝不各抄一份）。

        健康 = chunked + 预期无chunk文件数 >= total，或属于"预算内已知截断"。
        no_content=None 表示旧索引没记这个数 → legacy 保守分支：沿用旧行为
        （chunked < total 且未标截断 → 视为残缺；代价是老索引多付一次重建，
        重建保存后带字段，从此走精确判据）。
        """
        if truncated:
            return True
        if chunked >= total:
            return True
        if no_content is None:
            return False  # legacy：无法区分天然无 chunk 与截断，保守当残缺
        return chunked + max(0, int(no_content)) >= total

    # ──────────────────────────────────────────────
    # 增量重建
    # ──────────────────────────────────────────────

    def _remove_file_docs(self, rel):
        """移除某个文件的所有 chunk，并同步倒排表 / df / vocab / path 倒排。

        旧实现每次都全扫 _docs 找 path；现在走 _path_doc_ids 直接定位。
        兜底：map 里没有但 _docs 里其实有（理论上只会是历史 bug 造成的不一致），
        退回全扫 —— 宁可慢一次，也不能留下指向已删文件的孤儿 chunk。
        """
        # 负缓存：账上（mtimes）有、库里确认无 chunk 的文件——残缺索引自愈前
        # 会反复碰到，不缓存的话每个都付一次 O(全库) 全扫
        if rel in getattr(self, "_chunkless_files", ()):
            return 0
        dead = self._path_doc_ids.pop(rel, [])
        if not dead:
            # 兜底全扫。★ 顺便把整个 path 倒排重建灌回 map：能走到这里说明
            # map 与 _docs 不同步，不重建的话每个缺项文件都要付一次 O(全库)
            # （实测残缺索引上 200 文件 × 30 万 docs = 10.5s 纯扫描）。
            # 自愈一次 O(N)，后续文件回到 O(该文件)。
            rebuilt = defaultdict(list)
            seen = set()
            for did, d in self._docs.items():
                p = d.get("path")
                if p is not None:
                    rebuilt[p].append(did)
                    seen.add(p)
            self._path_doc_ids = rebuilt
            self._chunkless_files = {r for r in self._file_mtimes if r not in seen}
            dead = rebuilt.pop(rel, [])
        for did in dead:
            doc = self._docs.pop(did, None)
            # 向量必须跟着 doc 一起删，否则会留下指向不存在 chunk 的孤儿向量
            if self._vectors.pop(did, None) is not None:
                self._bump_vec_version()
            if not doc:
                continue
            for term in doc.get("term_tf", {}):
                postings = self._inverted.get(term)
                if postings is not None and did in postings:
                    del postings[did]
                    self._df[term] -= 1
                    if self._df[term] <= 0:
                        # 该词已无任何文档 → 彻底清理，避免 vocab 无限膨胀
                        self._df.pop(term, None)
                        self._inverted.pop(term, None)
                        self._vocab.discard(term)
        # 词表可能缩了：前缀桶 / 扩展缓存失效
        self._vocab_version += 1
        self._expansion_cache.clear()
        return len(dead)

    def _make_doc(self, rel, start_line, chunk, tokens_with_fields, pending=None):
        """把一个已分词的 chunk 写入索引。返回 1（建出 doc）或 0（空 token / 撞上限）。"""
        if not tokens_with_fields:
            return 0
        if self._next_doc_id >= self.max_chunks:
            self._chunks_truncated = True
            return 0

        field_tokens = defaultdict(lambda: defaultdict(float))
        for token, field in tokens_with_fields:
            weight = FIELD_WEIGHTS.get(field, 1.0)
            field_tokens[field][token] += weight

        doc_len = sum(sum(tfs.values()) for tfs in field_tokens.values())
        term_weighted_tf = defaultdict(float)
        for field, tfs in field_tokens.items():
            for term, tf in tfs.items():
                term_weighted_tf[term] += tf

        doc_id = self._next_doc_id
        self._docs[doc_id] = {
            "path": rel,
            "chunk_idx": 0,
            "start_line": start_line,
            "num_lines": chunk.count("\n") + 1,
            "field_tokens": {f: dict(tfs) for f, tfs in field_tokens.items()},
            "term_tf": dict(term_weighted_tf),
            "doc_len": doc_len,
            "size": len(chunk),
        }
        self._docs[doc_id]["chunk_idx"] = len(self._path_doc_ids[rel])
        for term, tf in term_weighted_tf.items():
            self._inverted[term][doc_id] = tf
            self._df[term] += 1
            self._vocab.add(term)
        self._path_doc_ids[rel].append(doc_id)
        # 词表可能变了：前缀桶 / 扩展缓存失效（版本号轻量，桶懒重建）
        self._vocab_version += 1
        if self._expansion_cache:
            self._expansion_cache.clear()
        # 文件有了 chunk，移出"确认无 chunk"负缓存
        cf = getattr(self, "_chunkless_files", None)
        if cf:
            cf.discard(rel)

        if pending is not None:
            pending.append((doc_id, chunk))

        self._next_doc_id += 1
        return 1

    def _flush_chunk_batch(self, batch, pending=None):
        """把一批 (rel, start_line, chunk) 分词后写入索引。

        分词走 _tokenize_many（大批量自动并行）。批是内存兜底：
        全库 chunk 一次性留在内存里会给大仓叠加一份峰值，分批 flush 及时释放。
        """
        if not batch:
            return 0
        texts = [c for _, _, c in batch]
        token_lists = _tokenize_many(texts)
        added = 0
        for (rel, start_line, chunk), tokens in zip(batch, token_lists):
            added += self._make_doc(rel, start_line, chunk, tokens, pending=pending)
        return added

    def _add_file_chunks(self, rel, content, pending=None):
        """把一个文件切块并写入索引，返回新增的 chunk 数。

        pending: 可选列表，收集 (doc_id, chunk_text) 供后续批量向量化。
        之所以不在这里直接调 embedding API：逐条请求会把建索引拖到几十秒，
        攒批后一次请求能省掉几乎全部的网络往返。

        增量重建路径用（单文件、串行足够）；全量重建走 _flush_chunk_batch。
        """
        added = 0
        chunks = _split_into_chunks(content)
        # start_line 用累进计数。旧实现 `sum(chunks[j].count("\n") ...)` 是
        # O(块数²)：3000 行文件 ≈ 60 块 → 每块都从头数一遍前面的所有块
        start_line = 1
        for chunk in chunks:
            added += self._make_doc(rel, start_line, chunk, _tokenize_with_fields(chunk),
                                    pending=pending)
            start_line += chunk.count("\n") + 1
        return added

    # ──────────────────────────────────────────────
    # 语义向量（可选层，失败自动回退 BM25）
    # ──────────────────────────────────────────────

    def _build_vectors(self, pending=None, force=False, progress_cb=None):
        """把 pending 里的 (doc_id, text) 批量编码成向量并写入索引。

        pending 可为 None/空（纯补齐模式）：fresh 短路路径上向量覆盖不足
        预算时调用，只补向量不重建索引。没有任何可用 embedding 后端时
        静默返回，检索保持纯 BM25。

        覆盖策略（2026-09-24）：`agent.embedding_max_chunks` 是**向量库目标
        容量**而非单次截断。本次新增 chunk 优先编码；剩余预算从全库"从未
        编码过的 chunk"里按文件重要度（PageRank）降序补齐——每次 build 都
        向全覆盖收敛，冷启动不必一次付全量 API 成本。数量留痕（花的是
        真金白银的 API 调用，不静默）。
        """
        pending = pending or []
        cfg = self._config or {}
        if not (cfg.get("agent") or {}).get("semantic_search", True):
            return 0
        try:
            from . import embeddings as _emb
        except Exception:
            return 0

        backend = _emb.get_backend(cfg)
        if backend is None:
            # 没有后端就确保不残留旧向量，避免"半套"状态导致结果诡异
            if not force:
                self._vectors = {}
                self._emb_dim = 0
                self._emb_backend = ""
                self._bump_vec_version()
            return 0

        budget = int((cfg.get("agent") or {}).get("embedding_max_chunks",
                                                  _EMB_BUDGET_DEFAULT))
        todo = list(pending)
        # 补齐历史未编码：增量场景 pending 很少，剩余预算按重要度补全库
        if len(todo) < budget:
            imp = self._file_importance or {}
            pending_ids = {d for d, _ in pending}
            uncoded = [did for did in self._docs
                       if did not in self._vectors
                       and did not in pending_ids]
            uncoded.sort(key=lambda did: (
                -imp.get(self._docs[did].get("path", ""), 0.0),
                self._docs[did].get("path", ""),
                self._docs[did].get("chunk_idx", 0)))
            for did in uncoded[: max(0, budget - len(todo))]:
                todo.append((did, ""))  # 文本从 docs 侧取不到——见下，实际用空占位

        # pending 的 text 是现成的；补齐项没有原文，从盘上按 doc 读会贵。
        # 真正可复用的补齐来源只有"本 session 里已分词的 docs"——chunk 原文
        # 没存（省内存），所以补齐只能覆盖增量 build 时盘上重读的文件。
        # 简化：补齐项直接从盘上按 start_line/num_lines 读原文（有 preview 同款
        # 读法，每 chunk 一次小文件读，残缺/读失败优雅跳过）。
        final = []
        for did, text in todo:
            if not text and did in self._docs:
                text = self._read_doc_text(self._docs[did])
            if not text:
                continue
            # 过短块不进向量库（hubness 污染，见 _SEM_MIN_CHARS 注释）
            if len("".join(text.split())) < _SEM_MIN_CHARS:
                continue
            final.append((did, text))
        if not final:
            return 0

        texts = [t for _, t in final]
        n_chars = sum(len(t) for t in texts)
        if progress_cb:
            try:
                progress_cb(f"向量化：{len(final)} chunks（{n_chars//1000}K chars）编码中…")
            except Exception:
                pass
        try:
            vecs = backend.encode(texts)
        except Exception:
            return 0
        if not vecs or len(vecs) != len(final):
            return 0

        # 维度变了（换后端 / 换模型）→ 旧向量全部作废，否则点积维度对不上。
        # dim 取第一个非空向量（部分批次失败时 encode 会返回空占位，vecs[0]
        # 可能是 []）——2026-09-24 配合 encode 的"单批失败只丢该批"。
        dim = 0
        for v in vecs:
            if v:
                dim = len(v)
                break
        if dim and self._emb_dim and dim != self._emb_dim:
            self._vectors = {}
            self._bump_vec_version()
        if dim:
            self._emb_dim = dim

        n = 0
        for (did, _), v in zip(final, vecs):
            if not v:
                continue
            self._vectors[did] = _emb._normalize(v)
            n += 1
        self._emb_backend = backend.name
        if n:
            self._bump_vec_version()
            print("[semantic] 已编码 %d chunks（%.0fK chars，向量库 %d/%d）"
                  % (n, n_chars / 1000.0, len(self._vectors),
                     max(len(self._docs), 1)), flush=True)
        return n

    def _read_doc_text(self, doc):
        """按 doc 的行列信息从盘上读回 chunk 原文（补齐向量用）。失败返回空串。"""
        try:
            fp = os.path.join(self.project_dir, doc["path"])
            with open(fp, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
            start = doc.get("start_line", 1) - 1
            end = min(start + doc.get("num_lines", 0), len(lines))
            return "".join(lines[start:end])
        except Exception:
            return ""

    def _semantic_scores(self, qvec, top_n=50):
        """返回按余弦相似度排序的 [(doc_id, score)]。

        打包矩阵走缓存（_vec_version 失效）：旧实现每查询把 N×1024 的
        Python 浮点列表重新 np.asarray，3 万 chunks 实测 ~750ms/查询——
        这才是搜索延迟的大头（BM25 打分本体只要 7ms），不是全语料打分。
        """
        if not qvec or not self._vectors:
            return []
        try:
            import numpy as np
            if self._vec_mat is None or self._vec_mat_ids is None:
                ids = list(self._vectors.keys())
                self._vec_mat = np.asarray(
                    [self._vectors[i] for i in ids], dtype=np.float32)
                self._vec_mat_ids = ids
            ids = self._vec_mat_ids
            q = np.asarray(qvec, dtype=np.float32)
            sims = self._vec_mat @ q
            top_n = min(top_n, len(ids))
            order = np.argpartition(-sims, top_n - 1)[:top_n]
            order = order[np.argsort(-sims[order])]
            return [(ids[int(k)], float(sims[int(k)])) for k in order]
        except Exception:
            # numpy 不可用时纯 Python 兜底（语料不大时足够快）
            from .embeddings import cosine
            scored = [(did, cosine(qvec, v)) for did, v in self._vectors.items()]
            scored.sort(key=lambda x: x[1], reverse=True)
            return scored[:top_n]

    @staticmethod
    def _rrf(rank_lists, k=60):
        """Reciprocal Rank Fusion：把多路排序合一路。

        用 RRF 而不是加权求和，是因为 BM25 分数量纲（0~几十）和余弦相似度
        （-1~1）完全不可比，直接相加会被量纲大的一方主导；RRF 只看名次，
        天然免去了归一化调参。
        """
        fused = {}
        for lst in rank_lists:
            for rank, item in enumerate(lst, start=1):
                did = item[0]
                fused[did] = fused.get(did, 0.0) + 1.0 / (k + rank)
        return sorted(fused.items(), key=lambda x: x[1], reverse=True)

    def _semantic_query(self, query):
        """把查询编码成向量；不可用返回 None。相同查询走缓存（省 API 延迟）。"""
        if not self._vectors:
            return None
        key = (query or "").strip()
        if key in self._sem_query_cache:
            return self._sem_query_cache[key]
        try:
            from . import embeddings as _emb
            # 走模块级包装层（内含 get_backend 缓存 + 用量记账），不直接摸 backend
            vecs = _emb.encode([query], self._config)
            if not vecs or not vecs[0]:
                return None
            qvec = _emb._normalize(vecs[0])
            if len(self._sem_query_cache) >= _SEM_QUERY_CACHE_MAX:
                self._sem_query_cache.clear()
            self._sem_query_cache[key] = qvec
            return qvec
        except Exception:
            return None

    def _recompute_avg_doc_len(self):
        if not self._docs:
            self._avg_doc_len = 0
            return
        self._avg_doc_len = sum(d["doc_len"] for d in self._docs.values()) / len(self._docs)
        self._num_docs = len(self._docs)

    def _update_dependency_graph(self, changed, removed, all_rels, changed_contents):
        """只重算变动文件的依赖，未变动文件沿用旧结果。"""
        for rel in removed:
            self._file_deps.pop(rel, None)
        for rel in changed:
            content = changed_contents.get(rel)
            if content is None:
                continue
            deps = set()
            for imp in self._extract_imports(rel, content):
                resolved = self._resolve_import_to_file(imp, rel, all_rels)
                if resolved and resolved != rel:
                    deps.add(resolved)
            self._file_deps[rel] = deps
        # 反向依赖整体重建（成本低）
        self._file_reverse_deps = defaultdict(set)
        for src, deps in self._file_deps.items():
            for dep in deps:
                self._file_reverse_deps[dep].add(src)
        # 局部重排：只有变动文件（及其反向依赖闭包）的 rank 会变，
        # 闭包外文件冻结暖启动值——10 万文件级增量的 PageRank 从全图 O(n)
        # 降到子图 O(affected)，实测省下增量耗时的大头。
        self._compute_file_importance(dirty=set(changed) | set(removed))

    def _try_incremental(self):
        """尝试增量重建。成功返回 True；条件不满足返回 False（调用方会转全量）。

        已保存指纹优先从 meta 边车（KB 级 JSON）读 —— 旧实现为了拿这份
        mtime 表把整个 pickle（大库上百 MB）反序列化一遍，纯属浪费。
        没有 meta 的旧索引退回整读 pickle（一次性迁移成本，下次保存后就有 meta）。
        """
        idx_path = self._index_path()
        if not os.path.isfile(idx_path):
            return False

        saved_mtimes = None
        meta = self._read_meta()
        meta_chunked_files = None
        meta_truncated = None
        meta_no_content = None
        if meta is not None:
            raw = meta.get("fingerprints") or {}
            saved_mtimes = {}
            for rel, v in raw.items():
                fp = _norm_fingerprint(v)
                if fp is not None:
                    saved_mtimes[rel] = fp
            meta_chunked_files = meta.get("chunked_files")
            meta_truncated = meta.get("chunks_truncated")
            meta_no_content = meta.get("no_content_files")
        else:
            try:
                with open(idx_path, "rb") as f:
                    data = pickle.load(f)
            except Exception:
                return False
            # v2 起才含依赖图、v3 起含语义向量，低于 v2 的旧索引字段可能对不上
            if (data.get("version") or 0) < 2 or not data.get("file_mtimes"):
                return False
            saved_mtimes = data.get("file_mtimes", {})

        # ★ 账实核对（2026-09-24 探针实测出的残缺场景）：撞过 chunks 上限的
        # 索引会"记指纹、不建 chunk"——指纹全部新鲜，但 73% 的文件在检索里
        # 是睁眼瞎，且纯指纹比对永远发现不了。判据见 _ledger_healthy（共用）。
        if (meta_chunked_files is not None
                and not self._ledger_healthy(
                    chunked=meta_chunked_files, total=len(saved_mtimes),
                    no_content=meta_no_content,
                    truncated=bool(meta_truncated))):
            return False

        current_mtimes = self._fp_cache or self._collect_file_fingerprints()
        changed = set()
        for rel, mt in current_mtimes.items():
            if _norm_fingerprint(saved_mtimes.get(rel)) != mt:
                changed.add(rel)
        removed = set(saved_mtimes) - set(current_mtimes)
        if not changed and not removed:
            return False  # 完全新鲜的情况 is_index_fresh 已处理
        if (len(changed) + len(removed) > INCREMENTAL_MAX_CHANGE_FILES
                or len(changed) + len(removed) > max(1, len(current_mtimes) * INCREMENTAL_MAX_CHANGE_RATIO)):
            return False

        # 先把旧索引读进内存，再在上面做增删
        if not self.load_from_disk():
            return False
        # 旧格式 meta 在 meta 层发现不了的残缺，load 后账实核对兜住
        if meta_chunked_files is None and not self._check_ledger_consistency():
            return False  # 转全量自愈

        t0 = time.time()
        all_rels = set(current_mtimes.keys())
        changed_contents = {}
        for rel in changed:
            fp = os.path.join(self.project_dir, rel)
            try:
                with open(fp, "r", encoding="utf-8", errors="replace") as f:
                    c = f.read()
            except Exception:
                continue
            if not c.strip():
                continue
            changed_contents[rel] = c
            self._remove_file_docs(rel)
        for rel in removed:
            self._remove_file_docs(rel)
            self._file_mtimes.pop(rel, None)

        pending = []
        for rel, c in changed_contents.items():
            self._add_file_chunks(rel, c, pending=pending)
            self._file_mtimes[rel] = current_mtimes.get(rel, self._file_mtimes.get(rel))
        self._recompute_avg_doc_len()
        # 先更新依赖图（暖启动 ~0.2s），向量补齐排序用得上新重要度
        self._update_dependency_graph(set(changed_contents.keys()), removed, all_rels, changed_contents)
        # 只给新增 chunk 补向量 + 按重要度补齐历史未编码，未变动的 chunk 沿用已缓存向量
        self._build_vectors(pending)
        self._built = True
        self._build_time = time.time() - t0
        self.save_to_disk()
        return True

    def _full_build(self, progress_cb=None):
        """从零全量重建（原 build 的逻辑）。"""
        def _prog(msg):
            if progress_cb:
                try:
                    progress_cb(msg)
                except Exception:
                    pass
        t0 = time.time()
        self._docs = {}
        self._inverted = defaultdict(dict)
        self._df = defaultdict(int)
        self._num_docs = 0
        self._avg_doc_len = 0
        self._vocab = set()
        self._file_mtimes = {}
        self._path_doc_ids = defaultdict(list)
        self._next_doc_id = 0
        self._persisted = False
        # 词表整体重建：搜索侧缓存全部失效（前缀桶/扩展缓存懒重建）
        self._vocab_version += 1
        self._expansion_cache = {}
        self._prefix_cache = None
        self._chunkless_files = set()

        files = self._walk_files()
        _prog(f"walk 完成：{len(files)} 个文件，开始读取…")

        # Phase 1: collect file-level imports to build the dependency graph
        file_contents = {}  # rel -> content
        for fp, rel in files:
            try:
                self._file_mtimes[rel] = _file_fingerprint(fp)
                with open(fp, 'r', encoding='utf-8', errors='replace') as f:
                    content = f.read()
                if content.strip():
                    file_contents[rel] = content
            except Exception:
                continue
        # 指纹了但读不到内容/纯空白的文件：天然无 chunk，记进健康账
        # （否则账实核对会把它们当"意外残缺"触发永久重建循环）
        self._no_content_files = max(0, len(self._file_mtimes) - len(file_contents))
        _prog(f"读取完成：{len(file_contents)} 个有内容，开始分词索引…")

        # Build dependency graph from imports
        self._build_dependency_graph(file_contents)

        # Phase 2: 切块分批 → 批量分词（大库自动走进程池）→ 写索引
        pending = []
        self._vectors = {}
        self._bump_vec_version()
        batch = []
        n_done = 0
        n_total = len(file_contents)
        for rel, content in file_contents.items():
            chunks = _split_into_chunks(content)
            start_line = 1
            for chunk in chunks:
                batch.append((rel, start_line, chunk))
                start_line += chunk.count("\n") + 1
            if len(batch) >= _PARALLEL_BATCH:
                self._flush_chunk_batch(batch, pending=pending)
                batch = []
            n_done += 1
            if n_done % 200 == 0:
                _prog(f"分词进度：{n_done}/{n_total} 文件…")
        if batch:
            self._flush_chunk_batch(batch, pending=pending)
        _prog(f"分词完成：{self._next_doc_id} chunks，计算文件重要度…")
        if self._next_doc_id >= self.max_chunks:
            self._chunks_truncated = True

        self._recompute_avg_doc_len()
        self._built = True
        self._build_time = time.time() - t0

        # Compute file importance via PageRank on the dependency graph
        self._compute_file_importance()

        # 语义向量最后编：补齐排序要用刚算好的文件重要度
        nvec = self._build_vectors(pending, force=True, progress_cb=progress_cb)
        if nvec:
            self._build_time = time.time() - t0

        _prog(f"索引构建完成：{self._next_doc_id} chunks，{nvec} 向量，"
              f"耗时 {self._build_time:.1f}s")

        # Auto-save to disk for next time
        self.save_to_disk()

    def _prefix_bucket(self, prefix):
        """取词表前缀桶（懒构建）：模糊匹配 O(1) 定位候选，不再全词表扫描。

        真实大库词表几十万，旧实现每个未命中查询词都要 O(V) 扫一遍。
        词表任何增删（_vocab_version）都使缓存失效，下次懒重建（一次 O(V)）。
        """
        key = self._vocab_version
        if self._prefix_cache is None or self._prefix_cache_key != key:
            buckets = defaultdict(list)
            for t in self._vocab:
                buckets[t[:4]].append(t)
            self._prefix_cache = buckets
            self._prefix_cache_key = key
        return self._prefix_cache.get(prefix, [])

    def _bm25_score(self, term, doc_id):
        """Compute BM25 score contribution for a single term in a doc."""
        doc = self._docs[doc_id]
        tf = doc['term_tf'].get(term, 0)
        if tf == 0:
            return 0
        df = self._df.get(term, 0)
        if df == 0:
            return 0
        N = self._num_docs
        idf = math.log(1 + (N - df + 0.5) / (df + 0.5))
        tf_component = (tf * (BM25_K1 + 1)) / (tf + BM25_K1 * (1 - BM25_B + BM25_B * (doc['doc_len'] / max(self._avg_doc_len, 1))))
        return idf * tf_component

    def search(self, query, top_k=10):
        """Search the index using BM25 with multi-field weighting and fuzzy matching."""
        if not self._built:
            self.build()
        if self._num_docs == 0:
            return []

        # Tokenize query: split identifiers + stem
        query_tokens = _tokenize_simple(query)
        if not query_tokens:
            # Fallback: split on non-alphanumeric and lowercase
            query_tokens = [t.lower() for t in re.findall(r'[a-zA-Z0-9]+', query) if len(t) >= 2]

        if not query_tokens:
            # ★ 中文/自然语言查询：BM25 分词器无从下手，但向量检索不需要
            # 分词——整句直接编码。此前这里直接返回 []，语义检索对中文查询
            # 全盲（2026-09-24 评测实测）。
            return self._semantic_only_results(query, top_k)

        # Query expansion: fuzzy match each query term against vocab
        # 扩展结果按查询词元组缓存（agent 常重复相似查询）；词表一变即清空
        ck = tuple(sorted(query_tokens))
        expanded_terms = self._expansion_cache.get(ck)
        if expanded_terms is None:
            expanded_terms = {}  # term -> weight (original=1.0, fuzzy < 1.0)
            for qt in query_tokens:
                if qt in self._vocab:
                    expanded_terms[qt] = 1.0
                else:
                    # Try stem match —— 走前缀桶，不再全词表扫描（大库词表几十万）
                    found = False
                    for vt in self._prefix_bucket(qt[:4]):
                        if vt.startswith(qt[:4]) and _levenshtein(qt, vt, 2) <= 2:
                            expanded_terms[vt] = 0.7
                            found = True
                    if not found:
                        # Broader fuzzy search
                        fuzzy = _fuzzy_match(qt, self._vocab, max_dist=2)
                        for term, dist in fuzzy:
                            weight = 0.5 * (1 - dist / max(len(qt), 3))
                            if term not in expanded_terms or expanded_terms[term] < weight:
                                expanded_terms[term] = max(expanded_terms.get(term, 0), weight)
            if len(self._expansion_cache) >= _EXPANSION_CACHE_MAX:
                self._expansion_cache.clear()
            self._expansion_cache[ck] = expanded_terms

        if not expanded_terms:
            return []

        # BM25 打分 —— 按词遍历倒排表，只碰真实命中对。
        # 旧实现「候选 × 词」双重循环逐个调 _bm25_score：每个 miss 都付一次
        # 函数调用 + 两层 dict 访问（30 万 chunk、18 万候选 × 4 词实测 0.47s）。
        # 倒排表存的加权 tf 与 doc['term_tf'] 同源（_make_doc 写入），语义等价；
        # idf 每词只算一次而非每 (词,doc) 对算一次。
        N = self._num_docs
        avg_dl = max(self._avg_doc_len, 1)
        b_k1 = BM25_K1 * (1 - BM25_B)
        k1b = BM25_K1 * BM25_B
        acc = defaultdict(float)
        for term, weight in expanded_terms.items():
            postings = self._inverted.get(term)
            if not postings:
                continue
            df = self._df.get(term, 0)
            if df <= 0:
                continue
            idf = math.log(1 + (N - df + 0.5) / (df + 0.5))
            coef = weight * idf * (BM25_K1 + 1)
            docs = self._docs
            for did, tf in postings.items():
                if tf <= 0:
                    continue
                doc_len = docs[did]['doc_len']
                acc[did] += coef * tf / (tf + b_k1 + k1b * (doc_len / avg_dl))

        # 只在 bm25 头部做 boost：final = bm25_norm*0.85 + importance*0.15，
        # 池外文档的 final 上限 0.15（bm25_norm≈0 时），挤不进真实命中的头部。
        # 旧实现 18 万候选全量排序 + 全量 boost 遍历；候选少于池时行为完全一致。
        if not acc:
            return []
        if len(acc) <= _BOOST_POOL:
            scores = sorted(acc.items(), key=lambda x: x[1], reverse=True)
        else:
            scores = heapq.nlargest(_BOOST_POOL, acc.items(), key=lambda x: x[1])

        # Apply file importance boost (PageRank-style)
        # Blends BM25 score with dependency-graph importance
        # Formula: final_score = bm25_norm * (1 - alpha) + importance * alpha
        # alpha controls how much importance affects ranking (0 = pure BM25, 1 = pure importance)
        alpha = 0.15  # 15% importance boost — subtle but meaningful
        if self._file_importance and len(scores) > 1:
            max_bm25 = scores[0][1] if scores[0][1] > 0 else 1
            boosted = []
            for did, bm25_score in scores:
                doc = self._docs[did]
                file_path = doc['path']
                importance = self._file_importance.get(file_path, 0.3)  # default: slightly above min
                bm25_norm = bm25_score / max_bm25
                final_score = bm25_norm * (1 - alpha) + importance * alpha
                boosted.append((did, final_score))
            boosted.sort(key=lambda x: x[1], reverse=True)
            scores = boosted
            # Use the final boosted score for normalization in results

        # ── 语义向量融合 ──
        # BM25 只能匹配"字面出现过的词"，对"这个项目的鉴权在哪"这类问法无能为力；
        # 向量检索能召回同义/描述性命中。两者用 RRF 融合，取长补短。
        sem_scores = []
        if self._vectors:
            qvec = self._semantic_query(query)
            if qvec:
                sem_scores = self._semantic_scores(qvec, top_n=max(50, top_k * 5))

        if sem_scores:
            bm25_map = dict(scores)
            fused = self._rrf([scores[:200], sem_scores])
            ordered = [(did, fs) for did, fs in fused if did in self._docs]
            max_fused = ordered[0][1] if ordered and ordered[0][1] > 0 else 1
            results = []
            for did, fs in ordered[:top_k]:
                doc = self._docs[did]
                matched_terms = [t for t in expanded_terms if t in doc['term_tf']]
                results.append({
                    'path': doc['path'],
                    'start_line': doc['start_line'],
                    'num_lines': doc['num_lines'],
                    'score': round(fs / max_fused, 4),
                    'raw_score': round(bm25_map.get(did, 0.0), 2),
                    'semantic_score': round(dict(sem_scores).get(did, 0.0), 4),
                    'matched_terms': matched_terms[:10],
                    'preview': self._get_preview(doc, matched_terms),
                    'match_type': 'hybrid',
                })
            return results

        # Build results（纯 BM25 路径）
        results = []
        max_score = scores[0][1] if scores and scores[0][1] > 0 else 1
        for did, score in scores[:top_k]:
            if score <= 0:
                break
            doc = self._docs[did]
            # Collect matched terms for highlighting
            matched_terms = [t for t in expanded_terms if t in doc['term_tf']]
            preview = self._get_preview(doc, matched_terms)
            results.append({
                'path': doc['path'],
                'start_line': doc['start_line'],
                'num_lines': doc['num_lines'],
                'score': round(score / max_score, 4),  # Normalize to 0-1
                'raw_score': round(score, 2),
                'matched_terms': matched_terms[:10],
                'preview': preview,
                'match_type': 'bm25',
            })
        return results

    def _filter_short_chunks(self, sem_scores, keep):
        """过滤内容过短的语义候选（hubness 污染，见 _SEM_MIN_CHARS 注释）。

        已建索引里可能残留短块向量（门槛上线前建的），查询侧再挡一道就
        不用为了一次修复重建全库。逐个读盘核对内容，直到凑满 keep 个或
        候选取尽；文件已删/读失败的候选一并剔除。
        """
        out = []
        for did, s in sem_scores:
            doc = self._docs.get(did)
            if doc is None:
                continue
            text = self._read_doc_text(doc)
            if len("".join(text.split())) < _SEM_MIN_CHARS:
                continue
            out.append((did, s))
            if len(out) >= keep:
                break
        return out

    def _semantic_only_results(self, query, top_k):
        """纯语义检索结果（BM25 无 token 可用时）：整句编码 → 余弦 top-k。"""
        qvec = self._semantic_query(query)
        if not qvec:
            return []
        # 多取 3 倍候选再过滤，防止短块垃圾在 top-n 窗口里挤掉真结果
        sem_scores = self._semantic_scores(qvec, top_n=max(50, top_k * 5) * 3)
        if not sem_scores:
            return []
        sem_scores = self._filter_short_chunks(sem_scores, max(50, top_k * 5))
        if not sem_scores:
            return []
        max_s = sem_scores[0][1] if sem_scores[0][1] > 0 else 1
        results = []
        for did, s in sem_scores[:top_k]:
            doc = self._docs[did]
            results.append({
                'path': doc['path'],
                'start_line': doc['start_line'],
                'num_lines': doc['num_lines'],
                'score': round(s / max_s, 4),
                'raw_score': 0.0,
                'semantic_score': round(s, 4),
                'matched_terms': [],
                'preview': self._get_preview(doc),
                'match_type': 'semantic',
            })
        return results

    def _get_preview(self, doc, matched_terms=None):
        """Get a preview of the chunk with matched terms highlighted."""
        try:
            fp = os.path.join(self.project_dir, doc['path'])
            with open(fp, 'r', encoding='utf-8', errors='replace') as f:
                lines = f.readlines()
            start = doc['start_line'] - 1
            end = min(start + doc['num_lines'], len(lines))
            preview_lines = lines[start:end]
            preview = ''.join(preview_lines[:40])
            if len(preview) > 1000:
                preview = preview[:1000] + '...'
            return preview.strip()
        except Exception:
            return ''

    def truncation_info(self):
        """索引有没有被裁过、裁了多少 —— 任何一次裁剪都必须在这里查得到。

        存在的理由：检索结果"看着正常其实是残缺的"是最难发现的一类错误，
        模型会拿着不完整的证据下结论。宁可多报，不可静默。
        """
        return {
            'walk_truncated': bool(self._walk_truncated),
            'scan_truncated': bool(self._scan_truncated),
            'chunks_truncated': bool(self._chunks_truncated),
            'files_total': int(self._files_total),
            'files_kept': int(max(0, self._files_total - self._files_dropped)),
            'files_dropped': int(self._files_dropped),
            'max_files': int(self.max_files),
            'max_chunks': int(self.max_chunks),
            'scan_limit': int(self.scan_limit),
        }

    def stats(self):
        return {
            'built': self._built,
            'num_docs': self._num_docs,
            'num_files': len(self._file_mtimes),
            'build_time': round(self._build_time, 3),
            'vocab_size': len(self._vocab),
            'avg_doc_len': round(self._avg_doc_len, 1),
            'project_dir': self.project_dir,
            # 有向量时是 BM25 + 向量 + PageRank 三路融合，否则纯 BM25 + PageRank
            'algorithm': ('BM25 + Vector(RRF) + PageRank' if self._vectors
                          else 'BM25 + PageRank'),
            'vectors': {
                'count': len(self._vectors),
                'dim': self._emb_dim,
                'backend': self._emb_backend,
                'coverage': round(len(self._vectors) / self._num_docs, 3) if self._num_docs else 0,
            },
            'persisted': getattr(self, '_persisted', False),
            'truncation': self.truncation_info(),
            'dependency_graph': {
                'files_with_deps': len(self._file_deps),
                'total_deps': sum(len(d) for d in self._file_deps.values()),
                'important_files': sorted(
                    [(f, round(s, 4)) for f, s in self._file_importance.items()],
                    key=lambda x: x[1], reverse=True
                )[:10],
            } if self._file_importance else None,
        }

    # ──────────────────────────────────────────────
    # Persistent index storage
    # ──────────────────────────────────────────────

    def _index_path(self):
        """Get the path to the persisted index file."""
        return os.path.join(self.project_dir, ".agentstudio", "index", "code_index.pkl")

    def _meta_path(self):
        """meta 边车路径：KB 级 JSON，存指纹表，让新鲜度检查不用整读 pickle。"""
        return os.path.join(self.project_dir, ".agentstudio", "index", "code_index.meta.json")

    def _read_meta(self):
        """读 meta 边车；缺失/过期/损坏一律返回 None（调用方退回 legacy 路径）。

        过期判定：meta 里记了对应 pickle 的 mtime，对不上说明 pickle 比 meta 新
        （或 meta 是旧索引的）——这份指纹表不可信，宁可多付一次整读 pickle。
        """
        try:
            meta_path = self._meta_path()
            idx_path = self._index_path()
            if not os.path.isfile(meta_path) or not os.path.isfile(idx_path):
                return None
            with open(meta_path, "r", encoding="utf-8") as f:
                meta = json.load(f)
            if (meta.get("version") or 0) < 4:
                return None
            if abs(float(meta.get("pkl_mtime") or 0) - os.path.getmtime(idx_path)) > 1e-4:
                return None
            if not isinstance(meta.get("fingerprints"), dict):
                return None
            return meta
        except Exception:
            return None

    def _collect_file_fingerprints(self):
        """Walk the project and collect current file fingerprints (mtime, size).

        2026-09-24：walk 时用 scandir 顺路采集（_walk_files 置位
        _stats_collect），10 万文件从逐文件独立 os.stat（~8s）降到目录
        枚举顺路拿（~2s）。返回值语义与旧实现一致：仅预算裁剪后幸存文件。
        """
        self._stats_collect = True
        self._stats_stash = {}
        try:
            self._walk_files()
            return dict(self._stats_stash or {})
        finally:
            self._stats_collect = False
            self._stats_stash = None

    # 兼容旧调用名（探针/外部脚本可能还在用）
    def _collect_file_mtimes(self):
        return self._collect_file_fingerprints()

    def is_index_fresh(self):
        """Check if the persisted index is still valid (no files changed).

        优先读 meta 边车做比对（KB 级 JSON，微秒级）；meta 缺失/过期时
        退回老路 —— 整读 pickle 取 mtime 表（大库上这是秒级开销，只发生在
        "旧索引首次迁移"这一次）。
        """
        idx_path = self._index_path()
        if not os.path.isfile(idx_path):
            return False

        meta = self._read_meta()
        current_mtimes = self._collect_file_fingerprints()
        self._fp_cache = current_mtimes  # _try_incremental 同一 build 内复用
        if meta is not None:
            saved = meta.get("fingerprints") or {}
            if set(saved.keys()) != set(current_mtimes.keys()):
                return False
            for rel, fp in current_mtimes.items():
                if _norm_fingerprint(saved.get(rel)) != fp:
                    return False
            # ★ 账实核对：指纹新鲜 ≠ 库里有货。"记指纹、不建 chunk"型残缺
            # 纯指纹比对永远发现不了（2026-09-24 实测 73% 文件盲区）。
            # 判据见 _ledger_healthy（权威实现，共用）：no_content_files
            # 记录的是空/不可读文件的天然无 chunk，不算残缺。
            chunked = meta.get("chunked_files")
            if chunked is not None and not self._ledger_healthy(
                    chunked=chunked, total=len(saved),
                    no_content=meta.get("no_content_files"),
                    truncated=bool(meta.get("chunks_truncated"))):
                return False
            return True

        try:
            with open(idx_path, 'rb') as f:
                data = pickle.load(f)
            saved_mtimes = data.get('file_mtimes', {})
            if set(saved_mtimes.keys()) != set(current_mtimes.keys()):
                return False
            for rel, fp in current_mtimes.items():
                if _norm_fingerprint(saved_mtimes.get(rel)) != fp:
                    return False
            return True
        except Exception:
            return False

    def save_to_disk(self):
        """Save the current index to disk for persistence across sessions.

        原子写：先写到 .tmp，os.replace 改名，避免写一半崩溃留下坏 pickle
        （旧实现的直接 open('wb') 在掉电 / 进程被杀时会产出半截文件 → 下次
        load 失败 → 白付一次 200s 的全量重建）。
        """
        if not self._built:
            return False
        idx_path = self._index_path()
        tmp_path = idx_path + ".tmp"
        meta_path = self._meta_path()
        meta_tmp = meta_path + ".tmp"
        try:
            os.makedirs(os.path.dirname(idx_path), exist_ok=True)
            data = {
                'docs': self._docs,
                'inverted': {term: dict(postings) for term, postings in self._inverted.items()},
                'df': dict(self._df),
                'num_docs': self._num_docs,
                'avg_doc_len': self._avg_doc_len,
                'vocab': list(self._vocab),
                'file_mtimes': self._file_mtimes,
                'build_time': self._build_time,
                'file_deps': {k: list(v) for k, v in self._file_deps.items()},
                'file_reverse_deps': {k: list(v) for k, v in self._file_reverse_deps.items()},
                'file_importance': self._file_importance,
                # PageRank 原始向量：增量暖启动用（旧 pickle 缺此字段时按均匀起步兜底）
                'file_rank': self._last_rank,
                # 增量重建时新 doc 的 id 起点（旧索引缺此字段时用 max+1 兜底）
                'next_doc_id': self._next_doc_id,
                # ── 容量台账 ──
                # version 保持 3：旧索引只是缺这几个字段，load 时按"未截断"兜底
                # 即可，不必让所有人的索引失效重建。
                'files_total': self._files_total,
                'files_dropped': self._files_dropped,
                'walk_truncated': self._walk_truncated,
                'chunks_truncated': self._chunks_truncated,
                # ── v3：语义向量 ──
                'vectors': self._vectors,
                'emb_dim': self._emb_dim,
                'emb_backend': self._emb_backend,
                # ── v4：指纹升级 (mtime, size) ──
                # 旧 v3 pickle 里的 file_mtimes 还是纯 float mtime；load 时按
                # legacy 路径整读 pickle 做比对，写盘后下次就升级为 (mtime,size) + meta。
                'version': 4,
                # 预期无 chunk 的文件数（空/不可读文件）。账实核对用它区分
                # "天然无 chunk"与"预算截断/意外残缺"，缺字段按 legacy 保守处理。
                'no_content_files': self._no_content_files,
            }
            with open(tmp_path, 'wb') as f:
                pickle.dump(data, f, protocol=pickle.HIGHEST_PROTOCOL)
            os.replace(tmp_path, idx_path)
            # meta 边车：保存完 pickle 再写，否则 pkl_mtime 对不上会被 _read_meta 弃用
            meta = {
                "version": 4,
                "pkl_mtime": os.path.getmtime(idx_path),
                "fingerprints": {rel: list(fp) for rel, fp in self._file_mtimes.items()},
                "num_files": len(self._file_mtimes),
                # 账实核对项：指纹说这些文件被索引了，但 chunks 上限截断时
                # _make_doc 会"记指纹、不建 chunk"→ 账上有、库里没有。
                # 增量路径靠这个数发现残缺索引并转全量自愈（2026-09-24 探针实测：
                # 100k 仓库撞 30 万 chunks 上限后 73% 文件永远不被检索）。
                "chunked_files": len(set(d['path'] for d in self._docs.values())),
                # 与账实核对配套：True = chunked_files 少是"预算内已知截断"
                # （台账已吭声，视为最大努力，不自愈——否则预算不够的项目每次
                # build 都白付一次全量重建）；False 却账实不符 = 意外残缺，自愈。
                "chunks_truncated": bool(self._chunks_truncated),
                # 预期无 chunk 文件数（空/不可读）。健康判定：
                # chunked_files + no_content_files >= num_files 即账实相符。
                "no_content_files": self._no_content_files,
                # 多仓库管理面台账展示用（读 meta 即可，不必反序列化大 pickle）
                "vectors_count": len(self._vectors),
                "emb_backend": self._emb_backend,
            }
            with open(meta_tmp, "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False)
            os.replace(meta_tmp, meta_path)
            self._persisted = True
            return True
        except Exception:
            # 失败时把残留的 tmp 清掉，避免下次启动看到坏 .tmp
            for p in (tmp_path, meta_tmp):
                try:
                    if os.path.isfile(p):
                        os.remove(p)
                except OSError:
                    pass
            return False

    def load_from_disk(self):
        """Load index from disk. Returns True if successful, False otherwise."""
        idx_path = self._index_path()
        if not os.path.isfile(idx_path):
            return False
        try:
            with open(idx_path, 'rb') as f:
                data = pickle.load(f)
            version = data.get('version', 1)
            if version < 1 or version > 4:
                return False
            self._docs = data.get('docs', {})
            self._inverted = defaultdict(dict, data.get('inverted', {}))
            self._df = defaultdict(int, data.get('df', {}))
            self._num_docs = data.get('num_docs', 0)
            self._avg_doc_len = data.get('avg_doc_len', 0)
            self._vocab = set(data.get('vocab', []))
            self._file_mtimes = data.get('file_mtimes', {})
            # 词表被整体替换：搜索侧缓存失效（实例可能被 get_index 复用）
            self._vocab_version += 1
            self._expansion_cache = {}
            self._prefix_cache = None
            self._chunkless_files = set()
            self._build_time = data.get('build_time', 0)
            # path 倒排不在盘上（可从 docs 一遍导出），load 时重建 O(N)，
            # 换来增量重建删文件 O(该文件) —— 这笔账在 60k chunks 时差 3 个量级
            self._path_doc_ids = defaultdict(list)
            for did, d in self._docs.items():
                rel = d.get("path")
                if rel is not None:
                    self._path_doc_ids[rel].append(did)
            # Dependency graph (v2+)
            deps_raw = data.get('file_deps', {})
            self._file_deps = {k: set(v) for k, v in deps_raw.items()}
            rev_deps_raw = data.get('file_reverse_deps', {})
            self._file_reverse_deps = defaultdict(set, {
                k: set(v) for k, v in rev_deps_raw.items()
            })
            self._file_importance = data.get('file_importance', {})
            # PageRank 原始向量（暖启动；旧索引缺此字段时按均匀起步兜底）
            self._last_rank = data.get('file_rank')
            self._next_doc_id = data.get('next_doc_id',
                                         (max(self._docs.keys()) + 1) if self._docs else 0)
            # 语义向量（v3）。维度对不上（换过后端/模型）时丢弃，避免点积维度报错
            raw_vecs = data.get('vectors') or {}
            dim = int(data.get('emb_dim') or 0)
            if dim and raw_vecs:
                self._vectors = {k: v for k, v in raw_vecs.items()
                                 if isinstance(v, (list, tuple)) and len(v) == dim}
                self._emb_dim = dim
                self._emb_backend = data.get('emb_backend', '')
            else:
                self._vectors = {}
                self._emb_dim = 0
                self._emb_backend = ''
            self._bump_vec_version()
            # 容量台账：旧索引没有这几个字段，按"未截断"兜底（安全侧：宁可少报）
            self._files_total = int(data.get('files_total') or 0)
            self._files_dropped = int(data.get('files_dropped') or 0)
            self._walk_truncated = bool(data.get('walk_truncated') or self._files_dropped)
            self._chunks_truncated = bool(data.get('chunks_truncated'))
            # 磁盘上的索引本身也可能已超预算（比如上限后来被调小了）——
            # 这种"索引超预算"同样要记账，否则检索结果悄悄不全。
            if self._next_doc_id >= self.max_chunks:
                self._chunks_truncated = True
            self._built = True
            self._persisted = True
            # 预期无 chunk 文件数（旧 pickle 缺字段 = None → 账实核对走 legacy 保守分支）
            self._no_content_files = data.get('no_content_files', None)
            return True
        except Exception:
            return False


# ──────────────────────────────────────────────
# Module-level API
# ──────────────────────────────────────────────

_INDEX_CACHE = {}


def get_index(project_dir, max_files=None, config=None):
    key = os.path.abspath(project_dir)
    # 缓存 key 带上 max_files，避免换了上限却复用旧实例
    ck = (key, _resolve_int(max_files, DEFAULT_MAX_FILES))
    idx = _INDEX_CACHE.get(ck)
    if idx is None:
        idx = CodeIndex(key, max_files=max_files, config=config)
        _INDEX_CACHE[ck] = idx
    elif config:
        # 复用实例时也要更新配置快照，否则换了 embedding 设置不生效
        idx._config = config
        # 容量预算同样要跟着 config 走，否则改了 code_index_max_chunks 不生效
        _a = (config.get("agent") or {})
        idx.max_files = _resolve_int(
            max_files if max_files is not None else _a.get("code_index_max_files"),
            DEFAULT_MAX_FILES)
        idx.max_chunks = _resolve_int(_a.get("code_index_max_chunks"), DEFAULT_MAX_CHUNKS)
        idx.scan_limit = _resolve_int(_a.get("code_index_scan_limit"), DEFAULT_SCAN_LIMIT)
    return idx


def search_codebase(project_dir, query, top_k=10, max_files=None, config=None):
    idx = get_index(project_dir, max_files=max_files, config=config)
    return idx.search(query, top_k=top_k)


def get_stats(project_dir, max_files=None, config=None):
    idx = get_index(project_dir, max_files=max_files, config=config)
    return idx.stats()
