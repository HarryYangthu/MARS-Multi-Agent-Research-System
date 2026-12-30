"""Bounded asynchronous, local-only preprocessing for immutable context sources."""

from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import logging
from pathlib import Path
import re
import threading

_VERSION = 'extract-v1'
_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix='mars-context')
_PENDING = {}
_LOCK = threading.RLock()
_READY = OrderedDict()
_MAX_ITEMS = 2048
_MAX_QUEUE = 24
_LOG = logging.getLogger(__name__)


def submit(key, fn, *args):
    """Single flight, bounded backlog. A failed optional warm-up never blocks research."""
    with _LOCK:
        if key in _PENDING:
            return _PENDING[key]
        if len(_PENDING) >= _MAX_QUEUE:
            return None
        try:
            future = _POOL.submit(fn, *args)
        except RuntimeError:  # interpreter shutdown
            return None
        _PENDING[key] = future

        def finished(job):
            with _LOCK:
                _PENDING.pop(key, None)
            if not job.cancelled() and job.exception():
                _LOG.warning('Context prefetch skipped (%s)', type(job.exception()).__name__)

        future.add_done_callback(finished)
        return future


def _hash(text):
    return sha256(text.encode('utf-8')).hexdigest()


def _spans(text, limit):
    """Extract whole sentences first. A cut is always labeled as an excerpt."""
    if len(text) <= limit:
        return [(0, len(text))]
    sentences = [(m.start(), m.end()) for m in re.finditer(r'[^。！？!?\n]+[。！？!?\n]?', text)]
    if not sentences:
        return [(0, limit)]

    def key(pair):
        start, end = pair
        s = text[start:end]
        return (
            start != sentences[0][0],
            not re.search(r'失败|条件|限制|禁止|例外|风险|fail|unless|must|\d', s, re.I),
            start,
        )

    chosen = []
    left = limit
    for start, end in sorted(sentences, key=key):
        if start == sentences[0][0] and end - start > limit:
            chosen.append((start, start + limit // 2))
            left -= limit // 2 + 3
        elif end - start <= left:
            chosen.append((start, end))
            left -= end - start + 3
        if left <= 0:
            break
    return sorted(chosen) or [(0, limit)]


class ContextCache:
    """Persist only source offsets, never instructions or cached experimental state."""

    def __init__(self, root, scope):
        self.root = Path(root).resolve()
        self.scope = _hash(json.dumps([_VERSION, str(self.root), scope], ensure_ascii=False))
        self.stats = {'hits': 0, 'misses': 0, 'loaded': 0, 'built': 0, 'skipped': 0}

    def _key(self, text, limit):
        return _hash(f'{self.scope}:{limit}:' + text)

    def _build(self, items):
        folder = self.root / 'runs' / '.context-draft'
        for key, text, limit in items:
            with _LOCK:
                if key in _READY:
                    continue
            # Cached indices cannot introduce text. Verify bounds and bind to the exact source.
            path = folder / (key + '.json')
            spans = None
            if folder.is_symlink() or folder.parent.is_symlink():
                continue
            try:
                if not path.is_symlink() and path.stat().st_size < 32000:
                    data = json.loads(path.read_text(encoding='utf-8'))
                    raw = data['ranges']
                    if (
                        data['digest'] == _hash(key + json.dumps(raw))
                        and raw
                        and all(type(a) is int and type(b) is int and 0 <= a < b <= len(text) for a, b in raw)
                        and all(x[1] <= y[0] for x, y in zip(raw, raw[1:]))
                    ):
                        spans = raw
            except (ValueError, KeyError, TypeError, OSError):
                pass
            if spans is None:
                spans = _spans(text, limit)
                self.stats['built'] += 1
                if folder.parent.is_dir():
                    try:
                        from mars.jobs import atomic_json

                        folder.mkdir(exist_ok=True)
                        if not path.is_symlink():
                            atomic_json(path, {'ranges': spans, 'digest': _hash(key + json.dumps(spans))})
                    except OSError:
                        pass
            else:
                self.stats['loaded'] += 1
            piece = ' … '.join(text[a:b] for a, b in spans)
            if not piece.strip() or len(piece) > limit:
                continue
            with _LOCK:
                _READY[key] = piece
                while len(_READY) > _MAX_ITEMS:
                    _READY.popitem(last=False)

    def warm(self, chunks, limit=600):
        # Copy immutable text references only. No access to mutable run or LLM state from workers.
        todo = {}
        for text in chunks:
            if not isinstance(text, str) or len(text) <= limit:
                continue
            key = self._key(text, limit)
            with _LOCK:
                if key not in _READY:
                    todo[key] = (key, text, limit)
            if len(todo) >= 512:
                break
        if todo:
            job = submit(('extract', tuple(todo)), self._build, tuple(todo.values()))
            if job is None:
                self.stats['skipped'] += 1
            return job

    def excerpt(self, entry):
        from mars.context_summary import head

        key = self._key(entry.full, entry.summary_limit)
        with _LOCK:
            text = _READY.get(key)
            if text is not None:
                _READY.move_to_end(key)
                self.stats['hits'] += 1
                return (
                    'card',
                    text,
                    {'summarizer': 'program:extract', 'summary_cached': True, 'summary_chars': len(text)},
                )
            self.stats['misses'] += 1
        self.warm((entry.full,), entry.summary_limit)
        return head(entry, '后台准备摘录，本次保留带标记的开头')


def prefetch_library(data, cache):
    if not data.get('context_project'):
        return None
    from mars.context_sources import _indexes

    version = data['manifest']['total_hash']
    return submit(('indexes', id(cache), version), _indexes, data, cache)
