import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const { apiGet, apiPost } = vi.hoisted(() => ({
  apiGet: vi.fn(),
  apiPost: vi.fn(() => Promise.resolve({ success: true })),
}));

vi.mock("@/lib/api", () => ({ apiGet, apiPost }));
vi.mock("next/dynamic", () => ({ default: () => () => <div data-testid="area-chart" /> }));

import { SyncAllButton } from "@/app/admin/page";

describe("admin sync-all feedback", () => {
  it("reports the aggregate result after all sync requests finish", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <SyncAllButton />
      </QueryClientProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: /Sync All/ }));

    await waitFor(() => expect(screen.getByText(/موفق/)).toBeInTheDocument());
    expect(apiPost).toHaveBeenCalled();
  });
});
