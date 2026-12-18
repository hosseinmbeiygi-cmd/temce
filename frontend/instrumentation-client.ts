export function registerErrorObserver() {
  const dsn = process.env.NEXT_PUBLIC_SENTRY_DSN;
  if (!dsn) return;

  void import("@sentry/nextjs").then((Sentry) => {
    Sentry.init({
      dsn,
      environment: process.env.NEXT_PUBLIC_SENTRY_ENVIRONMENT ?? process.env.NODE_ENV,
      integrations: [
        // Session replay off by default — enable deliberately via env.
        ...(process.env.NEXT_PUBLIC_SENTRY_REPLAY === "true" ? [Sentry.replayIntegration()] : []),
      ],
      tracesSampleRate: Number(process.env.NEXT_PUBLIC_SENTRY_TRACES_SAMPLE_RATE ?? 0.1),
      replaysSessionSampleRate: 0,
      replaysOnErrorSampleRate: process.env.NEXT_PUBLIC_SENTRY_REPLAY === "true" ? 1.0 : 0,
      // Never attach cookies/localStorage — auth tokens live there.
      sendDefaultPii: false,
    });
  });
}

/** Required by Next.js App Router. Load the SDK only when reporting is enabled. */
export async function onRouterTransitionStart(href: string, navigationType: string): Promise<void> {
  if (!process.env.NEXT_PUBLIC_SENTRY_DSN) return;
  const { captureRouterTransitionStart } = await import("@sentry/nextjs");
  captureRouterTransitionStart(href, navigationType);
}
