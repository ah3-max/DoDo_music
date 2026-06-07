#!/usr/bin/env bash
# 本機(這台)ComfyUI 安裝 — uv 版、免 sudo、裝到家目錄（S-000/D-036）
set -euo pipefail
INSTALL_DIR="${INSTALL_DIR:-$HOME/ComfyUI}"

echo "==> [1/6] uv 安裝 Python 3.12"
uv python install 3.12

echo "==> [2/6] clone ComfyUI -> $INSTALL_DIR"
git clone https://github.com/comfyanonymous/ComfyUI.git "$INSTALL_DIR"
cd "$INSTALL_DIR"

echo "==> [3/6] 建 Python 3.12 venv"
uv venv --python 3.12 venv

echo "==> [4/6] 裝 PyTorch cu128 (Blackwell/RTX PRO 6000)"
uv pip install --python venv/bin/python torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu128

echo "==> [5/6] 裝 ComfyUI requirements"
uv pip install --python venv/bin/python -r requirements.txt

echo "==> [6/6] 裝 ComfyUI-Manager"
uv pip install --python venv/bin/python -r custom_nodes/ComfyUI-Manager/requirements.txt 2>/dev/null || \
  git clone https://github.com/ltdrdata/ComfyUI-Manager.git custom_nodes/ComfyUI-Manager

echo "==> DONE-INSTALL-OK"
