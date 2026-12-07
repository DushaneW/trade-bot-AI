// Quorum dashboard. Plain modules, no build step: it ships inside the Python package.

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const CHAIR = "__chair__";

const local = {
  get(k, d) { try { const v = localStorage.getItem(`quorum.${k}`); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem(`quorum.${k}`, JSON.stringify(v)); } catch { /* storage unavailable */ } },
};

// ------------------------------------------------------------------ formatting

const fmt = {
  money: (v) => (v ?? 0).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }),
  signed: (v) => `${v >= 0 ? "+" : "−"}${fmt.money(Math.abs(v))}`,
  pct: (v) => `${v >= 0 ? "+" : "−"}${Math.abs(v * 100).toFixed(2)}%`,
  price: (v) => (v == null ? "n/a" : v.toLocaleString("en-US", { maximumFractionDigits: v >= 1000 ? 2 : v >= 1 ? 4 : 6 })),
  qty: (v) => (Math.abs(v) >= 1 ? v.toFixed(3) : v.toPrecision(3)),
  clock: (ts) => new Date(ts).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" }),
  day: (ts) => {
    const d = new Date(ts), now = new Date();
    const y = new Date(now); y.setDate(now.getDate() - 1);
    const label = d.toDateString() === now.toDateString() ? "Today" : d.toDateString() === y.toDateString() ? "Yesterday"
      : d.toLocaleDateString("en-GB", { day: "numeric", month: "short" });
    return `${label} ${fmt.clock(ts)}`;
  },
  ms: (v) => (v == null ? "" : v < 1 ? `${v.toFixed(2)} ms` : v < 1000 ? `${Math.round(v)} ms` : `${(v / 1000).toFixed(1)} s`),
  dir: (d) => `${d >= 0 ? "+" : "−"}${Math.abs(d).toFixed(2)}`,
  tone: (v) => (v > 0 ? "up" : v < 0 ? "down" : ""),
};
const sym = (key) => key.split(":").slice(1).join(":");

function rich(text) {
  const lines = esc(text).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").split(/\n+/).map((l) => l.trim()).filter(Boolean);
  let out = "", list = [];
  const flush = () => { if (list.length) { out += `<ol>${list.map((l) => `<li>${l}</li>`).join("")}</ol>`; list = []; } };
  for (const l of lines) {
    const m = /^\d+[.)]\s+(.*)$/.exec(l) || /^[-•]\s+(.*)$/.exec(l);
    if (m) list.push(m[1]); else { flush(); out += `<p>${l}</p>`; }
  }
  flush();
  return out;
}

// ------------------------------------------------------------------ api

async function api(path, { method = "GET", body } = {}) {
  const res = await fetch(path, { method, headers: body ? { "Content-Type": "application/json" } : undefined, body: body ? JSON.stringify(body) : undefined });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
  return data;
}

// ------------------------------------------------------------------ state

const state = {
  overview: null,
  catalog: null,
  messages: [],
  chat: [],
  seen: local.get("seen", {}),
  unread: {},
  tabs: local.get("tabs", [CHAIR]),
  viewing: null,
  lean: new Map(), // analyst id -> latest direction, drives where its eyes look
};
const listeners = new Set();
const onMsg = new Set();

const bots = (role) => (state.overview?.bots ?? []).filter((b) => !role || b.role === role);
const bot = (id) => state.overview?.bots.find((b) => b.id === id);
const account = (id) => state.overview?.accounts.find((a) => a.id === id);

async function refresh() {
  try {
    state.overview = await api("/api/state");
    state.tabs = state.tabs.filter((t) => t === CHAIR || bot(t));
    renderSide();
    renderTabs();
    renderRail();
    listeners.forEach((fn) => fn());
  } catch {
    setConn(false);
  }
}

// ------------------------------------------------------------------ agents: look & identity

const LOOK = {
  trend: ["#5b9cf6", "diamond"], momentum: ["#f2b84b", "circle"], volatility: ["#f06a5d", "cloud"],
  breadth: ["#36c2b4", "squircle"], volume: ["#4fb0f5", "pill"], regime: ["#9b7bf0", "hex"],
  structure: ["#d98ad9", "squircle"], divergence: ["#e5c158", "diamond"], relative: ["#4cc38a", "cloud"],
  correlation: ["#6fa8dc", "hex"], funding: ["#e07b9b", "pill"], open_interest: ["#c9a26b", "circle"],
  order_book: ["#58c4a0", "diamond"],
  trend_rider: ["#7c8cf8", "squircle"], mean_reverter: ["#3fb7d9", "circle"], breakout: ["#f08a4b", "hex"],
  accumulator: ["#5cc47a", "pill"], council: ["#c88af0", "cloud"],
};
const ROLE = {
  trend: "Trend", momentum: "Momentum", volatility: "Risk", breadth: "Macro", volume: "Flow", regime: "Regime",
  structure: "Levels", divergence: "Signals", relative: "Ranking", correlation: "Pairs", funding: "Futures",
  open_interest: "Positioning", order_book: "Order book",
  trend_rider: "Trader", mean_reverter: "Trader", breakout: "Trader", accumulator: "Trader", council: "Trader",
};
const SHAPE = {
  squircle: '<rect x="4" y="4" width="40" height="40" rx="14"/>',
  circle: '<circle cx="24" cy="24" r="20.5"/>',
  diamond: '<rect x="9.5" y="9.5" width="29" height="29" rx="8" transform="rotate(45 24 24)"/>',
  cloud: '<path d="M14.5 40C8.7 40 4 35.6 4 30c0-4.6 3.2-8.5 7.6-9.6C12.5 13.4 17.7 8 24 8s11.5 5.4 12.4 12.4c4.4 1.1 7.6 5 7.6 9.6 0 5.6-4.7 10-10.5 10z"/>',
  pill: '<rect x="6" y="3.5" width="36" height="41" rx="18"/>',
  hex: '<path d="M19 5.4a10 10 0 0 1 10 0l9.6 5.6a10 10 0 0 1 5 8.6v8.8a10 10 0 0 1-5 8.6L29 42.6a10 10 0 0 1-10 0L9.4 37a10 10 0 0 1-5-8.6v-8.8a10 10 0 0 1 5-8.6z"/>',
};

// The critters. Each is drawn once and then animated with CSS: it breathes and blinks on its own clock,
// sleeps when it is not allowed to work, and reacts to what it does (see react()).

const CHAIR_COLOR = "#f0883e";
const EYE_DROP = { cloud: 3, pill: 1 }; // shapes whose visual centre sits lower

function shade(hex, amount) {
  const n = parseInt(hex.slice(1), 16);
  const mix = (c) => Math.round(amount > 0 ? c + (255 - c) * amount : c * (1 + amount));
  const [r, g, b] = [(n >> 16) & 255, (n >> 8) & 255, n & 255].map(mix);
  return `#${((r << 16) | (g << 8) | b).toString(16).padStart(6, "0")}`;
}

function installGradients() {
  const colors = new Set([CHAIR_COLOR, "#8a877f", ...Object.values(LOOK).map(([c]) => c)]);
  const defs = [...colors].map((c) => `
    <linearGradient id="qg-${c.slice(1)}" x1="0" y1="0" x2=".35" y2="1">
      <stop offset="0" stop-color="${shade(c, 0.28)}"/><stop offset=".55" stop-color="${c}"/><stop offset="1" stop-color="${shade(c, -0.18)}"/>
    </linearGradient>`).join("") + ["up", "down", "accent"].map((t) => `
    <linearGradient id="qa-${t}" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" style="stop-color:var(--${t});stop-opacity:.28"/><stop offset="1" style="stop-color:var(--${t});stop-opacity:0"/>
    </linearGradient>`).join("");
  // One clip path per shape keeps the shine and cheeks inside the body on diamonds and clouds.
  const clips = Object.entries(SHAPE).map(([name, path]) => `<clipPath id="qk-${name}">${path}</clipPath>`).join("");
  document.body.insertAdjacentHTML("afterbegin",
    `<svg width="0" height="0" style="position:absolute" aria-hidden="true"><defs>${defs}${clips}</defs></svg>`);
}

function hash(text) {
  let h = 0;
  for (const ch of text) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return h;
}

function moodOf(who) {
  if (who === CHAIR) return "happy";
  const idle = state.overview?.setup?.step === "done" && !state.overview?.running;
  // Previews (backtest results, the new-bot picker) are not real bots and stay awake.
  if (who.enabled === undefined) return "neutral";
  if (idle || !who.enabled || who.paused_reason) return "asleep";
  if (who.role === "trader" && who.budget) {
    if (who.pnl > who.budget * 0.004) return "happy";
    if (who.pnl < -who.budget * 0.004) return "sad";
  }
  return "neutral";
}

function face(id, color, shape, mood, look = 0, extra = "") {
  const seed = hash(id);
  const y = 24 + (EYE_DROP[shape] ?? 0);
  const px = (Math.max(-1, Math.min(1, look)) * 1.8).toFixed(2);
  const timing = `--breathe:${(3 + (seed % 9) / 6).toFixed(2)}s;--d:-${(seed % 37) / 10}s;--b:-${(seed % 53) / 10}s;--blink:${(4 + (seed % 7) / 2).toFixed(1)}s`;
  return `<svg class="critter mood-${mood}" viewBox="0 0 48 48" style="${timing}" aria-hidden="true">
    <g class="bodyg">
      <g fill="url(#qg-${color.slice(1)})">${SHAPE[shape]}</g>
      <ellipse class="shine" cx="19" cy="${y - 13}" rx="9" ry="3.6" fill="#fff" opacity=".28" clip-path="url(#qk-${shape})"/>
      ${extra}
      <g fill="#ff7f96" opacity=".32" clip-path="url(#qk-${shape})"><ellipse cx="11.5" cy="${y + 6}" rx="3.4" ry="2.1"/><ellipse cx="36.5" cy="${y + 6}" rx="3.4" ry="2.1"/></g>
      <g class="eyes">
        <ellipse cx="18" cy="${y}" rx="4.6" ry="5.3" fill="#fff"/><ellipse cx="30" cy="${y}" rx="4.6" ry="5.3" fill="#fff"/>
        <g class="pupils" style="--px:${px}px">
          <circle cx="18" cy="${y + 0.6}" r="2.5" fill="#1d1b19"/><circle cx="30" cy="${y + 0.6}" r="2.5" fill="#1d1b19"/>
          <circle cx="19" cy="${y - 0.6}" r=".9" fill="#fff"/><circle cx="31" cy="${y - 0.6}" r=".9" fill="#fff"/>
        </g>
      </g>
      <g class="lids" fill="none" stroke="#1d1b19" stroke-width="1.8" stroke-linecap="round">
        <path d="M14 ${y + 0.5}q4 3 8 0"/><path d="M26 ${y + 0.5}q4 3 8 0"/>
      </g>
      <g class="mouths" fill="none" stroke="#1d1b19" stroke-width="1.7" stroke-linecap="round">
        <path class="m-neutral" d="M22 ${y + 8.5}q2 1.3 4 0"/>
        <path class="m-happy" d="M20.5 ${y + 7.5}q3.5 3.6 7 0"/>
        <path class="m-sad" d="M21.5 ${y + 9.6}q2.5-2 5 0"/>
        <ellipse class="m-asleep" cx="24" cy="${y + 8.6}" rx="1.4" ry="1.1" fill="#1d1b19" stroke="none"/>
      </g>
    </g>
    <text class="zz" x="36" y="10">z</text><text class="zz z2" x="40" y="6">z</text>
  </svg>`;
}

function avatar(who, size = "", { dots = false, badge = 0 } = {}) {
  const badgeHtml = badge ? `<span class="badge">${badge > 9 ? "9+" : badge}</span>` : "";
  if (who === CHAIR) {
    const crown = '<path d="M17 10.5a7 7 0 0 1 14 0" fill="none" stroke="#fff" stroke-opacity=".6" stroke-width="2.2" stroke-linecap="round"/>';
    return `<span class="av ${size}" data-av="${CHAIR}" data-follow>${face(CHAIR, CHAIR_COLOR, "squircle", "happy", 0, crown)}${badgeHtml}</span>`;
  }
  const [color, shape] = LOOK[who.strategy] ?? ["#8a877f", "squircle"];
  const analyst = who.role === "analyst";
  const look = analyst ? state.lean.get(who.id) ?? 0 : 0;
  const d = !dots ? "" : `<span class="dots">${dotsOf(who)}</span>`;
  return `<span class="av ${size}" data-av="${who.id}" ${analyst ? "" : "data-follow"}>${face(who.id, color, shape, moodOf(who), look)}${d}${badgeHtml}</span>`;
}

function dotsOf(who) {
  return who.role === "trader"
    ? `<i class="${who.paused_reason || !who.enabled ? "stop" : "ok"}"></i><i class="${Object.keys(who.positions ?? {}).length ? "ok" : ""}"></i><i class="${who.pnl > 0 ? "ok" : who.pnl < 0 ? "stop" : ""}"></i>`
    : `<i class="${who.enabled ? "ok" : ""}"></i><i class="${(who.reputation?.accuracy ?? 0) > 0.55 ? "ok" : ""}"></i><i class="${who.reputation?.calls ? "ok" : ""}"></i>`;
}

// Bring existing critters up to date without redrawing them, so their animations keep running.
function refreshCritters() {
  for (const av of $$("[data-av]")) {
    const id = av.dataset.av;
    const who = id === CHAIR ? CHAIR : bot(id);
    const critter = $(".critter", av);
    if (!who || !critter) continue;
    const mood = moodOf(who);
    if (!critter.classList.contains(`mood-${mood}`) && !critter.dataset.reacting) {
      critter.classList.remove("mood-neutral", "mood-happy", "mood-sad", "mood-asleep");
      critter.classList.add(`mood-${mood}`);
    }
    const dots = $(".dots", av);
    if (dots && who !== CHAIR) {
      const html = dotsOf(who);
      if (dots.innerHTML !== html) dots.innerHTML = html;
    }
  }
}

function lookAt(id, direction) {
  state.lean.set(id, direction);
  const px = `${(Math.max(-1, Math.min(1, direction)) * 1.8).toFixed(2)}px`;
  $$(`[data-av="${CSS.escape(id)}"] .pupils`).forEach((p) => p.style.setProperty("--px", px));
}

// One-off reactions: "hop", "wiggle", "think"; a mood ("happy", "sad") can ride along for a moment.
function react(id, motion, mood = null, ms = 1100) {
  for (const critter of $$(`[data-av="${CSS.escape(id)}"] .critter`)) {
    if (critter.classList.contains("mood-asleep")) continue;
    critter.classList.remove("hop", "wiggle");
    void critter.getBBox(); // restart the animation if it is already playing
    critter.classList.add(motion);
    if (mood) {
      critter.dataset.reacting = "1";
      critter.classList.remove("mood-neutral", "mood-happy", "mood-sad");
      critter.classList.add(`mood-${mood}`);
    }
    clearTimeout(critter._t);
    critter._t = setTimeout(() => {
      critter.classList.remove(motion);
      delete critter.dataset.reacting;
      refreshCritters();
    }, ms);
  }
}

const lastWiggle = new Map();
function hearCritters(msg) {
  const d = msg.data;
  if (msg.topic === "fill") {
    react(d.bot_id, "hop", d.pnl > 0 ? "happy" : d.pnl < 0 ? "sad" : null, 1600);
  } else if (msg.topic === "signal" && Math.abs(d.direction) >= 0.6) {
    const now = Date.now();
    if (now - (lastWiggle.get(d.source) ?? 0) > 6000) { lastWiggle.set(d.source, now); react(d.source, "wiggle"); }
  } else if (msg.topic === "chat" && d.role === "lead") {
    if (d.kind === "task") {
      $$(`[data-av="${CHAIR}"] .critter`).forEach((c) => c.classList.toggle("think", d.status === "running"));
    } else {
      react(CHAIR, "hop", "happy");
    }
  } else if (msg.topic === "council") {
    refreshCritters();
  }
}

// Critters that are not busy forecasting glance at your cursor.
let gaze = null;
document.addEventListener("pointermove", (e) => {
  if (gaze) return;
  gaze = requestAnimationFrame(() => {
    gaze = null;
    for (const av of $$("[data-follow]")) {
      const r = av.getBoundingClientRect();
      if (r.bottom < 0 || r.top > innerHeight) continue;
      const dx = e.clientX - (r.left + r.width / 2), dy = e.clientY - (r.top + r.height / 2);
      const dist = Math.hypot(dx, dy) || 1, pull = Math.min(1, dist / 160);
      const p = $(".pupils", av);
      p?.style.setProperty("--px", `${((dx / dist) * 1.8 * pull).toFixed(2)}px`);
      p?.style.setProperty("--py", `${((dy / dist) * 1.4 * pull).toFixed(2)}px`);
    }
  });
});
document.addEventListener("pointerleave", () => $$("[data-follow] .pupils").forEach((p) => { p.style.setProperty("--px", "0px"); p.style.setProperty("--py", "0px"); }));

const profileLabel = (key) => state.catalog?.profiles?.[key]?.label ?? "Balanced";
const nameOf = (id) => (id === CHAIR ? "Chair" : bot(id)?.name ?? "Bot");
const roleOf = (id) => (id === CHAIR ? "Team lead" : ROLE[bot(id)?.strategy] ?? "");

// ------------------------------------------------------------------ unread

function noteworthy(msg) {
  const d = msg.data;
  switch (msg.topic) {
    case "fill": return d.bot_id;
    case "rejected": return d.bot;
    case "bot": return d.event === "paused" ? d.bot : null;
    // Analysts talk on every bar; their calls reach you through the Chair, not as unread badges.
    case "chat": return d.role === "lead" && d.kind !== "task" ? CHAIR : null;
    default: return null;
  }
}

function countUnread() {
  state.unread = {};
  const bump = (id, ts) => { if (id && ts > (state.seen[id] ?? 0)) state.unread[id] = (state.unread[id] ?? 0) + 1; };
  state.messages.forEach((m) => bump(noteworthy(m), m.ts));
  state.chat.forEach((c) => bump(noteworthy({ topic: "chat", data: c }), c.ts));
}

