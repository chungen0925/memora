import { useEffect, useState } from "react";
import {
  Cleanup,
  CleanupGroup,
  CleanupPhoto,
  cleanupListUrl,
  decideCleanup,
  getCleanup,
  getTrash,
  moveToTrash,
  restoreFromTrash,
  reviewCleanup,
  thumbUrl,
  Trash,
} from "./api";
import { CloseIcon, SparkIcon } from "./Icons";
import type { Lang, Strings } from "./i18n";

type Decision = "keep" | "remove" | null;

function status(photo: CleanupPhoto, t: Strings): [string, string] {
  if (photo.decision === "remove") return ["approved", t.approvedBadge];
  if (photo.decision === "keep" && photo.suggestion === "remove") return ["kept", t.keptBadge];
  return photo.suggestion === "keep" ? ["keep", t.keepBadge] : ["remove", t.removeBadge];
}

function PhotoCard({
  photo,
  lang,
  t,
  busy,
  onDecide,
}: {
  photo: CleanupPhoto;
  lang: Lang;
  t: Strings;
  busy: boolean;
  onDecide: (ids: number[], decision: Decision) => void;
}) {
  const [state, label] = status(photo, t);
  const reason = lang === "zh" ? photo.reason_zh : photo.reason_en;
  const meta = [
    photo.width && photo.height ? `${photo.width}×${photo.height}` : null,
    photo.file_bytes ? t.mb(photo.file_bytes) : null,
    photo.taken_at ? photo.taken_at.slice(11, 19) : null,
  ].filter(Boolean);
  return (
    <li className={`clean-photo ${state}`}>
      <div className="clean-thumb">
        <img src={thumbUrl(photo.id)} alt="" loading="lazy" />
        <span className={`status ${state}`}>{label}</span>
      </div>
      <p className="reason">{reason}</p>
      <p className="clean-meta">{meta.join(" · ")}</p>
      <div className="clean-actions">
        {photo.decision ? (
          <button type="button" className="ghost" disabled={busy} onClick={() => onDecide([photo.id], null)}>
            {t.undo}
          </button>
        ) : (
          <>
            <button
              type="button"
              className={photo.suggestion === "remove" ? "danger" : "ghost"}
              disabled={busy}
              onClick={() => onDecide([photo.id], "remove")}
            >
              {t.approve}
            </button>
            <button
              type="button"
              className={photo.suggestion === "keep" ? "solid" : "ghost"}
              disabled={busy}
              onClick={() => onDecide([photo.id], "keep")}
            >
              {t.keep}
            </button>
          </>
        )}
      </div>
    </li>
  );
}

function GroupCard({
  group,
  lang,
  t,
  busy,
  onDecide,
}: {
  group: CleanupGroup;
  lang: Lang;
  t: Strings;
  busy: boolean;
  onDecide: (ids: number[], decision: Decision) => void;
}) {
  const pending = group.photos.filter((p) => p.decision === null);
  const suggestedRemove = pending.filter((p) => p.suggestion === "remove").map((p) => p.id);
  return (
    <section className="clean-group">
      <header>
        <span className={`badge kind-${group.kind}`}>{t.kind[group.kind]}</span>
        <span className={`source ${group.reviewed ? "ai" : ""}`}>
          {group.reviewed && <SparkIcon />}
          {group.reviewed ? t.byAi : t.byLocal}
        </span>
        <span className="muted">{t.photosN(group.photos.length)}</span>
        {pending.length > 0 && (
          <div className="group-actions">
            {suggestedRemove.length > 0 && (
              <button type="button" className="danger" disabled={busy} onClick={() => onDecide(suggestedRemove, "remove")}>
                {t.acceptGroup}
              </button>
            )}
            <button type="button" className="ghost" disabled={busy} onClick={() => onDecide(pending.map((p) => p.id), "keep")}>
              {t.keepGroup}
            </button>
          </div>
        )}
      </header>
      <ul className="clean-photos">
        {group.photos.map((photo) => (
          <PhotoCard key={photo.id} photo={photo} lang={lang} t={t} busy={busy} onDecide={onDecide} />
        ))}
      </ul>
    </section>
  );
}

function ConfirmTrash({
  photos,
  t,
  busy,
  onCancel,
  onConfirm,
}: {
  photos: CleanupPhoto[];
  t: Strings;
  busy: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onCancel();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onCancel]);
  const bytes = photos.reduce((sum, p) => sum + (p.file_bytes ?? 0), 0);
  return (
    <div className="lightbox" role="alertdialog" aria-modal="true" aria-labelledby="confirm-title" onClick={onCancel}>
      <div className="sheet confirm" onClick={(e) => e.stopPropagation()}>
        <h3 id="confirm-title">{t.confirmTitle}</h3>
        <p>{t.confirmBody(photos.length, t.mb(bytes), 30)}</p>
        <div className="confirm-thumbs">
          {photos.map((p) => (
            <img key={p.id} src={thumbUrl(p.id)} alt="" />
          ))}
        </div>
        <div className="confirm-actions">
          <button type="button" className="ghost" onClick={onCancel} autoFocus>
            {t.cancel}
          </button>
          <button type="button" className="danger-solid" disabled={busy} onClick={onConfirm}>
            {t.confirmMove}
          </button>
        </div>
        <button type="button" className="close" onClick={onCancel} aria-label={t.close}>
          <CloseIcon />
        </button>
      </div>
    </div>
  );
}

