"use client";

import { useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";

export function ResetPasswordPanel() {
  const router = useRouter();
  const search = useSearchParams();
  // The emailed link carries the one-time token in the URL. A ?error= param, if present, also means the link is unusable.
  const token = search.get("token") ?? "";
  const linkError = search.get("error");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState("");
  const [done, setDone] = useState(false);
  const [busy, setBusy] = useState(false);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (password !== confirm) {
      setError("Passwords do not match.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const { createAuthClient } = await import("@neondatabase/auth/next");
      const client = createAuthClient();
      const result = await client.resetPassword({ newPassword: password, token });
      if (result.error) {
        setError(result.error.message || "Could not reset password");
        return;
      }
      setDone(true);
      setTimeout(() => router.replace("/login"), 1500);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not reset password");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="main" style={{ width: "min(520px, calc(100% - 2rem))" }}>
      <h1 style={{ fontSize: "2.4rem", margin: "0.2rem 0 0.4rem" }}>Reset password</h1>
      {!token || linkError ? (
        <p className="error">This reset link is invalid or has expired. Request a new one from the sign-in page.</p>
      ) : done ? (
        <p>Password updated. Redirecting to sign-in…</p>
      ) : (
        <form className="panel" onSubmit={submit}>
          {error ? <p className="error">{error}</p> : null}
          <label className="field">
            New password
            <input
              type="password"
              autoComplete="new-password"
              minLength={8}
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              required
            />
          </label>
          <label className="field" style={{ marginTop: "0.6rem" }}>
            Confirm password
            <input
              type="password"
              autoComplete="new-password"
              minLength={8}
              value={confirm}
              onChange={(event) => setConfirm(event.target.value)}
              required
            />
          </label>
          <button className="btn" type="submit" disabled={busy} style={{ marginTop: "0.8rem" }}>
            Update password
          </button>
        </form>
      )}
    </div>
  );
}
