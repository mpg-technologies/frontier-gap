#!/bin/sh
set -eu

if [ -n "${FG_BACKEND_ROUTES:-}" ]; then
    printf '%s\n' "$FG_BACKEND_ROUTES" > /etc/nginx/templates/backends.inc.template
fi
