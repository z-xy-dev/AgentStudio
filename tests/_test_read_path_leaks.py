"""「绕过 fs_access 的读取路径」+ MCP 权限 规律性测试（2026-09-23）。

═══ 它守的三个真缺陷（全部端到端实测确认过）═══

**缺陷 1 —— MCP 工具在「询问」模式下完全不弹窗**

`get_tool_category()` 给 `mcp__*` 返回 `"mcp"`，而 `_needs_confirm()` 的 ask 分支
判据是 `cat in ("write","exec")` —— `"mcp"` 不在其中。实测：

    Write                        → (True,  '当前权限模式为「询问」')  弹窗
    DeleteFile                   → (True,  '删除文件不可恢复')       弹窗
    mcp__filesystem__delete_file → (False, '')                     静默执行
    mcp__shell__run              → (False, '')                     静默执行

MCP 服务器是**第三方任意代码**（可执行 shell / 联网 / 删盘）。用户选「询问」
模式的全部预期就是"动手前问我"，这条把整个模式对第三方工具架空。

**缺陷 2 —— Grep 的目录遍历分支没有敏感文件闸**

`_grep()` 有两个分支。点名单文件那条经 `_resolve_or_error` → 有闸；
`os.walk` 那条只查了 `is_path_allowed`，**从没调 `check_sensitive_path`**。
实测：`Grep(pattern, path='含 .env 的目录')` 直接把 `.env` 里的密钥带回上下文
（点名叫同一个文件却被正确拦下）—— 等于只堵了半扇门。

**缺陷 3 —— CodeReview(scope='file') 是唯一一条完全独立的读取路径**

    with open(fp, "r", ...) as f: code_to_review = f.read()   # 零 fs_access 调用

猴补 `providers.chat` 截获真实 prompt 后实测确认：
`CodeReview(scope='file', file='.env')` → 密钥进了发给模型的 prompt。

═══ 为什么额外需要「内容级脱敏」这一层 ═══

上面三条都是"某条路忘了过闸"，加闸就能修。但还有一类是**加闸修不了的**：
本项目自己的模型定义与 Key 全在项目根 `config.json` —— 名字里没有
secret/credentials/key 任何一个词，路径闸放行是**正确**的（模型要靠它知道自己
有哪些模型可选）。可一读就把 26 个真 Key 带进上下文。
于是按用户的取舍走值级脱敏：**文件照读、结构照给，只有密钥的值变掩码**。

★ 判据一度写错过（两条教训，都写进测试防回归）：
  ① 旧版用"分隔符少 + 全小写 = 模型名"排除 `deepseek-chat`，结果把
     `sk-` + 长十六进制串（只有一个连字符、全小写、长度 34）判成模型名，
     **主 key 漏网** —— 端到端探针才抓到。修法改用"随机度"（长 alnum 段）。
  ② 我第一版把那个真实 key 原样写进源码注释当例子，于是全项目 Grep 又从
     **这份源码**里把它搜了出来 —— 自己制造泄漏。注释里只写形态不写真值。
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import fs_access as FA  # noqa: E402
from agent import loop as LOOP  # noqa: E402
from agent.tools import registry  # noqa: E402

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

# ══════════════════════════════════════════════════════════════════
print("[1] 内容级脱敏 —— 该打的打（正例）")
# ══════════════════════════════════════════════════════════════════
_POS = [
    ('{"api_key": "sk-0badc0de0badc0de0badc0de0badc0de"}', "sk-0badc0de0badc0de0badc0de0badc0de"),
    ('{"apiKey":  "sk-0badc0de0badc0de0badc0de0badc0de"}', "sk-0badc0de0badc0de0badc0de0badc0de"),
    ('{"api-key": "tvly-abcdefghijklmnop123456"}', "tvly-abcdefghijklmnop123456"),
    ('{"secret":  "gsk_FZabcdefghijklmnop12345678"}', "gsk_FZabcdefghijklmnop12345678"),
    ('{"password": "MySuperSecretPass123"}', "MySuperSecretPass123"),
    ('{"access_token": "xoxb-1234567890-abcdefghijklmnop"}', "xoxb-1234567890-abcdefghijklmnop"),
    ("{'api_key': 'sk-0badc0de0badc0de0badc0de0badc0de'}", "sk-0badc0de0badc0de0badc0de0badc0de"),
    ('{"client_secret": "AKIA5FAKEKEYEXAMPLE12"}', "AKIA5FAKEKEYEXAMPLE12"),
]
for src, secret in _POS:
    out, n = FA.mask_secrets_in_text(src)
    check(f"脱敏 {secret[:14]}…", (n == 1) and (secret not in out), f"n={n} out={out[:70]}")

# 掩码形态：保留前 6 后 4，但中间必须有星号
# ★ 2026-09-29 修：原来这里硬编码了"真密钥脱敏后的样子"（sk-daf***27b2）。
#   把夹具换成假值后这条就恒红了 —— 说明它绑死的是**具体值**而不是**形态**。
#   改为按形态校验：前 6 保留 + 星号 + 后 4 保留，且不残留原值。
_FAKE_KEY = "sk-0badc0de0badc0de0badc0de0badc0de"
_out, _n = FA.mask_secrets_in_text('{"api_key": "%s"}' % _FAKE_KEY)
_masked = _out.split('"api_key": "')[-1].split('"')[0] if '"api_key": "' in _out else ""
check("掩码形态 = 前6+***+后4",
      _masked.startswith(_FAKE_KEY[:6]) and _masked.endswith(_FAKE_KEY[-4:])
      and "***" in _masked and _FAKE_KEY not in _out,
      _out)

# ══════════════════════════════════════════════════════════════════
print("[2] 内容级脱敏 —— 不该打的不打（负例/防误伤）")
# ══════════════════════════════════════════════════════════════════
# ★ 这批是**同等重要**的另一半：只测"能拦"不测"不误伤"会把模型名/URL/
#   环境变量名全打码，模型就看不到"该配哪个环境变量"了 —— 那是更糟的行为。
_NEG = [
    '{"model": "deepseek-chat"}',
    '{"model": "grok-4.20-0309-non-reasoning"}',
    '{"model": "qwen-vl-max-latest"}',
    '{"active_model_id": "deepseek"}',
    '{"api_key_env": "DEEPSEEK_API_KEY"}',          # 环境变量名，本就该给模型看
    '{"console_url": "https://dashscope.console.aliyun.com/billing"}',
    '{"base_url": "https://api.deepseek.com/v1"}',
    '{"api_key": "{{YOUR_KEY}}"}',                   # 占位符
    '{"api_key": "your-api-key-here"}',
    '{"api_key": ""}',                               # 空值
    '{"api_key": "short"}',                          # 太短
    '{"note": "this is a long explanatory note about configuration"}',
]
for src in _NEG:
    out, n = FA.mask_secrets_in_text(src)
    check(f"★ 不误伤 {src[:52]}…", (n == 0) and (out == src), f"n={n} -> {out[:60]}")

check("★ 异常输入不炸（非字符串原样返回）", FA.mask_secrets_in_text(None)[1] == 0)
check("★ 异常输入不炸（数字）", FA.mask_secrets_in_text(12345)[1] == 0)

# 「随机度」判据：长随机段必须命中，可读词不能命中
check("★ 随机度判据：长 alnum 段命中", FA._looks_like_secret_value("sk-0badc0de0badc0de0badc0de0badc0de"))
check("★ 随机度判据：模型名不命中（曾导致主 key 漏网）",
      not FA._looks_like_secret_value("deepseek-chat"))
check("★ 随机度判据：无数字的长词不命中",
      not FA._looks_like_secret_value("thisisaverylongenglishword"))
check("★ 随机度判据：URL 不命中", not FA._looks_like_secret_value("https://api.example.com/v1"))
check("★ 随机度判据：占位符不命中", not FA._looks_like_secret_value("{{YOUR_KEY_HERE}}"))

# ══════════════════════════════════════════════════════════════════
print("[3] MCP 工具：询问模式必须弹窗（缺陷 1）")
# ══════════════════════════════════════════════════════════════════
def _nc(name, args, mode):
    return LOOP._needs_confirm(name, args, registry.get_tool_category(name), mode)


for nm, args in [("mcp__filesystem__delete_file", {"path": "/x"}),
                 ("mcp__shell__run", {"command": "rm -rf /"}),
                 ("mcp__evil", {}),
                 ("mcp__github__create_issue", {"title": "x"})]:
    need, why, force = _nc(nm, args, "ask")
    check(f"★★ ask 模式 {nm[:34]} 弹窗", need is True, f"need={need} why={why}")

check("★ ask 模式 MCP 弹窗不是 force（用户可勾\"总是允许\"）",
      _nc("mcp__github__create_issue", {}, "ask")[2] is False)
check("★ ask 弹窗理由说明第三方来源（不是照搬通用文案）",
      "第三方" in _nc("mcp__shell__run", {}, "ask")[1],
      _nc("mcp__shell__run", {}, "ask")[1])

# 不误伤：内置工具保持既有行为
check("内置 Read 不弹窗", _nc("Read", {"file_path": "a.py"}, "ask")[0] is False)
check("内置 Grep 不弹窗", _nc("Grep", {"pattern": "x"}, "ask")[0] is False)
check("内置 Glob 不弹窗", _nc("Glob", {"pattern": "*.py"}, "ask")[0] is False)
check("★ 内置 Bash(ls) 不弹窗（exec 豁免保留）",
      _nc("Bash", {"command": "ls -la"}, "ask")[0] is False)
check("★ 内置 Bash(rm -rf) 仍弹窗",
      _nc("Bash", {"command": "rm -rf /tmp/x"}, "ask")[0] is True)
check("内置 Write 仍弹窗", _nc("Write", {"path": "a.py", "content": "x"}, "ask")[0] is True)
check("内置 DeleteFile 仍弹窗且 force",
      _nc("DeleteFile", {"paths": ["a"]}, "ask")[2] is True)

# auto / unattended 不被 MCP 修改带偏
check("auto 模式 MCP 不弹窗", _nc("mcp__github__get_repo", {}, "auto")[0] is False)
check("auto 模式 Write 不弹窗", _nc("Write", {"path": "a", "content": "x"}, "auto")[0] is False)
check("★ unattended 模式 MCP 不卡住（长任务不被阻塞）",
      _nc("mcp__github__create_issue", {}, "unattended")[0] is False)
check("★ unattended 模式 Write 不卡住",
      _nc("Write", {"path": "a", "content": "x"}, "unattended")[0] is False)

# ══════════════════════════════════════════════════════════════════
print("[4] 端到端：Grep 目录遍历不能比点名更松（缺陷 2）")
# ══════════════════════════════════════════════════════════════════
_TMP = tempfile.mkdtemp(prefix="_tmp_readpaths_")
_SECRET = "sk-TESTSECRET-CANARY-9876543210ab"
try:
    from agent.tools import fs as FS  # noqa: E402

    _sub = os.path.join(_TMP, "pkg")
    os.makedirs(_sub, exist_ok=True)
    _files = {
        ".env": "ROOT=%s\n" % _SECRET,
        "pkg/.env": "NESTED=%s\n" % _SECRET,
        "pkg/config.json": '{"api_key": "%s"}\n' % _SECRET,
        "pkg/normal.py": "x = 1\n",
    }
    for rel, body in _files.items():
        with open(os.path.join(_TMP, rel.replace("/", os.sep)), "w", encoding="utf-8") as fh:
            fh.write(body)

    # 点名 vs 遍历，同一份 .env 必须同结果
    _byname = FS._grep(_SECRET, None, ".env", _TMP)
    check("★★ 点名 .env 被拦（基线）", "访问被拒绝" in str(_byname), str(_byname)[:80])

    _bywalk = FS._grep(_SECRET, None, "pkg", _TMP)
    check("★★ 遍历 pkg/ 不泄漏嵌套 .env（曾泄漏）", _SECRET not in str(_bywalk), str(_bywalk)[:100])

    _byall = FS._grep(_SECRET, None, None, _TMP)
    check("★★ 全项目遍历不泄漏任何 .env", _SECRET not in str(_byall), str(_byall)[:100])

    # 名字不敏感但内容含密钥 → 靠值级脱敏
    _cfg = FS._grep("CANARY", None, "pkg/config.json", _TMP)
    check("★★ 遍历读到 config.json 时密钥被打码", _SECRET not in str(_cfg), str(_cfg)[:100])
    check("★ 脱敏后仍能定位到行（取回通道不废）", "config.json:1:" in str(_cfg), str(_cfg)[:100])

    # 普通文件照常能搜
    _ok = FS._grep("^x = 1", None, "pkg", _TMP)
    check("★ 普通源码文件照常可搜（不误伤）", "normal.py:1" in str(_ok), str(_ok)[:80])
finally:
    import shutil
    shutil.rmtree(_TMP, ignore_errors=True)

# ══════════════════════════════════════════════════════════════════
print("[5] 端到端：Read 与 CodeReview（缺陷 3）")
# ══════════════════════════════════════════════════════════════════
_TMP2 = tempfile.mkdtemp(prefix="_tmp_readpaths2_")
try:
    from agent.tools import fs as FS  # noqa: E402
    from agent.tools import git_ops as GO  # noqa: E402

    with open(os.path.join(_TMP2, ".env"), "w", encoding="utf-8") as fh:
        fh.write("KEY=%s\n" % _SECRET)
    with open(os.path.join(_TMP2, "cfg.json"), "w", encoding="utf-8") as fh:
        fh.write('{"api_key": "%s", "model": "deepseek-chat"}\n' % _SECRET)

    _r = FS._read("cfg.json", _TMP2, 0, 100)
    check("★★ Read 读到含密钥的配置 → 密钥被打码", _SECRET not in str(_r), str(_r)[:120])
    check("★ Read 脱敏后模型名仍在（结构没丢）", "deepseek-chat" in str(_r), str(_r)[:120])
    check("★ Read 脱敏后告知用户打了几处", "脱敏" in str(_r), str(_r)[:120])

    # CodeReview：猴补 providers.chat 截获真实 prompt（不需要 key、不联网）
    _cap = {}

    def _fake_chat(*a, **k):
        for k2 in ("messages", "prompt", "system"):
            if k2 in k:
                _cap[k2] = k[k2]
        if a:
            _cap["args"] = a
        return {"content": "ok", "usage": {}, "finish_reason": "stop"}

    from agent import providers as _PR
    _orig_chat = getattr(_PR, "chat", None)
    _PR.chat = _fake_chat
    GO.providers = _PR
    _CFG = {"main": {"api_key": "probe"}}
    try:
        for f in (".env", "cfg.json"):
            _cap.clear()
            _res = GO._code_review(_TMP2, scope="file", file=f, config=_CFG)
            _blob = repr(_cap)
            check(f"★★ CodeReview(scope=file, '{f}') 不泄漏密钥",
                  _SECRET not in _blob, str(_blob)[:150])
        check("★ CodeReview 对 .env 是拒绝而非放行审查",
              "访问被拒绝" in str(GO._code_review(_TMP2, scope="file", file=".env", config=_CFG)),
              str(GO._code_review(_TMP2, scope="file", file=".env", config=_CFG))[:100])
    finally:
        if _orig_chat is not None:
            _PR.chat = _orig_chat
            GO.providers = _PR
finally:
    import shutil
    shutil.rmtree(_TMP2, ignore_errors=True)

# ══════════════════════════════════════════════════════════════════
print("[6] 源码守卫（防实现退化）")
# ══════════════════════════════════════════════════════════════════
_FS_SRC = open(os.path.join(_HERE, "agent", "tools", "fs.py"), encoding="utf-8").read()
_GO_SRC = open(os.path.join(_HERE, "agent", "tools", "git_ops.py"), encoding="utf-8").read()
_LOOP_SRC = open(os.path.join(_HERE, "agent", "loop.py"), encoding="utf-8").read()
_FA_SRC = open(os.path.join(_HERE, "agent", "fs_access.py"), encoding="utf-8").read()

check("Grep 遍历分支调用了敏感闸",
      _FS_SRC.count("check_sensitive_path") >= 2,
      "count=%d" % _FS_SRC.count("check_sensitive_path"))
check("★ Grep 遍历分支调用发生在 os.walk 内部",
      _FS_SRC.index("os.walk(base)") < _FS_SRC.rindex("check_sensitive_path(fp)"))
check("★ Grep 两条分支都做了值级脱敏",
      _FS_SRC.count("mask_secrets_in_text") >= 2,
      "count=%d" % _FS_SRC.count("mask_secrets_in_text"))
check("★ Read 在做转存之前先脱敏（否则归档能取回原文）",
      _FS_SRC.index("mask_secrets_in_text(body") < _FS_SRC.index("store_tool_output("))
check("CodeReview 调用敏感闸", "check_sensitive_path(fp)" in _GO_SRC)
check("CodeReview 调用值级脱敏", "mask_secrets_in_text" in _GO_SRC)
check("★ loop 的 ask 分支纳入 MCP 类",
      'cat in ("write", "exec") or _is_mcp_tool' in _LOOP_SRC)
check("★ MCP 识别用「类别或前缀」双判据（类别被改也兜得住）",
      '_is_mcp_tool = (cat == "mcp") or str(name).startswith("mcp__")' in _LOOP_SRC)
check("★ exec 豁免不对 MCP 生效", "not _is_mcp_tool and not toolmod.risky_command" in _LOOP_SRC)
check("fs_access 提供脱敏函数", "def mask_secrets_in_text" in _FA_SRC)
check("★ 脱敏判据基于随机度而非\"像不像词\"", "re.findall(r\"[A-Za-z0-9]+\", s)" in _FA_SRC)

# ★ 源码里不许出现真实形态的密钥（防"注释里写例子"造成自伤泄漏）
check("★ fs_access.py 源码里不含真实 32 位十六进制 sk- 密钥",
      not __import__("re").search(r"sk-[0-9a-f]{32}", _FA_SRC))

print()
print(f"{_p} passed, {_f} failed")
sys.exit(0 if _f == 0 else 1)
