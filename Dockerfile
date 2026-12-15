FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends adb \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir flask

WORKDIR /app
COPY app.py sms_collector.py db.py mailer.py messages.py ./
COPY templates ./templates

# sms.db is opened relative to the working directory; /data is a volume.
ENV PYTHONUNBUFFERED=1
WORKDIR /data
