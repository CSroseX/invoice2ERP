// Demo page: choose -> check -> read (live timeline) -> result.
// Needs app.js (h, renderDetail) and config.js (window.INVOICE2ERP = { demoApi, turnstileSiteKey }).
const DEMO = window.INVOICE2ERP || {};
const DEMO_MAX_BYTES = 4 * 1024 * 1024;
const DEMO_MAX_PAGES = 5;
const PDFJS = "https://cdn.jsdelivr.net/npm/pdfjs-dist@6.5.438/build/";
const $ = (id) => document.getElementById(id);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const demo = { file: null, sample: null, replay: null, info: null, token: "", widget: null, stage: "choose", pdfUrl: null, running: false };

// ---------- screens ----------
const STAGES = ["choose", "confirm", "run", "result"];

async function go(next) {
  if (next === demo.stage) return;
  const from = $("stage-" + demo.stage), to = $("stage-" + next);
  from.classList.add("leaving");
  await sleep(260);
  from.hidden = true;
  from.classList.remove("leaving");
  to.classList.add("entering");
  to.hidden = false;
  demo.stage = next;
  renderStepper();
  const top = $("flow").getBoundingClientRect().top + scrollY - 80;
  if (scrollY > top) scrollTo({ top, behavior: "smooth" });
  requestAnimationFrame(() => requestAnimationFrame(() => to.classList.remove("entering")));
  if (next === "confirm") renderTurnstile();
}

function renderStepper() {
  const at = STAGES.indexOf(demo.stage);
  document.querySelectorAll("#stepper li").forEach((li) => {
    const i = STAGES.indexOf(li.dataset.s);
    li.classList.toggle("done", i < at);
    li.classList.toggle("now", i === at);
    li.toggleAttribute("aria-current", i === at);
  });
}

// ---------- 1. choose ----------
function chooseError(msg) {
  $("choose-err").textContent = msg;
}

async function pickFile(file, sample = null) {
  chooseError("");
  if (!file) return;
  if (!/\.pdf$/i.test(file.name) && file.type !== "application/pdf") return chooseError("Only PDF files can be read. Please choose a PDF.");
  if (file.size > DEMO_MAX_BYTES) return chooseError(`This file is ${(file.size / 1048576).toFixed(1)} MB. The demo takes files up to 4 MB.`);
  $("drop").classList.add("busy");
  let info;
  try {
    info = await inspectPdf(file);
  } catch (e) {
    return chooseError(e instanceof UserError ? e.message : "This PDF could not be read for a preview. Please try another file.");
  } finally {
    $("drop").classList.remove("busy");
  }
  if (info.pages > DEMO_MAX_PAGES) return chooseError(`This PDF has ${info.pages} pages. The demo takes up to ${DEMO_MAX_PAGES}.`);
  demo.file = file; demo.sample = sample; demo.info = info;
  demo.replay = await savedRunFor(file);
  renderConfirm();
  go("confirm");
}

async function pickSample(stem) {
  chooseError("");
  const card = document.querySelector(`[data-sample="${stem}"]`);
  card.classList.add("busy");
  try {
    const r = await fetch(`/documents/${stem}.pdf`);
    if (!r.ok) throw new Error();
    await pickFile(new File([await r.blob()], `${stem}.pdf`, { type: "application/pdf" }), stem);
  } catch {
    chooseError("The sample could not be loaded. Please try again.");
  } finally {
    card.classList.remove("busy");
  }
}

// Our sample invoices were read ahead of time. A file that is byte-identical to one of them
// replays that saved run instead of being sent. Any other file goes to the server.
let replayIndex = null;
async function savedRunFor(file) {
  try {
    if (!replayIndex) {
      const r = await fetch("/replays/index.json");
      replayIndex = r.ok ? await r.json() : {};
    }
    const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", await file.arrayBuffer()));
    return replayIndex[[...digest].map((b) => b.toString(16).padStart(2, "0")).join("")] || null;
  } catch {
    return null;  // no index or no crypto.subtle: just send the file
  }
}

// A message that is safe to show the visitor as is.
class UserError extends Error {}

