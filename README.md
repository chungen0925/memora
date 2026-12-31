# Memora

協助你管理龐大個人照片庫的 AI agent：用一句話找到照片、認得照片裡的人，並找出重複與相似的照片，建議可以清掉哪些。

**從手機到影片的完整流程**：iPhone 整批匯出 → 依年月與類型分類進照片庫（內容雜湊去重）→ Claude 在預算內標籤、可中斷續跑 → 中文搜尋、人臉、讀字、智慧清理 → 依時間與 GPS 自動切出每一趟出遊 → 一句「幫我剪濟州島的 Vlog」就挑出清楚、不重複的照片剪成影片。詳見 [匯入 iPhone 照片庫](#匯入-iphone-照片庫)。


用一句話找照片：「2025 年夏天拍的照片」「有夕陽的海邊照」「媽媽在海邊的照片」，或用英文問 "food photos taken in Japan"。

Agent 會先判斷問題在問什麼：時間、地點、照片裡的人走 SQL，畫面內容走向量搜尋，兩種都有就先篩選再依語意排序；查不到時自動放寬一次條件，並說明放寬了什麼。問題可以用中文或英文，回答跟著問題的語言。可以接著追問：問完「在日本拍的照片」再說「只要大阪的」，會沿用上一輪的條件再縮小。

照片裡的臉會在本機偵測並分組，替一張臉取名字之後，長得像的臉會自動套上同一個名字。

照片上的文字（招牌、菜單、票券、看板）也會被讀出來：可以問「寫著江爸豆花的招牌」「有 LOTTERIA 招牌的照片」。讀字用 Azure AI Document Intelligence（`prebuilt-read`），還沒設定 Azure 時改由 Claude 讀。

**別的 agent 也能找 Memora 要照片**：Memora 依照 [A2A（Agent2Agent）協定](https://a2a-protocol.org) 對外提供 agent 名片和 JSON-RPC 端點。附了一個示範用的「旅遊日記 agent」：它只知道 Memora 的網址，透過 A2A 跟 Memora 要某一趟出遊的精選照片和 Vlog，再寫成遊記、附上影片連結；Memora 找不到那趟出遊時，就改成搜尋照片並追問（例如「只要晚上的」）。別的 agent 要求清理照片時，Memora 會停下來等使用者自己回答，而且就算同意也只放進清理清單，不會刪任何檔案。

**智慧清理建議**：找出重複的照片（縮小、重新存檔、調亮的副本）和幾秒內連拍的相似照片，每組建議保留哪一張，Claude 會看過照片並說明每一張的理由（例如「明顯模糊」「右側人物被切邊」）。Memora 不會自動刪除任何照片：每一張都要你按下同意，才會列入清理清單；要移到資源回收區還要再確認一次，30 天內都能還原。原始規格見 [photo-agent-project-spec.md](photo-agent-project-spec.md)。

![首頁](docs/screenshots/00-home.png)

## Demo

| 問題 | 路線 | 結果 |
|---|---|---|
| 2025 年夏天拍的照片 | metadata → SQL | 只回傳 2025/6/1～8/31 拍的照片 |
| 有夕陽的海邊照 | semantic → 向量搜尋 + Claude 判斷 | 只回傳真的有夕陽的照片 |
| 在日本拍的食物照片 | mixed → 先篩日本，再語意排序 | 日本拍的、畫面有食物的照片 |
| 2025 年在京都拍的照片 | 查不到 → 放寬一次 | 改成不限年份，回答開頭說明放寬了什麼 |
| Food photos taken in Japan | 英文問題，同樣走 mixed | 用英文回答 |
| 清理頁 | 重複 + 連拍分組 → Claude 看圖挑選 | 每組一張建議保留、其餘建議清理，附理由；同意後才列入清單 |
| 在日本拍的照片 → 只要大阪的 | 追問，沿用上一輪條件 | 只剩大阪的 3 張 |
| 移到資源回收區 | 同意清理 → 確認對話框 | 檔案移到 `photos/.trash`，30 天內可還原 |
| 寫著江爸豆花的招牌 | 照片上的文字 → SQL | 只回傳招牌上真的有這幾個字的照片；檢視照片時列出讀到的每一行字 |
| 旅遊日記 agent：大阪 → 只要晚上的 | 另一個 agent 透過 A2A 呼叫 Memora | 拿到 3 張大阪夜景，追問沿用同一個 context，再寫成遊記 |
| 旅遊日記 agent：`--cleanup` | A2A 任務停在 input-required | 列出 4 張建議清理的照片，等使用者回答；回「不要」就完全不變 |
| 有媽媽的照片 | 人物 → SQL | 只回傳有被標成「媽媽」的臉的照片；還沒有人叫這個名字時，會提醒到「人物」頁命名 |
| 幫我剪京都的 Vlog，橫式的 | vlog → 找出遊 → 背景剪輯 | 找到「2023-11 京都」，連拍的兩張副本不用，剪好在回答裡直接播放 |
| 旅遊日記 agent：京都 | A2A `trip_highlights` | 拿到京都的精選照片和剪好的 Vlog 網址，寫成遊記並附上連結 |

<details open>
<summary>截圖</summary>

![2025 年夏天](docs/screenshots/01.png)
![有夕陽的海邊照](docs/screenshots/02.png)
![在日本拍的食物照片](docs/screenshots/03.png)
![2025 年在京都，自動放寬](docs/screenshots/04.png)
![智慧清理建議](docs/screenshots/05-cleanup.png)
![移到資源回收區前的確認](docs/screenshots/06-trash-confirm.png)

</details>

截圖裡的照片是 Wikimedia Commons 上的公開授權照片，作者與授權見 [docs/PHOTO_CREDITS.md](docs/PHOTO_CREDITS.md)。

## 架構

```mermaid
flowchart LR
    UI["React<br/>聊天框 + 照片牆"] -->|POST /api/chat| API["FastAPI<br/>Router → Service → Repository"]
    API --> G

    subgraph G["LangGraph agent"]
        direction LR
        C["classify<br/>Claude 規劃搜尋條件"] -->|metadata| S["query_sql<br/>時間 / 國家 / 城市 / 人物"]
        C -->|semantic / mixed| V["query_vector<br/>mixed 先篩選再排序"]
        S --> M["combine<br/>Claude 判斷哪些真的相關"]
        V --> M
        M -->|查不到，最多一次| C
        M --> A["answer<br/>Claude 組合回答"]
        C -->|vlog| VL["make_vlog<br/>找出遊 → 選片 → ffmpeg"]
    end

    S --> DB[("PostgreSQL + pgvector")]
    V --> DB
    V -.->|問題轉向量| E["multilingual-e5-small<br/>本機執行"]
```

從 iPhone 到 Vlog：

```mermaid
flowchart LR
    P["iPhone<br/>影像擷取匯出"] --> O["organize<br/>年月 / 類型分類<br/>內容雜湊去重"]
    O --> I["ingest<br/>新檔才進庫、搬家只改路徑<br/>Live Photo 一筆、影片抽封面"]
    I --> TG["tagging<br/>預算上限、可中斷<br/>失敗重試、batch 半價"]
    TG --> SR["搜尋 · 人臉 · 讀字 · 清理"]
    SR --> TR["trips<br/>離家 50km、間隔 48h<br/>自動命名"]
    TR --> VG["vlog<br/>不重複、不模糊、有人臉<br/>每天都有"]
    VG --> A2A["A2A<br/>旅遊日記 agent"]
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
    F --> FD["本機人臉偵測 YuNet<br/>+ 人臉向量 SFace 128 維"]
    FD --> GR["分組相似的臉<br/>比對已命名的人"]
    GR --> FDB[("faces / persons 表")]
    T --> Q["本機量測<br/>感知雜湊、清晰度、尺寸"]
    Q --> CL["清理建議<br/>分組 → Claude 挑選 → 使用者同意"]
```

| 層 | 技術 | 位置 |
|---|---|---|
| 前端 | React 19 + Vite + TypeScript | [frontend/src](frontend/src) |
| API | FastAPI，Router / Service / Repository 分層 | [routes.py](backend/app/routes.py)、[services.py](backend/app/services.py)、[repository.py](backend/app/repository.py) |
| Agent | LangGraph，六個節點（含剪 Vlog） | [agent.py](backend/app/agent.py)、[claude.py](backend/app/claude.py) |
| LLM | Claude Haiku 5.5（`claude-haiku-5-5`） | 設定在 [config.py](backend/app/config.py) |
| Embedding | `intfloat/multilingual-e5-small`，本機執行 | [embedding.py](backend/app/embedding.py) |
| 資料庫 | PostgreSQL 17 + pgvector（HNSW 索引） | [001_photos.sql](backend/db/init/001_photos.sql)、[004_trash_and_indexes.sql](backend/db/init/004_trash_and_indexes.sql) |
| 匯入 | Pillow、pillow-heif、reverse_geocoder、ffprobe/ffmpeg（影片） | [ingest.py](backend/app/ingest.py)、[media.py](backend/app/media.py)、[organize.py](backend/app/organize.py)、[exif.py](backend/app/exif.py)、[vision.py](backend/app/vision.py)、[006_ingest.sql](backend/db/init/006_ingest.sql) |
| 人臉 | OpenCV YuNet（偵測）+ SFace（辨識），本機執行 | [faces.py](backend/app/faces.py)、[002_faces.sql](backend/db/init/002_faces.sql) |
| 清理 | 感知雜湊（DCT pHash）、Laplacian 清晰度、Claude 看圖挑選 | [cleanup.py](backend/app/cleanup.py)、[003_cleanup.sql](backend/db/init/003_cleanup.sql) |
| 照片文字 | Azure AI Document Intelligence `prebuilt-read`（未設定時用 Claude）、pg_trgm | [ocr.py](backend/app/ocr.py)、[005_photo_text.sql](backend/db/init/005_photo_text.sql) |
| Agent 對 agent | A2A 協定 1.0（官方 `a2a-sdk`），JSON-RPC | [a2a_agent.py](backend/app/a2a_agent.py)、示範呼叫方 [travel_diary.py](backend/demo_agents/travel_diary.py) |
| 資源回收區 | 確認後才移動、30 天內還原、到期才清掉 | [trash.py](backend/app/trash.py) |
| 標籤佇列 | 狀態機 + 預算 + 用量紀錄，Message Batches | [tagging.py](backend/app/tagging.py)、[007_tagging.sql](backend/db/init/007_tagging.sql) |
| 出遊 | 依時間與 GPS 分段（家的位置自動判斷）、可改名 / 合併 / 拆分 | [trips.py](backend/app/trips.py)、[008_trips.sql](backend/db/init/008_trips.sql) |
| Vlog | 重用清理分組、清晰度、人臉選片；ffmpeg + Pillow 字卡；背景工作 | [vlog.py](backend/app/vlog.py)、[009_vlogs.sql](backend/db/init/009_vlogs.sql) |
| 評估 | 固定題庫，算 precision / recall / 路線正確率 | [evaluate.py](backend/app/evaluate.py)、[questions.json](backend/eval/questions.json)、[results.md](backend/eval/results.md) |

## 技術決策

**為什麼 embedding 用本機模型？** Claude 沒有 embedding API。`multilingual-e5-small` 支援中文、384 維、約 470 MB，在 Mac 的 GPU 上幾秒就能算完所有照片，不花錢，描述也不會離開電腦。

**為什麼用 LangGraph？** 流程有分支（三種查詢路線）和迴圈（查不到時回到 classify 放寬一次），用圖來表達比一串 if-else 清楚，每個節點也能單獨測試。迴圈上限寫在 `MAX_RELAX`，不會無限重查。

**為什麼混合查詢「先篩選再排序」，而不是兩邊各查再取交集？** 交集的做法是向量先取前 20 名，再和 SQL 結果比對。如果日本的食物照片排在第 21 名以後，就會被漏掉。先用 SQL 條件篩選、再對剩下的照片做語意排序，就不會有這個問題。

**為什麼要讓 Claude 判斷相關性，而不是設分數門檻？** 實測時資料庫裡完全沒有海邊照片，搜尋「海邊夕陽」的最高分仍有 0.84，正確結果也只有 0.85～0.90，差距太小，設不出可靠的門檻。向量搜尋一定會回傳「最接近的」，所以 `combine` 節點把候選照片的描述交給 Claude，只留下真的符合的。

**為什麼用 Haiku？** 標籤和查詢規劃都是簡單任務。實測 Haiku 看一張縮圖約 1,600 個輸入 token，每張不到 0.01 台幣；一次查詢呼叫 2～4 次 Claude，約 0.003 美元。模型名稱是設定值，品質不夠時改一行就能換成 Sonnet 或 Opus。

**人臉辨識怎麼做？** 用 OpenCV 內建的 YuNet 找臉、SFace 把每張臉轉成 128 維向量，存在 pgvector。模型檔共約 39 MB，第一次執行時下載並核對 SHA-256；授權是 MIT / Apache 2.0，pip 直接安裝，不用編譯 dlib。Claude 不做人臉辨識，臉也不送到雲端。

- **只用夠大的臉**：偵測時用長邊 2048px 的原圖，小於 40px 的臉丟掉。實測保留小臉時，陌生人之間有 82 對被判成同一人；丟掉之後剩 1 對。
- **門檻 0.42**：SFace 官方建議的餘弦相似度是 0.363，但範例照片庫的陌生人最高到 0.395，所以拉高一點。
- **同一張照片不會出現同一個人兩次**：分組時兩張臉在同一張照片就不合併；自動命名時，一張照片裡同一個名字只給最像的那張臉。
- **名字由使用者決定**：程式只負責「這幾張臉長得像」，替一張臉命名後，其他照片裡夠像的臉自動套用。配錯時在人物頁點掉，那張臉之後就不會再被自動命名。
- **找人走 SQL**：「有媽媽的照片」是精確條件，跟日期、國家一樣放在 WHERE；放寬條件時永遠保留人物。

**智慧清理怎麼判斷？**

- **重複**：每張縮圖算 64 位元的感知雜湊（DCT pHash），差 8 個位元以內就是同一張照片，不管拍攝時間差多久。縮小、重新壓縮、調亮的副本都抓得到。
- **連拍相似**：拍攝時間相差 2 分鐘內，而且雜湊差 20 個位元以內。範例照片庫裡最接近的兩張無關照片差 18 個位元，但拍攝時間差好幾年，所以時間條件是必要的。
- **先本機挑、再請 Claude 看**：本機依清晰度（Laplacian 變異數）和解析度先挑一張；按「請 AI 檢查」後，Claude Haiku 看同一組的縮圖，挑出值得保留的（閉眼、切邊、模糊這些數字看不出來），每張附中英文理由。結果依「這組有哪幾張照片」快取，不會重複付費。
- **重複照片優先保留原檔**：清晰度數字會被亮度和對比影響，所以提示詞要 Claude 優先保留解析度最高、檔案最大的原始檔。
- **一定要使用者同意**：Claude 至少保留每組一張；使用者可以整組同意、逐張改成保留，或復原。同意的照片只會進入清理清單（可下載成文字檔）。

**照片上的文字怎麼讀、怎麼搜？**

- **為什麼要讀字**：旅行照裡很多資訊只寫在畫面上，例如店名、菜單、車票上的站名。Claude 寫的一句描述只會提到最明顯的字，招牌角落的店名、菜單上的品項都會漏掉。
- **兩種引擎，同一種輸出**：`.env` 設了 `AZURE_DOCINTEL_ENDPOINT` 就用 Azure AI Document Intelligence 的 `prebuilt-read`，否則用 Claude。兩者都輸出「一行一行的文字」，搜尋不用管是誰讀的。
  - Azure 讀原圖：先縮到長邊 2048px、重新存檔去掉 EXIF，GPS 不會送出去。每行文字有位置（存成 0～1 的比例，跟原圖大小無關）和信心分數（取這行裡最低的字）。
  - Claude 讀 1024px 縮圖：只有文字，沒有位置和信心分數；字小的時候容易讀錯（範例裡「饒河街創始店」被讀成「曉河街剔始店」）。這正是要用專門 OCR 的理由。
- **兩條搜尋路徑**：
  - 問「寫著 XX」時，規劃器把 XX 照照片上印的原文填進 `text`（「星巴克」→ `STARBUCKS`），用 SQL 比對。比對前兩邊都轉小寫、去掉空白，所以「江爸 豆花」也找得到；用 pg_trgm 的 GIN 索引，照片多也不用整表掃描。
  - 讀到的文字也接在描述後面一起轉成向量，所以沒說「寫著」的問題也能靠文字找到。
- **讀錯的保險**：文字條件查不到時，放寬會把它改成畫面內容再查一次；檢視照片時，信心低於 0.8 的那行標成黃色。

**刪除為什麼要分三步？** 同意 → 確認 → 30 天後才真的清掉。

- **網頁只能「移到資源回收區」**：按鈕會先跳出確認框，列出張數、總大小和縮圖；取消鍵是預設焦點，按 Esc 也會取消。API 要求 `confirm: true`，少了就回 422。
- **只移動已同意的照片**：就算有人直接呼叫 API，沒按過同意的照片、不在 photos/ 底下的檔案都會被跳過並說明原因。
- **移動，不是刪除**：檔案搬到 `photos/.trash/`，資料庫記下時間；搜尋、人物、清理頁都看不到它。寫資料庫失敗時檔案會搬回原處。
- **30 天內可還原**：還原後自動改成「保留」，之後不會再被建議清理。
- **永久刪除只能在終端機做**：`python -m app.trash --purge` 先列出過期的照片，加 `--yes` 才真的刪；網頁上沒有永久刪除的按鈕。

**追問怎麼做？** 前端把最近 4 輪的問題和當時的搜尋條件一起送出，Claude 規劃時判斷新問題是不是追問：是的話以上一輪條件為基礎修改（「只要大阪的」只改地點），否則重新開始。「新對話」按鈕清掉歷史。條件是結構化的 JSON，不必把整段回答塞回提示詞。

**怎麼知道搜尋準不準？** [eval/questions.json](backend/eval/questions.json) 是 15 個問題（含 1 個追問、5 個找照片上文字的問題），各用中文、英文問一次。每題列出一定要找到的照片，以及「找到也可以」的照片（不算錯）。`python -m app.evaluate` 跑一次約 1 美分，結果寫到 [eval/results.md](backend/eval/results.md)。目前 30 次的 precision 都是 1.00、recall 平均 0.99（「台灣的夜市」中文問題偶爾漏一張：那張照片滿是建案廣告，Claude 判斷時會被干擾），路線全對，中位延遲約 4 秒。不過題目是看過照片後才出的、照片庫只有 44 張，這是基準線，不代表換成大照片庫也一樣；改提示詞或換模型時重跑，分數掉了就知道。

**照片很多時怎麼辦？**

- **HNSW 向量索引**：照片和臉的向量都建了 HNSW 索引；並開啟 `hnsw.iterative_scan`，混合查詢先篩條件時，索引掃描不會因為過濾掉太多而回傳不足。
- **批次標籤**：`python -m app.vision --batch` 改用 Message Batches API，一次送出所有待標籤的照片，價格是一般呼叫的一半，通常幾分鐘內完成（最晚 24 小時）。實測一張照片 44 秒完成。

**別的 agent 怎麼用 Memora？（A2A）**

- **名片**：`GET /.well-known/agent-card.json` 列出三個技能：`search_photos`（找照片）、`cleanup_suggestions`（清理建議）、`trip_highlights`（出遊精選與 Vlog），以及 JSON-RPC 端點 `/a2a`。呼叫方讀名片就知道 Memora 會什麼、怎麼連，不必知道資料庫或內部 API。
- **找照片**：跟網頁聊天用同一個 agent。回傳一段文字回答，加一份 JSON（每張照片的 id、路徑、時間、地點、描述、人物、照片上的字、縮圖網址），呼叫方的程式可以直接用。
- **追問**：同一個 A2A context 裡的訊息算同一段對話，Memora 記得最近 4 輪的條件，跟網頁的追問一樣。
- **出遊精選與 Vlog**（`trip_highlights` 技能）：說出遊的地點或年月（「濟州島的精選照片和 Vlog」），Memora 回傳那趟出遊與 12 張精選照片（跟剪 Vlog 同一套選片：清楚、不重複、每天都有）；訊息提到 Vlog / 影片時會等影片剪好，附上網址。沒有對應的出遊時當成一般搜尋。
- **清理要使用者本人回答**：任務會停在 A2A 的 `input-required` 狀態，呼叫方要把問題轉給使用者，再把回答送回同一個任務。只接受明確的「同意」或「不要」，其他回答會再問一次。同意也只是放進清理清單；移到資源回收區只能在 Memora 的清理頁按確認，A2A 沒有任何會搬動或刪除檔案的路徑。
- **為什麼不把 Memora 內部拆成好幾個 agent？** 搜尋、人臉、讀字、清理拆開只會多出網路呼叫和延遲，功能不會變好。A2A 用在真的需要跨 agent 的地方：讓 Memora 之外的 agent 來用它。
- **跟 MCP 的差別**：MCP 是 agent 呼叫工具，A2A 是 agent 跟 agent 協作，有任務狀態、可以來回對話，清理這種「要等人回答」的流程剛好用得上。

**中英文都能問**：照片描述是繁體中文，所以不管問題是哪種語言，Claude 規劃時都把畫面內容翻成繁中再轉向量，查詢語言和資料語言一致；地名一律轉英文對資料庫。回答和「Agent 的理解」用問題本身的語言（人名不算）。

**隱私**：照片原檔只讀不改，也不上傳。傳給 Claude 的是長邊 1024px、已移除 EXIF（含 GPS）的縮圖。地名反查用離線資料庫，embedding 也在本機計算。

### 與原始 spec 的差異

- 混合查詢改成先篩選再排序（原本是各取前 20 名取交集），理由如上。
- 不用分數門檻，改由 Claude 判斷相關性，理由如上。
- 不建 `ivfflat`，改用 HNSW：不必先有資料才能建索引，召回率也較好。
- 新增 `country_code` 欄位，查「日本」用國家碼比對，不靠地名字串。
- `file_path` 加上 UNIQUE，用來跳過已匯入的照片。
- Python 固定 3.12，AI 套件對更新版本的支援還不完整。
- 新增人臉辨識與人物搜尋、智慧清理建議、照片文字、A2A（spec 都沒有），以及中英文問題。

## 啟動

需要 Docker、[uv](https://docs.astral.sh/uv/) 和 Node.js。

```sh
# 1. 資料庫（port 5434）
cp .env.example .env              # 第一次才需要，改掉資料庫密碼
docker compose up -d --wait
# 既有的資料庫要補上人臉的資料表（新建的容器會自動建立）：
docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < backend/db/init/002_faces.sql
docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < backend/db/init/003_cleanup.sql
docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < backend/db/init/004_trash_and_indexes.sql
docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < backend/db/init/005_photo_text.sql
docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < backend/db/init/006_ingest.sql
docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < backend/db/init/007_tagging.sql
docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < backend/db/init/008_trips.sql
docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < backend/db/init/009_vlogs.sql
(cd backend && uv run python -m app.ingest --backfill-hash)   # 補上舊照片的內容雜湊

# 2. Claude API 登入
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
#    （選用）Azure AI Document Intelligence：在 Azure Portal 建一個 Document Intelligence 資源（F0 免費方案即可），
#    把「金鑰和端點」頁的值填進 .env 的 AZURE_DOCINTEL_ENDPOINT、AZURE_DOCINTEL_KEY。不填就由 Claude 讀字。

# 3. 匯入照片：放進 photos/ 底下的任一資料夾
cd backend
uv run python -m app.ingest ../photos     # EXIF、地名、縮圖
uv run python -m app.vision               # Claude 標籤；照片多時加 --batch，半價
uv run python -m app.ocr                  # 讀照片上的文字（Azure 或 Claude）；--engine claude 可以指定
uv run python -m app.embedding            # 本機向量
uv run python -m app.faces                # 本機人臉偵測與分組
uv run python -m app.cleanup              # 本機量測與分組；加 --review 請 Claude 看圖挑選

# 4. 後端（port 8010）
uv run uvicorn app.main:app --host 127.0.0.1 --port 8010

# 5. 前端（port 5180），另開一個終端機
cd frontend && npm install && npm run dev

# 6.（選用）用另一個 agent 透過 A2A 呼叫 Memora，後端要先啟動
cd backend
uv run python -m demo_agents.travel_diary 京都                  # 精選照片 + Vlog，寫成遊記（會呼叫 Claude）
uv run python -m demo_agents.travel_diary 大阪 --then 只要晚上的   # 沒有這趟出遊時改成搜尋，再追問
uv run python -m demo_agents.travel_diary --cleanup               # 清理建議，等你回答「同意」或「不要」
```

打開 http://127.0.0.1:5180 。

## 測試

```sh
cd backend
uv run pytest            # 單元與整合測試，不呼叫 Claude、不花錢（需要資料庫）
uv run pytest -m demo    # 四個 demo 問題各用中文、英文問一次，會呼叫 Claude（約 0.02 美元）
uv run python -m app.evaluate   # 搜尋品質評估，寫到 eval/results.md（約 0.01 美元）
```

| 測試 | 涵蓋 |
|---|---|
| [test_ingest.py](backend/tests/test_ingest.py) | EXIF、南緯西經、HEIC、轉正方向、壞檔不中斷、重跑跳過、同內容換檔名只存一筆、搬位置保留標籤、中斷重跑只補新的、回收區與已清掉的照片不會回來、PNG 是截圖、Live Photo 一筆帶影片、影片讀時間地點並產生封面、開原檔的掃描跳過影片、縮圖資料夾不能跨資料庫 |
| [test_organize.py](backend/tests/test_organize.py) | 依年月/類型分類、.AAE 跟著照片、預覽不動檔案、複製不搬移、匯出裡的重複與第二次執行都跳過、撞名時 Live Photo 一起改名、資料庫已有的照片連同影片跳過、CSV 報告 |
| [test_tagging.py](backend/tests/test_tagging.py) | 只送照片與 Live Photo、失敗重試三次後放棄、預算不超過、中斷後保留已標的並記錄花費、沒收回的 batch 下次收回不重送、batch 依預算限制張數、進度統計（假 client） |
| [test_trips.py](backend/tests/test_trips.py) | 濟州島 12/29–1/5 切成一趟並命名「2026-12 濟州島」、換城市不切、隔兩天以上或回家就切、太少不算、家看天數不看張數、重跑結果一樣、改名後重跑保留並補新照片、拆分與合併、設定的家優先 |
| [test_vlog.py](backend/tests/test_vlog.py) | 排除截圖與已同意清理、連拍只留最清晰、模糊照相對整趟排除、每天都有且有人臉優先、影片最多三分之一、實際出片（直式尺寸、HEIC 轉正、沒有聲音的影片、背景音樂循環後裁切）、中文字卡、工作紀錄、沒照片的出遊回報原因、音樂只能用 music 資料夾裡的檔案 |
| [test_vision.py](backend/tests/test_vision.py) | 標籤寫入、拒絕回應不寫入、已標籤不重送、批次模式（被截斷、失敗的請求不寫入）（假 client） |
| [test_embedding.py](backend/tests/test_embedding.py) | 向量維度與正規化、中文問題找到對的描述 |
| [test_agent.py](backend/tests/test_agent.py) | 三條搜尋路線與 Vlog 路線（找到出遊並開始剪、多趟符合用最近的、找不到就說明、從句子裡認出出遊）、混合先篩選、放寬最多一次、萬用字元當一般文字、人物條件、放寬不丟人物、沒命名的人不放寬、追問帶上前幾輪的條件（假 Claude） |
| [test_faces.py](backend/tests/test_faces.py) | 相似的臉分成一組、同一張照片不合併、門檻、命名後自動套用、名字不分大小寫、手動移除後不再自動命名、真實照片鏡像縮小後仍認得出同一張臉 |
| [test_cleanup.py](backend/tests/test_cleanup.py) | 雜湊抓得到縮小/壓縮/調亮的副本、不同照片距離夠遠、模糊降低清晰度、重複不看時間、連拍要時間接近、挑最大副本與最清晰的連拍、Claude 理由不出現照片編號、至少保留一張、同意→清單→復原、照片不會被刪 |
| [test_trash.py](backend/tests/test_trash.py) | 只移動已同意的照片、不碰 photos/ 以外的檔案、搬移失敗會復原、還原後改成保留、過期才清、搜尋看不到回收區的照片、Live Photo 的影片跟著進出回收區、清掉後記住內容雜湊 |
| [test_ocr.py](backend/tests/test_ocr.py) | Azure 結果轉成比例位置與最低信心、送 `prebuilt-read`、送出的圖沒有 EXIF 且縮小、Claude 讀字、讀字失敗不中斷、文字比對不分大小寫空白、萬用字元當一般文字、文字進向量（假 client） |
| [test_a2a.py](backend/tests/test_a2a.py) | 用官方 A2A client 呼叫：名片列出三個技能、回傳照片 JSON、同一個 context 追問帶上條件、清理停在 input-required、回答不明確再問一次、同意只列清單、拒絕不變更、旅遊日記 agent 全流程、出遊精選與橫式 Vlog、提到「剪」但沒有出遊時當成搜尋、旅遊日記用精選照片並附上 Vlog 連結（假後端） |
| [test_evaluate.py](backend/tests/test_evaluate.py) | 評估的計分方式 |
| [test_api.py](backend/tests/test_api.py) | 縮圖、輸入驗證、`/ingest` 只能讀 photos/ 底下、人物 API 與臉部裁切、清理 API、回收區沒有確認就 422、歷史最多 6 輪 |
| [test_demo.py](backend/tests/test_demo.py) | spec 的四個 demo 問題，中英文各一次，並檢查回答語言 |

## 已知限制

- 沒有 GPS 的照片無法用地點查到（例如截圖或某些相機），之後可以加手動標地點。
- 沒有 EXIF 時間的截圖，資料庫裡的拍攝時間是空的（分類時會退回檔名、Spotlight、修改時間來決定放哪個月）。
- 影片的標籤是看封面那一格產生的，不代表整段影片。
- 出遊中間超過兩天沒拍照會被切成兩趟，住在家附近 50 公里內的小旅行不算出遊；都可以在出遊頁合併，或用 API 拆分。前端目前只做了改名，合併與拆分要用 API。
- 地名是英文（`Kyoto`），由 Claude 把「京都」轉成英文再查。
- `/ingest` 是同步執行，照片多時要等比較久；只在本機使用，也只綁定 127.0.0.1。
- 目前的 demo 照片是 Wikimedia Commons 的公開照片，正式展示應換成自己的照片庫。
- 範例照片裡每個人只出現一次，看不出跨照片認人的效果；放幾張自己或家人的照片進去才看得到。
- 背景路人（小於 40px 的臉）不會被辨識；側臉、戴口罩、小孩長大後的臉也可能認不出來。
- `python -m app.faces --rescan` 會重新偵測所有照片，已取的名字會清掉。
- 範例照片庫本身沒有重複照片，`photos/cleanup-demo/` 是用範例照片做出的副本與模擬連拍（說明在該資料夾的 README.txt），換成自己的照片後可以刪掉。
- 分組是兩兩比對，幾千張以內沒問題；照片到數萬張時要改用雜湊分桶。
- 評估題庫只有 15 題、44 張照片，題目是看過照片才出的；換成自己的照片庫要重寫題庫。
- 目前範例照片的文字是 Claude 讀的；設定 Azure 後執行 `python -m app.ocr --rescan` 重新讀。
- 文字比對是子字串比對，簡繁體、全形半形不會互相轉換（「臺北」找不到「台北」）。
- A2A 沒有驗證，只綁定 127.0.0.1；任務和對話記在記憶體，後端重啟就清掉。要給外部 agent 用，要先加上驗證（名片可以宣告 OAuth 等方式）並把任務存進資料庫。
- A2A 判斷要用哪個技能是看關鍵字（清理、重複 → 清理；精選、Vlog、影片、遊記 → 出遊精選），都沒有就當成找照片。
- A2A 要 Vlog 時會等影片剪完才回覆（照片多時要幾分鐘），呼叫方的逾時要設長一點；網頁聊天則是在背景剪，前端輪詢。
- 追問只記得條件，不記得上一輪回傳了哪些照片，所以「第二張再大一點」這種指著結果的追問做不到。

## 未來規劃

- 用票券、車票上讀到的日期和站名，補上沒有 GPS 的照片的時間地點。
- 同一批照片比較 Azure Document Intelligence 和 Claude 讀字的準確率、速度、成本。
- 匯入、標籤改成背景工作並顯示進度，搭配 `--batch` 處理上萬張照片。
- 清理的分組改用雜湊分桶（例如 BK-tree），不用兩兩比對。
- 清理類型再擴充：螢幕截圖、文件照片、過暗或過曝的照片。
- 在聊天框直接問「幫我找重複的照片」，由 agent 帶到清理頁。

## 用自己的照片測人臉辨識

範例照片裡每個人只出現一次，看不出跨照片認人。放進自己或家人的照片：

1. 挑 20～50 張，同一個人最好出現在 5 張以上，有正面也有側臉、不同年份更好。
2. 放進 `photos/` 底下新的資料夾，例如 `photos/family/`（這個資料夾不會進 git）。
3. 依序執行「啟動」第 3 步的指令（ingest → vision → embedding → faces → cleanup），已匯入的照片會跳過。
4. 打開「人物」頁，替一組臉取名字（例如「媽媽」），其他照片裡長得像的臉會自動套上同一個名字。
5. 檢查：點開人物，有配錯的臉就點掉，那張臉之後不會再被自動命名；回到搜尋問「有媽媽的照片」或 "photos of Mom at the beach"。
6. 如果同一個人被分成好幾組，把每一組都取同一個名字即可；如果不同人被併在一起，在人物頁把錯的臉點掉。

照片和臉都只在本機處理；只有長邊 1024px、去掉 GPS 的縮圖會送給 Claude 產生描述。

## 匯入 iPhone 照片庫

iPhone 整批匯出的幾千張照片，用另一個資料庫和照片資料夾，跟 demo 的 44 張分開：

```sh
# 0. 用「影像擷取」把 iPhone 匯出到 ~/Pictures/iPhone匯出（不要勾「匯入後刪除」）

# 1. 第一次：建立照片庫的資料庫
docker compose exec -T db sh -c 'createdb -U "$POSTGRES_USER" memora_library'
for f in backend/db/init/00*.sql; do
  docker compose exec -T db sh -c 'psql -q -U "$POSTGRES_USER" -d memora_library' < "$f"
done

# 2. 這個終端機改用照片庫（縮圖檔名是照片編號，每個資料庫要有自己的縮圖資料夾）
export POSTGRES_DB=memora_library PHOTO_ROOT=~/Pictures/照片庫 THUMB_DIR=data/thumbs-library
cd backend

# 3. 分類：先預覽，看 CSV 報告沒問題再 --apply（預設複製，匯出資料夾不動）
uv run python -m app.organize ~/Pictures/iPhone匯出 ~/Pictures/照片庫
uv run python -m app.organize ~/Pictures/iPhone匯出 ~/Pictures/照片庫 --apply

# 4. 匯入
uv run python -m app.ingest ~/Pictures/照片庫

# 5. Claude 標籤：有預算上限、可中斷續跑；幾千張建議用 --batch（半價）
uv run python -m app.tagging --status
uv run python -m app.tagging --budget 5 --batch

# 6. 其餘都在本機，不花錢
uv run python -m app.ocr && uv run python -m app.embedding && uv run python -m app.faces && uv run python -m app.cleanup

# 7. 切出每一趟出遊（前端「出遊」頁也可以按「重新偵測」）
uv run python -m app.trips

# 8. 剪 Vlog（前端出遊頁也有按鈕）；背景音樂放 data/music/ 給前端選
uv run python -m app.vlog --trip 3 --dry-run                 # 先看會用哪些照片
uv run python -m app.vlog --trip 3 --music ~/Music/song.mp3  # 輸出到 data/vlogs/
```

Vlog（[vlog.py](backend/app/vlog.py)）選片用的是 Memora 已經量好的資料，這是跟一般剪輯腳本的差別：

1. 排除截圖、已同意清理的照片。
2. 重複和連拍（清理功能的分組）每組只留一張：Claude 看過的組用 Claude 挑的，沒看過的用最清晰、最大的。
3. 排除模糊照：清晰度低於這趟中位數的 35%。
4. 分數 = 清晰度（相對這趟的中位數，最多算到 1.5 倍）+ 有人臉加分。
5. 把整趟時間軸切成 N 等份，每份挑最高分，所以每一天都會出現；影片最多佔三分之一。

接著用 ffmpeg 出片：片頭字卡（用 Pillow 畫，中文不需要 ffmpeg 的 drawtext）、照片每張 2 秒、影片取 4 秒、可加背景音樂並在結尾淡出。API 在背景剪（一次一支），前端每 2 秒查一次進度，剪好可以直接播放或下載。

出遊切分（[trips.py](backend/app/trips.py)）：

- 家 = 拍照天數最多的地點（約 25 公里的格子），也可以在 `.env` 設 `HOME_LATITUDE`、`HOME_LONGITUDE`。
- 離家 50 公里以上的照片依時間串起來，中間隔超過 48 小時、或拍到一張在家的照片，就切成下一趟；同一趟裡換城市不切（東京→大阪還是一趟）。
- 沒有 GPS 的照片（截圖等）拍在旅途中就併進去；少於 3 張不算一趟。
- 自動命名：月份 + 主要地區，常見地名用中文（`2026-12 濟州島`、`2026-10 東京、大阪`）。
- 可以重跑：改過名字、合併、拆分的出遊會鎖住，重跑不會動它，只會補進日期範圍內新匯入的照片。API：`GET /api/trips`、`GET /api/trips/{id}`、`PATCH`（改名）、`POST /api/trips/merge`、`POST /api/trips/{id}/split`、`POST /api/trips/detect`。

標籤佇列（[tagging.py](backend/app/tagging.py)）：

- 只標一般照片和 Live Photo；截圖靠讀到的文字搜尋（文字也會進向量），影片不標，兩者都不花錢。
- 每張標完立刻存，Ctrl-C 只會損失正在送的那一張；已送出的 batch 下次執行會先收回結果，不會重送、不會重複付費。
- 失敗的照片下次執行會重試，最多 3 次，之後標成 failed（`--retry-failed` 重新排入）。
- `--budget` 在下一張可能超過預算前就停；每次執行的 token 和花費記在 `tag_usage`，`GET /api/tagging` 看進度與累計花費。
- 價格設定在 [config.py](backend/app/config.py)（Haiku 5.5：每百萬 token 輸入 US$0.10、輸出 US$0.50，batch 半價）。

- 分類結果：`照片庫/2026/2026-12/Photos`、`Screenshots`、`Videos`、`LivePhotos`、`Other`。
- 判斷是不是同一張照片看內容（SHA-256），不看檔名：換了名字的同一張只存一份；之前清掉的照片，下次匯出也不會回來；在照片庫裡搬了檔案，重跑 ingest 只會更新路徑，標籤、人臉、文字都保留。
- 中斷後重跑只會補新的檔案；每月接上手機再匯出一次，同樣兩個指令即可。
- Live Photo 存成一筆照片，影片路徑記在 `live_video_path`，進出回收區時影片會跟著走。
- 影片只記時間、GPS、長度，用 ffmpeg 抽一格當封面縮圖；不做人臉、文字、重複偵測。
- 縮圖資料夾裡有 `.database` 標記，忘了設 `THUMB_DIR` 時 ingest 會拒絕執行，不會蓋掉另一個資料庫的縮圖。
- 要用照片庫啟動後端，在同一個終端機（有上面三個環境變數）啟動 uvicorn。

## 專案結構

```
backend/
  app/            FastAPI、agent、匯入流程
  db/init/        資料表定義（容器第一次啟動時執行）
  demo_agents/    示範用的旅遊日記 agent，透過 A2A 呼叫 Memora
  tests/
  eval/           搜尋品質評估題庫與結果
frontend/src/     React 介面
photos/           照片放這裡（不進 git）
data/thumbs/      縮圖（不進 git）
data/models/      人臉模型（第一次執行時下載，不進 git）
docs/             截圖與照片授權
```
