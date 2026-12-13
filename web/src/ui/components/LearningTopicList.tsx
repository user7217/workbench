/**
 * The centre list of a learning path: each topic with its subtopic cards (nested to any depth,
 * like a project's components) and items on demand, "+ Add subtopic" and the topic's reorder.
 */
import {
  useWorkbench,
  getItemShortDescription,
  pendingKeys,
  type LearningPath,
} from "@workbench-core";
import { AddItemInline } from "./Editing";
import { LearningItemInspector } from "./Inspector";
import { LearningItemStatusMenu } from "./ItemStatusMenu";
import { LearningCentreSub } from "./LearningSubtopicCards";
import { revealId } from "../revealSelection";

// Concise Topics & Subtopics List
export function LearningTopicList({ learningPath: activeLp }: { learningPath: LearningPath }) {
  const wb = useWorkbench();
  const { selectLearningPath, activeTopic } = wb;
  const activePathId = activeLp.id;
  const topics = activeLp.topics || [];
  const orderBusy = wb.isPending(pendingKeys.learningStructure(activePathId));
  const moveTopic = (topicId: string, to: number) =>
    void wb.moveLearningItem(activePathId, topicId, to);

  return (
    <div className="centre-phases-stack">
      {topics.map((top, idx) => {
        const isActiveTop = activeTopic?.id === top.id;
        const subs = top.subtopics || [];
        const topDesc = getItemShortDescription(top);

        return (
          <div
            key={top.id}
            className={`tier-1-phase-section ${isActiveTop ? "active-phase-card" : ""}`}
            data-testid={`learning-topic-${top.id}`}
            data-reveal-id={revealId(activeLp.id, top.id)}
          >
            <div
              className="tier-1-phase-header"
              onClick={() => selectLearningPath(activeLp.id, top.id, null)}
            >
              <div className="tier-1-header-main">
                <div className="tier-1-kicker-row">
                  <span className="tier-1-kicker-badge">
                    TOPIC {String(idx + 1).padStart(2, "0")}
                  </span>
                  <LearningItemStatusMenu pathId={activeLp.id} item={top} />
                  <span className="tier-1-phase-title">{top.name}</span>
                </div>
                {topDesc && <span className="tier-1-phase-summary">{topDesc}</span>}
              </div>
            </div>

            {wb.activeLearningItem?.id === top.id && <LearningItemInspector />}

            {subs.length > 0 && (
              <div className="tier-2-subtopics-Indent">
                {subs.map((sub) => (
                  <LearningCentreSub
                    key={sub.id}
                    pathId={activePathId}
                    topic={top}
                    sub={sub}
                    depth={0}
                  />
                ))}
              </div>
            )}

            {/* The study order, as phases are reordered in a project */}
            <div className="phase-footer-row">
              <AddItemInline
                testId={`add-subtopic-${top.id}`}
                label="Add subtopic"
                placeholder="Subtopic name"
                busy={orderBusy}
                onAdd={async (name) => {
                  const id = await wb.addLearningItem(activePathId, { parentId: top.id, name });
                  if (id) selectLearningPath(activePathId, top.id, id);
                  return id !== null;
                }}
              />
              <div className="item-actions" onClick={(e) => e.stopPropagation()}>
                <button
                  type="button"
                  className="item-action-btn"
                  data-testid={`move-up-${top.id}`}
                  title="Move up"
                  aria-label={`Move ${top.name} up`}
                  disabled={orderBusy || idx === 0}
                  onClick={() => moveTopic(top.id, idx - 1)}
                >
                  ↑
                </button>
                <button
                  type="button"
                  className="item-action-btn"
                  data-testid={`move-down-${top.id}`}
                  title="Move down"
                  aria-label={`Move ${top.name} down`}
                  disabled={orderBusy || idx === topics.length - 1}
                  onClick={() => moveTopic(top.id, idx + 1)}
                >
                  ↓
                </button>
              </div>
            </div>
          </div>
        );
      })}
    </div>
  );
}
