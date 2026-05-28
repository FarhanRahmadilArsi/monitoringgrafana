FROM python:3.12-slim

WORKDIR /app

RUN pip install --no-cache-dir opencv-python-headless==4.10.0.84 pillow==10.4.0

COPY app.py /app/app.py
COPY sample_photos /app/sample_photos

CMD ["python", "/app/app.py"]
