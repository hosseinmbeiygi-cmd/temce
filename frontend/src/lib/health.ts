export type HealthStatus = "ok" | "degraded" | "down";

export interface FullHealthCheck {
  status: string;
  latency_ms: number;
  detail: string;
  total_gb?: number;
  used_gb?: number;
  free_gb?: number;
  used_pct?: number;
}

export interface FullHealthPayload {
  status: string;
  timestamp: string;
  service?: string;
  version?: string;
  checks: Record<string, FullHealthCheck>;
}

export interface HealthData {
  status: HealthStatus;
  timestamp: string;
  service: string;
  version: string;
  checks: Record<string, FullHealthCheck & { status: HealthStatus }>;
  summary: {
    total: number;
    ok: number;
    degraded: number;
    down: number;
    degraded_services: string[];
    down_services: string[];
  };
}

function normalizeStatus(status: string): HealthStatus {
  if (status === "ok") return "ok";
  if (status === "degraded" || status === "unavailable") return "degraded";
  return "down";
}

export function normalizeHealthData(payload: FullHealthPayload): HealthData {
  const checks = Object.fromEntries(
    Object.entries(payload.checks).map(([name, check]) => [name, { ...check, status: normalizeStatus(check.status) }]),
  ) as HealthData["checks"];
  const entries = Object.entries(checks);
  const ok = entries.filter(([, check]) => check.status === "ok").length;
  const degraded = entries.filter(([, check]) => check.status === "degraded").length;
  const down = entries.filter(([, check]) => check.status === "down").length;

  return {
    status: normalizeStatus(payload.status),
    timestamp: payload.timestamp,
    service: payload.service ?? "iran-market-platform",
    version: payload.version ?? "unknown",
    checks,
    summary: {
      total: entries.length,
      ok,
      degraded,
      down,
      degraded_services: entries.filter(([, check]) => check.status === "degraded").map(([name]) => name),
      down_services: entries.filter(([, check]) => check.status === "down").map(([name]) => name),
    },
  };
}
