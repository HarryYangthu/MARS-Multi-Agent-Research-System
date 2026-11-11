"""LiteLLM proxy callback: record coding-model usage without prompts or credentials."""
import json
import os
import time
import uuid

from litellm.integrations.custom_logger import CustomLogger

from mars.llm import token_usage
from mars.osutil import lock
from mars.store import Store


class UsageLogger(CustomLogger):
    def log_success_event(self, kwargs, response_obj, start_time, end_time):
        self._record(kwargs, response_obj, True)

    def _record(self, kwargs, response_obj, ok):
        root = os.environ.get('MARS_USAGE_PROJECT')
        task = os.environ.get('MARS_USAGE_TASK')
        if not root or not task:
            return
        get = response_obj.get if isinstance(response_obj, dict) else lambda k: getattr(response_obj, k, None)
        record = {'ts': time.time(), 'role': 'coder', 'model': get('model') or kwargs.get('model') or '', 'ok': ok,
                  **token_usage(get('usage'))}
        store = Store(root)
        call_id = str(get('id') or uuid.uuid4().hex)
        store.record_call(record, task_id=task, id=call_id)
        with (store.scope.run(task) / 'llm_calls.jsonl').open('a', encoding='utf-8') as handle:
            lock(handle, blocking=True)
            handle.write(json.dumps(record) + '\n')

    async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
        self.log_success_event(kwargs, response_obj, start_time, end_time)

    def log_failure_event(self, kwargs, response_obj, start_time, end_time):
        self._record(kwargs, response_obj, False)

    async def async_log_failure_event(self, kwargs, response_obj, start_time, end_time):
        self.log_failure_event(kwargs, response_obj, start_time, end_time)


callback = UsageLogger()
