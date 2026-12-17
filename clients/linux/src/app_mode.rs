//! `freefall-linux app`: el cliente detrás de la app de escritorio de Linux.
//!
//! ```text
//! freefall-linux app [--brain URL] [--mode guide|drive] [--confirm ask|approve] [--memory TEXT]
//! ```
//!
//! Corre en modo guide (explica, señala y dibuja; no actúa) o drive (clics y
//! teclas reales por XTest) con la pantalla completa, se queda vivo entre tareas y habla con la interfaz por la
//! entrada y la salida estándar (ver `freefall_client_core::app`). La velocidad
//! del puntero sale de `FREEFALL_MOUSE_SPEED` (pixeles por segundo, 0 brinca).

use freefall_client_core::app::{self, AppOptions, AppParts};
use freefall_client_core::protocol::{DEFAULT_BRAIN_URL, Mode};
use freefall_client_core::safety::ConfirmPolicy;

use crate::{CLIENT_NAME, require_monitor, user_monitor};

pub const USAGE: &str = "usage: freefall-linux app [--brain URL] [--mode guide|drive] [--confirm ask|approve] [--memory TEXT]";

pub fn parse(args: &[String]) -> Result<AppOptions, String> {
    let mut opts = AppOptions {
        client_name: CLIENT_NAME.into(),
        brain: DEFAULT_BRAIN_URL.into(),
        mode: Mode::Drive,
        confirm: ConfirmPolicy::Ask,
        memory: None,
    };
    let mut it = args.iter();
    while let Some(flag) = it.next() {
        let mut value = || it.next().cloned().ok_or(format!("{flag} needs a value"));
        match flag.as_str() {
            "--brain" => opts.brain = value()?,
            "--mode" => {
                opts.mode = match value()?.as_str() {
                    "guide" => Mode::Guide,
                    "drive" => Mode::Drive,
                    other => return Err(format!("--mode is guide or drive, not {other}")),
                }
            }
            "--confirm" => {
                opts.confirm = match value()?.as_str() {
                    "ask" => ConfirmPolicy::Ask,
                    "approve" => ConfirmPolicy::Approve,
                    other => return Err(format!("--confirm is ask or approve, not {other}")),
                }
            }
            "--memory" => opts.memory = Some(value()?),
            "--help" | "-h" => return Err(USAGE.into()),
            other => return Err(format!("unknown argument {other}\n{USAGE}")),
        }
    }
    Ok(opts)
}

/// Arranca el modo app; regresa el código de salida del proceso.
pub fn main(args: &[String]) -> i32 {
    let opts = match parse(args) {
        Ok(o) => o,
        Err(e) => {
            eprintln!("{e}");
            return 2;
        }
    };
    let events = app::write_events();
    let commands = app::read_commands(events.clone());
    let parts = Box::new(move |mode: Mode| -> Result<AppParts, String> {
        let real = crate::real_backends(mode, None)?;
        let monitor = require_monitor(mode, real.monitor)?;
        Ok(AppParts {
            backends: real.backends,
            monitor: user_monitor(monitor),
            launcher: launcher(),
        })
    });
    app::run_app(&opts, parts, commands, events);
    0
}

#[cfg(target_os = "linux")]
fn launcher() -> Option<freefall_client_core::session::Launcher> {
    Some(Box::new(crate::launcher::open))
}

#[cfg(not(target_os = "linux"))]
fn launcher() -> Option<freefall_client_core::session::Launcher> {
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    fn s(v: &[&str]) -> Vec<String> {
        v.iter().map(|x| x.to_string()).collect()
    }

    #[test]
    fn app_mode_defaults_to_drive_with_confirmations_asked() {
        // Sin argumentos: actúa de verdad (drive) y las confirmaciones las
        // contesta el usuario en la interfaz.
        let o = parse(&[]).unwrap();
        assert_eq!((o.mode, o.confirm), (Mode::Drive, ConfirmPolicy::Ask));
        let o = parse(&s(&["--confirm", "approve", "--memory", "habla en español"])).unwrap();
        assert_eq!(o.confirm, ConfirmPolicy::Approve);
        assert_eq!(o.memory.as_deref(), Some("habla en español"));
        assert!(parse(&s(&["--confirm", "maybe"])).is_err());
        // El modo guía explica y señala sin actuar; cualquier otro modo se rechaza.
        assert_eq!(parse(&s(&["--mode", "guide"])).unwrap().mode, Mode::Guide);
        assert!(parse(&s(&["--mode", "background"])).is_err());
        assert!(parse(&s(&["--bogus"])).is_err());
    }
}
