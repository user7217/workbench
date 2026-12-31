/**
 * Workbench core — the fixed part of the dashboard (data, state, rules, API). A look (src/ui or any
 * folder chosen with WORKBENCH_UI) imports only from here and default-exports its view component.
 *
 * Public surface
 * - Types: Project, Phase, Component, ProjectRepo, Suggestion, LearningPath, Topic, Subtopic (generated schema
 *   types), SnapshotData, SyncStatus, Route, Selection, ExpandKind, WorkbenchState, WorkbenchView,
 *   WorkbenchActions, Workbench, ComponentEntry, LearningEntry, ParentRef, DetailItem, TreeItem, TreeGroup.
 * - React: <WorkbenchProvider>, useWorkbench() -> Workbench (state + derived + actions in one
 *   object), useWorkbenchStore().
 * - Store: createWorkbench(options) -> {getState, subscribe, actions, start, stop}, selectView(state),
 *   pendingKeys (keys for isPending), initialState().
 * - Actions (on useWorkbench()): navigation/selection (navigate, selectProject, openProjectAt,
 *   selectLearningPath, openLearningAt, clearComponentSelection, setExpanded, setFilter, setShowArchived), data
 *   (refresh, sync), status writes (setItemStatus, setProjectStatus, setLearningStatus,
 *   setLearningItemStatus), text edits — optimistic, revert on failure, resolve true/false —
 *   (updateProjectFields(projectId, {name?, description?}), updateItemFields(projectId, itemId,
 *   {name?, summary?, notes?, description?, items?}), updateLearningFields(pathId, {name?,
 *   description?}), updateLearningItemFields(pathId, itemId, {name?, summary?, notes?,
 *   description?})), structure edits — server-authoritative, pending key pendingKeys.structure —
 *   (addItem(projectId, {parentId, name, id?, status?, summary?, position?}) -> new id | null,
 *   moveItem(projectId, itemId, {parentId?, position}), addLearningItem(pathId, {parentId, name, id?,
 *   status?, summary?, position?}) -> new id | null (pending key pendingKeys.learningStructure),
 *   moveLearningItem(pathId, itemId, position),
 *   deleteItem(projectId, itemId),
 *   setParent(projectId, {parent, under} | null)), suggestions inbox — the row leaves the inbox
 *   optimistically, pending key pendingKeys.suggestion — (keepSuggestion(projectId, suggestionId)
 *   -> new item id | null, dismissSuggestion(projectId, suggestionId)), bin — server-authoritative,
 *   pending keys pendingKeys.binDelete / pendingKeys.binEntry — (deleteProject(projectId) /
 *   deleteLearningPath(pathId) -> BinMove | null (a page showing it goes Home),
 *   restoreFromBin(kind, entry) -> {kind, id} | null (409 while the id is active),
 *   purgeFromBin(kind, entry)), dismissError, optimisticWrite.
 *   Failures set `lastError` ({message, detail?, status?, seq}); `detail` is the server's reason.
 * - Statuses: ITEM_STATUSES (phases/components), LEARNING_ITEM_STATUSES (topics/subtopics, any depth),
 *   ENTITY_STATUSES (projects/learning paths), STATUS_LABELS.
 * - Derive (pure helpers): getProjectGroups, getGroupChildren, indexProjectComponents,
 *   countDescendants, locateProjectItem, getDependencies, getDependents, findItemStatus,
 *   withItemStatus, findLearningItem, withLearningItemStatus, indexLearningSubtopics,
 *   countLearningDescendants, getLearningDependencies, getLearningDependents, buildParentIndex, buildChildIndex,
 *   childProjectsAt, isChildProject, isListedProject, ROOT_SLOT, projectUsesPhases,
 *   isNewDiscoveredProject, getItemShortDescription, sortByName, sortByRecent, matchesQuery, filterByQuery,
 *   getRelatedLearning, getRelatedProjects, getComponentDetailItems, getRepoUrl, getLearningSubtopicItems,
 *   projectTree, learningTree, PROJECT_NODE_PREFIX, parseProjectNodeId, mapProjectItem,
 *   mapLearningItem, locateItemPlacement, applyTextFields, readTextFields, changedTextFields, subtreeIds.
 * - Bin (pure helpers): binOf, binDaysLeft, binRetentionDays, binImpact, binKindLabel, binEntryId,
 *   DEFAULT_BIN_RETENTION_DAYS; the view has `bin` (newest first) and `binRetentionDays`.
 * - API (rarely needed by a look): api.* functions, statusUrls, fieldUrls, structureUrls, learningStructureUrls,
 *   suggestionUrls, binUrls, ApiError.
 */
export type { Project, Phase, Component, ProjectRepo, Suggestion } from "../types/project";
export type { LearningPath, Topic, Subtopic } from "../types/learning";

export * from "./statuses";
export * from "./derive";
export * from "./today";
export * from "./bin";
export {
  createWorkbench,
  selectView,
  initialState,
  pendingKeys,
  indexProjects,
  componentIndexOf,
  learningIndexOf,
  binEntryId,
  type BinMove,
  type BinRestore,
  type Route,
  type Selection,
  type ExpandKind,
  type ExpandState,
  type WorkbenchError,
  type WorkbenchState,
  type WorkbenchView,
  type WorkbenchActions,
  type WorkbenchStore,
  type OptimisticWrite,
  type CreateWorkbenchOptions,
  type ProjectIndexes,
  type ProjectFields,
  type ProjectItemFields,
  type LearningFields,
  type LearningItemFields,
  type AddItemInput,
  type AddLearningItemInput,
  type MoveTarget,
  type ParentLink,
} from "./store";
export {
  WorkbenchProvider,
  useWorkbench,
  useWorkbenchStore,
  type Workbench,
  type WorkbenchProviderProps,
} from "./react";
export * as api from "./api";
export {
  statusUrls,
  fieldUrls,
  structureUrls,
  learningStructureUrls,
  suggestionUrls,
  todayUrl,
  todayEnabledUrl,
  todayBody,
  binUrls,
  clashUrl,
  ApiError,
  type BinEntry,
  type BuildProgress,
  type Clash,
  type BinKind,
  type SnapshotData,
  type SyncStatus,
  type WriteResult,
  type WorkbenchApi,
} from "./api";
