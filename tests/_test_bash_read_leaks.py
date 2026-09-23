"""Bash（子进程）读取路径的密钥泄漏防线测试（2026-09-23）。

═══ 它守什么 ═══

Read / Grep / CodeReview / Glob / 索引 / 归档 全部经 `fs_access`，但
**Bash 是唯一一条完全绕开它的路** —— 它是起一个真子进程跑 shell，压根
不认识 fs_access：

    cat .env            → 密钥直接进上下文
    type .env           → （Windows）同上
    cat config.json     → 本项目 26 个真 Key 一次性全出来
    python -c "print(open('.env').read())"  → 同上，且**无法靠解析命令拦住**

所以做两层，各管一半：

  ① **命令侧**（`_sensitive_read_in_command`）：读取类动词 + 显式文件路径
     → 过 `check_sensitive_path`。与 Read 工具同判据（点名 .env 就该拒绝）。
     边界（刻意）：`grep -r x .` 这种"给目录不给文件名"拦不住，靠 ② 兜。

  ② **结果侧**（`redact_output_secrets`）：不看命令怎么写的，只看输出里
     有没有**已知真值**。这条能兜住 ① 拦不住的所有写法（python/node/env/echo）。

═══ 过程中踩到的三个坑（都写进测试防回归）═══

坑 1 ★ **不能靠 `resolve_path` 的 err 判断**：
    `resolve_path` 对"不在白名单"和"命中敏感闸"返回**同一种形态**（err 非空）。
    写成 `if err: continue` 会把被敏感闸拦下的那条也当成"不归我管"跳过 ——
    实测 `cat .env` 完全放行，而**路径抽取逻辑明明是对的**。
    正解：自己拼绝对路径，只问 `check_sensitive_path`。

坑 2 ★ **读取动词后面要取所有非 flag token，不能只取第一个**：
    `head -n 5 .env` 的第一个非 flag token 是 `5`（`-n` 的取值），
    只取一个就把真路径漏掉了。

坑 3 ★ **两条防线的顺序不能反**：先做结构判据再做真值替换。
    反了的话结构正则会去匹配已被打码的半截字符串。

═══「该拦 / 不该拦」两张清单同等重要 ═══
把 `cat app.py` 也拦了会让 Bash 工具基本没法用 —— 那是比泄漏更糟的失败。
所以下面 B 组（负例）不是陪衬，是**核心**。
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.tools import exec_cmd as EC  # noqa: E402
from agent import fs_access as FA  # noqa: E402

_p = 0
_f = 0


def check(name, cond, extra=""):
    global _p, _f
    if cond:
        _p += 1
        print(f"  ok   {name}")
    else:
        _f += 1
        print(f"  FAIL {name}" + (f"  → {extra}" if extra != "" else ""))


_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SEP = os.sep

# ══════════════════════════════════════════════════════════════════
print("[1] 单元：路径抽取逻辑")
# ══════════════════════════════════════════════════════════════════
_EXTRACT = [
    ("cat .env", [".env"]),
    ("type .env", [".env"]),
    ("head -n 5 .env", ["5", ".env"]),     # ★ 坑 2
    ("cat app.py", ["app.py"]),
    ("echo hi && cat .env", [".env"]),
    ("cat .env | grep KEY", [".env"]),
    ("cat sub/.env", ["sub/.env"]),
    ("Get-Content -Encoding UTF8 .env", ["UTF8", ".env"]),
    ("echo 'cat .env'", []),               # echo 不是读取动词
    ("ls -la", []),
    ("python -c \"print(open('.env').read())\"", []),   # ① 拦不住，靠 ②
]
for cmd, want in _EXTRACT:
    got = EC._read_verb_paths(cmd)
    check(f"抽取 {cmd[:38]}", sorted(got) == sorted(want), f"got={got} want={want}")

# 星号/变量等元字符不当路径处理
check("★ glob 形态不提取（口径交给 Glob 工具）", EC._read_verb_paths("cat *.py") == [])
check("★ 含 $ 变量不提取", EC._read_verb_paths("cat $HOME/.env") == [])

# ══════════════════════════════════════════════════════════════════
print("[2] 端到端：命令侧 —— 该拦的拦（真跑子进程）")
# ══════════════════════════════════════════════════════════════════
_D = tempfile.mkdtemp(prefix="_tmp_bashgate_")
_SECRET = "sk-TESTSECRET-BASHCANARY-1122334455"
try:
    for rel, body in [(".env", "KEY=%s\n" % _SECRET),
                      ("sub/.env", "SUB=%s\n" % _SECRET),
                      ("app.py", "print('hello world')\n"),
                      ("notes.txt", "plain content here\n")]:
        _abs = os.path.join(_D, rel.replace("/", _SEP))
        os.makedirs(os.path.dirname(_abs), exist_ok=True)
        with open(_abs, "w", encoding="utf-8") as fh:
            fh.write(body)

    def _blocked(cmd):
        return "访问被拒绝" in str(EC._bash(cmd, _D, timeout=25))

    def _leaks(cmd):
        return _SECRET in str(EC._bash(cmd, _D, timeout=25))

    for cmd in ["cat .env", "type .env", "cat sub/.env",
                "head -n 5 .env", "tail -5 .env", "Get-Content .env",
                "echo hi && cat .env", "cat .env | findstr KEY"]:
        check(f"★★ 拦截 {cmd[:34]}", _blocked(cmd) and not _leaks(cmd), cmd)
finally:
    import shutil
    shutil.rmtree(_D, ignore_errors=True)

# ══════════════════════════════════════════════════════════════════
print("[3] 端到端：命令侧 —— 不该拦的放行（防误伤）")
# ══════════════════════════════════════════════════════════════════
_D2 = tempfile.mkdtemp(prefix="_tmp_bashok_")
try:
    with open(os.path.join(_D2, "app.py"), "w", encoding="utf-8") as fh:
        fh.write("print('hello world')\n")
    with open(os.path.join(_D2, "notes.txt"), "w", encoding="utf-8") as fh:
        fh.write("plain content here\n")

    def _out(cmd):
        return str(EC._bash(cmd, _D2, timeout=25))

    check("★ cat 普通源码放行", "hello world" in _out("cat app.py"), _out("cat app.py"))
    check("★ type 普通源码放行", "hello world" in _out("type app.py"), _out("type app.py"))
    check("★ cat 文本文件放行", "plain content" in _out("cat notes.txt"))
    check("★ echo 放行", "hello" in _out("echo hello"))
    check("★ python -c 放行", "2" in _out('python -c "print(1+1)"'))
    check("★ 重定向写文件不受路径闸影响", "访问被拒绝" not in _out("echo x > out.txt"))
finally:
    import shutil
    shutil.rmtree(_D2, ignore_errors=True)

# ══════════════════════════════════════════════════════════════════
print("[4] 端到端：结果侧 —— 已知真值脱敏（命令合法也能兜住）")
# ══════════════════════════════════════════════════════════════════
# 本项目自己的 config.json（名字不敏感、路径闸放行是正确的），
# 但内容里全是真 Key —— 必须靠结果侧脱敏。
_PROJ_CFG = os.path.join(_HERE, "config.json")
if os.path.isfile(_PROJ_CFG):
    import json as _json
    with open(_PROJ_CFG, encoding="utf-8") as fh:
        _cfg = _json.load(fh)
    _real = None
    for m in _cfg.get("models", []):
        k = m.get("api_key") or ""
        if len(k) >= 20 and k.startswith("sk-"):
            _real = k
            break
    if _real:
        # ① cat 整份配置
        _out = str(EC._bash("cat config.json", _HERE, timeout=30))
        check("★★ cat config.json 不泄漏真 Key", _real not in _out)
        check("★ cat config.json 结构仍可读（模型名在）",
              "deepseek" in _out or "models" in _out)
        check("★ 脱敏后明确告知了几处", "脱敏" in _out)

        # ② python 直接把值打出来（① 完全拦不住的写法）
        _code = ("python -c \"import json,sys;"
                 "print(json.load(open('config.json'))['models']"
                 "[0].get('api_key') or '')\"")
        _out2 = str(EC._bash(_code, _HERE, timeout=30))
        check("★★ python 读出真值也被脱敏", _real not in _out2, _out2[:120])

        # ③ 结构判据兜未知来源（`"api_key": "..."`
        _t = '{"api_key": "%s"}' % _real
        _m, _n = FA.mask_secrets_in_text(_t)
        check("★ 结构判据命中本项目真值", _n == 1 and _real not in _m, _m)
    else:
        print("  (跳过：config.json 里没有可用的 sk- 真值)")
else:
    print("  (跳过：无 config.json)")

# collect / redact 单元行为
_vals = FA.collect_project_secret_values(_HERE)
check("★ collect 能拿到一批项目密钥值", isinstance(_vals, set), type(_vals))
check("★ collect 只收「看起来像真密钥」的（不含短值）",
      all(len(v) >= 16 for v in _vals))
_txt, _cnt = FA.redact_output_secrets("no secrets here", _HERE)
check("★ redact 对无密钥文本返回原样", _txt == "no secrets here" and _cnt == 0)
check("★ redact 异常输入不炸", FA.redact_output_secrets(None, _HERE)[1] == 0)
check("★ collect 对不存在的目录返回空集",
      FA.collect_project_secret_values(os.path.join(_HERE, "__nope__")) == set())

# ══════════════════════════════════════════════════════════════════
print("[5] 源码守卫（防实现退化）")
# ══════════════════════════════════════════════════════════════════
_EC_SRC = open(os.path.join(_HERE, "agent", "tools", "exec_cmd.py"), encoding="utf-8").read()
_FA_SRC = open(os.path.join(_HERE, "agent", "fs_access.py"), encoding="utf-8").read()

check("存在命令侧路径闸", "def _sensitive_read_in_command" in _EC_SRC)
check("存在结果侧脱敏入口", "def _finalize_bash_text" in _EC_SRC)
check("★ fs_access 提供已知真值脱敏", "def redact_output_secrets" in _FA_SRC)
check("★ fs_access 提供项目密钥收集", "def collect_project_secret_values" in _FA_SRC)
check("★ 路径闸不依赖 resolve_path 的 err（踩过坑）",
      "check_sensitive_path(resolved)" in _EC_SRC)
check("★ _bash 入口调用了路径闸", "_sensitive_read_in_command(command, project_dir)" in _EC_SRC)
# 三条给模型的出口都要过脱敏（正常/超时/中止 三种返回）
check("★ 正常返回路径应用了脱敏", "out = _finalize_bash_text(out, project_dir)" in _EC_SRC)
check("★ 超时返回路径应用了脱敏",
      "return _finalize_bash_text(timeout_msg, project_dir)" in _EC_SRC)
check("★ 中止返回路径应用了脱敏",
      'return _finalize_bash_text("[命令已被停止]", project_dir)' in _EC_SRC)
check("★ 后台任务取输出也应用了脱敏", "text = _finalize_bash_text(_smart_decode(raw)" in _EC_SRC)
check("★ 逃生阀保留（环境变量可关）",
      'os.environ.get("AGENTSTUDIO_FS_ALLOW_SENSITIVE") == "1"' in _EC_SRC)

print()
print(f"{_p} passed, {_f} failed")
sys.exit(0 if _f == 0 else 1)
