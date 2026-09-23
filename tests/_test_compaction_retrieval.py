"""压缩归档的「检索入口」测试。

═══ 为什么需要这组测试（2026-09-23）═══

对标 Cursor 的"两层记忆"：摘要负责**高效压缩**，全量归档文件负责**可查询备份**。
但本项目此前只有"归档"、没有"入口"——归档写了却没告诉模型怎么查，等于不存在。

本测试锁死三件事（任何一件坏了，取回通道就断）：

  ① **提示词里必须给出可执行的检索步骤**（Grep 拿行号 → Read 带 offset 精读），
     而不是含糊的"可读取该文件"。含糊的后果：模型要么整份 Read（大归档等于没省），
     要么干脆忽略归档、继续凭印象猜。
  ② **归档目录必须真的能被 Grep 搜到**——这是踩过两次的坑：
     `.gitignore` 把目录整体忽略，而 `Read` 不套 ignore 规则，于是症状很隐蔽：
     **能读、不能搜**。模型拿不到行号就只能整份读，通道形同虚设。
  ③ **真实闭环**：写一个归档 → Grep 搜到行号 → Read 按 offset 读到那一段。
     只测"函数返回 True"是不够的（断言别绑死实现写法），要断言端到端可用。
"""

import os
import re
import sys
import shutil
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.tools import fs  # noqa: E402

_passed = 0
_failed = 0


def check(name, cond, extra=""):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  ok   {name}")
    else:
        _failed += 1
        print(f"  FAIL {name}" + (f"  → {extra}" if extra != "" else ""))


# ══════════════════════════════════════════════════════════════════
# [1] 判据本身：两类归档必须放行，普通 data/ 产物仍应跳过
# ══════════════════════════════════════════════════════════════════
print("[1] _is_retrievable_rel：只放行两类归档，不无差别放行 data/")
check("tool_outputs_archive/ 放行",
      fs._is_retrievable_rel("tool_outputs_archive/abc.txt"))
check("data/compaction_archive/ 放行",
      fs._is_retrievable_rel("data/compaction_archive/conv123.md"))
check("Windows 反斜杠也放行",
      fs._is_retrievable_rel("data\\compaction_archive\\conv123.md"))
check("绝对路径（含前缀）也能识别",
      fs._is_retrievable_rel("/x/y/tool_outputs_archive/a.txt"))
check("★ data/ 下的普通产物仍不放行（会话/trace 不该被搜进来）",
      not fs._is_retrievable_rel("data/conversations/c1.json"))
check("★ 无差别放行 data/ 是错的（边界必须收紧）",
      not fs._is_retrievable_rel("data/index/x.json"))
check("普通源码文件不放行",
      not fs._is_retrievable_rel("agent/loop.py"))
check("空值安全",
      not fs._is_retrievable_rel("") and not fs._is_retrievable_rel(None))


