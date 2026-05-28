# AI CCTV Monitoring dengan Docker, Grafana, dan Loki

Stack ini menyiapkan monitoring AI CCTV berbasis API dummy lalu diteruskan ke log:

- `dummy-api`: API dummy yang mengeluarkan event CCTV JSON.
- `cctv-ai`: polling event dari API dummy lalu menulisnya ke log.
- `promtail`: membaca log event dari volume bersama.
- `loki`: menyimpan dan mengindeks log.
- `grafana`: menampilkan dashboard monitoring siap pakai.

## Jalankan

```bash
docker compose up --build -d
```

Setelah container aktif:

- Grafana: http://localhost:3000
- Username: `admin`
- Password: `admin`
- Loki API: http://localhost:3100
- Dummy API: http://localhost:8080
- Snapshot Server: http://localhost:8090
- Mosquitto MQTT: `tcp://localhost:1883`
- Mosquitto WebSocket: `ws://localhost:9001`

Dashboard `AI CCTV Monitoring` akan otomatis muncul di folder `AI CCTV`.

Grafana juga akan memasang plugin berikut saat startup:

- `grafana-mqtt-datasource`
- `volkovlabs-image-panel` (Business Media)

## Data yang dimonitor

Dummy API menghasilkan event seperti:

- `camera_id`
- `zone`
- `event_type`
- `severity`
- `status`
- `confidence`
- `latency_ms`
- `frame_fps`
- `object_count`

Contoh event:

```json
{
  "timestamp": "2026-04-14T01:23:45.000000+00:00",
  "camera_id": "lobby",
  "zone": "entrance",
  "event_type": "intrusion_detected",
  "severity": "critical",
  "status": "alert",
  "confidence": 0.96,
  "object_count": 2,
  "latency_ms": 412,
  "frame_fps": 21.5,
  "message": "lobby detected intrusion_detected in entrance"
}
```

## Panel dashboard

- jumlah `critical alert` 5 menit terakhir
- rata-rata `inference latency`
- rata-rata `confidence`
- komposisi `event_type`
- tren alert per kamera
- tren `processing FPS`
- live log event CCTV AI

## Test dummy API

1. Jalankan stack:

```bash
docker compose up --build -d
```

2. Test health API:

```bash
curl http://localhost:8080/health
```

3. Ambil event random:

```bash
curl http://localhost:8080/events/random
```

4. Kirim event custom untuk simulasi alert dan antrekan event ke poller:

```bash
curl -X POST http://localhost:8080/events/custom ^
  -H "Content-Type: application/json" ^
  -d "{\"camera_id\":\"lobby\",\"zone\":\"entrance\",\"event_type\":\"intrusion_detected\",\"severity\":\"critical\",\"status\":\"alert\",\"confidence\":0.98,\"object_count\":1,\"latency_ms\":180,\"frame_fps\":24.5,\"message\":\"manual intrusion test\"}"
```

5. Tunggu sekitar 3-5 detik, lalu cek event antrean berikutnya:

```bash
curl http://localhost:8080/events/next
```

6. Lihat log yang sudah ditulis poller:

```bash
docker compose logs cctv-ai --tail 10
```

7. Buka Grafana di `http://localhost:3000` dan cek dashboard `AI CCTV Monitoring`.

## MQTT dan Business Media

Event CCTV sekarang juga dipublish ke Mosquitto:

- broker MQTT: `localhost:1883`
- topic semua event: `cctv/events/all`
- topic per kamera: `cctv/events/<camera_id>`

Datasource MQTT diprovision otomatis di Grafana dengan nama `MQTT`.

Plugin Business Media yang terpasang:

- plugin ID: `volkovlabs-image-panel`

Dashboard juga sudah memakai plugin Business Media untuk panel:

- `Business Media Lobby`
- `Business Media Warehouse`
- `Business Media Parking`
- `MQTT Live Feed`

Untuk uji cepat:

1. buka `http://localhost:3000`
2. login `admin / admin`
3. buka dashboard `AI CCTV Monitoring`
4. cek tiga panel Business Media menampilkan snapshot dari:
   - `http://localhost:8090/lobby.jpg`
   - `http://localhost:8090/warehouse.jpg`
   - `http://localhost:8090/parking.jpg`
5. cek panel `MQTT Live Feed` untuk subscription realtime ke topic `cctv/events/all`

