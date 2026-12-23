// Where the "Contact me" buttons go. Swap for a mailto: link or a booking page if you prefer.
const CONTACT_HREF = "/contact.html";

document.querySelectorAll("[data-contact]").forEach((a) => {
  a.href = CONTACT_HREF;
});

// ---- tiny DOM helper (builds elements with textContent, never innerHTML) ----
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (v !== false && v != null) el.setAttribute(k, v);
  }
  for (const kid of kids.flat()) el.append(kid instanceof Node ? kid : document.createTextNode(kid ?? ""));
  return el;
}

// Fades new content in. Does nothing for people who ask for less motion.
const stillMotion = matchMedia("(prefers-reduced-motion: reduce)");
function fadeIn(el, { rise = 8, duration = 320, delay = 0 } = {}) {
  if (stillMotion.matches) return;
  el.animate([{ opacity: 0, transform: `translateY(${rise}px)` }, { opacity: 1, transform: "none" }],
    { duration, delay, easing: "cubic-bezier(0.16, 1, 0.3, 1)", fill: "backwards" });
}

const STATUS = {
  balanced: { label: "Balanced", note: "The recomputed total matches the printed total." },
  mismatch: { label: "Needs a look", note: "The recomputed total does not match the printed total." },
  no_total: { label: "No printed total", note: "The document shows no gross total to check against." },
  review: { label: "To confirm", note: "The total matches, but the record is flagged for a person to confirm." },
};

// A record needs a person when its total doesn't match, none is printed, or the pipeline
// flagged it for review (for example a total that only matches after a repair).
const needsPerson = (i) => i.status !== "balanced" || Boolean(i.needs_review);
const viewStatus = (i) => (i.status === "balanced" && i.needs_review ? "review" : i.status);

let invoices = [];
let filter = "all";
let current = null;

const listEl = document.getElementById("list");
const detailEl = document.getElementById("detail");
const chipsEl = document.getElementById("chips");
const statsEl = document.getElementById("stats");

async function api(path) {
  const r = await fetch(path);
  if (!r.ok) throw new Error(path + " " + r.status);
  return r.json();
}

function money(v, cur) {
  return v === "" || v == null ? "—" : `${v}${cur ? " " + cur : ""}`;
}

function renderStats() {
  const flagged = invoices.filter(needsPerson).length;
  statsEl.replaceChildren(
    h("span", { class: "pill" }, h("b", {}, String(invoices.length)), "invoices"),
    h("span", { class: "pill" }, h("b", {}, String(invoices.length - flagged)), "balanced"),
    h("span", { class: "pill" }, h("b", {}, String(flagged)), "flagged for a person")
  );
  const set = (key, v) => document.querySelectorAll(`[data-stat="${key}"]`).forEach((el) => { el.textContent = String(v); });
  set("total", invoices.length);
  set("balanced", invoices.length - flagged);
  set("flagged", flagged);
}

function renderChips() {
  const opts = [["all", "All"], ["balanced", "Balanced"], ["flagged", "Flagged"]];
  chipsEl.replaceChildren(
    ...opts.map(([key, label]) =>
      h("button", { class: "chip", type: "button", "aria-pressed": String(filter === key),
        onclick: () => { filter = key; renderChips(); renderList(); fadeIn(listEl); } }, label)
    )
  );
}

function renderList() {
  const shown = invoices.filter((i) =>
    filter === "all" ? true : filter === "balanced" ? !needsPerson(i) : needsPerson(i));
  if (!shown.length) { listEl.replaceChildren(h("li", { class: "empty" }, "Nothing here.")); return; }
  listEl.replaceChildren(
    ...shown.map((i, n) =>
      h("li", { style: `--i:${Math.min(n, 14)}` },
        h("button", { class: "row", type: "button", "aria-current": String(current === i.id), onclick: () => openInvoice(i.id) },
          h("span", { class: "dot " + viewStatus(i), title: STATUS[viewStatus(i)]?.label }),
          h("span", {},
            h("span", { class: "t" }, i.supplier_name || "Unknown supplier"),
            h("span", { class: "s" }, `${i.file} · ${i.invoice_number || "no number"}`)),
          h("span", { class: "g" }, money(i.gross_total, i.currency)))
      )
    )
  );
}

// A field is flagged when the document gave nothing for it.
function field(label, value, { flagged = false } = {}) {
  // `flagged` means "this field is expected"; it only shows as flagged while empty.
  const startsEmpty = flagged && String(value ?? "").trim() === "";
  const note = h("em", {}, "not found on the page");
  note.hidden = !startsEmpty;
  const input = h("input", { value: value ?? "", "aria-label": label });
  const wrap = h("label", { class: "fld" + (startsEmpty ? " flagged" : "") }, h("span", {}, label, note), input);
  input.addEventListener("input", () => {
    const empty = flagged && input.value.trim() === "";
    wrap.classList.toggle("flagged", empty);
    note.hidden = !empty;
  });
  return wrap;
}

