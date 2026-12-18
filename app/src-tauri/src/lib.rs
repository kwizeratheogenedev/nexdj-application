//! NexDJ Music desktop shell.
//!
//! Starts the local audio engine (Python, bundled by PyInstaller) on a free port, opens the UI
//! with that port injected as `window.__NEXDJ_API__`, and stops the engine when the app exits.
//! The engine is also given our process id and exits on its own if we ever die without cleanup.

use std::fs::{self, File};
use std::net::TcpListener;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;

use tauri::{AppHandle, Manager, RunEvent, State, WebviewUrl, WebviewWindowBuilder};

struct Engine {
    port: u16,
    child: Mutex<Option<Child>>,
    log: PathBuf,
}

fn free_port() -> u16 {
    TcpListener::bind("127.0.0.1:0")
        .and_then(|l| l.local_addr())
        .map(|a| a.port())
        .unwrap_or(8765)
}

fn log_path(app: &AppHandle) -> PathBuf {
    let dir = app
        .path()
        .app_local_data_dir()
        .unwrap_or_else(|_| std::env::temp_dir())
        .join("logs");
    let _ = fs::create_dir_all(&dir);
    dir.join("engine.log")
}

/// Development runs the engine from source with the repo's virtualenv;
/// release runs the bundled `engine/nexdj-engine.exe` next to FFmpeg.
fn engine_command(app: &AppHandle, port: u16) -> Result<Command, String> {
    let port = port.to_string();
    let pid = std::process::id().to_string();

    #[cfg(debug_assertions)]
    let mut cmd = {
        let _ = app;
        let root = dunce::simplified(&PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..").join(".."))
            .to_path_buf();
        let python = root.join(".venv").join("Scripts").join("python.exe");
        let mut c = Command::new(python);
        c.arg(root.join("engine").join("server.py"));
        c
    };

    #[cfg(not(debug_assertions))]
    let mut cmd = {
        let res = app.path().resource_dir().map_err(|e| e.to_string())?;
        let dir = dunce::simplified(&res.join("engine")).to_path_buf();
        let exe = dir.join("nexdj-engine.exe");
        if !exe.exists() {
            return Err(format!("The audio engine is missing ({}). Please reinstall NexDJ Music.", exe.display()));
        }
        let mut c = Command::new(exe);
        c.current_dir(&dir);
        c.env("NEXDJ_FFMPEG", dir.join("ffmpeg.exe"));
        // Projects and the analysis cache live in the per-user app data folder, never next to the program.
        if let Ok(data) = app.path().app_local_data_dir() {
            let data = dunce::simplified(&data.join("data")).to_path_buf();
            let _ = std::fs::create_dir_all(&data);
            c.env("NEXDJ_DATA", data);
        }
        c
    };

    cmd.args(["--port", &port, "--parent-pid", &pid]);
    cmd.env("PYTHONIOENCODING", "utf-8");
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    Ok(cmd)
}

fn spawn_engine(app: &AppHandle, port: u16, log: &PathBuf) -> Result<Child, String> {
    let mut cmd = engine_command(app, port)?;
    let out = File::create(log).map_err(|e| e.to_string())?;
    let err = out.try_clone().map_err(|e| e.to_string())?;
    cmd.stdin(Stdio::null()).stdout(Stdio::from(out)).stderr(Stdio::from(err));
    let child = cmd.spawn().map_err(|e| format!("Could not start the audio engine: {e}"))?;
    #[cfg(windows)]
    job::adopt(&child);
    Ok(child)
}

/// A Windows job object that kills the engine and everything it started (analysis workers,
/// FFmpeg) the moment this app's process ends, even if it crashes or is killed.
#[cfg(windows)]
mod job {
    use std::os::windows::io::AsRawHandle;
    use std::sync::OnceLock;
    use windows_sys::Win32::Foundation::HANDLE;
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
        SetInformationJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };

    struct Job(HANDLE);
    unsafe impl Send for Job {}
    unsafe impl Sync for Job {}
    static JOB: OnceLock<Option<Job>> = OnceLock::new();

    fn handle() -> Option<HANDLE> {
        JOB.get_or_init(|| unsafe {
            let h = CreateJobObjectW(std::ptr::null(), std::ptr::null());
            if h.is_null() {
                return None;
            }
            let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            let ok = SetInformationJobObject(
                h,
                JobObjectExtendedLimitInformation,
                &info as *const _ as *const _,
                std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            );
            if ok == 0 { None } else { Some(Job(h)) } // the handle lives as long as the app
        })
        .as_ref()
        .map(|j| j.0)
    }

    pub fn adopt(child: &std::process::Child) {
        if let Some(job) = handle() {
            unsafe {
                AssignProcessToJobObject(job, child.as_raw_handle() as HANDLE);
            }
        }
    }
}

