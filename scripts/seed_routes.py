#!/usr/bin/env python3
"""
產線 seed 腳本 — 把 workflows/ 的 ComfyUI workflow API JSON 登入路由表。

對應：S-000（裝模型→匯出 workflow→登路由表）、D-005/FR-003（路由表解耦）。
做法：純標準函式庫（urllib），打 orchestrator 控制 API：
    POST /api/workflows  建 comfy_workflow
    POST /api/routes     建 routing_rule（指向上面的 workflow）

特性：
- **冪等**：已存在同名 workflow / 同 (task_type,genre,endpoint) 路由則略過，可重跑。
- **拒絕佔位**：workflow_json 仍含 __FILL_AFTER_DOWNLOAD__ 時拒絕登入（除非 --allow-placeholder），
  避免把「裝模型前的 placeholder」當成可用產線設定誤登。

用法：
    python scripts/seed_routes.py                      # 預設讀 workflows/seed_manifest.json，打 localhost:3500
    python scripts/seed_routes.py --api http://localhost:3500
    python scripts/seed_routes.py --dry-run            # 只印要做什麼，不寫入
    python scripts/seed_routes.py --allow-placeholder  # 明知是 placeholder 仍登（不建議，只供測流程）

⚠️ 這支只「登路由表」。它不檢查 ComfyUI 是否真有對應模型——那要靠真跑（§4.2）才會暴露。
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLACEHOLDER_MARK = "__FILL_AFTER_DOWNLOAD__"


def _req(method, url, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")
    except urllib.error.URLError as e:
        print(f"  ✗ 連不到 {url}：{e.reason}")
        print("    orchestrator 有起來嗎？（docker compose up -d / port 3500）")
        sys.exit(2)


def _contains_placeholder(obj) -> bool:
    return PLACEHOLDER_MARK in json.dumps(obj, ensure_ascii=False)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default=os.environ.get("ORCH_API", "http://localhost:3500"))
    ap.add_argument("--manifest", default=os.path.join(ROOT, "workflows", "seed_manifest.json"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-placeholder", action="store_true")
    args = ap.parse_args()

    with open(args.manifest, encoding="utf-8") as f:
        manifest = json.load(f)
    default_ep = manifest.get("comfy_endpoint_default", "")

    # 現有資料（冪等比對）
    _, wf_resp = _req("GET", f"{args.api}/api/workflows")
    existing_wf = {w["name"]: w["id"] for w in wf_resp.get("data", [])}
    _, rt_resp = _req("GET", f"{args.api}/api/routes")
    existing_routes = {(r["task_type"], r.get("genre"), r["endpoint"])
                       for r in rt_resp.get("data", [])}

    created, skipped, blocked = 0, 0, 0
    for route in manifest["routes"]:
        name = route["name"]
        endpoint = route.get("endpoint") or default_ep
        wf_path = os.path.join(ROOT, "workflows", route["file"])
        with open(wf_path, encoding="utf-8") as f:
            wf_json = json.load(f)

        if _contains_placeholder(wf_json) and not args.allow_placeholder:
            print(f"  ⊘ {name}：workflow 仍含 {PLACEHOLDER_MARK}（尚未填入真模型）→ 跳過。"
                  f"下載模型並匯出真 workflow 後再跑，或加 --allow-placeholder 強登。")
            blocked += 1
            continue

        # 1) workflow（冪等）
        wf_id = existing_wf.get(name)
        if wf_id:
            print(f"  = workflow {name} 已存在，沿用 id={wf_id[:8]}")
        elif args.dry_run:
            print(f"  + [dry-run] 會建 workflow {name} ({route['task_type']})")
            wf_id = "DRYRUN"
        else:
            status, body = _req("POST", f"{args.api}/api/workflows", {
                "name": name, "task_type": route["task_type"],
                "workflow_json": wf_json,
                "model_length_secs": route.get("model_length_secs", 0),
                "description": route.get("description"),
            })
            if status != 201:
                print(f"  ✗ 建 workflow {name} 失敗 {status}: {body}")
                continue
            wf_id = body["data"]["id"]
            print(f"  + 建 workflow {name} id={wf_id[:8]}")

        # 2) route（冪等）
        key = (route["task_type"], route.get("genre"), endpoint)
        if key in existing_routes:
            print(f"  = route {route['task_type']}@{endpoint} 已存在 → 跳過")
            skipped += 1
            continue
        if args.dry_run:
            print(f"  + [dry-run] 會建 route {route['task_type']} → {endpoint}")
            created += 1
            continue
        status, body = _req("POST", f"{args.api}/api/routes", {
            "task_type": route["task_type"], "genre": route.get("genre"),
            "workflow_id": wf_id, "endpoint": endpoint,
            "priority": route.get("priority", 0),
        })
        if status != 201:
            print(f"  ✗ 建 route {route['task_type']} 失敗 {status}: {body}")
            continue
        print(f"  + 建 route {route['task_type']} → {endpoint}")
        created += 1

    print(f"\n完成：新增 {created}｜跳過(已存在) {skipped}｜擋下(placeholder) {blocked}")
    if blocked:
        print("→ 仍有 placeholder 未登。先依 workflows/README.md 下載模型並匯出真 workflow。")


if __name__ == "__main__":
    main()
