import asyncio

import httpx
import pytest

from app.core import Gateway
from tests.test_feedback import gateway


def connector(respond):
    result = Gateway(gateway())
    result.client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    return result


def test_concurrent_and_repeat_callers_share_one_request():
    async def run():
        paths = []

        def respond(request):
            paths.append(request.url.path)
            return httpx.Response(200, json={'ok': True})
        client = connector(respond)
        await asyncio.gather(client.cached('inventory', 60), client.cached('inventory', 60))
        await client.cached('inventory', 60)
        assert paths == ['/ivp/ensemble/inventory']
        await client.close()
    asyncio.run(run())


def test_failures_are_cached_and_timeouts_do_not_try_other_endpoints():
    async def run():
        paths = []

        def respond(request):
            paths.append(request.url.path)
            raise httpx.ReadTimeout('busy', request=request)
        client = connector(respond)
        for _ in range(2):
            with pytest.raises(RuntimeError):
                await client.cached('energy', 300)
        with pytest.raises(RuntimeError):
            await client.read()
        assert paths == ['/ivp/pdm/energy', '/ivp/livedata/status']
        await client.close()
    asyncio.run(run())


def test_live_reads_keep_to_the_endpoint_that_works():
    async def run():
        paths = []

        def respond(request):
            paths.append(request.url.path)
            if request.url.path == '/api/v1/production':
                return httpx.Response(200, json={'wattsNow': 5})
            return httpx.Response(404)
        client = connector(respond)
        await client.read()
        paths.clear()
        await client.read()
        assert paths == ['/api/v1/production']
        await client.close()
    asyncio.run(run())
