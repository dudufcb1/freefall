//! Modo app: el cliente se queda vivo detrás de una interfaz de escritorio.
//!
//! La interfaz le manda órdenes por la entrada estándar y recibe lo que pasa
//! por la salida, un objeto JSON por línea en cada dirección:
//!
//! ```text
//! entrada  {"type":"text","text":"abre la calculadora"}
//!          {"type":"confirm","id":"c_1","approved":true}
//!          {"type":"stop"} | {"type":"memory","text":"..."} | {"type":"quit"}
//! salida   {"type":"ready","session":"s_1","brain":"...","provider":"..."}
//!          {"type":"label","label":"Working","detail":null}
//!          {"type":"say","text":"..."} | {"type":"task","state":"done","title":"..."}
//!          {"type":"confirm","id":"c_1","summary":"...","countdown":8.0}
//!          {"type":"draw","line":"box 10 20 30 40","region":[x,y,w,h],"frame":[w,h]}
//!          {"type":"act","x":812.5,"y":440.5} | {"type":"stopped"}
//!          {"type":"error","code":"...","message":"..."}
//! ```
//!
//! La sesión no muere con un paro: Esc dos veces (o el botón de la app) detiene
//! la tarea y la siguiente instrucción sigue en la misma conversación. Si el
//! cerebro se cae, se reconecta solo.

use std::collections::HashMap;
use std::sync::mpsc::{Receiver, Sender, TryRecvError};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};

use crate::backend::Backends;
use crate::protocol::{BrainEvent, Mode};
use crate::safety::ConfirmPolicy;
use crate::session::{Client, ClientConfig, Launcher, Note, UserMonitor};
use crate::transport::{Transport, WsTransport};

/// Lo que la interfaz le pide al cliente.
#[derive(Debug, Clone, PartialEq, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum UiCommand {
    Text { text: String },
    /// Corrección a media tarea: interrumpe lo que esté haciendo y manda el
    /// texto (la orden original con la aclaración) como tarea nueva.
    Steer { text: String },
    Confirm { id: String, approved: bool },
    Stop,
    Memory { text: String },
    /// Zonas del escritorio `[x, y, w, h]` que no deben salir en los cuadros.
    Mask { rects: Vec<[f64; 4]> },
    /// Conversación nueva con el cerebro (limpia el contexto), opcionalmente
    /// en otro modo (`guide` explica y señala, `drive` opera).
    Restart { mode: Option<Mode> },
    /// Monitor fijo donde trabaja (id de `ready.displays`); None: el del ratón.
    Display { display: Option<u32> },
    Quit,
}

/// Un monitor como lo ve la interfaz (puntos globales).
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct UiDisplay {
    pub id: u32,
    pub x: f64,
    pub y: f64,
    pub width: f64,
    pub height: f64,
}

/// Lo que el cliente le avisa a la interfaz.
#[derive(Debug, Clone, PartialEq, Serialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum UiEvent {
    Ready {
        session: String,
        brain: String,
        provider: Option<String>,
        mode: Mode,
        displays: Vec<UiDisplay>,
    },
    /// Un comando que el cliente ejecutó (o rechazó), para la actividad.
    Step {
        line: String,
        ok: bool,
        error: Option<String>,
    },
    Label {
        label: String,
        detail: Option<String>,
    },
    Say {
        text: String,
    },
    Task {
        state: String,
        title: String,
    },
    Confirm {
        id: String,
        summary: String,
        countdown: f64,
    },
    Draw {
        line: String,
        region: [f64; 4],
        frame: [u32; 2],
    },
    Act {
        x: f64,
        y: f64,
    },
    /// El mensaje con el que el agente cerró la tarea.
    Done {
        text: String,
    },
    Stopped,
    Error {
        code: String,
        message: String,
    },
}

/// Las piezas del sistema operativo para una sesión, nuevas en cada conexión.
pub struct AppParts {
    pub backends: Backends,
    pub monitor: UserMonitor,
    pub launcher: Option<Launcher>,
}

