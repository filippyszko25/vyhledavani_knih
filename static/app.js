(() => {
  const form = document.getElementById("dotaznik");
  const out = document.getElementById("vysledky");
  const list = document.getElementById("knihy");
  const zdroj = document.getElementById("zdroj");
  const KEY = "kniha.vynechat";
  const vstup = form.querySelector("[name=autor]");
  let shown = [];

  const load = () => { try { return JSON.parse(localStorage.getItem(KEY)) || []; } catch { return []; } };
  const save = (ids) => localStorage.setItem(KEY, JSON.stringify(ids.slice(-300)));

  form.querySelectorAll(".chips").forEach((group) => {
    const multi = Number(group.dataset.multi || 0);
    group.addEventListener("click", (e) => {
      const b = e.target.closest("button");
      if (!b) return;
      if (multi) {
        if (!b.classList.contains("on") && group.querySelectorAll(".on").length >= multi) return;
        b.classList.toggle("on");
      } else {
        group.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b && !b.classList.contains("on")));
      }
    });
  });

  function answers() {
    const a = { klicove_slovo: form.querySelector("[name=klicove_slovo]").value, autor: vstup.value, autor_vybran: autorVybran, autor_qid: autorVybran ? autorQid : "" };
    form.querySelectorAll(".chips").forEach((g) => {
      const on = [...g.querySelectorAll(".on")].map((b) => b.dataset.v);
      a[g.dataset.name] = g.dataset.multi ? on : on[0] || "";
    });
    a.vynechat = [...load(), ...shown];
    return a;
  }

  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text) e.textContent = text; return e; };

  function render(data) {
    list.replaceChildren();
    const autorMod = data.mode === "autor";
    document.getElementById("nadpis").textContent = autorMod
      ? "Knihy od autora " + data.autor + " (" + data.books.length + ")"
      : "Mohlo by se ti líbit";
    document.getElementById("dalsi").hidden = autorMod;
    if (!data.books.length) {
      list.append(el("p", "chyba", "Nic vhodného jsem nenašel. Zkus ubrat podmínky nebo jiný žánr."));
    }
    data.books.forEach((b) => {
      shown.push(b.id);
      const card = el("article", "kniha");
      card.append(obalka(b));
      const body = el("div");
      body.append(el("h3", "", b.title));
      body.append(el("div", "autor", [b.authors.join(", "), b.year].filter(Boolean).join(" · ")));
      if (b.reasons.length) {
        const tags = el("div", "tags");
        b.reasons.forEach((r) => tags.append(el("span", "", r)));
        body.append(tags);
      }
      if (b.description) {
        const d = b.description.length > 420 ? b.description.slice(0, 420).replace(/\s+\S*$/, "") + "…" : b.description;
        body.append(el("p", "popis", d));
      }
      const links = el("div", "odkazy");
      if (b.link) { const a = el("a", "", "Více (" + b.source + ")"); a.href = b.link; a.target = "_blank"; a.rel = "noopener"; links.append(a); }
      const dbk = el("a", "", "Otevřít na Databázi knih"); dbk.href = b.dbk_link; dbk.target = "_blank"; dbk.rel = "noopener"; links.append(dbk);
      const read = el("button", "", "Už jsem četl/a");
      read.type = "button";
      read.onclick = () => { save([...load(), b.id]); card.remove(); };
      links.append(read);
      body.append(links);
      card.append(body);
      list.append(card);
    });
    zdroj.textContent = (data.source ? "Zdroj: " + data.source + ". " : "") + (data.notes || []).join(" ");
  }

  async function ask(fresh) {
    if (fresh) shown = [];
    const btns = document.querySelectorAll("button.primary");
    btns.forEach((b) => (b.disabled = true));
    out.hidden = false;
    list.replaceChildren(el("p", "hint", "Hledám…"));
    try {
      const r = await fetch("api/doporuc", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(answers()) });
      const data = await r.json();
      if (!r.ok) throw new Error(data.error || r.status);
      render(data);
    } catch (e) {
      list.replaceChildren(el("p", "chyba", "Nepodařilo se načíst doporučení: " + e.message));
    } finally {
      btns.forEach((b) => (b.disabled = false));
      out.scrollIntoView({ behavior: "smooth" });
    }
  }

  // --- Našeptávač autorů ---
  
  const nabidka = document.getElementById("naseptavac");
  const vybranInfo = document.getElementById("autor-vybran");
  let autorVybran = false, autorQid = "", polozky = [], aktivni = -1, casovac = null, posledni = "";

  function zavri() { nabidka.hidden = true; vstup.setAttribute("aria-expanded", "false"); aktivni = -1; }
  function zvyrazni(i) {
    aktivni = i;
    [...nabidka.children].forEach((li, j) => li.classList.toggle("aktivni", j === i));
  }
  function vyber(a) {
    vstup.value = a.name;
    autorVybran = true;
    autorQid = a.qid || "";
    vybranInfo.textContent = "Vybráno: " + a.name + (a.top_work ? " (např. " + a.top_work + ")" : "");
    vybranInfo.hidden = false;
    zavri();
    if (!out.hidden) ask(true); // výsledky už jsou vidět -> hned je přepočítat pro nového autora
  }
  function ukaz(seznam, text) {
    nabidka.replaceChildren();
    polozky = seznam;
    seznam.forEach((a, i) => {
      const li = el("li", "", a.name);
      li.setAttribute("role", "option");
      const info = [a.works ? a.works + " děl" : "", a.top_work || ""].filter(Boolean).join(" · ");
      if (info) li.append(el("small", "", info));
      li.addEventListener("mousedown", (e) => { e.preventDefault(); vyber(a); });
      li.addEventListener("mousemove", () => zvyrazni(i));
      nabidka.append(li);
    });
    if (!seznam.length && text) nabidka.append(el("li", "info", text));
    nabidka.hidden = !nabidka.children.length;
    vstup.setAttribute("aria-expanded", String(!nabidka.hidden));
    aktivni = -1;
  }
  async function hledej(q) {
    posledni = q;
    ukaz([], "Hledám…");
    try {
      const r = await fetch("api/autori?q=" + encodeURIComponent(q));
      const data = await r.json();
      if (q !== posledni) return; // mezitím se psalo dál
      ukaz(data.authors || [], data.error || "Žádného autora jsem nenašel.");
    } catch { if (q === posledni) ukaz([], "Hledání se nepovedlo."); }
  }
  vstup.addEventListener("input", () => {
    autorVybran = false;
    autorQid = "";
    vybranInfo.hidden = true;
    clearTimeout(casovac);
    const q = vstup.value.trim();
    if (q.length < 3) { posledni = ""; return zavri(); }
    casovac = setTimeout(() => hledej(q), 300);
  });
  vstup.addEventListener("keydown", (e) => {
    if (nabidka.hidden) return;
    if (e.key === "ArrowDown") { e.preventDefault(); zvyrazni(Math.min(aktivni + 1, polozky.length - 1)); }
    else if (e.key === "ArrowUp") { e.preventDefault(); zvyrazni(Math.max(aktivni - 1, 0)); }
    else if (e.key === "Enter" && polozky.length) { e.preventDefault(); vyber(polozky[Math.max(aktivni, 0)]); }
    else if (e.key === "Escape") zavri();
  });
  vstup.addEventListener("blur", () => setTimeout(zavri, 150));

  form.addEventListener("submit", (e) => { e.preventDefault(); ask(true); });
  document.getElementById("dalsi").onclick = () => ask(false);
  document.getElementById("znovu").onclick = () => form.scrollIntoView({ behavior: "smooth" });
  document.getElementById("reset").onclick = () => { localStorage.removeItem(KEY); shown = []; };
})();

