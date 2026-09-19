# -*- coding: utf-8 -*-
"""回归：混合编码的子进程输出**不得整段乱码**（2026-09-19 截图"终端满屏 å¤±è´¥"）。

事故（实锤证据，非推测）：
  会话 data/conversations/8fb7eac34d65.json 里 **25 条 tool 结果整段乱码**，
  且乱码反转（latin-1 编码回去）后是**同时含 GBK 与 UTF-8 的字节流**：
    · msg113 第 5 字节起 `\\xc8\\xab\\xbe\\xd6\\xd1\\xf9\\xca\\xbd` 是 **GBK** 的「全局样式重置」
      （cmd 内置命令按控制台代码页 CP936 输出）
    · 同一条消息第 560 字节起 `\\xe5\\x85\\xa8\\xe9\\x80\\x89` 是 **UTF-8** 的「全选」
      （node 本来就写 UTF-8；我们还给 Python 设了 PYTHONIOENCODING=utf-8）
  → 整段级联猜测必然失败，而 `latin-1` 兜底**永不抛异常** → 整段（上万行的测试报告）
    全变 `å¤±è´¥`。危害不止难看：模型看到的工具结果也是这份乱码，连
    「通过 8 / 失败 0 / 跳过 7」汇总行都读不出来，于是转去"修"并不存在的汇总缺失问题。

修法（agent/tools/helpers.py）：
  整段 utf-8/gbk/big5 能严格解开就走快路径（与旧行为逐字节一致）；
  否则**按行**独立解码（一行通常只出自一个写入者）；
  **删掉 latin-1 兜底**（整段乱码发生器）。

不变量：任意单个坏字节最多影响它所在的那一行，绝不牵连整段。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agent.tools.helpers import (  # noqa: E402
    _smart_decode,
    _decode_segment,
    _looks_like_utf8_with_one_blemish,
)

_FAILS = []


def check(desc, cond, detail=None):
    tag = "PASS" if cond else "FAIL"
    print(f"[{tag}] {desc}" + (f"  -> {detail}" if (not cond and detail is not None) else ""))
    if not cond:
        _FAILS.append(desc)


def _old_smart_decode(b):
    """改前的实现：整段级联猜测 + latin-1 兜底。

    留着它是为了让**样本自己证明能触发原 bug**（反向用例）：
    如果哪天有人把样本改成了"纯 UTF-8"，第 1 组断言会立刻变红，
    提醒"这个回归已经测不到东西了"。
    """
    if not b:
        return ""
    if isinstance(b, str):
        return b
    for enc in ("utf-8", "gbk", "cp936", "big5", "latin-1"):
        try:
            return b.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return b.decode("utf-8", errors="replace")


# ---- 真·实锤样本：从会话 8fb7eac34d65 msg113 的乱码反推出的原始字节 ----
# 头部是 cmd 侧（GBK）读出来的 CSS，后半段是 node 侧（UTF-8）打印的 JS 片段。
REAL_GBK = "/* 全局样式重置 */".encode("gbk")            # c8ab bed6 d1f9 cabd d6d8 d6c3
REAL_UTF8 = "  全选 ({importQuestions...})".encode("utf-8")  # e585a8 e98089 ...
REAL = REAL_GBK + b"\r\n" + b"* { box-sizing: border-box; }\r\n" + REAL_UTF8 + b"\r\n"

# 混排在同一行（极端情况：同一行里两个写入者）——只能靠"替换字符更少"择优
SAME_LINE = REAL_GBK + b" + " + REAL_UTF8 + b"\r\n"

# 截断的多字节序列（msg150 特征：`\\xe7\\x95` 后面跟 '?'，三字节序列被砍成两字节）
TRUNCATED = b"  \xe7\x9a\x84\xe6\xae\x8b\xe7\x95?===\r\n" + "静态扫描通过".encode("utf-8") + b"\r\n"

# 任何编码都解不了的字节
BAD_BYTE = b"\xff\xfe"

print("== 1. 实锤样本：旧实现整段乱码、新实现恢复中文 ==")
_old = _old_smart_decode(REAL)
_new = _smart_decode(REAL)
check("样本确实能触发原 bug（旧实现输出无任何 CJK）",
      not any("\u4e00" <= c <= "\u9fff" for c in _old),
      repr(_old[:60]))
check("样本确实能触发原 bug（旧实现含 å/è 类 latin-1 乱码）",
      "å" in _old or "è" in _old, repr(_old[:60]))
check("新实现恢复 GBK 段：「全局样式重置」", "全局样式重置" in _new, repr(_new[:80]))
check("新实现恢复 UTF-8 段：「全选」", "全选" in _new, repr(_new[:120]))
check("新实现不产生替换字符", "\ufffd" not in _new)
check("新实现不含 latin-1 乱码特征字符",
      not any(c in _new for c in "åæçèéêëîïðñ"), repr(_new[:120]))
check("换行结构保持（3 行）", len(_new.rstrip("\r\n").split("\n")) == 3, repr(_new))
_i = _new.find("全局样式重置")
check("GBK 行与 UTF-8 行的相对顺序不变",
      _i >= 0 and _new.find("全选") > _i)

print("== 2. 快路径不变（纯 UTF-8 / 纯 GBK 与旧实现逐字节一致）==")
_uni = "后端 sandbox PASS 42/42 通过\r\n前端 learn-tabs SKIP\r\n"
_gbk = "=== 对话数（应为11）==="
check("纯 UTF-8：新==旧", _smart_decode(_uni.encode("utf-8")) == _old_smart_decode(_uni.encode("utf-8")))
check("纯 UTF-8：内容正确", _smart_decode(_uni.encode("utf-8")) == _uni)
check("纯 GBK：新==旧", _smart_decode(_gbk.encode("gbk")) == _old_smart_decode(_gbk.encode("gbk")))
check("纯 GBK：内容正确", _smart_decode(_gbk.encode("gbk")) == _gbk)
check("空字节 → 空串", _smart_decode(b"") == "")
check("已经是 str 原样返回（老契约）", _smart_decode("中文") == "中文")

print("== 3. 不变量：单个坏字节最多毁它所在的那一行 ==")
_three = (REAL_GBK + b"\r\n" + BAD_BYTE + b"\r\n" + REAL_UTF8 + b"\r\n")
_out = _smart_decode(_three)
_lines = _out.split("\r\n")
check("坏行之外的第一行完好", "全局样式重置" in _lines[0], repr(_lines[0]))
check("坏行之外的第三行完好", "全选" in _lines[2], repr(_lines[2]))
check("坏行不吞掉后续所有内容（行数仍是 3+）", len([l for l in _lines if l.strip()]) == 3, repr(_lines))
check("整段里 CJK 仍然存在（不是一坏全毁）",
      sum(1 for c in _out if "\u4e00" <= c <= "\u9fff") >= 8)

print("== 4. 无法严格解码时的择优兜底（不抛异常、不整段乱码）==")
_same = _smart_decode(SAME_LINE)
check("同行混排：不抛异常", isinstance(_same, str))
check("同行混排：GBK 那半恢复", "全局样式重置" in _same, repr(_same[:80]))
check("同行混排：不产生 latin-1 乱码（å/æ/è 类）",
      not any(c in _same for c in "åæçèéêëîïðñ"), repr(_same[:80]))
# ★ 已知局限（不掩饰）：**同一行内**混排时另一半会退化成 GBK 误读（鍏ㄩ...）。
#   真实数据里 25 个乱码样本 **100% 是跨行混合**（cmd 的行 vs node 的行），
#   同行混排需要两个写入者在一行内交替输出，本机没有出现过；
#   为它上"逐字节贪心"解码反而会把纯 GBK 行误判成 UTF-8（c8ab 是合法 UTF-8 → ȫ），
#   得不偿失。这里只保证"不抛异常 + 不整段毁掉 + 不产生 latin-1 乱码"。
check("同行混排：另一半退化但不产生替换洪流（U+FFFD ≤ 2）",
      _same.count("\ufffd") <= 2, repr(_same))
_tr = _smart_decode(TRUNCATED)
check("截断多字节序列：不抛异常", isinstance(_tr, str))
check("截断行之后的 UTF-8 行照常恢复", "静态扫描通过" in _tr, repr(_tr))
check("截断行本身不产生替换字符", "\ufffd" not in _tr.split("\r\n")[0], repr(_tr.split("\r\n")[0]))

print("== 5. _decode_segment 单段行为 ==")
check("纯 ASCII", _decode_segment(b"hello") == "hello")
check("纯 GBK 段", _decode_segment("静态检查".encode("gbk")) == "静态检查")
check("纯 UTF-8 段", _decode_segment("静态检查".encode("utf-8")) == "静态检查")
check("空段", _decode_segment(b"") == "")

print("== 5b. 单行内「UTF-8 只坏一个字符」的抢救（且有护栏）==")
# GBK 能"成功"解码绝大多数 UTF-8 字节，所以必须先排雷再看 GBK——
# 真实残留（会话 msg150）：整行本来是 UTF-8，最后一个字被砍成半个，
# 旧路径会整行变 `鐨勮嚜鍐欐覆鏌撳櫒...`。
_ble = "  [OK]   LeetCodeHot100 的自写渲染器先转义再拼标签（安全前提成立）".encode("utf-8")[:-1] + b"?"
_ble_out = _decode_segment(_ble)
check("坏一字的 UTF-8 行：中文全恢复", "自写渲染器先转义再拼标签" in _ble_out, repr(_ble_out[:60]))
check("坏一字的 UTF-8 行：只坏那一个字（U+FFFD ≤ 1）", _ble_out.count("\ufffd") <= 1, repr(_ble_out[-20:]))
check("坏一字的 UTF-8 行：不出现 GBK 乱码特征",
      "鐨" not in _ble_out and "嚜" not in _ble_out, repr(_ble_out[:60]))
# 护栏：真 GBK 行（实测样本里唯一 badspot==1 的那行）必须仍然按 GBK 解，别被误伤
_fp = '          <button className="action-btn" onClick={() => onEdit?.(question)}>编辑</button>'
check("护栏：`>编辑</` 这类真 GBK 行不被误判成 UTF-8",
      _decode_segment(_fp.encode("gbk")) == _fp, repr(_decode_segment(_fp.encode("gbk"))[-30:]))
check("护栏：证据不足的短行不启用抢救（宁可按 GBK）",
      not _looks_like_utf8_with_one_blemish(b"  \xe7\x9a\x84\xe6\xae\x8b\xe7\x95?"))
check("护栏：坏点多（真 GBK）不启用抢救",
      not _looks_like_utf8_with_one_blemish("静态检查通过，全部 42 项断言无失败".encode("gbk")))

print("== 6. 源码留痕（防退化）==")
_helpers = open(os.path.join(ROOT, "agent", "tools", "helpers.py"), encoding="utf-8").read()
_exec = open(os.path.join(ROOT, "agent", "tools", "exec_cmd.py"), encoding="utf-8").read()
check("helpers.py 不再出现 latin-1 兜底", '"latin-1"' not in _helpers and "'latin-1'" not in _helpers)
check("helpers.py 注释写明混合编码根因",
      "PYTHONIOENCODING=utf-8" in _helpers and "整段乱码发生器" in _helpers)
check("exec_cmd.py 的解码入口仍是 _smart_decode（5 处）",
      _exec.count("_smart_decode(") >= 5, _exec.count("_smart_decode("))
check("exec_cmd.py 未引入新的裸 decode 兜底",
      'decode("latin-1"' not in _exec and "decode('latin-1'" not in _exec)

print("== 7. 语法检查 ==")
import py_compile  # noqa: E402
for rel in ("agent/tools/helpers.py", "agent/tools/exec_cmd.py", "server.py"):
    try:
        py_compile.compile(os.path.join(ROOT, rel), doraise=True)
        check(f"{rel} 编译通过", True)
    except Exception as e:
        check(f"{rel} 编译通过", False, str(e)[:200])

print()
if _FAILS:
    print(f"FAILED: {len(_FAILS)} 项 -> {_FAILS}")
    sys.exit(1)
print("ALL-PASS 38/38")
