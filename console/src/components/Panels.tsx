import type { AuditCheck, AuditRow, Fleet, PlanChange, SatelliteState } from "../types";
import { signed, whole } from "../format";
import { clock } from "../time";
import { Check } from "./Icons";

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
  const order = { outage: 0, derated: 1, nominal: 2 };
  const rows = [...(fleet?.satellites ?? [])].sort(
    (a, b) => order[a.state] - order[b.state] || b.observations_ahead - a.observations_ahead,
  );
  const count = (state: SatelliteState["state"]) => rows.filter((s) => s.state === state).length;
  return (
    <>
      <div className="panel-head">
        <h2>Fleet readiness</h2>
        {fleet && (
          <div className="counts">
            <span><i className="sw nominal" /><b>{count("nominal")}</b> nominal</span>
            <span><i className="sw derated" /><b>{count("derated")}</b> derated</span>
            <span><i className="sw outage" /><b>{count("outage")}</b> out</span>
          </div>
        )}
      </div>
      {!fleet ? <div className="empty">Loading fleet</div> : (
        <div className="scroll">
          <table>
            <thead>
              <tr><th>Satellite</th><th>State</th><th>Power</th><th>Storage</th><th className="num">Ahead</th><th className="num">Next obs</th></tr>
            </thead>
            <tbody>
              {rows.map((s) => (
                <tr key={s.satellite} className={`${s.state} ${focus === s.satellite ? "selected" : ""}`} onClick={() => onFocus(s.satellite)}>
                  <td className="mono">{s.satellite}</td>
                  <td><span className={`state ${s.state}`}><i className={`sw ${s.state}`} />{s.state}</span></td>
                  <td><Bar value={s.power_margin} /></td>
                  <td><Bar value={s.storage_margin} /></td>
                  <td className="num mono">{s.observations_ahead}</td>
                  <td className="num mono">{s.next_observation_s === null ? <span className="muted">none</span> : clock(s.next_observation_s)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}

const KIND_LABEL: Record<string, string> = { degradation: "derate" };

// Every disruption that changed the plan, newest first.
export function Feed({ changes, selected, onSelect }: { changes: PlanChange[]; selected: PlanChange | null; onSelect: (c: PlanChange) => void }) {
  return (
    <>
      <div className="panel-head">
        <h2>Disruptions</h2>
        {changes.length > 0 && <div className="counts"><span><b>{changes.length}</b> handled</span></div>}
      </div>
      {changes.length === 0 ? <div className="empty">No disruptions yet</div> : (
        <div className="scroll">
          {[...changes].reverse().map((c) => {
            const delta = c.objective_after - c.objective_before;
            return (
              <button key={c.version} className={`feed-row ${selected?.version === c.version ? "selected" : ""}`} onClick={() => onSelect(c)}>
                <span className={`chip ${c.kind}`}>{KIND_LABEL[c.kind] ?? c.kind}</span>
                <span className="feed-text" title={c.event}>{c.event}</span>
                <span className="mono muted">{clock(c.time_s)}</span>
                <span className="mono muted">v{c.version}</span>
                <span className={`mono delta ${delta >= 0 ? "good" : "bad"}`}>{signed(delta)}</span>
              </button>
            );
          })}
        </div>
      )}
    </>
  );
}

function slot(s: { satellite: string; start_s: number } | null) {
  return s ? <><span className="mono">{s.satellite}</span> <span className="mono muted">{clock(s.start_s)}</span></> : <span className="muted">unscheduled</span>;
}

// What one disruption did to the plan: value before and after, and each
// observation that moved, with the reason the solver gave.
export function PlanDiff({ change }: { change: PlanChange | null }) {
  if (!change) return <div className="empty">Select a disruption to see what it changed</div>;
  const count = (kind: string) => change.changes.filter((c) => c.kind === kind).length;
  const latency = Date.parse(change.committed_at) - Date.parse(change.received_at);
  const delta = change.objective_after - change.objective_before;
  return (
    <>
      <div className="metrics">
        <div className="metric" title="planned value once the event had taken effect, before repair">
          <span>After event</span><div><b className="mono">{whole(change.objective_before)}</b></div>
        </div>
        <div className="metric" title="planned value of the repaired plan">
          <span>After repair</span>
          <div><b className="mono">{whole(change.objective_after)}</b><small className={`mono ${delta >= 0 ? "good" : "bad"}`}>{signed(delta)}</small></div>
        </div>
        <div className="metric"><span>Solver</span><div><b className="mono">{change.solver_ms.toFixed(1)}</b><small>ms</small></div></div>
        <div className="metric"><span>Committed in</span><div><b className="mono">{whole(latency)}</b><small>ms</small></div></div>
      </div>
      <div className="counts row">
        <span><i className="sw scheduled" /><b>{count("scheduled")}</b> scheduled</span>
        <span><i className="sw moved" /><b>{count("moved")}</b> moved</span>
        <span><i className="sw dropped" /><b>{count("dropped")}</b> dropped</span>
      </div>
      <div className="scroll">
        {change.changes.map((c) => (
          <div key={c.task} className="diff-row">
            <i className={`sw ${c.kind}`} title={c.kind} />
            <span className="mono">{c.task}</span>
            <span className="diff-move">{slot(c.before)}<span className="arrow">→</span>{slot(c.after)}</span>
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
      <div className="counts row">
        <span><b>{rows.length}</b> entries</span>
        {check && (check.intact
          ? <span className="verified good"><Check />Chain verified</span>
          : <span className="verified bad">Chain broken: {check.error}</span>)}
      </div>
      <div className="scroll">
        {[...rows].reverse().map((r) => (
          <div key={r.seq} className="audit-row">
            <span className="mono muted">#{r.seq}</span>
            <span className={`chip ${r.entry.outcome}`}>{r.entry.outcome}</span>
            <span className="feed-text">{r.entry.description ?? r.entry.reason ?? r.entry.kind}</span>
            <span className="mono hash" title="hash of this entry, covering the previous entry's hash">{short(r.hash)}</span>
          </div>
        ))}
      </div>
    </>
  );
}
