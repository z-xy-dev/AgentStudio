# -*- coding: utf-8 -*-
"""Git 工作台后端测试：临时仓库跑真实 git（只做安全操作），闸门逻辑纯桩测。"""
import io
import os
import re
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True

from agent import gitpanel

ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print("  PASS  " + name)
    else:
        fail += 1
        print("  [FAIL] %s   %s" % (name, extra))


def sh(args, cwd):
    p = subprocess.run(args, cwd=cwd, capture_output=True)
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")


if not gitpanel.find_git():
    print("!! 找不到 git，跳过（面板会给出安装提示）")
    sys.exit(0)

tmp = tempfile.mkdtemp(prefix="_gitpanel_")

print("== 1. 非仓库目录 ==")
check("is_repo 识别非仓库", gitpanel.is_repo(tmp) is False)
st = gitpanel.git_status(tmp)
check("status 对非仓库返回 not_a_repo", st.get("not_a_repo") is True, st)

print("== 2. 建仓 + 身份 ==")
sh(["git", "init"], tmp)
sh(["git", "config", "user.name", "测试者"], tmp)
sh(["git", "config", "user.email", "t@local"], tmp)
io.open(os.path.join(tmp, "a.txt"), "w", encoding="utf-8").write("hello\n")
io.open(os.path.join(tmp, "b.txt"), "w", encoding="utf-8").write("world\n")

print("== 3. status 解析未跟踪 ==")
st = gitpanel.git_status(tmp)
check("status ok", st.get("ok") is True, st)
check("分支为 main/master", st.get("branch") in ("main", "master"), st.get("branch"))
check("两个未跟踪文件", len(st["entries"]) == 2 and all(e["untracked"] for e in st["entries"]), st["entries"])

print("== 4. 暂存 / 取消暂存回路 ==")
r = gitpanel.git_stage(tmp, ["a.txt"])
check("暂存成功", r["ok"], r.get("err"))
st = gitpanel.git_status(tmp)
a = [e for e in st["entries"] if e["path"] == "a.txt"][0]
check("a.txt 标记为已暂存新增", a["staged"] and a["x"] == "A", a)
r = gitpanel.git_stage(tmp, ["a.txt"], unstage=True)
check("取消暂存成功", r["ok"], r.get("err"))
st = gitpanel.git_status(tmp)
a = [e for e in st["entries"] if e["path"] == "a.txt"][0]
check("a.txt 回到未跟踪", a["untracked"], a)
gitpanel.git_stage(tmp, ["a.txt"])

print("== 5. 提交 + log 解析 ==")
r = gitpanel.git_commit(tmp, "第一次提交")
check("提交成功", r["ok"], r.get("err") or r.get("out"))
lg = gitpanel.git_log(tmp)
check("log 有一条提交", len(lg["commits"]) == 1, lg)
check("提交主题正确", lg["commits"][0]["subject"] == "第一次提交")
check("hash 是短哈希", re.fullmatch(r"[0-9a-f]{7,}", lg["commits"][0]["hash"]) is not None)
r = gitpanel.git_commit(tmp, "")
check("空提交信息被拒", r["ok"] is False)

print("== 6. diff 与 remotes ==")
io.open(os.path.join(tmp, "a.txt"), "w", encoding="utf-8").write("hello changed\n")
d = gitpanel.git_diff(tmp, "a.txt")
check("diff 输出包含改动", "hello changed" in d["out"], d["out"][:80])
d = gitpanel.git_diff(tmp, "a.txt", staged=True)
check("staged diff 为空（未暂存改动）", d["ok"] and d["out"].strip() == "", d["out"][:80])
# 空 path = 整个仓库（2026-09-24 修复：旧实现拼 `git diff -- ` 空 pathspec，git 报 128）
d = gitpanel.git_diff(tmp, "")
check("空 path 返回整仓 diff 不报错", d["ok"] and "hello changed" in d["out"], d)
rm = gitpanel.git_remotes(tmp)
check("remotes 为空列表不报错", rm["ok"] and rm["remotes"] == [], rm)

print("== 7. push/pull 无远程时的报错形态 ==")
r = gitpanel.git_push(tmp, remote="origin", branch="main")
check("push 无远程失败但返回结构完整", r["ok"] is False and "cmd" in r, r)
check("push 报错提到仓库/远程", "origin" in (r["err"] or "") or "repository" in (r["err"] or ""), r.get("err", ""))

