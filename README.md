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

| Variable | Source |
| --- | --- |
| `APP_PASSWORD`, `SESSION_SECRET` | This app |
| `NEON_AUTH_BASE_URL`, `NEON_AUTH_COOKIE_SECRET` | Neon Auth (not in the public v3 tree; wired from the current Neon Auth Next SDK) |
| `DATABASE_URL` | CardEnhance. When unset, PGLite is used (same fallback CardEnhance uses) |
| `BLOB_READ_WRITE_TOKEN` | Vercel Blob image store |
| `REPLICATE_API_TOKEN`, `REPLICATE_UPSCALE_MODEL`, `REPLICATE_IMAGE_MODEL` | Card-Enhancer token + optional model overrides |
| `XAI_API_KEY`, `XAI_MODEL`, `XAI_IMAGE_MODEL`, `ENABLE_VISION` | CardEnhance / xAI |
| `RESTORATION_API_URL`, `RESTORATION_API_KEY`, `MAX_IMAGE_BYTES` | cardenhance-v3 |
| `HF_TOKEN`, `HUGGINGFACE_HUB_TOKEN`, `HF_SPACE_URL` | CardEnhance PaddleOCR-VL |
| `SLACK_BOT_TOKEN`, `SLACK_CHANNEL`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | CardEnhance |
| `CLOUDFLARE_TUNNEL_URL`, `CLOUDFLARE_TUNNEL_TOKEN` | CardEnhance price tunnel |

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
