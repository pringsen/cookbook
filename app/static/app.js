// Small progressive enhancements. Everything works without JavaScript too.
(function () {
  const csrf = () => document.getElementById("csrf")?.value || "";

  // Print button
  document.querySelectorAll("[data-print]").forEach((b) => b.addEventListener("click", () => window.print()));

  // Tick off ingredients on a public recipe card (only on this screen, nothing is saved)
  document.querySelectorAll("[data-tick] li:not(.inghead)").forEach((li) =>
    li.addEventListener("click", () => li.classList.toggle("done")));

  // Copy a share link
  document.querySelectorAll("[data-copy]").forEach((b) =>
    b.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(b.dataset.copy);
      } catch (e) {
        const input = b.parentElement.querySelector("input");
        if (input) { input.select(); document.execCommand("copy"); }
      }
      const was = b.textContent;
      b.textContent = "Copied";
      setTimeout(() => (b.textContent = was), 1600);
    })
  );

  // Show a spinner on slow forms (AI / URL import)
  document.querySelectorAll("form[data-busy]").forEach((f) =>
    f.addEventListener("submit", (e) => {
      // A button marked data-nobusy (e.g. "Put in planner" on the AI plan sheet) is not slow.
      if (e.submitter && e.submitter.hasAttribute("data-nobusy")) return;
      const btn = (e.submitter && e.submitter.tagName === "BUTTON") ? e.submitter : f.querySelector("button");
      if (btn) btn.classList.add("busy");
      const p = document.createElement("p");
      p.className = "busynote";
      p.textContent = e.submitter && e.submitter.dataset.busy ? e.submitter.dataset.busy : f.dataset.busy;
      (f.querySelector(".busyslot") || f).appendChild(p);
    })
  );

  // Photo previews on the import page
  const photos = document.querySelector('input[name="photos"]');
  const preview = document.getElementById("photoPreview");
  if (photos && preview) {
    photos.addEventListener("change", () => {
      preview.innerHTML = "";
      [...photos.files].forEach((file) => {
        const img = document.createElement("img");
        img.src = URL.createObjectURL(file);
        img.alt = file.name;
        preview.appendChild(img);
      });
    });
  }

  // Filter a checkbox list
  document.querySelectorAll("[data-filter]").forEach((input) => {
    const list = document.querySelector(input.dataset.filter);
    input.addEventListener("input", () => {
      const q = input.value.toLowerCase();
      list.querySelectorAll("label").forEach((l) => {
        l.style.display = l.textContent.toLowerCase().includes(q) ? "" : "none";
      });
    });
  });

  // Auto-growing textarea
  document.querySelectorAll("textarea[data-autogrow]").forEach((t) => {
    const grow = () => { t.style.height = "auto"; t.style.height = t.scrollHeight + 2 + "px"; };
    t.addEventListener("input", grow);
    t.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !t.value.includes("\n")) { e.preventDefault(); t.form.requestSubmit(); }
    });
  });

  // Tick shopping items without a page reload
  document.querySelectorAll(".shoplist form.toggle").forEach((f) =>
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      const li = f.closest("li");
      try {
        const res = await fetch(f.action, {
          method: "POST",
          headers: { "x-csrf-token": csrf(), "x-requested-with": "fetch" },
          body: new FormData(f),
        });
        if (!res.ok) throw new Error(res.status);
        const data = await res.json();
        li.classList.toggle("checked", data.checked);
        f.querySelector(".tick").textContent = data.checked ? "✓" : "";
      } catch (err) {
        f.submit();
      }
    })
  );
})();

// Cook mode: swipe / arrow keys / tap edges to move between steps, and keep the screen on (tablets).
(function () {
  const stage = document.querySelector("[data-cook]");
  if (!stage) return;
  const go = (dir) => { const url = stage.dataset[dir]; if (url) location.href = url; };
  document.addEventListener("keydown", (e) => {
    if (e.key === "ArrowRight" || e.key === " " || e.key === "PageDown") { e.preventDefault(); go("next"); }
    if (e.key === "ArrowLeft" || e.key === "PageUp") { e.preventDefault(); go("prev"); }
  });
  let x0 = null, y0 = null;
  stage.addEventListener("touchstart", (e) => { x0 = e.touches[0].clientX; y0 = e.touches[0].clientY; }, { passive: true });
  stage.addEventListener("touchend", (e) => {
    if (x0 === null) return;
    const dx = e.changedTouches[0].clientX - x0, dy = e.changedTouches[0].clientY - y0;
    if (Math.abs(dx) > 60 && Math.abs(dx) > Math.abs(dy) * 1.5) go(dx < 0 ? "next" : "prev");
    x0 = null;
  });
  // Screen Wake Lock (iPadOS 16.4+, Chrome, Edge). Silently ignored where unsupported.
  let lock = null;
  const keepAwake = async () => {
    try { if ("wakeLock" in navigator && document.visibilityState === "visible") lock = await navigator.wakeLock.request("screen"); } catch (e) { /* not allowed */ }
  };
  keepAwake();
  document.addEventListener("visibilitychange", keepAwake);
})();

// Open the "I cooked this" panel when arriving from cook mode.
(function () {
  if (location.hash) { const d = document.getElementById(location.hash.slice(1)); if (d && d.tagName === "DETAILS") d.open = true; }
})();

