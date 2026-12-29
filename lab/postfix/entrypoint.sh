#!/bin/sh
set -eu
/usr/local/bin/configure.sh
newaliases 2>/dev/null || true
echo "Lab Postfix tayyar: 25 = after-queue (content_filter), ${BEFORE_QUEUE_PORT:-26} = before-queue, ${REINJECT_LISTEN:-0.0.0.0:10026} = wapsi"
exec postfix start-fg
