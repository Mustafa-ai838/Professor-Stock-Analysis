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
  local_only?: boolean;
}

import { handleUnauthorizedToken, resolveApiBaseUrl } from "./api";
import { readLocalRecord, writeLocalRecord } from "./localPersistence";

const API_URL = resolveApiBaseUrl();

async function request<T>(symbol: string, method: "GET" | "PUT", body?: ChartDrawingDocument) {
  const headers = new Headers({ "Content-Type": "application/json" });
  const token = localStorage.getItem("psa_token");
  if (token) headers.set("Authorization", `Bearer ${token}`);
  const cacheKey = `api:/chart/drawings/${symbol.trim().toUpperCase()}`;
  let responseStatus: number | undefined;
  try {
    const response = await fetch(
      `${API_URL}/chart/drawings/${encodeURIComponent(symbol)}`,
      {
        method,
        headers,
        body: body ? JSON.stringify({ drawings: body.drawings, hidden: body.hidden }) : undefined,
        cache: "no-store",
      },
    );
    responseStatus = response.status;
    if (!response.ok) {
      const data = await response.json().catch(() => ({})) as { detail?: string };
      if (response.status === 401 && token) {
        handleUnauthorizedToken();
      }
      const error = new Error(data.detail ?? `Could not ${method === "GET" ? "load" : "save"} chart drawings (${response.status}).`);
      if (method === "GET" && response.status >= 500) {
        const cached = await readLocalRecord<ChartDrawingDocument>(cacheKey);
        if (cached) return { ...cached, local_only: true } as T;
      }
      throw error;
    }
    const result = await response.json() as ChartDrawingDocument;
    if (method === "PUT") {
      try {
        await writeLocalRecord(cacheKey, result);
      } catch (error) {
        console.error("The server saved chart drawings, but the local snapshot could not be updated.", error);
      }
      return result as T;
    }
    const cached = await readLocalRecord<ChartDrawingDocument>(cacheKey);
    if (!cached) {
      await writeLocalRecord(cacheKey, result);
      return result as T;
    }
    const remoteMs = result.updated_at ? Date.parse(result.updated_at) : 0;
    const cachedMs = cached.updated_at ? Date.parse(cached.updated_at) : 0;
    if (remoteMs > cachedMs && result.updated_at) {
      await writeLocalRecord(cacheKey, { ...result, local_only: false });
      return { ...result, local_only: false } as T;
    }
    const drawings = new Map(cached.drawings.map((drawing) => [drawing.id, drawing]));
    for (const drawing of result.drawings) drawings.set(drawing.id, drawing);
    const merged = {
      ...result,
      drawings: Array.from(drawings.values()),
      hidden: result.hidden || cached.hidden,
      local_only: result.drawings.length < drawings.size,
    };
    await writeLocalRecord(cacheKey, merged);
    return merged as T;
  } catch (error) {
    if (method === "GET" && (responseStatus === undefined || responseStatus >= 500)) {
      const cached = await readLocalRecord<ChartDrawingDocument>(cacheKey);
      if (cached) return { ...cached, local_only: true } as T;
    }
    throw error;
  }
}

export const chartDrawingsApi = {
  load: (symbol: string) => request<ChartDrawingDocument>(symbol, "GET"),
  save: (symbol: string, document: ChartDrawingDocument) => request<ChartDrawingDocument>(symbol, "PUT", document),
};