function markSeen(id) {
  state.seen[id] = Date.now();
  state.unread[id] = 0;
  local.set("seen", state.seen);
  renderSide();
}

// ------------------------------------------------------------------ live connection

function connect() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onopen = () => setConn(true);
  ws.onclose = () => { setConn(false); setTimeout(connect, 2000); };
  ws.onmessage = (e) => {
    const msg = JSON.parse(e.data);
    let fresh = true;
    if (msg.topic === "chat") fresh = upsertChat(msg.data);
    else if (msg.topic !== "bar" && msg.topic !== "score") {
      state.messages.push(msg);
      if (state.messages.length > 3000) state.messages.splice(0, 1000);
    }
    if (msg.topic === "signal" && msg.data.kind !== "risk") lookAt(msg.data.source, msg.data.direction);
    const who = noteworthy(msg);
    if (who && fresh && who !== state.viewing) {
      state.unread[who] = (state.unread[who] ?? 0) + 1;
      renderSide();
      $(`.row[data-id="${CSS.escape(who)}"]`)?.classList.add("pulse");
    }
    onMsg.forEach((fn) => fn(msg));
    if (msg.topic === "bot" && msg.data.event === "paused") toast(`${msg.data.name} paused: ${msg.data.reason}`, true);
    if (["bot", "account", "halt", "fill"].includes(msg.topic)) refresh();
  };
}

function upsertChat(m) {
  const i = state.chat.findIndex((c) => c.id === m.id);
  if (i >= 0) { state.chat[i] = m; return false; }
  state.chat.push(m);
  return true;
}

function setConn(on) {
  const dot = $("#conn");
  if (dot) { dot.className = on ? "on" : "off"; dot.parentElement.dataset.tip = on ? "Engine running" : "Engine unreachable"; }
}

// ------------------------------------------------------------------ toasts & dialogs

function toast(text, bad = false) {
  const el = document.createElement("div");
  el.className = `toast${bad ? " bad" : ""}`;
  el.textContent = text;
  $("#toasts").append(el);
  setTimeout(() => { el.classList.add("out"); el.addEventListener("animationend", () => el.remove()); }, 4000);
}

function dialog(html, bind) {
  const d = $("#dialog");
  d.innerHTML = html;
  return new Promise((resolve) => {
    const close = (v) => { d.close(); resolve(v); };
    d.onclose = () => resolve(null);
    $$("[data-close]", d).forEach((b) => b.addEventListener("click", () => close(b.dataset.close || null)));
    bind?.(d, close);
    d.showModal();
  });
}

// ------------------------------------------------------------------ icons

const I = {
  team: '<path d="M7 9.5h10M7 13h6"/><path d="M5.5 4.5h13a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H11l-4.5 3.5v-3.5h-1a2 2 0 0 1-2-2v-9a2 2 0 0 1 2-2z"/>',
  markets: '<path d="M4 19V5"/><path d="M4 19h16"/><path d="m7.5 14 3.5-3.5 3 2.5 5-6"/>',
  activity: '<path d="m4 7 1.5 1.5L8.5 5.5M4 13l1.5 1.5 3-3M4 19l1.5 1.5 3-3"/><path d="M12 7h8M12 13h8M12 19h8"/>',
  accounts: '<rect x="3.5" y="7" width="17" height="12.5" rx="2.5"/><path d="M8.5 7V5.5a1.5 1.5 0 0 1 1.5-1.5h4a1.5 1.5 0 0 1 1.5 1.5V7M3.5 12.5h17"/>',
  settings: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.6 1.6 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.6 1.6 0 0 0-1.8-.3 1.6 1.6 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.6 1.6 0 0 0-1-1.5 1.6 1.6 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.6 1.6 0 0 0 .3-1.8 1.6 1.6 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.6 1.6 0 0 0 1.5-1 1.6 1.6 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.6 1.6 0 0 0 1.8.3H9a1.6 1.6 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.6 1.6 0 0 0 1 1.5 1.6 1.6 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.6 1.6 0 0 0-.3 1.8V9a1.6 1.6 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.6 1.6 0 0 0-1.5 1z"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  rewind: '<path d="M3.5 12a8.5 8.5 0 1 0 2.5-6"/><path d="M3 4v4.5h4.5"/><path d="M12 7.5V12l3 2"/>',
  chev: '<path d="m9 6 6 6-6 6"/>',
  x: '<path d="M6 6l12 12M18 6 6 18"/>',
  up: '<path d="M12 19V5M6 11l6-6 6 6"/>',
  doc: '<path d="M7 3.5h7l4 4V20a.5.5 0 0 1-.5.5h-10A.5.5 0 0 1 7 20z"/><path d="M14 3.5V8h4"/>',
  chat: '<path d="M5 18.5 3.5 21l.5-3.5A8 8 0 1 1 12 20a8 8 0 0 1-4.5-1.4z"/>',
  menu: '<path d="M4 7h16M4 12h16M4 17h10"/>',
  candles: '<path d="M7 3.5v17M17 3.5v17"/><rect x="4.5" y="7.5" width="5" height="8" rx="1"/><rect x="14.5" y="5.5" width="5" height="9" rx="1"/>',
};
const icon = (n, cls = "i") => `<svg viewBox="0 0 24 24" class="${cls}" aria-hidden="true">${I[n]}</svg>`;

// ------------------------------------------------------------------ rail

function renderRail() {
  const o = state.overview;
  const pnl = o ? o.totals.equity - o.totals.budget : 0;
  const pct = o && o.totals.budget ? pnl / o.totals.budget : 0;
  const here = location.hash || "#/";
  const link = (href, name, tip) => `<a href="${href}" class="${here === href || (href !== "#/" && here.startsWith(href)) || (href === "#/" && (here === "#/" || here.startsWith("#/agent"))) ? "active" : ""}" data-tip="${tip}" aria-label="${tip}">${icon(name)}</a>`;
  $("#rail").innerHTML = `
    ${link("#/", "team", "Team")}
    ${link("#/markets", "markets", "Market intelligence")}
    ${link("#/terminal", "candles", "Terminal")}
    ${link("#/activity", "activity", "Activity")}
    ${link("#/backtest", "rewind", "Backtest")}
    ${link("#/accounts", "accounts", "Accounts")}
    <span class="gap"></span>
    ${o?.totals.budget ? `<div class="pnl" title="Return across all traders"><small>P&amp;L</small><b class="${fmt.tone(pnl)}">${fmt.pct(pct)}</b></div>` : ""}
    ${link("#/settings", "settings", "Settings")}
    <span class="me" data-tip="Engine">You<i id="conn" class="on"></i></span>`;
}

// ------------------------------------------------------------------ sidebar

const closedGroups = new Set(local.get("closedGroups", []));

function preview(id) {
  if (id === CHAIR) {
    const last = [...state.chat].reverse().find((m) => m.role === "lead" && m.kind !== "task");
    if (!last) return { ts: null, text: "Briefings and answers land here" };
    const first = last.items?.[0];
    return { ts: last.ts, text: first ? `${first.verb} ${first.text}` : last.text };
  }
  const b = bot(id);
  if (b.paused_reason) return { ts: b.last?.ts, text: `Paused: ${b.paused_reason}` };
  if (b.last) return { ts: b.last.ts, text: b.last.text };
  return { ts: null, text: b.role === "trader" ? `${fmt.pct(b.pnl_pct)} on ${fmt.money(b.budget)} · waiting for a setup` : "Listening to the market" };
}

function row(id) {
  const who = id === CHAIR ? CHAIR : bot(id);
  const p = preview(id);
  return `<div class="row${state.viewing === id ? " active" : ""}" data-id="${id}" role="link" tabindex="0">
    ${avatar(who, "", { dots: id !== CHAIR, badge: state.unread[id] ?? 0 })}
    <div style="min-width:0">
      <div class="l1"><span class="name">${esc(nameOf(id))}</span><span class="chip">${esc(roleOf(id))}</span><span class="time">${p.ts ? fmt.clock(p.ts) : ""}</span></div>
      <div class="l2">${esc(p.text)}</div>
    </div></div>`;
}

let sideSig = "";

function patchRow(r) {
  const id = r.dataset.id;
  if (id !== CHAIR && !bot(id)) return;
  const p = preview(id);
  const time = p.ts ? fmt.clock(p.ts) : "";
  if ($(".time", r).textContent !== time) $(".time", r).textContent = time;
  if ($(".l2", r).textContent !== p.text) $(".l2", r).textContent = p.text;
  const n = state.unread[id] ?? 0;
  let badge = $(".badge", r);
  if (n > 0) {
    if (!badge) { badge = document.createElement("span"); badge.className = "badge"; $(".av", r).append(badge); }
    badge.textContent = n > 9 ? "9+" : n;
  } else badge?.remove();
}

function renderSide() {
  if (!state.overview) return;
  const q = $("#search").value.trim().toLowerCase();
  const match = (id) => !q || `${nameOf(id)} ${roleOf(id)} ${bot(id)?.title ?? "team lead chair"}`.toLowerCase().includes(q);
  const unread = [CHAIR, ...bots().map((b) => b.id)].filter((id) => (state.unread[id] ?? 0) > 0 && id !== state.viewing && match(id));
  const group = (key, label, ids, role) => `
    <div class="group${closedGroups.has(key) ? " closed" : ""}" data-group="${key}">
      <div class="group-head" role="button" tabindex="0" aria-expanded="${!closedGroups.has(key)}">${icon("chev", "chev")}<span>${label}</span><span class="count">${ids.length}</span>
        <span class="end"><a href="#/new?role=${role}" title="New ${role}" aria-label="New ${role}">${icon("plus", "")}</a></span></div>
      <div class="group-body"><div>${ids.map(row).join("") || `<div class="row" style="cursor:default"><span></span><span class="l2">No ${role}s yet</span></div>`}</div></div>
    </div>`;
  // Same people in the same places: update text and badges in place so the critters keep animating.
  const sig = JSON.stringify([q, state.viewing, unread, bots().map((b) => b.id + b.name), [...closedGroups]]);
  if (sig === sideSig) {
    for (const r of $$("#sideList .row[data-id]")) patchRow(r);
    refreshCritters();
    return;
  }
  sideSig = sig;
  const scroll = $("#sideList").scrollTop;
  $("#sideList").innerHTML = `
    ${unread.length ? `<div class="group unread-group"><div class="group-head" style="cursor:default">Unread <span class="count">${unread.length}</span></div>${unread.map(row).join("")}</div>` : ""}
    ${match(CHAIR) ? `<div class="group"><div class="group-head" style="cursor:default">Lead</div>${row(CHAIR)}</div>` : ""}
    ${bots().length ? `
      ${group("traders", "Traders", bots("trader").map((b) => b.id).filter(match), "trader")}
      ${group("analysts", "Analysts", bots("analyst").map((b) => b.id).filter(match), "analyst")}`
    : `<p class="side-note">Your analysts and traders appear here once the Chair has set up your account.</p>`}`;
  $("#sideList").scrollTop = scroll;
}

$("#sideList").addEventListener("click", (e) => {
  const r = e.target.closest(".row[data-id]");
  if (r) { location.hash = r.dataset.id === CHAIR ? "#/" : `#/agent/${r.dataset.id}`; return; }
  const head = e.target.closest(".group[data-group] .group-head");
  if (head && !e.target.closest("a")) {
    const g = head.parentElement;
    g.classList.toggle("closed");
    g.classList.contains("closed") ? closedGroups.add(g.dataset.group) : closedGroups.delete(g.dataset.group);
    local.set("closedGroups", [...closedGroups]);
  }
});
$("#sideList").addEventListener("keydown", (e) => {
  if (e.key !== "Enter" && e.key !== " ") return;
  const target = e.target.closest(".row[data-id], .group-head[role=button]");
  if (target) { e.preventDefault(); target.click(); }
});
$("#search").addEventListener("input", renderSide);

// ------------------------------------------------------------------ tabs

const PAGE_TITLES = { markets: "Market intelligence", terminal: "Terminal", activity: "Activity", backtest: "Backtest", accounts: "Accounts", settings: "Settings", new: "New bot" };

function renderTabs() {
  // (Re)drawn only when the set of tabs changes; the council button on the right updates on its own.
  const o = state.overview;
  const page = (location.hash.slice(2).split(/[/?]/)[0]) || "";
  const pageTab = PAGE_TITLES[page] ? `<div class="tab active"><b>${PAGE_TITLES[page]}</b></div>` : "";
  const sig = JSON.stringify([state.tabs.map((id) => id + nameOf(id)), state.viewing, page]);
  if (sig === tabsSig && $("#tabs .right")) {
    const right = o ? councilControl(o) : "";
    if (right !== lastRight) { $("#tabs .right").innerHTML = right; lastRight = right; }
    return;
  }
  tabsSig = sig;
  lastRight = o ? councilControl(o) : "";
  $("#tabs").innerHTML = `
    <button class="icon-btn menu-btn" id="menuBtn" aria-label="Open the council list">${icon("menu", "")}</button>
    ${state.tabs.map((id) => `
      <div class="tab${state.viewing === id ? " active" : ""}" data-tab="${id}" role="link" tabindex="0">
        ${avatar(id === CHAIR ? CHAIR : bot(id), "s")}<b>${esc(nameOf(id))}</b><span>· ${esc(roleOf(id))}</span>
        ${id === CHAIR ? "" : `<button class="x" data-close-tab="${id}" aria-label="Close tab">${icon("x", "")}</button>`}
      </div>`).join("")}
    ${pageTab}
    <a class="icon-btn add" href="#/new" title="New bot" aria-label="New bot">${icon("plus", "")}</a>
    <div class="right">${lastRight}</div>`;
}
let tabsSig = "", lastRight = "";

$("#tabs").addEventListener("click", async (e) => {
  const x = e.target.closest("[data-close-tab]");
  if (x) {
    e.stopPropagation();
    const id = x.dataset.closeTab;
    state.tabs = state.tabs.filter((t) => t !== id);
    local.set("tabs", state.tabs);
    if (state.viewing === id) location.hash = "#/"; else renderTabs();
    return;
  }
  const tab = e.target.closest("[data-tab]");
  if (tab) { location.hash = tab.dataset.tab === CHAIR ? "#/" : `#/agent/${tab.dataset.tab}`; return; }
  if (e.target.closest("#menuBtn")) { $("#side").classList.add("open"); $("#scrim").classList.add("on"); return; }
  const resume = e.target.closest("#unhalt");
  if (resume) {
    resume.disabled = true;
    try { await api("/api/halt", { method: "POST", body: { on: false } }); toast("Kill switch off. Trading may resume."); await refresh(); }
    catch (err) { toast(err.message, true); resume.disabled = false; }
    return;
  }
  const ctl = e.target.closest("#council");
  if (ctl) {
    ctl.disabled = true;
    try {
      await api("/api/council", { method: "POST", body: { running: ctl.dataset.to === "start" } });
      if (location.hash !== "#/" && location.hash !== "") location.hash = "#/"; // the Chair confirms there
      await refresh();
    } catch (err) { toast(err.message, true); ctl.disabled = false; }
  }
});

function councilControl(o) {
  if (o.setup.step !== "done") return `<span class="mode-pill idle"><i></i>Setup in progress</span>`;
  if (o.halted) {
    return `<span class="mode-pill halted"><i></i>Kill switch on · no new orders</span>
      <button class="ctl start" id="unhalt"><i></i><span>Resume trading</span></button>`;
  }
  if (!o.running) {
    return `<span class="mode-pill idle"><i></i>Council stopped</span>
      <button class="ctl start" id="council" data-to="start"><i></i><span>Start</span></button>`;
  }
  return `<span class="mode-pill live"><i></i>Trading real money · ${o.totals.running} of ${o.bots.length} active</span>
    <button class="ctl stop" id="council" data-to="stop"><i></i><span>Stop</span></button>`;
}
$("#scrim").addEventListener("click", () => { $("#side").classList.remove("open"); $("#scrim").classList.remove("on"); });

// ------------------------------------------------------------------ Chair conversation

const openSteps = new Set();

function taskBlock(m) {
  const done = m.steps.filter((s) => s.status !== "running").length;
  if (m.status === "running") {
    return `<div class="card open waiting" data-msg="${m.id}">
      <div class="card-head"><span class="st run"></span>Waiting for answers<span class="meta">${done}/${m.steps.length}${icon("chev", "chev")}</span></div>
      <div class="card-body"><div>${m.steps.map((s) => `
        <div class="item">${s.bot_id ? avatar(bot(s.bot_id) ?? CHAIR, "s") : avatar(CHAIR, "s")}<b>${esc(s.name)}</b>
          <span class="state">${s.status === "running" ? `Working <span class="st run"></span>` : `${fmt.ms(s.ms)} <span class="st ok"></span>`}</span></div>`).join("")}</div></div>
    </div>`;
  }
  const total = m.steps.reduce((t, s) => t + (s.ms ?? 0), 0);
  const open = openSteps.has(m.id);
  const ids = m.steps.map((s) => s.bot_id).filter(Boolean);
  return `<div data-msg="${m.id}" style="display:grid;gap:10px">
    <button class="steps-line${open ? " open" : ""}" data-steps="${m.id}">${esc(m.text.replace(/^Consulting/, "Consulted"))} <span>· ${fmt.ms(total)}</span>${icon("chev", "")}</button>
    <div class="card${open ? " open" : ""}" style="${open ? "" : "display:none"}">
      <div class="card-body"><div>${m.steps.map((s) => `
        <div class="item"><span class="st ${s.status === "done" ? "ok" : s.status === "failed" ? "fail" : "idle"}"></span>
          <div style="min-width:0"><b>${esc(s.name)}</b>${s.bot_id ? ` <span class="muted">· ${esc(roleOf(s.bot_id))}</span>` : ""}
            <div class="sub">${icon("chat", "")}<span>${esc(s.note ?? "")}</span></div></div>
          <span class="t">${fmt.ms(s.ms)}</span></div>`).join("")}</div></div>
    </div>
    <div class="participants">${ids.length} answers, from <span class="stack">${ids.slice(0, 4).map((id) => avatar(bot(id) ?? CHAIR, "s")).join("")}</span><b>${ids.length} analysts</b> ${fmt.clock(m.ts)}</div>
  </div>`;
}

