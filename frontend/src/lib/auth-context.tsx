"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { clearAuth, getStoredAuth, hydrateSession, silentRefresh, storeAuth } from "@/lib/api";
import { withCsrf } from "@/lib/csrf";

// ── Types ───────────────────────────────────────────────────────

export interface AuthUser {
  id?: string;
  username?: string;
  email?: string;
  full_name?: string;
  roles?: string[];
  [key: string]: unknown;
}

export type MfaMethod = "totp" | "email" | "telegram";

/** Second-step payload from POST /auth/login when the account has MFA on. */
export interface MfaChallenge {
  mfaToken: string;
  method: MfaMethod | null;
  /** True when the account's role mandates MFA but enrollment has not finished. */
  enrollmentRequired: boolean;
}

export interface AuthState {
  user: AuthUser | null;
  accessToken: string | null;
  isAuthenticated: boolean;
  isLoading: boolean;
}

export interface AuthContextValue extends AuthState {
  /** Resolves false when the account requires a second MFA step (see mfaChallenge). */
  login: (username: string, password: string) => Promise<boolean>;
  register: (data: {
    username: string;
    email: string;
    password: string;
    full_name?: string;
  }) => Promise<void>;
  logout: () => Promise<void>;
  refreshAccessToken: () => Promise<string | null>;
  /** Pending second MFA step after login() — render the code entry when set. */
  mfaChallenge: MfaChallenge | null;
  /** Complete the two-factor login: POST /auth/mfa/login, then store tokens. */
  submitMfaCode: (code: string, opts?: { recovery?: boolean }) => Promise<void>;
  /** AUTH-07: begin enforced TOTP enrollment with the pending mfaToken. */
  startMfaEnrollment: (
    password: string,
  ) => Promise<{ method: MfaMethod | null; secret: string; uri: string }>;
  /** AUTH-07: finish enrollment — enables MFA, stores tokens, returns codes. */
  completeMfaEnrollment: (code: string) => Promise<string[]>;
  cancelMfaChallenge: () => void;
  hasRole: (role: string) => boolean;
  hasAnyRole: (...roles: string[]) => boolean;
}

// ── Auth storage: in-memory only (XSS-safe) ─────────────────────
// Single source of truth lives in @/lib/api (module memory) so every
// component reading getStoredAuth() sees the same session as the context.
// The refresh token is an httpOnly cookie set by the backend; the access
// token + user are restored after a reload via hydrateSession(), which
// exchanges the cookie for a fresh session. Nothing sensitive is ever
// written to localStorage.

// ── Context ─────────────────────────────────────────────────────

const ROLE_HIERARCHY: string[] = ["admin", "analyst", "user", "viewer"];

const AuthContext = createContext<AuthContextValue | null>(null);

// ── Provider ────────────────────────────────────────────────────

const API_BASE = process.env.NEXT_PUBLIC_API_URL || "/api/v1";

/**
 * Human-readable message for a failed login POST.
 *
 * Two 429 shapes exist (the per-endpoint middleware envelope and the
 * dependency's HTTPException detail) — both get the same Persian copy instead
 * of the raw JSON body the form used to surface.
 */
