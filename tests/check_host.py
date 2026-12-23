#!/usr/bin/env python3
"""Run isolated Linux darktable CLI boundary capture and terminal-failure probe.

Uses an external LD_PRELOAD hook only in the child process. It records actual
colorin float RGBA and incoming WB/ROI, and injects NaN into a copy for one call.
It also checks that a Lab input profile in Nikon mode stops with the terminal
error while Nikon off keeps stock's disabled colorin, that a Nikon-on record
saved with a newer parameter version loads with Nikon off, and that a private
pre-release Nikon record (1007, 1008) is dropped, leaving an earlier stock
colorin item in force. A photo whose original is offline must export from
darktable's local copy with the same pixels, and not at all without one. With --stock-original, Nikon off must equal a stock 5.8.0
colorin on the same input, for a new edit and for a migrated version-7 one. This
validates host observation and failure publication, not Nikon numerical accuracy
or GUI behavior. Inputs and every result live in a fresh test directory.
"""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import sqlite3
import subprocess
import sys

from buffers import remove_spent


class Introspection(ctypes.Structure):
    _fields_ = [('api_version', ctypes.c_int), ('params_version', ctypes.c_int),
                ('type_name', ctypes.c_char_p), ('size', ctypes.c_size_t),
                ('field', ctypes.c_void_p), ('self_size', ctypes.c_size_t),
                ('default_params', ctypes.c_size_t)]


STANDARD_MATRIX, LAB = 11, 6
LIN_REC709, LIN_REC2020 = 3, 4
PARAMS_VERSION = 1009
STOCK_VERSION = 8
# Bytes of stock's version-7 and version-8 records, which begin a 1009 one.
STOCK_V7_BYTES, STOCK_V8_BYTES = 1044, 1048


def emit_parameters(module, destination, input_type=STANDARD_MATRIX, nikon=1, work_type=LIN_REC2020):
    """Write a colorin parameter record of this build's layout (1009)."""
    library = ctypes.CDLL(str(module))
    info = library.get_introspection
    info.restype = ctypes.POINTER(Introspection)
    spec = info().contents
    if spec.params_version != PARAMS_VERSION or spec.size < 1 or spec.size > 65536:
        raise RuntimeError('not a supported Nikon colorin parameter layout')
    get_p = library.get_p
    get_p.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    get_p.restype = ctypes.c_void_p
    data = ctypes.create_string_buffer(spec.size)
    for field, value in [('type', input_type), ('type_work', work_type), ('normalize', 0),
                         ('blue_mapping', 0), ('output_rgb', 1), ('nikon_scene', nikon)]:
        address = get_p(data, field.encode())
        if not address or not ctypes.addressof(data) <= address <= ctypes.addressof(data) + spec.size - 4:
            raise RuntimeError('missing/out-of-range introspection field ' + field)
        ctypes.c_int.from_address(address).value = value
    offsets = [get_p(data, name) - ctypes.addressof(data) for name in (b'output_rgb', b'nikon_scene')]
    if offsets != [STOCK_V7_BYTES, STOCK_V8_BYTES] or spec.size != STOCK_V8_BYTES + 4:
        raise RuntimeError('unexpected 1009 layout: output_rgb and nikon_scene must end it')
    destination.write_bytes(data.raw)


def prerelease_record(params, version):
    """The private 1007 or 1008 Nikon-on record of a 1009 one: stock's version-7
    bytes, nikon_scene and, in 1008, the retired nikon_cms."""
    if version not in (1007, 1008):
        raise ValueError('not a pre-release Nikon version')
    on, adobe_rgb = (1).to_bytes(4, 'little'), (0).to_bytes(4, 'little')
    return params[:STOCK_V7_BYTES] + on + (adobe_rgb if version == 1008 else b'')


def compile_hook(build, output):
    database = json.loads((build / 'compile_commands.json').read_text())
    item = next((v for v in database if v['file'].endswith('introspection_colorin.c')), None)
    if item is None:
        raise RuntimeError('missing introspection_colorin compile command')
    argv = item.get('arguments') or shlex.split(item['command'])
    argv = argv[:argv.index('-o')]
    source = Path(__file__).resolve().with_name('capture_host.c')
    argv += ['-fvisibility=default', '-shared', '-fPIC', str(source), '-ldl', '-o', str(output)]
    subprocess.run(argv, cwd=item['directory'], check=True)
    return argv