/// Append a line to logs/shell.log (app lifecycle, for support and debugging).
fn shell_log(app: &AppHandle, msg: &str) {
    use std::io::Write;
    let path = log_path(app).with_file_name("shell.log");
    if let Ok(mut f) = fs::OpenOptions::new().create(true).append(true).open(path) {
        let t = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_secs())
            .unwrap_or(0);
        let _ = writeln!(f, "{t} {msg}");
    }
}

fn stop_engine(engine: &Engine) {
    if let Some(mut child) = engine.child.lock().unwrap().take() {
        let _ = child.kill();
        let _ = child.wait();
    }
}

/// Restart the engine on the same port (used by the UI when the engine stops responding).
#[tauri::command]
fn restart_engine(app: AppHandle, engine: State<Engine>) -> Result<(), String> {
    stop_engine(&engine);
    let child = spawn_engine(&app, engine.port, &engine.log)?;
    *engine.child.lock().unwrap() = Some(child);
    Ok(())
}

/// Whether the engine process is still alive, plus where its log is (for support).
#[tauri::command]
fn engine_status(engine: State<Engine>) -> serde_json::Value {
    let running = match engine.child.lock().unwrap().as_mut() {
        Some(c) => matches!(c.try_wait(), Ok(None)),
        None => false,
    };
    serde_json::json!({ "running": running, "port": engine.port, "log": engine.log })
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            if let Some(w) = app.get_webview_window("main") {
                let _ = w.unminimize();
                let _ = w.set_focus();
            }
        }))
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .invoke_handler(tauri::generate_handler![restart_engine, engine_status])
        .setup(|app| {
            let handle = app.handle().clone();
            shell_log(&handle, &format!("start pid={}", std::process::id()));
            let port = free_port();
            let log = log_path(&handle);
            let child = match spawn_engine(&handle, port, &log) {
                Ok(c) => Some(c),
                Err(e) => {
                    let _ = fs::write(&log, &e);
                    None
                }
            };
            app.manage(Engine { port, child: Mutex::new(child), log });

            WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                .title("NexDJ Music")
                .inner_size(1360.0, 880.0)
                .min_inner_size(960.0, 640.0)
                .initialization_script(&format!("window.__NEXDJ_API__ = 'http://127.0.0.1:{port}';"))
                .build()?;
            shell_log(&handle, &format!("window created, engine port {port}"));
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building NexDJ Music");

    app.run(|handle, event| match event {
        RunEvent::WindowEvent { label, event: tauri::WindowEvent::Destroyed, .. } => {
            shell_log(handle, &format!("window '{label}' destroyed"));
        }
        RunEvent::ExitRequested { code, .. } => {
            shell_log(handle, &format!("exit requested (code {code:?})"));
        }
        RunEvent::Exit => {
            shell_log(handle, "exit");
            if let Some(engine) = handle.try_state::<Engine>() {
                stop_engine(&engine);
            }
        }
        _ => {}
    });
}
