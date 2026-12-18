#!/usr/bin/env bash
# Офлайн-пакет wheels для backend (linux x86_64, cp312) — для сборки без доступа к PyPI
set -euo pipefail
cd "$(dirname "$0")/../backend"
rm -rf wheels && mkdir -p wheels
docker run --rm -v "$PWD":/w -w /w python:3.12-slim \
  sh -c "pip download --only-binary=:all: -r requirements.txt -d wheels"
echo "файлов:"; ls wheels | wc -l
echo "объём:"; du -sh wheels
