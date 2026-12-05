import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, subscribe } from "./api";
import { Assistant } from "./components/Assistant";
import { Globe } from "./components/Globe";
import { Mark, Pause, Play } from "./components/Icons";
import { AuditTrail, Feed, FleetTable, PlanDiff } from "./components/Panels";
import { whole } from "./format";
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
    return <div className="loading"><Mark /><span>{notice ?? "Connecting to Kepler"}</span></div>;
  }
  const age = percentile(ages, 0.95);
  return (
    <div className="app">
      <header>
        <div className="brand">
          <Mark />
          <div><b>KEPLER</b><span>{whole(scenario.satellites.length)} satellites · {whole(scenario.tasks.length)} targets</span></div>
        </div>
        <div className="stat"><span>Mission clock</span>
          <div><b className="mono">{clock(seconds)}</b><small className="mono">{utc(scenario.epoch, seconds)}</small></div></div>
        <div className="stat"><span>Plan</span>
          <div><b className="mono">v{plan.version}</b><small>{whole(plan.assignments.length)} observations</small></div></div>
        <div className="stat"><span>Planned value</span>
          <div><b className="mono">{whole(plan.objective)}</b></div></div>
        <div className="stat"><span>Stream</span>
          <div><b className={live ? "good" : "bad"}><i className="pulse" />{live ? "Live" : "Reconnecting"}</b>
            <small>{age === null ? "no changes yet" : `data age p95 ${age} ms`}</small></div></div>
        <div className="controls">
          <button className="transport" aria-label={playing ? "pause" : "play"} onClick={() => setPlaying((p) => !p)}>
            {playing ? <Pause /> : <Play />}
          </button>
          <div className="segmented" role="group" aria-label="playback speed">
            {SPEEDS.map((s) => (
              <button key={s} className={s === speed ? "on" : ""} aria-pressed={s === speed} onClick={() => setSpeed(s)}>{s}×</button>
            ))}
          </div>
        </div>
      </header>

      <main>
        <section className="stage">
          <Globe scenario={scenario} plan={plan} fleet={fleet} selected={selected} focus={focus}
            playing={playing} speed={speed} onTick={onTick} />
          <div className="legend glass">
            <span><i className="sw satellite" />Satellite</span>
            <span><i className="sw derated" />Derated</span>
            <span><i className="sw outage" />Out of service</span>
            <span><i className="sw planned" />Planned target</span>
            <span><i className="sw urgent" />Urgent</span>
            <span><i className="sw beam" />Observing now</span>
          </div>
          <div className="dock">
            {notice && <div className="notice">{notice}</div>}
            <div className="actions glass">
              <div className="field"><span>Inject at</span><b className="mono">{clock(now)}</b></div>
              <i className="rule" />
              <div className="field"><span>Satellite</span><b className="mono">{target ?? "none"}</b></div>
              <div className="buttons">
                <button className="btn" disabled={!target} onClick={() => target && send({ type: "outage", time_s: now, satellites: [target], until_s: Math.min(scenario.horizon_s, now + ORBIT_S) })}>
                  Outage, one orbit
                </button>
                <button className="btn" disabled={!target} onClick={() => target && send({ type: "outage", time_s: now, satellites: [target] })}>
                  Lose satellite
                </button>
                <button className="btn" disabled={!target} onClick={() => target && send({ type: "degradation", time_s: now, satellite: target, factor: 0.5 })}>
                  Derate to 50%
                </button>
              </div>
              <i className="rule" />
              <button className="btn" disabled={!nextUrgent} onClick={() => nextUrgent && send({ type: "urgent", time_s: now, tasks: [nextUrgent] })}>
                <i className="sw urgent" />Urgent request
              </button>
            </div>
          </div>
        </section>

        <aside>
          <section className="panel">
            <FleetTable fleet={fleet} focus={focus} onFocus={setFocus} />
          </section>
          <section className="panel">
            <Feed changes={changes} selected={selected} onSelect={(c) => { setSelected(c); setTab("diff"); }} />
          </section>
          <section className="panel">
            <div className="panel-head">
              <div className="tabs">
                <button className={tab === "diff" ? "on" : ""} onClick={() => setTab("diff")}>
                  Plan change{selected && <> <span className="mono">v{selected.version}</span></>}
                </button>
                <button className={tab === "audit" ? "on" : ""} onClick={() => setTab("audit")}>Audit trail</button>
                {assistant && <button className={tab === "assistant" ? "on" : ""} onClick={() => setTab("assistant")}>Assistant</button>}
              </div>
            </div>
            {tab === "diff" && <PlanDiff change={selected} />}
            {tab === "audit" && <AuditTrail rows={audit} check={check} />}
            {/* Kept mounted so the conversation survives a look at the other tabs. */}
            {assistant && <div className="tab-body" hidden={tab !== "assistant"}><Assistant scenario={scenario.id} version={plan.version} /></div>}
          </section>
        </aside>
      </main>
    </div>
  );
}
