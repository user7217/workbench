/**
 * Component cards of the project workspace: the centre list's card (CentreComp) and the context
 * panel's card (ContextComp), each with its "N parts" toggle, level-3 detail rows on demand, child
 * projects and (when open) nested components. NestedToggle and DetailRows are shared with the
 * learning workspace's subtopic cards (LearningSubtopicCards).
 */
import {
  useWorkbench,
  getItemShortDescription,
  type ExpandKind,
  type Phase,
  type Component,
  type DetailItem,
} from "@workbench-core";
import { useLook } from "../lookState";
import { ChildProjectRows } from "./ChildProjects";
import { ItemStatusMenu } from "./ItemStatusMenu";
import { ComponentInspector } from "./Inspector";
import { StatusNodeGlyph } from "./status";
import { revealId } from "../revealSelection";

/**
 * Collapsible "N parts" toggle for an item's nested parts (a component's components, or a learning
 * subtopic's subtopics); its open state lives in the `kind` expand set.
 */
export function NestedToggle({
  id,
  name,
  count: n,
  kind,
  testId,
}: {
  id: string;
  name: string;
  count: number;
  kind: ExpandKind;
  testId: string;
}) {
  const { isExpanded: expandedIn, setExpanded } = useWorkbench();
  if (n === 0) return null;
  const open = expandedIn(kind, id);
  return (
    <button
      type="button"
      className={`nested-toggle-btn ${open ? "open" : ""}`}
      data-testid={testId}
      aria-expanded={open}
      aria-label={open ? `Hide nested parts of ${name}` : `Show nested parts of ${name}`}
      onClick={(e) => {
        e.stopPropagation();
        setExpanded(kind, id, !open);
      }}
    >
      <span className="nested-toggle-caret" aria-hidden="true">
        {open ? "⌄" : "›"}
      </span>
      {n} {n === 1 ? "part" : "parts"}
    </button>
  );
}

/**
 * Level-3 detail rows (items, notes, dependencies, links, takeaways) of a component or learning
 * subtopic. A dependency row (one with `targetId`) opens its target through `onOpen`.
 */
export function DetailRows({
  items,
  testId,
  withLinks = false,
  onOpen,
}: {
  items: DetailItem[];
  testId?: string;
  withLinks?: boolean;
  onOpen?: (item: DetailItem) => void;
}) {
  return (
    <div className="tier-3-items-list" data-testid={testId}>
      {items.map((item) => (
        <div
          key={item.id}
          className={`tier-3-item-row ${item.targetId && onOpen ? "clickable" : ""}`}
          onClick={(e) => {
            if (item.targetId && onOpen) {
              e.stopPropagation();
              onOpen(item);
            }
          }}
        >
          <span className="tier-3-branch-line">└</span>
          <StatusNodeGlyph status={item.status} />
          <span className="tier-3-item-kind">{item.kindLabel}:</span>
          {withLinks && item.url ? (
            <a
              href={item.url}
              target="_blank"
              rel="noopener noreferrer"
              className="tier-3-item-text"
              onClick={(e) => e.stopPropagation()}
            >
              {item.text} ↗
            </a>
          ) : (
            <span className="tier-3-item-text">{item.text}</span>
          )}
        </div>
      ))}
    </div>
  );
}

