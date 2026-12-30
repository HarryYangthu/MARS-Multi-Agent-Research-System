"""Scan tracked working-tree contents without changing the index or displaying matched values."""

from __future__ import annotations

import argparse
import base64
import binascii
import ipaddress
import json
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit


PATTERNS = {
    'personal-path': r'(?i)(?:/Users/|/home/|[a-z]:[\\/]+Users[\\/]+)(?!<)[\w.-]+(?:[/\\]|$)',
    'private-key': r'-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----',
    'access-key': r'\b(?:sk-|ghp_|github_pat_|glpat-)[A-Za-z0-9_-]{20,}|\bAKIA[A-Z0-9]{16}\b',
    'literal-credential': (
        r'''(?im)^\s*(?:[A-Z_]*(?:API_KEY|TOKEN|SECRET|PASSWORD)|api_key|password|secret)'''
        r'''\s*[:=]\s*["']?([A-Za-z0-9_+/=-]{8,})["']?\s*(?:#.*)?$'''
    ),
    'json-credential': r'''(?i)["'](?:api_?key|password|secret|token)["']\s*:\s*["']([A-Za-z0-9_+/=-]{8,})["']''',
    'email': r'\b[\w.+-]+@(?:[\w-]+\.)+[a-zA-Z]{2,}\b',
    'address': r'(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])',
    'internal-host': (
        r'''(?i)(?:(?:https?|ssh)://|(?:host(?:name)?|api_base|endpoint|url)\s*[:=]\s*["']?)'''
        r'[a-z0-9][\w.-]*\.(?:corp|internal|lan|local)\b'
    ),
    'url-credential': r'(?:https?|ssh)://[^\s/\'"<>]+@[^\s/\'"<>]+',
    'ipv6-address': r'(?:https?|ssh)://\[[a-fA-F0-9:]+\]',
    'server-user': r'''(?im)^\s*user\s*:\s*["']?([a-zA-Z0-9_.-]+)''',
}


def reserved_host(host: str) -> bool:
    host = host.lower().rstrip('.')
    return host in {'localhost', 'example.com', 'example.org', 'example.net'} or host.endswith(
        ('.invalid', '.example', '.test', '.localhost', '.example.com', '.example.org', '.example.net')
    )


def relevant(kind: str, value: str, line: str) -> bool:
    if kind == 'email':
        return not reserved_host(value.rsplit('@', 1)[1])
    if kind == 'address':
        try:
            ip = ipaddress.ip_address(value)
        except ValueError:
            return False
        # Documentation ranges and loopback are portable examples, not deployment endpoints.
        if (
            ip.is_loopback
            or ip.is_unspecified
            or any(ip in ipaddress.ip_network(net) for net in ('192.0.2.0/24', '198.51.100.0/24', '203.0.113.0/24'))
        ):
            return False
        # A dotted package version inside a filename is not a host address.
        return not re.search(r'(?:v|[-/])' + re.escape(value) + r'(?:[.-](?:\d|zip|tar)|windows)', line)
    if kind in {'literal-credential', 'json-credential'}:
        return not re.fullmatch(
            r'(?:your_api_key_here|replace_with_your_key|local-test-token|not-for-project-files|sk-secret-value|synthetic|excluded|secret-input)',
            value,
            re.I,
        )
    if kind == 'ipv6-address':
        return not ipaddress.ip_address(urlsplit(value).hostname).is_loopback
    return True


def scan_text(text: str, path: str, words: list[str]) -> list[dict]:
    findings = []
    for number, line in enumerate(text.splitlines(), 1):
        for kind, pattern in PATTERNS.items():
            for match in re.finditer(pattern, line):
                value = match.group(1) if kind in {'literal-credential', 'json-credential'} else match.group()
                if relevant(kind, value, line):
                    findings.append({'path': path, 'line': number, 'rule': kind})
        for index, word in enumerate(words, 1):
            if word.casefold() in line.casefold():
                findings.append({'path': path, 'line': number, 'rule': f'forbidden-word-{index}'})
    return findings