async function openInvoice(id) {
  current = id;
  renderList();
  detailEl.replaceChildren(h("p", { class: "empty" }, "Loading…"));
  let d;
  try { d = await api("/api/invoices/" + encodeURIComponent(id)); }
  catch { detailEl.replaceChildren(h("p", { class: "empty" }, "Could not load this invoice.")); return; }
  if (current !== id) return;
  detailEl.replaceChildren(...renderDetail(d, {
    pdfSrc: `/documents/${encodeURIComponent(d.file)}.pdf`, title: `Invoice ${d.file}`,
    getExport: (erp) => api(`/api/invoices/${encodeURIComponent(id)}/export/${erp}`),
    stillShown: () => current === id, name: id,
  }));
  [...detailEl.children].forEach((el) => fadeIn(el));
}

// Banner + PDF + record/export tabs for one record. Used by the explorer and the demo page.
// opts: pdfSrc, title, getExport(erp) -> Promise<export>, stillShown() -> bool, name (file names)
function renderDetail(d, opts) {
  const p = d.payable;
  const cur = p.currency || "";
  const status = viewStatus(d);
  const st = STATUS[status] || STATUS.mismatch;
  const lines = p.line_items || [];
  const lineTax = lines.some((l) => parseFloat(l.tax_amount) > 0);
  const empty = (v) => v == null || String(v).trim() === "";

  const detail = {
    balanced: `Recomputed total ${d.booked_gross} ${cur} matches the printed ${p.gross_total}.`,
    mismatch: `Recomputed total ${d.booked_gross || "?"} ${cur} vs printed ${p.gross_total || "none"}. A person should check this one.`,
    no_total: `Recomputed total ${d.booked_gross} ${cur}. No printed total to compare.`,
    review: `Recomputed total ${d.booked_gross} ${cur} matches the printed ${p.gross_total}. Flagged for a person to confirm before booking.`,
  }[status] || st.note;

  const banner = h("div", { class: "banner " + status + "-b" }, h("span", { class: "dot " + status }), h("span", {}, h("b", {}, st.label + ". "), detail));

  const pdf = h("div", { class: "pdf" },
    h("iframe", { src: `${opts.pdfSrc}#toolbar=0&navpanes=0`, title: opts.title }));

  const record = h("div", { class: "tab-body" },
    h("h4", {}, "Supplier"),
    field("Name", p.supplier?.name, { flagged: true }),
    h("div", { class: "cols" }, field("VAT ID", p.supplier?.vat_id), field("Supplier ID", p.supplier?.supplier_id, { flagged: true })),
    h("h4", {}, "Invoice"),
    h("div", { class: "cols" }, field("Number", p.invoice_number, { flagged: true }), field("PO number", p.po_number)),
    h("div", { class: "cols" }, field("Invoice date", p.invoice_date, { flagged: true }), field("Due date", p.due_date)),
    h("h4", {}, "Amounts"),
    h("div", { class: "cols" }, field("Currency", p.currency, { flagged: true }), field("Subtotal", p.subtotal, { flagged: true })),
    h("div", { class: "cols" }, field("Total tax", p.total_tax_amount, { flagged: !lineTax && empty(p.total_tax_amount) }), field("Gross total", p.gross_total, { flagged: true })),
    h("h4", {}, `Line items (${lines.length})`),
    lines.length
      ? h("table", { class: "lines" },
          h("thead", {}, h("tr", {}, h("th", {}, "Description"), h("th", {}, "Qty"), h("th", {}, "Price"), h("th", {}, "Total"))),
          h("tbody", {}, ...lines.map((l) => h("tr", {},
            h("td", {}, h("input", { value: l.description ?? "", "aria-label": "Description" })),
            h("td", {}, h("input", { value: l.quantity ?? "", "aria-label": "Quantity" })),
            h("td", {}, h("input", { value: l.unit_price ?? "", "aria-label": "Unit price" })),
            h("td", {}, h("input", { value: l.total ?? "", "aria-label": "Line total" }))))))
      : h("p", { class: "empty", style: "padding:0" }, "No line items were found on the document.")
  );

  const exp = exportPanel(opts);
  exp.hidden = true;
  const tabs = h("div", { class: "chips tabs", role: "group", "aria-label": "View" });
  const showTab = (which) => {
    record.hidden = which !== "record";
    exp.hidden = which !== "export";
    tabs.replaceChildren(
      ...[["record", "Extracted record"], ["export", "Export to ERP"]].map(([k, label]) =>
        h("button", { class: "chip", type: "button", "aria-pressed": String(which === k), onclick: () => { showTab(k); fadeIn(k === "record" ? record : exp); } }, label)));
  };
  showTab(opts.tab === "export" ? "export" : "record");
  const form = h("div", { class: "form" }, tabs, record, exp);

  return [banner, h("div", { class: "split" }, pdf, form)];
}

