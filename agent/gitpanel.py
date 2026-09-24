# -*- coding: utf-8 -*-
"""Git 工作台后端：状态/暂存/提交/日志/推送拉取/自由命令。

设计要点：
- 所有 git 调用走 run_git()：--no-pager、core.quotepath=false（中文文件名不转义）、
  GIT_TERMINAL_PROMPT=0（认证弹窗直接失败而不是挂死）、utf-8 解码。
- 自由命令经 eval_command() 闸门：必须 git 开头；交互式/开 GUI 的子命令直接拒绝；
  commit 必须带 -m；危险操作（--force/--hard/clean/filter-branch/删远端分支）
  需要 confirm=True 才执行。
- 不做任何网络重试：push/pull 失败把 stderr 原样透给界面（用户能看懂 git 的报错）。
"""
import os
import shutil
import subprocess

GIT_TIMEOUT = 60
NET_TIMEOUT = 180  # push/pull 涉及网络，放宽

# 完全拒绝的子命令（交互式 / 打开 GUI / 打开浏览器）
DENY_SUBCOMMANDS = {
    "mergetool", "difftool", "gui", "git-gui", "citool", "gitk",
    "help", "web--browse", "browse", "instaweb", "imapsend", "send-email",
}

# 需要 confirm=True 才放行的危险标记（按 token 匹配）
CONFIRM_TOKENS = {
    "--force", "--hard", "--delete", "-D", "filter-branch", "prune",
}
# clean 是整棵子命令危险
CONFIRM_SUBCOMMANDS = {"clean"}

# commit 必须带的标记（避免打开编辑器挂死）
COMMIT_MSG_FLAGS = {"-m", "-F", "--message", "--amend", "-C", "-c", "--reuse-message"}


def find_git():
    """定位 git 可执行文件：PATH → 常见安装位置。"""
    p = shutil.which("git")
    if p:
        return p
    for c in (
        r"C:\Program Files\Git\cmd\git.exe",
        r"C:\Program Files\Git\bin\git.exe",
        r"C:\Program Files (x86)\Git\cmd\git.exe",
        "/usr/bin/git", "/usr/local/bin/git",
    ):
        if os.path.isfile(c):
            return c
    return None


def _git_env():
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"     # 认证提示直接失败，绝不挂死等输入
    env["GIT_ASKPASS"] = "echo"          # 同理，禁掉 askpass 弹窗
    env["GIT_PAGER"] = "cat"             # 不进分页器
    return env


def run_git(project_dir, args, timeout=GIT_TIMEOUT):
    """跑一条 git 命令，返回 {ok, code, out, err, cmd}。"""
    git = find_git()
    if not git:
        return {"ok": False, "code": -1, "out": "", "err": "未检测到 git。请安装 Git for Windows 并确保在 PATH 中，然后重启服务。", "cmd": " ".join(args)}
    argv = [git, "--no-pager", "-c", "core.quotepath=false"] + list(args)
    try:
        p = subprocess.run(argv, cwd=project_dir, capture_output=True,
                           timeout=timeout, env=_git_env())
        out = p.stdout.decode("utf-8", "replace")
        err = p.stderr.decode("utf-8", "replace")
        return {"ok": p.returncode == 0, "code": p.returncode,
                "out": out, "err": err, "cmd": "git " + " ".join(args)}
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": -1, "out": "", "err": "命令超时（%ds）" % timeout, "cmd": " ".join(args)}
    except OSError as e:
        return {"ok": False, "code": -1, "out": "", "err": str(e), "cmd": " ".join(args)}


def is_repo(project_dir):
    r = run_git(project_dir, ["rev-parse", "--is-inside-work-tree"])
    return r["ok"] and r["out"].strip() == "true"


def git_status(project_dir):
    """解析 porcelain=v1 -b：分支/上游/领先落后 + 改动条目。"""
    r = run_git(project_dir, ["status", "--porcelain=v1", "-b"])
    if not r["ok"]:
        return {"ok": False, "error": r["err"] or r["out"], "not_a_repo": "not a git repository" in (r["err"] or "")}
    entries = []
    branch, upstream, ahead, behind = "", "", 0, 0
    for i, line in enumerate(r["out"].splitlines()):
        if not line.strip():
            continue
        if i == 0 and line.startswith("##"):
            head = line[2:].strip()
            if "..." in head:
                branch, rest = head.split("...", 1)
                rest = rest.split()[0] if rest.split() else ""
                upstream = rest
            elif "no commits yet" in head.lower():
                # 形如 "## No commits yet on master"
                branch = head.split(" on ", 1)[1].strip() if " on " in head else head
            else:
                branch = head
            if "ahead" in line:
                try:
                    ahead = int(line.split("ahead")[1].strip().split(",")[0].split("]")[0].strip())
                except ValueError:
                    ahead = 0
            if "behind" in line:
                try:
                    behind = int(line.split("behind")[1].strip().split("]")[0].strip())
                except ValueError:
                    behind = 0
            continue
        x, y = line[0], line[1]
        path = line[3:]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        entries.append({"path": path, "x": x, "y": y,
                        "staged": x not in (" ", "?"),
                        "untracked": x == "?" and y == "?"})
    return {"ok": True, "branch": branch, "upstream": upstream,
            "ahead": ahead, "behind": behind, "entries": entries}


