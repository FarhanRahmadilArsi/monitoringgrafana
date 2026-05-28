FROM python:3.12-slim

WORKDIR /app

RUN pip install --no-cache-dir paho-mqtt==2.1.0

COPY poller.py /app/poller.py

CMD ["python", "/app/poller.py"]
