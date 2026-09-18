# -*- coding: utf-8 -*-
"""验证：配置热更新边界（memory 铁律：GET 返进程内 / POST 是 merge / 改 models 须重启）。

1. GET 返回进程内 config（缓存陷阱）：改进程内 config 后 GET 立即反映，
   证明它不重新 load_config() —— 这正是"旧服务持端口、GET 仍返旧 config"陷阱的来源。
2. POST 是 merge 语义：只传部分字段，未传字段保留（非覆盖式写盘）。
3. POST 持久化 active_model_id 到磁盘（写盘）；全程用临时 CONFIG_PATH，不碰真实 config.json。
"""
import sys, os, json, tempfile, shutil
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import server  # noqa: E402

ok = []
bad = []
def chk(name, cond, extra=""):
    (ok if cond else bad).append(name + (" | " + extra if extra else ""))


tmp = tempfile.mkdtemp(prefix="as_hotupd_")
try:
    cfg_path = os.path.join(tmp, "config.json")
    BASE = {
        "active_model_id": "deepseek",
        "main": {"provider": "deepseek", "api_key": "real-key-1234567890abcd", "base_url": "u"},
        "models": [{"id": "deepseek", "api_key": "real-key-1234567890abcd"}],
        "agent": {"max_turns": 100, "max_tokens": 8192},
    }
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(BASE, f)

    # ---- 1. GET 返回进程内 config（缓存陷阱） ----
    live = dict(BASE)
    live["active_model_id"] = "IN_MEMORY_MARKER_XYZ"
    with mock.patch.object(server, "CONFIG_PATH", cfg_path), \
         mock.patch.object(server, "config", live):
        with server.app.test_client() as cli:
            resp = cli.get("/api/config")
            got = resp.get_json()
            chk("GET 返回进程内 config（缓存陷阱）",
                got.get("active_model_id") == "IN_MEMORY_MARKER_XYZ",
                repr(got.get("active_model_id")))
            with open(cfg_path, encoding="utf-8-sig") as f:
                disk = json.load(f)
            chk("GET 不改动磁盘", disk["active_model_id"] == "deepseek")

    # ---- 2/3. POST merge 语义 + 持久化 active_model_id ----
    orig_config = server.config
    with mock.patch.object(server, "CONFIG_PATH", cfg_path):
        with server.app.test_client() as cli:
            payload = server._mask_config(BASE)
            payload["active_model_id"] = "qwen"
            payload["agent"] = {"max_turns": 250}
            resp = cli.post("/api/config", json=payload)
            chk("POST 状态 200", resp.status_code == 200, str(resp.status_code))
            with open(cfg_path, encoding="utf-8-sig") as f:
                saved = json.load(f)
            chk("POST 持久化 active_model_id", saved["active_model_id"] == "qwen")
            chk("POST merge 保留未传的 main", saved["main"]["provider"] == "deepseek")
            chk("POST merge 保留未传的 models", len(saved.get("models", [])) == 1)
            chk("POST merge 保留未传的 agent.max_tokens", saved["agent"].get("max_tokens") == 8192)
            chk("POST merge 应用传来的 agent.max_turns", saved["agent"].get("max_turns") == 250)
    server.config = orig_config  # POST 改了全局，恢复
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("PASS %d / FAIL %d" % (len(ok), len(bad)))
for b in bad:
    print("  FAIL:", b)
sys.exit(1 if bad else 0)
