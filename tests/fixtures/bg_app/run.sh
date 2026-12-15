#!/usr/bin/env bash
# Starts a background child and exits at once: the runner must still kill the child.
sleep 4321 &
echo "$!" > "${FG_CHILD_PIDFILE:-child.pid}"  # the app runs from a private copy: report outside it
exit 0
