"""Test-only subprocess sandbox substitute. Production uses the OS wrapper."""
import argparse
import os
from pathlib import Path
import sys

split = sys.argv.index('--')
parser = argparse.ArgumentParser()
parser.add_argument('--read', action='append', default=[])
parser.add_argument('--write', action='append', default=[])
parser.add_argument('--deny-read', action='append', default=[])
parser.add_argument('--port', type=int)
args = parser.parse_args(sys.argv[1:split])
command = sys.argv[split + 1:]
assert args.port == 0 and args.read and len(args.write) == 1
assert command[1:4] == ['-I', '-B', '-c']
# Preload trusted plotting code before the audit hook confines the generated script.
import csv
import json
if 'matplotlib' in Path('analysis.py').read_text():
    import matplotlib.pyplot
import runpy

reads = [Path(p).resolve() for p in [*args.read, *args.write]]
writes = [Path(p).resolve() for p in args.write]
denied = [Path(p).resolve() for p in args.deny_read]


def check(path, roots):
    target = Path(path).resolve()
    if any(target == p or target.is_relative_to(p) for p in denied):
        raise PermissionError('Denied credential')
    if target == Path(os.devnull):
        return
    if not any(target == p or target.is_relative_to(p) for p in roots):
        raise PermissionError('Path outside analysis sandbox')


def audit(event, values):
    if event == 'open' and isinstance(values[0], (str, bytes, os.PathLike)):
        writing = bool(values[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))
        check(values[0], writes if writing else reads)
    elif event in ('os.mkdir', 'os.remove', 'os.rmdir', 'os.chmod', 'os.truncate'):
        check(values[0], writes)
    elif event in ('os.rename', 'os.link', 'os.symlink'):
        raise PermissionError('Links and renames denied in test sandbox')
    elif event.startswith(('socket.', 'subprocess.', 'os.exec', 'os.spawn')) or event == 'os.system':
        raise PermissionError('Network and child processes denied in test sandbox')


sys.addaudithook(audit)
exec(command[4])
