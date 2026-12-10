import { useState } from "react";
import { AlertTriangle, Archive, Edit3, ExternalLink, FolderOpen, Plus, RotateCcw, Search, Trash2 } from "lucide-react";
import { journalDb } from "./journalDb.ts";
import { formatJournalDate, todayPktDateInput } from "./journalEngine.ts";
import type { JournalLibraryResource, JournalLibraryTopic } from "./journalTypes.ts";

export function JournalLibraryTab({
  topics,
  resources,
  onChanged,
}: {
  topics: JournalLibraryTopic[];
  resources: JournalLibraryResource[];
  onChanged: () => Promise<void>;
}) {
  const [topicFilter, setTopicFilter] = useState("ALL");
  const [priorityFilter, setPriorityFilter] = useState("ALL");
  const [searchText, setSearchText] = useState("");
  const [showArchived, setShowArchived] = useState(false);

  const [showTopicForm, setShowTopicForm] = useState(false);
  const [topicEditing, setTopicEditing] = useState<JournalLibraryTopic | null>(null);
  const [tName, setTName] = useState("");
  const [tFolderLink, setTFolderLink] = useState("");
  const [tNote, setTNote] = useState("");

  const [showResForm, setShowResForm] = useState(false);
  const [resEditing, setResEditing] = useState<JournalLibraryResource | null>(null);
  const [rName, setRName] = useState("");
  const [rTopic, setRTopic] = useState(topics[0]?.topic ?? "Risk");
  const [rKeyPoint, setRKeyPoint] = useState("");
  const [rPriority, setRPriority] = useState("A");
  const [rLastRead, setRLastRead] = useState(todayPktDateInput());
  const [rLink, setRLink] = useState("");
  const [rNotes, setRNotes] = useState("");

  const [confirmDeleteResId, setConfirmDeleteResId] = useState<number | null>(null);
  const [errMsg, setErrMsg] = useState("");
  const [statusMsg, setStatusMsg] = useState("");

  const activeResources = resources.filter((r) => !r.is_archived);
  const totalPriorityA = activeResources.filter((r) => r.priority.toUpperCase() === "A").length;

  function openNewTopic() {
    setTopicEditing(null);
    setTName("");
    setTFolderLink("");
    setTNote("");
    setShowTopicForm(true);
    setErrMsg("");
  }

  function openEditTopic(tp: JournalLibraryTopic) {
    setTopicEditing(tp);
    setTName(tp.topic);
    setTFolderLink(tp.folder_link ?? "");
    setTNote(tp.note ?? "");
    setShowTopicForm(true);
    setErrMsg("");
  }

  async function saveTopic() {
    setErrMsg("");
    try {
      await journalDb.saveTopic({
        id: topicEditing?.id,
        topic: tName,
        folder_link: tFolderLink.trim() || null,
        note: tNote.trim() || null,
      });
      setShowTopicForm(false);
      setStatusMsg("Topic saved.");
      await onChanged();
    } catch (cause) {
      setErrMsg(cause instanceof Error ? cause.message : "Could not save topic.");
    }
  }

  async function deleteTopic(tp: JournalLibraryTopic) {
    setErrMsg("");
    try {
      await journalDb.deleteTopic(tp.id);
      setStatusMsg(`Topic '${tp.topic}' deleted.`);
      await onChanged();
    } catch (cause) {
      setErrMsg(cause instanceof Error ? cause.message : "Could not delete topic.");
    }
  }

  function openNewResource() {
    setResEditing(null);
    setRName("");
    setRTopic(topics[0]?.topic ?? "Risk");
    setRKeyPoint("");
    setRPriority("A");
    setRLastRead(todayPktDateInput());
    setRLink("");
    setRNotes("");
    setShowResForm(true);
    setErrMsg("");
  }

  function openEditResource(r: JournalLibraryResource) {
    setResEditing(r);
    setRName(r.file_name);
    setRTopic(r.topic);
    setRKeyPoint(r.key_point);
    setRPriority(r.priority);
    setRLastRead(r.last_read ?? "");
    setRLink(r.file_link ?? "");
    setRNotes(r.notes ?? "");
    setShowResForm(true);
    setErrMsg("");
  }

  async function saveResource() {
    setErrMsg("");
    try {
      await journalDb.saveResource({
        id: resEditing?.id,
        file_name: rName,
        topic: rTopic,
        key_point: rKeyPoint.trim(),
        priority: rPriority.trim().toUpperCase() || "B",
        last_read: rLastRead.trim() || null,
        file_link: rLink.trim() || null,
        notes: rNotes.trim() || null,
        is_archived: resEditing?.is_archived ?? false,
      });
      setShowResForm(false);
      setStatusMsg("Resource saved.");
      await onChanged();
    } catch (cause) {
      setErrMsg(cause instanceof Error ? cause.message : "Could not save resource.");
    }
  }

  async function toggleArchive(r: JournalLibraryResource) {
    try {
      await journalDb.saveResource({
        id: r.id,
        file_name: r.file_name,
        topic: r.topic,
        key_point: r.key_point,
        priority: r.priority,
        last_read: r.last_read,
        file_link: r.file_link,
        notes: r.notes,
        is_archived: !r.is_archived,
      });
      await onChanged();
    } catch (cause) {
      setErrMsg(cause instanceof Error ? cause.message : "Could not update resource.");
    }
  }

  async function removeResource(id: number) {
    try {
      await journalDb.deleteResource(id);
      setConfirmDeleteResId(null);
      await onChanged();
    } catch (cause) {
      setErrMsg(cause instanceof Error ? cause.message : "Could not delete resource.");
    }
  }

  const filteredResources = resources.filter((r) => {
    if (!showArchived && r.is_archived) return false;
    if (topicFilter !== "ALL" && r.topic.toLowerCase() !== topicFilter.toLowerCase()) return false;
    if (priorityFilter !== "ALL" && r.priority.toUpperCase() !== priorityFilter.toUpperCase()) return false;
    if (searchText.trim()) {
      const q = searchText.trim().toLowerCase();
      const hay = `${r.file_name} ${r.topic} ${r.key_point} ${r.notes ?? ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const topicStats = new Map<string, { files: number; priA: number }>();
  for (const r of activeResources) {
    const key = r.topic.toLowerCase();
    const prev = topicStats.get(key) ?? { files: 0, priA: 0 };
    prev.files += 1;
    if (r.priority.toUpperCase() === "A") prev.priA += 1;
    topicStats.set(key, prev);
  }

  return (
    <div className="pj-section">
      <div className="pj-info-banner">
        <span>
          <b>Personal Research Library:</b> Manual catalogue for your trading notes, PDFs, Mindset &amp; System links. Separate from other website modules.
        </span>
      </div>

      <div className="pj-toolbar">
        <div className="pj-toolbar-actions">
          <span className="pj-kpi-pill">Resources: <b>{activeResources.length}</b></span>
          <span className={`pj-kpi-pill ${totalPriorityA > 15 ? "is-warn" : ""}`}>
            Priority A: <b>{totalPriorityA}</b> {totalPriorityA > 15 ? "(Consider moving some to B)" : "(OK)"}
          </span>
        </div>
        <div className="pj-toolbar-actions">
          <button type="button" className="button button-outline button-small" onClick={openNewTopic}>
            <Plus size={14} /> Add Topic
          </button>
          <button type="button" className="button button-small" onClick={openNewResource}>
            <Plus size={14} /> Add Resource
          </button>
        </div>
      </div>

      {errMsg && <div className="pj-alert pj-alert-error">{errMsg}</div>}
      {statusMsg && <div className="pj-alert pj-alert-ok">{statusMsg}</div>}
      {totalPriorityA > 15 && (
        <div className="pj-warn-inline">
          <AlertTriangle size={14} /> Too many Priority A items ({totalPriorityA}). Keep Priority A focused to 10–15 items.
        </div>
      )}

      {showTopicForm && (
        <div className="pj-form-card">
          <h4>{topicEditing ? `Edit Topic: ${topicEditing.topic}` : "New Topic"}</h4>
          <div className="pj-grid-2">
            <div className="pj-field-group">
              <label className="pj-label">Topic Name *</label>
              <input type="text" className="pj-input" value={tName} onChange={(e) => setTName(e.target.value)} placeholder="e.g. Risk Management" />
            </div>
            <div className="pj-field-group">
              <label className="pj-label">Folder Link (https://...)</label>
              <input type="url" className="pj-input" value={tFolderLink} onChange={(e) => setTFolderLink(e.target.value)} placeholder="https://drive.google.com/..." />
            </div>
          </div>
          <div className="pj-field-group">
            <label className="pj-label">Note</label>
            <input type="text" className="pj-input" value={tNote} onChange={(e) => setTNote(e.target.value)} />
          </div>
          <div className="pj-form-actions">
            <button type="button" className="button button-small" onClick={() => void saveTopic()}>Save Topic</button>
            <button type="button" className="button button-outline button-small" onClick={() => setShowTopicForm(false)}>Cancel</button>
          </div>
        </div>
      )}

      {showResForm && (
        <div className="pj-form-card">
          <h4>{resEditing ? `Edit Resource: ${resEditing.file_name}` : "Add Resource"}</h4>
          <div className="pj-grid-2">
            <div className="pj-field-group">
              <label className="pj-label">Resource Name / Title *</label>
              <input type="text" className="pj-input" value={rName} onChange={(e) => setRName(e.target.value)} placeholder="e.g. Risk_1percent_Checklist.pdf" />
            </div>
            <div className="pj-field-group">
              <label className="pj-label">Topic</label>
              <select className="pj-input" value={rTopic} onChange={(e) => setRTopic(e.target.value)}>
                {topics.map((tp) => <option key={tp.id} value={tp.topic}>{tp.topic}</option>)}
              </select>
            </div>
            <div className="pj-field-group">
              <label className="pj-label">Priority</label>
              <select className="pj-input" value={rPriority} onChange={(e) => setRPriority(e.target.value)}>
                <option value="A">A — Read often</option>
                <option value="B">B — Sometimes</option>
                <option value="C">C — Reference</option>
              </select>
            </div>
            <div className="pj-field-group">
              <label className="pj-label">Last Read</label>
              <input type="date" className="pj-input" value={rLastRead} onChange={(e) => setRLastRead(e.target.value)} />
            </div>
          </div>
          <div className="pj-field-group">
            <label className="pj-label">One-line Key Point</label>
            <input type="text" className="pj-input" value={rKeyPoint} onChange={(e) => setRKeyPoint(e.target.value)} placeholder="Core takeaway in one line" />
          </div>
          <div className="pj-field-group">
            <label className="pj-label">Resource Link (optional URL)</label>
            <input type="url" className="pj-input" value={rLink} onChange={(e) => setRLink(e.target.value)} placeholder="https://..." />
          </div>
          <div className="pj-field-group">
            <label className="pj-label">Notes</label>
            <textarea className="pj-input" rows={2} value={rNotes} onChange={(e) => setRNotes(e.target.value)} />
          </div>
          <div className="pj-form-actions">
            <button type="button" className="button button-small" onClick={() => void saveResource()}>Save Resource</button>
            <button type="button" className="button button-outline button-small" onClick={() => setShowResForm(false)}>Cancel</button>
          </div>
        </div>
      )}

      {/* Topics Table */}
      <div className="pj-form-card">
        <h4>Topics ({topics.length})</h4>
        <div className="pj-table-wrap">
          <table className="pj-table pj-table-compact">
            <thead>
              <tr>
                <th>Topic</th>
                <th>Folder Link</th>
                <th className="text-right">Files</th>
                <th className="text-right">Priority A</th>
                <th>Note</th>
                <th className="text-right">Actions</th>
              </tr>
            </thead>
            <tbody>
              {topics.map((tp) => {
                const st = topicStats.get(tp.topic.toLowerCase()) ?? { files: 0, priA: 0 };
                return (
                  <tr key={tp.id}>
                    <td>
                      <button type="button" className="text-button" onClick={() => setTopicFilter(tp.topic)}>
                        <FolderOpen size={13} /> <b>{tp.topic}</b>
                      </button>
                    </td>
                    <td>
                      {tp.folder_link ? (
                        <a href={tp.folder_link} target="_blank" rel="noopener noreferrer" className="pj-link">
                          Open Folder <ExternalLink size={12} />
                        </a>
                      ) : <span className="pj-muted-xs">No folder link</span>}
                    </td>
                    <td className="text-right">{st.files}</td>
                    <td className="text-right">{st.priA}</td>
                    <td>{tp.note || "—"}</td>
                    <td className="text-right">
                      <div className="pj-row-actions">
                        <button type="button" className="button button-outline button-small" onClick={() => openEditTopic(tp)}>
                          <Edit3 size={12} /> Edit
                        </button>
                        {st.files === 0 && (
                          <button type="button" className="button button-outline button-small" onClick={() => void deleteTopic(tp)}>
                            <Trash2 size={12} />
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      {/* Filters */}
      <div className="pj-filters-bar">
        <div className="pj-search-box">
          <Search size={14} />
          <input type="text" value={searchText} onChange={(e) => setSearchText(e.target.value)} placeholder="Search resource, key point, notes…" />
        </div>
        <select className="pj-select" value={topicFilter} onChange={(e) => setTopicFilter(e.target.value)}>
          <option value="ALL">All Topics</option>
          {topics.map((tp) => <option key={tp.id} value={tp.topic}>{tp.topic}</option>)}
        </select>
        <select className="pj-select" value={priorityFilter} onChange={(e) => setPriorityFilter(e.target.value)}>
          <option value="ALL">All Priorities</option>
          <option value="A">Priority A</option>
          <option value="B">Priority B</option>
          <option value="C">Priority C</option>
        </select>
        <label className="pj-checkbox-line">
          <input type="checkbox" checked={showArchived} onChange={(e) => setShowArchived(e.target.checked)} />
          <span>Show Archived</span>
        </label>
      </div>

      {/* Resources List */}
      {filteredResources.length === 0 ? (
        <div className="pj-empty">No resources match your filters. Click Add Resource above to record a study item.</div>
      ) : (
        <>
          <div className="pj-table-wrap pj-desktop-only">
            <table className="pj-table">
              <thead>
                <tr>
                  <th>File / Title</th>
                  <th>Topic</th>
                  <th>Key Point</th>
                  <th>Priority</th>
                  <th>Last Read</th>
                  <th>Link</th>
                  <th className="text-right">Actions</th>
                </tr>
              </thead>
              <tbody>
                {filteredResources.map((r) => (
                  <tr key={r.id}>
                    <td><b>{r.file_name}</b>{r.is_archived && <span className="pj-badge-archived"> Archived</span>}</td>
                    <td>{r.topic}</td>
                    <td>{r.key_point || "—"}</td>
                    <td><span className={`pj-prio-badge prio-${r.priority.toLowerCase()}`}>{r.priority}</span></td>
                    <td>{formatJournalDate(r.last_read)}</td>
                    <td>
                      {r.file_link ? (
                        <a href={r.file_link} target="_blank" rel="noopener noreferrer" className="pj-link">
                          Open <ExternalLink size={12} />
                        </a>
                      ) : "—"}
                    </td>
                    <td className="text-right">
                      <div className="pj-row-actions">
                        <button type="button" className="button button-outline button-small" onClick={() => openEditResource(r)}>
                          <Edit3 size={12} /> Edit
                        </button>
                        <button type="button" className="button button-outline button-small" onClick={() => void toggleArchive(r)} title={r.is_archived ? "Restore" : "Archive"}>
                          {r.is_archived ? <RotateCcw size={12} /> : <Archive size={12} />}
                        </button>
                        {confirmDeleteResId === r.id ? (
                          <button type="button" className="button button-danger button-small" onClick={() => void removeResource(r.id)}>Delete?</button>
                        ) : (
                          <button type="button" className="button button-outline button-small" onClick={() => setConfirmDeleteResId(r.id)}>
                            <Trash2 size={12} />
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="pj-cards-list pj-mobile-only">
            {filteredResources.map((r) => (
              <div key={r.id} className="pj-trade-card">
                <div className="pj-card-top">
                  <strong>{r.file_name}</strong>
                  <span className={`pj-prio-badge prio-${r.priority.toLowerCase()}`}>{r.priority}</span>
                </div>
                <div className="pj-muted-xs">{r.topic} · {formatJournalDate(r.last_read)}</div>
                {r.key_point && <div>{r.key_point}</div>}
                <div className="pj-row-actions">
                  {r.file_link && (
                    <a href={r.file_link} target="_blank" rel="noopener noreferrer" className="button button-outline button-small">
                      Open <ExternalLink size={12} />
                    </a>
                  )}
                  <button type="button" className="button button-outline button-small" onClick={() => openEditResource(r)}>Edit</button>
                  <button type="button" className="button button-outline button-small" onClick={() => void toggleArchive(r)}>
                    {r.is_archived ? "Restore" : "Archive"}
                  </button>
                  <button type="button" className="button button-outline button-small" onClick={() => void removeResource(r.id)}>Delete</button>
                </div>
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  );
}