// ---------------------------------------------------------------- bread: baker's percentages
// Mirrors app/bread.py so the editor can show weights while typing. The server recalculates on save.
const Bread = (() => {
  const num = (v, d = 0) => { const n = parseFloat(String(v ?? "").replace(",", ".")); return isNaN(n) ? d : n; };
  const LIQ = ["water", "wasser", "milk", "milch", "beer", "bier", "juice", "saft"];
  const isLiquid = (o) => o.liquid ?? LIQ.some((w) => (o.name || "").toLowerCase().includes(w));
  function build(target, s, w, f, h) {
    s = Math.max(0, num(s)); w = Math.max(0, num(w)); f = Math.max(0, num(f)); h = Math.max(0, num(h, 100));
    const parts = s + w + f, unit = parts ? (target || 0) / parts : 0, st = s * unit, stFlour = st * 100 / (100 + h);
    const flour = f * unit + stFlour, water = w * unit + (st - stFlour);
    return { target, ratio: [s, w, f], h, starter: st, water: w * unit, flour: f * unit, totalFlour: flour, totalWater: water, hydration: flour ? water / flour * 100 : 0 };
  }
  function compute(spec) {
    let others = spec.others.map((o) => ({ ...o }));
    const total = spec.total_weight > 0 ? spec.total_weight : spec.pieces * (spec.piece_weight || 0);
    const totalPct = 100 + others.reduce((a, o) => a + o.pct, 0);
    const flourW = totalPct ? total * 100 / totalPct : 0;
    const warnings = [];
    const fsum = spec.flours.reduce((a, f) => a + f.pct, 0);
    if (spec.flours.length && Math.abs(fsum - 100) > 0.05) warnings.push(`The flours add up to ${+fsum.toFixed(2)} %, not 100 %.`);
    const b = spec.levain_build;
    if (b.enabled && spec.levain_pct) {
      const h = build(100, b.starter, b.water, b.flour, b.starter_hydration).hydration;
      const first = others.find(isLiquid);
      others.forEach((o) => { if (o === first) o.levain_pct = +h.toFixed(2); else if (isLiquid(o)) o.levain_pct = 0; });
    }
    const levW = flourW * spec.levain_pct / 100;
    const levOther = others.reduce((a, o) => a + o.levain_pct, 0);
    const levFlour = levW ? levW * 100 / (100 + levOther) : 0;
    const lfsum = spec.flours.reduce((a, f) => a + f.levain_pct, 0);
    if (spec.levain_pct && spec.flours.length && Math.abs(lfsum - 100) > 0.05) warnings.push(`The levain flours add up to ${+lfsum.toFixed(2)} %, not 100 %.`);
    const row = (x, isFlour) => { const w = flourW * x.pct / 100, lw = levFlour * x.levain_pct / 100; return { name: x.name, pct: x.pct, w, lpct: x.levain_pct, lw, fw: w - lw, isFlour }; };
    const flours = spec.flours.map((f) => row(f, true)), rest = others.map((o) => row(o, false));
    [...flours, ...rest].forEach((r) => { if (r.fw < -0.05) warnings.push(`The levain needs more ${r.name} than the whole recipe has.`); });
    const hyd = others.filter(isLiquid).reduce((a, o) => a + o.pct, 0);
    let bld = null;
    if (b.enabled && levW) bld = build(levW * (1 + num(b.extra_pct) / 100), b.starter, b.water, b.flour, b.starter_hydration);
    return { total, totalPct, flourW, levW, levFlour, flours, rest, hyd, warnings, build: bld, pieces: spec.pieces, pieceW: spec.pieces ? total / spec.pieces : total, pieceName: spec.piece_name };
  }
  return { compute, build, num };
})();

