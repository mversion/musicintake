// The main window: Inbox, Review, History, Settings and Activity.
import { open as openDialog } from "@tauri-apps/plugin-dialog";
import {
  call, onEngine, onNavigate, onUi, parseReleaseId,
  type AlbumDetail, type AlbumSummary, type HistoryRow, type Settings, type UpdateInfo,
} from "./engine";
import { ICON, confirmDialog, cover, dayLabel, esc, statusChip, timeLabel, toast } from "./ui";

type Page = "inbox" | "review" | "history" | "settings" | "activity";
type Filter = "all" | "review" | "ready" | "filed";

const S = {
  page: "inbox" as Page,
  filter: "all" as Filter,
  search: "",
  albums: new Map<number, AlbumSummary>(),
  order: [] as number[],
  selected: null as number | null,
  detail: null as AlbumDetail | null,
  busy: false,
  settings: {} as Settings,
  version: "",
  reviewCount: 0,
  paused: false,
  classic: false,
  engineDown: false,
  log: [] as { line: string; level: string }[],
  historyText: "",
  historyAction: "",
  history: [] as HistoryRow[],
  tagTrack: 0,
  editingTag: null as string | null,
  chosenRelease: null as string | null,
  installed: false,
  update: null as UpdateInfo | null,
  updateDismissed: false,
  updating: false,
  updateProgress: null as number | null,
  checking: false,
  updateMsg: "",
};

const $ = <T extends HTMLElement = HTMLElement>(sel: string) => document.querySelector(sel) as T;

// Data ---------------------------------------------------------------------------

function setAlbums(list: AlbumSummary[]): void {
  S.albums = new Map(list.map((a) => [a.id, a]));
  S.order = list.map((a) => a.id);
}

function upsertAlbum(a: AlbumSummary): void {
  if (!S.albums.has(a.id)) S.order.unshift(a.id);
  S.albums.set(a.id, a);
}

let detailTimer = 0;
async function loadDetail(id: number | null): Promise<void> {
  if (id === null) { S.detail = null; render(); return; }
  try {
    const d = await call<AlbumDetail>("getAlbum", { id });
    if (S.selected === id) {
      if (S.detail?.id !== id) { S.tagTrack = 0; S.editingTag = null; S.chosenRelease = null; }
      S.detail = d;
      render();
    }
  } catch (e) {
    toast("Couldn't load the album", String(e), "error");
  }
}

function select(id: number | null): void {
  S.selected = id;
  void loadDetail(id);
  render();
}

function visibleIds(): number[] {
  const q = S.search.trim().toLowerCase();
  return S.order.filter((id) => {
    const a = S.albums.get(id)!;
    const f = S.filter;
    if (f === "review" && !["review", "blocked", "failed"].includes(a.status)) return false;
    if (f === "ready" && !["clean", "duplicate"].includes(a.status)) return false;
    if (f === "filed" && !["done", "recycled", "deleted"].includes(a.status)) return false;
    if (q && !`${a.album} ${a.artist} ${a.folder}`.toLowerCase().includes(q)) return false;
    return true;
  });
}

const count = (pred: (a: AlbumSummary) => boolean) => [...S.albums.values()].filter(pred).length;

// Frame (top bar, nav, banner) ------------------------------------------------------

function renderFrame(): void {
  const src = String(S.settings.source_dir ?? "");
  const pill = $("#watch-pill");
  let dot = "#8f8f8f", bg = "#2b2b2b", fg = "#d6d6d6", text = "Not watching";
  if (S.classic) { text = "The classic app is watching"; bg = "#22304a"; fg = "#d7e6fb"; dot = "#7fb2ff"; }
  else if (S.settings.watch_enabled && S.paused) { text = "Watching paused"; bg = "#3d311a"; fg = "#f7d48b"; dot = "#f2b84b"; }
  else if (S.settings.watch_enabled) { text = `Watching ${src}`; bg = "#23352b"; fg = "#bfe8cf"; dot = "#4cc38a"; }
  pill.style.background = bg;
  pill.style.color = fg;
  pill.title = text;
  pill.innerHTML = `<span class="dot" style="background:${dot}"></span>${esc(text)}`;
  const folderButton = (sel: string, path: string, icon: string, what: string) => {
    const b = $(sel) as HTMLButtonElement;
    if (!b.innerHTML) b.innerHTML = icon;
    b.dataset.open = path;
    b.disabled = !path;
    b.title = path ? `Open the ${what} folder\n${path}` : `No ${what} folder set yet (Settings)`;
  };
  folderButton("#open-source", src, ICON.folderDown, "downloads");
  folderButton("#open-library", String(S.settings.dest_dir ?? ""), ICON.library, "library");
  ($("#scan") as HTMLButtonElement).disabled = S.busy;
  ($("#process") as HTMLButtonElement).disabled = S.busy;
  $("#scan").innerHTML = S.busy ? `<span class="spinner"></span>&nbsp; Working` : "Scan now";

  const navItem = (page: Page | "needs", label: string, extra = "") => {
    const on = page === "needs" ? S.page === "inbox" && S.filter === "review" : S.page === page && !(page === "inbox" && S.filter === "review");
    return `<a href="#" data-nav="${page}" class="${on ? "on" : ""}">${label}${extra}</a>`;
  };
  $("#nav").innerHTML = `
    ${navItem("inbox", "Inbox", `<span class="count">${S.albums.size || ""}</span>`)}
    ${navItem("needs", "Needs review", S.reviewCount ? `<span class="badge">${S.reviewCount}</span>` : "")}
    ${navItem("history", "History")}
    ${navItem("settings", "Settings")}
    ${navItem("activity", "Activity")}
    <div class="foot"><b>MusicIntake ${esc(S.version)}</b><br>${S.update ? `<a href="#" class="foot-link" data-act="update">Update to ${esc(S.update.version)}</a><br>` : ""}Engine: ${S.engineDown ? "stopped" : "running"}</div>`;

  let banner = "";
  if (S.engineDown) banner = `<div class="banner error">The MusicIntake engine stopped. Quit from the tray and start MusicIntake again.</div>`;
  else if (S.classic) banner = `<div class="banner info">The classic MusicIntake is running, so this app isn't watching the source folder. Quit the classic app (right-click its tray icon) to hand watching over. Everything else here works.</div>`;
  else if (S.updating) banner = `<div class="banner info"><span class="spinner"></span>${S.updateProgress === null || S.updateProgress >= 1 ? "Installing the update. MusicIntake will close and start again." : `Downloading MusicIntake ${esc(S.update?.version)}… ${Math.round(S.updateProgress * 100)}%`}</div>`;
  else if (S.update && !S.updateDismissed) banner = `<div class="banner info">MusicIntake ${esc(S.update.version)} is available.<button class="primary" data-act="update">Update now</button><button data-act="update-later">Later</button></div>`;
  $("#banner").innerHTML = banner;
}

