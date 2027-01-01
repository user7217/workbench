/**
 * Edits made here and somewhere else that could not both be kept. The version here is in the card
 * already; the owner keeps it or picks the other one.
 */
import { useState } from "react";
import { useWorkbench, type Clash } from "@workbench-core";

const LABELS: Record<string, string> = {
  place: "where it belongs",
  parent: "its parent project",
  file: "the whole card",
  depends_on: "what it needs",
  links: "a link",
  references: "a reference",
  repos: "a repository",
};

const TEXT_LIMIT = 160;

/** A value as text the owner can compare, or null when showing it would not help. */
function asText(value: unknown): string | null {
  if (value === null || value === undefined || value === "") return "empty";
  if (typeof value === "object") return null;
  const text = String(value).replace(/_/g, " ");
  return text.length > TEXT_LIMIT ? `${text.slice(0, TEXT_LIMIT)}…` : text;
}

/** Two versions of one entry of a list, such as a link: only the fields that differ. */
function asTexts(here: unknown, there: unknown): [string | null, string | null] {
  const isEntry = (v: unknown): v is Record<string, unknown> =>
    typeof v === "object" && v !== null && !Array.isArray(v);
  if (!isEntry(here) || !isEntry(there) || "parent" in here || "parent" in there) {
    return [asText(here), asText(there)];
  }
  const names = [...new Set([...Object.keys(here), ...Object.keys(there)])];
  const differ = names.filter((n) => JSON.stringify(here[n]) !== JSON.stringify(there[n]));
  const text = (entry: Record<string, unknown>) =>
    differ.map((n) => asText(entry[n]) ?? "…").join(", ");
  return [text(here), text(there)];
}

function describe(clash: Clash): string {
  const where = clash.item_name ? `${clash.item_name} (${clash.card_name})` : clash.card_name;
  if (clash.kind === "value") {
    return `${where}: ${LABELS[clash.field] ?? clash.field} was changed in two places`;
  }
  if (clash.field === "parent") {
    return `${where} is a project of its own again: the item it was in was deleted`;
  }
  if (clash.path.startsWith("bin/")) {
    return `${where} was deleted in one place and changed in another. The changes went with it into the bin`;
  }
  return `${where} was deleted in one place and changed in another, so it was kept`;
}

function ClashRow({ clash }: { clash: Clash }) {
  const wb = useWorkbench();
  const busy = Boolean(wb.pending[`clash:${clash.id}`]);
  const [here, there] = asTexts(clash.here, clash.there);
  const showValues =
    clash.kind === "value" && clash.field !== "file" && here !== null && there !== null;
  const settle = (use: "here" | "there") => void wb.settleClash(clash.id, use);

  return (
    <li className="clash-row" data-testid={`clash-${clash.id}`}>
      <span>{describe(clash)}</span>
      {showValues && (
        <dl className="clash-values">
          <dt>Now</dt>
          <dd>{here}</dd>
          <dt>Other</dt>
          <dd>{there}</dd>
        </dl>
      )}
      <span className="clash-actions">
        <button type="button" disabled={busy} onClick={() => settle("here")}>
          {clash.kind === "value" ? "Keep this" : "OK"}
        </button>
        {clash.kind === "value" && (
          <button type="button" disabled={busy} onClick={() => settle("there")}>
            Use the other
          </button>
        )}
      </span>
    </li>
  );
}

export function Clashes() {
  const { syncStatus } = useWorkbench();
  const [open, setOpen] = useState(false);
  const clashes = syncStatus.clashes ?? [];
  if (clashes.length === 0) return null;

  return (
    <div className="footer-amber-banner" data-testid="clashes-banner">
      <div>
        <span>
          {clashes.length === 1 ? "1 change needs a look" : `${clashes.length} changes need a look`}
        </span>
        <button
          type="button"
          className="footer-banner-button"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
        >
          {open ? "Hide" : "Show"}
        </button>
      </div>
      {open && (
        <ul className="clash-list">
          {clashes.map((clash) => (
            <ClashRow key={clash.id} clash={clash} />
          ))}
        </ul>
      )}
    </div>
  );
}
