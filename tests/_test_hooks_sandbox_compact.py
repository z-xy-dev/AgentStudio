# -*- coding: utf-8 -*-
"""P8 测试：pre_tool 钩子 / 敏感文件硬闸 / 手动压缩

三块都要覆盖"正向生效"和"反向不误伤"：
  A. 钩子三态语义      —— allow / deny / 不表态，且崩溃绝不等于拒绝
  B. allow 不许越权    —— 删盘类操作即使在 allow 下也必须拦
  C. deny 的回告措辞   —— 不能把"钩子拒绝"说成"用户拒绝"
  D. 敏感文件闸门      —— .env / 私钥 / .ssh 拦下，普通文件不受影响
  E. 闸门位置          —— 拦在 resolve_path 收口处（所有文件工具共用）
  F. 手动压缩 focus    —— 进提示词，且不取消 6 类必留信息
  G. 压缩端点契约      —— 失败不写盘、原子写、归档路径回告
  H. 前端接线          —— 按钮/模态/脚本按名字对得上
"""
import io
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_ok = 0
_fail = 0
_msgs = []


def check(name, cond, extra=""):
    global _ok, _fail
    if cond:
        _ok += 1
    else:
        _fail += 1
        _msgs.append("%s %s" % (name, ("| " + str(extra)) if extra else ""))


def read(p):
    fp = os.path.join(ROOT, p)
    if p == "server.py":
        # 2026-09-23 blueprint 拆分：服务端源码分布在 server.py + webapp/*.py，
        # 合并读取并把 @bp.route 归一化回 @app.route（机械改名，断言语义不变）。
        import glob as _glob
        parts = []
        with io.open(fp, "r", encoding="utf-8") as f:
            parts.append(f.read())
        for q in sorted(_glob.glob(os.path.join(ROOT, "webapp", "*.py"))):
            with io.open(q, "r", encoding="utf-8") as f:
                parts.append(f.read())
        return "\n".join(parts).replace("@bp.route", "@app.route")
    with io.open(fp, "r", encoding="utf-8") as f:
        return f.read()


def extract(src, start, end, what=""):
    """按锚点切一段源码。找不到就返回空串（会连带断言失败，便于定位）。"""
    i = src.find(start)
    if i < 0:
        return ""
    j = src.find(end, i)
    if j < 0:
        return ""
    return src[i:j]


LOOP = read("agent/loop.py")
FSACC = read("agent/fs_access.py")
SRV = read("server.py")
HTML = read("index.html")
CMPJS = read("static/js/app.compact.js")
CMP = read("agent/compaction.py")

# ══════════════════════════════════════════════════════════════
# A. 钩子三态语义
# ══════════════════════════════════════════════════════════════
hsrc = extract(LOOP, "def _run_pre_tool_hooks", "def _needs_confirm")
check("A1 _run_pre_tool_hooks 存在", bool(hsrc))

# 三态返回值：("", "", "") 不表态
check("A2 无钩子时返回不表态", 'return "", "", ""' in hsrc)
check("A3 解析 allow", '"allow"' in hsrc and '_l in ("allow", "deny")' in hsrc)
check("A4 解析 deny", '"deny"' in hsrc)
# 关键：超时/异常必须"不表态"而不是 deny
check("A5 超时按不表态处理（不是拒绝）",
      "超时" in hsrc and 'return "", f"[pre_tool 钩子' in hsrc,
      "超时分支必须返回空 verdict")
check("A6 异常按不表态处理（不是拒绝）",
      "按不表态处理" in hsrc)
# 钩子崩溃不能拦下工具 —— 这是最容易写反的地方
_except_block = extract(hsrc, "except Exception as e:", "return \"\", \"\"")
check("A7 异常分支不返回 deny", "deny" not in _except_block.replace("不表态", ""),
      _except_block[:200])
check("A8 钩子超时默认值有限（不会挂住整个任务）",
      "_h_get_timeout" in hsrc or 'h.get("timeout", 10)' in hsrc)
# 环境变量契约
for _v in ("AGENTSTUDIO_TOOL", "AGENTSTUDIO_TOOL_ARGS", "AGENTSTUDIO_TOOL_DIGEST"):
    check("A9 钩子环境变量 %s" % _v, _v in hsrc)
check("A10 钩子输出面向用户可见（不静默拦截）",
      'emit({"type": "notice"' in extract(LOOP, "if _verdict == \"deny\"", "need_confirm, confirm_reason"))

