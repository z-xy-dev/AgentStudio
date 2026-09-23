# -*- coding: utf-8 -*-
"""data/ 目录的启动滚动备份（2026-09-23，个人定位下的最后一块数据保险）。

问题：data/conversations 存着全部对话历史（实测 109MB），磁盘一坏全丢，
且没有任何恢复手段。ADR/决策/规则都在项目 .agentstudio/ 里跟着 git 走，
唯独 conversations/usage 这类运行时数据没有任何冗余。

设计（守"简单不出错"）：
- 只备份**不可再生**的核心：conversations/（对话历史）+ usage.json（成本台账）。
  traces/runs/归档是旁路数据，丢了不心疼，不备份（109MB 全量打包每次启动
  要好几秒，收益配不上代价）。
- ZIP_STORED 不压缩：备份是防丢不是省空间，零压缩让启动开销 ≈ 磁盘拷贝速度。
- 后台 daemon 线程执行：绝不让备份拖慢/阻塞服务启动。
- 滚动保留默认 5 份，只删自己 backups/ 目录里**自己命名格式**的旧 zip。
- 任何异常静默吞掉（记 log）：备份失败不能影响启动，"没有备份"是退回现状。
"""

import os
import threading
import time
import zipfile


def _backup_targets(data_dir):
    """要打包的内容：conversations/ 整目录 + usage.json（存在才带）。"""
    conv = os.path.join(data_dir, "conversations")
    if not os.path.isdir(conv):
        return None
    return conv


def _rotate(backup_dir, keep):
    """滚动清理：真 zip 按 keep 轮换；陈旧 .tmp（>10 分钟）单独清。

    ★ .tmp 绝不参与轮换窗口：混进去会"留 tmp 挤掉真备份"。
      只清超过 10 分钟的陈旧 tmp（正在写的 tmp 是活跃备份，不能碰）。
    """
    try:
        now = time.time()
        zips, stale_tmps = [], []
        for f in os.listdir(backup_dir):
            if f.startswith("conversations_") and f.endswith(".zip"):
                zips.append(f)
            elif f.endswith(".zip.tmp"):
                fp = os.path.join(backup_dir, f)
                try:
                    if now - os.path.getmtime(fp) > 600:
                        stale_tmps.append(f)
                except OSError:
                    pass
        for old in zips[:-keep] if keep and keep > 0 else []:
            try:
                os.remove(os.path.join(backup_dir, old))
            except OSError:
                pass
        for f in stale_tmps:
            try:
                os.remove(os.path.join(backup_dir, f))
            except OSError:
                pass
    except Exception:
        pass


def backup_conversations(data_dir, keep=5):
    """同步执行一次备份并滚动清理。返回 zip 路径；没东西可备份返回 ""。"""
    conv = _backup_targets(data_dir)
    if not conv:
        return ""
    backup_dir = os.path.join(data_dir, "backups")
    os.makedirs(backup_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    out = os.path.join(backup_dir, "conversations_%s.zip" % stamp)
    # 同一秒内重复调用（重启风暴）：跳过新打包，但**滚动清理照常执行**——
    # 否则"清理"这件事会随重启节奏随机失效（单测抓到过这个不一致）。
    if os.path.exists(out):
        _rotate(backup_dir, keep)
        return ""
    tmp = out + ".tmp"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED, allowZip64=True) as zf:
        for root, _dirs, files in os.walk(conv):
            for fn in files:
                fp = os.path.join(root, fn)
                arc = os.path.relpath(fp, data_dir)
                try:
                    zf.write(fp, arc)
                except OSError:
                    continue  # 单个文件被占用/消失：跳过，其余照常
        usage = os.path.join(data_dir, "usage.json")
        if os.path.isfile(usage):
            try:
                zf.write(usage, "usage.json")
            except OSError:
                pass
    # 原子改名：服务中途退出最多留下一个 .tmp 垃圾，不会产生半成品 zip 混进轮换
    os.replace(tmp, out)

    # 滚动清理（与同秒跳过分支共用 _rotate，保证行为一致）
    _rotate(backup_dir, keep)
    return out


def startup_backup(data_dir, keep=5):
    """后台线程执行启动备份。立即返回，绝不阻塞/影响启动流程。"""
    def _run():
        try:
            t0 = time.monotonic()
            out = backup_conversations(data_dir, keep=keep)
            if out:
                print("[backup] 对话历史已备份 → %s（耗时 %.1fs）"
                      % (out, time.monotonic() - t0))
        except Exception as e:
            print("[backup] 备份失败（不影响启动）: %s" % e)

    t = threading.Thread(target=_run, name="data-backup", daemon=True)
    t.start()
    return t
