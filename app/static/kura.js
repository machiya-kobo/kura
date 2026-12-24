// Kura's own script, after the shared machiya.js (settings, the Rooms menu, "/" for the search field, the update
// toast). Loaded as a module, so old browsers never run it; every page works without it.
document.body.classList.add("js");

const $ = (sel, root = document) => root.querySelector(sel);
const main = $("main");

function stored(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch (e) { return fallback; }
}
function store(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch (e) { /* private mode */ }
}
function banner(cls, html) {
  const el = document.createElement("div");
  el.className = "banner " + cls;
  el.innerHTML = html;
  (main || document.body).prepend(el);
  return el;
}

// -- Escape leaves a field ("/" to reach the search field is machiya.js's) -----
document.addEventListener("keydown", (k) => {
  const t = k.target;
  if (k.key === "Escape" && t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA")) t.blur();
});

// -- Reading → Obsidian Vault (/settings, per device): "Edit in Obsidian" on every note -------------
function obsidianLinks(root = document) {
  const device = String(stored("kuraSettings", {}).obsidianVault || "").trim();
  if (!device) return;                                   // Obsidian isn't set up on this device
  for (const art of root.querySelectorAll("article.note[data-path]")) {
    const meta = art.querySelector(".nmeta");
    if (!meta || meta.querySelector("a.obsidian")) continue;
    const a = document.createElement("a");
    a.className = "chip link obsidian";
    // the default vault is the one named in Settings; a work vault carries its own Obsidian name (data-obsidian)
    a.href = "obsidian://open?vault=" + encodeURIComponent(art.dataset.obsidian || device) + "&file=" +
      encodeURIComponent(art.dataset.path.replace(/\.md$/, ""));
    a.textContent = "Edit in Obsidian";
    const br = meta.querySelector("br");
    meta.insertBefore(document.createTextNode(" "), br);
    meta.insertBefore(a, br);
  }
}
obsidianLinks();

// -- PWA: service worker, offline copy, install hint ----------------------
if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(() => { /* http on the LAN, or blocked */ });
}
if (document.body.dataset.offline !== undefined) {
  const at = Date.parse(document.body.dataset.offline || "");
  let when = "";
  if (!isNaN(at)) {
    const mins = Math.max(1, Math.round((Date.now() - at) / 60000));
    when = mins < 60 ? mins + " min ago" : mins < 1440 ? Math.round(mins / 60) + " h ago" : Math.round(mins / 1440) + " d ago";
  }
  banner("offline", "<span><b>Offline.</b> Showing a saved copy" + (when ? " from " + when : "") + ".</span>");
}
const ios = /iPhone|iPad|iPod/.test(navigator.userAgent);
const standalone = navigator.standalone === true || matchMedia("(display-mode: standalone)").matches;
// Installed apps have no browser chrome: give inner pages a back control.
const roots = ["/", "/recent", "/search", "/t/"];      // the tab bar's pages
if (standalone && history.length > 1 && !roots.includes(location.pathname)) {
  const back = document.createElement("button");
  back.className = "back";
  back.type = "button";
  back.setAttribute("aria-label", "Back");
  back.textContent = "\u2039";
  back.addEventListener("click", () => history.back());
  $(".topbar")?.prepend(back);
}
if (ios && !standalone && !stored("app.hint", false)) {
  const el = banner("hint", "<span>Install this as an app: tap <b>Share</b>, then <b>Add to Home Screen</b>.</span>"
    + '<button type="button" aria-label="Dismiss">&times;</button>');
  $("button", el).addEventListener("click", () => { store("app.hint", true); el.remove(); });
}

// -- the vault menu (a <details>) closes on Escape or a click outside --------------------------------
document.addEventListener("click", (ev) => {
  for (const d of document.querySelectorAll("details.vaults[open]")) if (!d.contains(ev.target)) d.open = false;
});
document.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape") for (const d of document.querySelectorAll("details.vaults[open]")) d.open = false;
});

