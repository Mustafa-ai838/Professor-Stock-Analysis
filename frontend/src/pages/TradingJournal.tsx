import { useCallback, useEffect, useMemo, useState } from "react";
import {
  BookOpen,
  Calculator,
  Camera,
  FolderOpen,
  HelpCircle,
  LineChart,
  ListChecks,
  Lock,
  Settings2,
  ShieldAlert,
  TableProperties,
} from "lucide-react";
import { journalDb, type FullJournalSnapshot } from "../components/journal/journalDb.ts";
import {
  computeJournalSummary,
  DEFAULT_CAPITAL,
  DEFAULT_RISK_PERCENT,
  enrichTradesWithRunningTotal,
} from "../components/journal/journalEngine.ts";
import { JournalPart1Tab } from "../components/journal/JournalPart1Tab.tsx";
import { JournalPart2Tab } from "../components/journal/JournalPart2Tab.tsx";
import { JournalChartsTab } from "../components/journal/JournalChartsTab.tsx";
import { JournalMistakesTab } from "../components/journal/JournalMistakesTab.tsx";
import { JournalSummaryTab } from "../components/journal/JournalSummaryTab.tsx";
import { JournalCalculatorTab } from "../components/journal/JournalCalculatorTab.tsx";
import { JournalLibraryTab } from "../components/journal/JournalLibraryTab.tsx";
import { JournalListsTab } from "../components/journal/JournalListsTab.tsx";
import { JournalHelpTab } from "../components/journal/JournalHelpTab.tsx";
import type { JournalCalculatorPrefill, JournalSectionId } from "../components/journal/journalTypes.ts";

const EMPTY_SNAPSHOT: FullJournalSnapshot = {
  settings: {
    capital: DEFAULT_CAPITAL,
    risk_percent: DEFAULT_RISK_PERCENT,
    fixed_risk_rs: null,
    updated_at: null,
  },
  lists: {
    trading_style: [],
    reason_enter: [],
    reason_exit: [],
    last_remark: [],
  },
  trades: [],
  mistakes: [],
  topics: [],
  resources: [],
  storageMode: "indexeddb",
};

