#!/usr/bin/env bash
# Ubuntu/Debian: system packages, virtualenv and Python libraries. Run from the project folder.
set -euo pipefail
sudo apt-get update
sudo apt-get install -y python3-venv python3-pip tesseract-ocr tesseract-ocr-rus \
  libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz0b libfontconfig1
python3 -m venv .venv
.venv/bin/pip install -U pip
.venv/bin/pip install -r requirements.txt
mkdir -p secrets data settings
[ -f .env ] || cp .env.example .env
chmod 600 .env
echo "Готово. Дальше: заполни .env и положи secrets/token.json (см. README)."
