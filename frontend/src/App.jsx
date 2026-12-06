import { useCallback, useEffect, useRef, useState } from "react";
import "./App.css";

const API = import.meta.env.VITE_API_BASE || "http://localhost:8000";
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

const STATUS_TONE = {
  review: "warn",
  auto_drafted: "success",
  approved: "primary",
  extracted: "muted",
  received: "muted",
  rejected: "danger",
};

const STAGE_LABEL = { text: "PDF text", ocr: "Scan (OCR)", vision: "AI vision" };

const DOC_TYPE_LABEL = {
  invoice: "Invoice",
  purchase_order: "Purchase Order",
  remittance: "Remittance",
  other: "Other",
};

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

/* Animated count-up for KPI cards */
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

/* Confidence ring with a tick at the 85% auto-draft line */
function ConfidenceRing({ value, size = 44, big = false }) {
  if (value === null || value === undefined) return null;
  const pct = Math.round(value * 100);
  const sw = big ? 7 : 3.5;
  const r = (size - sw) / 2;
  const circ = 2 * Math.PI * r;
  const offset = circ - (pct / 100) * circ;
  const color = pct >= 85 ? "var(--success)" : pct >= 60 ? "var(--warn)" : "var(--danger)";
  const gateAngle = (-90 + GATE * 360) * (Math.PI / 180);
  const gx1 = size / 2 + (r - sw) * Math.cos(gateAngle);
  const gy1 = size / 2 + (r - sw) * Math.sin(gateAngle);
  const gx2 = size / 2 + (r + sw) * Math.cos(gateAngle);
  const gy2 = size / 2 + (r + sw) * Math.sin(gateAngle);
  return (
    <div className={`conf-ring ${big ? "conf-ring--big" : ""}`} style={{ width: size, height: size }} title={`${pct}% confidence`}>
      <svg width={size} height={size}>
        <circle className="track" cx={size / 2} cy={size / 2} r={r} />
        <circle
          className="progress"
          cx={size / 2}
          cy={size / 2}
          r={r}
          stroke={color}
          strokeDasharray={circ}
          strokeDashoffset={offset}
        />
        <line className="gate-tick" x1={gx1} y1={gy1} x2={gx2} y2={gy2} />
      </svg>
      <span className="conf-value">
        {pct}
        {big && <small>%</small>}
      </span>
    </div>
  );
}

