"""科研模式偶发空图:第三次尝试要真的发生(P2-9)。"""
import asyncio

import research_diagrams as rd


def test_research_mode_retries_until_third_attempt(monkeypatch):
    """前两次给不可解析内容,第三次给合法 JSON:应当拿回图解,而不是少一张图。"""
    calls = []
    good = '{"type":"flow","nodes":[{"id":"a","label":"方法"}],"edges":[]}'

    async def fake_stream(system, context, **kwargs):
        calls.append(kwargs.get("role"))
        if len(calls) < 3:
            yield "这不是 JSON"
            return
        yield good

    monkeypatch.setattr(rd.llm, "is_configured", lambda role=None: True)
    monkeypatch.setattr(rd.llm, "stream_chat", fake_stream)
    result = asyncio.run(rd.plan_diagram(
        "画出实验流程", "先取样,再测量", [], "flow", mode="research"))
    assert result is not None
    assert result["type"] == "flow"
    assert len(calls) == 3, f"应按“重试一次 + 科研再给一次”共三次,实际 {len(calls)}"


def test_learn_mode_does_not_get_the_extra_research_retry(monkeypatch):
    """非科研模式不该白白多花一次调用(成本控制)。"""
    calls = []

    async def fake_stream(system, context, **kwargs):
        calls.append(kwargs.get("role"))
        yield "不是 JSON"

    monkeypatch.setattr(rd.llm, "is_configured", lambda role=None: True)
    monkeypatch.setattr(rd.llm, "stream_chat", fake_stream)
    result = asyncio.run(rd.plan_diagram(
        "画出实验流程", "先取样,再测量", [], "flow", mode="learn"))
    assert result is None
    assert len(calls) == 2, f"learn 模式只应重试一次(共两次),实际 {len(calls)}"
