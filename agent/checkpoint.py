"""
Checkpoint 管理系统
==================
在 Agent 修改文件前自动创建快照，支持随时回滚。

存储结构：
  {project_dir}/.agentstudio/
    checkpoints/
      {conv_id}/
        cp_{timestamp}_{seq}/
          metadata.json
          files/
            {相对路径的文件备份，用 _ 代替 /}

每个 checkpoint 包含：
- id: 唯一标识
- timestamp: 创建时间
- label: 描述（如 "Edit: app.py"）
- files: {相对路径: {before_hash, before_size, backup_filename}}
- turn_index: 第几个 turn
- tool_call_id: 对应哪个工具调用
"""

import os
import json
import time
import hashlib
import shutil


def _studio_dir(project_dir):
    """获取 .agentstudio 目录路径，不存在则创建"""
    d = os.path.join(project_dir, ".agentstudio")
    os.makedirs(d, exist_ok=True)
    # 加个 .gitignore 避免意外提交
    gitignore = os.path.join(d, ".gitignore")
    if not os.path.isfile(gitignore):
        with open(gitignore, "w", encoding="utf-8") as f:
            f.write("# Agent Studio 工作目录\n*\n!.gitignore\n")
    return d


def _cp_dir(project_dir, conv_id):
    """某个会话的 checkpoint 目录"""
    d = os.path.join(_studio_dir(project_dir), "checkpoints", conv_id)
    os.makedirs(d, exist_ok=True)
    return d


def _file_safe_name(rel_path):
    """把相对路径转成安全的文件名（用 _ 代替 / 和 \\）"""
    return rel_path.replace("\\", "_").replace("/", "_").replace(":", "_")


def _file_hash(path):
    """计算文件 SHA256"""
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except Exception:
        return ""