function field(f) {
  const id = `f_${f.name}`;
  const hint = f.hint ? `<small>${esc(f.hint)}</small>` : "";
  const showIf = f.show_if ? ` data-show-if='${esc(JSON.stringify(f.show_if))}'` : "";
  if (f.kind === "check") {
    return `<label class="check"${showIf}><input type="checkbox" name="${f.name}" ${f.value ? "checked" : ""}> <span>${esc(f.label)}${f.hint ? `<small class="muted" style="display:block">${esc(f.hint)}</small>` : ""}</span></label>`;
  }
  if (f.kind === "choice") {
    return `<div class="field"${showIf}><span>${esc(f.label)}</span><div class="options row-options">${f.options.map((o) => `
      <label class="option"><input type="radio" name="${f.name}" value="${esc(o.value)}" ${o.value === f.value ? "checked" : ""}>
        <b>${esc(o.label)}</b>${o.hint ? `<small>${esc(o.hint)}</small>` : ""}</label>`).join("")}</div></div>`;
  }
  const type = f.kind === "secret" ? "password" : f.kind === "number" ? "number" : "text";
  return `<label class="field"${showIf} for="${id}"><span>${esc(f.label)}</span>
    <input class="input" id="${id}" name="${f.name}" type="${type}" ${type === "number" ? 'step="any" min="0"' : ""} value="${esc(f.value ?? "")}" placeholder="${esc(f.placeholder ?? "")}" autocomplete="off" spellcheck="false">${hint}</label>`;
}

function promptBlock(m) {
  const p = m.prompt, done = Boolean(m.answered);
  let body = "";
  if (p.type === "choice") {
    body = `<div class="options">${p.options.map((o) => `
      <button type="button" class="option${o.primary ? " primary" : ""}" data-choice="${esc(o.value)}" ${done ? "disabled" : ""}>
        <b>${esc(o.label)}</b>${o.hint ? `<small>${esc(o.hint)}</small>` : ""}</button>`).join("")}</div>`;
  } else if (p.type === "multi") {
    body = `<div class="toggles">${p.options.map((o) => `<button type="button" data-multi="${esc(o.value)}" class="${(p.selected ?? []).includes(o.value) ? "on" : ""}" ${done ? "disabled" : ""}>${esc(o.label)}</button>`).join("")}</div>
      <div><button class="btn primary" type="submit" ${done ? "disabled" : ""}>${esc(p.submit)}</button></div>`;
  } else {
    body = `${p.help ? `<div class="hint">${esc(p.help)}</div>` : ""}${p.fields.map(field).join("")}
      <div><button class="btn primary" type="submit" ${done ? "disabled" : ""}>${esc(p.submit)}</button></div>`;
  }
  return `<form class="lead prompt${done ? " answered" : ""}" data-msg="${m.id}" data-type="${p.type}" autocomplete="off">
    <div class="bubble"><p>${esc(m.text)}</p></div>
    <fieldset class="prompt-body" ${done ? "disabled" : ""}>${body}</fieldset>
  </form>`;
}

function chatBlock(m) {
  if (m.kind === "task") return taskBlock(m);
  if (m.kind === "prompt") return promptBlock(m);
  if (m.role === "owner") return `<div class="owner" data-msg="${m.id}">${esc(m.text)}</div>`;
  const items = m.items?.length ? `<ol>${m.items.map((i) => `<li><b>${esc(i.verb)}</b> ${esc(i.text)}</li>`).join("")}</ol>` : "";
  const body = m.source === "claude" || m.kind === "say" ? rich(m.text) : `<p>${esc(m.text)}</p>`;
  const props = m.proposals?.length ? `<div class="proposals">${m.proposals.map((p) => p.applied
    ? `<button class="btn done">✓ ${esc(p.label)}</button>` : `<button class="btn" data-prop="${p.id}">${esc(p.label)}</button>`).join("")}</div>` : "";
  const kind = { briefing: "Briefing · ", answer: "Answer · ", notice: "" }[m.kind] ?? "";
  return `<div class="lead${m.kind === "notice" ? " notice" : ""}" data-msg="${m.id}">
    <div class="bubble">${body}${items}</div>${props}
    <div class="under">${kind}${fmt.clock(m.ts)}${m.source === "claude" ? " · written by Claude" : ""}</div>
  </div>`;
}

function composer(placeholder, onSend, suggestions = []) {
  return {
    html: `<div class="composer">
      ${suggestions.length ? `<div class="suggest">${suggestions.map((s) => `<button type="button">${esc(s)}</button>`).join("")}</div>` : ""}
      <form class="box" autocomplete="off">
        <a class="round" href="#/new" title="New bot" aria-label="New bot">${icon("plus", "")}</a>
        <input name="q" placeholder="${esc(placeholder)}" maxlength="2000">
        <button class="round send" aria-label="Send" disabled>${icon("up", "")}</button>
      </form></div>`,
    bind(el) {
      const form = $(".box", el), input = $("input", form), send = $(".send", form);
      input.addEventListener("input", () => { send.disabled = !input.value.trim(); });
      form.addEventListener("submit", (e) => { e.preventDefault(); const v = input.value.trim(); if (!v) return; input.value = ""; send.disabled = true; onSend(v); });
      $$(".suggest button", el).forEach((b) => b.addEventListener("click", () => onSend(b.textContent)));
      return input;
    },
  };
}

const ask = async (text) => { try { await api("/api/chat", { method: "POST", body: { text } }); } catch (e) { toast(e.message, true); } };

// ------------------------------------------------------------------ views

