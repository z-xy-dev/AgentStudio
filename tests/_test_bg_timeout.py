"""回归：bg bash 任务硬超时（2026-09-19 根治：prod-build 类挂死子进程卡死整轮 turn）。

验证点：
1. 启动一个永远不退出的子进程（python -c "while True: time.sleep(1)"）
2. 用小 timeout（5s）注册到 BackgroundTaskManager
3. 确认 watcher 在 ~timeout 内把状态切到 "timeout" 并 taskkill
4. 验证子进程被实际杀掉（pid 消失）
5. 验证日志文件末尾有 [AgentStudio] 后台任务 ... 超时 标记
6. 验证 timeout=0 时不超时（跑 8s 后还活着）
7. 验证默认 timeout 通过 env var 生效
8. 源码留痕（grep 关键 pattern）
"""

import os
import sys
import time
import subprocess

# 让脚本可以独立运行：把项目根加进 path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _safe_kill(pid):
    """测试结束时清理可能残留的子进程，避免污染宿主机。"""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           capture_output=True, timeout=5)
        else:
            os.kill(pid, 9)
    except Exception:
        pass


def _proc_alive(pid):
    """判断进程是否还活着（Windows 用 tasklist，Unix 用 os.kill(pid, 0)）。"""
    try:
        if os.name == "nt":
            r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                               capture_output=True, timeout=5)
            return str(pid) in r.stdout.decode("utf-8", errors="replace")
        else:
            os.kill(pid, 0)
            return True
    except Exception:
        return False


