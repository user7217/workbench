/**
 * Every HTTP call the dashboard makes. Nothing else in the app calls fetch().
 *
 * Writes are POSTs with `X-Workbench: 1` + JSON body; the server answers `{ok, snapshot, status}`
 * on success and `{detail}` on failure.
 */
import type { Project } from "../types/project";
import type { LearningPath } from "../types/learning";
import type { TodayData, TodayEntry } from "./today";

export interface SnapshotData {
  projects: Project[];
  learning: LearningPath[];
  /** Markdown notes keyed by `${pathId}/${topicOrSubtopicId}`. */
  topic_markdowns: Record<string, string>;
  /** When each project / learning path last changed in git (ISO 8601), keyed by id. Older servers omit it. */
  updated_at?: { projects?: Record<string, string>; learning?: Record<string, string> };
  /**
   * Today's Work: the on/off switch, the chosen roots and the day they were confirmed for.
   * Older servers omit it.
   */
  today?: TodayData;
  /**
   * Deleted projects and learning paths waiting in the bin, newest first. Older servers omit it
   * (read it through `binOf`).
   */
  bin?: BinEntry[];
  /** The build so far of each project, keyed by id. Older servers omit it. */
  progress?: Record<string, BuildProgress>;
  commit: string | null;
  synced_at: string | null;
}

/** An item named in a project's build summary. */
export interface ProgressItem {
  id: string;
  name: string;
  status: string;
}

/** The build so far of a project, worked out by the server; lists are cut to a few entries. */
export interface BuildProgress {
  /** How many of the smallest items (the ones without parts) have each status. */
  counts: { done: number; in_progress: number; not_started: number; parked: number };
  total: number;
  working_on: ProgressItem[];
  blocked: (ProgressItem & { waits_for: ProgressItem[] })[];
  ready: ProgressItem[];
  /** Newest first; `at` is ISO 8601. */
  recent: { at: string; text: string }[];
}

/** What can be moved to the bin: a project or a learning path. */
export type BinKind = "project" | "learning";

/** One deleted project or learning path in the bin (`bin/<kind>/<entry>/deleted.yaml`). */
export interface BinEntry {
  kind: BinKind;
  /** Folder name in the bin, `<id>--<UTC stamp>`; the key for restore and purge. */
  entry: string;
  id: string;
  /** Display name at delete time. */
  name: string;
  /** ISO 8601 (UTC). */
  deleted_at: string;
  /** When it is deleted permanently, ISO 8601 (UTC). */
  purge_at: string;
  /** Whole days left before purge, as of the snapshot. */
  days_left: number;
  /** Child projects that were detached by the delete (informational). */
  detached?: string[];
}

export interface SyncStatus {
  last_good_commit: string | null;
  last_checked_at: string | null;
  last_error: {
    commit: string;
    file: string;
    message: string;
  } | null;
  /** Background updates on this machine are failing; null or missing when they work. */
  updater_error?: {
    failures: number;
    since: string;
    message: string;
  } | null;
  /**
   * How far GitHub is behind the server, when the server saves to its own copy first. Null when
   * every save is pushed before it counts; older servers omit it.
   */
  backup?: {
    /** Saves GitHub does not have yet. */
    pending: number;
    /** When the oldest of them was made (ISO 8601). */
    since: string | null;
    /** Why the last exchange with GitHub failed. */
    error: string | null;
  } | null;
  /** Edits made in two places that could not both be kept, oldest first. Older servers omit it. */
  clashes?: Clash[];
}

/** Two edits of the same thing. The version `here` is in the data; `there` can still be picked. */
export interface Clash {
  id: string;
  /** "value": both set the same field. "kept": one side deleted what the other changed. */
  kind: "value" | "kept";
  /** The file in the data repo. */
  path: string;
  /** The item in the card, or null for the card itself. */
  item: string | null;
  /** A field name, or "place", "parent", "file" (the whole file, values left out) or "". */
  field: string;
  here: unknown;
  there: unknown;
  card_name: string;
  item_name: string;
  /** ISO 8601. */
  at: string;
}

