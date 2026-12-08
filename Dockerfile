# syntax=docker/dockerfile:1

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Dependencies first: this layer is cached until requirements.txt changes.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
# A default so the image runs on its own; compose mounts the real one over it.
COPY chats.yaml ./chats.yaml

# The service runs unprivileged. /data is created here with the right owner so
# that an empty named volume mounted there inherits it — otherwise Docker would
# create it root-owned and the knowledge base could not be written.
RUN useradd --system --create-home --home-dir /home/app app \
    && mkdir -p /data \
    && chown -R app:app /data /app
USER app

ENV STORAGE_ROOT=/data
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status == 200 else 1)"

# One worker on purpose. The delivery queue, the rate limiter and the job store
# live in the process, and two pollers on one bot token fight over updates —
# adding --workers would break all three. Scale with a shared queue instead.
CMD ["uvicorn", "app.main:app", \
     "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", \
     "--no-server-header"]
