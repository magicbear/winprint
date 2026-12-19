"""Routing and Win32 message values shared with the platform-independent tests."""

BM_CLICK = 0x00F5
BM_SETCHECK = 0x00F1
CB_SHOWDROPDOWN = 0x014F
CB_SETCURSEL = 0x014E
CBN_SELCHANGE = 1
EM_REPLACESEL = 0x00C2
TCM_SETCURFOCUS = 0x1330
WM_HSCROLL = 0x0114
WM_VSCROLL = 0x0115


def control_action(class_name, event, style=0):
    name = class_name.casefold()
    if event == "text" and name == "edit":
        return "replace-selection"
    if event != "click":
        return None
    if name == "button":
        kind = style & 0xF
        if kind in (0, 1, 2, 4, 5):
            return "notify-button"
        if kind in (3, 6):
            return "toggle-button"
        if kind == 9:
            return "radio-button"
        return "click-button" if kind != 7 else "ignore"
    return {
        "combobox": "open-combo",
        "combolbox": "select-combo",
        "listbox": "select-list",
        "systabcontrol32": "select-tab",
        "scrollbar": "scroll",
    }.get(name)


def scroll_click(position, minimum, maximum, thumb_start, thumb_end, arrow_size):
    if not minimum <= position < maximum:
        return None
    if position < minimum + arrow_size:
        return 0  # SB_LINEUP
    if position >= maximum - arrow_size:
        return 1  # SB_LINEDOWN
    if position < thumb_start:
        return 2  # SB_PAGEUP
    if position >= thumb_end:
        return 3  # SB_PAGEDOWN
    return None  # Click on the thumb without movement.
