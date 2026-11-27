"use client";

import { useEffect, useState } from "react";
import { engine, type EbayStatus } from "@/lib/client/engine";
import { errorText } from "./common";

type Policies = Record<"fulfillment" | "payment" | "return", { id: string; name: string }[]>;

export function EbayPanel({ status, onChanged }: { status: EbayStatus | null; onChanged: () => void }) {
  const [policies, setPolicies] = useState<Policies | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const connected = Boolean(status?.connected);

  useEffect(() => {
    if (!connected) return;
    engine<Policies>("v1/ebay/policies").then(setPolicies, (reason) => setError(errorText(reason)));
  }, [connected]);

  async function connect() {
    setBusy(true);
    setError("");
    try {
      const { url } = await engine<{ url: string }>("v1/ebay/connect");
      window.location.assign(url);
    } catch (reason) {
      setError(errorText(reason));
      setBusy(false);
    }
  }

  async function disconnect() {
    setBusy(true);
    try {
      await engine("v1/ebay/connection", { method: "DELETE" });
      setPolicies(null);
      onChanged();
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel stack">
      <h2 style={{ margin: 0 }}>eBay seller account</h2>
      {!status ? <p className="muted">Checking eBay…</p> : null}
      {status && !status.configured ? (
        <p className="error">
          The engine has no eBay application keys. Set EBAY_CLIENT_ID, EBAY_CLIENT_SECRET, and EBAY_RU_NAME on the engine.
          In the eBay developer portal, point the RuName’s accept URL at <span className="mono">/seller/ebay/callback</span> on this
          studio.
        </p>
      ) : null}
      {status?.configured ? (
        <>
          <div className="stat-grid">
            <div className="stat"><span className="muted">Environment</span><strong>{status.environment}</strong></div>
            <div className="stat"><span className="muted">Marketplace</span><strong>{status.marketplace_id}</strong></div>
            <div className="stat"><span className="muted">Category</span><strong>{status.category_id}</strong><span className="muted">Wrestling cards</span></div>
            <div className="stat">
              <span className="muted">Seller consent</span>
              <strong className={connected ? "ok" : "error-text"}>{connected ? "Connected" : "Not connected"}</strong>
              {status.refresh_expires_at ? <span className="muted">renew by {new Date(status.refresh_expires_at).toLocaleDateString()}</span> : null}
            </div>
          </div>
          <div className="row">
            {connected ? (
              <button className="btn-ghost" type="button" disabled={busy} onClick={() => void disconnect()}>Disconnect</button>
            ) : (
              <button className="btn" type="button" disabled={busy || !status.has_ru_name} onClick={() => void connect()}>
                Connect eBay seller account
              </button>
            )}
            {!status.has_ru_name ? <span className="error-text">EBAY_RU_NAME is not set on the engine.</span> : null}
          </div>
        </>
      ) : null}
      {error ? <p className="error">{error}</p> : null}
      {policies ? (
        <div className="stack">
          <h3 style={{ margin: 0 }}>Business policies</h3>
          <p className="muted" style={{ margin: 0 }}>
            Offers use EBAY_FULFILLMENT_POLICY_ID, EBAY_PAYMENT_POLICY_ID, and EBAY_RETURN_POLICY_ID when set, otherwise the
            first policy of each kind below.
          </p>
          <table className="table">
            <thead><tr><th>Kind</th><th>Policies</th></tr></thead>
            <tbody>
              {(Object.keys(policies) as (keyof Policies)[]).map((kind) => (
                <tr key={kind}>
                  <td>{kind}</td>
                  <td>
                    {policies[kind].length
                      ? policies[kind].map((policy) => `${policy.name || "Unnamed"} (${policy.id})`).join(", ")
                      : <span className="error-text">None. Create one in Seller Hub before publishing.</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </section>
  );
}