def activate_history(db, params, version=PARAMS_VERSION):
    with sqlite3.connect(db) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute("select * from history where operation='colorin' order by num desc limit 1").fetchone()
        if row is None:
            row = connection.execute('select * from history order by num desc limit 1').fetchone()
            if row is None:
                raise RuntimeError('initial import produced no history; cannot create test fixture')
            values = dict(row)
            values.update(num=connection.execute('select coalesce(max(num),-1)+1 from history').fetchone()[0],
                          operation='colorin', module=version, enabled=1, op_params=params,
                          multi_name='', multi_name_hand_edited=0)
            columns = list(values)
            connection.execute('insert into history (' + ','.join(columns) + ') values ('
                               + ','.join('?' for _ in columns) + ')', [values[c] for c in columns])
        else:
            connection.execute("update history set module=?,enabled=1,op_params=? where operation='colorin'",
                               (version, params))
        connection.execute("update history set enabled=0 where operation='channelmixerrgb'")
        connection.execute('update images set history_end=(select max(num)+1 from history)')


def append_colorin(db, params, version):
    """Add one colorin item after all others, as a later edit does."""
    with sqlite3.connect(db) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute("select * from history where operation='colorin' order by num desc limit 1").fetchone()
        values = dict(row)
        values.update(num=connection.execute('select max(num)+1 from history').fetchone()[0],
                      module=version, enabled=1, op_params=params)
        columns = list(values)
        connection.execute('insert into history (' + ','.join(columns) + ') values ('
                           + ','.join('?' for _ in columns) + ')', [values[c] for c in columns])
        connection.execute('update images set history_end=(select max(num)+1 from history)')


# An untiled run's capture/ pair is left for compare_capture.py, which removes
# it when it passes, and for a later run's --reference-capture.
# Nothing reads these directories' buffers after the run, nor a tiled run's
# tiles, which only this run's comparisons use, nor the TIFFs or NEF copy.
RUN_ONLY_CAPTURES = ('injected', 'local_copy_capture', 'offline_capture', 'lab_capture', 'stock_lab_capture', 'future_capture', 'stock_capture',
                     'stock_v7_capture', 'prerelease_1007_capture', 'prerelease_1008_capture',
                     'prerelease_1007_after_stock_capture', 'prerelease_1008_after_stock_capture')


def spent_buffers(output, nef, tiled):
    """A passing run's image files that no later step reads."""
    captures = RUN_ONLY_CAPTURES + (('capture',) if tiled else ())
    return sorted([*output.glob('*.tif'), nef,
                   *(path for name in captures for path in (output / name).glob('*.f32'))])