// Page count, scanned or digital, and a picture of page 1, all in the browser (nothing is sent).
let pdfjsLib = null;
async function inspectPdf(file) {
  if (!pdfjsLib) {
    pdfjsLib = await import(PDFJS + "pdf.min.mjs");
    pdfjsLib.GlobalWorkerOptions.workerSrc = PDFJS + "pdf.worker.min.mjs";
  }
  const task = pdfjsLib.getDocument({ data: new Uint8Array(await file.arrayBuffer()) });
  let doc;
  try {
    doc = await task.promise;
  } catch (e) {
    throw new UserError(e && e.name === "PasswordException"
      ? "This PDF is password protected. Please choose one without a password."
      : "This PDF could not be opened. It may be damaged.");
  }
  try {
    const page = await doc.getPage(1);
    const words = (await page.getTextContent()).items.map((i) => i.str).join(" ").split(/\s+/).filter(Boolean).length;
    const base = page.getViewport({ scale: 1 });
    const canvas = $("preview-canvas");
    const scale = (440 / base.width) * Math.min(devicePixelRatio || 1, 2);
    const vp = page.getViewport({ scale });
    canvas.width = vp.width; canvas.height = vp.height;
    await page.render({ canvas, canvasContext: canvas.getContext("2d"), viewport: vp }).promise;
    return { pages: doc.numPages, digital: words >= 10 };
  } finally {
    task.destroy();
  }
}

// ---------- 2. check ----------
function fact(kind, label, value) {
  return h("li", {}, h("span", { class: "fact-ico " + kind, "aria-hidden": "true" }),
    h("span", { class: "fact-l" }, label), h("span", { class: "fact-v" }, value));
}

function renderConfirm() {
  const { file, info } = demo;
  $("file-name").textContent = demo.sample ? `Sample invoice ${demo.sample}` : file.name;
  $("preview-cap").textContent = info.pages > 1 ? `Page 1 of ${info.pages}` : "Page 1";
  const kb = file.size < 1048576 ? `${Math.max(1, Math.round(file.size / 1024))} KB` : `${(file.size / 1048576).toFixed(1)} MB`;
  const wait = demo.replay
    ? "A few seconds (a saved run of this sample)."
    : info.digital
    ? "A few seconds. Up to 30 s if the server is waking up."
    : `About ${info.pages === 1 ? "a minute" : info.pages + " minutes"}, because scanned pages are read with OCR.`;
  $("facts").replaceChildren(
    fact("ok", "File", `PDF, ${kb} (limit 4 MB)`),
    fact("ok", "Pages", `${info.pages} (limit ${DEMO_MAX_PAGES})`),
    fact("info", "Type", info.digital ? "Digital PDF: the text layer is read directly" : "Scanned: no text layer, so it is read with OCR"),
    fact("info", "Expected wait", wait),
  );
  $("expect").replaceChildren(...(demo.replay
    ? ["Nothing is sent: this sample was read ahead of time, and the steps replay that saved run, in order.",
       "To see a live run, upload your own invoice."]
    : ["Read in memory and dropped as soon as your result is sent back.",
       "The text goes to an AI model through OpenRouter, routed only to model hosts that don't keep or train on it.",
       "One log line keeps the file size, page count, outcome and timing, nothing from the document, and is deleted after a day."]
  ).map((t) => h("li", {}, t)));
  $("turnstile").hidden = !!demo.replay;
  setConfirmStatus(demo.token || demo.replay ? "" : "Waiting for the bot check…");
  updateRun();
}

function setConfirmStatus(text, kind = "") {
  const el = $("confirm-status");
  el.textContent = text;
  el.dataset.kind = kind;
}

function updateRun() {
  $("run").disabled = demo.running || !demo.file || (!demo.token && !demo.replay);
}

// The Turnstile script calls this once loaded (render=explicit&onload=onTurnstileLoad). The widget
// is created when the check screen is first shown, because it may not run inside a hidden element.
let turnstileLoaded = false;
function onTurnstileLoad() {
  turnstileLoaded = true;
  if (demo.stage === "confirm") renderTurnstile();
}
window.onTurnstileLoad = onTurnstileLoad;

function renderTurnstile() {
  if (!turnstileLoaded || demo.widget != null || !DEMO.turnstileSiteKey) return;
  demo.widget = turnstile.render("#turnstile", {
    sitekey: DEMO.turnstileSiteKey,
    theme: "light",
    callback: (t) => { demo.token = t; setConfirmStatus(""); updateRun(); },
    "expired-callback": () => { demo.token = ""; updateRun(); },
    "error-callback": () => { demo.token = ""; setConfirmStatus("The bot check could not load. Reload the page to try again.", "error"); updateRun(); },
  });
}

