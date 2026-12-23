// Jährliche Unterweisung: lesen → Test → Abschluss (Mitarbeiter). uwText() nutzt auch die Leitung für die Ansicht.
function uwText(zeilen) {   // Absätze; „- “ = Aufzählung
  let h = "", liste = false;
  zeilen.forEach(z => {
    const punkt = z.startsWith("- ");
    if (punkt !== liste) { h += punkt ? "<ul>" : "</ul>"; liste = punkt; }
    h += punkt ? `<li>${esc(z.slice(2))}</li>` : `<p>${esc(z)}</p>`;
  });
  return h + (liste ? "</ul>" : "");
}

let uw = null, uwOffen = false, uwPuls = 0;
const uwEl = () => document.getElementById("uw");
const uwTag = t => new Date(t).toLocaleDateString("de-DE");

async function uwSchritt(name, body = {}) {   // null = es läuft keine Arbeitszeit mehr
  const r = await api("/api/ich/unterweisung/" + name, { body });
  if (!r.gestoppt) { uwPuls = Date.now(); return r; }
  uwOffen = false;
  meldung("Die Arbeitszeit läuft nicht mehr. Mit „Weiter“ machst du dort weiter, wo du warst.", true, 7000);
  await laden(); await uwLaden();
  return null;
}
async function uwTun(knopf, fn) {
  knopf.disabled = true;
  try { await fn(); } catch (e) { meldung(e.message, true, 7000); }
  finally { knopf.disabled = false; }
}
// Aktivität höchstens einmal je Minute melden; ohne Aktivität endet die automatische Zeit nach 10 Minuten
["scroll", "pointerdown", "keydown"].forEach(ev => document.addEventListener(ev, () => {
  if (!uwOffen || Date.now() - uwPuls < 60000) return;
  uwPuls = Date.now();
  uwSchritt("puls").catch(() => {});   // kein Netz: der nächste Schritt meldet den Fehler
}, { passive: true }));

