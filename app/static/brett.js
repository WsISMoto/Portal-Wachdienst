// Info (früher „Schwarzes Brett“, dann „Informationen“) – gemeinsam für Web-App und Leitung. Braucht common.js.
// brettZeigen("elementId") lädt und zeigt die Infos; nur die Leitung sieht zusätzlich das Formular.
let brettZiel = null, brettAlle = false, brettDateien = [];   // [{datei, beschreibung}]
let brettDaten = {}, brettOffen = new Set(), brettNeu = {};   // Dokumente bestehender Infos bearbeiten: {id: Info}, offene, {id: [{datei, beschreibung}]}

function brettDatum(iso) { return iso ? new Date(iso).toLocaleDateString("de-DE") : ""; }

async function brettZeigen(id) {
  brettZiel = id || brettZiel;
  const el = document.getElementById(brettZiel);
  let d;
  try { d = await api("/api/brett" + (brettAlle ? "?alle=1" : "")); } catch (e) { el.innerHTML = `<div class="karte">${esc(e.message)}</div>`; return; }
  const form = d.darf_schreiben ? `
    <div class="karte"><div class="reihe" style="align-items:center"><h2 style="margin:0">Info</h2>
      <button id="brNeuKnopf" style="flex:0 0 auto">Neue Info</button></div>
      <form id="brForm" class="versteckt">
        <label>Titel</label><input name="titel" maxlength="200" required>
        <label>Text</label><textarea name="text"></textarea>
        <label>Anzeigen bis (leer = unbegrenzt)</label><input type="date" name="bis" style="max-width:220px">
        <label>Dokumente (PDF/Bild, optional – mehrere möglich, jeweils mit Beschreibung)</label>
        <div id="brDateien"></div>
        <input type="file" id="brWahl" multiple accept=".pdf,.jpg,.jpeg,.png" class="versteckt">
        <button type="button" class="zweit" id="brHinzu" style="margin-top:6px">${ic("anhang")} Dateien hinzufügen</button>
        <label><input type="checkbox" name="angeheftet" value="1" style="width:auto"> oben anheften</label>
        <label><input type="checkbox" name="bestaetigen" value="1" style="width:auto"> „gelesen bestätigen“ verlangen (z. B. Dienstanweisung, Tarifvertrag)</label>
        ${d.mail ? `<label><input type="checkbox" name="mail" value="1" style="width:auto"> zusätzlich per E-Mail an alle schicken</label>` : ""}
        <div class="reihe" style="margin-top:12px"><button>Veröffentlichen</button><button type="button" class="zweit" id="brAbbr">Abbrechen</button></div>
      </form>
      <label style="margin-top:12px"><input type="checkbox" id="brAlle" style="width:auto" ${brettAlle ? "checked" : ""}> auch abgelaufene anzeigen</label>
    </div>` : `<div class="karte"><h2 style="margin:0">Info</h2><div class="klein">Allgemeine Informationen der Firma, z. B. Tarifvertrag und Dienstanweisungen.</div></div>`;
  const liste = d.mitteilungen.map(m => `
    <div class="karte mitteilung ${m.angeheftet ? "angeheftet" : ""}" data-id="${m.id}">
      <b>${m.angeheftet ? ic("pin") + " " : ""}${esc(m.titel)}</b>${m.neu ? '<span class="marke">neu</span>' : ""}${m.abgelaufen ? '<span class="marke blau">abgelaufen</span>' : ""}
      <div class="klein">${esc(m.von)} · ${brettDatum(m.erstellt)}${m.bis ? " · bis " + brettDatum(m.bis) : ""}</div>
      ${m.text ? `<div class="inhalt">${esc(m.text)}</div>` : ""}
      ${(m.anhaenge || []).map(a => brettAnhang(m.id, a)).join("")}
      <div class="aktionen">
        ${m.bestaetigen ? (m.bestaetigt ? `<span class="klein" style="color:var(--gruen)">✓ von dir bestätigt</span>` : `<button class="gruen" onclick="brettBestaetigen(${m.id})">Gelesen und verstanden</button>`) : ""}
        ${m.darf_verwalten ? `<button class="zweit" onclick="brettStand(${m.id})">Wer hat gelesen?</button>
          <button class="zweit" onclick="brettAnheften(${m.id}, ${!m.angeheftet})">${m.angeheftet ? "Lösen" : "Anheften"}</button>
          <button class="zweit" onclick="brettBearbeiten(${m.id})">${ic("anhang")} Dokumente bearbeiten</button>
          <button class="zweit" onclick="brettLoeschen(${m.id})">Löschen</button>` : ""}
      </div>
      ${m.darf_verwalten ? `<div id="brBearb${m.id}" class="${brettOffen.has(m.id) ? "" : "versteckt"}"></div>` : ""}
      <div class="klein" id="brStand${m.id}"></div>
    </div>`).join("") || `<div class="karte klein">Noch keine Infos</div>`;
  el.innerHTML = form + liste;
  brettDaten = Object.fromEntries(d.mitteilungen.map(m => [m.id, m]));
  for (const id of [...brettOffen]) { if (brettDaten[id]?.darf_verwalten) brettBearbListe(id); else brettOffen.delete(id); }
  if (d.darf_schreiben) {
    const f = document.getElementById("brForm");
    document.getElementById("brNeuKnopf").onclick = () => f.classList.toggle("versteckt");
    document.getElementById("brAbbr").onclick = () => { f.classList.add("versteckt"); f.reset(); brettDateien = []; brettDateiListe(); };
    const wahl = document.getElementById("brWahl");
    document.getElementById("brHinzu").onclick = () => wahl.click();
    wahl.onchange = () => {
      for (const datei of wahl.files) {
        if (brettDateien.length >= 20) { meldung("Höchstens 20 Dateien je Info", true); break; }
        brettDateien.push({ datei, beschreibung: "" });
      }
      wahl.value = ""; brettDateiListe();
    };
    brettDateiListe();
    document.getElementById("brAlle").onchange = e => { brettAlle = e.target.checked; brettZeigen(); };
    f.onsubmit = async ev => {
      ev.preventDefault();
      const knopf = f.querySelector("button"); knopf.disabled = true;
      try {
        const fd = new FormData(f);
        for (const x of brettDateien) { fd.append("anhang", x.datei, x.datei.name); fd.append("beschreibung", x.beschreibung); }
        const r = await fetch("/api/brett", { method: "POST", body: fd, credentials: "same-origin" });
        const j = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(j.fehler || "Fehler " + r.status);
        meldung("Info veröffentlicht"); brettDateien = []; brettZeigen();
      } catch (e) { meldung(e.message, true); } finally { knopf.disabled = false; }
    };
  }
  if (typeof brettGelesen === "function") brettGelesen();
}
function brettAnhang(mid, a) {
  const url = `/api/brett/${mid}/anhang` + (a.id ? "/" + a.id : "");
  const laden = ` <a class="knopf zweit" href="${url}?download=1" download="${esc(a.name)}" onclick="herunterladen(event, this.href)">${ic("laden")} Herunterladen</a>`;
  const text = a.beschreibung ? `<div class="klein">${esc(a.beschreibung)}</div>` : "";
  return a.bild ? `<div class="anhang"><a href="${url}" target="_blank"><img src="${url}" alt="${esc(a.beschreibung || a.name)}"></a>${text}${laden}</div>` :
    `<div class="anhang"><a href="${url}" target="_blank">${ic("anhang")} ${esc(a.beschreibung || a.name)}</a>${a.beschreibung ? ` <span class="klein">(${esc(a.name)})</span>` : ""}${laden}</div>`;
}
function brettDateiListe() {
  const el = document.getElementById("brDateien");
  if (!el) return;
  el.innerHTML = brettDateien.map((x, i) => `
    <div class="reihe" style="align-items:center;margin-top:6px">
      <div class="klein" style="flex:0 1 200px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(x.datei.name)}">${ic("datei")} ${esc(x.datei.name)}</div>
      <input placeholder="Beschreibung (z. B. Tarifvertrag 2027)" maxlength="300" value="${esc(x.beschreibung)}" oninput="brettDateien[${i}].beschreibung = this.value" style="flex:1 1 220px">
      <button type="button" class="lnk" onclick="brettDateien.splice(${i}, 1); brettDateiListe()" title="entfernen">✕</button>
    </div>`).join("");
}
async function brettBestaetigen(id) {
  try { await api(`/api/brett/${id}/bestaetigen`, { body: {} }); brettZeigen(); } catch (e) { meldung(e.message, true); }
}
async function brettAnheften(id, an) {
  try { await api(`/api/brett/${id}`, { body: { angeheftet: an } }); brettZeigen(); } catch (e) { meldung(e.message, true); }
}
async function brettLoeschen(id) {
  if (!confirm("Mitteilung löschen?")) return;
  try { await api(`/api/brett/${id}`, { body: { loeschen: true } }); brettZeigen(); } catch (e) { meldung(e.message, true); }
}
async function brettStand(id) {
  const el = document.getElementById("brStand" + id);
  if (el.innerHTML) { el.innerHTML = ""; return; }
  try {
    const s = await api(`/api/brett/${id}/stand`);
    const n = s.filter(x => x.bestaetigt).length, g = s.filter(x => x.gelesen).length;
    el.innerHTML = `<p>${g} von ${s.length} gelesen · ${n} bestätigt</p><table>${s.map(x => `<tr><td>${esc(x.name)}</td><td>${x.bestaetigt ? "✓ bestätigt " + new Date(x.bestaetigt).toLocaleString("de-DE", { dateStyle: "short", timeStyle: "short" }) : x.gelesen ? "gelesen " + new Date(x.gelesen).toLocaleString("de-DE", { dateStyle: "short", timeStyle: "short" }) : "<span class='hinweis'>noch nicht gelesen</span>"}</td></tr>`).join("")}</table>`;
  } catch (e) { meldung(e.message, true); }
}