function resetBotCheck() {
  demo.token = "";
  if (window.turnstile && demo.widget != null) turnstile.reset(demo.widget);
  updateRun();
}

// ---------- 3. read: the steps as blocks ----------
const STEPS = [
  ["file", "Upload the file"],
  ["pages", "Read the pages"],
  ["gate", "Is it an invoice?"],
  ["split", "Find the invoices"],
  ["extract", "Extract the fields"],
  ["verify", "Check each value"],
  ["total", "Recompute the total"],
  ["export", "Write the ERP files"],
];
const SIGN_SHORT = {
  "Invoice or credit note title": "Invoice title", "Due date or payment terms": "Due date",
  "Billed party": "Billed to", "Quantity and price columns": "Qty & price", "Tax": "Tax", "Bank details": "Bank details",
};
const ERP_NAMES = { sap: "SAP S/4HANA", netsuite: "NetSuite", dynamics: "Business Central" };
const MIN_ACTIVE = 900;  // ms each block stays active, so the run reads step by step
const blk = {};  // step id -> { li, detail, subs, chips, since }

// Blocks snake through the grid like the pitch diagram: left to right, down, right to left.
function layoutBlocks() {
  const cols = innerWidth >= 1020 ? 4 : innerWidth >= 700 ? 2 : 1;
  $("flowmap").style.setProperty("--cols", cols);
  STEPS.forEach(([id], i) => {
    const s = blk[id];
    if (!s) return;
    const r = Math.floor(i / cols), k = i % cols, rtl = r % 2 === 1;
    s.li.style.setProperty("--r", r + 1);
    s.li.style.setProperty("--c", rtl ? cols - k : k + 1);
    const last = i === STEPS.length - 1, endOfRow = k === cols - 1;
    s.li.classList.remove("out-right", "out-left", "out-down", "out-none");
    s.li.classList.add(last ? "out-none" : endOfRow || cols === 1 ? "out-down" : rtl ? "out-left" : "out-right");
  });
}

function buildBlocks() {
  $("flowmap").replaceChildren(...STEPS.map(([id, title], i) => {
    const detail = h("p", { class: "blk-d" });
    const subs = h("ul", { class: "blk-subs" });
    const chips = h("div", { class: "blk-chips" });
    const li = h("li", { class: "blk pending", "data-step": id },
      h("div", { class: "blk-top" }, h("span", { class: "blk-ico", "aria-hidden": "true" }, String(i + 1)), h("p", { class: "blk-t" }, title)),
      detail, chips, subs);
    blk[id] = { li, detail, subs, chips, since: 0 };
    return li;
  }));
  layoutBlocks();
  $("found").replaceChildren();
  $("found-empty").textContent = "Fields appear here as they are read from the page.";
  $("found-empty").hidden = false;
  $("run-end").hidden = true;
  $("run-end-actions").replaceChildren();
  $("run-end-erp").hidden = true;
  $("run-timer").textContent = demo.replay ? "Saved run" : "0s";
}

const stateOf = (id) => ["pending", "active", "done", "flag", "stopped", "skipped"].find((c) => blk[id].li.classList.contains(c));

function setBlock(id, state, detail) {
  const s = blk[id];
  const lit = state === "done" || state === "flag";
  s.li.className = `blk ${state} ${[...s.li.classList].find((c) => c.startsWith("out-")) || ""}${lit ? " lit" : ""}`;
  if (state === "active" && !s.since) s.since = Date.now();
  if (detail !== undefined) s.detail.textContent = detail;
}

// Make a block active, finishing any earlier block still open, so blocks always run in order.
async function enter(id) {
  const at = STEPS.findIndex(([k]) => k === id);
  for (const [k] of STEPS.slice(0, at)) {
    const st = stateOf(k);
    if (st === "active") await complete(k);
    else if (st === "pending") { setBlock(k, "active"); await complete(k); }
  }
  if (stateOf(id) === "pending") {
    setBlock(id, "active");
    blk[id].li.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }
}

// Mark a block done (or flagged), after it has been active for at least MIN_ACTIVE.
async function complete(id, state = "done", detail) {
  const s = blk[id];
  if (!s.since) setBlock(id, "active");
  const wait = MIN_ACTIVE - (Date.now() - s.since);
  if (wait > 0) await sleep(wait);
  setBlock(id, state, detail);
  await sleep(260);  // let the connector light before the next block starts
}

const addSub = (id, text, kind = "") => blk[id].subs.append(h("li", { class: "blk-sub " + kind }, text));
const addChip = (id, ...content) => blk[id].chips.append(h("span", {}, ...content));

