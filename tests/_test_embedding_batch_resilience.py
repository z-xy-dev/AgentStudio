# -*- coding: utf-8 -*-
"""embedding encode 批次弹性测试：单批失败只丢该批，不拖垮整体。

背景（2026-09-24 实测）：DashScope 全量重建 14 分钟，最后一批 ReadTimeout
让 encode 整体 return 0，30207 块颗粒无收。修复 = 单批重试 3 次 +
最终失败仅该批占位空向量（调用方跳过），成果保留。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True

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


class FakeResp:
    def __init__(self, batch):
        self.status_code = 200
        self._batch = batch
        self.text = ""

    def json(self):
        return {"data": [{"index": i, "embedding": [1.0, 0.0]} for i in range(len(self._batch))]}


class FlakySession:
    """可编程的假 session：按 (第几次调用) 抛异常或返回 200。"""

    def __init__(self, fail_plan):
        # fail_plan: {call_index(0起): 'raise'} 其余成功
        self.fail_plan = fail_plan
        self.calls = 0
        self.trust_env = True  # 故意给真值，确认 encode 不依赖它

    def post(self, url, headers=None, json=None, timeout=None, proxies=None):
        plan = self.fail_plan.get(self.calls, "ok")
        self.calls += 1
        if plan == "raise":
            raise TimeoutError("ReadTimeout")
        if plan == "500":
            r = FakeResp(json["input"])
            r.status_code = 500
            return r
        return FakeResp(json["input"])


def make_backend(session):
    b = emb.RemoteBackend(base_url="https://fake/v1", api_key="k", model="m", batch_size=10)
    b._session = session
    return b


texts = ["t%d" % i for i in range(12)]  # 2 批：10 + 2

print("== 1. 无失败：全量成功 ==")
b = make_backend(FlakySession({}))
out = b.encode(texts)
check("12 条全部返回", out is not None and len(out) == 12, out and len(out))
check("无空向量", all(v for v in out), out)

print("== 2. 第一批连续 3 次失败：只丢该批 ==")
b2 = make_backend(FlakySession({0: "raise", 1: "raise", 2: "raise"}))
out2 = b2.encode(texts)
check("长度对齐 12", out2 is not None and len(out2) == 12, out2 and len(out2))
check("失败批占位为空", all(not v for v in out2[:10]), out2[:10])
check("成功批保留", all(v for v in out2[10:]), out2[10:])

print("== 3. 第一批失败 2 次、第 3 次成功：重试生效 ==")
b3 = make_backend(FlakySession({0: "raise", 1: "raise"}))
out3 = b3.encode(texts)
check("12 条全部成功", out3 is not None and all(v for v in out3), out3 and sum(1 for v in (out3 or []) if not v))

print("== 4. 500 错误也走重试 ==")
b4 = make_backend(FlakySession({0: "500"}))
out4 = b4.encode(texts)
check("500 重试后成功", out4 is not None and all(v for v in out4))

print("== 5. 鉴权失败立即拉黑 ==")
b5 = make_backend(FlakySession({}))
sess = b5._session


class AuthFailSession(FlakySession):
    def post(self, *a, **kw):
        r = FakeResp([])
        r.status_code = 401
        return r


b6 = make_backend(AuthFailSession({}))
out6 = b6.encode(texts)
check("401 返回 None 并拉黑", out6 is None and b6._dead)

print("\n结果: %d 通过 / %d 失败" % (ok, fail))
sys.exit(0 if fail == 0 else 1)
