"""
Diff 引擎 + 暂存区管理
======================
暂存式编辑：Agent 的 Edit/Write 先写入暂存区，用户审查后决定 accept/reject。

存储结构：
  {project_dir}/.agentstudio/
    staging/
      {conv_id}/
        {diff_id}/
          metadata.json
          original.py   (原文件备份)
          modified.py   (修改后版本)
          diff.txt      (unified diff)

状态：
  pending  - 待用户确认
  accepted - 已接受并应用
  rejected - 已拒绝
  expired  - 已过期（会话结束后自动清理）
"""

import os
import json
import time
import difflib
import shutil


def _ensure_dir(d, retries=6, delay=0.15):
    """创建目录，失败时重试若干次。

    Windows 上项目目录被占用（如正在运行的 dev server 持有文件句柄）时，
    os.makedirs 会抛 PermissionError(WinError 5)。这类锁通常是瞬时的，
    重试几次即可成功，避免整个请求 500。
    """
    last_err = None
    for attempt in range(retries):
        try:
            os.makedirs(d, exist_ok=True)
            return d
        except OSError as e:
            last_err = e
            # 并发下可能已被其他请求创建成功，视为成功
            if os.path.isdir(d):
                return d
            if attempt < retries - 1:
                time.sleep(delay)
    raise last_err


def _studio_dir(project_dir):
    return _ensure_dir(os.path.join(project_dir, ".agentstudio"))


def _staging_dir(project_dir, conv_id):
    return _ensure_dir(os.path.join(_studio_dir(project_dir), "staging", conv_id))


def _diff_id(tool_call_id):
    """用 tool_call_id 当 diff_id，加时间戳防冲突"""
    return f"diff_{int(time.time()*1000)}_{tool_call_id}"


def compute_unified_diff(original, modified, filename="file"):
    """
    计算 unified diff
    返回 diff 文本字符串
    """
    # 修复：不使用 keepends，配合 lineterm="" 让每行不含换行符，
    # 最后用 "\n".join 正确拼接，避免所有行连在一起或出现多余空行。
    orig_lines = original.splitlines()
    mod_lines = modified.splitlines()
    diff = difflib.unified_diff(
        orig_lines, mod_lines,
        fromfile=f"a/{filename}",
        tofile=f"b/{filename}",
        lineterm=""
    )
    return "\n".join(diff)


def compute_line_stats(diff_text):
    """
    从 diff 文本统计行数变化
    返回 {additions, deletions, total_changed}
    """
    adds = 0
    dels = 0
    for line in diff_text.split("\n"):
        if line.startswith("+") and not line.startswith("+++"):
            adds += 1
        elif line.startswith("-") and not line.startswith("---"):
            dels += 1
    return {
        "additions": adds,
        "deletions": dels,
        "total_changed": adds + dels,
    }


def parse_diff_hunks(diff_text):
    """
    把 unified diff 文本解析为 hunk 列表。

    返回 list[dict]，每个 hunk 包含：
      - header: 原始 @@ 行（含上下文说明）
      - old_start: int, 原文件起始行号（1-based）
      - old_count: int, 原文件行数
      - new_start: int, 新文件起始行号（1-based）
      - new_count: int, 新文件行数
      - lines: list[(type, content)]，type ∈ {'add', 'del', 'ctx'}
    """
    hunks = []
    current_hunk = None
    for line in diff_text.splitlines():
        if line.startswith("@@"):
            # @@ -old_start,old_count +new_start,new_count @@ [context]
            m = __import__("re").match(r"@@ -(\d+),?(\d*) \+(\d+),?(\d*) @@", line)
            if not m:
                continue
            old_start = int(m.group(1))
            old_count = int(m.group(2)) if m.group(2) else 1
            new_start = int(m.group(3))
            new_count = int(m.group(4)) if m.group(4) else 1
            current_hunk = {
                "header": line,
                "old_start": old_start,
                "old_count": old_count,
                "new_start": new_start,
                "new_count": new_count,
                "lines": [],
            }
            hunks.append(current_hunk)
        elif current_hunk is not None:
            if line.startswith("+"):
                current_hunk["lines"].append(("add", line[1:]))
            elif line.startswith("-"):
                current_hunk["lines"].append(("del", line[1:]))
            elif line.startswith(" "):
                current_hunk["lines"].append(("ctx", line[1:]))
            elif line.startswith("\\"):
                # "\ No newline at end of file" 之类的元信息，跳过
                pass
            else:
                # 不以 +/-/空格开头，说明已经出了 hunk 范围
                current_hunk = None
    return hunks


