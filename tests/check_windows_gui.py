#!/usr/bin/env python3
"""Bounded native Windows GUI/GTK actor against a verified private host pair.

The test-only launcher injects one external DLL into its own private process;
it never installs the actor or touches the official executable/dependencies.

With --version9, on a NEF of a version-9 model and the pair as built by
default, one session runs the actor's version-9 sequence instead, as
check_gui.py --version9 does on Linux: a same-piece probe without a commit,
checked against the independent reference at the as-shot context and at the
as-shot key with the manual code 3, then as shot -> changed -> restored and
disabled -> enabled on the live full and preview pipes, each rendering both,
with OpenCL disabled so that the actor sees every module's run.

With --local-copy the photo's original is taken away once darktable has made
its own local copy, before Nikon is switched on. The ordinary session's reload
then starts without the original and opens the photo from the lighttable.

The ordinary session needs a version-8 camera's NEF. It provokes an error with
a zero green gain, and on a version-9 camera that is not one.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_windows as native
from reference.nef import VERSION9_MODELS, read_nef, sha256
import version9_files

# Runs after luarc and stores this session's result path; the actor quits only
# once it appears, which keeps the run off darktable's own Lua shutdown race
# (lua_ready in windows_gui_actor.c). No double quotes: the launcher refuses them.
LUA_READY = ("require('darktable').preferences.write('nikon_actor', 'lua_ready', 'string', "
             "os.getenv('NIKON_WINDOWS_GUI_RESULT'))")


def binary_manifest(root: Path) -> dict[str, str]:
    return {str(path.relative_to(root)).replace("\\", "/"): sha256(path)
            for path in sorted(root.rglob('*'))
            if path.is_file() and path.suffix.lower() in ('.exe', '.dll')}


def compile_tools(build: Path, msys: Path, output: Path):
    entries = json.loads((build / 'compile_commands.json').read_text())
    item = next(x for x in entries if x['file'].replace('\\', '/').endswith('introspection_colorin.c'))
    flags = shlex.split(item['command'].replace('\\', '/'))
    flags = [x for x in flags[1:flags.index('-o')] if x != '-fopenmp']
    source = Path(__file__).resolve().parent
    actor = output / 'windows_gui_actor.dll'
    launcher = output / 'windows_gui_launcher.exe'
    buildwin = native.windows_path(build).replace('\\', '/')
    if len(buildwin) < 3 or buildwin[1:3] != ':/':
        raise ValueError('build must be on an MSYS-accessible Windows drive')
    msys_build = '/' + buildwin[0].lower() + buildwin[2:]
    commands = [
        ['gcc', *flags, '-shared', '-fno-fast-math', '-Wno-unused-parameter',
         native.windows_path(source / 'windows_gui_actor.c'), '-L' + native.windows_path(build / 'bin'),
         '-ldarktable', '-o', native.windows_path(actor)],
        ['gcc', '-O2', '-Wall', '-Wextra', '-municode', native.windows_path(source / 'windows_gui_launcher.c'),
         '-o', native.windows_path(launcher)],
    ]
    shell = ('export MSYSTEM=UCRT64; export PATH=/ucrt64/bin:/usr/bin:$PATH; cd '
             + shlex.quote(msys_build) + '; ' + shlex.join(commands[0])
             + ' $(pkg-config --libs gtk+-3.0) && ' + shlex.join(commands[1]))
    result = subprocess.run([str(msys / 'usr/bin/bash.exe'), '-lc', shell], capture_output=True,
                            text=True, encoding='utf-8', errors='replace', timeout=300)
    if result.returncode:
        raise RuntimeError('actor compilation failed: ' + result.stderr)
    return actor, launcher, {'commands': commands, 'actor_sha256': sha256(actor),
                             'launcher_sha256': sha256(launcher)}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--host', required=True, type=Path, help='private candidate application copy')
    p.add_argument('--official-host', required=True, type=Path, help='read-only official baseline installation')
    p.add_argument('--candidate-stage', required=True, type=Path, help='staged matched pair')
    p.add_argument('--build', required=True, type=Path)
    p.add_argument('--msys2-root', required=True, type=Path)
    p.add_argument('--nef', required=True, type=Path)
    p.add_argument('--output', required=True, type=Path)
    p.add_argument('--opencl', choices=('on', 'off'),
                   help='use normal host OpenCL behavior (default) or disable it; --version9 needs off')
    p.add_argument('--version9', action='store_true',
                   help="a version-9 NEF and the default pair: run only the actor's version-9 sequence")
    p.add_argument('--local-copy', action='store_true',
                   help="take the photo's original away before Nikon is switched on, and start any reload session "
                        "without it: only darktable's local copy is left")
    args = p.parse_args()
    if args.version9 and args.opencl == 'on':
        p.error('--version9 runs with OpenCL disabled')
    args.opencl = args.opencl or ('off' if args.version9 else 'on')
    host = native.private_host(args.host)
    official, stage, build, msys = (p.resolve() for p in (args.official_host, args.candidate_stage, args.build, args.msys2_root))
    output = args.output.resolve()
    if output.is_relative_to(host) or host.is_relative_to(output) or output.is_relative_to(official):
        raise ValueError('output must be separate from both applications')
    output.mkdir(parents=True, exist_ok=False)
    for name in ('config', 'cache', 'tmp'):
        (output / name).mkdir()
    before, official_hashes = binary_manifest(host), binary_manifest(official)
    pair = ('bin/libdarktable.dll', 'lib/darktable/plugins/libcolorin.dll')
    for name in pair:
        if before.get(name) != sha256(stage / name):
            raise RuntimeError('private host does not contain the exact staged pair: ' + name)
    if {k:v for k,v in before.items() if k not in pair} != {k:v for k,v in official_hashes.items() if k not in pair}:
        raise RuntimeError('host executable/dependency DLLs differ from official baseline')
    nef = output / 'input.NEF'
    shutil.copyfile(args.nef, nef)
    if sha256(nef) != sha256(args.nef):
        raise RuntimeError('copied input differs')
    context, nef_sha256 = read_nef(args.nef.resolve()), sha256(args.nef)
    if args.version9 != (context['model'] in VERSION9_MODELS):
        raise RuntimeError(f"a NEF of the {context['model']} needs the check "
                           + ('without --version9' if args.version9 else 'with --version9'))
    actor, launcher, compile_record = compile_tools(build, msys, output)
    env = native.wsl_env(host)
    env.pop('NIKON_WINDOWS_GUI_RELOAD', None)
    env['LC_ALL'] = 'C'  # GTK actor matches the English checkbox label
    env['NIKON_WINDOWS_GUI_RESULT'] = str(output / 'ACTOR_RESULT.json')
    env['NIKON_WINDOWS_GUI_EXPORT'] = str(output / 'gui_export')
    env['NIKON_WINDOWS_GUI_TRACE'] = str(output / 'ACTOR_TRACE.jsonl')
    env['NIKON_WINDOWS_GUI_EVENTS'] = str(output / 'EVENTS_first.jsonl')
    env['NIKON_WINDOWS_GUI_AWAIT_LUA'] = '1'
    env['WSLENV'] += (':LC_ALL:NIKON_WINDOWS_GUI_RESULT/p:NIKON_WINDOWS_GUI_EXPORT/p:NIKON_WINDOWS_GUI_TRACE/p'
                      ':NIKON_WINDOWS_GUI_EVENTS/p:NIKON_WINDOWS_GUI_RELOAD:NIKON_WINDOWS_GUI_AWAIT_LUA')
    env.pop('NIKON_WINDOWS_GUI_SCENARIO', None)
    env.pop('NIKON_WINDOWS_GUI_OFFLINE', None)
    if args.local_copy:
        env['NIKON_WINDOWS_GUI_OFFLINE'] = '1'
        env['WSLENV'] += ':NIKON_WINDOWS_GUI_OFFLINE'
    if args.version9:
        env['NIKON_WINDOWS_GUI_SCENARIO'] = 'version9'
        env['WSLENV'] += ':NIKON_WINDOWS_GUI_SCENARIO'
    version = native.invoke(host / 'bin/darktable-cli.exe', ['--version'], env=env, timeout=60)
    version_text = version.stdout + version.stderr
    if version.returncode or 'darktable 5.8.0' not in version_text:
        raise RuntimeError('private native host version check failed: ' + version_text)
    gui_args = [native.windows_path(host / 'bin/darktable.exe'), native.windows_path(nef),
                '--library', native.windows_path(output / 'library.db'),
                '--configdir', native.windows_path(output / 'config'),
                '--cachedir', native.windows_path(output / 'cache'),
                '--tmpdir', native.windows_path(output / 'tmp'),
                '--conf', 'write_sidecar_files=never',
                # the first-run welcome screen runs its own blocking loop that quit cannot end
                '--conf', 'ui/show_welcome_screen=FALSE', '-d', 'opencl', '--luacmd', LUA_READY]
    if args.opencl == 'off':
        gui_args.append('--disable-opencl')
    def invoke(reload):
        if reload:
            env['NIKON_WINDOWS_GUI_RELOAD'] = '1'
            env['NIKON_WINDOWS_GUI_RESULT'] = str(output / 'ACTOR_RELOAD.json')
            env['NIKON_WINDOWS_GUI_EVENTS'] = str(output / 'EVENTS_reload.jsonl')
        argv = [native.windows_path(actor), *gui_args]
        if reload and args.local_copy:
            argv.remove(native.windows_path(nef))  # darktable imports only a file that exists
        # Launcher may spend 60s discovering, 30s injecting, and 180s in the GUI.
        # Keep its own termination path in control, with margin for cleanup.
        result = native.invoke(launcher, argv, env=env, timeout=330)
        (output / ('reload.log' if reload else 'first.log')).write_text(result.stdout + result.stderr)
        name = 'ACTOR_RELOAD.json' if reload else 'ACTOR_RESULT.json'
        path = output / name
        events = output / ('EVENTS_reload.jsonl' if reload else 'EVENTS_first.jsonl')
        lines = [json.loads(line) for line in events.read_text().splitlines()] if events.exists() else []
        return {'exit_code': result.returncode, 'argv': [str(launcher), *argv],
                'actor': json.loads(path.read_text()) if path.exists() else None,
                'lua_ready': any(e.get('event') == 'lua_ready' for e in lines),
                'faults': [e for e in lines if e.get('event') == 'fault']}
    try:
        if args.version9:
            report = version9_session(invoke, output, args, env, version_text, compile_record,
                                      {'nef_sha256': nef_sha256, 'model': context['model'], 'colour_group': context['group']})
            message = ('PASS native private Windows GUI version-9 white balance: no-commit probe and live samples '
                       'from both pipes match the reference at every stage')
        else:
            report = default_session(invoke, output, args, env, version_text, compile_record)
            message = 'PASS native private Windows GUI, saved reload and GUI-process export'
        report['local_copy'] = local_copy_alone(output, args.nef) if args.local_copy else None
        if args.local_copy:
            message += ", on darktable's local copy with the original offline"
    except BaseException:
        record_hashes(before, official_hashes, host, official, output)
        raise
    finish(report, before, official_hashes, host, official, output, pair, message)


def local_copy_alone(output: Path, nef: Path) -> dict:
    """The sessions must have left darktable's one local copy and not the original."""
    copies = list((output / 'cache').glob('img-*.NEF'))
    if (output / 'input.NEF').exists() or len(copies) != 1 or sha256(copies[0]) != sha256(nef):
        raise RuntimeError("the sessions did not run on darktable's local copy alone")
    return {'original_present': False, 'copy': copies[0].name, 'copy_equals_original': True}


