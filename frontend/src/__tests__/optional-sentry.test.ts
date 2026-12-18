import { afterEach, expect, it, vi } from "vitest";

const { loadSdk, navigate } = vi.hoisted(() => ({
  loadSdk: vi.fn(),
  navigate: vi.fn(),
}));
vi.mock("@sentry/nextjs", () => {
  loadSdk();
  return { captureRouterTransitionStart: navigate };
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.resetModules();
  vi.clearAllMocks();
});

it("keeps the SDK out of dashboard startup when reporting is disabled", async () => {
  vi.stubEnv("NEXT_PUBLIC_SENTRY_DSN", "");
  const hooks = await import("../../instrumentation-client");
  await hooks.onRouterTransitionStart("/", "push");
  expect(loadSdk).not.toHaveBeenCalled();
  expect(navigate).not.toHaveBeenCalled();
});

it("forwards navigation events when client reporting is enabled", async () => {
  vi.stubEnv("NEXT_PUBLIC_SENTRY_DSN", "https://test@example.invalid/1");
  const hooks = await import("../../instrumentation-client");
  await hooks.onRouterTransitionStart("/markets", "push");
  expect(navigate).toHaveBeenCalledWith("/markets", "push");
});
