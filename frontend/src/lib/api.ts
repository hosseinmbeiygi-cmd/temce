import { assertSuccessEnvelope } from './api-envelope';
import { withCsrf } from './csrf';
import { ApiError, ApiTimeoutError, ApiUnauthorizedError } from './api-errors';

const API_BASE_URL = process.env.NEXT_PUBLIC_API_URL || '/api/v1';
const REQUEST_TIMEOUT_MS = 60_000;
const LONG_TIMEOUT_MS = 600_000; // 10 minutes for heavy sync operations

// Consumers such as React Query use this event to drop user-scoped cache data
// whenever the in-memory session is cleared.
export const AUTH_STATE_CLEARED_EVENT = "auth:state-cleared";

// ── Auth token helpers (in-memory, XSS-safe) ────────────────────────
// The refresh token lives in an httpOnly cookie (set by the backend); the
// access token + user are kept in module memory only — never localStorage,
// so an XSS payload cannot exfiltrate them.

interface InMemoryAuth {
  access_token: string | null;
  user?: Record<string, unknown> | null;
}

let _memoryAuth: InMemoryAuth = { access_token: null, user: null };

// Single-flight guard for the 401 path. Many parallel requests fail together
// when a token expires; without this every one of them fired its own logout
// request and its own redirect to /auth/login (a redirect storm).
let _sessionTerminationStarted = false;

/**
 * Access token from storage, or null when nobody is signed in.
 *
 * Exported for the WebSocket clients: a browser cannot attach an
 * ``Authorization`` header to a handshake, so they pass the token as a query
 * parameter instead.
 */
export function getStoredAccessToken(): string | null {
  return _memoryAuth.access_token;
}

function setAccessToken(token: string) {
  _memoryAuth.access_token = token;
}

function setAuthUser(user: Record<string, unknown> | null) {
  _memoryAuth.user = user;
}

function clearStoredAuth() {
  _memoryAuth = { access_token: null, user: null };
}

function writeStoredAuth(data: { access_token: string }) {
  _memoryAuth.access_token = data.access_token;
  // A fresh token means the session is healthy again; a later 401 must be
  // able to terminate it.
  _sessionTerminationStarted = false;
}

// Session restore after a page reload: the access token is gone from memory
// but the refresh cookie survives — exchange it for a fresh access token.
export async function hydrateSession(): Promise<InMemoryAuth> {
  await restoreSession();
  return _memoryAuth;
}

/**
 * Exchange the refresh cookie for an access token — at most once per document.
 *
 * Runs exactly once per page load, no matter who asks first: the auth provider
 * on mount, or an API call that fires before it. That ordering matters for two
 * reasons — the backend revokes the refresh token on every rotation, so two
 * parallel refreshes would log the user out on a plain reload; and a request
 * sent with no token 401s and can clear a perfectly good session.
 */
function restoreSession(): Promise<string | null> {
  if (!_sessionRestore) {
    const sinceFailure = Date.now() - _restoreFailedAt;
    if (sinceFailure < RESTORE_RETRY_THROTTLE_MS) {
      // A recent attempt already failed — don't stampede the rate-limited
      // endpoint from every queued request; the next caller retries later.
      return Promise.resolve(null);
    }
    const nonceAtStart = _sessionNonce;
    _sessionRestore = _silentRefresh().then((result) => {
      if (result.token) return result.token;
      _restoreFailedAt = Date.now();
      if (result.definitive) {
        // The cookie is dead — no retry helps in this document until a login
        // (storeAuth) or logout (clearAuth) resets the cached restore.
        if (_sessionNonce === nonceAtStart) clearStoredAuth();
      } else {
        // Transient failure — the cookie is probably still alive, so let a
        // later request try again (throttled by _restoreFailedAt).
        _sessionRestore = null;
      }
      return null;
    });
  }
  return _sessionRestore;
}

// ── Silent Token Refresh ────────────────────────────────────────

export interface SilentRefreshResult {
  /** New access token, or null when the refresh did not yield one. */
  token: string | null;
  /**
   * true = the backend looked at the refresh cookie and definitively rejected
   * it (invalid / revoked / missing) — the session is over and callers may
   * terminate it. false = transient failure (network error, 429 rate limit,
   * 5xx) — the cookie may still be alive, so the session must survive.
   */
  definitive: boolean;
}

