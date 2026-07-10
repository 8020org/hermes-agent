#!/bin/sh
set -eu

APP_HOST="${APP_HOST:-0.0.0.0}"
APP_PORT="${APP_PORT:-23000}"
export APP_HOST APP_PORT

if [ -n "${NEXTCLOUD_HOST_ALIAS:-}" ]; then
    NEXTCLOUD_ALIAS_HOST="${NEXTCLOUD_HOST_ALIAS%%:*}"
    NEXTCLOUD_ALIAS_IP="${NEXTCLOUD_HOST_ALIAS##*:}"
    if [ -n "${NEXTCLOUD_ALIAS_HOST}" ] && [ -n "${NEXTCLOUD_ALIAS_IP}" ] && [ "${NEXTCLOUD_ALIAS_HOST}" != "${NEXTCLOUD_ALIAS_IP}" ]; then
        printf '\n%s %s\n' "${NEXTCLOUD_ALIAS_IP}" "${NEXTCLOUD_ALIAS_HOST}" >> /etc/hosts
    fi
fi

if [ -n "${HP_SHARED_KEY:-}" ]; then
    if [ -d "/certs/frp" ]; then
        cat > /frpc.toml <<EOF
serverAddr = "${HP_FRP_ADDRESS}"
serverPort = ${HP_FRP_PORT}
loginFailExit = false

transport.tls.enable = true
transport.tls.certFile = "/certs/frp/client.crt"
transport.tls.keyFile = "/certs/frp/client.key"
transport.tls.trustedCaFile = "/certs/frp/ca.crt"
transport.tls.serverName = "harp.nc"

metadatas.token = "${HP_SHARED_KEY}"

[[proxies]]
remotePort = ${APP_PORT}
type = "tcp"
name = "${APP_ID}"
localIP = "127.0.0.1"
localPort = ${APP_PORT}
EOF
    else
        cat > /frpc.toml <<EOF
serverAddr = "${HP_FRP_ADDRESS}"
serverPort = ${HP_FRP_PORT}
loginFailExit = false

transport.tls.enable = false

metadatas.token = "${HP_SHARED_KEY}"

[[proxies]]
remotePort = ${APP_PORT}
type = "tcp"
name = "${APP_ID}"
localIP = "127.0.0.1"
localPort = ${APP_PORT}
EOF
    fi
fi

if [ -f /frpc.toml ] && [ -n "${HP_SHARED_KEY:-}" ]; then
    frpc -c /frpc.toml &
fi

exec "$@"
