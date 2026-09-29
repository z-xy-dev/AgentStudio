"""AgentStudio agent tools - exec_cmd."""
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
import shlex
import threading
from collections import OrderedDict

from .. import providers
from ..ignore import load_ignore
from .helpers import (
    _tool_log,
    _smart_decode,
    _strip_ansi,
    _extract_preview_url,
)


# ══════════════════════════════════════════════════════════════════
# Bash 是唯一一条「完全绕开 fs_access」的读取路径（2026-09-23 收口）
# ──────────────────────────────────────────────────────────────────
# Read/Grep/Edit/Glob/CodeReview 全都经过 `fs_access.resolve_path`，
# 但 Bash 是**起一个子进程跑 shell** —— 它压根不认识 fs_access：
#
#     cat .env                      → 密钥直接进上下文
#     type .env                     → （Windows）同上
#     python -c "print(open('.env').read())"  → 同上，且**无法靠解析命令拦住**
#
# 所以这里做两层，各管一半：
#   ① **命令侧**：读取类动词 + 显式文件路径 → 过一遍 `check_sensitive_path`
#      （和 Read 工具同一判据，保持一致：点名 .env 就该被拒绝）
#   ② **结果侧**（`redact_output_secrets`）：不看怎么读的，只看输出里有没有
#      已知真值 —— 这条能兜住 ① 拦不住的所有写法
#
# ★ ① 的边界要诚实写在注释里：`grep -r x .` 这种"给目录不给文件名"的命令
#   拦不住（歧义太大，误伤风险高于收益），靠 ② 兜。这是**有意识的取舍**。
# ★ ① 只拦"读取"动词，不拦 `rm .env` / `echo x > .env`：那些是修改/删除，
#   不属于"内容泄漏"，由权限流程管（且 EGFR 等已有 popup 逻辑）。

# 读取类动词：其后的非 flag token 基本必然是**文件路径**
_READ_VERBS = {
    "cat", "less", "more", "head", "tail", "type", "bat", "batcat",
    "get-content", "gc",            # PowerShell
    "sed", "awk",                    # 常见但也可能带脚本；只取文件 operand
    "source", ".",
}

# 会被当成路径误判的东西：选项、数字、重定向目标前的符号
_FLAG_PREFIXES = ("-", "/")


def _split_simple_commands(command):
    """把复合命令拆成「简单命令」列表（按 shell 分隔符，不处理引号内的情形）。"""
    try:
        parts = re.split(r"(?:&&|\|\||;|\||\n)", str(command or ""))
    except Exception:
        parts = [str(command or "")]
    return [p.strip() for p in parts if p and p.strip()]


def _read_verb_paths(command):
    """从命令里抽出「读取动词后面跟着的候选文件路径」。

    保守到宁可漏拦也不误伤：① 只认 `_READ_VERBS` 里的动词；② 只取动词之后
    的 token 直到遇到重定向符号；③ 丢掉 flag（`--xxx` / `-x`）；④ 含有
    shell 元字符（`* ? $ \` ( )`）的丢掉 —— glob 结果与路径闸口径不一致，
    交给 Glob 工具那边管。
    """
    out = []
    for simple in _split_simple_commands(command):
        # 重定向后的 token 不再当作读取对象
        for redir in (">>", ">", "<"):
            simple = simple.split(redir)[0]
        try:
            tokens = shlex.split(simple)
        except Exception:
            tokens = simple.split()
        if not tokens:
            continue
        for i, tok in enumerate(tokens):
            verb = tok.rsplit("\\", 1)[-1].rsplit("/", 1)[-1].lower()
            if verb not in _READ_VERBS:
                continue
            for follow in tokens[i + 1:]:
                f = follow.strip()
                if not f or f.startswith(_FLAG_PREFIXES):
                    continue
                if any(ch in f for ch in "*?$`(){}[]<>|&;"):
                    break
                out.append(f)
            # ★ 取**动词之后所有**非 flag token，而不是紧跟的第一个：
            #   `head -n 5 .env` 的第一个非 flag token 是 `5`（`-n` 的取值），
            #   只取一个就会把真正的路径漏掉（实测踩到）。
            #   多取几个的代价很低 —— 普通文件名不会命中敏感闸。
    return out


