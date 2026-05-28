import os
import shutil
import threading
import time
import base64
import json
import re
from html import escape
from io import BytesIO
from functools import partial
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse
from urllib.request import Request, urlopen

import cv2
from PIL import Image, ImageDraw


CAMERAS = [camera.strip() for camera in os.getenv("CAMERA_IDS", "lobby,warehouse,parking").split(",") if camera.strip()]
SNAPSHOT_INTERVAL = float(os.getenv("SNAPSHOT_INTERVAL_SECONDS", "5"))
HTTP_PORT = int(os.getenv("HTTP_PORT", "8090"))
SNAPSHOT_DIR = Path("/data/snapshots")
SAMPLE_DIR = Path("/app/sample_photos")
VIDEO_ROOT = Path(os.getenv("VIDEO_ROOT", "/workspace"))
URL_TIMEOUT_SECONDS = float(os.getenv("PHOTO_URL_TIMEOUT_SECONDS", "20"))
PHOTO_FOLDER_REFRESH_SECONDS = float(os.getenv("PHOTO_FOLDER_REFRESH_SECONDS", "30"))
STATE_LOCK = threading.Lock()
CAMERA_STATE: dict[str, dict] = {}
HISTORY_LOCK = threading.Lock()
CAMERA_HISTORY: dict[str, dict[str, dict]] = {}
FOLDER_CACHE_LOCK = threading.Lock()
FOLDER_URL_CACHE: dict[str, dict] = {}


