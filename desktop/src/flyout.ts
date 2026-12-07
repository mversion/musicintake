// The tray flyout: watching status, albums waiting for review, recent activity.
import { listen } from "@tauri-apps/api/event";
import {
  call, hideFlyout, onEngine, onUi, quitApp, showMain, togglePause,
  type AlbumSummary, type HistoryRow, type Settings,
} from "./engine";
import { ICON, esc, timeLabel } from "./ui";

const F = {
  paused: false,
  classic: false,
  watching: false,
  source: "",
  albums: [] as AlbumSummary[],
  recent: [] as HistoryRow[],
  reviewCount: 0,
};

const WHAT: Record<string, [string, string]> = {
  filed: ["Filed", "#9fdcb8"], replaced: ["Replaced older copy", "#9fdcb8"], recycled: ["Duplicate, recycled", "#d6c6ff"],
  review: ["Sent to review", "#f7d48b"], deleted: ["Deleted", "#c8c8c8"], failed: ["Failed", "#ffb0a8"],
};

function render(): void {
  const waiting = F.albums.filter((a) => ["review", "blocked"].includes(a.status));
  const downloading = F.albums.filter((a) => a.status === "downloading" || a.status === "working");
  const state = F.classic ? "The classic app is watching" : !F.watching ? "Not watching" : F.paused ? "Watching paused" : "Watching";
  const events = [
    ...downloading.map((a) => `<div class="ev">${thumb(a.thumb)}<span class="txt"><span>${esc(a.album)} · ${esc(a.artist || a.folder)}</span>
      <span class="what" style="color:#c8d3ea">${a.status === "working" ? "Analysing…" : "Still downloading"}</span></span><span class="muted" style="font-size:12px">now</span></div>`),
    ...F.recent.map((r) => {
      const [text, colour] = WHAT[r.action] ?? [r.action, "#c8c8c8"];
      const score = r.similarity === null ? "" : ` · ${r.similarity}%`;
      return `<div class="ev"><span class="cover" style="width:36px;height:36px;border-radius:6px;background:#2c3440"></span>
        <span class="txt"><span>${esc(r.album)} · ${esc(r.artist)}</span><span class="what" style="color:${colour}">${text}${score}</span></span>
        <span class="muted" style="font-size:12px">${esc(sameDay(r.ts) ? timeLabel(r.ts) : new Date(r.ts).toLocaleDateString("en-AU", { day: "numeric", month: "short" }))}</span></div>`;
    }),
  ].slice(0, 7).join("");

  document.getElementById("fly")!.innerHTML = `
    <div class="head">
      ${ICON.logo.replace('width="22" height="22"', 'width="28" height="28"')}
      <div class="t"><b>MusicIntake</b><span class="sub">${esc(state)}</span></div>
      <button class="icon-btn" id="pause" style="margin-left:auto" aria-label="${F.paused ? "Resume watching" : "Pause watching"}" title="${F.paused ? "Resume watching" : "Pause watching"}" ${F.watching && !F.classic ? "" : "disabled"}>${F.paused ? ICON.play : ICON.pause}</button>
    </div>
    ${waiting.length || F.reviewCount ? `<div class="waiting">
      <div class="h"><span class="badge">${Math.max(waiting.length, F.reviewCount)}</span>Need your review</div>
      <div class="list">${waiting.slice(0, 4).map((a) => `<span>${esc(a.album)} · ${esc(a.artist || a.folder)}${a.similarity !== null ? ` · ${a.similarity}%` : ""}</span>`).join("")}</div>
      <a href="#" id="open-review" style="color:var(--amber-text);font-size:13px">Open review</a>
    </div>` : ""}
    <div class="label">RECENT</div>
    <div class="events">${events || `<div class="muted" style="padding:8px 10px;font-size:13px">Nothing filed yet.</div>`}</div>
    <div class="foot">
      <button id="open">Open MusicIntake</button>
      <button id="quit" class="ghost" style="flex:0 0 auto">Quit</button>
    </div>`;
  document.getElementById("pause")?.addEventListener("click", () => void togglePause());
  document.getElementById("open")?.addEventListener("click", () => void showMain());
  document.getElementById("open-review")?.addEventListener("click", () => void showMain("review"));
  document.getElementById("quit")?.addEventListener("click", () => void quitApp());
}

function thumb(src: string | null): string {
  return src ? `<img class="cover" src="${esc(src)}" alt="" style="width:36px;height:36px;border-radius:6px">`
    : `<span class="cover" style="width:36px;height:36px;border-radius:6px;background:#2c3440"></span>`;
}

function sameDay(iso: string): boolean {
  return new Date(iso).toDateString() === new Date().toDateString();
}

async function refresh(): Promise<void> {
  try {
    const hello = await call<{ settings: Settings; paused: boolean; reviewCount: number; classicRunning: boolean }>("hello");
    F.paused = hello.paused;
    F.classic = hello.classicRunning;
    F.reviewCount = hello.reviewCount;
    F.watching = Boolean(hello.settings.watch_enabled);
    F.source = String(hello.settings.source_dir ?? "");
    F.albums = await call<AlbumSummary[]>("listAlbums");
    F.recent = await call<HistoryRow[]>("history", { text: "", limit: 6 });
  } catch {
    // The engine may still be starting; the next event refreshes.
  }
  render();
}

onEngine((ev) => {
  if (["album", "albums", "historyChanged"].includes(ev.event)) void refresh();
  if (ev.event === "reviewCount") { F.reviewCount = Number(ev.data); render(); }
});
onUi((u) => { F.paused = u.paused; F.reviewCount = u.reviewCount; F.classic = u.classicRunning; render(); });
void listen("flyoutShown", () => void refresh());
document.addEventListener("keydown", (e) => { if (e.key === "Escape") void hideFlyout(); });

render();
void refresh();