// Inbox ----------------------------------------------------------------------------

function renderInbox(): string {
  const ids = visibleIds();
  const chip = (f: Filter, label: string, n: number) =>
    `<button class="chip ${S.filter === f ? "on" : ""}" data-filter="${f}">${label} ${n}</button>`;
  const items = ids.map((id) => {
    const a = S.albums.get(id)!;
    return `<button class="item ${S.selected === id ? "sel" : ""}" data-select="${id}">
      ${cover(a.thumb, a.album, 48, 6)}
      <span class="txt"><span class="t1">${esc(a.album)}</span><span class="t2">${esc(a.artist || a.folder)}</span></span>
      ${statusChip(a.status)}
    </button>`;
  }).join("");
  const empty = S.albums.size === 0
    ? `<div class="empty">${S.busy ? `<span class="spinner"></span><br>Looking through the source folder…` : `Nothing in the source folder.<br>New downloads show up here.`}</div>`
    : ids.length === 0 ? `<div class="empty">No albums match.</div>` : "";
  return `
    <section class="list" aria-label="Albums">
      <div class="chips">
        ${chip("all", "All", S.albums.size)}
        ${chip("review", "Review", count((a) => ["review", "blocked", "failed"].includes(a.status)))}
        ${chip("ready", "Ready", count((a) => ["clean", "duplicate"].includes(a.status)))}
        ${chip("filed", "Done", count((a) => ["done", "recycled", "deleted"].includes(a.status)))}
      </div>
      <div class="items scroll">${items}${empty}</div>
    </section>
    <main class="detail scroll">${renderDetail()}</main>`;
}

function ring(sim: number | null): string {
  const s = sim ?? 0;
  const autoAt = Number(S.settings.watch_min_similarity ?? 98);
  const colour = s >= autoAt ? "#4cc38a" : s >= 80 ? "#f2b84b" : "#ff7a6e";
  const c = 2 * Math.PI * 50;
  return `<div class="ring">
    <svg width="120" height="120" viewBox="0 0 120 120" role="img" aria-label="Match ${s.toFixed(1)} percent">
      <circle cx="60" cy="60" r="50" fill="none" stroke="#2e2e2e" stroke-width="10"/>
      <circle cx="60" cy="60" r="50" fill="none" stroke="${colour}" stroke-width="10" stroke-linecap="round"
        stroke-dasharray="${(c * s) / 100} ${c}" transform="rotate(-90 60 60)"/>
      <text x="60" y="67" text-anchor="middle" fill="#f3f3f3" font-size="26" font-weight="700">${sim === null ? "–" : s.toFixed(1)}</text>
    </svg>
    <span class="muted" style="font-size:13px">match · files itself at ${autoAt}</span>
  </div>`;
}

function why(d: AlbumDetail, compact: boolean): string {
  const cand = d.candidates?.find((c) => c.chosen);
  if (!cand) return `<p class="muted" style="margin:0">No MusicBrainz match yet.</p>`;
  const lost = Math.max(0.1, 100 - cand.similarity);
  const diffs = cand.differences.map((x) => `
    <div class="diff">
      <div class="row"><span>${esc(x.text.split(":")[0])}</span><span class="cost">−${x.points.toFixed(1)}</span></div>
      ${x.text.includes(":") ? `<div class="muted" style="font-size:13px">${esc(x.text.split(": ").slice(1).join(": "))}</div>` : ""}
      <div class="bar"><div style="width:${Math.min(100, (x.points / lost) * 100)}%"></div></div>
    </div>`).join("");
  const tracks = cand.tracklistMatches
    ? `<div class="ok">${ICON.check}All ${d.files?.length ?? ""} tracks match by title and length</div>`
    : cand.trackNotes.slice(0, compact ? 3 : 50).map((n) => `<div class="muted" style="font-size:13px">• ${esc(n)}</div>`).join("");
  return (diffs || `<div class="ok">${ICON.check}Perfect match</div>`) + (diffs ? tracks : "");
}

function willHappen(d: AlbumDetail): string {
  if (!d.destPath) return `<p class="muted" style="margin:0">Nothing can be filed until the album is matched.</p>`;
  const folder = d.destPath.split(/[\\/]/).pop();
  const c = d.cover;
  const coverText = !c?.chosen ? "No cover found"
    : c.kept ? `${c.chosen.size} ${c.chosen.source} (kept)`
    : `${c.chosen.size} from ${c.chosen.source}, replacing ${c.current ? c.current.size : "none"}`;
  const genre = d.genre?.after ? `${d.genre.after}${d.genre.before.length ? ` (was ${d.genre.before.join("; ")})` : ""}` : "Unchanged";
  return `<div class="kv selectable">
    <span>Folder</span><span>${esc(folder)}</span>
    <span>Files</span><span>${esc(d.files?.[0]?.dest ?? "")}${(d.files?.length ?? 0) > 1 ? " …" : ""}</span>
    <span>Cover</span><span>${esc(coverText)}</span>
    <span>Genre</span><span>${esc(genre)}</span>
    ${["done", "recycled", "deleted"].includes(d.status) ? "" : `<span>Library</span><span>${esc(d.library ?? "Not in your library yet")}</span>`}
    ${d.edited ? `<span>Your edits</span><span>Tags edited on ${d.edited} track(s)</span>` : ""}
  </div>`;
}

