import * as Sentry from "@sentry/nextjs";

const dsn = process.env.NEXT_PUBLIC_SENTRY_DSN;

Sentry.init({
  dsn,
  // With no DSN the SDK is disabled, so local runs work without a Sentry project.
  enabled: Boolean(dsn),
  environment: process.env.NEXT_PUBLIC_VERCEL_ENV ?? process.env.NODE_ENV,
  // Production/preview: 0.1. Development (`next dev`): 1.0 for full local traces.
  tracesSampleRate: process.env.NODE_ENV === "development" ? 1.0 : 0.1,
  // Card images and session cookies must never leave the app, so drop user info, cookies and bodies.
  dataCollection: { userInfo: false, cookies: false, httpBodies: [] },
  // Route browser envelopes through this app so ad blockers cannot drop them.
  tunnel: true,
  integrations: [Sentry.replayIntegration()],
  // Errors-only replay: no routine sessions are recorded, but every error captures one.
  replaysSessionSampleRate: 0,
  replaysOnErrorSampleRate: 1.0,
});

export const onRouterTransitionStart = Sentry.captureRouterTransitionStart;
