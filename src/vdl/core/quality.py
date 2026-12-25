from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from vdl.core.validation import parse_quality


@dataclass
class Candidate:
    format_selector: str
    format_id: str
    height: Optional[int]
    tbr: float
    estimated_size: Optional[int]
    has_audio: bool
    width: Optional[int] = None


def _num(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _format_size(fmt: Dict[str, Any]) -> Optional[int]:
    for key in ("filesize", "filesize_approx"):
        val = fmt.get(key)
        if val:
            try:
                return int(val)
            except (TypeError, ValueError):
                continue
    return None


def _is_video(fmt: Dict[str, Any]) -> bool:
    vcodec = fmt.get("vcodec")
    return bool(vcodec and vcodec != "none")


def _is_audio_only(fmt: Dict[str, Any]) -> bool:
    vcodec = fmt.get("vcodec")
    acodec = fmt.get("acodec")
    return (not vcodec or vcodec == "none") and bool(acodec and acodec != "none")


def _has_audio(fmt: Dict[str, Any]) -> bool:
    acodec = fmt.get("acodec")
    return bool(acodec and acodec != "none")


def _height(fmt: Dict[str, Any]) -> Optional[int]:
    val = fmt.get("height")
    if val is None:
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _best_audio(formats: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    audios = [f for f in formats if _is_audio_only(f)]
    if not audios:
        return None
    return max(
        audios,
        key=lambda f: (_num(f.get("abr"), _num(f.get("tbr"))), _format_size(f) or 0),
    )


def _fallback_selector(cap: Optional[int]) -> str:
    if cap is None:
        return "bv*+ba/b"
    return "bestvideo[height<=%d]+bestaudio/best[height<=%d]" % (cap, cap)


def rank_candidates(
    formats: Sequence[Dict[str, Any]], quality: str = "max"
) -> List[Candidate]:
    """Build download candidates ordered from highest to lowest quality.

    Quality is an upper bound: candidates above the cap are excluded.
    Candidates with unknown height are excluded when a cap is set.
    """
    cap = parse_quality(quality)
    audio = _best_audio(formats)
    audio_size = _format_size(audio) if audio else None
    candidates: List[Candidate] = []

    for fmt in formats:
        if not _is_video(fmt):
            continue
        fid = str(fmt.get("format_id") or "")
        if not fid:
            continue
        height = _height(fmt)
        if cap is not None and (height is None or height > cap):
            continue
        width_val = fmt.get("width")
        try:
            width = int(width_val) if width_val is not None else None
        except (TypeError, ValueError):
            width = None
        if _has_audio(fmt):
            candidates.append(
                Candidate(
                    format_selector=fid,
                    format_id=fid,
                    height=height,
                    tbr=_num(fmt.get("tbr")),
                    estimated_size=_format_size(fmt),
                    has_audio=True,
                    width=width,
                )
            )
        elif audio is not None:
            video_size = _format_size(fmt)
            aid = str(audio.get("format_id") or "")
            if not aid:
                continue
            est = (
                video_size + audio_size
                if video_size is not None and audio_size is not None
                else None
            )
            candidates.append(
                Candidate(
                    format_selector="%s+%s" % (fid, aid),
                    format_id="%s+%s" % (fid, aid),
                    height=height,
                    tbr=_num(fmt.get("tbr")) + _num(audio.get("tbr")),
                    estimated_size=est,
                    has_audio=True,
                    width=width,
                )
            )

    candidates.sort(
        key=lambda c: (c.height or 0, c.tbr, c.estimated_size or 0), reverse=True
    )

    # Drop exact duplicate selectors while preserving order.
    seen = set()
    unique: List[Candidate] = []
    for cand in candidates:
        if cand.format_selector in seen:
            continue
        seen.add(cand.format_selector)
        unique.append(cand)

    if not unique:
        return [
            Candidate(
                format_selector=_fallback_selector(cap),
                format_id=_fallback_selector(cap),
                height=cap,
                tbr=0.0,
                estimated_size=None,
                has_audio=True,
            )
        ]
    return unique


def pick_initial_candidate(
    candidates: Sequence[Candidate], max_size: int
) -> Tuple[Optional[Candidate], bool]:
    """Pick the first candidate whose known estimate fits; unknown size is allowed.

    Returns (candidate, downgraded). If every candidate is known to exceed
    max_size, returns (None, True).
    """
    for idx, cand in enumerate(candidates):
        if cand.estimated_size is None or cand.estimated_size <= max_size:
            return cand, idx > 0
    return None, True


def next_candidate(
    candidates: Sequence[Candidate], current: Candidate
) -> Optional[Candidate]:
    """Return the next lower candidate after current, or None."""
    for idx, cand in enumerate(candidates):
        if cand.format_selector == current.format_selector:
            return candidates[idx + 1] if idx + 1 < len(candidates) else None
    return None