async function uwLaden() {
  if (uwOffen) return;
  try { uw = await api("/api/ich/unterweisung"); } catch (e) { meldung(e.message, true); return; }
  uwStartseite();
}
function uwStartseite() {
  if (!uw.aktiv) { uwEl().innerHTML = `<div class="karte klein">Gerade ist keine Unterweisung offen.</div>`; return; }
  const l = uw.letzte;
  const letzte = l ? `<div class="karte"><h2>Letzte Unterweisung</h2>Abgeschlossen am <b>${uwTag(l.am)}</b>.<br>
    ${l.dokument_id ? `<a class="knopf zweit" style="margin-top:10px" href="/api/unterlagen/${l.dokument_id}" target="_blank">Nachweis (PDF) ansehen</a>`
      : `<span class="klein">Als Nächstes spricht die Leitung kurz mit dir darüber. Danach findest du den Nachweis unter „Unterlagen“.</span>`}</div>` : "";
  uwEl().innerHTML = (uw.offen ? `<div class="karte"><h2>Jährliche Unterweisung</h2>
    <p class="uwKopf">${uw.ueberfaellig ? `<span class="hinweis">Überfällig seit ${uwTag(uw.faellig)}</span>` : `Bitte bis ${uwTag(uw.faellig)} erledigen`}</p>
    <p>Du liest ${uw.kapitel.length} kurze Kapitel und beantwortest ${uw.fragen} Fragen. Das dauert etwa ${uw.dauer} Minuten. Du kannst unterbrechen und später weitermachen.</p>
    <p><b>Das ist Arbeitszeit.</b> ${uw.eingestempelt ? "Du bist schon im Dienst, es wird nichts extra gestempelt." : "Du wirst beim Start automatisch eingestempelt und am Ende wieder ausgestempelt. Zuschläge gibt es dafür nicht. Ohne Aktivität stoppt die Zeit nach 10 Minuten."}</p>
    <button id="uwStart" class="gruen" style="width:100%">${uw.begonnen ? "Weiter" : "Unterweisung starten"}</button></div>`
    : `<div class="karte">Deine nächste Unterweisung ist am <b>${uwTag(uw.faellig)}</b> fällig.</div>`) + letzte;
  const b = document.getElementById("uwStart");
  if (b) b.onclick = () => uwTun(b, async () => {
    uw = await api("/api/ich/unterweisung/start", { body: {} });
    uwOffen = true; uwPuls = Date.now();
    if (uw.gestempelt) meldung("Eingestempelt. Deine Arbeitszeit läuft.");
    laden();
    uwWeiter();
  });
}
function uwWeiter() {
  if (uw.bestanden) return uwAbschluss();
  const i = uw.kapitel.findIndex(k => !uw.gelesen.includes(k.id));
  return i < 0 ? uwTest() : uwKapitel(i);
}
function uwSeite(titel, schritt, prozent, inhalt) {
  uwEl().innerHTML = `<div class="karte"><div class="reihe uwLeiste"><span class="klein">${schritt}</span><button class="lnk" id="uwPause">Unterbrechen</button></div>
    <div class="balken"><i style="width:${prozent}%"></i></div><h3 class="uwTitel" tabindex="-1">${esc(titel)}</h3>${inhalt}</div>`;
  const p = document.getElementById("uwPause");
  p.onclick = () => uwTun(p, async () => { await uwVerlassen(); await uwLaden(); });
  window.scrollTo(0, 0);
  uwEl().querySelector(".uwTitel").focus({ preventScroll: true });
}
async function uwVerlassen() {
  if (!uwOffen) return;
  uwOffen = false;
  const r = await api("/api/ich/unterweisung/ende", { body: {} });
  if (r.gestempelt) meldung("Unterbrochen und ausgestempelt. Du kannst später weitermachen.");
  await laden();
}
function uwKapitel(i) {
  const k = uw.kapitel[i], n = uw.kapitel.length;
  uwSeite(k.titel, `Kapitel ${i + 1} von ${n}`, 100 * i / n, `<div class="uwText">${uwText(k.text)}</div>
    <button id="uwGelesen" style="width:100%">Gelesen und verstanden</button>
    ${i ? `<button id="uwZurueck" class="zweit" style="width:100%;margin-top:8px">Zurück</button>` : ""}`);
  const b = document.getElementById("uwGelesen"), z = document.getElementById("uwZurueck");
  b.onclick = () => uwTun(b, async () => {
    if (!await uwSchritt("kapitel", { id: k.id })) return;
    if (!uw.gelesen.includes(k.id)) uw.gelesen.push(k.id);
    if (i + 1 < n) uwKapitel(i + 1); else await uwWeiter();
  });
  if (z) z.onclick = () => uwKapitel(i - 1);
}
async function uwTest() {
  const r = await uwSchritt("fragen");
  if (!r) return;
  uwSeite("Test", `${r.fragen.length} Fragen`, 100, `<p class="klein">Je Frage ist genau eine Antwort richtig. Besonders wichtige Fragen geben mehr Punkte. Du brauchst ${uw.noetig} von ${uw.gesamt} Punkten. Reicht es nicht, wiederholst du den Test und die Leitung wird informiert.</p>
    <form id="uwForm">${r.fragen.map((f, i) => `<fieldset class="uwFrage"><legend>${i + 1}. ${esc(f.frage)} <span class="klein">(${f.punkte} Punkte)</span></legend>
      ${f.antworten.map(a => `<label><input type="radio" name="${f.id}" value="${a.id}" required><span>${esc(a.text)}</span></label>`).join("")}</fieldset>`).join("")}
      <button style="width:100%;margin-top:12px">Test auswerten</button></form>
    <button id="uwNachlesen" class="zweit" style="width:100%;margin-top:8px">Kapitel noch einmal lesen</button>`);
  document.getElementById("uwNachlesen").onclick = () => uwKapitel(0);
  document.getElementById("uwForm").onsubmit = ev => {
    ev.preventDefault();
    const form = ev.target;
    uwTun(form.querySelector("button"), async () => {
      const e = await uwSchritt("test", { antworten: Object.fromEntries(new FormData(form)) });
      if (e) uwErgebnis(e);
    });
  };
}
function uwErgebnis(e) {
  uw.bestanden = e.bestanden;
  uwSeite(e.bestanden ? "Bestanden" : "Noch nicht bestanden", `${e.punkte} von ${e.gesamt} Punkten`, 100,
    (e.falsch.length ? `<p>${e.bestanden ? "Schau dir diese Punkte noch einmal an:" : `Du brauchst mindestens ${e.noetig} Punkte. Bitte wiederhole den Test, die Leitung ist informiert. Lies vorher die Erklärungen:`}</p>` +
      e.falsch.map(f => `<div class="uwFalsch"><b>${esc(f.frage)}</b><br><span class="klein">Deine Antwort: ${esc(f.antwort)}</span><br>${esc(f.erklaerung)}</div>`).join("")
      : "<p>Alle Fragen richtig beantwortet.</p>") +
    `<button id="uwNext" style="width:100%">${e.bestanden ? "Weiter zum Abschluss" : "Test wiederholen"}</button>
     ${e.bestanden ? "" : `<button id="uwNachlesen" class="zweit" style="width:100%;margin-top:8px">Kapitel noch einmal lesen</button>`}`);
  const w = document.getElementById("uwNext"), n = document.getElementById("uwNachlesen");
  w.onclick = () => uwTun(w, async () => { if (e.bestanden) uwAbschluss(); else await uwTest(); });
  if (n) n.onclick = () => uwKapitel(0);
}
function uwAbschluss() {
  uwSeite("Abschluss", "Letzter Schritt", 100, `<form id="uwForm">
    <label for="uwFrageText">Hast du eine Frage oder einen Hinweis an die Leitung? (optional)</label><textarea id="uwFrageText" maxlength="1000"></textarea>
    <label class="uwHaken"><input type="checkbox" required><span>${esc(uw.erklaerung)}</span></label>
    <p class="klein">Danach spricht die Leitung kurz mit dir über die Unterweisung und deinen Einsatz. Dann liegt der Nachweis als PDF in deinen Unterlagen.</p>
    <button class="gruen" style="width:100%">Unterweisung abschließen</button></form>`);
  document.getElementById("uwForm").onsubmit = ev => {
    ev.preventDefault();
    uwTun(ev.target.querySelector("button"), async () => {
      const r = await uwSchritt("abschluss", { rueckfrage: document.getElementById("uwFrageText").value });
      if (!r) return;
      uwOffen = false;
      meldung("Unterweisung abgeschlossen." + (r.gestempelt ? " Du bist wieder ausgestempelt." : ""), false, 6000);
      await laden(); await uwLaden();
    });
  };
}
