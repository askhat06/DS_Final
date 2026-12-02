#!/bin/sh
# Entry command of the one-shot `migrate` container (run once, before the 3 replicas).
set -e
alembic upgrade head
python -m scripts.seed