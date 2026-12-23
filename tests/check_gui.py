#!/usr/bin/env python3
"""Run a bounded external GTK actor against a private Linux darktable session.

The actor drives the real colorin checkbox and host history on the GTK main
thread. It uses a copied NEF, fresh catalog/config/cache and no sidecar writes.
It does not inject production hooks or touch the user's running application.

The sessions: activation, undo/redo, WB refresh and error recovery on a fresh
import (with the downstream identity after the auto-applied color calibration
is disabled); a reload of that history; in a second fresh catalog, the
contract v2 color calibration cases (refused modes, pure-CAT and authored
instances in the five bases, masked and disabled instances, undo and redo),
where activation must also clear white balance's late correction; in a third,
the contract v2 error liveness cases (an edit, a zoom, an
invalidation, a nodes request, an invalidation paused by a hardware watchpoint
after its status write and a status-only request while failing full and
preview runs are held, then recovery, with no zero-filled input reaching a
module after colorin); in a fourth, a saved edit that fails is opened, must
rest and must recover with an edit; in a fifth, history compare shows a
failing step, which must render once per view while the live edit renders; and
in a sixth, the first one's steps run on a photo of which only darktable's local
copy is left.

With --version9, on a version-9 NEF and a host whose module accepts the camera,
one session instead checks its white balance contexts: a same-piece probe
without a commit, whose as-shot and restored outputs must equal the independent
reference's at the as-shot context and whose changed and disabled outputs must
equal it at the as-shot key with the manual code 3, then as shot -> changed ->
restored and disabled -> enabled on the live full and preview pipes. The
reference checks samples of the actual input and output of each
pipe at each stage. The probe also tests non-finite enabled descriptors
with finite input RGB. With --refused, on a host whose module does not
accept the camera, one session checks that activation is refused and leaves
history and parameters unchanged.
"""
import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys


