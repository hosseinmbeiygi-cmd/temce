import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import React from "react";

const goldApiMocks = vi.hoisted(() => ({ ackAlert: vi.fn() }));
vi.mock("@/lib/goldApi", () => ({ ackAlert: goldApiMocks.ackAlert }));

import { AlertEventList } from "@/components/gold/AlertEventList";

const event = {
  id: 7,
  rule_id: 2,
  rule_name: "حباب سکه",
  symbol: "سکه",
  trigger_value: 10,
  threshold: 8,
  message: "حباب از آستانه عبور کرد",
  channel: "console",
  sent_at: "2026-12-06T00:00:00Z",
  read_at: null,
};

describe("AlertEventList acknowledgement", () => {
  beforeEach(() => vi.clearAllMocks());

  it("shows a user-facing error and keeps the event actionable when acknowledgement fails", async () => {
    goldApiMocks.ackAlert.mockRejectedValue(new Error("ack outage"));
    render(<AlertEventList events={[event]} />);

    fireEvent.click(screen.getByRole("button", { name: "خواندم" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("ack outage");
    expect(screen.getByRole("button", { name: "خواندم" })).toBeInTheDocument();
  });
});
