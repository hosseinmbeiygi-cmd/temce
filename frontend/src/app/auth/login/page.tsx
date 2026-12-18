"use client";

import { Suspense, useState, FormEvent, useEffect } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import Link from "next/link";
import QRCode from "qrcode";
import { apiGet, apiPost } from "@/lib/api";
import { useAuth } from "@/lib/auth-context";

const googleErrors: Record<string, string> = {
  unavailable: "ورود با گوگل برای این سامانه هنوز فعال نشده است.",
  expired: "مهلت ورود گوگل تمام شده است. دوباره تلاش کنید.",
  cancelled: "ورود با گوگل لغو شد.",
  failed: "تأیید هویت گوگل انجام نشد. دوباره تلاش کنید.",
  closed: "ثبت‌نام بسته است. برای ایجاد حساب با مدیر سامانه تماس بگیرید.",
  link: "این ایمیل حساب دارد. با روش قبلی وارد شوید و در تنظیمات امنیت، گوگل را متصل کنید.",
  denied: "ورود به این حساب امکان‌پذیر نیست. وضعیت حساب را با مدیر سامانه بررسی کنید.",
  invalid_code: "کد تأیید پذیرفته نشد. دوباره با گوگل وارد شوید.",
};

function LoginForm() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const target = searchParams.get("redirect") || "/";
  const redirectTo = /^\/(?!\/)/.test(target) && !/[\\\s]/.test(target) ? target : "/";
  const google = searchParams.get("google") || "";
  const [challenge, setChallenge] = useState<{method: string | null; secret?: string} | null>(null);
  const [code, setCode] = useState("");
  const [useRecoveryCode, setUseRecoveryCode] = useState(false);
  const [enrollment, setEnrollment] = useState<{ next: string; codes: string[] } | null>(null);
  const sessionExpired = searchParams.get("reason") === "session_expired";
  const { login, submitMfaCode, cancelMfaChallenge, mfaChallenge, startMfaEnrollment, completeMfaEnrollment, isAuthenticated, isLoading } = useAuth();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  // AUTH-07: enforced enrollment — the account's role mandates MFA and it has
  // not enrolled yet, so the second step provisions a secret instead of
  // verifying one. QR is rendered locally (the otpauth URI embeds the secret).
  const [enrollSetup, setEnrollSetup] = useState<{ secret: string; uri: string } | null>(null);
  const [enrollQr, setEnrollQr] = useState<string | null>(null);

  // AUTH-02: the password-flow second MFA step is a real UI state — the old
  // code threw the raw payload (including the one-time mfa_token) as an error
  // string and rendered it verbatim, leaving MFA users with no way in.

  useEffect(() => {
    if (google !== "mfa") return;
    let active = true;
    apiGet<{method: string | null; secret?: string}>("/auth/google/challenge").then(data => {
      if (active) {
        setChallenge(data);
        if (!data.method) setError(googleErrors.expired);
      }
    }).catch(() => { if (active) setError(googleErrors.failed); });
    return () => { active = false; };
  }, [google]);

  // Already signed in (or the in-flight session restore just succeeded) — the
  // login form has nothing to offer. This matters after a slow cold start:
  // the restore can finish AFTER this page rendered its form, and leaving the
  // user on it looks like the login silently failed. The recovery-codes
  // screen (enrollment set) holds the redirect until the user saves them.
  useEffect(() => {
    if (isAuthenticated && !isLoading && !google && !enrollment) {
      router.replace(redirectTo);
    }
  }, [isAuthenticated, isLoading, router, redirectTo, google, enrollment]);

  // Render the enrollment QR locally — the otpauth URI carries the secret and
  // must never leave the origin (AUTH-01).
  useEffect(() => {
    const uri = enrollSetup?.uri;
    if (!uri) {
      setEnrollQr(null);
      return;
    }
    let active = true;
    QRCode.toDataURL(uri, { width: 180, margin: 1, errorCorrectionLevel: "M" })
      .then((url) => { if (active) setEnrollQr(url); })
      .catch(() => { if (active) setEnrollQr(null); });
    return () => { active = false; };
  }, [enrollSetup]);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError("");
    setLoading(true);
    try {
      if (google === "mfa" && challenge?.method) {
        const result = await apiPost<{ next: string; recovery_codes?: string[] }>(
          "/auth/google/challenge", useRecoveryCode ? { recovery_code: code } : { code },
        );
        if (result.recovery_codes?.length) {
          setEnrollment({ next: result.next, codes: result.recovery_codes });
          setCode("");
          setChallenge(null);
          return;
        }
        window.location.assign(result.next);
        return;
      }
      if (mfaChallenge?.enrollmentRequired) {
        // AUTH-07: enforced enrollment runs before any session exists —
        // start provisions the secret (password re-auth), finish enables MFA
        // and completes the blocked login. Recovery codes show once.
        if (!enrollSetup) {
          const setup = await startMfaEnrollment(password);
          setEnrollSetup({ secret: setup.secret, uri: setup.uri });
          setCode("");
          return;
        }
        const codes = await completeMfaEnrollment(code);
        setEnrollment({ next: redirectTo, codes });
        setCode("");
        return;
      }
      if (mfaChallenge) {
        // Second step of the two-factor login: verify the code (or a
        // single-use recovery code) against the pending mfa_token. Success
        // flips isAuthenticated and the effect above redirects.
        await submitMfaCode(code, useRecoveryCode ? { recovery: true } : undefined);
        return;
      }
      const authenticated = await login(username, password);
      if (!authenticated) return; // mfa_required — the challenge UI takes over
      router.push(redirectTo);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Login failed");
    } finally {
      setLoading(false);
    }
  }

  if (enrollment) {
    return (
      <section className="glass-card p-8 w-full max-w-md space-y-4">
        <h1 className="text-2xl font-bold">کدهای بازیابی ورود</h1>
        <p>این کدها فقط همین‌بار نمایش داده می‌شوند. آن‌ها را در جای امن ذخیره کنید. هر کد برای یک ورود است.</p>
        <ul dir="ltr" className="grid grid-cols-2 gap-2 text-center font-mono">
          {enrollment.codes.map(item => <li key={item}>{item}</li>)}
        </ul>
        <a className="block text-primary-500" href={enrollment.next}>کدها را ذخیره کردم، ادامه</a>
      </section>
    );
  }

  return (
    <div className="w-full max-w-md">
      <div className="glass-card p-8">
        <h1 className="text-2xl font-bold mb-6 text-center gradient-text">ورود به سامانه</h1>
        {sessionExpired && !error && (
          <div
            role="status"
            className="bg-amber-500/10 border border-amber-500/30 text-amber-300 px-4 py-2 rounded-lg mb-4 text-sm"
          >
            نشست شما منقضی شده است — لطفاً دوباره وارد شوید.
          </div>
        )}
        {(error || googleErrors[google]) && (
          <div role="alert" className="bg-rose-500/10 border border-rose-500/30 text-rose-400 px-4 py-2 rounded-lg mb-4 text-sm">
            {error || googleErrors[google]}
          </div>
        )}
        <form onSubmit={handleSubmit} className="space-y-4">
          {mfaChallenge && mfaChallenge.enrollmentRequired ? (
            enrollSetup ? (
              <div className="space-y-3">
                <p className="text-sm text-ink-2">کلید را در برنامهٔ رمزساز ثبت کنید و کد آن را وارد کنید</p>
                <div className="p-3 bg-white rounded-2xl w-fit">
                  {enrollQr ? (
                    // eslint-disable-next-line @next/next/no-img-element
                    <img src={enrollQr} alt="کد QR ثبت‌نام MFA" width={180} height={180} className="rounded-xl" />
                  ) : (
                    <div className="w-[180px] h-[180px] flex items-center justify-center text-xs text-ink-3">در حال ساخت QR…</div>
                  )}
                </div>
                <p className="text-xs text-surface-500 break-all font-mono" dir="ltr">کلید مخفی: {enrollSetup.secret}</p>
                <label htmlFor="enroll-code">کد رمزساز</label>
                <input id="enroll-code" dir="ltr" inputMode="numeric" autoComplete="one-time-code" required
                  pattern="[0-9]{6,8}" maxLength={8} value={code} onChange={e => setCode(e.target.value)}
                  className="w-full bg-soft border border-line rounded-lg px-4 py-2" />
              </div>
            ) : (
              <div className="space-y-3">
                <p className="text-sm text-ink-2">
                  نقش این حساب احراز هویت دوملقی را الزامی کرده است. برای صدور کلید TOTP، رمز عبور را تأیید کنید.
                </p>
                <label htmlFor="enroll-password">رمز عبور</label>
                <input id="enroll-password" type="password" autoComplete="current-password" required
                  value={password} onChange={(e) => setPassword(e.target.value)}
                  className="w-full bg-soft border border-line rounded-lg px-4 py-2" />
              </div>
            )
          ) : mfaChallenge && google !== "mfa" ? <div className="space-y-3">
            <p className="text-sm text-ink-2">
              این حساب با احراز هویت دوملقی محافظت می‌شود. کد تأیید را وارد کنید.
            </p>
            <label htmlFor="mfa-code">
              {mfaChallenge.method === "email" ? "کد ارسال‌شده به ایمیل" : mfaChallenge.method === "telegram" ? "کد ارسال‌شده در تلگرام" : "کد رمزساز (Authenticator)"}
            </label>
            <input id="mfa-code" dir="ltr" inputMode={useRecoveryCode ? "text" : "numeric"} autoComplete="one-time-code" required
              pattern={useRecoveryCode ? undefined : "[0-9]{6,8}"} maxLength={useRecoveryCode ? 32 : 8}
              value={code} onChange={e => setCode(e.target.value)}
              className="w-full bg-soft border border-line rounded-lg px-4 py-2" />
            {!mfaChallenge.enrollmentRequired && (
              <button type="button" disabled={loading} className="text-primary-500 text-sm"
                onClick={() => { setUseRecoveryCode(!useRecoveryCode); setCode(""); setError(""); }}>
                {useRecoveryCode ? "استفاده از کد رمزساز" : "استفاده از کد بازیابی"}
              </button>
            )}
            <button type="button" disabled={loading} className="text-primary-500 text-sm"
              onClick={() => { cancelMfaChallenge(); setCode(""); setError(""); }}>
              بازگشت به ورود با رمز عبور
            </button>
          </div> : google === "mfa" && challenge?.method ? <div className="space-y-3">
            {challenge.secret && <p>این کلید را در برنامهٔ رمزساز وارد کنید <bdi>{challenge.secret}</bdi></p>}
            <label htmlFor="google-code">
              {useRecoveryCode ? "کد بازیابی" : `کد تأیید ${challenge.method === "email" ? "ایمیل" : challenge.method === "telegram" ? "تلگرام" : "رمزساز"}`}
            </label>
            <input id="google-code" dir="ltr" inputMode={useRecoveryCode ? "text" : "numeric"} autoComplete="one-time-code" required
              pattern={useRecoveryCode ? undefined : "[0-9]{6,8}"} maxLength={useRecoveryCode ? 32 : 8}
              value={code} onChange={e => setCode(e.target.value)}
              className="w-full bg-soft border border-line rounded-lg px-4 py-2" />
            {!challenge.secret && <button type="button" disabled={loading} className="text-primary-500"
              onClick={() => { setUseRecoveryCode(!useRecoveryCode); setCode(""); setError(""); }}>
              {useRecoveryCode ? "استفاده از کد تأیید" : "استفاده از کد بازیابی"}
            </button>}
          </div> : <>
          <div>
            <label htmlFor="login-username" className="block text-sm text-ink-2 mb-1">نام کاربری</label>
            <input
              id="login-username"
              type="text"
              autoComplete="username"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              className="w-full bg-soft border border-line rounded-lg px-4 py-2.5 text-ink placeholder:text-ink-3 focus:outline-none focus:border-primary-500 transition"
              placeholder="نام کاربری خود را وارد کنید"
              required
            />
          </div>
          <div>
            <label htmlFor="login-password" className="block text-sm text-ink-2 mb-1">رمز عبور</label>
            <input
              id="login-password"
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="w-full bg-soft border border-line rounded-lg px-4 py-2.5 text-ink placeholder:text-ink-3 focus:outline-none focus:border-primary-500 transition"
              placeholder="رمز عبور خود را وارد کنید"
              required
            />
          </div>
          </>}
          <button
            type="submit"
            disabled={loading}
            className="w-full bg-primary-600 hover:bg-primary-500 disabled:opacity-50 text-white rounded-lg py-2.5 font-medium transition"
          >
            {loading ? "در حال ورود..." : "ورود"}
          </button>
        </form>
        <div className="mt-5">
          <div className="relative flex items-center gap-3 text-ink-3 text-xs before:flex-1 before:h-px before:bg-line after:flex-1 after:h-px after:bg-line">
            یا
          </div>
          <a
            href={`/api/v1/auth/google/redirect?redirect=${encodeURIComponent(redirectTo)}`}
            className="mt-3 w-full flex items-center justify-center gap-2.5 bg-soft hover:bg-elevated border border-line rounded-lg px-4 py-2.5 text-ink text-sm font-medium transition"
          >
            <svg width="18" height="18" viewBox="0 0 48 48" aria-hidden="true">
              <path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z"/>
              <path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z"/>
              <path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z"/>
              <path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z"/>
            </svg>
            ورود با Google
          </a>
        </div>
        <p className="text-center text-sm text-ink-3 mt-6">
          حساب کاربری ندارید؟{" "}
          <Link href="/auth/register" className="text-primary-500 hover:text-primary-400">
            ثبت‌نام کنید
          </Link>
        </p>
      </div>
    </div>
  );
}

export default function LoginPage() {
  return (
    <div className="min-h-screen bg-canvas text-ink font-sans flex items-center justify-center p-6" dir="rtl">
      <Suspense fallback={
        <div className="w-full max-w-md">
          <div className="glass-card p-8 text-center text-ink-3">
            <p className="text-3xl mb-2">⏳</p>
            <p>در حال بارگذاری...</p>
          </div>
        </div>
      }>
        <LoginForm />
      </Suspense>
    </div>
  );
}
