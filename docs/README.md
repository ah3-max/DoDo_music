# docs/ — 開發文件與維護紀錄

本資料夾存放**開發計畫／規格補充**與**後續維護紀錄**（長期累積）。

## 與 `dev-log/` 的分工
- `dev-log/`：**錯誤事後紀錄**（發生什麼錯 → 嘗試 → 根因／如何避免重演），對應 CLAUDE.md「錯誤即寫 dev-log」。
- `docs/`：**主動的開發計畫、修補方案、可維護性評估、維護紀錄**（不是事後除錯，而是事前規劃與長期追蹤）。

## 命名慣例
`YYYY-MM-DD_主題.md`（與 dev-log 一致，方便時間排序）。

## 文件索引
| 日期 | 文件 | 主題 |
|------|------|------|
| 2026-06-06 | [sprint0-可維護性修補](2026-06-06_sprint0-可維護性修補.md) | Sprint 0 達「可維護基準」的 P0+P1 修補方案與進度追蹤 |
| 2026-06-06 | [第二段開發-修補與契約異動](2026-06-06_第二段開發-修補與契約異動.md) | 把上述修補綁進第二段；給平行軌道開發者的契約異動公告 + 施作 playbook |
| 2026-06-06 | [sprint0-修補實作紀錄](2026-06-06_sprint0-修補實作紀錄.md) | 逐段開發者紀錄（問題→改什麼→為什麼→結果），以 S-xxx 對照進度 |
| 2026-06-06 | [sprint1-S010-012-可維護性修補方案](2026-06-06_sprint1-S010-012-可維護性修補方案.md) | S-010/011/012 新碼的 P0~P3 修補方案（時區、Gate、排程 reload、priority…）＋要補的測試，可直接交接 |
| 2026-06-06 | [sprint1-S010-012-修補驗收回填](2026-06-06_sprint1-S010-012-修補驗收回填.md) | F1~F6 程式碼完成後的合規檢查：補 F2 真測試（G1）、migration 0002 對真實 PG 驗證+dev-log（G2）、測試小瑕疵（G3） |
| 2026-06-07 | [sprint1-S013-018-測試與驗收回填施作清單](2026-06-07_sprint1-S013-018-測試與驗收回填施作清單.md) | S-013~018 六個 stage handler 的 A 單元測試 / B mock-ComfyUI 整合測試 / C 驗收回填+維護性紀錄；含必修缺陷 D1（music.py 一跑就炸）與 D2~D9 追蹤項，可直接接手 |
| 2026-06-07 | [sprint1-收尾-接手執行清單](2026-06-07_sprint1-收尾-接手執行清單.md) | 給接手者執行的收尾清單：🟢 跑 B1 整合（throwaway PG 指令）＋ 補 A 組剩兩塊（packaging / arrange）；🟡 D8/D9 清理＋D2/D3/D6/D7 併入 Sprint 2 story；附「真端到端為何還不能跑」的 ComfyUI/seed/LM Studio 前置分析與查驗指令 |
| 2026-06-16 | [sprint1-收尾-環境查驗紀錄與真跑前置](2026-06-16_sprint1-收尾-環境查驗紀錄與真跑前置.md) | §C 三項前置實跑結果：ComfyUI 活著但**無任何模型權重**（最大阻斷）、LM Studio 活+角色已登可用、路由表空；含 E1（預設推理模型恐污染 JSON）/E2 追蹤項與可重跑查驗指令 |
| 2026-06-16 | [模型下載與產線seed操作說明](2026-06-16_模型下載與產線seed操作說明.md) | 本機＝ComfyUI 機器(1.4TB可用)；研究首選三件套(Qwen-Image/LTX-2.3/ACE-Step 1.5 XL)下載清單+資料夾對應+匯出 workflow→`scripts/seed_routes.py` 登路由表全流程；附「我做 vs 你做」評估 |
| 2026-06-16 | [S000-模型下載接手執行計畫](2026-06-16_S000-模型下載接手執行計畫.md) | **可交接的執行計畫**：三條硬性規則（只下必要檔/一檔一夾/不重複存放）＋Step0 對官方頁確認確切檔名→wget 直下零副本→驗證上架→範本試生成→匯出 API JSON→既有 seed 腳本登入；含過程目標與逐項驗收 checklist。**決策已鎖：精度 FP8、下載集＝三件套 + Wan 2.2 FLF2V（與 LTX 比測首尾幀循環、擇優當 video 路由）** |
| 2026-06-18 | [S-024-Gate引擎完整版-接手執行計畫](2026-06-18_S-024-Gate引擎完整版-接手執行計畫.md) | **可交接的執行計畫**：把 Gate 引擎從 off/manual 補成完整三模式——auto 自動判定／auto reject 受停損／auto fail-closed（D2）／hold 通知鉤子／統一判定入口消 `check_gate` 孤兒（D-040）；含現況快照（引用真實行號，免重新探索）、凍結契約（D-038 awaiting／JSONB 重指派）、回歸+新增+逆境（D-039）測試要求、驗收 checklist、範圍劃界。趁 S-000 下載期間平行、純狀態機零模型依賴 |
| 2026-06-18 | [Sprint2-A-治理UI軌(不需模型)-開發規劃](2026-06-18_Sprint2-A-治理UI軌(不需模型)-開發規劃.md) | **可交接的開發規劃（A 軌）**：Sprint 2 不碰生成的 story——S-019 保留清理執行器／S-025 停損（Dashboard+通知部分）／S-026 Dashboard 六骨架 view 接真 API＋硬體 K 線／S-027 字卡編輯（含 D3 決策）／S-028 通知中心。每 story 含現況（行號）、要做什麼、落差決策、驗收+測試。趁模型下載期間即可完整驗收 |
| 2026-06-18 | [Sprint2-B-生成深度軌(需模型)-開發規劃](2026-06-18_Sprint2-B-生成深度軌(需模型)-開發規劃.md) | **可交接的開發規劃（B 軌）**：Sprint 2 需 ComfyUI 真產物的 story——S-022 音檔 QC（補 LUFS/deviation，**解鎖 S-024 music gate**）／S-020 冠軍挑戰選圖（重生+新舊比較+停損）／S-021 育成+loopability(D6)／S-023 編排進階（素材家族/loudnorm/D7）＋S-025 迴圈接線。標明「可現做純邏輯/單元」vs「待真產物驗收」界線與跨 story 耦合 |
| 2026-06-18 | [S-019-保留清理-實作說明與追蹤項](2026-06-18_S-019-保留清理-實作說明與追蹤項.md) | S-019 實作說明：trigger=complete 採 A 案（一律 uploaded_at 起算）的決策與追蹤項 |
| 2026-06-18 | [今日收尾與明日待辦](2026-06-18_今日收尾與明日待辦.md) | **接續入口**：今日完成（S-024/S-019 驗收、模型下載完成）+ 模型流程 S-000 Step 2–5 + Sprint 2 剩餘 A/B 軌待辦 + 待決策（D3）+ 未 commit 清單 + 明日起手式 |
| 2026-06-19 | [S-028修補-uploaded終態-待上傳語意單一-接手計畫](2026-06-19_S-028修補-uploaded終態-待上傳語意單一-接手計畫.md) | **可交接的修補方案**：S-028 review 發現「待上傳」桶含已上傳片（計數只增）；根因＝`ready` 同時背「待上傳/已上傳」兩義。徹底修法＝新增終態 `uploaded`（`/uploaded` 轉 `ready→uploaded`），連帶前端改走 `/api/notifications` 單一真相。含 0003/0004 migration 全文（PG enum 同交易限制）、逐檔錨點改動、§6.1+D-041 規格異動、驗收+新測試清單、commit/範圍指引。**前端用字串錨點（dashboard 正被平行改 S-026）** |
| 2026-06-24 | [BGM-Factory-協作手冊-開發習慣與踩雷彙整-skill來源](2026-06-24_BGM-Factory-協作手冊-開發習慣與踩雷彙整-skill來源.md) | **給下一個 AI 的協作手冊（可轉 skill）**：彙整歷次開發的①操作者開發紀律（plan-before-execute／別越界／中文／單一範圍／自含交接文件／docs-dev-log 分工／Story commit）、②AI 反覆被指正的行為紅線（診斷完直接改、把「等等」當「現在」、宣稱已驗實未測、憑記憶寫行號…）、③技術踩雷地圖（migration/PG enum、狀態語意五處同步、ComfyUI workflow 契約、部署順序、CSS grid、下載僵死、多session/git、時區）。每條附根因＋避免重演＋skill 化建議 |
| 2026-06-24 | [BGM-Factory-UI-UX-畫面調整指南-skill來源](2026-06-24_BGM-Factory-UI-UX-畫面調整指南-skill來源.md) | **給下一個 AI 的前端/UI-UX 指南（可轉 skill）**：`bgm-factory-console.html` 淺色儀表盤的①視覺規範（Design Token：綠主橘重點色票/狀態色票/字級 tabular-nums/圓角陰影，spec §7）、②互動狀態（loading 免 skeleton／不彈 toast／錯誤頂端紅字不消／可行動空狀態，spec §3）、③RWD（860px 斷點、桌機1440+手機390 雙寬度驗收）、④實作範式（switchView render-on-open／輪詢離頁即停／媒體 onerror 容錯／K 線趨勢圖／CSS 變數）、⑤畫面調整工作流程（含 headless chrome 雙寬度截圖指令）、⑥UI 踩雷地圖（scrim 偷吃 grid 格子破版、只測單端、折線非 K 線、輪詢沒停、媒體 404）。每條附根因＋避免重演 |
| 2026-09-10 | [Sprint2-B軌與缺口補丁-優化補丁計畫](2026-09-10_Sprint2-B軌與缺口補丁-優化補丁計畫.md) | **可交接的執行計畫**：把盤點缺口拆成 P1~P6 補丁——S-022 QC(LUFS/loop_score/StoplossExceeded 統一出口)／S-020 選圖重生+正負向節點定位+互動重生端點／S-021 育成一致性選錨／S-023 編排(plan_arrangement 重用上限 FR-057、loudnorm FR-055、回錨點)／FR-009 片長建議／前端接線(儲存庫/資源治理/S-027 字卡 D3 採 A 案/重生冠軍/Bug D)。含順序、commit 單元、~64h 估時與範圍外追蹤 |
| 2026-09-10 | [Seedance製作邏輯與開源提示詞到影片pipeline調研](2026-09-10_Seedance製作邏輯與開源提示詞到影片pipeline調研.md) | 技術調研：Seedance 1.0~2.5 輸入/PE 提示詞優化模型(Qwen2.5-14B SFT+DPO、I2V/T2V 分開、不可關)/pipeline 分段/Ark API 形態；開源 pipeline 與編排平台比較表（星數/授權/API/enhancer/範本/循環/ComfyUI）；可搬用的 prompt enhancer（Wan2.2/HunyuanVideo-1.5/SkyReels-V2）；對本專案的 7 點借用結論 |
| 2026-09-10 | [BGM自動化產線-接手說明-與創作台平行開發契約](2026-09-10_BGM自動化產線-接手說明-與創作台平行開發契約.md) | **接手入口（A 軌）**：現況三十秒、閱讀順序、環境跑法、A 軌範圍（＝補丁計畫 P1~P6）與不可碰的 B 軌範圍；**兩軌介面契約**：各自 worktree、migration 0008(A)/0009(B) 保留、Asset.meta 鍵名與 StoplossExceeded 單一出口、熱點檔（statemachine/video.py/db.py/jobs.py/dashboard 單檔）各自可動區域與標記規則、定義完成自檢 |
