import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import LoginPage from "@/app/auth/login/page";
import { apiGet, apiPost } from "@/lib/api";

vi.mock("@/lib/api", () => ({ apiGet: vi.fn(), apiPost: vi.fn() }));
vi.mock("@/lib/auth-context", () => ({ useAuth: () => ({ isAuthenticated: false }) }));
vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams("google=mfa"),
  useRouter: () => ({ replace: vi.fn() }),
}));

it("shows the newly issued recovery codes before leaving enrollment", async () => {
  vi.mocked(apiGet).mockResolvedValue({ method: "totp", secret: "setup-key" });
  vi.mocked(apiPost).mockResolvedValue({ next: "/alerts", recovery_codes: ["abc123-4567"] });
  render(<LoginPage />);
  fireEvent.change(await screen.findByLabelText(/کد تأیید/), { target: { value: "123456" } });
  fireEvent.click(screen.getByRole("button", { name: "ورود" }));
  expect(await screen.findByText("abc123-4567")).toBeVisible();
  expect(screen.getByRole("link", { name: /ادامه/ })).toHaveAttribute("href", "/alerts");
  expect(screen.queryByLabelText(/کد تأیید/)).toBeNull();
});

it("submits a recovery code for an enrolled account", async () => {
  vi.mocked(apiGet).mockResolvedValue({ method: "totp" });
  vi.mocked(apiPost).mockRejectedValue(new Error("offline"));
  render(<LoginPage />);
  fireEvent.click(await screen.findByRole("button", { name: /استفاده از کد بازیابی/ }));
  fireEvent.change(screen.getByLabelText("کد بازیابی"), { target: { value: "abc123-4567" } });
  fireEvent.click(screen.getByRole("button", { name: "ورود" }));
  await waitFor(() => expect(apiPost).toHaveBeenCalledWith("/auth/google/challenge", {
    recovery_code: "abc123-4567",
  }));
});
