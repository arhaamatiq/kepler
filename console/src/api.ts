import type { AuditCheck, AuditRow, Disruption, Fleet, Plan, PlanChange, Scenario } from "./types";

async function get<T>(path: string): Promise<T> {
  const response = await fetch(path);
  if (!response.ok) throw new Error(`${path}: ${response.status}`);
  return response.json() as Promise<T>;
}

export const api = {
  scenarios: () => get<{ id: string; version: number }[]>("/v1/scenarios"),
  scenario: (id: string) => get<Scenario>(`/v1/scenarios/${id}`),
  plan: (id: string) => get<Plan>(`/v1/scenarios/${id}/plan`),
  fleet: (id: string) => get<Fleet>(`/v1/scenarios/${id}/fleet`),
  changes: (id: string, after = 0) => get<PlanChange[]>(`/v1/scenarios/${id}/changes?after=${after}&limit=1000`),
  audit: (id: string) => get<AuditRow[]>(`/v1/scenarios/${id}/audit?limit=2000`),
  verifyAudit: (id: string) => get<AuditCheck>(`/v1/scenarios/${id}/audit/verify`),

  // The key makes a retry of the same click the same event on the server.
  async disrupt(id: string, event: Disruption): Promise<string> {
    const response = await fetch(`/v1/scenarios/${id}/disruptions`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": crypto.randomUUID() },
      body: JSON.stringify(event),
    });
    const body = await response.json();
    if (!response.ok) throw new Error(body.error ?? `request failed: ${response.status}`);
    return body.event_id as string;
  },
};

// Plan changes pushed by the server. EventSource reconnects on its own and
// sends Last-Event-ID, so the server replays whatever was missed.
export function subscribe(
  id: string,
  after: number,
  onChange: (change: PlanChange) => void,
  onStatus: (live: boolean) => void,
): () => void {
  const source = new EventSource(`/v1/scenarios/${id}/stream?after=${after}`);
  source.addEventListener("plan", (message) => onChange(JSON.parse((message as MessageEvent).data)));
  source.onopen = () => onStatus(true);
  source.onerror = () => onStatus(false);
  return () => source.close();
}
