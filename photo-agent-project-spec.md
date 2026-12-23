# 個人照片查詢 Agent — 專案 Spec

用自然語言找自己的照片：「去年夏天在日本拍的海邊照」「有夕陽的照片」「跟朋友吃飯的照片」。
真實需求、自己的資料，demo 直接拿自己的照片庫展示。

## 架構總覽

```
使用者自然語言
  → LangGraph 路由（判斷查詢類型）
    ├─ metadata 查詢 → SQL 查 PostgreSQL（時間 / GPS 地點 / 相機）
    ├─ 語意查詢 → pgvector 向量搜尋（AI 標籤 embedding）
    └─ 混合查詢 → 兩邊都查，取交集
  → Claude 組合回答 + 照片清單
  → React 前端顯示 gallery
```

## 技術棧

| 層 | 技術 | 說明 |
|---|---|---|
| 後端 | FastAPI (Python) | Router / Service / Repository 分層，Pydantic 驗證 |
| Agent | LangGraph | 節點：判斷 → 查 SQL / 查向量 → 組合回答；可重試 |
| LLM | Claude Platform API | 理解問題、組合回答（已買 credits） |
| Embedding | sentence-transformers 本地模型 | Claude 沒有 embedding API；用 multilingual 384 維，支援中文，免 key |
| 資料庫 | PostgreSQL + pgvector | metadata 一張表，embedding 一欄 |
| 前端 | React | 聊天輸入 + 照片 gallery |

## 資料模型

```sql
CREATE TABLE photos (
  id SERIAL PRIMARY KEY,
  file_path TEXT NOT NULL,
  taken_at TIMESTAMP,          -- EXIF 時間
  latitude DOUBLE PRECISION,   -- EXIF GPS
  longitude DOUBLE PRECISION,
  place_name TEXT,             -- GPS 反查地名（離線或手動標）
  camera TEXT,
  ai_tags TEXT,                -- vision 產生的標籤，如「海邊 夕陽 人物」
  ai_description TEXT,         -- 一句話描述
  embedding VECTOR(384)        -- ai_description 的向量
);
CREATE INDEX ON photos USING ivfflat (embedding vector_cosine_ops);
```

## Ingestion Pipeline（一次性 + 增量）

1. 掃描本地照片資料夾（jpg/png/heic 轉 jpg）
2. 讀 EXIF：時間、GPS、相機型號（Pillow / exifread）
3. Vision 標籤：用 Claude vision 看圖產標籤 + 一句話描述（批次，控制成本；先跑 200 張 demo 量）
4. sentence-transformers 把描述轉 embedding
5. 寫入 PostgreSQL；已存在的 file_path 跳過（增量）

隱私：照片只存本地，vision 呼叫只傳縮圖；不接受就改本地 vision 模型，spec 預留介面。

## LangGraph 設計

State：`question, route, sql_results, vector_results, answer`

節點：
- `classify`：Claude 判斷查詢類型（metadata / semantic / mixed），抽出時間、地點條件
- `query_sql`：依條件組參數化 SQL（只讀、參數綁定，禁止字串拼接）
- `query_vector`：問題轉 embedding，pgvector cosine 相似度 top 20
- `combine`：混合查詢取交集；結果太少時放寬條件重查一次（迴圈示範）
- `answer`：Claude 組合回答，附照片 id 清單

邊：classify 依 route 分支；combine 結果為空 → 回 classify 放寬條件（最多 1 次）。

## API

- `POST /chat` {question} → {answer, photos: [{id, file_path, taken_at, place_name}]}
- `GET /photos/{id}/thumb` → 縮圖
- `POST /ingest` {folder} → 觸發 ingestion（本地用）

## Demo 問題（驗收標準）

1. SQL 型：「2025 年夏天拍的照片」→ 時間範圍正確
2. 語意型：「有夕陽的海邊照」→ 標籤命中
3. 混合型：「在日本拍的食物照片」→ 地點 + 語意交集
4. 放寬型：查不到時自動放寬並說明

## 建置步驟（VS Code + Claude Code）

1. docker compose 起 PostgreSQL + pgvector
2. ingestion script 先跑通 50 張，檢查 EXIF 和標籤品質
3. FastAPI 骨架：/chat 先回假資料
4. LangGraph 三節點接上，classify 用 Claude
5. React 前端：輸入框 + gallery
6. 跑四個 demo 問題，修到答案正確
7. README：架構圖、demo 截圖、技術決策（為什麼本地 embedding、為什麼 LangGraph）

## 面試講法

「我做了一個個人照片查詢 agent，用自然語言找照片。EXIF metadata 存 PostgreSQL，AI 標籤做 embedding 存 pgvector，LangGraph 路由：時間地點走 SQL，語意走向量搜尋，混合就兩邊查取交集。FastAPI 後端，Claude 做理解和回答，embedding 用本地模型因為 Claude 沒有 embedding API。」

誠實邊界：做完哪步講哪步；未完成前講「正在做，架構設計完成」。
