export type Route = "metadata" | "semantic" | "mixed";

export interface Photo {
  id: number;
  file_path: string;
  taken_at: string | null;
  place_name: string | null;
  country_code: string | null;
  description: string | null;
  people: string[];
}

export interface Plan {
  route: Route;
  date_from: string | null;
  date_to: string | null;
  country_code: string | null;
  place: string | null;
  people: string[];
  semantic_query: string | null;
  note: string;
}

export interface ChatResponse {
  answer: string;
  photos: Photo[];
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

export const ask = (question: string, signal?: AbortSignal) =>
  post<ChatResponse>("/api/chat", { question }, signal);

export const getPeople = () => request<People>("/api/people");

export const nameFaces = (face_ids: number[], name: string) =>
  post<People>("/api/people/name", { face_ids, name });

export const unnameFaces = (face_ids: number[]) => post<People>("/api/people/unname", { face_ids });

export const thumbUrl = (id: number) => `/api/photos/${id}/thumb`;
export const faceUrl = (id: number) => `/api/faces/${id}/crop`;
