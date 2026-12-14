//! MusicIntake desktop app (the Rust shell over the Python engine).
//!
//! The window, tray and flyout are Tauri; matching, tagging, filing and watching still
//! run in the Python engine (`musicintake serve`), started here as a hidden child
//! process. The two talk JSON lines over stdin/stdout: requests get replies by id, and
//! the engine's unasked events are forwarded to the windows as `engine` events.

use std::collections::HashMap;
use std::io::{BufRead, BufReader, Write};
use std::os::windows::process::CommandExt;
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use serde_json::{json, Value};
use tauri::image::Image;
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{
    AppHandle, Emitter, Manager, PhysicalPosition, PhysicalSize, RunEvent, WebviewUrl,
    WebviewWindowBuilder, WindowEvent, Wry,
};
use tauri_plugin_notification::NotificationExt;
use tokio::sync::oneshot;

const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const TRAY_ID: &str = "musicintake";

/// Tray icons with a red count badge: index 0 = no badge, 10 = "9+".
const TRAY_ICONS: [&[u8]; 11] = [
    include_bytes!("../icons/tray/tray-0.png"),
    include_bytes!("../icons/tray/tray-1.png"),
    include_bytes!("../icons/tray/tray-2.png"),
    include_bytes!("../icons/tray/tray-3.png"),
    include_bytes!("../icons/tray/tray-4.png"),
    include_bytes!("../icons/tray/tray-5.png"),
    include_bytes!("../icons/tray/tray-6.png"),
    include_bytes!("../icons/tray/tray-7.png"),
    include_bytes!("../icons/tray/tray-8.png"),
    include_bytes!("../icons/tray/tray-9.png"),
    include_bytes!("../icons/tray/tray-10.png"),
];

type Pending = Arc<Mutex<HashMap<u64, oneshot::Sender<Result<Value, String>>>>>;

struct Engine {
    stdin: Mutex<ChildStdin>,
    child: Mutex<Child>,
    pending: Pending,
    next_id: AtomicU64,
}

#[derive(Default)]
struct Ui {
    paused: AtomicBool,
    review_count: AtomicUsize,
    classic_running: AtomicBool,
    told_about_tray: AtomicBool,
}

struct TrayItems {
    menu: Menu<Wry>,
    review: MenuItem<Wry>,
    pause: MenuItem<Wry>,
    update: MenuItem<Wry>,
    update_shown: AtomicBool,
}

fn has_arg(name: &str) -> bool {
    std::env::args().skip(1).any(|a| a.eq_ignore_ascii_case(name))
}

// The engine ---------------------------------------------------------------------

fn engine_command() -> Command {
    // A built app carries the engine next to it; a development run uses the
    // repository's Python environment.
    if let Some(dir) = std::env::current_exe().ok().and_then(|p| p.parent().map(PathBuf::from)) {
        let bundled = dir.join("engine").join("musicintake-engine.exe");
        if bundled.exists() {
            let mut cmd = Command::new(bundled);
            cmd.arg("serve");
            return cmd;
        }
    }
    let repo = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..").join("..");
    let mut cmd = Command::new(repo.join(".venv").join("Scripts").join("python.exe"));
    cmd.args(["-m", "musicintake", "serve"]).current_dir(&repo);
    cmd
}

