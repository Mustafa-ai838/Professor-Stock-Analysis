export type DrawingTool =
  | "cursor"
  | "trendline"
  | "horizontal"
  | "vertical"
  | "rectangle"
  | "arrow"
  | "fibonacci"
  | "measure"
  | "text"
  | "eraser";

export interface DrawingPoint {
  time: string | number | { year: number; month: number; day: number };
  price: number;
}

export interface ChartDrawing {
  id: string;
  tool: Exclude<DrawingTool, "cursor" | "eraser">;
  timeframe: string;
  points: DrawingPoint[];
  color: string;
  width: number;
  text?: string;
}

export interface ChartDrawingDocument {
  drawings: ChartDrawing[];
  hidden: boolean;
  updated_at: string | null;
}

const API_URL =
  import.meta.env.VITE_API_URL ??
  (import.meta.env.DEV ? "http://localhost:8000/api" : "/api");

async function request<T>(symbol: string, method: "GET" | "PUT", body?: ChartDrawingDocument) {
  const headers = new Headers({ "Content-Type": "application/json" });
  const token = localStorage.getItem("psa_token");
  if (token) headers.set("Authorization", `Bearer ${token}`);
  const response = await fetch(
    `${API_URL}/chart/drawings/${encodeURIComponent(symbol)}`,
    {
      method,
      headers,
      body: body ? JSON.stringify({ drawings: body.drawings, hidden: body.hidden }) : undefined,
      cache: "no-store",
    },
  );
  if (!response.ok) {
    const data = await response.json().catch(() => ({})) as { detail?: string };
    throw new Error(data.detail ?? `Could not ${method === "GET" ? "load" : "save"} chart drawings (${response.status}).`);
  }
  return response.json() as Promise<T>;
}

export const chartDrawingsApi = {
  load: (symbol: string) => request<ChartDrawingDocument>(symbol, "GET"),
  save: (symbol: string, document: ChartDrawingDocument) => request<ChartDrawingDocument>(symbol, "PUT", document),
};
