use super::{Failure, Guards, Result};
use serde_json::{Value, json};
use std::collections::{HashMap, HashSet};
use std::sync::mpsc::{SyncSender, sync_channel};
use std::time::Duration;
use windows::Win32::{
    Foundation::{E_ACCESSDENIED, HANDLE, HWND, WAIT_TIMEOUT},
    System::{
        Com::{CLSCTX_INPROC_SERVER, CoCreateInstance},
        Threading::{OpenProcess, PROCESS_SYNCHRONIZE, WaitForSingleObject},
    },
    UI::{Accessibility::*, WindowsAndMessaging::*},
};
use windows_core::{BSTR, Owned, implement};

type Element = IUIAutomationElement;
const MAX_DEPTH: usize = 12;
const MAX_NODES: usize = 512;
const CHANGED: Failure = Failure("TARGET_CHANGED", "process or top-level window changed");
const DENIED: Failure = Failure("DENIED", "process not authorized for writing");
const STALE: Failure = Failure("STALE", "guard missing, unavailable or changed");
const UNAVAILABLE: Failure = Failure("UNAVAILABLE", "control disabled, protected or unsupported");
const LIMIT: Failure = Failure("LIMIT", "cannot verify uniqueness beyond tree limits");
const MISSING: Failure = Failure("NOT_FOUND", "target AutomationId missing");

// The callback only coalesces notifications. No UI text or COM object leaves UIA.
#[implement(IUIAutomationEventHandler)]
struct Change(SyncSender<()>);

impl IUIAutomationEventHandler_Impl for Change_Impl {
    fn HandleAutomationEvent(
        &self,
        _: Option<&Element>,
        _: UIA_EVENT_ID,
    ) -> windows_core::Result<()> {
        let _ = self.0.try_send(());
        Ok(())
    }
}

impl From<windows_core::Error> for Failure {
    fn from(e: windows_core::Error) -> Self {
        match e.code() {
            E_ACCESSDENIED => DENIED,
            code if code.0 as u32 == UIA_E_ELEMENTNOTAVAILABLE => CHANGED,
            _ => Failure("UIA", "UI Automation call failed"),
        }
    }
}

pub struct Desktop {
    uia: IUIAutomation,
    walker: IUIAutomationTreeWalker,
    cache: IUIAutomationCacheRequest,
    allowed: HashMap<u32, Owned<HANDLE>>,
}

#[derive(Clone, Copy)]
struct Window {
    pid: u32,
    hwnd: HWND,
}

impl Window {
    fn verify(self) -> Result<()> {
        let mut owner = 0;
        unsafe {
            if self.pid == 0
                || self.hwnd.is_invalid()
                || self.hwnd == GetDesktopWindow()
                || self.hwnd == GetShellWindow()
                || GetAncestor(self.hwnd, GA_ROOT) != self.hwnd
                || GetWindowThreadProcessId(self.hwnd, Some(&mut owner)) == 0
                || owner != self.pid
            {
                return Err(CHANGED);
            }
        }
        Ok(())
    }

    fn contains(self, pid: i32, handle: HWND) -> bool {
        pid as u32 == self.pid
            && (handle.0.is_null() || unsafe { GetAncestor(handle, GA_ROOT) } == self.hwnd)
    }
}

// A null child/sibling is normal end-of-list. Never interpret a failed walk as a unique match.
fn next(result: windows_core::Result<Element>) -> Result<Option<Element>> {
    match result {
        Ok(element) => Ok(Some(element)),
        Err(e) if e.code().is_ok() => Ok(None),
        Err(e) => Err(e.into()),
    }
}

struct Tree {
    root: Element,
    nodes: Vec<(String, Element)>,
    visited: usize,
}

impl Tree {
    fn unique(&self, id: &str, missing: Failure) -> Result<&Element> {
        let mut matches = self.nodes.iter().filter(|(key, _)| key == id);
        let (_, elem) = matches.next().ok_or(missing)?;
        if matches.next().is_some() {
            return Err(Failure("AMBIGUOUS", "AutomationId is not unique"));
        }
        Ok(elem)
    }
}