def _sensitive_read_in_command(command, project_dir):
    """命令里是否点名了敏感文件。返回错误文案或 None（放行）。"""
    try:
        if os.environ.get("AGENTSTUDIO_FS_ALLOW_SENSITIVE") == "1":
            return None
        from .. import fs_access
        cand = _read_verb_paths(command)
        if not cand:
            return None
        for c in cand:
            # 必须是"看起来像路径"的东西：含分隔符或扩展名或点开头的隐藏文件
            if not ("/" in c or "\\" in c or "." in c):
                continue
            # ★ 不能走 `resolve_path` 再靠 err 判断（2026-09-23 实测踩到）：
            #   `resolve_path` 对"不在白名单"和"命中敏感闸"**返回同一种形态**
            #   （都是 err 非空），写成 `if err: continue` 就把**被敏感闸拦下的
            #   那条也当成"不归我管"跳过了** —— 结果 `cat .env` 完全放行、
            #   路径抽取逻辑明明是对的却不起作用。
            #   正确做法：自己拼绝对路径，然后**只问 check_sensitive_path**。
            #   目录白名单不是这条防线要管的事（Bash 本来就能访问白名单外的
            #   路径），这里唯一的职责是"敏感文件内容不许进上下文"。
            if os.path.isabs(c):
                resolved = os.path.normpath(c)
            else:
                resolved = os.path.normpath(os.path.join(project_dir, c))
            blocked, why = fs_access.check_sensitive_path(resolved)
            if blocked:
                return (f"[Bash] 访问被拒绝：{why}。\n"
                        f"这条命令读取的内容会直接进入 AI 上下文，因此拒绝执行；"
                        f"换 cat/type/python 等任何写法都一样读不到，请不要反复重试。\n"
                        f"如果确实需要里面的配置项，请让用户自己填到项目配置里。")
    except Exception:
        # 判断出错时放行：不能因为一次解析异常让所有 Bash 都用不了
        return None
    return None


def _finalize_bash_text(text, project_dir):
    """子进程输出进模型前的最后一道脱敏。失败则原样返回（不阻断）。"""
    try:
        from .. import fs_access
        masked, n = fs_access.redact_output_secrets(text, project_dir)
        if n:
            masked = (f"[已对输出中 {n} 处凭据/密钥做脱敏：值显示为前6+后4位，"
                      f"不使用真值]\n\n") + masked
        return masked
    except Exception:
        return text

# ── 睡眠式等待闸（2026-09-25 根治）────────────────────────────────────────
#   实测（主人反馈"没完成任务就停了"）：AI 拿 `ping -n 200 127.0.0.1 >nul`
#   当 sleep 等后台日志，一睡 3 分 21 秒。两个硬伤：
#     ① 界面静止 3 分钟——轮次不推进 → 后端心跳不发（只在 turn%12 边界发）
#        → 用户无法区分"在等"和"死了"；
#     ② 睡醒还得再调一次命令看结果，白烧一整轮（这次睡完退出码还是 1）。
#   本质上它在"轮询等待"，而这有正当做法，所以≥30 秒的睡眠一律拒绝执行，
#   并把正确做法直接回给模型（提示词会被忽略，闸不会）。
#
#   ★ 只认真正的睡眠惯用法，两个刻意的边界：
#     - `timeout N cmd` 是"限时运行命令"，不是睡眠，**绝不拦**（否则误伤）；
#     - `ping -n 3` 是测连通性，靠阈值放行 —— 不猜不确定之事。
SLEEP_GUARD_MIN_SEC = int(os.environ.get("AGENTSTUDIO_SLEEP_GUARD_MIN_SEC", "30"))

_SLEEP_WAIT_PATTERNS = (
    re.compile(r"ping\s+-\w*\s*n\s+(\d+)", re.I),
    re.compile(r"(?:^|[&|;\s])sleep\s+(\d+)", re.I),
    re.compile(r"Start-Sleep\s+(?:-Seconds\s+|-s\s+)?(\d+)", re.I),
)

def sleep_wait_in_command(command):
    """命令里"凑合睡眠等待"的秒数；不是睡眠（或低于阈值）返回 0。"""
    try:
        s = str(command or "")
        for pat in _SLEEP_WAIT_PATTERNS:
            m = pat.search(s)
            if not m:
                continue
            try:
                n = int(m.group(1))
            except Exception:
                continue
            if n >= SLEEP_GUARD_MIN_SEC:
                return n
    except Exception:
        return 0
    return 0

