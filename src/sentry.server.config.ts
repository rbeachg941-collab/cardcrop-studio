import * as Sentry from "@sentry/nextjs";

const dsn = process.env.NEXT_PUBLIC_SENTRY_DSN;

Sentry.init({
  dsn,
  // With no DSN the SDK is disabled, so local runs work without a Sentry project.
  enabled: Boolean(dsn),
  environment: process.env.VERCEL_ENV ?? process.env.NODE_ENV,
  // Production/preview: 0.1. Development (`next dev`): 1.0 for full local traces.
  tracesSampleRate: process.env.NODE_ENV === "development" ? 1.0 : 0.1,
  // Card images and session cookies must never leave the app, so drop user info, cookies and bodies.
  dataCollection: { userInfo: false, cookies: false, httpBodies: [] },
  // Serves the client tunnel; only forwards Sentry envelopes for this DSN.
  integrations: [Sentry.serveTunnelIntegration()],
});
