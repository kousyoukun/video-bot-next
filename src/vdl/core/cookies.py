from __future__ import annotations

import time
from typing import Any, Dict, Optional

from vdl.core import scripts
from vdl.core.keys import Keys
from vdl.core.validation import normalize_cookie_content, validate_cookie_content


class CookieValidationError(ValueError):
    pass


COOKIE_PLATFORM_NAMES = {"youtube": "YouTube", "x": "X"}


def cookie_platform_name(platform: str) -> str:
    return COOKIE_PLATFORM_NAMES.get((platform or "").lower(), platform or "未知平台")


def cookie_missing_message(platform: str) -> str:
    name = cookie_platform_name(platform)
    return (
        "未配置 %s Cookies，需要登录/授权的内容无法下载。"
        "配置方法：私聊 Bot 发送 /cookies set %s，然后发送 Netscape 格式的 cookies.txt 文件"
        "（或直接粘贴文本），完成后用 /cookies test %s 验证。"
        % (name, platform, platform)
    )


def cookie_invalid_message(platform: str) -> str:
    name = cookie_platform_name(platform)
    return (
        "%s Cookies 已失效或无效，请更新 Cookies 后重试。"
        "配置方法：私聊 Bot 发送 /cookies set %s，重新发送 Netscape 格式的 cookies.txt 文件"
        "（或直接粘贴文本），完成后用 /cookies test %s 验证。"
        % (name, platform, platform)
    )


def is_cookie_error(error: str) -> bool:
    text = (error or "").lower()
    return text.startswith(("cookie_missing:", "cookie_invalid:"))


class CookieStore:
    """Platform cookie storage in Redis (design doc 5.2 / 7.6)."""

    def __init__(self, redis: Any, keys: Keys, max_bytes: int) -> None:
        self.redis = redis
        self.keys = keys
        self.max_bytes = max_bytes

    async def get(self, platform: str) -> Optional[str]:
        raw = await self.redis.hget(self.keys.cookies(platform), "content")
        if raw is None:
            return None
        return raw.decode() if isinstance(raw, bytes) else str(raw)

    async def set(self, platform: str, content: str, updated_by: str) -> int:
        content = normalize_cookie_content(content)
        error = validate_cookie_content(content, self.max_bytes)
        if error:
            raise CookieValidationError(error)
        size = len(content.encode("utf-8"))
        version = await self.redis.eval(
            scripts.SET_COOKIE,
            1,
            self.keys.cookies(platform),
            content,
            str(updated_by),
            str(int(time.time())),
            str(size),
        )
        return int(version)

    async def delete(self, platform: str) -> bool:
        return bool(await self.redis.eval(scripts.COOKIE_DELETE, 1, self.keys.cookies(platform)))

    async def status(self, platform: str) -> Dict[str, Any]:
        data = await self.redis.hgetall(self.keys.cookies(platform))
        if not data:
            return {"platform": platform, "configured": False}
        decoded = {
            (k.decode() if isinstance(k, bytes) else str(k)): (
                v.decode() if isinstance(v, bytes) else str(v)
            )
            for k, v in data.items()
        }
        return {
            "platform": platform,
            "configured": True,
            "updated_by": decoded.get("updated_by", ""),
            "updated_at": decoded.get("updated_at", ""),
            "size": int(decoded.get("size", "0") or 0),
            "version": int(decoded.get("version", "0") or 0),
        }

    async def status_all(self, platforms=("youtube", "x")) -> Dict[str, Dict[str, Any]]:
        ordered = list(dict.fromkeys(platforms))
        prefix = self.keys.cookies("")
        try:
            async for key in self.redis.scan_iter(match=prefix + "*"):
                name = key.decode() if isinstance(key, bytes) else str(key)
                name = name[len(prefix):] if name.startswith(prefix) else ""
                if name and name not in ordered:
                    ordered.append(name)
        except Exception:
            pass
        return {p: await self.status(p) for p in ordered}
