"""工具定义出网前必须被裁剪成 OpenAI 规范形状 —— 单测。

真 bug（2026-09-16 实测发现）：
我们的 TOOLS 顶层带自定义字段 "category"（read/write/exec，供 workflow.py
过滤只读工具）。OpenAI / DeepSeek 会忽略未知字段所以一直没暴露，
但 **Gemini 的 OpenAI 兼容层严格校验**，直接 400：
  Invalid JSON payload received. Unknown name "category" at 'tools[0]'
也就是说：用户就算填对了 Gemini 的 key，只要工具一挂上就必然失败。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agent import providers as P
import agent.tools as tools_mod

n_pass = n_fail = 0


def ck(name, cond, extra=""):
    global n_pass, n_fail
    if cond:
        n_pass += 1
        print("PASS " + name)
    else:
        n_fail += 1
        print("FAIL " + name + ("  " + str(extra) if extra else ""))


print("=== 1. _sanitize_tools 剥掉 category ===")
sample = [
    {"type": "function",
     "function": {"name": "Read", "description": "读文件",
                  "parameters": {"type": "object", "properties": {}}},
     "category": "read"},
]
out = P._sanitize_tools(sample)
ck("输入 1 项，输出 1 项", len(out) == 1, out)
ck("输出不含 category", all("category" not in t for t in out), out)
ck("输出保留 type", out[0].get("type") == "function")
ck("输出保留 function.name", out[0]["function"].get("name") == "Read")
ck("输出保留 parameters", "parameters" in out[0]["function"])

print()
print("=== 2. 真工具清单（get_all_tool_schemas 的产物）也必须能洗干净 ===")
try:
    real = tools_mod.get_all_tool_schemas(ROOT, None)
except Exception as e:
    real = []
    print("  (取真工具清单失败: %r)" % (e,))
if real:
    ck("真工具清单里确实存在 category（说明这个 bug 是真的）",
       any("category" in t for t in real),
       "无 category 则本 bug 不存在，测试失去意义")
    clean = P._sanitize_tools(real)
    ck("清洗后项数与原始一致", len(clean) == len(real),
       "%d -> %d" % (len(real), len(clean)))
    ck("清洗后无任何 category", all("category" not in t for t in clean))
    ck("清洗后每项都有 type+function",
       all("type" in t and "function" in t for t in clean))
    ck("清洗后 name 非空", all(t["function"].get("name") for t in clean))
    # 注意：不能用 json.dumps 后搜 "category" —— Memory 工具有一个**合法的
    # 参数名**就叫 category（记忆类别枚举）。那样断言会误伤合法参数。
    # 要断的是「顶层不得再有 category 元数据键」。
    top_bad = [t["function"]["name"] for t in clean if "category" in t]
    ck("清洗后没有任何工具的**顶层**含 category", not top_bad, top_bad)
    fn_bad = [t["function"]["name"] for t in clean
              if "category" in t.get("function", {})]
    ck("清洗后没有任何 function 层含 category", not fn_bad, fn_bad)
    # 反过来要确认：Memory 工具的 category **参数**被完整保留（别剥过头）
    mem = [t for t in clean if t["function"]["name"] == "Memory"]
    if mem:
        props = (mem[0]["function"].get("parameters") or {}).get("properties") or {}
        ck("Memory 的 category 参数被保留（合法参数不能误删）", "category" in props,
           list(props.keys()))

print()
print("=== 3. 异常输入不能崩 ===")
ck("None -> []", P._sanitize_tools(None) == [])
ck("空列表 -> []", P._sanitize_tools([]) == [])
ck("非 dict 项被跳过", P._sanitize_tools([None, 1, "x", {"type": "function"}]) == [])
# 缺 function 的项应被丢弃（不合法）
ck("缺 function 的项被丢弃", P._sanitize_tools([{"type": "function"}]) == [])
ck("非 dict 混在正常项里不影响正常项",
   len(P._sanitize_tools([None, sample[0]])) == 1)

print()
print("=== 4. function 内的非规范字段也要剥离 ===")
weird = [{"type": "function",
          "function": {"name": "X", "description": "d",
                       "parameters": {"type": "object"},
                       "internal_note": "不该外发",
                       "category": "read"},
          "category": "read"}]
w = P._sanitize_tools(weird)
ck("剥掉 function.internal_note", "internal_note" not in w[0]["function"], w)
ck("剥掉 function.category", "category" not in w[0]["function"], w)
ck("保留 function.name", w[0]["function"].get("name") == "X")

print()
print("=== 5. 源码确认：_chat_once 真的调用了清洗函数 ===")
src = open(os.path.join(ROOT, "agent", "providers.py"), encoding="utf-8").read()
ck("payload['tools'] 赋值处经过 _sanitize_tools",
   'payload["tools"] = _sanitize_tools(tools)' in src)
ck("没有残留裸赋值 payload['tools'] = tools",
   'payload["tools"] = tools' not in src)

print()
print("汇总: %d 通过, %d 失败" % (n_pass, n_fail))
sys.exit(1 if n_fail else 0)
