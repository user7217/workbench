/**
 * The build so far of a project, under its description: a bar with the counts, which opens to what
 * is being worked on, blocked and ready, and to the latest changes. The server works it all out
 * (`workbench.progress`); clicking an item goes to it.
 */
import type React from "react";
import { useWorkbench, type BuildProgress, type Project } from "@workbench-core";
import { StatusNodeGlyph } from "./status";

const COUNTS = [
  ["in_progress", "in progress"],
  ["not_started", "to do"],
  ["parked", "parked"],
] as const;

type Item = BuildProgress["ready"][number];

function shortDate(iso: string): string {
  return new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

export function BuildSoFar({ project }: { project: Project }) {
  const wb = useWorkbench();
  const progress = wb.buildProgress(project.id);
  if (!progress || progress.total === 0) return null;
  const { counts, total } = progress;

  const itemRow = (item: Item, waitsFor: Item[] = []) => (
    <li key={item.id}>
      <button
        type="button"
        className="build-item"
        data-testid={`build-item-${item.id}`}
        onClick={() => wb.openProjectAt(project.id, item.id)}
      >
        <StatusNodeGlyph status={item.status} size={12} />
        <span>
          {item.name}
          {waitsFor.length > 0 && (
            <span className="build-waits"> waits for {waitsFor.map((w) => w.name).join(", ")}</span>
          )}
        </span>
      </button>
    </li>
  );
  const sections: [string, React.ReactNode[]][] = [
    ["Working on", progress.working_on.map((i) => itemRow(i))],
    ["Blocked", progress.blocked.map((i) => itemRow(i, i.waits_for))],
    ["Ready to start", progress.ready.map((i) => itemRow(i))],
    [
      "Recent changes",
      progress.recent.map((r) => (
        <li key={`${r.at}${r.text}`} className="build-recent">
          <time dateTime={r.at}>{shortDate(r.at)}</time>
          <span>{r.text}</span>
        </li>
      )),
    ],
  ];

  return (
    <details className="build-so-far" data-testid="build-so-far">
      <summary>
        <span className="related-refs-label">Build so far</span>
        <span className="build-bar" aria-hidden="true">
          <span className="done" style={{ flexGrow: counts.done }} />
          <span className="in-progress" style={{ flexGrow: counts.in_progress }} />
          <span style={{ flexGrow: counts.not_started + counts.parked }} />
        </span>
        <span className="build-counts" data-testid="build-counts">
          {[
            `${counts.done} of ${total} done`,
            ...COUNTS.filter(([key]) => counts[key] > 0).map(
              ([key, label]) => `${counts[key]} ${label}`,
            ),
          ].join(" · ")}
        </span>
      </summary>
      <div className="build-sections">
        {sections
          .filter(([, rows]) => rows.length > 0)
          .map(([title, rows]) => (
            <section key={title}>
              <h2>{title}</h2>
              <ul>{rows}</ul>
            </section>
          ))}
      </div>
    </details>
  );
}
