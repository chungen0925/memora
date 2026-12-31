import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { ask, ChatResponse, getPhotoText, PastTurn, Photo, PhotoText, Plan, Route, thumbUrl } from "./api";
import {
  ApertureIcon,
  CalendarIcon,
  ChevronIcon,
  CleanIcon,
  CloseIcon,
  DatabaseIcon,
  FilmIcon,
  GlobeIcon,
  ImageIcon,
  LayersIcon,
  MapIcon,
  PeopleIcon,
  PersonIcon,
  PinIcon,
  SearchIcon,
  SendIcon,
  SparkIcon,
  TextIcon,
} from "./Icons";
import { EXAMPLES, Lang, STRINGS, Strings } from "./i18n";
import CleanupView from "./CleanupView";
import PeopleView from "./PeopleView";
import TripsView from "./TripsView";
import { VlogResult } from "./VlogPanel";

interface Turn {
  id: number;
  question: string;
  result?: ChatResponse;
  error?: string;
}

type Tab = "search" | "people" | "cleanup" | "trips";

const ROUTE_ICON: Record<Route, () => React.JSX.Element> = {
  metadata: DatabaseIcon,
  semantic: SparkIcon,
  mixed: LayersIcon,
  vlog: FilmIcon,
};

function formatPlace(photo: Photo, t: Strings) {
  if (!photo.place_name) return t.unknownPlace;
  return photo.country_code ? `${photo.place_name} · ${photo.country_code}` : photo.place_name;
}

function dateRange(plan: Plan) {
  if (plan.date_from && plan.date_to) return `${plan.date_from} → ${plan.date_to}`;
  return plan.date_from ? `≥ ${plan.date_from}` : plan.date_to ? `≤ ${plan.date_to}` : null;
}

