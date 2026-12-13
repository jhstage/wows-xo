// The battle feed (index.html): renders what the local server sends. Served as its own file so
// the page's Content-Security-Policy can refuse every inline script.
const ROMAN = ["", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI"];
const CLASS_NAME = { DD: "destroyer", CA: "cruiser", BB: "battleship", CV: "carrier", SS: "submarine" };
let battles = [];
let report = null;    // the latest session report, shown between battles
let status = {};      // the feed's status: in_battle, game running, AARs queued
let viewing = null;   // key of the battle shown; null = newest
let selected = null;  // name of the enemy shown in the detail panel; null = top threat

const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const tier = t => (t ? ROMAN[t] || t : "");
const km = v => (v == null ? "" : `${+v} km`);

const clockText = s => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
const CLASS_PLURAL = { DD: "destroyer", CA: "cruiser", BB: "battleship", CV: "carrier", SS: "submarine", "?": "ship" };

function elapsed(b) {  // seconds since the battle loaded, while it is live
  return b && b.clock_t0 && b.source === "live" ? Math.max(0, (Date.now() - b.clock_t0) / 1000) : null;
}

// Operations: which waves are behind us. A wave is past a minute after its usual contact time.
function waveState(w, now) {
  if (now == null) return "";
  return now > w.contact_s + 60 ? "past" : "";
}

function nextWave(b, now) {
  const waves = (b.operation && b.operation.waves) || [];
  if (now == null) return null;
  return waves.findIndex(w => now <= w.contact_s + 60);
}

function waveMix(w) {  // by type where known ("2 gunboat destroyers"), else by class
  const t = Object.entries(w.types || {});
  return t.length ? t.map(([label, n]) => `${n} ${label}${n > 1 ? "s" : ""}`).join(", ") : mix(w.classes);
}

function mix(classes) {  // {CA: 3, DD: 1} -> "3 cruisers, 1 destroyer"
  return Object.entries(classes || {}).map(([c, n]) => `${n} ${CLASS_PLURAL[c] || c}${n > 1 ? "s" : ""}`).join(", ");
}

function clockBox(b) {
  const now = elapsed(b);
  if (now == null) return "";
  let next = "";
  const i = nextWave(b, now);
  if (b.operation && b.operation.waves && b.operation.waves.length) {
    if (i === -1) next = `<span class="nextup quiet">No more waves on record</span>`;
    else {
      const w = b.operation.waves[i], due = w.contact_s - now;
      next = `<span class="nextup">${due > 0 ? `Contact in ${clockText(due)}` : "Contact due now"}: ${esc(waveMix(w))}${w.where ? `, ${esc(w.where)}` : ""}</span>`;
    }
  }
  return `${next}<span class="clock"><small>since load</small>${clockText(now)}</span>`;
}

function mapTitle(b) {
  return (b.map_info && b.map_info.name) || mapName(b.map);
}

// Which ninth of the map (NW..SE) a point in map percentages falls in.
function cellOf(p) {
  const col = p.x < 100 / 3 ? 0 : p.x < 200 / 3 ? 1 : 2, row = p.y < 100 / 3 ? 0 : p.y < 200 / 3 ? 1 : 2;
  return ["NW", "N", "NE", "W", "C", "E", "SW", "S", "SE"][row * 3 + col];
}

// Islands at a cap, when an enemy carries stealth torpedoes: where launches come from unseen.
function ambushCells(m, b) {
  const stealth = (b.enemies || []).some(s => (s.all_facts || s.facts || []).some(f => f.cat === "torps" && f.kind === "danger"));
  if (!stealth || !m.layout) return new Set();
  const covered = new Set(m.covered || []);
  return new Set((m.layout.caps || []).map(cellOf).filter(c => covered.has(c)));
}

function minimap(m, b, phase) {
  if (!m || !m.image) return "";
  const hm = hitMap(b, phase);
  const order = ["NW", "N", "NE", "W", "C", "E", "SW", "S", "SE"];
  const covered = new Set(m.covered || []), open = new Set(m.open || []), ambush = hm ? new Set() : ambushCells(m, b);  // a warning for the battle ahead, not one fought
  const lay = m.layout;
  const contactsShown = lay && (lay.waves || []).length;
  const key = hm ? hitKey(hm)
    : [lay && lay.us ? `<b>◆</b> your spawn` : "", lay && lay.them ? `<i>◇</i> enemy, mirrored` : "",
       contactsShown ? `<i>●</i> first contact, by time` : ""].filter(Boolean).join(" · ");
  return `<div class="minimap"><img src="${esc(m.image)}" alt="">
    <div class="cells">${order.map(r => `<span class="${[covered.has(r) ? "cover" : open.has(r) ? "open" : "", ambush.has(r) ? "ambush" : ""].join(" ")}">${r}</span>`).join("")}</div>
    ${hm ? hitOverlay(hm, lay) : lay ? overlay(lay, b, m) : ""}
    <span class="legend">north up${m.size_km ? ` · ${m.size_km} km` : ""}</span>
    ${key ? `<span class="key">${key}</span>` : ""}</div>`;
}

// Operations: each wave's first sightings in earlier runs, labelled with its contact time.
// Labels that would overlap the one before are nudged down so every time stays readable.
function waveMarks(lay, b) {
  const now = elapsed(b), next = nextWave(b, now), waves = (b && b.operation && b.operation.waves) || [];
  const placed = [], dots = [], labels = [];
  for (const w of lay.waves || []) {
    const state = (waves[w.wave] && waveState(waves[w.wave], now)) || (w.wave === next ? "next" : "");
    dots.push(`<g class="wavemark ${state}">${w.points.map(p =>
      `<circle class="contact${p.edge ? " edge" : ""}" cx="${p.x}" cy="${p.y}" r="1.3"/>`).join("")}</g>`);
    let x = Math.min(94, Math.max(6, w.x)), y = Math.max(5, w.y - 2.8);
    while (placed.some(q => Math.abs(q.x - x) < 10 && Math.abs(q.y - y) < 4.4)) y += 4.4;
    placed.push({ x, y });
    labels.push(`<g class="wavemark ${state}"><text x="${x}" y="${y}">${clockText(w.contact_s)}</text></g>`);
  }
  return dots.join("") + labels.join("");  // every time label above every dot
}

// Gun ranges drawn to scale from each spawn: yours, and the longest on their team. Where they
// overlap is where you trade; where only theirs reaches, you can't shoot back.
function rings(lay, b, m) {
  if (!m || !m.size_km || !b.us) return "";
  const scale = 100 / m.size_km, out = [];
  const ours = (b.us.kb || {}).gun_range_km, from = lay.me || lay.us;
  if (ours && from) {
    out.push(`<circle class="ring us" cx="${from.x}" cy="${from.y}" r="${ours * scale}"/>`);
    const y = from.y < 50 ? from.y + ours * scale + 3.5 : from.y - ours * scale - 1.5;
    out.push(`<text class="ringlabel us" x="${from.x}" y="${y}" text-anchor="middle">your guns ${km(ours)}</text>`);
  }
  const far = (b.enemies || []).filter(s => s.kb && s.kb.gun_range_km).sort((a, c) => c.kb.gun_range_km - a.kb.gun_range_km)[0];
  if (far && lay.them) {
    const r = far.kb.gun_range_km * scale;
    out.push(`<circle class="ring them" cx="${lay.them.x}" cy="${lay.them.y}" r="${r}"/>`);
    const y = lay.them.y < 50 ? lay.them.y + r + 3.5 : lay.them.y - r - 1.5;
    out.push(`<text class="ringlabel them" x="${lay.them.x}" y="${y}" text-anchor="middle">${esc(far.name)} ${km(far.kb.gun_range_km)}</text>`);
  }
  return out.join("");
}

function mapKey(m, b, phase) {
  const items = [], rings = !hitMap(b, phase);  // the hit map draws no gun ranges
  if (rings && b.us && (b.us.kb || {}).gun_range_km && m.layout) items.push(`<span><i class="k-us"></i>your gun range</span>`);
  if (rings && m.layout && m.layout.them) items.push(`<span><i class="k-them"></i>their longest guns</span>`);
  if ((m.open || []).length) items.push(`<span><i class="k-open"></i>open water</span>`);
  if ((m.covered || []).length) items.push(`<span><i class="k-cover"></i>island cover</span>`);
  if (rings && ambushCells(m, b).size) items.push(`<span><i class="k-ambush"></i>torpedo ambush</span>`);
  return items.length ? `<p class="mapkey">${items.join("")}</p>` : "";
}

function overlay(lay, b, m) {  // caps and spawns over the minimap; coordinates are percentages
  const diamond = (p, cls, size) => `<path class="spawn ${cls}" d="M${p.x} ${p.y - size}L${p.x + size} ${p.y}L${p.x} ${p.y + size}L${p.x - size} ${p.y}Z"/>`;
  const caps = (lay.caps || []).map(c => `<g class="cap ${c.owner || ""}"><circle cx="${c.x}" cy="${c.y}" r="${c.r}"/>
    <text x="${c.x}" y="${c.y}">${esc(c.letter)}</text></g>`).join("");
  return `<svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">${rings(lay, b, m)}${caps}
    ${lay.waves ? waveMarks(lay, b) : ""}
    ${lay.them ? diamond(lay.them, "them", 3.2) : ""}
    ${lay.us ? diamond(lay.us, "us", 3.2) : ""}
    ${lay.me ? `<circle class="me" cx="${lay.me.x}" cy="${lay.me.y}" r="1.1"/>` : ""}</svg>`;
}

// After the battle: where you went and where you were hit, from the finished replay. Each line runs
// back to where the shooter was last seen; the biggest three hits carry their time.
function hitMap(b, phase) {
  const h = b.aar && b.aar.hitmap;
  return (phase === "port" || phase === "night") && h && (h.track || []).length > 1 ? h : null;
}

// The night debrief has no map panel: the last battle's hit map gets a small one under its report.
function hitPanel(b) {
  const m = b.map_info || {};
  if (!m.image || !hitMap(b, "night")) return "";
  return `<section class="panel hitp"><h2 class="title">Where you were hit<span>${esc(mapTitle(b))}</span></h2>
    ${minimap(m, b, "night")}</section>`;
}

function hitKey(h) {
  const kinds = new Set(h.hits.map(x => x.kind));
  return [`<b class="trk">—</b> your track`, kinds.has("gun") ? `<i class="gun">●</i> shells` : "",
          kinds.has("torp") ? `<i class="torp">●</i> torpedoes` : "", kinds.has("air") ? `<i class="air">●</i> aircraft` : "",
          h.sunk ? `<i>✕</i> sunk` : ""].filter(Boolean).join(" · ");
}

function hitOverlay(h, lay) {
  const caps = ((lay && lay.caps) || []).map(c => `<g class="cap ${c.owner || ""}"><circle cx="${c.x}" cy="${c.y}" r="${c.r}"/>
    <text x="${c.x}" y="${c.y}">${esc(c.letter)}</text></g>`).join("");
  const [sx, sy] = h.track[0], [ex, ey] = h.track[h.track.length - 1];
  const top = new Set([...h.hits].sort((a, c) => c.damage - a.damage).slice(0, 3));
  const shots = h.hits.filter(x => x.from).map(x =>
    `<line class="shot ${x.kind}" x1="${x.from[0]}" y1="${x.from[1]}" x2="${x.at[0]}" y2="${x.at[1]}"/>`).join("");
  const dots = h.hits.map(x => `<circle class="hit ${x.kind}" cx="${x.at[0]}" cy="${x.at[1]}" r="${(0.9 + Math.sqrt(x.damage / 1000) * 0.45).toFixed(2)}"><title>${esc(x.clock)} ${esc(x.text)}</title></circle>`).join("");
  const placed = [];  // labels that would overlap the one before are nudged down, as on the wave marks
  const times = [...top].sort((a, c) => a.at[1] - c.at[1]).map(x => {
    let lx = Math.min(95, Math.max(5, x.at[0])), ly = Math.max(4, x.at[1] - 2.6);
    while (placed.some(q => Math.abs(q.x - lx) < 8 && Math.abs(q.y - ly) < 4)) ly += 4;
    placed.push({ x: lx, y: ly });
    return `<text class="hittime" x="${lx}" y="${ly}">${esc(x.clock)}</text>`;
  }).join("");
  const end = h.sunk ? `<path class="sunk" d="M${ex - 1.8} ${ey - 1.8}L${ex + 1.8} ${ey + 1.8}M${ex + 1.8} ${ey - 1.8}L${ex - 1.8} ${ey + 1.8}"/>`
    : `<circle class="end" cx="${ex}" cy="${ey}" r="1.1"/>`;
  return `<svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">${caps}
    <polyline class="track" points="${h.track.map(p => p.join(",")).join(" ")}"/>
    <circle class="start" cx="${sx}" cy="${sy}" r="1.1"/>${shots}${dots}${end}${times}</svg>`;
}

function mapPanel(b, phase) {
  const m = b.map_info || {};
  const sub = [m.size_km ? `${m.size_km} × ${m.size_km} km` : "", m.mode || ""].filter(Boolean).join(" · ");
  const shownNotes = phase === "battle" ? (m.notes || []).filter(n => n.kind === "danger").slice(0, 2) : m.notes || [];
  const notes = (m.notes || []).length ? `${mapKey(m, b, phase)}${why(shownNotes)}` : `<p class="soon">No map entry yet. Run wows-advisor sync-maps.</p>`;
  return `
    <h2 class="title" title="${esc(m.about || "")}">${esc(mapTitle(b))}<span>${esc(sub)}</span></h2>
    <div class="mapgrid">
      ${minimap(m, b, phase)}
      <div class="mapnotes">${notes}
        ${b.map_notes && phase !== "battle" ? paragraphs(b.map_notes) : ""}
      </div>
    </div>`;
}

function mapName(raw) {
  const small = new Set(["of", "the", "del", "de", "la", "and"]);
  const words = String(raw || "Unknown map").replace(/^[a-z]?\d+_/i, "").split("_");
  return words.map((w, i) => (/[A-Z]/.test(w) || (i > 0 && small.has(w)) ? w : w.charAt(0).toUpperCase() + w.slice(1))).join(" ");
}

function startedAt(s) {  // "06.12.2026 21:36:42" -> "21:36"
  const m = /(\d{2}):(\d{2})/.exec(s || "");
  return m ? `${m[1]}:${m[2]}` : "";
}

function chips(kb) {
  if (!kb) return `<span>no notes yet</span>`;
  const out = [];
  if (kb.concealment_km) out.push(`<span title="${kb.base_concealment_km} km with no camo, skill or upgrade">seen <b>~${km(kb.concealment_km)}</b></span>`);
  for (const c of kb.consumables) {
    if (c.name === "radar" || c.name === "hydro") out.push(`<span class="spot">${c.name}${c.range_km ? ` <b>${km(c.range_km)}</b>` : ""}</span>`);
  }
  if (kb.consumables.some(c => c.name === "smoke")) out.push(`<span>smoke</span>`);
  return out.join("");
}

const ICON = id => `<svg><use href="#i-${id}"/></svg>`;

// One matchup fact as a symbol: red when it's against you, green when it's for you.
const n1 = x => String(Math.round(x * 10) / 10);  // 11.5, 9: the symbol says what unit it is

function sym(id, value, tone, title) {
  return `<span class="sym ${tone}" title="${esc(title || "")}">${ICON(id)}${value}</span>`;
}

function symbols(s) {
  const kb = s.kb || {}, facts = s.all_facts || s.facts || [];
  const fact = cat => facts.find(f => f.cat === cat);
  const tone = f => !f ? "" : f.kind === "danger" ? "bad" : f.kind === "advantage" ? "good" : "";
  const out = [];
  const spot = fact("spotting");
  out.push(kb.concealment_km ? sym("eye", n1(kb.concealment_km), tone(spot), spot ? spot.text : `Seen at ~${km(kb.concealment_km)} km`) : sym("eye", "", "none"));
  const range = fact("range");
  out.push(kb.gun_range_km ? sym("range", n1(kb.gun_range_km), tone(range), range ? range.text : `Guns ${km(kb.gun_range_km)} km`) : sym("range", "", "none"));
  const torps = fact("torps"), t = kb.torpedoes || {};
  const react = torps && /(\d+) s to react/.exec(torps.text + " " + (torps.short || ""));
  out.push(t.range_km ? sym("torp", react && tone(torps) === "bad" ? `${n1(t.range_km)}<small>/${react[1]}s</small>` : n1(t.range_km), tone(torps), torps ? torps.text : `Torpedoes ${km(t.range_km)} km`) : sym("torp", "", "none"));
  const cons = kb.consumables || [];
  const radar = cons.find(c => c.name === "radar"), hydro = cons.find(c => c.name === "hydro");
  const rf = fact("radar"), hf = fact("hydro");
  if (radar) out.push(sym("radar", radar.range_km ? n1(radar.range_km) : "", rf ? tone(rf) : "warn", rf ? rf.text : "Radar"));
  else if (hydro) out.push(sym("hydro", hydro.range_km ? n1(hydro.range_km) : "", hf ? tone(hf) : "warn", hf ? hf.text : "Hydro"));
  else out.push(sym("radar", "", "none"));
  // Armour: the worst of what its guns do to you (AP through the bow or broadside, HE through your ends).
  const arm = ["ap_bow", "ap_citadel", "he"].map(fact).filter(Boolean);
  const bad = arm.find(f => f.kind === "danger"), good = arm.find(f => f.kind === "advantage");
  out.push(bad ? sym("armor", bad.cat === "he" ? "HE" : "AP", "bad", bad.text) : good ? sym("armor", "", "good", good.text) : sym("armor", "", "none"));
  return `<span class="syms">${out.join("")}</span>`;
}

const SYMKEY = `<p class="symkey">${sym("eye", "seen at", "")}${sym("range", "guns", "")}${sym("torp", "torps/react", "")}${sym("radar", "radar", "")}${sym("armor", "pens you", "")}<span><b style="color:var(--flag)">red</b> against you, <b style="color:var(--glass)">green</b> for you</span></p>`;

// What to do about the ship: the second half of its type's note ("how it fights: what to do").
function counter(s) {
  const note = s.role && s.role.note;
  const what = note && note.includes(":") ? note.slice(note.indexOf(":") + 1).trim() : "";
  return what ? `<span class="counter"><b>Counter</b>${esc(what[0].toUpperCase() + what.slice(1))}.</span>` : "";
}

function meter(threat) {
  const cls = threat == null ? "unknown" : `t${threat}`;
  const label = threat == null ? "Threat unknown" : `Threat ${threat} of 3`;
  return `<span class="meter ${cls}" role="img" aria-label="${label}" title="${label}"><i></i><i></i><i></i></span>`;
}

function why(items, field = "text") {
  return items && items.length ? `<span class="why">${items.map(f => `<span class="${f.kind}">${esc(f[field] || f.text)}</span>`).join(" ")}</span>` : "";
}

function head(b, phase) {
  if (!b) return "";
  const us = b.us, kb = us.kb || {};
  const stats = [kb.concealment_km ? `seen ~${km(kb.concealment_km)}` : "", kb.gun_range_km ? `guns ${km(kb.gun_range_km)}` : ""].filter(Boolean).join(", ");
  return `
    <span class="map">${esc(mapTitle(b))}</span>
    <span class="mode">${esc(b.mode)} ${b.team_size}v${b.team_size} <span>${startedAt(b.started)}</span></span>
    <span class="you">You: <strong>${esc(us.name)}</strong> <span>${us.cls ? CLASS_NAME[us.cls] || us.cls : ""}${us.tier ? ` ${tier(us.tier)}` : ""}${stats ? ` · ${stats}` : ""}</span></span>
    ${phase === "port" ? `<span class="phase">In port</span>` : phase === "night" ? `<span class="phase">Night debrief</span>` : ""}`;
}

function deep(ship) {  // one threat in full: what it does, every matchup fact, its gear
  const kb = ship.kb;
  const role = ship.role;
  const who = `<div class="who">${meter(ship.threat)}<h3>${esc(ship.name)}<span>${role ? esc(role.label) : ship.cls} ${tier(ship.tier)}${ship.bot ? ", bot" : ""}</span></h3></div>`;
  // The type, and how it fights: the lesson that carries over to ships you haven't memorised.
  const how = role ? `<p class="rolenote">${esc(role.note[0].toUpperCase() + role.note.slice(1))}.</p>` : "";
  if (!kb) return `<div class="deep">${who}${how}<p class="soon">No knowledge-base entry yet (knowledge/ships).</p></div>`;
  const gear = [];
  if (kb.gun_range_km) gear.push(`Guns ${km(kb.gun_range_km)}${kb.reload_s ? `, ${kb.reload_s} s` : ""}${kb.shells.length ? ` ${kb.shells.join("/")}` : ""}`);
  if (kb.torpedoes && kb.torpedoes.range_km) gear.push(`torps ${km(kb.torpedoes.range_km)}, ${kb.torpedoes.speed_kt} kt, seen ${km(kb.torpedoes.detect_km)}${kb.torpedoes.deep_water ? ", deep-water" : ""}`);
  if (kb.bow_mm) gear.push(`bow ${kb.bow_mm} mm`);
  const cons = kb.consumables.map(c => c.name + (c.range_km ? ` ${km(c.range_km)}` : "")).join(", ");
  if (cons) gear.push(cons);
  return `<div class="deep">${who}${how}
    ${kb.gimmick ? `<p class="gim">${esc(kb.gimmick)}</p>` : ""}
    ${why((ship.all_facts || []).slice(0, 4))}
    ${ship.threat_from === "class" ? `<p class="gear">Threat from the class rule: no plane or submarine weapon data to compare.</p>` : ""}
    ${gear.length ? `<p class="gear">${esc(gear.join(" · "))}</p>` : ""}</div>`;
}

function detail(b, sel) {
  // The selected ship (top threat unless one was clicked between battles), then the next threat.
  const ships = [sel, ...b.enemies.filter(s => s !== sel && (!sel || s.name !== sel.name))].filter(Boolean).slice(0, 2);
  if (!ships.length) return `<p class="soon">${b.operation ? "No enemies on the roster at load: they arrive in scripted waves." : "No enemy ships."}</p>`;
  return `<h2 class="title">${ships.length > 1 ? "Top two threats" : "Top threat"}, in full<span>vs your ${esc(b.us.name)}</span></h2>
    ${ships.map(deep).join("")}`;
}

// Battle orders (orders.py): the plan in one glance. A job, a way to win, two ships to hunt, two
// to react to, and one order per phase; the clock lights the phase you're in.
const JOB_ICON = { radar: "radar", sonar: "hydro", eye: "eye", crosshair: "range", ripple: "torp", anchor: "armor",
                   shield: "armor", swords: "range", flame: "range", plane: "eye", lifebuoy: "armor" };

function orderPhase(o, now) {  // index of the phase the clock is in; -1 before the battle starts
  if (!o || now == null) return -1;
  let i = -1;
  (o.phases || []).forEach((p, n) => { if (now >= p.from_s) i = n; });
  return i;
}

function ordersPanel(b) {
  const o = b.orders;
  if (!o) return "";
  const at = orderPhase(o, elapsed(b));
  const line = (who, what, cls) => `<li class="${cls}"><b>${esc(who)}</b><span>${esc(what)}</span></li>`;
  const phases = (o.phases || []).map((p, n) => {
    const state = at < 0 ? (n === 0 ? "now" : "") : n < at ? "done" : n === at ? "now" : "";
    return `<li class="${state}"><small>${esc(p.name)}<i>${esc(p.left)}</i></small><span>${esc(p.order)}</span></li>`;
  }).join("");
  return `<section class="panel orders">
    <div class="job"><span class="badge">${ICON(JOB_ICON[o.icon] || "eye")}</span>
      <p><small>Your job</small><b>${esc(o.job)}</b></p></div>
    <p class="win"><small>Win by</small><b>${esc(o.win)}</b></p>
    ${o.hunt.length || o.meet.length ? `<div class="pair">
      ${o.hunt.length ? `<div class="hunt"><h3>Hunt</h3><ul>${o.hunt.map(h => line(h.ship, h.why, "")).join("")}</ul></div>` : ""}
      ${o.meet.length ? `<div class="meet"><h3>If you meet</h3><ul>${o.meet.map(m => line(m.ship, m.do, m.threat >= 3 ? "severe" : "")).join("")}</ul></div>` : ""}
    </div>` : ""}
    <ol class="phases">${phases}</ol>
  </section>`;
}

function xoPanel(b, compact = false) {
  const xo = b.xo;
  let body;
  if (!xo) body = `<p class="status">The XO briefs live battles. Run wows-advisor xo-eval to read it on past ones.</p>`;
  else if (xo.state === "off") body = `<p class="status">${esc(xo.reason)}.</p><p class="sig">${/running|no model server/.test(xo.reason) ? "Start your model server (Ollama, LM Studio...); the XO briefs the next battle." : /installed|offered/.test(xo.reason) ? "Load or pull the model in your model server, or set llm_model in config.toml." : ""}</p>`;
  else {
    const lines = (xo.briefing || []).slice(0, compact ? 3 : 4).map(l => `<li>${esc(l)}</li>`).join("");
    body = `
      ${xo.state === "thinking" ? `<p class="status">${lines ? "Updating with the battle start" : "Reading the battle"}</p>` : ""}
      ${lines ? `<ul class="lines">${lines}</ul>` : ""}
      ${xo.keys && xo.keys.length ? `<h3>Keys to victory</h3><ul class="keys">${xo.keys.map(k => `<li>${esc(k)}</li>`).join("")}</ul>` : ""}
      ${xo.targets && xo.targets.length ? `<h3>Sink first</h3><ul class="kill">${xo.targets.map(t => `<li><b>${esc(t.ship)}${t.type ? ` <small>${esc(t.type)}</small>` : ""}</b>${compact ? "" : esc(t.why)}</li>`).join("")}</ul>` : ""}
      ${xo.opening && !compact ? `<h3>Opening</h3><p class="open">${esc(xo.opening)}</p>` : ""}
      ${xo.watch ? `<p class="danger">${esc(xo.watch)}</p>` : ""}
      ${xo.model ? `<p class="sig">${esc(xo.model)}, local, ${xo.seconds} s. From the facts on this page only.</p>` : ""}`;
  }
  return `<section class="panel xo ${xo ? esc(xo.state) : ""}"><h2 class="title">Your XO</h2>${body}${goalsBlock(b, compact)}</section>`;
}

// Growth goals for this ship, measured from past after-action reports (never written by the model);
// the XO's line on how to hit them against this lineup, when it wrote one.
function goalsBlock(b, compact = false) {
  const g = (b.growth || {}).goals || [], d = (b.growth || {}).drills || [], vt = (b.growth || {}).vs_types || [];
  if (!g.length && !d.length && !vt.length && !compact) return "";
  if (compact) {  // mid-battle: the assignment from the last battle in this ship, or else the XO's goal
    const last = battles.find(x => x !== b && x.us && b.us && x.us.name === b.us.name && x.aar && x.aar.short && x.aar.short.drill);
    if (last) return assignNext(last.aar.short.drill).replace("Assignment, next battle", "Your assignment");
    const one = b.xo && b.xo.goal ? b.xo.goal : d.length ? `${d[0].threat}: ${d[0].action}` : g.length ? g[0].text : "";
    return one ? `<h3>Your goal</h3><p class="xogoal">${esc(one)}</p>` : "";
  }
  // What this lineup's types have done to you in this ship lately, measured from the damage tables.
  const types = vt.length ? `<ul class="vstypes">${vt.map(x => `<li>${esc(x.text)}</li>`).join("")}</ul>` : "";
  const rows = g.map(x => `<li><b>${esc(x.text)}</b><span class="recent">Last battles: ${esc(x.recent_text)}</span><span class="drill">${esc(x.drill)}</span></li>`).join("");
  // What cost most lately, from the hits: the change to make, then the evidence and the number to beat.
  const drills = d.map(x => `<li class="hitdrill"><b>${esc(x.threat)}: ${esc(x.action)}</b><span class="recent">${esc(x.evidence)}</span><span class="drill">${esc(x.target)}</span></li>`).join("");
  const xoGoal = b.xo && b.xo.goal ? `<p class="xogoal">${esc(b.xo.goal)}</p>` : "";
  return `<h3>Goals in ${esc((b.us || {}).name || "this ship")}</h3>${xoGoal}${types}<ul class="goals">${drills}${rows}</ul>`;
}

// In port: this ship's goals and drills, in their own panel.
function goalsPanel(b) {
  const block = goalsBlock({ ...b, xo: null });
  return block ? `<section class="panel xo">${block.replace("<h3>", '<h2 class="title">').replace("</h3>", "</h2>")}</section>` : "";
}

// A live battle first, then by start time ("dd.mm.yyyy hh:mm:ss"): a late debrief of an old battle stays in its place.
function when(b) { const m = /(\d+)\.(\d+)\.(\d+) (\d+):(\d+):(\d+)/.exec(b.started || ""); return m ? `${m[3]}${m[2]}${m[1]}${m[4]}${m[5]}${m[6]}` : ""; }
function newestFirst(a, b) { return (b.source === "live") - (a.source === "live") || when(b).localeCompare(when(a)); }

function k(n) { return n >= 1000 ? `${(n / 1000).toFixed(1)}k` : `${Math.round(n)}`; }

function debriefPanel(b) {
  const d = b.debrief;
  if (!d) return "";
  const types = (d.by_type || []).slice(0, 4).map(t => `<li><span>${esc(t.type)}</span><i style="width:${Math.round(t.share * 100)}%"></i><small>${Math.round(t.share * 100)}%</small></li>`).join("");
  const who = (d.sources || []).slice(0, 4).map(s => `<li><b>${esc(s.ship)}</b>${k(s.damage)}${s.enemy ? "" : " (ally)"} <span>${s.types.slice(0, 3).map(t => `${esc(t.type)} ${k(t.damage)}`).join(", ")}</span></li>`).join("");
  return `<section class="panel debrief"><h2 class="title">What hurt you<span>${d.taken ? `${k(d.taken)} taken, ${d.hits} hits` : "no damage taken"}</span></h2>
    ${types ? `<ul class="types">${types}</ul>` : ""}${who ? `<ul class="who">${who}</ul>` : ""}</section>`;
}

const MARK = { held: "Held", partly: "Partly", missed: "Missed" };

// The measured score at the top of the report: a stamp, what you dealt against what you took.
function scoreBlock(sc) {
  if (!sc || !sc.stamp) return "";
  const top = Math.max(sc.dealt || 0, sc.taken || 0, 1);
  const bar = (cls, label, v) => `<span class="${cls}">${label}</span><span class="${cls}"><i style="width:${Math.round((v || 0) / top * 100)}%"></i></span><small>${k(v || 0)}</small>`;
  return `<div class="score"><span class="stamp ${esc(sc.stamp)}">${esc(sc.stamp)}</span>
    <div class="tally">${bar("dealt", "Dealt", sc.dealt)}${bar("taken", "Taken", sc.taken)}</div></div>`;
}

function streakText(sc) {
  if (!sc) return "";
  if (sc.clean_streak >= 2) return `${sc.clean_streak} clean in a row`;
  if (sc.survived_streak >= 2) return `survived ${sc.survived_streak} in a row`;
  return "";
}

// Last battle's assignment, checked against this one.
function assignCheck(sc) {
  const t = sc && sc.assignment;
  if (!t) return "";
  const mark = t.passed === true ? `<span class="mark done">Done</span>` : t.passed === false ? `<span class="mark missed">Missed</span>` : `<span class="mark untested">No test</span>`;
  const how = t.passed == null ? "sunk too early to tell" : `${k(t.took)} of ${esc(t.label)}, aim under ${k(t.limit)}`;
  return `<h3>Last assignment</h3><p>${mark}${how}</p>`;
}

function ribbons(sc) {
  const r = (sc && sc.ribbons) || [];
  return r.length ? `<div class="ribbons">${r.map(x => `<span class="ribbon${/^Goal/.test(x) ? " goal" : ""}" title="${esc(x)}">${esc(x.replace(/^Goal met: ([^:]+):.*$/, "Goal met: $1"))}</span>`).join("")}</div>` : "";
}

function xoCall(a) {
  const v = a.score && a.score.xo;
  return a.xo_call ? `<h3>The XO's call</h3><p>${v ? `<span class="mark ${v}">${MARK[v]}</span>` : ""}${esc(a.xo_call)}</p>` : "";
}

function assignNext(text) {
  return text ? `<div class="assign"><b>Assignment, next battle</b><p>${esc(text.replace(/^Next battle: /, ""))}</p></div>` : "";
}

function aarPanel(b) {
  const a = b.aar;
  if (!a) return "";
  const waiting = a.state === "queued";
  const sh = a.short;
  const cost = (a.cost || []).map(c => `<li>${esc(c)}</li>`).join("");
  // Short coaching: three measured lines (verdict, what cost most and its type, one drill). Long adds the full report.
  const sc = a.score;
  const shortLines = sh ? `${sc && sc.stamp ? "" : `<p class="verdict">${esc(sh.verdict)}</p>`}
    <p class="${sh.clean ? "clean" : "trouble"}">${esc(sh.trouble)}</p>
    ${assignNext(sh.drill)}` : "";
  const sig = waiting ? (status.in_battle ? "The XO writes it when you're back in port." : "The XO is writing it.")
    : a.model ? `${esc(a.model)}, local, ${a.seconds} s${a.upgrade ? "; the report model rewrites it once the game is closed" : ""}. Checked against the replay's facts.`
    : `${a.note ? esc(a.note) + ". " : ""}Measured from the replay${a.upgrade ? "; the full report comes once the game is closed" : ""}.`;
  if (sh && (a.length === "short" || waiting)) {
    return `<section class="panel aar"><h2 class="title">After action<span>${esc(streakText(sc) || a.map || "")}</span></h2>
      ${scoreBlock(sc)}${shortLines}${assignCheck(sc)}${xoCall(a)}${ribbons(sc)}<p class="sig">${sig}</p></section>`;
  }
  return `<section class="panel aar"><h2 class="title">After action<span>${waiting ? "facts so far" : esc(streakText(sc) || a.map || "")}</span></h2>
    ${scoreBlock(sc)}
    ${sh && !(sc && sc.stamp) ? `<p class="verdict">${esc(sh.verdict)}</p>` : ""}
    ${sh && sh.clean ? `<p class="clean">${esc(sh.trouble)}</p>` : ""}
    ${cost ? `<h3>What cost you</h3><ol>${cost}</ol>` : ""}
    ${a.worked ? `<h3>What worked</h3><p class="worked">${esc(a.worked)}</p>` : ""}
    ${xoCall(a)}
    ${a.lesson ? `<p class="lesson">${esc(a.lesson)}</p>` : ""}
    ${assignCheck(sc)}
    ${sh && sh.drill ? assignNext(sh.drill) : ""}
    ${(a.goal_check || []).length ? `<h3>Goals</h3><ul class="goalcheck">${a.goal_check.map(c => `<li class="${c.met ? "met" : c.met === false ? "missed" : ""}">${esc(c.text)}</li>`).join("")}</ul>` : ""}
    ${ribbons(sc)}
    <p class="sig">${sig}</p></section>`;
}

function sessionPanel(r) {
  // Drills from the hits: the change in bold, then the evidence and the number to beat; older reports are plain lines.
  const drills = (r.practise || []).map((p, i) => {
    const d = (r.drills || [])[i];
    return d ? `<li>${esc(d.ship)}, ${esc(d.threat)}: ${esc(d.action)}.<span class="ev">${esc(d.evidence)}. ${esc(d.target)}.</span></li>` : `<li>${esc(p)}</li>`;
  }).join("");
  const ships = Object.entries(r.ships || {}).map(([name, s]) => {
    const trend = (r.trends || []).find(t => t.includes(name));
    const facts = [
      `Sunk <b>${esc(s.sunk)}</b>${s.sunk_by_type ? ` (${esc(s.sunk_by_type.join(", "))})` : ""}; per battle taken <b>${esc(s.avg_taken)}</b>, dealt <b>${esc(s.avg_dealt)}</b>`,
      s.damage_shares && s.damage_shares.length ? `Damage taken: ${esc(s.damage_shares.join(", "))}` : "",
      s.xo_call_held ? `XO's call held: <b>${esc(s.xo_call_held)}</b>` : "",
      ...(s.goals_tonight || []).map(g => `Goal: ${esc(g)}`),
    ].filter(Boolean).map(f => `<li>${f}</li>`).join("");
    return `<h3>${esc(name)}<span>${s.battles} battle${s.battles === 1 ? "" : "s"}</span></h3>${trend ? `<p class="trend">${esc(trend)}</p>` : ""}<ul>${facts}</ul>`;
  }).join("");
  return `<h2 class="title">Last session<span>${esc(r.title.replace(/^Session report: /, ""))}</span></h2>
    ${drills ? `<ol>${drills}</ol>` : ""}
    ${(r.goals_next || []).length ? `<h3>Goals, all ships</h3><ul>${r.goals_next.map(g => `<li><b>${esc(g.goal)}</b></li>`).join("")}</ul>` : ""}${ships}
    <p class="sig">${r.model ? `${esc(r.model)}, local. ` : ""}data/reports/${esc(r.file)}</p>`;
}

function goalPanel(b) {
  const op = b.operation;
  if (!op || !(op.goal || op.name) || !op.runs) return "";  // first run: the board carries the briefing
  const protect = (op.friendly || []).length ? `<p class="protect">Protect: <b>${(op.friendly || []).map(esc).join(", ")}</b></p>` : "";
  return `<section class="panel goal"><h2 class="title">${esc(op.name || "Objective")}</h2>
    ${op.goal ? `<p>${esc(op.goal)}</p>` : ""}${protect}</section>`;
}

function shipRow(s, i, sel) {
  return `
    <li class="ship${s === sel ? " sel" : ""}">
      <button type="button" data-ship="${i}" aria-pressed="${s === sel}">
        ${meter(s.threat)}
        <span class="cls">${s.cls}</span>
        <span class="tier">${tier(s.tier)}</span>
        <span class="name">${esc(s.name)}${s.bot && !s.expected && !s.role ? "<small>bot</small>" : ""}${s.role ? `<small class="role">${esc(s.role.label)}</small>` : ""}</span>
        ${symbols(s)}
        ${i < 2 && !s.expected ? counter(s) : ""}
      </button>
    </li>`;
}

// Operations: the enemies as a plotting rail, one row per wave of contact.
function contacts(b, sel) {
  const op = b.operation, now = elapsed(b);
  const waves = op.waves || [];
  const next = nextWave(b, now);
  const byWave = new Map();
  const atLoad = [];
  b.enemies.forEach((s, i) => {
    if (s.expected) {
      if (!byWave.has(s.expected.wave)) byWave.set(s.expected.wave, []);
      byWave.get(s.expected.wave).push([s, i]);
    } else atLoad.push([s, i]);
  });
  let lede = "";
  if (op.runs && !op.exact) lede = `Timeline from another difficulty of ${esc(op.name || "this operation")}, <b>${runsText(op.runs)}</b>: same waves, different ships.`;
  else if (op.runs === 1) lede = `Learned from <b>one run</b>: a first read. Times and bearings firm up as more runs are learned.`;
  else if (op.runs) lede = `Learned from <b>${runsText(op.runs)}</b>: usual contact times and bearings from your spawn.`;
  const out = [];
  if (!op.runs) out.push(learning(op, atLoad.length));
  if (atLoad.length) out.push(`<li class="wave"><div class="when"><b>Now</b><span>on the roster</span></div>
      <ol>${atLoad.map(([s, i]) => shipRow(s, i, sel)).join("")}</ol></li>`);
  waves.forEach((w, n) => {
    const state = waveState(w, now) || (n === next ? "next" : "");
    const ships = byWave.get(n) || [];
    // A wave seen in fewer runs than the operation was played may not come every time.
    const thin = op.exact && w.runs && w.runs < op.runs ? `<span class="thin">${w.runs} of ${op.runs} runs</span>` : "";
    const when = `<div class="when"><b>${clockText(w.contact_s)}</b>${w.where ? `<span>${esc(w.where)}</span>` : ""}${thin}</div>`;
    // Glanceable: past waves and those beyond the next two fold to one line while the clock runs.
    const far = now != null && next >= 0 && n > next + 1;
    if (state === "past" || far || !ships.length) {
      out.push(`<li class="wave ${state}">${when}<p class="gone">${esc(mix(w.classes))}${ships.length ? `: ${ships.map(([s]) => esc(s.name)).join(", ")}` : ""}</p></li>`);
    } else {
      out.push(`<li class="wave ${state}">${when}<ol>${ships.map(([s, i]) => shipRow(s, i, sel)).join("")}</ol></li>`);
    }
  });
  return (lede ? `<li class="lede">${lede}</li>` : "") + out.join("");
}

const runsText = n => `${n} run${n === 1 ? "" : "s"}`;

// First run of an operation: nothing learned yet. The game's own briefing and what the roster
// shows at load fill the board, so it reads as "learning", not as broken.
function learning(op, listed) {
  const friendly = op.friendly || [];
  const roster = listed
    ? `<b>${listed} enem${listed === 1 ? "y" : "ies"}</b> listed at load, below. More arrive in scripted waves.`
    : `<b>No enemies</b> listed at load: they arrive in scripted waves.`;
  return `<li class="learning">
    <h3>Learning this operation<span>no timeline yet</span></h3>
    <p>This battle's replay records when and where each enemy is first seen. Next run, the waves show here by time and on the map.</p>
    ${op.goal ? `<p class="goal-text">${esc(op.goal)}</p>` : ""}
    ${op.about ? `<p class="about">${esc(op.about)}</p>` : ""}
    <p class="roster">${roster}${friendly.length ? ` Friendly: <b>${friendly.map(esc).join(", ")}</b>.` : ""}</p>
    ${likelyLine(op.likely)}
  </li>`;
}

// First run: what other operations at this tier sent, as shares. A pattern, not this lineup.
function likelyLine(l) {
  if (!l || !l.classes) return "";
  const shares = Object.entries(l.classes).map(([c, p]) =>
    `<span class="share" style="--p:${Number(p) || 0}%"><b>${Number(p) || 0}%</b> ${esc(CLASS_PLURAL[c] || c)}s</span>`).join("");
  const types = Object.keys(l.types || {});
  const t = l.tiers || [];
  return `<div class="likely">
    <p class="lead">Likely threats<span>your other ${l.operations} operations at tier ${esc(t[0])}–${esc(t[1])}, ${l.ships} enemies</span></p>
    <p class="shares">${shares}</p>
    ${types.length ? `<p class="types">Most often: <b>${types.map(esc).join(", ")}</b>.</p>` : ""}
  </div>`;
}

function paragraphs(v) {
  const items = Array.isArray(v) ? v : String(v).split(/\n+/);
  return items.filter(Boolean).map(p => `<p style="margin-bottom:.4rem">${esc(p)}</p>`).join("");
}

// Which screen: battle stations while this battle is loaded; the night debrief once the game is closed
// and the night's report is in (unless a battle was picked); otherwise in port, on the battle just fought.
function phaseOf(b) {
  if (status.in_battle && b.source === "live") return "battle";
  if (!viewing && report && status.game === false) return "night";
  return b.debrief || b.aar ? "port" : "battle";
}

function earlierPanel(b, isNewest, phase) {
  const earlier = battles.filter(x => x !== b);
  const back = viewing && report && status.game === false
    ? `<button type="button" class="back" data-key="${esc(battles[0].key)}" data-night="1">Back to the night debrief</button>` : "";
  if (!earlier.length && !back) return "";
  return `<section class="panel earlier">${back}
    <h2 class="title">${phase === "night" ? "Tonight's battles" : isNewest ? "Earlier battles" : "Other battles"}</h2>
    <ol>${earlier.slice(0, phase === "night" ? 25 : 8).map(x => `<li><button type="button" data-key="${esc(x.key)}">
      <span class="m">${x.aar && x.aar.score && x.aar.score.stamp ? `<span class="stampmini ${esc(x.aar.score.stamp)}">${esc(x.aar.score.stamp)}</span>` : ""}${esc(mapTitle(x))}<span>${esc(x.us.name)}, ${esc(x.mode)}</span></span><span class="t">${startedAt(x.started)}</span>
    </button></li>`).join("")}</ol>
  </section>`;
}

function renderBattle(b, isNewest, phase) {
  const us = b.us, op = b.operation, now = elapsed(b);
  // In an operation the top threats are the ones still to come.
  const ahead = op && now != null ? b.enemies.filter(s => !s.expected || now <= s.expected.contact_s + 60) : b.enemies;
  const sel = b.enemies.find(s => s.name === selected) || ahead[0] || b.enemies[0];
  const flags = b.flags.map(f => `<li class="${/^Severe/.test(f) ? "severe" : /^Watch/.test(f) ? "watch" : ""}">${esc(f)}</li>`).join("");
  const board = op ? contacts(b, sel) : b.enemies.map((s, i) => shipRow(s, i, sel)).join("");
  const title = op ? `Contacts against your ${esc(us.name)}` : `Threat to your ${esc(us.name)}`;
  const sub = !op ? esc(b.enemy_mix)
    : op.runs ? `<span class="learned${op.runs === 1 ? " thin" : ""}" title="Timeline learned from your finished replays of this operation"><b>${op.runs}</b>${op.runs === 1 ? "run" : "runs"} learned</span>`
    : `<span class="learned none">learning, 0 runs</span>`;
  const allies = b.allies.map(s => `<li><span>${s.cls} ${tier(s.tier)}</span>${esc(s.name)}</li>`).join("");
  const read = flags ? `<section class="panel read"><h2 class="title">${op ? "Enemy force" : "Their team"}</h2><ul class="flags">${flags}</ul></section>` : "";
  const threats = `
    <div class="col threats">
      <h2 class="title">${title}<span>${sub}</span></h2>
      <ol class="ladder">${board || `<li class="lede">No enemies on the roster.</li>`}</ol>
      ${SYMKEY}
      ${b.build_note ? `<p class="build-note">${esc(b.build_note)}.</p>` : ""}
    </div>`;
  const map = `<section class="panel mapp">${mapPanel(b, phase)}</section>`;
  if (phase === "battle") {  // nothing about past battles: the threats, the map, the orders
    return `${threats}
    <div class="col">${map}</div>
    <div class="col">
      ${ordersPanel(b)}
      ${xoPanel(b, true)}
      ${goalPanel(b)}
      ${read}
      ${b.unresolved ? `<p class="soon">${b.unresolved} ship(s) not recognized. Run sync-ships to update the ship list.</p>` : ""}
    </div>`;
  }
  if (phase === "night") {  // the game is closed: the night's report, and the last battle beside it
    return `
    <div class="col"><section class="panel session">${sessionPanel(report)}</section></div>
    <div class="col">
      ${aarPanel(b)}
      ${hitPanel(b)}
      ${earlierPanel(b, isNewest, phase)}
    </div>`;
  }
  // In port: the battle just fought, what hurt you, and what to carry into the next one.
  return `
    <div class="col">
      ${debriefPanel(b)}
      ${aarPanel(b)}
    </div>
    <div class="col">${map}</div>
    <div class="col">
      ${goalsPanel(b)}
      <section class="panel team">
        <h2 class="title">Your team<span>${esc(b.ally_mix)}</span></h2>
        <ul class="allies">${allies}</ul>
      </section>
      ${earlierPanel(b, isNewest, phase)}
    </div>`;
}

function render(arrivingKey) {
  const main = document.getElementById("main");
  if (!battles.length) {
    document.getElementById("head").innerHTML = "";
    document.getElementById("clockbox").innerHTML = "";
    main.innerHTML = `<div class="empty"><strong>Waiting for a battle</strong>Queue up. The enemy team appears here, ranked by how dangerous each ship is to yours, as soon as the loading screen starts.</div>`;
    return;
  }
  const shown = battles.find(b => b.key === viewing) || battles[0];
  const phase = phaseOf(shown);
  document.getElementById("head").innerHTML = head(shown, phase);
  document.getElementById("clockbox").innerHTML = clockBox(shown);
  lastNext = nextWave(shown, elapsed(shown));
  main.className = phase;
  main.innerHTML = renderBattle(shown, shown === battles[0], phase);
  if (arrivingKey && shown.key === arrivingKey) main.classList.add("arrive");
  document.title = `${mapTitle(shown)}: XO`;
}

document.addEventListener("click", e => {
  const row = e.target.closest("[data-ship]");
  if (row) {
    const shown = battles.find(b => b.key === viewing) || battles[0];
    selected = shown.enemies[+row.dataset.ship].name;
    const scroll = document.querySelector(".ladder").scrollTop;
    render();
    document.querySelector(".ladder").scrollTop = scroll;
    return;
  }
  const pick = e.target.closest("[data-key]");
  if (pick) {
    viewing = pick.dataset.night || pick.dataset.key === battles[0].key ? null : pick.dataset.key;
    selected = null;
    render();
  }
});

function setLink(state, text) {
  const el = document.getElementById("link");
  el.className = `link ${state}`;
  el.querySelector("span").textContent = text;
}

async function load() {
  try {
    const r = await fetch("/api/battles");
    const data = await r.json();
    battles = data.battles.sort(newestFirst);
    report = data.report || null;
    status = data.status || {};
  } catch { /* the event stream reports the connection state */ }
  render();
}

function connect() {
  const es = new EventSource("/events");
  es.addEventListener("status", e => {
    const s = JSON.parse(e.data);
    const changed = s.in_battle !== status.in_battle || s.game !== status.game;
    status = s;
    setLink(s.error ? "off" : "on", s.error ? s.error : `Watching for battles${s.voice ? " · voice on" : ""}${s.coaching ? ` · ${s.coaching} report${s.coaching === 1 ? "" : "s"} queued` : ""}`);
    if (changed) render();
  });
  let saidTimer = null;
  es.addEventListener("say", e => {  // a spoken callout: echo it on screen for a few seconds
    const el = document.getElementById("said");
    el.textContent = JSON.parse(e.data).text;
    clearTimeout(saidTimer);
    saidTimer = setTimeout(() => { el.textContent = ""; }, 8000);
  });
  es.addEventListener("report", e => {  // the game closed: the night's report
    report = JSON.parse(e.data);
    render();
  });
  es.addEventListener("battle", e => {
    const b = JSON.parse(e.data);
    const update = battles.some(x => x.key === b.key);  // e.g. caps and spawns read once it starts
    battles = [b, ...battles.filter(x => x.key !== b.key)].sort(newestFirst).slice(0, 25);
    viewing = null;  // a new battle always takes the screen
    if (update) { render(); return; }
    selected = null;
    const main = document.getElementById("main");
    main.classList.remove("arrive");
    void main.offsetWidth;  // restart the fade
    render(b.key);
  });
  es.onopen = () => load();
  es.onerror = () => setLink("off", "Not connected. Start the advisor with wows-advisor ui");
}

// The clock ticks every second; the board re-plots only when a wave falls behind or the orders
// move to their next phase.
let lastNext = null, lastPhase = null;
setInterval(() => {
  const shown = battles.find(b => b.key === viewing) || battles[0];
  if (!shown || elapsed(shown) == null) return;
  document.getElementById("clockbox").innerHTML = clockBox(shown);
  const now = elapsed(shown), next = nextWave(shown, now), phase = orderPhase(shown.orders, now);
  if (next !== lastNext || phase !== lastPhase) {
    lastNext = next;
    lastPhase = phase;
    const ladder = document.querySelector(".ladder"), scroll = ladder ? ladder.scrollTop : 0;
    render();
    const again = document.querySelector(".ladder");
    if (again) again.scrollTop = scroll;
  }
}, 1000);

load();
connect();
