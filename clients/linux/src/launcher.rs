//! `open "nombre"`: abre una app por el nombre que ve el usuario en su menú
//! (los archivos `.desktop`), o una carpeta con el gestor de archivos.
//!
//! La búsqueda del `.desktop` es pura y se prueba en cualquier sistema; lanzar
//! el proceso solo existe en Linux.

use std::path::{Path, PathBuf};

/// Una app instalada: su id (`firefox` de `firefox.desktop`) y sus nombres.
#[derive(Debug, Clone, PartialEq)]
pub struct DesktopEntry {
    pub id: String,
    pub names: Vec<String>,
    pub hidden: bool,
}

/// Lee el grupo `[Desktop Entry]`: `Name`, `Name[es]`, `GenericName`,
/// `Keywords` y si está oculta (`NoDisplay`/`Hidden`).
pub fn parse_desktop(id: &str, text: &str) -> Option<DesktopEntry> {
    let mut in_main = false;
    let mut names = Vec::new();
    let mut hidden = false;
    let mut is_app = false;
    for line in text.lines() {
        let line = line.trim();
        if line.starts_with('[') {
            in_main = line == "[Desktop Entry]";
            continue;
        }
        if !in_main {
            continue;
        }
        let Some((key, value)) = line.split_once('=') else { continue };
        let base = key.split('[').next().unwrap_or(key).trim();
        match base {
            "Name" | "GenericName" => names.push(value.trim().to_string()),
            "Keywords" => names.extend(value.split(';').map(str::trim).filter(|k| !k.is_empty()).map(String::from)),
            "NoDisplay" | "Hidden" if value.trim() == "true" => hidden = true,
            "Type" => is_app = value.trim() == "Application",
            _ => {}
        }
    }
    (is_app && !names.is_empty()).then(|| DesktopEntry {
        id: id.to_string(),
        names,
        hidden,
    })
}

/// Normaliza para comparar: minúsculas, sin acentos comunes ni espacios de más.
fn norm(s: &str) -> String {
    s.trim()
        .to_lowercase()
        .chars()
        .map(|c| match c {
            'á' | 'à' | 'ä' => 'a',
            'é' | 'è' | 'ë' => 'e',
            'í' | 'ì' | 'ï' => 'i',
            'ó' | 'ò' | 'ö' => 'o',
            'ú' | 'ù' | 'ü' => 'u',
            other => other,
        })
        .collect()
}

/// La mejor app para un nombre: primero coincidencia exacta con su nombre o
/// id, luego un nombre que empiece igual, luego uno que lo contenga. Las
/// visibles en el menú ganan a las ocultas.
pub fn best_match<'a>(name: &str, entries: &'a [DesktopEntry]) -> Option<&'a DesktopEntry> {
    let want = norm(name);
    if want.is_empty() {
        return None;
    }
    let score = |e: &DesktopEntry| -> Option<u8> {
        let ids = std::iter::once(e.id.as_str()).chain(e.names.iter().map(String::as_str));
        let mut best: Option<u8> = None;
        for n in ids {
            let n = norm(n);
            let s = if n == want {
                3
            } else if n.starts_with(&want) {
                2
            } else if n.contains(&want) {
                1
            } else {
                continue;
            };
            best = Some(best.map_or(s, |b: u8| b.max(s)));
        }
        best.map(|s| s * 2 + u8::from(!e.hidden))
    };
    entries
        .iter()
        .filter_map(|e| score(e).map(|s| (s, e)))
        .max_by_key(|(s, _)| *s)
        .map(|(_, e)| e)
}

/// Carpetas donde viven los `.desktop`, de la del usuario a las del sistema.
pub fn application_dirs(home: &Path, data_dirs: Option<&str>) -> Vec<PathBuf> {
    let mut dirs = vec![
        home.join(".local/share/applications"),
        home.join(".local/share/flatpak/exports/share/applications"),
        PathBuf::from("/var/lib/flatpak/exports/share/applications"),
        PathBuf::from("/var/lib/snapd/desktop/applications"),
    ];
    let system = data_dirs.filter(|d| !d.is_empty()).unwrap_or("/usr/local/share:/usr/share");
    dirs.extend(system.split(':').map(|d| Path::new(d).join("applications")));
    dirs
}