// Obálka: zkouší postupně adresy od serveru; když žádná nemá obrázek,
// zeptá se ještě Open Library podle názvu a autora (jen pro tuhle knihu, jednou).
function obalka(b) {
  const obalky = (b.covers && b.covers.length ? b.covers : [b.cover]).filter(Boolean);
  const img = document.createElement("img"); let i = 0, hledano = false;
  const prazdna = () => { const d = document.createElement("div"); d.className = "nocover"; return d; };
  img.alt = ""; img.loading = "lazy";
  const nic = () => { if (img.isConnected) img.replaceWith(prazdna()); };
  const dalsi = () => {
    if (i < obalky.length) { img.src = obalky[i++]; return; }
    if (hledano || !b.title) return nic();
    hledano = true;
    const q = new URLSearchParams({ title: b.title, author: (b.authors || [])[0] || "", limit: "5", fields: "cover_i" });
    fetch("https://openlibrary.org/search.json?" + q)
      .then((r) => r.json())
      .then((d) => {
        const c = (d.docs || []).find((x) => x.cover_i);
        if (c) img.src = "https://covers.openlibrary.org/b/id/" + c.cover_i + "-M.jpg"; else nic();
      })
      .catch(nic);
  };
  img.onerror = dalsi;
  dalsi();
  return img;
}
