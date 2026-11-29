"use client";

import { useCallback, useEffect, useState } from "react";
import { engine, fitForUpload, type BatchDetail, type BatchProgress } from "@/lib/client/engine";
import { CardImage, QcBadge, StatusBadge, errorText, usePoll } from "./common";

const IMAGE = /\.(jpe?g|png|webp|tiff?|bmp)$/i;
const ACTIVE = new Set(["queued", "processing"]);

function naturalSort(files: File[]): File[] {
  return [...files].sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: "base" }));
}

const fetchBatches = () => engine<{ batches: BatchProgress[] }>("v1/batches?limit=25").then((data) => data.batches);

function processCounts(batch: BatchProgress) {
  const process = batch.jobs.process ?? {};
  const total = Object.values(process).reduce((sum, n) => sum + n, 0);
  const finished = (process.done ?? 0) + (process.failed ?? 0);
  return { total, finished, failed: process.failed ?? 0 };
}

export function Intake({ onOpenItem }: { onOpenItem: (id: string) => void }) {
  const [name, setName] = useState("");
  const [pairing, setPairing] = useState<"none" | "alternate">("none");
  const [files, setFiles] = useState<File[]>([]);
  const [upload, setUpload] = useState<{ done: number; total: number; reencoded: number } | null>(null);
  const [error, setError] = useState("");
  const [batches, setBatches] = useState<BatchProgress[]>([]);
  const [open, setOpen] = useState<BatchDetail | null>(null);

  const loadBatches = useCallback(async () => {
    setBatches(await fetchBatches());
  }, []);

  const loadOpen = useCallback(async (id: string) => {
    setOpen(await engine<BatchDetail>(`v1/batches/${id}`));
  }, []);

  useEffect(() => {
    let live = true;
    fetchBatches().then(
      (list) => live && setBatches(list),
      (reason) => live && setError(errorText(reason)),
    );
    return () => {
      live = false;
    };
  }, []);

  const working = batches.some((batch) => ACTIVE.has(batch.status)) || Boolean(open && ACTIVE.has(open.status));
  usePoll(async () => {
    await loadBatches();
    if (open) await loadOpen(open.id);
  }, working);

  function choose(list: FileList | null) {
    if (!list) return;
    const picked = Array.from(list).filter((file) => file.type.startsWith("image/") || IMAGE.test(file.name));
    setFiles((current) => {
      const seen = new Set(current.map((file) => `${file.name}:${file.size}`));
      return naturalSort([...current, ...picked.filter((file) => !seen.has(`${file.name}:${file.size}`))]);
    });
  }

  async function submit() {
    setError("");
    if (pairing === "alternate" && files.length % 2) {
      setError("Front/back pairing needs an even number of photos: front, back, front, back…");
      return;
    }
    const groups = pairing === "alternate"
      ? Array.from({ length: files.length / 2 }, (_, i) => files.slice(i * 2, i * 2 + 2))
      : files.map((file) => [file]);
    setUpload({ done: 0, total: files.length, reencoded: 0 });
    try {
      const form = new FormData();
      form.set("name", name);
      form.set("pairing", pairing);
      const batch = await engine<BatchProgress>("v1/batches", { method: "POST", body: form });
      let done = 0;
      let reencoded = 0;
      for (const group of groups) {
        const fitted = await Promise.all(group.map(fitForUpload));
        const body = new FormData();
        for (const item of fitted) body.append("files", item.file);
        await engine(`v1/batches/${batch.id}/photos`, { method: "POST", body });
        done += group.length;
        reencoded += fitted.filter((item) => item.reencoded).length;
        setUpload({ done, total: files.length, reencoded });
      }
      setFiles([]);
      setName("");
      await loadBatches();
      await loadOpen(batch.id);
    } catch (reason) {
      setError(errorText(reason));
      await loadBatches().catch(() => undefined);
    } finally {
      setUpload(null);
    }
  }

  async function retry(jobId: number) {
    try {
      await engine(`v1/jobs/${jobId}/retry`, { method: "POST" });
      if (open) await loadOpen(open.id);
      await loadBatches();
    } catch (reason) {
      setError(errorText(reason));
    }
  }

  return (
    <div className="stack">
      <section className="panel stack">
        <h2 style={{ margin: 0 }}>Photo intake</h2>
        <p className="muted" style={{ margin: 0 }}>
          Originals are stored untouched. Each photo is queued for OpenCV detection and YOLO segmentation, perspective
          rectification, enhancement, quality control, and wrestling OCR. Photos with several cards become several items.
        </p>
        <div className="grid-2">
          <label className="field">
            Batch name
            <input type="text" value={name} onChange={(event) => setName(event.target.value)} placeholder="Saturday show pickups" />
          </label>
          <label className="field">
            Photo order
            <select value={pairing} onChange={(event) => setPairing(event.target.value as "none" | "alternate")}>
              <option value="none">Fronts only (one item per card found)</option>
              <option value="alternate">Front, back, front, back… (sorted by file name)</option>
            </select>
          </label>
        </div>
        <label
          className="drop"
          onDragOver={(event) => event.preventDefault()}
          onDrop={(event) => {
            event.preventDefault();
            choose(event.dataTransfer.files);
          }}
        >
          <input
            type="file"
            accept="image/*"
            multiple
            onChange={(event) => {
              choose(event.target.files);
              event.target.value = "";
            }}
            style={{ display: "block" }}
          />
          <span className="muted">
            {files.length ? `${files.length} photo${files.length === 1 ? "" : "s"} selected` : "Drop phone or scanner photos here"}
          </span>
        </label>
        {files.length ? (
          <div className="row muted" style={{ fontSize: "0.8rem" }}>
            {files.map((file) => <span key={`${file.name}:${file.size}`} className="badge plain">{file.name}</span>)}
            <button className="btn-ghost" type="button" disabled={Boolean(upload)} onClick={() => setFiles([])}>Clear</button>
          </div>
        ) : null}
        <div className="row">
          <button className="btn" type="button" disabled={!files.length || Boolean(upload)} onClick={() => void submit()}>
            Upload and process
          </button>
          {upload ? (
            <span className="ok">
              Uploading {upload.done}/{upload.total}
              {upload.reencoded ? ` · ${upload.reencoded} re-encoded to fit the 4.5 MB request limit` : ""}
            </span>
          ) : null}
        </div>
        {error ? <p className="error">{error}</p> : null}
      </section>

      <section className="panel stack">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <h2 style={{ margin: 0 }}>Processing queue</h2>
          <button className="btn-ghost" type="button" onClick={() => void loadBatches().catch((reason) => setError(errorText(reason)))}>
            Refresh
          </button>
        </div>
        {!batches.length ? <p className="muted">No batches yet.</p> : null}
        <table className="table">
          <thead>
            <tr>
              <th>Batch</th>
              <th>Status</th>
              <th>Photos</th>
              <th>Processed</th>
              <th>Items</th>
              <th>Created</th>
            </tr>
          </thead>
          <tbody>
            {batches.map((batch) => {
              const counts = processCounts(batch);
              return (
                <tr key={batch.id} className="clickable" onClick={() => void loadOpen(batch.id).catch((reason) => setError(errorText(reason)))}>
                  <td>{batch.name}</td>
                  <td><StatusBadge status={batch.status} /></td>
                  <td>{batch.photos}</td>
                  <td style={{ minWidth: 140 }}>
                    <div className="progress" aria-label={`${counts.finished} of ${counts.total}`}>
                      <span style={{ width: counts.total ? `${(counts.finished / counts.total) * 100}%` : "0%" }} />
                    </div>
                    <span className="muted" style={{ fontSize: "0.75rem" }}>
                      {counts.finished}/{counts.total}{counts.failed ? ` · ${counts.failed} failed` : ""}
                    </span>
                  </td>
                  <td>{batch.items}</td>
                  <td className="muted">{new Date(batch.created_at).toLocaleString()}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </section>

      {open ? (
        <section className="panel stack">
          <div className="row" style={{ justifyContent: "space-between" }}>
            <h2 style={{ margin: 0 }}>{open.name}</h2>
            <button className="btn-ghost" type="button" onClick={() => setOpen(null)}>Close</button>
          </div>
          <table className="table">
            <thead>
              <tr><th>Job</th><th>Status</th><th>Stage</th><th>Attempts</th><th>Error</th><th /></tr>
            </thead>
            <tbody>
              {open.job_list.map((job) => (
                <tr key={job.id}>
                  <td>#{job.id} {job.kind}</td>
                  <td><StatusBadge status={job.status} /></td>
                  <td className="muted">{job.stage ?? "—"}</td>
                  <td>{job.attempts}/{job.max_attempts}</td>
                  <td className="error-text">{job.error ?? ""}</td>
                  <td>
                    {job.status === "failed" ? (
                      <button className="btn-ghost" type="button" onClick={() => void retry(job.id)}>Retry</button>
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="tile-grid">
            {open.item_list.map((item) => (
              <button key={item.id} type="button" className="tile" onClick={() => onOpenItem(item.id)}>
                <CardImage id={item.front_image_id} alt={item.sku} />
                <strong>{item.fields.wrestler ?? "Unidentified"}</strong>
                <span className="muted">{[item.fields.year, item.fields.set].filter(Boolean).join(" · ") || item.sku}</span>
                <span className="row"><QcBadge status={item.qc_status} /><StatusBadge status={item.status} /></span>
              </button>
            ))}
          </div>
        </section>
      ) : null}
    </div>
  );
}
