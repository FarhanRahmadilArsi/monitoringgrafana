import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

import paho.mqtt.client as mqtt


API_BASE_URL = os.getenv("API_BASE_URL", "http://dummy-api:8080").rstrip("/")
POLL_INTERVAL = float(os.getenv("POLL_INTERVAL_SECONDS", "3"))
LOG_PATH = Path("/var/log/cctv-ai/events.log")
MQTT_HOST = os.getenv("MQTT_HOST", "mosquitto")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MQTT_TOPIC_PREFIX = os.getenv("MQTT_TOPIC_PREFIX", "cctv/events").strip("/")


def build_mqtt_client() -> mqtt.Client:
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="cctv-ai-poller")
    while True:
        try:
            client.connect(MQTT_HOST, MQTT_PORT, 60)
            client.loop_start()
            return client
        except OSError:
            time.sleep(2)


def publish_event(client: mqtt.Client, event: dict) -> None:
    payload = json.dumps(event, separators=(",", ":"))
    camera_id = event.get("camera_id", "unknown")
    image_url = event.get("image_url", "")
    client.publish(f"{MQTT_TOPIC_PREFIX}/{camera_id}", payload=payload, qos=0, retain=True)
    client.publish(f"{MQTT_TOPIC_PREFIX}/all", payload=payload, qos=0, retain=True)
    if image_url:
        media_topic_prefix = MQTT_TOPIC_PREFIX.replace("/events", "/media")
        client.publish(f"{media_topic_prefix}/{camera_id}", payload=image_url, qos=0, retain=True)


def fetch_event() -> dict:
    with urllib.request.urlopen(f"{API_BASE_URL}/events/next", timeout=10) as response:
        payload = response.read().decode("utf-8")
        return json.loads(payload)


def main() -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    mqtt_client = build_mqtt_client()
    with LOG_PATH.open("a", encoding="utf-8") as handle:
        while True:
            try:
                event = fetch_event()
                line = json.dumps(event, separators=(",", ":"))
                print(line, flush=True)
                handle.write(line + "\n")
                handle.flush()
                publish_event(mqtt_client, event)
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                error_line = json.dumps(
                    {
                        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "camera_id": "system",
                        "zone": "ingestor",
                        "event_type": "api_fetch_error",
                        "severity": "warning",
                        "status": "alert",
                        "confidence": 0.0,
                        "object_count": 0,
                        "latency_ms": 0,
                        "frame_fps": 0.0,
                        "message": f"failed to fetch dummy api event: {exc}",
                    },
                    separators=(",", ":"),
                )
                print(error_line, flush=True)
                handle.write(error_line + "\n")
                handle.flush()
            except OSError as exc:
                error_line = json.dumps(
                    {
                        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "camera_id": "system",
                        "zone": "mqtt",
                        "event_type": "mqtt_publish_error",
                        "severity": "warning",
                        "status": "alert",
                        "confidence": 0.0,
                        "object_count": 0,
                        "latency_ms": 0,
                        "frame_fps": 0.0,
                        "message": f"failed to publish mqtt event: {exc}",
                    },
                    separators=(",", ":"),
                )
                print(error_line, flush=True)
                handle.write(error_line + "\n")
                handle.flush()
            time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    main()