def compare_capture(reference_capture, capture_dir, records):
    import numpy as np
    refdir = reference_capture.resolve()
    reference = json.loads((refdir / 'call_000000.json').read_text())
    if reference['tiled'] or reference['x'] != 0 or reference['y'] != 0:
        raise RuntimeError('reference is not an origin-aligned untiled capture')
    width, height = reference['width'], reference['height']
    if sum(r['width'] * r['height'] for r in records) != width * height:
        raise RuntimeError('tiles do not cover the reference area')
    for i, a in enumerate(records):
        if (a['x'] < 0 or a['y'] < 0 or a['x'] + a['width'] > width
                or a['y'] + a['height'] > height or a['scale'] != reference['scale']):
            raise RuntimeError('tile outside reference geometry')
        for b in records[:i]:
            if (a['x'] < b['x'] + b['width'] and b['x'] < a['x'] + a['width']
                    and a['y'] < b['y'] + b['height'] and b['y'] < a['y'] + a['height']):
                raise RuntimeError('tile overlap')
    mismatches = {'input': 0, 'output': 0}
    for kind in mismatches:
        full = np.memmap(refdir / ('call_000000_' + kind + '.f32'), dtype='<u4', mode='r',
                         shape=(height, width, 4))
        for tile in records:
            w, h = tile['width'], tile['height']
            small = np.memmap(capture_dir / ('call_%06d_%s.f32' % (tile['call'], kind)),
                              dtype='<u4', mode='r', shape=(h, w, 4))
            for offset in range(0, h, 128):
                n = min(128, h - offset)
                region = full[tile['y'] + offset:tile['y'] + offset + n, tile['x']:tile['x'] + w]
                mismatches[kind] += int(np.count_nonzero(small[offset:offset+n] != region))
    return {'reference_capture': str(refdir), 'bit_disagreements': mismatches,
            'coverage_pixels': width * height, 'bit_identical': not any(mismatches.values())}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--build', type=Path, required=True)
    p.add_argument('--module', type=Path, required=True)
    p.add_argument('--cli', type=Path, required=True)
    p.add_argument('--nef', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--full-resolution', action='store_true')
    p.add_argument('--tiles', action='store_true')
    p.add_argument('--benchmark', action='store_true', help='time one warm plus five full-callback repeats')
    p.add_argument('--stock-original', type=Path, help='compare Nikon-off output with a stock 5.8.0 colorin')
    p.add_argument('--same-input-tiles', action='store_true',
                   help='also allocate a full-frame test reference and compare same-input output')
    p.add_argument('--inject-call', type=int, default=0, help='zero-based observed colorin process call')
    p.add_argument('--reference-capture', type=Path, help='untiled capture directory to compare bitwise')
    p.add_argument('--timeout', type=int, default=600, help='maximum seconds per export')
    p.add_argument('--keep-buffers', action='store_true',
                   help='keep every image file; by default a passing run removes those no later step reads')
    p.add_argument('--emit-params', type=Path, help=argparse.SUPPRESS)
    p.add_argument('--emit-type', type=int, default=STANDARD_MATRIX, help=argparse.SUPPRESS)
    p.add_argument('--emit-nikon', type=int, default=1, help=argparse.SUPPRESS)
    p.add_argument('--emit-work', type=int, default=LIN_REC2020, help=argparse.SUPPRESS)
    args = p.parse_args()
    if args.emit_params:
        emit_parameters(args.module.resolve(), args.emit_params, args.emit_type, args.emit_nikon, args.emit_work)
        return
    if args.benchmark and (args.tiles or not args.full_resolution):
        p.error('--benchmark requires untiled --full-resolution')
    if args.same_input_tiles and not args.tiles:
        p.error('--same-input-tiles requires --tiles')
    build, cli, module = args.build.resolve(), args.cli.resolve(), args.module.resolve()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    for name in ('config', 'cache', 'tmp', 'capture') + RUN_ONLY_CAPTURES:
        (output / name).mkdir()
    nef = output / args.nef.name
    shutil.copyfile(args.nef, nef)
    hook = output / 'capture_host.so'
    compile_argv = compile_hook(build, hook)
    env = os.environ.copy()
    env['LD_LIBRARY_PATH'] = str(build / 'bin') + (':' + env['LD_LIBRARY_PATH'] if env.get('LD_LIBRARY_PATH') else '')
    def emit(path, input_type=STANDARD_MATRIX, nikon=1, work_type=LIN_REC2020):
        subprocess.run([sys.executable, __file__, '--build', str(build), '--module', str(module),
                        '--cli', str(cli), '--nef', str(nef), '--output', str(output),
                        '--emit-params', str(path), '--emit-type', str(input_type),
                        '--emit-nikon', str(nikon), '--emit-work', str(work_type)], env=env, check=True)
    params_path = output / 'colorin-1009.bin'
    emit(params_path)
    common = [str(cli), str(nef), '--width', '0' if args.full_resolution else '256',
              '--height', '0' if args.full_resolution else '256', '--hq', 'false',
              '--apply-custom-presets', 'false', '--core', '--library', str(output / 'library.db'),
              '--configdir', str(output / 'config'), '--cachedir', str(output / 'cache'),
              '--tmpdir', str(output / 'tmp'), '--disable-opencl', '--conf', 'write_sidecar_files=never']
    if args.tiles:
        common += ['--conf', 'resourcelevel=small', '--conf', 'resource_small=128 4 64 400']
    commands = []
    def run(name, capture=None, inject=None, offline=None):
        target = output / (name + '.tif')
        argv = common[:2] + [str(target)] + common[2:]
        child = env.copy()
        if capture:
            child['LD_PRELOAD'] = str(hook)
            child['NIKON_HOST_CAPTURE_DIR'] = str(output / capture)
            if args.stock_original and name in ('stock', 'stock_v7', 'stock_lab'):
                child['NIKON_HOST_ORIGINAL_COLORIN'] = str(args.stock_original.resolve())
            if args.benchmark and name == 'nikon':
                child['NIKON_HOST_BENCHMARK'] = '1'
            if args.tiles:
                child['NIKON_HOST_FORCE_TILES'] = '1'
                if args.same_input_tiles:
                    child['NIKON_HOST_SAME_INPUT'] = '1'
        if inject is not None:
            child['NIKON_HOST_INJECT_CALL'] = str(inject)
        if offline is not None:
            child['NIKON_HOST_OFFLINE'] = offline
        with (output / (name + '.log')).open('wb') as log:
            result = subprocess.run(argv, env=child, stdout=log, stderr=subprocess.STDOUT, timeout=args.timeout)
        commands.append({'case': name, 'argv': argv, 'returncode': result.returncode})
        return result.returncode, target
    status, path = run('stock', 'stock_capture' if args.stock_original else None)
    if status or not path.exists():
        raise RuntimeError('stock setup export failed; inspect stock.log')
    # Nikon off: a new edit, whose colorin gives working RGB, and a version-7
    # item, which stock migrates to the earlier Lab output.
    stock_comparison = None
    if args.stock_original:
        shutil.copyfile(output / 'library.db', output / 'library-stock.db')
        stock_comparison = {'original_sha256':
                            hashlib.file_digest(args.stock_original.open('rb'), 'sha256').hexdigest()}
        for name, output_rgb in (('stock', 1), ('stock_v7', 0)):
            if name == 'stock_v7':
                activate_history(output / 'library.db', params_path.read_bytes()[:STOCK_V7_BYTES], version=7)
                status, path = run(name, name + '_capture')
                if status or not path.exists():
                    raise RuntimeError('version-7 colorin item did not export; inspect stock_v7.log')
            result = json.loads((output / (name + '_capture') / 'stock_off_comparison.json').read_text())
            if result['bit_disagreements'] or result['stopped'] or not result['components']:
                raise RuntimeError(name + ': Nikon-off output differs from stock on identical input')
            if result['output_rgb'] != output_rgb:
                raise RuntimeError(f'{name}: colorin committed output_rgb {result["output_rgb"]}, not {output_rgb}')
            stock_comparison[name] = result
        shutil.copyfile(output / 'library-stock.db', output / 'library.db')
    activate_history(output / 'library.db', params_path.read_bytes())
    status, path = run('nikon', 'capture')
    captures = sorted((output / 'capture').glob('call_*.json'))
    if status or not path.exists() or not captures:
        raise RuntimeError('Nikon export or boundary capture failed; inspect nikon.log')
    records = [json.loads(path.read_text()) for path in captures]
    if args.tiles and not any(record['tiled'] for record in records):
        raise RuntimeError('requested tiling was not observed')
    benchmark = None
    if args.benchmark:
        benchmark = json.loads((output / 'capture' / 'benchmark.json').read_text())
        if len(benchmark['seconds']) != 5 or not benchmark['last_matches_initial_bits'] or benchmark['stopped']:
            raise RuntimeError('benchmark callback or repeat identity failed')
        commits = output / 'capture' / 'commit_times.jsonl'
        benchmark['commit_seconds'] = [json.loads(line)['seconds'] for line in commits.read_text().splitlines()]
        if not benchmark['commit_seconds']:
            raise RuntimeError('no Nikon commit timing captured')
    same_input = None
    if args.same_input_tiles:
        same_input = json.loads((output / 'capture' / 'same_input_comparison.json').read_text())
        if same_input['bit_disagreements'] or same_input['stopped']:
            raise RuntimeError('same-input tiled and untiled output mismatch')
    comparison = (compare_capture(args.reference_capture, output / 'capture', records)
                  if args.reference_capture else None)
    if comparison and not comparison['bit_identical']:
        (output / 'BITWISE_COMPARISON.json').write_text(json.dumps(comparison, indent=2) + '\n')
        raise RuntimeError('tile vs untiled buffers differ; inspect BITWISE_COMPARISON.json')
    # The original goes offline after the import. With darktable's local copy
    # the metadata, like the raw pixels, come from the copy; without one there
    # is nothing to export.
    moved = nef.with_name(nef.name + '.offline')
    status, path = run('offline', 'offline_capture', offline='none')
    if not moved.exists() or nef.exists():
        raise RuntimeError('the offline case did not take the original away')
    moved.rename(nef)
    if path.exists():
        raise RuntimeError('a photo without original and local copy was exported')
    status, path = run('local_copy', 'local_copy_capture', offline='copy')
    if not moved.exists() or nef.exists() or len(list((output / 'cache').glob('img-*' + nef.suffix))) != 1:
        raise RuntimeError('the local copy case did not leave only the copy')
    moved.rename(nef)
    copies = [json.loads(path_.read_text()) for path_ in sorted((output / 'local_copy_capture').glob('call_*.json'))]
    if status or not path.exists() or not copies or any(c['stopped'] or c['nikon_scene'] != 1 for c in copies):
        raise RuntimeError('a photo with a local copy but no original did not export; inspect local_copy.log')
    # A tiled run's calls can come in another order.
    buffers = {name: sorted((path_.name[-10:], hashlib.file_digest(path_.open('rb'), 'sha256').hexdigest())
                            for path_ in (output / name).glob('call_*_*put.f32'))
               for name in ('capture', 'local_copy_capture')}
    if not buffers['capture'] or buffers['capture'] != buffers['local_copy_capture']:
        raise RuntimeError('the local copy gives other pixels than the original')
    local_copy = {'colorin_calls': len(copies), 'buffers_equal_to_original': len(buffers['capture']),
                  'without_copy_output_written': False}
    status, failed_output = run('failure', 'injected', args.inject_call)
    failures = [json.loads(path.read_text()) for path in sorted((output / 'injected').glob('call_*.json'))]
    if not any(record['injected'] and record['terminal_error'] for record in failures):
        raise RuntimeError('requested fault was not observed as terminal shutdown')
    if failed_output.exists():
        raise RuntimeError('failed export published an output file')
    # A Lab input profile in Nikon mode reaches the terminal error. With Nikon
    # off it stays stock: colorin converts it to working RGB in a new edit, and
    # is disabled in an earlier edit, whose output is Lab already.
    lab_params = output / 'colorin-1009-lab.bin'
    emit(lab_params, LAB, 1)
    activate_history(output / 'library.db', lab_params.read_bytes())
    status, lab_output = run('nikon_lab', 'lab_capture')
    lab_records = [json.loads(path.read_text()) for path in sorted((output / 'lab_capture').glob('call_*.json'))]
    if not lab_records or not all(record['terminal_error'] for record in lab_records):
        raise RuntimeError('Nikon-mode Lab profile did not stop with the terminal error')
    if lab_output.exists():
        raise RuntimeError('Nikon-mode Lab profile published an output file')
    stock_lab_params = output / 'colorin-1009-lab-off.bin'
    emit(stock_lab_params, LAB, 0)
    stock_lab_calls = {}
    for name, version, size in (('stock_lab', PARAMS_VERSION, None), ('stock_lab_v7', 7, STOCK_V7_BYTES)):
        activate_history(output / 'library.db', stock_lab_params.read_bytes()[:size], version=version)
        status, path = run(name, name + '_capture')
        calls = [json.loads(path_.read_text()) for path_ in sorted((output / (name + '_capture')).glob('call_*.json'))]
        if status or not path.exists() or any(c['nikon_scene'] or c['stopped'] for c in calls):
            raise RuntimeError(name + ': the Nikon-off Lab profile did not export')
        stock_lab_calls[name] = len(calls)
    if not stock_lab_calls['stock_lab'] or stock_lab_calls['stock_lab_v7']:
        raise RuntimeError(f'Nikon-off Lab profile no longer follows stock: colorin calls {stock_lab_calls}')
    if args.stock_original:
        result = json.loads((output / 'stock_lab_capture' / 'stock_off_comparison.json').read_text())
        if result['bit_disagreements'] or result['stopped'] or not result['components'] or result['output_rgb'] != 1:
            raise RuntimeError('Nikon-off Lab profile differs from stock on identical input')
        stock_comparison['stock_lab'] = result
    profile_states = {'nikon_lab': {'colorin_calls': len(lab_records), 'terminal_shutdown': True,
                                    'output_written': False},
                      **{name: {'colorin_calls': n, 'output_written': True} for name, n in stock_lab_calls.items()}}
    # A Nikon-on record saved with a version newer than this build's: darktable's
    # history loader keeps the item with the module's default parameters (Nikon
    # off) without asking the module.
    activate_history(output / 'library.db', params_path.read_bytes(), version=PARAMS_VERSION + 1)
    status, future_output = run('future_version', 'future_capture')
    future_records = [json.loads(path.read_text())
                      for path in sorted((output / 'future_capture').glob('call_*.json'))]
    future_log = (output / 'future_version.log').read_text(encoding='utf-8', errors='replace')
    if status or not future_output.exists() or not future_records:
        raise RuntimeError('newer-version colorin record did not export with colorin running')
    if any(record.get('nikon_scene') != 0 or record['stopped'] for record in future_records):
        raise RuntimeError('newer-version colorin record did not load with Nikon off')
    if 'version mismatch' in future_log:
        raise RuntimeError('newer-version colorin record was dropped, not loaded with defaults')
    future_version = {'history_version': PARAMS_VERSION + 1, 'colorin_calls': len(future_records),
                      'nikon_scene': 0, 'item_dropped': False, 'output_written': True}
    # A private pre-release Nikon record: the module refuses to migrate it and
    # the host drops the item. Alone, colorin runs at its defaults; after a
    # stock item, that one stays in force (its working profile tells them apart).
    stock_item = output / 'colorin-1009-rec709.bin'
    emit(stock_item, nikon=0, work_type=LIN_REC709)
    prerelease = {}
    for version in (1007, 1008):
        record_bytes = prerelease_record(params_path.read_bytes(), version)
        for after_stock in (False, True):
            name = f'prerelease_{version}' + ('_after_stock' if after_stock else '')
            if after_stock:
                activate_history(output / 'library.db', stock_item.read_bytes()[:STOCK_V8_BYTES], version=STOCK_VERSION)
                append_colorin(output / 'library.db', record_bytes, version)
            else:
                activate_history(output / 'library.db', record_bytes, version=version)
            status, path = run(name, name + '_capture')
            calls = [json.loads(path_.read_text()) for path_ in sorted((output / (name + '_capture')).glob('call_*.json'))]
            log = (output / (name + '.log')).read_text(encoding='utf-8', errors='replace')
            if status or not path.exists() or not calls:
                raise RuntimeError(f'{name}: the export did not run colorin; inspect {name}.log')
            if f"module `colorin' version mismatch: history is {version}, darktable is {PARAMS_VERSION}" not in log:
                raise RuntimeError(f'{name}: the host did not refuse the record')
            work = LIN_REC709 if after_stock else LIN_REC2020
            if any(c['nikon_scene'] != 0 or c['stopped'] or c['work_profile'] != work for c in calls):
                raise RuntimeError(f'{name}: colorin did not run with Nikon off and working profile {work}')
            prerelease[name] = {'item_dropped': True, 'colorin_calls': len(calls), 'nikon_scene': 0,
                                'work_profile': work, 'output_written': True}
    report = {'case': 'headless boundary and failure probe', 'compile_argv': compile_argv,
              'profile_states': profile_states, 'future_version': future_version, 'prerelease_records': prerelease,
              'local_copy': local_copy,
              'omp_num_threads': env.get('OMP_NUM_THREADS'), 'logical_cpus': os.cpu_count(),
              'commands': commands, 'nef_sha256': hashlib.file_digest(nef.open('rb'), 'sha256').hexdigest(),
              'captures': records, 'fault_captures': failures, 'untiled_comparison': comparison,
              'same_input_comparison': same_input, 'benchmark': benchmark, 'stock_comparison': stock_comparison,
              'test_forced_tiling_factor': 3 if args.tiles else None,
              'limitations': ['no comparison with the reference (compare_capture.py)', 'no GUI or undo coverage', 'no GPU enabled run',
                              'tiling factor 3 is a test-only override' if args.tiles else 'no forced tiling']}
    (output / 'RESULTS.json').write_text(json.dumps(report, indent=2) + '\n')
    print('PASS actual colorin boundary observed; injected failure and Nikon-mode Lab profile did not publish export;'
          ' a newer-version record loads with Nikon off; 1007 and 1008 records are dropped;'
          ' an offline photo exports from its local copy'
          + ('; Nikon off equals stock 5.8.0' if stock_comparison else ''))
    if not args.keep_buffers:
        remove_spent(spent_buffers(output, nef, args.tiles))


if __name__ == '__main__':
    main()
