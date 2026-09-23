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
from .ignore import load_ignore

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
    def _should_index(self, filepath):
        ext = os.path.splitext(filepath)[1].lower()
        return ext in INDEXABLE_EXT

    def _walk_files(self):
        is_ignored = load_ignore(self.project_dir)
        files = []
        for root, dirs, fnames in os.walk(self.project_dir):
            rel_root = os.path.relpath(root, self.project_dir)
            if rel_root != '.' and is_ignored(rel_root.replace('\\', '/')):
                dirs[:] = []
                continue
            dirs[:] = [d for d in dirs if not is_ignored(
                os.path.relpath(os.path.join(root, d), self.project_dir).replace('\\', '/'))]
            for fn in fnames:
                fp = os.path.join(root, fn)
                rel = os.path.relpath(fp, self.project_dir).replace('\\', '/')
                if is_ignored(rel) or not self._should_index(fp):
                    continue
                files.append((fp, rel))
            # 只在扫描阶段撞上限时才停。这一档比索引预算高得多，目的是
            # "先摸清全貌再决定留谁"，而不是像旧实现那样"遍历到哪算哪"——
            # 后者会按目录遍历顺序把整个子目录砍掉，且毫无提示。
            if len(files) >= self.scan_limit:
                self._scan_truncated = True
                break
        self._files_total = len(files)
        if len(files) > self.max_files:
            files.sort(key=lambda item: (-_file_priority(item[1]), item[1]))
            files = files[:self.max_files]
        self._files_dropped = max(0, self._files_total - len(files))
        self._walk_truncated = bool(self._files_dropped or self._scan_truncated)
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

    def _compute_file_importance(self, damping=0.85, iterations=20):
        """Compute PageRank-style importance score for each file.

        Files that are imported by many other files get higher importance.
        Used to boost search results for "core" files.
        """
        all_files = set(self._file_deps.keys()) | set(self._file_reverse_deps.keys())
        if not all_files:
            return

        n = len(all_files)
        # Initialize: every file gets equal rank
        rank = {f: 1.0 / n for f in all_files}

        for _ in range(iterations):
            new_rank = {}
            for f in all_files:
                # Base rank from damping factor
                rank_sum = (1 - damping) / n
                # Add contributions from files that link TO this file (reverse deps)
                for src in self._file_reverse_deps.get(f, set()):
                    out_degree = len(self._file_deps.get(src, set()))
                    if out_degree > 0:
                        rank_sum += damping * rank[src] / out_degree
                new_rank[f] = rank_sum
            # Check convergence
            max_diff = max(abs(new_rank[f] - rank[f]) for f in all_files)
            rank = new_rank
            if max_diff < 1e-6:
                break

        # Normalize to 0-1 range
        if rank:
            max_r = max(rank.values())
            min_r = min(rank.values())
            spread = max_r - min_r
            if spread > 0:
                self._file_importance = {
                    f: (r - min_r) / spread for f, r in rank.items()
                }
            else:
                self._file_importance = {f: 0.5 for f in rank}

    def build(self, force=False):
        """Build / refresh the index, with persistent cache + incremental update.

        force=True 时强制全量重建。否则：
          1) 索引仍新鲜 → 直接加载；
          2) 只有少量文件变动 → 增量重建（只重索引变动的文件）；
          3) 变动过大 → 全量重建。
        """
        with self._build_lock:
            self._build_impl(force=force)

    def _build_impl(self, force=False):
        if not force and self.is_index_fresh():
            if self.load_from_disk():
                return

        if not force and self._try_incremental():
            return

        self._full_build()

    # ──────────────────────────────────────────────
    # 增量重建
    # ──────────────────────────────────────────────

    def _remove_file_docs(self, rel):
        """移除某个文件的所有 chunk，并同步倒排表 / df / vocab。"""
        dead = [did for did, d in self._docs.items() if d.get("path") == rel]
        for did in dead:
            doc = self._docs.pop(did, None)
            # 向量必须跟着 doc 一起删，否则会留下指向不存在 chunk 的孤儿向量
            self._vectors.pop(did, None)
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
        return len(dead)

    def _add_file_chunks(self, rel, content, pending=None):
        """把一个文件切块并写入索引，返回新增的 chunk 数。

        pending: 可选列表，收集 (doc_id, chunk_text) 供后续批量向量化。
        之所以不在这里直接调 embedding API：逐条请求会把建索引拖到几十秒，
        攒批后一次请求能省掉几乎全部的网络往返。
        """
        added = 0
        chunks = _split_into_chunks(content)
        for ci, chunk in enumerate(chunks):
            start_line = sum(chunks[j].count("\n") + 1 for j in range(ci)) + 1
            tokens_with_fields = _tokenize_with_fields(chunk)
            if not tokens_with_fields:
                continue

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
                "chunk_idx": ci,
                "start_line": start_line,
                "num_lines": chunk.count("\n") + 1,
                "field_tokens": {f: dict(tfs) for f, tfs in field_tokens.items()},
                "term_tf": dict(term_weighted_tf),
                "doc_len": doc_len,
                "size": len(chunk),
            }
            for term, tf in term_weighted_tf.items():
                self._inverted[term][doc_id] = tf
                self._df[term] += 1
                self._vocab.add(term)

            if pending is not None:
                pending.append((doc_id, chunk))

            self._next_doc_id += 1
            added += 1
            if self._next_doc_id >= self.max_chunks:
                self._chunks_truncated = True
                break
        return added

    # ──────────────────────────────────────────────
    # 语义向量（可选层，失败自动回退 BM25）
    # ──────────────────────────────────────────────

    def _build_vectors(self, pending, force=False):
        """把 pending 里的 (doc_id, text) 批量编码成向量并写入索引。

        没有任何可用 embedding 后端时静默返回，检索保持纯 BM25。
        """
        if not pending:
            return 0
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
            return 0

        limit = int((cfg.get("agent") or {}).get("embedding_max_chunks", 2000))
        todo = pending[:limit]
        texts = [t for _, t in todo]
        try:
            vecs = backend.encode(texts)
        except Exception:
            return 0
        if not vecs or len(vecs) != len(todo):
            return 0

        # 维度变了（换后端 / 换模型）→ 旧向量全部作废，否则点积维度对不上
        dim = len(vecs[0]) if vecs and vecs[0] else 0
        if dim and self._emb_dim and dim != self._emb_dim:
            self._vectors = {}
        if dim:
            self._emb_dim = dim

        n = 0
        for (did, _), v in zip(todo, vecs):
            if not v:
                continue
            self._vectors[did] = _emb._normalize(v)
            n += 1
        self._emb_backend = backend.name
        return n

    def _semantic_scores(self, qvec, top_n=50):
        """返回按余弦相似度排序的 [(doc_id, score)]。"""
        if not qvec or not self._vectors:
            return []
        ids = list(self._vectors.keys())
        try:
            import numpy as np
            mat = np.asarray([self._vectors[i] for i in ids], dtype=np.float32)
            q = np.asarray(qvec, dtype=np.float32)
            sims = mat @ q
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
        """把查询编码成向量；不可用返回 None。"""
        if not self._vectors:
            return None
        try:
            from . import embeddings as _emb
            backend = _emb.get_backend(self._config)
            if backend is None:
                return None
            vecs = backend.encode([query])
            if not vecs or not vecs[0]:
                return None
            return _emb._normalize(vecs[0])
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
        self._compute_file_importance()

    def _try_incremental(self):
        """尝试增量重建。成功返回 True；条件不满足返回 False（调用方会转全量）。"""
        idx_path = self._index_path()
        if not os.path.isfile(idx_path):
            return False
        try:
            with open(idx_path, "rb") as f:
                data = pickle.load(f)
        except Exception:
            return False
        # v2 起才含依赖图、v3 起含语义向量，低于 v2 的旧索引字段可能对不上
        if (data.get("version") or 0) < 2 or not data.get("file_mtimes"):
            return False

        current_mtimes = self._collect_file_mtimes()
        saved_mtimes = data.get("file_mtimes", {})
        changed = {rel for rel, mt in current_mtimes.items() if saved_mtimes.get(rel) != mt}
        removed = set(saved_mtimes) - set(current_mtimes)
        if not changed and not removed:
            return False  # 完全新鲜的情况 is_index_fresh 已处理
        if (len(changed) + len(removed) > INCREMENTAL_MAX_CHANGE_FILES
                or len(changed) + len(removed) > max(1, len(current_mtimes) * INCREMENTAL_MAX_CHANGE_RATIO)):
            return False

        # 先把旧索引读进内存，再在上面做增删
        if not self.load_from_disk():
            return False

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
        # 只给新增 chunk 补向量，未变动的 chunk 沿用已缓存的向量
        self._build_vectors(pending)

        self._recompute_avg_doc_len()
        self._update_dependency_graph(set(changed_contents.keys()), removed, all_rels, changed_contents)
        self._built = True
        self._build_time = time.time() - t0
        self.save_to_disk()
        return True

    def _full_build(self):
        """从零全量重建（原 build 的逻辑）。"""
        t0 = time.time()
        self._docs = {}
        self._inverted = defaultdict(dict)
        self._df = defaultdict(int)
        self._num_docs = 0
        self._avg_doc_len = 0
        self._vocab = set()
        self._file_mtimes = {}
        self._next_doc_id = 0
        self._persisted = False

        files = self._walk_files()

        # Phase 1: collect file-level imports to build the dependency graph
        file_contents = {}  # rel -> content
        for fp, rel in files:
            try:
                mtime = os.path.getmtime(fp)
                self._file_mtimes[rel] = mtime
                with open(fp, 'r', encoding='utf-8', errors='replace') as f:
                    content = f.read()
                if content.strip():
                    file_contents[rel] = content
            except Exception:
                continue

        # Build dependency graph from imports
        self._build_dependency_graph(file_contents)

        # Phase 2: index each file's content into chunks
        pending = []
        self._vectors = {}
        for rel, content in file_contents.items():
            self._add_file_chunks(rel, content, pending=pending)
            if self._next_doc_id >= self.max_chunks:
                self._chunks_truncated = True
                break

        # Phase 3: 语义向量（可选；无后端时内部直接返回，不拖慢建索引）
        nvec = self._build_vectors(pending, force=True)
        if nvec:
            self._build_time = time.time() - t0

        self._recompute_avg_doc_len()
        self._built = True
        self._build_time = time.time() - t0

        # Compute file importance via PageRank on the dependency graph
        self._compute_file_importance()

        # Auto-save to disk for next time
        self.save_to_disk()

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
            return []

        # Query expansion: fuzzy match each query term against vocab
        expanded_terms = {}  # term -> weight (original=1.0, fuzzy < 1.0)
        for qt in query_tokens:
            if qt in self._vocab:
                expanded_terms[qt] = 1.0
            else:
                # Try stem match
                found = False
                for vt in self._vocab:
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

        if not expanded_terms:
            return []

        # Find candidate docs
        candidate_ids = set()
        for term in expanded_terms:
            candidate_ids.update(self._inverted.get(term, {}).keys())
        if not candidate_ids:
            return []

        # BM25 scoring
        scores = []
        for did in candidate_ids:
            score = 0
            for term, weight in expanded_terms.items():
                score += weight * self._bm25_score(term, did)
            scores.append((did, score))

        scores.sort(key=lambda x: x[1], reverse=True)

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
                boosted.append((did, final_score, bm25_score, importance))
            boosted.sort(key=lambda x: x[1], reverse=True)
            scores = [(did, fs) for did, fs, _, _ in boosted]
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

    def _collect_file_mtimes(self):
        """Walk the project and collect current file mtimes."""
        files = self._walk_files()
        mtimes = {}
        for fp, rel in files:
            try:
                mtimes[rel] = os.path.getmtime(fp)
            except Exception:
                continue
        return mtimes

    def is_index_fresh(self):
        """Check if the persisted index is still valid (no files changed).

        Returns True if the index matches current file state, False if rebuild needed.
        """
        idx_path = self._index_path()
        if not os.path.isfile(idx_path):
            return False
        current_mtimes = self._collect_file_mtimes()
        try:
            with open(idx_path, 'rb') as f:
                data = pickle.load(f)
            saved_mtimes = data.get('file_mtimes', {})
            if set(saved_mtimes.keys()) != set(current_mtimes.keys()):
                return False
            for rel, mtime in current_mtimes.items():
                if saved_mtimes.get(rel) != mtime:
                    return False
            return True
        except Exception:
            return False

    def save_to_disk(self):
        """Save the current index to disk for persistence across sessions."""
        if not self._built:
            return False
        idx_path = self._index_path()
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
                'version': 3,
            }
            with open(idx_path, 'wb') as f:
                pickle.dump(data, f, protocol=pickle.HIGHEST_PROTOCOL)
            self._persisted = True
            return True
        except Exception:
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
            if version < 1 or version > 3:
                return False
            self._docs = data.get('docs', {})
            self._inverted = defaultdict(dict, data.get('inverted', {}))
            self._df = defaultdict(int, data.get('df', {}))
            self._num_docs = data.get('num_docs', 0)
            self._avg_doc_len = data.get('avg_doc_len', 0)
            self._vocab = set(data.get('vocab', []))
            self._file_mtimes = data.get('file_mtimes', {})
            self._build_time = data.get('build_time', 0)
            # Dependency graph (v2+)
            deps_raw = data.get('file_deps', {})
            self._file_deps = {k: set(v) for k, v in deps_raw.items()}
            rev_deps_raw = data.get('file_reverse_deps', {})
            self._file_reverse_deps = defaultdict(set, {
                k: set(v) for k, v in rev_deps_raw.items()
            })
            self._file_importance = data.get('file_importance', {})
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
