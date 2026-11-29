"use client";

import { useState } from "react";
import JSZip from "jszip";
import { Shell } from "@/components/shell";
import type { CardIdentity, EnhancementSettings } from "@/lib/cards/types";
import { defaultSettings } from "@/lib/cards/types";
import {
  canvasFromImageData,
  downloadCanvas,
  imageDataFromPixels,
  fitLongEdge,
  loadImageElement,
  paintPaddedCard,
  readImageData,
} from "@/lib/client/image";
import { postJson } from "@/lib/client/http";
import { rememberCard } from "@/lib/client/memory";
import { autoCropCard } from "@/lib/image/detect";
import { detectCards, rectifyCard } from "@/lib/image/detect-sheet";
import { processPixels } from "@/lib/image/enhance";
import { identifyCard } from "@/lib/ocr/identify";
import type { PriceQuote } from "@/lib/prices";

type ItemStatus = "pending" | "processing" | "completed" | "error";

type BatchCard = {
  id: string;
  index: number;
  canvas: HTMLCanvasElement;
  thumbnail: string;
  width: number;
  height: number;
  identity?: Partial<CardIdentity>;
  soldUrl?: string;
};

type BatchImage = {
  id: string;
  file: File;
  status: ItemStatus;
  error?: string;
  cards: BatchCard[];
};

const IMAGE = /\.(jpe?g|png|webp)$/i;
const SOURCE_EDGE = 1800;
const THUMB_WIDTH = 120;

const batchDefaults: EnhancementSettings = {
  ...defaultSettings,
  visionOcr: false,
  identifyCards: true,
  bilateral: true,
  clahe: true,
};

function titleFrom(identity: Partial<CardIdentity> | undefined, filename: string) {
  const parts = [
    identity?.year,
    identity?.manufacturer,
    identity?.player,
    identity?.set,
    identity?.number,
    identity?.parallel,
  ].filter((part) => part != null && String(part).trim());
  return parts.length ? parts.join(" ") : filename.replace(/\.[^.]+$/, "");
}

function baseName(filename: string) {
  return filename.replace(/\.[^.]+$/, "");
}

function cardFileName(image: BatchImage, card: BatchCard) {
  return `${baseName(image.file.name)}-card-${card.index + 1}.png`;
}

function patchImage(list: BatchImage[], id: string, change: Partial<BatchImage>) {
  return list.map((image) => (image.id === id ? { ...image, ...change } : image));
}

function thumbnailOf(canvas: HTMLCanvasElement) {
  const thumb = document.createElement("canvas");
  thumb.width = THUMB_WIDTH;
  thumb.height = Math.round((canvas.height * THUMB_WIDTH) / canvas.width);
  const ctx = thumb.getContext("2d");
  if (!ctx) throw new Error("Canvas unavailable");
  ctx.imageSmoothingQuality = "high";
  ctx.drawImage(canvas, 0, 0, thumb.width, thumb.height);
  return thumb.toDataURL("image/jpeg", 0.85);
}

async function filesFromZip(file: File): Promise<File[]> {
  const zip = await JSZip.loadAsync(await file.arrayBuffer());
  const images: File[] = [];
  const entries = Object.values(zip.files).filter((entry) => !entry.dir && IMAGE.test(entry.name));
  for (const entry of entries) {
    const blob = await entry.async("blob");
    const name = entry.name.split("/").pop() || entry.name;
    images.push(new File([blob], name, { type: blob.type || "application/octet-stream" }));
  }
  return images;
}

async function processImage(file: File, settings: EnhancementSettings): Promise<BatchCard[]> {
  const image = await loadImageElement(file);
  const fitted = fitLongEdge(image.naturalWidth, image.naturalHeight, SOURCE_EDGE);
  const source = readImageData(image, fitted.width, fitted.height);

  let regions: ImageData[] = [source];
  if (settings.autoCrop) {
    const detections = await detectCards(source);
    regions =
      detections.length > 1
        ? detections.map((detection) => rectifyCard(source, detection))
        : [(await autoCropCard(source)).image];
  }

  const cards: BatchCard[] = [];
  for (const [index, region] of regions.entries()) {
    const processed = processPixels(region.data, region.width, region.height, settings);
    const enhanced = imageDataFromPixels(processed.data, region.width, region.height);
    const painted = paintPaddedCard(canvasFromImageData(enhanced), enhanced.width, enhanced.height);

    let identity: Partial<CardIdentity> | undefined;
    let soldUrl: string | undefined;
    if (settings.identifyCards || settings.visionOcr) {
      const idn = await identifyCard(enhanced, file.name, { vision: settings.visionOcr });
      identity = idn.identity;
      rememberCard({
        filename: regions.length > 1 ? `${file.name} (card ${index + 1})` : file.name,
        identity: idn.identity,
        savedAt: Date.now(),
      });
      if (settings.visionOcr && (identity.player || identity.year || identity.manufacturer)) {
        const prices = await postJson<PriceQuote>("/api/prices", { identity });
        soldUrl = prices.ebaySoldUrl;
      }
    }

    cards.push({
      id: crypto.randomUUID(),
      index,
      canvas: painted.canvas,
      thumbnail: thumbnailOf(painted.canvas),
      width: painted.spec.width,
      height: painted.spec.height,
      identity,
      soldUrl,
    });
  }
  return cards;
}

function downloadBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}

export function BatchWorkbench() {
  const [images, setImages] = useState<BatchImage[]>([]);
  const [settings, setSettings] = useState<EnhancementSettings>(batchDefaults);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");

  const completed = images.filter((image) => image.status === "completed");
  const cardTotal = completed.reduce((sum, image) => sum + image.cards.length, 0);
  const runnable = images.some((image) => image.status === "pending" || image.status === "error");

  async function addFiles(list: FileList | File[]) {
    const accepted: File[] = [];
    for (const file of Array.from(list)) {
      if (file.size > 50 * 1024 * 1024 && !file.name.toLowerCase().endsWith(".zip")) {
        setError(`${file.name} is over 50 MB`);
        continue;
      }
      if (file.name.toLowerCase().endsWith(".zip") || file.type.includes("zip")) {
        if (file.size > 200 * 1024 * 1024) {
          setError(`${file.name} is over 200 MB`);
          continue;
        }
        const extracted = await filesFromZip(file);
        if (!extracted.length) setError(`${file.name} had no jpeg, png, or webp files`);
        accepted.push(...extracted);
      } else if (IMAGE.test(file.name) || file.type.startsWith("image/")) {
        accepted.push(file);
      } else {
        setError(`${file.name} is not a jpeg, png, webp, or zip`);
      }
    }
    setImages((current) => [
      ...current,
      ...accepted.map((file) => ({ id: crypto.randomUUID(), file, status: "pending" as const, cards: [] })),
    ]);
  }

  async function run() {
    const queue = images.filter((image) => image.status === "pending" || image.status === "error");
    if (!queue.length) return;
    setError("");
    for (const [position, image] of queue.entries()) {
      setBusy(`Processing ${position + 1} of ${queue.length}…`);
      setImages((current) => patchImage(current, image.id, { status: "processing", error: undefined }));
      try {
        const cards = await processImage(image.file, settings);
        setImages((current) => patchImage(current, image.id, { status: "completed", cards }));
      } catch (err) {
        const message = err instanceof Error ? err.message : "Failed";
        setImages((current) => patchImage(current, image.id, { status: "error", error: message, cards: [] }));
      }
    }
    setBusy("");
  }

  async function downloadAll() {
    const zip = new JSZip();
    const seen = new Map<string, number>();
    for (const image of completed) {
      for (const card of image.cards) {
        const blob = await new Promise<Blob | null>((resolve) => card.canvas.toBlob(resolve, "image/png"));
        if (!blob) continue;
        const name = cardFileName(image, card);
        const count = seen.get(name) ?? 0;
        seen.set(name, count + 1);
        zip.file(count ? name.replace(/\.png$/, `-${count + 1}.png`) : name, blob);
      }
    }
    downloadBlob(await zip.generateAsync({ type: "blob" }), "card-batch.zip");
  }

  function saveCard(image: BatchImage, card: BatchCard) {
    downloadCanvas(card.canvas, cardFileName(image, card)).catch((err: Error) => setError(err.message));
  }

  function csv() {
    const lines = ["filename,title,player,year,manufacturer,set,number,parallel,output_width,output_height,ebay_sold_url"];
    for (const image of completed) {
      for (const card of image.cards) {
        const cells = [
          cardFileName(image, card),
          titleFrom(card.identity, image.file.name),
          card.identity?.player ?? "",
          card.identity?.year ?? "",
          card.identity?.manufacturer ?? "",
          card.identity?.set ?? "",
          card.identity?.number ?? "",
          card.identity?.parallel ?? "",
          card.width,
          card.height,
          card.soldUrl ?? "",
        ].map((value) => `"${String(value).replace(/"/g, '""')}"`);
        lines.push(cells.join(","));
      }
    }
    downloadBlob(new Blob([lines.join("\n")], { type: "text/csv" }), "ebay-listings.csv");
  }

  return (
    <Shell>
      <p className="kicker">Card Batch Workbench</p>
      <h1>Scanner drop to listing sheet.</h1>
      <section className="info-box">
        <strong>What batch processing does</strong>
        <p className="muted">
          Each photo is scanned for every card on it. Each card is cropped and straightened, enhanced with the same
          filters as the single scanner (CLAHE local contrast, bilateral smoothing, sharpening and your other settings),
          then padded to 5:7. Each result gets a thumbnail, a card count, and its own Save button.
        </p>
        <ol className="muted">
          <li><b>Add images:</b> choose photos that contain cards, or a ZIP of them.</li>
          <li><b>Run batch:</b> each photo is detected, corrected and enhanced in turn.</li>
          <li><b>Review results:</b> check thumbnails and card counts. Status shows pending, processing, completed or error.</li>
          <li><b>Save results:</b> save one card at a time, or use Download All Processed for every completed card in one ZIP.</li>
        </ol>
        <p className="muted">
          Good for binders and collections: every card comes out at the same 5:7 size without manual cropping.
        </p>
      </section>
      {error ? <p className="error">{error}</p> : null}
      {busy ? <p className="ok">{busy}</p> : null}
      <div
        className="drop"
        onDragOver={(event) => event.preventDefault()}
        onDrop={(event) => {
          event.preventDefault();
          void addFiles(event.dataTransfer.files).catch((err: Error) => setError(err.message));
        }}
      >
        <input
          type="file"
          multiple
          accept="image/jpeg,image/png,image/webp,.zip,application/zip"
          onChange={(event) => {
            if (event.target.files) void addFiles(event.target.files).catch((err: Error) => setError(err.message));
          }}
        />
        <p className="muted">
          {images.length} image{images.length === 1 ? "" : "s"} · {cardTotal} card{cardTotal === 1 ? "" : "s"} processed
        </p>
      </div>
      <div className="row" style={{ margin: "0.8rem 0", flexWrap: "wrap" }}>
        <label className="row"><input type="checkbox" checked={settings.autoCrop} onChange={(event) => setSettings({ ...settings, autoCrop: event.target.checked })} /> YOLO / sheet detect</label>
        <label className="row"><input type="checkbox" checked={settings.clahe} onChange={(event) => setSettings({ ...settings, clahe: event.target.checked })} /> CLAHE contrast</label>
        <label className="row"><input type="checkbox" checked={settings.bilateral} onChange={(event) => setSettings({ ...settings, bilateral: event.target.checked })} /> Bilateral smooth</label>
        <label className="row"><input type="checkbox" checked={settings.sharpening} onChange={(event) => setSettings({ ...settings, sharpening: event.target.checked })} /> Sharpen</label>
        <label className="row"><input type="checkbox" checked={settings.blemishRemoval} onChange={(event) => setSettings({ ...settings, blemishRemoval: event.target.checked })} /> Blemish</label>
        <label className="row"><input type="checkbox" checked={settings.preserveHolographic} onChange={(event) => setSettings({ ...settings, preserveHolographic: event.target.checked })} /> Keep foil</label>
        <label className="row"><input type="checkbox" checked={settings.identifyCards} onChange={(event) => setSettings({ ...settings, identifyCards: event.target.checked })} /> Local OCR</label>
        <label className="row"><input type="checkbox" checked={settings.visionOcr} onChange={(event) => setSettings({ ...settings, visionOcr: event.target.checked })} /> xAI vision + eBay</label>
      </div>
      <div className="row" style={{ margin: "0.8rem 0", flexWrap: "wrap" }}>
        <button className="btn" type="button" disabled={!runnable || !!busy} onClick={() => void run()}>Run batch</button>
        <button className="btn-ghost" type="button" disabled={!completed.length} onClick={() => void downloadAll().catch((err: Error) => setError(err.message))}>Download All Processed</button>
        <button className="btn-ghost" type="button" disabled={!cardTotal} onClick={csv}>eBay CSV</button>
        <button
          className="btn-ghost"
          type="button"
          disabled={!completed.length}
          onClick={() => {
            void postJson("/api/batch", {
              fileCount: completed.length,
              status: images.some((image) => image.status === "error") ? "failed" : "completed",
              metadata: {
                names: images.map((image) => ({
                  name: image.file.name,
                  status: image.status,
                  cards: image.cards.length,
                  output: image.cards[0] ? `${image.cards[0].width}x${image.cards[0].height}` : null,
                })),
              },
            })
              .then(() => setBusy("Batch row saved in Neon."))
              .catch((err: Error) => setError(err.message));
          }}
        >
          Save batch
        </button>
        <button
          className="btn-ghost"
          type="button"
          disabled={!completed.length}
          onClick={() => {
            void postJson("/api/notify", { text: `CardCrop batch finished: ${cardTotal} cards from ${completed.length} of ${images.length} images.` })
              .then(() => setBusy("Slack/Telegram notice sent when those tokens are set."))
              .catch((err: Error) => setError(err.message));
          }}
        >
          Notify
        </button>
      </div>
      <table className="table">
        <thead>
          <tr><th>File</th><th>Status</th><th>Cards</th><th>Results</th></tr>
        </thead>
        <tbody>
          {images.map((image) => (
            <tr key={image.id}>
              <td>{image.file.name}</td>
              <td>
                <span className={`status ${image.status}`}>{image.status}</span>
                {image.error ? <div className="error-text">{image.error}</div> : null}
              </td>
              <td>{image.status === "completed" ? image.cards.length : "—"}</td>
              <td>
                {image.cards.length ? (
                  <div className="batch-cards">
                    {image.cards.map((card) => (
                      <div className="batch-card" key={card.id}>
                        {/* eslint-disable-next-line @next/next/no-img-element -- in-memory data URL thumbnail */}
                        <img src={card.thumbnail} alt={`Card ${card.index + 1} from ${image.file.name}`} />
                        <span title={titleFrom(card.identity, image.file.name)}>
                          Card {card.index + 1} · {card.width}×{card.height}
                        </span>
                        <button className="btn-ghost" type="button" onClick={() => saveCard(image, card)}>Save</button>
                      </div>
                    ))}
                  </div>
                ) : (
                  "—"
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </Shell>
  );
}
