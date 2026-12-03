import { useEffect, useState } from "react";
import { SETTINGS_VERSION } from "../config/chartConfig";
import { ApiError } from "./api";

export interface SaveBadgeState {
  status: "idle" | "saving" | "saved" | "error";
  label: string;
  updatedAt: number;
}

let currentBadge: SaveBadgeState = { status: "idle", label: "", updatedAt: 0 };
let clearTimer: number | null = null;
const badgeListeners = new Set<(state: SaveBadgeState) => void>();

function emitBadge(next: SaveBadgeState): void {
  currentBadge = next;
  for (const fn of badgeListeners) fn(next);
}

export function notifySaving(label = "Saving..."): void {
  if (clearTimer !== null) {
    window.clearTimeout(clearTimer);
    clearTimer = null;
  }
  emitBadge({ status: "saving", label, updatedAt: Date.now() });
}

export function notifySaved(label = "Saved"): void {
  if (clearTimer !== null) {
    window.clearTimeout(clearTimer);
    clearTimer = null;
  }
  emitBadge({ status: "saved", label, updatedAt: Date.now() });
  clearTimer = window.setTimeout(() => {
    emitBadge({ status: "idle", label: "", updatedAt: Date.now() });
  }, 2600);
}

export function formatSaveErrorReason(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 0) return "Network unavailable";
    return error.message || `Server error (${error.status})`;
  }
  if (error instanceof Error && error.message.trim()) {
    return error.message.trim();
  }
  return "Unknown error";
}

function isRetryableSaveError(error: unknown): boolean {
  if (error instanceof ApiError) {
    return error.status === 0 || error.status === 408 || error.status === 429 || error.status >= 500;
  }
  return true;
}

export async function saveWithRetry<T>(
  context: string,
  operation: () => Promise<T>,
  options?: {
    onSaved?: (result: T) => void;
    retries?: number;
    delayMs?: number;
    silentBadge?: boolean;
  },
): Promise<T> {
  const retries = options?.retries ?? 1;
  const delayMs = options?.delayMs ?? 350;
  if (!options?.silentBadge) {
    notifySaving("Saving...");
  }
  let lastError: unknown;
  for (let attempt = 0; attempt <= retries; attempt += 1) {
    try {
      const result = await operation();
      options?.onSaved?.(result);
      if (!options?.silentBadge) {
        notifySaved("Saved");
      }
      return result;
    } catch (error) {
      lastError = error;
      const reason = formatSaveErrorReason(error);
      if (attempt < retries && isRetryableSaveError(error)) {
        console.warn(`[Save retry ${attempt + 1}/${retries}] ${context}: ${reason}`, error);
        await new Promise((resolve) => window.setTimeout(resolve, delayMs));
        continue;
      }
      console.error(`[Save failed] ${context}: ${reason}`, error);
      if (!options?.silentBadge) {
        const concise = reason.length > 52 ? `${reason.slice(0, 49)}...` : reason;
        notifySaveError(`Save failed: ${concise}`);
      }
      throw error;
    }
  }
  throw lastError;
}

export function notifySaveError(label = "Save failed"): void {
  if (clearTimer !== null) {
    window.clearTimeout(clearTimer);
    clearTimer = null;
  }
  emitBadge({ status: "error", label, updatedAt: Date.now() });
}

export function useSaveBadge(): SaveBadgeState {
  const [state, setState] = useState<SaveBadgeState>(currentBadge);
  useEffect(() => {
    badgeListeners.add(setState);
    return () => {
      badgeListeners.delete(setState);
    };
  }, []);
  return state;
}

export function scopedCacheKey(prefix: string): string {
  const email = localStorage.getItem("psa_email")?.trim().toLowerCase() || "guest";
  return `${prefix}:${email}`;
}

export function readCachedJson<T>(key: string, fallback: T): T {
  try {
    const raw = localStorage.getItem(key);
    if (!raw) return fallback;
    return JSON.parse(raw) as T;
  } catch {
    return fallback;
  }
}

export function writeCachedJson(key: string, value: unknown): void {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // Ignore storage quota errors cleanly
  }
}

export function migrateMissingDefaults<T extends Record<string, unknown>>(
  saved: Partial<T> | null | undefined,
  defaults: T,
): T {
  const result: Record<string, unknown> = saved && typeof saved === "object" ? { ...saved } : {};
  for (const [k, defVal] of Object.entries(defaults)) {
    if (result[k] === undefined || result[k] === null) {
      result[k] = Array.isArray(defVal)
        ? [...defVal]
        : defVal && typeof defVal === "object"
        ? { ...(defVal as Record<string, unknown>) }
        : defVal;
    }
  }
  result.settingsVersion = SETTINGS_VERSION;
  return result as T;
}
