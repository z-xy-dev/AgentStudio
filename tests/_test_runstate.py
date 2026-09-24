"""长任务运行态（断点续跑）回归 —— 2026-09-22

补的缺陷：一轮 agent 跑几十分钟上百轮，服务重启 / 崩溃 / 宿主回收进程后
进度全部消失，用户只知道"好像断了"，不知道做到哪、要不要重来。项目日志里
宿主回收 shell 已发生 4 次（30-50 分钟一次），和长任务的尺度正面冲突。

本测试覆盖：生命周期、中断判定、**正常结束不得被误判成中断**（最容易出错的
一条）、写盘节流、恢复指令、防膨胀、server 接线。
"""
import os
import sys
import time
import shutil
import atexit
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from agent import runstate as rs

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


# 运行容器：所有沙盒放一个目录下，退出时一次 rmtree（桌面删除 0.4~0.9s/次）
BASE = os.path.join(HERE, "_tmp_runstate")
RUN = os.path.join(BASE, "run_%d_%d" % (os.getpid(), int(time.time())))
os.makedirs(RUN, exist_ok=True)
rs.RUNS_DIR = os.path.join(RUN, "runs")


def _cleanup():
    shutil.rmtree(RUN, ignore_errors=True)


atexit.register(_cleanup)

print("== A. 生命周期 ==")
r = rs.start("c1", "t1", user_text="重构订单模块", project_dir="D:/p", model_id="deepseek")
check("start 后是 running", r["status"] == rs.STATUS_RUNNING, r["status"])
check("start 立刻落盘", rs.load("c1", "t1") is not None)
check("盘上也是 running", rs.load("c1", "t1")["status"] == rs.STATUS_RUNNING)

rs.update("t1", last_action="Edit src/order.py", bump=1, force=True)
rs.update("t1", last_text="正在拆分 service 层", bump=1, force=True)
on_disk = rs.load("c1", "t1")
check("last_action 写入", on_disk["last_action"] == "Edit src/order.py", on_disk["last_action"])
check("last_text 写入", "service" in on_disk["last_text"], on_disk["last_text"])
check("事件计数累加", on_disk["events"] == 2, on_disk["events"])
# A 节用完了要收尾：否则它会带着 running 状态混进后面的中断扫描
# （代码行为是对的——没收尾就是中断，是测试自己没收尾）
rs.finish("t1", rs.STATUS_DONE)
check("收尾后盘上是 done", rs.load("c1", "t1")["status"] == rs.STATUS_DONE)

print("\n== B. 中断判定 ==")
rs.start("c1", "t2", user_text="写单元测试")
check("未收尾的记录算中断", len(rs.scan_interrupted(mark=True)) == 1)
scan2 = rs.scan_interrupted(mark=True)
check("已标记过的不再重复报", len(scan2) == 0, scan2)
check("list_interrupted 能查到", len(rs.list_interrupted()) == 1)
rec = rs.list_interrupted()[0]
check("中断记录带原因", bool(rec.get("reason")), rec.get("reason"))
check("中断记录保留原始需求", rec.get("user_text") == "写单元测试", rec.get("user_text"))

print("\n== C. 正常结束绝不能被误判成中断（最关键的一条）==")
rs.start("c2", "t3", user_text="正常任务")
rs.finish("t3", rs.STATUS_DONE)
check("done 不进中断列表",
      all(r["turn_id"] != "t3" for r in rs.list_interrupted()),
      [r["turn_id"] for r in rs.list_interrupted()])
rs.start("c2", "t4", user_text="被中止的任务")
rs.finish("t4", rs.STATUS_ABORTED, "用户中止")
check("aborted 不进中断列表",
      all(r["turn_id"] != "t4" for r in rs.list_interrupted()))
rs.start("c2", "t5", user_text="报错的任务")
rs.finish("t5", rs.STATUS_ERROR, "限流")
check("error 不进中断列表",
      all(r["turn_id"] != "t5" for r in rs.list_interrupted()))
check("finish 后盘上状态也被改写", rs.load("c2", "t3")["status"] == rs.STATUS_DONE)
check("中断总数仍为 1", len(rs.list_interrupted()) == 1, len(rs.list_interrupted()))

print("\n== D. 收尾幂等（worker 兜底不会覆盖正常状态）==")
rs.start("c3", "t6", user_text="幂等")
rs.finish("t6", rs.STATUS_DONE)
again = rs.finish("t6", rs.STATUS_ERROR, "worker 异常结束")
check("重复 finish 返回 None（不覆盖）", again is None, again)
check("状态仍是 done", rs.load("c3", "t6")["status"] == rs.STATUS_DONE)

