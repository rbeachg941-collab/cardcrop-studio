"use client";

import { useCallback, useEffect, useState } from "react";
import { engine, money, type ItemStatus, type ItemSummary } from "@/lib/client/engine";
import { CardImage, QcBadge, StatusBadge, errorText } from "./common";

const FILTERS: { value: "" | ItemStatus; label: string }[] = [
  { value: "", label: "All" },
  { value: "needs_review", label: "Needs review" },
  { value: "ready", label: "Ready" },
  { value: "listed", label: "Listed" },
  { value: "sold", label: "Sold" },
  { value: "archived", label: "Archived" },
];

type Page = { total: number; counts: Record<string, number>; items: ItemSummary[] };

export function Inventory({ onOpenItem }: { onOpenItem: (id: string) => void }) {
  const [status, setStatus] = useState<"" | ItemStatus>("");
  const [query, setQuery] = useState("");
  const [page, setPage] = useState<Page | null>(null);
  const [offset, setOffset] = useState(0);
  const [error, setError] = useState("");
  const limit = 50;

  const load = useCallback(async () => {
    const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
    if (status) params.set("status", status);
    if (query.trim()) params.set("q", query.trim());
    setPage(await engine<Page>(`v1/inventory?${params}`));
  }, [status, query, offset]);

  useEffect(() => {
    const timer = setTimeout(() => {
      load().then(() => setError(""), (reason) => setError(errorText(reason)));
    }, 200);
    return () => clearTimeout(timer);
  }, [load]);

  return (
    <section className="panel stack">
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h2 style={{ margin: 0 }}>Inventory</h2>
        <input
          type="text"
          value={query}
          onChange={(event) => {
            setOffset(0);
            setQuery(event.target.value);
          }}
          placeholder="Search SKU, wrestler, set, year"
          style={{ maxWidth: 320 }}
        />
      </div>
      <div className="row" role="tablist" aria-label="Inventory status">
        {FILTERS.map((filter) => (
          <button
            key={filter.value || "all"}
            type="button"
            role="tab"
            aria-selected={status === filter.value}
            className={status === filter.value ? "btn" : "btn-ghost"}
            onClick={() => {
              setOffset(0);
              setStatus(filter.value);
            }}
          >
            {filter.label}
            {filter.value && page?.counts[filter.value] ? ` (${page.counts[filter.value]})` : ""}
          </button>
        ))}
      </div>
      {error ? <p className="error">{error}</p> : null}
      <table className="table">
        <thead>
          <tr>
            <th />
            <th>SKU</th>
            <th>Wrestler</th>
            <th>Year</th>
            <th>Set</th>
            <th>#</th>
            <th>Flags</th>
            <th>QC</th>
            <th>Status</th>
            <th>Suggested</th>
          </tr>
        </thead>
        <tbody>
          {page?.items.map((item) => (
            <tr key={item.id} className="clickable" onClick={() => onOpenItem(item.id)}>
              <td><CardImage id={item.front_image_id} alt={item.sku} className="thumb" /></td>
              <td className="mono">{item.sku}</td>
              <td>{item.fields.wrestler ?? <span className="muted">Unidentified</span>}</td>
              <td>{item.fields.year ?? "—"}</td>
              <td>{item.fields.set ?? "—"}</td>
              <td>{item.fields.card_number ?? "—"}</td>
              <td className="muted">
                {[
                  item.fields.rookie && "RC",
                  item.fields.autograph && "Auto",
                  item.fields.relic && "Relic",
                  item.fields.serial_number && `/${item.fields.print_run ?? "?"}`,
                  item.condition && "type" in item.condition && item.condition.type === "graded" && `${item.condition.grader} ${item.condition.grade}`,
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </td>
              <td><QcBadge status={item.qc_status} /></td>
              <td><StatusBadge status={item.status} /></td>
              <td>{money(item.suggested_price)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {page && !page.items.length ? <p className="muted">No items match.</p> : null}
      {page && page.total > limit ? (
        <div className="row">
          <button className="btn-ghost" type="button" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - limit))}>Previous</button>
          <span className="muted">
            {offset + 1}–{Math.min(offset + limit, page.total)} of {page.total}
          </span>
          <button className="btn-ghost" type="button" disabled={offset + limit >= page.total} onClick={() => setOffset(offset + limit)}>Next</button>
        </div>
      ) : null}
    </section>
  );
}