// Mermaid diagrams in notes (Obsidian's ```mermaid blocks, which python-markdown renders as
// <pre><code class="language-mermaid">). The vendored library (static/mermaid.min.js, ~5.5 MB, MIT) is fetched only
// on a page that has a diagram, and cached for a year (bump MERMAID_V with the file). Colours follow the page theme
// (Tokyo Night / Day). securityLevel "strict": no scripts or click handlers from note text. A diagram that fails to
// render keeps its source visible.
const MERMAID_V = "12.0.0";
let mermaidN = 0, mermaidLoad = null;
function mermaidDiagrams(root = document) {
  const blocks = [...root.querySelectorAll("pre > code.language-mermaid")];
  if (!blocks.length) return;
  const body = document.body.classList;
  const dark = body.contains("theme-night") ||
    (!body.contains("theme-day") && window.matchMedia("(prefers-color-scheme: dark)").matches);
  const vars = dark
    ? {background: "#1a1b26", primaryColor: "#24283b", primaryTextColor: "#c0caf5", primaryBorderColor: "#7aa2f7",
       secondaryColor: "#1f2335", tertiaryColor: "#16161e", lineColor: "#7aa2f7", textColor: "#c0caf5",
       clusterBkg: "#1f2335", clusterBorder: "#3b4261", edgeLabelBackground: "#1f2335", noteBkgColor: "#292e42",
       noteTextColor: "#c0caf5", actorBkg: "#24283b", actorBorder: "#7aa2f7", actorTextColor: "#c0caf5",
       signalColor: "#c0caf5", signalTextColor: "#c0caf5"}
    : {background: "#e1e2e7", primaryColor: "#e9e9ed", primaryTextColor: "#343b58", primaryBorderColor: "#2e7de9",
       secondaryColor: "#d5d8e4", tertiaryColor: "#eef0f5", lineColor: "#2e7de9", textColor: "#343b58",
       clusterBkg: "#eef0f5", clusterBorder: "#c4c8da", edgeLabelBackground: "#eef0f5", noteBkgColor: "#d5d8e4",
       noteTextColor: "#343b58", actorBkg: "#e9e9ed", actorBorder: "#2e7de9", actorTextColor: "#343b58",
       signalColor: "#343b58", signalTextColor: "#343b58"};
  mermaidLoad = mermaidLoad || new Promise((ok) => {      // the library loads once per page
    const s = document.createElement("script");
    s.src = "/static/mermaid.min.js?v=" + MERMAID_V;
    s.onload = () => {
      window.mermaid.initialize({startOnLoad: false, securityLevel: "strict", theme: "base", themeVariables: vars,
                                 fontFamily: "inherit", flowchart: {htmlLabels: true, useMaxWidth: true}});
      ok(window.mermaid);
    };
    document.head.appendChild(s);
  });
  mermaidLoad.then(async (mm) => {
    for (const code of blocks) {
      const n = ++mermaidN;
      const pre = code.parentElement;
      try {
        const {svg} = await mm.render("mmd-" + n, code.textContent);
        const div = document.createElement("div");
        div.className = "mermaid-diagram";
        div.innerHTML = svg;
        div.tabIndex = 0;                                                      // Enter or a click opens it full size
        div.setAttribute("role", "button");
        div.setAttribute("aria-label", "Open the diagram full size");
        div.title = "Open full size";
        pre.replaceWith(div);
      } catch (err) {
        pre.title = "Couldn't draw this diagram";
        console.warn("mermaid:", err);
        document.querySelectorAll("#dmmd-" + n).forEach((x) => x.remove());   // mermaid's error box
      }
    }
    fitDiagrams();
  });
}

