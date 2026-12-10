import os

import pytest
from app.adapters.openlist import OpenListEndpoint

pytestmark = pytest.mark.skipif(
    not os.environ.get("MEDIASPIDER_LIVE_OPENLIST_URL")
    or not os.environ.get("MEDIASPIDER_LIVE_OPENLIST_TOKEN"),
    reason="set MEDIASPIDER_LIVE_OPENLIST_URL/TOKEN to run live smoke",
)


async def test_live_openlist_listing() -> None:
    adapter = OpenListEndpoint(
        "ep_live",
        os.environ["MEDIASPIDER_LIVE_OPENLIST_URL"],
        os.environ.get("MEDIASPIDER_LIVE_OPENLIST_ROOT", "/"),
        token=os.environ["MEDIASPIDER_LIVE_OPENLIST_TOKEN"],
        verify_writes=False,
    )
    try:
        capabilities = await adapter.capabilities()
        page = await adapter.list_dir(adapter.root_path)
    finally:
        await adapter.aclose()

    assert capabilities.driver == "openlist"
    assert page.total >= 0