/// Todas las apps instaladas; si un id se repite gana la primera carpeta.
pub fn installed(dirs: &[PathBuf]) -> Vec<DesktopEntry> {
    let mut seen = std::collections::HashSet::new();
    let mut out = Vec::new();
    for dir in dirs {
        let Ok(read) = std::fs::read_dir(dir) else { continue };
        for entry in read.flatten() {
            let path = entry.path();
            let Some(id) = path
                .file_name()
                .and_then(|n| n.to_str())
                .and_then(|n| n.strip_suffix(".desktop"))
            else {
                continue;
            };
            if !seen.insert(id.to_string()) {
                continue;
            }
            if let Ok(text) = std::fs::read_to_string(&path)
                && let Some(e) = parse_desktop(id, &text)
            {
                out.push(e);
            }
        }
    }
    out
}

/// Abre la app o la carpeta. Devuelve el `observed.via` del resultado.
#[cfg(target_os = "linux")]
pub fn open(name: &str) -> Result<&'static str, String> {
    use std::process::{Command, Stdio};

    let spawn = |cmd: &mut Command| -> Result<(), String> {
        cmd.stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .map(|_| ())
            .map_err(|e| format!("bad_command: could not open {name:?}: {e}"))
    };
    let home = std::env::var_os("HOME").map(PathBuf::from).unwrap_or_default();
    let expanded = match name.strip_prefix("~/") {
        Some(rest) => home.join(rest),
        None => PathBuf::from(name),
    };
    if expanded.is_dir() {
        spawn(Command::new("xdg-open").arg(&expanded))?;
        return Ok("launcher");
    }
    if focus_existing(name) {
        return Ok("launcher-focus");
    }
    let dirs = application_dirs(&home, std::env::var("XDG_DATA_DIRS").ok().as_deref());
    if let Some(app) = best_match(name, &installed(&dirs)) {
        spawn(Command::new("gtk-launch").arg(&app.id))?;
        return Ok("launcher");
    }
    Err(format!("bad_command: no installed app or folder named {name:?}"))
}

/// Si ya hay una ventana con ese nombre (en el título o en su clase, como
/// "chrome"), la trae al frente en vez de abrir otra. Usa wmctrl, que habla con
/// el gestor de ventanas como lo haría el usuario al hacer clic en la barra.
#[cfg(target_os = "linux")]
fn focus_existing(name: &str) -> bool {
    use std::process::{Command, Stdio};

    let run = |args: &[&str]| {
        Command::new("wmctrl")
            .args(args)
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
            .is_ok_and(|s| s.success())
    };
    let name = name.trim();
    !name.is_empty() && (run(&["-x", "-a", name]) || run(&["-a", name]))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn entry(id: &str, names: &[&str], hidden: bool) -> DesktopEntry {
        DesktopEntry {
            id: id.into(),
            names: names.iter().map(|s| s.to_string()).collect(),
            hidden,
        }
    }

    #[test]
    fn parses_names_and_hidden_flag_from_desktop_entry() {
        // Un .desktop típico: toma Name, el Name traducido y las Keywords, e
        // ignora otros grupos (las acciones de la app no son la app).
        let text = "[Desktop Entry]\nType=Application\nName=Calculator\nName[es]=Calculadora\n\
                    Keywords=math;sum;\nNoDisplay=false\n[Desktop Action new]\nName=Nueva ventana\n";
        let e = parse_desktop("org.gnome.Calculator", text).unwrap();
        assert_eq!(e.names, vec!["Calculator", "Calculadora", "math", "sum"]);
        assert!(!e.hidden);
    }

    #[test]
    fn links_and_entries_without_name_are_not_apps() {
        // Un acceso directo a una URL (Type=Link) no se puede "abrir" como app.
        assert!(parse_desktop("x", "[Desktop Entry]\nType=Link\nName=Sitio\n").is_none());
        assert!(parse_desktop("x", "[Desktop Entry]\nType=Application\n").is_none());
    }

    #[test]
    fn exact_name_beats_prefix_and_visible_beats_hidden() {
        // "firefox" debe abrir Firefox y no "Firefox Developer"; con el mismo
        // nombre, la app visible en el menú gana a la oculta.
        let apps = vec![
            entry("firefox-dev", &["Firefox Developer Edition"], false),
            entry("firefox", &["Firefox Web Browser", "Firefox"], false),
            entry("firefox-hidden", &["Firefox"], true),
        ];
        assert_eq!(best_match("Firefox", &apps).unwrap().id, "firefox");
        assert_eq!(best_match("firefox dev", &apps).unwrap().id, "firefox-dev");
        assert!(best_match("gimp", &apps).is_none());
    }

    #[test]
    fn spanish_names_match_without_accents() {
        // Al dictar, "calculadora" o "configuración" llegan con o sin acento.
        let apps = vec![entry("cinnamon-settings", &["Configuración del sistema"], false)];
        assert_eq!(best_match("configuracion", &apps).unwrap().id, "cinnamon-settings");
    }
}