/** Server answer to a successful write. Either part may be missing. */
export interface WriteResult {
  ok?: boolean;
  snapshot?: SnapshotData;
  status?: SyncStatus;
  /**
   * Id of the item created by an add (POST /api/projects/{id}/items or /api/learning/{id}/items)
   * or a suggestion keep.
   */
  item_id?: string;
  /** Bin entry created by a project / learning path delete. */
  entry?: string;
  /** When that bin entry is deleted permanently (ISO 8601). */
  purge_at?: string;
  /** Child projects detached by a project delete. */
  detached?: string[];
  /** Kind and id of what a bin restore brought back. */
  kind?: BinKind;
  id?: string;
}

/** A failed write: the server's `detail` as the message, plus the HTTP status (0 = no response). */
export class ApiError extends Error {
  readonly status: number;
  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

export const EMPTY_SNAPSHOT: SnapshotData = {
  projects: [],
  learning: [],
  topic_markdowns: {},
  commit: null,
  synced_at: null,
};

export const EMPTY_SYNC_STATUS: SyncStatus = {
  last_good_commit: null,
  last_checked_at: null,
  last_error: null,
};

const WRITE_HEADERS = { "X-Workbench": "1", "Content-Type": "application/json" };

const enc = encodeURIComponent;

/** POST JSON to a write endpoint; resolves with the server's result, rejects with its `detail`. */
export async function postJson(url: string, body: unknown): Promise<WriteResult> {
  const resp = await fetch(url, {
    method: "POST",
    headers: WRITE_HEADERS,
    body: JSON.stringify(body),
  });
  let data: (WriteResult & { detail?: unknown }) | null = null;
  try {
    data = await resp.json();
  } catch {
    // Non-JSON body (e.g. proxy error page)
  }
  if (!resp.ok) {
    throw new ApiError(
      typeof data?.detail === "string" ? data.detail : `Server responded ${resp.status}`,
      resp.status,
    );
  }
  return data ?? {};
}

/** Snapshot and sync status, fetched together. A part that fails to load is returned as null. */
export async function fetchAll(): Promise<{
  snapshot: SnapshotData | null;
  status: SyncStatus | null;
}> {
  try {
    const [snapRes, statRes] = await Promise.all([fetch("/api/snapshot"), fetch("/api/status")]);
    return {
      snapshot: snapRes.ok ? await snapRes.json() : null,
      status: statRes.ok ? await statRes.json() : null,
    };
  } catch {
    // Offline or transient network error
    return { snapshot: null, status: null };
  }
}

/** Only the sync status, which is small enough to ask for every few seconds; null if it fails. */
export async function fetchStatus(): Promise<SyncStatus | null> {
  try {
    const res = await fetch("/api/status");
    return res.ok ? await res.json() : null;
  } catch {
    return null;
  }
}

/** Ask the server to pull the data repo now. Resolves true when the server accepted it. */
export async function triggerSync(): Promise<boolean> {
  try {
    const res = await fetch("/api/sync", {
      method: "POST",
      headers: WRITE_HEADERS,
      body: JSON.stringify({}),
    });
    return res.ok;
  } catch {
    return false;
  }
}

/** Status write endpoints, one per level. */
export const statusUrls = {
  project: (projectId: string) => `/api/projects/${enc(projectId)}/status`,
  projectItem: (projectId: string, itemId: string) =>
    `/api/projects/${enc(projectId)}/items/${enc(itemId)}/status`,
  learning: (pathId: string) => `/api/learning/${enc(pathId)}/status`,
  learningItem: (pathId: string, itemId: string) =>
    `/api/learning/${enc(pathId)}/items/${enc(itemId)}/status`,
};

/** Text-field write endpoints (same levels as statusUrls). */
export const fieldUrls = {
  project: (projectId: string) => `/api/projects/${enc(projectId)}/fields`,
  projectItem: (projectId: string, itemId: string) =>
    `/api/projects/${enc(projectId)}/items/${enc(itemId)}/fields`,
  learning: (pathId: string) => `/api/learning/${enc(pathId)}/fields`,
  learningItem: (pathId: string, itemId: string) =>
    `/api/learning/${enc(pathId)}/items/${enc(itemId)}/fields`,
};

/** Project structure endpoints (add / move / delete items, parent link). Projects only. */
export const structureUrls = {
  add: (projectId: string) => `/api/projects/${enc(projectId)}/items`,
  move: (projectId: string, itemId: string) =>
    `/api/projects/${enc(projectId)}/items/${enc(itemId)}/move`,
  remove: (projectId: string, itemId: string) =>
    `/api/projects/${enc(projectId)}/items/${enc(itemId)}/delete`,
  parent: (projectId: string) => `/api/projects/${enc(projectId)}/parent`,
};

/**
 * Learning path structure: add a topic or subtopic (same body as the project add:
 * `{parent_id, name, id?, status?, summary?, position?}`, parent_id null = a new topic), and
 * reorder a topic (the study order) or a subtopic within its parent.
 */
export const learningStructureUrls = {
  add: (pathId: string) => `/api/learning/${enc(pathId)}/items`,
  move: (pathId: string, itemId: string) =>
    `/api/learning/${enc(pathId)}/items/${enc(itemId)}/move`,
};

/** Suggestions inbox endpoints (keep adds the suggestion to the tree; dismiss drops it). Projects only. */
export const suggestionUrls = {
  keep: (projectId: string, suggestionId: string) =>
    `/api/projects/${enc(projectId)}/suggestions/${enc(suggestionId)}/keep`,
  dismiss: (projectId: string, suggestionId: string) =>
    `/api/projects/${enc(projectId)}/suggestions/${enc(suggestionId)}/dismiss`,
};

/**
 * Bin endpoints. Deletes move a whole project / learning path into the bin (body `{confirm: true}`);
 * restore (body `{}`) moves an entry back and is refused with 409 while an active one has the id;
 * purge (body `{confirm: true}`) deletes an entry permanently now.
 */
export const binUrls = {
  deleteProject: (projectId: string) => `/api/projects/${enc(projectId)}/delete`,
  deleteLearning: (pathId: string) => `/api/learning/${enc(pathId)}/delete`,
  restore: (kind: BinKind, entry: string) => `/api/bin/${enc(kind)}/${enc(entry)}/restore`,
  purge: (kind: BinKind, entry: string) => `/api/bin/${enc(kind)}/${enc(entry)}/purge`,
};

/** Settle a clash; body `{use: "here" | "there"}`. */
export const clashUrl = (clashId: string) => `/api/clashes/${enc(clashId)}`;

/** Today's Work: one endpoint that replaces the stored list (refused with 403 while turned off). */
export const todayUrl = "/api/today";

/** Today's Work on/off switch (`enabled` in today.yaml); body `{enabled: boolean}`. */
export const todayEnabledUrl = "/api/today/enabled";

/** Body of POST /api/today: the day the list is for and the roots, in order. */
export function todayBody(day: string, entries: TodayEntry[]) {
  return {
    day,
    entries: entries.map((e) =>
      e.item ? { kind: e.kind, id: e.id, item: e.item } : { kind: e.kind, id: e.id },
    ),
  };
}

/** The API surface the store uses; tests and alternative backends can pass their own. */
export interface WorkbenchApi {
  fetchAll: typeof fetchAll;
  /** Without it, an open page only loads new data on `sync()`. */
  fetchStatus?: typeof fetchStatus;
  triggerSync: typeof triggerSync;
  postJson: typeof postJson;
}

export const defaultApi: Required<WorkbenchApi> = { fetchAll, fetchStatus, triggerSync, postJson };
