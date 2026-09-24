"""Tests for cold index build progress streaming (walk→read→tokenize→vectorize)."""
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from agent.codeindex import CodeIndex


def _make_project(files: dict):
    """Create a temp project with given {rel_path: content} files."""
    tmp = tempfile.mkdtemp()
    for rel, content in files.items():
        fp = os.path.join(tmp, rel)
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        with open(fp, "w", encoding="utf-8") as f:
            f.write(content)
    return tmp


def test_progress_callback_called():
    """build() with progress_cb should emit at least walk/read/tokenize/done."""
    tmp = _make_project({
        "main.py": "import os\n\ndef hello():\n    print('hello')\n",
        "utils.py": "def add(a, b):\n    return a + b\n",
    })
    idx = CodeIndex(tmp)
    messages = []
    idx.build(progress_cb=lambda msg: messages.append(msg))
    assert idx._built, "index should be built"
    assert len(messages) >= 3, f"expected >=3 progress messages, got {messages}"
    joined = " | ".join(messages)
    assert "walk" in joined.lower(), f"walk stage missing in: {joined}"
    assert "分词完成" in joined or "分词进度" in joined, f"tokenize stage missing in: {joined}"
    assert "索引构建完成" in joined, f"completion message missing in: {joined}"


def test_progress_callback_none_safe():
    """build() without progress_cb should not crash."""
    tmp = _make_project({"a.py": "x = 1\n"})
    idx = CodeIndex(tmp)
    idx.build()  # no progress_cb
    assert idx._built


def test_progress_messages_content():
    """Each progress message should be a non-empty string."""
    tmp = _make_project({
        f"file_{i}.py": f"def func_{i}():\n    return {i}\n"
        for i in range(5)
    })
    idx = CodeIndex(tmp)
    messages = []
    idx.build(progress_cb=lambda msg: messages.append(msg))
    for msg in messages:
        assert isinstance(msg, str) and len(msg) > 0, f"bad message: {msg!r}"


def test_progress_includes_file_count():
    """walk progress should mention the number of files found."""
    tmp = _make_project({
        f"mod_{i}.py": f"x_{i} = {i}\n"
        for i in range(3)
    })
    idx = CodeIndex(tmp)
    messages = []
    idx.build(progress_cb=lambda msg: messages.append(msg))
    walk_msgs = [m for m in messages if "walk" in m.lower()]
    assert walk_msgs, f"no walk message in {messages}"
    assert "3" in walk_msgs[0], f"walk msg should mention 3 files: {walk_msgs[0]}"


def test_build_signature_accepts_progress_cb():
    """build() method must accept progress_cb keyword argument."""
    import inspect
    sig = inspect.signature(CodeIndex.build)
    assert "progress_cb" in sig.parameters, f"build() missing progress_cb param: {sig}"


def test_build_vectors_accepts_progress_cb():
    """_build_vectors() must accept progress_cb keyword argument."""
    import inspect
    sig = inspect.signature(CodeIndex._build_vectors)
    assert "progress_cb" in sig.parameters, f"_build_vectors() missing progress_cb param: {sig}"