function TrashSection({ trash, t, busy, onRestore }: { trash: Trash; t: Strings; busy: boolean; onRestore: (id: number) => void }) {
  return (
    <section className="trash">
      <h2>
        {t.trashTitle} <span className="count">{trash.items.length}</span>
      </h2>
      {trash.items.length === 0 ? (
        <p className="empty-note">{t.trashEmpty}</p>
      ) : (
        <ul className="trash-list">
          {trash.items.map((item) => (
            <li key={item.id}>
              <img src={thumbUrl(item.id)} alt="" loading="lazy" />
              <div>
                <code>{item.file_path}</code>
                <span>
                  {item.file_bytes ? t.mb(item.file_bytes) : ""} · {t.daysLeft(item.days_left)}
                </span>
              </div>
              <button type="button" className="ghost" disabled={busy} onClick={() => onRestore(item.id)}>
                {t.restore}
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export default function CleanupView({ lang, t }: { lang: Lang; t: Strings }) {
  const [data, setData] = useState<Cleanup | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [reviewing, setReviewing] = useState(false);
  const [trash, setTrash] = useState<Trash | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [skipped, setSkipped] = useState(0);

  useEffect(() => {
    getCleanup().then(setData, (e: Error) => setError(e.message));
    getTrash().then(setTrash, (e: Error) => setError(e.message));
  }, []);

  const approved = data?.groups.flatMap((g) => g.photos.filter((p) => p.decision === "remove")) ?? [];

  async function trashAction(action: () => Promise<Trash>) {
    setBusy(true);
    try {
      const next = await action();
      setTrash(next);
      setSkipped(next.skipped.length);
      setData(await getCleanup());
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : t.error);
    } finally {
      setBusy(false);
      setConfirming(false);
    }
  }

  async function run(action: () => Promise<Cleanup>) {
    setBusy(true);
    try {
      setData(await action());
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : t.error);
    } finally {
      setBusy(false);
    }
  }

  async function review() {
    setReviewing(true);
    await run(reviewCleanup);
    setReviewing(false);
  }

  const s = data?.summary;
  return (
    <main className="cleanup">
      <section className="people-head">
        <h1>{t.cleanupTitle}</h1>
        <p className="lead">{t.cleanupLead}</p>
      </section>

      {error && <p className="card error">{error}</p>}
      {!data && !error && <p className="muted">{t.loading}</p>}

      {s && data && (
        <>
          <div className="stats">
            <div className="stat">
              <span>{t.statGroups}</span>
              <strong>{s.groups}</strong>
            </div>
            <div className="stat remove">
              <span>{t.statSuggested}</span>
              <strong>{t.photosN(s.suggested)}</strong>
              <em>{t.mb(s.suggested_bytes)}</em>
            </div>
            <div className="stat approved">
              <span>{t.statApproved}</span>
              <strong>{t.photosN(s.approved)}</strong>
              <em>{t.mb(s.approved_bytes)}</em>
            </div>
            <div className="stat-actions">
              {s.unreviewed > 0 && (
                <button type="button" className="primary" disabled={busy} onClick={() => void review()}>
                  <SparkIcon />
                  {reviewing ? t.aiReviewing : t.aiReview(s.unreviewed)}
                </button>
              )}
              <a className={`download ${s.approved ? "" : "off"}`} href={s.approved ? cleanupListUrl : undefined} download>
                {t.download}
              </a>
              {approved.length > 0 && (
                <button type="button" className="danger-solid" disabled={busy} onClick={() => setConfirming(true)}>
                  {t.toTrash(approved.length)}
                </button>
              )}
            </div>
          </div>

          <p className="notice">{t.notice}</p>
          {skipped > 0 && <p className="card error">{t.skippedNote(skipped)}</p>}

          {data.groups.length === 0 ? (
            <p className="empty-note">{t.noGroups}</p>
          ) : (
            data.groups.map((group) => (
              <GroupCard
                key={group.key}
                group={group}
                lang={lang}
                t={t}
                busy={busy}
                onDecide={(ids, decision) => void run(() => decideCleanup(ids, decision))}
              />
            ))
          )}
        </>
      )}

      {trash && (
        <TrashSection trash={trash} t={t} busy={busy} onRestore={(id) => void trashAction(() => restoreFromTrash([id]))} />
      )}

      {confirming && (
        <ConfirmTrash
          photos={approved}
          t={t}
          busy={busy}
          onCancel={() => setConfirming(false)}
          onConfirm={() => void trashAction(() => moveToTrash(approved.map((p) => p.id)))}
        />
      )}
    </main>
  );
}