const views = {
  chair(el) {
    const firstMarket = Object.keys(state.overview?.markets ?? {})[0];
    const ready = state.overview?.setup?.step === "done";
    const c = composer(ready ? "Message the Chair" : "Answer the question above, or type here", ask, ready ? [
      "How are my traders doing?", "Which market has the strongest vote?", firstMarket && `What about ${sym(firstMarket)}?`,
    ].filter(Boolean) : []);
    el.innerHTML = `<div class="convo"><div class="thread" id="thread"></div>${c.html}</div>`;
    const input = c.bind(el);
    const thread = $("#thread", el);
    let lastDay = "";

    const dayMark = (m) => {
      const d = new Date(m.ts).toDateString();
      if (d === lastDay) return "";
      lastDay = d;
      return `<div class="day">${fmt.day(m.ts)}</div>`;
    };
    const atBottom = () => el.scrollHeight - el.scrollTop - el.clientHeight < 160;
    const toBottom = (smooth) => el.scrollTo({ top: el.scrollHeight, behavior: smooth ? "smooth" : "auto" });

    let lastIntro = "";
    const intro = () => {
      const setup = state.overview?.setup;
      if (setup && setup.step !== "done") {
        return `${avatar(CHAIR, "m")}<div><b>Chair</b> <span class="muted">· Setup, step ${Math.min(setup.index + 1, setup.total)} of ${setup.total}</span>
          <div class="bar" style="margin-top:8px;width:320px;max-width:100%"><span style="width:${(setup.index / setup.total) * 100}%"></span></div></div>`;
      }
      const running = state.overview?.running;
      return `${avatar(CHAIR, "m")}<div><b>Chair</b> <span class="muted">· Team lead · ${running ? "council running" : "council stopped"}</span>
        <p>Consults ${bots("analyst").length} analysts on demand, watches ${bots("trader").length} traders and briefs you when something changes. Every change to money waits for your click.</p></div>`;
    };
    const renderAll = () => {
      lastDay = "";
      lastIntro = intro();
      thread.innerHTML = `<div class="intro" id="intro">${lastIntro}</div>` + state.chat.map((m) => dayMark(m) + chatBlock(m)).join("");
      $$("form.prompt", thread).forEach(syncVisibility);
      toBottom(false);
    };
    const upsert = (m) => {
      const stick = atBottom() || m.role === "owner" || m.kind === "prompt";
      const old = $(`[data-msg="${m.id}"]`, thread);
      if (old) { old.insertAdjacentHTML("afterend", chatBlock(m)); old.remove(); }
      else { thread.insertAdjacentHTML("beforeend", dayMark(m) + chatBlock(m)); thread.lastElementChild.classList.add("enter"); }
      const form = $(`form.prompt[data-msg="${m.id}"]`, thread);
      if (form) {
        syncVisibility(form);
        if (!m.answered) $("input:not([type=hidden]):not([type=radio]):not([type=checkbox])", form)?.focus({ preventScroll: true });
      }
      if (stick) toBottom(true);
    };

    const answer = async (form, value) => {
      const box = $(".prompt-body", form);
      box.disabled = true;
      try {
        const m = await api(`/api/chat/${form.dataset.msg}/answer`, { method: "POST", body: { value } });
        upsertChat(m); upsert(m);
        refresh();
      } catch (err) { box.disabled = false; toast(err.message, true); }
    };
    function syncVisibility(form) {
      $$("[data-show-if]", form).forEach((el) => {
        const rule = JSON.parse(el.dataset.showIf);
        const ok = Object.entries(rule).every(([k, v]) => form.querySelector(`[name="${k}"]:checked`)?.value === v);
        el.style.display = ok ? "" : "none";
      });
    }
    thread.addEventListener("change", (e) => { const f = e.target.closest("form.prompt"); if (f) syncVisibility(f); });
    thread.addEventListener("submit", (e) => {
      const form = e.target.closest("form.prompt");
      if (!form) return;
      e.preventDefault();
      if (form.dataset.type === "multi") {
        answer(form, { choices: $$("[data-multi].on", form).map((b) => b.dataset.multi) });
        return;
      }
      const value = {};
      $$("input", form).forEach((i) => {
        if (i.type === "checkbox") value[i.name] = i.checked;
        else if (i.type === "radio") { if (i.checked) value[i.name] = i.value; }
        else if (i.type === "number") value[i.name] = i.value === "" ? null : Number(i.value);
        else value[i.name] = i.value;
      });
      answer(form, value);
    });

    thread.addEventListener("click", async (e) => {
      const choice = e.target.closest("[data-choice]");
      if (choice) { answer(choice.closest("form.prompt"), { choice: choice.dataset.choice }); return; }
      const multi = e.target.closest("[data-multi]");
      if (multi) { multi.classList.toggle("on"); return; }
      const line = e.target.closest("[data-steps]");
      if (line) {
        const id = line.dataset.steps;
        openSteps.has(id) ? openSteps.delete(id) : openSteps.add(id);
        const m = state.chat.find((x) => x.id === id);
        if (m) upsert(m);
        return;
      }
      const head = e.target.closest(".waiting .card-head");
      if (head) { head.parentElement.classList.toggle("open"); return; }
      const prop = e.target.closest("[data-prop]");
      if (prop) {
        prop.disabled = true;
        const msgId = prop.closest("[data-msg]").dataset.msg;
        try { const m = await api(`/api/chat/${msgId}/proposals/${prop.dataset.prop}`, { method: "POST" }); upsertChat(m); upsert(m); refresh(); }
        catch (err) { prop.disabled = false; toast(err.message, true); }
      }
    });

    const hear = (msg) => { if (msg.topic === "chat") { upsert(msg.data); markSeen(CHAIR); } };
    onMsg.add(hear);
    renderAll();
    markSeen(CHAIR);
    if (!$("form.prompt:not(.answered)", thread)) input.focus({ preventScroll: true });
    let wasReady = ready;
    const update = () => {
      const html = intro();
      if (html !== lastIntro) { $("#intro", thread).innerHTML = html; lastIntro = html; }
      // Once setup finishes, rebuild so the composer gets its normal placeholder and suggestions.
      if (!wasReady && state.overview?.setup?.step === "done") { wasReady = true; route(); }
    };
    return { update, dispose: () => onMsg.delete(hear) };
  },

  async agent(el, id) {
    let detail;
    try { detail = await api(`/api/bots/${id}`); } catch { el.innerHTML = `<div class="empty">This bot no longer exists.</div>`; return {}; }
    const review = detail.role === "trader" ? await api(`/api/bots/${id}/postmortem`).catch(() => null) : null;
    if (!state.tabs.includes(id)) { state.tabs.push(id); local.set("tabs", state.tabs); renderTabs(); }
    markSeen(id);
    const trader = detail.role === "trader";
    const c = composer(`Ask the Chair about ${detail.name}`, async (text) => { await ask(text.includes(detail.name) ? text : `${text} (about ${detail.name})`); location.hash = "#/"; });

    el.innerHTML = `<div class="convo">
      <div class="agent-head" id="head"></div>
      <div class="figures" id="figs"></div>
      <div class="thread" id="thread"></div>
      ${c.html}</div>`;
    c.bind(el);

    const patch = async (body) => {
      try { await api(`/api/bots/${id}`, { method: "PATCH", body }); await refresh(); return true; } catch (e) { toast(e.message, true); return false; }
    };

    let headSig = "";
    const head = () => {
      const b = bot(id) ?? detail;
      const acc = account(b.account_id);
      const running = b.enabled && !b.paused_reason;
      const sig = JSON.stringify([b.name, b.profile, running, Object.keys(b.positions ?? {}).length]);
      if (sig === headSig) return; // unchanged: keep the critter mid-animation
      headSig = sig;
      $("#head", el).innerHTML = `
        ${avatar(b, "l")}
        <div><h1>${esc(b.name)} <span class="chip">${esc(roleOf(id))}</span></h1>
          <p>${esc(b.title)} on ${esc(acc?.name ?? "")}. ${esc(b.summary)}</p></div>
        <div class="actions">
          ${trader ? `<span class="chip" title="Risk profile">${esc(profileLabel(b.profile))}</span>` : ""}
          <button class="btn" data-act="toggle">${running ? "Pause" : "Resume"}</button>
          ${trader ? `<button class="btn" data-act="limits">Budget & limits</button><a class="btn" href="#/backtest?bot=${id}">Backtest</a><a class="btn" href="/api/export/trades.csv?bot_id=${id}" download>Export trades</a>` : ""}
          ${trader && Object.keys(b.positions ?? {}).length ? `<button class="btn" data-act="flatten">Close positions</button>` : ""}
          <button class="btn danger" data-act="delete">Delete</button>
        </div>`;
    };

    const figs = () => {
      const b = bot(id) ?? detail;
      const f = trader
        ? [["Equity", fmt.money(b.equity)], ["Return", `<span class="${fmt.tone(b.pnl)}">${fmt.pct(b.pnl_pct)}</span>`],
           ["Win rate", b.win_rate == null ? "n/a" : `${Math.round(b.win_rate * 100)}%`], ["Budget", fmt.money(b.budget)],
           ["Fees paid", fmt.money(b.fees)], ["Form", `<span title="Entry size from its last closed trades" class="${b.form > 1 ? "up" : b.form < 1 ? "down" : ""}">${b.form.toFixed(2)}×</span>`]]
        : [["Right", `${Math.round(b.reputation.accuracy * 100)}%`], ["Vote weight", `${b.reputation.weight.toFixed(2)}×`],
           ["Scored calls", b.reputation.calls], ["Watching", `${b.symbols.length} markets`]];
      const before = new Map($$(".fig", $("#figs", el)).map((n) => [$("small", n).textContent, $("b", n).textContent]));
      const number = (text) => Number(String(text).replace(/<[^>]+>/g, "").replace(/[^\d.−-]/g, "").replace("−", "-"));
      $("#figs", el).innerHTML = f.map(([k, v]) => {
        const was = before.get(k), now = String(v).replace(/<[^>]+>/g, "");
        const tick = was == null || was === now ? "" : number(now) > number(was) ? " tick-up" : number(now) < number(was) ? " tick-down" : " changed";
        return `<div class="fig${tick}"><small>${k}</small><b>${v}</b></div>`;
      }).join("");
    };

    const line = (m) => {
      const d = m.data;
      if (m.topic === "signal") return `<div class="lead enter"><div class="bubble"><p><b>${esc(sym(d.instrument_key))}</b> ${esc(d.note)} <span class="${fmt.tone(d.direction)}">${fmt.dir(d.direction)}</span></p></div><div class="under">${fmt.clock(m.ts)} · confidence ${Math.round(d.confidence * 100)}%</div></div>`;
      if (m.topic === "fill") return `<div class="lead enter"><div class="bubble"><p><b>${d.side === "buy" ? "Bought" : "Sold"} ${fmt.qty(d.qty)} ${esc(sym(d.instrument_key))}</b> at ${fmt.price(d.price)}${d.pnl ? ` · <span class="${fmt.tone(d.pnl)}">${fmt.signed(d.pnl)}</span>` : ""}</p><p class="muted">${esc(d.reason)}</p></div><div class="under">${fmt.clock(m.ts)}</div></div>`;
      if (m.topic === "rejected") return `<div class="lead notice enter"><div class="bubble"><p>Wanted to ${esc(d.side)} ${esc(sym(d.key))}, the risk manager refused: ${esc(d.reason)}.</p></div><div class="under">${fmt.clock(m.ts)}</div></div>`;
      if (m.topic === "bot" && d.event === "paused") return `<div class="lead notice enter"><div class="bubble"><p>Paused by the risk manager: ${esc(d.reason)}</p></div><div class="under">${fmt.clock(m.ts)}</div></div>`;
      return "";
    };
    const mine = (m) => (m.data.source ?? m.data.bot_id ?? m.data.bot) === id && ["signal", "fill", "rejected", "bot"].includes(m.topic);

    const thread = $("#thread", el);
    const extras = () => {
      if (!trader) {
        const b = bot(id) ?? detail;
        const r = b.reputation, trust = b.trust ?? { markets: [], regimes: [] };
        const bar = (row, label) => `<div class="item trust"><span></span><div><b>${esc(label)}</b>
            <div class="meter"><span style="width:${Math.round(row.accuracy * 100)}%;background:${row.accuracy >= 0.5 ? "var(--up)" : "var(--down)"}"></span></div></div>
            <span class="${row.accuracy >= 0.5 ? "up" : "down"}">${Math.round(row.accuracy * 100)}% · ${row.calls}</span></div>`;
        const regimeName = { trend: "When the market trends", revert: "When it snaps back to its mean",
          noise: "When it drifts with no pattern", shock: "In a shock", chop: "When the market chops sideways" };
        return `<div class="card open"><div class="card-head">Last ${r.history.length} scored calls<span class="meta">${r.hits} right of ${r.calls}</span></div>
          <div class="card-body"><div><div class="item" style="grid-template-columns:1fr"><div class="calls">${r.history.map((h) => `<i class="${h ? "r" : ""}" title="${h ? "Right" : "Wrong"}"></i>`).join("") || '<span class="muted">Scored 8 bars after each call.</span>'}</div></div></div></div></div>
          <div class="card open"><div class="card-head">Where to trust ${esc(b.name)}<span class="meta">right · calls</span></div>
          <div class="card-body"><div>
            ${trust.markets.length || trust.regimes.length
              ? trust.markets.map((m) => bar(m, sym(m.name))).join("") + trust.regimes.map((g) => bar(g, regimeName[g.name] ?? g.name)).join("")
              : '<div class="item" style="grid-template-columns:1fr"><span class="muted">Each market and market mood gets its own record once calls are scored. Its vote counts for more where it has been right.</span></div>'}
          </div></div></div>`;
      }
      const b = bot(id) ?? detail;
      const pos = Object.entries(b.positions ?? {});
      return `<div class="card open"><div class="card-head">Equity<span class="meta">${fmt.money(b.equity)} of ${fmt.money(b.budget)}</span></div>
          <div class="card-body"><div><div class="item" style="grid-template-columns:1fr">${chart(id, detail.equity_curve, b.budget)}</div></div></div></div>
        ${postmortemCard(review)}
        ${edgeCard(b.edge, "Is there an edge?")}
        ${pos.length ? `<div class="card open"><div class="card-head">Open positions<span class="meta">${pos.length}</span></div><div class="card-body"><div>
          ${pos.map(([k, p]) => { const u = (p.price - p.avg_price) * p.qty; return `<div class="item"><span class="st ok"></span><div><b>${esc(sym(k))}</b><div class="sub"><span>${fmt.qty(p.qty)} at ${fmt.price(p.avg_price)}, now ${fmt.price(p.price)}</span>${p.stop_price ? `<span title="Resting on the exchange, so it works while this computer is off">Exchange stop at ${fmt.price(p.stop_price)}</span>` : ""}</div></div><span class="${fmt.tone(u)}">${fmt.signed(u)}</span></div>`; }).join("")}
        </div></div></div>` : ""}`;
    };
    const renderThread = () => {
      const b = bot(id) ?? detail;
      const history = state.messages.filter(mine).slice(-50);
      thread.innerHTML = `
        ${b.paused_reason ? `<div class="hint bad">Paused by the risk manager: ${esc(b.paused_reason)}. Press Resume once you have looked into it.</div>` : ""}
        <div id="extras" style="display:grid;gap:12px">${extras()}</div>
        ${history.length ? `<div class="day">${fmt.day(history[0].ts)}</div>${history.map(line).join("")}` : `<div class="empty">${trader ? "No trades yet. The trader is waiting for its setup." : "Nothing said yet. Analysts speak on every new bar."}</div>`}`;
      $$(".enter", thread).forEach((n) => n.classList.remove("enter"));
      // Open at the top: the header, figures and controls are what you came for.
      el.scrollTop = 0;
    };

    el.addEventListener("click", async (e) => {
      const act = e.target.closest("[data-act]")?.dataset.act;
      const b = bot(id) ?? detail;
      if (act === "toggle") { const on = !(b.enabled && !b.paused_reason); if (await patch({ enabled: on })) toast(on ? `${b.name} resumed` : `${b.name} paused`); }
      if (act === "flatten") { await api(`/api/bots/${id}/close`, { method: "POST" }); toast("Positions closed"); refresh(); }
      if (act === "limits") editLimits(b);
      if (act === "delete") {
        const ok = await dialog(`<h2>Delete ${esc(b.name)}?</h2><p>Its trade history stays in the database. A trader with open positions has to close them first.</p>
          <div class="actions"><button class="btn ghost" data-close="">Cancel</button><button class="btn danger" data-close="yes">Delete</button></div>`);
        if (!ok) return;
        try { await api(`/api/bots/${id}`, { method: "DELETE" }); state.tabs = state.tabs.filter((t) => t !== id); local.set("tabs", state.tabs); toast(`${b.name} deleted`); await refresh(); location.hash = "#/"; }
        catch (err) { toast(err.message, true); }
      }
    });

    const editLimits = async (b) => {
      const L = b.limits;
      const profiles = state.catalog.profiles;
      const ok = await dialog(`
        <h2>${esc(b.name)}: budget & limits</h2>
        <form class="form" id="lim">
          <label class="field"><span>Budget</span><input class="input num" name="budget" type="number" min="1" step="any" value="${b.budget}"><small>The most this trader can ever put to work. Real money on your account.</small></label>
          <label class="field"><span>Risk profile</span><select class="input" name="profile">${Object.entries(profiles).map(([k, p]) => `<option value="${k}" ${k === b.profile ? "selected" : ""}>${esc(p.label)}: ${esc(p.hint)}</option>`).join("")}</select>
            <small>Picking a profile fills in the limits below. You can still adjust them.</small></label>
          <div class="two">
            <label class="field"><span>Stop loss %</span><input class="input num" name="stop_loss_pct" type="number" step="0.5" min="0.5" value="${(L.stop_loss_pct * 100).toFixed(1)}"></label>
            <label class="field"><span>Max drawdown %</span><input class="input num" name="max_drawdown_pct" type="number" step="1" min="1" value="${(L.max_drawdown_pct * 100).toFixed(0)}"></label>
            <label class="field"><span>Daily loss limit %</span><input class="input num" name="daily_loss_pct" type="number" step="1" min="1" value="${(L.daily_loss_pct * 100).toFixed(0)}"></label>
            <label class="field"><span>Max per market %</span><input class="input num" name="max_position_pct" type="number" step="5" min="5" max="100" value="${(L.max_position_pct * 100).toFixed(0)}"></label>
            <label class="field"><span>Weekly loss limit %</span><input class="input num" name="weekly_loss_pct" type="number" step="1" min="1" value="${(L.weekly_loss_pct * 100).toFixed(0)}"></label>
          </div>
        </form>
        <div class="actions"><button class="btn ghost" data-close="">Cancel</button><button class="btn primary" data-close="save">Save</button></div>`,
        (d) => {
          $("select[name=profile]", d).addEventListener("change", (e) => {
            const p = profiles[e.target.value].limits;
            for (const k of LIMIT_FIELDS) {
              $(`input[name=${k}]`, d).value = (p[k] * 100).toFixed(k === "stop_loss_pct" ? 1 : 0);
            }
          });
        });
      if (ok !== "save") return;
      const f = new FormData($("#lim"));
      const limits = Object.fromEntries(LIMIT_FIELDS.map((k) => [k, Number(f.get(k)) / 100]));
      if (await patch({ profile: f.get("profile"), limits, budget: Number(f.get("budget")) })) toast("Saved");
    };

    const hear = (msg) => {
      if (!mine(msg)) return;
      $(".empty", thread)?.remove();
      const stick = el.scrollHeight - el.scrollTop - el.clientHeight < 160;
      thread.insertAdjacentHTML("beforeend", line(msg));
      while (thread.querySelectorAll(".lead").length > 60) thread.querySelector(".lead").remove();
      if (stick) el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
      markSeen(id);
    };
    onMsg.add(hear);
    head(); figs(); renderThread();
    let tick = 0;
    const update = () => {
      head(); figs();
      if (trader && ++tick % 5 === 0) api(`/api/bots/${id}`).then((d) => { detail = d; $("#extras", el).innerHTML = extras(); }).catch(() => {});
    };
    return { update, dispose: () => onMsg.delete(hear) };
  },

  markets(el) {
    el.innerHTML = `<div class="page"><h1>Market intelligence</h1><p>What each watched market is doing and what every analyst says about it. The council weighs those calls by each analyst's record; a learned model per market gets a say once its own calls have proven right there.</p><div id="mk"></div></div>`;
    let busy = false, shown = "";
    const said = new Map(); // market|analyst -> last direction shown, so only a changed mind lights up

    const lean = (d) => `left:${d >= 0 ? 50 : 50 + d * 50}%;width:${Math.abs(d) * 50}%;background:${d >= 0 ? "var(--up)" : "var(--down)"}`;
    const change = (closes) => (closes.length > 1 ? closes.at(-1) / closes[0] - 1 : 0);
    const head = (k, m, closes) => `<span class="num" data-v="${m.price}">${fmt.price(m.price)}</span>
      <span class="${fmt.tone(change(closes))}">${fmt.pct(change(closes))}</span>
      <span class="chip regime-${m.state?.regime ?? "none"}">${esc(REGIME_LABEL[m.state?.regime] ?? "Measuring")}</span>`;
    const gauges = (st) => !st ? `<div class="gauge wide"><small>Market state</small><b>Needs 300 closed candles</b></div>` : [
      ["Volatility", `${(st.sigma * 100).toFixed(2)}%`, `${Math.exp(st.vol).toFixed(1)}× normal per bar`],
      ["Memory", st.hurst.toFixed(2), st.hurst > 0.55 ? "moves persist" : st.hurst < 0.45 ? "moves snap back" : "close to random"],
      ["Drift", `${st.drift >= 0 ? "+" : "−"}${Math.abs(st.drift).toFixed(1)} t`, Math.abs(st.drift) > 2 ? "a real slope" : "within noise"],
      ["Jumps", `${Math.exp(st.tails).toFixed(1)}×`, st.shift > 0.3 ? "distribution has shifted" : "against a Gaussian"],
    ].map(([k, v, sub]) => `<div class="gauge"><small>${k}</small><b>${v}</b><small>${sub}</small></div>`).join("");
    const vote = (m) => {
      const d = Math.max(-1, Math.min(1, m.direction));
      return `<div class="vote"><div><b>Council ${fmt.dir(d)}</b><small>${m.voices} analysts${m.risk_off > 0.3 ? ` · risk warnings ${Math.round(m.risk_off * 100)}%` : ""}</small></div>
        <div class="lean big" title="Council vote ${fmt.dir(d)}"><span style="${lean(d)}"></span></div>
        <small>${learnedNote(m)}</small></div>`;
    };
    const calls = (k) => {
      const rows = latestCalls(k);
      if (!rows.length) return `<div class="item" style="grid-template-columns:1fr"><span class="muted">No analyst has called this market yet.</span></div>`;
      return rows.map((msg) => {
        const d = msg.data, who = bot(d.source), dir = Math.max(-1, Math.min(1, d.direction));
        const was = said.get(`${k}|${d.source}`);
        said.set(`${k}|${d.source}`, dir);
        const turned = was != null && (Math.sign(was) !== Math.sign(dir) || Math.abs(dir - was) >= 0.25);
        // A risk analyst votes on calm against danger, not on direction: -1 means get out of the way.
        const risk = d.kind === "risk";
        const reading = risk ? `<span class="tag ${dir < 0 ? "bad" : dir > 0 ? "ok" : ""}">${dir < 0 ? "risk-off" : "calm"}</span>`
          : `<div class="lean" title="${fmt.dir(dir)}"><span style="${lean(dir)}"></span></div>`;
        return `<div class="call${turned ? " fresh" : ""}">${who ? avatar(who, "s") : "<span></span>"}
          <div><b>${esc(d.bot_name ?? who?.name ?? "")}</b> <span class="muted">${esc(d.note)}</span></div>
          ${reading}<span class="num ${risk ? "muted" : fmt.tone(dir)}">${risk ? "" : fmt.dir(dir)}</span><span class="muted">${Math.round(d.confidence * 100)}% · ${fmt.clock(msg.ts)}</span></div>`;
      }).join("");
    };

    const update = async () => {
      if (busy) return;
      busy = true;
      const ms = state.overview?.markets ?? {};
      const keys = Object.keys(ms);
      const closes = await Promise.all(keys.map((k) => api(`/api/series?key=${encodeURIComponent(k)}`).catch(() => [])));
      busy = false;
      const box = $("#mk", el);
      const chartOf = (k, i) => (closes[i].length > 1
        ? plot({ key: `px:${k}`, height: 150, format: fmt.price, label: `${sym(k)} price`,
                 series: [{ name: "Price", values: closes[i], tone: change(closes[i]) >= 0 ? "up" : "down" }] })
        : `<span class="muted">The chart appears once candles arrive.</span>`);
      if (keys.join() === shown && keys.length) {
        // Same markets as last time: patch each card in place so the bars slide and prices can flash.
        keys.forEach((k, i) => {
          const card = box.children[i], m = ms[k];
          const price = $(".num", card), was = Number(price.dataset.v);
          $(".intel-head", card).innerHTML = head(k, m, closes[i]);
          if (m.price !== was) replay($(".num", card), m.price > was ? "tick-up" : "tick-down");
          if (!card.matches(":has(.plot.hover)")) $(".intel-chart", card).innerHTML = chartOf(k, i);
          $(".gauges", card).innerHTML = gauges(m.state);
          const bar = $(".vote .lean span", card);
          bar.style.cssText = lean(Math.max(-1, Math.min(1, m.direction)));
          $(".vote b", card).textContent = `Council ${fmt.dir(Math.max(-1, Math.min(1, m.direction)))}`;
          $$(".vote small", card).forEach((n, j) => { n.innerHTML = j ? learnedNote(m) : `${m.voices} analysts${m.risk_off > 0.3 ? ` · risk warnings ${Math.round(m.risk_off * 100)}%` : ""}`; });
          $(".calls-list", card).innerHTML = calls(k);
        });
        return;
      }
      shown = keys.join();
      box.innerHTML = keys.length ? keys.map((k, i) => `<section class="intel">
          <header><h2><a href="#/terminal?key=${encodeURIComponent(k)}" title="Open in the terminal">${esc(sym(k))}</a></h2><div class="intel-head">${head(k, ms[k], closes[i])}</div>
            <small>${esc(account(k.split(":")[0])?.name ?? "")}</small></header>
          <div class="intel-chart">${chartOf(k, i)}</div>
          <div class="gauges">${gauges(ms[k].state)}</div>
          ${vote(ms[k])}
          <div class="card open"><div class="card-head">Analyst calls<span class="meta">strongest first</span></div>
            <div class="card-body"><div class="calls-list">${calls(k)}</div></div></div>
        </section>`).join("") : `<div class="empty">No market is watched yet.</div>`;
    };
    el.addEventListener("click", (e) => {
      const h = e.target.closest(".intel .card-head");
      if (h) h.parentElement.classList.toggle("open");
    });
    update();
    return { update };
  },

  activity(el) {
    let filter = local.get("activityFilter", "trades");
    const rules = {
      trades: (m) => m.topic === "fill",
      warnings: (m) => m.topic === "rejected" || m.topic === "error" || m.topic === "halt" || (m.topic === "bot" && m.data.event === "paused"),
      signals: (m) => m.topic === "signal" && Math.abs(m.data.direction) >= 0.5,
    };
    const text = (m) => {
      const d = m.data;
      if (m.topic === "fill") return [d.bot_name, `${d.side === "buy" ? "Bought" : "Sold"} ${fmt.qty(d.qty)} ${sym(d.instrument_key)} at ${fmt.price(d.price)}${d.pnl ? ` · ${fmt.signed(d.pnl)}` : ""}. ${d.reason}`];
      if (m.topic === "signal") return [d.bot_name, `${sym(d.instrument_key)}: ${d.note} (${fmt.dir(d.direction)})`];
      if (m.topic === "rejected") return [d.bot_name, `Refused: ${d.reason}`];
      if (m.topic === "bot") return [d.name, `Paused: ${d.reason}`];
      if (m.topic === "halt") return ["Kill switch", d.on ? "Trading halted" : "Trading resumed"];
      return [d.bot_name ?? "Engine", d.message ?? ""];
    };
    const render = () => {
      const items = state.messages.filter(rules[filter]).slice(-150).reverse();
      el.innerHTML = `<div class="page"><h1>Activity</h1><p>What the bots did and why, newest first.</p>
        <div class="toggles" style="margin-bottom:14px">${[["trades", "Trades"], ["warnings", "Warnings"], ["signals", "Strong signals"]].map(([k, l]) => `<button data-f="${k}" class="${k === filter ? "on" : ""}">${l}</button>`).join("")}</div>
        <div class="list">${items.length ? items.map((m) => { const [who, what] = text(m); return `<div class="list-row"><div><b>${esc(who)}</b><small>${esc(what)}</small></div><span class="muted num">${fmt.clock(m.ts)}</span></div>`; }).join("") : `<div class="empty">Nothing here yet.</div>`}</div></div>`;
      $$("[data-f]", el).forEach((b) => b.addEventListener("click", () => { filter = b.dataset.f; local.set("activityFilter", filter); render(); }));
    };
    render();
    const hear = (m) => { if (rules[filter](m)) render(); };
    onMsg.add(hear);
    return { dispose: () => onMsg.delete(hear) };
  },

  accounts(el) {
    const render = () => {
      const accs = state.overview?.accounts ?? [];
      el.innerHTML = `<div class="page">
        <div style="display:flex;align-items:flex-start;gap:12px"><div><h1>Accounts</h1><p>Where Quorum reads prices and places orders. Keys are encrypted on this computer and never leave it.</p></div>
          <a class="btn primary" style="margin-left:auto" href="#/accounts/new">Connect account</a></div>
        <div class="list">${accs.map((a) => `
          <div class="list-row"><div><b>${esc(a.name)}</b> ${statusTag(a)}
            <small>${esc(a.venue)} · ${esc(a.market)} · real account${a.key_hint ? ` · key ${esc(a.key_hint)}` : ""}</small>
            <small>${esc(a.error || a.status?.message || "Checking…")}</small>
            <small>${a.symbols.map(esc).join(", ")}</small></div>
            <div style="display:flex;gap:8px"><button class="btn" data-check="${a.id}">Check</button><button class="btn danger" data-remove="${a.id}">Remove</button></div></div>`).join("")}</div></div>`;
      $$("[data-check]", el).forEach((b) => b.addEventListener("click", async () => {
        b.disabled = true;
        try { const a = await api(`/api/accounts/${b.dataset.check}/check`, { method: "POST" }); toast(a.status?.message ?? "Checked", !a.status?.ok); await refresh(); render(); }
        catch (err) { toast(err.message, true); b.disabled = false; }
      }));
      $$("[data-remove]", el).forEach((b) => b.addEventListener("click", async () => {
        const ok = await dialog(`<h2>Remove this account?</h2><p>Its encrypted keys are deleted from this computer. Bots using it must be deleted first.</p><div class="actions"><button class="btn ghost" data-close="">Cancel</button><button class="btn danger" data-close="yes">Remove</button></div>`);
        if (!ok) return;
        try { await api(`/api/accounts/${b.dataset.remove}`, { method: "DELETE" }); toast("Account removed"); await refresh(); render(); } catch (err) { toast(err.message, true); }
      }));
    };
    render();
    return {};
  },

  connect(el) {
    const venues = state.catalog.venues;
    const H = {
      crypto: { symbols: "BTC/USDT, ETH/USDT, SOL/USDT", key: "API key", secret: "API secret", extra: "Passphrase (OKX, KuCoin and Bitget only)", note: "Create a key that can trade but cannot withdraw. Testnet keys are not accepted: Quorum trades real money only." },
      stocks: { symbols: "AAPL, MSFT, SPY", key: "API key ID", secret: "Secret key", note: "Use keys from your live Alpaca account; paper keys are not accepted. Alpaca trading keys cannot withdraw money." },
      forex: { symbols: "EUR_USD, GBP_USD, USD_JPY", key: "API token", account: "Account ID, e.g. 001-004-1234567-001", note: "Use a live OANDA account; practice accounts are not accepted. The API cannot withdraw money." },
    };
    let market = "crypto";
    const render = () => {
      const h = H[market];
      el.innerHTML = `<div class="page"><h1>Connect an account</h1><p>Bots only use the budget you give them, but a key is still a key. Use a sub-account holding only what you can afford to lose.</p>
        <form class="form" id="acc">
          <div class="field"><span>Market</span><div class="seg">${["crypto", "stocks", "forex"].map((m) => `<button type="button" data-m="${m}" class="${m === market ? "on" : ""}">${m[0].toUpperCase() + m.slice(1)}</button>`).join("")}</div></div>
          <div class="two">
            <label class="field"><span>Exchange or broker</span><select class="input" name="venue">${venues[market].map((v) => `<option value="${v}">${v}</option>`).join("")}</select></label>
            <label class="field"><span>Name</span><input class="input" name="name" placeholder="Binance sub-account"></label>
          </div>
          <label class="field"><span>${h.key}</span><input class="input" name="api_key" autocomplete="off" spellcheck="false" required></label>
          ${h.secret ? `<label class="field"><span>${h.secret}</span><input class="input" name="secret" type="password" autocomplete="off" required></label>` : ""}
          ${h.extra ? `<label class="field"><span>${h.extra}</span><input class="input" name="password" type="password" autocomplete="off"></label>` : ""}
          ${h.account ? `<label class="field"><span>${h.account}</span><input class="input" name="account_id" required></label>` : ""}
          <label class="field"><span>Markets to watch</span><input class="input" name="symbols" value="${h.symbols}" required><small>Comma separated, written the way the venue writes them.</small></label>
          <div class="hint">${h.note}</div>
          <div><button class="btn primary" type="submit">Connect and check</button></div>
        </form></div>`;
      $$("[data-m]", el).forEach((b) => b.addEventListener("click", () => { market = b.dataset.m; render(); }));
      $("#acc", el).addEventListener("submit", async (e) => {
        e.preventDefault();
        const f = new FormData(e.target), btn = $("button[type=submit]", e.target);
        btn.disabled = true; btn.textContent = "Checking…";
        try {
          const a = await api("/api/accounts", { method: "POST", body: {
            market, venue: f.get("venue"), name: f.get("name"), api_key: f.get("api_key") ?? "", secret: f.get("secret") ?? "",
            password: f.get("password") ?? "", account_id: f.get("account_id") ?? "",
            symbols: String(f.get("symbols")).split(",").map((s) => s.trim()).filter(Boolean) } });
          toast(a.status?.message ?? "Connected", !a.status?.ok);
          await refresh();
          location.hash = "#/accounts";
        } catch (err) { toast(err.message, true); btn.disabled = false; btn.textContent = "Connect and check"; }
      });
    };
    render();
    return {};
  },

  create(el, role) {
    const accs = state.overview.accounts;
    const pick = { role, strategy: null, account: accs[0]?.id, symbols: new Set() };
    const render = () => {
      const list = state.catalog.strategies.filter((s) => s.role === pick.role);
      pick.strategy ??= list[0]?.key;
      const acc = account(pick.account);
      el.innerHTML = `<div class="page"><h1>New ${pick.role}</h1>
        <p>${pick.role === "trader" ? "A trader gets its own budget and places real orders with real money on the account you pick. Start with a budget you can afford to lose." : "An analyst never trades. Its calls feed the council vote, weighted by how often it has been right."}</p>
        <form class="form" id="nb">
          <div class="seg">${["trader", "analyst"].map((r) => `<button type="button" data-r="${r}" class="${r === pick.role ? "on" : ""}">${r === "trader" ? "Trader" : "Analyst"}</button>`).join("")}</div>
          <div class="picks">${list.map((s) => `<button type="button" class="pick${s.key === pick.strategy ? " on" : ""}" data-s="${s.key}">
            ${avatar({ id: s.key, strategy: s.key, role: s.role })}<span><b>${esc(s.persona)} · ${esc(s.title)}</b><small>${esc(s.summary)}</small></span></button>`).join("")}</div>
          <div class="two">
            <label class="field"><span>Account</span><select class="input" name="account">${accs.map((a) => `<option value="${a.id}" ${a.id === pick.account ? "selected" : ""}>${esc(a.name)} · ${a.market}</option>`).join("")}</select></label>
            <label class="field"><span>Name</span><input class="input" name="name" placeholder="${esc(list.find((s) => s.key === pick.strategy)?.persona ?? "")}"></label>
          </div>
          <div class="field"><span>Markets</span><div class="toggles">${(acc?.symbols ?? []).map((s) => `<button type="button" data-sym="${esc(s)}" class="${pick.symbols.has(s) ? "on" : ""}">${esc(s)}</button>`).join("")}</div></div>
          ${pick.role === "trader" ? `<div class="two">
            <label class="field"><span>Budget</span><input class="input num" name="budget" type="number" min="1" step="any" value="100" required><small>Real money on that account.</small></label>
            <label class="field"><span>Risk profile</span><select class="input" name="profile">${Object.entries(state.catalog.profiles).map(([k, p]) => `<option value="${k}" ${k === "balanced" ? "selected" : ""}>${esc(p.label)}</option>`).join("")}</select></label>
          </div>` : ""}
          <div><button class="btn primary" type="submit">Create ${pick.role}</button></div>
        </form></div>`;
      $$("[data-r]", el).forEach((b) => b.addEventListener("click", () => { pick.role = b.dataset.r; pick.strategy = null; render(); }));
      $$("[data-s]", el).forEach((b) => b.addEventListener("click", () => {
        pick.strategy = b.dataset.s;
        $$("[data-s]", el).forEach((x) => x.classList.toggle("on", x === b));
        $("input[name=name]", el).placeholder = list.find((s) => s.key === pick.strategy)?.persona ?? "";
      }));
      $$("[data-sym]", el).forEach((b) => b.addEventListener("click", () => { const s = b.dataset.sym; pick.symbols.has(s) ? pick.symbols.delete(s) : pick.symbols.add(s); b.classList.toggle("on"); }));
      $("select[name=account]", el).addEventListener("change", (e) => { pick.account = e.target.value; pick.symbols.clear(); render(); });
      $("#nb", el).addEventListener("submit", async (e) => {
        e.preventDefault();
        const f = new FormData(e.target);
        try {
          const b = await api("/api/bots", { method: "POST", body: { strategy: pick.strategy, account_id: pick.account, symbols: [...pick.symbols], name: f.get("name") || undefined, budget: f.get("budget") ? Number(f.get("budget")) : undefined, profile: f.get("profile") || undefined } });
          await refresh();
          toast(`${b.name} joined the council`);
          location.hash = `#/agent/${b.id}`;
        } catch (err) { toast(err.message, true); }
      });
    };
    render();
    return {};
  },

  async backtest(el, params) {
    const accs = state.overview.accounts;
    const traders = state.catalog.strategies.filter((s) => s.role === "trader");
    const fromBot = bot(params.get("bot"));
    const form = {
      strategy: fromBot?.strategy ?? traders[0].key,
      account: fromBot?.account_id ?? accs[0]?.id,
      symbols: new Set(fromBot?.symbols ?? account(accs[0]?.id)?.symbols.slice(0, 2) ?? []),
      bars: local.get("btBars", 2000),
      walk: local.get("btWalk", false),
      budget: fromBot?.budget ?? 100,
      profile: fromBot?.profile ?? "balanced",
      params: fromBot?.params, limits: fromBot?.limits, bot_id: fromBot?.id,
    };
    let runs = await api("/api/backtests");
    let selected = runs.find((r) => r.status === "done")?.id ?? null;
    let detail = selected ? await api(`/api/backtests/${selected}`) : null;

    el.innerHTML = `<div class="page"><h1>Backtest</h1>
      <p>Replays history through the same analysts, council, trader and risk manager that run live. Orders decided on a bar fill at the next bar's open, with fees and slippage.</p>
      <div id="btForm"></div><div id="btRun" style="margin-top:22px"></div><div id="btResult"></div><div id="btPast"></div></div>`;

    const renderForm = () => {
      const acc = account(form.account);
      $("#btForm", el).innerHTML = `<form class="form" id="bt">
        <div class="picks">${traders.map((s) => `<button type="button" class="pick${s.key === form.strategy ? " on" : ""}" data-s="${s.key}">
          ${avatar({ id: s.key, strategy: s.key, role: "trader" })}<span><b>${esc(s.title)}</b><small>${esc(s.summary)}</small></span></button>`).join("")}</div>
        <div class="two">
          <label class="field"><span>History from</span><select class="input" name="account">${accs.map((a) => `<option value="${a.id}" ${a.id === form.account ? "selected" : ""}>${esc(a.name)} · ${a.market}</option>`).join("")}</select></label>
          <label class="field"><span>Budget</span><input class="input num" name="budget" type="number" min="1" step="any" value="${form.budget}"></label>
        </div>
        <div class="field"><span>Risk profile</span><div class="seg">${Object.entries(state.catalog.profiles).map(([k, p]) => `<button type="button" data-profile="${k}" class="${k === form.profile ? "on" : ""}">${esc(p.label)}</button>`).join("")}</div>
          <small>${esc(state.catalog.profiles[form.profile].hint)}</small>
        </div>
        <div class="field"><span>Markets</span><div class="toggles">${(acc?.symbols ?? []).map((s) => `<button type="button" data-sym="${esc(s)}" class="${form.symbols.has(s) ? "on" : ""}">${esc(s)}</button>`).join("")}</div></div>
        <div class="field"><span>History length</span><div class="seg">${[500, 1000, 2000, 5000].map((b) => `<button type="button" data-bars="${b}" class="${b === form.bars ? "on" : ""}">${b.toLocaleString("en-US")} bars</button>`).join("")}</div>
          <small>Bars use the account's timeframe. Longer history is slower but far more meaningful.</small></div>
        <label class="check"><input type="checkbox" name="walk" ${form.walk ? "checked" : ""}><span><b>Walk-forward test</b><small>Splits the history into five stretches. The trader's settings are tuned on one stretch and traded, unchanged, on the next one it has never seen. Only those unseen stretches count. Needs 1,000 bars or more.</small></span></label>
        ${fromBot ? `<div class="hint">Using ${esc(fromBot.name)}'s settings, budget and risk limits.</div>` : ""}
        <div><button class="btn primary" type="submit">Run backtest</button></div>
      </form>`;
      $$("[data-s]", el).forEach((b) => b.addEventListener("click", () => { form.strategy = b.dataset.s; form.params = undefined; form.bot_id = undefined; renderForm(); }));
      $$("[data-sym]", el).forEach((b) => b.addEventListener("click", () => { const s = b.dataset.sym; form.symbols.has(s) ? form.symbols.delete(s) : form.symbols.add(s); b.classList.toggle("on"); }));
      $$("[data-bars]", el).forEach((b) => b.addEventListener("click", () => { form.bars = Number(b.dataset.bars); local.set("btBars", form.bars); renderForm(); }));
      $$("[data-profile]", el).forEach((b) => b.addEventListener("click", () => { form.profile = b.dataset.profile; form.limits = undefined; renderForm(); }));
      $("select[name=account]", el).addEventListener("change", (e) => { form.account = e.target.value; form.symbols.clear(); renderForm(); });
      $("input[name=budget]", el).addEventListener("change", (e) => { form.budget = Number(e.target.value); });
      $("input[name=walk]", el).addEventListener("change", (e) => { form.walk = e.target.checked; local.set("btWalk", form.walk); });
      $("#bt", el).addEventListener("submit", async (e) => {
        e.preventDefault();
        try {
          const run = await api("/api/backtests", { method: "POST", body: {
            strategy: form.strategy, account_id: form.account, symbols: [...form.symbols], bars: form.bars,
            budget: form.budget, profile: form.profile, params: form.params, limits: form.limits, bot_id: form.bot_id,
            walk_forward: form.walk } });
          runs.unshift(run);
          renderRun(run);
          renderPast();
        } catch (err) { toast(err.message, true); }
      });
    };

    const renderRun = (run) => {
      const box = $("#btRun", el);
      if (!run || run.status === "done") { box.innerHTML = ""; return; }
      if (run.status === "failed") { box.innerHTML = `<div class="hint bad">Backtest failed: ${esc(run.error)}</div>`; return; }
      const label = run.status === "loading" ? "Loading history…" : run.status === "queued" ? "Waiting for the previous run…"
        : `${run.walk_forward ? "Walk-forward over" : "Replaying"} ${run.bars.toLocaleString("en-US")} bars · ${Math.round(run.progress * 100)}%`;
      box.innerHTML = `<div class="card open waiting"><div class="card-head"><span class="st run"></span>${esc(run.persona)} on ${run.symbols.map(esc).join(", ")}<span class="meta">${label}</span></div>
        <div class="card-body"><div><div class="item" style="grid-template-columns:1fr"><div class="bar"><span style="width:${Math.round(run.progress * 100)}%"></span></div></div></div></div></div>`;
    };

    const renderResult = () => {
      const box = $("#btResult", el);
      if (!detail?.result) { box.innerHTML = ""; return; }
      const r = detail.result;
      const beat = r.return - r.buy_hold_return;
      const span = (r.end - r.start) / 86_400_000;
      const figs = [
        ["Return", `<span class="${fmt.tone(r.return)}">${fmt.pct(r.return)}</span>`, `Buy and hold: ${fmt.pct(r.buy_hold_return)}`],
        ["Max drawdown", `<span class="down">${fmt.pct(r.max_drawdown)}</span>`, "Worst fall from a peak"],
        ["Win rate", r.win_rate == null ? "n/a" : `${Math.round(r.win_rate * 100)}%`, `${r.closed_trades} closed of ${r.trades} fills`],
        ["Profit factor", r.profit_factor == null ? "n/a" : r.profit_factor.toFixed(2), "Gross wins ÷ gross losses"],
        ["Sharpe", r.sharpe == null ? "n/a" : r.sharpe.toFixed(2), r.sharpe == null ? "Needs 30+ days of history" : "Annualised"],
        ["In the market", `${Math.round(r.exposure * 100)}%`, `Fees paid ${fmt.money(r.fees)}`],
      ];
      const analysts = [...r.analysts].sort((a, b) => b.accuracy - a.accuracy);
      const wf = r.walk_forward;
      const day = (ts) => new Date(ts).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
      const setting = (p) => Object.entries(p).map(([k, v]) => `${esc(k)} ${v}`).join(", ") || "defaults";
      const wfHtml = !wf ? "" : `
        <div class="hint ${wf.out_of_sample < wf.in_sample / 2 ? "bad" : ""}" style="margin-bottom:12px">Tuned settings earned ${fmt.pct(wf.in_sample)} on average where they were picked and ${fmt.pct(wf.out_of_sample)} on the next stretch they had never seen. ${wf.out_of_sample < wf.in_sample / 2 ? "Most of the edge disappears out of sample: the tuning mostly fits noise." : "The edge holds up reasonably out of sample. Still only one history."} ${wf.settings_tried} setting${wf.settings_tried === 1 ? "" : "s"} tried per stretch${wf.tunable.length ? ` (${wf.tunable.map(esc).join(", ")})` : "; this trader has nothing to tune"}.</div>
        <div class="card open" style="margin-bottom:12px"><div class="card-head">Unseen stretches<span class="meta">tuned · defaults · hold</span></div><div class="card-body"><div>
          ${wf.folds.map((f, i) => `<div class="item fold"><span class="st ${f.test_return > 0 ? "ok" : f.test_return < 0 ? "fail" : "idle"}"></span><div style="min-width:0"><b>Stretch ${i + 1}</b> <span class="muted">${day(f.test_start)} to ${day(f.test_end)}</span><div class="sub"><span>Picked ${setting(f.params)} (${fmt.pct(f.train_return)} while tuning)</span></div></div><span><span class="${fmt.tone(f.test_return)}">${fmt.pct(f.test_return)}</span> <span class="muted">· ${fmt.pct(f.default_return)} · ${fmt.pct(f.test_buy_hold)}</span></span></div>`).join("")}
        </div></div></div>`;
      box.innerHTML = `
        <div class="section-title">${esc(r.persona)} · ${esc(r.title)} on ${r.symbols.map(esc).join(", ")}
          <span class="muted" style="font-weight:400"> · ${r.bars.toLocaleString("en-US")} bars, ${span >= 1 ? `${span.toFixed(1)} days` : `${(span * 24).toFixed(1)} hours`}, ran in ${r.seconds}s</span></div>
        <div class="hint ${beat < 0 ? "bad" : ""}" style="margin-bottom:12px">${beat >= 0
          ? `Beat buy-and-hold by ${fmt.pct(beat).replace("+", "")} on this stretch of history.`
          : `Did ${fmt.pct(beat).replace("−", "")} worse than simply buying and holding. That is common; most strategies lose to holding in a strong trend.`}
          ${r.paused ? ` The risk manager paused it: ${esc(r.paused)}.` : ""}</div>
        ${wfHtml}
        <div class="figures figs3" style="padding:0;margin:0">${figs.map(([k, v, s]) => `<div class="fig"><small>${k}</small><b>${v}</b><small>${s}</small></div>`).join("")}</div>
        <div class="card open" style="margin-top:12px"><div class="card-head">Equity<span class="meta"><span class="key k1"></span>strategy <span class="key k2"></span>buy and hold</span></div>
          <div class="card-body"><div><div class="item" style="grid-template-columns:1fr">${compareChart(r.equity_curve, r.hold_curve, r.budget)}</div></div></div></div>
        ${auditCard(r.audit)}
        ${edgeCard(r.edge, "Edge in this test")}
        <div class="two" style="margin-top:12px;align-items:start">
          <div class="card open"><div class="card-head">Analysts during the test<span class="meta">accuracy</span></div><div class="card-body"><div>
            ${analysts.map((a) => `<div class="item" style="align-items:center">${avatar({ id: a.key, strategy: a.key, role: "analyst" }, "s")}<div><b>${esc(a.persona)}</b> <span class="muted">· ${esc(a.title)}</span></div><span class="${a.accuracy >= 0.5 ? "up" : "down"}">${Math.round(a.accuracy * 100)}% of ${a.calls}</span></div>`).join("")}
          </div></div></div>
          <div class="card open"><div class="card-head">Last trades<span class="meta">${r.trade_log.length ? `<a href="#" id="btCsv">Download CSV</a> · ` : ""}${r.trade_log.length}</span></div><div class="card-body"><div style="max-height:420px;overflow-y:auto">
            ${r.trade_log.slice(-40).reverse().map((t) => `<div class="item"><span class="st ${t.pnl > 0 ? "ok" : t.pnl < 0 ? "fail" : "idle"}"></span><div style="min-width:0"><b>${t.side === "buy" ? "Buy" : "Sell"} ${esc(t.symbol)}</b> <span class="muted">at ${fmt.price(t.price)}</span><div class="sub"><span>${esc(t.reason)}</span></div></div><span class="${fmt.tone(t.pnl)}">${t.pnl ? fmt.signed(t.pnl) : ""}</span></div>`).join("") || `<div class="empty">No trades. The setup never triggered.</div>`}
          </div></div></div>
        </div>
        <div class="hint" style="margin-top:12px">A backtest cannot see order-book depth, outages or funding costs, and a strategy tuned to look good on one stretch of history usually disappoints on the next. Treat this as a filter for bad ideas, not proof of a good one. Next step for anything promising: a small budget on a real account.</div>
        ${detail.bot_id ? "" : `<div style="margin-top:12px"><button class="btn" id="adopt">Hire this trader</button></div>`}`;
      $("#btCsv", el)?.addEventListener("click", (e) => {
        e.preventDefault();
        const rows = [["time_utc", "market", "side", "quantity", "price", "fee", "result", "reason"],
          ...r.trade_log.map((t) => [new Date(t.ts).toISOString().replace("T", " ").slice(0, 19), sym(t.symbol), t.side,
            t.qty, t.price, t.fee.toFixed(6), t.pnl.toFixed(6), t.reason])];
        const cell = (v) => (/[",\n]/.test(String(v)) ? `"${String(v).replace(/"/g, '""')}"` : v);
        const csv = rows.map((row) => row.map(cell).join(",")).join("\n");
        const a = Object.assign(document.createElement("a"), {
          href: URL.createObjectURL(new Blob([csv + "\n"], { type: "text/csv" })),
          download: `quorum-backtest-${r.persona.toLowerCase()}-${new Date(r.end).toISOString().slice(0, 10)}.csv` });
        a.click();
        URL.revokeObjectURL(a.href);
      });
      $("#adopt", el)?.addEventListener("click", async () => {
        try {
          const b = await api("/api/bots", { method: "POST", body: { strategy: r.strategy, account_id: accs.find((a) => a.name === detail.account)?.id ?? form.account, symbols: r.symbols, budget: r.budget, profile: detail.profile } });
          await refresh(); toast(`${b.name} joined the team`); location.hash = `#/agent/${b.id}`;
        } catch (err) { toast(err.message, true); }
      });
    };

    const renderPast = () => {
      const done = runs.filter((r) => r.status === "done" || r.status === "failed");
      $("#btPast", el).innerHTML = done.length ? `<div class="section-title">Earlier runs</div><div class="list">${done.map((r) => `
        <div class="list-row" data-run="${r.id}" style="cursor:pointer;${r.id === selected ? "background:var(--raised)" : ""}">
          <div><b>${esc(r.persona)}</b> <span class="muted">· ${esc(r.title)} · ${r.symbols.map(esc).join(", ")} · ${r.bars.toLocaleString("en-US")} bars${r.walk_forward ? " · walk-forward" : ""}</span>
            <small>${r.status === "failed" ? `Failed: ${esc(r.error)}` : `Buy and hold ${fmt.pct(r.summary.buy_hold_return)} · drawdown ${fmt.pct(r.summary.max_drawdown)} · ${r.summary.trades} fills`}</small></div>
          <span class="${r.status === "done" ? fmt.tone(r.summary.return) : "down"}">${r.status === "done" ? fmt.pct(r.summary.return) : "failed"}</span></div>`).join("")}</div>` : "";
      $$("[data-run]", el).forEach((row) => row.addEventListener("click", async () => {
        selected = row.dataset.run;
        detail = await api(`/api/backtests/${selected}`);
        renderResult(); renderPast();
        $("#btResult", el).scrollIntoView({ behavior: "smooth", block: "start" });
      }));
    };

    const hear = async (msg) => {
      if (msg.topic !== "backtest") return;
      const run = msg.data;
      const i = runs.findIndex((r) => r.id === run.id);
      if (i >= 0) runs[i] = run; else runs.unshift(run);
      renderRun(run);
      if (run.status === "done") {
        selected = run.id;
        detail = await api(`/api/backtests/${run.id}`);
        renderResult(); renderPast();
        toast(`Backtest finished: ${fmt.pct(run.summary.return)}`);
      } else if (run.status === "failed") renderPast();
    };
    onMsg.add(hear);
    renderForm(); renderRun(runs.find((r) => !["done", "failed"].includes(r.status))); renderResult(); renderPast();
    return { dispose: () => onMsg.delete(hear) };
  },

  async settings(el) {
    let s = await api("/api/settings");
    let n = await api("/api/notify");
    const render = () => {
      const plugins = state.overview.plugins ?? { loaded: [], errors: [] };
      el.innerHTML = `<div class="page"><h1>Settings</h1><p>Protection, notifications and how the Chair talks to you.</p>
        <div class="section-title">Protection</div>
        <div class="form">
          <label class="check"><input type="checkbox" id="exStops" ${s.exchange_stops ? "checked" : ""}><span><b>Backup stop on the exchange</b><small>After every buy, a stop order rests on the exchange just past the trader's own stop loss. If this computer sleeps or loses its connection, the exchange still closes the position. On Binance it is a stop-limit order with 1% room to fill.</small></span></label>
        </div>

        <div class="section-title">Phone notifications</div>
        <form class="form" id="nt">
          <div class="hint">Telegram can also take commands: <code>/status</code>, <code>/start</code>, <code>/stop</code> and <code>/stop close</code>. Create a bot by messaging <b>@BotFather</b> on Telegram, send it <code>/newbot</code>, and paste the token it gives you.</div>
          <label class="field"><span>Telegram bot token</span><input class="input" name="telegram_token" type="password" autocomplete="off" placeholder="${n.telegram.configured ? `Saved (${esc(n.telegram.hint)})` : "123456789:AA…"}"></label>
          ${n.telegram.configured ? (n.telegram.paired
            ? `<div class="hint ok">Paired with your Telegram chat. Only that chat can give commands.</div>`
            : `<div class="hint">Now open your bot in Telegram and send <code>/pair ${esc(n.telegram.pair_code)}</code>. Until then nobody can use it.</div>`) : ""}
          <label class="field"><span>Discord webhook (optional)</span><input class="input" name="discord_webhook" type="password" autocomplete="off" placeholder="${n.discord.configured ? "Saved" : "https://discord.com/api/webhooks/…"}"><small>Channel settings, Integrations, Webhooks, New webhook, Copy URL. Discord only receives messages.</small></label>
          <div class="field"><span>Tell me about</span><div class="toggles">${Object.entries(n.event_labels).map(([k, label]) => `<button type="button" data-ev="${k}" class="${n.events[k] ? "on" : ""}">${esc(label)}</button>`).join("")}</div></div>
          <label class="field" style="max-width:240px"><span>Daily summary at (hour)</span><input class="input num" name="summary_hour" type="number" min="0" max="23" step="1" value="${n.summary_hour}"><small>Uses this computer's clock.</small></label>
          ${n.last_error ? `<div class="hint bad">Last delivery failed: ${esc(n.last_error)}</div>` : ""}
          <div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn primary" type="submit">Save</button><button class="btn" type="button" id="ntTest">Send a test</button><button class="btn" type="button" id="ntSummary">Send the summary now</button>
            ${n.telegram.configured ? `<button class="btn danger" type="button" id="ntClearTg">Remove Telegram</button>` : ""}${n.discord.configured ? `<button class="btn danger" type="button" id="ntClearDc">Remove Discord</button>` : ""}</div>
        </form>

        <div class="section-title">The Chair</div>
        <form class="form" id="st">
          <div class="hint">Without a key the Chair answers from rules: instant, free and offline. With an Anthropic API key it writes its answers with Claude, from the same facts.</div>
          <label class="field"><span>Anthropic API key</span><input class="input" name="claude_key" type="password" autocomplete="off" placeholder="${s.claude.configured ? `Saved (${esc(s.claude.key_hint)})` : "sk-ant-…"}"><small>Encrypted on this computer. Usage is billed to this key.</small></label>
          <label class="field"><span>Model</span><input class="input" name="model" value="${esc(s.claude.model)}"></label>
          <label class="field" style="max-width:240px"><span>Briefing every (minutes)</span><input class="input num" name="briefing_minutes" type="number" min="1" step="1" value="${s.briefing_minutes}"><small>The Chair stays quiet when nothing changed.</small></label>
          <div class="hint">With a key set, each question sends the market votes, analyst readings and bot results to Anthropic. Exchange keys and account details are never sent.</div>
          <div style="display:flex;gap:8px"><button class="btn primary" type="submit">Save</button>${s.claude.configured ? `<button class="btn danger" type="button" id="clearKey">Remove key</button>` : ""}</div>
        </form>

        <div class="section-title">Your data</div>
        <div class="form">
          <div class="hint">Every buy and sell with time, price, fee and result, ready for a spreadsheet or a tax tool.</div>
          <div><a class="btn" href="/api/export/trades.csv" download>Export all trades (CSV)</a></div>
        </div>

        <div class="section-title">Strategy plugins</div>
        <div class="form">
          <div class="hint">Drop a <code>.py</code> file with your own analyst or trader into <code>${esc(plugins.folder ?? "strategies")}</code> and restart. Start from <code>_example_analyst.py</code> in that folder. Plugins run with full access to this computer: only use files you have read.</div>
          ${plugins.loaded.length ? `<div class="hint ok">Loaded: ${plugins.loaded.map(esc).join(", ")}</div>` : `<small class="muted">No plugins loaded.</small>`}
          ${plugins.errors.map((e) => `<div class="hint bad">${esc(e)}</div>`).join("")}
          ${state.overview.skipped_bots?.length ? `<div class="hint bad">Not loaded because their plugin file is missing: ${state.overview.skipped_bots.map(esc).join(", ")}</div>` : ""}
        </div>
        <div class="about">Quorum ${esc(state.overview.version ?? "")} · <a href="https://github.com/DushaneW/trade-bot-AI/releases" target="_blank" rel="noopener">What's new</a> · <a href="https://github.com/DushaneW/trade-bot-AI/issues/new/choose" target="_blank" rel="noopener">Report a problem</a>
          ${state.overview.auth ? ` · <a href="/logout">Sign out</a>` : ""}</div>
      </div>`;
      $("#exStops", el).addEventListener("change", async (e) => {
        try {
          s = await api("/api/settings", { method: "POST", body: { exchange_stops: e.target.checked } });
          toast(s.exchange_stops ? "Backup stops on. Open positions get one within a minute." : "Backup stops off. Resting stops were cancelled.");
        } catch (err) { toast(err.message, true); e.target.checked = !e.target.checked; }
      });
      $$("[data-ev]", el).forEach((b) => b.addEventListener("click", () => { n.events[b.dataset.ev] = !n.events[b.dataset.ev]; b.classList.toggle("on"); }));
      $("#nt", el).addEventListener("submit", async (e) => {
        e.preventDefault();
        const f = new FormData(e.target);
        const body = { events: n.events, summary_hour: Number(f.get("summary_hour")) };
        if (f.get("telegram_token")) body.telegram_token = f.get("telegram_token");
        if (f.get("discord_webhook")) body.discord_webhook = f.get("discord_webhook");
        try { n = await api("/api/notify", { method: "POST", body }); toast("Saved"); render(); } catch (err) { toast(err.message, true); }
      });
      $("#ntSummary", el).addEventListener("click", async () => {
        try { await api("/api/notify/summary", { method: "POST" }); toast("Summary sent"); } catch (err) { toast(err.message, true); }
      });
      $("#ntTest", el).addEventListener("click", async () => {
        try { await api("/api/notify/test", { method: "POST" }); toast("Test message sent"); } catch (err) { toast(err.message, true); }
      });
      $("#ntClearTg", el)?.addEventListener("click", async () => { n = await api("/api/notify", { method: "POST", body: { telegram_token: "" } }); toast("Telegram removed"); render(); });
      $("#ntClearDc", el)?.addEventListener("click", async () => { n = await api("/api/notify", { method: "POST", body: { discord_webhook: "" } }); toast("Discord removed"); render(); });
      $("#st", el).addEventListener("submit", async (e) => {
        e.preventDefault();
        const f = new FormData(e.target);
        try {
          s = await api("/api/settings", { method: "POST", body: { claude_key: f.get("claude_key") || undefined, model: f.get("model"), briefing_minutes: Number(f.get("briefing_minutes")) } });
          toast(s.claude.configured ? "Saved. The Chair now writes with Claude." : "Saved");
          render();
        } catch (err) { toast(err.message, true); }
      });
      $("#clearKey", el)?.addEventListener("click", async () => { s = await api("/api/settings", { method: "POST", body: { clear_key: true } }); toast("Key removed"); render(); });
    };
    render();
    return {};
  },
};

