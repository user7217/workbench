/**
 * Bin: deleted projects and learning paths, newest first, with Restore and "Delete now". Entries
 * are deleted permanently once their purge date passes (the server does that on its own).
 */
import { useState } from "react";
import {
  binDaysLeft,
  binKindLabel,
  pendingKeys,
  useWorkbench,
  useWorkbenchStore,
  type BinEntry,
} from "@workbench-core";
import { BinIcon, formatBinDate } from "../components/BinControls";
import { Dialog } from "../components/Editing";
import { KindBadge } from "../components/status";
import { useLook } from "../lookState";

const matches = (e: BinEntry, query: string) =>
  !query || e.name.toLowerCase().includes(query) || e.id.toLowerCase().includes(query);

export function BinPage() {
  const { bin, query, binRetentionDays } = useWorkbench();
  const shown = bin.filter((e) => matches(e, query));

  return (
    <div className="bin-page" data-testid="bin-page">
      <div className="domain-header-bar">
        <div className="domain-header-left">
          <span className="domain-header-icon bin-header-icon">
            <BinIcon size={14} />
          </span>
          <h2 className="domain-title">Bin</h2>
        </div>
      </div>
      <p className="bin-intro">
        Deleted projects and learning paths wait here for {binRetentionDays}{" "}
        {binRetentionDays === 1 ? "day" : "days"}, then they are deleted permanently. Restoring
        brings back every file, but not detached sub-projects, Today's Work entries or related
        links.
      </p>

      {bin.length === 0 ? (
        <div className="bin-empty" data-testid="bin-empty">
          <h3>The bin is empty</h3>
          <p>Use “Move to bin…” on a project or learning path page to delete it.</p>
        </div>
      ) : shown.length === 0 ? (
        <div className="bin-empty" data-testid="bin-no-match">
          <p>Nothing in the bin matches the search.</p>
        </div>
      ) : (
        <ul className="bin-list" data-testid="bin-list">
          {shown.map((e) => (
            <BinRow key={`${e.kind}/${e.entry}`} entry={e} />
          ))}
        </ul>
      )}
    </div>
  );
}

function BinRow({ entry: e }: { entry: BinEntry }) {
  const wb = useWorkbench();
  const store = useWorkbenchStore();
  const { showNotice } = useLook();
  const [error, setError] = useState<{ title: string; detail?: string } | null>(null);
  const [confirming, setConfirming] = useState(false);
  const busy = wb.isPending(pendingKeys.binEntry(e.kind, e.entry));
  const daysLeft = binDaysLeft(e);
  const kindWord = e.kind === "project" ? "project" : "learning path";

  /** Take the store's error into the row (instead of the toast) and clear it. */
  const takeError = (fallback: string) => {
    const err = store.getState().lastError;
    wb.dismissError();
    if (err?.status === 409) {
      setError({
        title: `Can't restore: an active ${kindWord} with the id “${e.id}” already exists. Move that one to the bin first, then restore this one.`,
        detail: err.detail,
      });
    } else if (err?.status === 404) {
      setError({ title: "This entry is no longer in the bin.", detail: err.detail });
      void wb.refresh();
    } else {
      setError({ title: err?.detail ?? err?.message ?? fallback });
    }
  };

  const restore = async () => {
    setError(null);
    const back = await wb.restoreFromBin(e.kind, e.entry);
    if (!back) return takeError("The server refused the restore.");
    showNotice({
      message: `Restored “${e.name}”.`,
      action: {
        label: "Open",
        run: () =>
          back.kind === "project" ? wb.selectProject(back.id) : wb.selectLearningPath(back.id),
      },
    });
  };

  const purge = async () => {
    setError(null);
    if (await wb.purgeFromBin(e.kind, e.entry)) {
      setConfirming(false);
      showNotice({ message: `Deleted “${e.name}” permanently.` });
      return;
    }
    setConfirming(false);
    takeError("The server refused the delete.");
  };

  return (
    <li className="bin-row" data-testid={`bin-row-${e.kind}-${e.id}`}>
      <div className="bin-row-main">
        <KindBadge status="archived" isLearning={e.kind === "learning"} size={28} />
        <div className="bin-row-text">
          <div className="bin-row-name">{e.name}</div>
          <div className="bin-row-meta">
            <span>{binKindLabel(e.kind)}</span>
            <span className="bin-id">{e.id}</span>
            <span title={e.deleted_at}>deleted {formatBinDate(e.deleted_at)}</span>
          </div>
          {e.detached && e.detached.length > 0 && (
            <div className="bin-row-meta muted">Detached: {e.detached.join(", ")}</div>
          )}
        </div>
      </div>
      <div className="bin-row-side">
        <span
          className={daysLeft <= 3 ? "bin-days soon" : "bin-days"}
          title={`Deleted permanently after ${formatBinDate(e.purge_at)}`}
          data-testid="bin-days-left"
        >
          {daysLeft === 0
            ? "Deleted at next cleanup"
            : `${daysLeft} ${daysLeft === 1 ? "day" : "days"} left`}
        </span>
        <div className="bin-row-actions">
          <button
            type="button"
            className="edit-btn primary"
            data-testid={`bin-restore-${e.id}`}
            disabled={busy}
            onClick={() => void restore()}
          >
            {busy && !confirming ? "Working…" : "Restore"}
          </button>
          <button
            type="button"
            className="edit-btn danger"
            data-testid={`bin-purge-${e.id}`}
            disabled={busy}
            onClick={() => setConfirming(true)}
          >
            Delete now…
          </button>
        </div>
      </div>
      {error && (
        <div className="dialog-error bin-row-error" role="alert" data-testid="bin-row-error">
          {error.title}
          {error.detail && error.detail !== error.title && (
            <div className="bin-row-error-detail">{error.detail}</div>
          )}
        </div>
      )}
      {confirming && (
        <Dialog
          title={`Delete “${e.name}” now?`}
          testId="bin-purge-dialog"
          onClose={() => setConfirming(false)}
          footer={
            <>
              <button
                type="button"
                className="edit-btn"
                data-testid="cancel-bin-purge"
                onClick={() => setConfirming(false)}
              >
                Cancel
              </button>
              <button
                type="button"
                className="edit-btn danger"
                data-testid="confirm-bin-purge"
                disabled={busy}
                onClick={() => void purge()}
              >
                {busy ? "Deleting…" : "Delete permanently"}
              </button>
            </>
          }
        >
          <p className="dialog-text">
            The {kindWord} <strong>{e.name}</strong> <span className="bin-id">({e.id})</span> is
            removed from the bin for good. It stays in the data repo's git history, but the
            dashboard can no longer restore it.
          </p>
        </Dialog>
      )}
    </li>
  );
}
