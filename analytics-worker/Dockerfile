FROM python:3.12-slim AS builder
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM python:3.12-slim
WORKDIR /app
COPY --from=builder /install /usr/local
COPY app ./app
RUN useradd --create-home appuser
USER appuser
# -u = unbuffered output so logs appear immediately
CMD ["python", "-u", "-m", "app.main"]