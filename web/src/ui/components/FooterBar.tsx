/**
 * The footer: the failed-sync, failed-update and backup banners, clashes, the synced commit and the
 * "Check for updates" link.
 */
import { useState } from "react";
import { useWorkbench } from "@workbench-core";
import { Clashes } from "./Clashes";

export function FooterBar() {
  const wb = useWorkbench();
  const { snapshot, syncStatus } = wb;
  const [errorExpanded, setErrorExpanded] = useState(false);
  const { backup } = syncStatus;
  const unsent = backup?.pending ?? 0;

  return (
    <footer className="footer-bar" data-testid="footer-bar">
      {syncStatus.last_error && (
        <div className="footer-amber-banner" data-testid="failed-sync-banner">
          <div>
            <span>Latest update failed validation — showing previous version</span>
            <button
              type="button"
              onClick={() => setErrorExpanded(!errorExpanded)}
              style={{ marginLeft: 8, padding: "2px 6px", fontSize: 11 }}
              data-testid="toggle-error-details"
            >
              {errorExpanded ? "Hide" : "Details"}
            </button>
          </div>
          {errorExpanded && (
            <div style={{ fontSize: 11, color: "var(--danger)" }} data-testid="error-details-box">
              Commit {syncStatus.last_error.commit.slice(0, 7)} ({syncStatus.last_error.file}):{" "}
              {syncStatus.last_error.message}
            </div>
          )}
        </div>
      )}

      {syncStatus.updater_error && (
        <div className="footer-amber-banner" data-testid="failed-updater-banner">
          <span>
            Automatic updates have been failing since {syncStatus.updater_error.since.slice(0, 10)}:{" "}
            {syncStatus.updater_error.message}
          </span>
        </div>
      )}

      {backup?.error && unsent > 0 && (
        <div className="footer-amber-banner" data-testid="backup-banner" title={backup.error}>
          <span>
            {unsent === 1 ? "1 change is" : `${unsent} changes are`} saved here but not backed up to
            GitHub yet. Trying again by itself.
          </span>
        </div>
      )}

      <Clashes />

      <div className="footer-main-row">
        <span data-testid="sync-line">
          {snapshot.commit ? (
            <>
              {unsent > 0 ? "Saved, sending to GitHub" : "Synced"} · commit{" "}
              <code>{snapshot.commit.slice(0, 7)}</code>
            </>
          ) : (
            "Waiting for initial sync..."
          )}
        </span>
        <a
          href="#sync"
          onClick={(e) => {
            e.preventDefault();
            void wb.sync();
          }}
          data-testid="check-updates-button"
        >
          Check for updates
        </a>
      </div>
    </footer>
  );
}