// A diagram is drawn to fit its box, but never below 60% of its own size (kura.css, from --mmd-w); past that it scrolls
// sideways. On a note page wider than a phone, a diagram wider than the reading column takes the window's width, from
// gutter to gutter, and sits centred in it; one that fits the column stays as it is. The preview pane keeps diagrams in
// its own column.
function fitDiagrams() {
  const bs = getComputedStyle(document.body);
  const left = parseFloat(bs.paddingLeft) || 0, right = parseFloat(bs.paddingRight) || 0;
  const wide = matchMedia("(min-width: 761px)").matches;
  for (const div of document.querySelectorAll(".mermaid-diagram")) {
    const w = div.querySelector("svg")?.viewBox.baseVal?.width || 0;
    div.style.setProperty("--mmd-w", w + "px");
    div.classList.remove("wide");
    div.style.width = div.style.marginLeft = "";
    if (!wide || !w || div.closest(".kpreview") || w <= div.clientWidth + 1) continue;
    div.classList.add("wide");
    div.style.marginLeft = (left - div.getBoundingClientRect().left) + "px";
    div.style.width = (document.documentElement.clientWidth - left - right) + "px";
  }
}
let fitting = 0;
addEventListener("resize", () => {
  cancelAnimationFrame(fitting);
  fitting = requestAnimationFrame(fitDiagrams);
});
mermaidDiagrams();

// A click, a tap or Enter on a diagram opens it full size in a dialog over the page: the drawing at its own size, scrolled
// with the wheel, a finger, the arrow keys or by dragging; Esc, ✕ or a click outside it closes it. The copy gets its own
// ids (mermaid's <style> and arrowheads refer to the drawing by id), so the page never has two elements with one id.
(function diagramViewer() {
  let dialog = null, stage = null, opener = null, drag = null;
  function build() {
    dialog = document.createElement("dialog");
    dialog.className = "mermaid-full";
    dialog.setAttribute("aria-label", "Diagram");
    const close = document.createElement("button");
    close.type = "button";
    close.className = "mmd-close";
    close.setAttribute("aria-label", "Close");
    close.textContent = "✕";
    close.addEventListener("click", () => dialog.close());
    stage = document.createElement("div");
    stage.className = "mmd-stage";
    stage.tabIndex = 0;                                                    // the arrow keys scroll it
    dialog.append(close, stage);
    dialog.addEventListener("click", (ev) => {
      if (drag && drag.moved) return;                                     // the end of a drag, not a click
      if (ev.target === dialog || ev.target === stage) dialog.close();    // the backdrop, or the space around the drawing
    });
    dialog.addEventListener("close", () => {
      stage.replaceChildren();
      if (opener && opener.isConnected) opener.focus();
      opener = null;
    });
    stage.addEventListener("pointerdown", (ev) => {                       // a mouse drags the drawing around
      if (ev.pointerType !== "mouse" || ev.button !== 0) return;
      drag = {x: ev.clientX, y: ev.clientY, left: stage.scrollLeft, top: stage.scrollTop, moved: false};
    });
    stage.addEventListener("pointermove", (ev) => {
      if (!drag) return;
      const dx = ev.clientX - drag.x, dy = ev.clientY - drag.y;
      if (!drag.moved && Math.abs(dx) + Math.abs(dy) < 5) return;
      if (!drag.moved) { drag.moved = true; stage.classList.add("dragging"); stage.setPointerCapture(ev.pointerId); }
      stage.scrollLeft = drag.left - dx;
      stage.scrollTop = drag.top - dy;
    });
    const stop = () => { stage.classList.remove("dragging"); setTimeout(() => { drag = null; }); };
    stage.addEventListener("pointerup", stop);
    stage.addEventListener("pointercancel", stop);
    document.body.append(dialog);
  }
  function open(div) {
    const svg = div.querySelector("svg");
    if (!svg) return;
    if (!dialog) build();
    const id = svg.id;
    const copy = id ? svg.outerHTML.replace(new RegExp(id + "(?![0-9])", "g"), id + "-full") : svg.outerHTML;
    stage.innerHTML = copy;                                               // mermaid's own (strict) output, as on the page
    const big = stage.querySelector("svg"), box = big.viewBox.baseVal;
    if (box && box.width) {
      big.setAttribute("width", box.width);
      big.setAttribute("height", box.height);
    }
    big.style.maxWidth = "none";
    opener = div;
    dialog.showModal();
    stage.scrollTo(0, 0);
    stage.focus({preventScroll: true});
  }
  document.addEventListener("click", (ev) => {
    const div = ev.target.closest(".mermaid-diagram");
    if (!div || ev.target.closest("a") || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey || ev.button !== 0) return;
    if (String(getSelection() || "")) return;                            // selecting a label's text
    open(div);
  });
  document.addEventListener("keydown", (ev) => {
    const div = ev.target.closest?.(".mermaid-diagram");
    if (!div || ev.target !== div || (ev.key !== "Enter" && ev.key !== " ")) return;
    ev.preventDefault();
    open(div);
  });
})();

