/**
 * Calendar details ("Properties") of a project or learning path that is on the calendar: when its
 * study blocks happen, plus an optional location and description. The time is required.
 * They are written to its upcoming events, and read back from the calendar after a change there.
 */
import { useEffect, useRef, useState } from "react";
import type { CalendarProperties } from "@workbench-core";
import { Dialog } from "./Editing";

const DAYS = [
  ["mon", "Mon"],
  ["tue", "Tue"],
  ["wed", "Wed"],
  ["thu", "Thu"],
  ["fri", "Fri"],
  ["sat", "Sat"],
  ["sun", "Sun"],
] as const;

const two = (n: number) => String(n).padStart(2, "0");

/** A date as the date input writes it (the computer's own day, not UTC). */
function isoDate(d: Date): string {
  return `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}`;
}

const today = () => isoDate(new Date());

/** How far ahead a date may be (kept in step with MAX_YEARS_AHEAD in calendar_choices.py). */
const YEARS_AHEAD = 5;

function latest(): string {
  const d = new Date();
  d.setFullYear(d.getFullYear() + YEARS_AHEAD);
  return isoDate(d);
}

/** A short line for a header: "2 Dec · 18:30–20:00 · Mon Wed" */
export function describeSchedule(p: CalendarProperties): string {
  const [y, m, d] = p.date.split("-").map(Number);
  const day = new Date(y, m - 1, d).toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
  });
  const days = p.days.map((x) => x.charAt(0).toUpperCase() + x.slice(1)).join(" ");
  return [day, `${p.start}–${p.end}`, days].filter(Boolean).join(" · ");
}

/** Every quarter of an hour of the day, "00:00" to "23:45" */
const SLOTS = Array.from(
  { length: 96 },
  (_, i) => `${two(Math.floor(i / 4))}:${two((i % 4) * 15)}`,
);

/** What is typed so far as "HH:MM", or null if the next key would make an hour or minute too big. */
function typedTime(raw: string): string | null {
  const digits = raw.replace(/\D/g, "").slice(0, 4);
  if (digits.length >= 2 && Number(digits.slice(0, 2)) > 23) return null;
  if (digits.length >= 3 && Number(digits[2]) > 5) return null;
  return digits.length > 2 ? `${digits.slice(0, 2)}:${digits.slice(2)}` : digits;
}

/** "9" -> "09:00", "930" -> "09:30"; anything not yet a whole time is left as it is. */
function finishedTime(text: string): string {
  const digits = text.replace(/\D/g, "");
  if (digits.length === 0 || digits.length === 4) return text;
  if (digits.length <= 2) return `${digits.padStart(2, "0")}:00`;
  return `${digits.padStart(2, "0").slice(0, 2)}:${digits.slice(2).padEnd(2, "0")}`.replace(
    /^(\d)(\d):(\d)(\d)$/,
    "$1$2:$3$4",
  );
}

/**
 * A time on the 24-hour clock, typed as HH:MM or picked from a list of quarter hours that opens
 * when the box is clicked. Hours are 00-23 and minutes 00-59: a key that would break that is
 * ignored. `after` hides the times that are not later than it (for an end). Reports "HH:MM", or
 * "" until the time is complete.
 */
function TimeField({
  label,
  testId,
  value,
  after,
  onChange,
}: {
  label: string;
  testId: string;
  value: string;
  after?: string;
  onChange: (value: string) => void;
}) {
  const [text, setText] = useState(value);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const list = useRef<HTMLDivElement>(null);
  const options = after ? SLOTS.filter((t) => t > after) : SLOTS;
  const complete = (t: string) => (/^\d\d:\d\d$/.test(t) ? t : "");

  const choose = (time: string) => {
    setText(time);
    onChange(time);
    setOpen(false);
  };

  // Show the chosen time (or mid-morning, when there is none) in the middle of the list when it
  // opens; what is current is read through a ref so that typing does not scroll it again
  const current = useRef({ text, options });
  current.current = { text, options };
  useEffect(() => {
    if (!open || !list.current) return;
    const { text: now, options: shown } = current.current;
    const at = Math.max(shown.indexOf(now) >= 0 ? shown.indexOf(now) : shown.indexOf("09:00"), 0);
    const row = list.current.children[at] as HTMLElement | undefined;
    if (row) list.current.scrollTop = row.offsetTop - list.current.clientHeight / 2;
  }, [open]);

  return (
    <label className="calendar-time">
      <span>{label}</span>
      <input
        className="edit-input"
        inputMode="numeric"
        autoComplete="off"
        placeholder="HH:MM"
        maxLength={5}
        role="combobox"
        aria-expanded={open}
        aria-label={`${label} (24-hour time)`}
        data-testid={testId}
        value={text}
        onFocus={() => setOpen(true)}
        onClick={() => setOpen(true)}
        onChange={(e) => {
          const next = typedTime(e.target.value);
          if (next === null) return;
          setText(next);
          setActive(-1);
          onChange(complete(next));
        }}
        onBlur={(e) => {
          const done = finishedTime(e.currentTarget.value);
          setText(done);
          onChange(complete(done));
          setOpen(false);
        }}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown" || e.key === "ArrowUp") {
            e.preventDefault();
            setOpen(true);
            const step = e.key === "ArrowDown" ? 1 : -1;
            const next = Math.min(Math.max(active + step, 0), options.length - 1);
            setActive(next);
            list.current?.children[next]?.scrollIntoView({ block: "nearest" });
          } else if (e.key === "Enter" && open && active >= 0) {
            e.preventDefault();
            choose(options[active]);
          }
        }}
      />
      {open && (
        <div className="calendar-time-list" role="listbox" ref={list}>
          {options.map((time, i) => (
            <button
              key={time}
              type="button"
              role="option"
              tabIndex={-1}
              aria-selected={time === text}
              className={i === active ? "is-active" : undefined}
              data-testid={`${testId}-option-${time}`}
              // Choosing must not take focus from the box first, or the list would close unused
              onMouseDown={(e) => {
                e.preventDefault();
                choose(time);
              }}
            >
              {time}
            </button>
          ))}
        </div>
      )}
    </label>
  );
}