/** Centre pane: one component card, its child projects, and (when open) its nested components. */
export function CentreComp({
  projectId,
  ph,
  comp,
  depth,
}: {
  projectId: string;
  ph: Phase;
  comp: Component;
  depth: number;
}) {
  const wb = useWorkbench();
  const { selection, activeProject, isExpanded: expandedIn, selectProject } = wb;
  const { expandedSubtopicItems, setExpandedSubtopicItems } = useLook();
  const isCompSelected = selection.componentId === comp.id;
  const isItemsOpen = !!expandedSubtopicItems[comp.id];
  const childItems = wb.componentDetails(activeProject!, comp);
  const shortDesc = getItemShortDescription(comp);
  const nested = comp.components || [];
  const nestedOpen = expandedIn("nestedComponents", comp.id);
  const openTarget = (item: DetailItem) => {
    if (item.targetComp)
      selectProject(projectId, item.targetComp.phase.id, item.targetComp.comp.id);
  };

  return (
    <div
      className={`tier-2-subtopic-group ${isCompSelected ? "selected" : ""} ${depth > 0 ? "nested" : ""}`}
      data-testid={`component-row-${comp.id}`}
      data-reveal-id={revealId(projectId, comp.id)}
    >
      <div
        className="tier-2-subtopic-header"
        onClick={() => selectProject(projectId, ph.id, comp.id)}
      >
        <div className="tier-2-header-left">
          <ItemStatusMenu projectId={projectId} item={comp} />
          <div className="tier-2-text-col">
            <span className="tier-2-subtopic-title">{comp.name}</span>
            {shortDesc && <p className="tier-2-subtopic-desc">{shortDesc}</p>}
          </div>
        </div>
        <div className="tier-2-header-actions">
          <NestedToggle
            id={comp.id}
            name={comp.name}
            count={nested.length}
            kind="nestedComponents"
            testId={`nested-toggle-${comp.id}`}
          />
          {childItems.length > 0 && (
            <button
              type="button"
              className="tree-chevron-btn sm"
              data-testid={`subtopic-expand-${comp.id}`}
              aria-label={isItemsOpen ? "Hide subtopic items" : "Show subtopic items"}
              title={isItemsOpen ? "Hide items" : "Show related items"}
              onClick={(e) => {
                e.stopPropagation();
                setExpandedSubtopicItems((prev) => ({ ...prev, [comp.id]: !isItemsOpen }));
              }}
            >
              {isItemsOpen ? "⌄" : "›"}
            </button>
          )}
        </div>
      </div>

      {isCompSelected && <ComponentInspector project={activeProject!} />}

      {/* LEVEL 3: Individual Items shown only when explicitly requested */}
      {isItemsOpen && childItems.length > 0 && (
        <DetailRows items={childItems} withLinks={true} onOpen={openTarget} />
      )}

      <ChildProjectRows parentId={projectId} slotId={comp.id} />

      {nestedOpen && nested.length > 0 && (
        <div className="nested-comp-children" data-testid={`nested-children-${comp.id}`}>
          {nested.map((c) => (
            <CentreComp key={c.id} projectId={projectId} ph={ph} comp={c} depth={depth + 1} />
          ))}
        </div>
      )}
    </div>
  );
}

/** Right context pane: same structure as the centre list, with its own test ids. */
export function ContextComp({
  projectId,
  ph,
  comp,
  depth,
}: {
  projectId: string;
  ph: Phase;
  comp: Component;
  depth: number;
}) {
  const wb = useWorkbench();
  const { selection, activeProject, isExpanded: expandedIn, selectProject } = wb;
  const { expandedContextSubtopics, setExpandedContextSubtopics } = useLook();
  const isSubSelected = selection.componentId === comp.id;
  const isExpanded = !!expandedContextSubtopics[comp.id];
  const items = wb.componentDetails(activeProject!, comp);
  const shortDesc = getItemShortDescription(comp);
  const nested = comp.components || [];
  const nestedOpen = expandedIn("nestedComponents", comp.id);
  const openTarget = (item: DetailItem) => {
    if (item.targetComp)
      selectProject(projectId, item.targetComp.phase.id, item.targetComp.comp.id);
  };

  return (
    <div
      className={`tier-2-subtopic-group ${isSubSelected ? "selected" : ""} ${depth > 0 ? "nested" : ""}`}
    >
      <div
        className={`tier-2-subtopic-header ${isSubSelected ? "selected" : ""}`}
        data-testid={`visual-context-subtopic-${comp.id}`}
        onClick={() => selectProject(projectId, ph.id, comp.id)}
      >
        <div className="tier-2-header-left">
          <ItemStatusMenu projectId={projectId} item={comp} testIdPrefix="context-" />
          <div className="tier-2-text-col">
            <span className="tier-2-subtopic-title">{comp.name}</span>
            {shortDesc && <p className="tier-2-subtopic-desc">{shortDesc}</p>}
          </div>
        </div>
        <div className="tier-2-header-actions">
          <NestedToggle
            id={comp.id}
            name={comp.name}
            count={nested.length}
            kind="nestedComponents"
            testId={`context-nested-toggle-${comp.id}`}
          />
          {items.length > 0 && (
            <button
              type="button"
              className="tree-chevron-btn sm"
              data-testid={`visual-context-expand-${comp.id}`}
              aria-label={isExpanded ? "Collapse subtopic items" : "Expand subtopic items"}
              onClick={(e) => {
                e.stopPropagation();
                setExpandedContextSubtopics((prev) => ({ ...prev, [comp.id]: !isExpanded }));
              }}
            >
              {isExpanded ? "⌄" : "›"}
            </button>
          )}
        </div>
      </div>

      {isExpanded && items.length > 0 && (
        <DetailRows items={items} testId={`visual-context-items-${comp.id}`} onOpen={openTarget} />
      )}

      <ChildProjectRows parentId={projectId} slotId={comp.id} testIdPrefix="visual-context-" />

      {nestedOpen && nested.length > 0 && (
        <div className="nested-comp-children">
          {nested.map((c) => (
            <ContextComp key={c.id} projectId={projectId} ph={ph} comp={c} depth={depth + 1} />
          ))}
        </div>
      )}
    </div>
  );
}