function alertsHtml(d: AlbumDetail): string {
  const order = { error: 0, warning: 1, info: 2 } as const;
  const list = [...(d.alerts ?? [])].sort((a, b) => order[a.level] - order[b.level]);
  if (!list.length) return `<div class="ok">${ICON.check}Nothing looks amiss.</div>`;
  const mark = { error: "✕", warning: "!", info: "i" } as const;
  return `<div class="alerts selectable">${list.map((a) => `<div class="a ${a.level}"><b>${mark[a.level]}</b><span>${esc(a.message)}</span></div>`).join("")}</div>`;
}

function eyebrow(d: AlbumDetail): string {
  const colours: Record<string, string> = {
    clean: "#4cc38a", done: "#4cc38a", review: "#f2b84b", blocked: "#ff7a6e", failed: "#ff7a6e",
    duplicate: "#c4a7ff", recycled: "#c4a7ff",
  };
  const text = d.statusText.toUpperCase() + (d.inReview && !["done", "recycled", "deleted"].includes(d.status) ? " · IN REVIEW FOLDER" : "");
  return `<span class="eyebrow" style="color:${colours[d.status] ?? "#b5b5b5"}">${esc(text)}</span>`;
}

function actionButtons(d: AlbumDetail, big: boolean): string {
  const finished = ["done", "recycled", "deleted"].includes(d.status);
  if (finished) {
    return `<div class="actions"><button class="${big ? "big" : ""}" data-act="open-dest">Open in library</button></div>`;
  }
  const blocker = d.acceptBlocker ?? "";
  return `<div class="actions">
    <button class="primary ${big ? "big" : ""}" data-act="accept" ${blocker ? "disabled" : ""} title="${esc(blocker || "Tag, rename and move it to your library")}">Accept and file</button>
    <button class="${big ? "big" : ""}" data-act="review" ${S.busy ? "disabled" : ""}>${S.page === "review" ? "Back to overview" : "Review details"}</button>
    <button class="${big ? "big" : ""}" data-act="rematch" ${S.busy ? "disabled" : ""}>Re-analyse</button>
    <button class="danger ${big ? "big" : ""}" data-act="delete" ${d.canDelete ? "" : "disabled"}>Delete</button>
  </div>`;
}

function renderDetail(): string {
  const d = S.detail;
  if (!d || d.id !== S.selected) {
    return `<div class="empty">${S.selected ? `<span class="spinner"></span>` : "Select an album to see what MusicIntake will do with it."}</div>`;
  }
  if (["queued", "working", "downloading"].includes(d.status) && !d.match) {
    return `<div class="empty"><span class="spinner"></span><br>${esc(d.statusText)}: ${esc(d.folder)}</div>`;
  }
  const m = d.match;
  const facts = [m?.year, m?.label, d.audio?.qualities.join(", "), d.audio ? `${d.audio.tracks} tracks · ${d.audio.length}` : ""]
    .filter(Boolean).map((f) => `<span>${esc(f)}</span>`).join("");
  return `
    <div class="hero">
      ${cover(d.thumbLarge ?? d.thumb, d.album, 220, 10)}
      <div class="info">
        ${eyebrow(d)}
        <h1 class="selectable">${esc(d.album)}</h1>
        <div class="artist selectable">${esc(d.artist || d.folder)}</div>
        <div class="facts">${facts}</div>
        ${d.result ? `<div class="muted selectable" style="font-size:13px">${esc(d.result)}</div>` : ""}
        ${actionButtons(d, true)}
      </div>
      ${ring(d.similarity)}
    </div>
    <div class="grid2">
      <section class="card"><h2>Why ${d.similarity === null ? "no score" : d.similarity >= 99.95 ? "100%" : "not 100%"}</h2>${why(d, true)}</section>
      <section class="card"><h2>${["done", "recycled", "deleted"].includes(d.status) ? "Where it went" : "What will happen"}</h2>${willHappen(d)}</section>
    </div>
    <section class="card"><h2>Alerts</h2>${alertsHtml(d)}</section>`;
}

// Review -----------------------------------------------------------------------------

