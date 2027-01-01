/**
 * Framework-agnostic dashboard store: the data, what is selected/expanded, pending writes, and the
 * actions that change them. Looks read it through `useWorkbench()` (core/react.ts); other frameworks
 * can use `createWorkbench()` + `subscribe` directly.
 *
 * Adding a write action: build it on `optimisticWrite()` — give it a pending key, the request, and
 * a pure `apply`/`revert` pair over the snapshot. It applies locally, POSTs, adopts the server's
 * snapshot/status, and on failure reverts only that change and sets `lastError`. Status and text
 * edits work this way. Structure edits (add/move/delete/parent) are NOT optimistic: they mark
 * `pendingKeys.structure(projectId)`, POST, and adopt the server's snapshot (ids, positions and
 * validation are the server's call); on failure nothing changed locally and `lastError` says why.
 * Suggestion keep/dismiss are optimistic only for the inbox (the row disappears at once); the new
 * tree item of a keep comes from the server's snapshot. Bin writes (move a project / learning path
 * to the bin, restore, delete now) are server-authoritative like structure edits; when a server
 * answers without a snapshot the store re-fetches it.
 */
import type { Project, Suggestion } from "../types/project";
import type { LearningPath, Topic, Subtopic } from "../types/learning";
import {
  ApiError,
  EMPTY_SNAPSHOT,
  EMPTY_SYNC_STATUS,
  binUrls,
  clashUrl,
  defaultApi,
  fieldUrls,
  statusUrls,
  structureUrls,
  learningStructureUrls,
  suggestionUrls,
  todayBody,
  todayEnabledUrl,
  todayUrl,
  type BinEntry,
  type BuildProgress,
  type BinKind,
  type SnapshotData,
  type SyncStatus,
  type WorkbenchApi,
  type WriteResult,
} from "./api";
import {
  applyTextFields,
  buildChildIndex,
  changedTextFields,
  buildParentIndex,
  childProjectsAt,
  filterByQuery,
  findItemStatus,
  findLearningItem,
  getComponentDetailItems,
  getRepoUrl,
  getDependencies,
  getDependents,
  getLearningDependencies,
  getLearningDependents,
  getLearningSubtopicItems,
  getProjectGroups,
  getRelatedLearning,
  getRelatedProjects,
  getTopicMarkdown,
  indexLearningSubtopics,
  indexProjectComponents,
  isListedProject,
  learningTree,
  locateProjectItem,
  mapLearningItem,
  mapProjectItem,
  normalizeQuery,
  projectTree,
  readTextFields,
  sortByRecent,
  withItemStatus,
  withLearningItemStatus,
  type ChildIndex,
  type ComponentEntry,
  type DetailItem,
  type LearningEntry,
  type ParentRef,
  type TextFieldPatch,
  type TreeGroup,
} from "./derive";
import { binOf, binRetentionDays } from "./bin";
import type { EntityStatus, ItemStatus, LearningItemStatus } from "./statuses";
import {
  buildTodayPlan,
  hasEntry,
  localDay,
  MAX_TODAY_ENTRIES,
  todayEnabled,
  todayOf,
  withEntry,
  withoutEntry,
  type TodayData,
  type TodayEntry,
  type TodayPlan,
} from "./today";
import type { Component, Phase } from "../types/project";

// ---------------------------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------------------------

export type Route =
  | { page: "home" }
  | { page: "today" }
  | { page: "building" }
  | { page: "learning" }
  | { page: "bin" }
  | { page: "project"; id: string }
  | { page: "learning-path"; id: string };

export interface Selection {
  /** Phase (or direct topic) selected in the active project. */
  phaseId: string | null;
  /** Component (any depth) selected in the active project. */
  componentId: string | null;
  /** Topic selected in the active learning path. */
  topicId: string | null;
  /** Subtopic (any depth) selected in the active learning path. */
  subtopicId: string | null;
}

/**
 * Expand/collapse sets that selection reveals or that are shared across panels. A missing id means
 * "use the look's default" (e.g. the selected project is open by default); see `isExpanded`.
 */
export type ExpandKind =
  | "projects"
  | "phases"
  | "nestedComponents"
  | "childProjects"
  | "learningPaths"
  | "topics"
  /** Learning subtopics with nested subtopics (like nestedComponents for projects). */
  | "nestedSubtopics";

export type ExpandState = Record<ExpandKind, Record<string, boolean>>;

export interface WorkbenchError {
  /** Full message for a toast: what failed plus the server's reason. */
  message: string;
  /** The server's reason alone (its `detail`), e.g. why a delete was refused. */
  detail?: string;
  /** HTTP status of the refusal when the server answered (e.g. 409 = conflict), else undefined. */
  status?: number;
  /** Increments on every new error, so a look can re-show the same message. */
  seq: number;
}

export interface WorkbenchState {
  snapshot: SnapshotData;
  syncStatus: SyncStatus;
  route: Route;
  selection: Selection;
  expanded: ExpandState;
  /** Raw text of the search box. */
  filterText: string;
  /** Whether archived projects are shown in project lists. */
  showArchived: boolean;
  /** Writes in flight, keyed by `pendingKeys.*`; their controls should be disabled. */
  pending: Record<string, true>;
  /** Last failed write (reverted), or null. */
  lastError: WorkbenchError | null;
}

export const pendingKeys = {
  project: (projectId: string) => `project:${projectId}`,
  projectItem: (projectId: string, itemId: string) => `item:${projectId}:${itemId}`,
  learning: (pathId: string) => `learning:${pathId}`,
  learningItem: (pathId: string, itemId: string) => `learning-item:${pathId}:${itemId}`,
  /** Text edit of a project's own fields. */
  projectFields: (projectId: string) => `project-fields:${projectId}`,
  /** Text edit of a phase/component. */
  itemFields: (projectId: string, itemId: string) => `item-fields:${projectId}:${itemId}`,
  learningFields: (pathId: string) => `learning-fields:${pathId}`,
  learningItemFields: (pathId: string, itemId: string) =>
    `learning-item-fields:${pathId}:${itemId}`,
  /** Any structure edit (add/move/delete/parent) of a project; one at a time per project. */
  structure: (projectId: string) => `structure:${projectId}`,
  /** An add or reorder of a learning path's topics or subtopics; one at a time per path. */
  learningStructure: (pathId: string) => `learning-structure:${pathId}`,
  /** Keep or dismiss of one inbox suggestion. */
  suggestion: (projectId: string, suggestionId: string) =>
    `suggestion:${projectId}:${suggestionId}`,
  /** A save of Today's Work is in flight. */
  today: "today",
  /** A save of the Today's Work on/off switch is in flight. */
  todayEnabled: "today-enabled",
  /** Moving an active project / learning path to the bin. */
  binDelete: (kind: BinKind, id: string) => `bin-delete:${kind}:${id}`,
  /** A restore or delete-now of one bin entry. */
  binEntry: (kind: BinKind, entry: string) => `bin-entry:${kind}:${entry}`,
};

/** What a move to the bin did, for a confirmation with Undo. */
export interface BinMove {
  kind: BinKind;
  id: string;
  /** The bin entry to restore (null when the server did not say and the snapshot lacks it). */
  entry: string | null;
  /** When it is deleted permanently (ISO 8601), if the server said. */
  purgeAt: string | null;
  /** Child projects that were detached. */
  detached: string[];
}

/** The project / learning path a restore brought back. */
export interface BinRestore {
  kind: BinKind;
  id: string;
}

