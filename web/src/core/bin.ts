/**
 * The bin: deleted projects and learning paths, kept for a while (30 days by default) before
 * they are deleted permanently. Pure helpers over the snapshot; the writes live in store.ts.
 */
import type { Project } from "../types/project";
import type { LearningPath } from "../types/learning";
import type { BinEntry, BinKind, SnapshotData } from "./api";

/** Retention when the bin gives no hint (the server's default `bin_retention_days`). */
export const DEFAULT_BIN_RETENTION_DAYS = 30;

const DAY_MS = 24 * 60 * 60 * 1000;

const time = (iso: string | undefined): number => {
  const t = iso ? Date.parse(iso) : Number.NaN;
  return Number.isNaN(t) ? Number.NEGATIVE_INFINITY : t;
};

/** The bin of a snapshot, newest deletion first ([] when an older server sends none). */
export function binOf(snapshot: Pick<SnapshotData, "bin">): BinEntry[] {
  const bin = snapshot.bin ?? [];
  return [...bin].sort((a, b) => time(b.deleted_at) - time(a.deleted_at));
}

/**
 * Whole days until an entry is deleted permanently, counted from `now` and rounded up, never
 * below 0. Computed from `purge_at` so a page left open keeps counting; falls back to the
 * server's `days_left` when `purge_at` cannot be read.
 */
export function binDaysLeft(entry: BinEntry, now: number = Date.now()): number {
  const purge = time(entry.purge_at);
  if (purge === Number.NEGATIVE_INFINITY) return Math.max(0, entry.days_left ?? 0);
  return Math.max(0, Math.ceil((purge - now) / DAY_MS));
}

/**
 * How long a new delete stays in the bin, as far as the dashboard can tell: the retention of the
 * newest entry (purge_at − deleted_at, in whole days), else the default. The server decides.
 */
export function binRetentionDays(bin: BinEntry[]): number {
  for (const e of binOf({ bin })) {
    const span = time(e.purge_at) - time(e.deleted_at);
    if (Number.isFinite(span) && span > 0) return Math.round(span / DAY_MS);
  }
  return DEFAULT_BIN_RETENTION_DAYS;
}

/** What else changes when a project or learning path is moved to the bin. */
export interface BinImpact {
  /** Child projects (parent = this project) that get detached and become top-level. */
  children: Project[];
  /** Learning paths whose related projects name this project; the reference is removed. */
  relatedPaths: LearningPath[];
  /** Today's Work roots that point at it or one of its items; they are removed. */
  todayEntries: number;
}

/** The side effects of deleting `id` (see the bin contract); none of them come back on restore. */
export function binImpact(
  snapshot: Pick<SnapshotData, "projects" | "learning" | "today">,
  kind: BinKind,
  id: string,
): BinImpact {
  const isProject = kind === "project";
  return {
    children: isProject ? snapshot.projects.filter((p) => p.id !== id && p.parent === id) : [],
    relatedPaths: isProject
      ? snapshot.learning.filter((l) => (l.related_projects ?? []).includes(id))
      : [],
    todayEntries: (snapshot.today?.entries ?? []).filter((e) => e.kind === kind && e.id === id)
      .length,
  };
}

/** "Project" / "Learning path". */
export function binKindLabel(kind: BinKind): string {
  return kind === "project" ? "Project" : "Learning path";
}
