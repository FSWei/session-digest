"""宽松 JSON 解析与按句读截断。

模型输出不是 API 保证合法 JSON：可能带 ```json 代码块、前后解释文字、尾逗号。
原插件的 `_parse_json_loose` / `_clip` 一字未改搬到这里——这是被真实模型输出
反复打磨过的形状，不要「优化」它。
"""

from __future__ import annotations

import json
import re

_FENCE = re.compile(r"^```(?:json)?|```$", re.M)
_TRAILING_COMMA = re.compile(r",\s*([}\]])")
_CLIP_SEPS = ("。", "；", "！", "？", ".", ";", "，", ",")


def parse_json_loose(raw: str) -> dict | None:
    """容错解析：去代码块 → 直接 loads → 截取首个 {...} → 去尾逗号。"""
    if not raw:
        return None
    text = _FENCE.sub("", raw.strip()).strip()
    candidates = [text]
    if "{" in text and "}" in text:
        span = text[text.find("{") : text.rfind("}") + 1]
        candidates.append(span)
    candidates.append(_TRAILING_COMMA.sub(r"\1", text))
    if "{" in text:
        span = text[text.find("{") : text.rfind("}") + 1]
        candidates.append(_TRAILING_COMMA.sub(r"\1", span))
    for candidate in candidates:
        cand = (candidate or "").strip()
        if not cand:
            continue
        try:
            data = json.loads(cand)
            if isinstance(data, dict):
                return data
        except Exception:
            continue
    return None


def clip(text, limit: int) -> str:
    """按句读截断，避免把句子切在半截（中文按字符算）。"""
    s = str(text or "").strip()
    if len(s) <= limit:
        return s
    cut = s[:limit]
    for sep in _CLIP_SEPS:
        i = cut.rfind(sep)
        if i >= limit * 0.6:
            return cut[: i + 1] + "…"
    return cut + "…"
