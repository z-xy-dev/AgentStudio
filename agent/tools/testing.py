"""AgentStudio agent tools - testing."""
import os
import re
import json
import subprocess
import glob as globlib
import time
import tempfile
import threading
import queue
import uuid
import sys
import difflib
from collections import OrderedDict

from .. import providers
from ..ignore import load_ignore
from .helpers import (
    _tool_log,
    _smart_decode,
    _strip_ansi,
    _extract_preview_url,
)
def _detect_test_command(project_dir):
    """Auto-detect the test command based on project files.

    Checks for common test framework config files and returns
    the most likely test command.
    """
    # Python
    if os.path.isfile(os.path.join(project_dir, "pytest.ini")):
        return "pytest -v"
    if os.path.isfile(os.path.join(project_dir, "setup.py")) or os.path.isfile(os.path.join(project_dir, "pyproject.toml")):
        return "pytest -v"
    if os.path.isdir(os.path.join(project_dir, "tests")):
        # Check if there are test_*.py files
        for fn in os.listdir(os.path.join(project_dir, "tests")):
            if fn.startswith("test_") and fn.endswith(".py"):
                return "pytest -v"
    # JavaScript / TypeScript
    pkg_path = os.path.join(project_dir, "package.json")
    if os.path.isfile(pkg_path):
        try:
            import json as _json
            with open(pkg_path, "r", encoding="utf-8") as f:
                pkg = _json.load(f)
            scripts = pkg.get("scripts", {})
            if "test" in scripts:
                return "npm test"
            if "test:unit" in scripts:
                return "npm run test:unit"
            # Check for jest/vitest in devDependencies
            deps = {**pkg.get("devDependencies", {}), **pkg.get("dependencies", {})}
            if "jest" in deps:
                return "npx jest"
            if "vitest" in deps:
                return "npx vitest run"
        except Exception:
            pass
    # Go
    if os.path.isfile(os.path.join(project_dir, "go.mod")):
        return "go test ./... -v"
    # Rust
    if os.path.isfile(os.path.join(project_dir, "Cargo.toml")):
        return "cargo test"
    # Java
    if os.path.isfile(os.path.join(project_dir, "pom.xml")):
        return "mvn test"
    if os.path.isfile(os.path.join(project_dir, "build.gradle")) or os.path.isfile(os.path.join(project_dir, "build.gradle.kts")):
        return "gradle test"
    return None

def _load_project_test_config(project_dir):
    """Load test configuration from ..agentstudio/test_config.json."""
    config_path = os.path.join(project_dir, ".agentstudio", "test_config.json")
    if os.path.isfile(config_path):
        try:
            import json as _json
            with open(config_path, "r", encoding="utf-8") as f:
                return _json.load(f)
        except Exception:
            pass
    return {}