let _refreshPromise: Promise<SilentRefreshResult> | null = null;
// Per-document session restore (see restoreSession). Request paths await it
// instead of firing a request with no token — those 401s are what used to
// clear a healthy session.
let _sessionRestore: Promise<string | null> | null = null;
// Incremented by storeAuth() and clearAuth() to invalidate any in-flight
// _silentRefresh that started before the session changed. Without this, a slow
// refresh response arriving after re-login would overwrite the new token.
let _sessionNonce = 0;
// When the last restore attempt failed; retries are throttled so a burst of
// queued requests cannot stampede the (rate-limited) refresh endpoint.
const RESTORE_RETRY_THROTTLE_MS = 15_000;
let _restoreFailedAt = 0;

async function _silentRefresh(): Promise<SilentRefreshResult> {
  // Deduplicate concurrent refresh attempts — one rotation per document at a
  // time; everyone else awaits the same promise.
  if (_refreshPromise) return _refreshPromise;

  const nonce = _sessionNonce; // capture before the async fetch

  _refreshPromise = (async () => {
    try {
      // The refresh token lives in an httpOnly cookie — the server reads it.
      const res = await fetch(`${API_BASE_URL}/auth/refresh`, {
        method: "POST",
        headers: withCsrf({ "Content-Type": "application/json" }, "POST"),
        body: JSON.stringify({}),
        credentials: "include",
      });

      if (!res.ok) {
        // 400/401/403 = the server evaluated the cookie and rejected it —
        // definitively dead. 429/5xx = the endpoint could not evaluate the
        // cookie right now (rate limit, restart) — transient.
        const definitive = res.status === 400 || res.status === 401 || res.status === 403;
        return { token: null, definitive };
      }

      const json = await res.json();
      const data = json.data ?? json;
      const newAccessToken = data.access_token;

      // Only commit if the session hasn't been replaced (login/logout) while
      // this refresh was in-flight. A stale result must not clobber a fresh one.
      if (newAccessToken && _sessionNonce === nonce) {
        writeStoredAuth({ access_token: newAccessToken });
        if (data.user) _memoryAuth.user = data.user as Record<string, unknown>;
        return { token: newAccessToken, definitive: false };
      }
      // A 2xx without a usable token (or superseded by a session change) is
      // not a cookie rejection — never treat it as a definitive death.
      return { token: null, definitive: false };
    } catch {
      // Network failure / abort: the cookie was never evaluated — transient.
      return { token: null, definitive: false };
    } finally {
      _refreshPromise = null;
    }
  })();

  return _refreshPromise;
}

/**
 * Exchange the refresh cookie for a fresh access token — shared single-flight
 * for every caller (401 recovery in ``apiRequest``, session restore, and the
 * auth context's ``refreshAccessToken``). Two uncoordinated refresh calls
 * rotate the cookie twice on the server and the loser gets 401, which used to
 * log the user out mid-session.
 */
export function silentRefresh(): Promise<SilentRefreshResult> {
  return _silentRefresh();
}

// ── 401 Handler ─────────────────────────────────────────────────

function _handle401() {
  // Concurrent 401s: only the first caller terminates the session. The rest
  // see the flag and return without a second logout call or redirect.
  if (_sessionTerminationStarted) return;
  _sessionTerminationStarted = true;

  const accessToken = getStoredAccessToken();
  clearAuth();

  // A failed refresh must not leave the httpOnly cookie alive. JavaScript
  // cannot delete it directly, so expire it through the unauthenticated-safe
  // logout endpoint before redirecting to the login page.
  const headers: HeadersInit = {};
  if (accessToken) headers.Authorization = `Bearer ${accessToken}`;
  try {
    void Promise.resolve(
      fetch(`${API_BASE_URL}/auth/logout`, {
        method: "POST",
        headers: withCsrf(headers, "POST"),
        credentials: "include",
      }),
    ).catch(() => undefined);
  } catch {
    // A synchronous fetch failure must not mask the original 401 response.
  }

  if (typeof window !== "undefined") {
    const currentPath = window.location.pathname;
    if (!currentPath.startsWith("/auth/")) {
      // `reason` lets the login page explain why the user landed there.
      // Intentional full-document navigation: the auth cookie is expired by
      // the logout request above before the login page is loaded.
      // eslint-disable-next-line @next/next/no-location-assign-relative-destination
      window.location.href =
        `/auth/login?redirect=${encodeURIComponent(currentPath)}&reason=session_expired`;
    }
  }
}

