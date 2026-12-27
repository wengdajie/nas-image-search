FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    OPENBLAS_NUM_THREADS=1 \
    LIBRARY_ROOT=/library \
    DATA_DIR=/data \
    THUMBNAIL_DIR=/thumbnails

WORKDIR /opt/nas-gallery
RUN apt-get update \
    && apt-get install -y --no-install-recommends fontconfig fonts-dejavu-core fonts-wqy-microhei libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 gallery \
    && useradd --no-create-home --uid 10001 --gid 10001 gallery \
    && install -d -o gallery -g gallery /data /thumbnails /library

# Separate the largest wheel groups so a failed layer transfer has less to retry.
COPY requirements.txt .
RUN awk '!/^(opencv-python-headless|onnxruntime|tokenizers)[>=]/' requirements.txt | pip install --no-cache-dir -r /dev/stdin
RUN sed -n '/^opencv-python-headless[>=]/p' requirements.txt | pip install --no-cache-dir --no-deps -r /dev/stdin
RUN sed -n '/^onnxruntime[>=]/p' requirements.txt | pip install --no-cache-dir -r /dev/stdin
RUN sed -n '/^tokenizers[>=]/p' requirements.txt | pip install --no-cache-dir -r /dev/stdin

ARG GALLERY_VERSION=dev
ENV GALLERY_VERSION=${GALLERY_VERSION}
COPY visual_engine/__init__.py visual_engine/layouts.py visual_engine/product.py visual_engine/print_core.py visual_engine/
COPY app app
COPY start.py .
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["python", "start.py"]
CMD ["waitress-serve", "--listen=0.0.0.0:8080", "--threads=4", "--max-request-body-size=270532608", "--call", "app:create_app"]
