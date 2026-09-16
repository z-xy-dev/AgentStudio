# -*- coding: utf-8 -*-
"""改进版：修掉"过渡语被当最终输出"的问题，重跑项目体检流水线。"""
import io
import json
import time
import urllib.request

opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
urllib.request.install_opener(opener)
BASE = "http://localhost:8999"


def call(path, body=None, method="GET"):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    return json.loads(opener.open(req, timeout=30).read().decode("utf-8"))


ANTITALK = ("\n\n硬性要求：\n"
            "- 第一轮就必须实际调用读取工具获取信息，禁止只输出\"我将开始…\"之类的过渡语；\n"
            "- 输出总结前必须已经拿到真实文件内容，总结里只能写你亲眼读到的事实，禁止编造；\n"
            "- 你的最后一条消息就是交付物，直接给出最终总结，不要留给别人追问的余地。")

wf = {
    "name": "项目体检流水线",
    "description": "第一步只读浏览项目并总结（必须真实读文件）；第二步基于总结给改进建议（纯生成）",
    "steps": [
        {
            "id": "s1", "name": "项目速览（只读）",
            "prompt": "任务：{{input}}\n\n"
                      "请只读浏览当前项目（README、CHANGELOG、目录结构、主要入口文件），"
                      "不要修改任何文件。用不超过 5 句话总结：① 这个项目是做什么的；② 技术栈；"
                      "③ 目录结构概貌。" + ANTITALK,
            "mode": "fast", "tools": "read", "depends_on": [], "stop_on_error": True,
        },
        {
            "id": "s2", "name": "改进建议（纯生成）",
            "prompt": "下面是同事实地调查后写的项目总结：\n{{s1.output}}\n\n"
                      "请只基于这份总结（不要编造总结之外的事实），给出 2 条最有价值且实现成本低的改进建议，"
                      "每条不超过 3 句话。如果总结里信息不够，就明确说\"依据不足\"并说明还缺什么。",
            "mode": "fast", "tools": "none", "depends_on": ["s1"], "stop_on_error": True,
        },
    ],
}
print("更新工作流:", call("/api/workflows", {"workflow": wf}, "POST"))
flows = call("/api/workflows")["workflows"]
wf_id = next(w["id"] for w in flows if w["name"] == wf["name"])

r = call("/api/workflows/%s/run" % wf_id,
         {"variables": {"input": "给我一份项目概览，并评估是否值得补充用户文档"}}, "POST")
run_id = r["run_id"]
print("已启动运行:", run_id)

last = ""
for _ in range(150):
    time.sleep(2)
    run = call("/api/workflows/runs/" + run_id)["run"]
    line = " | ".join("%s:%s(%s轮)" % (sid, st["status"], st["turns"])
                      for sid, st in run["steps"].items())
    if line != last:
        print("  进度:", line)
        last = line
    if run["status"] != "running":
        break

print("\n最终状态:", run["status"], run.get("error") or "")
for sid, st in run["steps"].items():
    print("\n──── %s（%s，%s 轮）────" % (sid, st["status"], st["turns"]))
    print((st["output"] or st.get("error") or "")[:700])