print("== 8. 自由命令闸门（纯逻辑，不执行） ==")
cases_deny = [
    ("git help", None), ("git mergetool", None),
    ("git gui", None), ("git commit", None), ("git add -p", None),
    ("git rebase -i HEAD~3", None), ("ls -la", None), ("rm -rf /", None), ("", None),
]
for cmd, _ in cases_deny:
    allowed, needs, reason = gitpanel.eval_command(cmd)
    check("拒绝: " + (cmd or "(空)"), allowed is False and reason, reason)
allowed, needs, _ = gitpanel.eval_command("git status")
check("放行: git status", allowed and not needs)
allowed, needs, _ = gitpanel.eval_command("git log --oneline -n 5")
check("放行: git log 带参数", allowed and not needs)
allowed, needs, _ = gitpanel.eval_command("git log -p")
check("放行: git log -p（-p 只对 add 危险）", allowed and not needs)
allowed, needs, _ = gitpanel.eval_command('git commit -m "信息"')
check("放行: git commit -m", allowed and not needs)
allowed, needs, _ = gitpanel.eval_command("git push -f origin main")
check("需确认: push -f", allowed and needs is True)
allowed, needs, _ = gitpanel.eval_command("git push --force")
check("需确认: push --force", allowed and needs is True)
allowed, needs, _ = gitpanel.eval_command("git reset --hard HEAD~1")
check("需确认: reset --hard", allowed and needs is True)
allowed, needs, _ = gitpanel.eval_command("git clean -fd")
check("需确认: clean", allowed and needs is True)
allowed, needs, _ = gitpanel.eval_command("git push origin --delete main")
check("需确认: 删远端分支", allowed and needs is True)
allowed, needs, _ = gitpanel.eval_command("git reset HEAD~1")
check("放行: reset 软回退不需确认", allowed and not needs)

print("== 9. run_command 拒绝路径不执行 ==")
r = gitpanel.run_command(tmp, "git push --force")
check("未确认的 force 不执行", r.get("needs_confirm") is True, r)
r = gitpanel.run_command(tmp, "ls -la")
check("非 git 命令不执行", r.get("ok") is False and "needs_confirm" not in r, r)

print("== 10. run_command 真执行（安全命令） ==")
r = gitpanel.run_command(tmp, "git status -s")
check("git status -s 真跑成功", r["ok"], r.get("err"))
check("输出是中文路径不转义的原始文本", isinstance(r["out"], str))

print("== 11. 中文文件名（quotepath=false） ==")
io.open(os.path.join(tmp, "中文测试.txt"), "w", encoding="utf-8").write("x\n")
st = gitpanel.git_status(tmp)
paths = [e["path"] for e in st["entries"]]
check("中文文件名原样显示", "中文测试.txt" in paths, paths)

print("== 12. 删除按钮后端（git_discard 三种语义） ==")
io.open(os.path.join(tmp, "a.txt"), "w", encoding="utf-8").write("hello changed\n")
r = gitpanel.git_discard(tmp, "a.txt")
check("工作区丢弃：命令成功", r["ok"], r.get("err"))
check("工作区丢弃：内容已还原", io.open(os.path.join(tmp, "a.txt"), encoding="utf-8").read() == "hello\n")
check("工作区丢弃：状态干净", all(e["path"] != "a.txt" for e in gitpanel.git_status(tmp)["entries"]))
r = gitpanel.git_discard(tmp, "../escape.txt")
check("路径穿越被拒", r["ok"] is False and "非法路径" in r["error"], r)
io.open(os.path.join(tmp, "c.txt"), "w", encoding="utf-8").write("temp\n")
r = gitpanel.git_discard(tmp, "c.txt", untracked=True)
check("未跟踪文件删除成功", r["ok"], r.get("err"))
check("未跟踪文件已从磁盘移除", not os.path.isfile(os.path.join(tmp, "c.txt")))
io.open(os.path.join(tmp, "a.txt"), "w", encoding="utf-8").write("changed again\n")
gitpanel.git_stage(tmp, ["a.txt"])
r = gitpanel.git_discard(tmp, "a.txt", staged=True)
check("暂存区丢弃：命令成功", r["ok"], r.get("err"))
check("暂存区丢弃：文件回退到 HEAD 内容", io.open(os.path.join(tmp, "a.txt"), encoding="utf-8").read() == "hello\n")
io.open(os.path.join(tmp, "new.txt"), "w", encoding="utf-8").write("brand new\n")
gitpanel.git_stage(tmp, ["new.txt"])
r = gitpanel.git_discard(tmp, "new.txt", staged=True)
check("新增文件的暂存丢弃成功", r["ok"], r.get("err"))
check("新增文件退回未跟踪且保留在磁盘", os.path.isfile(os.path.join(tmp, "new.txt"))
      and any(e["path"] == "new.txt" and e["untracked"] for e in gitpanel.git_status(tmp)["entries"]))

