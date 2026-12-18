import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const { apiGet } = vi.hoisted(() => ({
  apiGet: vi.fn((path: string) => {
  if (path === "/tables") {
    return Promise.resolve({ data: { tables: [{ name: "quotes", row_count: 101 }] } });
  }
  const page = Number(new URL(path, "http://localhost").searchParams.get("page") ?? "1");
  return Promise.resolve({
    data: {
      table: "quotes",
      columns: [{ name: "symbol", type: "text" }],
      rows: [{ symbol: `page-${page}` }],
      total: 101,
      page,
      page_size: 50,
      total_pages: 3,
    },
  });
  }),
}));

vi.mock("@/lib/api", () => ({ apiGet, apiPost: vi.fn() }));
vi.mock("next/dynamic", () => ({ default: () => () => <div data-testid="area-chart" /> }));

import { TablesTab } from "@/app/admin/page";

function renderTables() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <TablesTab />
    </QueryClientProvider>,
  );
}

describe("admin table browser pagination", () => {
  it("loads the selected table page when a numeric pagination button is clicked", async () => {
    renderTables();

    fireEvent.click(await screen.findByRole("button", { name: /quotes/ }));
    await waitFor(() => expect(screen.getByText(/Page 1\/3/)).toBeInTheDocument());

    fireEvent.click(screen.getByRole("button", { name: "2" }));

    await waitFor(() => {
      expect(apiGet).toHaveBeenCalledWith("/tables/quotes?page=2&page_size=50");
      expect(screen.getByText(/Page 2\/3/)).toBeInTheDocument();
    });
  });
});