fn start_engine(app: &AppHandle) -> Result<Engine, String> {
    let mut cmd = engine_command();
    // Tells the engine where the app is installed (start with Windows, updates, tray icon).
    if let Ok(exe) = std::env::current_exe() {
        cmd.env("MUSICINTAKE_SHELL", exe);
    }
    cmd.stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .creation_flags(CREATE_NO_WINDOW);
    let mut child = cmd.spawn().map_err(|e| format!("Couldn't start the MusicIntake engine: {e}"))?;
    let stdin = child.stdin.take().ok_or("No engine stdin")?;
    let stdout = child.stdout.take().ok_or("No engine stdout")?;
    let pending: Pending = Arc::default();

    let reader_pending = pending.clone();
    let reader_app = app.clone();
    std::thread::spawn(move || {
        for line in BufReader::new(stdout).lines() {
            let Ok(line) = line else { break };
            let Ok(msg) = serde_json::from_str::<Value>(&line) else { continue };
            if let Some(name) = msg.get("event").and_then(Value::as_str) {
                on_engine_event(&reader_app, name, msg.get("data").unwrap_or(&Value::Null));
                let _ = reader_app.emit("engine", &msg);
            } else if let Some(id) = msg.get("id").and_then(Value::as_u64) {
                if let Some(tx) = reader_pending.lock().unwrap().remove(&id) {
                    let reply = match msg.get("error") {
                        Some(err) => Err(err.as_str().unwrap_or("Engine error").to_string()),
                        None => Ok(msg.get("result").cloned().unwrap_or(Value::Null)),
                    };
                    let _ = tx.send(reply);
                }
            }
        }
        for (_, tx) in reader_pending.lock().unwrap().drain() {
            let _ = tx.send(Err("The engine stopped.".into()));
        }
        let _ = reader_app.emit("engine", json!({"event": "engineStopped", "data": null}));
    });

    Ok(Engine { stdin: Mutex::new(stdin), child: Mutex::new(child), pending, next_id: AtomicU64::new(1) })
}

impl Engine {
    fn write(&self, id: u64, method: &str, params: Value) -> Result<(), String> {
        let line = json!({"id": id, "method": method, "params": params}).to_string();
        let mut w = self.stdin.lock().unwrap();
        writeln!(w, "{line}").and_then(|_| w.flush()).map_err(|e| format!("The engine isn't running: {e}"))
    }

    async fn call(&self, method: &str, params: Value) -> Result<Value, String> {
        let id = self.next_id.fetch_add(1, Ordering::SeqCst);
        let (tx, rx) = oneshot::channel();
        self.pending.lock().unwrap().insert(id, tx);
        if let Err(e) = self.write(id, method, params) {
            self.pending.lock().unwrap().remove(&id);
            return Err(e);
        }
        match tokio::time::timeout(Duration::from_secs(120), rx).await {
            Ok(Ok(reply)) => reply,
            Ok(Err(_)) => Err("The engine stopped.".into()),
            Err(_) => {
                self.pending.lock().unwrap().remove(&id);
                Err(format!("The engine didn't answer '{method}' in time."))
            }
        }
    }

    fn stop(&self) {
        let _ = self.write(0, "shutdown", json!({}));
        std::thread::sleep(Duration::from_millis(800));
        let _ = self.child.lock().unwrap().kill();
    }
}

fn on_engine_event(app: &AppHandle, name: &str, data: &Value) {
    let ui = app.state::<Ui>();
    match name {
        "reviewCount" => {
            ui.review_count.store(data.as_u64().unwrap_or(0) as usize, Ordering::SeqCst);
            refresh_tray(app);
        }
        "classicRunning" => {
            ui.classic_running.store(data.as_bool().unwrap_or(false), Ordering::SeqCst);
            refresh_tray(app);
        }
        "updateAvailable" => {
            if let Some(items) = app.try_state::<TrayItems>() {
                let version = data.get("version").and_then(Value::as_str).unwrap_or("");
                let _ = items.update.set_text(format!("Update to {version}…"));
                if !items.update_shown.swap(true, Ordering::SeqCst) {
                    let _ = items.menu.insert(&items.update, 0);
                }
            }
        }
        // The engine has started the installer, which replaces the program files and
        // starts MusicIntake again: get out of its way.
        "updateInstalling" => quit(app),
        // Already shown by Sticky: the window's own message is enough.
        "notify" if data.get("inAppOnly").and_then(Value::as_bool) == Some(true) => {}
        "notify" => {
            let title = data.get("title").and_then(Value::as_str).unwrap_or("MusicIntake");
            let body = data.get("body").and_then(Value::as_str).unwrap_or("");
            let _ = app.notification().builder().title(title).body(body).show();
        }
        _ => {}
    }
}

#[tauri::command]
async fn engine_call(engine: tauri::State<'_, Engine>, method: String, params: Option<Value>) -> Result<Value, String> {
    engine.call(&method, params.unwrap_or_else(|| json!({}))).await
}

// Tray and windows ------------------------------------------------------------------