// ---- Dokumente einer bestehenden Info: weitere hinzufügen, einzelne oder mehrere entfernen (Leitung)
function brettBearbeiten(id) {
  const el = document.getElementById("brBearb" + id);
  if (brettOffen.has(id)) { brettOffen.delete(id); el.classList.add("versteckt"); return; }
  brettOffen.add(id); brettNeu[id] = brettNeu[id] || []; el.classList.remove("versteckt"); brettBearbListe(id);
}
function brettBearbListe(id) {
  const el = document.getElementById("brBearb" + id), m = brettDaten[id];
  if (!el || !m) return;
  const vorh = m.anhaenge || [], neu = brettNeu[id] || (brettNeu[id] = []);
  el.innerHTML = `<div class="bearb">
    <b>Vorhandene Dokumente</b>
    ${vorh.length ? vorh.map(a => `
      <div class="reihe" style="align-items:center;margin-top:6px">
        <label style="margin:0;flex:1 1 0;min-width:0;display:flex;align-items:center;gap:8px"><input type="checkbox" class="brWeg" value="${a.id}" style="width:auto" onchange="brettBearbZahl(${id})">
          ${ic(a.bild ? "bild" : "datei")} ${esc(a.beschreibung || a.name)}${a.beschreibung ? ` <span class="klein">(${esc(a.name)})</span>` : ""}</label>
        <button type="button" class="lnk" onclick="brettAnhaengeEntfernen(${id}, [${a.id}])" title="dieses Dokument entfernen">✕</button>
      </div>`).join("") : `<div class="klein">keine</div>`}
    ${vorh.length > 1 ? `<div class="reihe" style="margin-top:8px"><button type="button" class="zweit" onclick="brettAlleMarkieren(${id})">Alle markieren</button>
      <button type="button" class="zweit" id="brWegKnopf${id}" disabled onclick="brettMarkierteEntfernen(${id})">Markierte entfernen</button></div>` : ""}
    <b style="display:block;margin-top:12px">Weitere hinzufügen</b>
    ${neu.map((x, i) => `
      <div class="reihe" style="align-items:center;margin-top:6px">
        <div class="klein" style="flex:0 1 200px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(x.datei.name)}">${ic("datei")} ${esc(x.datei.name)}</div>
        <input placeholder="Beschreibung (z. B. Tarifvertrag 2027)" maxlength="300" value="${esc(x.beschreibung)}" oninput="brettNeu[${id}][${i}].beschreibung = this.value" style="flex:1 1 220px">
        <button type="button" class="lnk" onclick="brettNeu[${id}].splice(${i}, 1); brettBearbListe(${id})" title="nicht hochladen">✕</button>
      </div>`).join("")}
    <input type="file" id="brWahl${id}" multiple accept=".pdf,.jpg,.jpeg,.png" class="versteckt" onchange="brettBearbWahl(${id}, this)">
    <div class="reihe" style="margin-top:8px"><button type="button" class="zweit" onclick="document.getElementById('brWahl${id}').click()">${ic("anhang")} Dateien auswählen</button>
      ${neu.length ? `<button type="button" id="brHoch${id}" onclick="brettAnhaengeHochladen(${id})">${neu.length === 1 ? "1 Datei" : neu.length + " Dateien"} hochladen</button>` : ""}</div>
  </div>`;
}
function brettBearbWahl(id, wahl) {
  const n = (brettDaten[id]?.anhaenge || []).length;
  for (const datei of wahl.files) {
    if (n + brettNeu[id].length >= 20) { meldung("Höchstens 20 Dateien je Info", true); break; }
    brettNeu[id].push({ datei, beschreibung: "" });
  }
  wahl.value = ""; brettBearbListe(id);
}
function brettMarkiert(id) { return [...document.querySelectorAll(`#brBearb${id} .brWeg:checked`)].map(x => +x.value); }
function brettBearbZahl(id) {
  const k = document.getElementById("brWegKnopf" + id), n = brettMarkiert(id).length;
  if (k) { k.disabled = !n; k.textContent = n ? `${n} markierte entfernen` : "Markierte entfernen"; }
}
function brettAlleMarkieren(id) {
  const boxen = [...document.querySelectorAll(`#brBearb${id} .brWeg`)], an = boxen.some(x => !x.checked);
  boxen.forEach(x => x.checked = an); brettBearbZahl(id);
}
function brettMarkierteEntfernen(id) { const ids = brettMarkiert(id); if (ids.length) brettAnhaengeEntfernen(id, ids); }
async function brettAnhaengeEntfernen(id, ids) {
  if (!confirm(ids.length === 1 ? "Dieses Dokument entfernen?" : `${ids.length} Dokumente entfernen?`)) return;
  try { await api(`/api/brett/${id}`, { body: { anhaenge_entfernen: ids } }); meldung(ids.length === 1 ? "Dokument entfernt" : `${ids.length} Dokumente entfernt`); brettZeigen(); }
  catch (e) { meldung(e.message, true); }
}
async function brettAnhaengeHochladen(id) {
  const knopf = document.getElementById("brHoch" + id); if (knopf) knopf.disabled = true;
  try {
    const fd = new FormData();
    for (const x of brettNeu[id]) { fd.append("anhang", x.datei, x.datei.name); fd.append("beschreibung", x.beschreibung); }
    const r = await fetch(`/api/brett/${id}/anhaenge`, { method: "POST", body: fd, credentials: "same-origin" });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.fehler || "Fehler " + r.status);
    meldung(j.anzahl === 1 ? "Dokument hinzugefügt" : `${j.anzahl} Dokumente hinzugefügt`); brettNeu[id] = []; brettZeigen();
  } catch (e) { meldung(e.message, true); if (knopf) knopf.disabled = false; }
}