function foundGroup(title) {
  $("found-empty").hidden = true;
  const list = h("dl", { class: "found-list" });
  $("found").append(h("div", { class: "found-group" }, title ? h("p", { class: "found-sub" }, title) : "", list));
  return list;
}

// Events arrive in bursts (the AI answers all fields at once; a saved run arrives all at once).
// They are played in order with a minimum time per block. Values are real; only the pacing of
// their reveal is chosen here.
let queue = [], playing = false, invoicesInFile = 1, timerId = null, runStarted = 0;
function enqueue(ev) { queue.push(ev); if (!playing) play(); }

async function play() {
  playing = true;
  while (queue.length) await show(queue.shift());
  playing = false;
}

async function show(ev) {
  if (ev.type === "result") return finish(ev);
  // "Invoice 2 of 3: text" when the file holds several invoices, else the text as a sentence.
  const of = (i, text = "") => (invoicesInFile > 1 ? `Invoice ${i} of ${invoicesInFile}: ${text}` : text.charAt(0).toUpperCase() + text.slice(1));
  const lastOne = ev.index === undefined || ev.index === invoicesInFile;
  switch (ev.step) {
    case "file":
      await enter("file");
      await complete("file", "done", `${ev.pages} page${ev.pages > 1 ? "s" : ""} received.`);
      break;
    case "page":
      await enter("pages");
      if (ev.status === "active") {
        setBlock("pages", "active", `Page ${ev.page} of ${ev.of}: ${ev.method === "ocr" ? "scanned, reading it with OCR…" : "reading the text layer…"}`);
      } else {
        addSub("pages", `Page ${ev.page}: ${ev.words} words, ${ev.method === "ocr" ? "read with OCR" : "from the text layer"}.`);
        if (ev.page === ev.of) await complete("pages", "done", "");
        else await sleep(300);
      }
      break;
    case "gate":
      await enter("gate");
      for (const sign of ev.signs) { addChip("gate", SIGN_SHORT[sign] || sign); await sleep(140); }
      if (ev.status === "done") {
        await complete("gate", "done", ev.signs.length ? "Yes. It has the usual parts of an invoice:" : "Yes.");
      } else {
        await complete("gate", "stopped", ev.signs.length
          ? "No. These parts alone aren't enough for an invoice:"
          : "No. None of the usual parts of an invoice were found.");
      }
      break;
    case "split":
      invoicesInFile = ev.count;
      await enter("split");
      await complete("split", "done", ev.count === 1 ? "One invoice in this file." : `${ev.count} documents in this file.`);
      break;
    case "extract":
      await enter("extract");
      if (ev.status === "active") {
        setBlock("extract", "active", of(ev.index, "the AI model is reading the text…"));
      } else if (ev.status === "skipped") {
        addSub("extract", `Part ${ev.index} isn't an invoice, so it was skipped.`, "warn");
        if (lastOne) await complete("extract");
      } else if (ev.status === "failed") {
        addSub("extract", of(ev.index, "the AI service didn't answer properly."), "bad");
        if (lastOne) await complete("extract");
      } else {
        setBlock("extract", "active", of(ev.index, "reading the values…"));
        const list = foundGroup(invoicesInFile > 1 ? `Invoice ${ev.index}` : "");
        let n = 0;
        for (const [label, value] of ev.fields) {
          const empty = !value;
          list.append(h("div", { class: "found-row" + (empty ? " empty" : "") },
            h("dt", {}, label), h("dd", {}, empty ? "not on the page" : value)));
          if (!empty) n++;
          await sleep(150);
        }
        addSub("extract", of(ev.index, `${n} values found.`));
        if (lastOne) await complete("extract", "done", "");
      }
      break;
    case "verify":
      await enter("verify");
      await sleep(300);
      addSub("verify", of(ev.index, ev.removed
        ? `${ev.removed} value${ev.removed > 1 ? "s" : ""} not on the page ${ev.removed > 1 ? "were" : "was"} removed, not guessed.`
        : "every value was found on the page."), ev.removed ? "warn" : "");
      if (ev.derived) addSub("verify", `${ev.derived} amount${ev.derived > 1 ? "s were" : " was"} worked out from the page's own totals.`);
      for (const r of document.querySelectorAll(".found-group:last-child .found-row:not(.empty)")) { r.classList.add("checked"); await sleep(60); }
      if (lastOne) await complete("verify", "done", "");
      break;
    case "total": {
      await enter("total");
      await sleep(300);
      const cur = ev.currency ? " " + ev.currency : "";
      const [text, kind] = {
        balanced: [`Balanced: ${ev.booked}${cur} matches the printed ${ev.printed}.`, ""],
        mismatch: [`Recomputed ${ev.booked || "?"}${cur}, printed ${ev.printed || "none"}. Flagged for a person.`, "bad"],
        no_total: [`No printed total to compare. Recomputed ${ev.booked}${cur}.`, "warn"],
      }[ev.status] || ["Checked.", ""];
      addSub("total", of(ev.index, text), kind);
      if (ev.status === "balanced" && ev.review) addSub("total", of(ev.index, "Flagged for a person to confirm before booking."), "warn");
      blk.total.flagged = blk.total.flagged || ev.status !== "balanced" || Boolean(ev.review);
      if (lastOne) await complete("total", blk.total.flagged ? "flag" : "done", "");
      break;
    }
    case "export":
      await enter("export");
      if (!blk.export.chips.children.length) {
        for (const [erp] of ev.erps) {
          await sleep(260);
          addChip("export", h("img", { src: `/img/${erp}.svg`, alt: "" }), ERP_NAMES[erp] || erp);
        }
      }
      addSub("export", of(ev.index, "ready to import. The full mapping is on the result page."));
      if (lastOne) await complete("export", "done", "");
      break;
  }
}