print("\n== E. 写盘节流 ==")
rs.start("c4", "t7", user_text="节流")
for i in range(50):
    rs.update("t7", last_action="step-%d" % i, bump=1)
disk_before = rs.load("c4", "t7")
check("未到节流窗口时磁盘不刷新", disk_before["last_action"] != "step-49",
      disk_before["last_action"])
rs.update("t7", last_action="final", bump=1, force=True)
check("force 立即落盘", rs.load("c4", "t7")["last_action"] == "final")
rs.finish("t7", rs.STATUS_DONE)

print("\n== F. 恢复指令 ==")
rs.start("c5", "t8", user_text="把支付模块拆成两层")
rs.update("t8", last_action="Edit pay/service.py", bump=1, force=True)
rs.update("t8", last_text="已提取 PaymentService，还剩回调没迁移", bump=1, force=True)
rs.scan_interrupted(mark=True)
rec8 = [r for r in rs.list_interrupted() if r["turn_id"] == "t8"][0]
prompt = rs.build_resume_prompt(rec8)
check("含继续标记", "继续" in prompt)
check("含中断原因", "中断" in prompt)
check("含最后动作", "pay/service.py" in prompt, prompt)
check("含原始需求", "支付模块" in prompt)
check("提醒不要重做", "不要重做" in prompt)
check("空记录返回空串", rs.build_resume_prompt(None) == "")

print("\n== G. 放弃与防膨胀 ==")
check("discard 能删掉记录", rs.discard("t8") is True)
check("discard 后不再列出",
      all(r["turn_id"] != "t8" for r in rs.list_interrupted()))
for i in range(30):
    rs.start("c6", "bulk-%d" % i, user_text="批量")
    rs.finish("bulk-%d" % i, rs.STATUS_DONE)
removed = rs.prune(max_per_conv=20)
check("prune 限制每会话条数", removed >= 10, removed)

print("\n== H. 路径安全 ==")
p = rs.path_for("../../evil", "a/b")
check("conv_id 里的穿越被挡", ".." not in os.path.basename(os.path.dirname(p)), p)
check("turn_id 里的分隔符被挡", os.path.basename(p).count(os.sep) == 0, p)

print("\n== I. server.py 接线 ==")
srv = "".join(open(p, encoding="utf-8").read().replace("@bp.route", "@app.route") for p in ([os.path.join(ROOT, "server.py")] + sorted(__import__("glob").glob(os.path.join(ROOT, "webapp", "*.py")))))
check("import runstate", "import agent.runstate as runstate" in srv)
check("chat_agent 里 start", "runstate.start(conv[" in srv)
check("emit 里更新进度", "runstate.update(turn_id" in srv)
check("done/aborted/error 会收尾",
      "runstate.finish(turn_id, runstate.STATUS_DONE)" in srv
      and "runstate.finish(turn_id, runstate.STATUS_ABORTED" in srv)
check("worker 兜底收尾", "runstate.finish(turn_id, runstate.STATUS_ERROR" in srv)
check("启动时扫描孤儿", "runstate.scan_interrupted(mark=True)" in srv)
check("有 interrupted 查询接口", "/api/runs/interrupted" in srv)
check("有 resume 接口", "/api/runs/<turn_id>/resume" in srv)
check("有 discard 接口", "/api/runs/<turn_id>/discard" in srv)

print("\n== J. 前端接线 ==")
conv = open(os.path.join(ROOT, "static", "js", "app.conv.js"), encoding="utf-8").read()
css = open(os.path.join(ROOT, "static", "css", "app.css"), encoding="utf-8").read()
check("加载会话后查询未完成任务", "checkInterruptedRuns(id)" in conv)
check("有「继续」入口", "function resumeInterruptedRun" in conv)
check("有「放弃」入口", "function discardInterruptedRun" in conv)
check("换会话清掉旧卡片", "removeInterruptedCard();   // 换到新会话" in conv)
check("卡片插在消息容器外（不干扰行复用）", "host.insertBefore(box, msgs)" in conv)
check("继续时填进输入框由用户发送", "input.value = d.resume_text" in conv)
check("有卡片样式", ".interrupted-card" in css)
check("样式显式重置 white-space", "white-space: normal" in css)

print("\n结果: %d 通过 / %d 失败" % (_ok, _fail))
sys.exit(1 if _fail else 0)
