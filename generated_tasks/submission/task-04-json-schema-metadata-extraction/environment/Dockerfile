FROM node:24-bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates bash && rm -rf /var/lib/apt/lists/*
RUN corepack enable && corepack prepare pnpm@10.12.1 --activate
WORKDIR /app
RUN git clone "https://github.com/colinhacks/zod.git" /app \
    && git checkout "e8e206fa33ac5fe7ce20a2beb12d57b1cb3df653" \
    && pnpm config set fetch-retries 5 \
    && pnpm config set fetch-retry-mintimeout 20000 \
    && pnpm install --frozen-lockfile \
    && pnpm build
CMD ["sleep", "infinity"]
