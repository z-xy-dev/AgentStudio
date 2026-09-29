"""基准：实测 DeepSeek 前缀缓存命中率 + 节省 token（跑真实 run_agent 两轮）。

不依赖 8999 服务，直接调用 agent.loop.run_agent 对真实 DeepSeek 模型发两轮，
再从落盘的 trace 读回真实的 cache_hit_tokens / cache_hit_rate（同时验证 Scheme C），
按模型定价算节省。使用独立临时项目，绝不碰用户文件。
"""
import os
import sys
import json
import time
import glob
import tempfile
import shutil

ROOT = "C:/Users/ZXY/Desktop/AgentStudio"
sys.path.insert(0, ROOT)

import agent.loop as loop

CONFIG_PATH = os.path.join(ROOT, "config.json")
with open(CONFIG_PATH, encoding="utf-8") as f:
    config = json.load(f)


def get_pricing(config):
    models = config.get("models") or []
    aid = config.get("active_model_id") or (models[0].get("id") if models else None)
    for m in models:
        if m.get("id") == aid or m.get("name") == aid:
            p = m.get("pricing") or {}
            return {
                "input": float(p.get("input") or 0.14),
                "cache_input": float(p.get("cache_input") or p.get("input") or 0.0028),
                "currency": p.get("currency", "USD"),
                "model": m.get("name") or m.get("id"),
            }
    return {"input": 0.14, "cache_input": 0.0028, "currency": "USD", "model": "?"}


def read_latest_trace(conv_id):
    d = os.path.join(ROOT, "data", "traces", conv_id)
    files = glob.glob(os.path.join(d, "*.json"))
    if not files:
        return None
    f = max(files, key=os.path.getmtime)
    with open(f, encoding="utf-8") as fh:
        return json.load(fh)


def run_turn(conv_id, history, user_msg):
    sink = {"usage": 0}

    def emit(ev):
        if ev.get("type") == "usage":
            sink["usage"] += 1

    def perm(name, args, reason="", force=False):
        return True

    def abort():
        return False

    def plan(data):
        return True

    def bal(cost=0.0):
        return (False, "")

    produced = loop.run_agent(
        {"content": user_msg, "images": []},
        history, PROJECT_DIR, config, emit,
        permission_callback=perm, abort_check=abort, plan_callback=plan,
        balance_watch=bal, conv_id=conv_id, turn_id="t",
    )
    return produced


def main():
    # 建一个独立临时项目（~30 个文件），系统提示足够有体量又不会触发超长索引
    proj = tempfile.mkdtemp(prefix="bench_cache_")
    try:
        for i in range(30):
            with open(os.path.join(proj, "module_%02d.py" % i), "w", encoding="utf-8") as f:
                f.write("# module %d\n\ndef func_%d():\n    return %d\n\n" % (i, i, i))
        with open(os.path.join(proj, "README.md"), "w", encoding="utf-8") as f:
            f.write("# bench project\n\n临时基准项目，用于测前缀缓存命中率。\n")
        global PROJECT_DIR
        PROJECT_DIR = proj

        pricing = get_pricing(config)
        print("模型: %s  计价 %s/百万token (input=%.4f, cache_input=%.4f)"
              % (pricing["model"], pricing["currency"], pricing["input"], pricing["cache_input"]))
        print("项目: %s (30 个 .py + 1 README)\n" % proj)

        cid = "bench-cache-" + time.strftime("%Y%m%d%H%M%S")
        t0 = time.time()
        p1 = run_turn(cid, [], "只回复一句话：你现在用的模型叫什么名字？不要调用任何工具。")
        print("Turn1 耗时 %.1fs" % (time.time() - t0))
        tr1 = read_latest_trace(cid)

        t0 = time.time()
        p2 = run_turn(cid, p1, "再回复一句话确认：上一轮你说了什么？不要调用任何工具。")
        print("Turn2 耗时 %.1fs" % (time.time() - t0))
        tr2 = read_latest_trace(cid)

        def show(label, tr):
            if not tr:
                print("%s: (无 trace)" % label)
                return
            t = tr.get("totals", {})
            p, h = t.get("prompt_tokens", 0), t.get("cache_hit_tokens", 0)
            rate = t.get("cache_hit_rate", 0)
            saved = h * (pricing["input"] - pricing["cache_input"]) / 1e6
            print("%-22s prompt=%-6d hit=%-6d 命中率=%.1f%%  本turn省≈%.5f %s (≈¥%.5f)"
                  % (label, p, h, rate, saved, pricing["currency"], saved * 7.1))

        show("Turn1(首轮/无缓存)", tr1)
        show("Turn2(后续轮/应命中)", tr2)

        if tr1 and tr2:
            tot_hit = tr1["totals"]["cache_hit_tokens"] + tr2["totals"]["cache_hit_tokens"]
            tot_prompt = tr1["totals"]["prompt_tokens"] + tr2["totals"]["prompt_tokens"]
            saved = tot_hit * (pricing["input"] - pricing["cache_input"]) / 1e6
            overall = (tot_hit * 100.0 / tot_prompt) if tot_prompt else 0
            print("\n两轮累计：prompt=%d hit=%d 综合命中率=%.1f%%"
                  % (tot_prompt, tot_hit, overall))
            print("两轮累计省 ≈ %.5f %s (≈¥%.5f)" % (saved, pricing["currency"], saved * 7.1))
            # 把命中部分还原成"全价"对比：若完全没有缓存，多花的钱
            print("若完全不命中，这两轮要多花 ≈ %.5f %s"
                  % (tot_hit * pricing["input"] / 1e6, pricing["currency"]))
    finally:
        shutil.rmtree(proj, ignore_errors=True)


if __name__ == "__main__":
    main()
