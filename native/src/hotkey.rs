use super::{Failure, Result};
use std::io;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::sync_channel;
use std::thread::{self, JoinHandle};
use windows::Win32::{
    Foundation::{LPARAM, WPARAM},
    System::Threading::GetCurrentThreadId,
    UI::{Input::KeyboardAndMouse::*, WindowsAndMessaging::*},
};

const ID: i32 = 1;
static PAUSED: AtomicBool = AtomicBool::new(false);

pub fn check() -> Result<()> {
    if PAUSED.load(Ordering::Acquire) {
        return Err(Failure(
            "PAUSED",
            "emergency stop latched until process exit",
        ));
    }
    Ok(())
}

pub struct Hotkey {
    tid: u32,
    worker: Option<JoinHandle<()>>,
}

pub fn start() -> io::Result<Hotkey> {
    let (tx, rx) = sync_channel(0);
    let worker = thread::Builder::new().spawn(move || unsafe {
        let modifiers = MOD_CONTROL | MOD_ALT | MOD_NOREPEAT;
        if let Err(e) = RegisterHotKey(None, ID, modifiers, VK_ESCAPE.0.into()) {
            let _ = tx.send(Err(io::Error::other(format!(
                "cannot register Ctrl+Alt+Esc: {e}"
            ))));
            return;
        }
        // Ensure the thread has a queue before advertising readiness to the caller.
        let _ = PeekMessageW(&mut MSG::default(), None, 0, 0, PM_NOREMOVE);
        if tx.send(Ok(GetCurrentThreadId())).is_ok() {
            wait_for_stop();
        }
        let _ = UnregisterHotKey(None, ID);
    })?;
    // No input is accepted until registration succeeds.
    let tid = rx.recv().map_err(io::Error::other)??;
    Ok(Hotkey {
        tid,
        worker: Some(worker),
    })
}

fn wait_for_stop() {
    let mut msg = MSG::default();
    loop {
        let status = unsafe { GetMessageW(&mut msg, None, WM_HOTKEY, WM_HOTKEY) };
        // Fail closed on WM_QUIT or a broken message queue as well.
        if status.0 <= 0 || msg.wParam.0 == ID as usize {
            PAUSED.store(true, Ordering::Release);
            break;
        }
    }
}

impl Drop for Hotkey {
    fn drop(&mut self) {
        if let Some(worker) = self.worker.take() {
            if !worker.is_finished() {
                let _ = unsafe { PostThreadMessageW(self.tid, WM_QUIT, WPARAM(0), LPARAM(0)) };
            }
            let _ = worker.join();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{Desktop, Guards};
    use windows::Win32::System::Com::{COINIT_MULTITHREADED, CoInitializeEx, CoUninitialize};

    #[test]
    fn queued_stop_blocks_both_actions_without_registering_a_hotkey() {
        unsafe { CoInitializeEx(None, COINIT_MULTITHREADED).ok().unwrap() };
        let pid = std::process::id();
        let desktop = Desktop::new(vec![pid]).unwrap();
        let guards = Guards([("guard".into(), "before".into())].into());
        let write = |value| desktop.act(pid, 0, "target", &guards, value).unwrap_err().0;
        assert_eq!(write(None), "TARGET_CHANGED");
        unsafe {
            let _ = PeekMessageW(&mut MSG::default(), None, 0, 0, PM_NOREMOVE);
            PostThreadMessageW(
                GetCurrentThreadId(),
                WM_HOTKEY,
                WPARAM(ID as usize),
                LPARAM(0),
            )
            .unwrap();
        }
        wait_for_stop();
        assert_eq!(write(Some("after")), "PAUSED");
        assert_eq!(write(None), "PAUSED");
        assert_eq!(
            desktop.act(0, 0, "target", &guards, None).unwrap_err().0,
            "PAUSED"
        );
        drop(desktop);
        unsafe { CoUninitialize() };
    }
}
