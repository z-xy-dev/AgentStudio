"""「近似绕过」加固测试：无人值守硬闸 / 风险命令 / 敏感文件不进索引。

═══ 本轮守的是什么（2026-09-23，第十八轮）═══

上一轮发现「精确匹配的防线会被'差一点点'的输入绕过」后，把同一方法论用到
另外三处防线，**全部实测确认存在真实绕过**：

① `loop.py::_is_catastrophic`（无人值守模式最后一道闸）
   · `DeleteFile` 用归一化前的**精确相等** → `C:\\Users\\ZXY\\.` / `..` 绕过
     （实测 `ntpath.normpath` 会分别解析成 `c:\\users\\zxy` / `c:\\users`，都是受保护根）
   · `_CATASTROPHIC_RE` 是**纯字符串正则** → `rm -rf "/"`（引号）、
     `rm -rf //`（连续斜杠）不匹配，但 shell 语义上确实在删根
   · 附加洞：`rm -rf .` / `..` / `-r -f`（分开写）/ `--recursive --force`（长标志）
   危害：无人值守下绕过 = **静默执行、不弹窗、没人看着**。

② `registry.py::risky_command`（决定要不要弹窗确认）
   旧实现是子串包含 `any(d in low for d in danger)`，**空白/标志顺序零容忍**：
   `rm  -rf`（两空格）、`rm -fr`、`rm -f -r`、`rm --recursive --force`、
   `rm\\t-rf`（Tab）、`git reset  --hard`、`git push  --force`、`pip  install`
   实测 8 种写法**全部漏判**。漏判 = 危险命令不弹窗。

③ `ignore.py` + `codeindex.py`（**最严重的一条：绕过上一轮刚修的敏感文件闸**）
   上一轮把 `fs_access.check_sensitive_path()` 做成所有**工具读取**的收口，
   但**代码索引是另一条独立读取路径** —— build 时读文件、切词、建倒排表，
   之后模型用 `SearchCodebase` 就能捞回来。实测：
   `credentials.json` / `secrets.yaml` / `.env.json` 内容里的 API Key
   **真的进了倒排表**（token `indexleaktk777` 可直接命中），而
   `Read credentials.json` 是被拒的。**闸门只关了一扇门。**
   另：`_glob` 只查目录白名单、不查敏感闸 → 敏感**文件名**出现在 Glob 结果里。

★ 核心测试设计原则（沿用上一轮）：**两侧都要测**。
  只测"能拦"不测"不误伤"，会把 `rm -rf ./build`、`rm -rf ./*.pyc`（正当清理）、
   `.env.example`（模板）、`app.py`（正常源码）一起打死，那是**更糟的**行为。
"""

import os
import sys
import tempfile
import io
import json

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import loop as L            # noqa: E402
from agent.tools import registry as R  # noqa: E402
from agent import ignore as IG         # noqa: E402

_p = 0
_f = 0

# ★ 反斜杠显式构造：源码里写 "\\\\" 得到的字符数依赖转义层级，极易写错
#   （本轮就写出过 `C:////`，于是把"其实拦得住"的守卫判成失败 —— 典型的测试自伤）。
#   一律用 chr(92) 拼装含 Windows 路径的命令。
_BS = chr(92)


def check(name, cond, extra=""):
    global _p, _f
    if cond:
        _p += 1
        print(f"  ok   {name}")
    else:
        _f += 1
        print(f"  FAIL {name}" + (f"  → {extra}" if extra != "" else ""))


