"""Deployment CLI for the core model health check and capability-profile writer."""

from __future__ import annotations

import os
import sys
from pathlib import Path

CORE = Path(os.environ.get("MARS_CORE_ROOT", Path(__file__).resolve().parents[2] / "mars-core")).resolve()
sys.path.insert(0, str(CORE))
from mars.modelcheck import (  # noqa: E402,F401
    THINKING,
    call,
    main,
    probe_role,
    role_ready,
    safe_error,
    select_transport,
    suggest,
    thinking_body,
    thinking_effects,
    tool_arguments,
    tool_messages,
    validate_json,
)

if __name__ == "__main__":
    raise SystemExit(main())