def git_log(project_dir, limit=30):
    r = run_git(project_dir, ["log", "-n", str(limit),
                              "--pretty=format:%h%x09%an%x09%ad%x09%s",
                              "--date=format:%Y-%m-%d %H:%M"])
    if not r["ok"]:
        # 空仓库（没有任何提交）不算错
        if "does not have any commits yet" in r["err"] or "bad revision" in r["err"]:
            return {"ok": True, "commits": []}
        return {"ok": False, "error": r["err"], "commits": []}
    commits = []
    for line in r["out"].splitlines():
        parts = line.split("\t", 3)
        if len(parts) == 4:
            commits.append({"hash": parts[0], "author": parts[1],
                            "date": parts[2], "subject": parts[3]})
    return {"ok": True, "commits": commits}


def git_stage(project_dir, paths, unstage=False):
    if not paths:
        return {"ok": False, "error": "没有选择任何文件"}
    args = ["reset", "HEAD", "--"] if unstage else ["add", "--"]
    # reset 在空仓库没有 HEAD 会失败，unstage 场景下此时必然已有暂存，可忽略
    return run_git(project_dir, args + list(paths))


def git_commit(project_dir, message):
    if not (message or "").strip():
        return {"ok": False, "error": "提交信息不能为空"}
    args = ["commit", "-m", message]
    # 未配置身份时用临时身份，不污染用户全局配置
    who = run_git(project_dir, ["config", "user.name"])
    if not who["ok"] or not who["out"].strip():
        args = ["-c", "user.name=AgentStudio", "-c", "user.email=agentstudio@local"] + args
    r = run_git(project_dir, args)
    if not r["ok"] and "nothing to commit" in (r["err"] or ""):
        r["error"] = "没有可提交的改动（先勾选文件暂存）"
    return r


def git_push(project_dir, remote="origin", branch=None, set_upstream=False):
    args = ["push"]
    if set_upstream:
        args += ["-u"]
    args += [remote, branch] if branch else [remote]
    return run_git(project_dir, args, timeout=NET_TIMEOUT)


def git_pull(project_dir, remote="origin", branch=None):
    args = ["pull"] + ([remote, branch] if branch else [])
    return run_git(project_dir, args, timeout=NET_TIMEOUT)


def git_diff(project_dir, path, staged=False, untracked=False):
    """变更内容。untracked=True 时合成"全新文件"式 unified diff（/dev/null → 文件），
    因为 git diff 对未跟踪文件永远输出为空。"""
    if untracked:
        return _untracked_diff(project_dir, path)
    args = ["diff", "--cached"] if staged else ["diff"]
    # path 为空 = 整个仓库；不能拼 `git diff -- `（空 pathspec 会被 git 直接拒绝，
    # 报 "empty string is not a valid pathspec"，exit 128——2026-09-24 实测）。
    if path:
        args += ["--", path]
    return run_git(project_dir, args)


def _untracked_diff(project_dir, path, max_lines=400):
    """用 difflib 合成未跟踪文件的 unified diff（整文件视为新增）。"""
    import difflib
    full = os.path.join(project_dir, path)
    try:
        with open(full, "rb") as f:
            raw = f.read(512 * 1024)
        if b"\x00" in raw[:4096]:
            return {"ok": True, "out": "(二进制文件，不显示内容)", "err": "", "cmd": "diff"}
        lines = raw.decode("utf-8", "replace").splitlines()
    except OSError as e:
        return {"ok": False, "out": "", "err": str(e), "cmd": "diff"}
    diff = list(difflib.unified_diff([], lines, fromfile="/dev/null",
                                     tofile="b/" + path, lineterm=""))
    truncated = ""
    if len(diff) > max_lines:
        diff = diff[:max_lines]
        truncated = "\n... (过长已截断)"
    return {"ok": True, "out": "\n".join(diff) + truncated, "err": "", "cmd": "diff"}


AI_DIFF_LIMIT = 6000


def collect_diff_for_ai(project_dir):
    """为 AI 生成 commit message 收集变更：优先暂存区，否则工作区（含未跟踪合成 diff）。"""
    st = git_status(project_dir)
    if not st.get("ok"):
        return ""
    entries = st.get("entries") or []
    has_staged = any(e["x"] not in (" ", "?") for e in entries)
    parts = []
    if has_staged:
        r = run_git(project_dir, ["diff", "--cached"])
        parts.append(r.get("out") or "")
    else:
        for e in entries:
            if e.get("untracked"):
                parts.append(_untracked_diff(project_dir, e["path"], max_lines=60).get("out") or "")
            else:
                r = run_git(project_dir, ["diff", "--", e["path"]])
                parts.append(r.get("out") or "")
    text = "\n".join(p for p in parts if p.strip())
    if len(text) > AI_DIFF_LIMIT:
        text = text[:AI_DIFF_LIMIT] + "\n... (变更过长已截断)"
    return text