/** The id part of a bin entry name (`<id>--<UTC stamp>`). */
export function binEntryId(entry: string): string {
  const cut = entry.lastIndexOf("--");
  return cut > 0 ? entry.slice(0, cut) : entry;
}

// Text-field shapes accepted by the fields endpoints. "" removes an optional field; name can't be "".
export interface ProjectFields {
  name?: string;
  description?: string;
}
export interface ProjectItemFields {
  name?: string;
  summary?: string;
  notes?: string;
  description?: string;
  /** Components only (not phases/topics). [] removes the list. */
  items?: string[];
}
export interface LearningFields {
  name?: string;
  description?: string;
}
export interface LearningItemFields {
  name?: string;
  summary?: string;
  notes?: string;
  description?: string;
}

/** A new phase/topic (parentId null) or component (parentId = a phase or component id). */
export interface AddItemInput {
  parentId: string | null;
  name: string;
  /** Explicit id (slug); default: derived from the name, made unique by the server. */
  id?: string;
  status?: ItemStatus;
  summary?: string;
  /** Index in the parent's list; default: append. */
  position?: number;
}

/** A new topic (parentId null) or subtopic (parentId = a topic or subtopic id) of a learning path. */
export interface AddLearningItemInput {
  parentId: string | null;
  name: string;
  /** Explicit id (slug); default: derived from the name, made unique by the server. */
  id?: string;
  status?: LearningItemStatus;
  summary?: string;
  /** Index in the parent's list; default: append. */
  position?: number;
}

/** Body of an add request; the project and learning endpoints take the same shape. */
function addItemBody(input: AddItemInput | AddLearningItemInput): Record<string, unknown> {
  const body: Record<string, unknown> = { parent_id: input.parentId, name: input.name };
  if (input.id !== undefined) body.id = input.id;
  if (input.status !== undefined) body.status = input.status;
  if (input.summary !== undefined) body.summary = input.summary;
  if (input.position !== undefined) body.position = input.position;
  return body;
}

/** Where to move an item: `position` in its list, or under `parentId` (components only). */
export interface MoveTarget {
  /** Omit to reorder in place. Phases/topics can only be reordered. */
  parentId?: string;
  position: number;
}

/** A child project's place in its parent: the parent project id and the phase/component it sits under. */
export interface ParentLink {
  parent: string;
  under: string;
}

export function initialState(): WorkbenchState {
  return {
    snapshot: EMPTY_SNAPSHOT,
    syncStatus: EMPTY_SYNC_STATUS,
    route: { page: "home" },
    selection: { phaseId: null, componentId: null, topicId: null, subtopicId: null },
    expanded: {
      projects: {},
      phases: {},
      nestedComponents: {},
      childProjects: {},
      learningPaths: {},
      topics: {},
      nestedSubtopics: {},
    },
    filterText: "",
    showArchived: false,
    pending: {},
    lastError: null,
  };
}

// ---------------------------------------------------------------------------------------------
// Snapshot indexes (memoised per projects array)
// ---------------------------------------------------------------------------------------------

export interface ProjectIndexes {
  projectsById: Map<string, Project>;
  parentOf: Map<string, ParentRef>;
  childIndex: ChildIndex;
}

const indexCache = new WeakMap<Project[], ProjectIndexes>();

export function indexProjects(projects: Project[]): ProjectIndexes {
  let hit = indexCache.get(projects);
  if (!hit) {
    const parentOf = buildParentIndex(projects);
    hit = {
      projectsById: new Map(projects.map((p) => [p.id, p])),
      parentOf,
      childIndex: buildChildIndex(projects, parentOf),
    };
    indexCache.set(projects, hit);
  }
  return hit;
}

const learningIndexCache = new WeakMap<LearningPath, Map<string, LearningEntry>>();

/** indexLearningSubtopics, memoised per learning path object. */
export function learningIndexOf(lp: LearningPath): Map<string, LearningEntry> {
  let hit = learningIndexCache.get(lp);
  if (!hit) {
    hit = indexLearningSubtopics(lp);
    learningIndexCache.set(lp, hit);
  }
  return hit;
}

const componentIndexCache = new WeakMap<Project, Map<string, ComponentEntry>>();

/** indexProjectComponents, memoised per project object. */
export function componentIndexOf(project: Project): Map<string, ComponentEntry> {
  let hit = componentIndexCache.get(project);
  if (!hit) {
    hit = indexProjectComponents(project);
    componentIndexCache.set(project, hit);
  }
  return hit;
}

// ---------------------------------------------------------------------------------------------
// Derived view
// ---------------------------------------------------------------------------------------------

export interface WorkbenchView extends ProjectIndexes {
  /** Normalised search query ("" when not searching). */
  query: string;
  searching: boolean;
  /** Projects matching the search, sorted by name. */
  filteredProjects: Project[];
  /** Learning paths matching the search, sorted by name. */
  filteredLearning: LearningPath[];
  /** Matching projects that are listed (child projects only while active, unless searching). Includes archived. */
  listedProjects: Project[];
  /** listedProjects ordered most recently changed first (Home cards, navigation). */
  recentProjects: Project[];
  /** filteredLearning ordered most recently changed first (Home cards, navigation). */
  recentLearning: LearningPath[];
  /** Sidebar shortcuts: listed, non-archived projects, most recently changed first (ignores search). */
  sidebarProjects: Project[];
  /** Sidebar shortcuts: non-archived learning paths, most recently changed first (ignores search). */
  sidebarLearning: LearningPath[];

  /** Project shown on the Building/project page (route id, else first listed non-archived, else first). */
  activeProject: Project | undefined;
  /** Selected phase of the active project, defaulting to its first. */
  activePhase: Phase | null;
  /** Selected component of the active project (with phase + ancestors), or null. */
  activeComponent: ComponentEntry | null;
  /** Where the active project sits in its parent, if it is a child project. */
  activeParent: ParentRef | undefined;
  /** Learning path shown on the Learning page (route id, else first match, else first). */
  activeLearningPath: LearningPath | undefined;
  /** Selected topic of the active learning path, defaulting to its first. */
  activeTopic: Topic | null;
  /** Selected subtopic (any depth), else the active topic. */
  activeLearningItem: Topic | Subtopic | null;
  /** Selected subtopic of the active learning path (with topic + ancestors), or null. */
  activeLearningEntry: LearningEntry | null;
  /** Markdown notes of the active learning item ("" when none). */
  activeMarkdown: string;