fn refresh_tray(app: &AppHandle) {
    let ui = app.state::<Ui>();
    let count = ui.review_count.load(Ordering::SeqCst);
    let paused = ui.paused.load(Ordering::SeqCst);
    let classic = ui.classic_running.load(Ordering::SeqCst);
    if let Some(tray) = app.tray_by_id(TRAY_ID) {
        if let Ok(icon) = Image::from_bytes(TRAY_ICONS[count.min(10)]) {
            let _ = tray.set_icon(Some(icon));
        }
        let state = if classic {
            "the classic app is watching"
        } else if paused {
            "watching paused"
        } else {
            "watching"
        };
        let waiting = match count {
            0 => String::new(),
            1 => "\n1 album waiting for your review".into(),
            n => format!("\n{n} albums waiting for your review"),
        };
        let _ = tray.set_tooltip(Some(format!("MusicIntake – {state}{waiting}")));
    }
    if let Some(items) = app.try_state::<TrayItems>() {
        let _ = items.review.set_text(match count {
            0 => "No albums need review".to_string(),
            1 => "1 album needs review…".to_string(),
            n => format!("{n} albums need review…"),
        });
        let _ = items.review.set_enabled(count > 0);
        let _ = items.pause.set_text(if paused { "Resume watching" } else { "Pause watching" });
    }
    for (_, w) in app.webview_windows() {
        let _ = w.emit("ui", json!({"paused": paused, "reviewCount": count, "classicRunning": classic}));
    }
}

fn show_main(app: &AppHandle) {
    if let Some(w) = app.get_webview_window("main") {
        let _ = w.unminimize();
        let _ = w.show();
        let _ = w.set_focus();
    }
    if let Some(f) = app.get_webview_window("flyout") {
        let _ = f.hide();
    }
}

fn toggle_flyout(app: &AppHandle, at: PhysicalPosition<f64>) {
    let Some(w) = app.get_webview_window("flyout") else { return };
    if w.is_visible().unwrap_or(false) {
        let _ = w.hide();
        return;
    }
    let size = w.outer_size().unwrap_or(PhysicalSize::new(380, 600));
    if let Ok(Some(monitor)) = app.monitor_from_point(at.x, at.y) {
        let area = monitor.work_area();
        let (w_px, h_px) = (size.width as i32, size.height as i32);
        let left = area.position.x + 8;
        let right = area.position.x + area.size.width as i32 - w_px - 8;
        let x = (at.x as i32 - w_px / 2).clamp(left, right.max(left));
        let y = area.position.y + area.size.height as i32 - h_px - 8;
        let _ = w.set_position(PhysicalPosition::new(x, y));
    }
    let _ = w.show();
    let _ = w.set_focus();
    let _ = w.emit("flyoutShown", ());
}

fn set_paused(app: &AppHandle, paused: bool) {
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        let engine = app.state::<Engine>();
        if engine.call("setPaused", json!({"paused": paused})).await.is_ok() {
            app.state::<Ui>().paused.store(paused, Ordering::SeqCst);
            refresh_tray(&app);
        }
    });
}

fn quit(app: &AppHandle) {
    let app = app.clone();
    std::thread::spawn(move || {
        app.state::<Engine>().stop();
        app.exit(0);
    });
}

#[tauri::command]
fn show_main_window(app: AppHandle, page: Option<String>) {
    show_main(&app);
    if let Some(page) = page {
        let _ = app.emit_to("main", "navigate", page);
    }
}

#[tauri::command]
fn hide_flyout(app: AppHandle) {
    if let Some(f) = app.get_webview_window("flyout") {
        let _ = f.hide();
    }
}

#[tauri::command]
fn toggle_pause(app: AppHandle) {
    let paused = app.state::<Ui>().paused.load(Ordering::SeqCst);
    set_paused(&app, !paused);
}

#[tauri::command]
fn quit_app(app: AppHandle) {
    quit(&app);
}