export function TradingJournal() {
  const [activeTab, setActiveTab] = useState<JournalSectionId>("part1");
  const [snapshot, setSnapshot] = useState<FullJournalSnapshot>(EMPTY_SNAPSHOT);
  const [loading, setLoading] = useState(true);
  const [errMsg, setErrMsg] = useState("");
  const [showPart1Form, setShowPart1Form] = useState(false);
  const [calcPrefill, setCalcPrefill] = useState<JournalCalculatorPrefill | null>(null);
  const [preselectMistakeTradeNo, setPreselectMistakeTradeNo] = useState<number | null>(null);

  const reloadAll = useCallback(async () => {
    setErrMsg("");
    try {
      const next = await journalDb.loadAll();
      setSnapshot(next);
    } catch (cause) {
      setErrMsg(cause instanceof Error ? cause.message : "Could not load private browser Journal storage.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void reloadAll();
  }, [reloadAll]);

  const enrichedAsc = useMemo(
    () => enrichTradesWithRunningTotal(snapshot.settings.capital, snapshot.trades, snapshot.mistakes),
    [snapshot.settings.capital, snapshot.trades, snapshot.mistakes],
  );

  const summary = useMemo(
    () => computeJournalSummary(snapshot.settings, enrichedAsc, snapshot.lists),
    [snapshot.settings, enrichedAsc, snapshot.lists],
  );

  return (
    <div className="pj-page">
      <div className="pj-page-header">
        <div>
          <h1>Trading Journal</h1>
          <p className="pj-muted-xs">
            Personal manual trading workbook — Part 1, Part 2, Charts, Mistakes, Summary, Calculator, Library, Lists &amp; Help
          </p>
        </div>
        <div className="pj-privacy-pill" title="Saved privately in this browser with no separate login required">
          <Lock size={13} />
          <span>Private Browser Workspace ({snapshot.storageMode === "indexeddb" ? "IndexedDB" : "LocalStorage"})</span>
        </div>
      </div>

      {/* Horizontally scrollable 9 workbook sections (never hidden on mobile) */}
      <nav className="pj-subtabs" aria-label="Journal sections">
        <button type="button" className={`pj-subtab ${activeTab === "part1" ? "is-active" : ""}`} onClick={() => setActiveTab("part1")}>
          <ListChecks size={15} /> Part 1 ({snapshot.trades.length})
        </button>
        <button type="button" className={`pj-subtab ${activeTab === "part2" ? "is-active" : ""}`} onClick={() => setActiveTab("part2")}>
          <TableProperties size={15} /> Part 2
        </button>
        <button type="button" className={`pj-subtab ${activeTab === "charts" ? "is-active" : ""}`} onClick={() => setActiveTab("charts")}>
          <Camera size={15} /> Charts
        </button>
        <button type="button" className={`pj-subtab ${activeTab === "mistakes" ? "is-active" : ""}`} onClick={() => setActiveTab("mistakes")}>
          <ShieldAlert size={15} /> Mistakes ({snapshot.mistakes.length})
        </button>
        <button type="button" className={`pj-subtab ${activeTab === "summary" ? "is-active" : ""}`} onClick={() => setActiveTab("summary")}>
          <LineChart size={15} /> Summary
        </button>
        <button type="button" className={`pj-subtab ${activeTab === "calculator" ? "is-active" : ""}`} onClick={() => setActiveTab("calculator")}>
          <Calculator size={15} /> Calculator
        </button>
        <button type="button" className={`pj-subtab ${activeTab === "library" ? "is-active" : ""}`} onClick={() => setActiveTab("library")}>
          <FolderOpen size={15} /> Library
        </button>
        <button type="button" className={`pj-subtab ${activeTab === "lists" ? "is-active" : ""}`} onClick={() => setActiveTab("lists")}>
          <Settings2 size={15} /> Lists
        </button>
        <button type="button" className={`pj-subtab ${activeTab === "help" ? "is-active" : ""}`} onClick={() => setActiveTab("help")}>
          <HelpCircle size={15} /> Help
        </button>
      </nav>

      {errMsg && <div className="pj-alert pj-alert-error">{errMsg}</div>}
      {loading && snapshot.trades.length === 0 ? (
        <div className="pj-loading">
          <BookOpen size={16} /> Opening personal Trading Journal…
        </div>
      ) : (
        <>
          {activeTab === "part1" && (
            <JournalPart1Tab
              snapshot={snapshot}
              trades={enrichedAsc}
              mistakes={snapshot.mistakes}
              showNewForm={showPart1Form}
              prefill={calcPrefill}
              onClearPrefill={() => setCalcPrefill(null)}
              onToggleNewForm={setShowPart1Form}
              onChanged={reloadAll}
              onAddMistakeForTrade={(tno) => {
                setPreselectMistakeTradeNo(tno);
                setActiveTab("mistakes");
              }}
            />
          )}
          {activeTab === "part2" && (
            <JournalPart2Tab trades={enrichedAsc} lists={snapshot.lists} onChanged={reloadAll} />
          )}
          {activeTab === "charts" && (
            <JournalChartsTab trades={enrichedAsc} mistakes={snapshot.mistakes} summary={summary} onChanged={reloadAll} />
          )}
          {activeTab === "mistakes" && (
            <JournalMistakesTab
              mistakes={snapshot.mistakes}
              trades={enrichedAsc}
              preselectedTradeNo={preselectMistakeTradeNo}
              onClearPreselect={() => setPreselectMistakeTradeNo(null)}
              onChanged={reloadAll}
            />
          )}
          {activeTab === "summary" && <JournalSummaryTab summary={summary} />}
          {activeTab === "calculator" && (
            <JournalCalculatorTab
              settings={snapshot.settings}
              trades={enrichedAsc}
              onChanged={reloadAll}
              onSendToPart1={(prefill) => {
                setCalcPrefill(prefill);
                setShowPart1Form(true);
                setActiveTab("part1");
              }}
            />
          )}
          {activeTab === "library" && (
            <JournalLibraryTab topics={snapshot.topics} resources={snapshot.resources} onChanged={reloadAll} />
          )}
          {activeTab === "lists" && (
            <JournalListsTab lists={snapshot.lists} trades={enrichedAsc} onChanged={reloadAll} />
          )}
          {activeTab === "help" && <JournalHelpTab storageMode={snapshot.storageMode} />}
        </>
      )}
    </div>
  );
}

export default TradingJournal;
