from __future__ import annotations

import json
import os
import re
import subprocess
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

import yt_dlp

from vdl.core.models import ErrorCode
from vdl.core.quality import Candidate
from vdl.core.validation import detect_platform


class DownloadCancelled(Exception):
    pass


class TooLargeError(Exception):
    pass


class CookieInvalidError(Exception):
    pass


class UnsupportedError(Exception):
    pass


_COOKIE_MARKERS = (
    "sign in to confirm",
    "confirm you're not a bot",
    "login required",
    "cookies",
    "private video",
    "age-restricted",
    "members-only",
    "requires authentication",
    "this video is private",
    "you need to sign in",
    "http error 401",
    "no video could be found in this tweet",
    "tweet is unavailable",
    "this tweet is unavailable",
)

_COOKIE_ERROR_PATTERNS = (
    re.compile(r"video #\d+ is unavailable", re.IGNORECASE),
)

_UNSUPPORTED_MARKERS = (
    "unsupported url",
    "is not a valid url",
    "no video formats found",
    "requested format is not available",
)


def classify_download_error(exc: BaseException) -> str:
    if isinstance(exc, TooLargeError):
        return ErrorCode.TOO_LARGE.value
    if isinstance(exc, DownloadCancelled):
        return ErrorCode.CANCELED.value
    if isinstance(exc, CookieInvalidError):
        return ErrorCode.COOKIE_INVALID.value
    if isinstance(exc, UnsupportedError):
        return ErrorCode.UNSUPPORTED.value
    text = str(exc).lower()
    if "larger than max-filesize" in text or "max-filesize" in text:
        return ErrorCode.TOO_LARGE.value
    if "file is larger" in text:
        return ErrorCode.TOO_LARGE.value
    for marker in _COOKIE_MARKERS:
        if marker in text:
            return ErrorCode.COOKIE_INVALID.value
    for pattern in _COOKIE_ERROR_PATTERNS:
        if pattern.search(text):
            return ErrorCode.COOKIE_INVALID.value
    for marker in _UNSUPPORTED_MARKERS:
        if marker in text:
            return ErrorCode.UNSUPPORTED.value
    network_markers = (
        "timed out",
        "timeout",
        "connection",
        "network",
        "temporary failure",
        "unable to download webpage",
        "http error 5",
        "remote end closed",
        "name or service not known",
        "nodename nor servname",
    )
    for marker in network_markers:
        if marker in text:
            return ErrorCode.NETWORK.value
    return ErrorCode.UNKNOWN.value


def _base_opts(
    cookies_path: Optional[str] = None,
    proxy: Optional[str] = None,
    pot_provider_url: Optional[str] = None,
) -> Dict[str, Any]:
    opts: Dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        # Current yt-dlp YouTube extraction needs the EJS challenge solver
        # (deno/node must be available in PATH).
        "remote_components": ["ejs:github"],
    }
    if cookies_path and os.path.exists(cookies_path):
        opts["cookiefile"] = cookies_path
    if proxy:
        opts["proxy"] = proxy
    if pot_provider_url:
        # BgUtils PO Token HTTP provider (yt-dlp plugin bgutil-ytdlp-pot-provider).
        opts["extractor_args"] = {
            "youtubepot-bgutilhttp": {"base_url": [pot_provider_url]}
        }
    return opts


def probe_media_metadata(path: str) -> Dict[str, Any]:
    """Read actual video width/height/duration via ffprobe.

    Returns {} when ffprobe is unavailable or the file cannot be parsed.
    """
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height,duration:stream_side_data=rotation:format=duration",
        "-of",
        "json",
        path,
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if proc.returncode != 0:
        return {}
    try:
        data = json.loads(proc.stdout or "{}")
    except ValueError:
        return {}

    streams = data.get("streams") or []
    fmt = data.get("format") or {}
    width = height = None
    duration = None
    if streams:
        stream = streams[0] or {}
        width = stream.get("width")
        height = stream.get("height")
        duration = stream.get("duration")
        rotation = 0
        for side in stream.get("side_data_list") or []:
            if isinstance(side, dict) and "rotation" in side:
                try:
                    rotation = int(float(side["rotation"]))
                except (TypeError, ValueError):
                    rotation = 0
        if width and height and abs(rotation) % 180 == 90:
            width, height = height, width
    if duration is None:
        duration = fmt.get("duration")

    result: Dict[str, Any] = {}
    try:
        if width:
            result["width"] = int(width)
        if height:
            result["height"] = int(height)
        if duration is not None:
            result["duration"] = float(duration)
    except (TypeError, ValueError):
        pass
    return result