const REGIME_LABEL = { trend: "Trending", revert: "Mean-reverting", noise: "No edge (random walk)", shock: "Shock: no new entries" };

function stateNote(st) {
  if (!st) return "State: needs 300 closed candles";
  const sign = (v) => `${v >= 0 ? "+" : "−"}${Math.abs(v).toFixed(1)}`;
  return `${REGIME_LABEL[st.regime] ?? st.regime} · volatility ${(st.sigma * 100).toFixed(2)}%/bar (${Math.exp(st.vol).toFixed(1)}× normal) · `
    + `Hurst ${st.hurst.toFixed(2)} · drift t ${sign(st.drift)} · jumps ${Math.exp(st.tails).toFixed(1)}× Gaussian`
    + (st.shift > 0.3 ? " · distribution has shifted" : "");
}

function learnedNote(m) {
  if (!m.learned_from) return "Learned model: waiting for its first outcomes";
  if (!m.learned_share) return `Learned model: still learning, ${m.learned_from} outcomes so far, no say in the vote yet`;
  return `Learned model ${fmt.dir(m.learned ?? 0)} · earned ${Math.round(m.learned_share * 100)}% of the vote from ${m.learned_from} outcomes`;
}

const LIMIT_FIELDS = ["stop_loss_pct", "max_drawdown_pct", "daily_loss_pct", "max_position_pct", "weekly_loss_pct"];