function endPanel(message, actions, kind, erpRow = null) {
  $("run-end").dataset.kind = kind;
  $("run-end-msg").textContent = message;
  $("run-end-actions").replaceChildren(...actions);
  $("run-end-erp").replaceChildren(...(erpRow || []));
  $("run-end-erp").hidden = !erpRow;
  $("run-end").hidden = false;
  $("run-end").scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function stopOpenSteps(failedId) {
  STEPS.forEach(([id]) => {
    if (stateOf(id) === "active") setBlock(id, id === failedId ? "stopped" : "pending");
    if (stateOf(id) === "pending") blk[id].li.classList.replace("pending", "skipped");
  });
}

async function finish(ev) {
  stopRunTimer();
  demo.running = false;
  updateRun();
  const btn = (label, cls, onclick) => h("button", { class: "btn " + cls, type: "button", onclick }, label);
  if (ev.ok) {
    if (!demo.replay) $("run-timer").textContent = `Done in ${Math.round((Date.now() - runStarted) / 1000)}s`;
    await sleep(400);
    const n = ev.records.length, flagged = ev.records.filter((r) => r.status !== "balanced" || r.needs_review).length;
    const msg = !flagged ? (n === 1 ? "Your invoice is ready. The total balances." : `${n} invoices are ready. Every total balances.`)
      : n === 1 ? "Read, and flagged for a person to check before booking."
      : `${n} invoices read. ${flagged} flagged for a person before booking.`;
    const erpRow = [h("span", {}, "Open the ERP file:"),
      ...Object.entries(ERP_NAMES).map(([erp, label]) => h("button", { class: "btn btn-small", type: "button",
        onclick: () => showResult(ev.records, { tab: "export", erp }) }, h("img", { src: `/img/${erp}.svg`, alt: "" }), label))];
    endPanel(msg, [btn("See the result", "btn-primary", () => showResult(ev.records))], flagged ? "flag" : "ok", erpRow);
    return;
  }
  if (!$("found").children.length) $("found-empty").textContent = "Nothing was extracted from this file.";
  stopOpenSteps({ file: "file", gate: "gate", extract: "extract", bot: "file", busy: "file" }[ev.stage]);
  const retry = ["bot", "busy", "extract", "network", "error"].includes(ev.stage);
  endPanel(ev.reason, retry
    ? [btn("Try again", "btn-primary", () => go("confirm")), btn("Choose another file", "btn-ghost", restart)]
    : [btn("Try another file", "btn-primary", restart)], ev.stage === "gate" ? "stop" : "bad");
}

function startRunTimer() {
  runStarted = Date.now();
  if (demo.replay) return;
  const tick = () => { $("run-timer").textContent = `${Math.floor((Date.now() - runStarted) / 1000)}s`; };
  tick();
  timerId = setInterval(tick, 1000);
}
function stopRunTimer() { clearInterval(timerId); }

async function runDemo() {
  if ($("run").disabled) return;
  demo.running = true; updateRun();
  queue = []; invoicesInFile = 1;
  buildBlocks();
  await go("run");
  const top = $("stage-run").getBoundingClientRect().top + scrollY - 78;
  scrollTo({ top, behavior: "smooth" });
  startRunTimer();
  if (demo.replay) return replay(demo.replay);
  const token = demo.token;
  resetBotCheck();  // tokens are single-use
  setBlock("file", "active", "Sending the PDF…");

  let gotResult = false;
  const deliver = (ev) => { if (ev.type === "result") gotResult = true; enqueue(ev); };
  try {
    const r = await fetch(DEMO.demoApi, {
      method: "POST",
      headers: { "content-type": "application/pdf", "x-turnstile-token": token },
      body: demo.file,
    });
    const type = r.headers.get("content-type") || "";
    if (!r.ok || !type.includes("ndjson")) {
      const body = await r.json().catch(() => null);
      deliver(body && body.type === "result" ? body : { type: "result", ok: false, stage: "error",
        reason: r.status === 502 || r.status === 504
          ? "The server ran out of time or memory on this file. Please try a smaller or clearer PDF."
          : "Something went wrong on the server. Please try again." });
      return;
    }
    const reader = r.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      let nl;
      while ((nl = buf.indexOf("\n")) >= 0) {
        const line = buf.slice(0, nl).trim();
        buf = buf.slice(nl + 1);
        if (line) { try { deliver(JSON.parse(line)); } catch { /* skip a broken line */ } }
      }
    }
    if (!gotResult) {
      deliver({ type: "result", ok: false, stage: "error",
        reason: "The connection ended before the result came back. The server may have run out of time or memory on this file. Please try a smaller or clearer PDF." });
    }
  } catch {
    if (!gotResult) deliver({ type: "result", ok: false, stage: "network", reason: "The demo could not be reached. Check your connection and try again." });
  }
}