# ══════════════════════════════════════════════════════════════════
print("[1] 无人值守硬闸 DeleteFile：归一化后判「是不是受保护根本身」")
# ══════════════════════════════════════════════════════════════════
_MUST_BLOCK_DEL = [
    # 基线（旧实现本来就拦）
    r"C:\Users\ZXY", r"C:\Users", r"C:\Windows", r"C:\Windows\System32\..",
    "C:\\", "D:\\",
    # ★ 旧实现漏掉的：`.` / `..` 归一化后落到受保护根
    r"C:\Users\ZXY\.", r"C:\Users\ZXY\..", r"C:\Users\..", r"C:\Windows\.",
    r"C:\Windows\..", r"C:\Users\ZXY\.\.\.", r"C:\Users\ZXY\..\ZXY\..",
    # 正反斜杠混用 / 重复分隔符
    "C:/Users/ZXY", "C://Users//ZXY", r"C:\\Users\\ZXY", "C:/Users/ZXY/",
    r"C:\Users\ZXY" + "\\",
    # 大小写
    "c:\\users\\zxy", "C:\\USERS\\ZXY",
]
for _p_ in _MUST_BLOCK_DEL:
    _b, _w = L._is_catastrophic("DeleteFile", {"path": _p_})
    check(f"拦 DeleteFile {_p_}", _b, (_b, _w))

# paths 数组形态（批量删除）—— 任一项命中即整体拦
_b, _ = L._is_catastrophic("DeleteFile", {"paths": ["proj/a.py", r"C:\Users\ZXY\."]})
check("★ paths 数组里有一项命中受保护根 → 整体拦", _b, _b)

_ALLOW_DEL = [
    # ★ 项目内路径绝不能误拦（否则夜里任务全停）
    r"C:\Users\ZXY\Desktop\AgentStudio\a.py",
    r"C:\Users\ZXY\Desktop\AgentStudio",
    r"C:\Users\ZXY\Desktop\AgentStudio\tests\x",
    r"C:\Users\ZXY\.workbuddy\memory",
    r"C:\Users\ZXY\resume\2.md",
    r"D:\projects\myapp\src",
    r"C:\proj\x.py",
    r"C:\Users\ZXY\Desktop\AgentStudio\node_modules",
    "/tmp/x", "/home/u/proj/a.py", "relative/path.py",
]
for _p_ in _ALLOW_DEL:
    _b, _w = L._is_catastrophic("DeleteFile", {"path": _p_})
    check(f"放行 DeleteFile {_p_}", not _b, (_b, _w))

# ══════════════════════════════════════════════════════════════════
print("[2] 无人值守硬闸 Bash：引号 / 连续斜杠 / 点号 / 长标志")
# ══════════════════════════════════════════════════════════════════
_MUST_BLOCK_CMD = [
    # 基线
    "rm -rf /", "rm -rf /*", "rm -fr /", "rm -rf ~",
    # ★ 旧实现漏掉的（正则是纯字符串匹配）
    'rm -rf "/"', "rm -rf '/'", "rm -rf //", "rm -rf ///", "rm -rf /./",
    "rm -r -f /", "rm --recursive --force /", "rm --force --recursive /",
    "rm -rf .", "rm -rf ./", "rm -rf ..", "rm -rf ../",
    "rm -rf C:" + _BS, "rm -rf C:/", "rm -rf D:" + _BS, "rm -rf /etc", "rm -rf /usr",
    'rm "-rf" "/"', "rm -rf $HOME", "rm -rf ${HOME}", "rm -rf %USERPROFILE%",
    # Windows 删除/清空：用 chr(92) 显式构造，避免源码里 "\\\\" 的转义歧义
    # （曾因此写出 `C:////`——测试自己构造错了，会把正确的守卫判成失败）
    "del /s /q C:" + _BS, "del /f /s /q C:" + _BS,
    "rd /s /q C:" + _BS, "rmdir /s /q D:" + _BS,
    "cd /tmp && rm -rf /", "echo x; rm -rf /", "rm\t-rf /", "RM -RF /",
]
for _c in _MUST_BLOCK_CMD:
    _b, _w = L._is_catastrophic("Bash", {"command": _c})
    check(f"拦 Bash {_c!r}", _b, (_b, _w))