function postmortemCard(p) {
  if (!p || !p.category) return "";
  const tone = { A: "", B: "", C: "bad", D: "bad" }[p.category];
  return `<div class="card open"><div class="card-head">Post-mortem: ${esc(p.title)}<span class="meta">class ${p.category}</span></div><div class="card-body"><div>
    <div class="item" style="grid-template-columns:1fr"><div>${p.evidence.map((e) => `<div class="sub"><span>${esc(e)}</span></div>`).join("")}</div></div>
    <div class="item" style="grid-template-columns:1fr"><div><b>Do not change</b><div class="sub"><span>${p.do_not_change.map(esc).join("; ")}</span></div></div></div>
    <div class="item" style="grid-template-columns:1fr"><div><b>Test offline next</b><div class="sub"><span>${p.hypotheses.map(esc).join(" ")}</span></div></div></div>
    <div class="item ${tone}" style="grid-template-columns:1fr"><div><b>Rule</b><div class="sub"><span>${esc(p.knowledge.rule)} Holds until: ${esc(p.knowledge.invalidated_when)}</span></div></div></div>
  </div></div></div>`;
}

const VERDICT = {
  reject: ["Rejected", "bad", "Do not trade this."],
  rebuild: ["Needs work", "", "Not proven yet. Change it or test it on more history."],
  trial: ["Cleared for a small trial", "ok", "Survived the attacks below. Next step: real money, but a small budget first."],
};

