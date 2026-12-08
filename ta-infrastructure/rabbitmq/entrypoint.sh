#!/bin/sh
set -eu

RABBITMQ_DEFAULT_USER=bootstrap
RABBITMQ_DEFAULT_PASS=$(cat /run/secrets/rabbit_admin)
export RABBITMQ_DEFAULT_USER RABBITMQ_DEFAULT_PASS
exec /usr/local/bin/docker-entrypoint.sh rabbitmq-server
