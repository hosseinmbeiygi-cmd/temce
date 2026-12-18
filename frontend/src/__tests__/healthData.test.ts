import { describe, expect, it } from "vitest";
import { normalizeHealthData } from "@/lib/health";

describe("normalizeHealthData", () => {
  it("maps the live full-health envelope into the health page contract", () => {
    const result = normalizeHealthData({
      status: "degraded",
      timestamp: "2026-12-05T10:00:00Z",
      checks: {
        database: { status: "ok", latency_ms: 3, detail: "PostgreSQL connected" },
        redis: { status: "ok", latency_ms: 1, detail: "Redis connected" },
        brsapi: { status: "error", latency_ms: 734, detail: "DB-only mode" },
      },
    });

    expect(result.service).toBe("iran-market-platform");
    expect(result.version).toBe("unknown");
    expect(result.summary).toEqual({
      total: 3,
      ok: 2,
      degraded: 0,
      down: 1,
      degraded_services: [],
      down_services: ["brsapi"],
    });
    expect(result.checks.brsapi.status).toBe("down");
  });
});
