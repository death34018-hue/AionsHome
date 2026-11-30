"""Versioned client asset manifest shared by every connection route."""

from __future__ import annotations

import hashlib
import json
import mimetypes
from threading import Lock

from config import BASE_DIR, PUBLIC_DIR


_LOCK = Lock()
_CACHED_SIGNATURE: tuple[tuple[str, int, int], ...] | None = None
_CACHED_MANIFEST: dict | None = None
_BILLIARDS_ENABLED = False


def enable_billiards_assets():
    """Advertise optional assets only after their HTTP routes were installed."""
    global _BILLIARDS_ENABLED
    _BILLIARDS_ENABLED = True

_DOCUMENT_ROUTES = {
    "/": "home.html",
    "/chat": "chat.html",
    "/settings": "settings.html",
    "/usage": "usage.html",
    "/tts-test": "tts-test.html",
    "/capabilities": "capabilities.html",
    "/toys": "whisper.html",
    "/whisper": "whisper.html",
    "/toys/sosexy": "toy-sosexy.html",
    "/toys/svakom": "toy-svakom.html",
    "/toys/ankni": "toy-ankni.html",
    "/worldbook": "worldbook.html",
    "/memory": "memory.html",
    "/user-profile": "user-profile.html",
    "/memory-compression": "memory-compression.html",
    "/schedule": "schedule.html",
    "/camera": "camera.html",
    "/monitor-logs": "monitor-logs.html",
    "/app-supervision": "app-supervision.html",
    "/location": "location.html",
    "/heart-whispers": "heart-whispers.html",
    "/moments": "moments.html",
    "/diary": "diary.html",
    "/activity-logs": "activity-logs.html",
    "/family-dynamics": "family-dynamics.html",
    "/reading": "reading.html",
    "/theater": "theater.html",
    "/date-theater": "date_theater.html",
    "/ghost-forest": "ghost-forest.html",
    "/gift": "gift.html",
    "/fund": "fund.html",
    "/wallpaper": "wallpaper.html",
    "/playground/explore": "playground.html",
    "/repair": "repair.html",
    "/chatroom": "chatroom.html",
    "/qq-social": "qq-social.html",
    "/english-corner": "english-corner.html",
    "/doudizhu": "doudizhu.html",
    "/liars-dice": "table-games.html",
    "/texas-holdem": "table-games.html",
    "/seeky": "seeky.html",
    "/wishes": "wishes.html",
    "/doodle-board": "doodle-board.html",
    "/xhs-lite": "xhs-lite.html",
    "/xhs-lite-logs": "xhs-lite-logs.html",
    "/health": "health.html",
    "/kitchen": "kitchen.html",
    "/music-box": "music-box.html",
    "/static/composition-player.html": "composition-player.html",
    "/hug": "hug.html",
    "/pet": "pet.html",
}


def _iter_client_assets():
    static_dir = BASE_DIR / "static"
    lounge = BASE_DIR / "entertainment" / "lobby.html"
    lounge = lounge if lounge.is_file() else static_dir / "playground.html"
    if lounge.is_file():
        yield "/playground", lounge, "document"
    pool = BASE_DIR / "billiards" / "static"
    if _BILLIARDS_ENABLED and (pool / "index.html").is_file():
        yield "/billiards", pool / "index.html", "document"
    for route, filename in _DOCUMENT_ROUTES.items():
        path = static_dir / filename
        if path.is_file():
            yield route, path, "document"
    for path in static_dir.rglob("*"):
        if path.is_file() and path.suffix.lower() in {".js", ".css", ".json"}:
            yield "/static/" + path.relative_to(static_dir).as_posix(), path, "frontend"
        elif (path.is_file() and path.relative_to(static_dir).as_posix().startswith("vendor/strudel-1.3.0/samples/")
              and path.suffix.lower() in {".mp3", ".wav"}):
            # Audio is retained on first use, without staging the whole bank
            # before Android can activate the updated frontend.
            yield "/static/" + path.relative_to(static_dir).as_posix(), path, "audio"

    for directory, prefix in ((BASE_DIR / "entertainment", "/entertainment-assets/"),
                              (pool, "/billiards-assets/")):
        if directory == pool and not _BILLIARDS_ENABLED:
            continue
        for path in directory.rglob("*"):
            if not path.is_file():
                continue
            relative = path.relative_to(directory)
            if "tests" in relative.parts or path.suffix.lower() in {".html", ".htm"}:
                continue
            category = "frontend" if path.suffix.lower() in {".js", ".css", ".json"} else "visual"
            yield prefix + relative.as_posix(), path, category

    # Wallpaper videos and user-authored HTML story pages remain excluded.
    # App-owned navigable documents above are versioned explicitly by route.
    for path in PUBLIC_DIR.rglob("*"):
        if not path.is_file() or path.suffix.lower() in {".html", ".htm"}:
            continue
        relative = path.relative_to(PUBLIC_DIR).as_posix()
        if relative.startswith(("wallpaper/", "Aion登录界面/")):
            continue
        yield "/public/" + relative, path, "visual"


def _signature(items) -> tuple[tuple[str, int, int], ...]:
    return tuple(
        (url_path, stat.st_size, stat.st_mtime_ns)
        for url_path, file_path, _category in items
        for stat in (file_path.stat(),)
    )


def get_client_asset_manifest() -> dict:
    """Return a stable, content-addressed manifest without rehashing unchanged files."""
    global _CACHED_SIGNATURE, _CACHED_MANIFEST

    items = sorted(_iter_client_assets(), key=lambda item: item[0])
    signature = _signature(items)
    with _LOCK:
        if signature == _CACHED_SIGNATURE and _CACHED_MANIFEST is not None:
            return _CACHED_MANIFEST

        files = {}
        version_seed = []
        for url_path, file_path, category in items:
            digest = hashlib.sha256(file_path.read_bytes()).hexdigest()
            size = file_path.stat().st_size
            files[url_path] = {
                "sha256": digest,
                "size": size,
                "content_type": mimetypes.guess_type(file_path.name)[0]
                or "application/octet-stream",
                "category": category,
            }
            version_seed.append(f"{url_path}:{digest}:{size}")

        version = hashlib.sha256(
            json.dumps(version_seed, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:20]
        _CACHED_SIGNATURE = signature
        _CACHED_MANIFEST = {
            "schema": 2,
            "version": version,
            "files": files,
        }
        return _CACHED_MANIFEST