// ── Helper: fetch with timeout ──────────────────────────────────


async function fetchWithTimeout(url: string, options: RequestInit, timeoutMs: number = REQUEST_TIMEOUT_MS): Promise<Response> {
  const timeoutController = new AbortController();
  const timer = setTimeout(() => timeoutController.abort(), timeoutMs);
  // Combine the caller's signal (e.g. React Query cancellation on symbol
  // switch) with the internal timeout signal. Previously options.signal was
  // unconditionally overwritten by the internal controller, so external
  // cancellation was silently ignored.
  const externalSignal = options.signal ?? null;
  let combined: AbortSignal = timeoutController.signal;
  let externalListener: (() => void) | null = null;
  if (externalSignal) {
    const anyFn = (AbortSignal as unknown as { any?: (signals: AbortSignal[]) => AbortSignal }).any;
    if (typeof anyFn === "function") {
      combined = anyFn([timeoutController.signal, externalSignal]);
    } else if (externalSignal.aborted) {
      timeoutController.abort();
    } else {
      externalListener = () => timeoutController.abort();
      externalSignal.addEventListener("abort", externalListener, { once: true });
    }
  }
  try {
    const response = await fetch(url, {
      ...options,
      headers: withCsrf(options.headers, options.method),
      signal: combined,
      credentials: "include",
    });
    return response;
  } catch (e) {
    // An externally aborted request must keep its AbortError identity so
    // React Query can distinguish cancellation from a real failure — do not
    // mask it as a timeout.
    if (externalSignal?.aborted) throw e;
    if (e instanceof DOMException && e.name === "AbortError") {
      // The internal timeout controller is the only remaining abort source.
      // A dedicated type keeps it out of the generic failure path (React Query
      // must not retry it, and the UI shows a timeout-specific message).
      throw new ApiTimeoutError(url, timeoutMs);
    }
    throw e;
  } finally {
    clearTimeout(timer);
    if (externalListener && externalSignal) {
      externalSignal.removeEventListener("abort", externalListener);
    }
  }
}

// ── Core API Functions ──────────────────────────────────────────

/**
 * One immediate retry for idempotent GETs whose transport answered 5xx.
 *
 * The Next.js dev rewrite proxy occasionally loses a keep-alive connection to
 * uvicorn and answers the browser with HTTP 500 even though the backend is
 * healthy (its own log never recorded a 5xx). Five alerts-panel widgets fire
 * in parallel, so a single dropped socket used to reject the whole `Promise.all`
 * and replace every widget with one generic server-error banner. React Query
 * callers already retry 5xx once; these raw `apiGet` callers did not.
 *
 * Deliberately narrow: GET only (replaying a POST could double-write), 5xx or
 * a bare network TypeError only (4xx means the request itself was rejected),
 * and a single extra attempt (no loops/backoff). Timeouts and caller aborts
 * keep their identity. A 404/error envelope still surfaces normally.
 */
const RETRYABLE_GET_STATUSES = new Set([500, 502, 503, 504]);