  /** True while a write with this key (see `pendingKeys`) is in flight. */
  isPending: (key: string) => boolean;
  /** Expanded state of an id in a set, or `fallback` when the user never toggled it. */
  isExpanded: (kind: ExpandKind, id: string, fallback?: boolean) => boolean;
  /** Child projects under a phase/component id (or ROOT_SLOT) of a parent project. */
  childProjectsAt: (parentId: string, slotId: string) => Project[];
  /** Every component of a project at any depth, by id (memoised). */
  componentIndex: (project: Project) => Map<string, ComponentEntry>;
  /** Components the given component depends on. */
  dependenciesOf: (project: Project, comp: Component) => ComponentEntry[];
  /** Components that depend on the given component. */
  dependentsOf: (project: Project, compId: string) => ComponentEntry[];
  /** Level-3 detail rows of a component. */
  componentDetails: (project: Project, comp: Component) => DetailItem[];
  /** Level-3 study rows of a learning subtopic (takeaways, prerequisites, used by). */
  subtopicDetails: (pathId: string, sub: Subtopic) => DetailItem[];
  /** Every subtopic of a learning path at any depth, by id (memoised). */
  learningIndex: (lp: LearningPath) => Map<string, LearningEntry>;
  /** Subtopics the given subtopic depends on. */
  learningDependenciesOf: (lp: LearningPath, sub: Subtopic) => LearningEntry[];
  /** Subtopics that depend on the given subtopic. */
  learningDependentsOf: (lp: LearningPath, subId: string) => LearningEntry[];
  /** Markdown notes of a topic/subtopic. */
  topicMarkdown: (pathId: string, itemId: string) => string;
  /** Learning paths related to a project, sorted. */
  relatedLearning: (project: Project) => LearningPath[];
  /** Projects related to a learning path (project undefined when missing). */
  relatedProjects: (lp: LearningPath) => { id: string; project: Project | undefined }[];
  /** Map tree of a project, including its child projects. */
  projectTree: (project: Project) => TreeGroup[];
  /** Map tree of a learning path. */
  learningTree: (lp: LearningPath) => TreeGroup[];
  /** Whether this server has Today's Work turned on; when false, hide the tab and its buttons. */
  todayEnabled: boolean;
  /** Today's Work as stored: the chosen roots and the day they were confirmed for. */
  today: TodayData;
  /**
   * Today's roots expanded into ordered steps, one group per project or learning path, each
   * with its own step to do now and the one after it. `keepDone` names finished prerequisites
   * that should stay listed (see `buildTodayPlan`).
   */
  todayPlan: (keepDone?: ReadonlySet<string>) => TodayPlan;
  /** Whether this exact root is on Today's Work. */
  isInToday: (entry: TodayEntry) => boolean;
  /** Deleted projects and learning paths in the bin, newest first ([] on older servers). */
  bin: BinEntry[];
  /** The build so far of a project; undefined from an older server or before the first sync. */
  buildProgress: (projectId: string) => BuildProgress | undefined;
  /** How many days a new delete is likely to stay in the bin (see `binRetentionDays`). */
  binRetentionDays: number;
}

const viewCache = new WeakMap<WorkbenchState, WorkbenchView>();

/** Everything a look needs that follows from the state. Memoised per state object. */
export function selectView(state: WorkbenchState): WorkbenchView {
  const cached = viewCache.get(state);
  if (cached) return cached;

  const { snapshot, route, selection } = state;
  const today = todayOf(snapshot);
  const indexes = indexProjects(snapshot.projects);
  const { projectsById, childIndex, parentOf } = indexes;
  const query = normalizeQuery(state.filterText);
  const searching = query !== "";
  const filteredProjects = filterByQuery(snapshot.projects, query);
  const filteredLearning = filterByQuery(snapshot.learning, query);
  const listedProjects = filteredProjects.filter((p) =>
    isListedProject(p, projectsById, searching),
  );

  const requestedProjectId = route.page === "project" ? route.id : undefined;
  // Projects are listed most recently changed first; with none asked for, the newest opens
  const recentProjects = sortByRecent(listedProjects, snapshot.updated_at?.projects);
  const activeProject =
    snapshot.projects.find((p) => p.id === requestedProjectId) ||
    recentProjects.find((p) => p.status !== "archived") ||
    sortByRecent(snapshot.projects, snapshot.updated_at?.projects)[0];
  const groups = activeProject ? getProjectGroups(activeProject) : [];
  const activePhase = groups.find((ph) => ph.id === selection.phaseId) || groups[0] || null;
  const activeComps = activeProject
    ? componentIndexOf(activeProject)
    : new Map<string, ComponentEntry>();
  const activeComponent = selection.componentId
    ? activeComps.get(selection.componentId) || null
    : null;

  const requestedPathId = route.page === "learning-path" ? route.id : undefined;
  // Learning paths are listed most recently changed first; with none asked for, the newest opens
  const recentLearning = sortByRecent(filteredLearning, snapshot.updated_at?.learning);
  const activeLearningPath =
    snapshot.learning.find((l) => l.id === requestedPathId) ||
    recentLearning.find((l) => l.status !== "archived") ||
    recentLearning[0] ||
    sortByRecent(snapshot.learning, snapshot.updated_at?.learning)[0];
  const topics = activeLearningPath?.topics || [];
  const activeTopic = topics.find((t) => t.id === selection.topicId) || topics[0] || null;
  const activeLearningEntry =
    activeLearningPath && selection.subtopicId
      ? learningIndexOf(activeLearningPath).get(selection.subtopicId) || null
      : null;
  const activeLearningItem: Topic | Subtopic | null = activeLearningEntry?.item ?? activeTopic;

  const bin = binOf(snapshot);
  const view: WorkbenchView = {
    ...indexes,
    query,
    searching,
    filteredProjects,
    filteredLearning,
    listedProjects,
    recentProjects,
    recentLearning,
    sidebarProjects: sortByRecent(
      snapshot.projects.filter(
        (p) => p.status !== "archived" && isListedProject(p, projectsById, false),
      ),
      snapshot.updated_at?.projects,
    ),
    sidebarLearning: sortByRecent(
      snapshot.learning.filter((l) => l.status !== "archived"),
      snapshot.updated_at?.learning,
    ),
    activeProject,
    activePhase,
    activeComponent,
    activeParent: activeProject ? parentOf.get(activeProject.id) : undefined,
    activeLearningPath,
    activeTopic,
    activeLearningItem,
    activeLearningEntry,
    activeMarkdown:
      activeLearningItem && activeLearningPath
        ? getTopicMarkdown(snapshot.topic_markdowns, activeLearningPath.id, activeLearningItem.id)
        : "",
    isPending: (key) => Boolean(state.pending[key]),
    isExpanded: (kind, id, fallback = false) => {
      const v = state.expanded[kind][id];
      return v !== undefined ? v : fallback;
    },
    childProjectsAt: (parentId, slotId) => childProjectsAt(childIndex, parentId, slotId),
    componentIndex: componentIndexOf,
    dependenciesOf: (project, comp) => getDependencies(componentIndexOf(project), comp),
    dependentsOf: (project, compId) => getDependents(componentIndexOf(project), compId),
    buildProgress: (projectId) => snapshot.progress?.[projectId],
    componentDetails: (project, comp) =>
      getComponentDetailItems(comp, componentIndexOf(project), getRepoUrl(project)),
    subtopicDetails: (pathId, sub) => {
      const lp = snapshot.learning.find((l) => l.id === pathId);
      return getLearningSubtopicItems(
        sub,
        getTopicMarkdown(snapshot.topic_markdowns, pathId, sub.id),
        lp ? learningIndexOf(lp) : undefined,
      );
    },
    learningIndex: learningIndexOf,
    learningDependenciesOf: (lp, sub) => getLearningDependencies(learningIndexOf(lp), sub),
    learningDependentsOf: (lp, subId) => getLearningDependents(learningIndexOf(lp), subId),
    topicMarkdown: (pathId, itemId) => getTopicMarkdown(snapshot.topic_markdowns, pathId, itemId),
    relatedLearning: (project) => getRelatedLearning(project, snapshot.learning),
    relatedProjects: (lp) => getRelatedProjects(lp, projectsById),
    projectTree: (project) => projectTree(project, childIndex.get(project.id)),
    learningTree,
    todayEnabled: todayEnabled(snapshot),
    today,
    todayPlan: (keepDone) => buildTodayPlan(snapshot, childIndex, keepDone),
    isInToday: (entry) => hasEntry(today, entry),
    bin,
    binRetentionDays: binRetentionDays(bin),
  };
  viewCache.set(state, view);
  return view;
}