function renderReview(): string {
  const d = S.detail;
  const waiting = S.order.filter((id) => ["review", "blocked"].includes(S.albums.get(id)!.status));
  if (!d || d.id !== S.selected) {
    return `<div class="empty">${waiting.length ? "Pick an album in the Inbox to review it." : "Nothing is waiting for review."}</div>`;
  }
  const pos = waiting.indexOf(d.id);
  const next = waiting.length > 1 ? waiting[(pos + 1) % waiting.length] : null;
  const cmp = (d.comparison ?? []).map((r) => `
    <tr class="${r.differs ? "differs" : ""}">
      <td>${esc(r.name)}</td>
      <td class="ours selectable">${esc(r.ours || "–")}</td>
      <td class="selectable">${esc(r.theirs || "–")}</td>
      <td class="cost">${r.cost ? `−${r.cost.toFixed(1)}` : ""}</td>
      <td>${r.keepTag && !["done", "recycled", "deleted"].includes(d.status) ? `<button data-keep="${esc(r.key)}" style="height:30px;font-size:13px">Keep mine</button>` : ""}</td>
    </tr>`).join("");
  const tl = d.tracklist;
  const tracks = tl ? tl.rows.map((t) => `
    <div class="trk ${t.note ? "bad" : ""}" title="${esc(t.note)}">
      <span class="n tabular">${String(t.n).padStart(2, "0")}</span>
      <span class="t">${esc(t.title)}</span>
      <span class="muted tabular">${esc(t.length)}</span>
      ${t.note ? "<b>!</b>" : `<span style="color:#4cc38a">${ICON.check}</span>`}
    </div>`).join("") : "";
  const missing = tl?.missing.length ? `<div class="alerts"><div class="a warning"><b>!</b><span>Missing: ${esc(tl.missing.join(", "))}</span></div></div>` : "";
  const extra = tl?.extra.length ? `<div class="alerts"><div class="a error"><b>✕</b><span>Not on the release: ${esc(tl.extra.join(", "))}</span></div></div>` : "";

  const chosen = S.chosenRelease ?? d.candidates?.find((c) => c.chosen)?.albumId ?? null;
  const rels = (d.candidates ?? []).slice(0, 8).map((c) => `
    <label class="rel"><input type="radio" name="rel" value="${esc(c.albumId)}" ${c.albumId === chosen ? "checked" : ""}>
      <span>${esc(c.label.replace(/ [\d.]+%$/, ""))}<br><span class="muted" style="font-size:13px">${c.similarity.toFixed(1)}%${c.chosen ? " · in use" : ""}</span></span></label>`).join("");

  return `
    <div class="review">
      <div class="crumbs">
        <a href="#" data-nav="inbox">← Inbox</a><span class="faint">/</span><b>Review: ${esc(d.album)}</b>
        <span class="muted" style="margin-left:auto;font-size:13px">${pos >= 0 ? `${pos + 1} of ${waiting.length} waiting` : ""}</span>
        ${next !== null ? `<a href="#" data-select-review="${next}">Next →</a>` : ""}
      </div>
      <div class="review-body scroll">
        <div class="review-main">
          <section class="card">
            <div style="display:flex;align-items:baseline;gap:12px;flex-wrap:wrap;margin-bottom:12px">
              <h2 style="font-size:20px;margin:0">Your files vs MusicBrainz</h2>
              <span class="muted">${d.similarity === null ? "No match" : `${d.similarity.toFixed(1)}% overall`}</span>
              ${d.match ? `<a href="#" data-url="${esc(d.match.link)}" style="margin-left:auto;font-size:13px">View on MusicBrainz</a>` : ""}
            </div>
            ${cmp ? `<table class="cmp"><thead><tr><th>Detail</th><th>Your files</th><th>MusicBrainz</th><th style="text-align:right">Cost</th><th></th></tr></thead><tbody>${cmp}</tbody></table>
            <p class="muted" style="margin:12px 0 0;font-size:13px;line-height:1.5">Accepting writes the MusicBrainz values. "Keep mine" writes your files' value for that detail instead.</p>` : `<p class="muted">No match to compare with.</p>`}
          </section>
          ${tl ? `<section class="card">
            <div style="display:flex;align-items:center;gap:10px;margin-bottom:10px">
              <h2 style="margin:0">Tracklist</h2>
              ${tl.matches ? `<span class="ok" style="font-size:13px">${ICON.check}${tl.rows.length} of ${tl.rows.length} match</span>` : `<span style="color:var(--amber-text);font-size:13px">Some tracks differ: hover a track for details</span>`}
            </div>
            <div class="tracks">${tracks}</div>${missing}${extra}
          </section>` : ""}
          ${renderTags(d)}
        </div>
        <aside class="review-side">
          ${cover(d.thumbLarge ?? d.thumb, d.album, 300, 12)}
          <div class="muted" style="font-size:13px">${esc(coverCaption(d))}</div>
          <section class="card" style="padding:16px">
            <h2>Releases</h2>${rels || `<p class="muted" style="margin:0">None found.</p>`}
            <div style="display:flex;gap:8px;margin-top:8px"><button data-act="use-release" ${S.busy ? "disabled" : ""}>Use selected release</button></div>
            <div style="margin-top:12px;display:flex;gap:8px">
              <input id="mb-link" type="text" placeholder="Paste a MusicBrainz release link" style="flex:1">
              <button data-act="use-link">Match</button>
            </div>
          </section>
          ${actionButtons(d, true)}
        </aside>
      </div>
    </div>`;
}

function coverCaption(d: AlbumDetail): string {
  const c = d.cover;
  if (!c?.chosen) return "No cover found.";
  const src = c.kept ? `${c.chosen.size} ${c.chosen.source}, kept` : `${c.chosen.size} from ${c.chosen.source}`;
  const online = c.online.length ? ` · found online: ${c.online.join(", ")}` : "";
  return `Cover: ${src}; embedded at up to ${c.embedMax}px${online}`;
}

function renderTags(d: AlbumDetail): string {
  if (!d.tags?.length) return "";
  const finished = ["done", "recycled", "deleted"].includes(d.status);
  const t = d.tags[Math.min(S.tagTrack, d.tags.length - 1)];
  const options = d.tags.map((x, i) => `<option value="${i}" ${i === S.tagTrack ? "selected" : ""}>${esc(x.name)}</option>`).join("");
  const rows = t.rows.map((r) => {
    const cls = r.before === r.after ? "" : !r.before ? "added" : !r.after ? "removed" : "changed";
    const editing = S.editingTag === r.key && !finished;
    const after = editing
      ? `<input type="text" data-tag-input="${esc(r.key)}" value="${esc(r.after)}">`
      : esc(r.after) || `<span class="faint">removed</span>`;
    return `<tr class="${cls}"><td class="k">${esc(r.key)}</td><td class="selectable">${esc(r.before)}</td>
      <td class="after ${r.edited ? "edited" : ""}" ${finished ? "" : `data-edit-tag="${esc(r.key)}"`} title="${finished ? "" : "Click to edit"}">${after}</td></tr>`;
  }).join("");
  return `<section class="card">
    <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:10px">
      <h2 style="margin:0">Tags</h2>
      <select id="tag-track" style="flex:1;min-width:200px">${options}</select>
      ${finished ? "" : `<button data-act="clear-edits" ${d.edited ? "" : "disabled"}>Undo my edits</button>`}
    </div>
    <p class="muted" style="margin:0 0 10px;font-size:13px">Click a value in After to change it. Album-wide tags (album, album artist, date, genre, label…) change on every track. Clear a value to remove the tag.</p>
    <table class="tags"><thead><tr><th>Tag</th><th>Before</th><th>After</th></tr></thead><tbody>${rows}</tbody></table>
    ${finished ? "" : `<div style="display:flex;gap:8px;margin-top:10px">
      <input id="new-tag-key" type="text" placeholder="New tag, e.g. COMMENT" style="width:200px">
      <input id="new-tag-value" type="text" placeholder="Value" style="flex:1">
      <button data-act="add-tag">Add tag</button></div>`}
  </section>`;
}

// History ------------------------------------------------------------------------------

const ACTION = {
  filed: { text: "Filed", dot: "#4cc38a", colour: "#bfe8cf" },
  replaced: { text: "Replaced older copy", dot: "#4cc38a", colour: "#bfe8cf" },
  recycled: { text: "Duplicate, recycled", dot: "#c4a7ff", colour: "#d6c6ff" },
  review: { text: "Sent to review", dot: "#f2b84b", colour: "#f7d48b" },
  deleted: { text: "Deleted by you", dot: "#8f8f8f", colour: "#c8c8c8" },
  failed: { text: "Failed", dot: "#ff7a6e", colour: "#ffb0a8" },
} as Record<string, { text: string; dot: string; colour: string }>;
const WHO: Record<string, string> = { watch: "by the watcher", manual: "by you", imported: "earlier run" };

async function loadHistory(): Promise<void> {
  try {
    S.history = await call<HistoryRow[]>("history", { text: S.historyText, action: S.historyAction, limit: 2000 });
  } catch (e) {
    toast("Couldn't read the history", String(e), "error");
  }
  if (S.page === "history") renderPage();
}

function renderHistory(): string {
  const chip = (action: string, label: string) =>
    `<button class="chip ${S.historyAction === action ? "on" : ""}" data-haction="${action}">${label}</button>`;
  const days = new Map<string, HistoryRow[]>();
  for (const r of S.history) {
    const k = r.ts.slice(0, 10);
    if (!days.has(k)) days.set(k, []);
    days.get(k)!.push(r);
  }
  const body = [...days.entries()].map(([day, rows]) => `
    <section><h2>${esc(dayLabel(day + "T12:00:00"))}</h2>
      ${rows.map((r) => {
        const a = ACTION[r.action] ?? { text: r.action, dot: "#8f8f8f", colour: "#c8c8c8" };
        return `<div class="hrow">
          <span class="time tabular">${esc(timeLabel(r.ts))}</span>
          <span class="dot" style="background:${a.dot}"></span>
          <span class="what"><b>${esc(r.album)}</b><span class="muted" style="font-size:13px">${esc(r.artist)}</span></span>
          <span class="note" style="color:${a.colour}" title="${esc(r.note)}">${esc(a.text)} ${esc(WHO[r.trigger] ?? "")}${r.note ? ` · ${esc(r.note)}` : ""}</span>
          <span class="score tabular">${r.similarity === null ? "" : `${r.similarity}%`}</span>
          <a href="#" data-open="${esc(r.location || r.source)}" style="font-size:13px">Open</a>
        </div>`;
      }).join("")}
    </section>`).join("");
  return `<div class="history">
    <div class="tools">
      <h1 style="font-size:20px;margin-right:8px">History</h1>
      <label class="search" style="max-width:420px">${ICON.search}<input id="history-search" type="text" placeholder="Artist, album, year or folder" value="${esc(S.historyText)}"></label>
      ${chip("", "Everything")}${chip("filed", "Filed")}${chip("review", "Sent to review")}${chip("replaced", "Replaced")}${chip("recycled", "Recycled")}${chip("deleted", "Deleted")}${chip("failed", "Failed")}
    </div>
    <div class="days scroll">${body || `<div class="empty">Nothing found.</div>`}</div>
  </div>`;
}

// Settings ---------------------------------------------------------------------------

type Field = { key: string; label: string; type: "text" | "folder" | "number" | "bool" | "select" | "list"; unit?: string; options?: [string, string][]; help?: string };
const SETTINGS: { title: string; fields: Field[] }[] = [
  { title: "App", fields: [
    { key: "start_with_windows", label: "Start with Windows (in the tray)", type: "bool" },
    { key: "tray_always_visible", label: "Keep the tray icon on the taskbar", type: "bool" },
    { key: "sticky_alerts", label: "Show an alert in Sticky when an album is filed", type: "bool" },
    { key: "check_updates", label: "Check for updates every day", type: "bool" },
  ] },
  { title: "Folders", fields: [
    { key: "source_dir", label: "Source folder (downloads)", type: "folder" },
    { key: "dest_dir", label: "Library folder", type: "folder" },
  ] },
  { title: "Naming", fields: [
    { key: "folder_pattern", label: "Album folder name", type: "text", help: "Tokens: {albumartist} {artist} {album} {title} {year} {originalyear} {track:02} {disctrack} {disc} {genre} {label} {media}" },
    { key: "file_pattern", label: "Track file name", type: "text" },
    { key: "illegal_char_replacement", label: "Replace < > : \" / \\ | ? * with", type: "text" },
    { key: "year_source", label: "{year} and the DATE tag use", type: "select", options: [["original", "Original release year"], ["release", "This edition's year"]] },
  ] },
  { title: "Watching", fields: [
    { key: "watch_enabled", label: "Watch the source folder", type: "bool" },
    { key: "watch_interval_seconds", label: "Check every", type: "number", unit: "seconds" },
    { key: "watch_settle_minutes", label: "Wait until a folder is unchanged for", type: "number", unit: "minutes" },
    { key: "watch_min_similarity", label: "File automatically at a match of at least", type: "number", unit: "%" },
    { key: "watch_incomplete_hours", label: "Send incomplete downloads to review after", type: "number", unit: "hours" },
  ] },
  { title: "Matching and checks", fields: [
    { key: "min_similarity", label: "Minimum match similarity", type: "number", unit: "%" },
    { key: "duration_tolerance", label: "Allowed track length difference", type: "number", unit: "seconds" },
    { key: "verify_decode", label: "Test-decode every file", type: "bool" },
    { key: "ffmpeg_path", label: "ffmpeg.exe (blank: bundled or on PATH)", type: "text" },
  ] },
  { title: "Cover art", fields: [
    { key: "min_cover_size", label: "Search online when the cover is smaller than", type: "number", unit: "px" },
    { key: "embed_cover_max", label: "Resize the embedded cover to at most", type: "number", unit: "px" },
    { key: "cover_filename", label: "Cover file name", type: "text" },
  ] },
  { title: "Genre", fields: [
    { key: "genre_enabled", label: "Look up the genre on Last.fm", type: "bool" },
    { key: "genre_granularity", label: "Genre detail", type: "select", options: [["specific", "Specific (e.g. Indie Pop)"], ["broad", "Broad (e.g. Pop)"]] },
    { key: "genre_fallback", label: "Genre when none is found", type: "text" },
  ] },
  { title: "Albums already in your library", fields: [
    { key: "duplicate_better", label: "Download is better", type: "select", options: [["replace", "Replace it; old copy to the Recycle Bin"], ["review", "Send to review"]] },
    { key: "duplicate_same", label: "Download is the same or worse", type: "select", options: [["recycle", "Send the download to the Recycle Bin"], ["review", "Send to review"]] },
    { key: "duplicate_edition", label: "A different edition is in the library", type: "select", options: [["keep_both", "Keep both; add the edition to the folder name"], ["review", "Send to review"], ["same", "Treat it as the same album"]] },
  ] },
  { title: "Files and tags", fields: [
    { key: "keep_with_album_exts", label: "Move these files with the album", type: "list" },
    { key: "remove_tags", label: "Always remove these tags", type: "list" },
    { key: "review_folder_name", label: "Review folder (inside source)", type: "text" },
    { key: "leftovers_folder_name", label: "Leftovers folder (inside source)", type: "text" },
  ] },
];

function renderSettings(): string {
  const s = S.settings;
  const input = (f: Field) => {
    const v = s[f.key];
    const id = `set-${f.key}`;
    switch (f.type) {
      case "bool":
        return `<input type="checkbox" id="${id}" data-set="${f.key}" ${v ? "checked" : ""}>`;
      case "number":
        return `<div class="row"><input type="number" id="${id}" data-set="${f.key}" value="${esc(v)}" style="width:120px"><span class="muted">${esc(f.unit ?? "")}</span></div>`;
      case "select":
        return `<select id="${id}" data-set="${f.key}">${f.options!.map(([val, text]) => `<option value="${val}" ${v === val ? "selected" : ""}>${esc(text)}</option>`).join("")}</select>`;
      case "list":
        return `<input type="text" id="${id}" data-set="${f.key}" value="${esc((v as string[] | undefined)?.join(", ") ?? "")}">`;
      case "folder":
        return `<div class="row"><input type="text" id="${id}" data-set="${f.key}" value="${esc(v)}"><button data-browse="${f.key}">Browse…</button></div>`;
      default:
        return `<input type="text" id="${id}" data-set="${f.key}" value="${esc(v)}">`;
    }
  };
  return `<div class="settings scroll">
    <div style="display:flex;align-items:center;gap:12px"><h1 style="font-size:22px">Settings</h1>
      <button class="primary" data-act="save-settings" style="margin-left:auto">Save</button></div>
    <section class="card" id="about">${aboutHtml()}</section>
    ${SETTINGS.map((sec) => `<section class="card"><h2>${esc(sec.title)}</h2><div class="sec">
      ${sec.fields.map((f) => `<label for="set-${f.key}">${esc(f.label)}</label><div>${input(f)}</div>${f.help ? `<div class="help">${esc(f.help)}</div>` : ""}`).join("")}
    </div></section>`).join("")}
  </div>`;
}

function aboutHtml(): string {
  const u = S.update;
  let status = S.updateMsg;
  if (S.checking) status = "Checking GitHub for a newer version…";
  else if (S.updating) status = S.updateProgress === null || S.updateProgress >= 1 ? "Installing the update…" : `Downloading ${u?.version}… ${Math.round(S.updateProgress * 100)}%`;
  else if (u) status = `Version ${u.version} is available.`;
  const notes = u?.notes.trim() ? `<details style="margin-top:10px"><summary class="muted" style="cursor:pointer">What's new in ${esc(u.version)}</summary><p class="selectable" style="white-space:pre-line;margin:8px 0 0;color:#d6d6d6">${esc(u.notes.trim().slice(0, 2000))}</p></details>` : "";
  return `<h2>About and updates</h2>
    <p style="margin:0 0 12px">MusicIntake ${esc(S.version)}${status ? ` · <span class="${u ? "" : "muted"}">${esc(status)}</span>` : ""}</p>
    <div style="display:flex;gap:8px;align-items:center">
      <button data-act="check-update" ${S.checking || S.updating ? "disabled" : ""}>Check for updates</button>
      ${u ? `<button class="primary" data-act="update" ${S.updating ? "disabled" : ""}>Update to ${esc(u.version)}</button>` : ""}
      <a href="#" data-url="https://github.com/mversion/musicintake/releases" style="margin-left:auto">Release notes on GitHub</a>
    </div>${notes}
    ${S.installed ? "" : `<p class="muted" style="font-size:13px;margin:12px 0 0">This copy runs from a build folder, not an installation, so it doesn't start with Windows or update itself. Install MusicIntake with its installer for that.</p>`}`;
}

