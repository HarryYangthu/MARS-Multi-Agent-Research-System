"""Durable speculative preparation. Training still uses the existing evaluation budget and slots."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from copy import deepcopy
import threading

from mars.strategy import protocol


def preparation_slots(run):
    if not hasattr(run, '_preparation_slots'):
        run._preparation_slots = threading.BoundedSemaphore(run.kernel.cfg['evaluate']['max_parallel'])
    return run._preparation_slots


class Pipeline:
    def __init__(self, evolver, number):
        self.evolver, self.run, self.number = evolver, evolver.run, number
        self.pool = ThreadPoolExecutor(max_workers=self.run.kernel.cfg['evaluate']['max_parallel'])
        self.futures = {}
        preparation_slots(self.run)

    def path(self, family, iteration):
        return f'step2/pipeline/{family}/i{iteration}.json'

    def consume(self, route):
        key = (route['id'], route['iteration'] + 1)
        if key in self.futures:
            self.futures[key].result()
        path = self.path(route['id'], route['iteration'] + 1)
        if not self.run.has(path):
            return
        saved = self.run.load(path)
        if saved['protocol'] != protocol(self.run):
            raise ValueError('流水线候选的冻结协议不匹配')
        if saved.get('state') == 'failed':
            return
        route.update(saved['selection'])
        # Even an interrupted preparation is resumed through the ordinary durable prepare path.
        saved['state'] = 'consuming'
        self.run.save(path, saved)

    def launch(self, route, prepared):
        iteration = route['iteration'] + 2
        limits = self.run.budget.snapshot()
        if (
            limits['stop']
            or limits['exhausted']
            or self.number
            >= int(limits['limits'].get('max_rounds', limits['limits'].get('max_iterations_per_route', 1000000)))
        ):
            return
        key = (route['id'], iteration)
        if key in self.futures:
            return
        path = self.path(*key)
        if self.run.has(path):
            saved = self.run.load(path)
            if saved.get('state') in ('ready', 'failed', 'consumed'):
                return
            speculative = saved['route']
        else:
            speculative = deepcopy(route)
            speculative.pop('pretested', None)
            speculative['iteration'] += 1
            # The parent is frozen from measured history, never selected using an in-flight result.
            speculative['history'].append(
                {
                    'iteration': speculative['iteration'],
                    'branch': 'cand/' + __import__('pathlib').Path(prepared['workdir']).name,
                    'task': prepared['task'],
                    'evidence': {},
                }
            )
            selection = {
                name: speculative[name] for name in ('parent', 'selected_parent', 'merge') if name in speculative
            }
            saved = {
                'version': 1,
                'protocol': protocol(self.run),
                'state': 'queued',
                'route': speculative,
                'selection': selection,
                'iteration': iteration,
                'preparation': f"step2/{route['id']}/i{iteration}/prepared.json",
            }
            self.run.save(path, saved)

        def prepare():
            try:
                self.run.check_integrity('stage:pipeline.prepare')
                self.run.budget.check()
                saved['state'] = 'preparing'
                self.run.save(path, saved)
                prefix = f"step2/{route['id']}/i{iteration}"
                if not self.run.has(prefix + '/selection.json'):
                    self.run.save(prefix + '/selection.json', saved['selection'])
                self.evolver.prepare(
                    speculative, f'i{iteration}', f"{self.run.run_dir.name}-{route['id']}-i{iteration}"
                )
                saved['state'] = 'ready'
                self.run.save(path, saved)
                self.run.event('pipeline', '下一批候选已准备', family=route['id'], iteration=iteration)
            except (RuntimeError, ValueError, OSError) as error:
                from mars.llm import ModelAccountError, ModelStopped

                if isinstance(error, ModelAccountError):
                    raise

                saved['state'] = 'queued' if isinstance(error, ModelStopped) else 'failed'
                saved['reason'] = str(error)
                self.run.save(path, saved)
                self.run.event(
                    'pipeline',
                    '候选准备已保存',
                    family=route['id'],
                    iteration=iteration,
                    status=saved['state'],
                    reason=str(error),
                )

        self.futures[key] = self.pool.submit(copy_context().run, prepare)

    def completed(self, route):
        path = self.path(route['id'], route['iteration'])
        if self.run.has(path):
            saved = self.run.load(path)
            saved['state'] = 'consumed'
            self.run.save(path, saved)

    def close(self):
        self.pool.shutdown(wait=True)
        for future in self.futures.values():
            future.result()
