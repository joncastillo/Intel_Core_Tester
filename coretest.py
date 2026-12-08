r"""Per-core CPU stability tester for Windows, with crash-safe logging and resume.

A session runs two phases:
  1. parallel  - one pinned worker per logical processor, all at once (heat and power stress)
  2. per-core  - one physical core at a time, round-robin (lets the busy core boost to its maximum)

Every run is appended to a JSON-lines log and fsync'd, and the session state is rewritten
atomically after each step. After a blue screen, `resume` finds the run that was in progress,
asks the Windows event log whether a bugcheck happened, attributes it to that core, and continues.

Usage:
  python coretest.py                      run the test, or continue an unfinished one; that is all
                                          most people need (it resumes by itself after a crash and
                                          compares with your previous test automatically)
Other commands:
  python coretest.py run [options]        the same, with options (see run --help)
  python coretest.py resume [--session]   continue the latest unfinished session
  python coretest.py status [--session]   show progress
  python coretest.py report [--session] [--compare OTHER]
  python coretest.py support [--session]  write intel-support-report.txt for a warranty claim
  python coretest.py autoresume on|off    resume automatically at logon (Startup folder, no admin)
  python coretest.py list                 list sessions

Workloads:
  builtin  (default) self-contained, needs nothing installed: hashing, compression, big-integer
           and floating point maths, plus a compiler stage (Python's own parser and compiler on a
           generated program, which is then run). Every run must give the same answer; any run
           whose result differs from the majority is a silent computation error.
  cmd      advanced: your own command via --cmd, for example a compiler run you know crashes.
           {out} in the command is replaced by --out, and that file is hashed after each run:
             python coretest.py --workload cmd --cwd C:\src --out test.o
               --cmd "C:\full\path\to\gcc.exe -O2 -c big_file.c -o {out}"

Windows only. Supports up to 64 logical processors (processor group 0).
"""
from __future__ import annotations

import argparse
import collections
import ctypes
import hashlib
import json
import lzma
import math
import os
import re
import statistics
import subprocess
import sys
import textwrap
import time
import zlib
from pathlib import Path

VERSION = '1.2'
REPO_URL = 'https://github.com/joncastillo/Intel_Core_Tester'
BASE_DIR = Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'cpu-coretest'
SESSIONS_DIR = BASE_DIR / 'sessions'
STARTUP_FILE = (Path(os.environ.get('APPDATA', Path.home())) / 'Microsoft' / 'Windows' / 'Start Menu' /
                'Programs' / 'Startup' / 'cpu-coretest-resume.cmd')
ERROR_STATUSES = ('crash', 'wrong', 'timeout', 'bsod')
EMPTY_SHA256 = 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'
MAX_BSOD_PER_TARGET = 2
MAX_BSOD_PER_SESSION = 3
BUILTIN_SEED = 20261208
BUILTIN_REV = 2  # bump when the built-in job changes, so reports only compare like with like

# Approximate maximum P-core turbo ratio (favoured cores) for Intel desktop parts.
MAX_TURBO = {
    '14900KS': 62, '14900K': 60, '14900KF': 60, '14900F': 58, '14900': 58,
    '13900KS': 60, '13900K': 58, '13900KF': 58, '13900F': 56, '13900': 56,
    '14700K': 56, '14700KF': 56, '14700F': 54, '14700': 54,
    '13700K': 54, '13700KF': 54, '13700F': 52, '13700': 52,
    '14600K': 53, '14600KF': 53, '13600K': 51, '13600KF': 51,
}


# --------------------------------------------------------------------------- durable I/O

def fsync_append(path: Path, record: dict) -> None:
    """Append one JSON line and force it to disk so it survives a bugcheck."""
    with open(path, 'a', encoding='utf-8') as stream:
        stream.write(json.dumps(record, separators=(',', ':')) + '\n')
        stream.flush()
        os.fsync(stream.fileno())


def atomic_write_json(path: Path, data: dict) -> None:
    tmp = path.with_suffix(path.suffix + '.tmp')
    with open(tmp, 'w', encoding='utf-8') as stream:
        json.dump(data, stream, indent=1)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, path)


def read_jsonl(path: Path) -> list[dict]:
    records = []
    if not path.exists():
        return records
    with open(path, encoding='utf-8', errors='replace') as stream:
        for line in stream:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                pass  # a torn final line after a power loss
    return records


# --------------------------------------------------------------------------- Windows helpers

def cpu_topology() -> list[dict]:
    """One entry per physical core: kind P/E, Windows core index, logical processors."""
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    length = ctypes.c_ulong(0)
    kernel32.GetSystemCpuSetInformation(None, 0, ctypes.byref(length), None, 0)
    buffer = ctypes.create_string_buffer(length.value)
    if not kernel32.GetSystemCpuSetInformation(buffer, length, ctypes.byref(length), None, 0):
        raise OSError(ctypes.get_last_error(), 'GetSystemCpuSetInformation failed')
    raw = buffer.raw
    entries, offset = [], 0
    while offset < length.value:
        size = int.from_bytes(raw[offset:offset + 4], 'little')
        group = int.from_bytes(raw[offset + 12:offset + 14], 'little')
        entries.append({'group': group, 'lp': raw[offset + 14], 'core': raw[offset + 15],
                        'efficiency': raw[offset + 18]})
        offset += size
    if any(e['group'] for e in entries):
        raise SystemExit('More than one processor group (over 64 logical processors) is not supported.')
    top = max(e['efficiency'] for e in entries)
    hybrid = top != min(e['efficiency'] for e in entries)
    cores = collections.OrderedDict()
    for e in sorted(entries, key=lambda x: x['lp']):
        cores.setdefault(e['core'], {'core': e['core'], 'lps': [], 'efficiency': e['efficiency']})['lps'].append(e['lp'])
    result, p_index, e_index = [], 0, 0
    for core in cores.values():
        kind = 'P' if (not hybrid or core['efficiency'] == top) else 'E'
        index = p_index if kind == 'P' else e_index
        if kind == 'P':
            p_index += 1
        else:
            e_index += 1
        result.append({'name': f'{kind}{index}', 'kind': kind, 'index': index, 'win_core': core['core'],
                       'lps': core['lps'], 'mask': sum(1 << lp for lp in core['lps'])})
    return result


def set_affinity(mask: int) -> None:
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.SetProcessAffinityMask.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    if not kernel32.SetProcessAffinityMask(kernel32.GetCurrentProcess(), mask):
        raise OSError(ctypes.get_last_error(), f'SetProcessAffinityMask({mask:#x}) failed')


def powershell_json(script: str, timeout: int = 60):
    try:
        out = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', script],
                             capture_output=True, text=True, timeout=timeout)
        text = out.stdout.strip()
        return json.loads(text) if text else None
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return None


def microcode_revision() -> int | None:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'HARDWARE\DESCRIPTION\System\CentralProcessor\0') as key:
            value, _ = winreg.QueryValueEx(key, 'Update Revision')
        raw = int.from_bytes(bytes(value), 'little')
        return raw >> 32 if len(value) >= 8 and raw >> 32 else raw & 0xffffffff
    except OSError:
        return None


def system_info() -> dict:
    info = powershell_json(
        "$c=Get-CimInstance Win32_Processor|Select-Object -First 1;$b=Get-CimInstance Win32_BIOS;"
        "$m=Get-CimInstance Win32_BaseBoard;$r=@(Get-CimInstance Win32_PhysicalMemory);"
        "$o=Get-CimInstance Win32_OperatingSystem;"
        "$k=@(Get-WinEvent -FilterHashtable @{LogName='System';ProviderName='Microsoft-Windows-WER-SystemErrorReporting';"
        "Id=1001;StartTime=(Get-Date).AddDays(-14)} -ErrorAction SilentlyContinue).Count;"
        "[pscustomobject]@{cpu=$c.Name.Trim();board=($m.Manufacturer+' '+$m.Product);bios=$b.SMBIOSBIOSVersion;"
        "ram_mts=@($r|ForEach-Object{$_.ConfiguredClockSpeed});ram_gb=[int](($r|Measure-Object Capacity -Sum).Sum/1GB);"
        "os=($o.Caption+' build '+$o.BuildNumber);base_mhz=[int]$c.MaxClockSpeed;bugchecks_14d=$k}|ConvertTo-Json -Compress") or {}
    info['microcode'] = microcode_revision()
    info['python'] = sys.version.split()[0]
    return info


