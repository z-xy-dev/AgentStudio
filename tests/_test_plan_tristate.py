# -*- coding: utf-8 -*-
"""Plan 工具的三态审批语义测试。

背景（2026-09-16 用户实际踩到）：
用户从手机（企业微信）发需求，agent 出计划 → 手机通道无审批弹窗 → 桥接层
只能返回 False → tools.py 写出 "计划被用户拒绝，请根据用户反馈调整方案后
重新提交" → agent 信以为真，以为内容不合意，重做了一版更深的计划再提交，
又被秒拒，白烧两轮 token 才转而提问。

修法：plan_callback 支持三态 —— True=批准 / False=用户主动拒绝 /
None=通道无审批能力。三者的文案与行动指令必须完全不同。

本文件只测 tools._plan 这一层的文案产出，不碰真实文件系统。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent import tools  # noqa: E402


def _plan(plan_callback):
    return tools._plan(
        summary="给项目加一个 Redis 学习板块",
        steps=[
            {"id": 1, "title": "新建 RedisLearn.tsx", "risk": "low",
             "estimated_minutes": 10, "files": ["src/pages/RedisLearn.tsx"]},
            {"id": 2, "title": "接入侧边栏路由", "risk": "medium",
             "estimated_minutes": 5, "files": ["src/App.tsx"]},
        ],
        emit=None,
        abort_check=None,
        plan_callback=plan_callback,
    )


def test_approved_text():
    """True → 批准文案，且带上步骤清单。"""
    out = _plan(lambda p: True)
    assert out.startswith("[Plan] ✅"), out[:60]
    assert "已批准" in out, out[:80]
    assert "RedisLearn.tsx" in out, "批准文案应列出步骤"
    assert "请根据用户反馈" not in out
    assert "不支持计划审批" not in out
    print("PASS approved_text")


def test_rejected_text_asks_to_revise():
    """False → 明确是"用户拒绝"，指令是"调整后重新提交"。这是原有的正确语义。"""
    out = _plan(lambda p: False)
    assert "❌" in out, out[:60]
    assert "用户" in out and "拒绝" in out, out[:80]
    assert "重新提交" in out, "用户拒绝时应该让 agent 改了再来"
    assert "不支持计划审批" not in out, "不该把用户拒绝说成通道限制"
    print("PASS rejected_text_asks_to_revise")


def test_none_text_says_channel_limited():
    """None → 必须说清是"未能获得审批"，而不是"用户拒绝"。

    2026-09-18 措辞修正：None 的成因不止"通道没有审批弹窗"一种，
    还包括"计划已下发但用户超时没表态"。原文案只讲前者，会在用户
    离开一会儿回来时给出错误归因。现在统一说"未能获得审批"并并列两种成因。
    """
    out = _plan(lambda p: None)
    assert "未能获得审批" in out, out[:160]
    assert "用户拒绝" not in out.replace("这不是用户拒绝了你的方案", ""), \
        "除了澄清句，不应再出现'用户拒绝'的表述：" + out[:200]
    # 必须明确禁止 agent 再空转一轮去重做计划
    assert ("不要" in out and ("重新提交" in out or "重复提交" in out)), \
        "必须明确禁止再空转一轮：" + out[:200]
    print("PASS none_text_says_channel_limited")


def test_none_text_is_not_confused_with_rejection():
    """三态文案必须两两不同 —— 防的是"又退化成两态"。"""
    a = _plan(lambda p: True)
    b = _plan(lambda p: False)
    c = _plan(lambda p: None)
    assert len({a, b, c}) == 3, "三态必须产出三种不同文案"
    assert c != b, "None（通道限制）绝不能和 False（用户拒绝）同文案"
    print("PASS none_text_is_not_confused_with_rejection")


def test_none_does_not_emit_plan_submitted():
    """走 plan_callback 的分支不应再 emit plan_submitted（避免前端重复弹卡片）。"""
    seen = []
    tools._plan(
        summary="s",
        steps=[{"id": 1, "title": "t", "risk": "low",
                "estimated_minutes": 1, "files": []}],
        emit=seen.append,
        abort_check=None,
        plan_callback=lambda p: None,
    )
    assert not [e for e in seen if e.get("type") == "plan_submitted"], seen
    print("PASS none_does_not_emit_plan_submitted")


if __name__ == "__main__":
    test_approved_text()
    test_rejected_text_asks_to_revise()
    test_none_text_says_channel_limited()
    test_none_text_is_not_confused_with_rejection()
    test_none_does_not_emit_plan_submitted()
    print("ALL PASS")
