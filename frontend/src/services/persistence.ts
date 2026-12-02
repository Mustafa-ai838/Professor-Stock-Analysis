import { useEffect, useState } from "react";
import { SETTINGS_VERSION } from "../config/chartConfig";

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