Referensi yang saya pakai:

- Grafana Docker memakai `GF_PLUGINS_PREINSTALL`/`GF_PLUGINS_PREINSTALL_SYNC` untuk instal plugin saat startup: https://grafana.com/docs/grafana/latest/setup-grafana/installation/docker/
- Business Media plugin ID resmi: `volkovlabs-image-panel` di Grafana catalog: https://grafana.com/grafana/plugins/volkovlabs-image-panel/
- MQTT datasource resmi Grafana: https://grafana.com/docs/plugins/grafana-mqtt-datasource/latest/

## Test end-to-end paling mudah

1. Ubah sementara `ALERT_PROBABILITY` di service `dummy-api` menjadi `1.0`.
2. Jalankan ulang:

```bash
docker compose up --build -d
```

3. Tunggu 10-20 detik lalu refresh dashboard Grafana.

## Snapshot RTSP Asli

Untuk menampilkan frame CCTV asli, isi URL RTSP pada service `snapshotter` di `docker-compose.yml`:

```yml
snapshotter:
  environment:
    RTSP_URL_LOBBY: rtsp://user:password@ip-camera-lobby/stream1
    RTSP_URL_WAREHOUSE: rtsp://user:password@ip-camera-warehouse/stream1
    RTSP_URL_PARKING: rtsp://user:password@ip-camera-parking/stream1
```

Lalu rebuild:

```bash
docker compose up --build -d
```

Hasil snapshot bisa dilihat langsung di:

- `http://localhost:8090/lobby.jpg`
- `http://localhost:8090/warehouse.jpg`
- `http://localhost:8090/parking.jpg`

Kalau RTSP belum diisi atau gagal diakses, service akan menampilkan sample photo dummy dengan overlay status seperti `NO SIGNAL`.

## Kustomisasi cepat

Atur environment di `docker-compose.yml`:

- service `snapshotter`
  - `CAMERA_IDS`
  - `SNAPSHOT_INTERVAL_SECONDS`
  - `RTSP_URL_LOBBY`
  - `RTSP_URL_WAREHOUSE`
  - `RTSP_URL_PARKING`
- service `dummy-api`
  - `CAMERA_IDS`
  - `ALERT_PROBABILITY`
- service `cctv-ai`
  - `API_BASE_URL`
  - `POLL_INTERVAL_SECONDS`

## catatan

 Jika ingin menghubungkan model AI CCTV sungguhan, ganti implementasi `dummy-api` atau arahkan `API_BASE_URL` ke API inference Anda yang mengembalikan JSON event dengan struktur yang sama.

Data di dashboard Anda sekarang datang dari beberapa sumber berbeda:

dummy-api di services/dummy-api/app.py

ini sumber event utama
membuat data dummy seperti camera_id, zone, event_type, severity, confidence, latency_ms, frame_fps, message
endpoint penting:
/events/next
/events/random
/events/custom
/latest/<camera>
cctv-ai poller di services/cctv-ai/poller.py

mengambil event dari dummy-api
lalu:
menulis event ke log
publish event ke MQTT
publish image_url ke topic media
Loki

menerima log event dari cctv-ai lewat Promtail
dipakai untuk panel metrik dan log seperti:
Critical Alerts 5m
Avg Inference Latency
Avg Confidence
Event Composition
Alerts Per Camera
Processing FPS
Live CCTV AI Events
versi stabil dari MQTT Live Feed
MQTT / Mosquitto

menerima event realtime dari cctv-ai
topic contohnya:
cctv/events/all
cctv/events/lobby
cctv/media/lobby
ini dipakai untuk alur realtime, walau render panel live sempat tidak stabil kalau langsung dari datasource MQTT
snapshotter

menyajikan gambar dummy per kamera
URL:
http://localhost:8090/lobby.jpg
http://localhost:8090/warehouse.jpg
http://localhost:8090/parking.jpg
Latest API

berasal dari dummy-api
endpoint /latest/<camera>
dipakai untuk memberi image_url terbaru ke panel Business Media
Jadi singkatnya:

data deteksi: dibuat oleh dummy-api
data realtime: dipublish oleh cctv-ai ke MQTT
data metrik/log dashboard: dibaca dari Loki
data gambar: dari snapshotter
data snapshot terbaru per kamera: dari endpoint /latest/<camera> di dummy-api

