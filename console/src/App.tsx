import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, subscribe } from "./api";
import { Assistant } from "./components/Assistant";
import { Globe } from "./components/Globe";
import { AuditTrail, Feed, FleetTable, PlanDiff } from "./components/Panels";
import { clock, percentile, utc } from "./time";
import type { AuditCheck, AuditRow, Disruption, Fleet, Plan, PlanChange, Scenario } from "./types";

const ORBIT_S = 5700;
const SPEEDS = [1, 60, 300, 900];

export function App() {
  const [scenario, setScenario] = useState<Scenario | null>(null);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [fleet, setFleet] = useState<Fleet | null>(null);
  const [changes, setChanges] = useState<PlanChange[]>([]);
  const [audit, setAudit] = useState<AuditRow[]>([]);
  const [check, setCheck] = useState<AuditCheck | null>(null);
  const [selected, setSelected] = useState<PlanChange | null>(null);
  const [focus, setFocus] = useState<string | null>(null);
  const [live, setLive] = useState(false);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(60);
  const [seconds, setSeconds] = useState(0);
  const [tab, setTab] = useState<"diff" | "audit" | "assistant">("diff");
  const [assistant, setAssistant] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [ages, setAges] = useState<number[]>([]); // ms from commit to arrival here
  const id = scenario?.id;

  // Everything the plan-dependent panels show is re-read after each change.
  const refresh = useCallback(async (scenarioId: string) => {
    const [nextPlan, nextFleet, nextAudit, nextCheck] = await Promise.all([
      api.plan(scenarioId), api.fleet(scenarioId), api.audit(scenarioId), api.verifyAudit(scenarioId),
    ]);
    setPlan(nextPlan);
    setFleet(nextFleet);
    setAudit(nextAudit);
    setCheck(nextCheck);
  }, []);

  useEffect(() => {
    (async () => {
      const [first] = await api.scenarios();
      const [loaded, history] = await Promise.all([api.scenario(first.id), api.changes(first.id)]);
      setScenario(loaded);
      setChanges(history);
      setAssistant((await api.assistant()).enabled);
      await refresh(first.id);
    })().catch((err) => setNotice(String(err)));
  }, [refresh]);

  const latest = useRef(0);
  latest.current = changes.length ? changes[changes.length - 1].version : 0;
  useEffect(() => {
    if (!id) return;
    return subscribe(
      id,
      latest.current,
      (change) => {
        setAges((prev) => [...prev.slice(-199), Date.now() - Date.parse(change.committed_at)]);
        setChanges((prev) => (prev.some((c) => c.version === change.version) ? prev : [...prev, change]));
        setSelected(change);
        // Stay in the conversation if that is where the operator is working.
        setTab((current) => (current === "assistant" ? current : "diff"));
        void refresh(id);
      },
      setLive,
    );
  }, [id, refresh]);

  const onTick = useCallback((s: number) => setSeconds((prev) => (Math.abs(prev - s) >= 1 ? s : prev)), []);

  const send = useCallback(
    async (event: Disruption) => {
      if (!id) return;
      try {
        await api.disrupt(id, event);
        setNotice(null);
      } catch (err) {
        setNotice(String(err));
      }
    },
    [id],
  );

  // Events may not predate the plan's clock, so they are stamped with
  // whichever is later: the globe's time or the last event's.
  const now = Math.max(Math.floor(seconds), plan?.now_s ?? 0);
  const nextUrgent = useMemo(() => {
    if (!scenario || !plan) return null;
    return scenario.tasks.find((t) => t.urgent_pool && !(t.id in plan.urgent_revealed) && t.windows > 0)?.id ?? null;
  }, [scenario, plan]);
  const target = focus ?? fleet?.satellites.find((s) => s.state === "nominal" && s.observations_ahead > 0)?.satellite ?? null;

  if (!scenario || !plan) {
    return <div className="loading">{notice ?? "connecting to Kepler"}</div>;
  }
  const age = percentile(ages, 0.95);
  return (
    <div className="app">
      <header>
        <div className="brand">KEPLER<span>{scenario.satellites.length} satellites, {scenario.tasks.length} targets</span></div>
        <div className="stat"><label>mission clock</label><b className="mono">{clock(seconds)}</b><small className="mono">{utc(scenario.epoch, seconds)}</small></div>
        <div className="stat"><label>plan</label><b className="mono">v{plan.version}</b><small>{plan.assignments.length} observations</small></div>
        <div className="stat"><label>planned value</label><b className="mono">{plan.objective.toFixed(0)}</b></div>
        <div className="stat"><label>stream</label><b className={live ? "good" : "bad"}>{live ? "live" : "reconnecting"}</b>
          <small className="mono">{age === null ? "no changes yet" : `data age p95 ${age} ms`}</small></div>
        <div className="controls">
          <button onClick={() => setPlaying((p) => !p)}>{playing ? "pause" : "play"}</button>
          {SPEEDS.map((s) => (
            <button key={s} className={s === speed ? "on" : ""} onClick={() => setSpeed(s)}>{s}x</button>
          ))}
        </div>
      </header>

      <main>
        <section className="stage">
          <Globe scenario={scenario} plan={plan} fleet={fleet} selected={selected} focus={focus}
            playing={playing} speed={speed} onTick={onTick} />
          <div className="actions">
            <span className="mono muted">inject at {clock(now)}</span>
            <button disabled={!target} onClick={() => target && send({ type: "outage", time_s: now, satellites: [target], until_s: Math.min(scenario.horizon_s, now + ORBIT_S) })}>
              outage, one orbit{target ? `: ${target}` : ""}
            </button>
            <button disabled={!target} onClick={() => target && send({ type: "outage", time_s: now, satellites: [target] })}>
              lose satellite
            </button>
            <button disabled={!target} onClick={() => target && send({ type: "degradation", time_s: now, satellite: target, factor: 0.5 })}>
              derate to 50%
            </button>
            <button className="urgent" disabled={!nextUrgent} onClick={() => nextUrgent && send({ type: "urgent", time_s: now, tasks: [nextUrgent] })}>
              urgent request
            </button>
            {notice && <span className="bad">{notice}</span>}
          </div>
          <div className="legend">
            <span><i className="sw nominal" />satellite</span>
            <span><i className="sw outage" />out of service</span>
            <span><i className="sw planned" />planned target</span>
            <span><i className="sw urgent" />urgent</span>
            <span><i className="sw beam" />observing now</span>
          </div>
        </section>

        <aside>
          <div className="panel fleet">
            <h2>Fleet readiness</h2>
            <FleetTable fleet={fleet} focus={focus} onFocus={setFocus} />
          </div>
          <div className="panel feed">
            <h2>Disruptions</h2>
            <Feed changes={changes} selected={selected} onSelect={(c) => { setSelected(c); setTab("diff"); }} />
          </div>
          <div className="panel detail">
            <h2>
              <button className={tab === "diff" ? "on" : ""} onClick={() => setTab("diff")}>Plan change{selected ? ` v${selected.version}` : ""}</button>
              <button className={tab === "audit" ? "on" : ""} onClick={() => setTab("audit")}>Audit trail</button>
              {assistant && <button className={tab === "assistant" ? "on" : ""} onClick={() => setTab("assistant")}>Assistant</button>}
            </h2>
            {tab === "diff" && <PlanDiff change={selected} />}
            {tab === "audit" && <AuditTrail rows={audit} check={check} />}
            {/* Kept mounted so the conversation survives a look at the other tabs. */}
            {assistant && <div className="tab-body" hidden={tab !== "assistant"}><Assistant scenario={scenario.id} version={plan.version} /></div>}
          </div>
        </aside>
      </main>
    </div>
  );
}
