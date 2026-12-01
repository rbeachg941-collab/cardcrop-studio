import { Suspense } from "react";
import { ResetPasswordPanel } from "@/components/reset-password-panel";

export default function ResetPasswordPage() {
  return (
    <Suspense fallback={<p className="main">Loading…</p>}>
      <ResetPasswordPanel />
    </Suspense>
  );
}
