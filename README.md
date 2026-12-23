# 個人照片查詢 Agent

用一句話找照片：「2025 年夏天拍的照片」「有夕陽的海邊照」「在日本拍的食物照片」。

Agent 會先判斷問題在問什麼：時間、地點走 SQL，畫面內容走向量搜尋，兩種都有就先篩選再依語意排序；查不到時自動放寬一次條件，並說明放寬了什麼。原始規格見 [photo-agent-project-spec.md](photo-agent-project-spec.md)。

![首頁](docs/screenshots/00-home.png)

## Demo

| 問題 | 路線 | 結果 |
|---|---|---|
| 2025 年夏天拍的照片 | metadata → SQL | 只回傳 2025/6/1～8/31 拍的照片 |
| 有夕陽的海邊照 | semantic → 向量搜尋 + Claude 判斷 | 只回傳真的有夕陽的照片 |
| 在日本拍的食物照片 | mixed → 先篩日本，再語意排序 | 日本拍的、畫面有食物的照片 |
| 2025 年在京都拍的照片 | 查不到 → 放寬一次 | 改成不限年份，回答開頭說明放寬了什麼 |

<details open>
<summary>截圖</summary>

![2025 年夏天](docs/screenshots/01.png)
![有夕陽的海邊照](docs/screenshots/02.png)
![在日本拍的食物照片](docs/screenshots/03.png)
![2025 年在京都，自動放寬](docs/screenshots/04.png)

</details>

截圖裡的照片是 Wikimedia Commons 上的公開授權照片，作者與授權見 [docs/PHOTO_CREDITS.md](docs/PHOTO_CREDITS.md)。

## 架構

```mermaid
flowchart LR
    UI["React<br/>聊天框 + 照片牆"] -->|POST /api/chat| API["FastAPI<br/>Router → Service → Repository"]
    API --> G

    subgraph G["LangGraph agent"]
        direction LR
        C["classify<br/>Claude 規劃搜尋條件"] -->|metadata| S["query_sql<br/>時間 / 國家 / 城市"]
        C -->|semantic / mixed| V["query_vector<br/>mixed 先篩選再排序"]
        S --> M["combine<br/>Claude 判斷哪些真的相關"]
        V --> M
        M -->|查不到，最多一次| C
        M --> A["answer<br/>Claude 組合回答"]
    end

    S --> DB[("PostgreSQL + pgvector")]
    V --> DB
    V -.->|問題轉向量| E["multilingual-e5-small<br/>本機執行"]
```

匯入照片（`POST /api/ingest` 或命令列）：

```mermaid
flowchart LR
    F["照片資料夾<br/>jpg / png / heic"] --> X["讀 EXIF<br/>時間、GPS、相機"]
    X --> R["離線反查地名<br/>國家碼 + 城市"]
    X --> T["縮圖<br/>移除 EXIF"]
    T --> H["Claude Haiku 看縮圖<br/>標籤 + 一句描述"]
    H --> EM["本機 embedding<br/>384 維"]
    R --> DB[("photos 表")]
    EM --> DB
```

| 層 | 技術 | 位置 |
|---|---|---|
| 前端 | React 19 + Vite + TypeScript | [frontend/src](frontend/src) |
| API | FastAPI，Router / Service / Repository 分層 | [routes.py](backend/app/routes.py)、[services.py](backend/app/services.py)、[repository.py](backend/app/repository.py) |
| Agent | LangGraph，五個節點 | [agent.py](backend/app/agent.py)、[claude.py](backend/app/claude.py) |
| LLM | Claude Haiku 5.5（`claude-haiku-5-5`） | 設定在 [config.py](backend/app/config.py) |
| Embedding | `intfloat/multilingual-e5-small`，本機執行 | [embedding.py](backend/app/embedding.py) |
| 資料庫 | PostgreSQL 17 + pgvector | [001_photos.sql](backend/db/init/001_photos.sql) |
| 匯入 | Pillow、pillow-heif、reverse_geocoder | [ingest.py](backend/app/ingest.py)、[exif.py](backend/app/exif.py)、[vision.py](backend/app/vision.py) |

## 技術決策

**為什麼 embedding 用本機模型？** Claude 沒有 embedding API。`multilingual-e5-small` 支援中文、384 維、約 470 MB，在 Mac 的 GPU 上幾秒就能算完所有照片，不花錢，描述也不會離開電腦。

**為什麼用 LangGraph？** 流程有分支（三種查詢路線）和迴圈（查不到時回到 classify 放寬一次），用圖來表達比一串 if-else 清楚，每個節點也能單獨測試。迴圈上限寫在 `MAX_RELAX`，不會無限重查。