function PlanChips({ plan, t }: { plan: Plan; t: Strings }) {
  const chips: [() => React.JSX.Element, string, string][] = [];
  const range = dateRange(plan);
  if (range) chips.push([CalendarIcon, t.planDate, range]);
  if (plan.country_code) chips.push([GlobeIcon, t.planCountry, plan.country_code]);
  if (plan.place) chips.push([PinIcon, t.planPlace, plan.place]);
  if (plan.people?.length) chips.push([PersonIcon, t.planPeople, plan.people.join(", ")]);
  if (plan.text?.length) chips.push([TextIcon, t.planText, plan.text.join(", ")]);
  if (plan.semantic_query) chips.push([ImageIcon, t.planContent, plan.semantic_query]);
  return (
    <div className="plan">
      <span className="plan-title">{t.planTitle}</span>
      <p className="plan-note">{plan.note}</p>
      {chips.length > 0 && (
        <div className="chips">
          {chips.map(([ChipIcon, label, value]) => (
            <span className="chip" key={label}>
              <ChipIcon />
              <span className="chip-label">{label}</span>
              {value}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

function Gallery({ photos, onOpen, t }: { photos: Photo[]; onOpen: (i: number) => void; t: Strings }) {
  if (photos.length === 0) return null;
  return (
    <ul className="gallery">
      {photos.map((photo, i) => (
        <li key={photo.id} style={{ animationDelay: `${Math.min(i, 12) * 40}ms` }}>
          <button type="button" onClick={() => onOpen(i)} aria-label={photo.description ?? ""}>
            <img src={thumbUrl(photo.id)} alt={photo.description ?? ""} loading="lazy" />
            {photo.media_type === "video" && (
              <span className="play" aria-label={t.video}>
                ▶
              </span>
            )}
            <span className="overlay">
              {photo.people.length > 0 && (
                <span className="tags">
                  {photo.people.map((name) => (
                    <span key={name} className="tag">
                      {name}
                    </span>
                  ))}
                </span>
              )}
              <span className="meta">
                <span>{photo.taken_at ? photo.taken_at.slice(0, 10) : t.unknownDate}</span>
                <span>{formatPlace(photo, t)}</span>
              </span>
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
}

function Thinking({ t }: { t: Strings }) {
  const [step, setStep] = useState(0);
  useEffect(() => {
    const timer = window.setInterval(() => setStep((s) => Math.min(s + 1, t.thinking.length - 1)), 1800);
    return () => window.clearInterval(timer);
  }, [t]);
  return (
    <div className="card thinking" aria-live="polite">
      <ol className="steps">
        {t.thinking.map((label, i) => (
          <li key={label} className={i < step ? "done" : i === step ? "active" : ""}>
            <span className="dot" />
            {label}
          </li>
        ))}
      </ol>
      <div className="skeleton-grid">
        {[0, 1, 2, 3].map((i) => (
          <span key={i} className="skeleton" />
        ))}
      </div>
    </div>
  );
}

function Lightbox({
  photos,
  index,
  onIndex,
  onClose,
  t,
}: {
  photos: Photo[];
  index: number;
  onIndex: (i: number) => void;
  onClose: () => void;
  t: Strings;
}) {
  const photo = photos[index];
  const [text, setText] = useState<PhotoText | null>(null);
  const [showBoxes, setShowBoxes] = useState(true);
  const [hovered, setHovered] = useState<number | null>(null);
  useEffect(() => {
    let live = true;
    setText(null);
    setHovered(null);
    getPhotoText(photo.id)
      .then((result) => live && setText(result))
      .catch(() => live && setText(null));
    return () => {
      live = false;
    };
  }, [photo.id]);
  const boxes = text?.lines.filter((line) => line.polygon) ?? [];
  const hasPrev = index > 0;
  const hasNext = index < photos.length - 1;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
      if (e.key === "ArrowLeft" && hasPrev) onIndex(index - 1);
      if (e.key === "ArrowRight" && hasNext) onIndex(index + 1);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [index, hasPrev, hasNext, onIndex, onClose]);
  return (
    <div className="lightbox" role="dialog" aria-modal="true" onClick={onClose}>
      <div className="viewer" onClick={(e) => e.stopPropagation()}>
        <div className="stage">
          <div className="frame">
            <img key={photo.id} src={thumbUrl(photo.id)} alt={photo.description ?? ""} />
            {showBoxes && boxes.length > 0 && (
              <svg className="text-boxes" viewBox="0 0 1 1" preserveAspectRatio="none" aria-hidden="true">
                {text!.lines.map((line, i) =>
                  line.polygon ? (
                    <polygon
                      key={i}
                      className={hovered === i ? "on" : ""}
                      points={line.polygon.map((v, j) => (j % 2 ? `${v} ` : `${v},`)).join("")}
                    />
                  ) : null,
                )}
              </svg>
            )}
          </div>
          {hasPrev && (
            <button type="button" className="nav prev" onClick={() => onIndex(index - 1)} aria-label={t.previous}>
              <ChevronIcon left />
            </button>
          )}
          {hasNext && (
            <button type="button" className="nav next" onClick={() => onIndex(index + 1)} aria-label={t.next}>
              <ChevronIcon />
            </button>
          )}
        </div>
        <aside className="details">
          <span className="counter">
            {index + 1} / {photos.length}
          </span>
          <p className="detail-row">
            <CalendarIcon />
            {photo.taken_at ? photo.taken_at.replace("T", " ").slice(0, 16) : t.unknownDate}
          </p>
          <p className="detail-row">
            <PinIcon />
            {formatPlace(photo, t)}
          </p>
          {photo.people.length > 0 && (
            <p className="detail-row">
              <PersonIcon />
              <span className="tags">
                {photo.people.map((name) => (
                  <span key={name} className="tag">
                    {name}
                  </span>
                ))}
              </span>
            </p>
          )}
          {photo.description && <p className="description">{photo.description}</p>}
          {text && text.lines.length > 0 && (
            <section className="photo-text">
              <div className="photo-text-head">
                <span>
                  <TextIcon /> {t.photoText}
                </span>
                {boxes.length > 0 && (
                  <label>
                    <input type="checkbox" checked={showBoxes} onChange={(e) => setShowBoxes(e.target.checked)} />
                    {t.showBoxes}
                  </label>
                )}
              </div>
              <ul>
                {text.lines.map((line, i) => (
                  <li
                    key={i}
                    className={line.confidence !== null && line.confidence < 0.8 ? "low" : ""}
                    onMouseEnter={() => setHovered(i)}
                    onMouseLeave={() => setHovered(null)}
                    title={line.confidence !== null ? `${Math.round(line.confidence * 100)}%` : undefined}
                  >
                    {line.content}
                    {line.confidence !== null && line.confidence < 0.8 && <em>{t.lowConfidence}</em>}
                  </li>
                ))}
              </ul>
              {text.engine && <small>{t.readBy(text.engine)}</small>}
            </section>
          )}
          <code>{photo.file_path}</code>
        </aside>
        <button type="button" className="close" onClick={onClose} aria-label={t.close}>
          <CloseIcon />
        </button>
      </div>
    </div>
  );
}

function initialLang(): Lang {
  const saved = localStorage.getItem("lang");
  if (saved === "zh" || saved === "en") return saved;
  return navigator.language.toLowerCase().startsWith("zh") ? "zh" : "en";
}

export default function App() {
  const [lang, setLang] = useState<Lang>(initialLang);
  const [tab, setTab] = useState<Tab>("search");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [question, setQuestion] = useState("");
  const [busy, setBusy] = useState(false);
  const [opened, setOpened] = useState<{ photos: Photo[]; index: number } | null>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const nextId = useRef(0);
  const t = STRINGS[lang];

  useEffect(() => {
    localStorage.setItem("lang", lang);
    document.documentElement.lang = lang === "zh" ? "zh-Hant" : "en";
    document.title = t.title;
  }, [lang, t]);

  useEffect(() => {
    // Braces matter: newer browsers return a Promise from scrollIntoView,
    // and React would call a returned value as the effect's cleanup.
    if (turns.length) endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [turns]);

  const submit = useCallback(
    async (text: string) => {
      const q = text.trim();
      if (!q || busy) return;
      const id = nextId.current++;
      // Earlier answered turns, so a follow-up can build on the last search.
      const history: PastTurn[] = turns
        .filter((turn) => turn.result)
        .slice(-4)
        .map((turn) => ({ question: turn.question, plan: turn.result!.plan }));
      setTab("search");
      setTurns((all) => [...all, { id, question: q }]);
      setQuestion("");
      setBusy(true);
      try {
        const result = await ask(q, history);
        setTurns((all) => all.map((turn) => (turn.id === id ? { ...turn, result } : turn)));
      } catch (e) {
        const error = e instanceof Error ? e.message : STRINGS[lang].error;
        setTurns((all) => all.map((turn) => (turn.id === id ? { ...turn, error } : turn)));
      } finally {
        setBusy(false);
      }
    },
    [busy, lang, turns],
  );

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    void submit(question);
  }

  const closeViewer = useCallback(() => setOpened(null), []);
  const moveViewer = useCallback((index: number) => setOpened((o) => (o ? { ...o, index } : o)), []);

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="logo">
            <ApertureIcon />
          </span>
          <span>{t.title}</span>
        </div>
        <nav className="tabs" aria-label="sections">
          <button type="button" className={tab === "search" ? "on" : ""} onClick={() => setTab("search")}>
            <SearchIcon />
            {t.tabSearch}
          </button>
          <button type="button" className={tab === "people" ? "on" : ""} onClick={() => setTab("people")}>
            <PeopleIcon />
            {t.tabPeople}
          </button>
          <button type="button" className={tab === "trips" ? "on" : ""} onClick={() => setTab("trips")}>
            <MapIcon />
            {t.tabTrips}
          </button>
          <button type="button" className={tab === "cleanup" ? "on" : ""} onClick={() => setTab("cleanup")}>
            <CleanIcon />
            {t.tabCleanup}
          </button>
        </nav>
        <button
          type="button"
          className="lang"
          onClick={() => setLang(lang === "zh" ? "en" : "zh")}
          aria-label={lang === "zh" ? "Switch to English" : "切換成中文"}
        >
          {t.langSwitch}
        </button>
      </header>

      {tab === "people" ? (
        <PeopleView t={t} onSearch={(name) => void submit(t.personQuery(name))} />
      ) : tab === "cleanup" ? (
        <CleanupView lang={lang} t={t} />
      ) : tab === "trips" ? (
        <TripsView
          t={t}
          renderPhotos={(photos) => <Gallery photos={photos} onOpen={(index) => setOpened({ photos, index })} t={t} />}
        />
      ) : (
        <main className="search">
          {turns.length === 0 && (
            <section className="hero">
              <h1>{t.heroTitle}</h1>
              <p className="lead">{t.heroLead}</p>
              <div className="examples">
                <span className="examples-label">{t.examples}</span>
                {[...EXAMPLES[lang], ...EXAMPLES[lang === "zh" ? "en" : "zh"].slice(0, 2)].map((example) => (
                  <button key={example} type="button" onClick={() => void submit(example)} disabled={busy}>
                    {example}
                  </button>
                ))}
              </div>
              <h2>{t.howTitle}</h2>
              <div className="how">
                {(Object.keys(t.how) as Route[]).map((route) => {
                  const RouteIcon = ROUTE_ICON[route];
                  return (
                    <div key={route} className={`how-card route-${route}`}>
                      <span className="how-icon">
                        <RouteIcon />
                      </span>
                      <strong>{t.how[route][0]}</strong>
                      <p>{t.how[route][1]}</p>
                    </div>
                  );
                })}
              </div>
            </section>
          )}

          {turns.map((turn) => {
            const result = turn.result;
            const RouteIcon = result ? ROUTE_ICON[result.route] : null;
            return (
              <article key={turn.id} className="turn">
                <p className="question">{turn.question}</p>
                {!result && !turn.error && <Thinking t={t} />}
                {turn.error && <p className="card error">{turn.error}</p>}
                {result && RouteIcon && (
                  <div className="card answer">
                    <div className="badges">
                      <span className={`badge route-${result.route}`}>
                        <RouteIcon />
                        {t.route[result.route]}
                      </span>
                      {result.relaxed && <span className="badge warn">{t.relaxed}</span>}
                      <span className="badge muted">{t.count(result.photos.length)}</span>
                    </div>
                    <p className="answer-text">{result.answer}</p>
                    {result.vlog && <VlogResult vlog={result.vlog} t={t} />}
                    <Gallery photos={result.photos} t={t} onOpen={(index) => setOpened({ photos: result.photos, index })} />
                    <PlanChips plan={result.plan} t={t} />
                  </div>
                )}
              </article>
            );
          })}
          <div ref={endRef} />

          <form className="composer" onSubmit={onSubmit}>
            {turns.length > 0 ? (
              <button type="button" className="new-chat" onClick={() => setTurns([])} disabled={busy}>
                {t.newChat}
              </button>
            ) : (
              <span className="composer-icon">
                <SearchIcon />
              </span>
            )}
            <input
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              placeholder={turns.length > 0 ? t.followUp : t.placeholder}
              maxLength={500}
              aria-label={t.tabSearch}
            />
            <button type="submit" disabled={busy || !question.trim()} aria-label={t.send}>
              <SendIcon />
            </button>
          </form>
        </main>
      )}

      {opened && (
        <Lightbox photos={opened.photos} index={opened.index} onIndex={moveViewer} onClose={closeViewer} t={t} />
      )}
    </div>
  );
}
