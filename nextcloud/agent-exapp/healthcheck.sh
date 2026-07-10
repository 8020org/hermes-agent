#!/bin/sh
set -eu

curl -fsS "http://127.0.0.1:${APP_PORT:-23000}/heartbeat" >/dev/null