export function CalendarPropertiesDialog({
  subject,
  initial,
  saveLabel,
  onSave,
  onClose,
}: {
  subject: string;
  initial?: CalendarProperties;
  saveLabel: string;
  onSave: (properties: CalendarProperties) => void;
  onClose: () => void;
}) {
  // The date input is not controlled: React resetting a half-typed date to "" would wipe it
  const [date, setDate] = useState(initial?.date ?? today());
  const [start, setStart] = useState(initial?.start ?? "");
  const [end, setEnd] = useState(initial?.end ?? "");
  const [days, setDays] = useState<string[]>(initial?.days ?? []);
  const [location, setLocation] = useState(initial?.location ?? "");
  const [description, setDescription] = useState(initial?.description ?? "");
  // A date already saved stays allowed even once it is past; a new one starts from today
  const earliest = initial && initial.date < today() ? initial.date : today();
  const farthest = latest();
  const dateOk = date >= earliest && date <= farthest;
  const valid = dateOk && start !== "" && end !== "" && end > start;

  return (
    <Dialog
      title={`Properties of “${subject}”`}
      testId="calendar-properties-dialog"
      onClose={onClose}
      footer={
        <>
          <button type="button" className="edit-btn" onClick={onClose}>
            Cancel
          </button>
          <button
            type="button"
            className="edit-btn primary"
            data-testid="save-calendar-properties"
            disabled={!valid}
            onClick={() => onSave({ date, start, end, days, location, description })}
          >
            {saveLabel}
          </button>
        </>
      }
    >
      <div className="calendar-props">
        <label>
          <span>Date</span>
          <input
            type="date"
            className="edit-input"
            data-testid="calendar-date"
            min={earliest}
            max={farthest}
            defaultValue={date}
            onChange={(e) => setDate(e.target.value)}
          />
        </label>
        {date !== "" && !dateOk && (
          <p className="dialog-error">
            Pick a date from {earliest} to {farthest}.
          </p>
        )}
        <div className="calendar-props-row">
          <TimeField label="Starts" testId="calendar-start" value={start} onChange={setStart} />
          <TimeField
            label="Ends"
            testId="calendar-end"
            value={end}
            after={start}
            onChange={setEnd}
          />
        </div>
        {start !== "" && end !== "" && end <= start && (
          <p className="dialog-error">The end must be after the start.</p>
        )}
        <fieldset className="calendar-props-days">
          <legend>Repeat on</legend>
          {DAYS.map(([key, label]) => (
            <button
              key={key}
              type="button"
              aria-pressed={days.includes(key)}
              className="calendar-day"
              onClick={() =>
                setDays((d) => (d.includes(key) ? d.filter((x) => x !== key) : [...d, key]))
              }
            >
              {label}
            </button>
          ))}
        </fieldset>
        <label>
          <span>Location</span>
          <input
            type="text"
            className="edit-input"
            data-testid="calendar-location"
            placeholder="Optional"
            maxLength={200}
            value={location}
            onChange={(e) => setLocation(e.target.value)}
          />
        </label>
        <label>
          <span>Description</span>
          <textarea
            className="edit-input multiline"
            data-testid="calendar-description"
            placeholder="Optional"
            maxLength={1000}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
          />
        </label>
        <p className="dialog-text muted">
          Time, location and description are applied to upcoming events Claude created for it. The
          date and days are what Claude uses when you ask it to schedule. If you change an event in
          your calendar, the change shows here after the next sync.
        </p>
      </div>
    </Dialog>
  );
}
