FROM node:24-alpine

ENV AGENT_BRIDGE_HOST=0.0.0.0 \
    AGENT_BRIDGE_PORT=8026 \
    NODE_ENV=production

WORKDIR /app

COPY apps/agent-bridge/package.json ./package.json
COPY apps/agent-bridge/src ./src

RUN npm install --omit=dev --ignore-scripts

EXPOSE 8026

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD node -e "fetch('http://127.0.0.1:' + (process.env.AGENT_BRIDGE_PORT || '8026') + '/healthz').then(r => process.exit(r.ok ? 0 : 1)).catch(() => process.exit(1))"

CMD ["node", "src/server.js"]