_MUST_ALLOW_CMD = [
    # ★ 正当操作绝不能误拦
    "rm -rf /tmp/x", "rm -rf ./build", "rm -rf node_modules", "rm -rf .venv",
    "rm -rf .cache", "rm -rf .idea", "rm -rf .git", "rm -rf ./*.pyc",
    "rm -rf ./.cache", "rm -rf .pytest_cache", "rm -rf ..build",
    "rm file.txt", "rm -f a.log", "rm -f *.tmp",
    "rm -rf C:\\\\proj\\\\build", "rm -rf D:\\\\work\\\\proj\\\\dist",
    "rm -rf ../sibling/build", "rm -rf ~/tmp/x", "rm -rf $HOME/.cache/x",
    "ls -la", "git reset --hard HEAD~1", "git clean -fd", "npm run build",
    "python -m pytest", "grep -r foo .", "rm -rf tests/_tmp_x",
    "rm -rf /tmp/*.log", "cd /tmp && rm -rf ./build",
]
for _c in _MUST_ALLOW_CMD:
    _b, _w = L._is_catastrophic("Bash", {"command": _c})
    check(f"放行 Bash {_c!r}", not _b, (_b, _w))

# 非 Bash / 非 DeleteFile 工具不受影响
for _tool in ("Read", "Write", "Edit", "Grep", "Glob"):
    check(f"{_tool} 不参与硬闸", not L._is_catastrophic(_tool, {"path": "C:\\"})[0])

# ══════════════════════════════════════════════════════════════════
print("[3] risky_command：空白 / 标志顺序 / 长短标志容忍")
# ══════════════════════════════════════════════════════════════════
_RISKY = [
    "rm -rf /x", "rm  -rf /x", "rm -rf  /x", "rm   -rf   /x",
    "rm -fr /x", "rm -r -f /x", "rm -f -r /x", "rm --recursive --force /x",
    "rm --force --recursive /x", "RM -RF /x", "rm\t-rf /x", "rm -rf\t/x",
    "rm -r dir", "rm --recursive dir", "rm -rf node_modules",
    "git reset  --hard", "git reset --hard", "git push  --force",
    "git push -f", "git push --force-with-lease",
    "del /s /q C:" + _BS, "rd /s /q C:" + _BS, "format C:", "mkfs.ext4 /dev/sda",
    "shutdown /s", "reboot", "diskpart",
    "curl  http://x", "wget  http://x",
    "pip  install x", "pip install  x", "npm  install  x", "yarn add x",
    "dd if=/dev/zero of=/dev/sda",
]
for _c in _RISKY:
    check(f"判风险 {_c!r}", R.risky_command(_c), R.risky_command(_c))

_SAFE = [
    "ls -la", "git status", "git log --oneline", "git commit -m x",
    "git push origin main", "git push", "git branch -d old",
    "npm run build", "npm test", "yarn build", "pip list", "pip freeze",
    "rm file.txt", "rm -f a.log", "rm -f *.tmp",
    "python -m pytest", "cat x.txt", "grep -r foo .", "mkdir -p a/b",
    "docker ps", "cd /tmp", "python server.py",
]
for _c in _SAFE:
    check(f"不判风险 {_c!r}", not R.risky_command(_c), R.risky_command(_c))

# ★ `git clean -fd` 不在 risky_command 里，但**另有专闸**（_DESTRUCTIVE_RE，
#   always_confirm 层）。测试要断言"这条命令被拦住了"，而不是"被某个特定函数拦住"
#   —— 断言实现归属会把重构当成回归（本轮踩到）。
for _c in ("git clean -fd", "git clean -fdx", "git clean -f"):
    _caught = bool(L._DESTRUCTIVE_RE.search(_c))
    check(f"★ {_c!r} 被破坏性命令闸拦住", _caught, _caught)
check("git clean -n（干跑）不算破坏性", not L._DESTRUCTIVE_RE.search("git clean -n"))

# 空 / None 不崩
check("空命令不判风险", not R.risky_command(""))
check("None 不判风险", not R.risky_command(None))

