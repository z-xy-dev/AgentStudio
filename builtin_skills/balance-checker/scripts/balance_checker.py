#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""API 余额查询（AgentStudio 内置技能脚本）。

只读：只查余额、报告失败原因，不做任何"扣费/充值/改配置"的动作。
余额判定与查询逻辑的单一来源是仓库内的 agent/billing.py ——
本脚本只负责：定位配置 -> 调用它 -> 把结果格式化成人话。

用法:
    python balance_checker.py [--config PATH] [--model ID] [--json] [--timeout S]

退出码:
    0  出了报告（个别模型查询失败也算 0，失败原因写在报告行里）
    1  没能出报告（找不到/读不懂配置、找不到 agent/billing.py、--model 没匹配上）

安全约定：脚本读取 config.json 里的 api_key 只用于向对应服务商自己的
余额接口发请求；密钥本身绝不会出现在任何输出里。
"""
import argparse
import datetime
import importlib
import json
import os
import sys

CURRENCY_SYMBOLS = {"CNY": "¥", "USD": "$", "EUR": "€", "JPY": "JP¥"}


def find_repo_root(config_path=None):
    """定位含 agent/billing.py 的 AgentStudio 仓库根。

    探测顺序：环境变量 AGENTSTUDIO_ROOT -> 脚本自身位置向上推导
    （scripts/ -> 技能目录 -> builtin_skills/ -> 仓库根）-> --config 所在目录。
    都找不到返回 None。
    """
    cands = []
    env = os.environ.get("AGENTSTUDIO_ROOT")
    if env:
        cands.append(env)
    d = os.path.dirname(os.path.abspath(__file__))   # .../scripts
    for _ in range(4):
        d = os.path.dirname(d)
        cands.append(d)
    if config_path:
        cands.append(os.path.dirname(os.path.abspath(config_path)))
    for c in cands:
        if c and os.path.isfile(os.path.join(c, "agent", "billing.py")):
            return c
    return None


def load_config(path):
    """读 config.json（utf-8-sig：记事本存成带 BOM 也能读）。"""
    with open(path, "r", encoding="utf-8-sig") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("配置顶层必须是 JSON 对象")
    return data


def import_billing(root):
    """把仓库根加进 sys.path 后导入统一计费模块。"""
    if root not in sys.path:
        sys.path.insert(0, root)
    return importlib.import_module("agent.billing")


def money(balance, currency):
    sym = CURRENCY_SYMBOLS.get((currency or "").upper(), "")
    try:
        return "%s%.2f" % (sym, float(balance))
    except (TypeError, ValueError):
        return "%s%s" % (sym, balance)


def mark_low(row):
    """低于阈值（发消息会被拦截）才算"不足"。未设阈值（0）不算。"""
    thr = float(row.get("threshold") or 0)
    if thr <= 0 or not (row.get("supported") and row.get("ok")):
        return False
    try:
        return float(row.get("balance")) < thr
    except (TypeError, ValueError):
        return False


def fmt_row_text(row):
    """把一行结果格式化成人话。返回 (状态符, 正文)。"""
    label = row.get("label") or row.get("id") or "?"
    if not row.get("supported"):
        url = row.get("console_url") or ""
        tail = ("控制台查看: " + url) if url else "该服务商未提供余额接口"
        return "○", "%s  无余额 API  %s" % (label, tail)
    if row.get("ok"):
        s = "%s  %s" % (label, money(row.get("balance"), row.get("currency")))
        thr = float(row.get("threshold") or 0)
        if thr > 0:
            s += "  （低于 %s 会拦截发送）" % money(thr, row.get("currency"))
        if row.get("low"):
            return "⚠", s + "  余额不足，请充值"
        return "●", s + "  正常"
    err = row.get("error") or "未知错误"
    url = row.get("console_url") or ""
    tail = ("；也可去控制台确认: " + url) if url else ""
    return "✗", "%s  查询失败  %s%s" % (label, err, tail)


def summarize(rows):
    s = {"total": len(rows), "supported": 0, "ok": 0,
         "low": 0, "failed": 0, "unsupported": 0}
    for r in rows:
        if not r.get("supported"):
            s["unsupported"] += 1
        elif r.get("ok"):
            s["supported"] += 1
            s["ok"] += 1
            if r.get("low"):
                s["low"] += 1
        else:
            s["failed"] += 1
    return s


def render_text(rows, cfg_path, summary):
    lines = ["API 余额查询 · %s" % datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
             "配置：%s" % cfg_path, ""]
    if not rows:
        lines.append("  配置里没有启用中的模型，没东西可查。")
    for r in rows:
        mark, body = fmt_row_text(r)
        lines.append("  %s %s" % (mark, body))
    lines.append("")
    lines.append("小结：可查余额 %d 个（其中余额不足 %d 个）、查询失败 %d 个、无余额 API %d 个。"
                 % (summary["ok"], summary["low"], summary["failed"], summary["unsupported"]))
    if summary["low"]:
        lines.append("提醒：低于阈值的模型发消息会被拦截，请尽快充值。")
    if summary["failed"]:
        lines.append("提醒：失败只代表没查到（限流/网络/密钥无效），不代表扣了钱。")
    return "\n".join(lines)


def _die(msg, as_json):
    if as_json:
        print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False))
    else:
        print(msg, file=sys.stderr)
    return 1


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="查询 AgentStudio 配置里各启用模型的 API 账户余额（只读）")
    ap.add_argument("--config", help="config.json 路径（默认自动从 AgentStudio 仓库根找）")
    ap.add_argument("--model", action="append", default=[],
                    help="只查指定模型 id，可重复传（如 --model deepseek）")
    ap.add_argument("--json", action="store_true", help="只输出 JSON（人类可读说明静音）")
    ap.add_argument("--timeout", type=int, default=None,
                    help="单个请求超时秒数（默认用 billing 模块的 15 秒）")
    args = ap.parse_args(argv)

    root = find_repo_root(args.config)
    cfg_path = args.config or (os.path.join(root, "config.json") if root else None)
    if not cfg_path or not os.path.isfile(cfg_path):
        return _die("找不到配置文件 config.json（试过：%s）。可用 --config 指定路径，"
                    "或设 AGENTSTUDIO_ROOT 指向 AgentStudio 仓库根。"
                    % (cfg_path or "<未知>"), args.json)
    if not root:
        return _die("配置所在目录和脚本自身位置都找不到 agent/billing.py，"
                    "无法复用统一计费逻辑。请设 AGENTSTUDIO_ROOT 指向 AgentStudio 仓库根。",
                    args.json)
    try:
        config = load_config(cfg_path)
    except Exception as e:
        return _die("配置文件读不出来（%s）：%s" % (cfg_path, e), args.json)
    try:
        billing = import_billing(root)
    except Exception as e:
        return _die("加载 agent/billing.py 失败：%s" % e, args.json)
    if args.timeout:
        billing.TIMEOUT = int(args.timeout)

    models = [m for m in (config.get("models") or []) if m.get("enabled")]
    if args.model:
        wanted = set(args.model)
        have = {m.get("id") for m in models}
        missing = sorted(wanted - have)
        if missing:
            return _die("配置里没有这些启用中的模型 id：%s（可选：%s）"
                        % (", ".join(missing),
                           ", ".join(sorted(x for x in have if x))), args.json)
        models = [m for m in models if m.get("id") in wanted]

    config = dict(config)
    config["models"] = models
    rows = billing.query_all_balances(config)
    for r in rows:
        r.pop("raw", None)          # 服务商原始响应体不外带，报告只要结论
        r["low"] = mark_low(r)
    summary = summarize(rows)

    if args.json:
        print(json.dumps({"ok": True,
                          "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                          "config": cfg_path, "root": root,
                          "models": rows, "summary": summary},
                         ensure_ascii=False, indent=2))
    else:
        print(render_text(rows, cfg_path, summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