def apply_hunks_to_content(original_content, hunks):
    """
    把指定的 hunks 应用到 original_content 上，返回应用后的内容。

    原理：按行号顺序把 hunks 的改动叠加到原文上。
    hunks 必须按 old_start 升序排列（unified diff 本身就是这样的）。
    """
    orig_lines = original_content.splitlines()
    result_lines = []
    orig_idx = 0  # 下一个要复制的原文件行索引（0-based）

    for hunk in hunks:
        # hunk.old_start 是 1-based，转成 0-based 的起始索引
        hunk_start = hunk["old_start"] - 1
        # 先复制 hunk 之前的原文行
        while orig_idx < hunk_start and orig_idx < len(orig_lines):
            result_lines.append(orig_lines[orig_idx])
            orig_idx += 1
        # 应用 hunk 内部的行
        for line_type, content in hunk["lines"]:
            if line_type == "add":
                result_lines.append(content)
            elif line_type == "del":
                # 删除：跳过原文件对应的一行
                if orig_idx < len(orig_lines):
                    orig_idx += 1
            elif line_type == "ctx":
                # 上下文：原文件和新文件都有这行
                if orig_idx < len(orig_lines):
                    result_lines.append(orig_lines[orig_idx])
                    orig_idx += 1
                else:
                    result_lines.append(content)

    # 复制剩余的原文行
    while orig_idx < len(orig_lines):
        result_lines.append(orig_lines[orig_idx])
        orig_idx += 1

    # 保留末尾换行：如果原文末尾有换行，结果也加
    if original_content.endswith("\n"):
        return "\n".join(result_lines) + "\n"
    else:
        return "\n".join(result_lines)


