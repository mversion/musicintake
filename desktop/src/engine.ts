// Talking to the Python engine through the Tauri shell.
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";

export type Status =
  | "clean" | "review" | "blocked" | "duplicate" | "done" | "recycled" | "deleted" | "failed"
  | "queued" | "working" | "downloading";

export interface AlbumSummary {
  id: number;
  folder: string;
  album: string;
  artist: string;
  status: Status;
  statusText: string;
  similarity: number | null;
  inReview: boolean;
  thumb: string | null;
  result: string;
}

export interface Difference { key: string; points: number; text: string }
export interface Alert { level: "error" | "warning" | "info"; message: string; kind: string }
export interface Candidate {
  albumId: string; label: string; similarity: number; chosen: boolean;
  differences: Difference[]; trackNotes: string[]; tracklistMatches: boolean;
}
export interface ComparisonRow {
  key: string; name: string; ours: string; theirs: string; cost: number | null;
  differs: boolean; keepTag: string | null;
}
export interface TagRow { key: string; before: string; after: string; edited: boolean }

export interface AlbumDetail extends AlbumSummary {
  sourcePath: string;
  destPath?: string | null;
  thumbLarge?: string | null;
  alerts?: Alert[];
  acceptBlocker?: string;
  canDelete?: boolean;
  audio?: { tracks: number; length: string; sizeMB: number; qualities: string[] };
  genre?: { before: string[]; after: string | null };
  cover?: {
    current: { size: string; source: string } | null;
    chosen: { size: string; source: string } | null;
    kept: boolean; online: string[]; embedMax: number;
  } | null;
  files?: { index: number; src: string; dest: string; length: string; mbLength: string; quality: string }[];
  tags?: { name: string; rows: TagRow[] }[];
  edited?: number;
  library?: string | null;
  match?: {
    artist: string; album: string; year: number | null; country: string | null; media: string | null;
    label: string | null; tracks: number; albumId: string; link: string; similarity: number;
  };
  comparison?: ComparisonRow[];
  tracklist?: { matches: boolean; rows: { n: number; title: string; length: string; note: string }[]; missing: string[]; extra: string[] };
  candidates?: Candidate[];
}

export interface HistoryRow {
  id: number; ts: string; action: string; trigger: string; artist: string; album: string; year: string;
  release_id: string; similarity: number | null; quality: string; tracks: number | null;
  source: string; location: string; note: string;
}

export type Settings = Record<string, unknown>;

export interface UpdateInfo { version: string; notes: string; page: string; canInstall: boolean }

export function call<T = unknown>(method: string, params: Record<string, unknown> = {}): Promise<T> {
  return invoke<T>("engine_call", { method, params });
}

export interface EngineEvent { event: string; data: any }

export function onEngine(handler: (e: EngineEvent) => void): void {
  void listen<EngineEvent>("engine", (e) => handler(e.payload));
}

export interface UiState { paused: boolean; reviewCount: number; classicRunning: boolean }

export function onUi(handler: (s: UiState) => void): void {
  void listen<UiState>("ui", (e) => handler(e.payload));
}

export function onNavigate(handler: (page: string) => void): void {
  void listen<string>("navigate", (e) => handler(e.payload));
}

export const showMain = (page?: string) => invoke("show_main_window", { page: page ?? null });
export const hideFlyout = () => invoke("hide_flyout");
export const togglePause = () => invoke("toggle_pause");
export const quitApp = () => invoke("quit_app");

export function parseReleaseId(text: string): string | null {
  const m = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i.exec(text);
  return m ? m[0].toLowerCase() : null;
}
