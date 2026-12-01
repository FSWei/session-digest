"""外部 OpenAI 兼容 API 的 LLM 适配层（可选、**未经真实端点验证**）。

什么时候用：宿主里拿不到原生 LLM 服务时（例如只用 OS cron 跑、没有 DSH 常驻进程）。
DSH 宿主内不需要它——那条路走 `ctx.llm.stream`。

密钥规则（硬约束）：
  - 仓库与配置里**永不出现**密钥明文，只出现「环境变量名」。
  - 默认从 `SESSION_DIGEST_LLM_API_KEY` 读；没设时退回 `OPENAI_API_KEY`。
  - 端点与模型同样从环境变量读，默认值只指向 OpenAI 兼容的通用形状。

标注：本模块只做过 offline 单测（fake transport 注入），没有对真实端点发过请求。
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"
DEFAULT_TIMEOUT = 120
KEY_ENVS = ("SESSION_DIGEST_LLM_API_KEY", "OPENAI_API_KEY")
VERIFIED = False  # 与真实端点联调过后才能改成 True


class ExternalLlmError(RuntimeError):
    pass


def resolve_settings(cfg: dict | None = None) -> dict:
    """按优先级合并：显式参数 > 环境变量 > 默认值。不读、不存密钥明文。"""
    cfg = cfg or {}
    api_key = ""
    for env_name in cfg.get("api_key_envs") or KEY_ENVS:
        value = os.environ.get(env_name)
        if value:
            api_key = value
            break
    return {
        "base_url": str(cfg.get("base_url") or os.environ.get("SESSION_DIGEST_LLM_BASE_URL") or DEFAULT_BASE_URL).rstrip("/"),
        "model": str(cfg.get("model") or os.environ.get("SESSION_DIGEST_LLM_MODEL") or DEFAULT_MODEL),
        "api_key": api_key,
        "timeout": float(cfg.get("timeout") or DEFAULT_TIMEOUT),
        "verified": VERIFIED,
    }


def complete(messages: list[dict], settings: dict | None = None, transport=None) -> str:
    """一次 chat.completions 调用，返回 assistant 文本。

    transport(messages, settings) -> dict 可注入，供离线单测使用。
    """
    settings = settings or resolve_settings()
    if transport is not None:
        payload = transport(messages, settings)
        return _extract_text(payload)
    if not settings.get("api_key"):
        raise ExternalLlmError(
            "缺少 API key：请设置 SESSION_DIGEST_LLM_API_KEY（或 OPENAI_API_KEY）环境变量"
        )
    body = json.dumps(
        {"model": settings["model"], "messages": messages, "temperature": 0.2, "max_tokens": 1200},
        ensure_ascii=False,
    ).encode("utf-8")
    request = urllib.request.Request(
        settings["base_url"] + "/chat/completions",
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + settings["api_key"],
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=settings.get("timeout", DEFAULT_TIMEOUT)) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:  # pragma: no cover - 需真实端点
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        raise ExternalLlmError(f"HTTP {e.code}: {detail}") from e
    except urllib.error.URLError as e:  # pragma: no cover
        raise ExternalLlmError(f"网络不可达: {e.reason}") from e
    return _extract_text(payload)


def _extract_text(payload: dict) -> str:
    try:
        choices = payload.get("choices") or []
        if not choices:
            raise ExternalLlmError("响应没有 choices")
        message = choices[0].get("message") or {}
        content = message.get("content")
        if isinstance(content, list):
            return "".join(part.get("text", "") for part in content if isinstance(part, dict))
        return str(content or "")
    except ExternalLlmError:
        raise
    except Exception as e:  # noqa: BLE001
        raise ExternalLlmError(f"响应形状不认识: {type(e).__name__}: {e}") from e


def make_summarizer(settings: dict | None = None):
    """给 pipeline.run 用的 summarize 回调（签名 (messages, attempt) -> str）。"""
    resolved = settings or resolve_settings()

    def summarize(messages, attempt: int = 0) -> str:
        return complete(messages, resolved)

    return summarize