pub fn run() {
    let app = tauri::Builder::default()
        // Must come first: a second launch just brings this one forward.
        .plugin(tauri_plugin_single_instance::init(|app, args, _cwd| {
            // The installer runs "MusicIntake.exe --quit" to close a running copy first.
            if args.iter().any(|a| a.eq_ignore_ascii_case("--quit")) {
                quit(app);
            } else {
                show_main(app);
            }
        }))
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_notification::init())
        .manage(Ui::default())
        .invoke_handler(tauri::generate_handler![engine_call, show_main_window, hide_flyout, toggle_pause, quit_app])
        .setup(|app| {
            if has_arg("--quit") {
                // Nothing to close: MusicIntake wasn't running.
                std::process::exit(0);
            }
            let handle = app.handle().clone();
            app.manage(start_engine(&handle)?);

            let review = MenuItem::with_id(app, "review", "No albums need review", false, None::<&str>)?;
            let open = MenuItem::with_id(app, "open", "Open MusicIntake", true, None::<&str>)?;
            let pause = MenuItem::with_id(app, "pause", "Pause watching", true, None::<&str>)?;
            let quit_item = MenuItem::with_id(app, "quit", "Quit", true, None::<&str>)?;
            // Added to the top of the menu when the engine finds a newer release.
            let update = MenuItem::with_id(app, "update", "Update…", true, None::<&str>)?;
            let separator = PredefinedMenuItem::separator(app)?;
            let menu = Menu::with_items(app, &[&review, &open, &pause, &separator, &quit_item])?;
            app.manage(TrayItems { menu: menu.clone(), review, pause, update, update_shown: AtomicBool::new(false) });

            TrayIconBuilder::with_id(TRAY_ID)
                .icon(Image::from_bytes(TRAY_ICONS[0])?)
                .tooltip("MusicIntake")
                .menu(&menu)
                .show_menu_on_left_click(false)
                .on_menu_event(|app, event| match event.id().as_ref() {
                    "open" => show_main(app),
                    "review" => {
                        show_main(app);
                        let _ = app.emit_to("main", "navigate", "review");
                    }
                    "update" => {
                        show_main(app);
                        let _ = app.emit_to("main", "navigate", "update");
                    }
                    "pause" => {
                        let paused = app.state::<Ui>().paused.load(Ordering::SeqCst);
                        set_paused(app, !paused);
                    }
                    "quit" => quit(app),
                    _ => {}
                })
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        position,
                        ..
                    } = event
                    {
                        toggle_flyout(tray.app_handle(), position);
                    }
                })
                .build(app)?;

            let flyout = WebviewWindowBuilder::new(app, "flyout", WebviewUrl::App("flyout.html".into()))
                .title("MusicIntake")
                .inner_size(380.0, 600.0)
                .resizable(false)
                .decorations(false)
                .skip_taskbar(true)
                .always_on_top(true)
                .visible(false)
                .focused(false)
                .theme(Some(tauri::Theme::Dark))
                .build()?;
            let f2 = flyout.clone();
            flyout.on_window_event(move |event| {
                if let WindowEvent::Focused(false) = event {
                    let _ = f2.hide();
                }
            });

            // Closing the main window keeps MusicIntake running in the tray.
            if let Some(main) = app.get_webview_window("main") {
                let m2 = main.clone();
                let h2 = handle.clone();
                main.on_window_event(move |event| {
                    if let WindowEvent::CloseRequested { api, .. } = event {
                        api.prevent_close();
                        let _ = m2.hide();
                        let ui = h2.state::<Ui>();
                        if !ui.told_about_tray.swap(true, Ordering::SeqCst) {
                            let _ = h2
                                .notification()
                                .builder()
                                .title("MusicIntake is still running")
                                .body("It keeps watching from the tray. Right-click the tray icon to quit.")
                                .show();
                        }
                    }
                });
                // Started at sign-in: stay in the tray. Otherwise open the window.
                if !has_arg("--background") {
                    let _ = main.show();
                    let _ = main.set_focus();
                }
            }
            if has_arg("--updated") {
                let version = app.package_info().version.to_string();
                let _ = app
                    .notification()
                    .builder()
                    .title(format!("MusicIntake updated to {version}"))
                    .body("Your settings and history were kept.")
                    .show();
            }
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building MusicIntake");

    app.run(|app, event| {
        if let RunEvent::Exit = event {
            if let Some(engine) = app.try_state::<Engine>() {
                let _ = engine.child.lock().unwrap().kill();
            }
        }
    });
}
