"use client";

import { useCallback, useEffect, useState } from "react";
import {
  engine,
  money,
  type CardFieldValues,
  type Condition,
  type ItemDetail,
  type ItemStatus,
  type Listing,
  type Reference,
} from "@/lib/client/engine";
import { CardImage, Confidence, QcBadge, StatusBadge, errorText, usePoll } from "./common";
import { ListingEditor } from "./listings";

const TEXT_FIELDS: { key: keyof CardFieldValues; label: string; numeric?: boolean }[] = [
  { key: "wrestler", label: "Wrestler" },
  { key: "promotion", label: "Promotion" },
  { key: "year", label: "Year", numeric: true },
  { key: "manufacturer", label: "Manufacturer" },
  { key: "set", label: "Set" },
  { key: "card_number", label: "Card #" },
  { key: "parallel", label: "Parallel" },
  { key: "serial_number", label: "Serial" },
  { key: "print_run", label: "Print run", numeric: true },
];
const FLAGS: { key: "rookie" | "autograph" | "relic"; label: string }[] = [
  { key: "rookie", label: "Rookie (RC)" },
  { key: "autograph", label: "Autograph" },
  { key: "relic", label: "Relic / memorabilia" },
];

type Draft = Record<string, string | boolean>;

function draftFrom(values: CardFieldValues): Draft {
  const draft: Draft = {};
  for (const field of TEXT_FIELDS) draft[field.key as string] = values[field.key] == null ? "" : String(values[field.key]);
  for (const flag of FLAGS) draft[flag.key] = Boolean(values[flag.key]);
  return draft;
}

function conditionFrom(condition: ItemDetail["condition"]): Condition {
  return "type" in condition ? (condition as Condition) : { type: "ungraded", card_condition: "near_mint_or_better" };
}