impl Desktop {
    pub fn new(pids: Vec<u32>) -> windows_core::Result<Self> {
        // Keep the original kernel object. Never reopen a PID at request time.
        let mut allowed = HashMap::new();
        for pid in pids {
            match unsafe { OpenProcess(PROCESS_SYNCHRONIZE, false, pid) } {
                Ok(handle) => {
                    allowed.insert(pid, unsafe { Owned::new(handle) });
                }
                Err(_) => eprintln!("deskforge-native: cannot authorize PID {pid}"),
            }
        }
        let uia: IUIAutomation =
            unsafe { CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER)? };
        let walker = unsafe { uia.RawViewWalker()? };
        // Batch properties per visited element, never request an unbounded subtree or cache a value.
        let cache = unsafe {
            let request = uia.CreateCacheRequest()?;
            request.SetTreeScope(TreeScope_Element)?;
            for property in [
                UIA_ProcessIdPropertyId,
                UIA_NativeWindowHandlePropertyId,
                UIA_AutomationIdPropertyId,
                UIA_IsPasswordPropertyId,
                UIA_ControlTypePropertyId,
                UIA_NamePropertyId,
                UIA_IsEnabledPropertyId,
            ] {
                request.AddProperty(property)?;
            }
            request.AddPattern(UIA_ValuePatternId)?;
            request
        };
        Ok(Self {
            uia,
            walker,
            cache,
            allowed,
        })
    }

    fn authorize(&self, pid: u32) -> Result<()> {
        let handle = self.allowed.get(&pid).ok_or(DENIED)?;
        if unsafe { WaitForSingleObject(**handle, 0) } != WAIT_TIMEOUT {
            return Err(CHANGED);
        }
        super::hotkey::check()
    }

    fn root(&self, window: Window) -> Result<Element> {
        window.verify()?;
        let root = unsafe { self.uia.ElementFromHandle(window.hwnd) }.map_err(|_| CHANGED)?;
        unsafe {
            if root.CurrentNativeWindowHandle()? != window.hwnd
                || root.CurrentProcessId()? as u32 != window.pid
            {
                return Err(CHANGED);
            }
            if root.CurrentIsPassword()?.as_bool() {
                return Err(UNAVAILABLE);
            }
        }
        Ok(root)
    }

    pub fn wait_change(&self, pid: u32, hwnd: usize, timeout_ms: u32) -> Result<Value> {
        if timeout_ms > 60_000 {
            return Err(Failure("BAD_REQUEST", "timeout_ms exceeds 60000"));
        }
        let window = Window {
            pid,
            hwnd: HWND(hwnd as _),
        };
        let root = self.root(window)?;
        let (tx, rx) = sync_channel(1);
        let handler: IUIAutomationEventHandler = Change(tx).into();
        let event = UIA_Text_TextChangedEventId;
        unsafe {
            self.uia
                .AddAutomationEventHandler(event, &root, TreeScope_Subtree, None, &handler)?;
            let changed = rx
                .recv_timeout(Duration::from_millis(timeout_ms.into()))
                .is_ok();
            let removed = self
                .uia
                .RemoveAutomationEventHandler(event, &root, &handler);
            window.verify()?;
            removed?;
            Ok(json!({"ok": true, "changed": changed}))
        }
    }

    fn tree(&self, window: Window) -> Result<Tree> {
        let root = self.root(window)?;
        let mut tree = Tree {
            root: root.clone(),
            nodes: Vec::new(),
            visited: 0,
        };
        self.walk(window, &root, 1, &mut tree)?;
        Ok(tree)
    }

    fn walk(&self, window: Window, parent: &Element, depth: usize, tree: &mut Tree) -> Result<()> {
        unsafe {
            let mut child = next(
                self.walker
                    .GetFirstChildElementBuildCache(parent, &self.cache),
            )?;
            while let Some(elem) = child {
                if depth > MAX_DEPTH || tree.visited >= MAX_NODES {
                    return Err(LIMIT);
                }
                tree.visited += 1;
                if window.contains(elem.CachedProcessId()?, elem.CachedNativeWindowHandle()?) {
                    let id =
                        String::try_from(elem.CachedAutomationId()?).map_err(|_| UNAVAILABLE)?;
                    tree.nodes.push((id, elem.clone()));
                    if !elem.CachedIsPassword()?.as_bool() {
                        self.walk(window, &elem, depth + 1, tree)?;
                    }
                }
                child = next(
                    self.walker
                        .GetNextSiblingElementBuildCache(&elem, &self.cache),
                )?;
            }
        }
        Ok(())
    }

    pub fn observe(&self, pid: u32, hwnd: usize, ids: Option<&[String]>) -> Result<Value> {
        if let Some(ids) = ids {
            let mut unique = HashSet::new();
            if ids.is_empty()
                || ids.len() > 64
                || ids
                    .iter()
                    .any(|id| id.trim().is_empty() || !unique.insert(id))
            {
                return Err(Failure(
                    "BAD_REQUEST",
                    "read requires 1 to 64 distinct nonempty ids",
                ));
            }
        }
        let window = Window {
            pid,
            hwnd: HWND(hwnd as _),
        };
        let tree = self.tree(window)?;
        let selected = match ids {
            Some(ids) => ids
                .iter()
                .map(|id| Ok((id, tree.unique(id, MISSING)?)))
                .collect::<Result<Vec<_>>>()?,
            None => tree.nodes.iter().map(|(id, elem)| (id, elem)).collect(),
        };
        let mut nodes = Vec::new();
        unsafe {
            let title = tree.root.CurrentName()?.to_string();
            for (id, elem) in selected {
                if elem.CachedIsPassword()?.as_bool() {
                    if ids.is_some() {
                        return Err(UNAVAILABLE);
                    }
                    continue;
                }
                let value = match elem
                    .GetCachedPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
                {
                    Ok(pattern) => {
                        if elem.CurrentIsPassword()?.as_bool() {
                            return Err(UNAVAILABLE);
                        }
                        Some(pattern.CurrentValue()?.to_string())
                    }
                    _ => None,
                };
                nodes.push(json!({
                    "id": id, "name": elem.CachedName()?.to_string(), "role": role(elem.CachedControlType()?),
                    "value": value, "enabled": elem.CachedIsEnabled()?.as_bool()
                }));
            }
            window.verify()?;
            Ok(json!({"ok": true, "title": title, "nodes": nodes}))
        }
    }

    fn check_control(&self, window: Window, elem: &Element, id: &str) -> Result<()> {
        unsafe {
            if !window.contains(elem.CurrentProcessId()?, elem.CurrentNativeWindowHandle()?)
                || elem.CurrentAutomationId()? != id
            {
                return Err(CHANGED);
            }
            if elem.CachedIsPassword()?.as_bool()
                || !elem.CurrentIsEnabled()?.as_bool()
                || elem.CurrentIsPassword()?.as_bool()
            {
                return Err(UNAVAILABLE);
            }
        }
        Ok(())
    }

    pub fn act(
        &self,
        pid: u32,
        hwnd: usize,
        id: &str,
        expect: &Guards,
        value: Option<&str>,
    ) -> Result<Value> {
        super::hotkey::check()?;
        self.authorize(pid)?;
        if id.trim().is_empty() || value.is_some_and(|text| text.contains('\0')) {
            return Err(Failure("BAD_REQUEST", "empty id or embedded NUL in value"));
        }
        let window = Window {
            pid,
            hwnd: HWND(hwnd as _),
        };
        let tree = self.tree(window)?;
        let target = tree.unique(id, MISSING)?;
        unsafe {
            for (key, expected) in &expect.0 {
                let guard = tree.unique(key, STALE)?;
                self.check_control(window, guard, key).map_err(|_| STALE)?;
                let pattern: IUIAutomationValuePattern = guard
                    .GetCurrentPatternAs(UIA_ValuePatternId)
                    .map_err(|_| STALE)?;
                if pattern.CurrentValue().map_err(|_| STALE)? != expected.as_str() {
                    return Err(STALE);
                }
            }
            self.check_control(window, target, id)?;
            if !tree.root.CurrentIsEnabled()?.as_bool() {
                return Err(UNAVAILABLE);
            }
            let recheck = || {
                window.verify()?;
                self.authorize(pid)
            };
            if let Some(text) = value {
                let pattern: IUIAutomationValuePattern = target
                    .GetCurrentPatternAs(UIA_ValuePatternId)
                    .map_err(|_| UNAVAILABLE)?;
                if pattern.CurrentIsReadOnly()?.as_bool() {
                    return Err(UNAVAILABLE);
                }
                let text = BSTR::from(text);
                recheck()?;
                pattern.SetValue(&text)?;
            } else {
                let pattern: IUIAutomationInvokePattern = target
                    .GetCurrentPatternAs(UIA_InvokePatternId)
                    .map_err(|_| UNAVAILABLE)?;
                recheck()?;
                pattern.Invoke()?;
            }
        }
        Ok(json!({"ok": true}))
    }
}

// UIA's standard control type IDs are consecutive, starting with Button (50000).
fn role(kind: UIA_CONTROLTYPE_ID) -> &'static str {
    const ROLES: &[&str] = &[
        "Button",
        "Calendar",
        "CheckBox",
        "ComboBox",
        "Edit",
        "Hyperlink",
        "Image",
        "ListItem",
        "List",
        "Menu",
        "MenuBar",
        "MenuItem",
        "ProgressBar",
        "RadioButton",
        "ScrollBar",
        "Slider",
        "Spinner",
        "StatusBar",
        "Tab",
        "TabItem",
        "Text",
        "ToolBar",
        "ToolTip",
        "Tree",
        "TreeItem",
        "Custom",
        "Group",
        "Thumb",
        "DataGrid",
        "DataItem",
        "Document",
        "SplitButton",
        "Window",
        "Pane",
        "Header",
        "HeaderItem",
        "Table",
        "TitleBar",
        "Separator",
        "SemanticZoom",
        "AppBar",
    ];
    let index = kind.0.wrapping_sub(UIA_ButtonControlTypeId.0) as usize;
    ROLES.get(index).copied().unwrap_or("Unknown")
}