class StagingManager:
    """暂存区管理器"""

    EXPIRE_HOURS = 24  # 暂存文件过期时间

    def __init__(self, project_dir, conv_id):
        self.project_dir = os.path.abspath(project_dir)
        self.conv_id = conv_id
        self.base_dir = _staging_dir(project_dir, conv_id)

    def _rel_path(self, full_path):
        full = os.path.abspath(full_path)
        rel = os.path.relpath(full, self.project_dir)
        if rel.startswith(".."):
            return None
        return rel.replace("\\", "/")

    def create_diff(self, file_path, new_content, tool_call_id="", label="", kind="edit",
                    original_content=None):
        """
        创建一个暂存 diff。
        file_path: 文件绝对路径
        new_content: 修改后的内容
        original_content: 修改前的内容。调用方在执行工具【之前】把磁盘内容读出来传进来。
            如果不传（None），退回读磁盘——但注意：若调用方在工具执行后才调用本方法，
            磁盘上已是新内容，diff 恒为 0（历史上正是这个 bug 导致所有 diff 显示 +0 -0）。
        返回 diff_id
        """
        rel = self._rel_path(file_path)
        if not rel:
            return None, "文件路径超出项目目录"

        # 原文件内容：优先用调用方在执行前快照的内容
        if original_content is not None:
            original = original_content
        elif os.path.isfile(file_path):
            with open(file_path, "r", encoding="utf-8", errors="replace") as f:
                original = f.read()
        else:
            original = ""  # 新文件

        # 计算 diff
        diff_text = compute_unified_diff(original, new_content, rel)
        stats = compute_line_stats(diff_text)

        did = _diff_id(tool_call_id or str(int(time.time())))
        diff_dir = os.path.join(self.base_dir, did)
        os.makedirs(diff_dir, exist_ok=True)

        # 保存原文件和修改后文件
        with open(os.path.join(diff_dir, "original.bak"), "w", encoding="utf-8") as f:
            f.write(original)
        with open(os.path.join(diff_dir, "modified.bak"), "w", encoding="utf-8") as f:
            f.write(new_content)
        with open(os.path.join(diff_dir, "diff.txt"), "w", encoding="utf-8") as f:
            f.write(diff_text)

        meta = {
            "id": did,
            "timestamp": int(time.time()),
            "status": "pending",
            "kind": kind,  # edit / write
            "file_path": rel,
            "tool_call_id": tool_call_id,
            "label": label or f"{kind}: {rel}",
            "stats": stats,
            "original_size": len(original),
            "modified_size": len(new_content),
            # original 为空即视为新文件（original_content 由调用方在执行前快照）
            "is_new_file": original == "",
        }
        with open(os.path.join(diff_dir, "metadata.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)

        return did, meta

    def get(self, diff_id):
        """获取 diff metadata"""
        meta_path = os.path.join(self.base_dir, diff_id, "metadata.json")
        if not os.path.isfile(meta_path):
            return None
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None

    def get_diff_text(self, diff_id):
        """获取 diff 文本"""
        diff_path = os.path.join(self.base_dir, diff_id, "diff.txt")
        if not os.path.isfile(diff_path):
            return ""
        try:
            with open(diff_path, "r", encoding="utf-8", errors="replace") as f:
                return f.read()
        except Exception:
            return ""

    def get_modified_content(self, diff_id):
        """获取修改后内容"""
        path = os.path.join(self.base_dir, diff_id, "modified.bak")
        if not os.path.isfile(path):
            return ""
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                return f.read()
        except Exception:
            return ""

    def get_original_content(self, diff_id):
        """获取原内容"""
        path = os.path.join(self.base_dir, diff_id, "original.bak")
        if not os.path.isfile(path):
            return ""
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                return f.read()
        except Exception:
            return ""

    def accept(self, diff_id):
        """
        接受 diff：把修改写入实际文件。
        返回 (success, message)
        """
        meta = self.get(diff_id)
        if not meta:
            return False, "diff 不存在"
        if meta["status"] == "accepted":
            return True, "已接受"
        if meta["status"] == "rejected":
            return False, "该 diff 已被拒绝"

        diff_dir = os.path.join(self.base_dir, diff_id)
        target_path = os.path.join(self.project_dir, meta["file_path"])

        modified = self.get_modified_content(diff_id)

        try:
            os.makedirs(os.path.dirname(target_path), exist_ok=True)
            with open(target_path, "w", encoding="utf-8") as f:
                f.write(modified)
        except Exception as e:
            return False, f"写入失败: {e}"

        # 更新状态
        meta["status"] = "accepted"
        meta["accepted_at"] = int(time.time())
        with open(os.path.join(diff_dir, "metadata.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)

        return True, "已应用"

    def reject(self, diff_id, restore_file=True):
        """
        拒绝 diff：把文件回滚到改动前的内容（original.bak）。

        注意：工具执行时已经把改动落到磁盘了，staging 只是事后记录，
        因此"拒绝"必须主动写回原内容，否则用户以为拒绝了、改动却还在。

        restore_file: 是否回滚文件。传 False 则只标记状态（供批量/特殊场景使用）。

        安全策略：只有当磁盘当前内容仍等于本次修改后的内容时才回滚，
        若文件已被后续改动过，则不覆盖（避免误伤），并在 message 中提示。
        返回 (success, message)
        """
        meta = self.get(diff_id)
        if not meta:
            return False, "diff 不存在"

        restored = False
        note = ""
        if restore_file and meta.get("file_path"):
            target_path = os.path.join(self.project_dir, meta["file_path"])
            original = self.get_original_content(diff_id)
            modified = self.get_modified_content(diff_id)
            is_new = bool(meta.get("is_new_file"))
            try:
                cur = ""
                if os.path.isfile(target_path):
                    with open(target_path, "r", encoding="utf-8", errors="replace") as f:
                        cur = f.read()
                if cur == modified or is_new:
                    if is_new and not original:
                        # 本次改动新建的文件：拒绝即删除
                        if os.path.isfile(target_path):
                            os.remove(target_path)
                        restored = True
                    else:
                        d = os.path.dirname(target_path)
                        if d:
                            os.makedirs(d, exist_ok=True)
                        with open(target_path, "w", encoding="utf-8") as f:
                            f.write(original)
                        restored = True
                else:
                    note = "（文件在本次改动之后又被修改过，未自动覆盖；如需恢复请用快照面板回滚）"
            except Exception as e:
                note = f"（回滚失败: {e}，请用快照面板手动恢复）"

        diff_dir = os.path.join(self.base_dir, diff_id)
        meta["status"] = "rejected"
        meta["rejected_at"] = int(time.time())
        meta["file_restored"] = restored
        with open(os.path.join(diff_dir, "metadata.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)

        if restored:
            return True, "已拒绝并回滚文件"
        return True, "已拒绝" + note
        return True, "已拒绝"

    # ==================== Hunk 级操作（逐块接受/拒绝） ====================

    def get_hunks(self, diff_id):
        """
        获取 diff 的所有 hunk 及其状态。
        返回 (hunks, hunk_statuses)
          - hunks: parse_diff_hunks 的结果
          - hunk_statuses: list[str]，每个 hunk 的状态（pending/accepted/rejected）
        """
        meta = self.get(diff_id)
        if not meta:
            return [], []
        diff_text = self.get_diff_text(diff_id)
        hunks = parse_diff_hunks(diff_text)
        # 从 metadata 读取 hunk 状态，没有则全部默认为 pending
        statuses = meta.get("hunk_statuses", [])
        if len(statuses) != len(hunks):
            statuses = ["pending"] * len(hunks)
        return hunks, statuses

    def _save_hunk_statuses(self, diff_id, statuses):
        """保存 hunk 状态到 metadata"""
        diff_dir = os.path.join(self.base_dir, diff_id)
        meta_path = os.path.join(diff_dir, "metadata.json")
        if not os.path.isfile(meta_path):
            return None
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                meta = json.load(f)
        except Exception:
            return None
        meta["hunk_statuses"] = statuses
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        return meta

    def _recompute_file_from_hunks(self, diff_id):
        """
        根据当前 hunk 状态重新计算文件内容：
        原始内容 + 所有未被 reject 的 hunks = 当前文件应有的内容
        写入磁盘，并更新 modified.bak 和 diff.txt
        """
        meta = self.get(diff_id)
        if not meta:
            return False, "diff 不存在"

        original = self.get_original_content(diff_id)
        hunks, statuses = self.get_hunks(diff_id)

        # 收集所有未被拒绝的 hunk
        active_hunks = [h for h, s in zip(hunks, statuses) if s != "rejected"]
        # 应用到原始内容
        new_content = apply_hunks_to_content(original, active_hunks)

        # 写入磁盘
        target_path = os.path.join(self.project_dir, meta["file_path"])
        try:
            os.makedirs(os.path.dirname(target_path), exist_ok=True)
            with open(target_path, "w", encoding="utf-8") as f:
                f.write(new_content)
        except Exception as e:
            return False, f"写入文件失败: {e}"

        # 更新 modified.bak
        diff_dir = os.path.join(self.base_dir, diff_id)
        with open(os.path.join(diff_dir, "modified.bak"), "w", encoding="utf-8") as f:
            f.write(new_content)

        # 重新计算 diff（只包含 pending 的 hunks，用于显示）
        new_diff = compute_unified_diff(original, new_content, meta["file_path"])
        with open(os.path.join(diff_dir, "diff.txt"), "w", encoding="utf-8") as f:
            f.write(new_diff)

        # 更新 stats
        stats = compute_line_stats(new_diff)
        meta["stats"] = stats

        return True, new_content

    def accept_hunk(self, diff_id, hunk_index):
        """
        接受单个 hunk：只标记状态，文件内容不变（hunk 本来就已经应用了）。
        如果所有 hunk 都已处理，把整个 diff 标记为 accepted。
        返回 (success, message, updated_meta)
        """
        hunks, statuses = self.get_hunks(diff_id)
        if not hunks:
            return False, "diff 不存在或没有 hunk", None
        if hunk_index < 0 or hunk_index >= len(hunks):
            return False, f"hunk 索引越界（共 {len(hunks)} 个 hunk）", None

        if statuses[hunk_index] == "accepted":
            meta = self.get(diff_id)
            return True, "该 hunk 已接受", meta

        statuses[hunk_index] = "accepted"
        meta = self._save_hunk_statuses(diff_id, statuses)
        if not meta:
            return False, "保存状态失败", None

        # 检查是否所有 hunk 都已处理
        all_resolved = all(s != "pending" for s in statuses)
        if all_resolved:
            # 如果全部 accepted，整个 diff 标记为 accepted
            all_accepted = all(s == "accepted" for s in statuses)
            if all_accepted:
                meta["status"] = "accepted"
                meta["accepted_at"] = int(time.time())
                diff_dir = os.path.join(self.base_dir, diff_id)
                with open(os.path.join(diff_dir, "metadata.json"), "w", encoding="utf-8") as f:
                    json.dump(meta, f, ensure_ascii=False, indent=2)

        return True, "已接受此 hunk", meta

    def reject_hunk(self, diff_id, hunk_index):
        """
        拒绝单个 hunk：从文件中移除该 hunk 的改动，更新 diff。
        如果所有 hunk 都已被拒绝，整个 diff 标记为 rejected。
        返回 (success, message, updated_meta)
        """
        hunks, statuses = self.get_hunks(diff_id)
        if not hunks:
            return False, "diff 不存在或没有 hunk", None
        if hunk_index < 0 or hunk_index >= len(hunks):
            return False, f"hunk 索引越界（共 {len(hunks)} 个 hunk）", None

        if statuses[hunk_index] == "rejected":
            meta = self.get(diff_id)
            return True, "该 hunk 已拒绝", meta

        statuses[hunk_index] = "rejected"

        # 重新计算文件内容（去掉被拒绝的 hunk）
        ok, result = self._recompute_file_from_hunks(diff_id)
        if not ok:
            # 回滚状态
            statuses[hunk_index] = "pending"
            return False, result, None

        # 保存 hunk 状态
        meta = self._save_hunk_statuses(diff_id, statuses)
        if not meta:
            return False, "保存状态失败", None

        # 检查是否所有 hunk 都被拒绝
        all_rejected = all(s == "rejected" for s in statuses)
        if all_rejected:
            meta["status"] = "rejected"
            meta["rejected_at"] = int(time.time())
            meta["file_restored"] = True
            diff_dir = os.path.join(self.base_dir, diff_id)
            with open(os.path.join(diff_dir, "metadata.json"), "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=2)

        return True, "已拒绝此 hunk 并回滚对应改动", meta

    def list_pending(self):
        """列出所有 pending 状态的 diff"""
        if not os.path.isdir(self.base_dir):
            return []
        pending = []
        for name in os.listdir(self.base_dir):
            meta_path = os.path.join(self.base_dir, name, "metadata.json")
            if os.path.isfile(meta_path):
                try:
                    with open(meta_path, "r", encoding="utf-8") as f:
                        m = json.load(f)
                    if m["status"] == "pending":
                        pending.append(m)
                except Exception:
                    continue
        pending.sort(key=lambda x: x["timestamp"], reverse=True)
        return pending

    def list_all(self):
        """列出所有 diff"""
        if not os.path.isdir(self.base_dir):
            return []
        all_diffs = []
        for name in os.listdir(self.base_dir):
            meta_path = os.path.join(self.base_dir, name, "metadata.json")
            if os.path.isfile(meta_path):
                try:
                    with open(meta_path, "r", encoding="utf-8") as f:
                        all_diffs.append(json.load(f))
                except Exception:
                    continue
        all_diffs.sort(key=lambda x: x["timestamp"], reverse=True)
        return all_diffs

    def batch_accept_all(self):
        """接受所有 pending 的 diff"""
        pending = self.list_pending()
        results = []
        for d in pending:
            ok, msg = self.accept(d["id"])
            results.append({"id": d["id"], "file": d["file_path"], "ok": ok, "message": msg})
        return results

    def batch_reject_all(self):
        """拒绝所有 pending 的 diff（按时间倒序回滚，避免同一文件多次改动回滚错乱）"""
        pending = self.list_pending()
        ordered = sorted(pending, key=lambda d: d.get("timestamp", 0), reverse=True)
        for d in ordered:
            self.reject(d["id"])
        return len(ordered)

    def group_pending(self):
        """将 pending 的 diff 按模块（目录/功能域）分组。

        Groups are determined by the top-level directory or first path component.
        Returns list of groups, each with group name, file count, and diff IDs.
        """
        pending = self.list_pending()
        if not pending:
            return []

        groups = {}
        for d in pending:
            path = d.get("file_path", "")
            # Determine group from first directory component, or "root" if none
            parts = path.replace("\\", "/").split("/")
            if len(parts) <= 1:
                group_key = "(根目录)"
            elif parts[0] in ("src", "lib", "app", "packages", "modules") and len(parts) >= 2:
                # For common source dirs, use the second level as group
                group_key = f"{parts[0]}/{parts[1]}"
            else:
                group_key = parts[0]

            if group_key not in groups:
                groups[group_key] = {
                    "group": group_key,
                    "diff_ids": [],
                    "files": [],
                    "additions": 0,
                    "deletions": 0,
                }
            groups[group_key]["diff_ids"].append(d["id"])
            groups[group_key]["files"].append(path)
            stats = d.get("stats", {})
            groups[group_key]["additions"] += stats.get("additions", 0)
            groups[group_key]["deletions"] += stats.get("deletions", 0)

        # Sort groups by number of files (most changes first)
        result = sorted(groups.values(), key=lambda g: len(g["files"]), reverse=True)
        return result

    def batch_accept_group(self, group_name):
        """接受指定分组内所有 pending 的 diff"""
        groups = self.group_pending()
        target = None
        for g in groups:
            if g["group"] == group_name:
                target = g
                break
        if not target:
            return [], f"分组不存在: {group_name}"
        results = []
        for did in target["diff_ids"]:
            ok, msg = self.accept(did)
            results.append({"id": did, "ok": ok, "message": msg})
        return results, f"已处理 {len(results)} 个变更"

    def batch_reject_group(self, group_name):
        """拒绝指定分组内所有 pending 的 diff"""
        groups = self.group_pending()
        target = None
        for g in groups:
            if g["group"] == group_name:
                target = g
                break
        if not target:
            return [], f"分组不存在: {group_name}"
        count = 0
        # 同样按时间倒序回滚
        ordered = sorted(
            [(self.get(did) or {"id": did, "timestamp": 0}) for did in target["diff_ids"]],
            key=lambda d: d.get("timestamp", 0),
            reverse=True,
        )
        for d in ordered:
            self.reject(d["id"])
            count += 1
        return count, f"已拒绝 {count} 个变更"

    def cleanup_expired(self):
        """清理过期的暂存文件"""
        if not os.path.isdir(self.base_dir):
            return
        now = time.time()
        cutoff = now - self.EXPIRE_HOURS * 3600
        for name in os.listdir(self.base_dir):
            diff_dir = os.path.join(self.base_dir, name)
            meta_path = os.path.join(diff_dir, "metadata.json")
            if os.path.isfile(meta_path):
                try:
                    with open(meta_path, "r", encoding="utf-8") as f:
                        m = json.load(f)
                    if m["timestamp"] < cutoff:
                        shutil.rmtree(diff_dir, ignore_errors=True)
                except Exception:
                    continue
            elif os.path.isdir(diff_dir):
                # 没有 metadata 的目录直接删
                try:
                    if time.time() - os.path.getmtime(diff_dir) > self.EXPIRE_HOURS * 3600:
                        shutil.rmtree(diff_dir, ignore_errors=True)
                except Exception:
                    pass