function auditCard(a) {
  if (!a) return "";
  const [label, tone, advice] = VERDICT[a.verdict];
  const worst = a.sensitivity.length ? a.sensitivity.reduce((x, y) => (y.return < x.return ? y : x)) : null;
  return `<div class="hint ${tone}" style="margin-bottom:12px"><b>${label}.</b> ${advice}${a.reasons.length ? ` Why: ${a.reasons.map(esc).join("; ")}.` : ""}</div>
    <div class="card open" style="margin-bottom:12px"><div class="card-head">Trying to break it<span class="meta">audit</span></div><div class="card-body"><div>
      <div class="item" style="grid-template-columns:minmax(0,1fr) auto"><div><b>Against random entries</b><div class="sub"><span>Same risk rules, entries by coin flip, 40 runs. Median ${fmt.pct(a.random_median)}, best ${fmt.pct(a.random_best)}</span></div></div><span>p = ${a.p_value.toFixed(2)}</span></div>
      <div class="item" style="grid-template-columns:minmax(0,1fr) auto"><div><b>Without its best 5% of trades</b><div class="sub"><span>Is the result a few lucky trades?</span></div></div><span class="${fmt.tone(a.without_best_5pct)}">${fmt.pct(a.without_best_5pct)}</span></div>
      ${worst ? `<div class="item" style="grid-template-columns:minmax(0,1fr) auto"><div><b>Parameters moved 15%</b><div class="sub"><span>Worst case: ${esc(worst.param)} = ${+worst.value.toFixed(3)}</span></div></div><span class="${fmt.tone(worst.return)}">${fmt.pct(worst.return)}</span></div>` : ""}
    </div></div></div>`;
}

// Per-trade statistics from stats.describe, in words the owner can check.
function edgeCard(e, title) {
  if (!e || e.trades < 2) return "";
  const pct = (v, d = 2) => `${v >= 0 ? "+" : "−"}${Math.abs(v * 100).toFixed(d)}%`;
  const rows = [
    ["Growth per trade", `${pct(e.geometric)} <span class="muted">(average ${pct(e.arithmetic)})</span>`, "Compounded, which is what your balance sees; the plain average is always higher"],
    ["95% interval", `${pct(e.ci_low)} to ${pct(e.ci_high)}`, e.ci_low > 0 ? "Above zero: the edge is unlikely to be luck" : "Includes zero: no proof of an edge yet"],
    ["Chance the edge is real", `${(e.psr * 100).toFixed(1)}%`, e.dsr !== e.psr ? `${(e.dsr * 100).toFixed(1)}% after correcting for the settings tried` : "Probabilistic Sharpe ratio"],
    ["Shape", `skew ${e.skew >= 0 ? "+" : "−"}${Math.abs(e.skew).toFixed(2)}, kurtosis ${e.kurtosis.toFixed(1)}`, "Kurtosis 3 is a normal curve; above it, extreme trades come more often"],
    ["Trades needed", e.trades_needed ? `${e.trades_needed}` : "n/a", e.trades_needed ? `to be 95% sure at this rate; ${e.trades} so far` : "No positive average to test yet"],
    ["Sizing", e.trades >= 30 ? `¼ Kelly ×${Math.max(0.25, Math.min(1.25, e.kelly)).toFixed(2)}` : "Form only", e.trades >= 30 ? "From the lower bound of the average, so a lucky streak does not inflate it" : "Kelly sizing starts at 30 closed trades"],
  ];
  return `<div class="card open"><div class="card-head">${esc(title)}<span class="meta">${e.trades} closed trades</span></div><div class="card-body"><div>
    ${rows.map(([k, v, hint]) => `<div class="item" style="grid-template-columns:minmax(0,1fr) auto"><div><b>${k}</b><div class="sub"><span>${hint}</span></div></div><span>${v}</span></div>`).join("")}
  </div></div></div>`;
}

function statusTag(a) {
  if (!a.status) return `<span class="tag">checking</span>`;
  if (!a.status.ok) return `<span class="tag bad">not working</span>`;
  if (a.data_age > 180 && state.overview?.running) return `<span class="tag bad" title="Open positions keep their exchange stops">no prices for ${Math.round(a.data_age / 60)} min</span>`;
  if (!a.status.can_trade) return `<span class="tag">prices only</span>`;
  return `<span class="tag ok">ready</span>`;
}

// ------------------------------------------------------------------ charts

// The SVG stretches to its box, so whatever has to stay round (the end dot, the hover readout) is HTML laid over
// it in percentages. A chart reveals itself only the first time its key is seen: the markets page re-renders
// every few seconds and would otherwise replay the reveal on each refresh.
const drawnPlots = new Set();
const plots = new Map();

function plot({ key, series, baseline = null, height = 160, label = "", format = fmt.money, ts = null }) {
  const main = series[0].values, n = main.length;
  const w = 1000, h = height, pad = 12;
  const all = series.flatMap((s) => s.values).concat(baseline ?? []);
  const lo = Math.min(...all), hi = Math.max(...all), span = hi - lo || 1;
  const x = (i, len) => (i / (len - 1)) * w;
  const y = (v) => h - pad - ((v - lo) / span) * (h - 2 * pad);
  const line = (vs) => vs.map((v, i) => `${i ? "L" : "M"}${x(i, vs.length).toFixed(1)},${y(v).toFixed(1)}`).join("");
  const tone = series[0].tone;
  const first = !drawnPlots.has(key);
  drawnPlots.add(key);
  plots.set(key, { n, h, y, ts, format, series });

  const base = baseline == null ? "" : `<line class="base" x1="0" x2="${w}" y1="${y(baseline).toFixed(1)}" y2="${y(baseline).toFixed(1)}"/>`;
  const area = `<path class="area" d="${line(main)}L${w},${h}L0,${h}Z" fill="url(#qa-${tone})"/>`;
  const lines = series.map((s) => `<path class="ln" d="${line(s.values)}" stroke="var(--${s.tone})" stroke-width="${s.width ?? 2}"/>`).reverse().join("");
  const pct = (v) => `${((y(v) / h) * 100).toFixed(2)}%`;
  return `<div class="plot${first ? " draw" : ""}" data-plot="${esc(key)}" style="height:${height}px;--c:var(--${tone})"${label ? ` role="img" aria-label="${esc(label)}"` : ' aria-hidden="true"'}>
    <svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">${base}${area}${lines}</svg>
    ${baseline == null ? "" : `<span class="plot-base" style="top:${pct(baseline)}">${format(baseline)}</span>`}
    <i class="plot-dot" style="top:${pct(main.at(-1))}"></i>
    <i class="plot-cursor"></i><i class="plot-hover"></i><div class="plot-tip"></div></div>`;
}

let hoveredPlot = null;

function readPlot(e) {
  const box = e.target.closest?.(".plot") ?? null;
  if (hoveredPlot && hoveredPlot !== box) hoveredPlot.classList.remove("hover");
  hoveredPlot = box;
  const p = box && plots.get(box.dataset.plot);
  if (!p) return;
  const r = box.getBoundingClientRect();
  const f = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width));
  const i = Math.round(f * (p.n - 1));
  box.style.setProperty("--cx", `${((i / (p.n - 1)) * 100).toFixed(2)}%`);
  box.style.setProperty("--cy", `${((p.y(p.series[0].values[i]) / p.h) * 100).toFixed(2)}%`);
  const rows = p.series.filter((s) => s.values[i] != null)
    .map((s) => `<span><i style="background:var(--${s.tone})"></i>${s.name ? `${esc(s.name)} ` : ""}<b>${p.format(s.values[i])}</b></span>`);
  const tip = $(".plot-tip", box);
  tip.innerHTML = `${p.ts ? `<small>${fmt.day(p.ts[i])}</small>` : ""}${rows.join("")}`;
  tip.classList.toggle("flip", f > 0.62);
  box.classList.add("hover");
}

function compareChart(curve, hold, baseline) {
  if (curve.length < 2) return "";
  drawnPlots.delete("backtest"); // each run is new, even with the same settings
  return plot({ key: "backtest", height: 220, baseline, ts: curve.map((p) => p[0]), label: "Strategy equity against buy and hold",
    series: [{ name: "Strategy", values: curve.map((p) => p[1]), tone: "accent" },
             { name: "Hold", values: hold.map((p) => p[1]), tone: "faint", width: 1.5 }] });
}

function chart(key, points, baseline) {
  if (points.length < 2) return `<span class="muted">The curve appears after the first minute.</span>`;
  const values = points.map((p) => p[1]);
  return plot({ key: `eq:${key}`, baseline, ts: points.map((p) => p[0]), label: "Equity over time",
    series: [{ values, tone: values.at(-1) >= baseline ? "up" : "down" }] });
}

// Re-add a class so its animation plays again on an element that stays in the page.
function replay(node, cls) {
  node.classList.remove(cls);
  void node.offsetWidth;
  node.classList.add(cls);
}

// ------------------------------------------------------------------ terminal

// Every analyst's latest call on one market, strongest first.
function latestCalls(key) {
  const latest = new Map();
  for (const msg of state.messages) if (msg.topic === "signal" && msg.data.instrument_key === key) latest.set(msg.data.source, msg);
  const weight = (m) => Math.abs(m.data.direction) * m.data.confidence;
  return [...latest.values()].sort((a, b) => weight(b) - weight(a));
}

const short = (v) => {
  const a = Math.abs(v);
  if (!a) return "0";
  return a >= 1e6 ? `${(v / 1e6).toFixed(1)}M` : a >= 1e4 ? `${(v / 1e3).toFixed(1)}K` : a >= 100 ? v.toFixed(0)
    : a >= 10 ? v.toFixed(1) : a >= 1 ? v.toFixed(2) : v.toFixed(3);
};

function roundSteps(lo, hi, count) {
  const raw = (hi - lo) / count;
  if (!(raw > 0)) return [];
  const p = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].find((m) => m * p >= raw) * p;
  const out = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) out.push(v);
  return out;
}

// Merge footprint levels into groups of `k` steps so every row stays tall enough to read.
function mergeLevels(levels, step, k) {
  if (k <= 1) return levels;
  const out = new Map();
  for (const [price, bid, ask] of levels) {
    const p = Math.floor(price / (step * k) + 1e-9) * step * k;
    const row = out.get(p) ?? [p, 0, 0];
    row[1] += bid; row[2] += ask;
    out.set(p, row);
  }
  return [...out.values()].sort((a, b) => b[0] - a[0]);
}

// Book levels grouped to the chart's price step, best first.
function groupBook(levels, step, down) {
  const out = new Map();
  for (const [price, size] of levels) {
    const p = step ? (down ? Math.floor(price / step + 1e-9) : Math.ceil(price / step - 1e-9)) * step : price;
    out.set(p, (out.get(p) ?? 0) + size);
  }
  return [...out.entries()];
}

