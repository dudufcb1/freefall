//! Lo que la app de escritorio le pide a la sesión además del cliente sin
//! interfaz: dibujos para la capa transparente, dónde va a actuar el agente,
//! confirmaciones que contesta el usuario, parar y seguir, abrir apps e
//! instrucciones personalizadas.

use serde_json::{Value, json};

use super::Client;
use crate::plan::Mapping;
use crate::privacy::CaptureScope;
use crate::protocol::*;
use crate::transport::Transport;

/// Lo que la sesión le avisa en el momento a quien la maneja (la interfaz de
/// la app): no viaja al cerebro.
#[derive(Debug, Clone, PartialEq)]
pub enum Note {
    /// Una línea de dibujo o `point`, con el mapeo del cuadro al que se refiere
    /// para pasar sus pixeles a coordenadas de la pantalla.
    Draw { line: String, mapping: Mapping },
    /// El agente va a actuar en este punto global (antes de mover el puntero).
    Act { x: f64, y: f64 },
    /// El agente terminó y dejó un mensaje (`done "texto"`).
    Done { text: String },
}

pub type NoteSink = Box<dyn FnMut(Note)>;
/// Abre una app o carpeta por nombre (`open "Firefox"`); devuelve `observed.via`.
pub type Launcher = Box<dyn FnMut(&str) -> Result<&'static str, String>>;

impl<T: Transport> Client<T> {
    /// A quién avisarle de dibujos y de dónde va a actuar el agente.
    pub fn set_note_sink(&mut self, sink: NoteSink) {
        self.notes = Some(sink);
    }

    /// Cómo abrir apps y carpetas en modo drive (`open "nombre"`).
    pub fn set_launcher(&mut self, launcher: Launcher) {
        self.launcher = Some(launcher);
    }

    /// En pantalla completa, cambia al monitor donde está el puntero: la
    /// instrucción nueva se trabaja en la pantalla que el usuario está viendo.
    pub fn follow_pointer(&mut self) {
        let CaptureScope::FullScreen { display } = self.cfg.scope else { return };
        let Some((px, py)) = self.b.capture.pointer() else { return };
        let under = self.b.capture.displays().into_iter().find(|d| {
            let (x, y) = (d.origin[0], d.origin[1]);
            px >= x && py >= y && px < x + d.width_pt && py < y + d.height_pt
        });
        if let Some(d) = under.filter(|d| d.id != display) {
            self.cfg.scope = CaptureScope::FullScreen { display: d.id };
            self.guard = crate::privacy::FrameGuard::new(&self.cfg.scope);
        }
    }

    /// Los monitores que ve la captura.
    pub fn displays(&self) -> Vec<DisplayInfo> {
        self.b.capture.displays()
    }

    /// Fija el monitor de trabajo (pantalla completa). Devuelve si existe.
    pub fn set_display(&mut self, display: u32) -> bool {
        if !matches!(self.cfg.scope, CaptureScope::FullScreen { .. }) {
            return false;
        }
        if !self.b.capture.displays().iter().any(|d| d.id == display) {
            return false;
        }
        if self.cfg.scope.display() != display {
            self.cfg.scope = CaptureScope::FullScreen { display };
            self.guard = crate::privacy::FrameGuard::new(&self.cfg.scope);
        }
        true
    }

    /// Las zonas que la captura tapa (la barra de la app).
    pub fn set_capture_mask(&mut self, rects: Vec<[f64; 4]>) {
        self.b.capture.set_mask(rects);
    }

    /// La respuesta del usuario a un `confirm.request` (política `Ask`).
    pub fn reply_confirm(&mut self, confirm_id: &str, approved: bool) -> Result<(), String> {
        let approved = approved && !self.stopped;
        self.send(
            ev::CONFIRM_REPLY,
            &ConfirmReply {
                confirm_id: confirm_id.to_string(),
                approved,
            },
        )
    }

    /// Después de un paro (Esc dos veces o el botón de la app) la sesión sigue
    /// viva para la siguiente instrucción: el cerebro ya detuvo la tarea.
    pub fn resume(&mut self) {
        self.stopped = false;
    }

    /// El botón de parar de la app: lo mismo que Esc dos veces.
    pub fn stop_all(&mut self) -> Result<(), String> {
        self.stopped = true;
        self.halt(NackScope::Escape)
    }

    /// Interrumpe la tarea en curso para corregirla sobre la marcha: el cerebro
    /// la detiene (no acepta texto nuevo con una tarea a medias) pero la sesión
    /// no queda parada como con Esc dos veces.
    pub fn interrupt_for_steer(&mut self) -> Result<(), String> {
        self.halt(NackScope::UserInput)
    }

    /// Manda el texto de un `memory.set` (instrucciones personalizadas).
    pub fn set_memory(&mut self, text: &str) -> Result<(), String> {
        self.send(ev::MEMORY_SET, &json!({ "text": text }))
    }

    /// `open "name"`: no input events. A session with a target app opens only
    /// that app (`Notepad` is `notepad.exe`). Dry-run plans it; the clients
    /// have no launcher yet, so acting says so instead of acknowledging it.
    pub(super) fn open(&mut self, name: &str) -> Result<Value, String> {
        let app = |s: &str| s.trim().to_lowercase().trim_end_matches(".exe").to_string();
        if let CaptureScope::Private { name: target, .. } = &self.cfg.scope
            && app(name) != app(target)
        {
            return Err("off_target_app".into());
        }
        if self.cfg.mode == Mode::DryRun {
            return Ok(json!({ "via": "dry-run", "planned": ["open"] }));
        }
        let mode = self.cfg.mode;
        match self.launcher.as_mut() {
            Some(launch) if mode == Mode::Drive => launch(name).map(|via| json!({ "via": via })),
            _ => Err("bad_command: this client cannot open apps or folders yet".into()),
        }
    }

    /// `done "texto"`: el mensaje con el que el agente cierra la tarea.
    pub(super) fn note_done(&mut self, line: &str) {
        let rest = line.trim().split_once(char::is_whitespace).map_or("", |(_, r)| r);
        let text = crate::lines::unquote(rest).unwrap_or_else(|_| rest.to_string());
        if let (Some(sink), false) = (self.notes.as_mut(), text.trim().is_empty()) {
            sink(Note::Done { text });
        }
    }

    /// Pasa una línea de dibujo a la capa con el mapeo de su cuadro (o el del
    /// último cuadro si la línea no trae uno). Nunca manda entrada.
    pub(super) fn draw(&mut self, c: &WireCommand) -> Result<Value, String> {
        let seq = c.frame_seq.or(c.seq);
        let mapping = self
            .frames
            .iter()
            .rev()
            .find(|(s, _)| seq.is_none_or(|want| *s == want))
            .or_else(|| self.frames.back())
            .map(|(_, m)| *m)
            .ok_or("no_frame_mapping")?;
        match self.notes.as_mut() {
            Some(sink) => {
                sink(Note::Draw {
                    line: c.line.clone(),
                    mapping,
                });
                Ok(json!({ "via": "overlay" }))
            }
            None => Ok(json!({ "via": "noop" })),
        }
    }
}