class CheckpointManager:
    """Checkpoint 管理器"""

    MAX_CHECKPOINTS = 100  # 每会话最多保留的 checkpoint 数量

    def __init__(self, project_dir, conv_id):
        self.project_dir = os.path.abspath(project_dir)
        self.conv_id = conv_id
        self.base_dir = _cp_dir(project_dir, conv_id)

    def _rel_path(self, full_path):
        """转成相对路径"""
        full = os.path.abspath(full_path)
        rel = os.path.relpath(full, self.project_dir)
        # 防止越界（.. 跳出项目目录）
        if rel.startswith(".."):
            return None
        return rel.replace("\\", "/")

    def create(self, files, label="", turn_index=0, tool_call_id=""):
        """
        创建 checkpoint，备份指定文件列表。
        files: list of absolute paths (必须在 project_dir 内)
        返回 checkpoint_id
        """
        seq = int(time.time() * 1000)
        cp_id = f"cp_{seq}"
        cp_dir = os.path.join(self.base_dir, cp_id)
        files_dir = os.path.join(cp_dir, "files")
        os.makedirs(files_dir, exist_ok=True)

        file_info = {}
        for fpath in files:
            if not os.path.isfile(fpath):
                continue
            rel = self._rel_path(fpath)
            if not rel:
                continue  # 越界跳过
            backup_name = _file_safe_name(rel) + ".bak"
            backup_path = os.path.join(files_dir, backup_name)
            try:
                shutil.copy2(fpath, backup_path)
                file_info[rel] = {
                    "before_hash": _file_hash(fpath),
                    "before_size": os.path.getsize(fpath),
                    "backup_file": backup_name,
                }
            except Exception:
                continue

        if not file_info:
            # 没有文件被备份（可能都是新建文件），也创建一个空 checkpoint
            pass

        meta = {
            "id": cp_id,
            "timestamp": int(time.time()),
            "label": label or f"修改 {len(file_info)} 个文件",
            "turn_index": turn_index,
            "tool_call_id": tool_call_id,
            "files": file_info,
            "file_count": len(file_info),
        }
        with open(os.path.join(cp_dir, "metadata.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)

        # 超过上限，清理最旧的
        self._cleanup_old()

        return cp_id

    def list(self):
        """列出所有 checkpoint（按时间从新到旧）"""
        if not os.path.isdir(self.base_dir):
            return []
        cps = []
        for name in os.listdir(self.base_dir):
            meta_path = os.path.join(self.base_dir, name, "metadata.json")
            if os.path.isfile(meta_path):
                try:
                    with open(meta_path, "r", encoding="utf-8") as f:
                        cps.append(json.load(f))
                except Exception:
                    continue
        cps.sort(key=lambda x: x["timestamp"], reverse=True)
        return cps

    def get(self, cp_id):
        """获取单个 checkpoint 的 metadata"""
        meta_path = os.path.join(self.base_dir, cp_id, "metadata.json")
        if not os.path.isfile(meta_path):
            return None
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None

    def restore(self, cp_id):
        """
        回滚到指定 checkpoint。
        返回 (success, message, restored_files)
        """
        meta = self.get(cp_id)
        if not meta:
            return False, "checkpoint 不存在", []

        cp_dir = os.path.join(self.base_dir, cp_id)
        files_dir = os.path.join(cp_dir, "files")

        # 先创建反向 checkpoint（记录回滚前的状态，防止误操作）
        current_files = []
        for rel_path in meta["files"]:
            full = os.path.join(self.project_dir, rel_path)
            if os.path.isfile(full):
                current_files.append(full)
        reverse_id = self.create(
            current_files,
            label=f"回滚前快照（回滚到 {cp_id}）",
            turn_index=meta.get("turn_index", 0),
        )

        restored = []
        for rel_path, info in meta["files"].items():
            backup_path = os.path.join(files_dir, info["backup_file"])
            target_path = os.path.join(self.project_dir, rel_path)
            if not os.path.isfile(backup_path):
                continue
            try:
                os.makedirs(os.path.dirname(target_path), exist_ok=True)
                shutil.copy2(backup_path, target_path)
                restored.append(rel_path)
            except Exception:
                continue

        return True, f"已恢复 {len(restored)} 个文件（反向快照: {reverse_id}）", restored

    def _cleanup_old(self):
        """清理超过上限的旧 checkpoint"""
        cps = self.list()
        if len(cps) <= self.MAX_CHECKPOINTS:
            return
        to_remove = cps[self.MAX_CHECKPOINTS:]
        for cp in to_remove:
            cp_dir = os.path.join(self.base_dir, cp["id"])
            try:
                shutil.rmtree(cp_dir, ignore_errors=True)
            except Exception:
                pass

    def get_diff(self, cp_id):
        """
        获取某个 checkpoint 变更的文件列表和摘要。
        返回 {changed_files: [{path, before_hash, after_hash, before_size, after_size}], summary}
        """
        meta = self.get(cp_id)
        if not meta:
            return None

        changed = []
        adds = 0
        mods = 0
        dels = 0
        for rel_path, info in meta["files"].items():
            full = os.path.join(self.project_dir, rel_path)
            current_exists = os.path.isfile(full)
            current_hash = _file_hash(full) if current_exists else ""
            current_size = os.path.getsize(full) if current_exists else 0

            # 删除必须单独计数。原先 deleted 会落进 mods（因为 current_hash=""
            # 必然 != before_hash），界面上的"N 修改"把删除也算进去了。
            status = "modified"
            if not info["before_hash"]:
                status = "added"
                adds += 1
            elif not current_exists:
                status = "deleted"
                dels += 1
            elif current_hash != info["before_hash"]:
                status = "modified"
                mods += 1
            else:
                status = "unchanged"

            changed.append({
                "path": rel_path,
                "status": status,
                "before_hash": info["before_hash"],
                "after_hash": current_hash,
                "before_size": info["before_size"],
                "after_size": current_size,
            })

        unchanged = len(changed) - adds - mods - dels
        return {
            "checkpoint_id": cp_id,
            "changed_files": changed,
            "counts": {"added": adds, "modified": mods,
                       "deleted": dels, "unchanged": unchanged},
            "summary": f"{adds} 新增, {mods} 修改, {dels} 删除, {unchanged} 未变",
        }
