mod desktop;
mod hotkey;

use desktop::Desktop;
use serde::Deserialize;
use serde::de::{self, MapAccess, Visitor};
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::io::{self, BufRead, Write};
use windows::Win32::System::Com::{COINIT_MULTITHREADED, CoInitializeEx, CoUninitialize};

#[derive(Debug)]
struct Failure(&'static str, &'static str);
type Result<T> = std::result::Result<T, Failure>;

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
enum Request {
    Ping {},
    Snapshot {
        pid: u32,
        hwnd: usize,
    },
    Read {
        pid: u32,
        hwnd: usize,
        ids: Vec<String>,
    },
    WaitChange {
        pid: u32,
        hwnd: usize,
        timeout_ms: u32,
    },
    SetValue {
        pid: u32,
        hwnd: usize,
        id: String,
        expect: Guards,
        value: String,
    },
    Invoke {
        pid: u32,
        hwnd: usize,
        id: String,
        expect: Guards,
    },
}

struct Guards(BTreeMap<String, String>);

// A normal JSON map would silently overwrite a repeated guard.
impl<'de> Deserialize<'de> for Guards {
    fn deserialize<D: de::Deserializer<'de>>(d: D) -> std::result::Result<Self, D::Error> {
        struct GuardVisitor;
        impl<'de> Visitor<'de> for GuardVisitor {
            type Value = Guards;

            fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
                f.write_str("a nonempty map of unique AutomationIds to strings")
            }

            fn visit_map<A: MapAccess<'de>>(
                self,
                mut map: A,
            ) -> std::result::Result<Guards, A::Error> {
                let mut values = BTreeMap::new();
                while let Some((key, value)) = map.next_entry::<String, String>()? {
                    if key.trim().is_empty() || values.insert(key, value).is_some() {
                        return Err(de::Error::custom("empty or duplicate guard id"));
                    }
                }
                if values.is_empty() {
                    return Err(de::Error::custom("empty expect"));
                }
                Ok(Guards(values))
            }
        }
        d.deserialize_map(GuardVisitor)
    }
}

fn serve(desktop: Desktop) -> io::Result<()> {
    let mut out = io::stdout().lock();
    for line in io::stdin().lock().split(b'\n') {
        let response = match serde_json::from_slice::<Request>(&line?) {
            Ok(Request::Ping {}) => Ok(json!({"ok": true, "version": env!("CARGO_PKG_VERSION")})),
            Ok(Request::Snapshot { pid, hwnd }) => desktop.observe(pid, hwnd, None),
            Ok(Request::Read { pid, hwnd, ids }) => desktop.observe(pid, hwnd, Some(&ids)),
            Ok(Request::WaitChange {
                pid,
                hwnd,
                timeout_ms,
            }) => desktop.wait_change(pid, hwnd, timeout_ms),
            Ok(Request::SetValue {
                pid,
                hwnd,
                id,
                expect,
                value,
            }) => desktop.act(pid, hwnd, &id, &expect, Some(&value)),
            Ok(Request::Invoke {
                pid,
                hwnd,
                id,
                expect,
            }) => desktop.act(pid, hwnd, &id, &expect, None),
            Err(_) => Err(Failure("BAD_REQUEST", "invalid JSON, operation or fields")),
        };
        let response: Value = response.unwrap_or_else(
            |Failure(error, detail)| json!({"ok": false, "error": error, "detail": detail}),
        );
        writeln!(out, "{response}")?;
        out.flush()?;
    }
    Ok(())
}

fn options() -> io::Result<(Vec<u32>, bool)> {
    let mut args = std::env::args_os().skip(1);
    let mut pids = Vec::new();
    let mut emergency_stop = false;
    while let Some(flag) = args.next() {
        if flag == "--emergency-stop" {
            emergency_stop = true;
            continue;
        }
        let pid = args.next().and_then(|s| s.to_str()?.parse::<u32>().ok());
        match pid {
            Some(pid) if flag == "--allow-pid" && pid != 0 => pids.push(pid),
            _ => {
                return Err(io::Error::other(
                    "usage: deskforge-native [--emergency-stop] [--allow-pid PID]...",
                ));
            }
        }
    }
    pids.sort_unstable();
    pids.dedup();
    Ok((pids, emergency_stop))
}

fn main() -> std::result::Result<(), Box<dyn std::error::Error>> {
    let (pids, emergency_stop) = options()?;
    let _hotkey = emergency_stop.then(hotkey::start).transpose()?;
    unsafe { CoInitializeEx(None, COINIT_MULTITHREADED).ok()? };
    // All UIA interfaces are created and released on this thread before uninitializing COM.
    let result = Desktop::new(pids).map_err(io::Error::other).and_then(serve);
    unsafe { CoUninitialize() };
    Ok(result?)
}
