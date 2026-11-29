export type QcStatus = "pass" | "review" | "fail";
export type ItemStatus = "needs_review" | "ready" | "listed" | "sold" | "archived";
export type ListingStatus = "draft" | "approved" | "publishing" | "published" | "failed";

export type Condition =
  | { type: "ungraded"; card_condition: "near_mint_or_better" | "excellent" | "very_good" | "poor" }
  | { type: "graded"; grader: string; grade: string; cert_number?: string };

export type CardFieldValues = {
  wrestler?: string;
  promotion?: string;
  year?: number;
  manufacturer?: string;
  set?: string;
  card_number?: string;
  parallel?: string;
  serial_number?: string;
  print_run?: number;
  rookie?: boolean;
  autograph?: boolean;
  relic?: boolean;
  grader?: string;
  grade?: string;
  cert_number?: string;
  [key: string]: unknown;
};

export type ItemSummary = {
  id: string;
  sku: string;
  batch_id: string | null;
  status: ItemStatus;
  qc_status: QcStatus | null;
  qc_reasons: string[];
  fields: CardFieldValues;
  confidence: Record<string, number>;
  condition: Condition | Record<string, never>;
  suggested_price: number | null;
  front_image_id: string | null;
  back_image_id: string | null;
  front_original_id: string | null;
  back_original_id: string | null;
  created_at: string;
  updated_at: string;
};

export type QcCheck = { name: string; value: number; status: QcStatus; message: string };
export type QcReport = { status: QcStatus; checks: QcCheck[]; reasons: string[] };

export type Comparable = {
  id: number;
  source: "ebay_sold" | "ebay_active";
  title: string;
  price: number;
  shipping: number | null;
  currency: string;
  condition: string | null;
  sold_at: string | null;
  url: string | null;
  image_url: string | null;
  included: boolean;
};

export type CompsSide = { count: number; min: number; p25: number; median: number; p75: number; max: number };

export type Listing = {
  id: string;
  item_id: string;
  status: ListingStatus;
  title: string;
  description: string;
  price: number | null;
  currency: string;
  quantity: number;
  category_id: string;
  aspects: Record<string, string[]>;
  condition: Condition | Record<string, never>;
  ebay_offer_id: string | null;
  ebay_listing_id: string | null;
  error: string | null;
  approved_at: string | null;
  published_at: string | null;
  updated_at: string;
};

export type Job = {
  id: number;
  kind: "process" | "comps" | "publish";
  status: "queued" | "running" | "done" | "failed";
  stage: string | null;
  attempts: number;
  max_attempts: number;
  error: string | null;
  created_at: string;
  finished_at: string | null;
};

export type ItemDetail = ItemSummary & {
  detection: {
    front?: { method: string; confidence: number; agreement: number; fallback: boolean; aspect_error: number } | null;
    back?: { method: string; confidence: number; agreement: number; fallback: boolean; aspect_error: number } | null;
    cards_in_photo?: number;
  };
  qc: { status: QcStatus; front?: QcReport; back?: QcReport | null };
  ocr: Record<string, { engine: string; text: string } | null>;
  evidence: Record<string, string>;
  notes: string;
  quantity: number;
  cost_basis: number | null;
  comps_summary: {
    query?: string;
    sold: CompsSide | null;
    active: CompsSide | null;
    suggested_price: number | null;
    basis: string | null;
    sold_error?: string;
    skipped?: string;
  } | null;
  comparables: Comparable[];
  listing: Listing | null;
  jobs: Job[];
};

export type BatchProgress = {
  id: string;
  name: string;
  pairing: "none" | "alternate";
  status: "queued" | "processing" | "done" | "partial" | "failed";
  photos: number;
  jobs: Record<string, Record<string, number>>;
  items: number;
  created_at: string;
};

export type BatchDetail = BatchProgress & { job_list: Job[]; item_list: ItemSummary[] };

export type EngineHealth = {
  ok: boolean;
  version: string;
  database: string;
  storage: string;
  yolo_seg: { path: string; loaded: "yes" | "no"; error: string | null };
  ocr_engines: string[];
  workers: number;
  queue: Record<string, number>;
  ebay: { configured: boolean; environment: string; insights: boolean };
  auth: string;
};

export type EbayStatus = {
  configured: boolean;
  has_ru_name: boolean;
  connected: boolean;
  environment: string;
  refresh_expires_at?: string | null;
  marketplace_id: string;
  category_id: string;
};

export type Reference = {
  title_limit: number;
  graders: string[];
  grades: string[];
  card_conditions: { value: string; label: string }[];
};

export class EngineError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly problems: string[] = [],
  ) {
    super(message);
  }
}

function describe(body: unknown, status: number): EngineError {
  const data = body as { error?: string; detail?: unknown } | null;
  const detail = data?.detail;
  if (typeof data?.error === "string") return new EngineError(data.error, status);
  if (typeof detail === "string") return new EngineError(detail, status);
  if (detail && typeof detail === "object" && "problems" in detail) {
    const problems = (detail as { problems: string[] }).problems;
    return new EngineError(problems.join("; "), status, problems);
  }
  if (Array.isArray(detail)) {
    const parts = detail.map((entry: { loc?: unknown[]; msg?: string }) =>
      [entry.loc?.slice(1).join("."), entry.msg].filter(Boolean).join(": "),
    );
    return new EngineError(parts.join("; ") || "Invalid request", status);
  }
  return new EngineError(`Engine request failed (${status})`, status);
}

export async function engine<T>(path: string, init: RequestInit & { json?: unknown } = {}): Promise<T> {
  const { json, ...rest } = init;
  const headers = new Headers(rest.headers);
  if (json !== undefined) headers.set("Content-Type", "application/json");
  const response = await fetch(`/api/engine/${path.replace(/^\//, "")}`, {
    cache: "no-store",
    ...rest,
    headers,
    body: json !== undefined ? JSON.stringify(json) : rest.body,
  });
  const body = await response.json().catch(() => null);
  if (!response.ok) throw describe(body, response.status);
  return body as T;
}

export function assetUrl(id: string | null | undefined): string | null {
  return id ? `/api/engine/v1/assets/${encodeURIComponent(id)}` : null;
}

export function money(value: number | null | undefined, currency = "USD"): string {
  if (value == null) return "—";
  return new Intl.NumberFormat("en-US", { style: "currency", currency }).format(value);
}

/** Vercel rejects request bodies over 4.5 MB, so oversize phone photos are re-encoded at full resolution. */
export const UPLOAD_LIMIT = 4_200_000;

export async function fitForUpload(file: File): Promise<{ file: File; reencoded: boolean }> {
  if (file.size <= UPLOAD_LIMIT) return { file, reencoded: false };
  const bitmap = await createImageBitmap(file);
  const canvas = document.createElement("canvas");
  canvas.width = bitmap.width;
  canvas.height = bitmap.height;
  canvas.getContext("2d")!.drawImage(bitmap, 0, 0);
  bitmap.close();
  for (const quality of [0.92, 0.85, 0.78, 0.7]) {
    const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/jpeg", quality));
    if (blob && blob.size <= UPLOAD_LIMIT) {
      return { file: new File([blob], file.name.replace(/\.[^.]+$/, "") + ".jpg", { type: "image/jpeg" }), reencoded: true };
    }
  }
  throw new Error(`${file.name} is too large to upload even after re-encoding`);
}
