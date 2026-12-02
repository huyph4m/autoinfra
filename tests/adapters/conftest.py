from __future__ import annotations

import pytest

from cyberrange.adapters.testing import Env, make_env


@pytest.fixture
def env() -> Env:
    return make_env()
