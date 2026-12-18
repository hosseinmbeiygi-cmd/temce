"use client";

import { QueryCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Toaster, toast } from "sonner";
import { useEffect, useState } from "react";
import { AuthProvider } from "@/lib/auth-context";
import { PersonaProvider } from "@/lib/persona-context";
import { AUTH_STATE_CLEARED_EVENT } from "@/lib/api";
import { apiErrorUserMessage, isRetryableApiError, isTimeoutError } from "@/lib/api-errors";

// A timeout affects every widget fed by the same backend; one toast is enough.
// (Cancelled requests and 401s are handled elsewhere and never toasted.)
const TIMEOUT_TOAST_WINDOW_MS = 15_000;
let lastTimeoutToast = { message: "", at: 0 };

function notifyTimeout(error: unknown) {
  if (!isTimeoutError(error)) return;
  const message = apiErrorUserMessage(error);
  const now = Date.now();
  if (lastTimeoutToast.message === message && now - lastTimeoutToast.at < TIMEOUT_TOAST_WINDOW_MS) {
    return;
  }
  lastTimeoutToast = { message, at: now };
  toast.error(message, { id: "api-timeout" });
}

/**
 * Register the service worker after hydration (replaces the old inline script).
 *
 * Dev-only guard: ``public/sw.js`` keeps the app shell and ``/_next/*`` chunks
 * cache-first. Under ``next dev``/Turbopack those URLs change on every
 * recompile, so a registered SW serves a stale shell that references chunks
 * that no longer exist — Next then reloads the page, the stale SW serves the
 * old shell again, and the tab ends up in a refresh loop. Development must run
 * without a SW; an SW left over from a previous session is unregistered and
 * its market caches cleared on the next load.
 */
function useServiceWorker() {
  useEffect(() => {
    if (!("serviceWorker" in navigator)) return;

    if (process.env.NODE_ENV !== "production") {
      void navigator.serviceWorker
        .getRegistrations()
        .then((registrations) => Promise.all(registrations.map((r) => r.unregister())))
        .catch(() => undefined);
      if (typeof caches !== "undefined") {
        void caches
          .keys()
          .then((keys) => Promise.all(keys.filter((k) => k.startsWith("iran-market")).map((k) => caches.delete(k))))
          .catch(() => undefined);
      }
      return;
    }

    const onLoad = () => {
      navigator.serviceWorker
        .register("/sw.js")
        .catch((error) => {
          // Registration failures are non-fatal; log for diagnosability.
          console.warn("SW registration failed:", error);
        });
    };
    if (document.readyState === "complete") {
      onLoad();
    } else {
      window.addEventListener("load", onLoad);
    }
    return () => window.removeEventListener("load", onLoad);
  }, []);
}

export function Providers({ children }: { children: React.ReactNode }) {
  const [queryClient] = useState(
    () =>
      new QueryClient({
        queryCache: new QueryCache({ onError: notifyTimeout }),
        defaultOptions: {
          queries: {
            // Never retry cancellations, timeouts, or auth failures; retry the
            // transient network/5xx classes once (the previous blanket retry:1
            // re-sent aborted and 401 requests pointlessly).
            retry: (failureCount, error) => failureCount < 1 && isRetryableApiError(error),
            staleTime: 60_000,
            gcTime: 300_000,
            refetchOnWindowFocus: false,
            refetchIntervalInBackground: false,
          },
          mutations: { retry: false },
        },
      }),
  );
  useServiceWorker();

  useEffect(() => {
    const clearUserScopedQueries = () => queryClient.clear();
    window.addEventListener(AUTH_STATE_CLEARED_EVENT, clearUserScopedQueries);
    return () => window.removeEventListener(AUTH_STATE_CLEARED_EVENT, clearUserScopedQueries);
  }, [queryClient]);

  return (
    <AuthProvider>
      <PersonaProvider>
        <QueryClientProvider client={queryClient}>
          <Toaster position="top-right" richColors />
          {children}
        </QueryClientProvider>
      </PersonaProvider>
    </AuthProvider>
  );
}
