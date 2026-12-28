import { FormEvent, useEffect, useState } from "react";
import { faceUrl, FaceGroup, getPeople, nameFaces, People, Person, unnameFaces } from "./api";
import { CloseIcon, SearchIcon } from "./Icons";
import type { Strings } from "./i18n";

function GroupCard({
  group,
  names,
  onName,
  t,
}: {
  group: FaceGroup;
  names: string[];
  onName: (faceIds: number[], name: string) => Promise<void>;
  t: Strings;
}) {
  const [name, setName] = useState("");
  const [saving, setSaving] = useState(false);
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!name.trim()) return;
    setSaving(true);
    try {
      await onName(group.face_ids, name.trim());
    } finally {
      setSaving(false);
    }
  }
  const shown = group.face_ids.slice(0, 3);
  return (
    <form className="group-card" onSubmit={submit}>
      <div className={`face-stack n${shown.length}`}>
        {shown.map((id) => (
          <img key={id} src={faceUrl(id)} alt="" loading="lazy" />
        ))}
      </div>
      <span className="group-meta">{t.photos(group.photo_count)}</span>
      <div className="name-row">
        <input
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder={t.whoIsThis}
          maxLength={50}
          list="person-names"
          aria-label={t.whoIsThis}
        />
        <button type="submit" disabled={saving || !name.trim()}>
          {t.save}
        </button>
      </div>
      <datalist id="person-names">
        {names.map((n) => (
          <option key={n} value={n} />
        ))}
      </datalist>
    </form>
  );
}

function PersonDetail({
  person,
  onUnname,
  onSearch,
  onClose,
  t,
}: {
  person: Person;
  onUnname: (faceId: number) => void;
  onSearch: () => void;
  onClose: () => void;
  t: Strings;
}) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <div className="lightbox" role="dialog" aria-modal="true" onClick={onClose}>
      <div className="sheet" onClick={(e) => e.stopPropagation()}>
        <div className="sheet-head">
          <img src={faceUrl(person.face_id)} alt="" />
          <div>
            <h3>{person.name}</h3>
            <span>
              {t.photos(person.photo_count)} · {t.faces(person.face_ids.length)}
            </span>
          </div>
          <button type="button" className="close" onClick={onClose} aria-label={t.close}>
            <CloseIcon />
          </button>
        </div>
        <p className="hint">{t.managePerson}</p>
        <div className="face-grid">
          {person.face_ids.map((id) => (
            <button key={id} type="button" className="face-remove" onClick={() => onUnname(id)} title={t.notThisPerson}>
              <img src={faceUrl(id)} alt="" loading="lazy" />
              <span>
                <CloseIcon />
              </span>
            </button>
          ))}
        </div>
        <button type="button" className="primary" onClick={onSearch}>
          <SearchIcon />
          {t.searchPerson}
        </button>
      </div>
    </div>
  );
}

export default function PeopleView({ t, onSearch }: { t: Strings; onSearch: (name: string) => void }) {
  const [data, setData] = useState<People | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [openId, setOpenId] = useState<number | null>(null);

  useEffect(() => {
    getPeople().then(setData, (e: Error) => setError(e.message));
  }, []);

  async function name(faceIds: number[], value: string) {
    try {
      setData(await nameFaces(faceIds, value));
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : t.error);
    }
  }

  async function unname(faceId: number) {
    try {
      const next = await unnameFaces([faceId]);
      setData(next);
      if (!next.people.some((p) => p.id === openId)) setOpenId(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : t.error);
    }
  }

  const opened = data?.people.find((p) => p.id === openId) ?? null;

  return (
    <main className="people">
      <section className="people-head">
        <h1>{t.peopleTitle}</h1>
        <p className="lead">{t.peopleLead}</p>
      </section>
      {error && <p className="card error">{error}</p>}
      {!data && !error && <p className="muted">{t.loading}</p>}
      {data && (
        <>
          <h2>
            {t.named} <span className="count">{data.people.length}</span>
          </h2>
          {data.people.length === 0 ? (
            <p className="empty-note">{t.noNamed}</p>
          ) : (
            <ul className="person-grid">
              {data.people.map((person) => (
                <li key={person.id}>
                  <button type="button" onClick={() => setOpenId(person.id)}>
                    <img src={faceUrl(person.face_id)} alt="" />
                    <strong>{person.name}</strong>
                    <span>{t.photos(person.photo_count)}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}

          <h2>
            {t.unnamed} <span className="count">{data.unnamed.length}</span>
          </h2>
          {data.unnamed.length === 0 ? (
            <p className="empty-note">{t.noUnnamed}</p>
          ) : (
            <div className="group-grid">
              {data.unnamed.map((group) => (
                <GroupCard
                  key={`${group.id}-${group.face_ids.join(".")}`}
                  group={group}
                  names={data.people.map((p) => p.name)}
                  onName={name}
                  t={t}
                />
              ))}
            </div>
          )}
        </>
      )}
      {opened && (
        <PersonDetail
          person={opened}
          t={t}
          onUnname={(id) => void unname(id)}
          onSearch={() => onSearch(opened.name)}
          onClose={() => setOpenId(null)}
        />
      )}
    </main>
  );
}
