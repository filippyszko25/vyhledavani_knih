(() => {
  const form = document.getElementById("dotaznik");
  const out = document.getElementById("vysledky");
  const list = document.getElementById("knihy");
  const zdroj = document.getElementById("zdroj");
  const KEY = "kniha.vynechat";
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
    const a = { klicove_slovo: form.klicove_slovo.value, autor: form.autor.value };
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
    if (!data.books.length) {
      list.append(el("p", "chyba", "Nic vhodného jsem nenašel. Zkus ubrat podmínky nebo jiný žánr."));
    }
    data.books.forEach((b) => {
      shown.push(b.id);
      const card = el("article", "kniha");
      if (b.cover) { const img = el("img"); img.src = b.cover; img.alt = ""; img.loading = "lazy"; card.append(img); }
      else card.append(el("div", "nocover"));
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
      const dbk = el("a", "", "Hledat na Databázi knih"); dbk.href = b.dbk_link; dbk.target = "_blank"; dbk.rel = "noopener"; links.append(dbk);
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

  form.addEventListener("submit", (e) => { e.preventDefault(); ask(true); });
  document.getElementById("dalsi").onclick = () => ask(false);
  document.getElementById("znovu").onclick = () => form.scrollIntoView({ behavior: "smooth" });
  document.getElementById("reset").onclick = () => { localStorage.removeItem(KEY); shown = []; };
})();