(function () {
  const g = (w) => (Math.round(w * 10) / 10).toFixed(1).replace(/\.0$/, "");
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

  // Recipe type switch: show the bread editor or the plain ingredients box.
  const radios = document.querySelectorAll("input[data-kind]");
  const applyKind = () => {
    const k = document.querySelector("input[data-kind]:checked")?.value;
    document.querySelectorAll(".kind-bread").forEach((el) => (el.hidden = k !== "bread"));
    document.querySelectorAll("[data-kinds]").forEach((el) => (el.hidden = !el.dataset.kinds.split(" ").includes(k)));
  };
  radios.forEach((r) => r.addEventListener("change", applyKind));

  // Meal editor: add, remove and reorder dishes.
  const rows = document.querySelector("[data-partrows]");
  const tpl = document.querySelector("template[data-part-template]");
  if (rows && tpl) {
    document.querySelector("[data-add-part]")?.addEventListener("click", () => {
      rows.appendChild(tpl.content.firstElementChild.cloneNode(true));
      rows.lastElementChild.querySelector('select[name="part_recipe"]').focus();
    });
    rows.addEventListener("click", (e) => {
      const row = e.target.closest(".partrow");
      if (!row) return;
      if (e.target.matches("[data-part-remove]")) row.remove();
      if (e.target.matches("[data-part-up]") && row.previousElementSibling) rows.insertBefore(row, row.previousElementSibling);
      if (e.target.matches("[data-part-down]") && row.nextElementSibling) rows.insertBefore(row.nextElementSibling, row);
    });
  }
  // "Replace <dish>" choice after saving a new dish for a meal.
  const repSel = document.querySelector("[data-replace-select]");
  const repRadio = document.querySelector("input[data-replace]");
  if (repSel && repRadio) repSel.addEventListener("change", () => { repRadio.value = repSel.value; repRadio.checked = true; });

  const ed = document.querySelector("[data-bread-editor]");
  if (!ed) return;
  const preview = ed.querySelector("[data-bread-preview]");

  ed.querySelectorAll("[data-add-row]").forEach((btn) => btn.addEventListener("click", () => {
    const list = ed.querySelector(`[data-rows="${btn.dataset.addRow}"]`);
    const row = list.lastElementChild.cloneNode(true);
    row.querySelectorAll("input").forEach((i) => { if (i.type === "checkbox") i.checked = false; else i.value = ""; });
    list.appendChild(row); renumber(); row.querySelector("input").focus();
  }));
  function renumber() {
    ed.querySelectorAll('[data-rows="other"] input[name="other_liquid"]').forEach((c, i) => (c.value = i));
  }

  function read() {
    const val = (n) => ed.querySelector(`[name="${n}"]`)?.value;
    const flours = [...ed.querySelectorAll('[data-rows="flour"] .brow')].map((r) => ({
      name: r.querySelector('[name="flour_name"]').value.trim(), pct: Bread.num(r.querySelector('[name="flour_pct"]').value),
      levain_pct: Bread.num(r.querySelector('[name="flour_lpct"]').value) })).filter((x) => x.name);
    const others = [...ed.querySelectorAll('[data-rows="other"] .brow')].map((r) => ({
      name: r.querySelector('[name="other_name"]').value.trim(), pct: Bread.num(r.querySelector('[name="other_pct"]').value),
      levain_pct: Bread.num(r.querySelector('[name="other_lpct"]').value), liquid: r.querySelector('[name="other_liquid"]').checked })).filter((x) => x.name);
    return {
      flours, others, levain_pct: Bread.num(val("levain_pct")), pieces: Math.max(1, Bread.num(val("pieces"), 1)),
      piece_weight: Bread.num(val("piece_weight")), total_weight: Bread.num(val("total_weight")), piece_name: val("piece_name") || "pieces",
      levain_build: { enabled: ed.querySelector('[name="build_enabled"]').checked, starter: val("build_starter"), water: val("build_water"),
        flour: val("build_flour"), starter_hydration: val("build_starter_hydration"), extra_pct: val("build_extra_pct") },
    };
  }

  function render() {
    const r = Bread.compute(read());
    const lev = r.levW > 0.05;
    const tr = (x, cls = "") => `<tr class="${cls}"><th>${x.isFlour ? "– " : ""}${esc(x.name)}</th><td>${+x.pct.toFixed(2)}%</td><td>${g(x.w)} g</td>` +
      (lev ? `<td>${+x.lpct.toFixed(2)}%</td><td>${x.lw > 0.05 ? g(x.lw) + " g" : ""}</td><td>${g(x.fw)} g</td>` : "") + "</tr>";
    let h = `<div class="tablewrap"><table class="bread"><thead><tr class="grouphead"><th></th><th colspan="2">Recipe</th>${lev ? '<th colspan="2">Levain</th><th>Final dough</th>' : ""}</tr></thead><tbody>`;
    h += `<tr class="flourtotal"><th>Flour</th><td>100%</td><td>${g(r.flourW)} g</td>${lev ? `<td>100%</td><td>${g(r.levFlour)} g</td><td>${g(r.flourW - r.levFlour)} g</td>` : ""}</tr>`;
    h += r.flours.map((x) => tr(x, "sub")).join("") + r.rest.map((x) => tr(x)).join("");
    if (lev) h += `<tr class="levrow"><th>Levain</th><td></td><td></td><td></td><td></td><td>${g(r.levW)} g</td></tr>`;
    h += `</tbody><tfoot><tr><th></th><td>${+r.totalPct.toFixed(2)}%</td><td>${g(r.total)} g</td>${lev ? `<td></td><td>${g(r.levW)} g</td><td>${g(r.total)} g</td>` : ""}</tr></tfoot></table></div>`;
    h += `<p class="breadsum">${r.pieces} ${esc(r.pieceName)} × ${g(r.pieceW)} g = <b>${g(r.total)} g</b> dough · hydration <b>${+r.hyd.toFixed(1)}%</b></p>`;
    if (r.build) { const b = r.build; h += `<p class="breadsum">Levain build: <b>${g(b.starter)} g</b> starter + <b>${g(b.water)} g</b> water + <b>${g(b.flour)} g</b> flour = ${g(b.target)} g at ${+b.hydration.toFixed(1)}% hydration.</p>`; }
    h += r.warnings.map((w) => `<p class="flash error">${esc(w)}</p>`).join("");
    preview.innerHTML = h;
  }
  ed.addEventListener("input", render);
  ed.addEventListener("change", render);
  renumber(); render();
})();

// Stand-alone levain calculator: update while typing.
(function () {
  const f = document.querySelector("[data-levain-form]");
  if (!f) return;
  const out = document.querySelector(".levainresult");
  const g = (w) => (Math.round(w * 10) / 10).toFixed(1).replace(/\.0$/, "");
  const update = () => {
    const v = (n) => f.querySelector(`[name="${n}"]`).value;
    const b = Bread.build(Bread.num(v("target")), v("s"), v("w"), v("f"), v("h"));
    const cells = out.querySelectorAll("tbody td.strong");
    if (cells.length === 3) { cells[0].textContent = g(b.starter) + " g"; cells[1].textContent = g(b.water) + " g"; cells[2].textContent = g(b.flour) + " g"; }
    const sum = out.querySelector(".breadsum");
    if (sum) sum.innerHTML = `Levain contains <b>${g(b.totalFlour)} g flour</b> and <b>${g(b.totalWater)} g water</b> (starter included) = <b>${+b.hydration.toFixed(1)}% hydration</b>.`;
    const sh = out.querySelector("[data-sh]"); if (sh) sh.textContent = `(${Bread.num(v("h"), 100)}% hydration)`;
    try { history.replaceState(null, "", "/levain?" + new URLSearchParams(new FormData(f))); } catch (e) {}
    const head = out.querySelector("thead th"); if (head) head.textContent = `Feed ${+b.ratio[0]} : ${+b.ratio[1]} : ${+b.ratio[2]}`;
    const tds = out.querySelectorAll("tbody tr td:first-of-type"); b.ratio.forEach((x, i) => tds[i] && (tds[i].textContent = +x));
    const foot = out.querySelectorAll("tfoot td"); if (foot.length === 2) { foot[0].textContent = +(b.ratio[0] + b.ratio[1] + b.ratio[2]); foot[1].textContent = g(b.target) + " g"; }
  };
  f.addEventListener("input", update);
  f.addEventListener("change", update);
  f.addEventListener("submit", (e) => { e.preventDefault(); update(); });
})();

