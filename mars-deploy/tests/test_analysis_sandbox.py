"""Read allow-list routing for the existing platform sandbox wrapper."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def wrapper():
    spec = importlib.util.spec_from_file_location('analysis_sandbox', ROOT / 'sandbox/mars_sandbox.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_strict_analysis_routing_and_bubblewrap_allow_list(tmp_path, monkeypatch):
    module = wrapper()
    monkeypatch.setattr(module.sys, 'platform', 'linux')
    monkeypatch.setenv('MARS_BWRAP', '/test/bwrap')
    seen = []
    monkeypatch.setattr(module, 'run_child', lambda args: seen.append(args) or 0)
    reads, output = tmp_path / 'runs', tmp_path / 'output'
    reads.mkdir()
    output.mkdir()
    assert module.main([f'--read={reads}', f'--write={output}', '--port=0', '--', 'python', 'analysis.py']) == 0
    command = seen[0]
    assert '--unshare-all' in command and ['--tmpfs', '/'] == command[command.index('--tmpfs'):command.index('--tmpfs') + 2]
    assert ['--ro-bind', '/', '/'] != command[command.index('--ro-bind'):command.index('--ro-bind') + 3]
    assert str(reads) in command and str(output) in command
    assert module.main([f'--read={reads}', f'--write={output}', '--port=80', '--', 'python']) == module.REFUSED


def test_windows_refuses_analysis_instead_of_unrestricted_reads(tmp_path, monkeypatch):
    module = wrapper()
    monkeypatch.setattr(module.sys, 'platform', 'win32')
    assert module.analysis_sandbox([str(tmp_path)], [tmp_path], [], ['python']) == module.REFUSED