def default_session(invoke, output: Path, args, env, version_text: str, compile_record) -> dict:
    """Activation, undo and redo, WB refresh, error recovery and a GUI-process
    export, then a reload of the saved history in a second session."""
    first = invoke(False)
    if first['exit_code'] or not first['actor'] or first['actor']['status'] != 'PASS':
        raise RuntimeError('private GUI activation/export actor failed; exit %s, actor %s, first fault frames %s'
                           % (first['exit_code'], (first['actor'] or {}).get('status'),
                              first['faults'][0]['frames'][:6] if first['faults'] else None))
    exported = output / 'gui_export.tif'
    if not exported.is_file() or not exported.stat().st_size:
        raise RuntimeError('private GUI export did not produce TIFF')
    from PIL import Image
    with Image.open(exported) as image:
        image.load()
        export_format, export_size = image.format, image.size
    if export_format != 'TIFF' or min(export_size) <= 0 or max(export_size) > 256:
        raise RuntimeError('private GUI export is not a decodable 256-pixel TIFF')
    second = invoke(True)
    if second['exit_code'] or not second['actor'] or second['actor']['status'] != 'PASS':
        raise RuntimeError('private GUI reload actor failed')
    for key in ('colorin_params_sha256', 'wb_params_sha256', 'wb_enabled'):
        if first['actor'][key] != second['actor'][key]:
            raise RuntimeError('private GUI reload changed ' + key)
    report = {'status': 'pass', 'version': version_text.strip(), 'host_opencl_request': args.opencl,
              'opencl_diagnostics': ['first.log', 'reload.log'],
              'run_environment': {'LC_ALL': env['LC_ALL'], 'PATH': env['PATH'], 'WSLENV': env['WSLENV']},
              'first': first, 'reload': second, 'compile': compile_record,
              'export': {'path': str(exported), 'bytes': exported.stat().st_size,
                         'format': export_format, 'dimensions': export_size,
                         'sha256': sha256(exported), 'method': 'GUI process darktable export job API'},
              'limitations': ['external injected test actor', 'no automated comparison of its pixels with the reference',
                              'quits only after darktable Lua start-up has finished',
                              'Nikon colorin stage is CPU-only; host OpenCL behavior is reported in logs',
                              'no pinned-preview test']}
    return report


