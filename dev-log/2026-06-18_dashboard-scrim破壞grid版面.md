# 2026-06-18 Dashboard 桌機版面錯亂 — `.scrim` 多吃一個 grid 格子

## 1. 發生什麼錯
`http://localhost:3500/`（`dashboard/bgm-factory-console.html`）在**桌機寬度**下整個版面錯位：
- 左側導覽欄（產線/監控/設定選單）被撐到佔滿整個畫面寬度。
- 頂部狀態列 + 調度佇列卡片（`.main` 內容）整塊被擠到畫面外、看不見。
- 視覺上像「只剩一條超寬的側欄」。

CSS 有正常載入（品牌綠、字型、highlight 都在），所以不是 404/MIME/離線字型問題；後端吐出的 HTML 與磁碟檔一致、`/api/jobs` 也回正常資料。問題純在版面排版。

## 2. 嘗試了哪些方法與結果
- 比對 server 吐出內容 vs 磁碟檔 → `IDENTICAL`，排除「serve 到舊檔/別的檔」。
- 查 content-type、外網字型可達性 → 都正常，排除資源載入問題。
- 用 `google-chrome --headless --screenshot` 在 1440px 截圖 → **重現破版**，確認是渲染/排版層。
- 從截圖看出側欄落在「寬欄(1fr)」、主內容換行掉到下一列 → 反推是 grid 子元素數量對不上欄數。

## 3. 根因
版面是兩欄 grid：

```css
.app{display:grid;grid-template-columns:244px 1fr}
```

但 `.app` 底下有**三個**子元素，順序為 `.scrim` → `.side` → `.main`：

```html
<div class="app">
  <div class="scrim"></div>   <!-- 手機選單用的半透明遮罩 -->
  <aside class="side">…</aside>
  <div class="main">…</div>
</div>
```

`.scrim` 的定位規則（`position:fixed`）**只寫在 `@media (max-width:860px)` 內**。桌機寬度下 `.scrim` 沒有任何脫離排版流的規則，就是個正常 in-flow 的 `div`，於是它變成 grid 的**第 1 個格子**，把：
- `.side` 推到第 1 列第 2 欄（1fr 寬欄）→ 側欄變超寬，
- `.main` 換行到第 2 列第 1 欄（244px 窄欄）→ 內容跑到畫面外。

也就是「隱形遮罩」在桌機偷吃了一個 grid 格子，整個版面位移一格。

## 4. 修法
讓 `.scrim` 在桌機不佔 grid 格子，只在手機版顯示：

```css
.scrim{display:none}                 /* 新增：桌機不參與 grid 排版 */
@media (max-width:860px){
  .scrim{display:block;position:fixed;…}   /* 手機版才顯示遮罩 */
}
```

桌機/手機(390px) 各截圖驗證：桌機恢復 244px 側欄 + 主內容雙欄；手機收合單欄、漢堡選單與遮罩正常。

## 5. 如何避免重演
- **CSS Grid 的「子元素數」要對齊「欄數×可見列數」**：任何放進 grid 容器、但實際應該是 overlay 的元素（遮罩、彈窗、toast），預設就要脫離排版流（`position:fixed/absolute` 或 `display:none`），不要只在某個 media query 內才脫流——桌機/預設狀態同樣會被它佔格子。
- overlay/scrim 這類「平常該隱形」的元素，base style 預設 `display:none`，由 media query 或 JS 狀態 class 主動開啟，比「預設顯示、靠定位藏起來」更不易誤吃版面。
- 改 RWD 版面後，**桌機與手機兩種寬度都要截圖驗收**（headless chrome 即可），不要只測有改到的那一端。