def files(root: Path, include_untracked: bool = False) -> list[str]:
    args = ['git', 'ls-files', '-z', '--cached']
    if include_untracked:
        args += ['--others', '--exclude-standard']
    done = subprocess.run(args, cwd=root, capture_output=True, check=True)
    # A new repository may have no index yet. Never report a successful zero-file scan of populated sources.
    if not include_untracked and not done.stdout:
        return files(root, include_untracked=True)
    names = sorted(set(done.stdout.decode('utf-8').strip('\0').split('\0')) - {''})
    return [name for name in names if (root / name).exists() or (root / name).is_symlink()]


def private_file(name: str) -> bool:
    path = Path(name.casefold())
    if name == 'mars-deploy/templates/mars.env' or path.name == '.env.example':
        return False
    return (
        path.name in {'.env', '.npmrc', '.netrc', '.pypirc', 'id_rsa', 'id_ed25519', 'credentials.json'}
        or path.name.startswith('.env.')
        or path.name.endswith(('.env', '.pem', '.p12', '.pfx', '.key', '.local.json', '.local.yaml'))
        or path.parts[-2:] == ('.mars', 'local.json')
        or path.parts[-2:] in {('configs', filename) for filename in ('models.yaml', 'machine.yaml', 'sources.yaml')}
        or any(part in {'.ssh', 'site-defaults', 'mars-research', 'local'} for part in path.parts[:-1])
    )


def embedded_image(match: re.Match) -> str:
    """Inspect actual embedded bytes, including SVG text and image metadata, instead of the base64 alphabet."""
    try:
        return base64.b64decode(match[1], validate=True).decode('utf-8', errors='replace')
    except binascii.Error:
        return match[0]


def audit(root: Path, paths: list[str], words: list[str]) -> dict:
    findings = []
    binaries = []
    for name in paths:
        path = root / name
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
            findings.append({'path': name, 'line': 0, 'rule': 'unreadable-or-symlink'})
            continue
        data = path.read_bytes()
        if private_file(name):
            findings.append({'path': name, 'line': 0, 'rule': 'private-file'})
        for index, word in enumerate(words, 1):
            if word.casefold() in name.casefold():
                findings.append({'path': name, 'line': 0, 'rule': f'forbidden-word-{index}'})
        text = data.decode('utf-8', errors='replace')
        if path.suffix.lower() in {'.htm', '.html'}:
            text = re.sub(r'data:image/[\w.+-]+;base64,([A-Za-z0-9+/=]+)', embedded_image, text, flags=re.I)
        if b'\0' in data:
            binaries.append(name)
        if path.suffix.lower() == '.pdf':
            try:
                import pymupdf

                with pymupdf.open(path) as document:
                    text += '\n' + json.dumps(document.metadata, ensure_ascii=False)
                    for page in document:
                        text += '\n' + page.get_text()
                        for link in page.get_links():
                            text += '\n' + str(link.get('file') or link.get('uri') or '')
            except (ImportError, RuntimeError) as error:
                findings.append({'path': name, 'line': 0, 'rule': 'pdf-extraction-' + type(error).__name__})
        findings.extend(scan_text(text, name, words))
    return {'files_scanned': len(paths), 'binary_files': binaries, 'findings': findings}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument(
        '--forbidden-words', type=Path, help='Local UTF-8 file: one literal per line; # starts a comment'
    )
    parser.add_argument('--include-untracked', action='store_true', help='Also scan new, non-ignored release files')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        words = (
            [
                w.strip()
                for w in args.forbidden_words.read_text(encoding='utf-8').splitlines()
                if w.strip() and not w.lstrip().startswith('#')
            ]
            if args.forbidden_words
            else []
        )
        result = audit(args.root, files(args.root, args.include_untracked), words)
        deleted = subprocess.run(['git', 'ls-files', '-z', '--deleted'], cwd=args.root, capture_output=True, check=True)
        result['deleted_tracked_files'] = sorted(set(deleted.stdout.decode().strip('\0').split('\0')) - {''})
    except (OSError, subprocess.CalledProcessError, UnicodeError) as error:
        parser.exit(2, f'audit failed: {type(error).__name__}\n')
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        for item in result['findings']:
            print(f"{item['path']}:{item['line']}: {item['rule']}")
        print(f"Scanned {result['files_scanned']} files; {len(result['findings'])} findings")
        if result['binary_files']:
            print(f"Binary assets for visual review: {len(result['binary_files'])}")
    return int(bool(result['findings']))


if __name__ == '__main__':
    raise SystemExit(main())