function renderAbout(): void {
  const el = document.querySelector("#about");
  if (el) el.innerHTML = aboutHtml();
}

async function startUpdate(): Promise<void> {
  const u = S.update;
  if (!u || S.updating) return;
  if (!u.canInstall) {
    if (await confirmDialog({ title: `MusicIntake ${u.version} is available`, body: "This copy runs from a build folder, so it can't update itself. Open the release page to download the installer?", ok: "Open release page" })) {
      await run("openUrl", { url: u.page });
    }
    return;
  }
  const notes = u.notes.trim();
  const ok = await confirmDialog({
    title: `Update to ${u.version}?`,
    body: `You have ${S.version}.${notes ? `\n\n${notes.length > 1200 ? notes.slice(0, 1200) + "…" : notes}` : ""}\n\nMusicIntake will download the update, close, install it and start again. Your settings and history are kept.`,
    ok: "Update",
  });
  if (!ok) return;
  if (await run("installUpdate")) {
    S.updating = true;
    S.updateProgress = 0;
    renderFrame();
    renderAbout();
  }
}

function readSettingsForm(): Settings {
  const values: Settings = {};
  for (const sec of SETTINGS) for (const f of sec.fields) {
    const el = document.querySelector(`[data-set="${f.key}"]`) as HTMLInputElement | HTMLSelectElement | null;
    if (!el) continue;
    if (f.type === "bool") values[f.key] = (el as HTMLInputElement).checked;
    else if (f.type === "number") values[f.key] = Number(el.value);
    else if (f.type === "list") values[f.key] = el.value.split(",").map((x) => x.trim()).filter(Boolean);
    else values[f.key] = el.value;
  }
  return values;
}

