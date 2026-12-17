import asyncio,os,sys
from aiohttp import web, WSMsgType
from web_binding import allowed_origin

async def bridge(request):
    if not allowed_origin(request.headers.get("Origin")):
        raise web.HTTPForbidden()
    ws=web.WebSocketResponse(protocols=("binary",),max_msg_size=4000000)
    reader,writer=await asyncio.open_unix_connection(sys.argv[2])
    try:
        await ws.prepare(request)
        async def screen():
            while data:=await reader.read(65536):
                await ws.send_bytes(data)
        async def controls():
            async for msg in ws:
                if msg.type!=WSMsgType.BINARY: break
                writer.write(msg.data)
                await writer.drain()
        tasks=[asyncio.create_task(coro()) for coro in (screen,controls)]
        try: await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in tasks: t.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
    finally:
        writer.close()
        await ws.close()
    return ws

app=web.Application()
app.router.add_get('/connect',bridge)
async def permissions(app): os.chmod(sys.argv[1],0o660)
async def serve():
    runner=web.AppRunner(app)
    await runner.setup()
    await web.UnixSite(runner,sys.argv[1]).start()
    os.chmod(sys.argv[1],0o660)
    await asyncio.Event().wait()
asyncio.run(serve())
