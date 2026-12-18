import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import React from "react";

const queryState = vi.hoisted(() => ({
  rules: { data: undefined as unknown, isError: false, isLoading: true },
  events: { data: undefined as unknown, isError: false, isLoading: true },
}));

vi.mock("@tanstack/react-query", () => ({
  useQuery: ({ queryKey }: { queryKey: string[] }) => queryKey.at(-1) === "rules" ? queryState.rules : queryState.events,
  useQueryClient: () => ({ invalidateQueries: vi.fn() }),
}));
vi.mock("@/lib/goldApi", () => ({
  getAlertRules: vi.fn(), getAlertEvents: vi.fn(), seedDefaultRules: vi.fn(),
  deleteAlertRule: vi.fn(), updateAlertRule: vi.fn(),
}));
vi.mock("@/components/gold/AlertRuleForm", () => ({ AlertRuleForm: () => <div /> }));
vi.mock("@/components/gold/AlertEventList", () => ({ AlertEventList: () => <div /> }));
vi.mock("@/components/gold/ConfirmDialog", () => ({ ConfirmDialog: () => null }));

import GoldAlertsPage from "@/app/gold/alerts/page";

describe("GoldAlertsPage loading states", () => {
  beforeEach(() => {
    queryState.rules = { data: undefined, isError: false, isLoading: true };
    queryState.events = { data: undefined, isError: false, isLoading: true };
  });

  it("does not present loading rules or events as empty data", () => {
    render(<GoldAlertsPage />);
    expect(screen.getByRole("status", { name: "در حال دریافت قوانین هشدار" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /رویدادها/ }));
    expect(screen.getByRole("status", { name: "در حال دریافت رویدادهای هشدار" })).toBeInTheDocument();
    expect(screen.queryByText("رویدادی ثبت نشده")).not.toBeInTheDocument();
  });
});
