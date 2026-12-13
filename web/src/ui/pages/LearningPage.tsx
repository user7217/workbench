/**
 * The learning workspace ("learning" / "learning-path" routes): navigation tree, the selected
 * path's contents (the study-item inspector sits under the selected row), and the curriculum map
 * with its context panel.
 */
import { useWorkbench, pendingKeys } from "@workbench-core";
import { AddItemInline } from "../components/Editing";
import { LearningHeader } from "../components/LearningHeader";
import { LearningNavPanel } from "../components/LearningNavPanel";
import { LearningTopicList } from "../components/LearningTopicList";
import { LearningVisualPanel } from "../components/LearningVisualPanel";
import { PanelResizer } from "../components/PanelResizer";
import { PanelTabs } from "../components/PanelTabs";
import { MAX_CONTENTS_WIDTH, MIN_CONTENTS_WIDTH } from "../layoutPrefs";
import { useLook } from "../lookState";
import { useRevealSelection } from "../revealSelection";

// Learning Workspace — Three Coordinated Resizable Panels + Adjustable Context Panel
export function LearningPage() {
  const {
    activeLearningPath: activeLp,
    activeLearningItem,
    selection,
    isPending,
    addLearningItem,
    selectLearningPath,
  } = useWorkbench();
  const { panelWidths, mobilePanel } = useLook();
  useRevealSelection(activeLp?.id, selection.subtopicId ?? selection.topicId, mobilePanel);

  return (
    <div className="three-panel-workspace" data-testid="learning-three-panel-workspace">
      <PanelTabs />

      <LearningNavPanel />

      {/* Draggable Divider 1 */}
      <PanelResizer which="left" label="Resize navigation and content panels" />

      {/* PANEL B: Selected Topic / Subtopic Contents & Status Controls (Centre) */}
      <section
        className={`workspace-panel panel-b-contents ${
          mobilePanel === "contents" ? "resp-active" : ""
        }`}
        style={{
          width: panelWidths.contentsWidth,
          minWidth: MIN_CONTENTS_WIDTH,
          maxWidth: MAX_CONTENTS_WIDTH,
        }}
        data-testid="learning-panel-contents"
      >
        <div className="panel-sticky-header">
          <span className="panel-header-title">
            {activeLearningItem
              ? `Study · ${activeLearningItem.name}`
              : activeLp?.name || "Topic Contents"}
          </span>
        </div>

        {activeLp ? (
          <div className="panel-independent-scroll" data-testid={`learning-page-${activeLp.id}`}>
            <LearningHeader learningPath={activeLp} />

            <LearningTopicList learningPath={activeLp} />
            <AddItemInline
              testId="add-topic"
              label="Add topic"
              placeholder="Topic name"
              busy={isPending(pendingKeys.learningStructure(activeLp.id))}
              className="add-phase"
              onAdd={async (name) => {
                const id = await addLearningItem(activeLp.id, { parentId: null, name });
                if (id) selectLearningPath(activeLp.id, id, null);
                return id !== null;
              }}
            />
          </div>
        ) : (
          <div className="empty-pane-card">Select a learning path.</div>
        )}
      </section>

      {/* Draggable Divider 2 */}
      <PanelResizer which="right" label="Resize content and diagram panels" />

      <LearningVisualPanel />
    </div>
  );
}
