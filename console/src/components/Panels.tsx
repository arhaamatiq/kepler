import type { AuditCheck, AuditRow, Fleet, PlanChange, SatelliteState } from "../types";
import { clock } from "../time";

function Bar({ value }: { value: number | null }) {
  if (value === null) return <span className="muted">n/a</span>;
  const level = value < 0.15 ? "low" : value < 0.4 ? "mid" : "high";
  return (
    <span className="bar" title={`${Math.round(value * 100)}% of this orbit's budget unused`}>
      <span className={`bar-fill ${level}`} style={{ width: `${Math.round(value * 100)}%` }} />
    </span>
  );
}

// Readiness of every satellite: can it work, how much budget is left in the
// current orbit, and when it is next needed.
export function FleetTable({ fleet, focus, onFocus }: { fleet: Fleet | null; focus: string | null; onFocus: (id: string) => void }) {
  if (!fleet) return <div className="empty">loading fleet</div>;
  const order = { outage: 0, derated: 1, nominal: 2 };
  const rows = [...fleet.satellites].sort(
    (a, b) => order[a.state] - order[b.state] || b.observations_ahead - a.observations_ahead,
  );
  const count = (state: SatelliteState["state"]) => fleet.satellites.filter((s) => s.state === state).length;
  return (
    <>
      <div className="summary">
        <span><b>{count("nominal")}</b> nominal</span>
        <span className="derated"><b>{count("derated")}</b> derated</span>
        <span className="outage"><b>{count("outage")}</b> out</span>
      </div>
      <div className="scroll">
        <table>
          <thead>
            <tr><th>satellite</th><th>state</th><th>power</th><th>storage</th><th className="num">ahead</th><th className="num">next obs</th></tr>
          </thead>
          <tbody>
            {rows.map((s) => (
              <tr key={s.satellite} className={`${s.state} ${focus === s.satellite ? "selected" : ""}`} onClick={() => onFocus(s.satellite)}>
                <td className="mono">{s.satellite}</td>
                <td><span className={`pill ${s.state}`}>{s.state}</span></td>
                <td><Bar value={s.power_margin} /></td>
                <td><Bar value={s.storage_margin} /></td>
                <td className="num mono">{s.observations_ahead}</td>
                <td className="num mono">{s.next_observation_s === null ? "none" : clock(s.next_observation_s)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

const KIND_LABEL: Record<string, string> = {
  outage: "OUTAGE", urgent: "URGENT", cloud: "CLOUD", degradation: "DERATE", priority: "PRIORITY",
};

// Every disruption that changed the plan, newest first.
export function Feed({ changes, selected, onSelect }: { changes: PlanChange[]; selected: PlanChange | null; onSelect: (c: PlanChange) => void }) {
  if (changes.length === 0) return <div className="empty">no disruptions yet</div>;
  return (
    <div className="scroll">
      {[...changes].reverse().map((c) => {
        const delta = c.objective_after - c.objective_before;
        return (
          <button key={c.version} className={`feed-row ${selected?.version === c.version ? "selected" : ""}`} onClick={() => onSelect(c)}>
            <span className={`tag ${c.kind}`}>{KIND_LABEL[c.kind] ?? c.kind}</span>
            <span className="feed-text">{c.event}</span>
            <span className="mono muted">{clock(c.time_s)}</span>
            <span className="mono muted">v{c.version}</span>
            <span className={`mono ${delta >= 0 ? "good" : "bad"}`}>{delta >= 0 ? "+" : ""}{delta.toFixed(0)}</span>
          </button>
        );
      })}
    </div>
  );
}

function slot(s: { satellite: string; start_s: number } | null) {
  return s ? <><span className="mono">{s.satellite}</span> <span className="mono muted">{clock(s.start_s)}</span></> : <span className="muted">unscheduled</span>;
}

// What one disruption did to the plan: value before and after, and each
// observation that moved, with the reason the solver gave.
export function PlanDiff({ change }: { change: PlanChange | null }) {
  if (!change) return <div className="empty">select a disruption to see what it changed</div>;
  const count = (kind: string) => change.changes.filter((c) => c.kind === kind).length;
  const latency = Date.parse(change.committed_at) - Date.parse(change.received_at);
  return (
    <>
      <div className="summary wrap">
        <span>value after event <b className="mono">{change.objective_before.toFixed(0)}</b></span>
        <span>after repair <b className="mono good">{change.objective_after.toFixed(0)}</b></span>
        <span>solver <b className="mono">{change.solver_ms.toFixed(1)} ms</b></span>
        <span>committed in <b className="mono">{latency} ms</b></span>
      </div>
      <div className="summary">
        <span className="scheduled"><b>{count("scheduled")}</b> scheduled</span>
        <span className="moved"><b>{count("moved")}</b> moved</span>
        <span className="dropped"><b>{count("dropped")}</b> dropped</span>
      </div>
      <div className="scroll">
        {change.changes.map((c) => (
          <div key={c.task} className="diff-row">
            <span className={`dot ${c.kind}`} />
            <span className="mono diff-task">{c.task}</span>
            <span className="diff-move">{slot(c.before)} <span className="muted">to</span> {slot(c.after)}</span>
            <span className="diff-reason">{c.reason}</span>
          </div>
        ))}
      </div>
    </>
  );
}

function short(base64: string): string {
  const bytes = atob(base64);
  let hex = "";
  for (let i = 0; i < 6; i++) hex += bytes.charCodeAt(i).toString(16).padStart(2, "0");
  return hex;
}

// The hash-chained log: one entry per handled event, each bound to the one before.
export function AuditTrail({ rows, check }: { rows: AuditRow[]; check: AuditCheck | null }) {
  return (
    <>
      <div className="summary">
        <span><b>{rows.length}</b> entries</span>
        {check && (
          <span className={check.intact ? "good" : "bad"}>
            {check.intact ? "chain verified" : `chain broken: ${check.error}`}
          </span>
        )}
      </div>
      <div className="scroll">
        {[...rows].reverse().map((r) => (
          <div key={r.seq} className="audit-row">
            <span className="mono muted">#{r.seq}</span>
            <span className={`pill ${r.entry.outcome}`}>{r.entry.outcome}</span>
            <span className="feed-text">{r.entry.description ?? r.entry.reason ?? r.entry.kind}</span>
            <span className="mono hash" title="hash of this entry, covering the previous entry's hash">{short(r.hash)}</span>
          </div>
        ))}
      </div>
    </>
  );
}