// ---------------------------------------------------------------------------------------------
// Actions
// ---------------------------------------------------------------------------------------------

export interface OptimisticWrite {
  /** Pending key (see `pendingKeys`); a second write with the same key is ignored while one runs. */
  key: string;
  /** The server call. Resolves with the server's result, rejects with an Error whose message is shown. */
  request: (api: WorkbenchApi) => Promise<WriteResult>;
  /** Local change applied immediately. */
  apply: (snapshot: SnapshotData) => SnapshotData;
  /** Undo of exactly that change, applied to the then-current snapshot on failure. */
  revert: (snapshot: SnapshotData) => SnapshotData;
  /** Message shown on failure (the server's detail is appended). */
  failureMessage?: string;
}

export interface WorkbenchActions {
  /** Go to a page; project/learning-path routes behave like selectProject/selectLearningPath. */
  navigate: (route: Route) => void;
  /**
   * Open a project. phaseId: undefined = first phase, null = none. compId selects a component (any
   * depth) and reveals it (its phase and ancestors expand). A child project also reveals its spot in
   * the parent.
   */
  selectProject: (projectId: string, phaseId?: string | null, compId?: string | null) => void;
  /** Open a project focused on one of its phases or components, by id (or just the project). */
  openProjectAt: (projectId: string, itemId?: string) => void;
  /**
   * Open a learning path. topicId: undefined = first topic, null = none. subtopicId selects a
   * subtopic (any depth) and reveals it (its topic and ancestor subtopics expand).
   */
  selectLearningPath: (pathId: string, topicId?: string | null, subtopicId?: string | null) => void;
  /** Open a learning path focused on one of its topics or subtopics, by id (or just the path). */
  openLearningAt: (pathId: string, itemId?: string) => void;
  /** Deselect the selected component (closes its detail). */
  clearComponentSelection: () => void;
  /** Set one id's expanded state in a set. */
  setExpanded: (kind: ExpandKind, id: string, open: boolean) => void;
  setFilter: (text: string) => void;
  setShowArchived: (show: boolean) => void;
  /** Reload snapshot + sync status from the server. */
  refresh: () => Promise<void>;
  /** Ask the server to sync now, then refresh. */
  sync: () => Promise<void>;
  /** Status of a project phase or component (any depth). No-op if unchanged or unknown. */
  setItemStatus: (projectId: string, itemId: string, status: ItemStatus) => void;
  /** Status of a project. No-op if unchanged. */
  setProjectStatus: (projectId: string, status: EntityStatus) => void;
  /** Status of a learning path. No-op if unchanged. */
  setLearningStatus: (pathId: string, status: EntityStatus) => void;
  /** Status of a learning topic or subtopic (always posted, even if unchanged). */
  setLearningItemStatus: (pathId: string, itemId: string, status: LearningItemStatus) => void;
  /** Clear `lastError` (e.g. when its toast times out). */
  dismissError: () => void;
  /** Name/description of a project (optimistic). Resolves true on success or when nothing changed. */
  updateProjectFields: (projectId: string, fields: ProjectFields) => Promise<boolean>;
  /** Text fields of a phase or component, any depth (optimistic). */
  updateItemFields: (
    projectId: string,
    itemId: string,
    fields: ProjectItemFields,
  ) => Promise<boolean>;
  /** Name/description of a learning path (optimistic). */
  updateLearningFields: (pathId: string, fields: LearningFields) => Promise<boolean>;
  /** Text fields of a learning topic or subtopic (optimistic). */
  updateLearningItemFields: (
    pathId: string,
    itemId: string,
    fields: LearningItemFields,
  ) => Promise<boolean>;
  /** Add a phase/topic or component (not optimistic). Resolves to the new item id, or null on failure. */
  addItem: (projectId: string, input: AddItemInput) => Promise<string | null>;
  /** Reorder an item, or move a component under another phase/component (not optimistic). */
  moveItem: (projectId: string, itemId: string, target: MoveTarget) => Promise<boolean>;
  /**
   * Add a topic (parentId null) or subtopic under a topic/subtopic of a learning path (not
   * optimistic). Resolves to the new item id, or null on failure.
   */
  addLearningItem: (pathId: string, input: AddLearningItemInput) => Promise<string | null>;
  /** Reorder a learning topic among the path's topics, or a subtopic within its parent (not optimistic). */
  moveLearningItem: (pathId: string, itemId: string, position: number) => Promise<boolean>;
  /** Permanently delete a phase/component and everything under it (not optimistic). */
  deleteItem: (projectId: string, itemId: string) => Promise<boolean>;
  /** Attach a project under a parent project's phase/component, or detach it with null (not optimistic). */
  setParent: (projectId: string, link: ParentLink | null) => Promise<boolean>;
  /**
   * Move an inbox suggestion into the tree as a not-started item (under its `under`, or as a new
   * phase/topic). The row leaves the inbox at once; resolves to the new item id, or null on failure.
   */
  keepSuggestion: (projectId: string, suggestionId: string) => Promise<string | null>;
  /** Drop an inbox suggestion (optimistic). */
  dismissSuggestion: (projectId: string, suggestionId: string) => Promise<boolean>;
  /**
   * Add a root to Today's Work (optimistic): a whole project or learning path, or one item of it
   * with everything nested under it. No-op when it is already there.
   */
  addToToday: (entry: TodayEntry) => Promise<boolean>;
  /** Take a root off Today's Work (optimistic). */
  removeFromToday: (entry: TodayEntry) => Promise<boolean>;
  /**
   * Replace Today's Work with these roots (optimistic). By default this also confirms the list
   * for the viewer's current day, which is what the morning review and "clear" do. With
   * `confirmDay` false the stored day is left alone, so a list last confirmed on an earlier day
   * still gets its review.
   */
  setTodayEntries: (entries: TodayEntry[], confirmDay?: boolean) => Promise<boolean>;
  /**
   * Turn Today's Work on or off for everyone reading the data repo (optimistic). The stored list
   * is kept while it is off. Resolves true on success or when nothing changed.
   */
  setTodayEnabled: (on: boolean) => Promise<boolean>;
  /**
   * Move a project to the bin with every file in it (not optimistic). Its child projects are
   * detached, and a page showing it goes Home. Resolves to what was moved, or null on failure.
   */
  deleteProject: (projectId: string) => Promise<BinMove | null>;
  /** Move a learning path to the bin (not optimistic); a page showing it goes Home. */
  deleteLearningPath: (pathId: string) => Promise<BinMove | null>;
  /**
   * Move a bin entry back (not optimistic). Refused with 409 (`lastError.status`) while an active
   * project / learning path has the same id. Resolves to what came back, or null on failure.
   */
  restoreFromBin: (kind: BinKind, entry: string) => Promise<BinRestore | null>;
  /** Delete a bin entry permanently now (not optimistic). */
  purgeFromBin: (kind: BinKind, entry: string) => Promise<boolean>;
  /** Settle an edit made in two places: keep the version `here`, or save the one from `there`. */
  settleClash: (clashId: string, use: "here" | "there") => Promise<boolean>;
  /** The shared "apply locally, POST, adopt server result, revert on failure" pattern. */
  optimisticWrite: (write: OptimisticWrite) => Promise<boolean>;
}