print("== 13. 前端 gitApi 必须把 project_dir 注入 POST body（防回归：曾打到默认仓库） ==")
try:
    _pj = io.open(os.path.join(ROOT, "static", "js", "panels.js"), encoding="utf-8").read()
    _m = re.search(r"function gitApi\(path, options\) \{.*?\n  \}", _pj, re.S)
    check("panels.js 能找到 gitApi", bool(_m))
    if _m:
        body = _m.group(0)
        check("POST 分支注入 body.project_dir", "body.project_dir = gitDir()" in body)
        check("POST 分支判断 method", "POST" in body)
    check("未跟踪文件眼睛传 untracked 标志（走合成 diff）",
          "untracked: !box._staged && entry.untracked" in _pj)
    check("空 diff 有明确提示", "（无差异）" in _pj)
except OSError as e:
    check("panels.js 可读", False, str(e))

print("== 14. 未跟踪文件合成 diff（变更内容而非文件内容） ==")
io.open(os.path.join(tmp, "u.txt"), "w", encoding="utf-8").write("第一行\n第二行\n")
d = gitpanel.git_diff(tmp, "u.txt", untracked=True)
check("合成 diff 成功", d["ok"], d.get("err"))
check("diff 头是 /dev/null → 文件", "--- /dev/null" in d["out"], d["out"][:80])
check("内容以 + 行呈现", "+第一行" in d["out"] and "+第二行" in d["out"], d["out"][:120])
d2 = gitpanel.git_diff(tmp, "u.txt")
check("普通 diff 对未跟踪仍为空（前端走 untracked 分支）", d2["ok"] and d2["out"].strip() == "")

print("== 15. AI commit message 提示词 ==")
p = gitpanel.build_commit_message_prompt("diff --git a/x b/x\n+foo")
check("提示词含约定式提交要求", "feat/fix" in p and "只输出这一行" in p)
check("提示词包含 diff", "+foo" in p)
big = "x" * 9000
p2 = gitpanel.build_commit_message_prompt(big)
check("长 diff 被截断到限长", len(gitpanel.build_commit_message_prompt(big)) < len(big), len(p2))

print("== 16. 源码断言：AI 生成与大预览面板 ==")
_srv = "".join(io.open(p, encoding="utf-8").read().replace("@bp.route", "@app.route") for p in ([os.path.join(ROOT, "server.py")] + sorted(__import__("glob").glob(os.path.join(ROOT, "webapp", "*.py")))))
check("server.py 有 /api/git/ai-message 路由", "/api/git/ai-message" in _srv)
_idx = io.open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
check("index.html 有大预览弹窗", 'id="gitDiffModal"' in _idx and 'id="gdBody"' in _idx)
check("index.html 有 AI 生成按钮", 'id="btnGitAi"' in _idx)
check("panels.js 输出走大面板", "function gitShowOutput" in _pj)
_pcs = io.open(os.path.join(ROOT, "static", "css", "app.css"), encoding="utf-8").read()
check("index.html 有隐藏命令参考源 + 📖 按钮", 'id="gitRefSource"' in _idx and 'id="btnGitRef"' in _idx)
check("panels.js 参考走大面板且点命令回填", "btnGitRef" in _pj and "gitRefSource" in _pj and "gdModal.hidden = true" in _pj)
check("panels.js 旧的窄栏 .git-ref 绑定已移除", 'querySelector(\'.git-ref\')' not in _pj)
check("app.css 有参考大面板排版样式", ".gd-ref" in _pcs)
check("大预览是无遮罩悬浮窗（pointer-events 穿透 + 可 resize）",
      "#gitDiffModal {" in _pcs and "pointer-events: none" in _pcs and "resize: both" in _pcs)
check("panels.js 有标题栏拖动逻辑", "悬浮窗拖动" in _pj and "getBoundingClientRect" in _pj)
check("悬浮窗关闭按钮不被拖动劫持", "closest('.modal-close')" in _pj)

print("\n结果: %d 通过 / %d 失败" % (ok, fail))
print("(临时仓库: %s —— 测试只做安全 git 操作，目录留给系统临时区自行回收)" % tmp)
sys.exit(1 if fail else 0)
