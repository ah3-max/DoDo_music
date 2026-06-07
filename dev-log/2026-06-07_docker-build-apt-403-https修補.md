# Docker build 時 apt 套件下載 403 Forbidden — 改走 HTTPS 修補

> 日期：2026-06-07　範圍：S-001 基礎環境搭建（docker compose build orchestrator）

## (1) 發生什麼錯
`docker compose build orchestrator` 在 Dockerfile 第 5 行 `apt-get install ffmpeg libsndfile1 ...` 失敗，exit code 100：
- `apt-get update`（抓 Packages 索引）**成功**
- 但下載各 `.deb` 套件時大量回 `403 Forbidden`，IP 是 Fastly CDN（146.75.x / 199.232.x / 151.101.x），**全部走 HTTP port 80**
- 連續三次建置都卡在這關（含關閉沙箱、build network=host 都無效，且 403 呈**間斷性**——部分套件成功、部分被擋）

## (2) 做了哪些嘗試與結果
1. 重建（預設沙箱）→ ❌ 仍 403
2. `dangerouslyDisableSandbox`（完整網路）重建 → ❌ 仍 403 → 證明不是 Bash 沙箱問題，是主機層網路
3. compose `build.network: host` → ❌ 仍間斷性 403 → 不是 build 網路 namespace 問題
4. 主機端診斷：`curl http://deb.debian.org/...` → **200**、`curl https://...` → **200**、無 http_proxy 環境變數、docker daemon 無 proxy 設定
   - 關鍵：主機 HTTP 正常，但 docker build 的 HTTP 被擋 → 環境有**透通代理只攔 HTTP(80) 的套件下載並回 403**
5. **改 Dockerfile 把 apt 鏡像由 `http://` 換成 `https://`（deb.debian.org）＋ `Acquire::Retries=10`** → ✅ apt 過關、整個映像檔建置成功

## (3) 根因與日後如何維護/避免
- **根因**：建置環境路徑上有一層透通代理，會攔截對 Debian 鏡像的 **HTTP(port 80)** 套件下載並回 403（索引請求未被擋，故易誤判）。HTTPS(443) 不經該攔截，故正常。
- **永久修補**：Dockerfile 改用 HTTPS 鏡像（`sed http→https` on `/etc/apt/sources.list.d/debian.sources` 與 `sources.list`）＋ 重試。此改動在正常機器上同樣安全（HTTPS apt 為現代 Debian 內建支援，python:3.11-slim 已含 ca-certificates）。
- **日後若再遇套件/網路 403**：先用主機 `curl` 分別測 HTTP/HTTPS 與索引/實體檔，判斷是否「只擋 HTTP 實體下載」；是則一律改 HTTPS 鏡像，不要浪費時間在沙箱/build network 上。
- **附帶觀察（範圍外、僅記錄不在此修）**：容器以 root 身分寫入掛載的 `./storage`，產生的 `.bgmfactory-library.json`、`_archive/`、`projects/` 為 `root:root`，主機使用者 aiairdp 之後做清理/讀寫可能遇權限問題。日後可在 compose 加 `user:` 對應或啟動時 chown，另案處理。
