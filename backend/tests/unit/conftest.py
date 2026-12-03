from collections.abc import Iterator

import pytest
from core.supabase import clear_profile_cache, clear_token_cache


@pytest.fixture(autouse=True)
def isolate_supabase_auth_caches() -> Iterator[None]:
    """Keep cached fake auth responses inside the test that populated them."""
    clear_token_cache()
    clear_profile_cache()
    try:
        yield
    finally:
        clear_token_cache()
        clear_profile_cache()
