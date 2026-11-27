# CardCrop Studio

One Next.js 16 app for trading-card scans. Six signed-in workspaces at the repo root:

- `/suite` — Card Suite Unified
- `/auto-enhance` — AI Card Auto-Enhancer (YOLO crop + adaptive pipeline + Real-ESRGAN / Replicate / GPU restore)
- `/batch` — Card Batch Workbench (YOLO sheet detect, local OCR, xAI vision, eBay CSV)
- `/editor` — Single Card Editor (YOLO, perspective, enhance, Real-ESRGAN, local OCR, xAI)
- `/create` — Create & Edit Images (xAI / Replicate)
- `/assistant` — Card Assistant (xAI)

Sign in with `APP_PASSWORD`, or Neon Auth when `NEON_AUTH_BASE_URL` and `NEON_AUTH_COOKIE_SECRET` are set.

## Export geometry

Mode: **Padding only, no crop, no stretch, centered.**

The source stays at scale 1 on a white 5:7 canvas. The tight side is 5% larger than the source and never closer than 5 px. The other side is the integer 5:7 pair.

Width binds when `srcWidth * 7 >= srcHeight * 5`. Otherwise height binds.

```
ceil(n * 21/20)       = floor((n * 21 + 19) / 20)
roundHalfUp(n * a/b)  = floor((n * a + floor(b/2)) / b)

width binds:  W = max(ceil(w * 21/20), w + 10)
              H = roundHalfUp(W * 7/5)
height binds: H = max(ceil(h * 21/20), h + 10)
              W = roundHalfUp(H * 5/7)
```

Reference scans locked by `npm test`:

| Source | Canvas | Binds |
| --- | --- | --- |
| 2132×2544 | 2239×3135 | width |
| 1916×2984 | 2239×3134 | height |
| 1714×2342 | 1800×2520 | width |
| 2120×3078 | 2309×3232 | height |

## Environment

Names only in `.env.example`.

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

## Ported from the sources

- **cardenhance-v3**: adaptive browser pipeline, GPU restore/health proxy
- **CardEnhance**: YOLO / card-det / Real-ESRGAN ONNX, PP-OCR det+rec, Tesseract, geometry, enhance, identify, prices, notify, Neon + PGLite
- **Card-Enhancer**: batch ZIP uploader flow, Replicate token path, enhancement settings surface

## Intentionally not copied

- CardEnhance **Cloudflare R2** object store — this app stores images in **Vercel Blob** as required
- Card-Enhancer **Three.js holographic backdrop** — decorative only; foil preservation lives in the pixel enhancer
- Card-Enhancer **Python FastAPI / DCPT training** — enhancement runs in-browser; hosted upscale is Replicate
- CardEnhance **TanStack Start** and the broken `out/` static export — this app is App Router without `output: "export"`

## Scripts

```bash
npm test
npm run lint
npm run typecheck
npm run build
```

Node 24. Deploy from the repo root with the default Next.js settings on Vercel.
