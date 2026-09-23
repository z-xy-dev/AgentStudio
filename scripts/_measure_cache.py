import os, json, glob
from collections import Counter

trace_dir = os.path.join(os.getcwd(), "data", "traces")
files = glob.glob(os.path.join(trace_dir, "**", "*.json"), recursive=True)

total_prompt = 0
total_hit = 0
total_completion = 0
budget_actions = Counter()
budget_saved = 0
n_runs = 0
n_steps = 0
n_runs_with_budget = 0
date_hits = Counter()
date_prompt = Counter()

for fp in files:
    try:
        with open(fp, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        continue
    n_runs += 1
    start = d.get("start", 0)
    steps = d.get("steps", [])
    for s in steps:
        if s.get("kind") != "model":
            continue
        n_steps += 1
        p = s.get("prompt_tokens", 0) or 0
        h = s.get("cache_hit_tokens", 0) or 0
        c = s.get("completion_tokens", 0) or 0
        total_prompt += p
        total_hit += h
        total_completion += c
        # date bucket
        import datetime as dt
        day = dt.datetime.fromtimestamp(start, dt.timezone.utc).strftime("%Y-%m-%d")
        date_prompt[day] += p
        date_hits[day] += h
    # budget actions
    for s in steps:
        if s.get("kind") == "budget":
            n_runs_with_budget += 1
            a = s.get("action", "")
            if isinstance(a, list):
                a = tuple(a)
            elif not isinstance(a, str):
                a = str(a)
            budget_actions[a] += 1
            sv = s.get("saved_tokens") or s.get("saved") or 0
            try:
                budget_saved += int(sv)
            except Exception:
                pass

print("runs:", n_runs, "model steps:", n_steps)
print("total prompt tokens:", total_prompt)
print("total cache_hit tokens:", total_hit)
if total_prompt:
    print("overall cache hit rate: %.2f%%" % (100.0 * total_hit / total_prompt))
print("total completion tokens:", total_completion)
print("budget actions:", dict(budget_actions))
print("budget saved_tokens recorded:", budget_saved)
print("runs with budget step:", n_runs_with_budget)
print("--- by date (prompt / hit / rate) ---")
for day in sorted(date_prompt):
    p = date_prompt[day]
    h = date_hits[day]
    rate = (100.0 * h / p) if p else 0
    print("%s  prompt=%-12d hit=%-12d  %.2f%%" % (day, p, h, rate))
