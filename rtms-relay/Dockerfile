FROM node:22-bookworm

# @zoom/rtms ネイティブアドオンに必要な GLIBCXX_3.4.32 を提供
RUN apt-get update && \
    apt-get install -y --no-install-recommends libstdc++-13-dev && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY package*.json ./
RUN npm install
COPY . .

EXPOSE 8081
CMD ["node", "server.mjs"]
