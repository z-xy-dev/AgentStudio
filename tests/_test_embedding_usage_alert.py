# -*- coding: utf-8 -*-
"""embedding 用量台账与预算提醒测试（2026-09-24）。

背景：DashScope 余额远端查不到（balance 端点 404 实测），预算监控走本地
台账：encode 捕获响应 usage.total_tokens 记账，跨阈值提醒一次（同月不
重复，reset 重新武装），记账失败绝不打断编码。
"""
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True

from agent import embedding_ledger as ledger
from agent import embeddings as emb

ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print("  PASS  " + name)
    else:
        fail += 1
        print("  [FAIL] %s   %s" % (name, extra))


# 每个用例独立台账文件，互不污染。
# ★ 不用 tempfile + os.unlink：宿主拦截工作区外/删除类操作会把整个测试
#   进程 SIGTERM（2026-09-24 实测）。改用工作区内递增编号文件，跑完不删。
_LEDGER_SEQ = [0]


def fresh_ledger():
    _LEDGER_SEQ[0] += 1
    path = os.path.join(ROOT, "tests", "_tmp_emb_ledger_%d.json" % _LEDGER_SEQ[0])
    try:
        if os.path.exists(path):
            os.unlink(path)
    except OSError:
        path = path.replace(".json", "_%d.json" % time.time_ns())
    ledger._PATH = path
    ledger._cache = None
    with ledger._PENDING_LOCK:
        ledger._PENDING.clear()
    return path


CFG = {"embedding": {"model": "text-embedding-v3",
                     "price_cny_per_mtok": 0.7,
                     "cost_threshold_cny": 1.0}}  # 1 元 ≈ 1.43M tokens 触发

print("== 1. 记账：tokens/requests 累加并落盘 ==")
p = fresh_ledger()
ledger.record(1_000_000, CFG)
ledger.record(500_000, CFG)
st = ledger.get_stats(CFG)
check("tokens 累加 1.5M", st["tokens"] == 1_500_000, st)
check("requests 累加 2", st["requests"] == 2, st)
check("成本 = 1.5M × 0.7 = 1.05", abs(st["cost_cny"] - 1.05) < 1e-6, st["cost_cny"])
p2 = json.load(open(p, encoding="utf-8"))
check("落盘可读", p2["months"][st["month"]]["tokens"] == 1_500_000, p2)

print("== 2. 阈值：跨线提醒一次，同月不重复 ==")
a1 = ledger.pop_pending_alert()
check("跨阈值产生提醒", a1 is not None and "1.05" in a1, a1)
check("提醒槽已取空", ledger.pop_pending_alert() is None)
ledger.record(500_000, CFG)   # 继续烧，但本月已提醒
check("同月不重复提醒", ledger.pop_pending_alert() is None)

print("== 3. reset：清零并重新武装 ==")
ledger.reset()
st = ledger.get_stats(CFG)
check("当月用量清零", st["tokens"] == 0, st)
check("提醒标记清除", st["alerted_this_month"] is False, st)
ledger.record(1_500_000, CFG)
check("reset 后可再次提醒", ledger.pop_pending_alert() is not None)

print("== 4. 阈值 0（默认）：永不提醒 ==")
p = fresh_ledger()
cfg_off = {"embedding": {"cost_threshold_cny": 0}}
ledger.record(10_000_000, cfg_off)
check("阈值关闭不提醒", ledger.pop_pending_alert() is None)
check("但记账照常", ledger.get_stats(cfg_off)["tokens"] == 10_000_000)

print("== 5. 单价：显式配置 > 模型名查表 > 兜底 ==")
check("显式价生效", ledger.price_for({"embedding": {"price_cny_per_mtok": 2.5}}) == 2.5)
check("v3 查表 0.7", ledger.price_for({"embedding": {"model": "text-embedding-v3"}}) == 0.7)
check("未知模型兜底 1.0", ledger.price_for({"embedding": {"model": "foo"}}) == 1.0)
check("空配置兜底 1.0", ledger.price_for({}) == 1.0)

print("== 6. encode 捕获 usage.total_tokens（假 session） ==")
p = fresh_ledger()


class FakeResp:
    status_code = 200
    text = ""

    def __init__(self, n):
        self._n = n

    def json(self):
        return {"data": [{"index": i, "embedding": [1.0, 0.0]} for i in range(self._n)],
                "usage": {"total_tokens": 100 * self._n}}


class FakeSession:
    trust_env = False

    def post(self, url, headers=None, json=None, timeout=None, proxies=None):
        return FakeResp(len(json["input"]))


b = emb.RemoteBackend(base_url="https://fake/v1", api_key="k", model="m", batch_size=10)
b._session = FakeSession()
out = b.encode(["t%d" % i for i in range(12)])  # 2 批 ×10+2 条
check("编码成功", out is not None and len(out) == 12)
b._usage_pending = 0  # 清掉直调残留，单独验证包装层记账
# 白盒注入：get_backend 直接返回假后端（直接改 _BACKEND_KEY 会被
# config 重算的 key 打穿，重建真后端真探测 DashScope 花真钱）
_orig_get_backend = emb.get_backend
emb.get_backend = lambda *a, **k: b
try:
    out2 = emb.encode(["t%d" % i for i in range(12)], CFG)
finally:
    emb.get_backend = _orig_get_backend
st = ledger.get_stats(CFG)
check("台账记到 usage 1200", st["tokens"] == 1200, st)
check("包装层记账 1 次", st["requests"] == 1, st)  # 直调 b.encode 不记账，只有包装层记

print("== 7. 记账失败不炸编码（旁路铁律） ==")
p = fresh_ledger()
ledger._PATH = os.path.join(p, "不可创建", "x.json")  # 强制落盘失败
ledger._cache = None
b2 = emb.RemoteBackend(base_url="https://fake/v1", api_key="k", model="m", batch_size=10)
b2._session = FakeSession()
emb.get_backend = lambda *a, **k: b2  # 不走真探测（CFG 无端点，也避免花真钱）
try:
    out2 = emb.encode(["a", "b"], CFG)
finally:
    emb.get_backend = _orig_get_backend
check("落盘失败编码仍成功", out2 is not None and len(out2) == 2 and all(out2))

print("== 8. 台账文件损坏：静默重建 ==")
p = fresh_ledger()
with open(p, "w", encoding="utf-8") as f:
    f.write("{corrupted!!")
ledger._cache = None
ledger.record(123, CFG)
check("损坏后记账正常", ledger.get_stats(CFG)["tokens"] == 123)

print("\n汇总: %d passed, %d failed" % (ok, fail))
sys.exit(1 if fail else 0)