def _sleep_wait_guard_message(sec, command):
    """被拒绝时回给模型的话：说清为什么不行 + 给两条能立刻用的替代做法。"""
    return (
        f"【这条命令被拒绝执行：不要用睡眠来等待】\n"
        f"命令里的 `ping -n` / `sleep` 是在凑合等待约 {sec} 秒。两个硬伤：\n"
        f"  1. 界面会静止 {sec} 秒 —— 期间轮次不推进、没有任何进度输出，"
        f"用户无法区分「在等」和「挂了」；\n"
        f"  2. 睡醒后你还得再调一次命令看结果，白烧一整轮。\n"
        f"正确做法（选一条）：\n"
        f"  A. 前台直接跑完整的那条命令，把 timeout 调到足够大（如 timeout=600）；"
        f"命令一结束你就直接拿到输出，不需要等、也不需要轮询。\n"
        f"  B. 用 background=true 后台跑，输出会落到日志文件，之后用 Read 读日志看结果。\n"
        f"被拒绝的命令：{str(command or '')[:120]}"
    )

# ★ 后台任务默认超时（2026-09-19 根治）：prod-build 测试在子进程不退出时，
#   watcher 永远等不到 proc.wait() 返回，整个任务冻在 "running"。硬封顶
#   600s，超时即 taskkill 整棵进程树 + 落盘标记，agent 下次 poll 看到
#   「任务已超时」就能决定重跑/换入口/调上限，不再傻等。0 表示不超时
#   （仅 agent 显式传 background_timeout=0 时使用）。
BG_DEFAULT_TIMEOUT = int(os.environ.get("AGENTSTUDIO_BG_TIMEOUT", "600"))
def _bash_background(command, project_dir, cwd=None, abort_check=None, emit=None, tool_id="", timeout=None):
    """Start a long-running command in the background.

    Uses the BackgroundTaskManager for tracking. Output goes to a persistent
    log file under .agentstudio/tasks/ so it can be queried later.

    ★ timeout（2026-09-19 根治）：之前没有硬上限，prod-build 之类挂死的子进程
        会让 proc.wait() 永久阻塞，agent 误以为"还在跑"持续发起新轮次，最终
        整轮 turn 冻死。现在 watcher 改为 polling-based，到点 taskkill 整棵
        进程树 + 落盘「超时」标记。timeout=None 用 BG_DEFAULT_TIMEOUT（600s）；
        显式传 0 表示不限时（仅 dev server 等需要）。
    """
    task_id = f"bg-{uuid.uuid4().hex[:12]}"
    tasks_dir = os.path.join(project_dir, ".agentstudio", "tasks")
    os.makedirs(tasks_dir, exist_ok=True)
    log_path = os.path.join(tasks_dir, f"{task_id}.log")
    work_dir = cwd or project_dir

    try:
        if emit:
            emit({"type": "bash_output", "tool_id": tool_id,
                  "line": f"$ {command}  [后台运行 · task_id={task_id}]"})

        # Open log file for writing
        log_file = open(log_path, "w", encoding="utf-8", errors="replace")

        if os.name == 'nt':
            proc = subprocess.Popen(
                command,
                shell=True,
                cwd=work_dir,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                # CREATE_NO_WINDOW 阻止 Windows 为每个 cmd.exe /c 分配新控制台
                # （否则会弹出空白 cmd 窗口）；保留 NEW_PROCESS_GROUP 以便整套 kill。
                creationflags=(getattr(subprocess, 'CREATE_NO_WINDOW', 0)
                               | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)),
            )
        else:
            proc = subprocess.Popen(
                command,
                shell=True,
                cwd=work_dir,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                preexec_fn=os.setsid if hasattr(os, 'setsid') else None,
            )

        # Register with the task manager (带超时上限，2026-09-19 根治卡死)
        bg_manager().register(task_id, proc, command, log_path, project_dir, timeout=timeout)

        # Wait a few seconds for startup output
        start = time.time()
        wait_secs = 6
        while time.time() - start < wait_secs:
            if abort_check and abort_check():
                break
            time.sleep(0.4)
            if proc.poll() is not None:
                break

        # Flush and read startup output
        try:
            log_file.flush()
        except Exception:
            pass

        out = ""
        try:
            with open(log_path, "rb") as f:
                raw = f.read()
            out = _finalize_bash_text(_smart_decode(raw).strip(), project_dir)
        except Exception:
            pass

        if out and emit:
            for line in out.split("\n")[:50]:
                if line.strip():
                    emit({"type": "bash_output", "tool_id": tool_id, "line": line.rstrip()})

        rc = proc.poll()
        if rc is not None:
            if emit:
                emit({"type": "bash_output", "tool_id": tool_id, "line": "", "is_end": True, "exit_code": rc})
            try: log_file.close()
            except Exception: pass
            if rc != 0:
                return f"[后台命令已退出，退出码 {rc} · task_id={task_id}]\n{out[:4000]}\n\n请分析上述错误输出，修复问题后重试。"
            return f"[后台命令已正常退出，退出码 {rc} · task_id={task_id}]\n{out[:2000]}"

        # Check for startup errors
        error_patterns = ["EADDRINUSE", "EPERM", "EACCES", "Cannot find module",
                          "Error:", "FATAL", "TypeError", "ReferenceError",
                          "command not found", "No such file", "Permission denied"]
        found_errors = [p for p in error_patterns if p.lower() in out.lower()]

        if found_errors:
            bg_manager().stop_task(task_id)
            try: log_file.close()
            except Exception: pass

            hints = []
            if "EADDRINUSE" in out or "already in use" in out.lower():
                hints.append("端口被占用：用 `netstat -ano | findstr :端口号` 查找占用进程，用 `taskkill /PID <PID> /F` 终止后重试")
            if "EPERM" in out or "EACCES" in out or "Permission denied" in out:
                hints.append("权限不足：文件可能被其他进程锁定，先 `taskkill /F /IM node.exe` 杀掉所有 Node 进程，删除锁文件后重试")
            if "Cannot find module" in out or "command not found" in out:
                hints.append("依赖缺失：运行 `npm install` 或 `pip install` 安装依赖后重试")

            hint_text = "\n".join(f"  - {h}" for h in hints) if hints else "请分析上述错误信息，找到根因并修复后重试。"
            return f"[后台命令检测到错误，进程已终止 · task_id={task_id}]\n{out[:4000]}\n\n检测到错误: {', '.join(found_errors)}\n建议修复方案:\n{hint_text}"

        # Process is running cleanly
        if emit:
            emit({"type": "bash_output", "tool_id": tool_id,
                  "line": f"[后台命令正在运行中 · task_id={task_id} · PID={proc.pid}]",
                  "is_end": True, "exit_code": None})
        # ★ 从启动输出里识别本地服务地址（dev server 都会打印 http://localhost:PORT），
        #   推给前端自动填进「🌐 预览」面板，打通"改完代码立刻看到页面"的闭环。
        #   用 _extract_preview_url 剥掉 ANSI 转义并去掉查询/片段，避免地址"乱码"。
        if emit:
            _pv_url = _extract_preview_url(out or "")
            if _pv_url:
                emit({"type": "preview_url", "url": _pv_url})
        return (f"[后台命令已启动 · task_id={task_id} · PID={proc.pid}]\n"
                f"运行 {wait_secs} 秒后未检测到错误。\n\n"
                f"启动输出：\n{out[:2000] if out else '（无输出）'}\n\n"
                f"可通过任务管理面板查看实时输出、停止任务。")

    except Exception as e:
        return f"[后台命令错误] {type(e).__name__}: {e}"