def _is_playlist_info(info: Any) -> bool:
    """Whether yt-dlp returned a playlist/multi-video instead of one video."""
    return isinstance(info, dict) and (
        info.get("_type") in ("playlist", "multi_video")
        or info.get("entries") is not None
    )


def _x_single_video_url(display_id: str, index: int) -> str:
    """Build a per-video X URL so yt-dlp extracts only the requested video.

    TwitterIE only honors noplaylist when the URL carries a video index;
    otherwise it expands the tweet into a playlist of all its videos.
    """
    return "https://x.com/i/web/status/%s/video/%d" % (display_id, index)


def probe(
    url: str,
    cookies_path: Optional[str] = None,
    proxy: Optional[str] = None,
    pot_provider_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Metadata-only probe used for preflight and quality selection."""
    opts = _base_opts(cookies_path, proxy, pot_provider_url)
    opts["skip_download"] = True
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    if not isinstance(info, dict):
        raise UnsupportedError("empty metadata")
    if _is_playlist_info(info):
        raise UnsupportedError(
            "URL resolves to a playlist instead of a single video"
        )
    return info


def expand_entries(
    url: str,
    cookies_path: Optional[str] = None,
    proxy: Optional[str] = None,
    max_items: int = 50,
    pot_provider_url: Optional[str] = None,
) -> Tuple[Dict[str, Any], List[Dict[str, str]], bool]:
    """Expand a batch URL into item entries (single video -> one entry)."""
    opts = _base_opts(cookies_path, proxy, pot_provider_url)
    opts["skip_download"] = True
    opts["extract_flat"] = "in_playlist"
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    if not isinstance(info, dict):
        raise UnsupportedError("empty metadata")

    platform = detect_platform(url)
    raw_entries = info.get("entries")
    truncated = False
    entries: List[Dict[str, str]] = []
    if raw_entries is not None:
        filtered = [e for e in raw_entries if isinstance(e, dict)]
        if len(filtered) > max_items:
            truncated = True
            filtered = filtered[:max_items]
        x_video_index = 0
        for entry in filtered:
            entry_url = ""
            # X multi-video tweets yield resolved video entries whose
            # webpage_url is the shared tweet URL. Use a per-video URL instead.
            if (
                platform == "x"
                and entry.get("_type") not in ("url", "url_transparent")
                and entry.get("display_id")
                and entry.get("id")
            ):
                x_video_index += 1
                entry_url = _x_single_video_url(
                    str(entry["display_id"]), x_video_index
                )
            if not entry_url:
                entry_url = entry.get("webpage_url") or entry.get("url") or ""
            if not entry_url:
                continue
            entries.append(
                {
                    "url": str(entry_url),
                    "title": str(entry.get("title") or ""),
                }
            )
    else:
        entry_url = info.get("webpage_url") or info.get("original_url") or url
        entries.append({"url": str(entry_url), "title": str(info.get("title") or "")})

    meta = {
        "title": info.get("title") or "",
        "extractor": info.get("extractor_key") or info.get("extractor") or "",
        "total_entries": info.get("playlist_count") or len(entries),
        "truncated": truncated,
    }
    return meta, entries, truncated


def download_candidate(
    url: str,
    candidate: Candidate,
    out_dir: str,
    max_filesize: int,
    cookies_path: Optional[str] = None,
    proxy: Optional[str] = None,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    pot_provider_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Download one candidate format into out_dir. Raises typed errors."""
    os.makedirs(out_dir, exist_ok=True)
    finished_path: Dict[str, str] = {}

    def hook(data: Dict[str, Any]) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelled("cancel requested")
        status = data.get("status")
        if status == "downloading":
            total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
            downloaded = data.get("downloaded_bytes") or 0
            percent = (downloaded / total * 100.0) if total else 0.0
            if progress_cb:
                progress_cb(
                    {
                        "stage": "downloading",
                        "percent": round(percent, 1),
                        "downloaded": int(downloaded),
                        "total": int(total),
                        "speed": data.get("speed"),
                        "eta": data.get("eta"),
                    }
                )
        elif status == "finished":
            filename = data.get("filename")
            if filename:
                finished_path["path"] = filename
            if progress_cb:
                progress_cb({"stage": "merging", "percent": 99.0})

    opts = _base_opts(cookies_path, proxy, pot_provider_url)
    opts.update(
        {
            "format": candidate.format_selector,
            # 文件名仅使用视频 ID，避免长标题（尤其是多字节中文/emoji）触发 ENAMETOOLONG
            "outtmpl": os.path.join(out_dir, "[%(id)s].%(ext)s"),
            "retries": 3,
            "fragment_retries": 3,
            "socket_timeout": 30,
            "max_filesize": max_filesize,
            "merge_output_format": "mp4",
            "progress_hooks": [hook],
        }
    )

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if _is_playlist_info(info):
                raise UnsupportedError(
                    "URL resolves to a playlist instead of a single video"
                )
            path = None
            candidate_paths: List[str] = []
            for rd in info.get("requested_downloads") or []:
                if isinstance(rd, dict):
                    p = rd.get("filepath") or rd.get("_filename")
                    if p:
                        candidate_paths.append(p)
            if finished_path.get("path"):
                candidate_paths.append(finished_path["path"])
            candidate_paths.append(ydl.prepare_filename(info))
            for p in candidate_paths:
                if p and os.path.exists(p):
                    path = p
                    break
            if path is None:
                # Merged output may have a different extension than hook paths.
                media_files = []
                for name in os.listdir(out_dir):
                    if name == "cookies.txt" or name.endswith(
                        (".part", ".ytdl", ".temp", ".json")
                    ):
                        continue
                    fp = os.path.join(out_dir, name)
                    if os.path.isfile(fp):
                        media_files.append((os.path.getmtime(fp), fp))
                if media_files:
                    path = max(media_files)[1]
    except Exception as exc:
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelled("cancel requested") from exc
        code = classify_download_error(exc)
        if code == ErrorCode.TOO_LARGE.value:
            raise TooLargeError(str(exc)) from exc
        if code == ErrorCode.CANCELED.value:
            raise DownloadCancelled(str(exc)) from exc
        if code == ErrorCode.COOKIE_INVALID.value:
            raise CookieInvalidError(str(exc)) from exc
        if code == ErrorCode.UNSUPPORTED.value:
            raise UnsupportedError(str(exc)) from exc
        raise

    if not path or not os.path.exists(path):
        raise RuntimeError("downloaded file not found: %s" % path)

    actual_size = os.path.getsize(path)
    if actual_size > max_filesize:
        try:
            os.remove(path)
        except OSError:
            pass
        raise TooLargeError(
            "file size %d exceeds limit %d" % (actual_size, max_filesize)
        )

    media_meta = probe_media_metadata(path)
    height = media_meta.get("height") or info.get("height") or candidate.height
    width = media_meta.get("width") or info.get("width") or candidate.width
    duration = media_meta.get("duration")
    if duration is None:
        duration = info.get("duration")
    if not width and height:
        # Last-resort fallback so Telegram never receives a 1x1 square video.
        width = int(round(float(height) * 16 / 9))

    return {
        "path": path,
        "filesize": actual_size,
        "title": info.get("title") or "",
        "duration": duration,
        "extractor": info.get("extractor_key") or info.get("extractor") or "",
        "width": width,
        "height": height,
        "format_id": info.get("format_id") or candidate.format_id,
        "webpage_url": info.get("webpage_url") or url,
        "thumbnail": info.get("thumbnail") or "",
    }


def test_cookies(
    platform: str,
    cookies_path: Optional[str] = None,
    proxy: Optional[str] = None,
    pot_provider_url: Optional[str] = None,
    probe_url: Optional[str] = None,
) -> Tuple[bool, str]:
    """Best-effort lightweight cookie probe (no download)."""
    probe_urls = {
        "youtube": "https://www.youtube.com/watch?v=BaW_jenozKc",
        "x": "https://x.com/x",
    }
    url = (probe_url or "").strip() or probe_urls.get(platform)
    if not url:
        return False, "该平台需提供探测链接: /cookies test %s <url>" % platform
    try:
        probe(
            url,
            cookies_path=cookies_path,
            proxy=proxy,
            pot_provider_url=pot_provider_url,
        )
        return True, "ok"
    except Exception as exc:
        code = classify_download_error(exc)
        if code == ErrorCode.COOKIE_INVALID.value:
            return False, "cookies 无效或已过期"
        if code == ErrorCode.NETWORK.value:
            return False, "网络错误，无法验证"
        return False, "探测失败: %s" % str(exc)[:200]
