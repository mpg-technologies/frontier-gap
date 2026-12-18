#!/usr/bin/env bash
exec python -m uvicorn refapp.main:app --host 127.0.0.1 --port "$PORT" --log-level warning
