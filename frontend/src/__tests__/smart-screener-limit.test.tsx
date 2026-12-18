import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import SmartScreenerPage from "@/app/smart-screener/page";

const api = vi.hoisted(() => ({ apiGet: vi.fn(), apiPost: vi.fn() }));
vi.mock("@/lib/api", () => api);
vi.mock("@/components/FloatingAssistant", () => ({ default: () => null }));

afterEach(cleanup);

it("uses the API's 200-symbol limit when applying a smart-screener preset", async () => {
  Object.defineProperty(Element.prototype, "scrollIntoView", { value: vi.fn(), configurable: true });
  const result = { success: true, data: { items: [], total: 0 } };
  api.apiGet.mockResolvedValue(result);
  api.apiPost.mockResolvedValue(result);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><SmartScreenerPage /></QueryClientProvider>);

  fireEvent.click(screen.getByText("bookmark"));
  fireEvent.click(screen.getByRole("button", { name: /^SMC / }));

  await waitFor(() => expect(api.apiPost).toHaveBeenCalledWith(
    "/screener/filter", expect.objectContaining({ limit: 200 }),
  ));
});
