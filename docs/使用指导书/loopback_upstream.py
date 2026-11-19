"""Serve repository test responses through the normal OpenAI-compatible model configuration."""

from __future__ import annotations

import argparse
import json
import signal
import sys
import threading
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'mars-core/tests'))
from research_peer import ResearchPeer  # noqa: E402


def contract() -> dict:
    return {
        'title': '示例：比较拟合特征',
        'objective': '在特征个数不超过 4 的前提下降低验证误差',
        'constraints': ['只修改 model.py'],
        'external_research': True,
        'approval_mode': 'key_nodes',
        'human_approval': True,
        'targets': {
            'datasets': ['clean'],
            'gates': [{'metric': 'val_mse', 'max': 0.001, 'acceptable': 0.1}],
            'checks': [{'check': 'build', 'field': 'params', 'max': 4, 'stop': True}],
        },
        'budget': {
            'proposers': 2,
            'routes': 1,
            'research_sources': 1,
            'debate_rounds': 1,
            'repair_turns': 0,
            'step1_minutes': 5,
            'codingagent_minutes': 1,
            'max_rounds': 1,
            'evaluations': 8,
            'hours': 0.1,
            'prequick': None,
            'screen': {'steps': 100, 'seeds': [1], 'margin_floor': 0.0001},
            'verify': {'steps': 100, 'seed': 1},
        },
        'execution': {'environment': 'local'},
    }


def write_config(peer: ResearchPeer, output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    peer.config(output / 'models.yaml', tier='strong', stream=False)
    sources = {
        'engines': {
            'fixture': {
                'kind': 'json',
                'url': peer.documents + '/search?q={query}',
                'fields': {'title': 'title', 'abstract': 'abstract', 'url': 'url'},
            }
        },
        'on_unavailable': 'fail',
    }
    (output / 'sources.yaml').write_text(yaml.safe_dump(sources), encoding='utf-8')
    (output / 'research.yaml').write_text(yaml.safe_dump(contract(), allow_unicode=True), encoding='utf-8')


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    stopped = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stopped.set())
    with ResearchPeer(contract()) as peer:
        write_config(peer, args.output)
        print(
            json.dumps({'model': peer.endpoint, 'literature': peer.documents, 'kind': 'scripted-test-peer'}), flush=True
        )
        stopped.wait()
        (args.output / 'requests.json').write_text(
            json.dumps([{'model': row['model'], 'stream': row.get('stream')} for row in peer.requests], indent=2),
            encoding='utf-8',
        )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