def fresh_session(output, label, scenario, args, env, reopen=False, offline=None):
    """Run one actor session in a fresh catalog of its own under output/label,
    or, with reopen, in the one an earlier session left there."""
    root = output / label
    nef = root / args.nef.name
    if not reopen:
        root.mkdir()
        for name in ('config', 'cache', 'tmp'):
            (root / name).mkdir()
        shutil.copyfile(args.nef, nef)
    result_path = root / ('ACTOR_REOPEN.json' if reopen else 'ACTOR_RESULT.json')
    child = env.copy()
    child.pop('NIKON_GUI_RELOAD', None)
    child['NIKON_GUI_SCENARIO'] = scenario
    child['NIKON_GUI_RESULT'] = str(result_path)
    if offline:
        child['NIKON_HOST_OFFLINE'] = offline
    argv = [str(args.gui.resolve()), str(nef), '--library', str(root / 'library.db'),
            '--configdir', str(root / 'config'), '--cachedir', str(root / 'cache'),
            '--tmpdir', str(root / 'tmp'), '--disable-opencl', '--conf', 'write_sidecar_files=never',
            '--conf', 'ui/show_welcome_screen=FALSE']
    with (root / ('reopen.log' if reopen else 'gui.log')).open('wb') as log:
        run = subprocess.run(argv, env=child, stdout=log, stderr=subprocess.STDOUT, timeout=args.timeout)
    record = {'argv': argv, 'returncode': run.returncode}
    if result_path.exists():
        record['actor'] = json.loads(result_path.read_text())
    details = result_path.with_name(result_path.name + '.' + scenario + '.json')
    if details.exists():
        record['details'] = json.loads(details.read_text())
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build', type=Path, required=True)
    parser.add_argument('--gui', type=Path, required=True)
    parser.add_argument('--nef', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--timeout', type=int, default=180)
    only = parser.add_mutually_exclusive_group()
    only.add_argument('--liveness-only', action='store_true',
                      help='run only the error liveness session, for example as a control on an earlier pair')
    only.add_argument('--instances-only', action='store_true',
                      help='run only the color calibration instances session')
    only.add_argument('--failures-only', action='store_true',
                      help='run only the failing-open and history compare sessions')
    only.add_argument('--version9', action='store_true',
                      help='run only the version-9 white balance session (a module that accepts the camera)')
    only.add_argument('--refused', action='store_true',
                      help='run only the refusal session (a module that does not accept the camera)')
    args = parser.parse_args()
    build, output = args.build.resolve(), args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    for name in ('config', 'cache', 'tmp'):
        (output / name).mkdir()
    nef = output / args.nef.name
    shutil.copyfile(args.nef, nef)
    entries = json.loads((build / 'compile_commands.json').read_text())
    entry = next(v for v in entries if v['file'].endswith('introspection_colorin.c'))
    command = entry.get('arguments') or shlex.split(entry['command'])
    hook = output / 'gui_actor.so'
    compile_command = command[:command.index('-o')] + [
        '-fvisibility=default', '-fno-fast-math', '-shared', '-fPIC',
        str(Path(__file__).resolve().with_name('gui_actor.c')), '-ldl', '-o', str(hook)]
    subprocess.run(compile_command, cwd=entry['directory'], check=True)
    actor_result = output / 'ACTOR_RESULT.json'
    env = os.environ.copy()
    env['DISPLAY'] = env.get('DISPLAY', ':0')
    env['LC_ALL'] = 'C'  # the actor identifies the translated checkbox by label
    env['LD_PRELOAD'] = str(hook) + (':' + env['NIKON_GUI_SIGTRACE'] if env.get('NIKON_GUI_SIGTRACE') else '')
    env['NIKON_GUI_RESULT'] = str(actor_result)
    env['OMP_NUM_THREADS'] = '8'
    env.pop('NIKON_GUI_SCENARIO', None)
    record = {'compile_argv': compile_command}

    def liveness():
        record['liveness'] = fresh_session(output, 'liveness', 'liveness', args, env)
        (output / 'RESULTS.json').write_text(json.dumps(record, indent=2) + '\n')
        if record['liveness']['returncode'] or record['liveness'].get('actor', {}).get('status') != 'PASS':
            raise RuntimeError('error liveness actor failed; inspect liveness/gui.log and RESULTS.json')

    def failures():
        for label, scenario, reopen in (('failing_open', 'failing_save', False), ('failing_open', 'failing_open', True),
                                        ('compare', 'compare', False)):
            record[scenario] = fresh_session(output, label, scenario, args, env, reopen)
            (output / 'RESULTS.json').write_text(json.dumps(record, indent=2) + '\n')
            if record[scenario]['returncode'] or record[scenario].get('actor', {}).get('status') != 'PASS':
                raise RuntimeError(f'{scenario} actor failed; inspect {label}/ and RESULTS.json')

    for flag, label, meaning in ((args.version9, 'version9', 'version-9 white balance: no-commit probe and '
                                  'live samples from both pipes match the reference at every stage'),
                                 (args.refused, 'refused', 'activation refused by a module that does not '
                                  'accept the camera; history and parameters unchanged')):
        if not flag:
            continue
        record[label] = fresh_session(output, label, label, args, env)
        (output / 'RESULTS.json').write_text(json.dumps(record, indent=2) + '\n')
        if record[label]['returncode'] or record[label].get('actor', {}).get('status') != 'PASS':
            raise RuntimeError(f'{label} actor failed; inspect {label}/gui.log and RESULTS.json')
        if args.version9:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import version9_files
            probe, live = version9_files.check_gui(record[label]['details'], args.nef)
            record[label].update(probe_reference=probe, live_reference=live)
            (output / 'RESULTS.json').write_text(json.dumps(record, indent=2) + '\n')
        print('PASS real GTK ' + meaning)
        return

    if args.liveness_only:
        liveness()
        print('PASS real GTK error liveness: edit, zoom, invalidation, nodes request, paused invalidation and '
              'status request during failing runs')
        return

    def instances():
        record['instances'] = fresh_session(output, 'instances', 'instances', args, env)
        (output / 'RESULTS.json').write_text(json.dumps(record, indent=2) + '\n')
        if record['instances']['returncode'] or record['instances'].get('actor', {}).get('status') != 'PASS':
            raise RuntimeError('color calibration instance actor failed; inspect instances/gui.log and RESULTS.json')

    if args.instances_only:
        instances()
        print('PASS real GTK color calibration instances: activation, undo and redo')
        return
    if args.failures_only:
        failures()
        print('PASS real GTK failing open and history compare: a failing edit rests on opening and recovers; '
              'a failing step renders once per view')
        return

    argv = [str(args.gui.resolve()), str(nef), '--library', str(output / 'library.db'),
            '--configdir', str(output / 'config'), '--cachedir', str(output / 'cache'),
            '--tmpdir', str(output / 'tmp'), '--disable-opencl', '--conf', 'write_sidecar_files=never',
            # the first-run welcome screen runs its own blocking loop that quit cannot end
            '--conf', 'ui/show_welcome_screen=FALSE']
    with (output / 'gui.log').open('wb') as log:
        result = subprocess.run(argv, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=args.timeout)
    record.update({'argv': argv, 'returncode': result.returncode})
    if actor_result.exists():
        record['actor'] = json.loads(actor_result.read_text())
    if result.returncode or record.get('actor', {}).get('status') != 'PASS':
        (output / 'RESULTS.json').write_text(json.dumps(record, indent=2) + '\n')
        raise RuntimeError('GTK actor failed or did not complete; inspect ACTOR_RESULT.json and gui.log')
    reload_result = output / 'ACTOR_RELOAD.json'
    reload_env = env.copy()
    reload_env['NIKON_GUI_RESULT'] = str(reload_result)
    reload_env['NIKON_GUI_RELOAD'] = '1'
    with (output / 'reload.log').open('wb') as log:
        reload_run = subprocess.run(argv, env=reload_env, stdout=log, stderr=subprocess.STDOUT,
                                    timeout=args.timeout)
    record['reload_returncode'] = reload_run.returncode
    if reload_result.exists():
        record['reload'] = json.loads(reload_result.read_text())
    downstream = actor_result.with_name(actor_result.name + '.downstream.json')
    if downstream.exists():
        record['downstream'] = json.loads(downstream.read_text())
    (output / 'RESULTS.json').write_text(json.dumps(record, indent=2) + '\n')
    if (reload_run.returncode or record.get('reload', {}).get('status') != 'PASS'
            or any(record['actor'][key] != record['reload'][key]
                   for key in ('colorin_params_sha256', 'wb_params_sha256', 'wb_enabled'))):
        raise RuntimeError('saved GTK history did not reload identically; inspect reload.log and RESULTS.json')
    if (record.get('downstream', {}).get('equal_runs', 0) < 1
            or record['downstream'].get('differing_runs') != 0):
        raise RuntimeError('downstream identity after activation not observed; inspect RESULTS.json')

    # The same steps with the original offline: turning Nikon on and every later
    # run then read the metadata from darktable's local copy.
    record['local_copy'] = fresh_session(output, 'local_copy', 'main', args, env, offline='copy')
    (output / 'RESULTS.json').write_text(json.dumps(record, indent=2) + '\n')
    if record['local_copy']['returncode'] or record['local_copy'].get('actor', {}).get('status') != 'PASS':
        raise RuntimeError('local copy actor failed; inspect local_copy/gui.log and RESULTS.json')
    copied = output / 'local_copy' / args.nef.name
    if copied.exists() or len(list((output / 'local_copy/cache').glob('img-*' + copied.suffix))) != 1:
        raise RuntimeError('the local copy session did not run without the original')

    # Contract v2 color calibration instances, in a fresh catalog of their own.
    instances()

    # Contract v2 error liveness, then the failing open and history compare,
    # each in a fresh catalog of its own.
    liveness()
    failures()
    print('PASS real GTK activation, pure-CAT disable with downstream identity, undo/redo, WB refresh, '
          'error recovery, history reload, the same on a local copy, color calibration instances, '
          'error liveness, failing open and history compare')


if __name__ == '__main__':
    main()
