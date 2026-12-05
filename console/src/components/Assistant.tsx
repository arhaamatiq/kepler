import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api";
import { signed } from "../format";
import { clock } from "../time";
import type { AgentCall, Proposal, Turn } from "../types";
import { Send } from "./Icons";

interface Entry extends Turn {
  calls?: AgentCall[];
  failed?: boolean;
}

const TOOL_LABEL: Record<string, string> = {
  get_fleet_state: "read fleet state",
  get_plan_change: "read plan change",
  propose_priority_change: "propose priority",
  propose_urgent_task: "propose urgent",
};

function slot(s: { satellite: string; start_s: number } | null) {
  return s ? `${s.satellite} ${clock(s.start_s)}` : "unscheduled";
}

// One proposal: what the assistant asked for, what the solver says it would
// do to the plan, and the two buttons only a person can press.
function ProposalCard({ proposal, note, onDecide }: {
  proposal: Proposal;
  note?: string;
  onDecide: (id: string, action: "confirm" | "reject") => void;
}) {
  const delta = proposal.objective_after - proposal.objective_before;
  const count = (kind: string) => proposal.changes.filter((c) => c.kind === kind).length;
  const decided = proposal.status[0].toUpperCase() + proposal.status.slice(1);
  return (
    <div className={`proposal ${proposal.status}`}>
      <div className="proposal-head">
        <span className={`chip ${proposal.status}`}>{proposal.status}</span>
        <span className="mono muted">against v{proposal.base_version}</span>
      </div>
      <div className="proposal-summary">{proposal.summary}</div>
      {proposal.reason && <div className="proposal-reason">{proposal.reason}</div>}
      <div className="counts">
        <span>Planned value <b className={delta >= 0 ? "good" : "bad"}>{signed(delta, 1)}</b></span>
        <span><i className="sw scheduled" /><b>{count("scheduled")}</b> scheduled</span>
        <span><i className="sw moved" /><b>{count("moved")}</b> moved</span>
        <span><i className="sw dropped" /><b>{count("dropped")}</b> dropped</span>
      </div>
      {proposal.changes.slice(0, 6).map((c) => (
        <div key={c.task} className="diff-row">
          <i className={`sw ${c.kind}`} title={c.kind} />
          <span className="mono">{c.task}</span>
          <span className="diff-move mono">{slot(c.before)}<span className="arrow">→</span>{slot(c.after)}</span>
          <span className="diff-reason">{c.reason}</span>
        </div>
      ))}
      {proposal.changes.length > 6 && <div className="proposal-more">and {proposal.changes.length - 6} more</div>}
      {proposal.changes.length === 0 && <div className="proposal-more">No observation would move</div>}
      {note && <div className="proposal-note">{note}</div>}
      {proposal.status === "pending" ? (
        <div className="proposal-actions">
          <button className="btn primary" onClick={() => onDecide(proposal.id, "confirm")}>Confirm</button>
          <button className="btn" onClick={() => onDecide(proposal.id, "reject")}>Reject</button>
          <span className="muted">proposed by {proposal.proposed_by}</span>
        </div>
      ) : (
        <div className="proposal-actions muted">{decided}{proposal.decided_by ? ` by ${proposal.decided_by}` : ""}</div>
      )}
    </div>
  );
}

// The operator's assistant. It can read the fleet and the plan and file
// proposals; it cannot apply them. Everything it did to answer is listed
// under its reply.
export function Assistant({ scenario, version }: { scenario: string; version: number }) {
  const [entries, setEntries] = useState<Entry[]>([]);
  const [proposals, setProposals] = useState<Record<string, Proposal>>({});
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const end = useRef<HTMLDivElement>(null);

  const reload = useCallback(async () => {
    const list = await api.proposals(scenario);
    setProposals(Object.fromEntries(list.map((p) => [p.id, p])));
  }, [scenario]);

  // A confirmed proposal shows up as a new plan version; re-read then too.
  useEffect(() => { void reload().catch(() => undefined); }, [reload, version]);
  useEffect(() => { end.current?.scrollIntoView({ block: "end" }); }, [entries, busy]);

  const ask = async () => {
    const text = draft.trim();
    if (!text || busy) return;
    const history = [...entries.filter((e) => !e.failed), { role: "user" as const, text }];
    setEntries((prev) => [...prev, { role: "user", text }]);
    setDraft("");
    setBusy(true);
    try {
      const reply = await api.ask(scenario, history.map(({ role, text: t }) => ({ role, text: t })));
      setEntries((prev) => [...prev, { role: "assistant", text: reply.text, calls: reply.calls }]);
      if (reply.calls.some((c) => c.proposal_id)) await reload();
    } catch (err) {
      setEntries((prev) => [...prev, { role: "assistant", text: String(err), failed: true }]);
    } finally {
      setBusy(false);
    }
  };

  const decide = async (id: string, action: "confirm" | "reject") => {
    try {
      const result = await api.decide(id, action);
      setProposals((prev) => ({ ...prev, [id]: result.proposal }));
      setNotes((prev) => ({
        ...prev,
        [id]: result.moved ? "The plan changed after this was previewed. This is what it would do now; confirm again to apply it." : "",
      }));
    } catch (err) {
      setNotes((prev) => ({ ...prev, [id]: String(err) }));
      void reload().catch(() => undefined);
    }
  };

  const shown = new Set(entries.flatMap((e) => (e.calls ?? []).map((c) => c.proposal_id)));
  const earlier = Object.values(proposals).filter((p) => p.status === "pending" && !shown.has(p.id));
  return (
    <div className="chat">
      <div className="scroll thread">
        {earlier.map((p) => <ProposalCard key={p.id} proposal={p} note={notes[p.id]} onDecide={decide} />)}
        {entries.length === 0 && earlier.length === 0 && (
          <div className="empty">
            Ask about the fleet or a plan change, or ask for a priority change or an urgent request.
            Nothing the assistant proposes takes effect until you confirm it here.
          </div>
        )}
        {entries.map((entry, i) => (
          <div key={i} className={`turn ${entry.role} ${entry.failed ? "failed" : ""}`}>
            <div className="turn-text">{entry.text}</div>
            {entry.calls && entry.calls.length > 0 && (
              <div className="calls">
                {entry.calls.map((c, j) => (
                  <span key={j} className={`call ${c.outcome}`} title={c.outcome === "ok" ? JSON.stringify(c.input) : c.output}>
                    {TOOL_LABEL[c.tool] ?? c.tool}{c.outcome === "blocked" ? ": blocked by policy" : c.outcome === "error" ? ": refused" : ""}
                  </span>
                ))}
              </div>
            )}
            {(entry.calls ?? []).map((c) => c.proposal_id && proposals[c.proposal_id] && (
              <ProposalCard key={c.proposal_id} proposal={proposals[c.proposal_id]} note={notes[c.proposal_id]} onDecide={decide} />
            ))}
          </div>
        ))}
        {busy && <div className="turn assistant pending" role="status" aria-label="working"><i /><i /><i /></div>}
        <div ref={end} />
      </div>
      <form className="ask" onSubmit={(e) => { e.preventDefault(); void ask(); }}>
        <input value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="Why did M0412 move?  Raise M0031 to priority 9." disabled={busy} />
        <button type="submit" aria-label="send" disabled={busy || !draft.trim()}><Send /></button>
      </form>
    </div>
  );
}
