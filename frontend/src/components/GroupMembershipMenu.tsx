import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { FolderPlus, Plus, X } from "lucide-react";
import type { WatchlistGroup } from "../types";

interface GroupMembershipMenuProps {
  symbol: string;
  groups: WatchlistGroup[];
  activeGroup?: WatchlistGroup | null;
  onToggleGroupStock: (group: WatchlistGroup, symbol: string) => void | Promise<void>;
  onCreateGroupWithStock?: (name: string, symbol: string) => void | Promise<void>;
  compact?: boolean;
}

export function GroupMembershipMenu({
  symbol,
  groups,
  activeGroup = null,
  onToggleGroupStock,
  onCreateGroupWithStock,
  compact = false,
}: GroupMembershipMenuProps) {
  const [open, setOpen] = useState(false);
  const [newName, setNewName] = useState("");
  const [busyGroupId, setBusyGroupId] = useState<number | null>(null);
  const [creating, setCreating] = useState(false);
  const [popoverStyle, setPopoverStyle] = useState<{ top: number; left: number }>({
    top: 8,
    left: 8,
  });
  const rootRef = useRef<HTMLDivElement | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const upperSymbol = symbol.trim().toUpperCase();

  useLayoutEffect(() => {
    if (!open || !triggerRef.current) return;
    const POPOVER_W = Math.min(220, Math.max(180, window.innerWidth - 16));
    const POPOVER_H = 230;
    const updatePosition = () => {
      if (!triggerRef.current) return;
      const rect = triggerRef.current.getBoundingClientRect();
      const left = Math.max(8, Math.min(rect.right - POPOVER_W, window.innerWidth - POPOVER_W - 8));
      const openUpward = rect.bottom + POPOVER_H > window.innerHeight - 8 && rect.top > POPOVER_H;
      const rawTop = openUpward ? rect.top - POPOVER_H - 4 : rect.bottom + 4;
      const top = Math.max(8, Math.min(rawTop, window.innerHeight - POPOVER_H - 8));
      setPopoverStyle({ top: Math.round(top), left: Math.round(left) });
    };
    updatePosition();
    window.addEventListener("resize", updatePosition);
    window.addEventListener("scroll", updatePosition, true);
    return () => {
      window.removeEventListener("resize", updatePosition);
      window.removeEventListener("scroll", updatePosition, true);
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onMouseDown = (event: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", onMouseDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onMouseDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  const handleToggle = async (group: WatchlistGroup) => {
    setBusyGroupId(group.id);
    try {
      await onToggleGroupStock(group, upperSymbol);
    } finally {
      setBusyGroupId(null);
    }
  };

  const handleCreate = async () => {
    const clean = newName.trim();
    if (!clean || !onCreateGroupWithStock) return;
    setCreating(true);
    try {
      await onCreateGroupWithStock(clean, upperSymbol);
      setNewName("");
    } finally {
      setCreating(false);
    }
  };

  const memberCount = groups.filter((g) =>
    g.symbols.some((s) => s.toUpperCase() === upperSymbol),
  ).length;

  return (
    <div
      className={`grp-menu-wrap ${compact ? "is-compact" : ""}`}
      ref={rootRef}
      onClick={(e) => e.stopPropagation()}
      onKeyDown={(e) => e.stopPropagation()}
    >
      <button
        ref={triggerRef}
        type="button"
        className={`grp-menu-trigger ${memberCount > 0 ? "has-groups" : ""}`}
        aria-label={`Add ${upperSymbol} to group`}
        aria-haspopup="menu"
        aria-expanded={open}
        title="Add to group..."
        onClick={(e) => {
          e.stopPropagation();
          triggerRef.current?.scrollIntoView({ block: "nearest", inline: "nearest" });
          setOpen((prev) => !prev);
        }}
      >
        <FolderPlus size={compact ? 11 : 14} />
        {!compact && <span>Add to group{memberCount > 0 ? ` (${memberCount})` : ""}</span>}
      </button>

      {open && (
        <div
          className="grp-menu-popover"
          role="menu"
          aria-label={`Add ${upperSymbol} to group`}
          style={{ position: "fixed", ...popoverStyle }}
          onClick={(e) => e.stopPropagation()}
        >
          <div className="grp-menu-head">
            <span>Add {upperSymbol} to group...</span>
            <button
              type="button"
              className="grp-menu-close"
              aria-label="Close group menu"
              onClick={() => setOpen(false)}
            >
              <X size={12} />
            </button>
          </div>

          {groups.length === 0 ? (
            <div className="grp-menu-empty">No groups yet. Create one below.</div>
          ) : (
            <div className="grp-menu-list">
              {groups.map((grp) => {
                const checked = grp.symbols.some((s) => s.toUpperCase() === upperSymbol);
                return (
                  <label key={grp.id} className="grp-menu-item">
                    <input
                      type="checkbox"
                      checked={checked}
                      disabled={busyGroupId === grp.id}
                      onChange={() => void handleToggle(grp)}
                    />
                    <span className="grp-menu-item-name">{grp.name}</span>
                    <span className="grp-menu-item-count">({grp.symbols.length})</span>
                  </label>
                );
              })}
            </div>
          )}

          {activeGroup && activeGroup.symbols.some((s) => s.toUpperCase() === upperSymbol) && (
            <button
              type="button"
              className="grp-menu-remove-current"
              onClick={() => {
                void handleToggle(activeGroup).then(() => setOpen(false));
              }}
            >
              Remove from "{activeGroup.name}"
            </button>
          )}

          {onCreateGroupWithStock && (
            <div className="grp-menu-create">
              <input
                type="text"
                placeholder="New group name..."
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    void handleCreate();
                  }
                }}
              />
              <button
                type="button"
                disabled={!newName.trim() || creating}
                aria-label="Create group and add stock"
                onClick={() => void handleCreate()}
              >
                <Plus size={12} />
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
