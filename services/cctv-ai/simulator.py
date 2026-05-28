import json
import os
import random
import time
from datetime import datetime, timezone
from pathlib import Path


CAMERAS = [camera.strip() for camera in os.getenv("CAMERA_IDS", "lobby,warehouse,parking").split(",") if camera.strip()]
INTERVAL = float(os.getenv("LOG_INTERVAL_SECONDS", "3"))
ALERT_PROBABILITY = float(os.getenv("ALERT_PROBABILITY", "0.35"))
LOG_PATH = Path("/var/log/cctv-ai/events.log")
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


def build_event() -> dict:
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

    return {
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
    }


def main() -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as handle:
        while True:
            event = build_event()
            line = json.dumps(event, separators=(",", ":"))
            print(line, flush=True)
            handle.write(line + "\n")
            handle.flush()
            time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
