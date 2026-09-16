# -*- coding: utf-8 -*-
"""验证：config.json 读取健壮性。

1. BOM 容忍（记事本另存为 UTF-8 BOM 不再炸）
2. JSON 损坏 → 回退默认 + 挂 _config_error + 坏文件改名隔离（不被后续保存覆盖）
3. 顶层非对象 → 同样走错误路径
4. 文件不存在 → 纯默认，无错误标记
"""
import sys, os, json, glob, tempfile, shutil
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402  (模块级只读一次真实 config.json，无重副作用)

ok = []
bad = []

def chk(name, cond, extra=""):
    (ok if cond else bad).append(name + (" | " + extra if extra else ""))

tmp = tempfile.mkdtemp(prefix="as_cfg_")
try:
    cfg_path = os.path.join(tmp, "config.json")

    # ---- 1. 正常 JSON ----
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump({"agent": {"max_turns": 77}}, f)
    with mock.patch.object(server, "CONFIG_PATH", cfg_path):
        c = server.load_config()
    chk("正常读取", c.get("agent", {}).get("max_turns") == 77)
    chk("正常无错误标记", "_config_error" not in c)
    chk("正常不隔离", not glob.glob(cfg_path + ".bad-*"))

    # ---- 2. BOM 容忍 ----
    with open(cfg_path, "w", encoding="utf-8-sig") as f:
        json.dump({"agent": {"max_turns": 88}}, f)
    with mock.patch.object(server, "CONFIG_PATH", cfg_path):
        c = server.load_config()
    chk("BOM 容忍", c.get("agent", {}).get("max_turns") == 88,
        repr(c.get("agent", {}).get("max_turns")))
    chk("BOM 无错误标记", "_config_error" not in c)

    # ---- 3. JSON 损坏 → 回退 + 标记 + 隔离 ----
    with open(cfg_path, "w", encoding="utf-8") as f:
        f.write('{"agent": {"max_turns": 99,,,}}')
    with mock.patch.object(server, "CONFIG_PATH", cfg_path):
        c = server.load_config()
    chk("损坏回退默认", isinstance(c, dict) and "agent" in c and c["agent"] == server._default_config()["agent"])
    chk("损坏挂错误标记", "_config_error" in c and "读取 config.json 失败" in c["_config_error"])
    bads = glob.glob(cfg_path + ".bad-*")
    chk("损坏文件被隔离", len(bads) == 1, repr(bads))
    if bads:
        with open(bads[0], "r", encoding="utf-8", errors="replace") as f:
            raw = f.read()
        chk("隔离留底内容未动", "max_turns" in raw)
    chk("错误提示含隔离说明", "_config_error" in c and "隔离" in c["_config_error"])
    chk("隔离后原路径无文件", not os.path.isfile(cfg_path))

    # ---- 4. 顶层非对象 ----
    with open(cfg_path, "w", encoding="utf-8") as f:
        f.write('[1, 2, 3]')
    with mock.patch.object(server, "CONFIG_PATH", cfg_path):
        c = server.load_config()
    chk("非对象也报错", "_config_error" in c)
    chk("非对象也隔离", len(glob.glob(cfg_path + ".bad-*")) == 2,
        repr(glob.glob(cfg_path + ".bad-*")))

    # ---- 5. 文件不存在 → 纯默认无标记 ----
    with mock.patch.object(server, "CONFIG_PATH", cfg_path):
        c = server.load_config()
    chk("缺文件回默认", c.get("agent") == server._default_config()["agent"])
    chk("缺文件无标记", "_config_error" not in c)
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("通过 %d 项" % len(ok))
for b in bad:
    print("  FAIL:", b)
sys.exit(1 if bad else 0)
