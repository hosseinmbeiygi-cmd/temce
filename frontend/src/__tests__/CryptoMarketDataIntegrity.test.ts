import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

describe("crypto market data integrity", () => {
  it("does not synthesize historical sparkline data", () => {
    const source = readFileSync(
      resolve(process.cwd(), "src/app/crypto-market/page.tsx"),
      "utf8",
    );

    expect(source).not.toContain("Math.random");
    expect(source).not.toContain("generateSparkline");
    expect(source).not.toContain("fearGreed");
    expect(source).not.toContain("شاخص ترس و طمع");
  });
});
