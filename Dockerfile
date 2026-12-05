FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt && useradd --uid 10001 --create-home app
COPY api/ ./api/
USER 10001
EXPOSE 8000
# Forwarded headers are trusted only from FORWARDED_ALLOW_IPS (default 127.0.0.1; Compose sets the proxy address).
CMD ["uvicorn","api.app:app","--host","0.0.0.0","--port","8000","--proxy-headers","--limit-concurrency","100"]
