# 個人照片查詢 Agent

用自然語言找自己的照片。規格見 [photo-agent-project-spec.md](photo-agent-project-spec.md)。

## 進度

- [x] 0. 專案骨架
- [x] 1. PostgreSQL + pgvector
- [ ] 2a. 讀照片與 EXIF
- [ ] 2b. AI 標籤與 embedding
- [ ] 3. FastAPI 骨架
- [ ] 4. LangGraph agent
- [ ] 5. React 前端
- [ ] 6. Demo 問題驗收
- [ ] 7. 完整 README

## 與 spec 的差異

- 混合查詢：先用時間、地點篩選，再做語意排序（不取 top 20 交集，避免漏照片）
- 不建 `ivfflat` 索引：資料量小，精確搜尋更準
- 向量搜尋設相似度門檻，查不到才會觸發放寬
- 新增 `country_code` 欄位
- Python 固定 3.12

## 啟動

```sh
cp .env.example .env    # 第一次才需要，並改掉密碼
docker compose up -d --wait
cd backend && uv run pytest
```
