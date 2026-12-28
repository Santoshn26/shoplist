FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DB_PATH=/data/shoplist.db

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/

# Create unprivileged user and data directory
RUN useradd -m -u 1000 shoplist \
    && mkdir -p /data \
    && chown -R shoplist:shoplist /app /data

USER shoplist

EXPOSE 3040

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "3040", "--proxy-headers"]
