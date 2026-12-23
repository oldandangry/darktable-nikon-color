#!/usr/bin/env python3
"""Repeat the private Windows GUI actor to count exit faults per host pair.

Each case is a private host copy whose pair is checked against a staged pair
(for the stock case, the official installation itself). Iterations go round
robin over the cases so machine load falls on every case alike. Every session
gets a fresh library, config, cache and tmp, as check_windows_gui.py does,
and the actor records first-chance fatal exceptions with an unwound stack.
The script reports counts; it does not qualify a host.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import re
import shutil
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_windows as native
import check_windows_gui as gui
from reference.nef import sha256

PAIR = ('bin/libdarktable.dll', 'lib/darktable/plugins/libcolorin.dll')
EXIT = re.compile(r'private GUI exited: (\d+)')
KERNELS = re.compile(r'KERNEL LOADING TIME:\s+([0-9.]+) sec')


def check_case(name, host, stage, official):
    host = native.private_host(host)
    hosted, base = gui.binary_manifest(host), gui.binary_manifest(official)
    for item in PAIR:
        if hosted.get(item) != sha256(stage / item):
            raise RuntimeError(f'{name}: private host does not hold the staged {item}')
    if {k: v for k, v in hosted.items() if k not in PAIR} != {k: v for k, v in base.items() if k not in PAIR}:
        raise RuntimeError(f'{name}: host executables or dependencies differ from the official installation')
    return host, hosted, {item: hosted[item] for item in PAIR}


def log_facts(text):
    exits = EXIT.findall(text)
    kernels = KERNELS.search(text)
    exported = text.find('[export_job] exported to')
    loaded = kernels.start() if kernels else -1
    return {'gui_exit_code': int(exits[-1]) if exits else None,
            'magick_caught': 'Magick: caught exception' in text,
            'opencl_summary': '[opencl_summary_statistics]' in text,
            'exported': exported >= 0,
            'kernel_loading_s': float(kernels.group(1)) if kernels else None,
            'kernels_before_export': loaded >= 0 and exported >= 0 and loaded < exported}


def read_events(path):
    if not path.exists():
        return []
    events = []
    for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            events.append({'event': 'unparsed', 'text': line[:200]})
    return events


def session(case, run, reload, launcher, actor, nef, luacmd, await_lua):
    names = ('config', 'cache', 'tmp')
    if not reload:
        run.mkdir(parents=True)
        for name in names:
            (run / name).mkdir()
    label = 'reload' if reload else 'first'
    env = native.wsl_env(case['host'])
    env['LC_ALL'] = 'C'
    env['NIKON_WINDOWS_GUI_RESULT'] = str(run / f'ACTOR_{label.upper()}.json')
    env['NIKON_WINDOWS_GUI_EXPORT'] = str(run / 'gui_export')
    env['NIKON_WINDOWS_GUI_TRACE'] = str(run / f'TRACE_{label}.jsonl')
    env['NIKON_WINDOWS_GUI_EVENTS'] = str(run / f'EVENTS_{label}.jsonl')
    shared = ['LC_ALL', 'NIKON_WINDOWS_GUI_RESULT/p', 'NIKON_WINDOWS_GUI_EXPORT/p', 'NIKON_WINDOWS_GUI_TRACE/p',
              'NIKON_WINDOWS_GUI_EVENTS/p', 'NIKON_WINDOWS_GUI_RELOAD', 'NIKON_WINDOWS_GUI_STOCK']
    if await_lua:
        env['NIKON_WINDOWS_GUI_AWAIT_LUA'] = '1'
        shared.append('NIKON_WINDOWS_GUI_AWAIT_LUA')
    env['WSLENV'] = env['WSLENV'] + ':' + ':'.join(shared)
    env.pop('NIKON_WINDOWS_GUI_RELOAD', None)
    env.pop('NIKON_WINDOWS_GUI_STOCK', None)
    if reload:
        env['NIKON_WINDOWS_GUI_RELOAD'] = '1'
    if case['mode'] == 'stock':
        env['NIKON_WINDOWS_GUI_STOCK'] = '1'
    argv = [native.windows_path(actor), native.windows_path(case['host'] / 'bin/darktable.exe'),
            native.windows_path(nef),
            '--library', native.windows_path(run / 'library.db'),
            '--configdir', native.windows_path(run / 'config'),
            '--cachedir', native.windows_path(run / 'cache'),
            '--tmpdir', native.windows_path(run / 'tmp'),
            '--conf', 'write_sidecar_files=never',
            '--conf', 'ui/show_welcome_screen=FALSE', '-d', 'opencl']
    if luacmd or await_lua:
        argv += ['--luacmd', gui.LUA_READY if await_lua else luacmd]
    start = time.monotonic()
    try:
        result = native.invoke(launcher, argv, env=env, timeout=330)
        text, code = result.stdout + result.stderr, result.returncode
    except Exception as error:  # a hung launcher is a result, not a stop
        text, code = f'launcher failed: {error!r}', None
    (run / f'{label}.log').write_text(text, encoding='utf-8')
    actor_path = run / f'ACTOR_{label.upper()}.json'
    actor_result = json.loads(actor_path.read_text()) if actor_path.exists() else None
    events = read_events(run / f'EVENTS_{label}.jsonl')
    # a fault in code unloaded during shutdown: name it from the modules loaded at quit
    modules = next((e['list'] for e in events if e.get('event') == 'modules'), [])
    for fault in (e for e in events if e.get('event') == 'fault'):
        if fault.get('frames') and fault['frames'][0][0] == '?':
            address = int(fault['frames'][0][1], 16)
            for name, base, size in modules:
                if int(base, 16) <= address < int(base, 16) + int(size, 16):
                    fault['module_at_quit'] = [name, hex(address - int(base, 16))]
    return {'session': label, 'launcher_exit': code, 'seconds': round(time.monotonic() - start, 1),
            'actor_status': actor_result['status'] if actor_result else None,
            'actor_stage': actor_result['stage'] if actor_result else None,
            **log_facts(text),
            'quit_seen': any(e.get('event') == 'quit' for e in events),
            'lua_ready': any(e.get('event') == 'lua_ready' for e in events),
            'detach_seen': any(e.get('event') == 'process_detach' for e in events),
            'faults': [e for e in events if e.get('event') == 'fault']}


def summarise(records, cases):
    summary = {}
    for case in cases:
        rows = [r for r in records if r['case'] == case['name']]
        out = {}
        for label in ('first', 'reload'):
            done = [s for r in rows for s in r['sessions'] if s['session'] == label]
            crashed = [s for s in done if s['gui_exit_code'] not in (0, None)]
            out[label] = {'sessions': len(done), 'nonzero_exit': len(crashed),
                          'actor_pass': sum(s['actor_status'] == 'PASS' for s in done),
                          'with_fault_record': sum(bool(s['faults']) for s in crashed),
                          'kernels_before_export': sum(s['kernels_before_export'] for s in done),
                          'nonzero_with_kernels_before_export': sum(s['kernels_before_export'] for s in crashed)}
        summary[case['name']] = out
    return summary


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--case', nargs=4, action='append', required=True, metavar=('NAME', 'HOST', 'STAGE', 'MODE'),
                   help='private host copy, staged pair root, and nikon or stock actor mode')
    p.add_argument('--official-host', required=True, type=Path)
    p.add_argument('--build', required=True, type=Path, help='Windows build the actor is compiled against')
    p.add_argument('--msys2-root', required=True, type=Path)
    p.add_argument('--nef', required=True, type=Path)
    p.add_argument('--output', required=True, type=Path)
    p.add_argument('--runs', type=int, default=20)
    group = p.add_mutually_exclusive_group()
    group.add_argument('--luacmd', help='Lua passed to darktable after luarc, for example a shutdown probe')
    group.add_argument('--await-lua', action='store_true',
                       help='quit only after Lua start-up has finished, as check_windows_gui.py does')
    args = p.parse_args()
    official = args.official_host.resolve()
    output = args.output.resolve()
    cases = []
    for name, host, stage, mode in args.case:
        if mode not in ('nikon', 'stock'):
            raise ValueError('MODE must be nikon or stock')
        resolved, manifest, pair = check_case(name, Path(host), Path(stage).resolve(), official)
        if output.is_relative_to(resolved) or resolved.is_relative_to(output):
            raise ValueError('output must be separate from every host')
        cases.append({'name': name, 'host': resolved, 'stage': str(Path(stage).resolve()), 'mode': mode,
                      'manifest': manifest, 'pair': pair})
    if len({c['name'] for c in cases}) != len(cases):
        raise ValueError('case names must be unique')
    output.mkdir(parents=True, exist_ok=False)
    nef = output / 'input.NEF'
    shutil.copyfile(args.nef, nef)
    if sha256(nef) != sha256(args.nef):
        raise RuntimeError('copied input differs')
    actor, launcher, compiled = gui.compile_tools(args.build.resolve(), args.msys2_root.resolve(), output)
    records = []
    report = {'cases': [{k: (str(v) if isinstance(v, Path) else v) for k, v in c.items() if k != 'manifest'}
                        for c in cases],
              'runs': args.runs, 'luacmd': args.luacmd, 'await_lua': args.await_lua, 'compile': compiled, 'nef_sha256': sha256(nef), 'records': records}
    for index in range(args.runs):
        for case in cases:
            run = output / case['name'] / f'{index:03d}'
            first = session(case, run, False, launcher, actor, nef, args.luacmd, args.await_lua)
            sessions = [first]
            if first['actor_status'] == 'PASS':
                sessions.append(session(case, run, True, launcher, actor, nef, args.luacmd, args.await_lua))
            records.append({'case': case['name'], 'run': index, 'sessions': sessions})
            report['summary'] = summarise(records, cases)
            (output / 'RESULTS.json').write_text(json.dumps(report, indent=1) + '\n')
            marks = ' '.join(f"{s['session']}={s['gui_exit_code']}{'*' if s['faults'] else ''}" for s in sessions)
            print(f'{case["name"]} {index:03d} {marks}', flush=True)
    for case in cases:
        if gui.binary_manifest(case['host']) != case['manifest']:
            raise RuntimeError(case['name'] + ': host executables or dependencies changed during the runs')
    report['hosts_unchanged'] = True
    (output / 'RESULTS.json').write_text(json.dumps(report, indent=1) + '\n')
    print(json.dumps(report['summary'], indent=1))


if __name__ == '__main__':
    main()
