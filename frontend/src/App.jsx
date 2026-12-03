import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import "./App.css";

const API = "http://localhost:8000";
const GATE = 0.85; // auto-draft line

const TABS = [
  { key: "review", label: "Review" },
  { key: "auto_drafted", label: "Auto-drafted" },
  { key: "approved", label: "Approved" },
  { key: "received", label: "Received" },
  { key: "extracted", label: "Extracted" },
  { key: "rejected", label: "Rejected" },
  { key: "", label: "All" },
];

const STATUS_LABEL = {
  review: "Needs review",
  auto_drafted: "Auto-drafted",
  approved: "Approved",
  extracted: "Read",
  received: "Waiting",
  rejected: "Rejected",
};

const STAGE_LABEL = { text: "PDF text", ocr: "Scan (OCR)", vision: "AI vision" };

function fileName(path) {
  return (path || "").split("/").pop();
}

function money(v) {
  if (v === null || v === undefined) return "—";
  return Number(v).toLocaleString("en-PK", { minimumFractionDigits: 2 });
}

function fmtDate(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}

/* ---------------- icons ---------------- */
const I = {
  mail: (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><rect x="2" y="4" width="20" height="16" rx="2" /><path d="m22 7-10 6L2 7" /></svg>
  ),
  upload: (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" /><path d="m17 8-5-5-5 5M12 3v12" /></svg>
  ),
  download: (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" /><path d="m7 10 5 5 5-5M12 15V3" /></svg>
  ),
  bolt: (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="currentColor"><path d="M13 2 3 14h7l-1 8 10-12h-7l1-8z" /></svg>
  ),
  check: (
    <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3.2"><path d="M20 6 9 17l-5-5" /></svg>
  ),
  alert: (
    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2"><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z" /><path d="M12 9v4M12 17h.01" /></svg>
  ),
  pencil: (
    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><path d="M17 3a2.8 2.8 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z" /></svg>
  ),
  back: (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4"><path d="m15 18-6-6 6-6" /></svg>
  ),
};

function Rosette({ className = "", size = 38 }) {
  const petals = Array.from({ length: 12 }, (_, i) => i * 30);
  return (
    <svg className={className} width={size} height={size} viewBox="0 0 100 100" aria-hidden="true">
      {petals.map((a) => (
        <ellipse key={a} cx="50" cy="26" rx="11" ry="24" transform={`rotate(${a} 50 50)`} />
      ))}
      <circle cx="50" cy="50" r="7" />
    </svg>
  );
}

/* Confidence ring with a tick at the 85% auto-draft line */
function Ring({ conf, big = false }) {
  if (conf === null || conf === undefined) return null;
  const size = big ? 104 : 44;
  const sw = big ? 8 : 4.5;
  const r = (size - sw) / 2;
  const c = 2 * Math.PI * r;
  const tone = conf >= GATE ? "pass" : conf >= 0.5 ? "warn" : "fail";
  const gateAngle = (-90 + GATE * 360) * (Math.PI / 180);
  const gx1 = size / 2 + (r - sw * 0.9) * Math.cos(gateAngle);
  const gy1 = size / 2 + (r - sw * 0.9) * Math.sin(gateAngle);
  const gx2 = size / 2 + (r + sw * 0.9) * Math.cos(gateAngle);
  const gy2 = size / 2 + (r + sw * 0.9) * Math.sin(gateAngle);
  return (
    <span className={`ring ring--${tone} ${big ? "ring--big" : ""}`} style={{ width: size, height: size }}>
      <svg width={size} height={size}>
        <circle className="ring__track" cx={size / 2} cy={size / 2} r={r} strokeWidth={sw} />
        <circle
          className="ring__value"
          cx={size / 2}
          cy={size / 2}
          r={r}
          strokeWidth={sw}
          style={{
            "--circ": c,
            strokeDasharray: c,
            strokeDashoffset: c * (1 - conf),
            transform: "rotate(-90deg)",
            transformOrigin: "center",
          }}
        />
        <line className="ring__gate" x1={gx1} y1={gy1} x2={gx2} y2={gy2} />
      </svg>
      <span className="ring__num">
        {Math.round(conf * 100)}
        {big && <small>%</small>}
      </span>
    </span>
  );
}