// Activity ---------------------------------------------------------------------------

function renderActivity(): string {
  const lines = S.log.slice(-600).map((l) => `<div class="${l.level === "warning" ? "warning" : l.level === "error" ? "error" : ""}">${esc(l.line)}</div>`).join("");
  return `<div class="activity scroll selectable" id="activity">${lines || `<span class="muted">Nothing yet.</span>`}</div>`;
}

// Rendering --------------------------------------------------------------------------

function renderPage(): void {
  const page = $("#page");
  const scrollers = [...page.querySelectorAll(".scroll")].map((el) => el.scrollTop);
  page.innerHTML =
    S.page === "inbox" ? renderInbox()
    : S.page === "review" ? renderReview()
    : S.page === "history" ? renderHistory()
    : S.page === "settings" ? renderSettings()
    : renderActivity();
  page.querySelectorAll(".scroll").forEach((el, i) => { if (scrollers[i] !== undefined) el.scrollTop = scrollers[i]; });
  if (S.page === "activity") { const a = $("#activity"); a.scrollTop = a.scrollHeight; }
  const input = page.querySelector("[data-tag-input]") as HTMLInputElement | null;
  if (input) { input.focus(); input.select(); }
}

function render(): void {
  renderFrame();
  // Don't wipe a form the user is typing in.
  if (S.page === "settings" && document.querySelector(".settings")) return;
  renderPage();
}

