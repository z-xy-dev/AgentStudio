# -*- coding: utf-8 -*-
"""查父子进程管道的实际编码（带/不带 PYTHONIOENCODING）。"""
import os
import subprocess
import sys
import locale

os.environ["PYTHONIOENCODING"] = "utf-8"

code = 'import sys; print("child stdout encoding:", sys.stdout.encoding)'
p = subprocess.Popen([sys.executable, "-c", code],
                     stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                     text=True, bufsize=1)
line = p.stdout.readline()
print("parent 读到的原始行:", repr(line))
print("parent Popen stdout 编码:", p.stdout.encoding)
p.wait()
print("parent locale.getpreferredencoding:", locale.getpreferredencoding(False))