async function apiRequest<T>(
  endpoint: string,
  init: RequestInit & { timeoutMs?: number },
  token?: string | null,
): Promise<T> {
  const headers: HeadersInit = { 'Content-Type': 'application/json', ...(init.headers as Record<string, string> | undefined) };
  const isGet = !init.method || init.method.toUpperCase() === "GET";
  let authToken = token ?? getStoredAccessToken();
  // Auth endpoints never need a token; everything else may be reached on a
  // fresh document where the session is still being restored from the cookie.
  const sessionOptional = endpoint.includes("/auth/");
  let restoreAttempted = false;
  if (!authToken && !sessionOptional && typeof window !== "undefined") {
    // Restore before sending: a request sent with no token 401s, triggers its
    // own refresh, and races the one the auth provider is already starting.
    restoreAttempted = true;
    await restoreSession();
    authToken = token ?? getStoredAccessToken();
  }
  if (authToken) (headers as Record<string, string>).Authorization = `Bearer ${authToken}`;

  const timeoutMs = init.timeoutMs ?? REQUEST_TIMEOUT_MS;
   
  const { timeoutMs: _t, ...fetchInit } = init as RequestInit & { timeoutMs?: number };

  const canRetry = isGet && !endpoint.includes('/auth/');
  let response: Response;
  try {
    response = await fetchWithTimeout(`${API_BASE_URL}${endpoint}`, { ...fetchInit, headers }, timeoutMs);
  } catch (err) {
    // A dropped proxy socket surfaces as TypeError ("Failed to fetch") with no
    // status to inspect. Timeouts and caller cancellations keep their identity
    // and are never replayed; only a bare network error on a GET is retried.
    if (canRetry && err instanceof TypeError && !fetchInit.signal?.aborted) {
      response = await fetchWithTimeout(`${API_BASE_URL}${endpoint}`, { ...fetchInit, headers }, timeoutMs);
    } else {
      throw err;
    }
  }

  // Transient proxy/backend hiccup: one immediate retry for read-only GETs.
  // Must happen before the 401 branch so a rotated token (if any) is reused,
  // and never for /auth/* (refresh/logout are not safe to replay).
  if (canRetry && RETRYABLE_GET_STATUSES.has(response.status)) {
    await response.arrayBuffer?.().catch(() => undefined); // release the socket
    response = await fetchWithTimeout(`${API_BASE_URL}${endpoint}`, { ...fetchInit, headers }, timeoutMs);
  }

  // A 401 with a refreshable session: rotate once and retry. Only a
  // *definitive* rejection terminates the session — a transient refresh
  // failure (rate limit, network hiccup, backend restart) must not log the
  // user out while the cookie is still alive. /auth/* endpoints and a request
  // whose in-document restore just failed have no refreshable session here:
  // the page-level auth guard owns that redirect, and firing _handle401 would
  // expire a possibly-still-alive cookie after a transient restore failure.
  if (response.status === 401 && !endpoint.includes('/auth/') && !(restoreAttempted && !authToken)) {
    const refreshed = await _silentRefresh();
    if (refreshed.token) {
      (headers as Record<string, string>).Authorization = `Bearer ${refreshed.token}`;
      response = await fetchWithTimeout(`${API_BASE_URL}${endpoint}`, { ...fetchInit, headers }, timeoutMs);
      if (response.status === 401) _handle401(); // a freshly rotated token was also rejected
    } else if (refreshed.definitive) {
      _handle401();
    }
  } else if (response.status === 401) {
    _handle401();
  }
  if (!response.ok) {
    const errorText = await response.text();
    const message = `HTTP ${response.status}: ${errorText || response.statusText}`;
    if (response.status === 401) throw new ApiUnauthorizedError(message);
    throw new ApiError(message, { status: response.status });
  }
  const payload = (await response.json()) as T;
  // HTTP 200 با `success:false` یعنی منبع داده خطا داده است؛ اگر پاکت را
  // همان‌طور برگردانیم، `extractArray` آن را به `[]` تبدیل می‌کند و صفحه
  // «خالی» را از «خطا» تشخیص نمی‌دهد. پرتاب خطا این حالت را به React Query
  // می‌رساند تا بنر خطا نمایش داده شود (بخش ۰۵).
  assertSuccessEnvelope(payload, endpoint);
  return payload;
}

export async function apiGet<T>(endpoint: string, token?: string | null, signal?: AbortSignal): Promise<T> {
  return apiRequest<T>(endpoint, { headers: {}, signal: signal ?? undefined }, token);
}

export async function apiPost<T>(
  endpoint: string,
  data?: Record<string, unknown> | unknown[],
  token?: string | null,
  timeoutMs?: number
): Promise<T> {
  const postTimeout = timeoutMs ?? (
    endpoint.includes('/backtests') || endpoint.includes('/ml/') || endpoint.includes('/brsapi') || endpoint.includes('/data-import') || endpoint.includes('/orchestrator') || endpoint.includes('/sync')
      ? LONG_TIMEOUT_MS : REQUEST_TIMEOUT_MS
  );
  return apiRequest<T>(endpoint, { method: 'POST', body: data ? JSON.stringify(data) : undefined, timeoutMs: postTimeout }, token);
}

export async function apiPut<T>(
  endpoint: string,
  data?: Record<string, unknown>,
  token?: string | null
): Promise<T> {
  return apiRequest<T>(endpoint, { method: 'PUT', body: data ? JSON.stringify(data) : undefined }, token);
}

