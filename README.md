# CardCrop Studio

One Next.js 16 app for trading-card scans, plus a Python seller engine in `engine/`. Seven signed-in workspaces at the repo root:

- `/suite` — Card Suite Unified
- `/auto-enhance` — AI Card Auto-Enhancer (YOLO crop + adaptive pipeline + Real-ESRGAN / Replicate / GPU restore)
- `/batch` — Card Batch Workbench (YOLO sheet detect, local OCR, xAI vision, eBay CSV)
- `/editor` — Single Card Editor (YOLO, perspective, enhance, Real-ESRGAN, local OCR, xAI)
- `/create` — Create & Edit Images (xAI / Replicate)
- `/seller` — Seller Studio (batch photos → engine queue → review → eBay Sell API)
- `/assistant` — Card Assistant (xAI)

Sign in with `APP_PASSWORD`, or Neon Auth when `NEON_AUTH_BASE_URL` and `NEON_AUTH_COOKIE_SECRET` are set.

## Seller engine

```mermaid
flowchart TD
  A[Next.js Seller Studio] --> B[FastAPI Engine]
  B --> C[Batch Processing Queue]
  C --> D[OpenCV Detection]
  C --> E[YOLO Segmentation]
  D --> F[Perspective Rectification]
  E --> F
  F --> G[Enhancement and Quality Control]
  G --> H[Wrestling Card OCR]
  H --> I[Inventory Database]
  I --> J[Market Comparables]
  J --> K[Listing Review]
  K --> L[eBay Sell API]
  B --> M[Original Image Storage]
```

