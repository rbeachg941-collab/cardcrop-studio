import * as Sentry from "@sentry/nextjs";

const dsn = process.env.NEXT_PUBLIC_SENTRY_DSN;

Sentry.init({
  dsn,
  // With no DSN the SDK is disabled, so local runs work without a Sentry project.
  enabled: Boolean(dsn),
  environment: process.env.NEXT_PUBLIC_VERCEL_ENV ?? process.env.NODE_ENV,
  // Full tracing in dev for debugging; sampled at 10% elsewhere to limit event volume.
  tracesSampleRate: process.env.NODE_ENV === "development" ? 1.0 : 0.1,
  // Card images and session cookies must never leave the app, so drop user info, cookies and bodies.
  dataCollection: { userInfo: false, cookies: false, httpBodies: [] },
  integrations: [Sentry.replayIntegration()],
  // Errors-only replay: no routine sessions are recorded, but every error captures one.
  replaysSessionSampleRate: 0,
  replaysOnErrorSampleRate: 1.0,
});

export const onRouterTransitionStart = Sentry.captureRouterTransitionStart;
