FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive

# Node.js 22 をインストール（Ubuntu 24.04 は GCC 13 標準搭載 → GLIBCXX_3.4.32 対応）
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY package*.json ./
RUN npm install
COPY . .

EXPOSE 8081
CMD ["node", "server.mjs"]