def test_timeout_kills_hung_proc():
    """★ 主用例：挂死子进程在 timeout 内被强杀。"""
    from agent.tools.exec_cmd import BackgroundTaskManager, BG_DEFAULT_TIMEOUT

    mgr = BackgroundTaskManager.get()
    # 启动一个永远不退出的 python 进程（用 sleep loop 而不是 time.sleep(N)，防 sleep 被信号打断）
    if os.name == "nt":
        proc = subprocess.Popen(
            ["python", "-c", "import time\nwhile True:\n    time.sleep(1)"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    else:
        proc = subprocess.Popen(
            ["python", "-c", "import time\nwhile True:\n    time.sleep(1)"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            preexec_fn=os.setsid,
        )
    pid = proc.pid

    # 注册到 manager，timeout=5s
    import tempfile
    log_path = os.path.join(tempfile.gettempdir(), f"_test_bg_timeout_{pid}.log")
    open(log_path, "w").close()  # ensure exists
    task_id = f"bg-test-{pid:08x}"
    mgr.register(task_id, proc, "python -c ...", log_path, "/tmp", timeout=5)

    try:
        # 至少等 7s（timeout 5s + kill 缓冲）
        time.sleep(7)
        # 查 task 状态
        info = mgr.get_task(task_id)
        assert info is not None, f"task {task_id} 丢失"
        assert info["status"] == "timeout", \
            f"应该是 timeout，实际 {info['status']}（task={info}）"
        assert info["exit_code"] == -2, f"exit_code 应该是 -2，实际 {info['exit_code']}"
        assert info["ended_at"] is not None, "ended_at 没被填"
        # 子进程应该被杀
        alive = _proc_alive(pid)
        assert not alive, f"pid {pid} 应当被 taskkill 但还活着"
        # 日志末尾应有时长 > timeout 的事实
        with open(log_path, "rb") as f:
            tail = f.read().decode("utf-8", errors="replace")
        assert "[AgentStudio]" in tail and "超时" in tail, \
            f"日志应有时长/超时标记，实际 tail=\n{tail}"
        print(f"[OK] test_timeout_kills_hung_proc (pid={pid} → killed, status=timeout)")
    finally:
        _safe_kill(pid)
        try: os.unlink(log_path)
        except Exception: pass


def test_timeout_zero_means_no_timeout():
    """timeout=0 → 不超时；进程应至少在 8s 时还活着。"""
    from agent.tools.exec_cmd import BackgroundTaskManager

    mgr = BackgroundTaskManager.get()
    if os.name == "nt":
        proc = subprocess.Popen(
            ["python", "-c", "import time\nwhile True:\n    time.sleep(1)"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    else:
        proc = subprocess.Popen(
            ["python", "-c", "import time\nwhile True:\n    time.sleep(1)"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            preexec_fn=os.setsid,
        )
    pid = proc.pid
    import tempfile
    log_path = os.path.join(tempfile.gettempdir(), f"_test_bg_no_timeout_{pid}.log")
    open(log_path, "w").close()
    task_id = f"bg-test-no-{pid:08x}"
    mgr.register(task_id, proc, "python ...", log_path, "/tmp", timeout=0)  # 0 = no timeout

    try:
        time.sleep(8)
        info = mgr.get_task(task_id)
        assert info is not None
        assert info["status"] == "running", \
            f"timeout=0 时应当仍 running，实际 {info['status']}"
        assert _proc_alive(pid), f"timeout=0 但 pid {pid} 已被杀（不应超时）"
        print(f"[OK] test_timeout_zero_means_no_timeout (pid={pid} 仍 alive, status=running)")
    finally:
        _safe_kill(pid)
        try: os.unlink(log_path)
        except Exception: pass


def test_default_timeout_via_env():
    """AGENTSTUDIO_BG_TIMEOUT 环境变量能改变 BG_DEFAULT_TIMEOUT 默认值。"""
    import importlib
    saved = os.environ.get("AGENTSTUDIO_BG_TIMEOUT")
    try:
        os.environ["AGENTSTUDIO_BG_TIMEOUT"] = "123"
        # 重载模块以触发模块级常量重新求值
        import agent.tools.exec_cmd as ec
        importlib.reload(ec)
        assert ec.BG_DEFAULT_TIMEOUT == 123, \
            f"BG_DEFAULT_TIMEOUT={ec.BG_DEFAULT_TIMEOUT}, 期望 123"
        print(f"[OK] test_default_timeout_via_env (BG_DEFAULT_TIMEOUT={ec.BG_DEFAULT_TIMEOUT})")
    finally:
        if saved is None:
            os.environ.pop("AGENTSTUDIO_BG_TIMEOUT", None)
        else:
            os.environ["AGENTSTUDIO_BG_TIMEOUT"] = saved
        importlib.reload(ec)  # 还原


def test_registry_passes_background_timeout():
    """registry.execute() 会把 background_timeout 透传给 _bash_background。"""
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "agent", "tools", "registry.py"), "rb") as f:
        src = f.read().decode("utf-8")
    # 找 dispatch 段
    idx = src.find("if background:")
    assert idx > 0, "registry 缺 background 分支"
    snippet = src[idx:idx + 500]
    assert "background_timeout" in snippet, \
        "registry.execute 没把 background_timeout 透传给 _bash_background"
    print(f"[OK] test_registry_passes_background_timeout")


def test_watcher_uses_polling_not_blocking_wait():
    """watcher 不再调 proc.wait() 永久阻塞；改用 polling 循环。

    允许保留 kill 后的确认调用 `proc.wait(timeout=2)`（无害），但主要等待循环
    必须用 `proc.poll()` + 间隔循环，绝不能有「无 timeout 的 proc.wait()」。
    """
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "agent", "tools", "exec_cmd.py"), "rb") as f:
        src = f.read().decode("utf-8")
    idx = src.find("def _start_watcher")
    assert idx > 0
    end = src.find("\n    def ", idx + 1)
    body = src[idx:end]
    assert "proc.poll()" in body, "watcher 没改用 proc.poll()"
    # 剥掉注释行和 docstring，避免文档里说"修复了 proc.wait()"也被误判
    import re
    code_lines = []
    for line in body.split("\n"):
        stripped = line.lstrip()
        if stripped.startswith("#"):
            continue
        code_lines.append(line)
    code_only = "\n".join(code_lines)
    # 也去掉 docstring（"""...""" 块）
    code_only = re.sub(r'"""[\s\S]*?"""', '', code_only)
    bare_wait_calls = re.findall(r"proc\.wait\(\)", code_only)
    assert len(bare_wait_calls) == 0, \
        f"watcher 还在裸 proc.wait()（永久阻塞就是这个）:\n裸调用 {len(bare_wait_calls)} 处"
    assert "_kill_proc_tree" in code_only, "watcher 没调 _kill_proc_tree 强杀"
    print(f"[OK] test_watcher_uses_polling_not_blocking_wait (裸 wait 调用 0 处)")


if __name__ == "__main__":
    test_timeout_kills_hung_proc()
    test_timeout_zero_means_no_timeout()
    test_default_timeout_via_env()
    test_registry_passes_background_timeout()
    test_watcher_uses_polling_not_blocking_wait()
    print("\nALL PASS")