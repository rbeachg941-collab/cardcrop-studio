"use client";

import { useCallback, useEffect, useState } from "react";
import {
  EngineError,
  engine,
  money,
  type ItemDetail,
  type ItemSummary,
  type Listing,
  type ListingStatus,
  type Reference,
} from "@/lib/client/engine";
import { CardImage, QcBadge, StatusBadge, errorText, usePoll } from "./common";

function aspectsToText(aspects: Record<string, string[]>): string {
  return Object.entries(aspects)
    .map(([name, values]) => `${name}: ${values.join(" | ")}`)
    .join("\n");
}

function textToAspects(text: string): Record<string, string[]> {
  const out: Record<string, string[]> = {};
  for (const line of text.split("\n")) {
    const index = line.indexOf(":");
    if (index <= 0) continue;
    const name = line.slice(0, index).trim();
    const values = line
      .slice(index + 1)
      .split("|")
      .map((value) => value.trim())
      .filter(Boolean);
    if (name && values.length) out[name] = values;
  }
  return out;
}

export function ebayItemUrl(listingId: string, environment: string | undefined) {
  return `https://${environment === "sandbox" ? "sandbox." : ""}ebay.com/itm/${listingId}`;
}

type Props = {
  listing: Listing;
  item: Pick<ItemSummary, "id" | "sku" | "front_image_id" | "back_image_id" | "qc_status" | "qc_reasons">;
  reference: Reference | null;
  ebayEnvironment?: string;
  ebayConnected: boolean;
  onChanged: (listing: Listing) => void;
  onOpenItem?: (id: string) => void;
};

export function ListingEditor({ listing, item, reference, ebayEnvironment, ebayConnected, onChanged, onOpenItem }: Props) {
  const limit = reference?.title_limit ?? 80;
  const [title, setTitle] = useState(listing.title);
  const [price, setPrice] = useState(listing.price?.toFixed(2) ?? "");
  const [quantity, setQuantity] = useState(String(listing.quantity));
  const [description, setDescription] = useState(listing.description);
  const [aspects, setAspects] = useState(aspectsToText(listing.aspects));
  const [overrideQc, setOverrideQc] = useState(false);
  const [problems, setProblems] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [synced, setSynced] = useState(listing.updated_at);

  if (synced !== listing.updated_at) {
    setSynced(listing.updated_at);
    setTitle(listing.title);
    setPrice(listing.price?.toFixed(2) ?? "");
    setQuantity(String(listing.quantity));
    setDescription(listing.description);
    setAspects(aspectsToText(listing.aspects));
  }

  const locked = listing.status === "publishing" || listing.status === "published";
  const dirty =
    title !== listing.title ||
    price !== (listing.price?.toFixed(2) ?? "") ||
    quantity !== String(listing.quantity) ||
    description !== listing.description ||
    aspects !== aspectsToText(listing.aspects);

  const refresh = useCallback(async () => {
    const detail = await engine<ItemDetail>(`v1/inventory/${listing.item_id}`);
    if (detail.listing) onChanged(detail.listing);
  }, [listing.item_id, onChanged]);

  usePoll(refresh, listing.status === "publishing", 2000);

  async function act(label: string, run: () => Promise<Listing | void>) {
    setBusy(label);
    setError("");
    setProblems([]);
    try {
      const next = await run();
      if (next) onChanged(next);
    } catch (reason) {
      if (reason instanceof EngineError && reason.problems.length) setProblems(reason.problems);
      else setError(errorText(reason));
    } finally {
      setBusy("");
    }
  }

  const save = () =>
    act("Saving", async () => {
      const value = Number(price);
      return engine<Listing>(`v1/listings/${listing.id}`, {
        method: "PATCH",
        json: {
          title: title.trim(),
          description,
          price: Number.isFinite(value) && value > 0 ? Math.round(value * 100) / 100 : undefined,
          quantity: Number.parseInt(quantity, 10) || 1,
          aspects: textToAspects(aspects),
        },
      });
    });

  const approve = () =>
    act("Approving", async () => {
      const query = overrideQc ? "?override_qc=true" : "";
      return engine<Listing>(`v1/listings/${listing.id}/approve${query}`, { method: "POST" });
    });

  const publish = () =>
    act("Publishing", async () => {
      await engine(`v1/listings/${listing.id}/publish`, { method: "POST" });
      onChanged({ ...listing, status: "publishing" as ListingStatus });
    });

  return (
    <article className="listing">
      <div className="listing-media">
        <CardImage id={item.front_image_id} alt={`${item.sku} front`} />
        {item.back_image_id ? <CardImage id={item.back_image_id} alt={`${item.sku} back`} /> : null}
      </div>
      <div className="stack">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <span className="row">
            <StatusBadge status={listing.status} />
            <QcBadge status={item.qc_status} />
            {onOpenItem ? (
              <button className="btn-ghost" type="button" onClick={() => onOpenItem(item.id)}>{item.sku}</button>
            ) : (
              <span className="mono muted">{item.sku}</span>
            )}
          </span>
          {listing.ebay_listing_id ? (
            <a className="btn" href={ebayItemUrl(listing.ebay_listing_id, ebayEnvironment)} target="_blank" rel="noreferrer">
              View on eBay #{listing.ebay_listing_id}
            </a>
          ) : null}
        </div>
        <label className="field">
          <span className="row" style={{ justifyContent: "space-between" }}>
            Title <span className={title.length > limit ? "error-text" : "muted"}>{title.length}/{limit}</span>
          </span>
          <input type="text" value={title} disabled={locked} maxLength={limit} onChange={(event) => setTitle(event.target.value)} />
        </label>
        <div className="row" style={{ alignItems: "flex-end" }}>
          <label className="field" style={{ width: 140 }}>
            Price ({listing.currency})
            <input type="number" min="0.99" step="0.01" value={price} disabled={locked} onChange={(event) => setPrice(event.target.value)} />
          </label>
          <label className="field" style={{ width: 100 }}>
            Quantity
            <input type="number" min="1" max="999" value={quantity} disabled={locked} onChange={(event) => setQuantity(event.target.value)} />
          </label>
          <span className="muted">Category {listing.category_id}</span>
        </div>
        <label className="field">
          Item specifics (one per line, “Name: value | value”)
          <textarea value={aspects} disabled={locked} onChange={(event) => setAspects(event.target.value)} rows={6} className="mono" />
        </label>
        <label className="field">
          Description
          <textarea value={description} disabled={locked} onChange={(event) => setDescription(event.target.value)} rows={5} />
        </label>
        {listing.error ? <p className="error">eBay: {listing.error}</p> : null}
        {problems.length ? (
          <div className="error">
            <strong>Not ready to approve</strong>
            <ul style={{ margin: "0.3rem 0 0" }}>
              {problems.map((problem) => <li key={problem}>{problem}</li>)}
            </ul>
          </div>
        ) : null}
        {error ? <p className="error">{error}</p> : null}
        {!locked ? (
          <div className="row">
            <button className="btn-ghost" type="button" disabled={!dirty || Boolean(busy)} onClick={() => void save()}>Save changes</button>
            {item.qc_status === "fail" ? (
              <label className="row muted">
                <input type="checkbox" checked={overrideQc} onChange={(event) => setOverrideQc(event.target.checked)} />
                I checked the photo; approve despite failed QC
              </label>
            ) : null}
            <button
              className="btn"
              type="button"
              disabled={dirty || Boolean(busy) || listing.status === "approved"}
              title={dirty ? "Save your changes first" : undefined}
              onClick={() => void approve()}
            >
              {listing.status === "approved" ? "Approved" : "Approve"}
            </button>
            <button
              className="btn"
              type="button"
              disabled={dirty || Boolean(busy) || !ebayConnected || !(listing.status === "approved" || (listing.status === "failed" && listing.approved_at))}
              title={!ebayConnected ? "Connect an eBay seller account first" : undefined}
              onClick={() => void publish()}
            >
              {listing.status === "failed" ? "Retry publish" : "Publish to eBay"}
            </button>
            {busy ? <span className="ok">{busy}…</span> : null}
          </div>
        ) : listing.status === "publishing" ? (
          <p className="ok">Publishing to eBay: uploading photos, creating the inventory item and offer…</p>
        ) : (
          <p className="muted">
            Published {listing.published_at ? new Date(listing.published_at).toLocaleString() : ""} at {money(listing.price, listing.currency)}
          </p>
        )}
      </div>
    </article>
  );
}

