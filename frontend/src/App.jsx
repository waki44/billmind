import { useCallback, useEffect, useRef, useState } from "react";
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

/* Animated count-up for the stat cards */
function CountUp({ value }) {
  const [shown, setShown] = useState(0);
  const prev = useRef(0);
  useEffect(() => {
    const from = prev.current;
    const to = value;
    if (from === to) return;
    const start = performance.now();
    const dur = 650;
    let raf;
    const tick = (t) => {
      const p = Math.min(1, (t - start) / dur);
      const eased = 1 - Math.pow(1 - p, 3);
      setShown(Math.round(from + (to - from) * eased));
      if (p < 1) raf = requestAnimationFrame(tick);
      else prev.current = to;
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [value]);
  return <>{shown}</>;
}

/* Confidence ring (SVG) with animated stroke */
function ConfRing({ conf, size = 44 }) {
  if (conf === null || conf === undefined) return null;
  const r = (size - 8) / 2;
  const c = 2 * Math.PI * r;
  const color = conf >= 0.85 ? "#10b981" : conf >= 0.5 ? "#f59e0b" : "#f43f5e";
  return (
    <span className="ring" style={{ width: size, height: size }}>
      <svg width={size} height={size}>
        <circle cx={size / 2} cy={size / 2} r={r} className="ring-bg" />
        <circle
          cx={size / 2}
          cy={size / 2}
          r={r}
          className="ring-fg"
          style={{
            stroke: color,
            strokeDasharray: c,
            strokeDashoffset: c * (1 - conf),
          }}
        />
      </svg>
      <span className="ring-num">{Math.round(conf * 100)}</span>
    </span>
  );
}

function SkeletonList() {
  return (
    <div className="list">
      {[0, 1, 2, 3].map((i) => (
        <div key={i} className="skel-card" style={{ animationDelay: `${i * 90}ms` }}>
          <div className="skel line w40" />
          <div className="skel line w80" />
          <div className="skel line w60" />
        </div>
      ))}
    </div>
  );
}

export default function App() {
  const [tab, setTab] = useState("review");
  const [docs, setDocs] = useState([]);
  const [counts, setCounts] = useState({ review: 0, auto_drafted: 0, approved: 0, total: 0 });
  const [selected, setSelected] = useState(null);
  const [detail, setDetail] = useState(null);
  const [loading, setLoading] = useState(true);
  const [detailLoading, setDetailLoading] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState("");
  const toastTimer = useRef(null);

  function showToast(msg) {
    setToast(msg);
    clearTimeout(toastTimer.current);
    toastTimer.current = setTimeout(() => setToast(""), 3400);
  }

  const loadCounts = useCallback(async () => {
    try {
      const r = await fetch(`${API}/documents`);
      if (!r.ok) return;
      const all = await r.json();
      setCounts({
        review: all.filter((d) => d.status === "review").length,
        auto_drafted: all.filter((d) => d.status === "auto_drafted").length,
        approved: all.filter((d) => d.status === "approved").length,
        total: all.length,
      });
    } catch {
      /* counts are decorative; the main list reports real errors */
    }
  }, []);

  const loadDocs = useCallback(async () => {
    setLoading(true);
    try {
      const url = tab ? `${API}/documents?status=${tab}` : `${API}/documents`;
      const r = await fetch(url);
      if (!r.ok) throw new Error(`API ${r.status}`);
      setDocs(await r.json());
      setError("");
    } catch (e) {
      setError(`Cannot reach the BillMind API at ${API} — is the backend running? (${e.message})`);
    } finally {
      setLoading(false);
    }
  }, [tab]);

  useEffect(() => {
    loadDocs();
    loadCounts();
    setSelected(null);
    setDetail(null);
  }, [loadDocs, loadCounts]);

  async function openDoc(id) {
    setSelected(id);
    setDetail(null);
    setDetailLoading(true);
    try {
      const r = await fetch(`${API}/documents/${id}`);
      if (!r.ok) throw new Error(`API ${r.status}`);
      setDetail(await r.json());
    } catch (e) {
      setError(`Could not load document ${id}: ${e.message}`);
    } finally {
      setDetailLoading(false);
    }
  }

  async function act(action) {
    if (!selected) return;
    setBusy(true);
    try {
      const r = await fetch(`${API}/documents/${selected}/${action}`, { method: "POST" });
      const body = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(body.detail || `API ${r.status}`);
      showToast(
        action === "approve"
          ? `Bill #${selected} approved — ready to post.`
          : `Document #${selected} rejected.`
      );
      // Reject returns the short document shape (no extraction), so always
      // reload the full detail instead of trusting the response body.
      await Promise.all([loadDocs(), loadCounts()]);
      await openDoc(selected);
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
      showToast(`Uploaded ${file.name} as #${doc.id} — now hit Process pending.`);
      await Promise.all([loadDocs(), loadCounts()]);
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
      showToast(
        `Processed ${s.processed} — ${s.auto_drafted} auto-drafted, ${s.review} to review, ${s.failed.length} failed.`
      );
      await Promise.all([loadDocs(), loadCounts()]);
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
    <div className="page">
      <div className="aurora" aria-hidden="true">
        <span className="blob b1" />
        <span className="blob b2" />
        <span className="blob b3" />
      </div>

      <div className="layout">
        <header className="glass">
          <div className="brand">
            <span className="logo">B</span>
            <div>
              <h1>BillMind</h1>
              <p>AP inbox → coded, PO-matched, reconciled bills</p>
            </div>
          </div>
          <div className="actions">
            <label className="btn">
              Upload invoice
              <input type="file" accept=".pdf,.png,.jpg,.jpeg" hidden onChange={upload} />
            </label>
            <button className="btn grad" onClick={processPending} disabled={busy}>
              {busy ? "Working…" : "Process pending"}
            </button>
            <a className="btn" href={`${API}/documents/export.csv`}>
              Export CSV
            </a>
          </div>
        </header>

        <section className="stats">
          <div className="stat glass pop" style={{ animationDelay: "0ms" }}>
            <span className="stat-num amber"><CountUp value={counts.review} /></span>
            <span className="stat-label">Waiting in review</span>
          </div>
          <div className="stat glass pop" style={{ animationDelay: "70ms" }}>
            <span className="stat-num green"><CountUp value={counts.auto_drafted} /></span>
            <span className="stat-label">Auto-drafted</span>
          </div>
          <div className="stat glass pop" style={{ animationDelay: "140ms" }}>
            <span className="stat-num violet"><CountUp value={counts.approved} /></span>
            <span className="stat-label">Approved</span>
          </div>
          <div className="stat glass pop" style={{ animationDelay: "210ms" }}>
            <span className="stat-num ink"><CountUp value={counts.total} /></span>
            <span className="stat-label">Total documents</span>
          </div>
        </section>

        {error && <div className="banner err">{error}</div>}

        <nav className="tabs glass">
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
          {loading ? (
            <SkeletonList />
          ) : (
            <section className="list">
              {docs.length === 0 && (
                <div className="empty-card glass">
                  <p className="empty-title">All clear here</p>
                  <p>Nothing in this queue right now.</p>
                </div>
              )}
              {docs.map((d, i) => (
                <button
                  key={d.id}
                  className={`card glass rise ${selected === d.id ? "sel" : ""}`}
                  style={{ animationDelay: `${Math.min(i, 10) * 55}ms` }}
                  onClick={() => openDoc(d.id)}
                >
                  <div className="card-main">
                    <div className="card-top">
                      <strong>#{d.id}</strong>
                      <span className={`chip st-${d.status}`}>{d.status.replace("_", " ")}</span>
                    </div>
                    <div className="fname">{fileName(d.file_path)}</div>
                    <div className="meta">
                      {d.doc_type || "unclassified"} · {d.source}
                    </div>
                  </div>
                  <ConfRing conf={d.confidence} />
                </button>
              ))}
            </section>
          )}

          <section className="detail glass">
            {detailLoading && (
              <div className="skel-wrap">
                <div className="skel line w60 tall" />
                <div className="skel line w40" />
                <div className="skel block" />
                <div className="skel line w80" />
                <div className="skel line w70" />
              </div>
            )}
            {!detailLoading && !detail && (
              <div className="empty-detail">
                <p className="empty-title">Pick a document</p>
                <p>Its extraction, GL coding and PO match will appear here.</p>
              </div>
            )}
            {!detailLoading && detail && (
              <div className="fadein" key={detail.id}>
                <div className="detail-head">
                  <div>
                    <h2>
                      #{detail.id} — {fileName(detail.file_path)}
                    </h2>
                    <p className="meta">
                      {detail.doc_type || "—"} · {detail.status.replace("_", " ")} · via {detail.source}
                    </p>
                  </div>
                  <ConfRing conf={detail.confidence} size={58} />
                </div>

                {ext ? (
                  <>
                    <div className="grid">
                      <div><span>Vendor</span>{ext.vendor_text || "—"}</div>
                      <div><span>Invoice no.</span>{ext.invoice_number || "—"}</div>
                      <div><span>Invoice date</span>{ext.invoice_date || "—"}</div>
                      <div><span>Due date</span>{ext.due_date || "—"}</div>
                      <div><span>Subtotal</span>{money(ext.subtotal)}</div>
                      <div><span>Tax</span>{money(ext.tax)}</div>
                      <div className="total-tile">
                        <span>Total</span>
                        {money(ext.total)} {ext.currency || ""}
                      </div>
                      <div>
                        <span>Totals check</span>
                        {totalsOk === null ? (
                          "—"
                        ) : totalsOk ? (
                          <em className="ok-text">✓ reconciles</em>
                        ) : (
                          <em className="bad-text">✗ does NOT reconcile</em>
                        )}
                      </div>
                      <div><span>Extraction stage</span>{ext.stage_used}</div>
                    </div>

                    {match && (
                      <p className="matchline">
                        PO match{" "}
                        <span className={`chip verdict-${match.verdict || "none"}`}>
                          {(match.verdict || "—").replace("_", " ")}
                        </span>{" "}
                        <span className="meta">
                          ({match.match_type}
                          {match.amount_diff !== null && match.amount_diff !== undefined
                            ? ` · amount diff ${money(match.amount_diff)}`
                            : ""}
                          )
                        </span>
                      </p>
                    )}

                    <h3>Line items &amp; GL coding</h3>
                    <div className="tablewrap">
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
                              <td>
                                {li.predicted_gl_account_id ?? (
                                  <em className="bad-text">needs coding</em>
                                )}
                              </td>
                              <td className="why">{li.gl_reason || "—"}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </>
                ) : (
                  <p className="empty-detail">Not processed yet — run "Process pending".</p>
                )}

                {detail.bill && (
                  <div className="decide">
                    <button className="btn grad big" onClick={() => act("approve")} disabled={busy}>
                      Approve bill
                    </button>
                    <button className="btn ghost-danger big" onClick={() => act("reject")} disabled={busy}>
                      Reject
                    </button>
                  </div>
                )}
              </div>
            )}
          </section>
        </main>
      </div>

      {toast && (
        <div className="toast" role="status">
          <span className="toast-dot" />
          {toast}
        </div>
      )}
    </div>
  );
}