class BackgroundTaskManager:
    """Global registry of background tasks for tracking, querying, and stopping.

    Tasks are stored per-project_dir. Each task has:
      - id: unique task id
      - command: the shell command
      - proc: subprocess.Popen object (if still running)
      - log_path: path to the log file capturing stdout+stderr
      - status: running / exited / killed / error
      - exit_code: int or None
      - started_at: timestamp
      - ended_at: timestamp or None
      - pid: process id
    """
    _instance = None
    _lock = threading.Lock()

    def __init__(self):
        self.tasks = OrderedDict()  # task_id -> task_info
        self._watchers = {}  # task_id -> watcher thread

    @classmethod
    def get(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    def register(self, task_id, proc, command, log_path, project_dir, timeout=None):
        """Register a newly started background task.

        timeout=None → 用模块级 BG_DEFAULT_TIMEOUT（600s）。timeout=0 表示不超时
        （仅在 agent 显式声明「长跑无底」时使用，如手动启动 dev server）。
        """
        eff_timeout = BG_DEFAULT_TIMEOUT if timeout is None else timeout
        with self._lock:
            self.tasks[task_id] = {
                "id": task_id,
                "command": command,
                "proc": proc,
                "log_path": log_path,
                "status": "running",
                "exit_code": None,
                "started_at": time.time(),
                "ended_at": None,
                "pid": proc.pid,
                "project_dir": project_dir,
                "timeout": eff_timeout,  # 0 = 不超时
            }
        # Start a watcher thread to detect when the process exits (or times out)
        self._start_watcher(task_id)

    def _kill_proc_tree(self, proc):
        """Best-effort kill of the process + descendants. Never raises."""
        try:
            if proc.poll() is not None:
                return  # already exited
            if os.name == "nt":
                # Windows: 用 taskkill /F /T 杀掉整棵进程树（cmd /c 会派生子进程）
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True, timeout=5,
                )
            else:
                # Unix: 杀进程组（依赖启动时 preexec_fn=os.setsid）
                try:
                    os.killpg(os.getpgid(proc.pid), 9)
                except (ProcessLookupError, PermissionError):
                    proc.kill()
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def _append_timeout_marker(self, log_path, task_id, elapsed, timeout):
        """把超时标记写进日志，下次 agent poll 能看到「任务已超时」的事实。"""
        try:
            with open(log_path, "a", encoding="utf-8", errors="replace") as f:
                f.write(
                    f"\n[AgentStudio] 后台任务 {task_id} 超时（已运行 {int(elapsed)}s > 上限 {timeout}s），"
                    f"已被强制终止。\n"
                    f"请判断：1) 是否需要调高 timeout 重跑；2) 测试本身是否挂死需要修；"
                    f"3) 或干脆换个不需要这个套件的回归入口。\n"
                )
        except Exception:
            pass

    def _start_watcher(self, task_id):
        def watch():
            task = self.tasks.get(task_id)
            if not task:
                return
            proc = task["proc"]
            timeout = task.get("timeout", BG_DEFAULT_TIMEOUT)
            started = task.get("started_at", time.time())
            try:
                # ★ 不再用 proc.wait() 永久阻塞（这是 2026-09-19 三次"卡死"
                #   的同源 bug：prod-build 测试在子进程不退出时，watcher 永远等
                #   不到 proc.wait() 返回，整个任务状态冻在 "running"，agent
                #   误以为"还在跑"继续发起新一轮，最后整个 turn 永久挂起）。
                #   改成 polling-based 循环，每 5 秒查一次；超时则强杀。
                poll_interval = 5.0
                while True:
                    rc = proc.poll()
                    if rc is not None:
                        with self._lock:
                            t = self.tasks.get(task_id)
                            if t and t["status"] == "running":
                                t["status"] = "exited"
                                t["exit_code"] = rc
                                t["ended_at"] = time.time()
                        break
                    elapsed = time.time() - started
                    if timeout > 0 and elapsed > timeout:
                        # 超时：强杀进程树，落盘标记，状态切到 timeout
                        self._kill_proc_tree(proc)
                        # 给进程一小段时间真正死掉
                        try:
                            proc.wait(timeout=2)
                        except Exception:
                            pass
                        with self._lock:
                            t = self.tasks.get(task_id)
                            if t and t["status"] == "running":
                                t["status"] = "timeout"
                                t["exit_code"] = -2
                                t["ended_at"] = time.time()
                        # 让日志里的下一次读取能看到这个事实
                        self._append_timeout_marker(
                            t["log_path"] if t else "", task_id, elapsed, timeout)
                        break
                    time.sleep(poll_interval)
            except Exception as e:
                with self._lock:
                    t = self.tasks.get(task_id)
                    if t and t["status"] == "running":
                        t["status"] = "error"
                        t["ended_at"] = time.time()
                        try:
                            _tool_log(f"bg watcher exception for {task_id}: {type(e).__name__}: {e}")
                        except Exception:
                            pass
            # Clean up watcher entry
            self._watchers.pop(task_id, None)

        t = threading.Thread(target=watch, daemon=True)
        self._watchers[task_id] = t
        t.start()

    def list_tasks(self, project_dir=None):
        """List all tasks, optionally filtered by project_dir."""
        with self._lock:
            result = []
            for tid, task in self.tasks.items():
                if project_dir and task.get("project_dir") != project_dir:
                    continue
                # Refresh status from proc if still running
                if task["status"] == "running" and task["proc"]:
                    rc = task["proc"].poll()
                    if rc is not None:
                        task["status"] = "exited"
                        task["exit_code"] = rc
                        task["ended_at"] = task.get("ended_at") or time.time()
                # Return a copy without the proc object
                info = {k: v for k, v in task.items() if k != "proc"}
                result.append(info)
            return list(reversed(result))  # newest first

    def get_task(self, task_id):
        """Get task info (without proc object)."""
        with self._lock:
            task = self.tasks.get(task_id)
            if not task:
                return None
            if task["status"] == "running" and task["proc"]:
                rc = task["proc"].poll()
                if rc is not None:
                    task["status"] = "exited"
                    task["exit_code"] = rc
                    task["ended_at"] = task.get("ended_at") or time.time()
            return {k: v for k, v in task.items() if k != "proc"}

    def get_output(self, task_id, tail_lines=200, offset=0):
        """Read task output from log file.

        Returns dict with lines and total count.
        """
        task = self.tasks.get(task_id)
        if not task:
            return None
        log_path = task["log_path"]
        if not os.path.isfile(log_path):
            return {"lines": [], "total": 0, "offset": 0}
        try:
            with open(log_path, "rb") as f:
                raw = f.read()
            text = _finalize_bash_text(_smart_decode(raw), task.get("project_dir"))
            lines = text.split("\n")
            total = len(lines)
            if offset > 0:
                lines = lines[offset:]
            if tail_lines and len(lines) > tail_lines:
                lines = lines[-tail_lines:]
            return {"lines": lines, "total": total, "offset": offset}
        except Exception as e:
            return {"error": str(e), "lines": [], "total": 0, "offset": 0}

    def stop_task(self, task_id):
        """Stop (kill) a running task. Returns True if stopped."""
        with self._lock:
            task = self.tasks.get(task_id)
            if not task:
                return False, "任务不存在"
            if task["status"] != "running":
                return False, f"任务已处于 {task['status']} 状态"
            proc = task["proc"]
            if not proc:
                return False, "无进程句柄"
        try:
            # 用 _kill_proc_tree 保证连子进程一起杀（taskkill /F /T /PID）
            self._kill_proc_tree(proc)
            with self._lock:
                task["status"] = "killed"
                task["ended_at"] = time.time()
                if task["exit_code"] is None:
                    task["exit_code"] = -1
            return True, "已终止"
        except Exception as e:
            return False, str(e)

    def stop_all(self):
        """停止所有正在运行的后台任务（杀整棵进程树）。
        返回 (成功数, 失败数, 详情列表)。
        用于干净退出 / 项目关闭 等场景，避免留下僵尸进程。
        """
        killed = 0
        failed = 0
        details = []
        # 先抄一份，避免遍历中修改字典
        with self._lock:
            running = [(tid, t) for tid, t in self.tasks.items() if t.get("status") == "running"]
        for tid, task in running:
            proc = task.get("proc")
            if not proc:
                failed += 1
                details.append((tid, "无进程句柄"))
                continue
            try:
                self._kill_proc_tree(proc)
                with self._lock:
                    task["status"] = "killed"
                    task["ended_at"] = time.time()
                    if task.get("exit_code") is None:
                        task["exit_code"] = -1
                killed += 1
                details.append((tid, f"已终止 (PID {task.get('pid')})"))
            except Exception as e:
                failed += 1
                details.append((tid, f"失败: {e}"))
        return killed, failed, details

    def cleanup(self, task_id):
        """Remove a finished task from the registry and delete its log file."""
        with self._lock:
            task = self.tasks.pop(task_id, None)
        if task:
            try:
                if os.path.isfile(task["log_path"]):
                    os.unlink(task["log_path"])
            except Exception:
                pass
            return True
        return False