function go(page: Page, filter?: Filter): void {
  S.page = page;
  if (filter) S.filter = filter;
  if (page === "history") void loadHistory();
  renderFrame();
  renderPage();
}

// Actions ----------------------------------------------------------------------------

async function run(method: string, params: Record<string, unknown> = {}): Promise<unknown> {
  try {
    return await call(method, params);
  } catch (e) {
    toast("That didn't work", String(e), "error");
    return null;
  }
}

async function accept(d: AlbumDetail): Promise<void> {
  if (d.acceptBlocker) { toast("Can't file it yet", d.acceptBlocker, "warning"); return; }
  const problems = (d.alerts ?? []).filter((a) => a.level !== "info").map((a) => a.message);
  if (problems.length) {
    const ok = await confirmDialog({
      title: `File ${d.album} anyway?`,
      body: `These alerts will be overridden. It goes to:\n${d.destPath}`,
      items: problems, ok: "Accept and file",
    });
    if (!ok) return;
  }
  await run("accept", { id: d.id });
}

async function remove(d: AlbumDetail): Promise<void> {
  const ok = await confirmDialog({
    title: "Delete this album?",
    body: `The whole folder goes to the Recycle Bin:\n${d.sourcePath}`,
    ok: "Delete album", danger: true,
  });
  if (ok) await run("delete", { id: d.id });
}

async function process(): Promise<void> {
  const ready = count((a) => a.status === "clean");
  const dupes = count((a) => a.status === "duplicate");
  const flagged = count((a) => ["review", "blocked"].includes(a.status) && !a.inReview);
  if (!ready && !dupes && !flagged) { toast("Nothing to process", "Every album is filed or already waiting in review."); return; }
  const items = [
    ready && `${ready} ready album(s) will be tagged, renamed and moved to your library`,
    dupes && `${dupes} download(s) already in your library, and no better, will go to the Recycle Bin`,
    flagged && `${flagged} flagged album(s) will move to the review folder`,
  ].filter(Boolean) as string[];
  if (await confirmDialog({ title: "Process the source folder?", items, ok: "Process" })) await run("process");
}

async function saveTagEdit(key: string, value: string): Promise<void> {
  const d = S.detail;
  if (!d) return;
  S.editingTag = null;
  const res = await run("editTag", { id: d.id, track: S.tagTrack, key, value });
  if (res) { S.detail = res as AlbumDetail; render(); }
}

document.addEventListener("click", async (e) => {
  const t = e.target as HTMLElement;
  const el = t.closest<HTMLElement>("[data-nav],[data-filter],[data-select],[data-select-review],[data-act],[data-keep],[data-haction],[data-open],[data-url],[data-browse],[data-edit-tag]");
  if (!el) return;
  if (el.tagName === "A") e.preventDefault();
  const d = S.detail;
  if (el.dataset.nav) {
    const nav = el.dataset.nav;
    if (nav === "needs") go("inbox", "review");
    else go(nav as Page, nav === "inbox" ? "all" : undefined);
  } else if (el.dataset.filter) {
    S.filter = el.dataset.filter as Filter;
    render();
  } else if (el.dataset.select) {
    select(Number(el.dataset.select));
  } else if (el.dataset.selectReview) {
    select(Number(el.dataset.selectReview));
  } else if (el.dataset.haction !== undefined) {
    S.historyAction = el.dataset.haction;
    void loadHistory();
  } else if (el.dataset.open) {
    void run("openPath", { path: el.dataset.open });
  } else if (el.dataset.url) {
    void run("openUrl", { url: el.dataset.url });
  } else if (el.dataset.browse) {
    const key = el.dataset.browse;
    const input = document.querySelector(`[data-set="${key}"]`) as HTMLInputElement;
    const picked = await openDialog({ directory: true, defaultPath: input.value || undefined });
    if (typeof picked === "string") input.value = picked;
  } else if (el.dataset.editTag) {
    if (S.editingTag !== el.dataset.editTag) { S.editingTag = el.dataset.editTag; renderPage(); }
  } else if (el.dataset.keep && d) {
    const res = await run("keepMine", { id: d.id, field: el.dataset.keep });
    if (res) { S.detail = res as AlbumDetail; render(); }
  } else if (el.dataset.act) {
    const act = el.dataset.act;
    if (act === "update") { void startUpdate(); return; }
    if (act === "update-later") { S.updateDismissed = true; renderFrame(); return; }
    if (act === "check-update") {
      if (await run("checkUpdate")) { S.checking = true; S.updateMsg = ""; renderAbout(); }
      return;
    }
    if (act === "save-settings") {
      const res = await run("saveSettings", { values: readSettingsForm() });
      if (res) { S.settings = res as Settings; toast("Settings saved"); renderFrame(); }
      return;
    }
    if (!d) return;
    if (act === "accept") await accept(d);
    else if (act === "delete") await remove(d);
    else if (act === "rematch") await run("rematch", { id: d.id });
    else if (act === "review") go(S.page === "review" ? "inbox" : "review");
    else if (act === "open-dest") await run("openPath", { path: d.destPath ?? d.sourcePath });
    else if (act === "use-release") {
      const picked = (document.querySelector('input[name="rel"]:checked') as HTMLInputElement | null)?.value;
      if (picked) await run("rematch", { id: d.id, releaseId: picked });
    } else if (act === "use-link") {
      const id = parseReleaseId(($("#mb-link") as HTMLInputElement).value);
      if (!id) toast("That isn't a MusicBrainz release link", "Open the exact release on musicbrainz.org and copy its address.", "warning");
      else await run("rematch", { id: d.id, releaseId: id });
    } else if (act === "clear-edits") {
      const res = await run("clearEdits", { id: d.id });
      if (res) { S.detail = res as AlbumDetail; render(); }
    } else if (act === "add-tag") {
      const key = ($("#new-tag-key") as HTMLInputElement).value.trim();
      const value = ($("#new-tag-value") as HTMLInputElement).value.trim();
      if (key && value) await saveTagEdit(key, value);
    }
  }
});

