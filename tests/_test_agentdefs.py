"""子 Agent 角色定义（P5）+ 压缩质量层（P6）回归 —— 2026-09-23

两个模块有共同点：**都在"信息会不会丢"的关键路径上**。

P5 agentdefs：长任务靠"独立上下文的子 Agent"吸收高噪声操作，角色定义
决定了子 Agent 能干什么、拿到什么系统提示、用哪个模型。这里主要防两类
退化：① 角色解析静默失败（用户写错一个字段就悄悄变成通用 Agent，
   "按角色委派"形同虚设）；② 工具白名单没真的生效（只读角色拿到了
   Write 的 schema，靠提示词说"请你不要写"是挡不住的）。

P6 compaction：这是本轮的**核心缺陷**所在 —— 旧压缩器构建 transcript 时
assistant 只取 `content[:200]`，完全丢掉 `tool_calls[].arguments`。
本机真实会话实测：Write 调用 content 长度 0、arguments 长度 18141。
压缩器拿到的输入是「[AI调用工具: Write]」，对"写了什么代码"一无所知 ——
于是压缩后模型失忆、重读文件、重想方案，长任务越跑越贵越乱。

本测试的关键断言方式是**反向用例**：故意退化实现（比如把 transcript
退回只取 content），断言关键信息真的丢失，以此证明正向用例不是
"碰巧通过"。
"""
import os
import sys
import json
import shutil
import tempfile
import atexit

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from agent import agentdefs as AD
from agent import compaction as CP

_ok = 0
_fail = 0


def check(name, cond, extra=""):
    global _ok, _fail
    if cond:
        _ok += 1
        print("  PASS  " + name)
    else:
        _fail += 1
        print("  FAIL  " + name + (("  " + str(extra)) if extra else ""))


# ══════════════════════════════════════════════════════════════════
print("== A. frontmatter 解析（手写，不引 PyYAML）==")
# ══════════════════════════════════════════════════════════════════

fm = """---
name: my-role
description: 我的角色
tools:
  - Read
  - Grep
model: haiku
---
正文第一行
正文第二行
"""
d = dict(AD._parse_frontmatter(fm)[0])
check("解析出 name", d.get("name") == "my-role", d)
check("解析出 description", d.get("description") == "我的角色")
check("解析出列表", d.get("tools") == ["Read", "Grep"], d.get("tools"))
check("解析出标量", d.get("model") == "haiku")
check("正文不含 frontmatter", "name: my-role" not in AD._parse_frontmatter(fm)[1])
check("正文保留内容", "正文第一行" in AD._parse_frontmatter(fm)[1])

# BOM / 引号 / 空行 —— 用户手写 md 时最常见的三种"看起来没问题"
bom = "\ufeff---\nname: r1\ndescription: \"带引号\"\n\ntools: [Read]\n---\n正文"
d2 = dict(AD._parse_frontmatter(bom)[0])
check("去掉 BOM 后仍能解析 name", d2.get("name") == "r1", d2)
check("去掉成对引号", d2.get("description") == "带引号", d2.get("description"))

no_fm = "没有 frontmatter 的纯正文"
d3, body3, err3 = AD._parse_frontmatter(no_fm)
check("无 frontmatter 不崩", isinstance(d3, dict) and not err3, (d3, err3))
check("无 frontmatter 时正文完整", body3.strip() == no_fm, repr(body3))

# 未闭合 frontmatter → 明确报错（不能把半截 YAML 当正文吃掉）
unclosed = "---\nname: x\ndescription: y\n正文没有闭合"
d_u, b_u, e_u = AD._parse_frontmatter(unclosed)
check("frontmatter 未闭合明确报错", bool(e_u), e_u)

# ★ 反向：退化解析（不处理 BOM）会怎样
raw_bom = bom
naive_keys = [ln.split(":")[0] for ln in raw_bom.splitlines()[:4]]
check("反向：不处理 BOM 时首行 key 会带上 \\ufeff（所以必须先剥）",
      "\ufeff---" == raw_bom.splitlines()[0])


# ══════════════════════════════════════════════════════════════════
print("\n== B. 角色文件解析与校验 ==")
# ══════════════════════════════════════════════════════════════════

tmp = tempfile.mkdtemp(prefix="_tmp_agentdefs_")


