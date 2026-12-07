// Small helpers shared by the main window and the tray flyout.
import type { Status } from "./engine";

export function esc(value: unknown): string {
  return String(value ?? "")
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

export const STATUS_LABEL: Record<Status, string> = {
  clean: "Ready", review: "Needs review", blocked: "Blocked", duplicate: "In library",
  done: "Filed", recycled: "Recycled", deleted: "Deleted", failed: "Failed",
  queued: "Waiting", working: "Working", downloading: "Downloading",
};

export function statusChip(status: Status): string {
  const spin = status === "working" ? `<span class="spinner" style="width:10px;height:10px;margin-right:6px"></span>` : "";
  return `<span class="status s-${status}">${spin}${STATUS_LABEL[status] ?? status}</span>`;
}

// A steady colour per album for placeholder covers.
const PALETTE = ["#18334a", "#3a2a44", "#3d2b22", "#4a3b26", "#2d3a2a", "#3a2226", "#283646", "#3b3524", "#2c2f3a"];
export function placeholderColour(text: string): string {
  let h = 0;
  for (const ch of text) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return PALETTE[h % PALETTE.length];
}

export function cover(thumb: string | null | undefined, title: string, size: number, radius = 8): string {
  if (thumb) {
    return `<img class="cover" src="${esc(thumb)}" alt="" style="width:${size}px;height:${size}px;border-radius:${radius}px">`;
  }
  const initial = esc((title.trim()[0] ?? "?").toUpperCase());
  return `<span class="cover cover-ph" aria-hidden="true" style="width:${size}px;height:${size}px;border-radius:${radius}px;background:${placeholderColour(title)};font-size:${Math.round(size / 2.6)}px">${initial}</span>`;
}

export const ICON = {
  search: `<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><circle cx="7" cy="7" r="5"/><path d="M11 11l3.5 3.5"/></svg>`,
  check: `<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M3 8.5l3 3 7-7"/></svg>`,
  logo: `<svg width="22" height="22" viewBox="0 0 22 22" aria-hidden="true"><circle cx="11" cy="11" r="10" fill="#1f1f24" stroke="#c9ccd1" stroke-width="1.5"/><circle cx="11" cy="11" r="4" fill="#4cc38a"/></svg>`,
  pause: `<svg width="14" height="14" viewBox="0 0 14 14" fill="currentColor" aria-hidden="true"><rect x="3" y="2" width="3" height="10" rx="1"/><rect x="8" y="2" width="3" height="10" rx="1"/></svg>`,
  play: `<svg width="14" height="14" viewBox="0 0 14 14" fill="currentColor" aria-hidden="true"><path d="M4 2.5v9l8-4.5z"/></svg>`,
  folderDown: `<svg width="18" height="18" viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round" aria-hidden="true"><path d="M1.75 4.5c0-.7.55-1.25 1.25-1.25h3.6l1.6 1.75H15c.7 0 1.25.55 1.25 1.25v7.5c0 .7-.55 1.25-1.25 1.25H3c-.7 0-1.25-.55-1.25-1.25z"/><path d="M9 7.5v4.5M7 10l2 2 2-2" stroke-linecap="round"/></svg>`,
  library: `<svg width="18" height="18" viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="2.75" width="3" height="12.5" rx=".75"/><rect x="6.5" y="2.75" width="3" height="12.5" rx=".75"/><path d="M11.2 4.1l2.85-.95 3.2 11.55-2.85.95z"/></svg>`,
  gear: `<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><circle cx="8" cy="8" r="2.5"/><path d="M8 1.5v2M8 12.5v2M1.5 8h2M12.5 8h2M3.4 3.4l1.4 1.4M11.2 11.2l1.4 1.4M3.4 12.6l1.4-1.4M11.2 4.8l1.4-1.4"/></svg>`,
};

// In-app dialog: resolves true when the main button is pressed.
export function confirmDialog(opts: {
  title: string; body?: string; items?: string[]; ok: string; danger?: boolean; cancel?: string;
}): Promise<boolean> {
  return new Promise((resolve) => {
    const back = document.createElement("div");
    back.className = "modal-back";
    back.innerHTML = `
      <div class="modal" role="dialog" aria-modal="true" aria-labelledby="dlg-title">
        <h2 id="dlg-title" style="font-size:18px">${esc(opts.title)}</h2>
        ${opts.body ? `<p style="margin:0;color:#d6d6d6;line-height:1.5;white-space:pre-line;overflow-wrap:anywhere">${esc(opts.body)}</p>` : ""}
        ${opts.items?.length ? `<ul>${opts.items.map((i) => `<li>${esc(i)}</li>`).join("")}</ul>` : ""}
        <div class="actions">
          <button data-r="0">${esc(opts.cancel ?? "Cancel")}</button>
          <button data-r="1" class="${opts.danger ? "danger" : "primary"}">${esc(opts.ok)}</button>
        </div>
      </div>`;
    const done = (r: boolean) => { back.remove(); document.removeEventListener("keydown", onKey); resolve(r); };
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") done(false); };
    back.addEventListener("click", (e) => {
      const t = e.target as HTMLElement;
      if (t === back) done(false);
      const r = t.closest("button")?.getAttribute("data-r");
      if (r !== null && r !== undefined) done(r === "1");
    });
    document.addEventListener("keydown", onKey);
    document.body.appendChild(back);
    (back.querySelector("button[data-r='1']") as HTMLButtonElement).focus();
  });
}

export function toast(title: string, body = "", level: "info" | "warning" | "error" = "info"): void {
  let box = document.querySelector(".toasts");
  if (!box) {
    box = document.createElement("div");
    box.className = "toasts";
    document.body.appendChild(box);
  }
  const t = document.createElement("div");
  t.className = `toast ${level}`;
  t.setAttribute("role", "status");
  t.innerHTML = `<b>${esc(title)}</b><span class="muted">${esc(body)}</span>`;
  box.appendChild(t);
  setTimeout(() => t.remove(), 7000);
}

export function dayLabel(iso: string): string {
  const d = new Date(iso);
  const today = new Date();
  const yesterday = new Date(today);
  yesterday.setDate(today.getDate() - 1);
  const same = (a: Date, b: Date) => a.toDateString() === b.toDateString();
  if (same(d, today)) return "Today";
  if (same(d, yesterday)) return "Yesterday";
  return d.toLocaleDateString("en-AU", { day: "numeric", month: "long", year: d.getFullYear() === today.getFullYear() ? undefined : "numeric" });
}

export function timeLabel(iso: string): string {
  return new Date(iso).toLocaleTimeString("en-AU", { hour: "2-digit", minute: "2-digit", hour12: false });
}
