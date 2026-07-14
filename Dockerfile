FROM python:3.12-slim
RUN apt-get update && apt-get install -y \
    curl \
    git \
    ca-certificates \
    chromium \
    fonts-liberation \
    libnss3 \
    libx11-xcb1 \
    libxcomposite1 \
    libxdamage1 \
    libxrandr2 \
    libgbm1 \
    libasound2 \
    libatk-bridge2.0-0 \
    libatk1.0-0 \
    libgtk-3-0 

RUN curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
        && apt-get update \
        && apt-get install -y nodejs \
        && npm install -g @mermaid-js/mermaid-cli \
        && apt-get dist-upgrade -y \
        && npm cache clean --force \
        && apt-get autoremove -y \
        && apt-get clean \
        && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY app/puppeteer.config.json /app/puppeteer.config.json

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8001

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8001"]
