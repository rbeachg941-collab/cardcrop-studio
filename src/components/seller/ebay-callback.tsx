"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Shell } from "@/components/shell";
import { engine } from "@/lib/client/engine";
import { errorText } from "./common";

export function EbayCallback({ code, state, declined }: { code: string; state: string; declined: string }) {
  const [result, setResult] = useState<{ ok: boolean; message: string } | null>(
    declined
      ? { ok: false, message: `eBay did not grant access: ${declined}` }
      : !code || !state
        ? { ok: false, message: "eBay returned without an authorization code. Start the connection again." }
        : null,
  );
  const sent = useRef(false);

  useEffect(() => {
    // The authorization code is single use, so never post it twice.
    if (result || sent.current) return;
    sent.current = true;
    engine<{ connected: boolean; environment: string }>("v1/ebay/callback", { method: "POST", json: { code, state } }).then(
      (data) => setResult({ ok: data.connected, message: `Connected to eBay ${data.environment}.` }),
      (reason) => setResult({ ok: false, message: errorText(reason) }),
    );
  }, [code, state, result]);

  return (
    <Shell>
      <section className="panel stack" style={{ maxWidth: 640 }}>
        <p className="kicker">Seller Studio</p>
        <h1 style={{ margin: 0 }}>eBay connection</h1>
        {!result ? <p className="ok">Exchanging the authorization code…</p> : null}
        {result ? <p className={result.ok ? "ok" : "error"}>{result.message}</p> : null}
        <div className="row">
          <Link className="btn" href={result?.ok ? "/seller?tab=listings" : "/seller?tab=ebay"}>
            {result?.ok ? "Review listings" : "Back to eBay settings"}
          </Link>
        </div>
      </section>
    </Shell>
  );
}