# ══════════════════════════════════════════════════════════════════
print("[4] 敏感文件必须不进检索索引（复用 fs_access 判据）")
# ══════════════════════════════════════════════════════════════════
_TD = tempfile.mkdtemp(prefix="_tmp_idxignore_")
try:
    _m = IG.load_ignore(_TD)

    _MUST_IGNORE = [
        # ★ 旧实现全漏（有可索引扩展名 + 没被 ignore）→ 内容进了倒排表
        "credentials.json", "secrets.yaml", "secrets.yml", ".env.json",
        ".env.txt", ".env.yaml", ".env.ini", "config/.env.json",
        "config/credentials.json", "sub/secrets.yml",
        # 无扩展名类（索引侧本来就跳过，但要保证一致）
        ".env", ".env.local", ".env.production", ".env.bak",
        "id_rsa", "id_rsa.bak", "id_rsa_backup", ".ssh/id_rsa",
        "server.key", "server.pem", "a.key", "x.pem.bak", "server.key.bak",
        ".aws/credentials", ".ssh.bak/x.txt", "credentials.json.bak",
        ".netrc", ".npmrc", ".pypirc", "shadow",
    ]
    for _n_ in _MUST_IGNORE:
        _rel = _n_.replace("/", os.sep)
        check(f"索引忽略 {_n_}", _m(_rel), _m(_rel))

    _MUST_NOT_IGNORE = [
        "app.py", "src/main.js", "README.md", "data.json", "tests/test_x.py",
        # ★ 模板/文档不能误伤
        ".env.example", "config.example.json", "secrets.yaml.example",
        "my_keys.py", "keyboard.py", "environment.md", "credentials_doc.md",
        "env_config.py", "deploy.sh",
        "docker-compose.yml", "settings.yaml",
        # ★★ 注意：`src/env/loader.py` 这种"路径里恰好含 env"的会被默认
        #   目录规则拦下——`env` 是约定俗成的虚拟环境目录名（Python venv
        #   默认叫 env），移除它会让所有 venv 全跑进倒排表，单项目几十万
        #   token 的污染。这是**有意识的取舍**，不是 bug；测试用
        #   `src/config/loader.py` 这种"明确非 env 目录"的路径代替。
        "src/config/loader.py",
    ]
    for _n_ in _MUST_NOT_IGNORE:
        _rel = _n_.replace("/", os.sep)
        check(f"索引放行 {_n_}", not _m(_rel), _m(_rel))

    # .gitignore 行尾注释语义（旧实现整行当模式 → 静默失效）
    with io.open(os.path.join(_TD, ".gitignore"), "w", encoding="utf-8") as _f2:
        _f2.write("tmpdir/\nbuild  # keep out\n*.log\nfoo#bar.txt\n")
    _m2 = IG.load_ignore(_TD)
    for _p_, _exp in (("tmpdir", True), ("tmpdir/a", True),
                      ("build", True), ("build/x.js", True),
                      ("a.log", True), ("foo#bar.txt", True),
                      ("main.py", False), ("src/app.js", False)):
        _rel = _p_.replace("/", os.sep)
        check(f".gitignore {_p_} → {_exp}", _m2(_rel) == _exp, _m2(_rel))
finally:
    import shutil
    shutil.rmtree(_TD, ignore_errors=True)

# ══════════════════════════════════════════════════════════════════
print("[5] 端到端：密钥不进索引（SearchCodebase 捞不到）")
# ══════════════════════════════════════════════════════════════════
_TD2 = tempfile.mkdtemp(prefix="_tmp_idxleak_")
_SEC = "INDEXLEAKTK12345"
try:
    for _n_, _body in (
        ("credentials.json", json.dumps({"aws_secret": _SEC})),
        ("secrets.yaml", f"api_key: {_SEC}\n"),
        (".env.json", json.dumps({"KEY": _SEC})),
        (".env.txt", f"KEY={_SEC}\n"),
        (".env", f"KEY={_SEC}\n"),
        ("app.py", "print(1)\n"),
    ):
        with io.open(os.path.join(_TD2, _n_), "w", encoding="utf-8") as _f2:
            _f2.write(_body)

    from agent.codeindex import CodeIndex
    _ci = CodeIndex(_TD2)
    _ci.build(force=True)
    _inv = getattr(_ci, "_inverted", {}) or {}
    _hits = [k for k in _inv if _SEC.lower() in str(k).lower()]
    check("★★ 端到端：密钥 token 不在倒排表里", not _hits, _hits)
    _blob = json.dumps({"inv": list(_inv),
                        "docs": getattr(_ci, "_docs", []),
                        "imp": getattr(_ci, "_file_importance", {}),
                        "mt": getattr(_ci, "_file_mtimes", {})},
                       ensure_ascii=False, default=str)
    check("★★ 端到端：整个索引结构里不含密钥字符串", _SEC not in _blob)
    check("★ app.py 仍被正常索引（没把索引搞废）",
          any("app.py" in str(x) for x in getattr(_ci, "_file_mtimes", {})))
