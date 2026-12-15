#!/usr/bin/env bash
exec python -m uvicorn app:app --host 127.0.0.1 --port "$PORT"