def record_hashes(before, official_hashes, host: Path, official: Path, output: Path) -> None:
    """Record both applications' executables and DLLs after the run; they must not change."""
    after = binary_manifest(host)
    official_after = binary_manifest(official)
    (output / 'OFFICIAL_BEFORE.json').write_text(json.dumps(official_hashes, indent=2, sort_keys=True) + '\n')
    (output / 'OFFICIAL_AFTER.json').write_text(json.dumps(official_after, indent=2, sort_keys=True) + '\n')
    (output / 'HOST_BEFORE.json').write_text(json.dumps(before, indent=2, sort_keys=True) + '\n')
    (output / 'HOST_AFTER.json').write_text(json.dumps(after, indent=2, sort_keys=True) + '\n')
    if before != after or official_hashes != official_after:
        raise RuntimeError('application executable/dependency manifest changed')


def finish(report, before, official_hashes, host: Path, official: Path, output: Path, pair, message: str) -> None:
    record_hashes(before, official_hashes, host, official, output)
    report['host_hashes_unchanged'] = True
    report['official_hashes_unchanged'] = True
    # The libraries this run loaded, from its own snapshots, which agree before
    # and after. The actor's *_params_sha256 hash saved module parameters.
    report['pair'] = {'core': {'path': pair[0], 'sha256': before[pair[0]]},
                      'colorin': {'path': pair[1], 'sha256': before[pair[1]]}}
    (output / 'RESULTS.json').write_text(json.dumps(report, indent=2) + '\n')
    print(message)


