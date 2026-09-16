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
                     "dist", "build", ".next", ".nuxt", "target", "out"}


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
                        patterns.append(line)
            except Exception:
                pass
    # pre-split dir-only and glob patterns
    dir_names = set(DEFAULT_DIR_RULES)
    globs = [p for p in patterns if not p.endswith("/") or True]

    def is_ignored(rel_path):
        parts = rel_path.split(os.sep)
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
        return False

    return is_ignored
