from __future__ import annotations

import json
import threading
from typing import Any, Dict, Optional

from vdl.core.logging import get_logger


class FeishuApi:
    """Thin wrapper around lark-oapi IM message APIs (lazy SDK import)."""

    def __init__(self, app_id: str, app_secret: str) -> None:
        self.app_id = app_id
        self.app_secret = app_secret
        self._client: Any = None
        self._lock = threading.Lock()
        self.log = get_logger("vdl.feishu.api")

    def _get_client(self) -> Any:
        if self._client is None:
            import lark_oapi as lark

            self._client = (
                lark.Client.builder()
                .app_id(self.app_id)
                .app_secret(self.app_secret)
                .log_level(lark.LogLevel.WARNING)
                .build()
            )
        return self._client

    def send_card(self, open_id: str, card: Dict[str, Any]) -> Optional[str]:
        from lark_oapi.api.im.v1 import (
            CreateMessageRequest,
            CreateMessageRequestBody,
        )

        try:
            with self._lock:
                client = self._get_client()
                request = (
                    CreateMessageRequest.builder()
                    .receive_id_type("open_id")
                    .request_body(
                        CreateMessageRequestBody.builder()
                        .receive_id(open_id)
                        .msg_type("interactive")
                        .content(json.dumps(card, ensure_ascii=False))
                        .build()
                    )
                    .build()
                )
                response = client.im.v1.message.create(request)
            if not response.success():
                self.log.warning(
                    "feishu_send_failed",
                    code=getattr(response, "code", ""),
                    msg=getattr(response, "msg", ""),
                )
                return None
            data = getattr(response, "data", None)
            message_id = str(getattr(data, "message_id", "") or "")
            return message_id or None
        except Exception as exc:
            self.log.warning("feishu_send_error", error=str(exc))
            return None

    def patch_card(self, message_id: str, card: Dict[str, Any]) -> None:
        from lark_oapi.api.im.v1 import (
            PatchMessageRequest,
            PatchMessageRequestBody,
        )

        try:
            with self._lock:
                client = self._get_client()
                request = (
                    PatchMessageRequest.builder()
                    .message_id(message_id)
                    .request_body(
                        PatchMessageRequestBody.builder()
                        .content(json.dumps(card, ensure_ascii=False))
                        .build()
                    )
                    .build()
                )
                response = client.im.v1.message.patch(request)
            if not response.success():
                self.log.warning(
                    "feishu_patch_failed",
                    message_id=message_id,
                    code=getattr(response, "code", ""),
                    msg=getattr(response, "msg", ""),
                )
        except Exception as exc:
            self.log.warning(
                "feishu_patch_error", message_id=message_id, error=str(exc)
            )
