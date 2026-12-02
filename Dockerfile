FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    OPENBLAS_NUM_THREADS=1 \
    LIBRARY_ROOT=/library \
    DATA_DIR=/data

WORKDIR /opt/nas-gallery
COPY requirements.txt .
RUN apt-get update \
    && apt-get install -y --no-install-recommends fontconfig fonts-dejavu-core fonts-wqy-microhei libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir -r requirements.txt \
    && groupadd --gid 10001 gallery \
    && useradd --no-create-home --uid 10001 --gid 10001 gallery \
    && install -d -o gallery -g gallery /data /library

COPY app app
USER 10001:10001
EXPOSE 8080
CMD ["waitress-serve", "--listen=0.0.0.0:8080", "--threads=4", "--max-request-body-size=270532608", "--call", "app:create_app"]
