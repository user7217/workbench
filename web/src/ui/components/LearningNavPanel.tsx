/**
 * Panel A of the learning workspace: the tree of learning paths, their topics and subtopics
 * (nested to any depth, like a project's components in ProjectNavPanel).
 */
import { useWorkbench, type Subtopic, type Topic } from "@workbench-core";
import { MAX_NAV_WIDTH, MIN_NAV_WIDTH } from "../layoutPrefs";
import { useLook } from "../lookState";
import { KindBadge, PhaseNumberBadge, StatusNodeGlyph } from "./status";
import { revealId } from "../revealSelection";

/** Left tree: a subtopic row, then (when open) its nested subtopics. Mirrors TreeComp. */
function TreeSub({
  pathId,
  topic,
  sub,
  depth,
  isSelectedPath,
}: {
  pathId: string;
  topic: Topic;
  sub: Subtopic;
  depth: number;
  isSelectedPath: boolean;
}) {
  const { selection, isExpanded: expandedIn, setExpanded, selectLearningPath } = useWorkbench();
  const isActive = isSelectedPath && selection.subtopicId === sub.id;
  const nested = sub.subtopics || [];
  const open = expandedIn("nestedSubtopics", sub.id);
  return (
    <>
      <div
        className={`tree-comp-row ${isActive ? "active" : ""}`}
        data-testid={`nav-tree-subtopic-${sub.id}`}
        data-reveal-id={revealId(pathId, sub.id)}
        style={depth > 0 ? { paddingLeft: 10 + depth * 14 } : undefined}
        onClick={(e) => {
          e.stopPropagation();
          selectLearningPath(pathId, topic.id, sub.id);
        }}
      >
        {nested.length > 0 ? (
          <button
            type="button"
            className="tree-chevron-btn xs"
            data-testid={`nav-tree-nested-toggle-${sub.id}`}
            aria-expanded={open}
            aria-label={open ? "Collapse nested parts" : "Expand nested parts"}
            onClick={(e) => {
              e.stopPropagation();
              setExpanded("nestedSubtopics", sub.id, !open);
            }}
          >
            {open ? "⌄" : "›"}
          </button>
        ) : (
          <span className="tree-branch-tick">└</span>
        )}
        <StatusNodeGlyph status={sub.status} />
        <span className="tree-comp-name" title={sub.name}>
          {sub.name}
        </span>
        {!open && nested.length > 0 && (
          <span className="tree-nested-count" title={`${nested.length} nested parts`}>
            {nested.length}
          </span>
        )}
      </div>
      {open &&
        nested.map((s) => (
          <TreeSub
            key={s.id}
            pathId={pathId}
            topic={topic}
            sub={s}
            depth={depth + 1}
            isSelectedPath={isSelectedPath}
          />
        ))}
    </>
  );
}

// PANEL A: Learning Navigation (Left)
export function LearningNavPanel() {
  const {
    selection,
    isExpanded: expandedIn,
    setExpanded,
    recentLearning,
    selectLearningPath,
    activeLearningPath: activeLp,
    activeTopic,
  } = useWorkbench();
  const { panelWidths, mobilePanel } = useLook();
  const selectedSubtopicId = selection.subtopicId;
  const activePathId = activeLp?.id || "";

  return (
    <section
      className={`workspace-panel panel-a-nav ${mobilePanel === "nav" ? "resp-active" : ""}`}
      style={{
        width: panelWidths.navWidth,
        minWidth: MIN_NAV_WIDTH,
        maxWidth: MAX_NAV_WIDTH,
      }}
      data-testid="learning-panel-nav"
    >
      <div className="panel-sticky-header">
        <span className="panel-header-title">Learning Paths</span>
      </div>

      <div className="panel-independent-scroll">
        {recentLearning.map((lp) => {
          const isSelected = lp.id === activePathId;
          const isExpanded = expandedIn("learningPaths", lp.id, isSelected);
          const lpTopics = lp.topics || [];

          return (
            <div key={lp.id} className={`tree-project-block ${isSelected ? "selected" : ""}`}>
              <div
                className={`tree-project-row ${isSelected ? "active" : ""}`}
                data-testid={`learning-card-${lp.id}`}
                onClick={() => selectLearningPath(lp.id)}
              >
                <button
                  type="button"
                  className="tree-chevron-btn"
                  onClick={(e) => {
                    e.stopPropagation();
                    setExpanded("learningPaths", lp.id, !isExpanded);
                  }}
                >
                  {lpTopics.length > 0 ? (isExpanded ? "⌄" : "›") : "·"}
                </button>
                <KindBadge status={lp.status || "active"} isLearning={true} size={22} />
                <span className="tree-project-name" title={lp.name}>
                  {lp.name}
                </span>
              </div>

              {isExpanded && lpTopics.length > 0 && (
                <div className="tree-phases-children">
                  {lpTopics.map((top, idx) => {
                    const isTopActive = isSelected && activeTopic?.id === top.id;
                    const isTopExpanded = expandedIn("topics", top.id, isTopActive);
                    const subs = top.subtopics || [];

                    return (
                      <div key={top.id} className="tree-phase-group">
                        <div
                          className={`tree-phase-row ${
                            isTopActive && !selectedSubtopicId ? "active" : ""
                          }`}
                          data-reveal-id={revealId(lp.id, top.id)}
                          onClick={(e) => {
                            e.stopPropagation();
                            selectLearningPath(lp.id, top.id, null);
                          }}
                        >
                          <button
                            type="button"
                            className="tree-chevron-btn sm"
                            onClick={(e) => {
                              e.stopPropagation();
                              setExpanded("topics", top.id, !isTopExpanded);
                            }}
                          >
                            {subs.length > 0 ? (isTopExpanded ? "⌄" : "›") : "·"}
                          </button>
                          {/* A learning path is always worked through in order, like a phased project */}
                          <PhaseNumberBadge index={idx} status={top.status} size={18} />
                          <span className="tree-phase-name" title={top.name}>
                            {top.name}
                          </span>
                          <StatusNodeGlyph status={top.status} />
                        </div>

                        {isTopExpanded && subs.length > 0 && (
                          <div className="tree-comp-children">
                            {subs.map((sub) => (
                              <TreeSub
                                key={sub.id}
                                pathId={lp.id}
                                topic={top}
                                sub={sub}
                                depth={0}
                                isSelectedPath={isSelected}
                              />
                            ))}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </section>
  );
}
