import json
import os
import random
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse


CAMERAS = [camera.strip() for camera in os.getenv("CAMERA_IDS", "lobby,warehouse,parking").split(",") if camera.strip()]
ALERT_PROBABILITY = float(os.getenv("ALERT_PROBABILITY", "0.35"))
HOST = "0.0.0.0"
PORT = 8080
EVENT_QUEUE: list[dict] = []
LATEST_EVENTS: dict[str, dict] = {}

ZONES = {
    "lobby": ["entrance", "reception", "waiting-area"],
    "warehouse": ["gate-a", "rack-12", "loading-dock"],
    "parking": ["boom-gate", "lane-1", "lane-2"],
}
EVENT_TYPES = [
    "person_detected",
    "vehicle_detected",
    "intrusion_detected",
    "ppe_violation",
    "loitering",
    "crowd_density_high",
]


def snapshot_url(camera_id: str) -> str:
    version = int(datetime.now(timezone.utc).timestamp() * 1000)
    return f"http://localhost:8090/{camera_id}.jpg?v={version}"


def build_event(overrides: dict | None = None) -> dict:
    camera_id = random.choice(CAMERAS)
    event_type = random.choice(EVENT_TYPES)
    zone = random.choice(ZONES.get(camera_id, ["default-zone"]))
    alert = random.random() < ALERT_PROBABILITY
    confidence = round(random.uniform(0.72, 0.99), 2)
    latency_ms = random.randint(140, 950)
    frame_fps = round(random.uniform(12.0, 28.0), 1)
    object_count = random.randint(1, 6)
    severity = "critical" if event_type in {"intrusion_detected", "ppe_violation"} and alert else "warning" if alert else "info"
    status = "alert" if alert else "normal"

    event = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "camera_id": camera_id,
        "zone": zone,
        "event_type": event_type,
        "severity": severity,
        "status": status,
        "confidence": confidence,
        "object_count": object_count,
        "latency_ms": latency_ms,
        "frame_fps": frame_fps,
        "message": f"{camera_id} detected {event_type} in {zone}",
        "image_url": snapshot_url(camera_id),
    }
    if overrides:
        event.update(overrides)
        event["message"] = overrides.get("message", f"{event['camera_id']} detected {event['event_type']} in {event['zone']}")
        event["image_url"] = overrides.get("image_url", snapshot_url(event["camera_id"]))
    LATEST_EVENTS[event["camera_id"]] = event
    return event


class Handler(BaseHTTPRequestHandler):
    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/health":
            self._send_json(200, {"status": "ok"})
            return
        if path == "/latest":
            self._send_json(
                200,
                {
                    "cameras": {
                        camera_id: LATEST_EVENTS.get(
                            camera_id,
                            {
                                "camera_id": camera_id,
                                "image_url": snapshot_url(camera_id),
                                "timestamp": datetime.now(timezone.utc).isoformat(),
                                "status": "idle",
                                "message": "no event yet",
                            },
                        )
                        for camera_id in CAMERAS
                    }
                },
            )
            return
        if path.startswith("/latest/"):
            camera_id = path.rsplit("/", 1)[-1]
            if camera_id not in CAMERAS:
                self._send_json(404, {"error": "camera not found"})
                return
            payload = dict(
                LATEST_EVENTS.get(
                    camera_id,
                    {
                        "camera_id": camera_id,
                        "image_url": snapshot_url(camera_id),
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "status": "idle",
                        "message": "no event yet",
                    },
                )
            )
            payload["image_url"] = snapshot_url(camera_id)
            self._send_json(200, payload)
            return
        if path == "/events/next":
            if EVENT_QUEUE:
                self._send_json(200, EVENT_QUEUE.pop(0))
                return
            self._send_json(200, build_event())
            return
        if path == "/events/random":
            self._send_json(200, build_event())
            return
        self._send_json(404, {"error": "not found"})

    def do_POST(self) -> None:
        if self.path != "/events/custom":
            self._send_json(404, {"error": "not found"})
            return

        content_length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(content_length).decode("utf-8") if content_length else "{}"
        try:
            overrides = json.loads(raw)
        except json.JSONDecodeError:
            self._send_json(400, {"error": "invalid json"})
            return

        event = build_event(overrides)
        EVENT_QUEUE.append(event)
        self._send_json(200, {"queued": True, "event": event, "queue_size": len(EVENT_QUEUE)})

    def log_message(self, format: str, *args) -> None:
        return


if __name__ == "__main__":
    HTTPServer((HOST, PORT), Handler).serve_forever()