export function ItemPanel({
  itemId,
  reference,
  ebayEnvironment,
  ebayConnected,
  onClose,
}: {
  itemId: string;
  reference: Reference | null;
  ebayEnvironment?: string;
  ebayConnected: boolean;
  onClose: () => void;
}) {
  const [item, setItem] = useState<ItemDetail | null>(null);
  const [draft, setDraft] = useState<Draft>({});
  const [condition, setCondition] = useState<Condition>({ type: "ungraded", card_condition: "near_mint_or_better" });
  const [notes, setNotes] = useState("");
  const [side, setSide] = useState<"enhanced" | "original">("enhanced");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");

  const apply = useCallback((next: ItemDetail) => {
    setItem(next);
    setDraft(draftFrom(next.fields));
    setCondition(conditionFrom(next.condition));
    setNotes(next.notes ?? "");
  }, []);

  const load = useCallback(async () => {
    apply(await engine<ItemDetail>(`v1/inventory/${itemId}`));
  }, [itemId, apply]);

  useEffect(() => {
    let live = true;
    engine<ItemDetail>(`v1/inventory/${itemId}`).then(
      (next) => live && apply(next),
      (reason) => live && setError(errorText(reason)),
    );
    return () => {
      live = false;
    };
  }, [itemId, apply]);

  const pending = Boolean(item?.jobs.some((job) => job.status === "queued" || job.status === "running"));
  usePoll(load, pending, 2000);

  async function run(label: string, action: () => Promise<void>) {
    setBusy(label);
    setError("");
    try {
      await action();
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setBusy("");
    }
  }

  const save = (status?: ItemStatus) =>
    run("Saving", async () => {
      if (!item) return;
      const fields: Record<string, unknown> = {};
      const before = draftFrom(item.fields);
      for (const field of TEXT_FIELDS) {
        const key = field.key as string;
        if (draft[key] === before[key]) continue;
        const text = String(draft[key]).trim();
        fields[key] = text === "" ? null : field.numeric ? Number(text) : text;
        if (field.numeric && text !== "" && !Number.isFinite(Number(text))) throw new Error(`${field.label} must be a number`);
      }
      for (const flag of FLAGS) if (draft[flag.key] !== before[flag.key]) fields[flag.key] = draft[flag.key] ? true : null;
      await engine(`v1/inventory/${item.id}`, {
        method: "PATCH",
        json: {
          fields: Object.keys(fields).length ? fields : undefined,
          condition,
          notes,
          status,
        },
      });
      await load();
    });

  const refreshComps = () =>
    run("Searching eBay", async () => {
      await engine(`v1/inventory/${itemId}/comps`, { method: "POST" });
      await load();
    });

  const draftListing = (rebuild: boolean) =>
    run(rebuild ? "Rebuilding" : "Drafting", async () => {
      await engine<Listing>(`v1/inventory/${itemId}/listing${rebuild ? "?rebuild=true" : ""}`, { method: "POST" });
      await load();
    });

  const onListingChanged = useCallback((listing: Listing) => {
    setItem((current) => (current ? { ...current, listing } : current));
  }, []);

  if (!item) {
    return (
      <section className="panel stack">
        <button className="btn-ghost" type="button" onClick={onClose} style={{ alignSelf: "flex-start" }}>← Back</button>
        {error ? <p className="error">{error}</p> : <p className="muted">Loading item…</p>}
      </section>
    );
  }

  const front = side === "enhanced" ? item.front_image_id : item.front_original_id;
  const back = side === "enhanced" ? item.back_image_id : item.back_original_id;
  const checks = [...(item.qc.front?.checks ?? []).map((c) => ({ ...c, side: "Front" })), ...(item.qc.back?.checks ?? []).map((c) => ({ ...c, side: "Back" }))];
  const summary = item.comps_summary;

  return (
    <div className="stack">
      <section className="panel stack">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <span className="row">
            <button className="btn-ghost" type="button" onClick={onClose}>← Back</button>
            <h2 style={{ margin: 0 }}>{item.fields.wrestler ?? "Unidentified card"}</h2>
            <span className="mono muted">{item.sku}</span>
          </span>
          <span className="row">
            <QcBadge status={item.qc.status} />
            <StatusBadge status={item.status} />
          </span>
        </div>
        {error ? <p className="error">{error}</p> : null}
        <div className="item-layout">
          <div className="stack">
            <div className="row" role="tablist" aria-label="Image version">
              {(["enhanced", "original"] as const).map((value) => (
                <button key={value} type="button" role="tab" aria-selected={side === value} className={side === value ? "btn" : "btn-ghost"} onClick={() => setSide(value)}>
                  {value === "enhanced" ? "Rectified + enhanced" : "Original photo"}
                </button>
              ))}
            </div>
            <div className={back ? "pair" : ""}>
              <CardImage id={front} alt="Front" className={side === "enhanced" ? "card-img" : "photo-img"} />
              {back ? <CardImage id={back} alt="Back" className={side === "enhanced" ? "card-img" : "photo-img"} /> : null}
            </div>
            <p className="muted" style={{ margin: 0, fontSize: "0.8rem" }}>
              Detection: {item.detection.front?.method ?? "—"} · confidence {Math.round((item.detection.front?.confidence ?? 0) * 100)}% ·
              detector agreement {Math.round((item.detection.front?.agreement ?? 0) * 100)}%
              {item.detection.cards_in_photo && item.detection.cards_in_photo > 1 ? ` · ${item.detection.cards_in_photo} cards in this photo` : ""}
            </p>
          </div>

          <div className="stack">
            <h3 style={{ margin: 0 }}>Identification</h3>
            <div className="field-grid">
              {TEXT_FIELDS.map((field) => (
                <label className="field" key={field.key as string}>
                  <span className="row" style={{ justifyContent: "space-between" }}>
                    {field.label} <Confidence value={item.confidence[field.key as string]} />
                  </span>
                  <input
                    type="text"
                    inputMode={field.numeric ? "numeric" : undefined}
                    value={String(draft[field.key as string] ?? "")}
                    title={item.evidence[field.key as string] ? `Read from: “${item.evidence[field.key as string]}”` : undefined}
                    onChange={(event) => setDraft({ ...draft, [field.key as string]: event.target.value })}
                  />
                </label>
              ))}
            </div>
            <div className="row">
              {FLAGS.map((flag) => (
                <label key={flag.key} className="row">
                  <input type="checkbox" checked={Boolean(draft[flag.key])} onChange={(event) => setDraft({ ...draft, [flag.key]: event.target.checked })} />
                  {flag.label} <Confidence value={item.confidence[flag.key]} />
                </label>
              ))}
            </div>

            <h3 style={{ margin: "0.4rem 0 0" }}>Condition</h3>
            <div className="row">
              <label className="row">
                <input type="radio" name="ctype" checked={condition.type === "ungraded"} onChange={() => setCondition({ type: "ungraded", card_condition: "near_mint_or_better" })} />
                Raw
              </label>
              <label className="row">
                <input type="radio" name="ctype" checked={condition.type === "graded"} onChange={() => setCondition({ type: "graded", grader: "PSA", grade: "10" })} />
                Graded slab
              </label>
            </div>
            {condition.type === "ungraded" ? (
              <select value={condition.card_condition} onChange={(event) => setCondition({ type: "ungraded", card_condition: event.target.value as typeof condition.card_condition })}>
                {(reference?.card_conditions ?? [{ value: "near_mint_or_better", label: "Near Mint or Better" }]).map((option) => (
                  <option key={option.value} value={option.value}>{option.label}</option>
                ))}
              </select>
            ) : (
              <div className="field-grid">
                <label className="field">
                  Grader
                  <select value={condition.grader} onChange={(event) => setCondition({ ...condition, grader: event.target.value })}>
                    {(reference?.graders ?? [condition.grader]).map((grader) => <option key={grader}>{grader}</option>)}
                  </select>
                </label>
                <label className="field">
                  Grade
                  <select value={condition.grade} onChange={(event) => setCondition({ ...condition, grade: event.target.value })}>
                    {(reference?.grades ?? [condition.grade]).map((grade) => <option key={grade}>{grade}</option>)}
                  </select>
                </label>
                <label className="field">
                  Cert #
                  <input type="text" maxLength={30} value={condition.cert_number ?? ""} onChange={(event) => setCondition({ ...condition, cert_number: event.target.value })} />
                </label>
              </div>
            )}
            <label className="field">
              Notes
              <textarea rows={2} value={notes} onChange={(event) => setNotes(event.target.value)} />
            </label>
            <div className="row">
              <button className="btn" type="button" disabled={Boolean(busy)} onClick={() => void save()}>Save</button>
              {item.status === "needs_review" ? (
                <button className="btn-ghost" type="button" disabled={Boolean(busy)} onClick={() => void save("ready")}>Save and mark ready</button>
              ) : null}
              {item.status !== "archived" && item.status !== "listed" ? (
                <button className="btn-ghost" type="button" disabled={Boolean(busy)} onClick={() => void save("archived")}>Archive</button>
              ) : null}
              {busy ? <span className="ok">{busy}…</span> : null}
            </div>
          </div>
        </div>
      </section>

      <section className="panel stack">
        <h3 style={{ margin: 0 }}>Quality control</h3>
        <table className="table">
          <thead><tr><th>Side</th><th>Check</th><th>Result</th><th>Detail</th></tr></thead>
          <tbody>
            {checks.map((check) => (
              <tr key={`${check.side}-${check.name}`}>
                <td>{check.side}</td>
                <td>{check.name.replace(/_/g, " ")}</td>
                <td><QcBadge status={check.status} /></td>
                <td className="muted">{check.message}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {item.ocr.front?.text ? (
          <details>
            <summary className="muted">OCR text ({item.ocr.front.engine})</summary>
            <pre className="ocr">{item.ocr.front.text}{item.ocr.back?.text ? `\n\n— back —\n${item.ocr.back.text}` : ""}</pre>
          </details>
        ) : null}
      </section>

      <section className="panel stack">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <h3 style={{ margin: 0 }}>Market comparables</h3>
          <button className="btn-ghost" type="button" disabled={Boolean(busy) || pending} onClick={() => void refreshComps()}>
            {pending ? "Searching eBay…" : "Refresh comps"}
          </button>
        </div>
        {summary?.skipped ? <p className="warn" style={{ margin: 0 }}>Not searched: {summary.skipped}</p> : null}
        {summary && !summary.skipped ? (
          <>
            <div className="stat-grid">
              <div className="stat"><span className="muted">Suggested</span><strong>{money(item.suggested_price)}</strong><span className="muted">{summary.basis ?? "not enough matches"}</span></div>
              <div className="stat"><span className="muted">Sold</span><strong>{summary.sold ? money(summary.sold.median) : "—"}</strong><span className="muted">{summary.sold ? `${summary.sold.count} sales · ${money(summary.sold.min)}–${money(summary.sold.max)}` : summary.sold_error ?? "no sold data"}</span></div>
              <div className="stat"><span className="muted">Active</span><strong>{summary.active ? money(summary.active.median) : "—"}</strong><span className="muted">{summary.active ? `${summary.active.count} listings · from ${money(summary.active.min)}` : "none matching"}</span></div>
            </div>
            {summary.query ? <p className="muted" style={{ margin: 0 }}>Search: “{summary.query}”</p> : null}
          </>
        ) : (
          summary ? null : <p className="muted">{pending ? "Comparables are queued." : "No comparables yet."}</p>
        )}
        {item.comparables.length ? (
          <table className="table">
            <thead><tr><th>Source</th><th>Title</th><th>Price</th><th>Ship</th><th>Sold</th><th /></tr></thead>
            <tbody>
              {item.comparables.map((comp) => (
                <tr key={comp.id} style={{ opacity: comp.included ? 1 : 0.45 }} title={comp.included ? undefined : "Excluded as an outlier"}>
                  <td>{comp.source === "ebay_sold" ? "Sold" : "Active"}</td>
                  <td>{comp.url ? <a href={comp.url} target="_blank" rel="noreferrer">{comp.title}</a> : comp.title}</td>
                  <td>{money(comp.price, comp.currency)}</td>
                  <td>{comp.shipping == null ? "—" : money(comp.shipping, comp.currency)}</td>
                  <td className="muted">{comp.sold_at ? new Date(comp.sold_at).toLocaleDateString() : ""}</td>
                  <td className="muted">{comp.included ? "" : "outlier"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : null}
      </section>

      <section className="panel stack">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <h3 style={{ margin: 0 }}>Listing</h3>
          {item.listing && item.listing.status !== "publishing" && item.listing.status !== "published" ? (
            <button className="btn-ghost" type="button" disabled={Boolean(busy)} onClick={() => void draftListing(true)}>Rebuild from fields</button>
          ) : null}
        </div>
        {item.listing ? (
          <ListingEditor
            listing={item.listing}
            item={{ ...item, qc_status: item.qc.status }}
            reference={reference}
            ebayEnvironment={ebayEnvironment}
            ebayConnected={ebayConnected}
            onChanged={onListingChanged}
          />
        ) : (
          <button className="btn" type="button" disabled={Boolean(busy)} onClick={() => void draftListing(false)} style={{ alignSelf: "flex-start" }}>
            Draft eBay listing
          </button>
        )}
      </section>
    </div>
  );
}
