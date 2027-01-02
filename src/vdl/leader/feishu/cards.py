from __future__ import annotations

from typing import Any, Dict, List, Optional

CARD_MAX_TEXT = 3500
CARD_TITLE = "视频下载任务"


def _card_template(text: str) -> str:
    lowered = text.lower()
    if "失败" in text or "failed" in lowered:
        return "red"
    if "已取消" in text or "canceled" in lowered:
        return "grey"
    if "partial" in lowered or "部分完成" in text:
        return "orange"
    if "已完成" in text or "completed" in lowered:
        return "green"
    return "blue"


def build_card(
    text: str, actions: Optional[List[Dict[str, Any]]] = None
) -> Dict[str, Any]:
    content = (text or "").strip() or " "
    if len(content) > CARD_MAX_TEXT:
        content = content[:CARD_MAX_TEXT] + "…"
    elements: List[Dict[str, Any]] = [
        {"tag": "div", "text": {"tag": "lark_md", "content": content}}
    ]
    buttons: List[Dict[str, Any]] = []
    for action in actions or []:
        if action.get("action") == "cancel" and action.get("task_id"):
            buttons.append(
                {
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": "取消任务"},
                    "type": "danger",
                    "value": {
                        "action": "cancel",
                        "task_id": str(action["task_id"]),
                    },
                }
            )
    if buttons:
        elements.append({"tag": "action", "actions": buttons})
    return {
        "config": {"wide_screen_mode": True, "update_multi": True},
        "header": {
            "title": {"tag": "plain_text", "content": CARD_TITLE},
            "template": _card_template(content),
        },
        "elements": elements,
    }