// Buttons that are only needed without JavaScript (the page recalculates live instead).
document.querySelectorAll("[data-js-hide]").forEach((b) => (b.hidden = true));

// Live scaling on the recipe page: re-fetch the page with the new numbers and swap the parts that change.
(function () {
  document.querySelectorAll("form[data-live-form]").forEach((f) => {
    let timer = null, seq = 0;
    const run = async () => {
      const qs = new URLSearchParams(new FormData(f));
      for (const [k, v] of [...qs]) if (!String(v).trim()) qs.delete(k);
      const url = f.getAttribute("action") + (qs.toString() ? "?" + qs : "");
      const my = ++seq;
      try {
        const r = await fetch(url, { headers: { "x-requested-with": "fetch" } });
        if (!r.ok || my !== seq) return;
        const doc = new DOMParser().parseFromString(await r.text(), "text/html");
        document.querySelectorAll("[data-live-swap]").forEach((el) => {
          const n = doc.querySelector(`[data-live-swap="${el.dataset.liveSwap}"]`);
          if (n) el.replaceWith(n);
        });
        history.replaceState(null, "", url);
      } catch (e) { /* keep the old numbers; the button-less form still submits on Enter */ }
    };
    const later = () => { clearTimeout(timer); timer = setTimeout(run, 250); };
    f.addEventListener("input", later);
    f.addEventListener("change", later);
    f.addEventListener("submit", (e) => { e.preventDefault(); clearTimeout(timer); run(); });
  });
})();

// Kitchen review: count the included notes on the Preview button, and hide/show the notes.
(function () {
  const btn = document.querySelector("[data-review-preview]");
  if (btn) {
    const boxes = [...document.querySelectorAll('input[form="reviewform"]')];
    const update = () => {
      const n = boxes.filter((b) => b.checked).length;
      btn.textContent = n ? `Preview ${n} change${n === 1 ? "" : "s"} →` : "Include a note to preview";
      btn.disabled = !n;
    };
    boxes.forEach((b) => b.addEventListener("change", update));
    // the live servings swap replaces the ingredient notes; keep counting the new ones
    document.addEventListener("change", (e) => {
      if (e.target.matches('input[form="reviewform"]') && !boxes.includes(e.target)) {
        boxes.splice(0, boxes.length, ...document.querySelectorAll('input[form="reviewform"]'));
        update();
      }
    });
    update();
  }
  const tog = document.querySelector("[data-toggle-notes]");
  if (tog) {
    tog.hidden = false;
    tog.addEventListener("click", () => {
      const hidden = document.body.classList.toggle("notes-hidden");
      tog.textContent = hidden ? "Show notes" : "Hide notes";
    });
  }
})();

// Open the panel a link points at (e.g. /recipes/3#plan from quick find).
(function () {
  const open = () => {
    const el = location.hash && document.getElementById(location.hash.slice(1));
    if (el && el.tagName === "DETAILS") { el.open = true; el.scrollIntoView({ block: "center" }); }
  };
  open();
  window.addEventListener("hashchange", open);
})();

// "What can I cook?": suggestions follow what you type in the "I have" box.
(function () {
  const box = document.getElementById("pantrySuggest");
  const input = document.querySelector("#pantryForm .paddin");
  if (!box || !input) return;
  let vocab = [], have = [];
  try { vocab = JSON.parse(box.dataset.vocab || "[]"); have = JSON.parse(box.dataset.have || "[]"); } catch (e) { return; }
  const initial = box.innerHTML;
  const link = (v) => {
    const a = document.createElement("a");
    a.className = "pchip";
    a.href = "/pantry?add=" + encodeURIComponent(v);
    a.textContent = v;
    return a;
  };
  input.addEventListener("input", () => {
    const q = input.value.trim().toLowerCase();
    if (!q) { box.innerHTML = initial; return; }
    const starts = vocab.filter((v) => v.startsWith(q) && !have.includes(v));
    const inside = vocab.filter((v) => !v.startsWith(q) && v.includes(q) && !have.includes(v));
    const picks = starts.concat(inside).slice(0, 6);
    box.innerHTML = '<span class="plabel">Add</span>';
    picks.forEach((v) => box.appendChild(link(v)));
    if (!picks.length) box.insertAdjacentHTML("beforeend", '<span class="small muted">press Enter to add it anyway</span>');
  });
})();