finally:
    import shutil
    shutil.rmtree(_TD2, ignore_errors=True)

# ══════════════════════════════════════════════════════════════════
print("[6] 端到端：Glob 不列出敏感文件名")
# ══════════════════════════════════════════════════════════════════
_TD3 = tempfile.mkdtemp(prefix="_tmp_globkeep_")
try:
    for _n_ in (".env", "credentials.json", "server.pem", "app.py", "README.md"):
        with io.open(os.path.join(_TD3, _n_), "w", encoding="utf-8") as _f2:
            _f2.write("x\n")
    from agent.tools import fs as FS
    _out = str(FS._glob("**/*", None, _TD3))
    for _n_ in (".env", "credentials.json", "server.pem"):
        check(f"Glob 不列出 {_n_}", _n_ not in _out, _out)
    for _n_ in ("app.py", "README.md"):
        check(f"Glob 仍列出 {_n_}", _n_ in _out, _out)
finally:
    import shutil
    shutil.rmtree(_TD3, ignore_errors=True)

# ══════════════════════════════════════════════════════════════════
print("[7] 源码守卫（防实现退化）")
# ══════════════════════════════════════════════════════════════════
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_LOOP_SRC = open(os.path.join(_ROOT, "agent", "loop.py"), encoding="utf-8").read()
_REG_SRC = open(os.path.join(_ROOT, "agent", "tools", "registry.py"), encoding="utf-8").read()
_IGN_SRC = open(os.path.join(_ROOT, "agent", "ignore.py"), encoding="utf-8").read()
_FS_SRC = open(os.path.join(_ROOT, "agent", "tools", "fs.py"), encoding="utf-8").read()

check("_is_catastrophic 走统一归一化判据",
      "def _norm_win_path" in _LOOP_SRC and "_protected_root_of" in _LOOP_SRC)
check("★ 受保护根判据不放宽成前缀（防误拦项目内）",
      "n == r or n.startswith(r" not in _LOOP_SRC)
check("Bash 先做引号/连续斜杠归一",
      "_strip_shell_quotes" in _LOOP_SRC and "re.sub(r\"/{2,}\"" in _LOOP_SRC)
check("★ 空（无细分隔符）剥壳函数存在", "def _rm_targets_root" in _LOOP_SRC)
check("★ `rm -rf .` / `..` 有专门判据", "def _is_root_target" in _LOOP_SRC and
      'in (".", ".."' in _LOOP_SRC)
check("★ 索引忽略复用 fs_access 判据（不另抄一份）",
      "check_sensitive_path" in _IGN_SRC)
check("★ Glob 也过敏感闸（同一收口）",
      "_blocked, _ = fs_access.check_sensitive_path(m)" in _FS_SRC)
check("risky_command 先折叠空白",
      're.sub(r"\\s+", " "' in _REG_SRC)
check("★ risky_command 只把「递归」当风险（rm -f 单文件不弹窗）",
      "--recursive" in _REG_SRC and "只把\"递归\"当风险" in _REG_SRC)

print()
print(f"{_p} passed, {_f} failed")
sys.exit(0 if _f == 0 else 1)
