// Gemeinsame Hilfen
async function api(pfad, opt = {}) {
  const o = { headers: { "Content-Type": "application/json", ...(opt.headers || {}) }, credentials: "same-origin" };
  if (opt.body !== undefined) { o.method = "POST"; o.body = JSON.stringify(opt.body); }
  if (opt.method) o.method = opt.method;
  // Zeitlimit: hängt der Server oder fehlt das Netz, darf kein Knopf ewig gesperrt bleiben.
  const ab = new AbortController(), uhr = setTimeout(() => ab.abort(), opt.zeitlimit || 25000);
  o.signal = ab.signal;
  let r;
  try { r = await fetch(pfad, o); }
  catch (e) {
    throw new Error(e.name === "AbortError"
      ? "Keine Antwort vom Portal (Zeitüberschreitung). Bitte Verbindung prüfen und gleich noch einmal versuchen – ob die Buchung angekommen ist, siehst du unter „Mein Monat“."
      : "Keine Verbindung zum Portal. Bitte Netz prüfen und erneut versuchen.");
  } finally { clearTimeout(uhr); }
  let d = null;
  try { d = await r.json(); } catch (e) { /* keine JSON-Antwort */ }
  if (r.status === 401) { location.href = "/auth/login?ziel=" + encodeURIComponent(location.pathname + location.search); throw new Error("Bitte anmelden"); }
  if (!r.ok) throw new Error((d && d.fehler) || ("Fehler " + r.status));
  return d;
}
function meldung(text, fehler = false, ms = 3500) {
  document.querySelectorAll(".meldung").forEach(e => e.remove());
  const e = document.createElement("div");
  e.className = "meldung" + (fehler ? " fehler" : "");
  e.textContent = text;
  document.body.appendChild(e);
  setTimeout(() => e.remove(), ms);
}
function hm(min, vz = false) {
  if (min === null || min === undefined) return "–";
  const s = min < 0 ? "−" : (vz ? "+" : ""); min = Math.abs(Math.round(min));
  return s + Math.floor(min / 60) + ":" + String(min % 60).padStart(2, "0");
}
function esc(t) { return String(t ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
const WT = ["So", "Mo", "Di", "Mi", "Do", "Fr", "Sa"];
function datumKurz(iso) { const d = new Date(iso); return WT[d.getDay()] + " " + d.toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit" }).replace(/\.?$/, "."); }
function uhr(iso) { return iso ? new Date(iso).toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" }) : ""; }
const ART_TEXT = { kommen: "Kommen", gehen: "Gehen", pause_start: "Pause", pause_ende: "Pausenende",
  bereit_start: "Bereitschaft", bereit_ende: "Bereitschaft Ende" };
const QUELLE_TEXT = { web: "Web-App", korrektur: "Korrektur", nachtrag: "Nachtrag", plan: "Dienstplan-Zeit", unterweisung: "Unterweisung" };
function zahl(x) { return String(Math.round((x || 0) * 100) / 100).replace(".", ","); }
// ISO-Zeit → Wert für <input type="datetime-local"> (Ortszeit)
function utcAusFeld(v) { return v ? new Date(v).toISOString() : v; }   // Feldwert (Ortszeit des Geräts) → UTC
function lokalFeld(iso) { const d = new Date(iso); d.setMinutes(d.getMinutes() - d.getTimezoneOffset()); return d.toISOString().slice(0, 16); }
function monatHeute() { const d = new Date(); return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0"); }
// Linien-Icons statt Emoji: Lucide (ISC, teilweise MIT/Feather), Lizenztext in lucide-lizenz.txt
const ICON = {
  anhang: '<path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 18 8.84l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48"/>',
  datei: '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/>',
  pin: '<path d="M12 17v5"/><path d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"/>',
  ort: '<path d="M20 10c0 6-8 12-8 12s-8-6-8-12a8 8 0 0 1 16 0Z"/><circle cx="12" cy="10" r="3"/>',
  bild: '<rect width="18" height="18" x="3" y="3" rx="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.09-3.09a2 2 0 0 0-2.82 0L6 21"/>',
  laden: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="M7 10l5 5 5-5"/><path d="M12 15V3"/>'
};
// Datei wirklich herunterladen (auch in der installierten Web-App, wo ein reiner Link oft nur eine Vorschau öffnet)
async function herunterladen(ev, url) {
  ev.preventDefault();
  try {
    const r = await fetch(url, { credentials: "same-origin" });
    if (!r.ok) throw new Error("Herunterladen fehlgeschlagen (" + r.status + ")");
    const cd = r.headers.get("Content-Disposition") || "", m = cd.match(/filename\*=UTF-8''([^;]+)/);
    const a = document.createElement("a");
    a.href = URL.createObjectURL(await r.blob());
    a.download = m ? decodeURIComponent(m[1]) : "datei";
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 60000);
  } catch (e) { meldung(e.message, true); }
}
function ic(name) { return `<svg class="ic" viewBox="0 0 24 24" aria-hidden="true">${ICON[name]}</svg>`; }
