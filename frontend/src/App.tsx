import { Suspense, lazy, type ReactNode } from "react";
import { Link, Navigate, Route, Routes, useLocation } from "react-router-dom";
import { Layout } from "./components/Layout";
import { LoadingState } from "./components/ui";
import { Dashboard } from "./pages/Dashboard";
import { AuthProvider, safeNextPath, useAuth } from "./services/auth";

const Market = lazy(() => import("./pages/Market").then((m) => ({ default: m.Market })));
const Screener = lazy(() => import("./pages/Screener").then((m) => ({ default: m.Screener })));
const Watchlist = lazy(() => import("./pages/Watchlist").then((m) => ({ default: m.Watchlist })));
const StockDetail = lazy(() => import("./pages/StockDetail").then((m) => ({ default: m.StockDetail })));
const SectorAnalysis = lazy(() => import("./pages/SectorAnalysis").then((m) => ({ default: m.SectorAnalysis })));
const SectorReturns = lazy(() => import("./pages/SectorReturns").then((m) => ({ default: m.SectorReturns })));
const TradingJournal = lazy(() => import("./pages/TradingJournal").then((m) => ({ default: m.default })));
const StockAnalysis = lazy(() => import("./pages/StockAnalysis").then((m) => ({ default: m.StockAnalysis })));
const News = lazy(() => import("./pages/News").then((m) => ({ default: m.News })));
const Portfolio = lazy(() => import("./pages/Portfolio").then((m) => ({ default: m.Portfolio })));
const Settings = lazy(() => import("./pages/Settings").then((m) => ({ default: m.Settings })));
const Login = lazy(() => import("./pages/Login").then((m) => ({ default: m.Login })));
const Register = lazy(() => import("./pages/Register").then((m) => ({ default: m.Register })));

function Protected({ children }: { children: ReactNode }) {
  const { status } = useAuth();
  const location = useLocation();
  if (status === "loading") {
    return <LoadingState label="Checking your session…" />;
  }
  if (status !== "authenticated") {
    const next = encodeURIComponent(`${location.pathname}${location.search}`);
    return <Navigate to={`/login?next=${next}`} replace />;
  }
  return <>{children}</>;
}

function RedirectIfAuthenticated({ children }: { children: ReactNode }) {
  const { status } = useAuth();
  const location = useLocation();
  if (status === "loading") {
    return <LoadingState label="Checking your session…" />;
  }
  if (status === "authenticated") {
    const nextParam = new URLSearchParams(location.search).get("next");
    return <Navigate to={safeNextPath(nextParam, "/")} replace />;
  }
  return <>{children}</>;
}

function NotFound() {
  return (
    <section className="not-found">
      <h1>Page Not Found</h1>
      <p>The requested page does not exist or may have moved.</p>
      <Link className="button" to="/">Return to Dashboard</Link>
    </section>
  );
}

export default function App() {
  return (
    <AuthProvider>
      <Suspense fallback={<LoadingState label="Loading page…" />}>
        <Routes>
          <Route element={<Layout />}>
            <Route index element={<Dashboard />} />
            <Route path="chart" element={<Market />} />
            <Route path="market" element={<Market />} />
            <Route path="screener" element={<Screener />} />
            <Route path="watchlist" element={<Watchlist />} />
            <Route path="stocks/:symbol" element={<StockDetail />} />
            <Route path="sectors" element={<SectorAnalysis />} />
            <Route path="sector-returns" element={<SectorReturns />} />
            <Route path="journal" element={<TradingJournal />} />
            <Route path="trading-journal" element={<TradingJournal />} />
            <Route path="stock-analysis" element={<StockAnalysis />} />
            <Route path="news" element={<News />} />
            <Route path="portfolio" element={<Protected><Portfolio /></Protected>} />
            <Route path="settings" element={<Protected><Settings /></Protected>} />
            <Route path="login" element={<RedirectIfAuthenticated><Login /></RedirectIfAuthenticated>} />
            <Route path="register" element={<RedirectIfAuthenticated><Register /></RedirectIfAuthenticated>} />
            <Route path="*" element={<NotFound />} />
          </Route>
        </Routes>
      </Suspense>
    </AuthProvider>
  );
}
