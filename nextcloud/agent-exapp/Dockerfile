FROM python:3.13-slim-bookworm

ARG FRP_VERSION=0.61.2

ENV APP_ID=agent_backend \
    APP_DISPLAY_NAME="Agent ExApp Backend" \
    APP_PORT=23000 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/* \
    && curl -fsSL "https://github.com/fatedier/frp/releases/download/v${FRP_VERSION}/frp_${FRP_VERSION}_linux_amd64.tar.gz" \
        | tar -xz -C /tmp \
    && mv "/tmp/frp_${FRP_VERSION}_linux_amd64/frpc" /usr/local/bin/frpc \
    && rm -rf "/tmp/frp_${FRP_VERSION}_linux_amd64"

COPY nextcloud/agent-exapp/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

WORKDIR /app
COPY nextcloud/agent-exapp/ex_app /app/ex_app
COPY nextcloud/agent-exapp/start.sh /usr/local/bin/agent-backend-start
COPY nextcloud/agent-exapp/healthcheck.sh /usr/local/bin/agent-backend-healthcheck

RUN chmod +x /usr/local/bin/agent-backend-start /usr/local/bin/agent-backend-healthcheck

EXPOSE 23000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["agent-backend-healthcheck"]

ENTRYPOINT ["agent-backend-start"]
CMD ["python", "-m", "ex_app.lib.main"]