/* Click-to-correct field: logs a correction, never edits the extraction */
function Field({ label, field, value, display, onCorrect }) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [logged, setLogged] = useState(false);

  async function save() {
    if (!draft.trim()) return setEditing(false);
    await onCorrect(field, value ?? "", draft.trim());
    setEditing(false);
    setLogged(true);
  }

  return (
    <div className="field">
      <span className="field__label">{label}</span>
      {editing ? (
        <span className="field__form">
          <input
            autoFocus
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") save();
              if (e.key === "Escape") setEditing(false);
            }}
          />
          <button onClick={save} aria-label="Save correction">{I.check}</button>
        </span>
      ) : (
        <button
          className="field__value"
          title="Click to correct this field"
          onClick={() => {
            setDraft(value ?? "");
            setEditing(true);
          }}
        >
          {display}
          {I.pencil}
        </button>
      )}
      {logged && <span className="field__logged">Correction logged — original kept on record</span>}
    </div>
  );
}

export default function App() {
  const [tab, setTab] = useState("review");
  const [docs, setDocs] = useState([]);
  const [counts, setCounts] = useState({});
  const [selected, setSelected] = useState(null);
  const [detail, setDetail] = useState(null);
  const [glMap, setGlMap] = useState({});
  const [loading, setLoading] = useState(true);
  const [detailLoading, setDetailLoading] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [toasts, setToasts] = useState([]);
  const [armed, setArmed] = useState(null);
  const [stamp, setStamp] = useState(null);
  const [dragging, setDragging] = useState(false);
  const [apiUp, setApiUp] = useState(null);
  const [sheetOpen, setSheetOpen] = useState(false);
  const armTimer = useRef(null);
  const dragCount = useRef(0);
  const tabRefs = useRef({});
  const pillRef = useRef(null);

  function toast(title, sub = "", tone = "ok") {
    const id = Date.now() + Math.random();
    setToasts((t) => [...t, { id, title, sub, tone }]);
    setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), 4200);
  }

  const loadCounts = useCallback(async () => {
    try {
      const r = await fetch(`${API}/documents`);
      if (!r.ok) return;
      const all = await r.json();
      const c = { total: all.length };
      for (const d of all) c[d.status] = (c[d.status] || 0) + 1;
      setCounts(c);
    } catch {
      /* decorative */
    }
  }, []);

  const loadDocs = useCallback(async () => {
    setLoading(true);
    try {
      const url = tab ? `${API}/documents?status=${tab}` : `${API}/documents`;
      const r = await fetch(url);
      if (!r.ok) throw new Error(`API ${r.status}`);
      const data = await r.json();
      setDocs(data);
      setError("");
      return data;
    } catch (e) {
      setError(`Cannot reach the BillMind API at ${API} — is the backend running? (${e.message})`);
      return [];
    } finally {
      setLoading(false);
    }
  }, [tab]);

  useEffect(() => {
    loadDocs();
    loadCounts();
    setSelected(null);
    setDetail(null);
    setSheetOpen(false);
  }, [loadDocs, loadCounts]);

  useEffect(() => {
    fetch(`${API}/gl-accounts`)
      .then((r) => (r.ok ? r.json() : []))
      .then((rows) => setGlMap(Object.fromEntries(rows.map((g) => [g.id, g]))))
      .catch(() => {});
    const ping = () =>
      fetch(`${API}/health`)
        .then((r) => setApiUp(r.ok))
        .catch(() => setApiUp(false));
    ping();
    const t = setInterval(ping, 15000);
    return () => clearInterval(t);
  }, []);

  /* sliding tab pill */
  useLayoutEffect(() => {
    const el = tabRefs.current[tab || "all"];
    const pill = pillRef.current;
    if (el && pill) {
      pill.style.transform = `translate(${el.offsetLeft}px, ${el.offsetTop}px)`;
      pill.style.width = `${el.offsetWidth}px`;
      pill.style.height = `${el.offsetHeight}px`;
    }
  }, [tab, docs]);

  const openDoc = useCallback(async (id) => {
    setSelected(id);
    setDetail(null);
    setDetailLoading(true);
    setSheetOpen(true);
    setArmed(null);
    try {
      const r = await fetch(`${API}/documents/${id}`);
      if (!r.ok) throw new Error(`API ${r.status}`);
      setDetail(await r.json());
    } catch (e) {
      setError(`Could not load document ${id}: ${e.message}`);
    } finally {
      setDetailLoading(false);
    }
  }, []);

  async function act(action) {
    if (!selected || busy) return;
    if (armed !== action) {
      setArmed(action);
      clearTimeout(armTimer.current);
      armTimer.current = setTimeout(() => setArmed(null), 4000);
      return;
    }
    clearTimeout(armTimer.current);
    setArmed(null);
    setBusy(action);
    const idx = docs.findIndex((d) => d.id === selected);
    try {
      const r = await fetch(`${API}/documents/${selected}/${action}`, { method: "POST" });
      const body = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(body.detail || `API ${r.status}`);
      setStamp(action);
      toast(
        action === "approve" ? `Bill #${selected} approved` : `Document #${selected} rejected`,
        action === "approve" ? "It is ready to post." : "It will not be posted."
      );
      const fresh = await loadDocs();
      await loadCounts();
      // Auto-advance: move to the next document in this list on its own,
      // so the reviewer never has to click "next" after a decision.
      const stillThere = fresh.findIndex((d) => d.id === selected);
      const next =
        stillThere >= 0
          ? fresh[stillThere + 1] || fresh[stillThere - 1] || null
          : fresh[idx] || fresh[idx - 1] || null;
      setTimeout(() => {
        setStamp(null);
        if (next) openDoc(next.id);
        else {
          setSelected(null);
          setDetail(null);
          setSheetOpen(false);
        }
      }, 1100);
    } catch (e) {
      toast(`${action} failed`, e.message, "fail");
    } finally {
      setBusy("");
    }
  }

  async function correct(field, oldValue, newValue) {
    try {
      const r = await fetch(`${API}/documents/${selected}/correct`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ field, old_value: String(oldValue ?? ""), new_value: newValue }),
      });
      if (!r.ok) throw new Error(`API ${r.status}`);
      toast("Correction logged", "The original reading stays on record.");
    } catch (e) {
      toast("Correction failed", e.message, "fail");
    }
  }

  async function uploadFile(file) {
    if (!file) return;
    setBusy("upload");
    try {
      const fd = new FormData();
      fd.append("file", file);
      const r = await fetch(`${API}/documents/upload`, { method: "POST", body: fd });
      if (!r.ok) throw new Error(`API ${r.status}`);
      const doc = await r.json();
      toast(`Uploaded ${file.name}`, `Saved as document #${doc.id}. Now press Process.`);
      await Promise.all([loadDocs(), loadCounts()]);
    } catch (err) {
      toast("Upload failed", err.message, "fail");
    } finally {
      setBusy("");
    }
  }

  async function processPending() {
    setBusy("process");
    try {
      const r = await fetch(`${API}/documents/process-pending`, { method: "POST" });
      const s = await r.json();
      toast(
        `Processed ${s.processed} document${s.processed === 1 ? "" : "s"}`,
        `${s.auto_drafted} auto-drafted · ${s.review} need review · ${s.failed.length} failed`
      );
      await Promise.all([loadDocs(), loadCounts()]);
    } catch (e) {
      toast("Process failed", e.message, "fail");
    } finally {
      setBusy("");
    }
  }

  async function syncGmail() {
    setBusy("sync");
    try {
      const r = await fetch(`${API}/ingest/gmail/sync`, { method: "POST" });
      const body = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(body.detail || `API ${r.status}`);
      toast("Gmail sync done", "New attachments are waiting under Received.");
      await Promise.all([loadDocs(), loadCounts()]);
    } catch (e) {
      toast("Gmail sync failed", e.message, "fail");
    } finally {
      setBusy("");
    }
  }

  /* drag & drop upload */
  useEffect(() => {
    const enter = (e) => {
      e.preventDefault();
      dragCount.current += 1;
      setDragging(true);
    };
    const leave = (e) => {
      e.preventDefault();
      dragCount.current -= 1;
      if (dragCount.current <= 0) setDragging(false);
    };
    const over = (e) => e.preventDefault();
    const drop = (e) => {
      e.preventDefault();
      dragCount.current = 0;
      setDragging(false);
      uploadFile(e.dataTransfer.files?.[0]);
    };
    window.addEventListener("dragenter", enter);
    window.addEventListener("dragleave", leave);
    window.addEventListener("dragover", over);
    window.addEventListener("drop", drop);
    return () => {
      window.removeEventListener("dragenter", enter);
      window.removeEventListener("dragleave", leave);
      window.removeEventListener("dragover", over);
      window.removeEventListener("drop", drop);
    };
  }, []);

  /* keyboard: J/K move, A approve, R reject */
  useEffect(() => {
    const onKey = (e) => {
      if (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA") return;
      const k = e.key.toLowerCase();
      if (k === "j" || k === "k") {
        const idx = docs.findIndex((d) => d.id === selected);
        const next = k === "j" ? Math.min(docs.length - 1, idx + 1) : Math.max(0, idx - 1);
        if (docs[next]) openDoc(docs[next].id);
      } else if (k === "a" && detail?.bill) act("approve");
      else if (k === "r" && detail?.bill) act("reject");
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  /* ---------- derived, plain-English readings ---------- */
  const ext = detail?.extraction;
  const match = detail?.bill?.matches?.[0];
  const conf = detail?.confidence;
  const totalsDiff =
    ext && ext.subtotal !== null && ext.tax !== null && ext.total !== null
      ? Number(ext.subtotal) + Number(ext.tax) - Number(ext.total)
      : null;
  const totalsOk = totalsDiff !== null ? Math.abs(totalsDiff) < 0.01 : null;

  const flags = [];
  if (detail && ext) {
    if (totalsOk === false)
      flags.push({ tone: "fail", text: `Totals are off by ${money(Math.abs(totalsDiff))}` });
    if (match?.verdict === "mismatch")
      flags.push({ tone: "fail", text: "Doesn't match the purchase order" });
    if (match?.verdict === "short_pay")
      flags.push({ tone: "warn", text: "Less than the purchase order — check before paying" });
    if (match?.verdict === "no_po")
      flags.push({ tone: "warn", text: "No purchase order found for this invoice" });
    if (conf !== null && conf !== undefined && conf === 0.3)
      flags.push({ tone: "warn", text: "Looks like a duplicate of an earlier invoice" });
    else if (conf !== null && conf !== undefined && conf < GATE)
      flags.push({ tone: "warn", text: `Confidence ${Math.round(conf * 100)}% is below the 85% auto-draft line` });
    if (ext.line_items.some((li) => li.predicted_gl_account_id === null))
      flags.push({ tone: "warn", text: "Some lines still need a GL account" });
  }

  const headerFields = ext
    ? [ext.vendor_text, ext.invoice_number, ext.invoice_date, ext.due_date, ext.subtotal, ext.tax, ext.total]
    : [];
  const headerRead = headerFields.filter((v) => v !== null && v !== undefined && v !== "").length;
  const glScores = (ext?.line_items || []).map((li) => li.gl_confidence).filter((v) => v !== null && v !== undefined);
  const weakestGl = glScores.length ? Math.min(...glScores) : null;

  const signals = ext
    ? [
        {
          label: "How it was read",
          value: STAGE_LABEL[ext.stage_used] || ext.stage_used,
          tone: ext.stage_used === "text" ? "pass" : "warn",
          meter: ext.stage_used === "text" ? 1 : ext.stage_used === "ocr" ? 0.7 : 0.6,
        },
        {
          label: "PO verdict",
          value: match ? match.verdict?.replace("_", " ") || "—" : "—",
          tone: match?.verdict === "matched" ? "pass" : match?.verdict === "mismatch" ? "fail" : "warn",
          meter: match?.verdict === "matched" ? 1 : match?.verdict === "short_pay" ? 0.5 : match?.verdict === "no_po" ? 0.35 : 0.15,
        },
        {
          label: "Line items found",
          value: String(ext.line_items.length),
          tone: ext.line_items.length ? "pass" : "fail",
          meter: ext.line_items.length ? 1 : 0.05,
        },
        {
          label: "Header fields read",
          value: `${headerRead} of 7`,
          tone: headerRead === 7 ? "pass" : headerRead >= 5 ? "warn" : "fail",
          meter: headerRead / 7,
        },
        {
          label: "Weakest GL guess",
          value: weakestGl !== null ? `${Math.round(weakestGl * 100)}%` : "—",
          tone: weakestGl === null ? "warn" : weakestGl >= 0.7 ? "pass" : weakestGl >= 0.5 ? "warn" : "fail",
          meter: weakestGl ?? 0.1,
        },
        {
          label: "Totals add up",
          value: totalsOk === null ? "—" : totalsOk ? "Yes" : "No",
          tone: totalsOk ? "pass" : "fail",
          meter: totalsOk ? 1 : 0.05,
        },
      ]
    : [];

  const pipeNotes = detail
    ? [
        detail.source === "gmail" ? "Gmail" : "Upload",
        detail.doc_type || "—",
        ext ? STAGE_LABEL[ext.stage_used] || ext.stage_used : "—",
        ext ? `${ext.line_items.length} line${ext.line_items.length === 1 ? "" : "s"}` : "—",
        match ? (match.verdict || "—").replace("_", " ") : "—",
        conf !== null && conf !== undefined ? `${Math.round(conf * 100)}%` : "—",
        STATUS_LABEL[detail.status] || detail.status,
      ]
    : [];
  const PIPE = ["Received", "Classified", "Read", "GL coded", "PO match", "Scored", "Routed"];

  const dockText = !detail
    ? ""
    : totalsOk === false
      ? "The totals don't add up. Check this invoice carefully before you approve it."
      : match?.verdict === "mismatch"
        ? "This doesn't match the purchase order. Check it before you approve."
        : conf === 0.3
          ? "This looks like a duplicate. Reject it unless it is a real second bill."
          : "Check the totals and GL codes, then decide.";

  const pendingCount = counts.received || 0;
  const totalDocs = counts.total || 0;
  const statBar = (n) => (totalDocs ? n / totalDocs : 0);

  return (
    <div className="app">
      <header className="top">
        <div className="brand">
          <Rosette className="mark" size={38} />
          <h1>BillMind</h1>
          <span className={`conn ${apiUp ? "conn--up" : apiUp === false ? "conn--down" : ""}`}>
            {apiUp ? "API connected" : apiUp === false ? "API offline" : "Connecting…"}
          </span>
        </div>
        <div className="actions">
          <button className="btn btn--quiet" onClick={syncGmail} disabled={busy === "sync"}>
            {I.mail} Sync Gmail
          </button>
          <label className="btn btn--quiet">
            {I.upload} Upload invoice
            <input
              type="file"
              accept=".pdf,.png,.jpg,.jpeg"
              hidden
              onChange={(e) => {
                uploadFile(e.target.files?.[0]);
                e.target.value = "";
              }}
            />
          </label>
          <a className="btn btn--quiet" href={`${API}/documents/export.csv`}>
            {I.download} Export CSV
          </a>
          <button
            className={`btn btn--primary ${busy === "process" ? "is-busy" : ""}`}
            onClick={processPending}
            disabled={busy === "process"}
          >
            <span className={busy === "process" ? "spin" : ""}>{I.bolt}</span>
            {busy === "process" ? "Processing…" : `Process ${pendingCount} pending`}
          </button>
        </div>
      </header>

      {error && (
        <div className="banner">
          <span>{error}</span>
          <button onClick={() => { loadDocs(); loadCounts(); }}>Retry</button>
        </div>
      )}

      <section className="stats">
        <button className={`stat stat--warn ${tab === "review" ? "is-active" : ""}`} onClick={() => setTab("review")}>
          <span className="stat__num">{counts.review || 0}</span>
          <span className="stat__label">Needs review</span>
          <span className="stat__bar"><i style={{ transform: `scaleX(${statBar(counts.review || 0)})` }} /></span>
        </button>
        <button className={`stat stat--info ${tab === "auto_drafted" ? "is-active" : ""}`} onClick={() => setTab("auto_drafted")}>
          <span className="stat__num">{counts.auto_drafted || 0}</span>
          <span className="stat__label">Auto-drafted</span>
          <span className="stat__bar"><i style={{ transform: `scaleX(${statBar(counts.auto_drafted || 0)})` }} /></span>
        </button>
        <button className={`stat stat--pass ${tab === "approved" ? "is-active" : ""}`} onClick={() => setTab("approved")}>
          <span className="stat__num">{counts.approved || 0}</span>
          <span className="stat__label">Approved</span>
          <span className="stat__bar"><i style={{ transform: `scaleX(${statBar(counts.approved || 0)})` }} /></span>
        </button>
        <button className={`stat ${tab === "" ? "is-active" : ""}`} onClick={() => setTab("")}>
          <span className="stat__num">{totalDocs}</span>
          <span className="stat__label">All documents</span>
          <span className="stat__bar"><i style={{ transform: "scaleX(1)" }} /></span>
        </button>
      </section>

      <div className="workspace">
        <aside className={`queue ${busy === "process" ? "is-scanning" : ""}`}>
          <div className="tabs">
            <div className="tabs__track">
              <span className="tabs__pill" ref={pillRef} />
              {TABS.map((t) => (
                <button
                  key={t.key || "all"}
                  ref={(el) => (tabRefs.current[t.key || "all"] = el)}
                  className="tabs__tab"
                  aria-pressed={tab === t.key}
                  onClick={() => setTab(t.key)}
                >
                  {t.label}
                  <span className="tabs__count">{t.key ? counts[t.key] || 0 : totalDocs}</span>
                </button>
              ))}
            </div>
          </div>

          {loading ? (
            <div className="skeletons">
              {[0, 1, 2, 3, 4].map((i) => (
                <div key={i} className="skeleton" style={{ "--i": i }} />
              ))}
            </div>
          ) : docs.length === 0 ? (
            <div className="empty">
              <Rosette className="rosette" size={120} />
              <h3>All clear here</h3>
              <p>Nothing is waiting in this list.</p>
            </div>
          ) : (
            <ul className="list">
              {docs.map((d, i) => (
                <li key={d.id} style={{ "--i": Math.min(i, 12) }}>
                  <button
                    className={`row ${selected === d.id ? "is-selected" : ""}`}
                    onClick={() => openDoc(d.id)}
                  >
                    <Ring conf={d.confidence} />
                    <span className="row__main">
                      <span className="row__name">{fileName(d.file_path)}</span>
                      <span className="row__sub">
                        <span>{d.doc_type || "unclassified"}</span>
                        <span>{fmtDate(d.created_at)}</span>
                      </span>
                    </span>
                    <span
                      className={`chip ${
                        d.status === "approved" || d.status === "auto_drafted"
                          ? "chip--pass"
                          : d.status === "review"
                            ? "chip--warn"
                            : d.status === "rejected"
                              ? "chip--fail"
                              : "chip--info"
                      }`}
                    >
                      {STATUS_LABEL[d.status] || d.status}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}

          <div className="queue__keys">
            <kbd>J</kbd> <kbd>K</kbd> move <kbd>A</kbd> approve <kbd>R</kbd> reject
          </div>
        </aside>

        <section className={`sheet ${sheetOpen ? "is-open" : ""}`}>
          {detailLoading ? (
            <div className="skeletons">
              {[0, 1, 2, 3].map((i) => (
                <div key={i} className="skeleton" style={{ "--i": i, height: 90 }} />
              ))}
            </div>
          ) : !detail ? (
            <div className="empty empty--tall">
              <Rosette className="rosette" size={120} />
              <h3>Pick a document</h3>
              <p>Click any invoice on the left. You will see what the system read, how sure it is, and what needs your decision.</p>
            </div>
          ) : (
            <div className="detail" key={detail.id}>
              <button className="back" onClick={() => setSheetOpen(false)}>
                {I.back} Back to list
              </button>

              <div className="detail__head">
                <div className="detail__title">
                  <h2>{ext?.vendor_text || fileName(detail.file_path)}</h2>
                  <div className="detail__meta">
                    <span
                      className={`chip ${
                        detail.status === "approved" || detail.status === "auto_drafted"
                          ? "chip--pass"
                          : detail.status === "review"
                            ? "chip--warn"
                            : detail.status === "rejected"
                              ? "chip--fail"
                              : "chip--info"
                      }`}
                    >
                      {STATUS_LABEL[detail.status] || detail.status}
                    </span>
                    <span className="muted">{fileName(detail.file_path)}</span>
                  </div>
                </div>
                <div className="score">
                  <Ring conf={conf} big />
                  <span>Confidence</span>
                </div>
              </div>

              {flags.length > 0 && (
                <div className="flags">
                  {flags.map((f, i) => (
                    <span key={i} className={`flags__item flags__item--${f.tone}`} style={{ "--i": i }}>
                      {I.alert} {f.text}
                    </span>
                  ))}
                </div>
              )}

              <ol className="pipe">
                {PIPE.map((name, i) => (
                  <li key={name} className={ext ? "is-done" : ""} style={{ "--i": i }}>
                    <span className="pipe__dot">{ext ? I.check : ""}</span>
                    <span className="pipe__name">{name}</span>
                    <span className="pipe__note">{pipeNotes[i]}</span>
                  </li>
                ))}
              </ol>

              {ext ? (
                <>
                  <div className="fields">
                    <Field label="Vendor" field="vendor_text" value={ext.vendor_text} display={ext.vendor_text || "—"} onCorrect={correct} />
                    <Field label="Invoice number" field="invoice_number" value={ext.invoice_number} display={ext.invoice_number || "—"} onCorrect={correct} />
                    <Field label="Invoice date" field="invoice_date" value={ext.invoice_date} display={fmtDate(ext.invoice_date)} onCorrect={correct} />
                    <Field label="Due date" field="due_date" value={ext.due_date} display={fmtDate(ext.due_date)} onCorrect={correct} />
                  </div>

                  <div className={`proof ${totalsOk === false ? "proof--fail" : ""}`}>
                    <div className="proof__head">
                      <h3>Totals check</h3>
                      <span className="proof__currency">{ext.currency || ""}</span>
                      <span className="proof__verdict">
                        {totalsOk ? <>{I.check} Adds up</> : <>{I.alert} Blocked from auto-post</>}
                      </span>
                    </div>
                    <div className="proof__sum">
                      <div className="field">
                        <span className="field__label">Subtotal</span>
                        <span className="field__value">{money(ext.subtotal)}</span>
                      </div>
                      <span className="proof__op">+</span>
                      <div className="field">
                        <span className="field__label">Tax</span>
                        <span className="field__value">{money(ext.tax)}</span>
                      </div>
                      <span className="proof__op proof__op--eq">{totalsOk ? "=" : "≠"}</span>
                      <div className="field">
                        <span className="field__label">Total</span>
                        <span className="field__value">{money(ext.total)}</span>
                      </div>
                    </div>
                    {totalsOk === false && (
                      <p className="proof__why">
                        Subtotal plus tax is {money(Math.abs(totalsDiff))}{" "}
                        {totalsDiff < 0 ? "less" : "more"} than the total. A person has to review
                        this invoice — it can never post on its own.
                      </p>
                    )}
                  </div>

                  <div className="split">
                    <div className="panel">
                      <h3>Purchase order match</h3>
                      {match ? (
                        <div className="po">
                          <div className="po__head">
                            <span
                              className={`chip ${
                                match.verdict === "matched"
                                  ? "chip--pass"
                                  : match.verdict === "mismatch"
                                    ? "chip--fail"
                                    : "chip--warn"
                              }`}
                            >
                              {(match.verdict || "—").replace("_", " ")}
                            </span>
                            <span className="muted">
                              {match.po_id ? `PO record ${match.po_id}` : "No PO"} · {match.match_type} match
                            </span>
                          </div>
                          <dl className="po__diffs">
                            <div className={Number(match.qty_diff || 0) !== 0 ? "is-off" : ""}>
                              <dt>Quantity diff</dt>
                              <dd>{match.qty_diff ?? "—"}</dd>
                            </div>
                            <div className={Number(match.price_diff || 0) !== 0 ? "is-off" : ""}>
                              <dt>Price diff</dt>
                              <dd>{match.price_diff !== null && match.price_diff !== undefined ? money(match.price_diff) : "—"}</dd>
                            </div>
                            <div className={Number(match.amount_diff || 0) !== 0 ? "is-off" : ""}>
                              <dt>Amount diff</dt>
                              <dd>
                                {match.amount_diff !== null && match.amount_diff !== undefined
                                  ? `${Number(match.amount_diff) > 0 ? "+" : ""}${money(match.amount_diff)}`
                                  : "—"}
                              </dd>
                            </div>
                          </dl>
                        </div>
                      ) : (
                        <p className="muted">No purchase order was matched to this invoice.</p>
                      )}
                    </div>

                    <div className="panel">
                      <h3>What the score looks at</h3>
                      <ul className="signals">
                        {signals.map((s, i) => (
                          <li key={s.label} style={{ "--i": i }}>
                            <span>{s.label}</span>
                            <span className="meter"><i className={s.tone} style={{ transform: `scaleX(${Math.max(0.04, Math.min(1, s.meter))})` }} /></span>
                            <span>
                              <strong>{s.value}</strong> <span className={`dot ${s.tone}`} style={{ display: "inline-block", verticalAlign: "middle", marginLeft: 6 }} />
                            </span>
                          </li>
                        ))}
                      </ul>
                    </div>
                  </div>

                  <div className="lines">
                    <h3>Line items &amp; GL coding</h3>
                    <table>
                      <thead>
                        <tr>
                          <th>Description</th>
                          <th className="num">Qty</th>
                          <th className="num">Unit price</th>
                          <th className="num">Amount</th>
                          <th>GL account</th>
                        </tr>
                      </thead>
                      <tbody>
                        {ext.line_items.map((li, i) => {
                          const gl = li.predicted_gl_account_id ? glMap[li.predicted_gl_account_id] : null;
                          return (
                            <tr key={li.id} style={{ "--i": i }}>
                              <td className="lines__desc">{li.description}</td>
                              <td className="num" data-label="Qty">{li.qty ?? "—"}</td>
                              <td className="num" data-label="Unit price">{money(li.unit_price)}</td>
                              <td className="num" data-label="Amount">{money(li.amount)}</td>
                              <td className="lines__gl">
                                {gl ? (
                                  <>
                                    <span className="gl">
                                      <b>{gl.code}</b> {gl.name}
                                      {li.gl_confidence !== null && li.gl_confidence !== undefined && (
                                        <em className={li.gl_confidence >= 0.7 ? "pass" : "warn"}>
                                          {Math.round(li.gl_confidence * 100)}% sure
                                        </em>
                                      )}
                                    </span>
                                    {li.gl_reason && <p>{li.gl_reason}</p>}
                                  </>
                                ) : (
                                  <span className="gl"><em className="warn">Needs a GL account</em></span>
                                )}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </>
              ) : (
                <div className="empty">
                  <h3>Not read yet</h3>
                  <p>This document is waiting. Press "Process {pendingCount} pending" at the top and the system will read it.</p>
                </div>
              )}

              {detail.bill && (
                <div className="dock">
                  <p>{armed ? "Press the same button again to confirm." : dockText}</p>
                  <div className="dock__actions">
                    <button
                      className={`btn btn--reject ${armed === "reject" ? "is-armed" : ""}`}
                      onClick={() => act("reject")}
                      disabled={busy !== ""}
                    >
                      {armed === "reject" ? "Sure? Press again" : "Reject"} <kbd>R</kbd>
                    </button>
                    <button
                      className={`btn btn--approve ${armed === "approve" ? "is-armed" : ""}`}
                      onClick={() => act("approve")}
                      disabled={busy !== ""}
                    >
                      {armed === "approve" ? "Sure? Press again" : "Approve bill"} <kbd>A</kbd>
                    </button>
                  </div>
                </div>
              )}

              {stamp && (
                <div className={`stamp stamp--${stamp}`}>
                  <span>{stamp === "approve" ? "Approved" : "Rejected"}</span>
                </div>
              )}
            </div>
          )}
        </section>
      </div>

      {dragging && (
        <div className="drop">
          <Rosette className="rosette" size={180} />
          Drop the invoice to upload it
        </div>
      )}

      <div className="toasts">
        {toasts.map((t) => (
          <div key={t.id} className={`toast ${t.tone === "fail" ? "toast--fail" : ""}`}>
            <span className="toast__icon">{t.tone === "fail" ? "!" : I.check}</span>
            <span>
              <strong>{t.title}</strong>
              {t.sub && <span>{t.sub}</span>}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}
