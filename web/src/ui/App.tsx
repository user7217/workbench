import { useEffect, useRef } from "react";
import { useWorkbench } from "@workbench-core";
import { FooterBar } from "./components/FooterBar";
import { SearchHeader } from "./components/SearchHeader";
import { Sidebar } from "./components/Sidebar";
import { LookProvider, useLookState } from "./lookState";
import { BinPage } from "./pages/BinPage";
import { HomePage } from "./pages/HomePage";
import { LearningPage } from "./pages/LearningPage";
import { ProjectPage } from "./pages/ProjectPage";
import { TodayPage } from "./pages/TodayPage";

/**
 * The current Workbench look. All data, selection and writes come from useWorkbench(); look-only
 * layout state comes from useLookState() and reaches the pages through <LookProvider>.
 */
export function App() {
  const { route, lastError, dismissError, clearComponentSelection, todayEnabled } = useWorkbench();
  const look = useLookState();

  const filterInputRef = useRef<HTMLInputElement | null>(null);

  // A failed write shows a toast for 4s (a new failure restarts the timer)
  const toastError = lastError?.message ?? null;
  useEffect(() => {
    if (!lastError) return;
    const timer = setTimeout(dismissError, 4000);
    return () => clearTimeout(timer);
  }, [lastError, dismissError]);

  // A confirmation notice stays long enough to reach its Undo (8s; a new notice restarts it)
  const { notice, dismissNotice } = look;
  useEffect(() => {
    if (!notice) return;
    const timer = setTimeout(dismissNotice, 8000);
    return () => clearTimeout(timer);
  }, [notice, dismissNotice]);

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") {
        clearComponentSelection();
        return;
      }
      if (
        e.key === "/" &&
        document.activeElement !== filterInputRef.current &&
        !(document.activeElement instanceof HTMLInputElement) &&
        !(document.activeElement instanceof HTMLTextAreaElement)
      ) {
        e.preventDefault();
        filterInputRef.current?.focus();
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [clearComponentSelection]);

  const isSplitWorkspace =
    route.page === "building" ||
    route.page === "project" ||
    route.page === "learning" ||
    route.page === "learning-path";

  return (
    <LookProvider value={look}>
      <div className="workbench-layout">
        <Sidebar />

        {/* Main Content Area */}
        <div className="main-column">
          <SearchHeader inputRef={filterInputRef} />

          <div className="content-and-inspector">
            <main className={isSplitWorkspace ? "main-scroll split-mode" : "main-scroll"}>
              {/* With Today's Work turned off, its route falls back to Home */}
              {(route.page === "home" || (route.page === "today" && !todayEnabled)) && <HomePage />}
              {route.page === "today" && todayEnabled && <TodayPage />}
              {route.page === "building" && <ProjectPage />}
              {route.page === "project" && <ProjectPage />}
              {route.page === "learning" && <LearningPage />}
              {route.page === "learning-path" && <LearningPage />}
              {route.page === "bin" && <BinPage />}
            </main>
          </div>

          <FooterBar />
        </div>

        {notice && (
          <div
            className={toastError ? "toast-notice above-error" : "toast-notice"}
            data-testid="toast-notice"
            role="status"
          >
            <span className="toast-notice-text">{notice.message}</span>
            {notice.action && (
              <button
                type="button"
                className="toast-notice-action"
                data-testid="toast-notice-action"
                onClick={() => {
                  const run = notice.action?.run;
                  dismissNotice();
                  run?.();
                }}
              >
                {notice.action.label}
              </button>
            )}
            <button
              type="button"
              className="toast-notice-close"
              aria-label="Dismiss"
              onClick={dismissNotice}
            >
              ×
            </button>
          </div>
        )}
        {toastError && (
          <div className="toast-error" data-testid="toast-error">
            {toastError}
          </div>
        )}
      </div>
    </LookProvider>
  );
}
