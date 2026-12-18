import path from "path";
import type { NextConfig } from "next";
import { createRequire } from "node:module";

type SentryConfigWrapper = (config: NextConfig, options?: Record<string, unknown>) => NextConfig;
type SentryConfigModule = { withSentryConfig: SentryConfigWrapper };
const requireSentry = createRequire(import.meta.url);

const withSentryConfig: SentryConfigWrapper = process.env.SENTRY_AUTH_TOKEN
  // Keep local config inspection and development startup free of Sentry's
  // heavyweight module graph. CI/production still loads it when a real token
  // is present so source-map upload behavior is unchanged.
  ? (requireSentry("@sentry/nextjs/config") as SentryConfigModule).withSentryConfig
  : (config) => config;

const frontendRoot = path.resolve(__dirname);

const nextConfig: NextConfig = {
  output: "standalone",
  // Keep Turbopack and output tracing inside this app. The monorepo root also
  // contains large data, cache, and Python trees that made the first dev page
  // compile look like a database hang on Windows.
  outputFileTracingRoot: frontendRoot,
  turbopack: {
    root: frontendRoot,
  },
  // The backend's redirect_slashes answers /alerts with a 307 to /alerts/ while
  // Next normalizes the other way (308 to the slashless path) — the pair formed
  // an infinite redirect loop that killed every fetch to a root-level API route
  // (/api/v1/alerts* → "Failed to fetch"). Pass trailing slashes through to the
  // rewrite untouched and let the backend match them directly.
  skipTrailingSlashRedirect: true,
  allowedDevOrigins: process.env.ALLOWED_DEV_ORIGINS?.split(",").map((s) => s.trim()).filter(Boolean) ?? ["127.0.0.1"],
  experimental: {
    optimizePackageImports: ["recharts", "@tanstack/react-query", "framer-motion", "lucide-react", "lightweight-charts"],
    // Dev/standalone rewrite proxy default is 30s; heavy market aggregations
    // (/market/enriched-heatmap, /brsapi/crypto, /news) legitimately take longer
    // under load, and the 30s cutoff surfaced as HTTP 500 "socket hang up" while
    // the backend returned 200 seconds later. Match the API client's long timeout.
    proxyTimeout: 120_000,
  },

  // ------ Server-Side Proxy ---------------------------------------------------------------------------------------
  // Client-side (browser) calls /api/v1/* → hits Next.js server →
  // proxy forwards to backend (resolves api:8000 in Docker network).
  // API_URL is NOT a NEXT_PUBLIC_* var, so it never leaks to the browser.
  async rewrites() {
    // Server-side only: API_URL must be used in production (Docker: http://api:8000). Fallback to localhost only in dev.
    const apiUrl = process.env.API_URL || (process.env.NODE_ENV === "production" ? "http://api:8000" : "http://127.0.0.1:8000");
    const apiPrefix = process.env.API_PREFIX || process.env.NEXT_PUBLIC_API_PREFIX || "/api/v1";
    // Standalone currency service (apps/currency_service) — must precede the
    // catch-all rule below since Next.js evaluates rewrites in order.
    const currencyUrl = process.env.CURRENCY_API_URL || (process.env.NODE_ENV === "production" ? "http://currency:8002" : "http://127.0.0.1:8002");

    if (process.env.NODE_ENV !== "production") {
      console.log(`[Next.js Rewrite] API → ${apiUrl}${apiPrefix}`);
      console.log(`[Next.js Rewrite] Currency → ${currencyUrl}${apiPrefix}/currency`);
    }

    return [
      {
        source: `${apiPrefix}/currency/:path*`,
        destination: `${currencyUrl}${apiPrefix}/currency/:path*`,
      },
      {
        source: `${apiPrefix}/:path*`,
        destination: `${apiUrl}${apiPrefix}/:path*`,
      },
    ];
  },
};

// Sentry webpack plugin wraps the config — disabled without an auth token
// (release creation / source-map upload only run in CI with SENTRY_AUTH_TOKEN).
export default withSentryConfig(nextConfig, {
  org: process.env.SENTRY_ORG,
  project: process.env.SENTRY_PROJECT,
  authToken: process.env.SENTRY_AUTH_TOKEN,
  // Keep local/dev builds silent and fast.
  silent: true,
  // Source maps upload only when a token is present (CI).
  sourcemaps: {
    disable: !process.env.SENTRY_AUTH_TOKEN,
  },
  // Do not inject build-time teardown into every build.
  telemetry: false,
});
