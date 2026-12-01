import type { NextConfig } from "next";
import { withSentryConfig } from "@sentry/nextjs/config";

const nextConfig: NextConfig = {
  poweredByHeader: false,
  reactStrictMode: true,
  serverExternalPackages: ["@electric-sql/pglite", "onnxruntime-web", "tesseract.js"],
  headers: async () => [
    {
      source: "/ort/:path*",
      headers: [
        { key: "Cache-Control", value: "public, max-age=31536000, immutable" },
        { key: "Cross-Origin-Resource-Policy", value: "same-origin" },
      ],
    },
    {
      source: "/models/:path*",
      headers: [{ key: "Cache-Control", value: "public, max-age=31536000, immutable" }],
    },
    {
      source: "/ocr/:path*",
      headers: [{ key: "Cache-Control", value: "public, max-age=31536000, immutable" }],
    },
    {
      source: "/tess/:path*",
      headers: [{ key: "Cache-Control", value: "public, max-age=31536000, immutable" }],
    },
  ],
};

export default withSentryConfig(nextConfig, {
  org: "blake-medical",
  project: "cardcrop-studio",
  // Source map upload needs the token; without it the build still succeeds, just without uploads.
  authToken: process.env.SENTRY_AUTH_TOKEN,
  // Keep local builds quiet; show the plugin's output in CI logs.
  silent: !process.env.CI,
  widenClientFileUpload: true,
});
