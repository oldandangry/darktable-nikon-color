#!/usr/bin/env python3
"""Check on Linux that the Nikon build keeps to its own profile.

Everything runs in disposable home folders on a private D-Bus session, with no
path option given to any program, as a user starts them. DISPLAY must be set.

1. In a home that holds a stock 5.8 profile, made by the stock host's GUI, the
   Nikon host's darktable-cli, darktable-mcp and GUI run in that order. All
   their state must land in darktable-nikon, the stock profile's files must keep
   their hashes, the new profile must say write_sidecar_files=never and
   pwstorage "none", and no sidecar may appear beside the image the GUI
   imports. The stock GUI, at its default setting, writes one: the control.
2. darktable-mcp can set nikon_scene directly. With the profiles activation
   selects, the render differs from the stock one; with a Lab input profile it
   must fail.
3. In an empty home the Nikon GUI runs first, while a stock GUI is open on the
   same bus. Each must own its own bus name and import its own image, and the
   new profile must have the same two settings.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time

STOCK_NAME, NIKON_NAME = "org.darktable.service", "org.darktable.nikon.service"
NEW_PROFILE = {"write_sidecar_files": "never", "plugins/pwstorage/pwstorage_backend": "none"}


def hashes(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def profile(home: Path, name: str) -> dict[str, str]:
    """Every file of one profile's config and cache folders."""
    return {f"{base}/{k}": v for base in (".config", ".cache")
            for k, v in hashes(home / base / name).items()}


def settings(home: Path) -> dict[str, str]:
    lines = (home / ".config/darktable-nikon/darktablerc").read_text(encoding="utf-8").splitlines()
    values = dict(line.split("=", 1) for line in lines if "=" in line)
    return {key: values.get(key) for key in NEW_PROFILE}


def images(library: Path) -> list[str]:
    """The photos in a library, read without a lock. darktable does not wait for
    a lock while it creates its library, and would leave it incomplete."""
    with closing(sqlite3.connect(f"{library.as_uri()}?immutable=1", uri=True)) as connection:
        return sorted(row[0] for row in connection.execute("select filename from images"))


def environment(home: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_") or k == "XDG_RUNTIME_DIR"}
    return {**env, "HOME": str(home), "GDK_BACKEND": "x11", "LC_ALL": "C.UTF-8"}


def bus_owner(name: str) -> bool:
    result = subprocess.run(["gdbus", "call", "--session", "--dest", "org.freedesktop.DBus", "--object-path",
                             "/org/freedesktop/DBus", "--method", "org.freedesktop.DBus.NameHasOwner", name],
                            capture_output=True, text=True, timeout=20, check=True)
    return "true" in result.stdout


class Gui:
    """One GUI opened on one image, ended through darktable's own Quit method."""

    def __init__(self, host: Path, home: Path, nef: Path, name: str, log: Path):
        self.name, self.log = name, log.open("wb")
        self.process = subprocess.Popen(
            [str(host / "bin/darktable"), "--disable-opencl", "--conf", "ui/show_welcome_screen=FALSE", str(nef)],
            env=environment(home), stdout=self.log, stderr=subprocess.STDOUT)

    def wait_import(self, library: Path, filename: str, timeout: int) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError(f"the GUI ended early; inspect {self.log.name}")
            try:
                if filename in images(library) and bus_owner(self.name):
                    time.sleep(8)  # let the darkroom open and draw
                    return
            except sqlite3.Error:
                pass
            time.sleep(0.5)
        raise RuntimeError(f"the GUI did not import {filename}; inspect {self.log.name}")

    def quit(self, timeout: int) -> int:
        subprocess.run(["gdbus", "call", "--session", "--dest", self.name, "--object-path", "/darktable",
                        "--method", "org.darktable.service.Remote.Quit"],
                       check=True, timeout=timeout, capture_output=True)
        code = self.process.wait(timeout)
        self.log.close()
        return code

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait()


def mcp(host: Path, home: Path, nef: Path, log: Path, timeout: int,
        env: dict[str, str] | None = None) -> dict[str, object]:
    """The server's own defaults: an in-memory catalog and scratch imports."""
    def stats(number, stack):
        return {"jsonrpc": "2.0", "id": number, "method": "tools/call", "params": {
            "name": "image_stats", "arguments": {"input": {"path": str(nef)}, "width": 256, "height": 256,
                                                 "stack": stack}}}

    def colorin(**fields):
        return [{"operation": "colorin", "enabled": True, "params": fields}]
    requests = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                 "params": {"name": "module_schema", "arguments": {"operation": "colorin"}}},
                stats(3, []),
                stats(4, colorin(type="DT_COLORSPACE_STANDARD_MATRIX", type_work="DT_COLORSPACE_LIN_REC2020",
                                 nikon_scene=True)),
                stats(5, colorin(type="DT_COLORSPACE_LAB", type_work="DT_COLORSPACE_LIN_REC2020",
                                 nikon_scene=True))]
    with log.open("wb") as stream:
        result = subprocess.run([str(host / "bin/darktable-mcp")], env=env or environment(home),
                                input="".join(json.dumps(r) + "\n" for r in requests).encode(),
                                stdout=subprocess.PIPE, stderr=stream, timeout=timeout)
    replies = {r["id"]: r for r in map(json.loads, result.stdout.decode().splitlines()) if "id" in r}

    def failed(reply):
        return "error" in reply or bool(reply["result"].get("isError"))
    if set(replies) != {1, 2, 3, 4, 5} or any(failed(replies[k]) for k in (1, 2, 3)):
        raise RuntimeError(f"darktable-mcp did not answer; replies {json.dumps(replies)[:2000]}")
    schema = json.dumps(replies[2]["result"])
    stock, nikon = (json.dumps(replies[k].get("result")) for k in (3, 4))
    record = {"returncode": result.returncode, "schema_names_nikon_scene": "nikon_scene" in schema,
              "nikon_render_differs": not failed(replies[4]) and stock != nikon,
              "lab_render_refused": failed(replies[5]), "lab_reply": json.dumps(replies[5])[:400]}
    if result.returncode or not all(record[k] for k in ("schema_names_nikon_scene", "nikon_render_differs",
                                                        "lab_render_refused")):
        raise RuntimeError(f"darktable-mcp: {record}")
    return record