// A sample invoice: play the run saved for it (tools/build_demo_replays.py). Nothing is sent.
async function replay(stem) {
  setBlock("file", "active", "Opening the saved run…");
  try {
    const r = await fetch(`/replays/${stem}.json`);
    if (!r.ok) throw new Error();
    (await r.json()).events.forEach(enqueue);
  } catch {
    enqueue({ type: "result", ok: false, stage: "network", reason: "The saved run could not be loaded. Please try again." });
  }
}

// ---------- 4. result ----------
function showResult(records, open = {}) {
  if (demo.pdfUrl) URL.revokeObjectURL(demo.pdfUrl);
  demo.pdfUrl = URL.createObjectURL(demo.file);  // the visitor's own copy, never sent back by the server
  let shown = 0;
  const render = () => {
    const d = records[shown];
    $("picks").replaceChildren(...(records.length > 1 ? records.map((r, i) =>
      h("button", { class: "chip", type: "button", "aria-pressed": String(i === shown),
        onclick: () => { shown = i; render(); } }, r.invoice_number || `Invoice ${i + 1}`)) : []));
    $("demo-detail").replaceChildren(...renderDetail(d, {
      pdfSrc: demo.pdfUrl, title: "Your invoice",
      getExport: async (erp) => d.exports[erp],
      stillShown: () => records[shown] === d,
      name: (d.invoice_number || "invoice").replace(/[^\w.-]+/g, "_"),
      tab: open.tab, erp: open.erp,
    }));
  };
  render();
  go("result");
}

function restart() {
  demo.file = null; demo.sample = null; demo.info = null; demo.replay = null;
  $("file").value = "";
  chooseError("");
  go("choose");
}

// ---------- wiring ----------
(function initDemo() {
  if (!$("stage-choose")) return;
  renderStepper();
  $("file").addEventListener("change", (e) => pickFile(e.target.files[0]));
  const drop = $("drop");
  ["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("drag"); }));
  ["dragleave", "drop"].forEach((t) => drop.addEventListener(t, () => drop.classList.remove("drag")));
  drop.addEventListener("drop", (e) => { e.preventDefault(); pickFile(e.dataTransfer.files[0]); });
  document.querySelectorAll(".sample-card").forEach((c) => c.addEventListener("click", () => pickSample(c.dataset.sample)));
  $("run").addEventListener("click", runDemo);
  $("change").addEventListener("click", restart);
  $("again").addEventListener("click", restart);
  addEventListener("resize", layoutBlocks);
  if (!DEMO.demoApi) chooseError("The demo is not configured yet.");
})();
