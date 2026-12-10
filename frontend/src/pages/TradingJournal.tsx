import { useState } from "react";
import { useAuth } from "../services/auth";

export default function TradingJournal() {
  const { status, email } = useAuth();
  const [tab, setTab] = useState("calculator");

  const tabs = ["Part 1", "Part 2", "Charts", "Mistakes", "Summary", "Calculator"];

  if (status !== "authenticated" && !email) {
    return <div style={{ padding: 20 }}>Please log in to use the Trading Journal.</div>;
  }

  return (
    <div style={{ padding: 16 }}>
      <h2>Trading Journal</h2>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginBottom: 16 }}>
        {tabs.map((t) => (
          <button key={t} onClick={() => setTab(t.toLowerCase().replace(" ", ""))} style={{ padding: "6px 12px", border: "1px solid #ccc", borderRadius: 4, background: tab === t.toLowerCase().replace(" ", "") ? "#2962ff" : "#fff", color: tab === t.toLowerCase().replace(" ", "") ? "#fff" : "#000", cursor: "pointer" }}>
            {t}
          </button>
        ))}
      </div>
      {tab === "calculator" && (
        <div>
          <p>Calculator tab - coming soon. Set capital and risk % in settings.</p>
        </div>
      )}
      {tab === "part1" && <div>Part 1 - Trade entry table (coming soon)</div>}
      {tab === "part2" && <div>Part 2 - Results (coming soon)</div>}
      {tab === "charts" && <div>Charts - upload screenshots (coming soon)</div>}
      {tab === "mistakes" && <div>Mistakes log (coming soon)</div>}
      {tab === "summary" && <div>Summary (coming soon)</div>}
    </div>
  );
}