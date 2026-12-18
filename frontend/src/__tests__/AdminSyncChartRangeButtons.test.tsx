import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const { apiGet } = vi.hoisted(() => ({
  apiGet: vi.fn(() => Promise.resolve({ data: [] })),
}));

vi.mock("@/lib/api", () => ({ apiGet, apiPost: vi.fn() }));
vi.mock("next/dynamic", () => ({ default: () => () => <div data-testid="area-chart" /> }));

import { SyncChart } from "@/app/admin/page";

describe("admin freshness chart range controls", () => {
  it("labels every range button with its own time window", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <SyncChart />
      </QueryClientProvider>,
    );

    expect(await screen.findByRole("button", { name: "۲۴h" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "۴۸h" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "۷d" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "۳۰d" })).toBeInTheDocument();
  });
});
