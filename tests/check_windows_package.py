#!/usr/bin/env python3
"""Check on Windows that the finished package works as a user meets it.

Run it with Windows' own Python. No darktable may be running. The settings,
cache, log and photos of every program started here are in the output folder;
your own darktable's are not touched.

1. Explorer unpacks the zip into a folder whose name has a space, letters
   outside ASCII and an ampersand. Every file must be the recorded one.
2. The launcher alone, as in a zip that was not unpacked, must say so.
3. In a home that holds a stock 5.8 profile, made by the stock host's GUI, the
   package's darktable-cli, darktable-mcp and, through the launcher, its GUI
   run in that order. Their state must land in darktable-nikon, the stock
   profile's files must keep their hashes, and no sidecar may appear.
4. In two empty homes the stock GUI and the package's run together, started in
   either order. Each gets a second photo while both run. No photo may reach
   the other one.
5. The unpacked folder is renamed, as when a newer release replaces it. The GUI
   must open its library again, with the grey-orange theme and no Lua error.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "tests")]
import package  # noqa: E402
from check_profile import NEW_PROFILE, NIKON_NAME, STOCK_NAME, hashes, images, mcp  # noqa: E402

FOLDER = "Åse & Bjørn 写真"
LAUNCHER = "darktable-nikon.cmd"
WELCOME = "Welcome to darktable!"


def powershell(command: str, timeout: int = 60, **variables: str) -> str:
    result = subprocess.run(["powershell", "-NoProfile", "-Command", "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
                             + command], env={**os.environ, **variables}, capture_output=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"PowerShell: {result.stderr.decode('utf-8', 'replace')[:600]}")
    return result.stdout.decode("utf-8")


def running() -> dict[int, Path]:
    """Every darktable GUI on this computer, by process id."""
    found = json.loads(powershell("ConvertTo-Json @(Get-Process darktable -ErrorAction SilentlyContinue"
                                  " | Select-Object Id, Path)") or "[]")
    return {item["Id"]: Path(item["Path"] or "") for item in found}  # one that is ending has no path


def unpack(archive: Path, target: Path, timeout: int) -> None:
    """Let Explorer unpack the zip, as a double-click and Extract All do."""
    target.mkdir(parents=True)
    powershell("$s = New-Object -ComObject Shell.Application;"
               "$s.NameSpace($env:TARGET).CopyHere($s.NameSpace($env:ARCHIVE).Items(), 0x614)",
               timeout, ARCHIVE=str(archive), TARGET=str(target))


class Home:
    """One user's settings, cache and photos, all in one new folder.

    Every Home has the same HOME folder: the session bus that the first
    darktable starts keeps its key there, and only programs with that key can
    talk to it. darktable's log is there too.
    """

    def __init__(self, root: Path):
        self.root = root
        self.welcomed: set[str] = set()  # the profiles whose first start is over
        for name in ("config", "cache", "data", "temp", "photos"):
            (root / name).mkdir(parents=True)
        self.user = root.parent / "user"
        self.user.mkdir(exist_ok=True)
        self.env = {**os.environ, "LANG": "C", "HOME": str(self.user), "XDG_CONFIG_HOME": str(root / "config"),
                    "XDG_CACHE_HOME": str(root / "cache"), "XDG_DATA_HOME": str(root / "data"),
                    "TEMP": str(root / "temp"), "TMP": str(root / "temp")}

    def photo(self, source: Path, name: str) -> Path:
        path = self.root / "photos" / name / f"{name}{source.suffix}"
        path.parent.mkdir()
        shutil.copyfile(source, path)
        return path

    def library(self, profile: str) -> Path:
        return self.root / "config" / profile / "library.db"

    def files(self, profile: str) -> dict[str, str]:
        return {f"{base}/{name}": value for base in ("config", "cache")
                for name, value in hashes(self.root / base / profile).items()}

    def settings(self) -> dict[str, str | None]:
        lines = (self.root / "config/darktable-nikon/darktablerc").read_text(encoding="utf-8").splitlines()
        values = dict(line.split("=", 1) for line in lines if "=" in line)
        return {key: values.get(key) for key in NEW_PROFILE}

    def log(self) -> str:
        path = self.user / "Documents/Darktable/darktable-log.txt"
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""

    def strays(self) -> list[str]:
        """Files named for darktable outside the two profiles and the log."""
        allowed = [self.root / base / name for base in ("config", "cache") for name in ("darktable", "darktable-nikon")]
        allowed.append(self.user / "Documents/Darktable")
        return [str(p.relative_to(self.root.parent)) for top in (self.root, self.user) for p in top.rglob("*darktable*")
                if not any(p == a or a in p.parents for a in allowed)]


class Gui:
    """A GUI started on one photo, by its launcher or by darktable.exe."""
    started: list["Gui"] = []

    def __init__(self, host: Path, home: Home, photo: Path | None, *options: str, launcher: bool = False):
        self.host, self.home, self.profile = host, home, "darktable-nikon" if launcher else "darktable"
        self.name = NIKON_NAME if launcher else STOCK_NAME
        self.launcher, self.process = launcher, 0
        before = running()
        self.open(photo, *options)
        deadline = time.monotonic() + 60
        while not self.process and time.monotonic() < deadline:
            time.sleep(0.5)
            self.process = next((pid for pid, path in running().items()
                                 if pid not in before and host in path.parents), 0)
        if not self.process:
            raise RuntimeError(f"no darktable started from {host.name}")
        Gui.started.append(self)

    def open(self, photo: Path | None, *options: str) -> None:
        program = self.host / (LAUNCHER if self.launcher else "bin/darktable.exe")
        # A double-click gives both a console of their own, and darktable then writes to its log file.
        subprocess.Popen([str(program), *options, *([str(photo)] if photo else [])], env=self.home.env,
                         creationflags=subprocess.CREATE_NEW_CONSOLE)

    def call(self, dest: str, path: str, method: str, *arguments: str) -> str:
        command = [str(self.host / "bin/gdbus.exe"), "call", "--session", "--dest", dest, "--object-path", path,
                   "--method", method, *arguments]
        result = subprocess.run(command, env=self.home.env, capture_output=True, text=True, timeout=30)
        return result.stdout if result.returncode == 0 else ""

    def on_bus(self) -> bool:
        return "true" in self.call("org.freedesktop.DBus", "/org/freedesktop/DBus",
                                   "org.freedesktop.DBus.NameHasOwner", self.name)

    def wait(self, photos: list[Path], timeout: int) -> None:
        """Until the library holds exactly these photos and the GUI answers.

        A profile's first GUI welcomes the user in a window of its own, after
        the import. It is closed, as a user may do. That must leave the new
        profile's settings as they are.
        """
        user32 = ctypes.windll.user32
        wanted, held = sorted(p.name for p in photos), []
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.process not in running():
                raise RuntimeError(f"{self.profile} ended early; see its log in {self.home.user}")
            welcome = user32.FindWindowW(None, WELCOME)
            if welcome:
                self.home.welcomed.add(self.profile)
                user32.PostMessageW(welcome, 0x0010, 0, 0)  # WM_CLOSE
                time.sleep(2)
            try:
                held = images(self.home.library(self.profile))
            except sqlite3.Error:
                pass
            if held == wanted and self.profile in self.home.welcomed and self.on_bus():
                time.sleep(6)  # let the darkroom open and draw
                return
            time.sleep(1)
        raise RuntimeError(f"{self.profile} holds {held}, not {wanted}; on the bus: {self.on_bus()}; "
                           f"first start over: {self.profile in self.home.welcomed}")

    def quit(self, timeout: int) -> None:
        self.call(self.name, "/darktable", "org.darktable.service.Remote.Quit")
        deadline = time.monotonic() + timeout
        while self.process in running():
            if time.monotonic() > deadline:
                raise RuntimeError(f"{self.profile} did not quit")
            time.sleep(0.5)
        Gui.started.remove(self)


def beside(photo: Path) -> list[str]:
    return sorted(p.name for p in photo.parent.iterdir() if p != photo)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def when_free(change) -> None:
    """Rename or delete the package's folder. The session bus, one of its
    programs, outlives darktable for a moment."""
    deadline = time.monotonic() + 60
    while True:
        try:
            return change()
        except PermissionError:
            if time.monotonic() > deadline:
                raise
            time.sleep(1)


def not_unpacked(app: Path, output: Path) -> str:
    folder = output / "only the launcher"
    folder.mkdir()
    shutil.copyfile(app / LAUNCHER, folder / LAUNCHER)
    result = subprocess.run([str(folder / LAUNCHER)], input=b"\n", capture_output=True, timeout=30)
    text = result.stdout.decode("ascii", "replace")
    require(result.returncode == 1 and "Unpack the whole zip" in text, f"launcher alone: {result.returncode} {text!r}")
    return text.splitlines()[0]


def beside_stock_profile(app: Path, stock: Path, nef: Path, home: Home, timeout: int) -> dict[str, object]:
    record: dict[str, object] = {}
    photo = home.photo(nef, "stock")
    gui = Gui(stock, home, photo, "--disable-opencl")
    gui.wait([photo], timeout)
    gui.quit(timeout)
    require(beside(photo) == [photo.name + ".xmp"], f"stock control: beside the photo {beside(photo)}")
    before = home.files("darktable")
    require({"config/library.db", "config/data.db", "config/darktablerc"} <= before.keys(), "no whole stock profile")
    record["stock_profile_files"] = len(before)

    photo = home.photo(nef, "cli")
    target = home.root / "cli.tif"
    result = subprocess.run([str(app / "bin/darktable-cli.exe"), str(photo), str(target), "--width", "256",
                             "--height", "256"], env=home.env, capture_output=True, timeout=timeout)
    require(result.returncode == 0 and target.is_file() and not beside(photo),
            f"darktable-cli: {result.returncode} {result.stderr[-400:]!r}")
    record["after_cli"] = home.settings()
    photo = home.photo(nef, "mcp")
    record["mcp"] = mcp(app, home.root, photo, home.root / "mcp.log", timeout, home.env)
    require(not beside(photo), f"darktable-mcp left {beside(photo)}")
    record["after_mcp"] = home.settings()
    photo = home.photo(nef, "gui")
    gui = Gui(app, home, photo, launcher=True)  # with the graphics card, as a user would
    gui.wait([photo], timeout)
    gui.quit(timeout)
    record["after_gui"] = home.settings()
    require(not beside(photo), f"the GUI left {beside(photo)}")
    after = home.files("darktable")
    changed = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
    require(not changed, f"the stock profile changed: {changed}")
    record["elsewhere"] = home.strays()
    require(not record["elsewhere"], f"files elsewhere: {record['elsewhere']}")
    require(all(record[k] == NEW_PROFILE for k in ("after_cli", "after_mcp", "after_gui")), f"settings: {record}")
    log = home.log()
    require("5.8.0+nikon." in log, "the log does not name this build")
    require("sqlite3 error" not in log and "TRY_EXEC" not in log, "the log reports a library that is not whole")
    return record


def together(app: Path, stock: Path, nef: Path, home: Home, order: str, timeout: int) -> dict[str, object]:
    pair, photos = {}, {}
    for label in order.split(" then "):
        photos[label] = [home.photo(nef, label)]
        ours = label == "nikon"
        pair[label] = Gui(app if ours else stock, home, photos[label][0], "--disable-opencl", launcher=ours)
        pair[label].wait(photos[label], timeout)
    for label, gui in pair.items():  # a second start hands its photo to the one that runs
        photos[label].append(home.photo(nef, f"{label}-second"))
        gui.open(photos[label][1], "--disable-opencl")
        gui.wait(photos[label], timeout)
    for gui in pair.values():
        gui.quit(timeout)  # darktable writes its settings when it ends
    record = {"libraries": {label: images(home.library(gui.profile)) for label, gui in pair.items()},
              "nikon_profile": home.settings()}
    left = [name for photo in photos["nikon"] for name in beside(photo)]
    require(not left and record["nikon_profile"] == NEW_PROFILE, f"{order}: {left} {record}")
    for label in pair:
        require(record["libraries"][label] == sorted(p.name for p in photos[label]), f"{order}: a photo crossed")
    return record


def moved(app: Path, home: Home, timeout: int) -> dict[str, object]:
    new = app.with_name("a newer release")
    when_free(lambda: app.rename(new))
    held, before = images(home.library("darktable-nikon")), len(home.log())
    gui = Gui(new, home, None, "--disable-opencl", "--conf", "ui_last/theme=grey-orange", launcher=True)
    gui.wait([Path(name) for name in held], timeout)
    gui.quit(timeout)
    lines = [line for line in home.log()[before:].splitlines()
             if any(word in line.lower() for word in ("lua error", "traceback", "css", "theme"))]
    require(not lines, f"after the move: {lines[:5]}")
    return {"library": held, "log_lines": len(home.log()[before:].splitlines())}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--package", type=Path, required=True, help="the zip")
    parser.add_argument("--stock-host", type=Path, required=True, help="the unpacked official darktable 5.8.0")
    parser.add_argument("--nef", type=Path, required=True, help="a NEF Nikon mode supports")
    parser.add_argument("--output", type=Path, required=True, help="new folder")
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("run this with Windows' own Python")
    output, stock, nef = args.output.resolve(), args.stock_host.resolve(), args.nef.resolve()
    if running():
        parser.error("close every darktable first: a photo opened here could go to it")
    output.mkdir(parents=True)
    record: dict[str, object] = {"schema": "nikon-darktable-windows-package/1", "version": package.VERSION,
                                 "package": {"name": args.package.name,
                                             "sha256": package.digest(args.package.read_bytes())}}
    try:
        unpack(args.package.resolve(), output / FOLDER, 600)
        app = output / FOLDER / package.NAME
        problems = package.compare(package.contents(app))
        require(not problems, f"unpacked files: {problems[:5]}")
        record["files"] = len(package.expected())
        record["launcher_alone"] = not_unpacked(app, output)
        record["beside_stock_profile"] = beside_stock_profile(app, stock, nef, Home(output / "home-1"), args.timeout)
        for number, order in enumerate(("stock then nikon", "nikon then stock"), 2):
            home = Home(output / f"home-{number}")
            record[order] = together(app, stock, nef, home, order, args.timeout)
        record["moved"] = moved(app, home, args.timeout)
        record["status"] = "pass"
    except Exception as error:
        record.update(status="fail", error=f"{type(error).__name__}: {error}")
    finally:
        for gui in list(Gui.started):
            if running().get(gui.process) is not None:
                subprocess.run(["taskkill", "/F", "/PID", str(gui.process)], capture_output=True)
    if record["status"] == "pass":
        for path in [output / FOLDER, *output.glob("home-*/photos")]:
            when_free(lambda path=path: shutil.rmtree(path))
    (output / "RESULTS.json").write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{record['status'].upper()} package: {record.get('error', 'unpacked, started and kept to its own folder')}")
    return 0 if record["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