**為什麼混合查詢「先篩選再排序」，而不是兩邊各查再取交集？** 交集的做法是向量先取前 20 名，再和 SQL 結果比對。如果日本的食物照片排在第 21 名以後，就會被漏掉。先用 SQL 條件篩選、再對剩下的照片做語意排序，就不會有這個問題。

**為什麼要讓 Claude 判斷相關性，而不是設分數門檻？** 實測時資料庫裡完全沒有海邊照片，搜尋「海邊夕陽」的最高分仍有 0.84，正確結果也只有 0.85～0.90，差距太小，設不出可靠的門檻。向量搜尋一定會回傳「最接近的」，所以 `combine` 節點把候選照片的描述交給 Claude，只留下真的符合的。

**為什麼用 Haiku？** 標籤和查詢規劃都是簡單任務。實測 Haiku 看一張縮圖約 1,600 個輸入 token，每張不到 0.01 台幣；一次查詢呼叫 2～4 次 Claude，約 0.003 美元。模型名稱是設定值，品質不夠時改一行就能換成 Sonnet 或 Opus。

**隱私**：照片原檔只讀不改，也不上傳。傳給 Claude 的是長邊 1024px、已移除 EXIF（含 GPS）的縮圖。地名反查用離線資料庫，embedding 也在本機計算。

### 與原始 spec 的差異

- 混合查詢改成先篩選再排序（原本是各取前 20 名取交集），理由如上。
- 不用分數門檻，改由 Claude 判斷相關性，理由如上。
- 不建 `ivfflat` 索引：幾百張照片用精確搜尋更快也更準，資料量到數萬張再加 HNSW。
- 新增 `country_code` 欄位，查「日本」用國家碼比對，不靠地名字串。
- `file_path` 加上 UNIQUE，用來跳過已匯入的照片。
- Python 固定 3.12，AI 套件對更新版本的支援還不完整。

## 啟動

需要 Docker、[uv](https://docs.astral.sh/uv/) 和 Node.js。

```sh
# 1. 資料庫（port 5434）
cp .env.example .env              # 第一次才需要，改掉資料庫密碼
docker compose up -d --wait

# 2. Claude API 登入
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart

# 3. 匯入照片：放進 photos/ 底下的任一資料夾
cd backend
uv run python -m app.ingest ../photos     # EXIF、地名、縮圖
uv run python -m app.vision               # Claude 標籤
uv run python -m app.embedding            # 本機向量

# 4. 後端（port 8010）
uv run uvicorn app.main:app --host 127.0.0.1 --port 8010

# 5. 前端（port 5180），另開一個終端機
cd frontend && npm install && npm run dev
```

打開 http://127.0.0.1:5180 。

## 測試

```sh
cd backend
uv run pytest            # 單元與整合測試，不呼叫 Claude、不花錢（需要資料庫）
uv run pytest -m demo    # 四個 demo 問題端到端驗收，會呼叫 Claude（約 0.01 美元）
```

| 測試 | 涵蓋 |
|---|---|
| [test_ingest.py](backend/tests/test_ingest.py) | EXIF、南緯西經、HEIC、轉正方向、壞檔不中斷、重跑跳過 |
| [test_vision.py](backend/tests/test_vision.py) | 標籤寫入、拒絕回應不寫入、已標籤不重送（假 client） |
| [test_embedding.py](backend/tests/test_embedding.py) | 向量維度與正規化、中文問題找到對的描述 |
| [test_agent.py](backend/tests/test_agent.py) | 三條路線、混合先篩選、放寬最多一次、萬用字元當一般文字（假 Claude） |
| [test_api.py](backend/tests/test_api.py) | 縮圖、輸入驗證、`/ingest` 只能讀 photos/ 底下 |
| [test_demo.py](backend/tests/test_demo.py) | spec 的四個 demo 問題 |

## 已知限制

- 沒有 GPS 的照片無法用地點查到（例如截圖或某些相機），之後可以加手動標地點。
- 地名是英文（`Kyoto`），由 Claude 把「京都」轉成英文再查。
- `/ingest` 是同步執行，照片多時要等比較久；只在本機使用，也只綁定 127.0.0.1。
- 目前的 demo 照片是 Wikimedia Commons 的公開照片，正式展示應換成自己的照片庫。

## 專案結構

```
backend/
  app/            FastAPI、agent、匯入流程
  db/init/        資料表定義（容器第一次啟動時執行）
  tests/
frontend/src/     React 介面
photos/           照片放這裡（不進 git）
data/thumbs/      縮圖（不進 git）
docs/             截圖與照片授權
```
