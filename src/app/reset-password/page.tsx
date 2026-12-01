import { Suspense } from "react";
import { ResetPasswordPanel } from "@/components/reset-password-panel";

export default function ResetPasswordPage() {
  // useSearchParams in the panel needs a Suspense boundary or the page cannot be statically prerendered.
  return (
    <Suspense fallback={<p className="main">Loading…</p>}>
      <ResetPasswordPanel />
    </Suspense>
  );
}
