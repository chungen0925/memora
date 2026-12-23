import { FormEvent, useEffect, useRef, useState } from "react";
import { ask, ChatResponse, Photo, Route, thumbUrl } from "./api";

const EXAMPLES = ["2025 年夏天拍的照片", "有夕陽的海邊照", "在日本拍的食物照片", "2025 年在京都拍的照片"];

const ROUTE_LABEL: Record<Route, string> = {
  metadata: "時間地點 · SQL",
  semantic: "畫面內容 · 向量搜尋",
  mixed: "混合 · 先篩選再語意排序",
};

interface Turn {
  id: number;
  question: string;
  result?: ChatResponse;
  error?: string;
}

function formatDate(value: string | null) {
  return value ? value.slice(0, 10) : "日期不明";
}

function formatPlace(photo: Photo) {
  if (!photo.place_name) return "地點不明";
  return photo.country_code ? `${photo.place_name} · ${photo.country_code}` : photo.place_name;
}

function Gallery({ photos, onOpen }: { photos: Photo[]; onOpen: (p: Photo) => void }) {
  if (photos.length === 0) return null;
  return (
    <ul className="gallery">
      {photos.map((photo) => (
        <li key={photo.id}>
          <button type="button" onClick={() => onOpen(photo)} aria-label={photo.description ?? "照片"}>
            <img src={thumbUrl(photo.id)} alt={photo.description ?? ""} loading="lazy" />
          </button>
          <span className="caption">
            {formatDate(photo.taken_at)} · {formatPlace(photo)}
          </span>
        </li>
      ))}
    </ul>
  );
}

function Lightbox({ photo, onClose }: { photo: Photo; onClose: () => void }) {
  useEffect(() => {
    const close = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [onClose]);
  return (
    <div className="lightbox" role="dialog" aria-modal="true" onClick={onClose}>
      <figure onClick={(e) => e.stopPropagation()}>
        <img src={thumbUrl(photo.id)} alt={photo.description ?? ""} />
        <figcaption>
          <strong>
            {formatDate(photo.taken_at)} · {formatPlace(photo)}
          </strong>
          <span>{photo.description}</span>
          <code>{photo.file_path}</code>
        </figcaption>
        <button type="button" className="close" onClick={onClose} aria-label="關閉">
          ×
        </button>
      </figure>
    </div>
  );
}

export default function App() {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [question, setQuestion] = useState("");
  const [busy, setBusy] = useState(false);
  const [opened, setOpened] = useState<Photo | null>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const nextId = useRef(0);

  useEffect(() => {
    // Braces matter: newer browsers return a Promise from scrollIntoView,
    // and React would call a returned value as the effect's cleanup.
    endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [turns]);

  async function submit(text: string) {
    const q = text.trim();
    if (!q || busy) return;
    const id = nextId.current++;
    setTurns((t) => [...t, { id, question: q }]);
    setQuestion("");
    setBusy(true);
    try {
      const result = await ask(q);
      setTurns((t) => t.map((turn) => (turn.id === id ? { ...turn, result } : turn)));
    } catch (e) {
      const error = e instanceof Error ? e.message : "發生錯誤";
      setTurns((t) => t.map((turn) => (turn.id === id ? { ...turn, error } : turn)));
    } finally {
      setBusy(false);
    }
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    void submit(question);
  }

  return (
    <div className="app">
      <header>
        <h1>照片查詢 Agent</h1>
        <p>用一句話找照片：時間、地點、畫面內容都可以。</p>
      </header>

      <main>
        {turns.length === 0 && (
          <section className="empty">
            <p>試試看：</p>
            <div className="examples">
              {EXAMPLES.map((example) => (
                <button key={example} type="button" onClick={() => void submit(example)} disabled={busy}>
                  {example}
                </button>
              ))}
            </div>
          </section>
        )}

        {turns.map((turn) => (
          <article key={turn.id} className="turn">
            <p className="question">{turn.question}</p>
            {!turn.result && !turn.error && <p className="pending">搜尋中…</p>}
            {turn.error && <p className="error">{turn.error}</p>}
            {turn.result && (
              <div className="answer">
                <div className="badges">
                  <span className="badge">{ROUTE_LABEL[turn.result.route]}</span>
                  {turn.result.relaxed && <span className="badge warn">已自動放寬條件</span>}
                  <span className="badge muted">{turn.result.photos.length} 張</span>
                </div>
                <p>{turn.result.answer}</p>
                <Gallery photos={turn.result.photos} onOpen={setOpened} />
              </div>
            )}
          </article>
        ))}
        <div ref={endRef} />
      </main>

      <form className="composer" onSubmit={onSubmit}>
        <input
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          placeholder="例如：去年夏天在日本拍的海邊照"
          maxLength={500}
          aria-label="問題"
        />
        <button type="submit" disabled={busy || !question.trim()}>
          {busy ? "搜尋中…" : "送出"}
        </button>
      </form>

      {opened && <Lightbox photo={opened} onClose={() => setOpened(null)} />}
    </div>
  );
}
