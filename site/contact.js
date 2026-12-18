// Paste your Formspree endpoint here, e.g. "https://formspree.io/f/abcdwxyz".
// If this is ever emptied, the form shows a notice instead of sending.
const FORM_ENDPOINT = "https://formspree.io/f/mnpvbvpw";

document.documentElement.classList.replace("no-js", "js");

const form = document.getElementById("contact-form");
const statusEl = document.getElementById("status");
const send = document.getElementById("send");

function setStatus(msg, kind) {
  statusEl.textContent = msg;
  statusEl.dataset.kind = kind || "";
}

if (!FORM_ENDPOINT) {
  send.disabled = true;
  setStatus("The form is being connected. For now, message me on LinkedIn: linkedin.com/in/chitranshatlkdin", "warn");
}

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!FORM_ENDPOINT) return;
  const data = new FormData(form);
  if (data.get("_gotcha")) return; // honeypot: bots fill this in
  const name = String(data.get("name") || "").trim();
  const email = String(data.get("email") || "").trim();
  const message = String(data.get("message") || "").trim();
  if (!name || !/^\S+@\S+\.\S+$/.test(email) || !message) {
    setStatus("Please add your name, a valid email and a short message.", "error");
    return;
  }
  send.disabled = true;
  setStatus("Sending…", "");
  try {
    const r = await fetch(FORM_ENDPOINT, { method: "POST", body: data, headers: { Accept: "application/json" } });
    if (!r.ok) throw new Error(String(r.status));
    form.reset();
    setStatus("Thanks, your message has been sent.", "ok");
  } catch {
    setStatus("That didn't send. Please try again, or message me on LinkedIn.", "error");
  } finally {
    send.disabled = false;
  }
});
