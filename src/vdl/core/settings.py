from __future__ import annotations

import time
from typing import Any, Dict, Optional

from vdl.core import scripts
from vdl.core.keys import Keys
from vdl.core.validation import parse_quality


class SettingsStore:
    """Global runtime settings stored in Redis `vdl:settings` (design doc 7.7)."""

    def __init__(self, redis: Any, keys: Keys, default_quality: str = "max") -> None:
        self.redis = redis
        self.keys = keys
        self.default_quality = default_quality

    async def get_quality(self) -> str:
        value = await self.redis.hget(self.keys.settings, "quality")
        if value is None:
            return self.default_quality
        return value.decode() if isinstance(value, bytes) else str(value)

    async def set_quality(self, quality: str, updated_by: str) -> int:
        value = (quality or "").strip().lower()
        parse_quality(value)  # raises ValueError on invalid preset
        version = await self.redis.eval(
            scripts.SET_SETTING,
            1,
            self.keys.settings,
            "quality",
            value,
            str(updated_by),
            str(int(time.time())),
        )
        return int(version)

    async def get_all(self) -> Dict[str, str]:
        data = await self.redis.hgetall(self.keys.settings)
        out = {
            (k.decode() if isinstance(k, bytes) else str(k)): (
                v.decode() if isinstance(v, bytes) else str(v)
            )
            for k, v in (data or {}).items()
        }
        out.setdefault("quality", self.default_quality)
        return out
