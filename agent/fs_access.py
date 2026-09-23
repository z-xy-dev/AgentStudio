"""
文件系统访问白名单管理
=======================

控制 AI 可以访问的目录范围，支持白名单模式。

配置存储：.agentstudio/fs_whitelist.json
{
    "enabled": true,
    "mode": "whitelist",          // "whitelist" | "project_only" | "unrestricted"
    "directories": [              // 允许访问的目录（绝对路径）
        "C:\\Users\\<你的用户名>\\Desktop",
        "C:\\Users\\<你的用户名>\\Documents"
    ]
}

访问规则：
- project_dir 始终允许访问（隐含白名单）
- whitelist 模式：允许 project_dir + directories 列表中的目录
- project_only 模式：仅允许 project_dir（最严格，默认）
- unrestricted 模式：允许任意路径（风险最高）
"""

import os
import json


WHITELIST_FILE = os.path.join(".agentstudio", "fs_whitelist.json")

# ── 永远不许读写的路径（沙箱规则，2026-09-22）──
#   白名单（project_only / whitelist）解决的是"能进哪些目录"，这条解决的是
#   "哪些文件即使在项目目录里也不该进模型上下文"。对照 Claude Code 的
#   credential masking：核心是让 .env / 私钥这类文件的内容根本不进入对话，
#   而不是"读到了再提醒模型别说出去"——后者靠自觉，不靠代码。
#   命中后直接拒绝读取，并把"为什么拒绝"告诉模型（否则它会反复换路径重试）。
#   可用环境变量 AGENTSTUDIO_FS_ALLOW_SENSITIVE=1 显式关掉（默认开启）。
DENY_NAMES = {
    ".env", ".env.local", ".env.production", ".env.development",
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519",
    "credentials", "credentials.json", ".netrc", ".npmrc", ".pypirc",
    "secrets.json", "secrets.yaml", "secrets.yml",
    ".htpasswd", "shadow",
}
DENY_SUFFIXES = (".pem", ".key", ".pfx", ".p12", ".jks", ".keystore", ".ppk")
DENY_DIRS = {".ssh", ".aws", ".gnupg", ".docker", ".kube"}


def check_sensitive_path(path):
    """检查路径是否属于"永不进上下文"的敏感文件。

    返回 (blocked: bool, reason: str)。**只读判断，不做任何 IO**。
    """
    if os.environ.get("AGENTSTUDIO_FS_ALLOW_SENSITIVE") == "1":
        return False, ""
    try:
        p = os.path.normpath(str(path or ""))
        if not p:
            return False, ""
        name = os.path.basename(p).lower()
        parts = [x.lower() for x in p.replace("\\", "/").split("/") if x]
        if name in DENY_NAMES:
            return True, f"「{name}」是密钥/凭据类文件，内容不允许进入 AI 上下文"
        if name.endswith(DENY_SUFFIXES):
            return True, f"「{name}」是私钥/证书类文件，内容不允许进入 AI 上下文"
        for d in DENY_DIRS:
            if d in parts[:-1] or d == name:
                return True, f"路径位于敏感目录「{d}」内，内容不允许进入 AI 上下文"
        return False, ""
    except Exception:
        # 判断本身出错时**放行**：宁可漏拦，也不能因为一个异常让所有读取失效
        return False, ""


def _config_path(project_dir):
    return os.path.join(project_dir, WHITELIST_FILE)


def load_whitelist_config(project_dir):
    """加载白名单配置，不存在则返回默认配置（project_only 模式）。"""
    cfg_path = _config_path(project_dir)
    default = {
        "enabled": True,
        "mode": "project_only",
        "directories": [],
    }
    if not os.path.isfile(cfg_path):
        return default
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        # Merge with defaults for backward compat
        for k, v in default.items():
            if k not in data:
                data[k] = v
        return data
    except Exception:
        return default


def save_whitelist_config(project_dir, config):
    """保存白名单配置。"""
    config_dir = os.path.join(project_dir, ".agentstudio")
    os.makedirs(config_dir, exist_ok=True)
    cfg_path = _config_path(project_dir)
    try:
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False


def get_allowed_dirs(project_dir):
    """获取所有允许访问的目录绝对路径列表。"""
    cfg = load_whitelist_config(project_dir)
    allowed = []

    # project_dir 始终允许
    try:
        allowed.append(os.path.abspath(project_dir))
    except Exception:
        pass

    # 白名单目录
    if cfg.get("mode") == "whitelist" and cfg.get("enabled"):
        for d in cfg.get("directories", []):
            try:
                abs_d = os.path.abspath(d)
                if os.path.isdir(abs_d) or os.path.isfile(abs_d):
                    allowed.append(abs_d)
                else:
                    # 路径不存在也加入，可能是用户预设的
                    allowed.append(abs_d)
            except Exception:
                pass

    return allowed