# A11 结构化路径 —— 本轮真缺陷：digest 是给人看的摘要，
#     Write 的 digest 形如 "a.md（写入 5 字符）"，钩子写 endswith('.md') 永假，
#     表现为"钩子配了却从不拦截"。必须提供可可靠判断的结构化字段。
check("A11 提供 AGENTSTUDIO_TOOL_PATHS（结构化路径）",
      "AGENTSTUDIO_TOOL_PATHS" in hsrc)
check("A12 _tool_paths 存在", "def _tool_paths" in LOOP)
check("A13 digest 被明确标注为「仅供展示，不要用它判断」",
      "仅供展示" in HTML or "不要用它做判断" in HTML)
check("A14 HTML 指引按后缀过滤要用 PATHS",
      "AGENTSTUDIO_TOOL_PATHS" in HTML and "按后缀过滤" in HTML)

# ══════════════════════════════════════════════════════════════
# B. allow 不许越过灾难闸
# ══════════════════════════════════════════════════════════════
perm = extract(LOOP, "need_confirm, confirm_reason, force_confirm = _needs_confirm(", "ent[\"allowed\"] = True")
check("B1 权限段存在", bool(perm))
# 顺序铁律：_is_catastrophic 必须在 verdict==allow 之前判
_i_cat = perm.find("_catastrophic, _cat_why = _is_catastrophic")
_i_allow = perm.find('elif _verdict == "allow"')
check("B2 灾难闸在 allow 之前（顺序关键）",
      0 <= _i_cat < _i_allow, "cat=%d allow=%d" % (_i_cat, _i_allow))
check("B3 灾难命中时 force_confirm=True（不可放行）",
      "_catastrophic:" in perm and "True, f\"高危操作：{_cat_why}\", True)" in perm)
# allow 只在 _needs_confirm 之后生效：catastrophic 命中时 elif 不会走
check("B4 allow 走 elif（catastrophic 优先）", "elif _verdict == \"allow\"" in perm)

# ══════════════════════════════════════════════════════════════
# C. deny 的回告措辞
# ══════════════════════════════════════════════════════════════
deny = extract(LOOP, "_hook_denied = _prep", "else:\n                        out = \"[用户拒绝了该操作]\"")
check("C1 钩子拒绝分支存在", bool(deny))
check("C2 措辞明确区分「不是用户拒绝」",
      "不是用户临时拒绝" in deny or "不是用户拒绝" in deny)
check("C3 要求换做法而不是原样重试", "不要原样重复这次调用" in deny)
check("C4 把钩子输出回给模型", "hook_output" in deny or "钩子输出" in deny)
# 用户拒绝依然是单独的措辞（不能被钩子分支吃掉）
check("C5 用户拒绝的措辞仍在", 'out = "[用户拒绝了该操作]"' in LOOP)

# ══════════════════════════════════════════════════════════════
# D. 敏感文件闸门
# ══════════════════════════════════════════════════════════════
sys.path.insert(0, ROOT)
from agent import fs_access  # noqa: E402

_must_block = [
    r"C:\proj\.env",
    r"C:\proj\.env.local",
    r"C:\proj\config\.env.production",
    r"C:\proj\keys\id_rsa",
    r"C:\proj\keys\server.pem",
    r"C:\proj\cert\client.p12",
    r"C:\Users\me\.ssh\id_ed25519",
    r"C:\proj\.aws\credentials",
    r"C:\proj\.npmrc",
    r"C:\proj\mykey.KEY",
]
for p in _must_block:
    b, why = fs_access.check_sensitive_path(p)
    check("D1 拦下 %s" % os.path.basename(p), b, why)

_must_pass = [
    r"C:\proj\server.py",
    r"C:\proj\README.md",
    r"C:\proj\src\env.js",          # 名字含 env 但不是 .env
    r"C:\proj\environment.md",
    r"C:\proj\keyboard.py",         # 含 key 但不是 .key 后缀
    r"C:\proj\monkey.txt",
    r"C:\proj\data\config.json",
    r"C:\proj\.gitignore",
    r"C:\proj\keynotes\a.txt",      # 目录名含 keynotes
]
for p in _must_pass:
    b, why = fs_access.check_sensitive_path(p)
    check("D2 放行 %s" % os.path.basename(p), not b, why)

# .ssh 目录命中，但"名叫 .ssh 的普通文件"也算命中（合理）
b, _ = fs_access.check_sensitive_path(r"C:\proj\.ssh")
check("D3 .ssh 目录本身也拦", b)
# 空/异常输入不能误拦
check("D4 空路径不拦", fs_access.check_sensitive_path("")[0] is False)
check("D5 None 不拦", fs_access.check_sensitive_path(None)[0] is False)
# 逃生开关
os.environ["AGENTSTUDIO_FS_ALLOW_SENSITIVE"] = "1"
try:
    check("D6 环境变量可关闭该闸（显式逃生口）",
          fs_access.check_sensitive_path(r"C:\proj\.env")[0] is False)
