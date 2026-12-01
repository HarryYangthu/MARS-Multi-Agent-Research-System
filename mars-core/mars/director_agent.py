"""Run the director's structured turns through ZCode and MARS's configured model gateway."""

import asyncio
import json
import tempfile
import time
from pathlib import Path

from mars.codingagent import CodingAgentSession, PermissionPolicy
from mars.gateway import LocalGateway
from mars.llm import StructuredOutputError, extract_json, schema_message


def structured(llm, role, messages, schema, *, tag):
    deadline = getattr(llm._local, 'recovery_deadline', time.monotonic() + 180)
    prompt = '你是 MARS 科研主控。根据以下消息和证据回答，遵守指定的输出格式。\n' + json.dumps(messages, ensure_ascii=False)
    with tempfile.TemporaryDirectory(prefix='mars-director-') as temp:
        root = Path(temp)
        work = root / 'workspace'
        work.mkdir()
        with LocalGateway(llm, role, root) as gateway:
            gateway.tag = tag
            gateway.schema_message = schema_message(schema)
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
            )

            async def run():
                try:
                    await session.start()
                    result = await session.send(prompt, timeout=max(1, deadline - time.monotonic()))
                    if result.status != 'completed':
                        raise RuntimeError(result.error or f'ZCode 主控调用{result.status}')
                    return result.final_text
                finally:
                    await session.close()

            reply = asyncio.run(asyncio.wait_for(run(), timeout=max(1, deadline - time.monotonic())))
    try:
        return schema.model_validate(extract_json(reply))
    except ValueError as error:
        raise StructuredOutputError(tag, str(error), reply) from error