def bugchecks_since(epoch: float) -> list[dict]:
    """Bugchecks and unclean resets recorded by Windows since the given time."""
    script = (
        f"$s=[DateTimeOffset]::FromUnixTimeSeconds({int(epoch) - 5}).LocalDateTime;"
        "$e=@(Get-WinEvent -FilterHashtable @{LogName='System';StartTime=$s} -ErrorAction SilentlyContinue|"
        "Where-Object{($_.ProviderName -eq 'Microsoft-Windows-WER-SystemErrorReporting' -and $_.Id -eq 1001) -or "
        "($_.ProviderName -eq 'Microsoft-Windows-Kernel-Power' -and $_.Id -eq 41)});"
        "ConvertTo-Json -Compress -InputObject @($e|ForEach-Object{$x=[xml]$_.ToXml();$d=@{};"
        "foreach($n in $x.Event.EventData.Data){$d[$n.Name]=$n.'#text'};"
        "[pscustomobject]@{time=([DateTimeOffset]$_.TimeCreated).ToUnixTimeSeconds();id=$_.Id;"
        "code=$(if($_.Id -eq 1001){if($_.Message -match 'bugcheck was: (0x[0-9a-fA-F]+)'){$Matches[1]}}else{$d['BugcheckCode']});"
        "power_button=$(if($_.Id -eq 41){$d['PowerButtonTimestamp']})}})")
    result = powershell_json(script)
    return result if isinstance(result, list) else []


def recent_bugchecks(since: float) -> list[dict]:
    """Blue screens Windows recorded since the given time: [{'time': epoch, 'code': '0x...'}]."""
    script = (
        f"$s=[DateTimeOffset]::FromUnixTimeSeconds({int(since)}).LocalDateTime;"
        "ConvertTo-Json -Compress -InputObject @(Get-WinEvent -FilterHashtable @{LogName='System';"
        "ProviderName='Microsoft-Windows-WER-SystemErrorReporting';Id=1001;StartTime=$s} -ErrorAction SilentlyContinue|"
        "ForEach-Object{[pscustomobject]@{time=([DateTimeOffset]$_.TimeCreated).ToUnixTimeSeconds();"
        "code=$(if($_.Message -match 'bugcheck was: (0x[0-9a-fA-F]+)'){$Matches[1]})}})")
    result = powershell_json(script)
    return result if isinstance(result, list) else []


def classify_interruption(events: list[dict]) -> tuple[str, str]:
    """Turn Windows events after an interrupted run into a status and a short detail."""
    for e in events:
        if e.get('id') == 1001 and e.get('code'):
            return 'bsod', f"bugcheck {e['code']}"
    for e in events:
        if e.get('id') == 41:
            code = str(e.get('code') or '0')
            if code not in ('0', '0x0'):
                return 'bsod', f'bugcheck {int(code):#x}' if code.isdigit() else f'bugcheck {code}'
            if str(e.get('power_button') or '0') not in ('0', ''):
                return 'interrupted', 'power button pressed'
            return 'reset', 'unclean restart without a bugcheck (hang, reset or power loss)'
    return 'interrupted', 'stopped without a crash (closed or shut down normally)'


# --------------------------------------------------------------------------- workloads

