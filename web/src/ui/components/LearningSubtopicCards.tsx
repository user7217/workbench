/**
 * Subtopic cards of the learning workspace, the learning twins of CentreComp/ContextComp: the
 * centre list's card (LearningCentreSub) and the context panel's card (LearningContextSub), each
 * with its "N parts" toggle, study rows on demand (takeaways, prerequisites, used by) and (when
 * open) nested subtopics at any depth.
 */
import {
  useWorkbench,
  getItemShortDescription,
  type DetailItem,
  type Subtopic,
  type Topic,
} from "@workbench-core";
import { useLook } from "../lookState";
import { DetailRows, NestedToggle } from "./ComponentCards";
import { LearningItemInspector } from "./Inspector";
import { LearningItemStatusMenu } from "./ItemStatusMenu";
import { revealId } from "../revealSelection";

interface SubCardProps {
  pathId: string;
  topic: Topic;
  sub: Subtopic;
  depth: number;
}

/** Shared state of one subtopic card: selection, study rows, nested parts and their open state. */
function useSubCard({ pathId, sub }: SubCardProps) {
  const wb = useWorkbench();
  const nested = sub.subtopics || [];
  return {
    wb,
    isSelected: wb.selection.subtopicId === sub.id,
    rows: wb.subtopicDetails(pathId, sub),
    shortDesc: getItemShortDescription(sub),
    nested,
    nestedOpen: wb.isExpanded("nestedSubtopics", sub.id),
    openTarget: (item: DetailItem) => {
      if (item.targetId) wb.openLearningAt(pathId, item.targetId);
    },
  };
}

/** Centre pane: one subtopic card and (when open) its nested subtopics. */
export function LearningCentreSub(props: SubCardProps) {
  const { pathId, topic, sub, depth } = props;
  const { wb, isSelected, rows, shortDesc, nested, nestedOpen, openTarget } = useSubCard(props);
  const { expandedSubtopicItems, setExpandedSubtopicItems } = useLook();
  const isItemsOpen = !!expandedSubtopicItems[sub.id];

  return (
    <div
      className={`tier-2-subtopic-group ${isSelected ? "selected" : ""} ${depth > 0 ? "nested" : ""}`}
      data-testid={`learning-subtopic-${sub.id}`}
      data-reveal-id={revealId(pathId, sub.id)}
    >
      <div
        className="tier-2-subtopic-header"
        onClick={(e) => {
          e.stopPropagation();
          wb.selectLearningPath(pathId, topic.id, sub.id);
        }}
      >
        <div className="tier-2-header-left">
          <LearningItemStatusMenu pathId={pathId} item={sub} />
          <div className="tier-2-text-col">
            <span className="tier-2-subtopic-title">{sub.name}</span>
            {shortDesc && <p className="tier-2-subtopic-desc">{shortDesc}</p>}
          </div>
        </div>
        <div className="tier-2-header-actions">
          <NestedToggle
            id={sub.id}
            name={sub.name}
            count={nested.length}
            kind="nestedSubtopics"
            testId={`nested-toggle-${sub.id}`}
          />
          {rows.length > 0 && (
            <button
              type="button"
              className="tree-chevron-btn sm"
              data-testid={`subtopic-expand-${sub.id}`}
              aria-label={isItemsOpen ? "Hide subtopic items" : "Show subtopic items"}
              onClick={(e) => {
                e.stopPropagation();
                setExpandedSubtopicItems((prev) => ({ ...prev, [sub.id]: !isItemsOpen }));
              }}
            >
              {isItemsOpen ? "⌄" : "›"}
            </button>
          )}
        </div>
      </div>

      {wb.activeLearningItem?.id === sub.id && <LearningItemInspector />}

      {isItemsOpen && rows.length > 0 && <DetailRows items={rows} onOpen={openTarget} />}

      {nestedOpen && nested.length > 0 && (
        <div className="nested-comp-children" data-testid={`nested-children-${sub.id}`}>
          {nested.map((s) => (
            <LearningCentreSub key={s.id} pathId={pathId} topic={topic} sub={s} depth={depth + 1} />
          ))}
        </div>
      )}
    </div>
  );
}

/** Right context pane: same structure as the centre list, with its own test ids. */
export function LearningContextSub(props: SubCardProps) {
  const { pathId, topic, sub, depth } = props;
  const { wb, isSelected, rows, shortDesc, nested, nestedOpen, openTarget } = useSubCard(props);
  const { expandedContextSubtopics, setExpandedContextSubtopics } = useLook();
  const isExpanded = !!expandedContextSubtopics[sub.id];

  return (
    <div
      className={`tier-2-subtopic-group ${isSelected ? "selected" : ""} ${depth > 0 ? "nested" : ""}`}
    >
      <div
        className={`tier-2-subtopic-header ${isSelected ? "selected" : ""}`}
        data-testid={`visual-context-subtopic-${sub.id}`}
        onClick={() => wb.selectLearningPath(pathId, topic.id, sub.id)}
      >
        <div className="tier-2-header-left">
          <LearningItemStatusMenu pathId={pathId} item={sub} testIdPrefix="context-" />
          <div className="tier-2-text-col">
            <span className="tier-2-subtopic-title">{sub.name}</span>
            {shortDesc && <p className="tier-2-subtopic-desc">{shortDesc}</p>}
          </div>
        </div>
        <div className="tier-2-header-actions">
          <NestedToggle
            id={sub.id}
            name={sub.name}
            count={nested.length}
            kind="nestedSubtopics"
            testId={`context-nested-toggle-${sub.id}`}
          />
          {rows.length > 0 && (
            <button
              type="button"
              className="tree-chevron-btn sm"
              data-testid={`visual-context-expand-${sub.id}`}
              aria-label={isExpanded ? "Collapse subtopic items" : "Expand subtopic items"}
              onClick={(e) => {
                e.stopPropagation();
                setExpandedContextSubtopics((prev) => ({ ...prev, [sub.id]: !isExpanded }));
              }}
            >
              {isExpanded ? "⌄" : "›"}
            </button>
          )}
        </div>
      </div>

      {isExpanded && rows.length > 0 && (
        <DetailRows items={rows} testId={`visual-context-items-${sub.id}`} onOpen={openTarget} />
      )}

      {nestedOpen && nested.length > 0 && (
        <div className="nested-comp-children">
          {nested.map((s) => (
            <LearningContextSub
              key={s.id}
              pathId={pathId}
              topic={topic}
              sub={s}
              depth={depth + 1}
            />
          ))}
        </div>
      )}
    </div>
  );
}