finally:
    os.environ.pop("AGENTSTUDIO_FS_ALLOW_SENSITIVE", None)

# ══════════════════════════════════════════════════════════════
# E. 闸门位置：收口在 resolve_path
# ══════════════════════════════════════════════════════════════
rp = extract(FSACC, "def resolve_path", "def add_directory")
check("E1 resolve_path 里调用敏感闸", "check_sensitive_path" in rp)
# 必须在目录白名单之后（两关都过才放行）
_i_allow2 = rp.find("is_path_allowed")
_i_sens = rp.find("check_sensitive_path(resolved)")
check("E2 敏感闸在目录白名单之后", 0 <= _i_allow2 < _i_sens)
check("E3 拒绝时给模型明确说明（避免反复重试）",
      "请不要反复重试" in rp)
check("E4 拒绝文案解释了为什么读不到", "是硬性规则" in rp)
# 文案里"为什么"来自 check_sensitive_path 的 reason，逐个类型验证真的说清了原因
# ★ 2026-09-23 更新：判据从"精确名"改为"归一化 + 模式判"后，`.env` 家族从
#   原 DENY_NAMES 分支移到了**独立的 .env 分支**，文案相应细化为
#   「是 .env 凭据/密钥类文件」。"凭据"这个关键词仍然保留（.env 里装的就是凭据），
#   所以对 D6/E4b 的既有断言继续保持兼容 —— 改文案不应悄悄改对外契约。
for _p, _kw in ((r"C:\p\.env", "凭据"), (r"C:\p\a.pem", "私钥"),
                (r"C:\p\.ssh\id_ed25519", "凭据"),   # 先命中文件名规则，原因同样准确
                (r"C:\p\.ssh\known_hosts", "敏感目录")):
    _b, _why = fs_access.check_sensitive_path(_p)
    check("E4b 原因说清了类型：%s" % os.path.basename(_p), _b and _kw in _why, _why)

# 真实端到端：resolve_path 对 .env 报错，对正常文件通过
import tempfile  # noqa: E402
_td = tempfile.mkdtemp(prefix="_p8_")
try:
    with io.open(os.path.join(_td, ".env"), "w", encoding="utf-8") as f:
        f.write("SECRET=1\n")
    with io.open(os.path.join(_td, "app.py"), "w", encoding="utf-8") as f:
        f.write("print(1)\n")
    _r1, _e1 = fs_access.resolve_path(".env", _td)
    _r2, _e2 = fs_access.resolve_path("app.py", _td)
    check("E5 真实调用：.env 被拒", _r1 is None and _e1, _e1)
    check("E6 真实调用：普通文件放行", _r2 is not None and not _e2, _e2)
finally:
    import shutil
    shutil.rmtree(_td, ignore_errors=True)

# ══════════════════════════════════════════════════════════════
# F. 手动压缩：focus 进提示词但不取消必留信息
# ══════════════════════════════════════════════════════════════
ch = extract(LOOP, "def _compress_history", "def _user_message")
check("F1 _compress_history 有 focus 形参", "focus=\"\"" in ch)
check("F2 focus 注入提示词", "用户本次特别要求保留的重点" in ch)
check("F3 focus 不取消 6 类必留信息（追加而非替换）",
      "6 类必留信息全都保留的前提下" in ch)
check("F4 focus 长度截断（防注入超长文本）", "str(focus)[:1000]" in ch)
check("F5 focus 为空时提示词不变",
      'if str(focus or "").strip() else ""' in ch)
# 系统提示词仍然来自 compaction（质量层唯一真源）
check("F6 摘要 system 仍走 compaction.build_compact_system_prompt",
      "compaction.build_compact_system_prompt(project_dir)" in ch)
check("F7 归档仍在压缩前执行", "archive_transcript" in ch)

# ══════════════════════════════════════════════════════════════
# G. 压缩端点契约
# ══════════════════════════════════════════════════════════════
pv = extract(SRV, "def api_compact_preview", "def api_compact(")
ck = extract(SRV, "def api_compact(", "@app.route(\"/api/tokens/count\"")
check("G1 preview 端点存在", bool(pv))
check("G2 preview 不调用模型（真预览不花钱）",
      "providers.chat" not in pv and "_compress_history" not in pv)
