# Memora 整合實作順序

原則：先讓真實照片進得來（地基），再加智慧（選片），最後才是 agent 介面。
每一階段做完都能獨立使用，不用等全部完成。工時以「一個晚上」為單位估計。

現況（已看過 repo）：`backend/app/ingest.py` 已能遞迴掃資料夾、讀 EXIF/GPS、
產生去 EXIF 縮圖、依 file_path 跳過已匯入。缺的是：hash 去重、媒體類型
（截圖/影片/Live Photo）、實體分類、批次標籤佇列、出遊切分、Vlog。

---

## Phase 0：匯出 + 備份（不寫 code，1 個晚上 mostly 等待）

- 影像擷取整批匯出到 `~/Pictures/iPhone匯出_日期`，不勾匯入後刪除
- 跑 `organize_photos.py` 預覽 → `--apply` 分類進 `~/Pictures/照片庫`
- 照片庫複製一份到外接 SSD（第二份備份）
- 驗證數量/隨機開檔後，才清 iPhone（注意 iCloud 照片狀態）
- 驗收：手機容量釋放，照片庫年月資料夾齊全，備份存在

## Phase 1：Ingest 升級（1–2 個晚上）★ 地基

改：`app/ingest.py`、`db/init/` schema、`tests/test_ingest.py`，新增 `app/organize.py`

1. schema 加欄位：`content_hash`（sha256，unique）、`media_type`
   （photo / screenshot / video / live_photo）、`file_size`、`imported_at`
2. 去重改用 hash：同一張照片換路徑匯入也不重複進庫
3. `organize.py`：把桌面腳本邏輯搬進來，CLI 預設 dry-run，
   分類複製進照片庫（年月/類型），產生 CSV 報告
4. `config.py` 的 `photo_root` 指向照片庫，ingest 遞迴掃描不變
5. 影片先只登記 metadata（不產縮圖、不標籤），截圖標記 media_type
- 驗收：幾千張匯入不重複、中斷重跑只補新的、test_ingest 全過

## Phase 2：批次標籤佇列（1–2 個晚上）

改：`app/vision.py`、`app/services.py`、schema，新增 `app/tagging.py`

1. photos 加 `tag_status`（pending / tagged / failed）+ `tag_attempts`
2. 背景批次：依序處理 pending，可中斷續跑，失敗自動重試上限 3 次
3. 成本控制：`--budget` 上限（例如 US$5）、截圖不標籤、
   只標 photo/live_photo；跑完印出實際花費
4. 進度查詢 API：已標 / 待標 / 失敗數
- 驗收：5,000 張標籤跑完不爆預算，中途 Ctrl-C 重跑不重複花錢

## Phase 3：出遊自動切分（1 個晚上）

新增：`app/trips.py`、`tests/test_trips.py`，schema 加 `trips` 表

1. 演算法：依 taken_at 排序，間隔 > 48 小時或 GPS 距離跳變 > 100km 切一趟
2. 每趟自動命名：`2026-12 濟州島`（主要地名取眾數 place_name）
3. API：出遊清單、單趟照片、手動改名/合併/拆分
4. 前端：出遊列表頁（先求能看，不求漂亮）
- 驗收：濟州島 12/29–1/5 的照片自動切成一趟，命名正確

## Phase 4：Vlog 產生器（1–2 個晚上）

新增：`app/vlog.py`、`tests/test_vlog.py`（用合成素材測）

1. 把 `make_vlog.py` 包成 service：輸入 trip_id + 參數（直/橫、音樂、標題）
2. 智慧選片（差異化重點）：用 cleanup.py 的清晰度/重複分數 +
   faces.py 有無人臉，挑每趟最好的 N 張，時間軸均勻分布
3. 非同步 job：產生中/完成/失敗狀態，輸出到 `data/vlogs/`
4. API：建立 Vlog、下載成品
- 驗收：一句指令產出濟州島直式 Vlog，選片沒有重複/模糊照

## Phase 5：Agent 工具 + A2A 真實化（1 個晚上）

改：`app/agent.py`、`app/a2a_agent.py`、`demo_agents/`

1. LangGraph 加 `make_vlog` tool：「幫我剪濟州島的 Vlog，直式的」
   → 找 trip → 選片 → 出片 → 回傳路徑
2. 旅遊日記 demo agent 改成真的：透過 A2A 要精選照片 + Vlog，組遊記
3. 清理類任務維持 input-required 人工確認（現有設計沿用）
- 驗收：自然語言一句話完成出遊 Vlog；A2A 遊記產出完整

## Phase 6：收尾與履歷（半個晚上）

1. README 更新架構圖與功能清單，跑一次完整 eval（真實照片庫）
2. 記錄真實數據：照片總數、標籤成本、搜尋延遲、Vlog 產生時間
3. 數據驗證後才更新履歷 Memora bullet（端到端管線故事）

---

## 排程建議（配合你的行程）

| 時間 | 做什麼 |
|---|---|
| 濟州期間（到 1/5） | 不用做，享受旅行；頂多 Phase 0 匯出 |
| 1/6–1/8 | 中信/趨勢/精誠面試優先 |
| 1/9 之後第一週 | Phase 1 + 2（地基） |
| 第二週 | Phase 3 + 4（出遊 + Vlog） |
| 之後 | Phase 5 + 6（agent + 履歷） |

## Phase 1 給 Claude Code 的開工 prompt

```
看 backend/app/ingest.py、db/init/ 的 schema、tests/test_ingest.py。
我要升級 ingest，支援 iPhone 整批匯出的幾千張照片：
1. photos 表加 content_hash (sha256, unique)、media_type
   (photo/screenshot/video/live_photo)、file_size、imported_at
2. 去重改用 content_hash，file_path 相同判斷保留作快速跳過
3. 新增 app/organize.py：把匯出資料夾依年月/類型分類複製進照片庫，
   CLI 預設 dry-run，--apply 才執行，產生 CSV 報告
4. 影片只登記 metadata 不產縮圖；PNG 判定為 screenshot
5. 補測試：hash 去重、分類路徑、dry-run 不動檔案
先給我計畫和 schema 變更，我確認後再動手。
```
