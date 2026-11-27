"use client";

import { useEffect, useRef } from "react";
import { assetUrl, type QcStatus } from "@/lib/client/engine";

export function QcBadge({ status }: { status: QcStatus | null | undefined }) {
  if (!status) return <span className="badge">—</span>;
  return <span className={`badge ${status}`}>{status === "pass" ? "QC pass" : status === "review" ? "QC review" : "QC fail"}</span>;
}

export function StatusBadge({ status }: { status: string }) {
  const tone =
    status === "ready" || status === "published" || status === "done" || status === "approved" || status === "listed"
      ? "pass"
      : status === "failed"
        ? "fail"
        : status === "needs_review" || status === "partial"
          ? "review"
          : "";
  return <span className={`badge ${tone}`}>{status.replace(/_/g, " ")}</span>;
}

export function CardImage({ id, alt, className = "card-img" }: { id: string | null | undefined; alt: string; className?: string }) {
  const src = assetUrl(id);
  if (!src) return <div className={className} aria-label={`${alt} (none)`} />;
  // Engine assets are private and already sized; the Next image optimizer cannot fetch them.
  // eslint-disable-next-line @next/next/no-img-element
  return <img className={className} src={src} alt={alt} loading="lazy" />;
}

export function Confidence({ value }: { value: number | undefined }) {
  if (value == null) return null;
  const tone = value >= 0.8 ? "ok" : value >= 0.5 ? "warn" : "error-text";
  return <span className={`confidence ${tone}`} title="OCR confidence">{Math.round(value * 100)}%</span>;
}

/** Calls `tick` every `ms` while `active` is true, starting immediately. */
export function usePoll(tick: () => Promise<unknown> | void, active: boolean, ms = 2500) {
  const latest = useRef(tick);
  useEffect(() => {
    latest.current = tick;
  });
  useEffect(() => {
    if (!active) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const run = async () => {
      try {
        await latest.current();
      } finally {
        if (!stopped) timer = setTimeout(run, ms);
      }
    };
    timer = setTimeout(run, ms);
    return () => {
      stopped = true;
      if (timer) clearTimeout(timer);
    };
  }, [active, ms]);
}

export function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}
