# CardCrop Studio

One Next.js 16 app for trading-card scans. It replaces three overlapping projects with six signed-in workspaces:

- Card Suite Unified (`/suite`)
- AI Card Auto-Enhancer (`/auto-enhance`)
- Card Batch Workbench (`/batch`)
- Single Card Editor (`/editor`)
- Create & Edit Images (`/create`)
- Card Assistant (`/assistant`)

Sign in with `APP_PASSWORD` or with Neon Auth (`NEON_AUTH_BASE_URL` + `NEON_AUTH_COOKIE_SECRET`) before any paid API route runs.

## Export geometry

Mode: **Padding only, no crop, no stretch, centered.**

The source bitmap stays at scale 1. It is centered on a white portrait canvas of aspect 5:7 (2.5 in × 3.5 in). The tight side is 5% larger than the source and never closer than 5 px. The other side is the integer 5:7 pair.

Width binds when `srcWidth * 7 >= srcHeight * 5` (that is, `w/h >= 5/7`). Otherwise height binds.

```
ceil(n * 21/20)       = floor((n * 21 + 19) / 20)
roundHalfUp(n * a/b)  = floor((n * a + floor(b/2)) / b)

width binds:  W = max(ceil(w * 21/20), w + 10)
              H = roundHalfUp(W * 7/5)
height binds: H = max(ceil(h * 21/20), h + 10)
              W = roundHalfUp(H * 5/7)
```

If rounding leaves a side inside the 5 px margin, that side is lifted to `image + 10` and its pair is re-derived. The four reference scans already clear the margin:

| Source | Canvas | Binds |
| --- | --- | --- |
| 2132×2544 | 2239×3135 | width |
| 1916×2984 | 2239×3134 | height |
| 1714×2342 | 1800×2520 | width |
| 2120×3078 | 2309×3232 | height |

Placement is `offset = (canvas - source) / 2`. `npm test` locks those four sizes.

## Environment

Names only are listed in `.env.example`. Values stay in the host, never in git.

| Variable | Used for | Source project |
| --- | --- | --- |
| `APP_PASSWORD` | Password gate | This app (allowed alternative to Neon Auth) |
| `SESSION_SECRET` | Optional HMAC key; falls back to `APP_PASSWORD` | This app |
| `NEON_AUTH_BASE_URL` | Managed Neon Auth | Neon Auth (the v3 repo does not currently ship it) |
| `NEON_AUTH_COOKIE_SECRET` | Neon Auth cookie secret, 32+ characters | Neon Auth |
| `DATABASE_URL` | Neon Postgres library and batches | CardEnhance |
| `BLOB_READ_WRITE_TOKEN` | Vercel Blob image storage | Requested unified store (not present in the public v3 tree) |
| `REPLICATE_API_TOKEN` | Upscale and image generation | Card-Enhancer `Settings.REPLICATE_API_TOKEN` |
| `REPLICATE_UPSCALE_MODEL` | Optional; default `nightmareai/real-esrgan` | This app, token from Card-Enhancer |
| `REPLICATE_IMAGE_MODEL` | Optional; default `black-forest-labs/flux-schnell` | This app, token from Card-Enhancer |
| `RUNPOD_API_KEY` | Runpod Serverless API key (restricted to the enhance endpoint) | Runpod console → Settings → API Keys |
| `RUNPOD_ENDPOINT_ID` | Queue endpoint running [cardcrop-runpod-worker](https://github.com/rbeachg941-collab/cardcrop-runpod-worker) | Runpod Serverless |
| `XAI_API_KEY` | Vision OCR, assistant, image generate/edit | CardEnhance |
| `XAI_MODEL` | Optional chat/vision model; default `grok-4.5` | CardEnhance hard-coded `grok-4.5` |
| `XAI_IMAGE_MODEL` | Optional; default `grok-imagine-image-2.0` | xAI images API |
| `ENABLE_VISION` | Set `false` to refuse vision OCR | CardEnhance |
| `RESTORATION_API_URL` | GPU restore proxy base URL | cardenhance-v3 |
| `RESTORATION_API_KEY` | Bearer token for that proxy | cardenhance-v3 |
| `MAX_IMAGE_BYTES` | Restore upload cap, max 4000000 | cardenhance-v3 |
| `HF_TOKEN` / `HUGGINGFACE_HUB_TOKEN` | PaddleOCR-VL | CardEnhance |
| `HF_SPACE_URL` | Optional Paddle space | CardEnhance |
| `SLACK_BOT_TOKEN`, `SLACK_CHANNEL` | Batch notify | CardEnhance |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | Batch notify | CardEnhance |
| `CLOUDFLARE_TUNNEL_URL`, `CLOUDFLARE_TUNNEL_TOKEN` | Price-page fetch tunnel | CardEnhance |

## Runpod GPU upscale

`POST /api/runpod/enhance` takes `{ imageBase64, scale: 2 | 4, outputFormat, maxOutputLongEdge }`,
submits a `/run` job to `RUNPOD_ENDPOINT_ID`, and returns `202 { jobId }`. The browser polls
`GET /api/runpod/status/:jobId` until `COMPLETED`; the result comes back as a Vercel Blob URL when
`BLOB_READ_WRITE_TOKEN` is set, otherwise inline base64. Both routes sit behind the session gate
(401 without a session) and return `503 Runpod not configured` until both env vars exist. The worker
(Real-ESRGAN x2plus / x4plus via spandrel, weights baked at build) lives in
`rbeachg941-collab/cardcrop-runpod-worker` and deploys with Runpod's GitHub integration.

## What was not ported

- **cardenhance-v3 has no Neon Auth, Neon Postgres, or Vercel Blob in the public tree.** It is a GPU restore proxy plus the browser adaptive pipeline. Neon Auth and Blob are implemented here from their current APIs; Postgres follows CardEnhance's `DATABASE_URL`.
- **YOLO / ONNX weights and wasm** (`yolo26n.onnx`, `card-det.onnx`, `ort-wasm`, tesseract core) were left in CardEnhance. They are tens of megabytes. Contour crop and the v3 adaptive deskew run without them.
- **PGLite fallback.** CardEnhance embeds Postgres in the browser when `DATABASE_URL` is empty. This app returns a clear error instead, so a missing Neon URL is not hidden by an in-memory database.
- **Cloudflare R2.** CardEnhance can store objects in R2. This app stores images in Vercel Blob.
- **Three.js holographic backdrop** in Card-Enhancer (`HolographicBackground.tsx`). It failed production typecheck on unused locals and does not change pixels. Foil preservation in the pixel enhancer was ported.
- **Python FastAPI / DCPT training stack** in Card-Enhancer. Enhancement settings run in the browser port of `enhance.ts`. Replicate is the hosted upscale path the Python settings only stored a token for.
- **TanStack Start, better-auth schema, and the `out/` static export** that made CardEnhance miss `routes-manifest.json`. This app is App Router and does not set `output: "export"`.

## Scripts

```bash
npm test
npm run lint
npm run typecheck
npm run build
```

Node 24 is required. Vercel should use the repository root and the default Next.js build.