/// Arma las piezas para el modo dado (drive necesita XTest; guide no actúa).
pub type PartsFactory = Box<dyn FnMut(Mode) -> Result<AppParts, String>>;

/// Cómo terminó una conexión con el cerebro.
enum Next {
    Quit,
    Restart(Option<Mode>),
}

#[derive(Debug, Clone)]
pub struct AppOptions {
    pub client_name: String,
    pub brain: String,
    pub mode: Mode,
    /// Las confirmaciones (mandar, borrar, pagar) las contesta el usuario en la
    /// interfaz (`Ask`) o se aprueban solas (`Approve`).
    pub confirm: ConfirmPolicy,
    /// Instrucciones personalizadas que se mandan como `memory.set` al conectar.
    pub memory: Option<String>,
}

/// Cada cuánto se manda un cuadro: más seguido mientras hay una tarea.
const FRAME_ACTIVE: Duration = Duration::from_millis(500);
const FRAME_IDLE: Duration = Duration::from_millis(2000);
const RECONNECT_WAIT: Duration = Duration::from_secs(2);

/// Corre el modo app hasta que la interfaz mande `quit` o cierre la entrada.
pub fn run_app(opts: &AppOptions, mut parts: PartsFactory, commands: Receiver<UiCommand>, events: Sender<UiEvent>) {
    let mut opts = opts.clone();
    let mut pinned: Option<u32> = None;
    loop {
        let outcome = parts(opts.mode).and_then(|p| {
            let t = WsTransport::connect(&opts.brain, Duration::from_secs(5))?;
            serve(&opts, p, t, &commands, &events, &mut pinned)
        });
        match outcome {
            Ok(Next::Quit) => return,
            Ok(Next::Restart(mode)) => {
                if let Some(mode) = mode {
                    opts.mode = mode;
                }
            }
            Err(message) => {
                let _ = events.send(UiEvent::Error {
                    code: "connection".into(),
                    message,
                });
                // Lo que llegó mientras no había cerebro se descarta, salvo quit.
                let deadline = Instant::now() + RECONNECT_WAIT;
                while Instant::now() < deadline {
                    match commands.recv_timeout(Duration::from_millis(100)) {
                        Ok(UiCommand::Quit) | Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => return,
                        _ => {}
                    }
                }
            }
        }
    }
}

