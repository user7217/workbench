/**
 * "Add to calendar" in a project or learning path header. Only shown when the server has a
 * calendar set up. Turning it off asks first, because upcoming events get removed.
 */
import { useState } from "react";
import { useWorkbench, pendingKeys } from "@workbench-core";
import { Dialog } from "./Editing";
import { CalendarPropertiesDialog, describeSchedule } from "./CalendarProperties";

export function CalendarToggle({ id, subject }: { id: string; subject: string }) {
  const wb = useWorkbench();
  const [confirming, setConfirming] = useState(false);
  // "turn-on" asks for the time first (it is required); "edit" changes the details of one that is on
  const [properties, setProperties] = useState<"turn-on" | "edit" | null>(null);
  const on = wb.snapshot.calendar?.entries[id];
  if (on === undefined) return null;
  const busy = wb.isPending(pendingKeys.calendarEntry(id));
  const saved = wb.snapshot.calendar?.properties[id];
  const turnOn = () => (saved ? void wb.setCalendarEntry(id, true) : setProperties("turn-on"));

  return (
    <>
      <button
        type="button"
        role="switch"
        aria-checked={on}
        aria-label={`Add ${subject} to calendar`}
        className="calendar-toggle"
        data-testid={`calendar-toggle-${id}`}
        disabled={busy}
        onClick={() => (on ? setConfirming(true) : turnOn())}
      >
        <span>Add to calendar</span>
        <span className={on ? "settings-switch is-on" : "settings-switch"} aria-hidden="true">
          <span className="settings-switch-knob" />
        </span>
      </button>
      {on && (
        <button
          type="button"
          className="calendar-properties-btn"
          data-testid={`calendar-properties-${id}`}
          onClick={() => setProperties("edit")}
        >
          Properties
        </button>
      )}
      {on && saved && (
        <span className="calendar-when" data-testid={`calendar-when-${id}`}>
          {describeSchedule(saved)}
        </span>
      )}
      {properties && (
        <CalendarPropertiesDialog
          subject={subject}
          initial={saved}
          saveLabel={properties === "turn-on" ? "Add to calendar" : "Save"}
          onClose={() => setProperties(null)}
          onSave={(value) => {
            const turningOn = properties === "turn-on";
            setProperties(null);
            void wb.setCalendarProperties(id, value).then((ok) => {
              if (ok && turningOn) void wb.setCalendarEntry(id, true);
            });
          }}
        />
      )}
      {confirming && (
        <Dialog
          title={`Take “${subject}” off your calendar?`}
          testId="calendar-off-dialog"
          onClose={() => setConfirming(false)}
          footer={
            <>
              <button type="button" className="edit-btn" onClick={() => setConfirming(false)}>
                Cancel
              </button>
              <button
                type="button"
                className="edit-btn danger"
                data-testid="confirm-calendar-off"
                onClick={() => {
                  setConfirming(false);
                  void wb.setCalendarEntry(id, false);
                }}
              >
                Turn off
              </button>
            </>
          }
        >
          <p className="dialog-text">
            Upcoming study events that Claude created for it will be removed at the next calendar
            sync. Past events and events you added yourself stay.
          </p>
        </Dialog>
      )}
    </>
  );
}
