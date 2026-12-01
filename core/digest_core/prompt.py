"""提示词与请求构造。

PROMPT 与原插件逐字一致；payload 的裁剪规则（title<=40、texts 已在适配器截到 200）
也一致。适配器只负责「把消息发给自己的宿主 LLM」，不允许改提示词——提示词是
协议的一部分，改它等于改两个宿主的行为。
"""

from __future__ import annotations

import json

PROMPT = """你在为一个私人助手写「他最近在忙什么」的一句话摘要，供陪伴型 AI 使用。
输入是用户最近几个会话里他自己说的话（按会话分组）。

输出严格 JSON（无代码块）：
{"summary": "<=100字，第三人称，具体到在做什么，不带评价",
 "projects": ["涉及的项目/主题，最多3个"],
 "mood": "忙碌/放松/焦虑/平常，选一个",
 "sessions": [{"chat_type": "dm/group", "title": "会话标题<=20字", "gist": "该会话在聊什么，<=40字，只写主题不写原文"}]}

规则：
- 只概括工作与生活主题，不复述原话，不写敏感细节（密码/密钥/身份证/金额）。
- 信息不足就 summary 写“最近没有明显动向”。
- 不编造。"""

RETRY_NOTE = "上一次输出不是合法 JSON（解析失败）。请只输出一个合法 JSON 对象，不要代码块、不要解释、不要多余逗号。"


def build_payload(sessions: list[dict]) -> list[dict]:
    """把归一化会话列表裁成提示词输入。"""
    payload = []
    for s in sessions:
        payload.append(
            {
                "title": str(s.get("title") or "")[:40],
                "chat_type": s.get("chat_type"),
                "texts": s.get("user_texts") or [],
            }
        )
    return payload


def build_messages(sessions: list[dict], retry: bool = False) -> list[dict]:
    """构造 chat 风格消息数组（system + user [+ 重试提示]）。"""
    messages = [
        {"role": "system", "content": PROMPT},
        {"role": "user", "content": json.dumps(build_payload(sessions), ensure_ascii=False)},
    ]
    if retry:
        messages.append({"role": "user", "content": RETRY_NOTE})
    return messages


def temperature_for(attempt: int) -> float:
    return 0.2 if attempt == 0 else 0.0