def builtin_workload(seed: int, scale: int) -> str:
    """Deterministic CPU work. Returns a digest that must be identical on every healthy core."""
    digest = hashlib.sha256()
    blocks = [hashlib.sha256(seed.to_bytes(8, 'little') + i.to_bytes(8, 'little')).digest() for i in range(4096 * scale)]
    random_part = b''.join(blocks)
    text_part = b''.join(b'%d:%s;' % (i * 2654435761 % 1000003, blocks[i % len(blocks)][:6].hex().encode())
                         for i in range(20000 * scale))
    for part in (random_part, text_part):
        packed = zlib.compress(part, 6)
        if zlib.decompress(packed) != part:
            raise RuntimeError('zlib round-trip mismatch')
        digest.update(packed)
    packed = lzma.compress(text_part[:len(text_part) // 2], preset=1)
    if lzma.decompress(packed) != text_part[:len(text_part) // 2]:
        raise RuntimeError('lzma round-trip mismatch')
    digest.update(packed)
    modulus = (1 << 2203) - 1  # a Mersenne prime
    for k in range(6 * scale):
        digest.update(pow(3 + k, (1 << 1500) + seed + k, modulus).to_bytes(276, 'little'))
    total = math.fsum(math.sin(i * 0.001) * math.sqrt(i + 1.0) for i in range(60000 * scale))
    digest.update(repr(total).encode())
    acc = seed
    for i in range(200000 * scale):
        acc = (acc * 6364136223846793005 + i) & 0xFFFFFFFFFFFFFFFF
        acc ^= acc >> 29
    digest.update(acc.to_bytes(8, 'little'))
    compiler_stage(seed, scale, digest)
    return digest.hexdigest()


def generated_program(seed: int, functions: int) -> str:
    """Deterministic Python source with lots of branches, loops, calls and data structures."""
    rng, out = seed, []
    for i in range(functions):
        rng = (rng * 6364136223846793005 + 1442695040888963407) & 0xFFFFFFFFFFFFFFFF
        a, b, c = rng % 97 + 3, (rng >> 8) % 89 + 5, (rng >> 16) % 7 + 2
        out.append(
            f"def f{i}(x, y):\n"
            f"    acc, seen, text = {a}, {{}}, []\n"
            f"    for k in range({c} + x % {b}):\n"
            f"        if k % 3 == 0:\n"
            f"            acc = (acc * {a} + k) % 1000003\n"
            f"        elif k % 3 == 1 and acc > {b}:\n"
            f"            acc ^= (y << (k % 7)) & 0xFFFF\n"
            f"        else:\n"
            f"            seen[k % {c}] = seen.get(k % {c}, 0) + acc\n"
            f"        text.append('%x' % (acc & 0xFFF))\n"
            f"    vals = sorted(v * {c} - k for k, v in seen.items())\n"
            f"    return acc + sum(vals[:{c}]) + len(''.join(text))"
            + (f" + f{i - 1}(acc % 13, x)\n" if i % 4 else "\n"))
    return '\n'.join(out)


def compiler_stage(seed: int, scale: int, digest) -> None:
    """Python's own parser and compiler (branchy, pointer-heavy C, like a C compiler), then run the result."""
    import ast
    functions = 150 * scale
    source = generated_program(seed, functions)
    tree = ast.parse(source)
    digest.update(hashlib.sha256(ast.dump(tree).encode()).digest())
    code = compile(tree, '<coretest>', 'exec')
    stack = [code]
    while stack:  # bytecode of every function; no sets in the source, so this is stable across runs
        item = stack.pop()
        digest.update(item.co_code)
        stack.extend(c for c in item.co_consts if hasattr(c, 'co_code'))
    namespace: dict = {}
    exec(code, namespace)
    for i in range(functions):
        digest.update(str(namespace[f'f{i}'](i * 7 + seed % 101, i)).encode())


def run_once(config: dict, timeout: float) -> dict:
    """Run one workload instance in a child process (it inherits the caller's affinity)."""
    started = time.perf_counter()
    out_path = None
    if config['workload'] == 'builtin':
        argv = [sys.executable, '-I', str(Path(__file__).resolve()), '_builtin',
                '--seed', str(BUILTIN_SEED), '--scale', str(config['scale'])]
        cwd = None
    else:
        cwd = config.get('cwd') or None
        if config.get('out'):
            out_path = Path(cwd or '.') / config['out']
            out_path.unlink(missing_ok=True)
        argv = config['cmd'].replace('{out}', config.get('out') or '')
    try:
        proc = subprocess.run(argv, cwd=cwd, capture_output=True, timeout=timeout)
    except OSError as exc:
        return {'status': 'crash', 'dur': round(time.perf_counter() - started, 3), 'detail': f'could not start: {exc}'}
    except subprocess.TimeoutExpired:
        return {'status': 'timeout', 'dur': round(time.perf_counter() - started, 3), 'detail': f'no result after {timeout}s'}
    duration = round(time.perf_counter() - started, 3)
    stderr = proc.stderr.decode('utf-8', 'replace').strip()
    if proc.returncode != 0:
        first = next((line for line in stderr.splitlines() if line.strip()), '')
        return {'status': 'crash', 'dur': duration, 'rc': proc.returncode, 'detail': first[:200]}
    if config['workload'] == 'builtin':
        result_hash = proc.stdout.decode('ascii', 'replace').strip()[:64]
        if not result_hash:
            return {'status': 'nooutput', 'dur': duration, 'detail': 'finished without printing a result'}
    elif out_path is not None:
        if not out_path.exists() or out_path.stat().st_size == 0:
            return {'status': 'nooutput', 'dur': duration, 'detail': 'finished without writing its output file'}
        result_hash = hashlib.sha256(out_path.read_bytes()).hexdigest()
    else:
        result_hash = hashlib.sha256(proc.stdout).hexdigest()
    status = 'ok'
    if config.get('expect') and not result_hash.startswith(config['expect'].lower()):
        status = 'wrong'
    return {'status': status, 'dur': duration, 'hash': result_hash}


# --------------------------------------------------------------------------- sessions

def session_paths(session_dir: Path) -> dict:
    return {'state': session_dir / 'state.json', 'events': session_dir / 'events.jsonl',
            'report': session_dir / 'report.txt', 'report_json': session_dir / 'report.json'}


def all_sessions() -> list[Path]:
    if not SESSIONS_DIR.exists():
        return []
    return sorted((p for p in SESSIONS_DIR.iterdir() if (p / 'state.json').exists()), key=lambda p: p.name)


def load_state(session_dir: Path) -> dict:
    with open(session_paths(session_dir)['state'], encoding='utf-8') as stream:
        return json.load(stream)


def save_state(session_dir: Path, state: dict) -> None:
    state['updated'] = time.time()
    atomic_write_json(session_paths(session_dir)['state'], state)


def pick_session(name: str | None, unfinished: bool = False) -> Path:
    sessions = all_sessions()
    if name:
        path = Path(name) if Path(name).is_dir() else SESSIONS_DIR / name
        if not (path / 'state.json').exists():
            raise SystemExit(f'No session named {name}')
        return path
    if unfinished:
        sessions = [s for s in sessions if load_state(s)['phase'] != 'done']
    if not sessions:
        raise SystemExit('No unfinished session.' if unfinished else 'No sessions yet. Start one with: coretest.py run')
    return sessions[-1]


def log_event(session_dir: Path, record: dict) -> None:
    record.setdefault('t', round(time.time(), 3))
    fsync_append(session_paths(session_dir)['events'], record)


def worker_log(session_dir: Path, lp: int) -> Path:
    return session_dir / f'parallel-lp{lp:02d}.jsonl'


def all_run_events(session_dir: Path) -> list[dict]:
    events = read_jsonl(session_paths(session_dir)['events'])
    for path in sorted(session_dir.glob('parallel-lp*.jsonl')):
        events.extend(read_jsonl(path))
    return events


def dangling_starts(events: list[dict]) -> list[dict]:
    """Run starts that never got a result: the work in progress when the machine went down."""
    finished = {e['run'] for e in events if e.get('ev') == 'result'}
    return [e for e in events if e.get('ev') == 'start' and e['run'] not in finished]


def recover(session_dir: Path, state: dict, lookup=bugchecks_since) -> list[dict]:
    """Close runs interrupted by a crash or shutdown and attribute them. Returns the closures."""
    events = all_run_events(session_dir)
    open_runs = dangling_starts(events)
    if not open_runs:
        return []
    since = max(e['t'] for e in events)
    status, detail = classify_interruption(lookup(since))
    closures = []
    for start in open_runs:
        # In the parallel phase every core was busy, so a crash cannot be pinned on one of them.
        run_status = status if start['phase'] == 'percore' else ('bsod-unattributed' if status == 'bsod' else status)
        record = {'ev': 'result', 'run': start['run'], 'phase': start['phase'], 'target': start['target'],
                  'status': run_status, 'detail': detail, 'recovered': True, 't': round(time.time(), 3)}
        path = worker_log(session_dir, start['lp']) if start['phase'] == 'parallel' else session_paths(session_dir)['events']
        fsync_append(path, record)
        closures.append(record)
    log_event(session_dir, {'ev': 'recovered', 'status': status, 'detail': detail,
                            'targets': sorted({c['target'] for c in closures})})
    if status == 'bsod':
        state['bsod_count'] = state.get('bsod_count', 0) + 1
        for c in closures:
            if c['phase'] == 'percore':
                counts = state.setdefault('bsod_by_target', {})
                counts[c['target']] = counts.get(c['target'], 0) + 1
    save_state(session_dir, state)
    return closures


# --------------------------------------------------------------------------- phases

def run_parallel_phase(session_dir: Path, state: dict) -> None:
    phase = state['parallel']
    remaining = phase['seconds'] - phase.get('done_seconds', 0)
    if remaining <= 1:
        return
    lps = [lp for core in state['topology'] for lp in core['lps']]
    print(f'[parallel] {len(lps)} workers, one per logical processor, {remaining / 60:.1f} min remaining')
    log_event(session_dir, {'ev': 'phase', 'phase': 'parallel', 'action': 'start', 'remaining': remaining})
    script = str(Path(__file__).resolve())
    workers = [subprocess.Popen([sys.executable, '-I', script, '_worker', '--session', str(session_dir),
                                 '--lp', str(lp), '--seconds', str(remaining)],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for lp in lps]
    base, started, last_print = phase.get('done_seconds', 0), time.time(), 0.0
    try:
        while any(w.poll() is None for w in workers):
            time.sleep(5)
            phase['done_seconds'] = min(phase['seconds'], base + (time.time() - started))
            save_state(session_dir, state)
            if time.time() - last_print >= 60:
                last_print = time.time()
                counts = collections.Counter(e['status'] for e in all_run_events(session_dir)
                                             if e.get('ev') == 'result' and e['phase'] == 'parallel')
                print(f"[parallel] {phase['done_seconds'] / 60:5.1f}/{phase['seconds'] / 60:.0f} min  "
                      f"ok={counts['ok']} errors={sum(counts[s] for s in ERROR_STATUSES)}")
    except KeyboardInterrupt:
        for w in workers:
            w.terminate()
        raise
    phase['done_seconds'] = phase['seconds']
    save_state(session_dir, state)
    log_event(session_dir, {'ev': 'phase', 'phase': 'parallel', 'action': 'end'})


def worker_main(args) -> None:
    session_dir = Path(args.session)
    state = load_state(session_dir)
    set_affinity(1 << args.lp)
    target = next(c['name'] for c in state['topology'] if args.lp in c['lps'])
    log = worker_log(session_dir, args.lp)
    deadline = time.time() + args.seconds
    count = sum(1 for e in read_jsonl(log) if e.get('ev') == 'start')
    while time.time() < deadline:
        count += 1
        run_id = f'par-{args.lp}-{count}'
        fsync_append(log, {'ev': 'start', 'run': run_id, 'phase': 'parallel', 'target': target, 'lp': args.lp,
                           't': round(time.time(), 3)})
        result = run_once(state['config'], state['config']['timeout'])
        fsync_append(log, {'ev': 'result', 'run': run_id, 'phase': 'parallel', 'target': target, 'lp': args.lp,
                           't': round(time.time(), 3), **result})


def run_percore_phase(session_dir: Path, state: dict) -> None:
    phase = state['percore']
    targets = [c for c in state['topology'] if c['kind'] == 'P' or not state['config']['pcores_only']]
    skip = {t for t, n in state.get('bsod_by_target', {}).items() if n >= MAX_BSOD_PER_TARGET}
    print(f"[per-core] {len(targets)} cores x {phase['rounds']} rounds, resuming at round {phase['round']}, "
          f"core #{phase['index']}" + (f"; skipping after repeated blue screens: {', '.join(sorted(skip))}" if skip else ''))
    log_event(session_dir, {'ev': 'phase', 'phase': 'percore', 'action': 'start', 'round': phase['round']})
    all_mask = sum(c['mask'] for c in state['topology'])
    errors = collections.Counter()
    try:
        while phase['round'] <= phase['rounds']:
            while phase['index'] < len(targets):
                core = targets[phase['index']]
                if core['name'] not in skip:
                    run_id = f"pc-{phase['round']}-{core['name']}"
                    log_event(session_dir, {'ev': 'start', 'run': run_id, 'phase': 'percore', 'target': core['name'],
                                            'lp': core['lps'][0], 'round': phase['round']})
                    set_affinity(core['mask'])
                    result = run_once(state['config'], state['config']['timeout'])
                    set_affinity(all_mask)
                    log_event(session_dir, {'ev': 'result', 'run': run_id, 'phase': 'percore',
                                            'target': core['name'], 'round': phase['round'], **result})
                    if result['status'] != 'ok':
                        errors[core['name']] += 1
                        print(f"[per-core] round {phase['round']} {core['name']}: {result['status'].upper()} "
                              f"{result.get('detail', '')}")
                phase['index'] += 1
                save_state(session_dir, state)
            if phase['round'] % 10 == 0 or phase['round'] == phase['rounds']:
                summary = ', '.join(f'{k}={v}' for k, v in sorted(errors.items())) or 'none'
                print(f"[per-core] round {phase['round']}/{phase['rounds']} done; errors so far: {summary}")
            phase['round'] += 1
            phase['index'] = 0
            save_state(session_dir, state)
    finally:
        set_affinity(all_mask)
    log_event(session_dir, {'ev': 'phase', 'phase': 'percore', 'action': 'end'})


def drive(session_dir: Path) -> None:
    state = load_state(session_dir)
    closures = recover(session_dir, state)
    if closures:
        status = closures[0]['status']
        print(f"Recovered {len(closures)} interrupted run(s): {closures[0]['detail']}")
        if state['phase'] == 'percore':
            print(f"  core under test at the time: {', '.join(sorted({c['target'] for c in closures}))}")
        if status.startswith('bsod') and state.get('bsod_count', 0) >= MAX_BSOD_PER_SESSION:
            print(f"Stopping: {state['bsod_count']} blue screens in this session. Reporting what was collected.")
            state['phase'] = 'done'
            state['stopped_reason'] = 'too many blue screens'
            save_state(session_dir, state)
    try:
        if state['phase'] == 'parallel':
            if state['parallel']['seconds'] > 0:
                run_parallel_phase(session_dir, state)
            state['phase'] = 'percore'
            save_state(session_dir, state)
        if state['phase'] == 'percore':
            if state['percore']['rounds'] > 0:
                run_percore_phase(session_dir, state)
            state['phase'] = 'done'
            save_state(session_dir, state)
    except KeyboardInterrupt:
        print('\nPaused. Continue later with: python coretest.py resume')
        return
    print()
    print(write_report(session_dir))
    if STARTUP_FILE.exists() and str(session_dir) in STARTUP_FILE.read_text(errors='replace'):
        STARTUP_FILE.unlink()
        print('Automatic resume removed (session finished).')


# --------------------------------------------------------------------------- analysis

def measure_top_clocks(topology: list[dict], base_mhz: int) -> dict:
    """Top clock of each P-core and each E-core cluster under a one-core load, read from Windows' counters.

    This shows the limits the BIOS actually applies (a per-core cap, an all-core cap), which Windows cannot
    read as settings. Uses PDH '% Processor Performance' x the base clock.
    """
    from ctypes import byref, c_double, c_ulong, c_void_p, windll, Structure

    class Value(Structure):
        _fields_ = [('status', c_ulong), ('value', c_double)]

    pdh = windll.pdh
    targets = [c for c in topology if c['kind'] == 'P' or c['index'] % 4 == 0]
    everything = sum(c['mask'] for c in topology)
    busy = 'import time\nt = time.time() + 2.2\nwhile time.time() < t: sum(i * i for i in range(2000))'
    clocks = {}
    for core in targets:
        query, counter = c_void_p(), c_void_p()
        if pdh.PdhOpenQueryW(None, 0, byref(query)):
            return clocks
        path = f"\\Processor Information(0,{core['lps'][0]})\\% Processor Performance"
        try:
            if pdh.PdhAddEnglishCounterW(query, path, 0, byref(counter)):
                continue
            set_affinity(1 << core['lps'][0])
            child = subprocess.Popen([sys.executable, '-I', '-c', busy])
            set_affinity(everything)
            time.sleep(0.7)
            pdh.PdhCollectQueryData(query)
            time.sleep(1.2)
            pdh.PdhCollectQueryData(query)
            value = Value()
            if not pdh.PdhGetFormattedCounterValue(counter, 0x200, None, byref(value)):  # PDH_FMT_DOUBLE
                name = core['name'] if core['kind'] == 'P' else f"E{core['index']}-E{core['index'] + 3}"
                clocks[name] = int(round(value.value / 100 * base_mhz, -2))
            child.wait()
        finally:
            pdh.PdhCloseQuery(query)
    return clocks


def power_plan_max_state() -> int | None:
    """'Maximum processor state' of the active Windows power plan (plugged in), in percent."""
    try:
        out = subprocess.run(['powercfg', '/query', 'SCHEME_CURRENT', 'SUB_PROCESSOR', 'PROCTHROTTLEMAX'],
                             capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r'AC Power Setting Index:\s*0x([0-9a-fA-F]+)', out)
    return int(match.group(1), 16) if match else None


def limits_seen(info: dict) -> list[str]:
    """Plain sentences about the speed limits in effect, from what was measured at the start of the test."""
    clocks = info.get('clocks') or {}
    if not clocks:
        return ['Not measured in this test (tests from version 1.2 on measure each core\'s top speed).']
    p = {n: v for n, v in clocks.items() if n.startswith('P')}
    e = {n: v for n, v in clocks.items() if n.startswith('E')}
    out = []
    if p:
        if max(p.values()) - min(p.values()) <= 100:
            out.append(f'All {len(p)} P-cores reach {max(p.values()) / 1000:.1f} GHz under a one-core load.')
        else:
            out.append('P-core top speeds under a one-core load: '
                       + ', '.join(f'{n} {v / 1000:.1f}' for n, v in p.items()) + ' GHz.')
        top, typical = max(p.values()), statistics.median(p.values())
        held = [n for n, v in p.items() if v <= typical - 150]  # favoured cores boosting higher are normal
        max_ratio = MAX_TURBO.get(cpu_model(info) or '')
        if held:
            out.append(f"{', '.join(held)} {'is' if len(held) == 1 else 'are'} held below the other P-cores: "
                       'a per-core cap from the BIOS is in effect.')
        elif max_ratio and top < max_ratio * 100 - 250:
            out.append(f'That is below the stock top speed of up to {max_ratio / 10:.1f} GHz for this CPU, on every '
                       'P-core: a BIOS limit is applying to all P-cores, not just one.')
        elif max_ratio:
            out.append('That matches stock speeds for this CPU: no P-core cap is in effect.')
    if e:
        out.append('E-core clusters reach ' + ', '.join(f'{n} {v / 1000:.1f}' for n, v in e.items()) + ' GHz.')
    if info.get('plan_max_state') is not None and info['plan_max_state'] < 100:
        out.append(f"The Windows power plan limits the CPU to {info['plan_max_state']}% (Maximum processor state).")
    out.append('Power and voltage limits are BIOS settings Windows cannot read, so they are not shown.')
    return out


def spread_errors(per: dict) -> bool:
    """Errors on many cores with none standing out: points at memory or shared parts, not one core."""
    return not per['flagged'] and per['errors'] >= 5 and sum(1 for r in per['rows'].values() if r['errors']) > 2


def binomial_tail(k: int, n: int, p: float) -> float:
    """P(X >= k) for X ~ Binomial(n, p)."""
    if k <= 0:
        return 1.0
    if p <= 0:
        return 0.0
    return min(1.0, sum(math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(k, n + 1)))


def analyze(events: list[dict], topology: list[dict]) -> dict:
    results = [e for e in events if e.get('ev') == 'result']
    for e in results:  # sessions from before 'nooutput' existed recorded an empty file's hash as a result
        if e.get('status') == 'ok' and e.get('hash') in (EMPTY_SHA256, 'missing-output'):
            e['status'] = 'nooutput'
    good_hashes = collections.Counter(e['hash'] for e in results if e.get('status') == 'ok' and e.get('hash'))
    reference = None
    if good_hashes:
        top, count = good_hashes.most_common(1)[0]
        if count > sum(good_hashes.values()) / 2:
            reference = top
    for e in results:  # silent errors: finished normally but produced a different answer
        if e.get('status') == 'ok' and reference and e.get('hash') and e['hash'] != reference:
            e['status'] = 'wrong'
            e['detail'] = f"result {e['hash'][:12]} differs from majority {reference[:12]}"
    names = [c['name'] for c in topology]
    kinds = {c['name']: c['kind'] for c in topology}
    phases = {}
    for phase in ('parallel', 'percore'):
        rows = {}
        for name in names:
            mine = [e for e in results if e['phase'] == phase and e['target'] == name]
            statuses = collections.Counter(e['status'] for e in mine)
            durations = [e['dur'] for e in mine if e.get('status') == 'ok' and e.get('dur')]
            rows[name] = {'kind': kinds[name], 'runs': len(mine), 'ok': statuses['ok'],
                          'errors': sum(statuses[s] for s in ERROR_STATUSES),
                          **{s: statuses[s] for s in ERROR_STATUSES + ('reset', 'interrupted', 'bsod-unattributed', 'nooutput')},
                          'median_dur': statistics.median(durations) if durations else None,
                          'details': [e.get('detail', '') for e in mine if e['status'] in ERROR_STATUSES][:5]}
        for kind in ('P', 'E'):
            medians = [r['median_dur'] for r in rows.values() if r['kind'] == kind and r['median_dur']]
            class_median = statistics.median(medians) if medians else None
            for r in rows.values():
                if r['kind'] == kind and r['median_dur'] and class_median:
                    r['rel_speed'] = round(class_median / r['median_dur'], 3)
        total_runs = sum(r['runs'] for r in rows.values())
        total_errors = sum(r['errors'] for r in rows.values())
        flagged = []
        for name, r in rows.items():
            if r['errors'] < 2 or not r['runs']:
                continue
            other_runs = total_runs - r['runs']
            other_errors = total_errors - r['errors']
            baseline = max(other_errors, 0.5) / max(other_runs, 1)  # never assume a perfect rest
            r['p_value'] = binomial_tail(r['errors'], r['runs'], baseline)
            if r['p_value'] < 0.01:
                flagged.append(name)
        phases[phase] = {'rows': rows, 'runs': total_runs, 'errors': total_errors,
                         'unattributed_bsod': sum(r['bsod-unattributed'] for r in rows.values()),
                         'resets': sum(r['reset'] for r in rows.values()),
                         'flagged': sorted(flagged, key=lambda n: -rows[n]['errors'])}
    return {'reference': reference, 'phases': phases}


def cpu_model(info: dict) -> str | None:
    match = re.search(r'i[3579]-(\d{4,5}[A-Z]{0,2})', info.get('cpu', ''))
    return match.group(1) if match else None


def is_raptor_lake(info: dict) -> bool:
    model = cpu_model(info) or ''
    return bool(re.match(r'1[34]\d{3}', model))


def recommendations(analysis: dict, info: dict, topology: list[dict]) -> list[str]:
    """What to do, in order. Each item is one paragraph; a line break starts an indented sub-step."""
    par, per = analysis['phases']['parallel'], analysis['phases']['percore']
    model = cpu_model(info)
    max_ratio = MAX_TURBO.get(model or '')
    raptor = is_raptor_lake(info)
    advice = []
    flagged = per['flagged']
    p_flagged = [n for n in flagged if n.startswith('P')]
    e_flagged = [n for n in flagged if n.startswith('E')]
    errors_any = par['errors'] + per['errors'] + par['unattributed_bsod']
    if errors_any == 0 and par['resets'] + per['resets'] == 0:
        advice.append('No errors, so nothing to change. If Windows still crashes, run a longer test: '
                      'python coretest.py --rounds 200')
    if spread_errors(per):
        advice.append(f"Errors were spread over many cores ({per['errors']} in all) and no core stands out. That "
                      'points to something they share, not one bad core, so capping or disabling cores will not '
                      'help. Turn XMP off, test the memory with Memtest86+, and lower the ring (cache) ratio by 2 '
                      'or 3.')
    elif 0 < per['errors'] and not flagged:
        advice.append(f"Nothing to change yet. {per['errors']} stray error(s) are too few to blame a core. To be "
                      'sure, run a longer test: python coretest.py --rounds 200 --pcores-only')
    if len(flagged) > 2:
        advice.append(f"{len(flagged)} cores failed. That points to something they share, not one bad core, so "
                      'capping or disabling cores will not help. Turn XMP off, test the memory with Memtest86+, and '
                      'lower the ring (cache) ratio by 2 or 3.')
    for name in (p_flagged if len(flagged) <= 2 else []):
        core = next(c for c in topology if c['name'] == name)
        i = core['index']
        cap = f'{max_ratio - 5} ({(max_ratio - 5) / 10:.1f} GHz)' if max_ratio else '5 steps (500 MHz) below its maximum'
        cap2 = f'{max_ratio - 7}' if max_ratio else '7 steps below its maximum'
        expect = f'{(max_ratio - 5) / max_ratio * 100:.0f}%' if max_ratio else 'about 91%'
        if 'ASUS' in (info.get('board') or '').upper():
            step1 = (f"In the BIOS, Ai Tweaker: leave Performance Core Ratio on Auto. Under Specific Performance "
                     f"Core, set Performance Core{i} Specific Ratio Limit to {cap} and leave its Specific Voltage "
                     'on Auto. Leave every other core on Auto.')
            step3 = (f'Still failing: disable it in Advanced > CPU Configuration > Per P-Core Control '
                     f'(Performance Core{i} = Disabled).')
        else:
            step1 = (f'In the BIOS, set a per-core ratio limit for P-core {i} to {cap}. Leave its voltage and every '
                     'other core on Auto.')
            step3 = f'Still failing: disable P-core {i} in the BIOS (often called Per P-Core Control).'
        advice.append(
            f'Slow down {name}, then run this test again after each step:\n'
            f'a) {step1}\n'
            f'b) Still failing: lower it to {cap2}.\n'
            f'c) {step3}\n'
            f"Check the cap landed on {name}: in the next report its speed should be about {expect} and the "
            'other cores about 100%. If every core slowed down, the limit was set for all cores, not just this one.')
    for name in (e_flagged if len(flagged) <= 2 else []):
        core = next(c for c in topology if c['name'] == name)
        advice.append(f"Slow down the E-core cluster {name} belongs to (cluster {core['index'] // 4}): lower the "
                      'E-core ratio by 2 or 3, or disable that cluster in Advanced > CPU Configuration.')
    if par['errors'] and not per['errors']:
        advice.append('Errors happened only with all cores busy. Suspect power or heat: use the Intel Default '
                      'Settings power profile, check the CPU stays under about 95 C, and lower the all-core ratio '
                      'by 1 or 2.')
    if par['unattributed_bsod']:
        advice.append('Windows blue-screened while all cores were busy, so no single core can be blamed. Treat it '
                      'like the power and heat case above.')
    if par['resets'] + per['resets']:
        advice.append('The PC restarted without a blue screen during the test (a freeze, reset or power cut). If '
                      'you did not cause it, treat it as a crash.')
    if flagged and raptor:
        microcode = info.get('microcode')
        ok = isinstance(microcode, int) and microcode >= 0x12B
        mc = f'{microcode:#x}' if isinstance(microcode, int) else 'unknown'
        advice.append(
            ('Voltage: your BIOS has Intel\'s voltage fix (microcode ' + mc + ', 0x12B or newer is needed). '
             if ok else f'Voltage: update the BIOS. Microcode {mc} lacks Intel\'s voltage fix (0x12B or newer). ')
            + 'Do NOT undervolt while errors continue: a worn core needs more voltage, not less. Lowering its '
              'ratio is the safe way to lower its voltage.')
        advice.append('Warranty: Intel covers this failure for 5 years. Slowing a core down is a workaround and the '
                      'wear can continue, so consider a replacement. intel-support-report.txt in the same folder '
                      'is ready to send.')
    if errors_any and any((m or 0) > 5600 for m in info.get('ram_mts') or []):
        advice.append(f"Memory runs at {max(info['ram_mts'])} MT/s (XMP), above Intel's 5600. If errors continue, "
                      're-test with XMP off to rule the memory out.')
    return advice


def _wrap_item(number: int, text: str) -> list[str]:
    lines = []
    for j, part in enumerate(text.split('\n')):
        if j == 0:
            lines += textwrap.wrap(part, 78, initial_indent=f'{number}. ', subsequent_indent='   ')
        else:
            lines += textwrap.wrap(part, 78, initial_indent='   ', subsequent_indent='      ')
    return lines


def _failures(r: dict) -> str:
    words = {'crash': 'crashed', 'wrong': 'wrong answer', 'timeout': 'hung', 'bsod': 'blue screen'}
    return ', '.join(f'{r[s]} {words[s]}' for s in ERROR_STATUSES if r[s])


def verdict(analysis: dict, state: dict, compare: dict | None) -> list[str]:
    """Plain-language summary: what was found, and what changed since the previous test."""
    par, per = analysis['phases']['parallel'], analysis['phases']['percore']
    flagged = per['flagged']
    out = []
    if per['runs']:
        tested = [n for n, r in per['rows'].items() if r['runs']]
        if len(flagged) > 2:
            out.append(f"ERRORS ON MANY CORES ({', '.join(flagged)}). That points to memory or something the cores "
                       'share, not one bad core.')
        elif flagged:
            for name in flagged:
                r = per['rows'][name]
                same = [n for n in tested if n not in flagged and per['rows'][n]['kind'] == r['kind']]
                o_runs = sum(per['rows'][n]['runs'] for n in same)
                o_err = sum(per['rows'][n]['errors'] for n in same)
                out.append(f"FAILING CORE: {name}. It failed {r['errors']} of {r['runs']} runs "
                           f"({r['errors'] / r['runs'] * 100:.0f}%), while the other {len(same)} "
                           f"{r['kind']}-cores failed {o_err} of {o_runs}.")
        elif spread_errors(per):
            out.append(f"ERRORS SPREAD OVER MANY CORES ({per['errors']} in all), with no core standing out. That "
                       'points to memory or something the cores share, not one bad core.')
        elif per['errors']:
            stray = ', '.join(f"{n} {r['errors']} of {r['runs']}" for n, r in per['rows'].items() if r['errors'])
            out.append(f"NO FAILING CORE FOUND. There were {per['errors']} stray error(s) ({stray}), too few to "
                       'point at a core.')
        else:
            out.append(f"NO PROBLEMS FOUND. All {len(tested)} cores passed all {per['runs']} one-core runs.")
    if par['runs']:
        if par['errors'] or par['unattributed_bsod']:
            out.append(f"With all cores busy: {par['errors']} error(s)"
                       + (f" and {par['unattributed_bsod']} blue screen(s)" if par['unattributed_bsod'] else '')
                       + f" in {par['runs']} runs.")
        else:
            out.append(f"With all cores busy: no errors in {par['runs']} runs.")
    glitches = [(n, r['nooutput']) for p in (par, per) for n, r in p['rows'].items() if r.get('nooutput')]
    if glitches:
        out.append(f"{sum(c for _, c in glitches)} run(s) finished without output ("
                   + ', '.join(n for n, _ in glitches) + '). That is a file or system hiccup, not a CPU error, '
                   'so it is not counted.')
    if state.get('stopped_reason'):
        out.append(f"The test stopped early: {state['stopped_reason']}.")
    if compare and per['runs'] and compare['phases']['percore']['runs']:
        old_rows = compare['phases']['percore']['rows']
        changed = [n for n, r in per['rows'].items()
                   if r['runs'] and old_rows.get(n, {}).get('runs') and (r['errors'] or old_rows[n]['errors'])]
        for n in changed:
            o, r = old_rows[n], per['rows'][n]
            out.append(f"Since your previous test: {n} went from {o['errors']} failed of {o['runs']} to "
                       f"{r['errors']} of {r['runs']}.")
        speeds = {n: old_rows[n]['median_dur'] / r['median_dur'] for n, r in per['rows'].items()
                  if r.get('median_dur') and old_rows.get(n, {}).get('median_dur') and r['kind'] == 'P'}
        if len(speeds) >= 2:
            values = sorted(speeds.values())
            middle = statistics.median(values)
            slow = [n for n, v in speeds.items() if v < middle - 0.03]
            if slow:
                out.append(f"Since your previous test, {', '.join(slow)} slowed down compared with the other "
                           'P-cores, so a BIOS cap is on that core.')
            elif middle < 0.97:
                out.append(f'Since your previous test, every P-core is about {(1 - middle) * 100:.0f}% slower, so '
                           'a BIOS limit is applying to all of them, not just one.')
    return out


def format_report(session_dir: Path, state: dict, analysis: dict, info: dict, compare: dict | None = None,
                  compare_name: str | None = None) -> str:
    ram = [m for m in info.get('ram_mts') or [] if m]
    lines = ['CPU CORE TEST REPORT', '===================='] + textwrap.wrap(
        f"Session {session_dir.name}: {info.get('cpu', '?')}, {info.get('board', '?')}, BIOS "
        f"{info.get('bios', '?')}, memory at {max(ram) if ram else '?'} MT/s.", 78)
    if compare_name:
        lines.append(f'Compared with your previous test, session {compare_name}.')
    lines += ['', 'RESULT', '------']
    for sentence in verdict(analysis, state, compare):
        lines += textwrap.wrap(sentence, 78) + ['']
    lines += ['SPEED LIMITS IN EFFECT', '----------------------']
    for sentence in limits_seen(info):
        lines += textwrap.wrap(sentence, 78)
    lines += ['', 'WHAT TO DO', '----------']
    for i, item in enumerate(recommendations(analysis, info, state['topology']), 1):
        lines += _wrap_item(i, item) + ['']
    lines += ['DETAILS', '-------']
    titles = {'parallel': 'All cores at once', 'percore': 'One core at a time'}
    for phase in ('parallel', 'percore'):
        p = analysis['phases'][phase]
        if not p['runs']:
            lines += [f'{titles[phase]}: skipped.', '']
            continue
        lines.append(f"{titles[phase]}: {p['runs']} runs, {p['errors']} failed.")
        before = compare['phases'][phase]['rows'] if compare else {}
        lines.append(f"  {'core':<6}{'runs':>6}{'failed':>8}{'speed':>8}  "
                     + ('before  ' if before else '') + 'notes')
        for name, r in p['rows'].items():
            if not r['runs']:
                continue
            speed = f"{r['rel_speed'] * 100:.0f}%" if r.get('rel_speed') else '-'
            old = before.get(name)
            was = f"{old['errors']}/{old['runs']}" if old and old['runs'] else '-'
            notes = ' '.join(x for x in (('FAILING' if name in p['flagged'] else ''), _failures(r),
                                         (f"{r['nooutput']} no output" if r.get('nooutput') else '')) if x)
            lines.append((f"  {name:<6}{r['runs']:>6}{r['errors']:>8}{speed:>8}  "
                          + (f'{was:<8}' if before else '') + notes).rstrip())
            for detail in list(dict.fromkeys(d for d in r['details'] if d))[:2]:
                lines.append(f'          {detail[:66]}')
        lines.append('')
    lines += textwrap.wrap('Key: failed = runs that crashed, hung, gave a wrong answer or blue-screened. speed = how '
                           'fast the core ran compared with the other cores of its type (100% is typical; a core '
                           'slowed in the BIOS shows less).' + (' before = failed/runs in the previous test.'
                                                                if compare else ''), 78)
    return '\n'.join(lines)


def _stamp(epoch: float | None) -> str:
    return time.strftime('%Y-%m-%d %H:%M', time.localtime(epoch)) if epoch else '?'


def _para(text: str, indent: str = '') -> list[str]:
    return textwrap.wrap(text, 78, initial_indent=indent, subsequent_indent=indent) or ['']


def format_support_report(session_dir: Path, state: dict, analysis: dict, info: dict, events: list[dict],
                          bugchecks: list[dict]) -> str:
    """A plain-text summary for an Intel support / warranty request: facts and test results, no tuning advice."""
    per, par = analysis['phases']['percore'], analysis['phases']['parallel']
    config = state['config']
    results = [e for e in events if e.get('ev') == 'result']
    times = [e['t'] for e in events if e.get('t')]
    start, end = state.get('created'), max(times) if times else None
    microcode = info.get('microcode')
    mc = f'{microcode:#x}' if isinstance(microcode, int) else 'unknown'
    ram = [m for m in info.get('ram_mts') or [] if m]
    flagged = per['flagged']
    tested = [n for n, r in per['rows'].items() if r['runs']]

    out = ['PROCESSOR FAILURE REPORT FOR INTEL SUPPORT', '=' * 42, '']
    out += _para(f'Generated {_stamp(time.time())} by Intel_Core_Tester {VERSION} ({REPO_URL}), an open-source '
                 'per-core stability tester. Not affiliated with Intel. Session ' + session_dir.name + '.')
    out += ['', 'SUMMARY', '-------']
    if flagged:
        names = ', '.join(flagged)
        count = 'one core' if len(flagged) == 1 else 'two cores'
        out += _para(f"The processor fails repeatably on {count} ({names}) when it runs a "
                     'single-threaded load at full boost clock. The other cores pass the same test with the same '
                     'settings. This matches the 13th/14th Gen "Vmin Shift Instability" degradation described by '
                     'Intel.' if len(flagged) <= 2 else
                     f'The processor fails on {len(flagged)} cores ({names}) under single-core load.')
    elif per['errors'] + par['errors']:
        out += _para(f"The processor produced {per['errors'] + par['errors']} errors, but no single core stands out "
                     'statistically.')
    else:
        out += _para('This test found no errors. The report is included for reference only.')

    out += ['', 'CUSTOMER DETAILS (fill in)', '--------------------------',
            'Name:', 'Country:', 'Processor batch number (FPO):', 'Processor serial number (ATPO):',
            'Purchase date and seller:', 'Bought as (boxed / tray / in a prebuilt system):']
    out += _para('The FPO and ATPO numbers are on the box label; the FPO batch number is also printed on the '
                 "processor's heat spreader.")

    out += ['', 'SYSTEM', '------',
            f"Processor:    {info.get('cpu', '?')}",
            f"Motherboard:  {info.get('board', '?')}",
            f"BIOS:         {info.get('bios', '?')}",
            f"Microcode:    {mc}" + (' (includes Intel 0x12B voltage fix)' if isinstance(microcode, int)
                                     and microcode >= 0x12B else ''),
            f"Memory:       {info.get('ram_gb', '?')} GB at {max(ram) if ram else '?'} MT/s",
            f"OS:           {info.get('os', '?')}",
            f"Blue screens: {info.get('bugchecks_14d', '?')} in the 14 days before testing"]
    out += ['', 'SPEED LIMITS IN EFFECT', '----------------------']
    for sentence in limits_seen(info):
        out += _para(sentence)

    out += ['', 'TESTS PERFORMED', '---------------',
            f'Test period: {_stamp(start)} to {_stamp(end)}.']
    if config['workload'] == 'builtin':
        work = ('a built-in deterministic workload (SHA-256 hashing, zlib and LZMA compression with round-trip '
                'checks, large-integer modular arithmetic, floating point sums and 64-bit integer mixing). Every '
                'run must produce exactly the same SHA-256 result on a healthy core.')
    else:
        work = (f"the command `{config['cmd']}`. Every run must finish and produce the same output on a healthy "
                'core.')
    out += _para(f'Workload: {work} Each run is a separate process. A run counts as an error if it crashes, '
                 f"hangs for more than {config['timeout']:.0f} s, gives a different result, or the PC blue-screens "
                 'during it.')
    p_runs = par['runs']
    out += ['']
    out += _para(f"1. All cores at once: one copy per logical processor, each locked to its own processor, for "
                 f"{state['parallel'].get('done_seconds', 0) / 60:.0f} minutes. {p_runs} runs, {par['errors']} "
                 'errors.' if p_runs else '1. All cores at once: not run in this session.')
    rounds = max([e.get('round', 0) for e in results if e['phase'] == 'percore'] or [0])
    out += _para(f"2. One core at a time: the workload locked to a single physical core (both threads of a "
                 f"P-core, or one E-core), moving through {len(tested)} cores in turn, {rounds} rounds. "
                 f"{per['runs']} runs, {per['errors']} errors." if per['runs'] else
                 '2. One core at a time: not run in this session.')

    out += ['', 'RESULTS: ONE CORE AT A TIME', '---------------------------']
    if per['runs']:
        out.append(f"{'core':<6}{'runs':>6}{'errors':>8}{'rate':>8}  error types")
        for name in tested:
            r = per['rows'][name]
            kinds = ', '.join(f'{r[s]} {s}' for s in ERROR_STATUSES if r[s]) or '-'
            mark = '  <-- FAILING' if name in flagged else ''
            out.append(f"{name:<6}{r['runs']:>6}{r['errors']:>8}{r['errors'] / r['runs'] * 100:>7.1f}%  {kinds}{mark}")
        for name in flagged:
            r = per['rows'][name]
            core = next(c for c in state['topology'] if c['name'] == name)
            same = [n for n in tested if n not in flagged and per['rows'][n]['kind'] == r['kind']]
            o_runs = sum(per['rows'][n]['runs'] for n in same)
            o_err = sum(per['rows'][n]['errors'] for n in same)
            out += ['']
            out += _para(f"{name} (Windows logical processors {', '.join(map(str, core['lps']))}) failed "
                         f"{r['errors']} of {r['runs']} runs ({r['errors'] / r['runs'] * 100:.1f}%). The other "
                         f"{len(same)} {r['kind']}-cores failed {o_err} of {o_runs} runs together. The chance of a "
                         f"healthy core failing this often by luck is p = {r['p_value']:.1e}.")
            for detail in list(dict.fromkeys(r['details']))[:3]:
                if detail:
                    out += _para(f'- {detail}', '  ')
    else:
        out.append('(not run)')
    if par['runs']:
        out += ['', 'RESULTS: ALL CORES AT ONCE', '--------------------------']
        out += _para(f"{par['runs']} runs, {par['errors']} errors"
                     + (f", {par['unattributed_bsod']} blue screen(s) while every core was busy"
                        if par['unattributed_bsod'] else '') + '.')

    out += ['', 'BLUE SCREENS', '------------']
    during = [e for e in results if e['status'] in ('bsod', 'bsod-unattributed')]
    for e in during:
        out.append(f"During the test, {_stamp(e.get('t'))}: {e.get('detail', '')} while testing {e['target']}"
                   if e['status'] == 'bsod' else
                   f"During the test, {_stamp(e.get('t'))}: {e.get('detail', '')} (all cores busy)")
    if bugchecks:
        out.append('Recorded by Windows (30 days before the test until now):')
        for b in sorted(bugchecks, key=lambda b: b.get('time') or 0):
            out.append(f"  {_stamp(b.get('time'))}  bugcheck {b.get('code') or '?'}")
    if not during and not bugchecks:
        out.append('None recorded.')

    out += ['', 'TROUBLESHOOTING DONE', '--------------------']
    if isinstance(microcode, int):
        out.append(f"[{'x' if microcode >= 0x12B else ' '}] Microcode 0x12B or newer installed (detected {mc})")
    if ram:
        out.append(f"[{'x' if max(ram) <= 5600 else ' '}] Memory at or below Intel's 5600 MT/s spec, XMP off "
                   f"(detected {max(ram)} MT/s)")
    out += ['[ ] BIOS updated to the latest version', '[ ] Intel Default Settings power profile in the BIOS',
            '[ ] No CPU overclock or undervolt', '[ ] Other:']

    out += ['', 'NOTES', '-----']
    out += _para('Full per-run logs (start time, core, result, duration and error output for every run) are kept '
                 f'in the session folder and can be provided on request. Tool and method: {REPO_URL}')
    return '\n'.join(out)


def write_support_report(session_dir: Path, lookup=recent_bugchecks) -> tuple[str, Path]:
    state = load_state(session_dir)
    events = all_run_events(session_dir)
    analysis = analyze(events, state['topology'])
    info = state.get('system', {})
    since = (state.get('created') or time.time()) - 30 * 86400
    text = format_support_report(session_dir, state, analysis, info, events, lookup(since))
    path = session_dir / 'intel-support-report.txt'
    path.write_text(text.encode('ascii', 'replace').decode('ascii') + '\n', encoding='ascii')
    return text, path


def previous_session(session_dir: Path) -> Path | None:
    """The latest finished session before this one that ran the same job, for an automatic before/after."""
    def job(state: dict) -> tuple:
        c = state['config']
        return c['workload'], c.get('cmd'), c.get('scale'), c.get('builtin_rev')
    current = job(load_state(session_dir))
    earlier = [s for s in all_sessions() if s.name < session_dir.name]
    for s in reversed(earlier):
        state = load_state(s)
        if state['phase'] == 'done' and job(state) == current:
            return s
    return None


def write_report(session_dir: Path, compare_dir: Path | None = None) -> str:
    state = load_state(session_dir)
    analysis = analyze(all_run_events(session_dir), state['topology'])
    compare_dir = compare_dir or previous_session(session_dir)
    compare = analyze(all_run_events(compare_dir), load_state(compare_dir)['topology']) if compare_dir else None
    text = format_report(session_dir, state, analysis, state.get('system', {}), compare,
                         compare_dir.name if compare_dir else None)
    paths = session_paths(session_dir)
    paths['report'].write_text(text + '\n', encoding='utf-8')
    atomic_write_json(paths['report_json'], {'analysis': analysis, 'system': state.get('system', {}),
                                             'recommendations': recommendations(analysis, state.get('system', {}),
                                                                                state['topology'])})
    _, support = write_support_report(session_dir)
    return text + f'\n\nSaved: {paths["report"]}\nFor Intel support: {support}'


# --------------------------------------------------------------------------- commands

def check_workload(config: dict) -> None:
    """Run the workload once before testing, so a typo or a missing program stops here, not mid-session."""
    if config.get('cwd') and not Path(config['cwd']).is_dir():
        raise SystemExit(f"--cwd folder not found: {config['cwd']}")
    print('Checking the workload runs...')
    result = {}
    for _ in range(2):  # one retry: a faulty core can fail a single run by chance
        result = run_once(config, config['timeout'])
        if result['status'] == 'ok':
            print(f"  ok in {result['dur']:.2f} s")
            return
    raise SystemExit(f"The workload does not run ({result['status']}): {result.get('detail') or 'no output'}\n"
                     'Fix the command (try it by itself first) and start again. Nothing was recorded.')


def cmd_run(args) -> None:
    if args.workload == 'cmd' and not args.cmd:
        raise SystemExit('--workload cmd needs --cmd')
    unfinished = [s for s in all_sessions() if load_state(s)['phase'] != 'done']
    if unfinished and not args.new:
        print(f'Continuing the unfinished test {unfinished[-1].name} (add --new to start a fresh one instead).')
        drive(unfinished[-1])
        return
    config = {'workload': args.workload, 'cmd': args.cmd, 'cwd': str(Path(args.cwd).resolve()) if args.cwd else None,
              'out': args.out, 'expect': args.expect, 'timeout': args.timeout, 'scale': args.scale,
              'pcores_only': args.pcores_only, 'builtin_rev': BUILTIN_REV}
    check_workload(config)
    topology = cpu_topology()
    session_dir = SESSIONS_DIR / time.strftime('%Y%m%d-%H%M%S')
    session_dir.mkdir(parents=True, exist_ok=False)
    print('Collecting system information...')
    info = system_info()
    print("Measuring each core's top speed, to see any BIOS limits (about 30 s)...")
    info['clocks'] = measure_top_clocks(topology, info.get('base_mhz') or 0) if info.get('base_mhz') else {}
    info['plan_max_state'] = power_plan_max_state()
    state = {'version': VERSION, 'created': time.time(), 'phase': 'parallel', 'config': config,
             'topology': topology, 'system': info,
             'parallel': {'seconds': args.parallel_minutes * 60, 'done_seconds': 0},
             'percore': {'rounds': args.rounds, 'round': 1, 'index': 0},
             'bsod_count': 0, 'bsod_by_target': {}}
    save_state(session_dir, state)
    log_event(session_dir, {'ev': 'session', 'action': 'created', 'config': config})
    p = sum(1 for c in topology if c['kind'] == 'P')
    e = len(topology) - p
    print(f"Session {session_dir.name}: {info.get('cpu', 'CPU')} - {p} P-cores, {e} E-cores, "
          f"{sum(len(c['lps']) for c in topology)} logical processors")
    print(f'Logs: {session_dir}')
    if args.autoresume:
        install_autoresume(session_dir)
    drive(session_dir)


def cmd_resume(args) -> None:
    session_dir = pick_session(args.session, unfinished=True)
    if args.delay:
        print(f'Resuming session {session_dir.name} in {args.delay} s (Ctrl+C to cancel)...')
        try:
            time.sleep(args.delay)
        except KeyboardInterrupt:
            print('Cancelled.')
            return
    print(f'Resuming session {session_dir.name}')
    drive(session_dir)


def cmd_status(args) -> None:
    session_dir = pick_session(args.session)
    state = load_state(session_dir)
    events = all_run_events(session_dir)
    open_runs = dangling_starts(events)
    counts = collections.Counter((e['phase'], e['status']) for e in events if e.get('ev') == 'result')
    print(f"Session {session_dir.name}: phase={state['phase']}  blue screens={state.get('bsod_count', 0)}")
    par = state['parallel']
    print(f"  parallel: {par.get('done_seconds', 0) / 60:.1f}/{par['seconds'] / 60:.0f} min, "
          f"ok={counts[('parallel', 'ok')]} errors={sum(counts[('parallel', s)] for s in ERROR_STATUSES)}")
    per = state['percore']
    print(f"  per-core: round {min(per['round'], per['rounds'])}/{per['rounds']}, "
          f"ok={counts[('percore', 'ok')]} errors={sum(counts[('percore', s)] for s in ERROR_STATUSES)}")
    if open_runs and state['phase'] != 'done':
        print(f"  {len(open_runs)} run(s) in progress or interrupted: {', '.join(sorted({o['target'] for o in open_runs}))}")


def cmd_report(args) -> None:
    session_dir = pick_session(args.session)
    compare_dir = pick_session(args.compare) if args.compare else None
    print(write_report(session_dir, compare_dir))


def cmd_support(args) -> None:
    text, path = write_support_report(pick_session(args.session))
    print(text)
    print(f'\nSaved: {path}')


def cmd_list(args) -> None:
    for s in all_sessions():
        state = load_state(s)
        print(f"{s.name}  phase={state['phase']:<9} workload={state['config']['workload']}  "
              f"blue screens={state.get('bsod_count', 0)}")


def install_autoresume(session_dir: Path) -> None:
    STARTUP_FILE.parent.mkdir(parents=True, exist_ok=True)
    STARTUP_FILE.write_text(
        '@echo off\r\nrem Created by cpu-coretest; removed automatically when the session finishes.\r\n'
        f'title cpu-coretest resume\r\n"{sys.executable}" "{Path(__file__).resolve()}" resume '
        f'--session "{session_dir}" --delay 60\r\npause\r\n', encoding='ascii')
    print(f'Automatic resume on: {STARTUP_FILE}')


def cmd_autoresume(args) -> None:
    if args.action == 'off':
        if STARTUP_FILE.exists():
            STARTUP_FILE.unlink()
        print('Automatic resume off.')
        return
    install_autoresume(pick_session(args.session, unfinished=True))


def main(argv=None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or (argv[0].startswith('-') and argv[0] not in ('-h', '--help')):
        argv.insert(0, 'run')  # `python coretest.py [options]` runs the test, or continues an unfinished one
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    run = sub.add_parser('run', help='run the test (the default when no command is given)')
    run.add_argument('--parallel-minutes', type=float, default=10, help='phase 1 length (0 skips it)')
    run.add_argument('--rounds', type=int, default=50, help='phase 2 rounds per core (0 skips it)')
    run.add_argument('--pcores-only', action='store_true', help='phase 2 tests P-cores only')
    run.add_argument('--workload', choices=('builtin', 'cmd'), default='builtin')
    run.add_argument('--cmd', help='command line for --workload cmd; {out} is replaced by --out')
    run.add_argument('--cwd', help='working directory for --cmd')
    run.add_argument('--out', help='output file of --cmd to hash (relative to --cwd)')
    run.add_argument('--expect', help='known-good result hash prefix (otherwise the majority result is used)')
    run.add_argument('--timeout', type=float, default=120, help='seconds before a run counts as hung')
    run.add_argument('--scale', type=int, default=8, help='builtin workload size (8 is about 1 s on a fast core)')
    run.add_argument('--no-autoresume', dest='autoresume', action='store_false',
                     help='do not continue automatically at logon after a crash')
    run.add_argument('--autoresume', dest='autoresume_legacy', action='store_true', help=argparse.SUPPRESS)
    run.add_argument('--new', action='store_true', help='start a fresh test even if one is unfinished')
    run.set_defaults(func=cmd_run)
    resume = sub.add_parser('resume', help='continue the latest unfinished session')
    resume.add_argument('--session')
    resume.add_argument('--delay', type=int, default=0, help='wait this many seconds first')
    resume.set_defaults(func=cmd_resume)
    for name, func in (('status', cmd_status), ('report', cmd_report), ('support', cmd_support)):
        p = sub.add_parser(name)
        p.add_argument('--session')
        if name == 'report':
            p.add_argument('--compare', help='earlier session to compare against (shows speed and error changes)')
        p.set_defaults(func=func)
    sub.add_parser('list').set_defaults(func=cmd_list)
    auto = sub.add_parser('autoresume', help='resume automatically at logon (Startup folder, no admin)')
    auto.add_argument('action', choices=('on', 'off'))
    auto.add_argument('--session')
    auto.set_defaults(func=cmd_autoresume)
    worker = sub.add_parser('_worker')
    worker.add_argument('--session', required=True)
    worker.add_argument('--lp', type=int, required=True)
    worker.add_argument('--seconds', type=float, required=True)
    worker.set_defaults(func=worker_main)
    builtin = sub.add_parser('_builtin')
    builtin.add_argument('--seed', type=int, default=BUILTIN_SEED)
    builtin.add_argument('--scale', type=int, default=1)
    builtin.set_defaults(func=lambda a: print(builtin_workload(a.seed, a.scale)))
    args = parser.parse_args(argv)
    if sys.platform != 'win32' and args.command not in ('_builtin', 'report', 'support', 'list', 'status'):
        raise SystemExit('Windows only.')
    args.func(args)


if __name__ == '__main__':
    main()
