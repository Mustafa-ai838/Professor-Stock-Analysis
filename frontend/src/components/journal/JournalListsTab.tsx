import { useState } from "react";
import { ArrowDown, ArrowUp, Check, Edit3, Eye, EyeOff, Plus, Trash2 } from "lucide-react";
import { journalDb } from "./journalDb.ts";
import type { JournalListName, JournalListOption, JournalLists, JournalTradeView } from "./journalTypes.ts";

const LIST_SECTIONS: Array<{ key: JournalListName; title: string; hint: string }> = [
  { key: "trading_style", title: "Trading Style", hint: "Used in Part 1 dropdown and Summary Table 2" },
  { key: "reason_enter", title: "Reason to Enter", hint: "Prefix with 'System:' or 'Emotional:' so Summary Table 1 groups accurately" },
  { key: "reason_exit", title: "Reason to Exit", hint: "Used when closing a trade and in Summary Table 5" },
  { key: "last_remark", title: "Last Remark", hint: "Action review rating used in Part 2 and Summary Table 3 (CLOSED trades only)" },
];

export function JournalListsTab({
  lists,
  trades,
  onChanged,
}: {
  lists: JournalLists;
  trades: JournalTradeView[];
  onChanged: () => Promise<void>;
}) {
  const [newDrafts, setNewDrafts] = useState<Record<string, string>>({});
  const [renamingId, setRenamingId] = useState<number | null>(null);
  const [renameText, setRenameText] = useState("");
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");

  function isOptionUsedByTrade(opt: JournalListOption): boolean {
    return trades.some((t) => {
      if (opt.list_name === "trading_style") return t.trading_style === opt.value;
      if (opt.list_name === "reason_enter") return t.reason_enter === opt.value;
      if (opt.list_name === "reason_exit") return t.reason_exit === opt.value;
      if (opt.list_name === "last_remark") return t.last_remark === opt.value;
      return false;
    });
  }

  async function addOption(listName: JournalListName) {
    const val = (newDrafts[listName] ?? "").trim();
    if (!val) return;
    setErr("");
    setMsg("");
    try {
      await journalDb.addListOption(listName, val);
      setNewDrafts({ ...newDrafts, [listName]: "" });
      await onChanged();
      setMsg(`Added '${val}'. Summary & dropdowns updated immediately.`);
    } catch (cause) {
      setErr(cause instanceof Error ? cause.message : "Could not add option.");
    }
  }

  async function saveRename(opt: JournalListOption) {
    if (!renameText.trim()) return;
    setErr("");
    try {
      await journalDb.updateListOption(opt.id, { value: renameText.trim() });
      setRenamingId(null);
      await onChanged();
      setMsg(`Renamed option to '${renameText.trim()}'.`);
    } catch (cause) {
      setErr(cause instanceof Error ? cause.message : "Could not rename option.");
    }
  }

  async function toggleHide(opt: JournalListOption) {
    setErr("");
    try {
      await journalDb.updateListOption(opt.id, { is_active: !opt.is_active });
      await onChanged();
    } catch (cause) {
      setErr(cause instanceof Error ? cause.message : "Could not update option visibility.");
    }
  }

  async function move(listName: JournalListName, items: JournalListOption[], index: number, dir: -1 | 1) {
    const swapIdx = index + dir;
    if (swapIdx < 0 || swapIdx >= items.length) return;
    const next = [...items];
    const [moved] = next.splice(index, 1);
    next.splice(swapIdx, 0, moved);
    setErr("");
    try {
      await journalDb.reorderList(listName, next.map((x) => x.id));
      await onChanged();
    } catch (cause) {
      setErr(cause instanceof Error ? cause.message : "Could not reorder options.");
    }
  }

  async function deleteUnused(opt: JournalListOption) {
    setErr("");
    try {
      await journalDb.deleteListOption(opt.id);
      await onChanged();
      setMsg(`Deleted unused option '${opt.value}'.`);
    } catch (cause) {
      setErr(cause instanceof Error ? cause.message : "Cannot delete option.");
    }
  }

  return (
    <div className="pj-section">
      <div className="pj-info-banner">
        <span>
          <b>Lists Rules:</b> Confidence is fixed at <b>0 to 5</b> (not a customizable list). Options already used by a saved trade cannot be permanently deleted — hide them instead so existing trades keep their original text.
        </span>
      </div>

      {err && <div className="pj-alert pj-alert-error">{err}</div>}
      {msg && <div className="pj-alert pj-alert-ok">{msg}</div>}

      <div className="pj-grid-2">
        {LIST_SECTIONS.map((sec) => {
          const items = lists[sec.key] ?? [];
          return (
            <div key={sec.key} className="pj-form-card">
              <h4>{sec.title}</h4>
              <p className="pj-muted-xs" style={{ marginBottom: 8 }}>{sec.hint}</p>

              <div className="pj-list-items">
                {items.map((opt, idx) => {
                  const used = isOptionUsedByTrade(opt);
                  return (
                    <div key={opt.id} className={`pj-list-opt-row ${!opt.is_active ? "is-hidden" : ""}`}>
                      {renamingId === opt.id ? (
                        <div className="pj-inline-add" style={{ flex: 1 }}>
                          <input
                            type="text"
                            className="pj-input pj-input-compact"
                            value={renameText}
                            onChange={(e) => setRenameText(e.target.value)}
                            onKeyDown={(e) => e.key === "Enter" && void saveRename(opt)}
                          />
                          <button type="button" className="button button-small" onClick={() => void saveRename(opt)}>
                            <Check size={12} />
                          </button>
                        </div>
                      ) : (
                        <span className="pj-list-opt-label">
                          {opt.value} {!opt.is_active && <small>(hidden)</small>}
                        </span>
                      )}

                      <div className="pj-list-opt-actions">
                        <button type="button" className="icon-btn" onClick={() => void move(sec.key, items, idx, -1)} disabled={idx === 0} title="Move up">
                          <ArrowUp size={13} />
                        </button>
                        <button type="button" className="icon-btn" onClick={() => void move(sec.key, items, idx, 1)} disabled={idx === items.length - 1} title="Move down">
                          <ArrowDown size={13} />
                        </button>
                        <button
                          type="button"
                          className="icon-btn"
                          onClick={() => {
                            setRenamingId(opt.id);
                            setRenameText(opt.value);
                          }}
                          title="Rename option"
                        >
                          <Edit3 size={13} />
                        </button>
                        <button type="button" className="icon-btn" onClick={() => void toggleHide(opt)} title={opt.is_active ? "Hide" : "Show"}>
                          {opt.is_active ? <EyeOff size={13} /> : <Eye size={13} />}
                        </button>
                        <button
                          type="button"
                          className="icon-btn danger-action"
                          disabled={used}
                          onClick={() => void deleteUnused(opt)}
                          title={used ? "Used by existing trade (use Hide instead)" : "Delete unused option"}
                        >
                          <Trash2 size={13} />
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>

              <div className="pj-inline-add">
                <input
                  type="text"
                  className="pj-input pj-input-compact"
                  value={newDrafts[sec.key] ?? ""}
                  onChange={(e) => setNewDrafts({ ...newDrafts, [sec.key]: e.target.value })}
                  placeholder={`New ${sec.title} option…`}
                  onKeyDown={(e) => e.key === "Enter" && (e.preventDefault(), void addOption(sec.key))}
                />
                <button type="button" className="button button-outline button-small" onClick={() => void addOption(sec.key)}>
                  <Plus size={13} /> Add
                </button>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