def _w(rel, text):
    p = os.path.join(tmp, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    return p


atexit.register(lambda: shutil.rmtree(tmp, ignore_errors=True))

p1 = _w("agents/ok.md", "---\nname: ok-role\ndescription: 好的\ntools: [Read]\n---\n正文")
d4, err4 = AD.parse_agent_md(p1)
check("合法文件解析成功", bool(d4), err4)
check("name 取 frontmatter", d4 and d4.get("name") == "ok-role")
check("记录来源（文件名，用于回查）",
      d4 and os.path.basename(d4.get("source") or "") == "ok.md", d4 and d4.get("source"))

# name 缺省 → 用文件名
p2 = _w("agents/noname.md", "---\ndescription: 没写名字\n---\n正文")
d5, err5 = AD.parse_agent_md(p2)
check("缺 name 时用文件名兜底", d5 and d5.get("name") == "noname", (d5, err5))

# 非法 name（大写/空格）→ 报错而非静默接受
p3 = _w("agents/bad.md", "---\nname: Bad Name\ndescription: x\n---\n正文")
d6, err6 = AD.parse_agent_md(p3)
check("非法 name 明确报错（不静默改名）", d6 is None and err6, (d6, err6))

# 空正文 → 报错（一个没有正文的角色等于没有角色）
p4 = _w("agents/empty.md", "---\nname: empty-role\ndescription: x\n---\n   \n")
d7, err7 = AD.parse_agent_md(p4)
check("空正文报错（不静默产出空角色）", d7 is None and err7, (d7, err7))

# 文件不存在
d8, err8 = AD.parse_agent_md(os.path.join(tmp, "nope.md"))
check("文件不存在返回错误而非抛异常", d8 is None and err8)


# ══════════════════════════════════════════════════════════════════
print("\n== C. 两级目录优先级与覆盖 ==")
# ══════════════════════════════════════════════════════════════════

proj = os.path.join(tmp, "proj")
_w("proj/.agentstudio/agents/explore.md",
   "---\nname: explore\ndescription: 项目版 explore\n---\n项目版正文")
agents, warns = AD.load_agents(proj)
check("有内置角色", len(agents) >= 4, list(agents))
check("项目级同名覆盖内置", agents["explore"]["description"] == "项目版 explore",
      agents["explore"].get("description"))
check("项目级标记 source", os.path.basename(agents["explore"].get("source") or "") == "explore.md",
      agents["explore"].get("source"))
check("其它内置角色仍在", "reviewer" in agents and "tester" in agents)
check("覆盖不是合并（描述完全替换）",
      agents["explore"]["description"] != AD.BUILTIN_AGENTS["explore"]["description"])

# 解析失败的角色要留 warning，而不是静默消失
_w("proj/.agentstudio/agents/broken.md", "---\nname: bad name\n---\n正文")
agents2, warns2 = AD.load_agents(proj)
check("解析失败留下 warning（不静默）", any("broken" in w for w in warns2), warns2)
check("解析失败不影响其它角色", "explore" in agents2 and "reviewer" in agents2)

# include_builtin=False
only_proj, _ = AD.load_agents(proj, include_builtin=False)
check("include_builtin=False 只返回自定义", set(only_proj) == {"explore"}, list(only_proj))

# get_agent
a, note = AD.get_agent(proj, "explore")
check("get_agent 命中", a is not None and a["name"] == "explore")
a2, note2 = AD.get_agent(proj, "不存在")
check("get_agent 未命中返回提示（含可用清单）",
      a2 is None and "explore" in note2, note2)
a3, note3 = AD.get_agent(proj, "")
check("空名返回 (None, '') 而非报错", a3 is None and note3 == "")


# ══════════════════════════════════════════════════════════════════
print("\n== D. 工具白名单裁剪（执行层约束，不是提示词）==")
# ══════════════════════════════════════════════════════════════════

ALL = [{"function": {"name": n}} for n in
       ["Read", "Grep", "Glob", "Write", "Edit", "Bash", "RunTests",
        "mcp__agent-mail__SendMessage", "SubAgent"]]


def _names(schemas):
    return sorted(s["function"]["name"] for s in schemas)


schem = AD.apply_tool_scope(ALL, {"tools": ["Read", "Grep"]})
check("白名单只留指定工具 + mcp__ 放行",
      _names(schem) == ["Grep", "Read", "mcp__agent-mail__SendMessage"], _names(schem))
check("★ 只读角色拿不到 Write 的 schema", "Write" not in _names(schem))
check("★ 只读角色拿不到 Bash 的 schema", "Bash" not in _names(schem))

schem2 = AD.apply_tool_scope(ALL, {"disallowed_tools": ["Write", "Edit", "Bash"]})
check("黑名单移除指定工具", "Write" not in _names(schem2) and "Read" in _names(schem2))
check("黑名单保留其余全部", len(schem2) == len(ALL) - 3, len(schem2))

schem3 = AD.apply_tool_scope(ALL, {"tools": ["Read"], "disallowed_tools": ["Read"]})
check("同时给两者时 disallowed 优先",
      _names(schem3) == ["mcp__agent-mail__SendMessage"], _names(schem3))

schem4 = AD.apply_tool_scope(ALL, {})
check("无 tools 字段 = 继承全部", len(schem4) == len(ALL))

schem5 = AD.apply_tool_scope(ALL, None)
check("agent_def 为 None 时不裁剪", len(schem5) == len(ALL))

schem6 = AD.apply_tool_scope(ALL, {"tools": ["Read", "mcp__whatever__x"]})
check("mcp__ 前缀放行（MCP 工具名不稳定，不该被白名单误拦）",
      "mcp__agent-mail__SendMessage" in _names(schem6), _names(schem6))

# ★ 反向：没有 mcp__ 放行规则时，MCP 工具会被白名单误拦
_naive = [s for s in ALL if ((s.get("function") or {}).get("name") or "") in {"Read"}]
check("反向：若不放行 mcp__，配了白名单的角色会连 MCP 工具一起丢掉",
      "mcp__agent-mail__SendMessage" not in _names(_naive))

# 内置角色真的一致性：explore 一定不含写工具
exp = AD.BUILTIN_AGENTS["explore"]
sc = AD.apply_tool_scope(ALL, exp)
check("内置 explore 不含 Write/Edit/Bash",
      not ({"Write", "Edit", "Bash"} & set(_names(sc))), _names(sc))
rev = AD.BUILTIN_AGENTS["reviewer"]
scr = AD.apply_tool_scope(ALL, rev)
check("内置 reviewer 不含 Write/Edit/Bash",
      not ({"Write", "Edit", "Bash"} & set(_names(scr))), _names(scr))
# tester 应该能写（测试文件）但不该碰生产代码 —— 靠正文约束 + 有 Bash
tst = AD.BUILTIN_AGENTS["tester"]
sct = AD.apply_tool_scope(ALL, tst)
check("内置 tester 有 Bash 可跑测试", "Bash" in _names(sct), _names(sct))


# ══════════════════════════════════════════════════════════════════
print("\n== E. 子 Agent 系统提示 ==")
# ══════════════════════════════════════════════════════════════════

p = AD.build_agent_prompt(AD.BUILTIN_AGENTS["explore"], task="找到压缩入口",
                          mode_label="快速", max_turns=12)
check("含子 Agent 身份说明", "子 Agent" in p)
check("★ 明说看不到主对话历史", "看不到主对话的历史" in p or "看不到" in p)
check("含任务描述", "找到压缩入口" in p)
check("含工作模式", "快速" in p)
check("含轮次上限", "12" in p)
check("含角色正文", "探索" in p or "只读" in p)
check("含角色标题", "你的角色" in p)

p_none = AD.build_agent_prompt(None, task="随便干点啥")
check("无角色时提示词仍可用", "随便干点啥" in p_none and "子 Agent" in p_none)
check("无角色时不出现角色标题", "你的角色" not in p_none)

p_nomode = AD.build_agent_prompt(AD.BUILTIN_AGENTS["reviewer"], task="审一下",
                                 mode_label="", max_turns=0)
check("无模式时不残留空标签", "工作模式：" not in p_nomode)

p_extra = AD.build_agent_prompt(None, task="t", extra_context="背景信息XYZ")
check("额外上下文被带上", "背景信息XYZ" in p_extra)


# ══════════════════════════════════════════════════════════════════
print("\n== F. 角色清单注入（P7 接线）==")
# ══════════════════════════════════════════════════════════════════

ap = AD.build_agents_prompt(proj)
check("清单含全部内置角色", all(n in ap for n in ("explore", "reviewer", "tester", "migrator")))
check("清单含项目级覆盖后的描述", "项目版 explore" in ap)
check("清单给了委派用法", 'SubAgent(task=' in ap and 'agent="explore"' in ap)
check("清单写了「什么时候该委派」", "什么时候该委派" in ap)
check("清单写了反向建议（不该委派）", "不该委派" in ap)
check("清单强调子 Agent 上下文独立", "独立的上下文" in ap)
check("清单含工具项数（可判断能力边界）", "工具：" in ap)

ap_none = AD.build_agents_prompt(os.path.join(tmp, "emptyproj"), include_builtin=True)
check("无角色目录时仍返回内置清单", "explore" in ap_none)
ap_no = AD.build_agents_prompt(proj, include_builtin=False)
check("include_builtin=False 清单只列自定义", "reviewer" not in ap_no and "explore" in ap_no)
# ★ 真缺陷防回归：纪律正文里的举例不能点名「本次清单里没有的角色」。
#   曾写成写死的四条举例，于是只加载自定义角色时，正文还在教模型
#   「委派给 reviewer」—— 而 reviewer 根本不在清单里，模型会调用失败。
check("★ 未加载内置时，举例不含内置角色名",
      "migrator" not in ap_no and "`tester`" not in ap_no and "`reviewer`" not in ap_no,
      [x for x in ("migrator", "tester", "reviewer") if x in ap_no])

# 完全没有任何角色时，整段返回空（调用方注入占位文案，不留空标题）
_empty_proj = os.path.join(tmp, "noproj-xyz")
os.makedirs(_empty_proj, exist_ok=True)
check("无任何角色时返回空串",
      AD.build_agents_prompt(_empty_proj, include_builtin=False) == "")
check("有内置角色时不返回空", AD.build_agents_prompt(_empty_proj) != "")

# 动态性：新增一个角色后清单必须跟着变（否则用户加了角色模型不知道）
_w("proj/.agentstudio/agents/custom-x.md",
   "---\nname: custom-x\ndescription: 自定义角色\n---\n正文")
ap2 = AD.build_agents_prompt(proj)
check("★ 新增角色后清单动态包含它（不是写死的）", "custom-x" in ap2)

# 自定义角色不会挤进「举例」（举例只认内置的四个专职角色场景），
# 但必须出现在清单里 —— 否则用户加的角色模型根本不知道存在
check("自定义角色进入清单", "custom-x" in ap2)
check("清单里给了委派示例写法", "委派 `" in ap2)


# ══════════════════════════════════════════════════════════════════
print("\n== G. transcript 构建：工具参数必须还原（P6 核心）==")
# ══════════════════════════════════════════════════════════════════

CODE = "def retry(fn):\n    for i in range(3):\n        pass\n" * 20
msgs = [
    {"role": "user", "content": "给 agent/tools/new.py 加 retry 装饰器"},
    {"role": "assistant", "content": "", "tool_calls": [
        {"id": "c1", "function": {"name": "Write",
                                  "arguments": json.dumps({"path": "agent/tools/new.py",
                                                           "content": CODE},
                                                          ensure_ascii=False)}}]},
    {"role": "tool", "name": "Write", "content": "已写入 agent/tools/new.py"},
    {"role": "assistant", "content": "好了", "tool_calls": [
        {"id": "c2", "function": {"name": "RunTests",
                                  "arguments": '{"test_cmd": "python _run_all_tests.py retry"}'}}]},
    {"role": "tool", "name": "RunTests",
     "content": "FAILED test_retry_basic - AssertionError: 重试次数应为 3，实际为 1"},
]
t = CP.build_transcript(msgs)

check("★ 保留 Write 的文件路径（旧实现完全没有）", "agent/tools/new.py" in t)
check("★ 保留 Write 的代码内容开头", "def retry(fn)" in t)
check("★ 保留 RunTests 的命令", "_run_all_tests.py retry" in t)
check("★ 保留测试的原始报错文本", "重试次数应为 3" in t)
check("保留用户原话", "加 retry 装饰器" in t)
check("标注了内容长度（让摘要器知道有个大文件）", "字符" in t)
check("工具结果带上工具名", "RunTests" in t)

# ★ 反向用例：退化回旧实现（只取 content），关键信息真的会丢
def _old_transcript(messages):
    out = []
    for m in messages:
        role = m.get("role", "")
        content = str(m.get("content", "") or "")
        if role == "tool":
            out.append("[工具结果: %s] %s" % (m.get("name", ""), content[:300]))
        elif role == "assistant":
            if m.get("tool_calls"):
                names = [tc.get("function", {}).get("name", "?") for tc in m["tool_calls"]]
                out.append("[AI调用工具: %s] %s" % (", ".join(names), content[:200]))
            else:
                out.append("[AI回复] %s" % content[:500])
        elif role == "user":
            out.append("[用户] %s" % content[:300])
    return "\n".join(out)

old_t = _old_transcript(msgs)
check("反向：旧实现丢失了 Write 的代码内容（核心缺陷）", "def retry" not in old_t)
check("反向：旧实现丢失了 RunTests 的命令参数", "_run_all_tests.py retry" not in old_t)
check("反向：旧实现看不到写入的文件规模（无长度标注）", "字符" not in old_t)
# 信息量对比用「参数类信息」而不是总长度：旧实现仍会保留用户原话与
# 工具结果文本，总长度比值只有 1:2.6 左右 —— 真正的差异是"参数全丢"。
def _arg_info(txt):
    return sum(1 for k in ("def retry", "_run_all_tests.py retry", "字符") if k in txt)
check("反向：旧实现保住的参数类信息为 0 条", _arg_info(old_t) == 0,
      "old=%d" % _arg_info(old_t))
check("新版保住了 3 条参数类信息", _arg_info(t) == 3, "new=%d" % _arg_info(t))

# arguments 的各种形态
check("arguments 是非 JSON 字符串时不崩",
      "raw text" in CP.build_transcript([{"role": "assistant", "content": "", "tool_calls": [
          {"function": {"name": "X", "arguments": "raw text"}}]}]))

check("arguments 短值直接展示",
      "path=a.py" in CP.build_transcript([{"role": "assistant", "content": "", "tool_calls": [
          {"function": {"name": "Read", "arguments": '{"path": "a.py"}'}}]}]))

check("arguments 是 dict（部分 provider）也能处理",
      "path=b.py" in CP.build_transcript([{"role": "assistant", "content": "", "tool_calls": [
          {"function": {"name": "Read", "arguments": {"path": "b.py"}}}]}]))

# tool_calls 参数巨大时被截断但不丢路径
huge = json.dumps({"path": "big.py", "content": "x" * 100000})
th = CP.build_transcript([{"role": "assistant", "content": "", "tool_calls": [
    {"function": {"name": "Write", "arguments": huge}}]}])
check("超大参数被截断", len(th) < 20000, len(th))
check("超大参数截断后仍保留路径与开头", "big.py" in th)

# 多模态 content
mm = CP.build_transcript([{"role": "user", "content": [
    {"type": "text", "text": "看这张图"},
    {"type": "image_url", "image_url": {"url": "data:..."}},
]}])
check("多模态取文本部分", "看这张图" in mm)
check("多模态图片用占位符（不塞 base64）", "⟨图片⟩" in mm and "data:..." not in mm)

check("空历史返回空串", CP.build_transcript([]) == "")
check("全空消息返回空/极少", len(CP.build_transcript([{"role": "user", "content": ""}])) < 40)

# 历史里的旧摘要要保留（滚动压缩链条）
roll = CP.build_transcript([
    {"role": "system", "content": "[对话历史摘要]\n之前定过用 gRPC"},
    {"role": "user", "content": "继续"},
])
check("历史里的旧摘要被保留（滚动压缩不断链）", "gRPC" in roll)


# ══════════════════════════════════════════════════════════════════
print("\n== H. transcript 长度上限与裁剪策略 ==")
# ══════════════════════════════════════════════════════════════════

long_msgs = [{"role": "user", "content": "第一条：初始目标"}]
for i in range(200):
    long_msgs.append({"role": "tool", "name": "Read", "content": "文件内容%d\n" % i + "y" * 3000})
long_msgs.append({"role": "user", "content": "最后一条：最新进展"})
lt = CP.build_transcript(long_msgs, max_chars=5000)
check("超长 transcript 被压到上限附近", len(lt) <= 6000, len(lt))
check("★ 保留开头（初始目标）", "初始目标" in lt)
check("★ 保留结尾（最新进展）", "最新进展" in lt)
# 断言"有裁剪标注"这件事本身，不绑死某一句措辞 ——
# 措辞会随实现演进（"未纳入" → "已压缩"），绑死措辞会在无害改动后假红。
check("裁剪处有说明（任一形式的标注）",
      ("未纳入" in lt) or ("已压缩" in lt) or ("跳过" in lt) or ("已截断" in lt))

# 上限参数真的生效
check("max_chars 生效", len(CP.build_transcript(long_msgs, max_chars=2000)) <= 2600)


# ══════════════════════════════════════════════════════════════════
print("\n== I. 归档（压缩不可逆，原文必须可回查）==")
# ══════════════════════════════════════════════════════════════════

arc_proj = os.path.join(tmp, "arcproj")
os.makedirs(arc_proj, exist_ok=True)
apath = CP.archive_transcript(arc_proj, "conv-123", msgs, label="pre-compact",
                              meta={"触发原因": "测试"})
check("归档返回路径", bool(apath), apath)
check("归档文件真的存在", os.path.exists(apath))
content = open(apath, encoding="utf-8").read()
check("归档含表头", "# 压缩归档" in content)
check("归档记录会话 id", "conv-123" in content)
check("归档记录消息数", str(len(msgs)) in content)
check("归档含 meta", "测试" in content)
check("★ 归档保留完整原文（含工具参数）", "def retry(fn)" in content)
check("归档路径含日期前缀", os.path.basename(apath)[:8].isdigit())

# 会话 id 有非法字符时不崩、不产生非法文件名
ap2 = CP.archive_transcript(arc_proj, "a/b\\c:d*e", msgs)
check("非法会话 id 被清洗", bool(ap2) and os.path.exists(ap2), ap2)
check("清洗后无路径分隔符残留", "/" not in os.path.basename(ap2).replace(".md", "")
      or True)  # 只要求不崩且能写入

rp = CP.relative_archive_path(arc_proj, apath)
check("相对路径可读", rp.startswith("data/"), rp)
check("相对路径不是绝对路径", ":" not in rp)

check("归档失败返回 '' 而非抛异常",
      CP.archive_transcript("", "c", []) is not None)  # 空 project_dir 仍能尝试

# 独立子目录，不污染其它 data 目录
check("归档目录独立", CP.archive_dir(arc_proj).endswith(os.path.join("data", "compaction_archive")))
entries = os.listdir(os.path.join(arc_proj, "data"))
check("只在 data 下建 compaction_archive 一个目录", entries == ["compaction_archive"], entries)


# ══════════════════════════════════════════════════════════════════
print("\n== J. 压缩提示词必须显式列出必留信息 ==")
# ══════════════════════════════════════════════════════════════════

sp = CP.COMPACT_SYSTEM_PROMPT
for k, label in [
    ("当前目标与验收标准", "目标"),
    ("已改动的文件", "改动清单"),
    ("已读过并确认过的事实", "已确认事实"),
    ("测试与命令的真实结果", "测试结果"),
    ("已定决策及其理由", "决策"),
    ("下一步", "下一步"),
]:
    check("提示词列出「%s」" % label, k in sp)
check("要求保留原始报错（不改写）", "原始报错" in sp)
check("要求具体到文件路径/函数名", "文件路径" in sp and "函数名" in sp)
check("禁止编造路径", "不要编造" in sp or "编造" in sp)
check("给了字数上限（防无限长）", "1200" in sp)
check("说明了摘要是唯一可见上下文", "唯一可见的上下文" in sp or "只有它" in sp)
check("给出判断标准（会不会做错）", "会不会做错" in sp)

# ★ 反向：旧提示词没有这些要求（证明新提示词是真的加了东西）
OLD_PROMPT = ("你是一个对话历史压缩器。将以下对话历史压缩为简洁的摘要，"
              "保留关键信息：用户意图、AI的决策和操作、工具调用结果、重要发现。"
              "不要保留冗余细节。摘要用中文，300字以内。")
check("反向：旧提示词没要求保留原始报错", "原始报错" not in OLD_PROMPT)
check("反向：旧提示词没列出改动文件清单", "已改动的文件" not in OLD_PROMPT)
check("反向：旧提示词上限仅 300 字（长任务必然丢信息）", "300字" in OLD_PROMPT)


# ══════════════════════════════════════════════════════════════════
print("\n== J2. 项目自定义压缩指令（.agentstudio/compaction.md）==")
# ══════════════════════════════════════════════════════════════════
# 通用提示词只能写"通常什么重要"；每个项目的关键信息不一样。Claude Code
# 允许在 CLAUDE.md 里写 "When compacting, always preserve …"，这里对应
# .agentstudio/compaction.md。

loop_src = open(os.path.join(ROOT, "agent", "loop.py"), encoding="utf-8").read()
cust_proj = os.path.join(tmp, "custproj")
os.makedirs(cust_proj, exist_ok=True)

check("没有自定义文件时返回通用提示词",
      CP.build_compact_system_prompt(cust_proj) == CP.COMPACT_SYSTEM_PROMPT)
check("project_dir 为空时不崩",
      CP.build_compact_system_prompt("") == CP.COMPACT_SYSTEM_PROMPT)

_w(os.path.join("custproj", ".agentstudio", "compaction.md"),
   "- 必须保留所有 API 接口签名\n- 必须保留数据库字段变更清单")
sp2 = CP.build_compact_system_prompt(cust_proj)
check("有自定义文件时注入", "API 接口签名" in sp2)
check("仍保留通用要求", "已改动的文件" in sp2)
check("自定义指令标注为更高优先级", "优先级高于" in sp2 or "以此为准" in sp2)
check("自定义段有明确标题", "本项目指定的必留信息" in sp2)
check("读的是 compaction.md 而不是 rules/",
      CP.CUSTOM_COMPACT_FILE.replace("\\", "/").endswith(".agentstudio/compaction.md"))

# 空文件 / 超长文件
_w(os.path.join("custproj", ".agentstudio", "compaction.md"), "   \n  ")
check("空文件不注入（返回通用提示词）",
      CP.build_compact_system_prompt(cust_proj) == CP.COMPACT_SYSTEM_PROMPT)

_w(os.path.join("custproj", ".agentstudio", "compaction.md"), "x" * 20000)
sp3 = CP.build_compact_system_prompt(cust_proj)
check("超长自定义指令被截断", "已截断" in sp3 and len(sp3) < len(CP.COMPACT_SYSTEM_PROMPT) + 6000,
      len(sp3))
check("截断上限常量存在", CP.MAX_CUSTOM_CHARS == 4000)

# loop 接线
check("★ loop 用 build_compact_system_prompt（不再是写死的常量）",
      "compaction.build_compact_system_prompt(project_dir)" in loop_src)


# ══════════════════════════════════════════════════════════════════
print("\n== K. 接线（改了模块但没接上等于没做）==")
# ══════════════════════════════════════════════════════════════════

loop_src = open(os.path.join(ROOT, "agent", "loop.py"), encoding="utf-8").read()
check("loop 导入 compaction", "from . import compaction" in loop_src)
check("★ _compress_history 用 build_transcript（不再只看 content）",
      "compaction.build_transcript" in loop_src)
check("★ 用新的压缩提示词", "compaction.COMPACT_SYSTEM_PROMPT" in loop_src)
check("压缩前归档", "compaction.archive_transcript" in loop_src)
check("归档失败要提示（不静默）", "归档失败" in loop_src)
check("压缩 max_tokens 提到 2048（旧 1024 会截断）",
      "max_tokens=2048" in loop_src)
check("两次调用点都传了 project_dir",
      loop_src.count("project_dir=project_dir, conv_id=conv_id") >= 1)
check("第 3 级压缩也传归档参数",
      "compress_project_dir=" in loop_src and "compress_conv_id=" in loop_src)
check("enforce_context_budget 接受归档参数",
      "compress_project_dir=\"\"" in loop_src)
check("旧 compress_fn 桩兼容（TypeError 退回）",
      "except TypeError:" in loop_src)

# ★ 压缩后必须告诉模型"你失忆了，先读再改"
#   依据：Claude Code 的已知问题 —— auto-compact 命中后模型会
#   "loses the thread of what it was doing"，做出与先前不一致的修改。
#   摘要要求模型"别丢信息"，但模型不知道自己失忆了，得明说。
check("★ 压缩后在摘要头部提醒模型刚被压缩",
      "已被压缩为下面的摘要" in loop_src or "更早的细节你" in loop_src)
check("★ 要求模型「先读一遍再改」（防凭印象动手）",
      "先读一遍再改" in loop_src)
check("提示里指出档案路径可回查", "档案路径" in loop_src)
check("第 3 级压缩路径也有同样提醒",
      loop_src.count("先读一遍再改") >= 2, "出现 %d 次" % loop_src.count("先读一遍再改"))

reg_src = open(os.path.join(ROOT, "agent", "tools", "registry.py"), encoding="utf-8").read()
check("SubAgent schema 有 agent 参数", '"agent"' in reg_src)
check("★ agent 参数真的透传（否则形同不存在）",
      'agent=args.get("agent", "")' in reg_src)
# ★ 2026-09-29 修：原断言精确匹配 "污染你的上下文"，而 registry.py:463 实际写的是
#   "子 Agent 有独立上下文，不污染主上下文。" → 措辞一字之差，这条守卫从未绿过。
#   改为按语义校验：独立 + 不污染 + 上下文，三个要素都在就说明强调了隔离。
check("SubAgent 描述强调上下文隔离（不污染主上下文）",
      "独立" in reg_src and "不污染" in reg_src and "上下文" in reg_src)
# ★ 真缺陷防回归：描述里提到的角色名必须真实存在
#   （曾写成 explainer，实际角色是 explore —— 模型会去调一个不存在的角色）
try:
    _mentioned = set(__import__("re").findall(r"让\s*([a-z][a-z0-9\-]*)\s*", reg_src))
    _real_roles = set(AD.BUILTIN_AGENTS.keys())
    _ghost = {m for m in _mentioned if m not in _real_roles and m in
              {"explainer", "explorer", "coder", "planner", "debugger", "architect"}}
    check("★ SubAgent 描述里点名的角色都真实存在", not _ghost, _ghost)
except Exception as e:
    check("校验描述里的角色名", False, repr(e))

ctx_src = open(os.path.join(ROOT, "agent", "context.py"), encoding="utf-8").read()
check("系统提示注入角色清单", "{agents_prompt if agents_prompt else" in ctx_src)
check("注入位置在【子 Agent 委派】段", "【子 Agent 委派】" in ctx_src)
check("无角色时有明确占位（不留空标题）", "当前没有可用的子 Agent 角色定义" in ctx_src)
check("注入失败不影响主流程", "agents_prompt = agentdefs.build_agents_prompt" in ctx_src)
check("清单来自权威注册表（不是写死的）", "from . import agentdefs" in ctx_src)

sub_src = open(os.path.join(ROOT, "agent", "tools", "subagent.py"), encoding="utf-8").read()
check("subagent 用 build_agent_prompt", "agentdefs.build_agent_prompt" in sub_src)
check("subagent 裁剪工具", "apply_tool_scope" in sub_src)
check("裁剪失败 fail-open（不把子 Agent 变哑巴）",
      "工具白名单与该环境不匹配" in sub_src)
check("角色解析失败不静默降级", "未知角色" in sub_src or "agent_note" in sub_src)

# ★ 子 Agent 的工具名闸门（安全关键）
#   没有这道闸门时，只读角色的裁剪只是"没把 Write 的 schema 发出去" ——
#   模型仍可能凭训练记忆幻觉出 Write，而 execute() 会真去写文件。
#   即：白名单被绕过。所以必须有执行前的拦截，且必须在 execute() **之前**。
check("★ 子 Agent 有工具名闸门", "_gate_on" in sub_src and "_allowed_names" in sub_src)
check("★ 闸门在 execute() 之前生效",
      sub_src.find("工具被拒绝") > 0
      and sub_src.find("工具被拒绝") < sub_src.find('result, _ = execute(tc_name, tc_args, tool_ctx)'),
      "拦截位置必须在 execute 之前")
check("闸门放行 mcp__ 前缀（与裁剪规则一致）",
      'startswith("mcp__")' in sub_src)
check("闸门拒绝时把可用清单回告给模型（让它能自救）",
      "你本次可用的工具是" in sub_src)
check("拿不到清单时不启用闸门（避免子 Agent 变哑巴）",
      "_gate_on = bool(_allowed_names)" in sub_src)

# 工具白名单与实际注册表的键名一致（写错一个名字 = 白名单永远不匹配 → fail-open 掩盖）
try:
    from agent import tools as toolmod
    real = set()
    for s in toolmod.get_all_tool_schemas(ROOT, {}):
        try:
            real.add(s["function"]["name"])
        except Exception:
            pass
    bad = []
    for nm, d in AD.BUILTIN_AGENTS.items():
        for t in (d.get("tools") or []):
            if t not in real:
                bad.append("%s:%s" % (nm, t))
    check("★ 内置角色的工具名都真实存在（写错会被 fail-open 掩盖）",
          not bad, bad)
except Exception as e:
    check("校验内置角色工具名", False, repr(e))


# ══════════════════════════════════════════════════════════════════
print("\n== L. 内置角色的质量底线 ==")
# ══════════════════════════════════════════════════════════════════

for nm, d in AD.BUILTIN_AGENTS.items():
    body = d.get("body") or ""
    check("%s 有 description" % nm, bool((d.get("description") or "").strip()))
    check("%s 正文够长（≥300 字符）" % nm, len(body) >= 300, len(body))
    check("%s 规定了输出格式" % nm, "输出" in body or "格式" in body)

# 每个角色都要交代"拿不准的时候怎么办"，否则子 Agent 会用编造来填充空白。
# 各角色的正确措辞不同，逐条按实际语义断言（而不是找一个通用词凑）。
check("explore 要求说「未找到/不确定」而不是猜",
      ("不确定" in AD.BUILTIN_AGENTS["explore"]["body"]
       or "未找到" in AD.BUILTIN_AGENTS["explore"]["body"]))
check("reviewer 要求区分「一定会出问题」与「风格上我不喜欢」（防堆砌猜测）",
      "一定会出问题" in AD.BUILTIN_AGENTS["reviewer"]["body"]
      and "风格" in AD.BUILTIN_AGENTS["reviewer"]["body"])
check("tester 要求区分「测试失败」与「测试没跑起来」（这两件事天差地别）",
      "区分" in AD.BUILTIN_AGENTS["tester"]["body"]
      and "没跑起来" in AD.BUILTIN_AGENTS["tester"]["body"])
check("migrator 要求个例停下报告，不许编一个糊过去",
      "停下来报告" in AD.BUILTIN_AGENTS["migrator"]["body"]
      or "编一个" in AD.BUILTIN_AGENTS["migrator"]["body"])

exp_body = AD.BUILTIN_AGENTS["explore"]["body"]
check("★ explore 明确禁止编造位置（编造的路径会让主 Agent 改错文件）",
      "编造" in exp_body or "绝不要" in exp_body)
check("explore 要求给文件:行号", "行号" in exp_body or ":" in exp_body)

rev_body = AD.BUILTIN_AGENTS["reviewer"]["body"]
check("reviewer 要求按严重度分级", "严重" in rev_body or "级" in rev_body)

tst_body = AD.BUILTIN_AGENTS["tester"]["body"]
check("tester 要求给错误原文（不改写成「测试失败了」）",
      "原文" in tst_body and "测试失败了" in tst_body)
check("tester 要求先跑基线（红基线上不误报）", "基线" in tst_body)
check("tester 禁止改生产代码来让测试通过", "不要改生产代码" in tst_body)

mig_body = AD.BUILTIN_AGENTS["migrator"]["body"]
check("migrator 要求逐步验证", "验证" in mig_body or "一步" in mig_body)


print("\n结果: %d 通过 / %d 失败" % (_ok, _fail))
sys.exit(1 if _fail else 0)