type Row = Listing & { item: ItemSummary };
const FILTERS: { value: "" | ListingStatus; label: string }[] = [
  { value: "", label: "All" },
  { value: "draft", label: "Drafts" },
  { value: "approved", label: "Approved" },
  { value: "publishing", label: "Publishing" },
  { value: "published", label: "Published" },
  { value: "failed", label: "Failed" },
];

export function Listings({
  reference,
  ebayEnvironment,
  ebayConnected,
  onOpenItem,
}: {
  reference: Reference | null;
  ebayEnvironment?: string;
  ebayConnected: boolean;
  onOpenItem: (id: string) => void;
}) {
  const [status, setStatus] = useState<"" | ListingStatus>("draft");
  const [rows, setRows] = useState<Row[] | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let live = true;
    engine<{ listings: Row[] }>(`v1/listings${status ? `?status=${status}` : ""}`).then(
      (data) => {
        if (!live) return;
        setRows(data.listings);
        setError("");
      },
      (reason) => live && setError(errorText(reason)),
    );
    return () => {
      live = false;
    };
  }, [status]);

  const replace = useCallback((next: Listing) => {
    setRows((current) => current?.map((row) => (row.id === next.id ? { ...row, ...next } : row)) ?? null);
  }, []);

  return (
    <section className="stack">
      <div className="panel stack">
        <h2 style={{ margin: 0 }}>Listing review</h2>
        <p className="muted" style={{ margin: 0 }}>
          Drafts are built from the identified fields, condition, and comparables. Nothing reaches eBay until you approve it
          and press publish.
        </p>
        <div className="row" role="tablist" aria-label="Listing status">
          {FILTERS.map((filter) => (
            <button
              key={filter.value || "all"}
              type="button"
              role="tab"
              aria-selected={status === filter.value}
              className={status === filter.value ? "btn" : "btn-ghost"}
              onClick={() => setStatus(filter.value)}
            >
              {filter.label}
            </button>
          ))}
        </div>
        {error ? <p className="error">{error}</p> : null}
        {rows && !rows.length ? <p className="muted">No listings here. Open an inventory item and draft one.</p> : null}
      </div>
      {rows?.map((row) => (
        <div className="panel" key={row.id}>
          <ListingEditor
            listing={row}
            item={row.item}
            reference={reference}
            ebayEnvironment={ebayEnvironment}
            ebayConnected={ebayConnected}
            onChanged={replace}
            onOpenItem={onOpenItem}
          />
        </div>
      ))}
    </section>
  );
}
