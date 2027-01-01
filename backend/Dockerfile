FROM python:3.12-slim

WORKDIR /backend

ENV PYTHONUNBUFFERED=1

ARG APP_VERSION=dev
ENV APP_VERSION=${APP_VERSION}
ARG REQUIREMENTS_FILE=requirements.txt

RUN apt-get update && apt-get install -y --no-install-recommends \
	ffmpeg \
	tesseract-ocr \
	tesseract-ocr-eng \
	tesseract-ocr-jpn \
	&& rm -rf /var/lib/apt/lists/*

COPY backend/requirements*.txt ./
RUN pip install --no-cache-dir -r "${REQUIREMENTS_FILE}"

COPY backend/ ./backend/

RUN mkdir -p storage model_cache

CMD ["uvicorn", "backend.app.main:api", "--host", "0.0.0.0", "--port", "8000", "--log-level", "info", "--access-log", "--timeout-graceful-shutdown", "5"]
