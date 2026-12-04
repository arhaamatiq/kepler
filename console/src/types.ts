// Shapes of the backend's JSON. Field names follow the wire format.

export interface Satellite {
  id: string;
  agile: boolean;
}

export interface Task {
  id: string;
  latitude: number;
  longitude: number;
  priority: number;
  duration_s: number;
  urgent_pool: boolean;
  windows: number;
}

export interface Scenario {
  id: string;
  epoch: string;
  horizon_s: number;
  satellites: Satellite[];
  tasks: Task[];
}

export interface Assignment {
  task: string;
  satellite: string;
  start_s: number;
  end_s: number;
  priority: number;
  urgent: boolean;
}

export interface Outage {
  satellite: string;
  from_s: number;
  until_s: number;
}

export interface Plan {
  scenario: string;
  version: number;
  now_s: number;
  objective: number;
  updated_at: string;
  assignments: Assignment[];
  outages: Outage[];
  urgent_revealed: Record<string, number>;
}

export interface SatelliteState {
  satellite: string;
  state: "nominal" | "derated" | "outage";
  outage_until_s: number | null;
  orbit: number;
  power_margin: number | null;
  storage_margin: number | null;
  observations_ahead: number;
  next_observation_s: number | null;
  next_pass_s: number | null;
}

export interface Fleet {
  version: number;
  now_s: number;
  satellites: SatelliteState[];
}

export interface Slot {
  satellite: string;
  start_s: number;
  end_s: number;
}

export interface Change {
  task: string;
  kind: "scheduled" | "moved" | "dropped";
  before: Slot | null;
  after: Slot | null;
  reason: string;
}

export interface PlanChange {
  scenario: string;
  version: number;
  base_version: number;
  event_id: string;
  event: string;
  kind: string;
  time_s: number;
  objective_before: number;
  objective_after: number;
  solver_ms: number;
  changes: Change[];
  received_at: string;
  committed_at: string;
}

export interface AuditRow {
  seq: number;
  event_id: string;
  entry: { outcome: string; kind: string; time_s: number; description?: string; reason?: string; version?: number };
  prev_hash: string;
  hash: string;
  recorded_at: string;
}

export interface AuditCheck {
  entries: number;
  intact: boolean;
  error?: string;
}

// A change the assistant asked for, waiting for (or past) a person's decision.
export interface Proposal {
  id: string;
  scenario: string;
  proposed_by: string;
  reason: string;
  base_version: number;
  summary: string;
  objective_before: number;
  objective_after: number;
  changes: Change[];
  status: "pending" | "confirmed" | "rejected" | "expired";
  decided_by?: string;
  created_at: string;
}

export interface AgentCall {
  tool: string;
  input: unknown;
  outcome: "ok" | "error" | "blocked";
  output: string;
  policy?: string;
  proposal_id?: string;
}

export interface AgentReply {
  text: string;
  calls: AgentCall[];
  stop: string;
}

export interface Turn {
  role: "user" | "assistant";
  text: string;
}

export type Disruption =
  | { type: "outage"; time_s: number; satellites: string[]; until_s?: number }
  | { type: "urgent"; time_s: number; tasks: string[] }
  | { type: "degradation"; time_s: number; satellite: string; factor: number };
