import * as Sentry from "@sentry/nextjs";

// Import per runtime so each bundle only loads the config for the runtime it runs in.
export async function register() {
  if (process.env.NEXT_RUNTIME === "nodejs") {
    await import("./sentry.server.config");
  }

  if (process.env.NEXT_RUNTIME === "edge") {
    await import("./sentry.edge.config");
  }
}

// Next.js looks for this export to forward errors from server components and route handlers.
export const onRequestError = Sentry.captureRequestError;