check("G3 preview 不写盘", "json.dump" not in pv and "os.replace" not in pv)
check("G4 preview 回告归档目录", "archive_dir" in pv)
check("G5 preview 回告工具参数规模（让用户看到「写了什么」会保住）",
      "tool_args_chars" in pv)
check("G6 preview 回告项目自定义必留项", "has_custom" in pv)

check("G7 compact 端点存在", bool(ck))
check("G8 复用 _compress_history（两条路径同源）",
      "agent_loop._compress_history" in ck)
check("G9 传了 focus", "focus=focus" in ck)
check("G10 摘要为空时明确失败", "压缩未能产出摘要" in ck)
# 最重要：失败不写盘
_empty_idx = ck.find("压缩未能产出摘要")
_write_idx = ck.find("conv[\"messages\"] = new_msgs")
check("G11 空摘要分支在写盘之前 return", 0 <= _empty_idx < _write_idx,
      "empty=%d write=%d" % (_empty_idx, _write_idx))
check("G12 原子写盘（tmp + os.replace）",
      'p + ".tmp"' in ck and "os.replace(tmp, p)" in ck)
check("G13 写盘失败也中止（不留半截会话）", "写入会话失败，已放弃压缩" in ck)
check("G14 会话太短拒绝", "会话太短，无需压缩" in ck)
check("G15 压缩后提醒「先读再改」", "先把它读一遍再改" in ck)
check("G16 压缩后提醒「没有原始记忆」", "原始对话记忆" in ck)
check("G17 keep_tail 有上下界（不会退化成压 0 条或压光）",
      "max(2, min(keep_tail, len(msgs) - 1))" in ck)
check("G18 主模型不可用时明确报错", "没有可用的主模型" in ck)
check("G19 会话 id 走 conv_path 校验（防穿越）", "conv_path(cid)" in ck)

# ══════════════════════════════════════════════════════════════
# H. 前端接线
# ══════════════════════════════════════════════════════════════
check("H1 压缩按钮存在", 'id="btnCompact"' in HTML)
check("H2 压缩模态存在", 'id="compactModal"' in HTML)
check("H3 focus 输入框存在", 'id="compactFocus"' in HTML)
check("H4 保留条数输入存在", 'id="compactKeepTail"' in HTML)
check("H5 预览容器存在", 'id="compactPreview"' in HTML)
check("H6 执行按钮存在", 'id="btnCompactRun"' in HTML)
check("H7 新 JS 已引入", "static/js/app.compact.js" in HTML)
check("H8 引入顺序：在 core 之后（要有 state 与 $）",
      HTML.find("app.core.js") < HTML.find("app.compact.js"))
check("H9 带版本号（避免浏览器缓存旧文件）",
      re.search(r"app\.compact\.js\?v=\d+", HTML) is not None)

for _id in ("btnCompact", "btnCompactRun", "compactModal", "compactFocus",
            "compactKeepTail", "compactPreview", "compactWarn"):
    check("H10 JS 引用的元素在 HTML 里存在：%s" % _id, 'id="%s"' % _id in HTML)

check("H11 JS 调 preview 接口", "/api/compact/preview" in CMPJS)
check("H12 JS 调 compact 接口", "'/api/compact'" in CMPJS)
check("H13 失败提示说明会话没被动过", "会话保持原样" in CMPJS)
check("H14 成功后刷新会话与计数", "loadConversation" in CMPJS and "updateTokenCounter" in CMPJS)
check("H15 依赖函数名与现有代码一致",
      "function loadConversation" in read("static/js/app.conv.js")
      and "function updateTokenCounter" in read("static/js/app.plan.js"))
check("H16 压缩中禁用按钮（防重复提交）", "_setBusy" in CMPJS and "disabled" in CMPJS)
check("H17 短会话给提示但不阻止", "收益很小" in CMPJS)
check("H18 用全局 state 而非 window.state（与实际作用域一致）",
      "typeof state !== 'undefined'" in CMPJS)

# 敏感闸不能把 config.json 这类项目自身文件拦掉（否则项目直接不可用）
for p in ("config.json", "server.py", "agent/loop.py", "static/js/app.core.js"):
    b, why = fs_access.check_sensitive_path(os.path.join(ROOT, p))
    check("H19 项目自身文件不受影响：%s" % p, not b, why)

# ══════════════════════════════════════════════════════════════
# I. transcript 信息保留（本轮真缺陷：预算太小 + 只留开头）
# ══════════════════════════════════════════════════════════════
import agent.compaction as C  # noqa: E402