def version9_session(invoke, output: Path, args, env, version_text: str, compile_record, source) -> dict:
    """One session of the actor's version-9 sequence; every step, the probe and
    the downstream watch must pass, as check_gui.py --version9 requires on
    Linux."""
    first = invoke(False)
    details_path = output / 'ACTOR_RESULT.json.version9.json'
    details = json.loads(details_path.read_text()) if details_path.exists() else None
    if first['exit_code'] or not first['actor'] or first['actor']['status'] != 'PASS' or details is None:
        (output / 'RESULTS.json').write_text(json.dumps({'status': 'fail', 'first': first, 'version9': details},
                                                        indent=2) + '\n')
        raise RuntimeError('private GUI version-9 actor failed; exit %s, actor %s, failed step %r, '
                           'first fault frames %s'
                           % (first['exit_code'], (first['actor'] or {}).get('status'),
                              (details or {}).get('failed_step'),
                              first['faults'][0]['frames'][:6] if first['faults'] else None))
    probe, live = version9_files.check_gui(details, args.nef.resolve())
    return {'status': 'pass', 'mode': 'version9', 'probe_reference': probe, 'live_reference': live,
            'version': version_text.strip(), 'host_opencl_request': args.opencl,
            'source': source, 'opencl_diagnostics': ['first.log'],
            'run_environment': {'LC_ALL': env['LC_ALL'], 'PATH': env['PATH'], 'WSLENV': env['WSLENV']},
            'first': first, 'version9': details, 'compile': compile_record,
            'limitations': ['external injected test actor; it swaps module function pointers in place, since '
                            'Windows has no symbol interposition',
                            'OpenCL disabled so that every module runs on the CPU, where the actor observes it',
                            'quits only after darktable Lua start-up has finished',
                            'no export or reload: the CLI check covers the version-9 export',
                            'colorin recommits are recorded per step, not limited: colorin recovers with or without one']}


if __name__ == '__main__':
    main()
