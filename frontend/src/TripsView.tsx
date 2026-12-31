import { FormEvent, ReactNode, useEffect, useState } from "react";
import { detectTrips, getTrip, getTrips, Photo, renameTrip, thumbUrl, Trip, TripDetail } from "./api";
import type { Strings } from "./i18n";
import VlogPanel from "./VlogPanel";

function dateRange(trip: Trip): string {
  const from = trip.started_at.slice(0, 10);
  const to = trip.ended_at.slice(0, 10);
  return from === to ? from : `${from} – ${to.slice(from.slice(0, 4) === to.slice(0, 4) ? 5 : 0)}`;
}

function Detail({
  id,
  onBack,
  onRenamed,
  renderPhotos,
  t,
}: {
  id: number;
  onBack: () => void;
  onRenamed: () => void;
  renderPhotos: (photos: Photo[]) => ReactNode;
  t: Strings;
}) {
  const [detail, setDetail] = useState<TripDetail | null>(null);
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    getTrip(id)
      .then((d) => {
        setDetail(d);
        setName(d.trip.name);
      })
      .catch((e) => setError(e instanceof Error ? e.message : t.error));
  }, [id, t]);

  async function save(e: FormEvent) {
    e.preventDefault();
    if (!detail || !name.trim() || name.trim() === detail.trip.name) return;
    try {
      setDetail(await renameTrip(id, name.trim()));
      onRenamed();
    } catch (err) {
      setError(err instanceof Error ? err.message : t.error);
    }
  }

  return (
    <>
      <button type="button" className="back" onClick={onBack}>
        ← {t.tripsBack}
      </button>
      {error && <p className="card error">{error}</p>}
      {!detail && !error && <p className="muted">{t.loading}</p>}
      {detail && (
        <>
          <form className="trip-title" onSubmit={save}>
            <input value={name} onChange={(e) => setName(e.target.value)} maxLength={80} aria-label={t.tripsRename} />
            <button type="submit" className="primary" disabled={!name.trim() || name.trim() === detail.trip.name}>
              {t.save}
            </button>
          </form>
          <p className="muted">
            {dateRange(detail.trip)} · {t.photos(detail.trip.photo_count)}
          </p>
          <VlogPanel tripId={id} t={t} />
          {renderPhotos(detail.photos)}
        </>
      )}
    </>
  );
}

export default function TripsView({ renderPhotos, t }: { renderPhotos: (photos: Photo[]) => ReactNode; t: Strings }) {
  const [trips, setTrips] = useState<Trip[] | null>(null);
  const [openId, setOpenId] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = () =>
    getTrips()
      .then((r) => setTrips(r.trips))
      .catch((e) => setError(e instanceof Error ? e.message : t.error));

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function detect() {
    setBusy(true);
    try {
      setTrips((await detectTrips()).trips);
    } catch (e) {
      setError(e instanceof Error ? e.message : t.error);
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="people trips">
      {openId !== null ? (
        <Detail id={openId} onBack={() => setOpenId(null)} onRenamed={() => void load()} renderPhotos={renderPhotos} t={t} />
      ) : (
        <>
          <section className="people-head">
            <h1>{t.tripsTitle}</h1>
            <p className="lead">{t.tripsLead}</p>
            <button type="button" className="ghost" onClick={() => void detect()} disabled={busy}>
              {busy ? t.loading : t.tripsDetect}
            </button>
          </section>
          {error && <p className="card error">{error}</p>}
          {!trips && !error && <p className="muted">{t.loading}</p>}
          {trips && trips.length === 0 && <p className="empty-note">{t.tripsNone}</p>}
          {trips && trips.length > 0 && (
            <ul className="trip-grid">
              {trips.map((trip) => (
                <li key={trip.id}>
                  <button type="button" onClick={() => setOpenId(trip.id)}>
                    {trip.cover_id !== null ? <img src={thumbUrl(trip.cover_id)} alt="" loading="lazy" /> : <span className="no-cover" />}
                    <strong>{trip.name}</strong>
                    <span>
                      {dateRange(trip)} · {t.photos(trip.photo_count)}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </main>
  );
}