export async function apiPatch<T>(
  endpoint: string,
  data?: Record<string, unknown>,
  token?: string | null
): Promise<T> {
  return apiRequest<T>(endpoint, { method: 'PATCH', body: data ? JSON.stringify(data) : undefined }, token);
}

export async function apiDelete<T>(endpoint: string, token?: string | null): Promise<T> {
  return apiRequest<T>(endpoint, { method: 'DELETE' }, token);
}

// ── Auth Helpers (legacy, kept for backward compatibility) ───────
// New code should use useAuth() hook from auth-context.tsx instead.

// Backward-compatible wrappers over the in-memory store (no localStorage).
export function getStoredAuth() {
  if (!_memoryAuth.access_token) return null;
  return {
    access_token: _memoryAuth.access_token,
    user: _memoryAuth.user,
  };
}

export function clearAuth() {
  _sessionNonce++;
  clearStoredAuth();
  _sessionRestore = null;
  if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
    window.dispatchEvent(new Event(AUTH_STATE_CLEARED_EVENT));
  }
}

export function storeAuth(data: { user: Record<string, unknown>; access_token: string }) {
  _sessionNonce++;
  _memoryAuth.access_token = data.access_token;
  _memoryAuth.user = data.user ?? _memoryAuth.user;
  setAccessToken(data.access_token);
  setAuthUser(data.user ?? _memoryAuth.user);
  _sessionTerminationStarted = false;
  // Serve the fresh token to any pending/later restore instead of letting it
  // re-rotate the brand-new cookie (a needless second rotation that used to
  // happen when a request fired between login and the next restore check).
  _sessionRestore = Promise.resolve(data.access_token);
}

// ------ Array Extraction (اصلاح‌شده) ------------------------------------------------------------------------------------------------------
export function extractArray<T = unknown>(response: unknown): T[] {
  if (Array.isArray(response)) return response as T[];

  if (response && typeof response === 'object') {
    const obj = response as Record<string, unknown>;
    for (const key of ['data', 'items', 'results', 'list', 'records', 'content', 'docs'] as const) {
      const val = obj[key];
      if (Array.isArray(val)) return val as T[];
      if (val && typeof val === 'object') {
        const nested = extractArray(val);
        if (nested.length > 0) return nested as T[];
      }
    }
    for (const val of Object.values(obj)) {
      if (Array.isArray(val)) return val as T[];
      if (val && typeof val === 'object') {
        const nested = extractArray(val);
        if (nested.length > 0) return nested as T[];
      }
    }
  }
  return [];
}

export function extractItems<T = unknown>(response: unknown): T[] {
  return extractArray<T>(response);
}

export function extractTotal(response: unknown): number {
  if (response && typeof response === 'object') {
    const obj = response as Record<string, unknown>;
    for (const key of ['total', 'totalCount', 'count', 'total_items', 'totalItems'] as const) {
      if (typeof obj[key] === 'number') return obj[key] as number;
      const data = obj['data'] as Record<string, unknown> | undefined;
      if (data && typeof data[key] === 'number') return data[key] as number;
    }
    const data = obj['data'] as Record<string, unknown> | undefined;
    if (data && typeof data === 'object') {
      for (const key of ['total', 'totalCount', 'count', 'total_items', 'totalItems'] as const) {
        if (typeof data[key] === 'number') return data[key] as number;
      }
    }
  }
  return 0;
}

/**
 * UIF-11: preferred replacement for `extractArray` when the caller wants a
 * visible warning on backend errors instead of silently receiving `[]`.
 *
 * `extractArray` collapses `success:false` responses into an empty array,
 * causing pages to show an "empty state" (or fall back to mock data) rather
 * than surfacing the error.  Use `safeExtractArray` on any hook or page that
 * should distinguish "nothing to show" from "backend failure".
 *
 * Zero production callers existed at the time of UIF-11; replace `extractArray`
 * calls in hooks/pages incrementally, starting with real-time data surfaces.
 */
export function safeExtractArray<T = unknown>(response: unknown, endpoint?: string): T[] {
  if (response && typeof response === "object") {
    const obj = response as Record<string, unknown>;
    if (obj.success === false || obj.error || obj.detail) {
      console.warn(`[safeExtractArray] backend error at ${endpoint ?? "?"}:`, obj.error ?? obj.detail ?? obj);
    }
  }
  return extractArray<T>(response);
}
