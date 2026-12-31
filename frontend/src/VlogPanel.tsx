import { FormEvent, useEffect, useState } from "react";
import { getTripVlogs, getVlog, startVlog, Vlog } from "./api";
import type { Strings } from "./i18n";

export default function VlogPanel({ tripId, t }: { tripId: number; t: Strings }) {
  const [vlogs, setVlogs] = useState<Vlog[]>([]);
  const [music, setMusic] = useState<string[]>([]);
  const [orientation, setOrientation] = useState<"vertical" | "horizontal">("vertical");
  const [title, setTitle] = useState("");
  const [song, setSong] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    getTripVlogs(tripId)
      .then((r) => {
        setVlogs(r.vlogs);
        setMusic(r.music);
      })
      .catch((e) => setError(e instanceof Error ? e.message : t.error));
  }, [tripId, t]);

  // Poll the newest job while it renders.
  const pending = vlogs.find((v) => v.status === "queued" || v.status === "running");
  useEffect(() => {
    if (!pending) return;
    const timer = window.setInterval(async () => {
      try {
        const next = await getVlog(pending.id);
        setVlogs((all) => all.map((v) => (v.id === next.id ? next : v)));
      } catch {
        /* try again on the next tick */
      }
    }, 2000);
    return () => window.clearInterval(timer);
  }, [pending]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      const job = await startVlog(tripId, { orientation, title: title.trim() || null, music: song || null });
      setVlogs((all) => [job, ...all]);
    } catch (err) {
      setError(err instanceof Error ? err.message : t.error);
    }
  }

  const latest = vlogs[0];
  return (
    <section className="vlog-panel card">
      <form onSubmit={submit}>
        <strong>{t.vlogTitle}</strong>
        <select value={orientation} onChange={(e) => setOrientation(e.target.value as "vertical" | "horizontal")}>
          <option value="vertical">{t.vlogVertical}</option>
          <option value="horizontal">{t.vlogHorizontal}</option>
        </select>
        <input value={title} onChange={(e) => setTitle(e.target.value)} placeholder={t.vlogTitlePlaceholder} maxLength={40} />
        {music.length > 0 && (
          <select value={song} onChange={(e) => setSong(e.target.value)} aria-label={t.vlogMusic}>
            <option value="">{t.vlogNoMusic}</option>
            {music.map((m) => (
              <option key={m} value={m}>
                {m}
              </option>
            ))}
          </select>
        )}
        <button type="submit" className="primary" disabled={!!pending}>
          {pending ? t.vlogRendering : t.vlogMake}
        </button>
      </form>
      <p className="muted">{t.vlogLead}</p>
      {error && <p className="error">{error}</p>}
      {latest?.status === "failed" && <p className="error">{latest.error}</p>}
      {latest?.video_url && (
        <div className={`vlog-player ${latest.orientation}`}>
          <video src={latest.video_url} controls preload="metadata" />
          <a href={latest.video_url} download>
            {t.vlogDownload(latest.clip_count, Math.round(latest.duration_seconds ?? 0))}
          </a>
        </div>
      )}
    </section>
  );
}

/** A vlog started from the chat: follows it until the video is ready. */
export function VlogResult({ vlog, t }: { vlog: Vlog; t: Strings }) {
  const [job, setJob] = useState(vlog);
  const rendering = job.status === "queued" || job.status === "running";
  useEffect(() => {
    if (!rendering) return;
    const timer = window.setInterval(() => {
      getVlog(job.id).then(setJob).catch(() => undefined);
    }, 2000);
    return () => window.clearInterval(timer);
  }, [job.id, rendering]);
  if (rendering) return <p className="muted">{t.vlogRendering}</p>;
  if (job.status === "failed") return <p className="error">{job.error}</p>;
  if (!job.video_url) return null;
  return (
    <div className={`vlog-player ${job.orientation}`}>
      <video src={job.video_url} controls preload="metadata" />
      <a href={job.video_url} download>
        {t.vlogDownload(job.clip_count, Math.round(job.duration_seconds ?? 0))}
      </a>
    </div>
  );
}
