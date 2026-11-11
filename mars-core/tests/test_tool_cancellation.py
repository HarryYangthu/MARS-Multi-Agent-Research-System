"""A tool cleanup failure must preserve a concurrent research stop request."""
import sys

import pytest
import yaml

from mars import api
from mars.control import ResearchStopped
from mars.run import Run
from mars.step2 import Evolver


def test_tool_cleanup_error_preserves_requested_research_stop(toy, monkeypatch):
    declaration = toy / '.mars/project.yaml'
    project = yaml.safe_load(declaration.read_text())
    project['tools'] = [{'name': 'stopping_tool', 'description': 'Cancellation fixture',
        'parameters': {'type': 'object', 'properties': {}}, 'consumes_compute': True,
        'command': [sys.executable, '-c', 'print(1)']}]
    declaration.write_text(yaml.safe_dump(project))
    run = Run.open(toy / 'runs/stop-cleanup', toy / 'tasks/research.yaml', project_root=toy)
    evolver = Evolver(run)

    def denied_cleanup(*args):
        api.stop_research('stop-cleanup', project_root=toy)
        raise PermissionError('Fixture process-group cleanup denial')

    monkeypatch.setattr(evolver, '_tool_task', denied_cleanup)
    with pytest.raises(ResearchStopped, match='user'):
        evolver._diagnose(run.kernel.base, {'name': 'stopping_tool', 'args': {}})