/// Una conexión con el cerebro: `Ok` cuando la interfaz pidió salir o una
/// conversación nueva; `Err` si la conexión se cayó.
fn serve<T: Transport>(
    opts: &AppOptions,
    parts: AppParts,
    t: T,
    commands: &Receiver<UiCommand>,
    events: &Sender<UiEvent>,
    pinned: &mut Option<u32>,
) -> Result<Next, String> {
    let mut cfg = ClientConfig::new(&opts.client_name);
    cfg.mode = opts.mode;
    cfg.drive_consent = opts.mode == Mode::Drive;
    cfg.confirm = opts.confirm;
    cfg.draw = true;
    let mut c = Client::new(cfg, t, parts.backends);
    c.set_user_monitor(parts.monitor);
    if let Some(launcher) = parts.launcher {
        c.set_launcher(launcher);
    }
    let notes = events.clone();
    c.set_note_sink(Box::new(move |note| {
        let _ = notes.send(match note {
            Note::Draw { line, mapping } => UiEvent::Draw {
                line,
                region: mapping.region,
                frame: mapping.frame,
            },
            Note::Act { x, y } => UiEvent::Act { x, y },
            Note::Done { text } => UiEvent::Done { text },
        });
    }));
    let created = c.start(Duration::from_secs(5))?;
    if let Some(memory) = opts.memory.as_deref().filter(|m| !m.trim().is_empty()) {
        c.set_memory(memory)?;
    }
    let displays = c
        .displays()
        .into_iter()
        .map(|d| UiDisplay {
            id: d.id,
            x: d.origin[0],
            y: d.origin[1],
            width: d.width_pt,
            height: d.height_pt,
        })
        .collect();
    let _ = events.send(UiEvent::Ready {
        session: created.session,
        brain: created.brain,
        provider: created.provider,
        mode: opts.mode,
        displays,
    });
    if let Some(d) = *pinned {
        c.set_display(d);
    }
    c.capture_once()?;
    let mut last_frame = Instant::now();
    let mut active = false;
    let mut lines: HashMap<String, String> = HashMap::new();
    let mut reported = 0usize;
    loop {
        loop {
            match commands.try_recv() {
                Ok(UiCommand::Quit) | Err(TryRecvError::Disconnected) => return Ok(Next::Quit),
                Ok(UiCommand::Restart { mode }) => {
                    let _ = c.stop_all();
                    return Ok(Next::Restart(mode));
                }
                Ok(UiCommand::Display { display }) => {
                    *pinned = display;
                    match display {
                        Some(d) => {
                            c.set_display(d);
                        }
                        None => c.follow_pointer(),
                    }
                    c.capture_once()?;
                    last_frame = Instant::now();
                }
                Ok(cmd) => {
                    if apply(&mut c, cmd, *pinned)? {
                        active = true;
                        last_frame = Instant::now();
                    }
                }
                Err(TryRecvError::Empty) => break,
            }
        }
        c.poll_user()?;
        let event = c.pump(Duration::from_millis(50))?;
        if let Some(BrainEvent::Commands(batch)) = &event {
            for cmd in &batch.cmds {
                lines.insert(cmd.cmd_id.clone(), cmd.line.clone());
            }
        }
        for r in c.results.iter().skip(reported) {
            let _ = events.send(UiEvent::Step {
                line: lines.get(&r.cmd_id).cloned().unwrap_or_else(|| r.cmd_id.clone()),
                ok: r.ok,
                error: r.error.clone(),
            });
        }
        reported = c.results.len();
        if c.stopped() {
            active = false;
            let _ = events.send(UiEvent::Stopped);
            c.resume();
        }
        if let Some(event) = event {
            if let BrainEvent::TaskUpdated(task) = &event {
                active = matches!(task.state.as_str(), "active" | "queued");
            }
            if let Some(ui) = to_ui(event) {
                let _ = events.send(ui);
            }
        }
        let every = if active { FRAME_ACTIVE } else { FRAME_IDLE };
        if last_frame.elapsed() >= every {
            c.capture_once()?;
            last_frame = Instant::now();
        }
    }
}

/// Aplica una orden de la interfaz. Devuelve `true` si arrancó una tarea.
fn apply<T: Transport>(c: &mut Client<T>, cmd: UiCommand, pinned: Option<u32>) -> Result<bool, String> {
    match cmd {
        UiCommand::Text { text } if !text.trim().is_empty() => {
            // Un cuadro fresco antes del texto: el modelo planea sobre lo que
            // el usuario ve ahora, no sobre el de hace dos segundos, en el
            // monitor fijo o, si no hay, en el que tiene el ratón.
            match pinned {
                Some(d) => {
                    c.set_display(d);
                }
                None => c.follow_pointer(),
            }
            c.capture_once()?;
            c.send_text(&text)?;
            Ok(true)
        }
        UiCommand::Steer { text } => {
            c.interrupt_for_steer()?;
            apply(c, UiCommand::Text { text }, pinned)
        }
        UiCommand::Text { .. } | UiCommand::Quit | UiCommand::Restart { .. } | UiCommand::Display { .. } => Ok(false),
        UiCommand::Confirm { id, approved } => c.reply_confirm(&id, approved).map(|_| false),
        UiCommand::Stop => c.stop_all().map(|_| false),
        UiCommand::Memory { text } => c.set_memory(&text).map(|_| false),
        UiCommand::Mask { rects } => {
            c.set_capture_mask(rects);
            Ok(false)
        }
    }
}

/// Los eventos del cerebro que le importan a la interfaz.
fn to_ui(event: BrainEvent) -> Option<UiEvent> {
    Some(match event {
        BrainEvent::Label(l) => UiEvent::Label {
            label: l.label,
            detail: l.detail,
        },
        BrainEvent::Say(s) => UiEvent::Say { text: s.text },
        BrainEvent::TaskUpdated(t) => UiEvent::Task {
            state: t.state,
            title: t.title,
        },
        BrainEvent::ConfirmRequest(r) => UiEvent::Confirm {
            id: r.confirm_id,
            summary: r.summary,
            countdown: r.countdown_s,
        },
        BrainEvent::Error(e) => UiEvent::Error {
            code: e.code,
            message: e.message,
        },
        _ => return None,
    })
}

