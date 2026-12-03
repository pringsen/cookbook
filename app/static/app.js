// Small progressive enhancements. Everything works without JavaScript too.
(function () {
  const csrf = () => document.getElementById("csrf")?.value || "";

  // Print button
  document.querySelectorAll("[data-print]").forEach((b) => b.addEventListener("click", () => window.print()));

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
