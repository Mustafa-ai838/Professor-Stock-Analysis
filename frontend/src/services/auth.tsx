import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type PropsWithChildren,
} from "react";
import { ApiError, api, clearApiSessionCaches, registerUnauthorizedHandler } from "./api";

export type AuthStatus = "loading" | "authenticated" | "unauthenticated";

interface AuthContextValue {
  status: AuthStatus;
  token: string | null;
  email: string | null;
  storagePersistent: boolean | null;
  signIn: (token: string, email: string) => void;
  signOut: () => void;
  refreshSession: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function safeNextPath(rawNext: string | null | undefined, fallback = "/"): string {
  if (!rawNext || typeof rawNext !== "string") return fallback;
  const trimmed = rawNext.trim();
  if (!trimmed.startsWith("/") || trimmed.startsWith("//")) return fallback;
  if (trimmed === "/login" || trimmed.startsWith("/login?") || trimmed === "/register" || trimmed.startsWith("/register?")) {
    return fallback;
  }
  return trimmed;
}

function readStoredToken(): string | null {
  try {
    const t = localStorage.getItem("psa_token");
    return t && t.trim() ? t.trim() : null;
  } catch {
    return null;
  }
}

function readStoredEmail(): string | null {
  try {
    const e = localStorage.getItem("psa_email");
    return e && e.trim() ? e.trim() : null;
  } catch {
    return null;
  }
}

function clearStoredSession(): void {
  try {
    localStorage.removeItem("psa_token");
    localStorage.removeItem("psa_email");
  } catch {
    // ignore storage errors
  }
}

export function AuthProvider({ children }: PropsWithChildren) {
  const initialToken = readStoredToken();
  const [status, setStatus] = useState<AuthStatus>(() => (initialToken ? "loading" : "unauthenticated"));
  const [token, setToken] = useState<string | null>(initialToken);
  const [email, setEmail] = useState<string | null>(() => (initialToken ? readStoredEmail() : null));
  const [storagePersistent, setStoragePersistent] = useState<boolean | null>(null);

  const verifyCurrentSession = useCallback(async () => {
    const activeToken = readStoredToken();
    if (!activeToken) {
      setToken(null);
      setEmail(null);
      setStatus("unauthenticated");
      return;
    }
    try {
      const me = await api.me();
      if (typeof me.storage_persistent === "boolean") {
        setStoragePersistent(me.storage_persistent);
      }
      if (me.is_demo || !me.email) {
        clearStoredSession();
        clearApiSessionCaches();
        setToken(null);
        setEmail(null);
        setStatus("unauthenticated");
        return;
      }
      localStorage.setItem("psa_email", me.email);
      setToken(activeToken);
      setEmail(me.email);
      setStatus("authenticated");
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 401) {
        clearStoredSession();
        clearApiSessionCaches();
        setToken(null);
        setEmail(null);
        setStatus("unauthenticated");
        return;
      }
      // Network/transient outage while a token exists locally: preserve cached session without bouncing to /login
      setToken(activeToken);
      setEmail(readStoredEmail());
      setStatus("authenticated");
    }
  }, []);

  useEffect(() => {
    void verifyCurrentSession();
  }, [verifyCurrentSession]);

  useEffect(() => {
    const handleUnauthorized = () => {
      clearStoredSession();
      clearApiSessionCaches();
      setToken(null);
      setEmail(null);
      setStatus("unauthenticated");
    };
    const unsubscribe = registerUnauthorizedHandler(handleUnauthorized);

    const onStorage = (event: StorageEvent) => {
      if (event.key !== "psa_token" && event.key !== "psa_email") return;
      const nextToken = readStoredToken();
      if (!nextToken) {
        clearApiSessionCaches();
        setToken(null);
        setEmail(null);
        setStatus("unauthenticated");
      } else {
        setToken(nextToken);
        setEmail(readStoredEmail());
        setStatus("loading");
        void verifyCurrentSession();
      }
    };
    window.addEventListener("storage", onStorage);
    return () => {
      unsubscribe();
      window.removeEventListener("storage", onStorage);
    };
  }, [verifyCurrentSession]);

  const signIn = useCallback((nextToken: string, nextEmail: string) => {
    clearApiSessionCaches();
    localStorage.setItem("psa_token", nextToken);
    localStorage.setItem("psa_email", nextEmail);
    setToken(nextToken);
    setEmail(nextEmail);
    setStatus("authenticated");
  }, []);

  const signOut = useCallback(() => {
    clearStoredSession();
    clearApiSessionCaches();
    setToken(null);
    setEmail(null);
    setStatus("unauthenticated");
  }, []);

  const value = useMemo<AuthContextValue>(
    () => ({
      status,
      token,
      email,
      storagePersistent,
      signIn,
      signOut,
      refreshSession: verifyCurrentSession,
    }),
    [status, token, email, storagePersistent, signIn, signOut, verifyCurrentSession],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used within an AuthProvider.");
  }
  return ctx;
}