# I1 预算必须显著大于旧值。判据不是"等于某个数"（那会绑死实现），
#    而是"够用"：648 条消息的真实会话逐条展开约 27 万字符，
#    预算至少要到 10 万字符量级，才谈得上"信息完整"。
check("I1 transcript 预算 >= 10 万字符（旧值 2.4 万丢 90% 材料）",
      C.MAX_TRANSCRIPT_CHARS >= 100_000, C.MAX_TRANSCRIPT_CHARS)

# I2 结构采样：代码文件的 import / 函数定义 / 分支必须被保留下来
_code = "\n".join(
    ["// 文件头注释"] * 3
    + ["import fs from 'fs'", "const x = 1;", "let y = 2;"]
    + ["// 填充 %d" % i for i in range(60)]
    + ["export function keyFnA() {", "  if (a) { return 1 }", "}"]
    + ["// 又一段填充 %d" % i for i in range(60)]
    + ["export function keyFnB() {", "  for (let i=0;i<3;i++) {}", "}", "  return 0"]
)
_s = C._sample_code(_code, 800)
check("I2 结构采样保留后段函数定义（不只留开头）", "keyFnB" in _s)
check("I3 结构采样保留前段函数定义", "keyFnA" in _s)
check("I4 结构采样保留 import", "import fs" in _s)
check("I5 结构采样保留了 for 循环", "for (let i=0" in _s)
check("I6 结构采样标注了跳过行数（诚实告知是采样）", "跳过" in _s)
check("I7 结构采样不超预算太多",
      len(_s) <= 800 + 200, len(_s))

# I8 反向：旧做法（只留开头 12 行）会丢掉后段函数 —— 这条守住"不许退回去"
_naive = "\n".join(_code.splitlines()[:12])
check("I8 对照：只留开头 12 行的旧做法确实丢掉后段函数",
      "keyFnB" not in _naive)

# I9 小预算也不该让整条消息消失（下限保护）
_small = C._sample_code(_code, 200)
check("I9 极小预算仍返回非空（消息不会整条蒸发）", len(_small) > 50, len(_small))

# I10 预算内原样返回（不做无谓改写）
_tiny = "def f():\n    return 1\n"
check("I10 短内容原样保留", C._sample_code(_tiny, 2000).strip() == _tiny.strip())

# I11 build_transcript 不再"砍中间"：中间的消息也要有代表进入结果
_mid = []
_mid.append({"role": "user", "content": "初始需求 ALPHA"})
for i in range(300):
    _mid.append({"role": "assistant", "content": "",
                 "tool_calls": [{"id": "c%d" % i, "type": "function",
                                 "function": {"name": "Write", "arguments": json.dumps(
                                     {"path": "f%d.py" % i, "content": "def f%d():\n    pass" % i})}}]})
    _mid.append({"role": "tool", "tool_call_id": "c%d" % i, "content": "ok"})
_mid.append({"role": "user", "content": "最新需求 OMEGA"})
_t = C.build_transcript(_mid, max_chars=20000)
# 中间（第 150 个文件）也必须有痕迹，而不是被整段丢弃
check("I11 中间的消息也有代表进入 transcript（不再整段砍掉）",
      ("f150.py" in _t) or ("f140.py" in _t) or ("f160.py" in _t),
      "中间文件名未出现")
check("I12 首尾需求都在", "ALPHA" in _t and "OMEGA" in _t)

# I13 预算内不触发任何裁剪
_small_hist = [{"role": "user", "content": "hi"},
               {"role": "assistant", "content": "hello"}]
check("I13 短历史原样返回（无裁剪标注）",
      "跳过" not in C.build_transcript(_small_hist, max_chars=50000))

# I14 空输入不炸
check("I14 空历史返回空串", C.build_transcript([]) == "")
check("I15 None 不炸", C.build_transcript(None) == "")
check("I16 畸形消息不炸", C.build_transcript([None, 1, "x", {}]) == "")

# I17 _fmt_args 的 budget 参数真的生效（大预算保留更多）
_big_write = json.dumps({"path": "a.js", "content": "\n".join(
    ["function fn%d() { return %d }" % (i, i) for i in range(200)])})
_small_args = C._fmt_args(_big_write, 600)
_big_args = C._fmt_args(_big_write, 4000)
check("I17 预算越大保留越多（budget 参数生效）",
      len(_big_args) > len(_small_args), (len(_small_args), len(_big_args)))
check("I18 小预算也不返回空", len(_small_args) > 100, len(_small_args))

# ══════════════════════════════════════════════════════════════
print("")
for m in _msgs:
    print("  ✗ " + m)
print("\n结果: %d 通过 / %d 失败" % (_ok, _fail))
sys.exit(1 if _fail else 0)
