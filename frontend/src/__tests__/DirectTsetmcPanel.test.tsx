import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import DirectTsetmcPanel from "@/app/data/DirectTsetmcPanel";

const mocks = vi.hoisted(() => ({ apiGet: vi.fn(), apiPost: vi.fn() }));
vi.mock("@/lib/api", () => mocks);

it("shows registered endpoints without starting a download", async () => {
  mocks.apiGet.mockImplementation((url: string) => Promise.resolve({
    data: url.endsWith("/tsetmc-public-catalog")
      ? {
          exhaustive: false,
          endpoints: [{
            id: "legacy_instrument_catalog",
            family: "Instruments",
            method: "GET",
            host: "service.tsetmc.com",
            path_template: "/tsev2/data/TseClient2.aspx",
            query_parameters: [["t", "Instrument"]],
            evidence: "observed_representative",
            archive_support: "known_pipeline",
            ingestion_support: "not_verified",
          }],
        }
      : { enabled: false, state: "disabled" },
  }));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><DirectTsetmcPanel /></QueryClientProvider>);
  const path = await screen.findByText("GET service.tsetmc.com/tsev2/data/TseClient2.aspx?t=Instrument");
  expect(path.closest("details")?.querySelector("summary")?.textContent).toContain("TSETMC");
  expect(mocks.apiGet).toHaveBeenCalledWith("/data-admin/tsetmc-public-catalog");
  expect(mocks.apiPost).not.toHaveBeenCalled();
});


it("shows the database hold and disables start", async () => {
  mocks.apiGet.mockImplementation((url: string) => Promise.resolve({
    data: url.endsWith("/tsetmc-public-catalog")
      ? { exhaustive: false, endpoints: [] }
      : { enabled: true, state: "database_blocked" },
  }));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><DirectTsetmcPanel /></QueryClientProvider>);
  const start = await screen.findByRole("button") as HTMLButtonElement;
  expect(start.disabled).toBe(true);
  expect(screen.getByRole("status").textContent).toContain("پایگاه");
  expect(mocks.apiPost).not.toHaveBeenCalled();
});
