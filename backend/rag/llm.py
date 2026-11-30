"""
LLM 客户端(OpenAI 兼容流式,多平台 + 多角色 + 容灾切换)。

配置(backend/.env.local,由 config.load_env 装载;见 .env.local.example):
    平台:MG_ALIYUN_BASE_URL/API_KEY、MG_ZHIPU_BASE_URL/API_KEY、
          MG_DEEPSEEK_API_KEY(可选;base 默认 https://api.deepseek.com/v1)
    角色:MG_ROLE_MAIN / MG_ROLE_BACKUP / MG_ROLE_BACKUP2(可选) /
          MG_ROLE_DEEP / MG_ROLE_LONG
          取值 "平台:模型名",如 aliyun:qwen3.8-flash、zhipu:glm-5.2、deepseek:deepseek-chat

角色语义:
    main   日常问答 / 查询改写 / 精排 / 综合(便宜快模型)
    backup 异平台备胎:main 调用失败自动切换(多厂商容灾)
    backup2 第三家(可选):前两家都失败时接管;未配置自动跳过
    deep   深答路由:证明 / 竞赛 / 复杂综合(强模型)
    long   长文档分析(长上下文模型)

思考模式:main/backup 显式关闭(enable_thinking=false)。当前主力 qwen3.8-flash
默认开思考:名词解释只思 1~2 秒,但「剖析知识点联系」这类综合题实测思考 1 万字、
首个正文帧 88s —— 聊天链路 20s 首字看门狗会误判为慢速,切 backup 再等一轮后
整体降级,用户看到的是「长时间没有回答」。deep/long 保留思考(qwen3-235b
证明/竞赛需要),它们的首字上限本来就更宽。

stream_chat(system, user, role='main', fallback=True):
    fallback=True 时按 main → backup → backup2 依次尝试(跨平台/第三家),
    仍失败抛异常由调用方降级。backup2 未配置则自动跳过。
"""
import json
import os
import time
from typing import AsyncIterator

import httpx

from log import get_logger

log = get_logger(__name__)


def _providers() -> dict:
    """惰性读取平台配置(config.load_env 在 main 启动时执行,晚于模块导入)"""
    return {
        "aliyun": {
            "base": os.getenv("MG_ALIYUN_BASE_URL", ""),
            "key": os.getenv("MG_ALIYUN_API_KEY", ""),
        },
        "zhipu": {
            "base": os.getenv("MG_ZHIPU_BASE_URL", ""),
            "key": os.getenv("MG_ZHIPU_API_KEY", ""),
        },
        # DeepSeek 同为 OpenAI 兼容协议:只配 key 即可,base 有官方默认值
        "deepseek": {
            "base": os.getenv("MG_DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1"),
            "key": os.getenv("MG_DEEPSEEK_API_KEY", ""),
        },
    }


def _roles() -> dict:
    return {
        "main": os.getenv("MG_ROLE_MAIN", "aliyun:qwen3.8-flash"),
        "backup": os.getenv("MG_ROLE_BACKUP", "zhipu:glm-5.2"),
        # 第三家可选:不配就是空串(resolve 返回 None),不参与容灾链。
        "backup2": os.getenv("MG_ROLE_BACKUP2", ""),
        "deep": os.getenv("MG_ROLE_DEEP", "aliyun:qwen3.8-max"),
        "long": os.getenv("MG_ROLE_LONG", "aliyun:qwen-long"),
    }


def resolve(role: str = "main") -> tuple[str, str, str] | None:
    """角色 → (base_url, api_key, model);未配置该平台则 None"""
    spec = _roles().get(role, "")
    if ":" not in spec:
        return None
    provider, _, model = spec.partition(":")
    cfg = _providers().get(provider, {})
    base, key = cfg.get("base", ""), cfg.get("key", "")
    if not (base and key and model):
        return None
    return base, key, model


def is_configured(role: str = "main") -> bool:
    return resolve(role) is not None


def pick(role: str) -> str:
    """按需路由:请求的角色已配置则用之,否则回退 main(链路永不断)"""
    return role if resolve(role) is not None else "main"


# 始终思考的模型族:这类模型拒绝 enable_thinking=false(智谱返回 400 / 1210,
# 提示改用 low/high/max),只能用 reasoning_effort 把思考压到最低。
_ALWAYS_THINKING = ("glm-5.3",)


def _thinking_param(model: str, thinking: bool) -> dict:
    """思考开关的下发口径。

    thinking=True  → 不传参数,用平台默认。
    thinking=False → 普通模型传 enable_thinking=false;
                     始终思考的模型传 reasoning_effort=low。
    """
    if thinking:
        return {}
    if any(tag in model.lower() for tag in _ALWAYS_THINKING):
        return {"reasoning_effort": "low"}
    return {"enable_thinking": False}