// ---- ERP export: the same record in each ERP's import format ----
const ERP_FORMATS = [["sap", "SAP S/4HANA"], ["netsuite", "NetSuite"], ["dynamics", "Dynamics 365 Business Central"]];

function download(name, text) {
  const url = URL.createObjectURL(new Blob([text], { type: "application/json" }));
  const a = h("a", { href: url, download: name });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function exportPanel({ getExport, stillShown = () => true, name = "invoice", erp: openErp = null }) {
  let active = null;
  const chips = h("div", { class: "chips export-chips", role: "group", "aria-label": "ERP format" });
  const meta = h("p", { class: "export-meta" });
  const setup = h("p", { class: "export-setup" });
  const actions = h("div", { class: "export-actions" });
  const out = h("pre", { class: "export-json", tabindex: "0", "aria-label": "Export file" });
  out.hidden = true;

  const renderChips = () => chips.replaceChildren(
    ...ERP_FORMATS.map(([k, label]) =>
      h("button", { class: "chip erp-chip", type: "button", "aria-pressed": String(active === k), onclick: () => show(k) },
        h("img", { src: `img/${k}.svg`, alt: "", width: "16", height: "16" }), label)));

  async function show(erp) {
    active = erp; renderChips();
    meta.textContent = "Building…"; setup.textContent = ""; actions.replaceChildren(); out.hidden = true;
    let d;
    try { d = await getExport(erp); }
    catch { meta.textContent = "This export could not be built right now."; return; }
    if (active !== erp || !stillShown()) return;
    const text = JSON.stringify(d.payload, null, 2);
    const label = ERP_FORMATS.find(([k]) => k === erp)[1];
    meta.textContent = `${label}, ${d.record_type}, adds up to ${d.booked_gross}`;
    setup.textContent = d.needs_mapping.length
      ? "Left empty until setup, because only your ERP knows them: " + d.needs_mapping.join(", ") + "."
      : "";
    const copy = h("button", { class: "btn btn-small", type: "button" }, "Copy");
    copy.addEventListener("click", () => navigator.clipboard.writeText(text).then(() => { copy.textContent = "Copied"; }));
    actions.replaceChildren(copy,
      h("button", { class: "btn btn-small", type: "button", onclick: () => download(`${name}-${erp}.json`, text) }, "Download"));
    out.textContent = text;
    out.hidden = false;
    fadeIn(out);
  }

  renderChips();
  if (openErp) show(openErp);
  return h("div", { class: "tab-body" },
    h("h4", {}, "Export to your ERP"),
    h("p", { class: "export-sub" }, "One extracted record, written in the format each ERP imports. It uses the record as extracted; edits in the other tab aren't included yet."),
    chips, meta, setup, actions, out);
}

(async function init() {
  if (!listEl) return;
  try {
    invoices = (await api("/api/invoices")).invoices;
    renderStats(); renderChips(); renderList();
    if (invoices.length) openInvoice((invoices.find((i) => i.status === "mismatch") || invoices[0]).id);
  } catch {
    listEl.replaceChildren(h("li", { class: "empty" }, "The invoices could not be loaded right now."));
  }
})();


// ======================= motion =======================
document.documentElement.classList.replace("no-js", "js");

// Sections below the screen fade in once, the first time they are scrolled to.
(function reveals() {
  if (stillMotion.matches || !document.getElementById("top")) return;
  const targets = document.querySelectorAll(".stat, .problem > *, #how > h2, .rows li, .diagram-head, .diagram-scroll, "
    + ".diagram-notes > *, .try-head > *, .explorer, .control > *, .chat > h2, .chat-cols > *, .faq > *, .about > *, .closer-in > *");
  const seen = new IntersectionObserver((entries) => {
    // Neighbours that arrive together follow each other; anything already scrolled past just shows.
    let n = 0;
    entries.forEach((e) => {
      const passed = e.boundingClientRect.bottom < 0;
      if (!e.isIntersecting && !passed) return;
      seen.unobserve(e.target);
      e.target.classList.remove("reveal");
      if (!passed) fadeIn(e.target, { rise: 16, duration: 560, delay: Math.min(n++, 4) * 80 });
    });
  }, { rootMargin: "0px 0px -10% 0px" });
  targets.forEach((el) => {
    if (el.getBoundingClientRect().top < innerHeight) return;
    el.classList.add("reveal");
    seen.observe(el);
  });

  // On phones the invoice sits below the first screen: its entrance waits until it is seen.
  const trace = document.querySelector(".trace");
  if (trace.getBoundingClientRect().top > innerHeight * 0.75) {
    trace.classList.add("hold");
    new IntersectionObserver(([e], o) => {
      if (e.isIntersecting) { trace.classList.remove("hold"); o.disconnect(); }
    }, { rootMargin: "0px 0px -25% 0px" }).observe(trace);
  }
})();

// ======================= flow diagram =======================
(function diagram() {
  const stage = document.getElementById("stage");
  const scroller = document.getElementById("diagram-scroll");
  if (!stage) return;
  const W = 1200, H = 765;
  const ns = "http://www.w3.org/2000/svg";
  const svg = (tag, attrs = {}, ...kids) => {
    const el = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
    kids.flat().forEach((k) => el.append(k));
    return el;
  };
  const text = (cls, x, y, str, extra = {}) => { const t = svg("text", { class: cls, x, y, ...extra }); t.textContent = str; return t; };

  const lanes = [
    { y: 16, h: 254, t: "Read: every document" },
    { y: 290, h: 250, t: "Check: before anything is trusted" },
    { y: 555, h: 190, t: "Hand over" },
  ];
  // kind: box | pill | diamond. Diamonds are drawn in SVG, labelled in HTML.
  const nodes = [
    { x: 40, y: 55, w: 150, h: 100, kind: "pill", t: "Supplier invoice", p: "Digital or scanned, one or many invoices per file" },
    { x: 230, y: 55, w: 200, h: 100, t: "Read the page", p: "Text from digital PDFs, OCR for scanned pages", chips: ["PyMuPDF", "EasyOCR"] },
    { x: 470, y: 55, w: 190, h: 100, t: "Split the file", p: "Multi-invoice PDFs become separate documents" },
    { cx: 770, cy: 105, hw: 75, hh: 55, kind: "diamond", t: "An invoice?" },
    { x: 690, y: 188, w: 160, h: 74, tone: "bad", t: "Set aside", p: "Quotes, delivery notes, reminders" },
    { x: 910, y: 55, w: 250, h: 100, t: "Extract the fields", p: "A language model reads the text. If one provider is down, the next takes over.", chips: ["4 providers", "fallback"] },
    { cx: 1035, cy: 405, hw: 80, hh: 58, kind: "diamond", t: "On the page?", p: "every value" },
    { x: 965, y: 495, w: 140, h: 42, tone: "warn", t: "Left blank", compact: true },
    { x: 720, y: 355, w: 210, h: 100, t: "Reconcile lines", p: "Fixes rounded prices from printed totals. A line filled in from the page is flagged." },
    { x: 460, y: 355, w: 210, h: 100, t: "Match your records", p: "Suppliers and tax codes at 85%+ similarity, otherwise left unresolved" },
    { cx: 320, cy: 405, hw: 90, hh: 62, kind: "diamond", t: "Balances?", p: "total recomputed like an ERP" },
    { x: 40, y: 370, w: 150, h: 70, tone: "ok", t: "Balanced", compact: true },
    { x: 210, y: 618, w: 220, h: 100, tone: "warn", t: "A person confirms", p: "Flagged fields sit next to the page. Approve or correct." },
    { x: 500, y: 618, w: 230, h: 100, t: "Map to your ERP", p: "The same record, shaped for the system that imports it", chips: ["SAP", "NetSuite", "Dynamics 365"] },
    { x: 790, y: 618, w: 170, h: 100, kind: "pill", tone: "ok", t: "Your ERP", p: "Ready to book" },
  ];
  const edges = [
    ["M190 105 H230"], ["M430 105 H470"], ["M660 105 H695"],
    ["M845 105 H910", "yes", 877, 93],
    ["M770 160 V190", "no", 786, 180, "bad"],
    ["M1035 155 V347", "extracted values", 1047, 262],
    ["M955 405 H930", "yes", 942, 392],
    ["M1035 463 V495", "no", 1049, 483, "warn"],
    ["M720 405 H670"], ["M460 405 H410"],
    ["M230 405 H190", "yes", 210, 392, "ok"],
    ["M320 467 V618", "no, no total, or filled in", 332, 545, "warn"],
    ["M115 440 V572 H615 V618", "", 0, 0, "ok"],
    ["M430 668 H500", "confirmed", 465, 655],
    ["M730 668 H790"],
  ];

  const under = svg("svg", { viewBox: `0 0 ${W} ${H}` });
  under.append(svg("defs", {}, svg("marker", { id: "ah", markerWidth: 9, markerHeight: 9, refX: 7.5, refY: 4.5, orient: "auto" }, svg("path", { d: "M0 0 L9 4.5 L0 9 z", class: "arrowhead" }))));
  lanes.forEach((l) => {
    under.append(svg("rect", { class: "lane", x: 16, y: l.y, width: W - 32, height: l.h, rx: 18 }));
    under.append(text("lane-t", 40, l.y + 28 + (l.t === "Hand over" ? 8 : 0), l.t));
  });
  nodes.filter((n) => n.kind === "diamond").forEach((n) =>
    under.append(svg("polygon", { class: "dia", points: `${n.cx - n.hw},${n.cy} ${n.cx},${n.cy - n.hh} ${n.cx + n.hw},${n.cy} ${n.cx},${n.cy + n.hh}` })));
  edges.forEach(([d, label, lx, ly, tone]) => {
    under.append(svg("path", { class: "edge" + (tone ? " " + tone : ""), d, "marker-end": "url(#ah)" }));
    if (label) under.append(text("elabel", lx, ly, label, label === "confirmed" ? { "text-anchor": "middle" } : {}));
  });
  stage.append(under);

  nodes.forEach((n, i) => {
    const d = n.kind === "diamond"
      ? { l: n.cx - n.hw * 0.62, t: n.cy - n.hh * 0.62, w: n.hw * 1.24, h: n.hh * 1.24 }
      : { l: n.x, t: n.y, w: n.w, h: n.h };
    const el = document.createElement("div");
    el.className = "dnode" + (n.kind ? " " + n.kind : "") + (n.tone ? " " + n.tone : "");
    el.style.cssText = `left:${d.l}px;top:${d.t}px;width:${d.w}px;height:${d.h}px;--d:${i * 70}ms`;
    el.append(h("h4", {}, n.t));
    if (n.p) el.append(h("p", {}, n.p));
    if (n.chips) el.append(h("div", { class: "chips" }, n.chips.map((c) => h("span", {}, c))));
    stage.append(el);
  });

  // Reveal when scrolled into view, and scale the stage to the container.
  new IntersectionObserver((es, o) => { if (es[0].isIntersecting) { stage.classList.add("in"); o.disconnect(); } }, { threshold: 0.12 }).observe(scroller);
  function fit() {
    const s = Math.min(1.15, Math.max(0.8, scroller.clientWidth / W));
    stage.style.transform = `scale(${s})`;
    stage.style.marginBottom = `${-(H * (1 - s))}px`;
    stage.style.width = W + "px";
    scroller.style.overflowX = W * s <= scroller.clientWidth + 2 ? "hidden" : "auto";
  }
  fit(); addEventListener("resize", fit);

  // The arrows only move while the diagram is on screen.
  new IntersectionObserver(([e]) => stage.classList.toggle("offscreen", !e.isIntersecting)).observe(scroller);

  // Lets people stop the moving arrows.
  const pause = document.getElementById("pause-motion");
  if (pause) pause.addEventListener("click", () => {
    const paused = stage.classList.toggle("paused");
    pause.setAttribute("aria-pressed", String(paused));
    pause.textContent = paused ? "Play animation" : "Pause animation";
  });
})();

// ---- FAQ: animate open and close ----
document.querySelectorAll("details").forEach((d) => {
  const summary = d.querySelector("summary");
  let anim = null;
  d.classList.toggle("is-open", d.open);
  summary.addEventListener("click", (e) => {
    e.preventDefault();
    if (stillMotion.matches) { d.open = !d.open; d.classList.toggle("is-open", d.open); return; }
    const start = d.offsetHeight;
    const opening = !d.classList.contains("is-open");
    if (anim) anim.cancel();
    d.classList.toggle("is-open", opening);
    d.open = false; const closedH = d.offsetHeight;
    d.open = true; const openH = d.offsetHeight;
    d.style.overflow = "hidden";
    if (opening) fadeIn(d.querySelector("p"));
    anim = d.animate({ height: [`${start}px`, `${opening ? openH : closedH}px`] },
      { duration: 380, easing: "cubic-bezier(.2,.7,.2,1)" });
    anim.onfinish = () => { d.open = opening; d.style.overflow = ""; anim = null; };
  });
});
