import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

const { apiPost } = vi.hoisted(() => ({
  apiPost: vi.fn(),
}));

vi.mock("@/lib/api", () => ({ apiPost }));

import AddAlertButton from "@/components/AddAlertButton";

describe("AddAlertButton", () => {
  it("retries only the failed alert leg after partial success", async () => {
    apiPost
      .mockResolvedValueOnce({ success: true })
      .mockRejectedValueOnce(new Error("stop loss rejected"));

    render(
      <AddAlertButton
        symbol="فولاد"
        market="stock"
        entry={12_000}
        takeProfit={13_000}
        stopLoss={11_000}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "+ هشدار" }));

    await waitFor(() => expect(screen.getByRole("button")).toHaveTextContent("بخشی"));
    expect(screen.getByRole("button")).not.toHaveTextContent("در هشدارها");
    expect(apiPost).toHaveBeenCalledTimes(2);

    apiPost.mockResolvedValueOnce({ success: true });
    fireEvent.click(screen.getByRole("button"));

    await waitFor(() => expect(apiPost).toHaveBeenCalledTimes(3));
    expect(apiPost).toHaveBeenLastCalledWith("/alerts/", expect.objectContaining({
      alert_type: "price_below",
      condition: expect.objectContaining({ threshold: 11_000 }),
    }));
  });
});

