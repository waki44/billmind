import { useCallback, useEffect, useState } from "react";
import "./App.css";

const API = "http://localhost:8000";

const TABS = [
  { key: "review", label: "Review queue" },
  { key: "auto_drafted", label: "Auto-drafted" },
  { key: "approved", label: "Approved" },
  { key: "extracted", label: "Extracted" },
  { key: "", label: "All documents" },
];

function fileName(path) {
  return (path || "").split("/").pop();
}

function money(v) {
  if (v === null || v === undefined) return "—";
  return Number(v).toLocaleString("en-PK", { minimumFractionDigits: 2 });
}

function confBadge(conf) {
  if (conf === null || conf === undefined) return null;
  const pct = Math.round(conf * 100);
  const cls = conf >= 0.85 ? "ok" : conf >= 0.5 ? "mid" : "low";
  return <span className={`badge ${cls}`}>{pct}%</span>;
}

export default function App() {
  const [tab, setTab] = useState("review");
  const [docs, setDocs] = useState([]);
  const [selected, setSelected] = useState(null);
  const [detail, setDetail] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");

  const loadDocs = useCallback(async () => {
    try {
      const url = tab ? `${API}/documents?status=${tab}` : `${API}/documents`;
      const r = await fetch(url);
      if (!r.ok) throw new Error(`API ${r.status}`);
      setDocs(await r.json());
      setError("");
    } catch (e) {
      setError(`Cannot reach the BillMind API at ${API} — is the backend running? (${e.message})`);
    }
  }, [tab]);

  useEffect(() => {
    loadDocs();
    setSelected(null);
    setDetail(null);
  }, [loadDocs]);

  async function openDoc(id) {
    setSelected(id);
    setDetail(null);
    try {
      const r = await fetch(`${API}/documents/${id}`);
      if (!r.ok) throw new Error(`API ${r.status}`);
      setDetail(await r.json());
    } catch (e) {
      setError(`Could not load document ${id}: ${e.message}`);
    }
  }

  async function act(action) {
    if (!selected) return;
    setBusy(true);
    try {
      const r = await fetch(`${API}/documents/${selected}/${action}`, { method: "POST" });
      const body = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(body.detail || `API ${r.status}`);
      setNotice(`Document ${selected} ${action === "approve" ? "approved" : "rejected"}.`);
      await loadDocs();
      setDetail(body);
    } catch (e) {
      setError(`${action} failed: ${e.message}`);
    } finally {
      setBusy(false);
    }
  }

  async function upload(e) {
    const file = e.target.files?.[0];
    if (!file) return;
    setBusy(true);
    try {
      const fd = new FormData();
      fd.append("file", file);
      const r = await fetch(`${API}/documents/upload`, { method: "POST", body: fd });
      if (!r.ok) throw new Error(`API ${r.status}`);
      const doc = await r.json();
      setNotice(`Uploaded ${file.name} as document ${doc.id}. Now run "Process pending".`);
      await loadDocs();
    } catch (err) {
      setError(`Upload failed: ${err.message}`);
    } finally {
      setBusy(false);
      e.target.value = "";
    }
  }

  async function processPending() {
    setBusy(true);
    try {
      const r = await fetch(`${API}/documents/process-pending`, { method: "POST" });
      const s = await r.json();
      setNotice(
        `Processed ${s.processed}: ${s.auto_drafted} auto-drafted, ${s.review} to review, ${s.failed.length} failed.`
      );
      await loadDocs();
    } catch (e) {
      setError(`Process failed: ${e.message}`);
    } finally {
      setBusy(false);
    }
  }

  const ext = detail?.extraction;
  const totalsOk =
    ext && ext.subtotal !== null && ext.tax !== null && ext.total !== null
      ? Math.abs(Number(ext.subtotal) + Number(ext.tax) - Number(ext.total)) < 0.01
      : null;
  const match = detail?.bill?.matches?.[0];

  return (
    <div className="layout">
      <header>
        <h1>BillMind</h1>
        <span className="sub">AP inbox → coded, PO-matched, reconciled bills</span>
        <div className="actions">
          <label className="btn">
            Upload invoice
            <input type="file" accept=".pdf,.png,.jpg,.jpeg" hidden onChange={upload} />
          </label>
          <button className="btn" onClick={processPending} disabled={busy}>
            Process pending
          </button>
          <a className="btn" href={`${API}/documents/export.csv`}>
            Export CSV
          </a>
        </div>
      </header>

      {error && <div className="banner err">{error}</div>}
      {notice && <div className="banner ok">{notice}</div>}

      <nav className="tabs">
        {TABS.map((t) => (
          <button
            key={t.key || "all"}
            className={tab === t.key ? "active" : ""}
            onClick={() => setTab(t.key)}
          >
            {t.label}
          </button>
        ))}
        <span className="count">{docs.length} shown</span>
      </nav>

      <main>
        <section className="list">
          {docs.length === 0 && <p className="empty">Nothing here.</p>}
          {docs.map((d) => (
            <button
              key={d.id}
              className={`card ${selected === d.id ? "sel" : ""}`}
              onClick={() => openDoc(d.id)}
            >
              <div className="card-top">
                <strong>#{d.id}</strong> {confBadge(d.confidence)}
              </div>
              <div className="fname">{fileName(d.file_path)}</div>
              <div className="meta">
                {d.doc_type || "unclassified"} · {d.status} · {d.source}
              </div>
            </button>
          ))}
        </section>

        <section className="detail">
          {!detail && <p className="empty">Select a document to review it.</p>}
          {detail && (
            <>
              <h2>
                #{detail.id} — {fileName(detail.file_path)}
              </h2>
              <p className="meta">
                Type: {detail.doc_type || "—"} · Status: {detail.status} · Confidence:{" "}
                {detail.confidence !== null && detail.confidence !== undefined
                  ? `${Math.round(detail.confidence * 100)}%`
                  : "—"}
              </p>

              {ext ? (
                <>
                  <div className="grid">
                    <div><span>Vendor</span>{ext.vendor_text || "—"}</div>
                    <div><span>Invoice no.</span>{ext.invoice_number || "—"}</div>
                    <div><span>Invoice date</span>{ext.invoice_date || "—"}</div>
                    <div><span>Due date</span>{ext.due_date || "—"}</div>
                    <div><span>Subtotal</span>{money(ext.subtotal)}</div>
                    <div><span>Tax</span>{money(ext.tax)}</div>
                    <div><span>Total</span>{money(ext.total)} {ext.currency || ""}</div>
                    <div>
                      <span>Totals check</span>
                      {totalsOk === null ? "—" : totalsOk ? "✓ reconciles" : "✗ does NOT reconcile"}
                    </div>
                    <div><span>Extraction stage</span>{ext.stage_used}</div>
                  </div>

                  {match && (
                    <p className="meta">
                      PO match: <strong>{match.verdict || "—"}</strong> ({match.match_type})
                      {match.amount_diff !== null && match.amount_diff !== undefined
                        ? ` · amount diff ${money(match.amount_diff)}`
                        : ""}
                    </p>
                  )}

                  <h3>Line items &amp; GL coding</h3>
                  <table>
                    <thead>
                      <tr>
                        <th>Description</th><th>Qty</th><th>Unit price</th><th>Amount</th>
                        <th>GL account</th><th>Why</th>
                      </tr>
                    </thead>
                    <tbody>
                      {ext.line_items.map((li) => (
                        <tr key={li.id}>
                          <td>{li.description}</td>
                          <td>{li.qty ?? "—"}</td>
                          <td>{money(li.unit_price)}</td>
                          <td>{money(li.amount)}</td>
                          <td>{li.predicted_gl_account_id ?? "needs coding"}</td>
                          <td className="why">{li.gl_reason || "—"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </>
              ) : (
                <p className="empty">Not processed yet — run "Process pending".</p>
              )}

              {detail.bill && (
                <div className="decide">
                  <button className="btn primary" onClick={() => act("approve")} disabled={busy}>
                    Approve bill
                  </button>
                  <button className="btn danger" onClick={() => act("reject")} disabled={busy}>
                    Reject
                  </button>
                </div>
              )}
            </>
          )}
        </section>
      </main>
    </div>
  );
}