export interface WorkbenchStore {
  getState: () => WorkbenchState;
  subscribe: (listener: () => void) => () => void;
  actions: WorkbenchActions;
  /** Load data now and start polling (if configured). Called by WorkbenchProvider on mount. */
  start: () => void;
  /** Stop polling. */
  stop: () => void;
}

export interface CreateWorkbenchOptions {
  api?: WorkbenchApi;
  /**
   * Ask the server every N ms whether there is something new, and load it when there is (default
   * 5000). Not while the page is hidden. 0 = only on start and after writes/syncs.
   */
  pollIntervalMs?: number;
  initialState?: Partial<WorkbenchState>;
}

const mapProject =
  (projectId: string, fn: (p: Project) => Project) =>
  (s: SnapshotData): SnapshotData => ({
    ...s,
    projects: s.projects.map((p) => (p.id === projectId ? fn(p) : p)),
  });

const mapLearningPath =
  (pathId: string, fn: (l: LearningPath) => LearningPath) =>
  (s: SnapshotData): SnapshotData => ({
    ...s,
    learning: s.learning.map((l) => (l.id === pathId ? fn(l) : l)),
  });

/** Take one suggestion out of a project's inbox (drops the key when it was the last one). */
const withoutSuggestion = (p: Project, suggestionId: string): Project => {
  const rest = (p.suggestions ?? []).filter((sg) => sg.id !== suggestionId);
  const next: Project = { ...p, suggestions: rest };
  if (!rest.length) delete next.suggestions;
  return next;
};

/** Put a suggestion back at its old index (no-op if it is already there). */
const withSuggestionAt = (p: Project, suggestion: Suggestion, index: number): Project => {
  const list = p.suggestions ?? [];
  if (list.some((sg) => sg.id === suggestion.id)) return p;
  const next = [...list];
  next.splice(Math.min(index, next.length), 0, suggestion);
  return { ...p, suggestions: next };
};

const DEFAULT_POLL_MS = 5000;
const STATUS_FAILURE = "Could not save status update — reverted change.";
const FIELDS_FAILURE = "Could not save edit — reverted change.";

