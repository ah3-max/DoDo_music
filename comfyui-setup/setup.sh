#!/usr/bin/env bash
# ComfyUI 安裝腳本（S-000 / D-036）
# 在每台工作站執行，RTX PRO 6000 Blackwell (CUDA 13.x)
# 執行前確認：python3.12 已安裝、nvidia 驅動 595+ 已就緒

set -euo pipefail

INSTALL_DIR="${INSTALL_DIR:-/opt/ComfyUI}"
PYTHON="${PYTHON:-python3.12}"

echo "==> Cloning ComfyUI to $INSTALL_DIR"
git clone https://github.com/comfyanonymous/ComfyUI.git "$INSTALL_DIR"
cd "$INSTALL_DIR"

echo "==> Creating Python 3.12 venv"
"$PYTHON" -m venv venv
source venv/bin/activate

echo "==> Installing PyTorch (CUDA 13.x / Blackwell)"
pip install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu128

echo "==> Installing ComfyUI requirements"
pip install -r requirements.txt

echo "==> Installing custom nodes (視需要取消注釋)"
# cd custom_nodes
# git clone https://github.com/ltdrdata/ComfyUI-Manager.git
# git clone https://github.com/Kosinkadink/ComfyUI-VideoHelperSuite.git
# cd ..

echo "==> Installing systemd service"
sudo cp "$(dirname "$0")/comfyui.service" /etc/systemd/system/
# 根據實際路徑調整 service 檔後再 enable：
# sudo systemctl daemon-reload && sudo systemctl enable --now comfyui

echo "==> Setup complete. Edit /etc/systemd/system/comfyui.service then enable."
echo "    sudo systemctl daemon-reload && sudo systemctl enable --now comfyui"
