"use client";

import { useCallback, useEffect, useState } from "react";
import { Shell } from "@/components/shell";
import { engine, type EbayStatus, type EngineHealth, type Reference } from "@/lib/client/engine";
import { errorText, usePoll } from "./common";
import { EbayPanel } from "./ebay-panel";
import { Intake } from "./intake";
import { Inventory } from "./inventory";
import { ItemPanel } from "./item-panel";
import { Listings } from "./listings";

type Tab = "intake" | "inventory" | "listings" | "ebay";
const TABS: { id: Tab; label: string }[] = [
  { id: "intake", label: "Intake & queue" },
  { id: "inventory", label: "Inventory" },
  { id: "listings", label: "Listing review" },
  { id: "ebay", label: "eBay" },
];

export function SellerStudio({ initialTab = "intake" }: { initialTab?: Tab }) {
  const [tab, setTab] = useState<Tab>(initialTab);
  const [itemId, setItemId] = useState<string | null>(null);
  const [health, setHealth] = useState<EngineHealth | null>(null);
  const [healthError, setHealthError] = useState("");
  const [reference, setReference] = useState<Reference | null>(null);
  const [ebay, setEbay] = useState<EbayStatus | null>(null);

  const loadHealth = useCallback(async () => {
    try {
      setHealth(await engine<EngineHealth>("health"));
      setHealthError("");
    } catch (reason) {
      setHealth(null);
      setHealthError(errorText(reason));
    }
  }, []);

  const loadEbay = useCallback(() => {
    engine<EbayStatus>("v1/ebay/status").then(setEbay, () => setEbay(null));
  }, []);

  useEffect(() => {
    engine<EngineHealth>("health").then(
      (data) => {
        setHealth(data);
        setHealthError("");
      },
      (reason) => setHealthError(errorText(reason)),
    );
    loadEbay();
    engine<Reference>("v1/reference").then(setReference, () => setReference(null));
  }, [loadHealth, loadEbay]);
  usePoll(loadHealth, true, 15000);

  const openItem = (id: string) => setItemId(id);
  const queued = (health?.queue.queued ?? 0) + (health?.queue.running ?? 0);

  return (
    <Shell>
      <p className="kicker">Seller Studio</p>
      <h1 style={{ margin: "0.2rem 0 0.4rem" }}>Photo to eBay listing, with review at every step</h1>
      <div className="row engine-bar">
        {health ? (
          <>
            <span className={health.ok ? "ok" : "error-text"}>Engine {health.ok ? "online" : "degraded"} v{health.version}</span>
            <span className="muted">· {health.database} · {health.storage} originals</span>
            <span className={health.yolo_seg.loaded === "yes" ? "muted" : "error-text"}>
              · YOLO segmentation {health.yolo_seg.loaded === "yes" ? "loaded" : `unavailable${health.yolo_seg.error ? `: ${health.yolo_seg.error}` : ""}`}
            </span>
            <span className={health.ocr_engines.length ? "muted" : "error-text"}>· OCR {health.ocr_engines.join(", ") || "unavailable"}</span>
            <span className="muted">· {health.workers} workers · {queued} jobs waiting</span>
            {!health.workers ? <span className="error-text">· run <span className="mono">python -m cardengine.worker</span></span> : null}
          </>
        ) : (
          <span className="error-text">{healthError || "Connecting to the seller engine…"}</span>
        )}
      </div>

      {itemId ? (
        <ItemPanel
          key={itemId}
          itemId={itemId}
          reference={reference}
          ebayEnvironment={ebay?.environment}
          ebayConnected={Boolean(ebay?.connected)}
          onClose={() => setItemId(null)}
        />
      ) : (
        <>
          <div className="row tabs" role="tablist" aria-label="Seller Studio">
            {TABS.map((entry) => (
              <button
                key={entry.id}
                type="button"
                role="tab"
                aria-selected={tab === entry.id}
                className={tab === entry.id ? "btn" : "btn-ghost"}
                onClick={() => setTab(entry.id)}
              >
                {entry.label}
              </button>
            ))}
          </div>
          {tab === "intake" ? <Intake onOpenItem={openItem} /> : null}
          {tab === "inventory" ? <Inventory onOpenItem={openItem} /> : null}
          {tab === "listings" ? (
            <Listings reference={reference} ebayEnvironment={ebay?.environment} ebayConnected={Boolean(ebay?.connected)} onOpenItem={openItem} />
          ) : null}
          {tab === "ebay" ? <EbayPanel status={ebay} onChanged={loadEbay} /> : null}
        </>
      )}
    </Shell>
  );
}