| Box | Code |
| --- | --- |
| Seller Studio | `src/app/seller`, `src/components/seller/*`; browser talks only to `/api/engine/*` (`src/app/api/engine/[...path]/route.ts`), which requires a studio session, allow-lists engine routes, adds `X-Engine-Key`, and streams uploads |
| FastAPI Engine | `engine/cardengine/main.py` |
| Batch queue | `engine/cardengine/jobqueue.py` — jobs in the database; Postgres claims with `FOR UPDATE SKIP LOCKED`, SQLite with a conditional update; priorities, exponential-backoff retries, stale-lock reclaim; in-process workers or `python -m cardengine.worker` |
| OpenCV detection | `pipeline/detect_opencv.py` — border-colour, Canny, Otsu and multi-channel edge masks → quads, refined by line fits, scored on rectangularity, 5:7 aspect, size; finds several cards per photo |
| YOLO segmentation | `pipeline/segment_yolo.py` — YOLO11n-seg ONNX (`engine/models/card-seg.onnx`), prototype-mask decode on onnxruntime |
| Rectification | `pipeline/rectify.py` — fuses both detectors (agreement by IoU, sleeve-vs-card nesting, card-shape tie break) and warps to exactly 5:7 |
| Enhancement + QC | `pipeline/enhance.py` (noise-gated NLMeans, colour balance, CLAHE, unsharp, optional tiled Real-ESRGAN x4) and `pipeline/quality.py` (confidence, agreement, aspect, keystone, resolution, sharpness, exposure, glare → pass / review / fail with reasons) |
| Wrestling OCR | `pipeline/ocr.py` (RapidOCR PP-OCR, Tesseract fallback, 180° retry) and `wrestling/parse.py` (≈270-wrestler roster, promotions, Panini/Topps/etc. sets, year, card #, serial /run, RC, auto, relic, slab grader/grade/cert; tolerant of OCR dropping spaces or reading O as 0) |
| Inventory database | `engine/cardengine/db.py` — SQLAlchemy; SQLite (WAL) by default, Postgres via `ENGINE_DATABASE_URL` |
| Market comparables | `engine/cardengine/comps.py` + `handlers.handle_comps` — eBay Browse active listings, Marketplace Insights sold listings when `EBAY_MARKETPLACE_INSIGHTS=true`; relevance filter, IQR outliers, suggested price |
| Listing review | `/v1/listings*` — editable title (80 chars), price, specifics, condition; approval refuses missing fields and failed QC unless overridden |
| eBay Sell API | `engine/cardengine/ebay/client.py` — seller OAuth (HMAC-signed state, refresh tokens in the DB), Media API image upload, Sell Inventory item / location / offer / publish in category 261328 with condition descriptors for raw and graded cards |
| Original storage | `engine/cardengine/storage.py` — content-addressed, never modified; local disk (read-only files) or S3 / R2 |

### Run it locally

```bash
python3.12 -m venv .venv && .venv/bin/pip install -r engine/requirements.txt   # tesseract-ocr is optional
cd engine && ENGINE_API_KEY=dev-key-change-me ../.venv/bin/uvicorn cardengine.main:app --port 8000
# second terminal, repo root
ENGINE_URL=http://127.0.0.1:8000 ENGINE_API_KEY=dev-key-change-me APP_PASSWORD=... npm run dev
```

Open `/seller`. Without `ENGINE_API_KEY` the engine only answers loopback clients.
Container: `docker build -f engine/Dockerfile -t cardcrop-engine .` (Python 3.12, Tesseract, data volume `/data`).
Set `ENGINE_WORKERS=0` on the API and run `python -m cardengine.worker` separately to scale processing.

### Ricoh fi-8170 batch restore (CLI)

Offline duplex sheet-feed cleanup lives in `engine/batch_card_restore.py`. It strips uniform black roller margins without clipping dark card borders, deskews slight feed tilt, removes vertical CIS dust streaks (cross-batch F/B calibration + multi-scale per card), applies highlight-safe LAB tone recovery, optionally 2× Lanczos-upscales when `max(h,w) < 1600`, and writes full-bleed plus eBay 1600×1600 squares.

```bash
python3 engine/batch_card_restore.py /path/to/fi8170_scans /path/to/output
python3 engine/batch_card_restore.py scans/ out/ --zip out/restored.zip --no-upscale
cd engine && python -m pytest tests/test_batch_card_restore.py -q
```

Name duplex sides `*F` / `*B` (or `*-F-topaz*` / `*-B-topaz*`) so front and back CIS strips calibrate separately.

### Vercel deployment

The engine deploys as its own Vercel project with **Root Directory** set to `engine/`. `index.py` exports the FastAPI `app`, and `vercel.json` sets a 300 s function limit (the Hobby maximum).

Set these on the engine project:

| Variable | Value |
| --- | --- |
| `VERCEL_SUPPORT_LARGE_FUNCTIONS` | `1`. The runtime bundle is about 730 MB unzipped (OpenCV, ONNX Runtime, RapidOCR), above the 500 MB standard Python limit. |
| `ENGINE_DATABASE_URL` | Neon Postgres connection string. SQLite is refused on Vercel because `/tmp` is not persistent. |
| `BLOB_READ_WRITE_TOKEN` | Read-write token for a private Vercel Blob store. Originals go to `storage=blob` automatically. |
| `ENGINE_API_KEY` | Same value as `ENGINE_API_KEY` on the Next.js app. |
| `ENGINE_WORKERS` | `0` (default on Vercel). No background threads survive a request. |
| `ENGINE_INLINE_BUDGET_S` | `200` (default on Vercel). `GET /v1/batches` and `GET /v1/batches/{id}` run queued jobs for up to this many seconds, so the studio's polling drives the queue. |
| `EBAY_*` | Same as the local engine. |

Point the Next.js app's `ENGINE_URL` at the engine's Vercel URL. The engine's built-in Real-ESRGAN step stays off (`ENGINE_UPSCALE_MIN_SIDE=0`); 4x upscales go through Runpod (`RUNPOD_*`). Tesseract is not available on Vercel, so OCR uses RapidOCR only.

### eBay setup

1. In the eBay developer portal create a production (or sandbox, `EBAY_ENV=sandbox`) keyset and a RuName whose
   accept URL is `https://<studio>/seller/ebay/callback`.
2. Set `EBAY_CLIENT_ID`, `EBAY_CLIENT_SECRET`, `EBAY_RU_NAME`, and `EBAY_LOCATION_POSTAL_CODE` on the engine.
3. In Seller Studio → eBay, connect the seller account. Offers use the `EBAY_*_POLICY_ID` business policies when
   set, otherwise the account's first fulfillment, payment, and return policy.
4. Sold comparables need eBay's Marketplace Insights API, which eBay grants on application; set
   `EBAY_MARKETPLACE_INSIGHTS=true` once approved. Without it, prices come from matching active listings.

Engine variable names are listed in `engine/.env.example`.

### Segmentation model

`engine/models/card-seg.onnx` is YOLO11n-seg fine-tuned for 60 epochs on
[antokun/pokemon-card-segmentation](https://huggingface.co/datasets/antokun/pokemon-card-segmentation) (CC0, 107 phone
photos, 90 train / 17 val). No public wrestling-card outline dataset exists; the card outline is the same 2.5×3.5 in
shape. Validation mask mAP50-95 ≈ 0.99; through this engine's decoder the fused outline averages IoU 0.971 (minimum
0.952) on the held-out photos. Rebuild or specialise it with `engine/training/train_card_seg.py --extra <your photos>`.

### Tests

```bash
cd engine && python -m pytest -q   # vision on real CC0 photos, parsing, queue, storage, API end to end with a mocked eBay
```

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
| `ENGINE_URL` | Base URL of the FastAPI seller engine | This app (`engine/`) |
| `ENGINE_API_KEY` | Shared key sent as `X-Engine-Key`; set the same value on the engine | This app |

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
- Card-Enhancer **DCPT training** — the browser workspaces enhance in-browser; the seller engine is a new FastAPI service, not that code
- CardEnhance **TanStack Start** and the broken `out/` static export — this app is App Router without `output: "export"`

## Scripts

```bash
npm test
npm run lint
npm run typecheck
npm run build
cd engine && python -m pytest -q && ruff check .
```

Node 24. Deploy from the repo root with the default Next.js settings on Vercel.
