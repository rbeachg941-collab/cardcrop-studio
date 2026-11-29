# Build from the repository root so the shared Real-ESRGAN model in public/models is available:
#   docker build -f engine/Dockerfile -t cardcrop-engine .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    ENGINE_DATA_DIR=/data

RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app/engine
COPY engine/requirements.txt .
RUN pip install -r requirements.txt

COPY engine/ /app/engine/
COPY public/models/realesr-general-x4v3.onnx /app/public/models/realesr-general-x4v3.onnx

RUN useradd --create-home --uid 10001 engine && mkdir -p /data && chown engine /data
USER engine
VOLUME ["/data"]
EXPOSE 8000

# Set ENGINE_WORKERS=0 here and run `python -m cardengine.worker` separately to scale workers independently.
CMD ["uvicorn", "cardengine.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