// kura's reader: on wide screens a note link in the list (or inside the preview) loads that note into the preview
// pane instead of leaving the page; "Open" (or a modifier click) opens it fully. Each note opened that way is a step in
// the browser's history (0.21.3): ?p=<slug> names it for the server, history.state.kura is {id, note: the note's address,
// "" for the empty pane}, and how far each step was scrolled is in sessionStorage, by id: a page on its way out can still
// write there, but no longer to its step.
const previewSteps = (function kuraPreview() {
  const KEEP = 20;                                     // notes kept on this page, so Back needs no network
  const kept = new Map();                              // note address -> the pane's nodes, diagrams drawn and all
  const places = new Map();                            // step id -> [the pane's, the list's scroll place]
  const results = !!document.querySelector(".live-main");   // the search page: a new search takes the last one's place
  let shown = null;                                    // {id, note, chosen} of the step in the pane
  let loading = "", seq = 0;                           // the note on its way, and which request it is: the last one wins
  let listKey = "", listTitle = "";                    // the list this page shows (its address without ?p=), and its title
  let reloads = false;                                 // machiya.js reloads on Back once a live search is a step
  let settle = null;
  try { for (const [k, v] of JSON.parse(sessionStorage.getItem("kura.places")) || []) places.set(k, v); } catch (e) { /* none */ }

  const paneNow = () => document.querySelector(".kpreview");       // looked up each time: live results swap <main>
  const visible = (pane) => getComputedStyle(pane).display !== "none";     // hidden on tablets and phones
  const drawn = (pane) => pane.querySelector(".kopen")?.getAttribute("href") || "";
  const keyOf = (href = location.href) => { const u = new URL(href); u.searchParams.delete("p"); return u.pathname + "?" + u.searchParams; };
  const parse = (href) => href.match(/^((?:\/v\/[a-z0-9-]+)?)\/n\/([^#]*)/);     // "/n/<slug>" or "/v/<vault>/n/<slug>"
  const plain = (href) => { try { return decodeURIComponent(href.split("#")[0]); } catch (e) { return href; } };
  const same = (a, b) => plain(a) === plain(b);
  const newId = () => Date.now().toString(36) + Math.random().toString(36).slice(2, 7);

  function select(note) {
    const rows = [...document.querySelectorAll(".klist a.kn")];
    for (const a of rows) a.classList.toggle("sel", !!note && same(a.getAttribute("href"), note));
    return rows.find((a) => a.classList.contains("sel"));
  }
  function keep(note, pane) {
    kept.delete(note);
    kept.set(note, [...pane.childNodes]);
    if (kept.size > KEEP) kept.delete(kept.keys().next().value);
  }

  // A note can grow after it's shown (a diagram, an image), so a place further down than it reaches yet is tried again
  // each time it does, until it fits or the reader moves.
  function unsettle() { settle?.watch.disconnect(); settle = null; }
  function place(pane, top) {
    unsettle();
    pane.scrollTop = top;
    if (pane.scrollTop >= top - 1) return;
    const watch = new ResizeObserver(() => {
      pane.scrollTop = top;
      if (pane.scrollTop >= top - 1) unsettle();
    });
    settle = { watch, top };
    for (const el of pane.children) watch.observe(el);
  }
  for (const type of ["wheel", "touchstart", "pointerdown", "keydown"]) document.addEventListener(type, unsettle, { capture: true, passive: true });
  const paneTop = (pane) => Math.round(settle ? settle.top : pane.scrollTop);

  function remember() {                                // where the step in the pane is scrolled to
    const pane = paneNow();
    if (!pane || !shown) return;
    places.delete(shown.id);
    places.set(shown.id, [paneTop(pane), Math.round(document.querySelector(".klist")?.scrollTop || 0)]);
    if (places.size > 200) places.delete(places.keys().next().value);
  }
  document.addEventListener("scroll", (ev) => {        // as it happens: live results replace the pane without a word
    if (ev.target.matches?.(".kpreview, .klist")) remember();
  }, { capture: true, passive: true });
  window.addEventListener("pagehide", () => {
    remember();
    try { sessionStorage.setItem("kura.places", JSON.stringify([...places])); } catch (e) { /* full, or not allowed */ }
  });

  function show(pane, step, nodes, top) {
    if (nodes) {
      pane.replaceChildren(...nodes);
      mermaidDiagrams(pane);
      obsidianLinks(pane);
    }
    keep(step.note, pane);
    shown = step;
    place(pane, top);
    document.title = (step.chosen && visible(pane) && pane.querySelector(".kphead")?.dataset.title) || listTitle;
  }
  async function load(note) {                          // the pane's nodes for a note, or null when a later one took over
    const my = ++seq, m = parse(note);
    loading = note;
    paneNow()?.classList.add("loading");
    try {
      const res = await fetch(m[1] + "/preview/" + m[2]);
      if (!res.ok) throw new Error(res.status);
      const html = await res.text();
      if (my !== seq) return null;
      const t = document.createElement("template");
      t.innerHTML = html;
      return [...document.importNode(t.content, true).childNodes];
    } catch (err) {
      if (my !== seq) return null;
      throw err;
    } finally {
      if (my === seq) idle();
    }
  }
  function idle() { loading = ""; paneNow()?.classList.remove("loading"); }
  function cancel() { seq++; idle(); }

  // The page as the server drew it, at the start and after live results: it becomes the step the browser is on. A note
  // the server couldn't tell from the address (?p= in a search of every vault) is loaded from the step.
  async function adopt() {
    cancel();
    unsettle();
    listKey = keyOf();
    listTitle = document.title;
    const pane = paneNow();
    if (!pane) { shown = null; return; }
    const was = history.state?.kura, chosen = new URL(location.href).searchParams.has("p");
    const step = { id: was?.id || newId(), note: drawn(pane), chosen };
    const [top, listTop] = places.get(step.id) || [0, 0], list = document.querySelector(".klist");
    if (list && listTop) list.scrollTop = listTop;
    if (was && chosen && was.note && !same(was.note, step.note)) {
      shown = null;
      select(was.note);
      try {
        const nodes = await load(was.note);
        if (nodes) show(pane, { ...step, note: was.note }, nodes, top);
        return;
      } catch (err) { select(step.note); }             // gone or offline: what the server drew
    }
    history.replaceState({ ...history.state, kura: { id: step.id, note: step.note } }, "");
    show(pane, step, null, was && same(was.note, step.note) ? top : 0);
  }

  document.addEventListener("click", async (ev) => {
    const pane = paneNow();
    if (!pane) return;
    const a = ev.target.closest(".klist a.kn, .kpreview .nbody a[href*='/n/'], .kpreview .gsec a[href*='/n/']");
    if (!a || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey || ev.button !== 0) return;
    if (!visible(pane)) return;                                      // open it normally
    const href = a.getAttribute("href");
    if (!parse(href)) return;                                        // not a note link (https://x/n/y): open it normally
    ev.preventDefault();
    if (loading && same(href, loading)) return;                      // tapped twice
    const here = shown && same(href, shown.note) && history.state?.kura?.id === shown.id;     // not while Back is loading
    if (here && shown.chosen) {                                      // already open: no step, and nothing else on its way
      cancel();
      select(shown.note);
      return;
    }
    select(href);
    let nodes = null;
    if (here) cancel();
    else {
      try {
        nodes = await load(href);
      } catch (err) {
        location.href = href;                                        // offline or gone: open it the plain way
        return;
      }
      if (!nodes) return;
    }
    const u = new URL(location.href);
    u.searchParams.set("p", decodeURIComponent(parse(href)[2]));
    if (here) {                                                      // the list's first note, now asked for: only the address is new
      history.replaceState(history.state, "", u);
      show(pane, { ...shown, chosen: true }, null, paneTop(pane));
      return;
    }
    remember();
    const step = { id: newId(), note: href, chosen: true };
    history.pushState({ kura: { id: step.id, note: href } }, "", u);
    show(pane, step, nodes, 0);
  });

  // Back and Forward. The browser is on the new step already; the pane still holds the old one.
  async function follow() {
    if (reloads) return;
    const pane = paneNow();
    if (!pane) return;
    if (keyOf() !== listKey) { location.reload(); return; }          // another search's results: the server draws them
    remember();
    const to = history.state?.kura;
    if (!to) {                                                       // a jump within the note (#…): the same note, a new step
      if (!shown) return;
      cancel();
      shown = { ...shown, id: newId() };
      history.replaceState({ ...history.state, kura: { id: shown.id, note: shown.note } }, "");
      return;
    }
    const step = { id: to.id, note: to.note, chosen: new URL(location.href).searchParams.has("p") };
    const top = places.get(to.id)?.[0] || 0;
    select(to.note)?.scrollIntoView({ block: "nearest" });
    if (shown && same(shown.note, to.note)) { cancel(); show(pane, step, null, top); return; }
    if (kept.has(to.note)) { cancel(); show(pane, step, kept.get(to.note), top); return; }
    if (!to.note) { location.reload(); return; }                     // the empty pane, after a reload further on
    try {
      const nodes = await load(to.note);
      if (nodes) show(pane, step, nodes, top);
    } catch (err) {                                                  // offline or gone: its own page, in this step's place
      if (visible(pane)) location.replace(to.note);
    }
  }
  window.addEventListener("popstate", follow);
  window.addEventListener("pageshow", (ev) => {        // back from another page, which can land on another step than the one left
    if (ev.persisted && shown && history.state?.kura?.id !== shown.id) follow();
  });

  // Back pressed again while a page was still loading: the browser is on another step than the one the server drew.
  // Loaded once more, and only once, should an address never match.
  const from = performance.getEntriesByType("navigation")[0]?.name || "";
  let again = false;
  try {
    again = !!from && keyOf(from) !== keyOf() && sessionStorage.getItem("kura.again") !== location.href;
    if (again) sessionStorage.setItem("kura.again", location.href); else sessionStorage.removeItem("kura.again");
  } catch (e) { again = false; }
  if (again) location.reload(); else adopt();
  return {
    swapped() {                                        // live results took <main>'s place, or the page came back
      if (!results && history.state?.live) reloads = true;
      adopt();
    },
  };
})();

// The search pill shows results as you type by swapping <main> for the search page's (machiya.js). Whatever the page was
// before, the results need the reader's layout (the search page names its classes in .live-main), and what this script
// set up on <main> (Edit in Obsidian, diagrams) has to run again on the new content, or on the page put back when the
// field is cleared. The preview pane's steps start again from what is shown.
(function liveResults() {
  if (!main) return;
  const own = main.className;
  new MutationObserver((changes) => {
    const m = main.querySelector(":scope > .live-main");
    const busy = main.classList.contains("live-loading");
    main.className = m ? m.dataset.class : own;
    if (busy) main.classList.add("live-loading");
    obsidianLinks(main);
    mermaidDiagrams(main);
    if (changes.some((c) => c.addedNodes.length && c.removedNodes.length)) previewSteps.swapped();   // not a banner's come and go
  }).observe(main, { childList: true });
})();