export function createWorkbench(options: CreateWorkbenchOptions = {}): WorkbenchStore {
  const api = options.api ?? defaultApi;
  let state: WorkbenchState = { ...initialState(), ...options.initialState };
  const listeners = new Set<() => void>();
  let pollTimer: ReturnType<typeof setInterval> | null = null;
  let errorSeq = 0;

  const getState = () => state;
  const setState = (update: (s: WorkbenchState) => WorkbenchState) => {
    const next = update(state);
    if (next === state) return;
    state = next;
    for (const l of listeners) l();
  };
  const subscribe = (listener: () => void) => {
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
    };
  };

  const expand = (s: WorkbenchState, kind: ExpandKind, ids: string[]): WorkbenchState => {
    if (ids.length === 0) return s;
    const set = { ...s.expanded[kind] };
    for (const id of ids) set[id] = true;
    return { ...s, expanded: { ...s.expanded, [kind]: set } };
  };

  const selectProject: WorkbenchActions["selectProject"] = (projectId, phaseId, compId) => {
    setState((s0) => {
      const { projectsById, parentOf } = indexProjects(s0.snapshot.projects);
      const proj = projectsById.get(projectId);
      const groups = proj ? getProjectGroups(proj) : [];
      const defaultPhase =
        phaseId !== undefined ? phaseId : groups.length > 0 ? groups[0].id : null;

      let s: WorkbenchState = {
        ...s0,
        route: { page: "project", id: projectId },
        selection: { ...s0.selection, phaseId: defaultPhase, componentId: compId ?? null },
      };
      s = expand(s, "projects", [projectId]);

      // A child project is listed inside its parent: reveal that spot in the navigation tree
      const ref = parentOf.get(projectId);
      if (ref) {
        s = expand(s, "projects", [ref.parentId]);
        if (ref.phase) s = expand(s, "phases", [ref.phase.id]);
        s = expand(
          s,
          "nestedComponents",
          ref.components.map((c) => c.id),
        );
      }

      if (compId && proj) {
        const entry = componentIndexOf(proj).get(compId);
        if (entry) {
          s = { ...s, selection: { ...s.selection, phaseId: entry.phase.id } };
          s = expand(s, "phases", [entry.phase.id]);
          s = expand(
            s,
            "nestedComponents",
            entry.ancestors.map((a) => a.id),
          );
        }
      } else if (phaseId && proj) {
        const ph = groups.find((p) => p.id === phaseId);
        if (ph) s = expand(s, "phases", [ph.id]);
      }
      return s;
    });
  };

  const selectLearningPath: WorkbenchActions["selectLearningPath"] = (
    pathId,
    topicId,
    subtopicId,
  ) => {
    setState((s0) => {
      const lp = s0.snapshot.learning.find((l) => l.id === pathId);
      const defaultTopic =
        topicId !== undefined
          ? topicId
          : lp?.topics && lp.topics.length > 0
            ? lp.topics[0].id
            : null;
      let s: WorkbenchState = {
        ...s0,
        route: { page: "learning-path", id: pathId },
        selection: { ...s0.selection, topicId: defaultTopic, subtopicId: subtopicId ?? null },
      };
      s = expand(s, "learningPaths", [pathId]);

      if (subtopicId && lp) {
        const entry = learningIndexOf(lp).get(subtopicId);
        if (entry) {
          s = { ...s, selection: { ...s.selection, topicId: entry.topic.id } };
          s = expand(s, "topics", [entry.topic.id]);
          s = expand(
            s,
            "nestedSubtopics",
            entry.ancestors.map((a) => a.id),
          );
        }
      } else if (topicId && lp) {
        const top = (lp.topics || []).find((t) => t.id === topicId);
        if (top) s = expand(s, "topics", [top.id]);
      }
      return s;
    });
  };

  const openProjectAt: WorkbenchActions["openProjectAt"] = (projectId, itemId) => {
    const proj = indexProjects(state.snapshot.projects).projectsById.get(projectId);
    if (!proj || !itemId) return selectProject(projectId);
    const loc = locateProjectItem(proj, itemId);
    if (loc?.kind === "phase") return selectProject(projectId, itemId, null);
    if (loc?.kind === "component") return selectProject(projectId, loc.entry.phase.id, itemId);
    return selectProject(projectId);
  };

  const openLearningAt: WorkbenchActions["openLearningAt"] = (pathId, itemId) => {
    const lp = state.snapshot.learning.find((l) => l.id === pathId);
    const found = lp && itemId ? findLearningItem(lp, itemId) : null;
    if (!found) return selectLearningPath(pathId);
    if (found.item === found.topic) return selectLearningPath(pathId, found.topic.id, null);
    return selectLearningPath(pathId, found.topic.id, found.item.id);
  };

  const navigate: WorkbenchActions["navigate"] = (route) => {
    if (route.page === "project") return selectProject(route.id);
    if (route.page === "learning-path") return selectLearningPath(route.id);
    setState((s) => ({ ...s, route }));
  };

  const setPending = (key: string, on: boolean) =>
    setState((s) => {
      const pending = { ...s.pending };
      if (on) pending[key] = true;
      else delete pending[key];
      return { ...s, pending };
    });

  const setError = (message: string, detail?: string, status?: number) =>
    setState((s) => ({ ...s, lastError: { message, detail, status, seq: ++errorSeq } }));

  const errorDetail = (err: unknown) =>
    err instanceof Error && err.message ? err.message : undefined;

  const errorStatus = (err: unknown) =>
    err instanceof ApiError && err.status > 0 ? err.status : undefined;

  const adopt = (result: WriteResult) =>
    setState((s) => ({
      ...s,
      snapshot: result.snapshot ?? s.snapshot,
      syncStatus: result.status ?? s.syncStatus,
    }));

  const optimisticWrite: WorkbenchActions["optimisticWrite"] = async (write) => {
    if (state.pending[write.key]) return false;
    setPending(write.key, true);
    setState((s) => ({ ...s, snapshot: write.apply(s.snapshot) }));
    try {
      adopt(await write.request(api));
      return true;
    } catch (err) {
      setState((s) => ({ ...s, snapshot: write.revert(s.snapshot) }));
      const detail = errorDetail(err);
      setError(
        `${write.failureMessage ?? "Could not save — reverted change."}${detail ? ` ${detail}` : ""}`,
        detail,
      );
      return false;
    } finally {
      setPending(write.key, false);
    }
  };

  const statusWrite = (
    key: string,
    url: string,
    status: string,
    apply: OptimisticWrite["apply"],
    revert: OptimisticWrite["revert"],
  ) =>
    void optimisticWrite({
      key,
      request: (a) => a.postJson(url, { status }),
      apply,
      revert,
      failureMessage: STATUS_FAILURE,
    });

  const setItemStatus: WorkbenchActions["setItemStatus"] = (projectId, itemId, status) => {
    const project = indexProjects(state.snapshot.projects).projectsById.get(projectId);
    const prev = project ? findItemStatus(project, itemId) : undefined;
    if (!prev || prev === status) return;
    statusWrite(
      pendingKeys.projectItem(projectId, itemId),
      statusUrls.projectItem(projectId, itemId),
      status,
      mapProject(projectId, (p) => withItemStatus(p, itemId, status)),
      mapProject(projectId, (p) => withItemStatus(p, itemId, prev)),
    );
  };

  const setProjectStatus: WorkbenchActions["setProjectStatus"] = (projectId, status) => {
    const prev = indexProjects(state.snapshot.projects).projectsById.get(projectId)?.status;
    if (!prev || prev === status) return;
    statusWrite(
      pendingKeys.project(projectId),
      statusUrls.project(projectId),
      status,
      mapProject(projectId, (p) => ({ ...p, status })),
      mapProject(projectId, (p) => ({ ...p, status: prev })),
    );
  };

  const setLearningStatus: WorkbenchActions["setLearningStatus"] = (pathId, status) => {
    const prev = state.snapshot.learning.find((l) => l.id === pathId)?.status;
    if (!prev || prev === status) return;
    statusWrite(
      pendingKeys.learning(pathId),
      statusUrls.learning(pathId),
      status,
      mapLearningPath(pathId, (l) => ({ ...l, status })),
      mapLearningPath(pathId, (l) => ({ ...l, status: prev })),
    );
  };

  const setLearningItemStatus: WorkbenchActions["setLearningItemStatus"] = (
    pathId,
    itemId,
    status,
  ) => {
    const lp = state.snapshot.learning.find((l) => l.id === pathId);
    const prev = lp ? findLearningItem(lp, itemId)?.item.status : undefined;
    statusWrite(
      pendingKeys.learningItem(pathId, itemId),
      statusUrls.learningItem(pathId, itemId),
      status,
      mapLearningPath(pathId, (l) => withLearningItemStatus(l, itemId, status)),
      prev ? mapLearningPath(pathId, (l) => withLearningItemStatus(l, itemId, prev)) : (s) => s,
    );
  };

  // --- Text fields (optimistic) ---

  /**
   * POST only the fields that differ from `current` (null = target unknown -> no-op). `patchSnap`
   * applies a field patch to the snapshot; the same function with the old values is the revert.
   */
  const fieldsWrite = (
    key: string,
    url: string,
    current: object | undefined,
    fields: TextFieldPatch,
    patchSnap: (patch: TextFieldPatch) => (s: SnapshotData) => SnapshotData,
  ): Promise<boolean> => {
    if (!current) return Promise.resolve(false);
    const changed = changedTextFields(current, fields);
    if (Object.keys(changed).length === 0) return Promise.resolve(true);
    if (changed.name !== undefined && String(changed.name).trim() === "") {
      setError("Name can't be empty.", "Name can't be empty.");
      return Promise.resolve(false);
    }
    const previous = readTextFields(current, Object.keys(changed));
    return optimisticWrite({
      key,
      request: (a) => a.postJson(url, changed),
      apply: patchSnap(changed),
      revert: patchSnap(previous),
      failureMessage: FIELDS_FAILURE,
    });
  };

  const findProject = (projectId: string) =>
    indexProjects(state.snapshot.projects).projectsById.get(projectId);
  const findPath = (pathId: string) => state.snapshot.learning.find((l) => l.id === pathId);

  const updateProjectFields: WorkbenchActions["updateProjectFields"] = (projectId, fields) =>
    fieldsWrite(
      pendingKeys.projectFields(projectId),
      fieldUrls.project(projectId),
      findProject(projectId),
      { ...fields },
      (patch) => mapProject(projectId, (p) => applyTextFields(p, patch)),
    );

  const updateItemFields: WorkbenchActions["updateItemFields"] = (projectId, itemId, fields) => {
    const project = findProject(projectId);
    const loc = project ? locateProjectItem(project, itemId) : null;
    const item = loc ? (loc.kind === "phase" ? loc.phase : loc.entry.comp) : undefined;
    return fieldsWrite(
      pendingKeys.itemFields(projectId, itemId),
      fieldUrls.projectItem(projectId, itemId),
      item,
      { ...fields },
      (patch) =>
        mapProject(projectId, (p) => mapProjectItem(p, itemId, (it) => applyTextFields(it, patch))),
    );
  };

  const updateLearningFields: WorkbenchActions["updateLearningFields"] = (pathId, fields) =>
    fieldsWrite(
      pendingKeys.learningFields(pathId),
      fieldUrls.learning(pathId),
      findPath(pathId),
      { ...fields },
      (patch) => mapLearningPath(pathId, (l) => applyTextFields(l, patch)),
    );

  const updateLearningItemFields: WorkbenchActions["updateLearningItemFields"] = (
    pathId,
    itemId,
    fields,
  ) => {
    const lp = findPath(pathId);
    return fieldsWrite(
      pendingKeys.learningItemFields(pathId, itemId),
      fieldUrls.learningItem(pathId, itemId),
      lp ? findLearningItem(lp, itemId)?.item : undefined,
      { ...fields },
      (patch) =>
        mapLearningPath(pathId, (l) =>
          mapLearningItem(l, itemId, (it) => applyTextFields(it, patch)),
        ),
    );
  };

  // --- Structure (server-authoritative) ---

  /** Mark `key`, POST, adopt the server snapshot; null on failure (lastError set). */
  const serverWrite = async (
    key: string,
    request: (a: WorkbenchApi) => Promise<WriteResult>,
    failureMessage: string,
  ): Promise<WriteResult | null> => {
    if (state.pending[key]) return null;
    setPending(key, true);
    try {
      const result = await request(api);
      adopt(result);
      return result;
    } catch (err) {
      const detail = errorDetail(err);
      setError(`${failureMessage}${detail ? ` ${detail}` : ""}`, detail, errorStatus(err));
      return null;
    } finally {
      setPending(key, false);
    }
  };

  /** A structure edit: serverWrite under a structure key (the project's, by default). */
  const structureWrite = (
    projectId: string,
    request: (a: WorkbenchApi) => Promise<WriteResult>,
    failureMessage: string,
    key: string = pendingKeys.structure(projectId),
  ): Promise<WriteResult | null> => serverWrite(key, request, failureMessage);

  const addItem: WorkbenchActions["addItem"] = async (projectId, input) => {
    const result = await structureWrite(
      projectId,
      (a) => a.postJson(structureUrls.add(projectId), addItemBody(input)),
      "Could not add item.",
    );
    return result?.item_id ?? null;
  };

  const addLearningItem: WorkbenchActions["addLearningItem"] = async (pathId, input) => {
    const result = await structureWrite(
      pathId,
      (a) => a.postJson(learningStructureUrls.add(pathId), addItemBody(input)),
      "Could not add item.",
      pendingKeys.learningStructure(pathId),
    );
    return result?.item_id ?? null;
  };

  const moveItem: WorkbenchActions["moveItem"] = async (projectId, itemId, target) => {
    const body: Record<string, unknown> = { position: target.position };
    if (target.parentId !== undefined) body.parent_id = target.parentId;
    const result = await structureWrite(
      projectId,
      (a) => a.postJson(structureUrls.move(projectId, itemId), body),
      "Could not move item.",
    );
    return result !== null;
  };

  const moveLearningItem: WorkbenchActions["moveLearningItem"] = async (
    pathId,
    itemId,
    position,
  ) => {
    const result = await structureWrite(
      pathId,
      (a) => a.postJson(learningStructureUrls.move(pathId, itemId), { position }),
      "Could not move item.",
      pendingKeys.learningStructure(pathId),
    );
    return result !== null;
  };

  const deleteItem: WorkbenchActions["deleteItem"] = async (projectId, itemId) => {
    const result = await structureWrite(
      projectId,
      (a) => a.postJson(structureUrls.remove(projectId, itemId), { confirm: true }),
      "Could not delete item.",
    );
    if (result === null) return false;
    // Drop a selection that pointed into what was deleted
    setState((s) => {
      if (s.route.page !== "project" || s.route.id !== projectId) return s;
      const project = indexProjects(s.snapshot.projects).projectsById.get(projectId);
      const { phaseId, componentId } = s.selection;
      const gone = (id: string | null) =>
        id !== null && (!project || !locateProjectItem(project, id));
      if (!gone(phaseId) && !gone(componentId)) return s;
      return {
        ...s,
        selection: {
          ...s.selection,
          phaseId: gone(phaseId) ? null : phaseId,
          componentId: gone(componentId) ? null : componentId,
        },
      };
    });
    return true;
  };

  const setParent: WorkbenchActions["setParent"] = async (projectId, link) => {
    const result = await structureWrite(
      projectId,
      (a) =>
        a.postJson(structureUrls.parent(projectId), {
          parent: link ? link.parent : null,
          under: link ? link.under : null,
        }),
      link ? "Could not attach project." : "Could not detach project.",
    );
    return result !== null;
  };

  // --- Suggestions inbox (optimistic for the inbox row only) ---

  const suggestionWrite = async (
    projectId: string,
    suggestionId: string,
    url: string,
    failureMessage: string,
  ): Promise<WriteResult | null> => {
    const project = indexProjects(state.snapshot.projects).projectsById.get(projectId);
    const index = project?.suggestions?.findIndex((sg) => sg.id === suggestionId) ?? -1;
    if (!project || index < 0) return null;
    const suggestion = project.suggestions![index];
    const sent: { result?: WriteResult } = {};
    const ok = await optimisticWrite({
      key: pendingKeys.suggestion(projectId, suggestionId),
      request: async (a) => (sent.result = await a.postJson(url, {})),
      apply: mapProject(projectId, (p) => withoutSuggestion(p, suggestionId)),
      revert: mapProject(projectId, (p) => withSuggestionAt(p, suggestion, index)),
      failureMessage,
    });
    return ok ? (sent.result ?? {}) : null;
  };

  const keepSuggestion: WorkbenchActions["keepSuggestion"] = async (projectId, suggestionId) => {
    const result = await suggestionWrite(
      projectId,
      suggestionId,
      suggestionUrls.keep(projectId, suggestionId),
      "Could not keep suggestion — it is back in the inbox.",
    );
    return result ? (result.item_id ?? null) : null;
  };

  const dismissSuggestion: WorkbenchActions["dismissSuggestion"] = async (
    projectId,
    suggestionId,
  ) =>
    (await suggestionWrite(
      projectId,
      suggestionId,
      suggestionUrls.dismiss(projectId, suggestionId),
      "Could not dismiss suggestion — it is back in the inbox.",
    )) !== null;

  // --- Bin (server-authoritative) ---

  /** serverWrite, then re-fetch when the server's answer carried no snapshot. */
  const binWrite = async (
    key: string,
    request: (a: WorkbenchApi) => Promise<WriteResult>,
    failureMessage: string,
  ): Promise<WriteResult | null> => {
    const result = await serverWrite(key, request, failureMessage);
    if (result && !result.snapshot) await refresh();
    return result;
  };

  const moveToBin = async (kind: BinKind, id: string, url: string): Promise<BinMove | null> => {
    const what = kind === "project" ? "project" : "learning path";
    const result = await binWrite(
      pendingKeys.binDelete(kind, id),
      (a) => a.postJson(url, { confirm: true }),
      `Could not move the ${what} to the bin.`,
    );
    if (!result) return null;
    // A page showing what was deleted has nothing left to show
    const page = kind === "project" ? "project" : "learning-path";
    setState((s) =>
      s.route.page === page && s.route.id === id ? { ...s, route: { page: "home" } } : s,
    );
    const stored = binOf(state.snapshot).find((e) => e.kind === kind && e.id === id);
    return {
      kind,
      id,
      entry: result.entry ?? stored?.entry ?? null,
      purgeAt: result.purge_at ?? stored?.purge_at ?? null,
      detached: result.detached ?? stored?.detached ?? [],
    };
  };

  const deleteProject: WorkbenchActions["deleteProject"] = (projectId) =>
    moveToBin("project", projectId, binUrls.deleteProject(projectId));

  const deleteLearningPath: WorkbenchActions["deleteLearningPath"] = (pathId) =>
    moveToBin("learning", pathId, binUrls.deleteLearning(pathId));

  const restoreFromBin: WorkbenchActions["restoreFromBin"] = async (kind, entry) => {
    const result = await binWrite(
      pendingKeys.binEntry(kind, entry),
      (a) => a.postJson(binUrls.restore(kind, entry), {}),
      "Could not restore from the bin.",
    );
    if (!result) return null;
    return { kind: result.kind ?? kind, id: result.id ?? binEntryId(entry) };
  };

  const settleClash: WorkbenchActions["settleClash"] = async (clashId, use) =>
    (await serverWrite(
      `clash:${clashId}`,
      (a) => a.postJson(clashUrl(clashId), { use }),
      "Could not settle this.",
    )) !== null;

  const purgeFromBin: WorkbenchActions["purgeFromBin"] = async (kind, entry) =>
    (await binWrite(
      pendingKeys.binEntry(kind, entry),
      (a) => a.postJson(binUrls.purge(kind, entry), { confirm: true }),
      "Could not delete from the bin.",
    )) !== null;

  // Today's Work changes come in bursts (several topics added one after another), and each save
  // is a commit on the server. So the list on screen changes at once, only one request runs at a
  // time, and a request that finishes while a newer list is waiting is followed by that list.
  let todayWanted: { day: string; entries: TodayEntry[] } | null = null;
  let todaySaving = false;

  const setTodayEntries: WorkbenchActions["setTodayEntries"] = async (
    entries,
    confirmDay = true,
  ) => {
    if (todayOf(state.snapshot).enabled === false) {
      setError("Today's Work is turned off.");
      return false;
    }
    const day = confirmDay ? localDay() : (todayOf(state.snapshot).day ?? localDay());
    const confirmed = todaySaving ? null : todayOf(state.snapshot);
    setState((s) => ({
      ...s,
      snapshot: {
        ...s.snapshot,
        today: {
          ...todayOf(s.snapshot),
          day,
          entries: entries.map((e) => ({ added: day, ...e })),
        },
      },
    }));
    todayWanted = { day, entries };
    if (todaySaving || !confirmed) return true; // the running save sends this list next

    todaySaving = true;
    setPending(pendingKeys.today, true);
    let lastSaved = confirmed;
    try {
      while (todayWanted) {
        const wanted: { day: string; entries: TodayEntry[] } = todayWanted;
        todayWanted = null;
        const result = await api.postJson(todayUrl, todayBody(wanted.day, wanted.entries));
        lastSaved = result.snapshot?.today ?? lastSaved;
        if (!todayWanted) adopt(result);
      }
      return true;
    } catch (err) {
      todayWanted = null;
      const reverted = lastSaved;
      // Only the list goes back; the on/off switch is not this save's to undo
      setState((s) => ({
        ...s,
        snapshot: {
          ...s.snapshot,
          today: { ...reverted, enabled: todayOf(s.snapshot).enabled },
        },
      }));
      const detail = errorDetail(err);
      setError(`Could not save Today's Work — reverted.${detail ? ` ${detail}` : ""}`, detail);
      return false;
    } finally {
      todaySaving = false;
      setPending(pendingKeys.today, false);
    }
  };

  // The on/off switch follows the same pattern: shown at once, one request at a time, and a value
  // wanted while a request runs is sent after it (unless it is what was just saved).
  let enabledWanted: boolean | null = null;
  let enabledSaving = false;

  const withTodayEnabled = (snapshot: SnapshotData, on: boolean): SnapshotData => ({
    ...snapshot,
    today: { ...todayOf(snapshot), enabled: on },
  });

  const setTodayEnabled: WorkbenchActions["setTodayEnabled"] = async (on) => {
    if (!enabledSaving && todayEnabled(state.snapshot) === on) return true;
    setState((s) => ({ ...s, snapshot: withTodayEnabled(s.snapshot, on) }));
    enabledWanted = on;
    if (enabledSaving) return true; // the running save sends this value next

    enabledSaving = true;
    setPending(pendingKeys.todayEnabled, true);
    let lastSaved = !on;
    let lastResult: WriteResult | null = null;
    try {
      while (enabledWanted !== null) {
        const wanted: boolean = enabledWanted;
        enabledWanted = null;
        if (wanted === lastSaved) continue; // switched back before the last save finished
        lastResult = await api.postJson(todayEnabledUrl, { enabled: wanted });
        lastSaved = wanted;
      }
      if (lastResult) adopt(lastResult);
      return true;
    } catch (err) {
      enabledWanted = null;
      const reverted = lastSaved;
      setState((s) => ({ ...s, snapshot: withTodayEnabled(s.snapshot, reverted) }));
      const detail = errorDetail(err);
      setError(
        `Could not turn Today's Work ${reverted ? "off" : "on"} — reverted.${detail ? ` ${detail}` : ""}`,
        detail,
      );
      return false;
    } finally {
      enabledSaving = false;
      setPending(pendingKeys.todayEnabled, false);
    }
  };

  const addToToday: WorkbenchActions["addToToday"] = async (entry) => {
    const today = todayOf(state.snapshot);
    if (hasEntry(today, entry)) return true;
    if (today.entries.length >= MAX_TODAY_ENTRIES) {
      setError(`Today's Work holds at most ${MAX_TODAY_ENTRIES} entries.`);
      return false;
    }
    return setTodayEntries(withEntry(today, entry), false);
  };

  const removeFromToday: WorkbenchActions["removeFromToday"] = (entry) =>
    setTodayEntries(withoutEntry(todayOf(state.snapshot), entry), false);

  const refresh = async () => {
    const { snapshot, status } = await api.fetchAll();
    setState((s) => ({
      ...s,
      snapshot: snapshot ?? s.snapshot,
      syncStatus: status ?? s.syncStatus,
    }));
  };

  /** Cheap: the snapshot is only loaded when the server has another one. */
  const poll = async () => {
    if (typeof document !== "undefined" && document.hidden) return;
    const status = await api.fetchStatus?.();
    if (!status) return;
    if (JSON.stringify(status) !== JSON.stringify(state.syncStatus)) {
      setState((s) => ({ ...s, syncStatus: status }));
    }
    const shown = state.snapshot;
    const busy = () => Object.keys(state.pending).length > 0;
    if (!status.last_good_commit || status.last_good_commit === shown.commit || busy()) return;
    const { snapshot } = await api.fetchAll();
    // An edit made in the meantime is newer than what was asked for: leave it to the next round
    if (snapshot && state.snapshot === shown && !busy()) setState((s) => ({ ...s, snapshot }));
  };

  const onVisible = () => {
    if (!document.hidden) void poll();
  };

  const sync = async () => {
    if (await api.triggerSync()) await refresh();
  };

  const actions: WorkbenchActions = {
    navigate,
    selectProject,
    openProjectAt,
    selectLearningPath,
    openLearningAt,
    clearComponentSelection: () =>
      setState((s) => ({ ...s, selection: { ...s.selection, componentId: null } })),
    setExpanded: (kind, id, open) =>
      setState((s) => ({
        ...s,
        expanded: { ...s.expanded, [kind]: { ...s.expanded[kind], [id]: open } },
      })),
    setFilter: (filterText) => setState((s) => ({ ...s, filterText })),
    setShowArchived: (showArchived) => setState((s) => ({ ...s, showArchived })),
    refresh,
    sync,
    setItemStatus,
    setProjectStatus,
    setLearningStatus,
    setLearningItemStatus,
    updateProjectFields,
    updateItemFields,
    updateLearningFields,
    updateLearningItemFields,
    addItem,
    addLearningItem,
    moveItem,
    moveLearningItem,
    deleteItem,
    setParent,
    keepSuggestion,
    dismissSuggestion,
    addToToday,
    removeFromToday,
    setTodayEntries,
    setTodayEnabled,
    deleteProject,
    deleteLearningPath,
    restoreFromBin,
    purgeFromBin,
    settleClash,
    dismissError: () => setState((s) => (s.lastError ? { ...s, lastError: null } : s)),
    optimisticWrite,
  };

  return {
    getState,
    subscribe,
    actions,
    start: () => {
      void refresh();
      const every = options.pollIntervalMs ?? DEFAULT_POLL_MS;
      if (every > 0 && !pollTimer) {
        pollTimer = setInterval(() => void poll(), every);
        if (typeof document !== "undefined") {
          document.addEventListener("visibilitychange", onVisible);
        }
      }
    },
    stop: () => {
      if (pollTimer) clearInterval(pollTimer);
      pollTimer = null;
      if (typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", onVisible);
      }
    },
  };
}

export type {
  BinEntry,
  BinKind,
  BuildProgress,
  SnapshotData,
  SyncStatus,
  WriteResult,
  WorkbenchApi,
};
