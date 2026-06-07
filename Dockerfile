FROM python:3.11-slim

WORKDIR /app

# 透通代理會攔 HTTP(port 80) 套件下載並回 403；改走 HTTPS 繞過（主機 HTTPS 正常）
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources 2>/dev/null || true; \
    sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list 2>/dev/null || true; \
    apt-get -o Acquire::Retries=10 update && \
    apt-get -o Acquire::Retries=10 install -y --no-install-recommends \
    ffmpeg libsndfile1 \
    fonts-noto-cjk fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 3500
CMD ["uvicorn", "orchestrator.main:app", "--host", "0.0.0.0", "--port", "3500"]