/// Lee órdenes JSON de la entrada estándar en un hilo aparte. Una línea mal
/// formada se reporta y se ignora; cerrar la entrada equivale a `quit`.
pub fn read_commands(events: Sender<UiEvent>) -> Receiver<UiCommand> {
    let (tx, rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        for line in std::io::stdin().lines() {
            let Ok(line) = line else { break };
            if line.trim().is_empty() {
                continue;
            }
            match serde_json::from_str::<UiCommand>(&line) {
                Ok(cmd) => {
                    if tx.send(cmd).is_err() {
                        break;
                    }
                }
                Err(err) => {
                    let _ = events.send(UiEvent::Error {
                        code: "bad_ui_command".into(),
                        message: err.to_string(),
                    });
                }
            }
        }
    });
    rx
}

/// Escribe los eventos en la salida estándar en un hilo aparte, uno por línea.
pub fn write_events() -> Sender<UiEvent> {
    let (tx, rx) = std::sync::mpsc::channel::<UiEvent>();
    std::thread::spawn(move || {
        use std::io::Write;
        let stdout = std::io::stdout();
        for event in rx {
            let Ok(line) = serde_json::to_string(&event) else { continue };
            let mut out = stdout.lock();
            if writeln!(out, "{line}").and_then(|_| out.flush()).is_err() {
                break;
            }
        }
    });
    tx
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ui_commands_parse_from_json_lines() {
        // La interfaz manda órdenes en JSON con un campo "type"; cada forma
        // conocida debe convertirse a su variante y una desconocida fallar.
        let parse = |s: &str| serde_json::from_str::<UiCommand>(s);
        assert_eq!(
            parse(r#"{"type":"text","text":"hola"}"#).unwrap(),
            UiCommand::Text { text: "hola".into() }
        );
        assert_eq!(
            parse(r#"{"type":"confirm","id":"c_1","approved":true}"#).unwrap(),
            UiCommand::Confirm {
                id: "c_1".into(),
                approved: true
            }
        );
        assert_eq!(parse(r#"{"type":"stop"}"#).unwrap(), UiCommand::Stop);
        assert_eq!(
            parse(r#"{"type":"steer","text":"de las largas"}"#).unwrap(),
            UiCommand::Steer { text: "de las largas".into() }
        );
        // Limpiar el contexto (con o sin cambio de modo) y fijar o soltar el monitor.
        assert_eq!(
            parse(r#"{"type":"restart","mode":"guide"}"#).unwrap(),
            UiCommand::Restart { mode: Some(Mode::Guide) }
        );
        assert_eq!(parse(r#"{"type":"restart"}"#).unwrap(), UiCommand::Restart { mode: None });
        assert_eq!(
            parse(r#"{"type":"display","display":2}"#).unwrap(),
            UiCommand::Display { display: Some(2) }
        );
        assert_eq!(
            parse(r#"{"type":"display","display":null}"#).unwrap(),
            UiCommand::Display { display: None }
        );
        assert!(parse(r#"{"type":"bogus"}"#).is_err());
    }

    #[test]
    fn ui_events_serialize_with_their_type() {
        // La interfaz distingue los eventos por "type": un dibujo debe salir
        // con su línea, la región en coordenadas globales y el tamaño del cuadro.
        let draw = UiEvent::Draw {
            line: "box 1 2 3 4".into(),
            region: [0.0, 0.0, 100.0, 50.0],
            frame: [200, 100],
        };
        let v: serde_json::Value = serde_json::to_value(&draw).unwrap();
        assert_eq!(v["type"], "draw");
        assert_eq!(v["frame"][0], 200);
        assert_eq!(serde_json::to_value(UiEvent::Stopped).unwrap()["type"], "stopped");
    }
}