document.addEventListener("change", (e) => {
  const t = e.target as HTMLElement;
  if (t.id === "tag-track") { S.tagTrack = Number((t as HTMLSelectElement).value); S.editingTag = null; renderPage(); }
  if (t.getAttribute("name") === "rel") S.chosenRelease = (t as HTMLInputElement).value;
});

document.addEventListener("keydown", (e) => {
  const t = e.target as HTMLElement;
  if (t.dataset.tagInput) {
    if (e.key === "Enter") void saveTagEdit(t.dataset.tagInput, (t as HTMLInputElement).value);
    if (e.key === "Escape") { S.editingTag = null; renderPage(); }
  }
});

document.addEventListener("focusout", (e) => {
  const t = e.target as HTMLElement;
  if (t.dataset.tagInput && S.editingTag === t.dataset.tagInput) {
    void saveTagEdit(t.dataset.tagInput, (t as HTMLInputElement).value);
  }
});

let searchTimer = 0;
document.addEventListener("input", (e) => {
  const t = e.target as HTMLInputElement;
  if (t.id === "search") { S.search = t.value; if (S.page !== "inbox") go("inbox"); else renderPage(); }
  if (t.id === "history-search") {
    S.historyText = t.value;
    clearTimeout(searchTimer);
    searchTimer = window.setTimeout(() => void loadHistory(), 250);
  }
});

$("#scan").addEventListener("click", () => void run("scan"));
$("#process").addEventListener("click", () => void process());

// Engine events ------------------------------------------------------------------------

onEngine((ev) => {
  switch (ev.event) {
    case "albums":
      setAlbums(ev.data as AlbumSummary[]);
      if (S.selected === null && S.order.length) select(S.order[0]);
      render();
      break;
    case "album": {
      const a = ev.data as AlbumSummary;
      upsertAlbum(a);
      if (S.selected === null) S.selected = a.id;
      if (a.id === S.selected) {
        clearTimeout(detailTimer);
        detailTimer = window.setTimeout(() => void loadDetail(a.id), 150);
      }
      render();
      break;
    }
    case "busy":
      S.busy = Boolean(ev.data);
      render();
      break;
    case "reviewCount":
      S.reviewCount = Number(ev.data);
      renderFrame();
      break;
    case "classicRunning":
      S.classic = Boolean(ev.data);
      renderFrame();
      break;
    case "log":
      S.log.push(ev.data);
      if (S.log.length > 2000) S.log.splice(0, 500);
      if (S.page === "activity") renderPage();
      break;
    case "historyChanged":
      if (S.page === "history") void loadHistory();
      break;
    case "notify":
      toast(ev.data.title, ev.data.body, ev.data.level);
      break;
    case "error":
      toast("Something went wrong", String(ev.data), "error");
      break;
    case "updateAvailable":
      S.update = ev.data as UpdateInfo;
      renderFrame();
      renderAbout();
      break;
    case "updateChecked":
      S.checking = false;
      S.update = ev.data.update as UpdateInfo | null;
      S.updateMsg = ev.data.error ? `Couldn't reach GitHub: ${ev.data.error}` : S.update ? "" : "You have the latest version.";
      renderFrame();
      renderAbout();
      break;
    case "updateProgress":
      S.updateProgress = Number(ev.data);
      renderFrame();
      renderAbout();
      break;
    case "updateFailed":
      S.updating = false;
      S.updateProgress = null;
      toast("The update failed", String(ev.data), "error");
      renderFrame();
      renderAbout();
      break;
    case "updateInstalling":
      S.updateProgress = 1;
      renderFrame();
      renderAbout();
      break;
    case "engineStopped":
      S.engineDown = true;
      renderFrame();
      break;
  }
});

onUi((u) => { S.paused = u.paused; S.reviewCount = u.reviewCount; S.classic = u.classicRunning; renderFrame(); });
onNavigate((page) => {
  if (page === "review") go("inbox", "review");
  else if (page === "update") { go("settings"); void startUpdate(); }
  else go(page as Page);
});

// Start ----------------------------------------------------------------------------------

async function start(): Promise<void> {
  $("#logo").innerHTML = ICON.logo;
  $("#search-icon").innerHTML = ICON.search;
  render();
  try {
    const hello = await call<{ version: string; settings: Settings; paused: boolean; busy: boolean; reviewCount: number; classicRunning: boolean; installed: boolean; update: UpdateInfo | null; updating: boolean }>("hello");
    S.installed = hello.installed;
    S.update = hello.update;
    S.updating = hello.updating;
    S.version = hello.version;
    S.settings = hello.settings;
    S.paused = hello.paused;
    S.busy = hello.busy;
    S.reviewCount = hello.reviewCount;
    S.classic = hello.classicRunning;
    const albums = await call<AlbumSummary[]>("listAlbums");
    setAlbums(albums);
    render();
    if (!albums.length && S.settings.source_dir) await call("scan");
    else if (S.order.length) select(S.order[0]);
  } catch (e) {
    S.engineDown = true;
    toast("The engine didn't start", String(e), "error");
    render();
  }
}

void start();
