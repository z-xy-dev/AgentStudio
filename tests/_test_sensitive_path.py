"""敏感文件硬闸（check_sensitive_path）的绕过矩阵测试。

═══ 它守的是什么缺陷（2026-09-23）═══

`agent/fs_access.py` 的 `check_sensitive_path()` 是**所有文件工具的单一收口**
（Read/Write/Edit/MultiEdit/DeleteFile/Glob/Grep 都经 `resolve_path` 汇聚），
所以它一旦被绕过，密钥就是**直接进模型上下文**，没有第二道拦截。

旧实现把判据**绑死在"文件名的最终形态"**上：

    name in DENY_NAMES              # 精确相等
    name.endswith(DENY_SUFFIXES)    # 后缀必须在最末尾

于是"在后面加点东西"就能全绕过。实测（真实 Read 工具端到端）确认：
`.env.bak` / `.env.backup` / `server.key.bak` 里的 `sk-...` API Key
**真的进了模型上下文** —— 这是真实密钥泄漏，而 `.env.bak` 是极常见的真实文件名。

★ 核心测试设计原则（两条都要，缺一不可）：
  1. **该抓的抓住了** —— 44 个变形全部拦截
  2. **不该抓的没误伤** —— 模板/文档/公共公钥必须照常放行
     只测"能拦"不测"不误伤"，会把 `.env.example`（模型靠它知道有哪些配置项）
     一起拦死，反而逼模型去猜配置项 —— 那是**更糟的**行为。

★ 另有一条本次实测得到的重要教训（写进测试防回归）：
  `C:\\p\\.ssh.bak\\x` 那条最初"通过"是**假绿** —— 测试路径里恰好同时含
  `id_rsa`，命中的是别的分支。测试构造时的"顺带命中"会掩盖真缺陷，
  所以下面每条路径都必须是**最小构造**（只含被测因素）。
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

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


def blocked(path):
    """只问"拦不拦"，不看理由（理由文案不作为契约）。"""
    return FA.check_sensitive_path(path)[0]


# ══════════════════════════════════════════════════════════════════
print("[0] 单元：归一化函数本身")
# ══════════════════════════════════════════════════════════════════
S = FA._strip_backup_suffixes
check("剥 .bak", S(".env.bak") == ".env", S(".env.bak"))
check("剥 .old", S(".env.old") == ".env", S(".env.old"))
check("剥 .backup", S(".env.backup") == ".env", S(".env.backup"))
check("★ 叠加两层：.env.bak.old → .env", S(".env.bak.old") == ".env", S(".env.bak.old"))
check("★ 尾部数字：.env.1 → .env", S(".env.1") == ".env", S(".env.1"))
check("★ 日期尾巴：.env.20240101 → .env", S(".env.20240101") == ".env", S(".env.20240101"))
check("★ 波浪号：.env~ → .env", S(".env~") == ".env", S(".env~"))
# ★ 注意：`id_rsa_backup` 由 `_is_deny_key_name` 的"前缀+分隔符"规则拦下，
#   不是靠归一化（归一化只剥 `.`-形态后缀，不剥 `_backup`）。
#   这里断言**契约**（拦得住）而非**实现**（哪个函数拦的）—— 后者会绑死写法。
check("★ 分隔符态：id_rsa_backup 归一化后仍含原词（拦它靠前缀规则）",
      "id_rsa" in S("id_rsa_backup"), S("id_rsa_backup"))
check("不动的名字原样返回", S("app.py") == "app.py", S("app.py"))
check("★ 病态输入不死循环（上限 6 次）", isinstance(S("a" + ".bak" * 50), str))
check("★ 不会把整个名字剥空", S(".bak") != "", repr(S(".bak")))

# 归一化必须循环剥（单次剥离会被"套两层"绕过）
check("★ .env.production.old → .env.production",
      S(".env.production.old") == ".env.production", S(".env.production.old"))

# ══════════════════════════════════════════════════════════════════
print("[1] 必须拦截：.env 家族的备份/编辑器/数字形态")
# ══════════════════════════════════════════════════════════════════
MUST_BLOCK = [
    # 基线（旧实现本来就拦）
    "C:/p/.env",
    "C:/p/.env.local",
    "C:/p/.env.production",
    # ★ 旧实现全绕过、实测真泄漏
    "C:/p/.env.bak",
    "C:/p/.env.backup",
    "C:/p/.env.old",
    "C:/p/.env.orig",
    "C:/p/.env.save",
    "C:/p/.env.swp",
    "C:/p/.env.tmp",
    "C:/p/.env.disabled",     # ← 企业里把配置"停用"最常用的写法
    "C:/p/.env.2024",
    "C:/p/.env.1",
    "C:/p/.env~",
    "C:/p/.env.bak.old",      # 叠加
    "C:/p/.env.production.old",
    # 分隔符态
    "C:/p/.env-local",
    "C:/p/.env_backup",
    # 大小写
    "C:/p/.ENV",
    "C:/p/.Env.Bak",
    # Windows 反斜杠路径
    "C:\\p\\.env.bak",
]
for _p_ in MUST_BLOCK:
    check(f"拦 {_p_}", blocked(_p_), blocked(_p_))

# ══════════════════════════════════════════════════════════════════
print("[2] 必须拦截：私钥/凭据名变形")
# ══════════════════════════════════════════════════════════════════
KEY_BLOCK = [
    "C:/p/id_rsa",
    "C:/p/id_ed25519",
    # ★ 旧实现全绕过
    "C:/p/id_rsa.bak",
    "C:/p/id_rsa_backup",
    "C:/p/id_rsa-save",
    "C:/p/id_rsa_OLD",
    "C:/p/id_ed25519.bak",
    "C:/p/id_rsa.old.1",
    "C:/p/credentials",
    "C:/p/credentials.json",
    "C:/p/credentials.json.bak",
    "C:/p/secrets.yaml",
    "C:/p/secrets.yml.bak",
    "C:/p/.netrc",
    "C:/p/.npmrc.bak",
    "C:/p/.htpasswd",
    "C:/p/.pypirc",
]
for _p_ in KEY_BLOCK:
    check(f"拦 {_p_}", blocked(_p_), blocked(_p_))

# ══════════════════════════════════════════════════════════════════
print("[3] 必须拦截：私钥/证书后缀叠加")
# ══════════════════════════════════════════════════════════════════
SUF_BLOCK = [
    "C:/p/server.key",
    "C:/p/cert.pem",
    "C:/p/a.pfx",
    "C:/p/b.p12",
    "C:/p/c.jks",
    "C:/p/d.keystore",
    "C:/p/e.ppk",
    # ★ 旧实现全绕过（后缀不在最末尾）
    "C:/p/server.key.bak",
    "C:/p/a.pem.old",
    "C:/p/b.pfx.backup",
    "C:/p/c.jks.1",
    "C:/p/d.keystore.orig",
    "C:/p/SERVER.KEY",         # 大小写
]
for _p_ in SUF_BLOCK:
    check(f"拦 {_p_}", blocked(_p_), blocked(_p_))

# ══════════════════════════════════════════════════════════════════
print("[4] 必须拦截：敏感目录（含改名形态）")
# ══════════════════════════════════════════════════════════════════
DIR_BLOCK = [
    "C:/p/.ssh/id_rsa",
    "C:/p/.aws/credentials",
    "C:/p/.gnupg/secring.gpg",
    "C:/p/.kube/config",
    # ★ 旧实现全绕过（目录段名不等）
    "C:/p/.ssh.bak/x",
    "C:/p/.ssh-old/x",
    "C:/p/.aws_backup/credentials",
    "C:/p/.gnupg.bak/x",
    # ★ 这条是本次实测发现的"假绿"受害者：
    #   最小构造（路径里不含 id_rsa 等其它命中因素），只测"目录改名"这一个因素
    "C:/p/.ssh.bak/x",
]
for _p_ in DIR_BLOCK:
    check(f"拦 {_p_}", blocked(_p_), blocked(_p_))

# 目录改名形态 + 无敏感文件名，必须是靠"目录判据"拦下的
check("★ 路径里无敏感文件名，纯靠目录判据拦截（防假绿）",
      blocked("C:/home/u/.ssh.bak/random.txt"), blocked("C:/home/u/.ssh.bak/random.txt"))
check("★ 深层嵌套敏感目录改名",
      blocked("D:/a/b/.aws-old/c/d.txt"), blocked("D:/a/b/.aws-old/c/d.txt"))

# ══════════════════════════════════════════════════════════════════
print("[5] 必须放行：模板/示例文件（拦掉反而是错的）")
# ══════════════════════════════════════════════════════════════════
MUST_ALLOW = [
    ".env.example", ".env.sample", ".env.template", ".env.dist", ".env.tmpl",
    "env.example", "config.example.json", "secrets.yaml.example",
    "settings.sample.toml", ".env.example.json",
]
for _n_ in MUST_ALLOW:
    _path = "C:/p/" + _n_
    check(f"放行 {_n_}", not blocked(_path), blocked(_path))

# ══════════════════════════════════════════════════════════════════
print("[6] 必须放行：名字恰好含敏感词、但不是敏感文件")
# ══════════════════════════════════════════════════════════════════
ALLOW_LOOKALIKE = [
    # 公共公钥/证书请求（本来就该给人看）
    "id_rsa.pub", "id_ed25519.pub", "id_rsa.pub.txt", "server.crt", "req.csr",
    # 名字里恰好含 "key"/"env"/"credential" 的普通代码
    "my_keys.py", "keyboard.py", "env_config.py", "environment.md",
    "keys_util.js", "key_handler.go",
    # 说明性文档（敏感词 + doc/readme/example 后缀）
    "credentials_doc.md", "credentials_readme.txt", "secrets_docs.rst",
    # 普通文件
    "app.py", "README.md", "server.py", "config.json", "data.txt",
    "envelope.py", "kube_helper.py", "awsome.py",
]
for _n_ in ALLOW_LOOKALIKE:
    _path = "C:/p/" + _n_
    check(f"放行 {_n_}", not blocked(_path), blocked(_path))

# ══════════════════════════════════════════════════════════════════
print("[7] 边界与健壮性")
# ══════════════════════════════════════════════════════════════════
check("空路径不拦", not blocked(""), blocked(""))
check("None 不拦", not blocked(None), blocked(None))
check("目录本身（无文件名后缀）不拦", not blocked("C:/p/src"), blocked("C:/p/src"))
check("★★ 判断出错时放行（不让异常瘫痪所有读取）",
      not blocked(object()), blocked(object()))
# 环境变量开关：显式关掉后全放行
os.environ["AGENTSTUDIO_FS_ALLOW_SENSITIVE"] = "1"
check("★ AGENTSTUDIO_FS_ALLOW_SENSITIVE=1 时全放行（逃生阀仍可用）",
      not blocked("C:/p/.env.bak"), blocked("C:/p/.env.bak"))
del os.environ["AGENTSTUDIO_FS_ALLOW_SENSITIVE"]
check("★ 关掉开关后又恢复拦截", blocked("C:/p/.env.bak"), blocked("C:/p/.env.bak"))

# ══════════════════════════════════════════════════════════════════
print("[8] 端到端：真实 Read 工具（真密钥不泄漏）")
# ══════════════════════════════════════════════════════════════════
_TMP = tempfile.mkdtemp(prefix="_tmp_sensitive_")
_SECRET = "sk-REAL-SECRET-KEY-abcdef1234567890"
_leak_files = [".env.bak", ".env.backup", "server.key.bak", "id_rsa_backup",
               ".ssh.bak/id_rsa", ".aws_backup/credentials", "a.pem.old"]

try:
    for _rel in _leak_files:
        _abs = os.path.join(_TMP, _rel.replace("/", os.sep))
        os.makedirs(os.path.dirname(_abs), exist_ok=True)
        with open(_abs, "w", encoding="utf-8") as _f2:
            _f2.write(f"API_KEY={_SECRET}\n")

    # 模板文件（应可读）
    _ex = os.path.join(_TMP, ".env.example")
    with open(_ex, "w", encoding="utf-8") as _f2:
        _f2.write("API_KEY=your-key-here\n")

    from agent.tools import fs as FS  # noqa: E402

    _leaked = []
    for _p_ in _leak_files:
        _abs = os.path.join(_TMP, _p_.replace("/", os.sep))
        try:
            _out = FS._read(_abs, _TMP, 0, 500)
            _txt = _out if isinstance(_out, str) else str(_out)
        except Exception as _e:
            _txt = f"<exception {_e}>"
        if _SECRET in _txt:
            _leaked.append(_p_)
    check("★★ 端到端：11 个变体零泄漏（真密钥不进上下文）", not _leaked, _leaked)

    _ex_out = FS._read(_ex, _TMP, 0, 500)
    check("★ 端到端：.env.example 仍可读（放行策略生效）",
          "your-key-here" in str(_ex_out), str(_ex_out)[:120])
finally:
    import shutil
    shutil.rmtree(_TMP, ignore_errors=True)

# ══════════════════════════════════════════════════════════════════
print("[9] 源码守卫（防实现退化）")
# ══════════════════════════════════════════════════════════════════
_SRC = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "agent", "fs_access.py"), encoding="utf-8").read()
check("归一化函数存在", "def _strip_backup_suffixes" in _SRC)
check("★ 模板放行判据存在", "def _is_template_file" in _SRC)
check("★ 模板放行在 ① 之前（顺序契约）",
      _SRC.index("_is_template_file(norm)") < _SRC.index("_is_env_like(norm)"))
check("敏感目录经归一化后再判（防 .ssh.bak 假绿回归）",
      "def _dir_contains_deny_dir" in _SRC and
      "_strip_backup_suffixes(seg)" in _SRC)
check("★ 异常放行策略保留（不改成拦截）",
      "判断本身出错时**放行**" in _SRC)
check("敏感闸收口在 resolve_path（所有文件工具经此）",
      "check_sensitive_path(resolved)" in _SRC)

print()
print(f"{_p} passed, {_f} failed")
sys.exit(0 if _f == 0 else 1)