def _save_project_test_config(project_dir, cfg):
    """Save test configuration to .agentstudio/test_config.json."""
    config_dir = os.path.join(project_dir, ".agentstudio")
    os.makedirs(config_dir, exist_ok=True)
    config_path = os.path.join(config_dir, "test_config.json")
    try:
        import json as _json
        with open(config_path, "w", encoding="utf-8") as f:
            _json.dump(cfg, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False

def _run_tests(project_dir, test_cmd="", timeout=120, pattern="", config=None, emit=None):
    """RunTests tool: run the project test suite and report results.

    Priority for test command: explicit test_cmd > project config > auto-detect.
    """
    # Resolve test command
    cmd = test_cmd.strip()
    cmd_source = "explicit"

    if not cmd:
        # Try project config
        proj_cfg = _load_project_test_config(project_dir)
        cmd = (proj_cfg.get("test_command") or "").strip()
        cmd_source = "project_config"

    if not cmd:
        # Auto-detect
        detected = _detect_test_command(project_dir)
        if detected:
            cmd = detected
            cmd_source = "auto_detect"
            # Save to project config for next time
            _save_project_test_config(project_dir, {"test_command": cmd, "auto_detected": True})

    if not cmd:
        return ("[RunTests] ⚠️ 未找到测试命令。请在项目配置中设置 test_command，"
                "或在调用时通过 test_cmd 参数指定。\n"
                "常见测试命令：\n"
                "  - Python: pytest -v\n"
                "  - JS/TS: npm test / npx jest / npx vitest run\n"
                "  - Go: go test ./... -v\n"
                "  - Rust: cargo test")

    # Append pattern filter if provided
    full_cmd = cmd
    if pattern.strip():
        # Simple heuristic: append pattern to common test runners
        if "pytest" in cmd:
            full_cmd = f"{cmd} -k {pattern}"
        elif "jest" in cmd or "vitest" in cmd:
            full_cmd = f"{cmd} --testNamePattern \"{pattern}\""
        else:
            full_cmd = f"{cmd} {pattern}"

    if emit:
        source_labels = {
            "explicit": "指定命令",
            "project_config": "项目配置",
            "auto_detect": "自动检测",
        }
        emit({"type": "notice", "text": f"🧪 运行测试（{source_labels.get(cmd_source, cmd_source)}）：{full_cmd}"})

    # Run the test command
    import subprocess
    try:
        proc = subprocess.Popen(
            full_cmd,
            shell=True,
            cwd=project_dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=1,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )

        import time
        all_output = b""
        start = time.time()
        while True:
            if time.time() - start > timeout:
                proc.terminate()
                try: proc.kill()
                except Exception: pass
                captured = _smart_decode(all_output).strip()
                return (f"[RunTests] ⏰ 测试超时（>{timeout}s）被终止\n\n"
                        f"--- 超时前输出 ---\n{captured[:4000]}\n--- 输出结束 ---")
            raw = proc.stdout.readline()
            if raw:
                all_output += raw
                line = _smart_decode(raw).rstrip("\n\r")
                if line.strip() and emit:
                    emit({"type": "bash_output", "tool_id": "runtests", "line": line})
                if len(all_output) > 20000:
                    break
            elif proc.poll() is not None:
                # Drain remaining
                try:
                    rest = proc.stdout.read()
                    if rest:
                        all_output += rest
                        if emit:
                            for l in _smart_decode(rest).split("\n"):
                                if l.strip():
                                    emit({"type": "bash_output", "tool_id": "runtests", "line": l.rstrip()})
                except Exception:
                    pass
                break
            else:
                time.sleep(0.05)

        output = _smart_decode(all_output)
        exit_code = proc.returncode
        passed = exit_code == 0

        # Parse result summary
        summary = ""
        output_lower = output.lower()
        # pytest format
        import re as _re_mod
        pytest_match = _re_mod.search(r'(\d+)\s+passed', output_lower)
        failed_match = _re_mod.search(r'(\d+)\s+failed', output_lower)
        error_match = _re_mod.search(r'(\d+)\s+error', output_lower)

        if passed:
            status_emoji = "✅"
            status_text = "通过"
        else:
            status_emoji = "❌"
            status_text = "失败"

        stats_parts = []
        if pytest_match:
            stats_parts.append(f"{pytest_match.group(1)} passed")
        if failed_match:
            stats_parts.append(f"{failed_match.group(1)} failed")
        if error_match:
            stats_parts.append(f"{error_match.group(1)} errors")
        stats = ", ".join(stats_parts) if stats_parts else f"exit code {exit_code}"

        if passed:
            result = f"[RunTests] {status_emoji} 测试全部{status_text}！（{stats}）"
        else:
            # Find failed test names and error messages
            failed_tests = []
            for line in output.split("\n"):
                stripped = line.strip()
                # pytest FAILED lines
                if stripped.startswith("FAILED") or "FAIL " in stripped[:20]:
                    failed_tests.append(stripped[:200])
                # jest fail pattern
                if "✕" in stripped or "✗" in stripped:
                    failed_tests.append(stripped[:200])

            if len(output) > 6000:
                output_display = output[:4000] + "\n\n... (输出过长，仅显示前 4000 字符)\n... 失败摘要如下：\n"
                if failed_tests:
                    output_display += "\n".join(failed_tests[:10])
            else:
                output_display = output

            result = (f"[RunTests] {status_emoji} 测试{status_text}（{stats}）\n\n"
                      f"--- 测试输出 ---\n{output_display}\n--- 输出结束 ---\n\n"
                      f"请分析上述失败原因，修复代码后重新运行测试。")

        return result

    except Exception as e:
        return f"[RunTests] 错误: {type(e).__name__}: {e}"
