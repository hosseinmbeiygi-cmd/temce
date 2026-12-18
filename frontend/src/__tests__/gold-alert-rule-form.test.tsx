import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

const { createAlertRule } = vi.hoisted(() => ({
  createAlertRule: vi.fn(),
}));

vi.mock("@/lib/goldApi", () => ({ createAlertRule }));

import { AlertRuleForm } from "@/components/gold/AlertRuleForm";

describe("AlertRuleForm", () => {
  it("shows a user-visible error when rule creation fails", async () => {
    createAlertRule.mockRejectedValueOnce(new Error("gold provider unavailable"));
    render(<AlertRuleForm />);

    fireEvent.change(screen.getByPlaceholderText("نام قانون"), { target: { value: "حباب طلا" } });
    fireEvent.click(screen.getByRole("button", { name: "ثبت قانون" }));

    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("gold provider unavailable"));
  });
});

