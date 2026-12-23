#!/usr/bin/env python3
"""Compile and run a real colorin migration ABI probe against a native Linux build.

Requires a configured build with compile_commands.json, its matching libdarktable,
GTK dependencies, and the freshly built colorin module. The probe calls the module's
actual exported legacy_params and libdarktable shutdown setter; it does not claim
GUI, full pixelpipe, GPU, tiling or export coverage.
"""
import argparse
import json
import shlex
import subprocess
import tempfile
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build', type=Path, required=True)
    parser.add_argument('--module', type=Path, required=True)
    args = parser.parse_args()
    build = args.build.resolve()
    commands = json.loads((build / 'compile_commands.json').read_text())
    entry = next((item for item in commands if item['file'].endswith('introspection_colorin.c')), None)
    if entry is None:
        raise SystemExit('build has no introspection_colorin.c compile command')
    command = entry.get('arguments') or shlex.split(entry['command'])
    output = command.index('-o')
    compiler_and_flags = command[:output]
    here = Path(__file__).resolve().parent
    library_dir = build / 'bin'
    with tempfile.TemporaryDirectory(prefix='nikon-host-contract-') as tmp:
        for name in ('host_migration', 'host_shutdown'):
            executable = Path(tmp) / name
            compile_command = compiler_and_flags + [
                '-UNDEBUG', str(here / (name + '.c')), '-L' + str(library_dir),
                '-Wl,-rpath,' + str(library_dir), '-ldarktable', '-ldl', '-lm', '-pthread',
                '-o', str(executable),
            ]
            subprocess.run(compile_command, cwd=entry['directory'], check=True)
            run = [str(executable)]
            if name == 'host_migration':
                run.append(str(args.module.resolve()))
            subprocess.run(run, check=True)


if __name__ == '__main__':
    main()
