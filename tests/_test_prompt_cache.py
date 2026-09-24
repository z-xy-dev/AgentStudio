"""缓存前缀稳定化测试：验证 tree/memory/decisions 缓存 + 提示结构。

验证：
1. _cached_tree：目录没变时第二次调用返回缓存值
2. _cached_tree：文件增删后签名变化，重新计算
3. _cached_memory_prompt：记忆文件没变时返回缓存
4. _cached_decisions_prompt：决策文件没变时返回缓存
5. build_system_prompt：稳定前缀不变（两次调用前半部分相同）
6. tree 和 repo_map 在提示末尾（不在中间）
"""
import sys, os, tempfile, shutil, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import context


def _make_temp_project():
    d = tempfile.mkdtemp(prefix="_prompt_cache_test_")
    os.makedirs(os.path.join(d, ".agentstudio", "memory"), exist_ok=True)
    os.makedirs(os.path.join(d, ".agentstudio", "skills"), exist_ok=True)
    # Create some files for tree
    with open(os.path.join(d, "main.py"), "w") as f:
        f.write("print('hello')")
    with open(os.path.join(d, "utils.py"), "w") as f:
        f.write("# utils")
    os.makedirs(os.path.join(d, "tests"), exist_ok=True)
    with open(os.path.join(d, "tests", "test_main.py"), "w") as f:
        f.write("# test")
    return d


def test_tree_cache_hit():
    """目录没变时第二次调用返回缓存值。"""
    d = _make_temp_project()
    try:
        context._prompt_cache.clear()
        t1 = context._cached_tree(d)
        t2 = context._cached_tree(d)
        assert t1 == t2, "目录没变，两次应相同"
        assert t1 is t2, "应返回同一缓存对象"
    finally:
        shutil.rmtree(d, ignore_errors=True)

def test_tree_cache_miss_on_change():
    """文件增删后签名变化，重新计算。"""
    d = _make_temp_project()
    try:
        context._prompt_cache.clear()
        t1 = context._cached_tree(d)
        # Add a new file
        with open(os.path.join(d, "new_file.py"), "w") as f:
            f.write("# new")
        time.sleep(0.1)  # ensure mtime changes
        t2 = context._cached_tree(d)
        assert t1 != t2, "新增文件后 tree 应变化"
        assert "new_file.py" in t2
    finally:
        shutil.rmtree(d, ignore_errors=True)

def test_tree_cache_miss_on_delete():
    """文件删除后签名变化。"""
    d = _make_temp_project()
    try:
        context._prompt_cache.clear()
        t1 = context._cached_tree(d)
        os.remove(os.path.join(d, "utils.py"))
        time.sleep(0.1)
        t2 = context._cached_tree(d)
        assert t1 != t2, "删除文件后 tree 应变化"
        assert "utils.py" not in t2
    finally:
        shutil.rmtree(d, ignore_errors=True)

def test_memory_cache_hit():
    """记忆文件没变时返回缓存。"""
    d = _make_temp_project()
    try:
        context._prompt_cache.clear()
        # Create a memory file (actual path: .agentstudio/memory.md)
        mem_file = os.path.join(d, ".agentstudio", "memory.md")
        with open(mem_file, "w") as f:
            f.write("# Tech Stack\n- Python")
        m1 = context._cached_memory_prompt(d)
        m2 = context._cached_memory_prompt(d)
        assert m1 == m2, "记忆没变，两次应相同"
    finally:
        shutil.rmtree(d, ignore_errors=True)

def test_memory_cache_miss_on_change():
    """记忆文件变化后重新计算。"""
    d = _make_temp_project()
    try:
        context._prompt_cache.clear()
        mem_file = os.path.join(d, ".agentstudio", "memory.md")
        with open(mem_file, "w") as f:
            f.write("# Tech Stack\n- Python")
        m1 = context._cached_memory_prompt(d)
        # Modify memory file
        time.sleep(0.2)
        with open(mem_file, "w") as f:
            f.write("# Tech Stack\n- Python\n- JavaScript")
        m2 = context._cached_memory_prompt(d)
        assert m1 != m2, "记忆变化后应重新计算"
        assert "JavaScript" in m2
    finally:
        shutil.rmtree(d, ignore_errors=True)

def test_decisions_cache_hit():
    """决策文件没变时返回缓存。"""
    d = _make_temp_project()
    try:
        context._prompt_cache.clear()
        dec_path = os.path.join(d, ".agentstudio", "decisions.json")
        with open(dec_path, "w") as f:
            f.write('{"decisions": []}')
        d1 = context._cached_decisions_prompt(d)
        d2 = context._cached_decisions_prompt(d)
        assert d1 == d2, "决策没变，两次应相同"
    finally:
        shutil.rmtree(d, ignore_errors=True)

def test_system_prompt_stable_prefix():
    """build_system_prompt 的稳定前缀在两次调用间不变。"""
    d = _make_temp_project()
    try:
        context._prompt_cache.clear()
        config = {"models": [{"id": "test", "api_key": "x", "base_url": "http://x"}]}
        p1 = context.build_system_prompt(d, config)
        # 立即再调一次（目录/记忆都没变）
        p2 = context.build_system_prompt(d, config)
        # 前半部分（到子Agent委派为止）应完全相同
        marker = "【以下为易变内容"
        idx1 = p1.index(marker)
        idx2 = p2.index(marker)
        prefix1 = p1[:idx1]
        prefix2 = p2[:idx2]
        assert prefix1 == prefix2, "稳定前缀应完全相同"
    finally:
        shutil.rmtree(d, ignore_errors=True)

def test_volatile_section_at_end():
    """tree 和 repo_map 应在提示末尾（易变区），不在中间。"""
    d = _make_temp_project()
    try:
        context._prompt_cache.clear()
        config = {"models": [{"id": "test", "api_key": "x", "base_url": "http://x"}]}
        prompt = context.build_system_prompt(d, config)
        # 易变标记应该在子Agent委派之后
        agents_idx = prompt.index("【子 Agent 委派】")
        volatile_idx = prompt.index("【以下为易变内容")
        tree_idx = prompt.index("【项目结构概览】")
        assert volatile_idx > agents_idx, "易变区应在子Agent之后"
        assert tree_idx > volatile_idx, "tree 应在易变区内"
    finally:
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    passed = 0
    for t in tests:
        try:
            t()
            passed += 1
            print(f"  ✓ {t.__name__}")
        except Exception as e:
            print(f"  ✗ {t.__name__}: {e}")
    print(f"\n{passed}/{len(tests)} passed")
    sys.exit(0 if passed == len(tests) else 1)
