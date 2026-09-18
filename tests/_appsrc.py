# -*- coding: utf-8 -*-
"""返回拆分后前端源码的拼接体（与浏览器按依赖顺序加载的 11 个模块等价）。

前端在 2026-09-18 拆成 static/js/app.{core,usage,editor,diff,filetree,render,
events,plan,conv,ui,bootstrap}.js；回归测试里"抽真实函数源码"的逻辑应读这个拼接体，
而不是已不存在的单一 app.js。
"""
import os

MODULES = [
    'app.core.js', 'app.usage.js', 'app.editor.js', 'app.diff.js', 'app.filetree.js',
    'app.render.js', 'app.events.js', 'app.plan.js', 'app.conv.js', 'app.ui.js',
    'app.bootstrap.js',
]


def get_app_source():
    base = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'static', 'js')
    parts = []
    for m in MODULES:
        with open(os.path.join(base, m), encoding='utf-8') as f:
            parts.append(f.read())
    return '\n;\n'.join(parts)
