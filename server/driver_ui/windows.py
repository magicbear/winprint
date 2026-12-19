"""Associate top-level windows with a single printer dialog."""

from dataclasses import dataclass
from fnmatch import fnmatchcase

EXTERNAL = frozenset({
    "msedge.exe", "chrome.exe", "iexplore.exe", "explorer.exe", "firefox.exe",
    "brave.exe", "opera.exe", "vivaldi.exe", "msedgewebview2.exe",
    "cmd.exe", "powershell.exe", "pwsh.exe", "windowsterminal.exe", "regedit.exe",
})


@dataclass(frozen=True)
class Window:
    handle: int
    thread: int
    pid: int
    owner: int
    title: str
    kind: str
    visible: bool = True
    enabled: bool = True
    popup: int = 0

    @property
    def identity(self):
        return self.handle, self.thread, self.pid


@dataclass(frozen=True)
class Related:
    window: Window
    process: str
    external: bool
    popup: bool


class WindowTracker:
    def __init__(self, process_id, thread_id, owner, printer, windows, processes):
        self.pid = process_id
        self.thread = thread_id
        self.owner = owner
        self.printer = printer.casefold()
        self.baseline = {window.identity for window in windows if window.visible}
        self.old_processes = set(processes)
        self.lineage_enabled = bool(processes)
        self.children = {}
        self.associated = set()
        self.primary = None

    def update(self, windows, processes, foreground):
        roots = {self.owner}
        visible = [w for w in windows if w.visible and w.handle != self.owner]
        own = [w for w in visible if w.pid == self.pid and w.thread == self.thread
               and w.kind.casefold() != "combolbox"]
        # The owner-window dialog is normally at the bottom of its modal stack.
        main = next((w for w in reversed(own) if w.owner == self.owner), None)
        if main:
            self.primary = main.identity
        elif all(w.identity != self.primary for w in own):
            self.primary = own[-1].identity if own else None
        roots.update(w.handle for w in own)
        self.children = {pid: info for pid, info in self.children.items() if processes.get(pid) == info}
        while self.lineage_enabled:
            new = {pid: info for pid, info in processes.items() if pid not in self.old_processes
                   and pid not in self.children and (info[0] == self.pid or info[0] in self.children)}
            if not new:
                break
            self.children.update(new)
        known = {w.handle: w for w in windows}
        self.associated.intersection_update(w.identity for w in visible)

        def owned(window):
            seen = {window.handle}
            handle = window.owner
            while handle and handle not in seen:
                if handle in roots:
                    return True
                seen.add(handle)
                ancestor = known.get(handle)
                handle = ancestor.owner if ancestor else 0
            return False

        disabled = any(not w.enabled for w in own)
        roots.update(w.handle for w in visible if w.identity in self.associated
                     and processes.get(w.pid, (0, ""))[1].casefold() not in EXTERNAL)
        for w in visible:
            process = processes.get(w.pid, (0, ""))[1].casefold()
            fresh = w.identity not in self.baseline
            # Some Epson status monitors run independently of the driver process tree.
            epson_popup = (fresh and disabled and foreground == w.handle and
                           "epson" in self.printer and self.printer in w.title.casefold()
                           and fnmatchcase(process, "e_yati*.exe"))
            if (w.handle in roots or owned(w) or
                    fresh and (w.pid == self.pid or w.pid in self.children) or epson_popup):
                self.associated.add(w.identity)

        roots.update(w.handle for w in visible if w.identity in self.associated
                     and processes.get(w.pid, (0, ""))[1].casefold() not in EXTERNAL)
        self.associated.update(w.identity for w in visible if owned(w))

        # A disabled related window can expose its actual enabled owned popup even
        # when a driver placed that popup in a process outside the launch tree.
        for w in visible:
            if w.identity in self.associated and not w.enabled and w.popup and w.popup != w.handle:
                popup = known.get(w.popup)
                if popup and popup.visible:
                    self.associated.add(popup.identity)

        return [
            Related(w, processes.get(w.pid, (0, ""))[1],
                    processes.get(w.pid, (0, ""))[1].casefold() in EXTERNAL,
                    w.identity != self.primary and w.kind.casefold() != "combolbox")
            for w in visible if w.identity in self.associated
        ]


def close_target(windows, popup_only=False):
    return next((item for item in windows if not item.external and item.window.enabled
                 and item.window.kind.casefold() != "combolbox"
                 and (item.popup or not popup_only)), None)
