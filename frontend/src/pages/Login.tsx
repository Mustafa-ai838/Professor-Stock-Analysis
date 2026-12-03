import { useEffect, useState, type FormEvent } from "react";
import { BarChart3, LogIn } from "lucide-react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { ApiError, api } from "../services/api";
import { safeNextPath, useAuth } from "../services/auth";

export function Login() {
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const { signIn } = useAuth();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [storageWarning, setStorageWarning] = useState("");
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    let active = true;
    api.health().then((h) => {
      if (active && h.storage_persistent === false) {
        setStorageWarning("Account sign-in requires a permanent shared PostgreSQL database. Configure DATABASE_URL for this deployment; hosted SQLite storage is temporary.");
      }
    }).catch(() => {});
    return () => { active = false; };
  }, []);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setLoading(true);
    try {
      const result = await api.login({ email, password });
      signIn(result.access_token, result.user.email);
      navigate(safeNextPath(searchParams.get("next"), "/"), { replace: true });
    } catch (cause) {
      setError(cause instanceof ApiError ? cause.message : "Unable to sign in. Please verify your credentials.");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="auth-page">
      <div className="auth-card">
        <Link to="/" className="auth-brand">
          <span className="brand-mark"><BarChart3 size={22} /></span>
          Professor Stock Analysis
        </Link>
        <h1>Sign In</h1>
        <p>Access your personal watchlist, portfolio, and settings.</p>
        <form onSubmit={handleSubmit} className="auth-form">
          <label>
            Email address
            <input
              required
              type="email"
              autoComplete="email"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              placeholder="you@example.com"
            />
          </label>
          <label>
            Password
            <input
              required
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              placeholder="Enter your password"
            />
          </label>
          {storageWarning && <div className="notice-banner stale" style={{ marginBottom: 10 }}><span className="notice-dot" /><span>{storageWarning}</span></div>}
          {error && <div className="inline-error">{error}</div>}
          <button className="button auth-submit" disabled={loading} type="submit">
            <LogIn size={16} />
            {loading ? "Signing in…" : "Sign In"}
          </button>
        </form>
        <div className="auth-switch">
          Don't have an account? <Link className="text-link" to="/register">Create account</Link>
        </div>
      </div>
    </div>
  );
}
export default Login;