def build_commit_message_prompt(diff_text):
    """AI commit message 的提示词（纯函数，便于单测）。防御性截断，保证 prompt 有限长。"""
    text = diff_text or ""
    if len(text) > AI_DIFF_LIMIT:
        text = text[:AI_DIFF_LIMIT] + "\n... (变更过长已截断)"
    return (
        "下面是一个 git 变更的 diff。请为它生成一条 commit message。\n"
        "要求：\n"
        "1. 只输出这一行 message 本身，不要引号、不要解释、不要任何多余内容；\n"
        "2. 格式遵循约定式提交：类型(范围): 中文描述，类型从 "
        "feat/fix/docs/style/refactor/test/chore 中选；\n"
        "3. 描述 ≤40 字，说清楚\"做了什么\"，不要照抄文件名。\n\n"
        "diff：\n" + text
    )


def _safe_path(path):
    """丢弃类操作的路径闸门：拒绝空路径/穿越/绝对路径。"""
    p = (path or "").strip().strip('"')
    if not p or ".." in p.replace("\\", "/").split("/") or os.path.isabs(p):
        return None
    return p


def git_discard(project_dir, path, untracked=False, staged=False):
    """删除按钮：把文件从对应区移除。

    - 工作区（untracked=False）：丢弃未暂存改动 → git checkout -- <path>
      未跟踪文件（untracked=True）：直接删除磁盘文件 → git clean -f -- <path>
    - 暂存区（staged=True）：整份丢弃该文件的暂存改动 →
      已在 HEAD 的文件回退到 HEAD；新增文件退回未跟踪状态（文件保留在磁盘）。
    """
    p = _safe_path(path)
    if not p:
        return {"ok": False, "error": "非法路径"}
    if untracked:
        return run_git(project_dir, ["clean", "-f", "--", p])
    if staged:
        r = run_git(project_dir, ["checkout", "HEAD", "--", p])
        if r["ok"]:
            return r
        # 不在 HEAD（新增文件）→ 退回未跟踪
        r2 = run_git(project_dir, ["reset", "-q", "HEAD", "--", p])
        if r2["ok"]:
            return r2
        # 空仓库没有 HEAD → 从索引里移除（文件留在磁盘变未跟踪）
        return run_git(project_dir, ["rm", "--cached", "-q", "--", p])
    return run_git(project_dir, ["checkout", "--", p])


def git_remotes(project_dir):
    r = run_git(project_dir, ["remote", "-v"])
    remotes = []
    for line in (r.get("out") or "").splitlines():
        parts = line.split()
        if len(parts) >= 2 and "(fetch)" in line:
            remotes.append({"name": parts[0], "url": parts[1]})
    return {"ok": r["ok"], "remotes": remotes, "error": r.get("err", "")}


def _tokens(cmdline):
    return cmdline.split()


def eval_command(cmdline):
    """自由命令闸门。返回 (allowed, needs_confirm, reason)。
    allowed=False 直接拒绝；needs_confirm=True 要用户确认后才可执行。"""
    cmd = (cmdline or "").strip()
    if not cmd:
        return False, False, "命令为空"
    if not cmd.startswith("git"):
        return False, False, "这里只运行 git 命令（以 git 开头）"
    toks = _tokens(cmd)
    args = toks[1:]  # 去掉 git 本体
    if not args:
        return False, False, "缺少子命令，例如：git status"
    sub = args[0]
    if sub in DENY_SUBCOMMANDS:
        return False, False, "git %s 是交互式/图形命令，这里不能运行" % sub
    if sub == "commit" and not any(f in args for f in COMMIT_MSG_FLAGS):
        return False, False, "git commit 会打开编辑器导致挂起——请用上方提交框，或写 git commit -m \"信息\""
    if sub == "add" and ("-p" in args or "--patch" in args or "-i" in args or "--interactive" in args):
        return False, False, "git add -p/-i 是交互式命令，这里不能运行"
    if sub == "rebase" and ("-i" in args or "--interactive" in args):
        return False, False, "交互式 rebase 不能在这里运行"
    needs_confirm = False
    if sub in CONFIRM_SUBCOMMANDS:
        needs_confirm = True
    for t in args[1:]:
        if t in CONFIRM_TOKENS:
            needs_confirm = True
    if sub == "push" and ("--force" in args or "-f" in args):
        needs_confirm = True
    return True, needs_confirm, ""


def run_command(project_dir, cmdline, confirm=False, timeout=NET_TIMEOUT):
    allowed, needs_confirm, reason = eval_command(cmdline)
    if not allowed:
        return {"ok": False, "error": reason, "cmd": cmdline}
    if needs_confirm and not confirm:
        return {"ok": False, "needs_confirm": True,
                "error": "这是一条有影响的命令（强制/硬重置/清理/删除类），确认要执行吗？",
                "cmd": cmdline}
    # 用户直接敲 "git ..." 的形式，剥掉首个 git 交给 run_git
    args = (cmdline or "").split()
    return run_git(project_dir, args[1:], timeout=timeout)