def is_path_allowed(path, project_dir):
    """检查路径是否在允许访问的范围内。

    Args:
        path: 要检查的路径（绝对路径）
        project_dir: 项目目录

    Returns:
        (allowed: bool, reason: str)
    """
    try:
        abs_path = os.path.abspath(path)
    except Exception as e:
        return False, f"路径无效: {e}"

    cfg = load_whitelist_config(project_dir)

    # 无限制模式
    if cfg.get("mode") == "unrestricted":
        return True, "unrestricted mode"

    # project_dir 始终允许
    try:
        abs_project = os.path.abspath(project_dir)
        if _is_inside(abs_path, abs_project):
            return True, "project directory"
    except Exception:
        pass

    # 白名单模式
    if cfg.get("mode") == "whitelist" and cfg.get("enabled"):
        for d in cfg.get("directories", []):
            try:
                abs_d = os.path.abspath(d)
                if _is_inside(abs_path, abs_d):
                    return True, f"whitelist: {d}"
            except Exception:
                continue
        return False, "路径不在白名单目录内"

    # project_only 模式（默认）
    return False, "路径不在项目目录内（当前为 project_only 模式）"


def _is_inside(path, parent):
    """判断 path 是否在 parent 目录内（或等于 parent）。"""
    # 规范化路径
    path = os.path.normpath(path)
    parent = os.path.normpath(parent)

    # Windows 下不区分大小写
    try:
        if os.name == "nt":
            path = path.lower()
            parent = parent.lower()
    except Exception:
        pass

    if path == parent:
        return True

    # 确保 parent 以分隔符结尾，避免前缀误匹配
    # 例如 parent="C:\\test" 不应匹配 "C:\\test2"
    if not parent.endswith(os.sep):
        parent_with_sep = parent + os.sep
    else:
        parent_with_sep = parent

    return path.startswith(parent_with_sep)


def resolve_path(path, project_dir, require_allowed=True):
    """解析路径并检查权限。

    规则：
    - 如果 path 是绝对路径，直接使用
    - 如果 path 是相对路径，拼接到 project_dir 下
    - 然后检查是否在允许范围内

    Args:
        path: 输入路径（绝对或相对）
        project_dir: 项目目录
        require_allowed: 是否要求路径在白名单内（默认 True）

    Returns:
        (resolved_path: str, error: str or None)
    """
    if not path:
        return None, "路径不能为空"

    try:
        if os.path.isabs(path):
            # 绝对路径直接使用
            resolved = os.path.normpath(path)
        else:
            # 相对路径拼接到 project_dir
            resolved = os.path.normpath(os.path.join(project_dir, path))
    except Exception as e:
        return None, f"路径解析失败: {e}"

    if require_allowed:
        allowed, reason = is_path_allowed(resolved, project_dir)
        if not allowed:
            return None, f"访问被拒绝：{reason}。如需访问此路径，请在白名单配置中添加对应目录。"

    # ── 敏感文件硬闸（在目录白名单【之后】判，两关都过才放行）──
    #   放在这里是因为所有文件工具（Read/Write/Edit/MultiEdit/DeleteFile/
    #   Glob/Grep）都汇聚到这一个函数。逐个工具去加拦截迟早会漏掉新增的那个，
    #   而漏掉一次密钥就已经进了模型上下文 —— 能力边界必须收在收口处。
    blocked, why = check_sensitive_path(resolved)
    if blocked:
        return None, (f"访问被拒绝：{why}。\n"
                      f"这是硬性规则，换路径/换工具都读不到，请不要反复重试；"
                      f"如果你确实需要里面的配置项，请让用户自己填到项目配置里。")

    return resolved, None


def add_directory(project_dir, dir_path):
    """添加目录到白名单。"""
    cfg = load_whitelist_config(project_dir)
    abs_path = os.path.abspath(dir_path)

    if "directories" not in cfg:
        cfg["directories"] = []

    # 去重
    norm_path = os.path.normpath(abs_path)
    for d in cfg["directories"]:
        if os.path.normpath(d) == norm_path:
            return True, "目录已在白名单中"

    cfg["directories"].append(abs_path)
    cfg["mode"] = "whitelist"  # 自动切换到 whitelist 模式
    cfg["enabled"] = True

    save_whitelist_config(project_dir, cfg)
    return True, "已添加"


def remove_directory(project_dir, dir_path):
    """从白名单移除目录。"""
    cfg = load_whitelist_config(project_dir)
    abs_path = os.path.abspath(dir_path)
    norm_path = os.path.normpath(abs_path)

    if "directories" not in cfg:
        return True, "目录不在白名单中"

    original = cfg["directories"]
    cfg["directories"] = [d for d in original if os.path.normpath(d) != norm_path]

    if len(cfg["directories"]) == 0 and cfg.get("mode") == "whitelist":
        cfg["mode"] = "project_only"  # 没有白名单目录时退回 project_only

    save_whitelist_config(project_dir, cfg)
    return True, "已移除"


def set_mode(project_dir, mode):
    """设置访问模式：project_only | whitelist | unrestricted"""
    if mode not in ("project_only", "whitelist", "unrestricted"):
        return False, f"无效模式: {mode}"

    cfg = load_whitelist_config(project_dir)
    cfg["mode"] = mode
    cfg["enabled"] = True

    save_whitelist_config(project_dir, cfg)
    return True, f"已切换到 {mode} 模式"
