FROM python:3.12-slim-bookworm AS cpu
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt "onnxruntime>=1.21,<2"
COPY *.py visual_engine/
ENV OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=2 VISUAL_HOST=0.0.0.0 PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
ENTRYPOINT ["python","-m","visual_engine"]
CMD ["serve"]