// Quick find: press / (or Ctrl/⌘+K) on any page, type, ↑↓ to move, Enter to open, Shift+Enter for cook mode.
(function () {
  const trigger = document.querySelector("[data-quickfind]");
  if (!trigger) return;
  const csrf = () => document.getElementById("csrf")?.value || "";
  let root, input, list, foot, rows = [], sel = 0, timer, seq = 0, lastQ = null;

  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const hl = (text, q) => {
    let out = esc(text);
    q.toLowerCase().split(/\s+/).filter((w) => w.length > 1).forEach((w) => {
      const re = new RegExp("(" + esc(w).replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + ")(?![^<]*>)", "ig");
      out = out.replace(re, "<mark>$1</mark>");
    });
    return out;
  };

  function build() {
    root = document.createElement("div");
    root.className = "qf";
    root.hidden = true;
    root.innerHTML =
      '<div class="qf-scrim"></div><div class="qf-box" role="dialog" aria-label="Quick find">' +
      '<div class="qf-in"><span aria-hidden="true">⌕</span><input type="search" placeholder="Find a recipe, ingredient or tag…" autocomplete="off" aria-label="Search recipes"><span class="kbd">esc</span></div>' +
      '<div class="qf-list" role="listbox"></div><div class="qf-foot"></div></div>';
    document.body.appendChild(root);
    input = root.querySelector("input");
    list = root.querySelector(".qf-list");
    foot = root.querySelector(".qf-foot");
    root.querySelector(".qf-scrim").addEventListener("click", close);
    input.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(load, 120); });
    input.addEventListener("keydown", key);
  }

  function open() {
    if (!root) build();
    root.hidden = false;
    input.focus();
    input.select();
    if (lastQ === null) load();
  }
  function close() { if (root) root.hidden = true; }

  async function load() {
    const q = input.value.trim();
    const my = ++seq;
    let data;
    try {
      const res = await fetch("/search.json?q=" + encodeURIComponent(q), { headers: { "x-requested-with": "fetch" } });
      if (!res.ok) throw new Error(res.status);
      data = await res.json();
    } catch (e) { list.innerHTML = '<div class="qf-empty">Search isn\'t reachable right now.</div>'; return; }
    if (my !== seq) return;
    lastQ = q;
    render(data);
  }

  function render(data) {
    const q = data.q;
    let html = "";
    data.groups.forEach((g) => {
      html += '<div class="qf-grp">' + esc(g.label) + "</div>";
      g.items.forEach((it) => {
        html += '<a class="qf-row" href="' + esc(it.url) + '" data-cook="' + esc(it.cook_url) + '">' +
          (it.image ? '<img src="' + esc(it.image) + '" alt="">' : '<span class="ph">' + esc(it.title.slice(0, 1)) + "</span>") +
          '<span class="tx"><div class="t">' + hl(it.title, q) + '</div><div class="why">' + hl(it.why || "", q) + "</div></span>" +
          '<span class="qf-meta">' + it.meta.map(esc).join("<br>") + "</span></a>";
      });
    });
    if (q && !data.total) html += '<div class="qf-empty">No recipe mentions “' + esc(q) + "”.</div>";
    if (!q && !data.groups.length) html += '<div class="qf-empty">Type a recipe, an ingredient or a tag.</div>';
    if (data.actions.length) {
      html += '<div class="qf-grp">Do something</div>';
      data.actions.forEach((a) => {
        const text = a.html.map((p, i) => (i % 2 ? "<b>" + esc(p) + "</b>" : esc(p))).join("");
        html += '<a class="qf-row act" href="' + esc(a.url || "#") + '"' + (a.post ? ' data-post="' + esc(a.post) + '" data-text="' + esc(a.text) + '"' : "") +
          '><span class="ic">' + esc(a.icon) + '</span><span class="tx">' + text + "</span></a>";
      });
    }
    list.innerHTML = html;
    rows = [...list.querySelectorAll(".qf-row")];
    rows.forEach((r, i) => {
      r.addEventListener("mousemove", () => select(i));
      if (r.dataset.post) r.addEventListener("click", (e) => { e.preventDefault(); post(r); });
    });
    select(0);
    foot.innerHTML = '<span class="keys"><span class="kbd">↑</span> <span class="kbd">↓</span> move</span>' +
      '<span class="keys"><span class="kbd">⏎</span> open</span><span class="keys"><span class="kbd">⇧ ⏎</span> cook mode</span><span class="sp"></span>' +
      (q ? '<a href="/recipes?q=' + encodeURIComponent(q) + '">See all ' + data.total + " result" + (data.total === 1 ? "" : "s") + " →</a>" : '<a href="/pantry">What can I cook? →</a>');
  }

  function select(i) {
    if (!rows.length) return;
    sel = (i + rows.length) % rows.length;
    rows.forEach((r, j) => r.classList.toggle("on", j === sel));
    rows[sel].scrollIntoView({ block: "nearest" });
  }

  async function post(row) {
    const body = new FormData();
    body.append("text", row.dataset.text);
    body.append("csrf", csrf());
    try {
      const res = await fetch(row.dataset.post, { method: "POST", body, headers: { "x-csrf-token": csrf() } });
      if (!res.ok) throw new Error(res.status);
      row.querySelector(".tx").innerHTML = "Added <b>" + esc(row.dataset.text) + "</b> to the shopping list ✓";
    } catch (e) {
      row.querySelector(".tx").textContent = "Couldn't add it. Reload the page and try again.";
    }
  }

  function key(e) {
    if (e.key === "Escape") { e.preventDefault(); close(); }
    else if (e.key === "ArrowDown") { e.preventDefault(); select(sel + 1); }
    else if (e.key === "ArrowUp") { e.preventDefault(); select(sel - 1); }
    else if (e.key === "Enter") {
      e.preventDefault();
      const shift = e.shiftKey;
      if (lastQ !== input.value.trim()) {  // typed faster than the results came back
        clearTimeout(timer);
        load().then(() => { if (lastQ === input.value.trim()) go(shift); });
      } else go(shift);
    }
  }

  function go(shift) {
    const r = rows[sel];
    if (!r) { if (input.value.trim()) location.href = "/recipes?q=" + encodeURIComponent(input.value.trim()); return; }
    if (r.dataset.post) return post(r);
    location.href = shift && r.dataset.cook ? r.dataset.cook : r.getAttribute("href");
  }

  trigger.addEventListener("click", (e) => { if (e.metaKey || e.ctrlKey) return; e.preventDefault(); open(); });
  document.addEventListener("keydown", (e) => {
    const t = e.target;
    const typing = t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName));
    if ((e.key === "/" && !typing && !e.metaKey && !e.ctrlKey && !e.altKey) || ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k")) {
      e.preventDefault();
      open();
    } else if (e.key === "Escape" && root && !root.hidden) close();
  });
})();

