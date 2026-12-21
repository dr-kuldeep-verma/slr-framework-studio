"""Windows taskbar and Start menu: so the application starts with one click.

Run from source, the program is `pythonw.exe -m slr_studio.app`. The
application gives its window an identity of its own (an AppUserModelID) so
the taskbar shows its icon rather than Python's. But a window with its own
identity and nothing else gives Windows no way to start it again: pinned to
the taskbar it showed the icon and did nothing when clicked. Two things fix
that, both standard Windows practice:

* the window tells Windows how to relaunch it (the command, its name and its
  icon), so a pin made from the running window works;
* a shortcut on the Desktop and in the Start menu carries the same identity,
  so one click starts it, and pinning the shortcut pins a working button.

Both need pywin32. Without it, or off Windows, every function here does
nothing and says so in its return value; the application still runs.
"""

from __future__ import annotations

import sys
from pathlib import Path

__all__ = [
    "APP_ID",
    "APP_NAME",
    "launch_command",
    "icon_file",
    "set_process_identity",
    "set_window_relaunch",
    "create_shortcuts",
    "ShortcutError",
]

APP_ID = "SLRFrameworkStudio.Desktop"
APP_NAME = "SLR Framework Studio"


class ShortcutError(RuntimeError):
    """A shortcut could not be made. The message says why, plainly."""


def launch_command() -> tuple[str, str]:
    """(program, arguments) that start this copy of the application."""
    if getattr(sys, "frozen", False):  # the packaged .exe
        return sys.executable, ""
    executable = Path(sys.executable)
    windowed = executable.with_name("pythonw.exe")
    program = windowed if windowed.exists() else executable
    return str(program), "-m slr_studio.app"


def icon_file() -> str:
    """The .ico Windows shows for the shortcut and the pinned button."""
    path = Path(__file__).resolve().parent.parent / "resources" / "icons" / "app.ico"
    return str(path) if path.is_file() else ""


def _quoted(program: str, arguments: str) -> str:
    return f'"{program}" {arguments}'.strip()


def set_process_identity() -> None:
    """Give the process the application's taskbar identity. Windows only."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception:
        pass


def _pywin32():
    try:
        import pythoncom
        from win32com.propsys import propsys, pscon
        from win32com.shell import shell, shellcon
    except ImportError as exc:
        raise ShortcutError(
            "This needs the pywin32 package, which this copy does not have. "
            "Close the application, open a Command Prompt in its folder and run:\n"
            "    .venv\\Scripts\\python -m pip install pywin32\n"
            "then start it again."
        ) from exc
    return pythoncom, propsys, pscon, shell, shellcon


def _key(propsys, pscon, name: str):
    attribute = "PKEY_" + name.replace("System.", "").replace(".", "_")
    key = getattr(pscon, attribute, None)
    return key if key is not None else propsys.PSGetPropertyKeyFromName(name)


def set_window_relaunch(hwnd: int) -> bool:
    """Tell Windows how to start the application again from its window.

    Returns whether it was done. Never raises: a window that cannot be
    pinned is a nuisance, not a reason to stop the application opening.
    """
    if sys.platform != "win32":
        return False
    try:
        pythoncom, propsys, pscon, _, _ = _pywin32()
        store = propsys.SHGetPropertyStoreForWindow(hwnd, propsys.IID_IPropertyStore)
        program, arguments = launch_command()
        values = {
            "System.AppUserModel.ID": APP_ID,
            "System.AppUserModel.RelaunchCommand": _quoted(program, arguments),
            "System.AppUserModel.RelaunchDisplayNameResource": APP_NAME,
        }
        icon = icon_file()
        if icon:
            values["System.AppUserModel.RelaunchIconResource"] = f"{icon},0"
        for name, value in values.items():
            store.SetValue(_key(propsys, pscon, name),
                           propsys.PROPVARIANTType(value, pythoncom.VT_LPWSTR))
        store.Commit()
        return True
    except Exception:
        return False


def create_shortcuts(*, desktop: bool = True, start_menu: bool = True) -> list[Path]:
    """Make shortcuts that start the application with one click.

    Each carries the application's identity, so the window it opens groups
    with it on the taskbar and a pin made from it works.
    """
    if sys.platform != "win32":
        raise ShortcutError("Shortcuts are made on Windows only.")
    pythoncom, propsys, pscon, shell, shellcon = _pywin32()
    program, arguments = launch_command()
    folders = []
    if desktop:
        folders.append(shell.SHGetFolderPath(0, shellcon.CSIDL_DESKTOPDIRECTORY, None, 0))
    if start_menu:
        folders.append(shell.SHGetFolderPath(0, shellcon.CSIDL_PROGRAMS, None, 0))
    made: list[Path] = []
    pythoncom.CoInitialize()
    try:
        for folder in folders:
            link = pythoncom.CoCreateInstance(
                shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER,
                shell.IID_IShellLink,
            )
            link.SetPath(program)
            link.SetArguments(arguments)
            # Run from the project folder when run from source, so the
            # application finds its own files the way the .bat does.
            here = Path(__file__).resolve().parents[3]
            link.SetWorkingDirectory(str(here if (here / "pyproject.toml").exists()
                                         else Path(program).parent))
            link.SetDescription("Systematic literature reviews with auditable AI assistance")
            icon = icon_file()
            if icon:
                link.SetIconLocation(icon, 0)
            store = link.QueryInterface(propsys.IID_IPropertyStore)
            store.SetValue(_key(propsys, pscon, "System.AppUserModel.ID"),
                           propsys.PROPVARIANTType(APP_ID, pythoncom.VT_LPWSTR))
            store.Commit()
            target = Path(folder) / f"{APP_NAME}.lnk"
            link.QueryInterface(pythoncom.IID_IPersistFile).Save(str(target), 0)
            made.append(target)
    except ShortcutError:
        raise
    except Exception as exc:
        raise ShortcutError(f"Windows refused to make the shortcut: {exc}") from exc
    finally:
        pythoncom.CoUninitialize()
    return made

