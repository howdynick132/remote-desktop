import asyncio

from aiohttp import ClientSession

from pre_vnc.background import BridgeRuntime, control


async def test_update_control_is_private_serialized_and_keeps_url(tmp_path):
    runtime = BridgeRuntime(tmp_path)
    assert await runtime.open()
    runtime.ready('https://fixture.trycloudflare.com')
    entered, release = asyncio.Event(), asyncio.Event()

    async def update():
        entered.set()
        await release.wait()
        runtime.publish(update_state='applied', revision='new-revision')

    runtime.update_handler = update
    try:
        accepted = await asyncio.to_thread(control, tmp_path, 'update')
        assert accepted['phase'] == 'running'
        await entered.wait()
        assert await asyncio.to_thread(control, tmp_path, 'update') is None
        release.set()
        await runtime.update_task
        status = await asyncio.to_thread(control, tmp_path)
        assert status['url'] == 'https://fixture.trycloudflare.com'
        assert status['revision'] == 'new-revision'
    finally:
        release.set()
        await runtime.close()