// Planner "+ add": on wider screens open "Who's coming?" as a side drawer instead of a new page.
(function () {
  const opener = document.querySelectorAll("[data-drawer]");
  if (!opener.length) return;
  let scrim, box;
  const wide = () => window.matchMedia("(min-width: 760px)").matches;
  function close() {
    if (scrim) { scrim.remove(); box.remove(); scrim = box = null; }
    document.removeEventListener("keydown", onKey);
  }
  function onKey(e) { if (e.key === "Escape") close(); }
  async function load(url) {
    const u = new URL(url, location.href);
    u.searchParams.set("partial", "1");
    const res = await fetch(u, { headers: { "x-requested-with": "fetch" } });
    if (!res.ok) { location.href = url; return; }
    if (!box) {
      scrim = document.createElement("div"); scrim.className = "drawer-scrim";
      box = document.createElement("div"); box.className = "drawer"; box.setAttribute("role", "dialog");
      box.setAttribute("aria-label", "Add to the planner");
      document.body.append(scrim, box);
      scrim.addEventListener("click", close);
      document.addEventListener("keydown", onKey);
      box.addEventListener("click", (e) => {
        const a = e.target.closest("a");
        if (!a) return;
        if (a.hasAttribute("data-drawer-close")) { e.preventDefault(); close(); return; }
        if (a.getAttribute("href")?.startsWith("/planner/pick")) { e.preventDefault(); load(a.href); }
      });
      box.addEventListener("submit", (e) => {
        const f = e.target;
        if ((f.method || "get").toLowerCase() === "get" && f.getAttribute("action") === "/planner/pick") {
          e.preventDefault();
          load("/planner/pick?" + new URLSearchParams(new FormData(f)).toString());
        }
      });
      box.addEventListener("change", (e) => {
        const f = e.target.closest("form.pickwhen");
        if (f) load("/planner/pick?" + new URLSearchParams(new FormData(f)).toString());
      });
    }
    box.innerHTML = await res.text();
    box.querySelectorAll("[data-js-hide]").forEach((b) => (b.hidden = true));
    box.scrollTop = 0;
  }
  opener.forEach((a) => a.addEventListener("click", (e) => {
    if (!wide()) return;
    e.preventDefault();
    load(a.href);
  }));
})();
document.addEventListener("change", (e) => {
  const f = e.target.closest("form.pickwhen");
  if (f && !f.closest(".drawer")) f.submit();
});

