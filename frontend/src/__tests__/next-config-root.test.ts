import { expect, it } from "vitest";
import path from "node:path";

it("keeps Next.js development filesystem work inside the frontend project", async () => {
  const configModule = await import("../../next.config");
  const config = configModule.default as {
    outputFileTracingRoot?: string;
    turbopack?: { root?: string };
  };
  const frontendRoot = path.resolve(__dirname, "../..");
  expect(config.outputFileTracingRoot).toBe(frontendRoot);
  expect(config.turbopack?.root).toBe(frontendRoot);
});
