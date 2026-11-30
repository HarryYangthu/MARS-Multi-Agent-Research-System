"""Offline worker harness: real kernel operations inside a durable two-node LangGraph."""

import asyncio
import json
from pathlib import Path
import sqlite3
import sys

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from mars import jobs, worker
from mars.codingagent import CodingAgentSession, PermissionPolicy
from mars.control import approval
from mars.run import Run
from mars.workspace import EvalJob


def execute(data):
    root = Path(data['project_root'])
    run_dir = root / 'runs' / data['params']['run_id']
    jobs.atomic_text(run_dir / 'job_id', data['id'])
    run = Run.open(run_dir, project_root=root)
    location = sys.argv[1]
    gate = root / 'block-evaluations'

    def saved(state):
        marker = root / 'saved-nodes.txt'
        with marker.open('a') as handle:
            handle.write('saved\n')
        return {'saved': True}

    def work(state):
        assert state['saved']
        if location == 'approval':
            approval(run, 'contract', 'flow-approval', {'message': 'Waiting for test approval'})
        else:
            if location == 'model':
                run.llm.text('strong', [{'role': 'user', 'content': 'blocked stream'}], tag='step1.analyze')
            elif location == 'coding':

                async def code():
                    runtime = run_dir / 'coding'
                    session = CodingAgentSession(
                        run.kernel.base,
                        runtime,
                        'http://127.0.0.1:9/v1',
                        'temporary-fixture',
                        'fixture',
                        PermissionPolicy([root], []),
                        runtime / 'codingagent.jsonl',
                    )
                    try:
                        await session.start()
                        return await session.send(
                            json.dumps({'gate': str(gate), 'started': str(root / 'coding-started.json')}), timeout=60
                        )
                    finally:
                        await session.close()

                asyncio.run(code())
            elif location == 'evaluation':
                run.budget.evaluate(
                    EvalJob(run.kernel.base, 'clean', 5, 1, True, label={'run_id': run_dir.name, 'stage': 'verify'})
                )
        return {'done': True}

    with sqlite3.connect(run_dir / 'checkpoint.sqlite', check_same_thread=False) as connection:
        graph = StateGraph(dict)
        graph.add_node('saved', saved)
        graph.add_node('work', work)
        graph.add_edge(START, 'saved')
        graph.add_edge('saved', 'work')
        graph.add_edge('work', END)
        engine = graph.compile(checkpointer=SqliteSaver(connection))
        config = {'configurable': {'thread_id': run_dir.name}}
        job = jobs.status(data['id'], project_root=root)
        payload = Command(resume=job['approve']) if job.get('approve') else None
        if not engine.get_state(config).values:
            payload = {}
        result = engine.invoke(payload, config)
        if engine.get_state(config).next:
            jobs.set_state('awaiting_approval')
        # The graph's own interrupt objects are not part of a task result and cannot be saved as JSON.
        return {key: value for key, value in result.items() if key != '__interrupt__'}


worker.execute = execute
worker.main(sys.argv[2])