// Photo in the recipe form (v1.16): paste from the clipboard, drop or choose a picture, then rotate, flip, straighten
// and crop it. The edit goes to the server as JSON in image_edit and is applied there (photos.py) in the same order:
// quarter turns clockwise, mirror, straighten (zoomed to cover the frame), crop as fractions of the result.
(function () {
  const fs = document.querySelector("[data-photo]");
  if (!fs) return;
  const q = (s) => fs.querySelector(s), qa = (s) => [...fs.querySelectorAll(s)];
  const form = fs.closest("form");
  const input = q("[data-photo-file]"), editField = q("[data-photo-edit]");
  const removeBox = q("[data-photo-remove] input");
  const existingField = form.querySelector('input[name="image_existing"]');
  const zone = q("[data-photo-zone]"), note = q("[data-photo-note]"), hint = q("[data-photo-hint]");
  const have = q("[data-photo-have]"), haveImg = q("[data-photo-have-img]");
  const editor = q("[data-photo-editor]"), statusEl = q("[data-photo-status]");
  const stage = q("[data-photo-stage]"), canvas = q("[data-photo-canvas]"), cropEl = q("[data-photo-crop]");
  const angleIn = q("[data-photo-angle]"), angleOut = q("[data-photo-angle-out]");
  const ctx = canvas.getContext("2d");
  const coarse = window.matchMedia("(pointer: coarse)").matches;
  const identity = () => ({ rot: 0, flip: false, angle: 0, crop: [0, 0, 1, 1] });

  let img = null;          // the original picture being edited
  let edit = identity();
  let shape = null;        // locked crop aspect (width / height) or null for free
  let dirty = false;       // send image_edit on save
  let removed = false;
  let L = { cw: 0, ch: 0, bw: 0, bh: 0 }; // canvas size in CSS px and picture size after quarter turns

  fs.classList.add("js-on");
  q(".ph-js").hidden = false;
  if (coarse) {
    zone.contentEditable = "true"; // a long-press here offers "Paste" on phones without clipboard access
    [...zone.children].forEach((c) => (c.contentEditable = "false"));
    zone.addEventListener("beforeinput", (e) => e.preventDefault());
  }

  function show(which) {
    const empty = which === "empty";
    zone.hidden = !empty; note.hidden = !empty;
    have.hidden = which !== "have";
    editor.hidden = which !== "editor";
    if (which === "editor") requestAnimationFrame(layout);
  }
  function say(msg) { hint.textContent = msg; hint.hidden = !msg; }

  const cover = (w, h, deg) => {
    const a = Math.abs(deg) * Math.PI / 180, c = Math.cos(a), s = Math.sin(a);
    return Math.max((w * c + h * s) / w, (w * s + h * c) / h);
  };

  function layout() {
    if (!img || editor.hidden) return;
    const iw = img.naturalWidth, ih = img.naturalHeight;
    const odd = edit.rot % 2 === 1;
    L.bw = odd ? ih : iw; L.bh = odd ? iw : ih;
    const box = stage.parentElement.getBoundingClientRect();
    const narrow = window.innerWidth < 760;
    const maxW = Math.max(200, narrow ? box.width : Math.min(600, box.width - 260));
    const maxH = narrow ? Math.max(300, Math.min(520, window.innerHeight * 0.6)) : 480;
    const d = Math.min(maxW / L.bw, maxH / L.bh);
    L.cw = Math.round(L.bw * d); L.ch = Math.round(L.bh * d); L.d = d;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(L.cw * dpr); canvas.height = Math.round(L.ch * dpr);
    canvas.style.width = L.cw + "px"; canvas.style.height = L.ch + "px";
    stage.style.width = L.cw + "px"; stage.style.height = L.ch + "px";
    draw();
  }

  function draw() {
    const dpr = window.devicePixelRatio || 1;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, L.cw, L.ch);
    ctx.save();
    ctx.translate(L.cw / 2, L.ch / 2);
    ctx.rotate(edit.angle * Math.PI / 180);
    const s = cover(L.bw, L.bh, edit.angle) * L.d;
    ctx.scale(s, s);
    if (edit.flip) ctx.scale(-1, 1);
    ctx.rotate(edit.rot * Math.PI / 2);
    ctx.imageSmoothingQuality = "high";
    ctx.drawImage(img, -img.naturalWidth / 2, -img.naturalHeight / 2);
    ctx.restore();
    const [x, y, w, h] = edit.crop;
    Object.assign(cropEl.style, { left: x * L.cw + "px", top: y * L.ch + "px", width: w * L.cw + "px", height: h * L.ch + "px" });
    angleIn.value = edit.angle;
    angleOut.textContent = (edit.angle > 0 ? "+" : edit.angle < 0 ? "−" : "") + Math.abs(edit.angle) + "°";
    qa("[data-shape]").forEach((b) => b.classList.toggle("on", b.dataset.shape === (shape ? String(shape.key) : "free")));
  }

  // Largest crop of aspect a (in picture pixels) around the current crop's centre.
  function fitShape(a) {
    const [x, y, w, h] = edit.crop;
    const cx = (x + w / 2) * L.bw, cy = (y + h / 2) * L.bh;
    let cw = L.bw, chh = cw / a;
    if (chh > L.bh) { chh = L.bh; cw = chh * a; }
    const left = Math.min(Math.max(cx - cw / 2, 0), L.bw - cw), top = Math.min(Math.max(cy - chh / 2, 0), L.bh - chh);
    edit.crop = [left / L.bw, top / L.bh, cw / L.bw, chh / L.bh];
  }

  function loadSrc(url, done) {
    const im = new Image();
    im.onload = () => { img = im; done && done(); };
    im.onerror = () => say("That picture couldn't be opened. Try another one.");
    im.src = url;
  }

  function takeFile(file, label) {
    if (!file || !/^image\//.test(file.type)) { say("That isn't a picture. Copy or choose an image file."); return; }
    if (input.files[0] !== file) {
      try {
        const dt = new DataTransfer();
        dt.items.add(file);
        input.files = dt.files;
      } catch (e) {
        say("This browser can't take pasted pictures here. Use “choose a file” instead.");
        return;
      }
    }
    say("");
    removed = false;
    if (removeBox) removeBox.checked = false;
    const url = URL.createObjectURL(file);
    loadSrc(url, () => {
      edit = identity(); shape = null; dirty = true;
      statusEl.innerHTML = "";
      const b = document.createElement("b"); b.textContent = label;
      statusEl.append(b, ` · ${img.naturalWidth} × ${img.naturalHeight} px`);
      show("editor");
    });
  }

  // Start: the saved photo (with its last edit), or the empty paste box.
  if (fs.dataset.current) {
    haveImg.src = fs.dataset.current;
    show("have");
  } else show("empty");

  q("[data-photo-open]").addEventListener("click", () => {
    loadSrc(fs.dataset.src, () => {
      edit = identity(); shape = null;
      try { if (fs.dataset.edit) Object.assign(edit, JSON.parse(fs.dataset.edit)); } catch (e) { /* start fresh */ }
      dirty = false;
      statusEl.innerHTML = "<b>Current photo</b>" + (fs.dataset.edit ? " · showing the original with your last crop" : "");
      show("editor");
    });
  });

  // Paste anywhere on the page. Text pasted into a text field stays text.
  document.addEventListener("paste", (e) => {
    const cd = e.clipboardData;
    if (!cd) return;
    const file = [...cd.files].find((f) => /^image\//.test(f.type)) ||
      [...cd.items].filter((i) => i.kind === "file" && /^image\//.test(i.type)).map((i) => i.getAsFile()).find(Boolean);
    const t = e.target;
    const inZone = zone.contains(t);
    const textField = !inZone && t.closest && t.closest("input, textarea, [contenteditable=true]");
    if (!file) {
      if (inZone) { e.preventDefault(); say("There's no picture on the clipboard. Copy a photo first."); }
      return;
    }
    if (textField && cd.types.includes("text/plain")) return;
    e.preventDefault();
    takeFile(file, "Pasted from clipboard");
  });

  // Phones: read the clipboard on a tap, where the browser allows it.
  q("[data-photo-paste]").addEventListener("click", async () => {
    if (!navigator.clipboard || !navigator.clipboard.read) {
      say("This browser doesn't let the page read the clipboard. Long-press inside this box and choose Paste.");
      zone.focus();
      return;
    }
    try {
      for (const item of await navigator.clipboard.read()) {
        const type = item.types.find((t) => /^image\//.test(t));
        if (type) {
          const blob = await item.getType(type);
          takeFile(new File([blob], "pasted." + (type.split("/")[1] || "png"), { type }), "Pasted from clipboard");
          return;
        }
      }
      say("There's no picture on the clipboard. Copy a photo first.");
    } catch (e) {
      say("The clipboard couldn't be read. Long-press inside this box and choose Paste.");
      zone.focus();
    }
  });

  qa("[data-photo-choose]").forEach((b) => b.addEventListener("click", () => input.click()));
  input.addEventListener("change", () => { if (input.files[0]) takeFile(input.files[0], "Chosen: " + input.files[0].name); });
  const camera = Object.assign(document.createElement("input"), { type: "file", accept: "image/*", hidden: true });
  camera.setAttribute("capture", "environment");
  fs.appendChild(camera);
  q("[data-photo-camera]").addEventListener("click", () => camera.click());
  camera.addEventListener("change", () => { if (camera.files[0]) takeFile(camera.files[0], "New photo"); camera.value = ""; });

  fs.addEventListener("dragover", (e) => { e.preventDefault(); zone.classList.add("over"); });
  fs.addEventListener("dragleave", () => zone.classList.remove("over"));
  fs.addEventListener("drop", (e) => {
    e.preventDefault(); zone.classList.remove("over");
    const f = [...(e.dataTransfer?.files || [])].find((x) => /^image\//.test(x.type));
    if (f) takeFile(f, "Dropped: " + f.name); else say("That isn't a picture.");
  });

  qa("[data-photo-drop]").forEach((b) => b.addEventListener("click", () => {
    input.value = ""; img = null; dirty = false; removed = true;
    if (removeBox) removeBox.checked = true;
    if (existingField) existingField.disabled = true;
    show("empty");
  }));

  // Tools
  qa("[data-photo-rot]").forEach((b) => b.addEventListener("click", () => {
    edit.rot = (edit.rot + Number(b.dataset.photoRot) + 4) % 4;
    edit.crop = [0, 0, 1, 1]; dirty = true;
    layout();
    if (shape) { fitShape(shape.a); draw(); }
  }));
  q("[data-photo-flip]").addEventListener("click", () => {
    edit.flip = !edit.flip;
    const [x, y, w, h] = edit.crop;
    edit.crop = [1 - x - w, y, w, h]; dirty = true; draw();
  });
  angleIn.addEventListener("input", () => { edit.angle = Number(angleIn.value); dirty = true; draw(); });
  qa("[data-shape]").forEach((b) => b.addEventListener("click", () => {
    shape = b.dataset.shape === "free" ? null : { key: b.dataset.shape, a: Number(b.dataset.shape) };
    if (shape) { fitShape(shape.a); dirty = true; }
    draw();
  }));
  q("[data-photo-reset]").addEventListener("click", () => { edit = identity(); shape = null; dirty = true; layout(); });
  window.addEventListener("resize", layout);

  // Dragging the crop frame and its handles
  let drag = null;
  cropEl.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    const [x, y, w, h] = edit.crop;
    drag = { h: e.target.dataset.h || "move", px: e.clientX, py: e.clientY,
      l: x * L.cw, t: y * L.ch, r: (x + w) * L.cw, b: (y + h) * L.ch };
    cropEl.setPointerCapture(e.pointerId);
  });
  cropEl.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const dx = e.clientX - drag.px, dy = e.clientY - drag.py, W = L.cw, H = L.ch, M = 28;
    let { l, t, r, b } = drag;
    const h = drag.h;
    if (h === "move") {
      const w = r - l, hh = b - t;
      l = Math.min(Math.max(l + dx, 0), W - w); t = Math.min(Math.max(t + dy, 0), H - hh);
      r = l + w; b = t + hh;
    } else if (!shape) {
      if (h.includes("n")) t = Math.min(Math.max(t + dy, 0), b - M);
      if (h.includes("s")) b = Math.max(Math.min(b + dy, H), t + M);
      if (h.includes("w")) l = Math.min(Math.max(l + dx, 0), r - M);
      if (h.includes("e")) r = Math.max(Math.min(r + dx, W), l + M);
    } else {
      const a = shape.a, cx = (l + r) / 2, cy = (t + b) / 2;
      const clamp = (v, max) => Math.max(Math.min(v, max), Math.min(M, max));
      if (h.length === 2) {
        const ax = h.includes("w") ? r : l, ay = h.includes("n") ? b : t;
        const room = Math.min(h.includes("w") ? ax : W - ax, (h.includes("n") ? ay : H - ay) * a);
        const w = clamp(h.includes("w") ? r - (l + dx) : (r + dx) - l, room), hh = w / a;
        l = h.includes("w") ? ax - w : ax; r = l + w;
        t = h.includes("n") ? ay - hh : ay; b = t + hh;
      } else if (h === "e" || h === "w") {
        const room = Math.min(h === "w" ? r : W - l, 2 * Math.min(cy, H - cy) * a);
        const w = clamp(h === "w" ? r - (l + dx) : (r + dx) - l, room), hh = w / a;
        if (h === "w") l = r - w; else r = l + w;
        t = cy - hh / 2; b = cy + hh / 2;
      } else {
        const room = Math.min(h === "n" ? b : H - t, 2 * Math.min(cx, W - cx) / a);
        const hh = clamp(h === "n" ? b - (t + dy) : (b + dy) - t, room), w = hh * a;
        if (h === "n") t = b - hh; else b = t + hh;
        l = cx - w / 2; r = cx + w / 2;
      }
    }
    edit.crop = [l / W, t / H, (r - l) / W, (b - t) / H];
    dirty = true;
    draw();
  });
  const end = () => (drag = null);
  cropEl.addEventListener("pointerup", end);
  cropEl.addEventListener("pointercancel", end);

  form.addEventListener("submit", () => {
    editField.value = !removed && img && dirty ? JSON.stringify({
      rot: edit.rot, flip: edit.flip, angle: edit.angle, crop: edit.crop.map((v) => Math.round(v * 1e5) / 1e5),
    }) : "";
  });
})();

// Bake log (v1.18): show the chosen crumb photo, take a pasted one, and ask before deleting a bake.
(() => {
  const drop = document.querySelector("[data-bake-photo]");
  if (drop) {
    const input = drop.querySelector("input[type=file]");
    const preview = drop.querySelector("img");
    const show = (file) => {
      if (!file) return;
      preview.src = URL.createObjectURL(file);
      preview.hidden = false;
      drop.classList.add("has");
    };
    if (preview.getAttribute("src")) drop.classList.add("has");
    input.addEventListener("change", () => show(input.files[0]));
    document.addEventListener("paste", (e) => {
      const cd = e.clipboardData;
      const file = cd && [...cd.files].find((f) => /^image\//.test(f.type));
      if (!file || !window.DataTransfer) return;
      e.preventDefault();
      const dt = new DataTransfer();
      dt.items.add(file);
      input.files = dt.files;
      show(file);
    });
  }
  document.querySelectorAll("form[data-confirm]").forEach((f) =>
    f.addEventListener("submit", (e) => { if (!window.confirm(f.dataset.confirm)) e.preventDefault(); }));
})();
