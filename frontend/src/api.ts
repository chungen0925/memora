export type Route = "metadata" | "semantic" | "mixed" | "vlog";

export interface Photo {
  id: number;
  file_path: string;
  taken_at: string | null;
  place_name: string | null;
  country_code: string | null;
  media_type?: "photo" | "screenshot" | "video" | "live_photo";
  description: string | null;
  people: string[];
  ocr_text?: string | null;
}

export interface TextLine {
  content: string;
  polygon: number[] | null; // fractions of the image: x1,y1,x2,y2,...
  confidence: number | null;
}

export interface PhotoText {
  engine: string | null;
  lines: TextLine[];
}

export const getPhotoText = (id: number) =>
  fetch(`/api/photos/${id}/text`).then((r) => {
    if (!r.ok) throw new Error(String(r.status));
    return r.json() as Promise<PhotoText>;
  });

export interface Plan {
  route: Route;
  date_from: string | null;
  date_to: string | null;
  country_code: string | null;
  place: string | null;
  people: string[];
  text?: string[];
  semantic_query: string | null;
  note: string;
}

export interface ChatResponse {
  answer: string;
  photos: Photo[];
  vlog?: Vlog | null; // route "vlog": the video being made
  trip?: Trip | null;
  route: Route;
  relaxed: boolean;
  plan: Plan;
}

export interface Person {
  id: number;
  name: string;
  photo_count: number;
  face_id: number;
  face_ids: number[];
}

export interface FaceGroup {
  id: number;
  face_ids: number[];
  photo_count: number;
}

export interface People {
  people: Person[];
  unnamed: FaceGroup[];
}

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const detail = typeof body?.detail === "string" ? body.detail : `HTTP ${response.status}`;
    throw new Error(detail);
  }
  return response.json();
}

function post<T>(url: string, body: unknown, signal?: AbortSignal): Promise<T> {
  return request<T>(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
}

export interface PastTurn {
  question: string;
  plan: Plan;
}

export const ask = (question: string, history: PastTurn[] = [], signal?: AbortSignal) =>
  post<ChatResponse>("/api/chat", { question, history }, signal);

export const getPeople = () => request<People>("/api/people");

export const nameFaces = (face_ids: number[], name: string) =>
  post<People>("/api/people/name", { face_ids, name });

export const unnameFaces = (face_ids: number[]) => post<People>("/api/people/unname", { face_ids });

export const thumbUrl = (id: number) => `/api/photos/${id}/thumb`;
export const faceUrl = (id: number) => `/api/faces/${id}/crop`;

export interface CleanupPhoto {
  id: number;
  file_path: string;
  taken_at: string | null;
  width: number | null;
  height: number | null;
  file_bytes: number | null;
  suggestion: "keep" | "remove";
  reason_zh: string;
  reason_en: string;
  decision: "keep" | "remove" | null;
}

export interface CleanupGroup {
  key: string;
  kind: "duplicate" | "similar";
  reviewed: boolean;
  photos: CleanupPhoto[];
}

export interface Cleanup {
  summary: {
    groups: number;
    suggested: number;
    suggested_bytes: number;
    approved: number;
    approved_bytes: number;
    unreviewed: number;
  };
  groups: CleanupGroup[];
}

export const getCleanup = () => request<Cleanup>("/api/cleanup");
export const reviewCleanup = () => post<Cleanup>("/api/cleanup/review", {});
export const decideCleanup = (photo_ids: number[], decision: "keep" | "remove" | null) =>
  post<Cleanup>("/api/cleanup/decide", { photo_ids, decision });
export const cleanupListUrl = "/api/cleanup/list.txt";

export interface TrashItem {
  id: number;
  file_path: string;
  trashed_at: string;
  days_left: number;
  file_bytes: number | null;
}

export interface Trash {
  items: TrashItem[];
  retention_days: number;
  moved: number[];
  skipped: string[];
}

export const getTrash = () => request<Trash>("/api/trash");
export const moveToTrash = (photo_ids: number[]) => post<Trash>("/api/trash", { photo_ids, confirm: true });
export const restoreFromTrash = (photo_ids: number[]) => post<Trash>("/api/trash/restore", { photo_ids });

export interface Trip {
  id: number;
  name: string;
  started_at: string;
  ended_at: string;
  region: string | null;
  country_code: string | null;
  locked: boolean;
  photo_count: number;
  cover_id: number | null;
}

export interface TripDetail {
  trip: Trip;
  photos: Photo[];
}

export const getTrips = () => request<{ trips: Trip[] }>("/api/trips");
export const detectTrips = () => post<{ trips: Trip[] }>("/api/trips/detect", {});
export const getTrip = (id: number) => request<TripDetail>(`/api/trips/${id}`);
export const renameTrip = (id: number, name: string) =>
  request<TripDetail>(`/api/trips/${id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });

export interface Vlog {
  id: number;
  trip_id: number | null;
  status: "queued" | "running" | "done" | "failed";
  orientation: "vertical" | "horizontal";
  title: string | null;
  music: string | null;
  clip_count: number;
  duration_seconds: number | null;
  error: string | null;
  created_at: string;
  finished_at: string | null;
  video_url: string | null;
}

export const getTripVlogs = (tripId: number) => request<{ vlogs: Vlog[]; music: string[] }>(`/api/trips/${tripId}/vlogs`);
export const getVlog = (id: number) => request<Vlog>(`/api/vlogs/${id}`);
export const startVlog = (
  tripId: number,
  body: { orientation: "vertical" | "horizontal"; title: string | null; music: string | null },
) => post<Vlog>(`/api/trips/${tripId}/vlogs`, body);
