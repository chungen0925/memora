export type Route = "metadata" | "semantic" | "mixed";

export interface Photo {
  id: number;
  file_path: string;
  taken_at: string | null;
  place_name: string | null;
  country_code: string | null;
  description: string | null;
}

export interface ChatResponse {
  answer: string;
  photos: Photo[];
  route: Route;
  relaxed: boolean;
  plan: Record<string, string | null>;
}

export async function ask(question: string, signal?: AbortSignal): Promise<ChatResponse> {
  const response = await fetch("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question }),
    signal,
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const detail = typeof body?.detail === "string" ? body.detail : `伺服器錯誤（${response.status}）`;
    throw new Error(detail);
  }
  return response.json();
}

export const thumbUrl = (id: number) => `/api/photos/${id}/thumb`;