class NoCacheHandler(SimpleHTTPRequestHandler):
    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/status":
            self._send_json(
                200,
                {
                    "cameras": {
                        camera_id: snapshot_state(camera_id)
                        for camera_id in CAMERAS
                    }
                },
            )
            return
        if path == "/status-list":
            self._send_json(
                200,
                {
                    "items": [
                        snapshot_state(camera_id)
                        for camera_id in CAMERAS
                    ]
                },
            )
            return
        if path.startswith("/status/"):
            camera_id = path.rsplit("/", 1)[-1]
            if camera_id not in CAMERAS:
                self._send_json(404, {"error": "camera not found"})
                return
            self._send_json(200, snapshot_state(camera_id))
            return
        if path.startswith("/history/"):
            camera_id = path.rsplit("/", 1)[-1]
            if camera_id not in CAMERAS:
                self._send_json(404, {"error": "camera not found"})
                return
            self._send_json(200, {"camera_id": camera_id, "items": history_items(camera_id)})
            return
        if path.startswith("/history-item/"):
            camera_id = path.rsplit("/", 1)[-1]
            if camera_id not in CAMERAS:
                self._send_json(404, {"error": "camera not found"})
                return
            params = parse_qs(urlparse(self.path).query)
            source_url = params.get("src", [""])[0]
            self._send_json(200, history_item_payload(camera_id, source_url, mark_opened=bool(source_url)))
            return
        if path.startswith("/history-view/"):
            camera_id = path.rsplit("/", 1)[-1]
            if camera_id not in CAMERAS:
                self.send_error(404, "camera not found")
                return
            self._send_html(200, render_history_page(camera_id))
            return
        if path.startswith("/history-image/"):
            camera_id = path.rsplit("/", 1)[-1]
            if camera_id not in CAMERAS:
                self.send_error(404, "camera not found")
                return
            params = parse_qs(urlparse(self.path).query)
            source_url = params.get("src", [""])[0]
            if not source_url:
                self.send_error(400, "missing src")
                return
            image_bytes = fetch_image_bytes(unquote(source_url))
            if image_bytes is None:
                self.send_error(404, "image not available")
                return
            self._send_image(200, image_bytes)
            return
        if path.startswith("/history-open/"):
            camera_id = path.rsplit("/", 1)[-1]
            if camera_id not in CAMERAS:
                self.send_error(404, "camera not found")
                return
            params = parse_qs(urlparse(self.path).query)
            source_url = params.get("src", [""])[0]
            if not source_url:
                self.send_error(400, "missing src")
                return
            mark_history_opened(camera_id, source_url)
            self.send_response(302)
            self.send_header("Location", f"/history-image/{camera_id}?src={quote(unquote(source_url), safe='')}")
            self.end_headers()
            return

        if path.endswith(".jpg"):
            camera_id = Path(path).stem
            if camera_id in CAMERAS:
                mark_viewed(camera_id)

        super().do_GET()

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, status: int, body: str) -> None:
        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _send_image(self, status: int, payload: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        super().end_headers()


def rtsp_url(camera_id: str) -> str:
    return os.getenv(f"RTSP_URL_{camera_id.upper()}", "").strip()


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def ensure_state(camera_id: str) -> dict:
    with STATE_LOCK:
        state = CAMERA_STATE.setdefault(
            camera_id,
            {
                "camera_id": camera_id,
                "view_count": 0,
                "viewed": False,
                "last_viewed_at": None,
                "last_source": None,
                "last_updated_at": None,
                "source_kind": "placeholder",
            },
        )
        return dict(state)


def update_state(camera_id: str, **changes: object) -> None:
    with STATE_LOCK:
        state = CAMERA_STATE.setdefault(
            camera_id,
            {
                "camera_id": camera_id,
                "view_count": 0,
                "viewed": False,
                "last_viewed_at": None,
                "last_source": None,
                "last_updated_at": None,
                "source_kind": "placeholder",
            },
        )
        state.update(changes)


def mark_viewed(camera_id: str) -> None:
    with STATE_LOCK:
        state = CAMERA_STATE.setdefault(
            camera_id,
            {
                "camera_id": camera_id,
                "view_count": 0,
                "viewed": False,
                "last_viewed_at": None,
                "last_source": None,
                "last_updated_at": None,
                "source_kind": "placeholder",
            },
        )
        state["view_count"] = int(state.get("view_count", 0)) + 1
        state["viewed"] = True
        state["last_viewed_at"] = now_iso()


def snapshot_state(camera_id: str) -> dict:
    state = ensure_state(camera_id)
    snapshot_path = SNAPSHOT_DIR / f"{camera_id}.jpg"
    state["snapshot_url"] = f"http://localhost:{HTTP_PORT}/{camera_id}.jpg?v={int(time.time() * 1000)}"
    state["snapshot_exists"] = snapshot_path.exists()
    items = history_items(camera_id)
    state["history_count"] = len(items)
    state["opened_history_count"] = sum(1 for item in items if item.get("opened"))
    state["history_url"] = f"http://localhost:{HTTP_PORT}/history-view/{camera_id}"
    return state


def record_history(camera_id: str, source_url: str) -> None:
    with HISTORY_LOCK:
        camera_history = CAMERA_HISTORY.setdefault(camera_id, {})
        entry = camera_history.setdefault(
            source_url,
            {
                "source_url": source_url,
                "opened": False,
                "open_count": 0,
                "show_count": 0,
                "first_shown_at": now_iso(),
                "last_shown_at": None,
                "last_opened_at": None,
            },
        )
        entry["show_count"] = int(entry.get("show_count", 0)) + 1
        entry["last_shown_at"] = now_iso()


def history_items(camera_id: str) -> list[dict]:
    with HISTORY_LOCK:
        camera_history = CAMERA_HISTORY.get(camera_id, {})
        items = [dict(item) for item in camera_history.values()]
    for item in items:
        source_url = str(item.get("source_url", ""))
        item["source_key"] = quote(source_url, safe="")
        item["source_label"] = source_label(source_url)
        item["image_url"] = f"http://localhost:{HTTP_PORT}/history-image/{camera_id}?src={quote(source_url, safe='')}"
    items.sort(key=lambda item: item.get("last_shown_at") or "", reverse=True)
    return items


def mark_history_opened(camera_id: str, source_url: str) -> None:
    decoded_url = unquote(source_url)
    with HISTORY_LOCK:
        camera_history = CAMERA_HISTORY.setdefault(camera_id, {})
        entry = camera_history.setdefault(
            decoded_url,
            {
                "source_url": decoded_url,
                "opened": False,
                "open_count": 0,
                "show_count": 0,
                "first_shown_at": now_iso(),
                "last_shown_at": None,
                "last_opened_at": None,
            },
        )
        if not bool(entry.get("opened")):
            entry["opened"] = True
            entry["open_count"] = int(entry.get("open_count", 0)) + 1
            entry["last_opened_at"] = now_iso()


def source_label(source_url: str) -> str:
    normalized = normalize_google_drive_url(source_url)
    file_id = parse_qs(urlparse(normalized).query).get("id", [""])[0]
    if file_id:
        return file_id
    return Path(urlparse(normalized).path).name or normalized


def render_history_page(camera_id: str) -> str:
    items = history_items(camera_id)
    rows = []
    for item in items:
        source_url = str(item.get("source_url", ""))
        opened = bool(item.get("opened"))
        badge = "Opened" if opened else "Not Opened"
        badge_class = "opened" if opened else "not-opened"
        redirect = f"/history-open/{camera_id}?src={quote(source_url, safe='')}"
        rows.append(
            f"""
            <details class="item" {'open' if not opened else ''}>
              <summary>
                <span class="url">{escape(source_url)}</span>
                <span class="badge {badge_class}">{badge}</span>
              </summary>
              <div class="meta">
                <div>Shown: {int(item.get("show_count", 0))}x</div>
                <div>First shown: {escape(str(item.get("first_shown_at") or '-'))}</div>
                <div>Last shown: {escape(str(item.get("last_shown_at") or '-'))}</div>
                <div>Opened: {int(item.get("open_count", 0))}x</div>
                <div>Last opened: {escape(str(item.get("last_opened_at") or '-'))}</div>
              </div>
              <a class="open-link" href="{escape(redirect)}" target="_blank" rel="noreferrer">Open Photo</a>
            </details>
            """
        )

    if not rows:
        rows.append('<div class="empty">No photo history yet.</div>')

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{escape(camera_id.title())} Photo History</title>
  <style>
    body {{ font-family: Arial, sans-serif; background:#0f172a; color:#e2e8f0; margin:0; padding:24px; }}
    h1 {{ margin:0 0 8px; font-size:24px; }}
    p {{ margin:0 0 20px; color:#94a3b8; }}
    .item {{ border:1px solid #334155; border-radius:10px; margin-bottom:12px; background:#111827; }}
    .item summary {{ cursor:pointer; padding:14px 16px; display:flex; gap:12px; align-items:center; justify-content:space-between; }}
    .url {{ word-break:break-all; max-width:80%; }}
    .badge {{ border-radius:999px; padding:4px 10px; font-size:12px; }}
    .opened {{ background:#14532d; color:#bbf7d0; }}
    .not-opened {{ background:#7c2d12; color:#fed7aa; }}
    .meta {{ padding:0 16px 12px; color:#cbd5e1; display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:8px; }}
    .open-link {{ display:inline-block; margin:0 16px 16px; color:#93c5fd; }}
    .empty {{ padding:16px; border:1px dashed #475569; border-radius:10px; }}
  </style>
</head>
<body>
  <h1>{escape(camera_id.title())} Photo History</h1>
  <p>Click a row to expand the dropdown and open a photo. Opened items are marked.</p>
  {''.join(rows)}
</body>
</html>"""


def active_sources(exclude_camera_id: str) -> set[str]:
    with STATE_LOCK:
        return {
            str(state.get("last_source"))
            for camera_id, state in CAMERA_STATE.items()
            if camera_id != exclude_camera_id and state.get("source_kind") == "url" and state.get("last_source")
        }


def video_file(camera_id: str) -> Path | None:
    raw = os.getenv(f"VIDEO_FILE_{camera_id.upper()}", "").strip()
    if not raw:
        raw = os.getenv("VIDEO_FILE_DEFAULT", "").strip()
    if not raw:
        return None

    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = VIDEO_ROOT / candidate
    return candidate if candidate.exists() else None


def photo_url_sequence(camera_id: str) -> list[str]:
    raw = os.getenv(f"PHOTO_URLS_{camera_id.upper()}", "").strip()
    if not raw:
        raw = os.getenv("PHOTO_URLS_DEFAULT", "").strip()
    if not raw:
        return []
    return [item.strip() for item in raw.split("|") if item.strip()]


def photo_folder_url(camera_id: str) -> str:
    raw = os.getenv(f"PHOTO_FOLDER_URL_{camera_id.upper()}", "").strip()
    if not raw:
        raw = os.getenv("PHOTO_FOLDER_URL_DEFAULT", "").strip()
    return raw


def photo_file(camera_id: str) -> Path | None:
    raw = os.getenv(f"PHOTO_FILE_{camera_id.upper()}", "").strip()
    if not raw:
        raw = os.getenv("PHOTO_FILE_DEFAULT", "").strip()
    if not raw:
        return None

    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = VIDEO_ROOT / candidate
    return candidate if candidate.exists() else None


def normalize_google_drive_url(url: str) -> str:
    if "drive.google.com" not in url:
        return url

    parsed = urlparse(url)
    query_id = parse_qs(parsed.query).get("id", [None])[0]
    if query_id:
        return f"https://drive.google.com/uc?export=download&id={query_id}"

    match = re.search(r"/file/d/([^/]+)", parsed.path)
    if match:
        return f"https://drive.google.com/uc?export=download&id={match.group(1)}"

    return url


def google_drive_folder_id(url: str) -> str | None:
    match = re.search(r"/folders/([^/?]+)", url)
    return match.group(1) if match else None


def extract_google_drive_file_urls(folder_url: str) -> list[str]:
    request = Request(folder_url, headers={"User-Agent": "Mozilla/5.0"})
    with urlopen(request, timeout=URL_TIMEOUT_SECONDS) as response:
        html = response.read().decode("utf-8", errors="ignore")

    folder_id = google_drive_folder_id(folder_url)
    seen: set[str] = set()
    file_urls: list[str] = []

    for match in re.finditer(r"(?<![A-Za-z0-9_-])(1[0-9A-Za-z_-]{32})(?![A-Za-z0-9_-])", html):
        file_id = match.group(1)
        if file_id == folder_id or file_id in seen:
            continue
        seen.add(file_id)
        file_urls.append(f"https://drive.google.com/uc?export=download&id={file_id}")

    return file_urls


def photo_urls_for_camera(camera_id: str) -> list[str]:
    folder_url = photo_folder_url(camera_id)
    if folder_url:
        cache_key = folder_url
        now = time.time()
        with FOLDER_CACHE_LOCK:
            cached = FOLDER_URL_CACHE.get(cache_key)
            if cached and now - float(cached.get("fetched_at", 0.0)) < PHOTO_FOLDER_REFRESH_SECONDS:
                return list(cached.get("urls", []))

        try:
            urls = extract_google_drive_file_urls(folder_url)
        except Exception:
            urls = []

        with FOLDER_CACHE_LOCK:
            previous = FOLDER_URL_CACHE.get(cache_key, {})
            if urls:
                FOLDER_URL_CACHE[cache_key] = {"fetched_at": now, "urls": urls}
                return list(urls)
            if previous.get("urls"):
                previous["fetched_at"] = now
                FOLDER_URL_CACHE[cache_key] = previous
                return list(previous["urls"])
        return []

    return photo_url_sequence(camera_id)


def mark_folder_url_invalid(camera_id: str, source_url: str) -> None:
    folder_url = photo_folder_url(camera_id)
    if not folder_url:
        return
    with FOLDER_CACHE_LOCK:
        cached = FOLDER_URL_CACHE.get(folder_url)
        if not cached:
            return
        urls = [url for url in cached.get("urls", []) if url != source_url]
        cached["urls"] = urls
        FOLDER_URL_CACHE[folder_url] = cached


def camera_index(camera_id: str) -> int:
    return CAMERAS.index(camera_id) if camera_id in CAMERAS else 0


def current_rotation_slot() -> int:
    interval = SNAPSHOT_INTERVAL if SNAPSHOT_INTERVAL > 0 else 1.0
    return int(time.time() / interval)


def photo_sequence(camera_id: str) -> list[Path]:
    raw = os.getenv(f"PHOTO_FILES_{camera_id.upper()}", "").strip()
    if not raw:
        raw = os.getenv("PHOTO_FILES_DEFAULT", "").strip()
    if not raw:
        single = photo_file(camera_id)
        return [single] if single else []

    results: list[Path] = []
    for part in raw.split("|"):
        item = part.strip()
        if not item:
            continue
        candidate = Path(item)
        if not candidate.is_absolute():
            candidate = VIDEO_ROOT / candidate
        if candidate.exists():
            results.append(candidate)
    return results


def sample_photo(camera_id: str) -> Path | None:
    candidate = SAMPLE_DIR / f"{camera_id}.jpg"
    return candidate if candidate.exists() else None


def write_photo_source(camera_id: str, source_file: Path) -> bool:
    suffix = source_file.suffix.lower()
    target = SNAPSHOT_DIR / f"{camera_id}.jpg"

    try:
        if suffix in {".jpg", ".jpeg", ".png", ".bmp", ".webp"}:
            image = Image.open(source_file).convert("RGB")
            image.save(target, quality=92)
            return True

        if suffix == ".txt":
            payload = source_file.read_text(encoding="utf-8").strip()
            if "," in payload and payload.startswith("data:image"):
                payload = payload.split(",", 1)[1]
            image_bytes = base64.b64decode(payload)
            image = Image.open(BytesIO(image_bytes)).convert("RGB")
            image.save(target, quality=92)
            return True
    except Exception:
        return False

    return False


def write_photo_url(camera_id: str, source_url: str) -> bool:
    target = SNAPSHOT_DIR / f"{camera_id}.jpg"
    try:
        payload = fetch_image_bytes(source_url)
        if payload is None:
            return False
        image = Image.open(BytesIO(payload)).convert("RGB")
        image.save(target, quality=92)
        return True
    except Exception:
        return False


def fetch_image_bytes(source_url: str) -> bytes | None:
    try:
        request = Request(normalize_google_drive_url(source_url), headers={"User-Agent": "Mozilla/5.0"})
        with urlopen(request, timeout=URL_TIMEOUT_SECONDS) as response:
            payload = response.read()

        # Some public sources, including the provided Google Drive files,
        # expose JPEG data as plain-text base64 instead of raw image bytes.
        if payload.startswith(b"data:image"):
            payload = payload.split(b",", 1)[1]
        elif payload[:8].decode("ascii", errors="ignore").startswith("/9j/"):
            payload = payload.strip()

        if payload[:8].decode("ascii", errors="ignore").startswith("/9j/"):
            payload = base64.b64decode(payload)

        Image.open(BytesIO(payload)).verify()
        return payload
    except Exception:
        return None


def history_item_payload(camera_id: str, source_url: str | None = None, mark_opened: bool = False) -> dict:
    selected_url = unquote(source_url) if source_url else ""
    if not selected_url:
        state = ensure_state(camera_id)
        selected_url = str(state.get("last_source") or "")

    if mark_opened and selected_url:
        mark_history_opened(camera_id, selected_url)

    selected_item = None
    for item in history_items(camera_id):
        if item.get("source_url") == selected_url:
            selected_item = item
            break

    if selected_item is None and selected_url:
        selected_item = {
            "source_url": selected_url,
            "source_key": quote(selected_url, safe=""),
            "source_label": source_label(selected_url),
            "image_url": f"http://localhost:{HTTP_PORT}/history-image/{camera_id}?src={quote(selected_url, safe='')}",
            "opened": False,
            "open_count": 0,
            "show_count": 0,
            "first_shown_at": None,
            "last_shown_at": None,
            "last_opened_at": None,
        }

    return {
        "camera_id": camera_id,
        "selected": selected_item or {},
        "image_url": str((selected_item or {}).get("image_url") or ""),
    }


def render_placeholder(camera_id: str, status: str) -> None:
    sample = sample_photo(camera_id)
    if sample:
        image = Image.open(sample).convert("RGB")
    else:
        image = Image.new("RGB", (1280, 720), "#0b1220")
    draw = ImageDraw.Draw(image)
    accent = "#ef4444" if status == "NO SIGNAL" else "#60a5fa"
    draw.rounded_rectangle((36, 36, 1244, 684), radius=26, outline=accent, width=6)
    draw.rounded_rectangle((54, 54, 620, 220), radius=22, fill=(2, 6, 23, 210))
    draw.text((82, 86), f"CAMERA {camera_id.upper()}", fill="white")
    draw.text((82, 138), status, fill=accent)
    draw.text((82, 168), "Set RTSP_URL_<CAMERA> in docker-compose.yml", fill="#cbd5e1")
    draw.text((82, 198), f"Last update: {time.strftime('%Y-%m-%d %H:%M:%S')}", fill="#94a3b8")
    image.save(SNAPSHOT_DIR / f"{camera_id}.jpg", quality=92)
    update_state(
        camera_id,
        last_source=status,
        last_updated_at=now_iso(),
        source_kind="placeholder",
    )


def seed_sample_photo(camera_id: str) -> None:
    sample = sample_photo(camera_id)
    if sample:
        shutil.copyfile(sample, SNAPSHOT_DIR / f"{camera_id}.jpg")


def capture_loop(camera_id: str) -> None:
    photo_index = camera_index(camera_id)
    while True:
        source_urls = photo_urls_for_camera(camera_id)
        if source_urls:
            wrote_photo = False
            start_index = (current_rotation_slot() + camera_index(camera_id)) % len(source_urls)
            ordered_urls = [source_urls[(start_index + attempt) % len(source_urls)] for attempt in range(len(source_urls))]
            occupied = active_sources(camera_id)
            preferred_urls = [url for url in ordered_urls if url not in occupied]
            candidate_urls = preferred_urls or ordered_urls
            for source_url in candidate_urls:
                if not write_photo_url(camera_id, source_url):
                    mark_folder_url_invalid(camera_id, source_url)
                    continue
                update_state(
                    camera_id,
                    last_source=source_url,
                    last_updated_at=now_iso(),
                    source_kind="url",
                )
                record_history(camera_id, source_url)
                wrote_photo = True
                break
            if not wrote_photo:
                render_placeholder(camera_id, "PHOTO URL FAILED")
            time.sleep(SNAPSHOT_INTERVAL)
            continue

        source_photos = photo_sequence(camera_id)
        if source_photos:
            source_photo = source_photos[photo_index % len(source_photos)]
            photo_index += 1
            if not write_photo_source(camera_id, source_photo):
                render_placeholder(camera_id, "PHOTO READ FAILED")
            else:
                update_state(
                    camera_id,
                    last_source=str(source_photo),
                    last_updated_at=now_iso(),
                    source_kind="file",
                )
            time.sleep(SNAPSHOT_INTERVAL)
            continue

        source_file = video_file(camera_id)
        if source_file:
            capture = cv2.VideoCapture(str(source_file), cv2.CAP_FFMPEG)
            frame_count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)

            if frame_count > 1 and fps > 0:
                duration_seconds = max(frame_count / fps, 1.0)
                offset_ms = int((time.time() % duration_seconds) * 1000)
                capture.set(cv2.CAP_PROP_POS_MSEC, offset_ms)

            ok, frame = capture.read()
            if (not ok or frame is None) and frame_count > 0:
                capture.set(cv2.CAP_PROP_POS_FRAMES, 0)
                ok, frame = capture.read()
            capture.release()

            if ok and frame is not None:
                cv2.imwrite(str(SNAPSHOT_DIR / f"{camera_id}.jpg"), frame)
                update_state(
                    camera_id,
                    last_source=str(source_file),
                    last_updated_at=now_iso(),
                    source_kind="video",
                )
            else:
                render_placeholder(camera_id, "VIDEO READ FAILED")
            time.sleep(SNAPSHOT_INTERVAL)
            continue

        source = rtsp_url(camera_id)
        if not source:
            render_placeholder(camera_id, "NO SIGNAL")
            time.sleep(SNAPSHOT_INTERVAL)
            continue

        capture = cv2.VideoCapture(source, cv2.CAP_FFMPEG)
        ok, frame = capture.read()
        capture.release()

        if ok and frame is not None:
            cv2.imwrite(str(SNAPSHOT_DIR / f"{camera_id}.jpg"), frame)
            update_state(
                camera_id,
                last_source=source,
                last_updated_at=now_iso(),
                source_kind="rtsp",
            )
        else:
            render_placeholder(camera_id, "CAPTURE FAILED")
        time.sleep(SNAPSHOT_INTERVAL)


def main() -> None:
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)

    for camera_id in CAMERAS:
        render_placeholder(camera_id, "STARTING")
        thread = threading.Thread(target=capture_loop, args=(camera_id,), daemon=True)
        thread.start()

    handler = partial(NoCacheHandler, directory=str(SNAPSHOT_DIR))
    server = ThreadingHTTPServer(("0.0.0.0", HTTP_PORT), handler)
    server.serve_forever()


if __name__ == "__main__":
    main()