# Module-level singleton accessor
def bg_manager():
    return BackgroundTaskManager.get()

def _bash(command, project_dir, cwd=None, timeout=30, abort_check=None, emit=None, tool_id=""):
    """Execute shell command. Uses thread-based non-blocking output reading so that
    abort and timeout can be detected promptly even when the command produces no output."""
    if not command.strip():
        return "（空命令）"
    # ── 敏感文件闸（2026-09-23）：Bash 是唯一不经 fs_access 的读取路径 ──
    _blk = _sensitive_read_in_command(command, project_dir)
    if _blk:
        _tool_log(f"Bash 拒绝执行（读取敏感文件）: {command[:100]}")
        return _blk
    work_dir = cwd or project_dir
    _tool_log(f"Bash 开始执行: timeout={timeout}s, 目录={work_dir}, 命令={command[:100]}")
    try:
        # Windows: 使用更可靠的UTF-8编码方案
        is_windows = sys.platform.startswith("win")
        if is_windows:
            # 改进方案：对于简单的命令，尝试不使用 chcp 65001
            # 复杂的命令或需要读取文件时，才添加编码处理
            if "powershell" in command.lower():
                # PowerShell 命令：处理编码问题
                full_cmd = command
                # 避免在命令中直接使用 chcp 65001
                # 改为使用编码参数和环境变量
                if "Get-Content" in command or "type " in command or "cat " in command:
                    # 对于读取文件内容的命令，添加编码处理
                    full_cmd = re.sub(
                        r'Get-Content\s+(?!-Encoding)',
                        'Get-Content -Encoding UTF8 ',
                        command, flags=re.IGNORECASE)
            elif any(keyword in command.lower() for keyword in ["type ", "cat ", "findstr", "find ", "dir "]):
                # 对于可能涉及中文字符的cmd命令，使用chcp方案但要更小心
                full_cmd = f"chcp 65001 >nul 2>&1 && {command}"
            else:
                # 其他命令直接执行
                full_cmd = command
        else:
            full_cmd = command

        env = os.environ.copy()
        if is_windows:
            env["PYTHONIOENCODING"] = "utf-8"
        # 禁止 npx/npm 交互式提示安装包，避免卡死等待用户输入 y/n
        env["npm_config_yes"] = "true"
        env["CI"] = "true"

        proc = subprocess.Popen(
            full_cmd,
            shell=True,
            cwd=work_dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=1,
            env=env,
            # Windows 下隐藏控制台窗口（无控制台父进程时 cmd.exe /c 会被分配新窗口）
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )

        # ── 修复：用线程+队列实现非阻塞输出读取 ──
        # proc.stdout.readline() 是阻塞的，若命令长时间无输出，
        # 超时和 abort 检测都会被卡住。改用后台线程把输出行写入队列，
        # 主线程循环检查队列+超时+abort，响应更及时。
        output_queue = queue.Queue()
        reader_done = threading.Event()

        def _reader_thread():
            """后台线程：持续读取子进程 stdout，逐行放入队列。"""
            try:
                while True:
                    raw = proc.stdout.readline()
                    if not raw:
                        break
                    output_queue.put(raw)
            except Exception:
                pass
            finally:
                reader_done.set()

        t = threading.Thread(target=_reader_thread, daemon=True)
        t.start()

        all_output = b""
        start = time.time()
        output_overflow = False

        while True:
            # 检查 abort（每次循环都检查，响应更及时）
            if abort_check and abort_check():
                try:
                    proc.terminate()
                    proc.kill()
                except Exception:
                    pass
                t.join(timeout=2)
                if emit:
                    emit({"type": "bash_output", "tool_id": tool_id, "line": "[命令已被停止]", "is_end": True, "exit_code": -1})
                return _finalize_bash_text("[命令已被停止]", project_dir)

            # 检查超时
            elapsed = time.time() - start
            if elapsed > timeout:
                try:
                    proc.terminate()
                    proc.kill()
                except Exception:
                    pass
                t.join(timeout=2)
                captured = _smart_decode(all_output).strip()
                timeout_msg = f"[命令超时（>{timeout}s）被终止]"
                if captured:
                    timeout_msg += f"\n\n--- 超时前捕获的输出 ---\n{captured[:4000]}\n--- 输出结束 ---\n\n请分析上述输出中的错误信息，尝试修复问题后重试。常见原因：端口被占用(用 netstat -ano | findstr :端口号 查找并 taskkill)、依赖缺失、权限不足等。"
                if emit:
                    emit({"type": "bash_output", "tool_id": tool_id, "line": f"[命令超时（>{timeout}s）被终止]", "is_end": True, "exit_code": -2})
                return _finalize_bash_text(timeout_msg, project_dir)

            # 从队列中读取可用的输出行（短超时，避免阻塞太久）
            try:
                raw = output_queue.get(timeout=0.1)
            except queue.Empty:
                # 队列空：检查进程是否已结束
                if reader_done.is_set() and proc.poll() is not None:
                    break
                continue

            all_output += raw
            text_line = _smart_decode(raw).rstrip("\n\r")
            if text_line.strip():
                if emit:
                    emit({"type": "bash_output", "tool_id": tool_id, "line": text_line})

            # ★ 不再因为"输出太多"而 kill 进程（2026-09-23 修）。
            #   旧实现在这里 terminate()+kill() 并 break —— 在**渐进式输出**的
            #   长命令上（构建 / 测试 / 迁移脚本，最常见的形态）它必然触发：
            #   实测一条边跑边打印的 600 行命令，进程在 1 秒内被杀，连要写的
            #   文件都没建出来，而返回文案是"命令执行完毕"。
            #   两层后果，第二层更坏：
            #     ① 任务半途而废，副作用停在中间（迁移做一半、构建产物不完整）；
            #     ② 模型以为命令正常结束，据此继续往下走 —— 建立在错误前提上。
            #   改为只做**有界记忆**：头 8KB + 尾 8KB，中间丢弃并如实标注。
            #   进程本身不再被打断（超时仍由 timeout 管，abort 仍可中断）。
            if len(all_output) > 16000:
                output_overflow = True
                _head = all_output[:8000]
                _tail = all_output[-8000:]
                all_output = _head + b"\n... (OUTPUT_DROPPED) ...\n" + _tail

        # 进程结束后，排空队列中剩余的输出（同样受头尾双缓冲约束，
        # 否则收尾阶段又能把内存顶上去）
        while not output_queue.empty():
            try:
                raw = output_queue.get_nowait()
            except queue.Empty:
                break
            if len(all_output) > 16000:
                output_overflow = True
                all_output = (all_output[:8000]
                              + b"\n... (OUTPUT_DROPPED) ...\n"
                              + all_output[-8000:] + raw)
            else:
                all_output += raw

        # 确保进程已结束并读取退出码
        try:
            proc.wait(timeout=2)
        except Exception:
            pass
        exit_code = proc.returncode if proc.returncode is not None else -1

        # ★ 文案必须诚实（2026-09-23）：旧文案"[输出过长，已截断]"与"命令被 kill"
        #   绑在一起，用户/模型无法区分"命令跑完了只是日志长"和"命令被打断了"。
        #   现在进程不再被打断，所以这里的语义是明确的：**命令已完整执行**，
        #   只是日志做了折叠。这点必须写进给模型的正文，否则模型会误判完成度。
        if output_overflow and emit:
            emit({"type": "bash_output", "tool_id": tool_id,
                  "line": "[命令已完整执行；日志过长，中间部分已折叠]",
                  "is_end": True, "exit_code": exit_code})

        out = _smart_decode(all_output)
        if not out.strip():
            out = f"（命令执行完毕，退出码 {exit_code}，无输出）"
        if output_overflow:
            out = ("[注意] 本命令输出量很大，中间部分已折叠（命令本身已完整执行完毕，"
                   "退出码 %d）。以下是开头与结尾。\n\n%s" % (exit_code, out))
        # ★ 截断必须**保尾**（2026-09-23）。旧写法 `out[:8000]` 只留头部，
        #   而 Bash 的价值恰恰在尾部：测试汇总行、报错回溯、失败断言、
        #   `npm install` 的结局 —— 全都在最后。实测过 `pytest` 跑 600 个用例
        #   的输出，头部是收集阶段的点号，最关键的 "FAILED ... 3 failed" 被砍掉，
        #   模型于是得出"测试通过"的相反结论。
        #   这里保留头 30% + 尾 70%（尾部权重更高），中间折叠成一行。
        #   注意这不是最终上限：主循环还会按模型窗口用 truncate_tool_output
        #   再收一次（4000~30000 字符自适应）。这一层只管把 8000 这个**固定**
        #   硬闸换成不吃信息的形态。
        if len(out) > 8000:
            _head = int(8000 * 0.3)
            _tail = 8000 - _head
            _omitted = len(out) - _head - _tail
            out = (out[:_head]
                   + f"\n\n... (中间省略 {_omitted} 字符；以下是命令输出的结尾部分) ...\n\n"
                   + out[-_tail:])
        out = _finalize_bash_text(out, project_dir)
        _tool_log(f"Bash 执行完成: 退出码={exit_code}, 输出长度={len(out)}")
        return out
    except Exception as e:
        _tool_log(f"Bash 执行异常: {type(e).__name__}: {e}")
        return f"[Bash 错误] {type(e).__name__}: {e}"
