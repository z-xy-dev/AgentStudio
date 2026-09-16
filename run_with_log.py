"""Launch server and log both stdout/stderr to log/ folder with date-based filename."""
import subprocess
import sys
import os
import datetime

if __name__ == "__main__":
    os.environ["PYTHONPATH"] = "."
    os.environ["PYTHONUNBUFFERED"] = "1"
    os.environ["PYTHONIOENCODING"] = "utf-8"  # 强制 Python 使用 UTF-8 输出，避免 Windows 乱码

    base_dir = os.path.dirname(os.path.abspath(__file__))
    log_dir = os.path.join(base_dir, "log")
    os.makedirs(log_dir, exist_ok=True)

    date_str = datetime.datetime.now().strftime("%Y%m%d")
    log_file = os.path.join(log_dir, f"server_{date_str}.log")

    print(f"日志文件: {log_file}", flush=True)

    with open(log_file, "a", encoding="utf-8", buffering=1) as f:
        f.write(f"\n===== 服务启动 {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')} =====\n")
        f.flush()
        proc = subprocess.Popen(
            [sys.executable, "server.py"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=1,
            universal_newlines=True,
            encoding="utf-8",
            errors="replace",
            cwd=base_dir,
        )
        for line in proc.stdout:
            f.write(line)
            f.flush()
            sys.stdout.write(line)
            sys.stdout.flush()
        proc.wait()