def photo(root: Path, folder: str, source: Path) -> Path:
    destination = root / "photos" / folder / source.name
    destination.parent.mkdir(parents=True)
    shutil.copyfile(source, destination)
    return destination


def beside(nef: Path) -> list[str]:
    return sorted(p.name for p in nef.parent.iterdir() if p != nef)


def strays(home: Path) -> list[str]:
    """Files named for darktable outside the two profiles."""
    allowed = {(home / base / name) for base in (".config", ".cache") for name in ("darktable", "darktable-nikon")}
    return [str(p.relative_to(home)) for p in home.rglob("*darktable*")
            if not any(p == a or a in p.parents for a in allowed)]


def run(args: argparse.Namespace) -> dict[str, object]:
    output, stock, nikon = args.output, args.stock_host, args.nikon_host
    record: dict[str, object] = {"schema": "nikon-darktable-own-profile/1"}
    guis: list[Gui] = []

    def gui(*arguments) -> Gui:
        guis.append(Gui(*arguments))
        return guis[-1]
    try:
        home = output / "home-with-stock"
        home.mkdir()
        stock_nef = photo(output, "stock", args.nef)
        session = gui(stock, home, stock_nef, STOCK_NAME, output / "stock-gui.log")
        session.wait_import(home / ".config/darktable/library.db", stock_nef.name, args.timeout)
        code = session.quit(args.timeout)
        if code or beside(stock_nef) != [stock_nef.name + ".xmp"]:
            raise RuntimeError(f"stock control: exit {code}, beside the image {beside(stock_nef)}")
        before = profile(home, "darktable")
        if not {".config/library.db", ".config/data.db", ".config/darktablerc"} <= set(before):
            raise RuntimeError(f"the stock GUI left no whole profile: {sorted(before)}")
        record["stock_profile_files"] = len(before)

        cli_nef = photo(output, "cli", args.nef)
        with (output / "cli.log").open("wb") as log:
            code = subprocess.run([str(nikon / "bin/darktable-cli"), str(cli_nef), str(output / "cli.tif"), "--width",
                                   "256", "--height", "256"], env=environment(home), stdout=log,
                                  stderr=subprocess.STDOUT, timeout=args.timeout).returncode
        if code or not (output / "cli.tif").is_file() or beside(cli_nef):
            raise RuntimeError(f"darktable-cli: exit {code}, beside the image {beside(cli_nef)}")
        record["after_cli"] = settings(home)
        mcp_nef = photo(output, "mcp", args.nef)
        record["mcp"] = mcp(nikon, home, mcp_nef, output / "mcp.log", args.timeout)
        if beside(mcp_nef):
            raise RuntimeError(f"darktable-mcp left {beside(mcp_nef)}")
        record["after_mcp"] = settings(home)
        gui_nef = photo(output, "gui", args.nef)
        session = gui(nikon, home, gui_nef, NIKON_NAME, output / "nikon-gui.log")
        session.wait_import(home / ".config/darktable-nikon/library.db", gui_nef.name, args.timeout)
        code = session.quit(args.timeout)
        record["after_gui"] = settings(home)
        if code or beside(gui_nef):
            raise RuntimeError(f"Nikon GUI: exit {code}, beside the image {beside(gui_nef)}")
        after = profile(home, "darktable")
        record["stock_profile_unchanged"] = after == before
        record["nikon_profile_files"] = sorted(k for k in profile(home, "darktable-nikon") if k.startswith(".config/"))
        record["darktable_files_elsewhere"] = strays(home)
        if after != before or record["darktable_files_elsewhere"]:
            raise RuntimeError("the Nikon programs changed the stock profile or wrote elsewhere: "
                               + str({k for k in before.keys() | after.keys() if before.get(k) != after.get(k)})
                               + str(record["darktable_files_elsewhere"]))

        home = output / "home-both"
        home.mkdir()
        pair = {}
        for label, host, name, folder in (("stock", stock, STOCK_NAME, "darktable"),
                                          ("nikon", nikon, NIKON_NAME, "darktable-nikon")):
            nef = photo(output, f"both-{label}", args.nef)
            nef = nef.rename(nef.with_name(f"{label}{nef.suffix}"))
            session = gui(host, home, nef, name, output / f"both-{label}.log")
            session.wait_import(home / ".config" / folder / "library.db", nef.name, args.timeout)
            pair[label] = (session, nef, home / ".config" / folder / "library.db")
        together = {name: bus_owner(name) for name in (STOCK_NAME, NIKON_NAME)}
        codes = {label: session.quit(args.timeout) for label, (session, _, _) in pair.items()}
        record["both"] = {"bus_names_owned": together, "exit_codes": codes, "nikon_profile": settings(home),
                          "libraries": {label: images(library) for label, (_, _, library) in pair.items()},
                          "beside_images": {label: beside(nef) for label, (_, nef, _) in pair.items()}}
        if (not all(together.values()) or any(codes.values())
                or record["both"]["libraries"] != {label: [nef.name] for label, (_, nef, _) in pair.items()}
                or record["both"]["beside_images"] != {"stock": [pair["stock"][1].name + ".xmp"], "nikon": []}):
            raise RuntimeError(f"stock and Nikon GUIs together: {record['both']}")
        for label in ("after_cli", "after_mcp", "after_gui"):
            if record[label] != NEW_PROFILE:
                raise RuntimeError(f"{label}: the new profile says {record[label]}")
        if record["both"]["nikon_profile"] != NEW_PROFILE:
            raise RuntimeError(f"GUI first: the new profile says {record['both']['nikon_profile']}")
        record["status"] = "pass"
    except Exception as error:
        record.update(status="fail", error=str(error))
    finally:
        for session in guis:
            session.stop()
        shutil.rmtree(output / "photos", ignore_errors=True)
    return record


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stock-host", type=Path, required=True, help="a stock 5.8.0 installation")
    parser.add_argument("--nikon-host", type=Path, required=True, help="a private copy of it holding the pair")
    parser.add_argument("--nef", type=Path, required=True, help="a NEF Nikon mode supports")
    parser.add_argument("--output", type=Path, required=True, help="fresh directory; the homes are made in it")
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--on-bus", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not args.on_bus:
        return subprocess.run(["dbus-run-session", "--", sys.executable, *sys.argv, "--on-bus"]).returncode
    for name in ("stock_host", "nikon_host", "nef", "output"):
        setattr(args, name, getattr(args, name).resolve())
    args.output.mkdir(parents=True, exist_ok=False)
    record = run(args)
    (args.output / "RESULTS.json").write_text(json.dumps(record, indent=2) + "\n")
    print(f"{record['status'].upper()} own profile: {record.get('error', 'state in darktable-nikon only, no sidecar')}")
    return 0 if record["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
