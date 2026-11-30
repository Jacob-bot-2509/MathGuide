"""rag.llm:只在「一字未出」时切换 backup,避免半截答案 + 完整答案拼接。"""
from __future__ import annotations

import asyncio

import pytest

from rag import llm


def _resolve(role):
    return {
        "main": ("base-1", "key-1", "primary"),
        "backup": ("base-2", "key-2", "backup"),
    }.get(role)


async def _collect(async_gen) -> list[str]:
    return [delta async for delta in async_gen]


def _fake_stream(primary_behavior):
    async def fake(base, key, model, system, user, history=None, max_tokens=None,
                   first_token_secs=20.0, thinking=True):
        if model == "primary":
            async for delta in primary_behavior():
                yield delta
        else:
            yield "B"
    return fake


async def _raises_after_one():
    yield "A"
    raise RuntimeError("connection dropped")


async def _raises_immediately():
    raise RuntimeError("connection refused")
    yield  # pragma: no cover


def test_partial_primary_does_not_replay_backup(monkeypatch):
    monkeypatch.setattr(llm, "resolve", _resolve)
    monkeypatch.setattr(llm, "_stream_once", _fake_stream(_raises_after_one))

    out: list[str] = []

    async def run():
        async for delta in llm.stream_chat("system", "user", role="main", fallback=True):
            out.append(delta)

    with pytest.raises(RuntimeError):
        asyncio.run(run())
    assert out == ["A"]  # 不能再出现 backup 的 "B"


def test_zero_output_primary_falls_back_to_backup(monkeypatch):
    monkeypatch.setattr(llm, "resolve", _resolve)
    monkeypatch.setattr(llm, "_stream_once", _fake_stream(_raises_immediately))

    out = asyncio.run(_collect(
        llm.stream_chat("system", "user", role="main", fallback=True)))
    assert out == ["B"]


def test_backup_failure_falls_through_to_backup2(monkeypatch):
    """同平台主备会一起限流:第三家配置后必须能接管。"""
    monkeypatch.setattr(llm, "resolve", lambda role: {
        "main": ("base-1", "key-1", "primary"),
        "backup": ("base-2", "key-2", "backup"),
        "backup2": ("base-3", "key-3", "third"),
    }.get(role))
    calls: list[str] = []

    async def fake(base, key, model, *args, **kwargs):
        calls.append(model)
        if model == "third":
            yield "C"
            return
        raise RuntimeError(f"{model} down")
        yield  # pragma: no cover

    monkeypatch.setattr(llm, "_stream_once", fake)

    out = asyncio.run(_collect(
        llm.stream_chat("system", "user", role="main", fallback=True)))
    assert out == ["C"]
    assert calls == ["primary", "backup", "third"]


def test_fallback_disabled_propagates(monkeypatch):
    monkeypatch.setattr(llm, "resolve", _resolve)
    monkeypatch.setattr(llm, "_stream_once", _fake_stream(_raises_immediately))

    with pytest.raises(RuntimeError):
        asyncio.run(_collect(
            llm.stream_chat("system", "user", role="main", fallback=False)))


def test_backup_role_has_no_second_fallback(monkeypatch):
    monkeypatch.setattr(llm, "resolve", _resolve)

    async def always_fail(*args, **kwargs):
        raise RuntimeError("down")
        yield  # pragma: no cover

    monkeypatch.setattr(llm, "_stream_once", always_fail)

    with pytest.raises(RuntimeError):
        asyncio.run(_collect(
            llm.stream_chat("system", "user", role="backup", fallback=True)))


def test_unconfigured_role_raises(monkeypatch):
    monkeypatch.setattr(llm, "resolve", lambda role: None)
    with pytest.raises(RuntimeError):
        asyncio.run(_collect(llm.stream_chat("system", "user", role="main")))


def test_fast_roles_disable_thinking_deep_keeps_it(monkeypatch):
    seen: dict[str, bool] = {}

    async def fake(base, key, model, system, user, history=None, max_tokens=None,
                   first_token_secs=20.0, thinking=True):
        seen[model] = thinking
        yield "ok"

    monkeypatch.setattr(llm, "resolve", lambda role: {
        "main": ("b", "k", "m"),
        "deep": ("b", "k", "d"),
    }.get(role))
    monkeypatch.setattr(llm, "_stream_once", fake)

    asyncio.run(_collect(llm.stream_chat("s", "u", role="main")))
    asyncio.run(_collect(llm.stream_chat("s", "u", role="deep")))

    assert seen == {"m": False, "d": True}


def test_explicit_thinking_override_wins(monkeypatch):
    seen: dict[str, bool] = {}

    async def fake(base, key, model, system, user, history=None, max_tokens=None,
                   first_token_secs=20.0, thinking=True):
        seen[model] = thinking
        yield "ok"

    monkeypatch.setattr(llm, "resolve", lambda role: ("b", "k", "d"))
    monkeypatch.setattr(llm, "_stream_once", fake)

    asyncio.run(_collect(llm.stream_chat("s", "u", role="deep", thinking=False)))

    assert seen == {"d": False}


def test_thinking_param_uses_reasoning_effort_for_always_thinking_model():
    assert llm._thinking_param("glm-5.3", False) == {"reasoning_effort": "low"}
    assert llm._thinking_param("glm-5.2", False) == {"enable_thinking": False}
    assert llm._thinking_param("glm-5.3", True) == {}