export function loginFailureMessage(status: number, body: string): string {
  if (status === 429) {
    return "تعداد تلاش‌های ورود بیش از حد مجاز است — حدود یک دقیقه صبر کنید و دوباره تلاش کنید.";
  }
  try {
    const parsed = JSON.parse(body) as Record<string, unknown>;
    const err = parsed?.error;
    if (typeof err === "string") {
      if (parsed?.code === "RATE_LIMIT") {
        return "تعداد تلاش‌های ورود بیش از حد مجاز است — حدود یک دقیقه صبر کنید و دوباره تلاش کنید.";
      }
      return err;
    }
    if (err && typeof err === "object" && typeof (err as { message?: unknown }).message === "string") {
      return (err as { message: string }).message;
    }
    if (typeof parsed?.detail === "string") return parsed.detail;
  } catch {
    // non-JSON body — show it verbatim (backend-authored text like "invalid credentials")
  }
  return body.trim() ? body.trim() : `ورود ناموفق بود (${status})`;
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<AuthState>({
    user: null,
    accessToken: null,
    isAuthenticated: false,
    isLoading: true,
  });
  const [mfaChallenge, setMfaChallenge] = useState<MfaChallenge | null>(null);

  // Hydrate the session on mount: the access token is in-memory only, so
  // after a page reload we must exchange the httpOnly refresh cookie for a
  // fresh access token (and user profile) before considering the user logged in.
  useEffect(() => {
    let cancelled = false;
    (async () => {
      const stored = getStoredAuth();
      if (stored?.access_token) {
        setState({
          user: (stored.user as AuthUser | undefined) ?? null,
          accessToken: stored.access_token,
          isAuthenticated: true,
          isLoading: false,
        });
        return;
      }
      try {
        const restored = await hydrateSession();
        if (cancelled) return;
        if (restored?.access_token) {
          storeAuth({
            user: (restored.user as AuthUser) ?? {},
            access_token: restored.access_token,
          });
          setState({
            user: (restored.user as AuthUser) ?? {},
            accessToken: restored.access_token,
            isAuthenticated: true,
            isLoading: false,
          });
        } else {
          setState((prev) => ({ ...prev, isLoading: false }));
        }
      } catch {
        if (!cancelled) {
          setState((prev) => ({ ...prev, isLoading: false }));
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  // ── login ───────────────────────────────────────────────────

  const login = useCallback(async (username: string, password: string) => {
    const res = await fetch(`${API_BASE}/auth/login`, {
      method: "POST",
      headers: withCsrf({ "Content-Type": "application/json" }, "POST"),
      body: JSON.stringify({ username, password }),
      credentials: "include",
    });

    if (!res.ok) {
      const text = await res.text();
      throw new Error(loginFailureMessage(res.status, text));
    }

    const json = await res.json();

    // The backend reports credential failures as HTTP 200 with success:false.
    // Reading only res.ok here made every wrong password surface as
    // "missing access token" instead of the server's message.
    if (json?.success === false) {
      const error = json.error;
      const message =
        (error &&
          typeof error === "object" &&
          typeof error.message === "string" &&
          error.message) ||
        (typeof error === "string" && error) ||
        (typeof json.message === "string" && json.message) ||
        `Login failed (${res.status})`;
      throw new Error(message);
    }

    const data = json.data ?? json;

    if (data?.mfa_required) {
      // AUTH-02: the second step is a real UI state, not an error. Storing the
      // challenge in context lets the login page render the code entry; the
      // old behavior threw the raw payload as a JSON string and the login page
      // printed it — a dead end that also displayed the one-time mfa_token.
      setMfaChallenge({
        mfaToken: String(data.mfa_token ?? ""),
        method: (data.method as MfaMethod | null | undefined) ?? null,
        enrollmentRequired: Boolean(data.enrollment_required),
      });
      return false;
    }

    if (!data?.access_token) {
      throw new Error('Login failed: missing access token');
    }

    const newState: AuthState = {
      user: data.user ?? data,
      accessToken: data.access_token,
      isAuthenticated: true,
      isLoading: false,
    };

    storeAuth({
      user: newState.user!,
      access_token: newState.accessToken!,
    });

    setState(newState);
    return true;
  }, []);

  // ── second MFA step (two-factor login) ──────────────────────

  const submitMfaCode = useCallback(async (code: string, opts?: { recovery?: boolean }) => {
    if (!mfaChallenge?.mfaToken) {
      throw new Error("چالش ورود دوملقی یافت نشد — دوباره وارد شوید.");
    }
    // AUTH-08: recovery codes are a valid second step for the password flow
    // too (single-use, digest-stored server-side).
    const payload = opts?.recovery
      ? { mfa_token: mfaChallenge.mfaToken, recovery_code: code }
      : { mfa_token: mfaChallenge.mfaToken, code };
    const res = await fetch(`${API_BASE}/auth/mfa/login`, {
      method: "POST",
      headers: withCsrf({ "Content-Type": "application/json" }, "POST"),
      body: JSON.stringify(payload),
      credentials: "include",
    });

    if (!res.ok) {
      const text = await res.text();
      throw new Error(loginFailureMessage(res.status, text));
    }

    const json = await res.json();
    if (json?.success === false) {
      const error = json.error;
      const message =
        (error && typeof error === "object" && typeof error.message === "string" && error.message) ||
        (typeof error === "string" && error) ||
        (typeof json.message === "string" && json.message) ||
        `Verification failed (${res.status})`;
      throw new Error(message);
    }

    const data = json.data ?? json;
    if (!data?.access_token) {
      throw new Error("ورود دوملقی ناموفق بود — توکنی دریافت نشد. دوباره وارد شوید.");
    }

    const newState: AuthState = {
      user: data.user ?? {},
      accessToken: data.access_token,
      isAuthenticated: true,
      isLoading: false,
    };
    storeAuth({ user: newState.user!, access_token: newState.accessToken! });
    setState(newState);
    // The one-time challenge is consumed — never leave it in state.
    setMfaChallenge(null);
  }, [mfaChallenge]);

  const cancelMfaChallenge = useCallback(() => setMfaChallenge(null), []);

  // ── enforced MFA enrollment (AUTH-07) ───────────────────────

  const startMfaEnrollment = useCallback(
    async (password: string) => {
      if (!mfaChallenge?.mfaToken) {
        throw new Error("چالش ورود یافت نشد — دوباره وارد شوید.");
      }
      const res = await fetch(`${API_BASE}/auth/mfa/enroll/start`, {
        method: "POST",
        headers: withCsrf({ "Content-Type": "application/json" }, "POST"),
        body: JSON.stringify({ mfa_token: mfaChallenge.mfaToken, password }),
        credentials: "include",
      });
      if (!res.ok) {
        throw new Error(loginFailureMessage(res.status, await res.text()));
      }
      const json = await res.json();
      if (json?.success === false) {
        throw new Error(json?.error?.message || "شروع ثبت‌نام MFA ناموفق بود");
      }
      const data = json.data ?? json;
      if (!data?.secret || !data?.mfa_token) {
        throw new Error("پاسخ ثبت‌نام ناقص بود — دوباره تلاش کنید.");
      }
      // The finish step requires the FRESH single-use token — replace the
      // pending one so completeMfaEnrollment submits the right credential.
      setMfaChallenge({
        mfaToken: data.mfa_token,
        method: (data.method as MfaMethod | null | undefined) ?? "totp",
        enrollmentRequired: true,
      });
      return {
        method: (data.method as MfaMethod | null | undefined) ?? "totp",
        secret: data.secret as string,
        uri: data.uri as string,
      };
    },
    [mfaChallenge],
  );

  const completeMfaEnrollment = useCallback(async (code: string) => {
    if (!mfaChallenge?.mfaToken) {
      throw new Error("چالش ورود یافت نشد — دوباره وارد شوید.");
    }
    const res = await fetch(`${API_BASE}/auth/mfa/enroll/finish`, {
      method: "POST",
      headers: withCsrf({ "Content-Type": "application/json" }, "POST"),
      body: JSON.stringify({ mfa_token: mfaChallenge.mfaToken, code }),
      credentials: "include",
    });
    if (!res.ok) {
      throw new Error(loginFailureMessage(res.status, await res.text()));
    }
    const json = await res.json();
    if (json?.success === false) {
      throw new Error(json?.error?.message || "کد تأیید نامعتبر است");
    }
    const data = json.data ?? json;
    if (!data?.access_token) {
      throw new Error("ورود پس از ثبت‌نام ناموفق بود — دوباره وارد شوید.");
    }
    const newState: AuthState = {
      user: data.user ?? {},
      accessToken: data.access_token,
      isAuthenticated: true,
      isLoading: false,
    };
    storeAuth({ user: newState.user!, access_token: newState.accessToken! });
    setState(newState);
    setMfaChallenge(null);
    // The backend returns the first recovery-code set exactly once.
    return (data.recovery_codes as string[] | undefined) ?? [];
  }, [mfaChallenge]);

  // ── register ────────────────────────────────────────────────

  const register = useCallback(
    async (data: {
      username: string;
      email: string;
      password: string;
      full_name?: string;
    }) => {
      const res = await fetch(`${API_BASE}/auth/register`, {
        method: "POST",
        headers: withCsrf({ "Content-Type": "application/json" }, "POST"),
        body: JSON.stringify(data),
        credentials: "include",
      });

      if (!res.ok) {
        const text = await res.text();
        throw new Error(text || `Registration failed (${res.status})`);
      }

      const json = await res.json();
      const payload = json.data ?? json;

      const newState: AuthState = {
        user: payload.user ?? payload,
        accessToken: payload.access_token,
        isAuthenticated: true,
        isLoading: false,
      };

      storeAuth({
        user: newState.user!,
        access_token: newState.accessToken!,
      });

      setState(newState);
    },
    [],
  );

  // ── logout ──────────────────────────────────────────────────

  const logout = useCallback(async () => {
    // Capture the access token before clearing the local session. The server
    // also invalidates the httpOnly refresh cookie, which local JavaScript
    // cannot remove itself.
    const accessToken = getStoredAuth()?.access_token ?? null;
    clearAuth();
    setState({
      user: null,
      accessToken: null,
      isAuthenticated: false,
      isLoading: false,
    });

    // Local logout must not depend on network availability. The backend
    // operation is best-effort, while its endpoint always expires the cookie.
    try {
      const headers: HeadersInit = {};
      if (accessToken) headers.Authorization = `Bearer ${accessToken}`;
      await fetch(`${API_BASE}/auth/logout`, {
        method: "POST",
        headers: withCsrf(headers, "POST"),
        credentials: "include",
      });
    } catch {
      // The local state is already cleared; a failed request must not keep the
      // user stuck in the authenticated UI.
    }
    setMfaChallenge(null);
  }, []);

  // ── refresh token ───────────────────────────────────────────

  const refreshAccessToken = useCallback(async (): Promise<string | null> => {
    // Delegate to the SHARED single-flight in lib/api.ts. This used to be an
    // independent fetch: two uncoordinated refreshes rotate the cookie twice
    // on the server and the loser gets 401 — which logged the user out
    // mid-session (the "kicked out after a minute" bug).
    const result = await silentRefresh();
    if (!result.token) {
      // Only a definitive cookie rejection ends the session. A transient
      // failure (429 rate limit, network hiccup, backend restart) must keep
      // it: the access token stays valid for its full TTL and a later request
      // will retry the refresh.
      if (result.definitive) await logout();
      return null;
    }
    const freshUser = (getStoredAuth()?.user as AuthUser | undefined) ?? {};
    setState((prev) => ({ ...prev, accessToken: result.token!, user: freshUser }));
    return result.token;
  }, [logout]);

  // ── role helpers ───────────────────────────────────────────

  const hasRole = useCallback((role: string): boolean => {
    const roles = state.user?.roles ?? [];
    if (roles.length === 0) return false;
    if (roles.includes("admin")) return true;
    const userTopIdx = Math.min(
      ...roles.map((r) => { const i = ROLE_HIERARCHY.indexOf(r); return i >= 0 ? i : ROLE_HIERARCHY.length; })
    );
    const reqIdx = ROLE_HIERARCHY.indexOf(role);
    return reqIdx >= 0 && userTopIdx <= reqIdx;
  }, [state.user]);

  const hasAnyRole = useCallback((...roles: string[]): boolean => {
    const userRoles = state.user?.roles ?? [];
    if (userRoles.includes("admin")) return true;
    return roles.some((r) => userRoles.includes(r));
  }, [state.user]);

  // ── value ───────────────────────────────────────────────────

  const value = useMemo<AuthContextValue>(
    () => ({
      ...state,
      login,
      register,
      logout,
      refreshAccessToken,
      mfaChallenge,
      submitMfaCode,
      startMfaEnrollment,
      completeMfaEnrollment,
      cancelMfaChallenge,
      hasRole,
      hasAnyRole,
    }),
    [state, login, register, logout, refreshAccessToken, mfaChallenge, submitMfaCode, startMfaEnrollment, completeMfaEnrollment, cancelMfaChallenge, hasRole, hasAnyRole],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

// ── Hook ────────────────────────────────────────────────────────

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used within an <AuthProvider>");
  }
  return ctx;
}
