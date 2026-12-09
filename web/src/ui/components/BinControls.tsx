/**
 * "Move to bin…" for a project or learning path page, with its confirmation. The move is
 * server-authoritative (pendingKeys.binDelete); the page then goes Home and a notice offers Undo.
 */
import { useState } from "react";
import {
  binImpact,
  pendingKeys,
  useWorkbench,
  useWorkbenchStore,
  type BinKind,
  type BinMove,
} from "@workbench-core";
import { useLook, type LookNotice } from "../lookState";
import { Dialog } from "./Editing";

export function BinIcon({ size = 14 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <polyline points="3 6 5 6 21 6" />
      <path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6" />
      <path d="M10 11v6M14 11v6" />
      <path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2" />
    </svg>
  );
}

/** "9 Dec 2026" from an ISO timestamp (the input itself when it can't be read). */
export function formatBinDate(iso: string | null | undefined): string {
  if (!iso) return "";
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return iso;
  return new Date(t).toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
}

const kindWord = (kind: BinKind) => (kind === "project" ? "project" : "learning path");

const nameList = (names: string[]) =>
  names.length <= 3
    ? names.join(", ")
    : `${names.slice(0, 3).join(", ")} and ${names.length - 3} more`;

interface MoveToBinButtonProps {
  kind: BinKind;
  id: string;
  name: string;
}

/** The header button; opens the confirmation. */
export function MoveToBinButton({ kind, id, name }: MoveToBinButtonProps) {
  const wb = useWorkbench();
  const [open, setOpen] = useState(false);
  const busy = wb.isPending(pendingKeys.binDelete(kind, id));
  return (
    <>
      <button
        type="button"
        className="item-action-btn text danger"
        data-testid={`move-to-bin-${kind}`}
        disabled={busy}
        title={`Move this ${kindWord(kind)} to the bin`}
        onClick={() => setOpen(true)}
      >
        {busy ? "Moving to bin…" : "Move to bin…"}
      </button>
      {open && <MoveToBinDialog kind={kind} id={id} name={name} onClose={() => setOpen(false)} />}
    </>
  );
}

function MoveToBinDialog({
  kind,
  id,
  name,
  onClose,
}: MoveToBinButtonProps & { onClose: () => void }) {
  const wb = useWorkbench();
  const store = useWorkbenchStore();
  const { showNotice } = useLook();
  const [refusal, setRefusal] = useState<string | null>(null);
  const busy = wb.isPending(pendingKeys.binDelete(kind, id));
  const impact = binImpact(wb.snapshot, kind, id);
  const days = wb.binRetentionDays;

  const confirm = async () => {
    setRefusal(null);
    const move = kind === "project" ? await wb.deleteProject(id) : await wb.deleteLearningPath(id);
    if (move) {
      onClose();
      showNotice(
        movedNotice(move, name, wb.restoreFromBin, wb.selectProject, wb.selectLearningPath),
      );
      return;
    }
    // Show the server's reason here instead of in the toast
    const err = store.getState().lastError;
    setRefusal(err?.detail ?? err?.message ?? "The server refused the delete.");
    wb.dismissError();
  };

  const effects: string[] = [];
  if (impact.todayEntries > 0) effects.push("taken off Today's Work");
  if (impact.relatedPaths.length > 0)
    effects.push(
      `removed from the related projects of ${nameList(impact.relatedPaths.map((l) => l.name))}`,
    );

  return (
    <Dialog
      title={`Move “${name}” to the bin?`}
      testId="move-to-bin-dialog"
      onClose={onClose}
      footer={
        <>
          <button
            type="button"
            className="edit-btn"
            data-testid="cancel-move-to-bin"
            onClick={onClose}
          >
            Cancel
          </button>
          <button
            type="button"
            className="edit-btn danger"
            data-testid="confirm-move-to-bin"
            disabled={busy}
            onClick={() => void confirm()}
          >
            {busy ? "Moving…" : "Move to bin"}
          </button>
        </>
      }
    >
      <p className="dialog-text">
        The {kindWord(kind)} <strong>{name}</strong> <span className="bin-id">({id})</span> and
        every file in it move to the bin. You can restore it from the Bin for {days}{" "}
        {days === 1 ? "day" : "days"}; after that it is deleted permanently.
      </p>
      {impact.children.length > 0 && (
        <p className="dialog-text" data-testid="move-to-bin-children">
          {impact.children.length === 1 ? "Its sub-project " : "Its sub-projects "}
          <strong>{nameList(impact.children.map((p) => p.name))}</strong>{" "}
          {impact.children.length === 1 ? "is" : "are"} detached and become top-level projects.
        </p>
      )}
      {effects.length > 0 && <p className="dialog-text">It is also {effects.join(" and ")}.</p>}
      {(impact.children.length > 0 || effects.length > 0) && (
        <p className="dialog-text muted">Restoring it later does not put these back.</p>
      )}
      {refusal && (
        <p className="dialog-error" data-testid="move-to-bin-error" role="alert">
          {refusal}
        </p>
      )}
    </Dialog>
  );
}

/** "Moved “Rover” to the bin …" with Undo (restore, then open it again). */
function movedNotice(
  move: BinMove,
  name: string,
  restore: (kind: BinKind, entry: string) => Promise<{ kind: BinKind; id: string } | null>,
  openProject: (id: string) => void,
  openPath: (id: string) => void,
): LookNotice {
  const until = move.purgeAt ? ` Deleted permanently after ${formatBinDate(move.purgeAt)}.` : "";
  const detached = move.detached.length > 0 ? ` Detached: ${nameList(move.detached)}.` : "";
  const entry = move.entry;
  return {
    message: `Moved “${name}” to the bin.${until}${detached}`,
    action: entry
      ? {
          label: "Undo",
          run: () =>
            void restore(move.kind, entry).then((back) => {
              if (!back) return;
              if (back.kind === "project") openProject(back.id);
              else openPath(back.id);
            }),
        }
      : undefined,
  };
}