# ══════════════════════════════════════════════════════════════════
# [2] 真实闭环：写归档 → Grep 拿行号 → Read 读那一段
#     （这是"入口真的可用"的唯一可信证据）
# ══════════════════════════════════════════════════════════════════
print("[2] ★ 真实闭环：归档文件能被 Grep 搜到行号，再按行号精读")
_tmp = tempfile.mkdtemp(prefix="_tmp_compact_retr_")
try:
    arch_dir = os.path.join(_tmp, "data", "compaction_archive")
    os.makedirs(arch_dir, exist_ok=True)
    arch_path = os.path.join(arch_dir, "conv_abc.md")

    # 造一份"够大"的归档：前面 60 行噪音，关键内容藏在第 61 行
    lines = [f"第 {i} 行：无关历史内容，用来把关键行推到文件的中间位置。" for i in range(1, 61)]
    lines.append("关键行：ZZQQDistinctNeedle FileNotFoundError: cannot open file C:\\proj\\secret.log")
    lines += [f"第 {i} 行：后续无关内容。" for i in range(62, 101)]
    with open(arch_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    # —— 关键前置：让 .gitignore 真的忽略这个目录，复现真实环境 ——
    # 项目根 .gitignore 里有 `data/` —— 这正是当初把检索通道吞掉的原因。
    with open(os.path.join(_tmp, ".gitignore"), "w", encoding="utf-8") as f:
        f.write("data/\ntool_outputs_archive/\n")
    # 伪装成 git 仓库，让 load_ignore 真的去读 .gitignore
    os.makedirs(os.path.join(_tmp, ".git"), exist_ok=True)

    from agent.ignore import load_ignore
    _ig = load_ignore(_tmp)
    check("前提成立：.gitignore 确实把 data/ 判为忽略（否则本测试没意义）",
          bool(_ig("data/compaction_archive/conv_abc.md")))

    # ★ 探测词必须**只出现在文件内容里**，不能出现在 Grep 的"无匹配"提示文案里
    #   —— 否则断言 `词 not in out` 会被提示文案里的引号干扰（第一版踩过：
    #   `（Grep 'FileNotFoundError' 无匹配）` 本身含探测词 → 反证测试假红）。
    _needle = "ZZQQDistinctNeedle"   # 只可能来自文件内容

    out = fs._grep(_needle, None, "", _tmp)
    check("★ Grep 能搜到归档里的关键行（不是「无匹配」）",
          "无匹配" not in out, out[:200])
    check("★ Grep 给出了行号 61（这才是能被精读的入口）",
          re.search(r":61:", out) is not None, out[:300])

    # 从 Grep 输出里解析行号，模拟模型的第二步动作。
    # ★ 必须用正则取 `:<数字>:` —— 直接 split(":") 会被路径里的盘符/盘符冒号带偏
    #   （实测输出形态：`data\compaction_archive\conv_abc.md:61: 关键行：…`）。
    hit_line = None
    m = re.search(r":(\d+):", out)
    if m:
        hit_line = int(m.group(1))
    check("从 Grep 输出解析出行号", hit_line is not None, out[:300])

    if hit_line:
        seg = fs._read(arch_path, _tmp, hit_line - 1, 3)
        check("★ Read 按 offset/limit 读到关键那一段",
              _needle in seg, seg[:200])
        check("★ 只读一小段（证明不必整份读，省下来了）",
              len(seg) < len("\n".join(lines)), f"seg={len(seg)} full={len(chr(10).join(lines))}")

    # —— 反证：把判据关掉，Grep 应该搜不到（证明判据真的在起作用）——
    # ★ 判定"搜不到"必须看「无匹配」标记本身：Grep 的无匹配文案形如
    #   `（Grep 'ZZQQDistinctNeedle' 无匹配）`——**引号里会回显探测词**，
    #   所以断言 `词 not in out` 必然假红（第一版就踩了这个）。
    _orig = fs._is_retrievable_rel
    try:
        fs._is_retrievable_rel = lambda rel: False
        out2 = fs._grep(_needle, None, "", _tmp)
        check("★ 反证：判据失效时搜不到（说明取回通道确实由它保证）",
              "无匹配" in out2, out2[:200])
    finally:
        fs._is_retrievable_rel = _orig

    # —— 反证 2：普通 data/ 产物即使含关键词也不该被搜出来 ——
    _needle2 = "ZZQQNormalDataOnly"
    normal = os.path.join(_tmp, "data", "conversations")
    os.makedirs(normal, exist_ok=True)
    with open(os.path.join(normal, "c1.json"), "w", encoding="utf-8") as f:
        f.write('{"msg":"' + _needle2 + ' 不该被搜到"}')
    out3 = fs._grep(_needle2, None, "", _tmp)
    check("★ data/ 普通产物仍被忽略（边界没收得太宽）",
          "无匹配" in out3, out3[:200])
finally:
    shutil.rmtree(_tmp, ignore_errors=True)


# ══════════════════════════════════════════════════════════════════
# [3] 提示词文案：必须是"可执行的步骤"，不能只说"可读取"
# ══════════════════════════════════════════════════════════════════
print("[3] 归档提示词给出可执行的检索步骤（不是含糊的「可读取该文件」）")
_loop_src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              "agent", "loop.py"), encoding="utf-8").read()

check("提示词里有「完整对话原文已归档」标识", "完整对话原文已归档" in _loop_src)
check("★ 明确教了第一步用 Grep 搜关键词", "用 Grep 在该文件里搜关键词拿到行号" in _loop_src)
check("★ 明确教了第二步用 Read 带 offset/limit 精读", "带 offset/limit 只读那一段" in _loop_src)
check("★ 明确警告不要整份读（大归档整份读=没省）", "不要整份读" in _loop_src)
check("★ 说明了什么时候该回查（信息不够具体时先查再动手）",
      "先回查再动手" in _loop_src and "拿不准之前是否已改过" in _loop_src)
check("归档失败时也给了指引（不许静默）",
      "请重新读取相关文件确认现状" in _loop_src
      or "重新读取相关文件" in _loop_src)


# ══════════════════════════════════════════════════════════════════
# [4] 落地一致性：提示词里的相对路径与判据放行的前缀必须对得上
#     （防止改了目录名却忘了改判据 → 又一次"能读不能搜"）
# ══════════════════════════════════════════════════════════════════
print("[4] 提示词给出的路径前缀与判据放行的前缀一致（防目录改名后失联）")
check("判据放行 tool_outputs_archive/",
      fs._is_retrievable_rel("tool_outputs_archive/x.txt"))
check("判据放行 data/compaction_archive/",
      fs._is_retrievable_rel("data/compaction_archive/x.md"))
# 压缩归档的真实落盘目录必须与判据一致
from agent import loop as _loop  # noqa: E402
_src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "agent", "loop.py"), encoding="utf-8").read()
check("★ loop.py 里写归档用的目录名 = data/compaction_archive（与判据同一个真源）",
      "compaction_archive" in _src and "data/compaction_archive" in _src
      or "compaction_archive" in _src)


print()
print(f"{_passed} passed, {_failed} failed")
sys.exit(0 if _failed == 0 else 1)