function StatusChip({ status }) {
  return (
    <span className={`chip chip-${STATUS_TONE[status] || "muted"}`}>
      {STATUS_LABEL[status] || status?.replace("_", " ")}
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
  const [addingLine, setAddingLine] = useState(false);
  const [lineForm, setLineForm] = useState({
    description: "",
    qty: "",
    unit_price: "",
    amount: "",
    gl_account_id: "",
  });
  const armTimer = useRef(null);
  const dragCount = useRef(0);

  function toast(title, sub = "", tone = "success") {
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
      // Auto-advance: move to the next document in this list on its own.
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
      toast(`${action} failed`, e.message, "error");
    } finally {
      setBusy("");
    }
  }

  async function treatAsInvoice() {
    if (!selected || busy) return;
    setBusy("treat");
    setError("");
    try {
      const r = await fetch(`${API}/documents/${selected}/treat-as-invoice`, { method: "POST" });
      const body = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(body.detail || body.message || `API ${r.status}`);
      // Refresh detail from response so draft bill + review actions appear without reload
      setDetail(body);
      toast("Treated as invoice", "Draft bill created — ready for review.");
      await Promise.all([loadDocs(), loadCounts()]);
    } catch (e) {
      // Plain-English backend detail in the existing error banner style
      setError(e.message || "Could not treat this document as an invoice.");
    } finally {
      setBusy("");
    }
  }

  async function addLineItem(e) {
    e?.preventDefault?.();
    if (!selected || busy) return;
    const description = (lineForm.description || "").trim();
    if (!description) {
      setError("Description is required to add a line item.");
      return;
    }
    setBusy("add-line");
    setError("");
    try {
      const payload = {
        description,
        qty: lineForm.qty === "" ? null : Number(lineForm.qty),
        unit_price: lineForm.unit_price === "" ? null : Number(lineForm.unit_price),
        amount: lineForm.amount === "" ? null : Number(lineForm.amount),
        gl_account_id: lineForm.gl_account_id === "" ? null : Number(lineForm.gl_account_id),
      };
      const r = await fetch(`${API}/documents/${selected}/line-items`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const body = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(body.detail || body.message || `API ${r.status}`);
      setDetail(body);
      setAddingLine(false);
      setLineForm({ description: "", qty: "", unit_price: "", amount: "", gl_account_id: "" });
      toast("Line item added", "Saved on this document.");
      await Promise.all([loadDocs(), loadCounts()]);
    } catch (err) {
      setError(typeof err.message === "string" ? err.message : "Could not add the line item.");
    } finally {
      setBusy("");
    }
  }

  async function setLineGl(itemId, glAccountId) {
    if (!selected || busy || !glAccountId) return;
    setBusy(`gl-${itemId}`);
    setError("");
    try {
      const r = await fetch(`${API}/documents/${selected}/line-items/${itemId}/gl`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ gl_account_id: Number(glAccountId) }),
      });
      const body = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(body.detail || body.message || `API ${r.status}`);
      setDetail(body);
      toast("GL account updated", "Coding saved.");
    } catch (err) {
      setError(typeof err.message === "string" ? err.message : "Could not update the GL account.");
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
      toast("Correction failed", e.message, "error");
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
      toast("Upload failed", err.message, "error");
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
      toast("Process failed", e.message, "error");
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
      toast("Gmail sync failed", e.message, "error");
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
  const glOptions = Object.values(glMap).sort((a, b) =>
    String(a.code).localeCompare(String(b.code))
  );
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

  // Treat-as-invoice: non-invoice docs that still have no bill (old dead-end "Extracted" state)
  const showTreatAsInvoice =
    detail && detail.doc_type !== "invoice" && detail.bill == null;

  return (
    <div className="app">
      <header className="header">
        <div className="brand">
          <div className="logo">B</div>
          <div>
            <h1>BillMind</h1>
            <span className="tagline">Intelligent AP</span>
          </div>
          <span className={`conn ${apiUp ? "conn--up" : apiUp === false ? "conn--down" : ""}`}>
            {apiUp ? "API connected" : apiUp === false ? "API offline" : "Connecting…"}
          </span>
        </div>
        <div className="actions">
          <button className="btn ghost" onClick={syncGmail} disabled={busy === "sync"}>
            {I.mail} Sync Gmail
          </button>
          <label className="btn ghost">
            {I.upload} Upload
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
          <button className="btn primary" onClick={processPending} disabled={busy === "process"}>
            {I.bolt} {busy === "process" ? "Processing…" : `Process ${pendingCount} pending`}
          </button>
          <a className="btn ghost" href={`${API}/documents/export.csv`}>
            {I.download} Export CSV
          </a>
        </div>
      </header>

      <section className="kpi-row">
        {[
          { label: "Needs review", value: counts.review || 0, tone: "warn", tabKey: "review" },
          { label: "Auto-drafted", value: counts.auto_drafted || 0, tone: "success", tabKey: "auto_drafted" },
          { label: "Approved", value: counts.approved || 0, tone: "primary", tabKey: "approved" },
          { label: "All documents", value: totalDocs, tone: "muted", tabKey: "" },
        ].map((k, i) => (
          <button
            key={k.label}
            className={`kpi-card tone-${k.tone} ${tab === k.tabKey ? "is-active" : ""}`}
            style={{ animationDelay: `${i * 70}ms` }}
            onClick={() => setTab(k.tabKey)}
          >
            <div className="kpi-value"><CountUp value={k.value} /></div>
            <div className="kpi-label">{k.label}</div>
          </button>
        ))}
      </section>

      <div className="tabs">
        {TABS.map((t) => (
          <button
            key={t.key || "all"}
            className={`tab ${tab === t.key ? "active" : ""}`}
            onClick={() => setTab(t.key)}
          >
            {t.label}
            <span className="tab-count">{t.key ? counts[t.key] || 0 : totalDocs}</span>
          </button>
        ))}
      </div>

      {error && (
        <div className="banner error">
          <span>{error}</span>
          <button onClick={() => { setError(""); loadDocs(); loadCounts(); }}>Retry</button>
        </div>
      )}

      <main className="main">
        <aside className={`list-panel ${busy === "process" ? "is-scanning" : ""}`}>
          {loading ? (
            Array.from({ length: 6 }).map((_, i) => (
              <div key={i} className="doc-card skeleton" style={{ animationDelay: `${i * 80}ms` }} />
            ))
          ) : docs.length === 0 ? (
            <div className="empty">
              <div className="empty-icon">✓</div>
              <p>All clear — nothing in this queue</p>
            </div>
          ) : (
            docs.map((d, i) => (
              <button
                key={d.id}
                className={`doc-card rise ${selected === d.id ? "selected" : ""}`}
                style={{ animationDelay: `${Math.min(i, 12) * 45}ms` }}
                onClick={() => openDoc(d.id)}
              >
                <div className="doc-top">
                  <span className="doc-source">{d.source}</span>
                  <StatusChip status={d.status} />
                </div>
                <div className="doc-name">{fileName(d.file_path) || `Doc #${d.id}`}</div>
                <div className="doc-meta">
                  <span>{d.doc_type || "unclassified"}</span>
                  <span>{fmtDate(d.created_at)}</span>
                  <span className="doc-ring">
                    <ConfidenceRing value={d.confidence} size={38} />
                  </span>
                </div>
              </button>
            ))
          )}
          <div className="list-keys">
            <kbd>J</kbd> <kbd>K</kbd> move <kbd>A</kbd> approve <kbd>R</kbd> reject
          </div>
        </aside>

        <section className={`detail-panel ${sheetOpen ? "is-open" : ""}`}>
          {detailLoading ? (
            <div className="detail-skeleton">
              <div className="sk-line w60" />
              <div className="sk-line w40" />
              <div className="sk-block" />
              <div className="sk-block" />
            </div>
          ) : !detail ? (
            <div className="empty large">
              <div className="empty-icon">←</div>
              <p>Select a document to review</p>
              <small>You will see what the system read, how sure it is, and what needs your decision.</small>
            </div>
          ) : (
            <div className="detail fadein" key={detail.id}>
              <button className="back" onClick={() => setSheetOpen(false)}>
                {I.back} Back to list
              </button>

              <div className="detail-header">
                <div>
                  <h2>{ext?.vendor_text || fileName(detail.file_path)}</h2>
                  <div className="sub">
                    <StatusChip status={detail.status} />
                    <span>{fileName(detail.file_path)}</span>
                  </div>
                </div>
                <div className="score">
                  <ConfidenceRing value={conf} size={76} big />
                  <span>Confidence</span>
                </div>
              </div>

              {/* 1. Classification reason banner — teal design, hidden when null */}
              {detail.classification_reason && (
                <div className="banner info" role="status" style={{ marginBottom: "0.85rem" }}>
                  <span>
                    System read this as:{" "}
                    <strong>{DOC_TYPE_LABEL[detail.doc_type] || detail.doc_type || "Unknown"}</strong>
                    {" — "}
                    {detail.classification_reason}
                  </span>
                </div>
              )}

              {flags.length > 0 && (
                <div className="flags">
                  {flags.map((f, i) => (
                    <span key={i} className={`flag flag--${f.tone}`} style={{ animationDelay: `${i * 70 + 120}ms` }}>
                      {I.alert} {f.text}
                    </span>
                  ))}
                </div>
              )}

              {/* 2. Treat as invoice — only when not already an invoice and no bill yet */}
              {showTreatAsInvoice && (
                <div className="flags" style={{ marginBottom: "0.85rem" }}>
                  <button
                    className="btn primary"
                    onClick={treatAsInvoice}
                    disabled={busy === "treat"}
                    aria-busy={busy === "treat"}
                  >
                    {busy === "treat" ? "Working…" : "Treat as invoice"}
                  </button>
                  <span className="muted" style={{ fontSize: "0.875rem", alignSelf: "center" }}>
                    This was not classified as an invoice. Treat it as one to create a draft bill for review.
                  </span>
                </div>
              )}

              <ol className="pipe">
                {PIPE.map((name, i) => (
                  <li key={name} className={ext ? "is-done" : ""} style={{ "--i": i }}>
                    <span className="pipe-dot">{ext ? I.check : ""}</span>
                    <span className="pipe-name">{name}</span>
                    <span className="pipe-note">{pipeNotes[i]}</span>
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

                  <div className={`totals-gate ${totalsOk ? "pass" : "fail"}`}>
                    <div className="gate-head">
                      <h3>Totals check</h3>
                      <span className="gate-currency">{ext.currency || ""}</span>
                      <span className="gate-verdict">
                        {totalsOk ? <>{I.check} Adds up</> : <>{I.alert} Blocked from auto-post</>}
                      </span>
                    </div>
                    <div className="gate-sum">
                      <div className="gate-num">
                        <span>Subtotal</span>
                        <strong>{money(ext.subtotal)}</strong>
                      </div>
                      <span className="gate-op">+</span>
                      <div className="gate-num">
                        <span>Tax</span>
                        <strong>{money(ext.tax)}</strong>
                      </div>
                      <span className="gate-op gate-op--eq">{totalsOk ? "=" : "≠"}</span>
                      <div className="gate-num">
                        <span>Total</span>
                        <strong>{money(ext.total)}</strong>
                      </div>
                    </div>
                    {totalsOk === false && (
                      <p className="gate-why">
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
                        <>
                          <div className="po-head">
                            <span className={`chip chip-${match.verdict === "matched" ? "success" : match.verdict === "mismatch" ? "danger" : "warn"}`}>
                              {(match.verdict || "—").replace("_", " ")}
                            </span>
                            <span className="muted">
                              {match.po_id ? `PO record ${match.po_id}` : "No PO"} · {match.match_type} match
                            </span>
                          </div>
                          <dl className="po-diffs">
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
                        </>
                      ) : (
                        <p className="muted">No purchase order was matched to this invoice.</p>
                      )}
                    </div>

                    <div className="panel">
                      <h3>What the score looks at</h3>
                      <ul className="signals">
                        {signals.map((s, i) => (
                          <li key={s.label} style={{ "--i": i }}>
                            <span className="sig-label">{s.label}</span>
                            <span className="meter"><i className={s.tone} style={{ transform: `scaleX(${Math.max(0.04, Math.min(1, s.meter))})` }} /></span>
                            <span className="sig-value">
                              <strong>{s.value}</strong>
                              <span className={`dot ${s.tone}`} />
                            </span>
                          </li>
                        ))}
                      </ul>
                    </div>
                  </div>

                  <div className="lines">
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: "0.75rem", flexWrap: "wrap" }}>
                      <h3 style={{ margin: 0 }}>Line items &amp; GL coding</h3>
                      {!addingLine && (
                        <button
                          type="button"
                          className="btn ghost"
                          onClick={() => setAddingLine(true)}
                          disabled={busy !== ""}
                        >
                          Add item
                        </button>
                      )}
                    </div>

                    {addingLine && (
                      <form
                        onSubmit={addLineItem}
                        className="panel"
                        style={{ marginTop: "0.75rem", marginBottom: "0.75rem" }}
                      >
                        <p className="muted" style={{ marginBottom: "0.65rem", fontSize: "0.875rem" }}>
                          Extraction found no lines (or missed some). Add what was on the receipt by hand.
                        </p>
                        <div className="fields" style={{ gridTemplateColumns: "1fr 1fr" }}>
                          <label className="field" style={{ gridColumn: "1 / -1" }}>
                            <span className="field__label">Description</span>
                            <input
                              required
                              value={lineForm.description}
                              onChange={(e) => setLineForm((f) => ({ ...f, description: e.target.value }))}
                              placeholder="e.g. Office supplies"
                              style={{ width: "100%", padding: "0.45rem 0.6rem", borderRadius: 8, border: "1px solid var(--border, #e2e8f0)" }}
                            />
                          </label>
                          <label className="field">
                            <span className="field__label">Qty</span>
                            <input
                              type="number"
                              step="any"
                              value={lineForm.qty}
                              onChange={(e) => setLineForm((f) => ({ ...f, qty: e.target.value }))}
                              style={{ width: "100%", padding: "0.45rem 0.6rem", borderRadius: 8, border: "1px solid var(--border, #e2e8f0)" }}
                            />
                          </label>
                          <label className="field">
                            <span className="field__label">Unit price</span>
                            <input
                              type="number"
                              step="any"
                              value={lineForm.unit_price}
                              onChange={(e) => setLineForm((f) => ({ ...f, unit_price: e.target.value }))}
                              style={{ width: "100%", padding: "0.45rem 0.6rem", borderRadius: 8, border: "1px solid var(--border, #e2e8f0)" }}
                            />
                          </label>
                          <label className="field">
                            <span className="field__label">Amount</span>
                            <input
                              type="number"
                              step="any"
                              value={lineForm.amount}
                              onChange={(e) => setLineForm((f) => ({ ...f, amount: e.target.value }))}
                              style={{ width: "100%", padding: "0.45rem 0.6rem", borderRadius: 8, border: "1px solid var(--border, #e2e8f0)" }}
                            />
                          </label>
                          <label className="field">
                            <span className="field__label">GL account</span>
                            <select
                              value={lineForm.gl_account_id}
                              onChange={(e) => setLineForm((f) => ({ ...f, gl_account_id: e.target.value }))}
                              style={{ width: "100%", padding: "0.45rem 0.6rem", borderRadius: 8, border: "1px solid var(--border, #e2e8f0)" }}
                            >
                              <option value="">— optional —</option>
                              {glOptions.map((g) => (
                                <option key={g.id} value={g.id}>
                                  {g.code} — {g.name}
                                </option>
                              ))}
                            </select>
                          </label>
                        </div>
                        <div className="btns" style={{ marginTop: "0.75rem", display: "flex", gap: "0.5rem" }}>
                          <button type="submit" className="btn primary" disabled={busy === "add-line"}>
                            {busy === "add-line" ? "Saving…" : "Save item"}
                          </button>
                          <button
                            type="button"
                            className="btn ghost"
                            disabled={busy === "add-line"}
                            onClick={() => {
                              setAddingLine(false);
                              setLineForm({ description: "", qty: "", unit_price: "", amount: "", gl_account_id: "" });
                            }}
                          >
                            Cancel
                          </button>
                        </div>
                      </form>
                    )}

                    <div className="table-wrap">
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
                          {ext.line_items.length === 0 && !addingLine && (
                            <tr>
                              <td colSpan={5} className="muted" style={{ padding: "0.85rem 0.6rem" }}>
                                No line items yet. Use <strong>Add item</strong> if this was a receipt the system could not split.
                              </td>
                            </tr>
                          )}
                          {ext.line_items.map((li, i) => {
                            const gl = li.predicted_gl_account_id ? glMap[li.predicted_gl_account_id] : null;
                            return (
                              <tr key={li.id} style={{ animationDelay: `${i * 60 + 150}ms` }}>
                                <td className="lines-desc">{li.description}</td>
                                <td className="num">{li.qty ?? "—"}</td>
                                <td className="num">{money(li.unit_price)}</td>
                                <td className="num">{money(li.amount)}</td>
                                <td className="lines-gl">
                                  <select
                                    value={li.predicted_gl_account_id ?? ""}
                                    disabled={busy === `gl-${li.id}` || busy === "add-line"}
                                    onChange={(e) => {
                                      const v = e.target.value;
                                      if (v) setLineGl(li.id, v);
                                    }}
                                    style={{
                                      width: "100%",
                                      maxWidth: 260,
                                      padding: "0.35rem 0.5rem",
                                      borderRadius: 8,
                                      border: "1px solid var(--border, #e2e8f0)",
                                      fontSize: "0.85rem",
                                    }}
                                    title="Change GL account"
                                  >
                                    <option value="">
                                      {gl ? `${gl.code} — ${gl.name}` : "Needs a GL account"}
                                    </option>
                                    {glOptions.map((g) => (
                                      <option key={g.id} value={g.id}>
                                        {g.code} — {g.name}
                                      </option>
                                    ))}
                                  </select>
                                  {li.gl_reason && (
                                    <p className="muted" style={{ marginTop: "0.25rem", fontSize: "0.75rem" }}>
                                      {li.gl_reason}
                                      {li.gl_confidence != null && (
                                        <> · {Math.round(li.gl_confidence * 100)}% sure</>
                                      )}
                                    </p>
                                  )}
                                  {!li.gl_reason && !gl && (
                                    <span className="gl">
                                      <em className="warn">Needs a GL account</em>
                                    </span>
                                  )}
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  </div>
                </>
              ) : (
                <div className="empty">
                  <h3>Not read yet</h3>
                  <p>This document is waiting. Press "Process {pendingCount} pending" at the top and the system will read it.</p>
                </div>
              )}

              {detail.bill && (
                <div className="decision-bar">
                  <div className="hint">{armed ? "Press the same button again to confirm." : dockText}</div>
                  <div className="btns">
                    <button
                      className={`btn danger ${armed === "reject" ? "is-armed" : ""}`}
                      onClick={() => act("reject")}
                      disabled={busy !== ""}
                    >
                      {armed === "reject" ? "Sure? Press again" : "Reject"} <kbd>R</kbd>
                    </button>
                    <button
                      className={`btn success ${armed === "approve" ? "is-armed" : ""}`}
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
      </main>

      {dragging && (
        <div className="drop">
          <div className="drop-logo">B</div>
          Drop the invoice to upload it
        </div>
      )}

      <div className="toasts">
        {toasts.map((t) => (
          <div key={t.id} className={`toast toast-${t.tone}`}>
            <span className="toast-icon">{t.tone === "error" ? "!" : I.check}</span>
            <span className="toast-text">
              <strong>{t.title}</strong>
              {t.sub && <span>{t.sub}</span>}
            </span>
            <button onClick={() => setToasts((x) => x.filter((y) => y.id !== t.id))}>×</button>
          </div>
        ))}
      </div>
    </div>
  );
}
