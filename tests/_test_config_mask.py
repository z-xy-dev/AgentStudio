# -*- coding: utf-8 -*-
"""验证：api_key 掩码闭环（GET /api/config 不再明文回 key）。

1. _mask_config：非空 key → "$masked$***末4位"；空 key 保持空
2. _unmask_config：掩码值还原为当前配置真实值（位置对位置）
3. POST 端到端：GET 的掩码回传 → 保存后磁盘里仍是真实 key
4. 用户改 key / 清空 key 正常生效；掩码值绝不落盘
5. models 数组（列表路径）与嵌套 dict 都能正确还原
"""
import sys, os, json, tempfile, shutil
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402

ok = []
bad = []

def chk(name, cond, extra=""):
    (ok if cond else bad).append(name + (" | " + extra if extra else ""))

tmp = tempfile.mkdtemp(prefix="as_mask_")
try:
    cfg_path = os.path.join(tmp, "config.json")
    REAL = {
        "main": {"provider": "deepseek", "api_key": "fake-key-abcdef1234567890wxyz", "base_url": "u"},
        "search": {"provider": "tavily", "api_key": ""},
        "models": [
            {"id": "a", "api_key": "key-aaaa-1111222233334444", "label": "A"},
            {"id": "b", "api_key": "", "label": "B"},
        ],
    }
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(REAL, f)
    with mock.patch.object(server, "CONFIG_PATH", cfg_path):
        cur = server.load_config()

    # ---- 1. 掩码 ----
    masked = server._mask_config(cur)
    mk = masked["main"]["api_key"]
    chk("非空 key 被掩码", mk.startswith("$masked$***"), repr(mk))
    chk("掩码只露末 4 位", mk.endswith("wxyz"), repr(mk))
    chk("掩码不含完整 key", "abcdef1234567890" not in json.dumps(masked))
    chk("空 key 保持空", masked["search"]["api_key"] == "")
    chk("models[0] 掩码", masked["models"][0]["api_key"].startswith("$masked$***"))
    chk("models[1] 空 key 保持空", masked["models"][1]["api_key"] == "")
    chk("原配置未被改动", cur["main"]["api_key"] == REAL["main"]["api_key"])
    chk("短 key 不泄露(<=8 全 *** )",
        server._mask_key_value("short") == "$masked$***" + "***",
        repr(server._mask_key_value("short")))

    # ---- 2. 还原（位置对位置） ----
    restored = server._unmask_config(masked, cur)
    chk("dict 路径还原", restored["main"]["api_key"] == REAL["main"]["api_key"])
    chk("列表路径还原", restored["models"][0]["api_key"] == REAL["models"][0]["api_key"])
    chk("空 key 还原仍为空", restored["search"]["api_key"] == ""
        and restored["models"][1]["api_key"] == "")

    # ---- 3. 用户改 key / 清空 key ----
    changed = server._mask_config(cur)
    changed["main"]["api_key"] = "brand-new-key-9999"
    changed["models"][1]["api_key"] = "new-b-key"
    changed["search"]["api_key"] = ""  # 本来就空
    r2 = server._unmask_config(changed, cur)
    chk("用户填新 key 生效", r2["main"]["api_key"] == "brand-new-key-9999")
    chk("用户新增 key 生效", r2["models"][1]["api_key"] == "new-b-key")

    cleared = server._mask_config(cur)
    cleared["main"]["api_key"] = ""
    r3 = server._unmask_config(cleared, cur)
    chk("用户清空 key 生效", r3["main"]["api_key"] == "")

    # ---- 4. 端到端 POST：掩码回传，磁盘保持真实值 ----
    with mock.patch.object(server, "CONFIG_PATH", cfg_path), \
         mock.patch.object(server, "config", cur):
        with server.app.test_client() as cli:
            resp = cli.get("/api/config")
            got = resp.get_json()
            chk("GET 状态 200", resp.status_code == 200)
            chk("GET 不含明文 key",
                REAL["main"]["api_key"] not in json.dumps(got))
            chk("GET 返回掩码", got["main"]["api_key"].startswith("$masked$***"))

            # 前端把掩码原样传回 + 改一个无关字段
            got["agent"] = {"max_turns": 66}
            resp2 = cli.post("/api/config", json=got)
            chk("POST 状态 200", resp2.status_code == 200, str(resp2.status_code))

    with open(cfg_path, "r", encoding="utf-8-sig") as f:
        saved = json.load(f)
    chk("磁盘 key 仍是真实值", saved["main"]["api_key"] == REAL["main"]["api_key"],
        repr(saved["main"]["api_key"]))
    chk("磁盘 models key 真实", saved["models"][0]["api_key"] == REAL["models"][0]["api_key"])
    chk("无关字段 merge 生效", saved.get("agent", {}).get("max_turns") == 66)

    # ---- 5. 防御：掩码值找不到对应旧值时不得落盘 ----
    bogus = {"models": [{"id": "c", "api_key": "$masked$***fake"}]}
    r4 = server._unmask_config(bogus, cur)
    chk("无对应旧值时字段被丢弃", "api_key" not in r4["models"][0], repr(r4))

    # ---- 6. 新增槽位带真实 key 正常写入（不受掩码逻辑影响） ----
    addnew = {"models": server._unmask_config(
        server._mask_config(cur), cur)["models"] + [{"id": "d", "api_key": "new-slot-key-0001"}]}
    r5 = server._unmask_config(addnew, cur)
    chk("新增槽位真实 key 保留", r5["models"][-1]["api_key"] == "new-slot-key-0001")
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("PASS %d / FAIL %d" % (len(ok), len(bad)))
for b in bad:
    print("  FAIL:", b)
sys.exit(1 if bad else 0)
