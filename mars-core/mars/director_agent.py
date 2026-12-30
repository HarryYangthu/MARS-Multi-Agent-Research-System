"""Run the director's structured turns through ZCode and MARS's configured model gateway."""

import asyncio
import json
import tempfile
import time
from pathlib import Path

from mars.codingagent import CodingAgentSession, PermissionPolicy
from mars.gateway import LocalGateway
from mars.llm import StructuredOutputError, extract_json, normalize_fields, schema_message


DIRECTOR_TIMEOUT = 900


def structured(llm, role, messages, schema, *, tag):
    deadline = getattr(llm._local, 'recovery_deadline', time.monotonic() + DIRECTOR_TIMEOUT)
    prompt = '你是 MARS 科研主控。根据以下消息和证据回答，遵守指定的输出格式。\n' + json.dumps(
        messages, ensure_ascii=False
    )
    with tempfile.TemporaryDirectory(prefix='mars-director-') as temp:
        root = Path(temp)
        work = root / 'workspace'
        work.mkdir()
        with LocalGateway(llm, role, root) as gateway:
            gateway.tag = tag
            gateway.schema_message = schema_message(schema)
            gateway.structured_messages = list(messages)
            gateway.context_request = dict(getattr(llm._local, 'context_request', {}))
            session = CodingAgentSession(
                work,
                root / 'runtime',
                gateway.endpoint,
                gateway.token,
                gateway.model,
                PermissionPolicy([], []),
                root / 'session.jsonl',
                context_window=llm.profile(role).get('context_length', 128000),
                check_provider=gateway.check_provider,
            )

            async def run():
                try:
                    await session.start()
                    message = prompt
                    for attempt in range(3):
                        result = await session.send(message, timeout=max(1, deadline - time.monotonic()))
                        if result.status != 'completed':
                            gateway.check_provider()
                            raise RuntimeError(result.error or f'ZCode 主控调用{result.status}')
                        try:
                            return schema.model_validate(normalize_fields(schema, extract_json(result.final_text)))
                        except ValueError as error:
                            if attempt == 2:
                                raise StructuredOutputError(tag, str(error), result.final_text) from error
                            gateway.prompt_json = True
                            # A schema-only retry has no new retrieval intent.
                            gateway.tag = tag + ':repair'
                            message = '保留上一条回复的含义，按要求修正 JSON 格式。校验反馈：' + str(error)[:1600]
                            gateway.structured_messages.extend(
                                (
                                    {'role': 'assistant', 'content': result.final_text},
                                    {'role': 'user', 'content': message},
                                )
                            )
                finally:
                    await session.close()

            try:
                return asyncio.run(asyncio.wait_for(run(), timeout=max(1, deadline - time.monotonic())))
            except TimeoutError as error:
                raise TimeoutError('ZCode 主控等待回复超时，请重试当前步骤') from error
            except RuntimeError:
                llm.raise_if_configuration_error()
                raise