async def _stream_once(base: str, key: str, model: str, system: str, user: str,
                       history: list[dict] | None = None,
                       max_tokens: int | None = None,
                       first_token_secs: float = 20.0,
                       thinking: bool = True,
                       temperature: float | None = None) -> AsyncIterator[str]:
    messages: list[dict] = [{"role": "system", "content": system}]
    if history:
        messages.extend(history)
    messages.append({"role": "user", "content": user})
    payload = {
        "model": model,
        "messages": messages,
        "stream": True,
    }
    if max_tokens:
        payload["max_tokens"] = max_tokens
    if temperature is not None:
        payload["temperature"] = temperature
    payload.update(_thinking_param(model, thinking))
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    # trust_env=False 强制直连:阿里云/智谱 API 国内直连可达,走系统代理
    # (Clash 类工具)反而被中间人证书拦截(实测 SSL CERTIFICATE_VERIFY_FAILED);
    # 检索源则相反,外网源必须经代理,两处策略不同是有意的
    # 超时分段给:connect 快失败,read 限 30s —— 阿里云慢速期首字实测 70s+,
    # 保活空帧会不断重置单值超时导致永不切换;read 超时后 stream_chat
    # 自动切 backup(智谱,异平台容灾),用户最多等 ~35s 就换路,绝不干等
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(connect=5.0, read=30.0, write=10.0, pool=5.0),
        trust_env=False,
    ) as client:
        async with client.stream("POST", f"{base.rstrip('/')}/chat/completions",
                                 json=payload, headers=headers) as resp:
            resp.raise_for_status()
            # 首字超时看门狗:慢速期网关会发保活空帧,httpx 的 read 超时被不断
            # 重置形同虚设;这里按"首个有效 delta"硬限时,超时抛 TimeoutError,
            # 由 stream_chat 切换到 backup(异平台容灾)。
            # 思考帧(reasoning_content)也算有效 delta:模型已经在出字,只是
            # 思考阶段不产正文;若只认 content,思考型模型的综合题会被误杀。
            # 首帧到达后不再限时(长答案/长思考的帧间隙不受影响,read 超时兜底)
            started = time.monotonic()
            got_delta = False
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    # 注释/保活行也会重置 httpx 的 read 超时,不能只盯 data 帧:
                    # 首字超过硬限时就切 backup,哪怕对端一直在发空保活
                    if not got_delta and time.monotonic() - started > first_token_secs:
                        raise TimeoutError(
                            f"首字超时 {first_token_secs}s(慢速期保活帧撑过 read 超时),切换 backup")
                    continue
                data = line[5:].strip()
                if not data or data == "[DONE]":
                    continue
                try:
                    frame = json.loads(data)["choices"][0]["delta"]
                except (json.JSONDecodeError, KeyError, IndexError):
                    if not got_delta and time.monotonic() - started > first_token_secs:
                        raise TimeoutError(
                            f"首字超时 {first_token_secs}s(异常帧持续到达),切换 backup")
                    continue
                delta = frame.get("content")
                if delta:
                    got_delta = True
                    yield delta
                elif frame.get("reasoning_content"):
                    # 思考阶段:不向用户转发思考过程,但证明链路是活的
                    got_delta = True
                elif not got_delta and time.monotonic() - started > first_token_secs:
                    raise TimeoutError(
                        f"首字超时 {first_token_secs}s(慢速期保活帧撑过 read 超时),切换 backup")


async def stream_chat(system: str, user: str, role: str = "main",
                      fallback: bool = True,
                      history: list[dict] | None = None,
                      max_tokens: int | None = None,
                      thinking: bool | None = None,
                      temperature: float | None = None) -> AsyncIterator[str]:
    """流式对话;role 失败且 fallback 时按 backup → backup2 依次接管(异平台容灾)。
    history:最近几轮对话 [{role, content}](调用方已校验/截断);
    max_tokens:约束输出长度(短任务转写/复核用,更快收尾);
    thinking:是否允许模型思考。None=按角色默认(main/backup 关,deep/long 开);
              复核/摘要/导航/综合等机械任务传 False,省掉整段思考延迟。
    temperature:None=平台默认;评测传 0 可降低采样波动,不保证完全可复现。

    重要:只有「一字未出」时才允许切 backup。已经向调用方 yield 过内容后再
    从头重放,会让用户看到「半截 A + 完整 B」的拼接答案;此时直接把异常抛给
    调用方,由它追加中断提示或整体降级。"""
    spec = resolve(role)
    if spec is None:
        raise RuntimeError(f"LLM 角色 {role} 未配置")
    # 首字上限:fast 角色给 20s(正常 <2s,慢速期实测 70s+);
    # deep/long 有思考阶段,给 120s 防误伤(思考帧本身也算有效首帧,见 _stream_once)
    ttft = 120.0 if role in ("deep", "long") else 20.0
    # main/backup 默认关闭思考:日常问答与综合题需要快速首字;deep/long 默认保留。
    # 显式 thinking=False 优先(短任务用)。同一开关随 fallback 传给备胎,
    # 避免主备行为不一致。
    if thinking is None:
        thinking = role in ("deep", "long")
    extra = {"thinking": thinking}
    if temperature is not None:
        extra["temperature"] = temperature
    # 多级容灾:角色自身 → backup → backup2(未配置的自动跳过)。
    # 同一平台的主备可能一起限流/欠费(实测智谱 429 时整个 backup 失效),
    # 第三家才有意义;backup2 默认空,不配就不参与。
    candidates: list[tuple[str, tuple[str, str, str]]] = [(role, spec)]
    if fallback:
        for name in ("backup", "backup2"):
            if name == role:
                continue
            alt = resolve(name)
            if alt is not None:
                candidates.append((name, alt))
    emitted = False
    for index, (name, current) in enumerate(candidates):
        try:
            async for delta in _stream_once(*current, system, user, history, max_tokens,
                                            ttft, **extra):
                emitted = True
                yield delta
            return
        except Exception as exc:  # noqa: BLE001
            reason = f"{type(exc).__name__}: {str(exc)[:200]}"
            # 已经向调用方 yield 过内容后不能再从头重放;最后一个候选失败也只能抛。
            if emitted or index == len(candidates) - 1:
                log.warning(f"[llm] {name} 调用失败({reason})")
                raise
            log.warning(f"[llm] {name} 调用失败({reason}),"
                        f"切换到 {candidates[index + 1][0]}")
    raise RuntimeError("LLM 调用未产生结果")  # pragma: no cover 循环内必返回或抛