function terminalView(el, params) {
  const markets = Object.keys(state.overview?.markets ?? {});
  let key = params.get("key") ?? markets[0];
  if (!key) {
    el.innerHTML = `<div class="empty">No market is watched yet. Connect an account and add a trader first.</div>`;
    return {};
  }
  let tf = params.get("tf");
  let mode = local.get("termMode", "footprint");
  let data = null, busy = false, error = "";
  const view = { barW: 14, offset: 0 };  // offset: bars scrolled back from the latest
  const mouse = { x: -1, y: -1, inside: false, drag: null };

  el.innerHTML = `<div class="term">
    <div class="term-bar">
      <select class="input term-key" id="tm-key" aria-label="Market"></select>
      <div class="seg" id="tm-tf"></div>
      <div class="seg" id="tm-mode"><button data-mode="footprint">Footprint</button><button data-mode="candles">Candles</button></div>
      <span class="term-ohlc" id="tm-ohlc"></span>
      <span class="term-status" id="tm-status"></span>
    </div>
    <div class="term-main">
      <div class="term-chart"><canvas id="tm-canvas"></canvas></div>
      <aside class="term-side">
        <div class="dom-head" id="dom-head"></div>
        <div class="dom" id="dom"></div>
        <div class="term-council" id="tm-council"></div>
      </aside>
    </div></div>`;
  const cv = $("#tm-canvas", el), ctx = cv.getContext("2d");

  let listed = "";
  const listMarkets = () => {
    // Markets appear in the overview as their first prices arrive, so the list can grow after the page opens.
    const all = Object.keys(state.overview?.markets ?? {});
    if (!all.includes(key)) all.unshift(key);
    if (all.join() === listed) return;
    listed = all.join();
    $("#tm-key", el).innerHTML = all.map((k) => `<option value="${esc(k)}" ${k === key ? "selected" : ""}>${esc(sym(k))} · ${esc(account(k.split(":")[0])?.name ?? "")}</option>`).join("");
  };
  listMarkets();
  const paintModes = () => $$("#tm-mode button", el).forEach((b) => b.classList.toggle("on", b.dataset.mode === mode));
  paintModes();

  const fetchData = async () => {
    if (busy) return;
    busy = true;
    try {
      data = await api(`/api/terminal?key=${encodeURIComponent(key)}${tf ? `&tf=${tf}` : ""}`);
      error = "";
      tf = data.timeframe;
    } catch (e) {
      error = e.message;
    } finally {
      busy = false;
    }
    $("#tm-tf", el).innerHTML = (data?.timeframes ?? []).map((t) => `<button data-tf="${esc(t)}" class="${t === tf ? "on" : ""}">${esc(t)}</button>`).join("");
    listMarkets();
    status();
    side();
    draw();
  };

  const status = () => {
    const s = $("#tm-status", el);
    if (error) { s.innerHTML = `<span class="down">${esc(error)}</span>`; return; }
    if (!data) { s.textContent = "Loading…"; return; }
    s.textContent = data.tape_from == null ? "This venue shares no trade tape: candles only"
      : `Order flow since ${fmt.clock(data.tape_from)}, builds while this page is open`;
  };

  // ---------------------------------------------------------------- order book and council
  const side = () => {
    const b = data?.book, last = data?.candles.at(-1)?.[4];
    if (!b || !b.bids.length || !b.asks.length) {
      $("#dom-head", el).innerHTML = `<b>Order book</b>`;
      $("#dom", el).innerHTML = `<div class="muted dom-none">${data ? "This venue publishes no order book." : ""}</div>`;
    } else {
      const rows = 22;
      const asks = groupBook(b.asks, data.step, false).slice(0, rows).reverse();
      const bids = groupBook(b.bids, data.step, true).slice(0, rows);
      const max = Math.max(...asks.map((r) => r[1]), ...bids.map((r) => r[1]));
      const bidSum = bids.reduce((t, r) => t + r[1], 0), askSum = asks.reduce((t, r) => t + r[1], 0);
      const obi = (bidSum - askSum) / (bidSum + askSum || 1);
      const spread = b.asks[0][0] - b.bids[0][0];
      const row = (price, size, sideName) => `<div class="dom-row ${sideName}${last != null && Math.abs(price - last) < (data.step || 0) / 2 ? " last" : ""}">
          <span class="dom-bid">${sideName === "bid" ? short(size) : ""}</span><span class="dom-price">${fmt.price(price)}</span><span class="dom-ask">${sideName === "ask" ? short(size) : ""}</span>
          <i style="width:${((size / max) * 100).toFixed(1)}%"></i></div>`;
      $("#dom-head", el).innerHTML = `<b>Order book</b><span class="${fmt.tone(obi)}" title="Bid size against ask size over the levels shown">OBI ${fmt.pct(obi)}</span><span class="muted">spread ${fmt.price(spread)}</span>`;
      $("#dom", el).innerHTML = asks.map(([p, s]) => row(p, s, "ask")).join("") + `<div class="dom-mid">${fmt.price(last)}</div>` + bids.map(([p, s]) => row(p, s, "bid")).join("");
    }
    const m = state.overview?.markets?.[key];
    if (!m) { $("#tm-council", el).innerHTML = ""; return; }
    const d = Math.max(-1, Math.min(1, m.direction));
    const calls = latestCalls(key).filter((c) => c.data.kind !== "risk").slice(0, 5);
    $("#tm-council", el).innerHTML = `<div class="tc-head"><b>Council ${fmt.dir(d)}</b><span class="chip regime-${m.state?.regime ?? "none"}">${esc(REGIME_LABEL[m.state?.regime] ?? "Measuring")}</span></div>
      <div class="lean big"><span style="left:${d >= 0 ? 50 : 50 + d * 50}%;width:${Math.abs(d) * 50}%;background:${d >= 0 ? "var(--up)" : "var(--down)"}"></span></div>
      ${m.risk_off > 0.3 ? `<small class="down">Risk warnings ${Math.round(m.risk_off * 100)}%</small>` : ""}
      ${calls.map((c) => `<div class="tc-call"><span>${esc(c.data.bot_name ?? bot(c.data.source)?.name ?? "")}</span><span class="muted">${esc(c.data.note)}</span><b class="${fmt.tone(c.data.direction)}">${fmt.dir(c.data.direction)}</b></div>`).join("")}`;
  };

  // ---------------------------------------------------------------- chart
  const draw = () => {
    const dpr = window.devicePixelRatio || 1;
    const W = cv.clientWidth, H = cv.clientHeight;
    if (!W || !H) return;
    if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const css = getComputedStyle(document.documentElement);
    const c = (n) => css.getPropertyValue(n).trim();
    const C = { bg: c("--bg"), line: c("--line-soft"), grid: c("--line"), text: c("--text"), muted: c("--muted"), faint: c("--faint"), up: c("--up"), down: c("--down"), accent: c("--accent"), raised: c("--raised") };
    ctx.fillStyle = C.bg;
    ctx.fillRect(0, 0, W, H);
    const candles = data?.candles ?? [];
    if (!candles.length) return;
    const fp = data.footprint ?? {};
    const showFlow = mode === "footprint" && Object.keys(fp).length > 0;

    const AX = 78, TX = 22, ROW = 17, statsH = showFlow ? ROW * 4 : 0;
    const x1 = W - AX, y0 = 10, yEnd = H - TX - statsH, volTop = yEnd - (yEnd - y0) * 0.14, y1 = showFlow ? yEnd - 4 : volTop - 6;
    const n = candles.length, bw = view.barW;
    const right = n - 1 - Math.round(view.offset), gap = 56; // room after the latest bar for its countdown
    const count = Math.ceil(x1 / bw) + 1;
    const from = Math.max(0, right - count), to = Math.min(n - 1, right);
    const cx = (i) => x1 - gap - (right - i + 0.5) * bw;

    let lo = Infinity, hi = -Infinity, vmax = 0;
    for (let i = from; i <= to; i++) { lo = Math.min(lo, candles[i][3]); hi = Math.max(hi, candles[i][2]); vmax = Math.max(vmax, candles[i][5]); }
    if (!Number.isFinite(lo)) return;
    const padP = (hi - lo) * 0.06 || hi * 0.001;
    lo -= padP; hi += padP;
    const y = (p) => y0 + ((hi - p) / (hi - lo)) * (y1 - y0);
    const priceAt = (py) => hi - ((py - y0) / (y1 - y0)) * (hi - lo);

    // grid and price axis
    ctx.font = "11px ui-monospace, Consolas, monospace";
    ctx.textBaseline = "middle";
    for (const p of roundSteps(lo, hi, Math.max(3, Math.floor((y1 - y0) / 56)))) {
      ctx.fillStyle = C.line; ctx.fillRect(0, Math.round(y(p)) + 0.5, x1, 1);
      ctx.fillStyle = C.faint; ctx.textAlign = "left"; ctx.fillText(fmt.price(p), x1 + 8, y(p));
    }
    // time axis
    const day = data.bar_ms >= 86_400_000;
    const every = Math.max(1, Math.ceil(84 / bw));
    ctx.textAlign = "center";
    for (let i = to - ((to % every) + every) % every; i >= from; i -= every) {
      const t = new Date(candles[i][0]);
      const label = day || (t.getHours() === 0 && t.getMinutes() === 0) ? t.toLocaleDateString("en-GB", { day: "numeric", month: "short" }) : fmt.clock(candles[i][0]);
      ctx.fillStyle = C.line; ctx.fillRect(Math.round(cx(i)) + 0.5, y0, 1, yEnd - y0);
      ctx.fillStyle = C.faint; ctx.fillText(label, cx(i), H - TX / 2);
    }

    ctx.save();
    ctx.beginPath(); ctx.rect(0, 0, x1, yEnd); ctx.clip();

    // volume
    if (!showFlow) {
      for (let i = from; i <= to; i++) {
        const [, o, , , cl, v] = candles[i];
        const h = vmax ? (v / vmax) * (yEnd - volTop) : 0;
        ctx.fillStyle = cl >= o ? C.up : C.down;
        ctx.globalAlpha = 0.28;
        ctx.fillRect(cx(i) - bw * 0.35, yEnd - h, Math.max(1, bw * 0.7), h);
      }
      ctx.globalAlpha = 1;
    }

    // candles and footprints
    const cellH = data.step ? (data.step / (hi - lo)) * (y1 - y0) : 0;
    const k = cellH ? Math.max(1, Math.ceil(13 / cellH)) : 1;
    for (let i = from; i <= to; i++) {
      const [ts, o, h, l, cl] = candles[i];
      const tone = cl >= o ? C.up : C.down;
      const bar = fp[ts];
      if (showFlow && bar && bw >= 46) {
        const levels = mergeLevels(bar.levels, data.step, k);
        const rowH = data.step * k / (hi - lo) * (y1 - y0);
        const left = cx(i) - bw / 2 + 6, width = bw - 9;
        const most = Math.max(...levels.map((r) => Math.max(r[1], r[2])));
        const poc = levels.reduce((a, r) => (r[1] + r[2] > a[1] + a[2] ? r : a));
        const buys = new Set(bar.buy_imbalance.map((p) => Math.floor(p / (data.step * k) + 1e-9)));
        const sells = new Set(bar.sell_imbalance.map((p) => Math.floor(p / (data.step * k) + 1e-9)));
        // body strip on the left edge
        ctx.fillStyle = tone;
        ctx.fillRect(left - 5, y(Math.max(o, cl)), 3, Math.max(1, Math.abs(y(o) - y(cl))));
        ctx.fillRect(left - 4, y(h), 1, y(l) - y(h));
        ctx.font = `${Math.min(11, Math.max(9, rowH - 3))}px ui-monospace, Consolas, monospace`;
        for (const row of levels) {
          const [p, bid, ask] = row;
          const top = y(p + data.step * k), hgt = Math.max(1, rowH - 1);
          ctx.globalAlpha = 0.12 + 0.55 * (bid / most);
          ctx.fillStyle = C.down; ctx.fillRect(left, top, width / 2, hgt);
          ctx.globalAlpha = 0.12 + 0.55 * (ask / most);
          ctx.fillStyle = C.up; ctx.fillRect(left + width / 2, top, width / 2, hgt);
          ctx.globalAlpha = 1;
          if (row === poc) { ctx.strokeStyle = C.accent; ctx.lineWidth = 1.5; ctx.strokeRect(left + 0.5, top + 0.5, width - 1, hgt - 1); }
          if (rowH >= 11 && bw >= 64) {
            const g = Math.floor(p / (data.step * k) + 1e-9);
            ctx.textAlign = "right"; ctx.fillStyle = sells.has(g) ? "#ff8a80" : C.text;
            ctx.font = `${sells.has(g) ? "700 " : ""}${Math.min(11, Math.max(9, rowH - 3))}px ui-monospace, Consolas, monospace`;
            ctx.fillText(short(bid), left + width / 2 - 3, top + hgt / 2);
            ctx.textAlign = "left"; ctx.fillStyle = buys.has(g) ? "#7ff0b6" : C.text;
            ctx.font = `${buys.has(g) ? "700 " : ""}${Math.min(11, Math.max(9, rowH - 3))}px ui-monospace, Consolas, monospace`;
            ctx.fillText(short(ask), left + width / 2 + 3, top + hgt / 2);
          }
        }
      } else {
        const bodyW = Math.max(1, Math.min(bw * 0.7, bw - 2));
        ctx.fillStyle = tone;
        ctx.fillRect(Math.round(cx(i)), y(h), 1, Math.max(1, y(l) - y(h)));
        ctx.fillRect(cx(i) - bodyW / 2, y(Math.max(o, cl)), bodyW, Math.max(1, Math.abs(y(o) - y(cl))));
      }
    }

    // what the traders did and hold here
    const fills = state.messages.filter((m) => m.topic === "fill" && m.data.instrument_key === key && m.ts >= candles[from][0]);
    const barOf = (ts) => { let a = 0, b = n - 1; while (a < b) { const mid = (a + b + 1) >> 1; if (candles[mid][0] <= ts) a = mid; else b = mid - 1; } return a; };
    for (const f of fills) {
      const i = barOf(f.ts), buy = f.data.side === "buy";
      const px = cx(i), py = buy ? y(candles[i][3]) + 12 : y(candles[i][2]) - 12;
      ctx.fillStyle = buy ? C.up : C.down;
      ctx.beginPath();
      ctx.moveTo(px, buy ? py - 6 : py + 6); ctx.lineTo(px - 6, buy ? py + 4 : py - 4); ctx.lineTo(px + 6, buy ? py + 4 : py - 4);
      ctx.fill();
    }
    ctx.restore();

    const tag = (py, text, color, ink = "#fff") => {
      if (py < y0 || py > y1) return;
      ctx.fillStyle = color; ctx.fillRect(x1, py - 9, AX, 18);
      ctx.fillStyle = ink; ctx.textAlign = "left"; ctx.font = "11px ui-monospace, Consolas, monospace"; ctx.fillText(text, x1 + 6, py);
    };
    const hline = (py, color, dash) => {
      if (py < y0 || py > y1) return;
      ctx.strokeStyle = color; ctx.lineWidth = 1; ctx.setLineDash(dash);
      ctx.beginPath(); ctx.moveTo(0, Math.round(py) + 0.5); ctx.lineTo(x1, Math.round(py) + 0.5); ctx.stroke(); ctx.setLineDash([]);
    };
    for (const b of state.overview?.bots ?? []) {
      const pos = b.positions?.[key];
      if (!pos) continue;
      hline(y(pos.avg_price), C.accent, [6, 4]);
      ctx.fillStyle = C.accent; ctx.textAlign = "left"; ctx.font = "11px system-ui, sans-serif";
      ctx.fillText(`${b.name} ${pos.qty > 0 ? "long" : "short"} ${fmt.qty(Math.abs(pos.qty))}`, 8, y(pos.avg_price) - 9);
      if (pos.stop_price) {
        hline(y(pos.stop_price), C.down, [2, 4]);
        ctx.fillStyle = C.down; ctx.fillText(`${b.name} stop`, 8, y(pos.stop_price) - 9);
        tag(y(pos.stop_price), fmt.price(pos.stop_price), C.down);
      }
      tag(y(pos.avg_price), fmt.price(pos.avg_price), C.accent, "#1d1b19");
    }

    // last price, with time left in the bar
    const last = candles[n - 1];
    const lastTone = last[4] >= last[1] ? C.up : C.down;
    hline(y(last[4]), lastTone, [1, 3]);
    tag(y(last[4]), fmt.price(last[4]), lastTone);
    if (data.bar_ms) {
      const left = Math.max(0, last[0] + data.bar_ms - Date.now());
      const mm = Math.floor(left / 60000), ss = Math.floor((left % 60000) / 1000);
      if (y(last[4]) + 18 < y1) { ctx.fillStyle = lastTone; ctx.globalAlpha = 0.75; ctx.fillRect(x1, y(last[4]) + 9, AX, 16); ctx.globalAlpha = 1; ctx.fillStyle = "#fff"; ctx.fillText(`${mm}:${String(ss).padStart(2, "0")}`, x1 + 6, y(last[4]) + 17); }
    }

    // order-flow table under the chart
    if (showFlow) {
      const top = yEnd;
      const names = ["Volume", "Delta", "Delta %", "Session Δ"];
      ctx.font = "10.5px ui-monospace, Consolas, monospace";
      names.forEach((nm, r) => {
        ctx.fillStyle = C.line; ctx.fillRect(0, top + r * ROW, W, 1);
        ctx.fillStyle = C.muted; ctx.textAlign = "left"; ctx.fillText(nm, x1 + 6, top + r * ROW + ROW / 2);
      });
      let session = 0;
      const deltas = new Map();
      for (let i = 0; i < n; i++) { const b = fp[candles[i][0]]; if (b) { session += b.delta; deltas.set(i, session); } }
      const dmax = Math.max(1e-12, ...[...deltas.keys()].filter((i) => i >= from && i <= to).map((i) => Math.abs(fp[candles[i][0]].delta)));
      ctx.save(); ctx.beginPath(); ctx.rect(0, top, x1, ROW * 4); ctx.clip();
      for (let i = from; i <= to; i++) {
        const b = fp[candles[i][0]];
        const cells = [[candles[i][5], null], b ? [b.delta, b.delta / dmax] : null, b ? [b.volume ? b.delta / b.volume : 0, b.delta / dmax] : null, b ? [deltas.get(i), deltas.get(i) >= 0 ? 0.35 : -0.35] : null];
        cells.forEach((cell, r) => {
          if (!cell) return;
          const [v, shade] = cell;
          const yy = top + r * ROW + 1;
          if (shade != null) { ctx.fillStyle = shade >= 0 ? C.up : C.down; ctx.globalAlpha = 0.12 + 0.5 * Math.min(1, Math.abs(shade)); ctx.fillRect(cx(i) - bw / 2 + 1, yy, bw - 2, ROW - 2); ctx.globalAlpha = 1; }
          if (bw >= 38) { ctx.fillStyle = C.text; ctx.textAlign = "center"; ctx.fillText(r === 2 ? `${(v * 100).toFixed(0)}%` : short(v), cx(i), yy + ROW / 2 - 1); }
        });
      }
      ctx.restore();
    }

    // crosshair and the readout of the bar under it
    const readout = $("#tm-ohlc", el);
    if (mouse.inside && mouse.x < x1 && mouse.y < yEnd) {
      ctx.strokeStyle = C.muted; ctx.setLineDash([3, 4]); ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(Math.round(mouse.x) + 0.5, y0); ctx.lineTo(Math.round(mouse.x) + 0.5, yEnd); ctx.moveTo(0, Math.round(mouse.y) + 0.5); ctx.lineTo(x1, Math.round(mouse.y) + 0.5); ctx.stroke(); ctx.setLineDash([]);
      if (mouse.y <= y1) tag(mouse.y, fmt.price(priceAt(mouse.y)), C.raised, C.text);
      const i = Math.max(from, Math.min(to, Math.round(right - (x1 - gap - mouse.x) / bw + 0.5)));
      const [ts, o, h, l, cl, v] = candles[i], b = fp[ts];
      const here = fills.filter((f) => barOf(f.ts) === i).map((f) => `${esc(bot(f.data.bot_id ?? f.data.bot)?.name ?? "")} ${f.data.side === "buy" ? "bought" : "sold"} at ${fmt.price(f.data.price)}`);
      readout.innerHTML = `<span class="muted">${fmt.day(ts)}</span> O <b>${fmt.price(o)}</b> H <b>${fmt.price(h)}</b> L <b>${fmt.price(l)}</b> C <b class="${fmt.tone(cl - o)}">${fmt.price(cl)}</b> V <b>${short(v)}</b>${b ? ` Δ <b class="${fmt.tone(b.delta)}">${short(b.delta)}</b> POC <b>${fmt.price(b.poc)}</b>` : ""}${here.length ? ` · ${here.join(", ")}` : ""}`;
    } else {
      const [ts, o, , , cl] = last;
      readout.innerHTML = `<b>${esc(sym(key))}</b> <span class="${fmt.tone(cl - o)}">${fmt.price(cl)}</span> <span class="muted">${data.timeframe} · bar opened ${fmt.clock(ts)}</span>`;
    }
  };

  // ---------------------------------------------------------------- input
  cv.addEventListener("wheel", (e) => {
    e.preventDefault();
    view.barW = Math.min(160, Math.max(3, view.barW * Math.pow(1.0015, -e.deltaY)));
    draw();
  }, { passive: false });
  cv.addEventListener("pointerdown", (e) => { mouse.drag = { x: e.clientX, offset: view.offset }; cv.setPointerCapture(e.pointerId); });
  cv.addEventListener("pointerup", () => { mouse.drag = null; });
  cv.addEventListener("pointermove", (e) => {
    const r = cv.getBoundingClientRect();
    Object.assign(mouse, { x: e.clientX - r.left, y: e.clientY - r.top, inside: true });
    if (mouse.drag) view.offset = Math.max(0, Math.min((data?.candles.length ?? 0) - 10, mouse.drag.offset + (e.clientX - mouse.drag.x) / view.barW));
    draw();
  });
  cv.addEventListener("pointerleave", () => { mouse.inside = false; draw(); });
  cv.addEventListener("dblclick", () => { view.offset = 0; draw(); });
  $("#tm-key", el).addEventListener("change", (e) => { location.hash = `#/terminal?key=${encodeURIComponent(e.target.value)}${tf ? `&tf=${tf}` : ""}`; });
  $("#tm-tf", el).addEventListener("click", (e) => {
    const b = e.target.closest("button[data-tf]");
    if (!b || b.dataset.tf === tf) return;
    tf = b.dataset.tf;
    history.replaceState(null, "", `#/terminal?key=${encodeURIComponent(key)}&tf=${tf}`);
    view.offset = 0;
    data = null;
    fetchData();
  });
  $("#tm-mode", el).addEventListener("click", (e) => {
    const b = e.target.closest("button[data-mode]");
    if (!b) return;
    mode = b.dataset.mode;
    local.set("termMode", mode);
    view.barW = mode === "footprint" ? Math.max(view.barW, 84) : 14;
    paintModes();
    draw();
  });
  if (mode === "footprint") view.barW = 84;

  const resize = new ResizeObserver(draw);
  resize.observe(cv);
  const fast = setInterval(fetchData, 2000);
  const clock = setInterval(() => { if (!mouse.inside) draw(); }, 1000); // the bar countdown
  status();
  fetchData();
  return { dispose: () => { clearInterval(fast); clearInterval(clock); resize.disconnect(); } };
}

// ------------------------------------------------------------------ router

let current = null;

async function route() {
  current?.dispose?.();
  current = null;
  listeners.clear();
  drawnPlots.clear();
  plots.clear();
  $("#side").classList.remove("open");
  $("#scrim").classList.remove("on");
  const [path, query] = (location.hash.slice(1) || "/").split("?");
  const parts = path.split("/").filter(Boolean);
  const el = $("#view");
  const fresh = el.cloneNode(false); // drop listeners bound by the previous view
  el.replaceWith(fresh);
  state.viewing = !parts.length ? CHAIR : parts[0] === "agent" ? parts[1] : null;
  renderTabs(); renderSide(); renderRail();

  let view;
  if (!parts.length) view = views.chair(fresh);
  else if (parts[0] === "agent" && parts[1]) view = await views.agent(fresh, parts[1]);
  else if (parts[0] === "markets") view = views.markets(fresh);
  else if (parts[0] === "terminal") view = terminalView(fresh, new URLSearchParams(query));
  else if (parts[0] === "activity") view = views.activity(fresh);
  else if (parts[0] === "backtest") view = await views.backtest(fresh, new URLSearchParams(query));
  else if (parts[0] === "accounts" && parts[1] === "new") view = views.connect(fresh);
  else if (parts[0] === "accounts") view = views.accounts(fresh);
  else if (parts[0] === "settings") view = await views.settings(fresh);
  else if (parts[0] === "new") view = views.create(fresh, new URLSearchParams(query).get("role") === "analyst" ? "analyst" : "trader");
  else fresh.innerHTML = `<div class="empty">That page does not exist. <a href="#/">Back to the Chair</a></div>`;

  current = view ?? null;
  if (view?.update) listeners.add(view.update);
}

// ------------------------------------------------------------------ boot

async function boot() {
  installGradients();
  document.addEventListener("pointermove", readPlot);
  onMsg.add(hearCritters);
  renderRail();
  [state.catalog, state.messages, state.chat] = await Promise.all([api("/api/catalog"), api("/api/messages?limit=3000"), api("/api/chat?limit=150")]);
  for (const m of state.messages) if (m.topic === "signal" && m.data.kind !== "risk") state.lean.set(m.data.source, m.data.direction);
  countUnread();
  await refresh();
  connect();
  window.addEventListener("hashchange", route);
  await route();
  setInterval(refresh, 3000);
}

boot().catch((err) => {
  $("#view").innerHTML = `<div class="empty">The Quorum engine is not answering (${esc(err.message)}). Start it with <code>python run.py</code> and reload.</div>`;
});
