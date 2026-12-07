"""Home Assistant ingress UI and stdin actions for the OneButton peripheral."""

import asyncio
import fcntl
import json
import logging
import os
from pathlib import Path
import signal
import sys

from aiohttp import web

from commands import StdinCommands
from controller import Controller, emit, safe_error
from radio import HCI, Radio
from state import Store


def web_app(controller):
    @web.middleware
    async def ingress_only(request, handler):
        if request.remote not in ("172.30.32.2", "127.0.0.1", "::1"):
            raise web.HTTPForbidden(text="Open this page through Home Assistant.")
        if request.method == "POST" and request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType()
        response = await handler(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    app = web.Application(middlewares=[ingress_only], client_max_size=1024)

    async def index(request):
        return web.FileResponse(Path(__file__).with_name("index.html"))

    async def status(request):
        return web.json_response(controller.status())

    async def command(request):
        try:
            return web.json_response(await controller.command(request.match_info["command"]))
        except (RuntimeError, ValueError) as exc:
            return web.json_response({"error": safe_error(exc)}, status=409)

    app.router.add_get("/", index)
    app.router.add_get("/api/status", status)
    app.router.add_post("/api/{command:press|pair}", command)
    return app


async def stdin_commands(controller):
    reader = asyncio.StreamReader()
    protocol = asyncio.StreamReaderProtocol(reader)
    await asyncio.get_running_loop().connect_read_pipe(lambda: protocol, sys.stdin)
    decoder = StdinCommands()
    while chunk := await reader.read(1024):
        try:
            commands = decoder.feed(chunk.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            emit("stdin_error", error="Invalid command. Send a JSON object with command: press, pair, or status.")
            decoder = StdinCommands()
            continue
        for command in commands:
            try:
                result = await controller.command(command)
                emit("command_complete", command=command, status=result)
            except Exception as exc:
                emit("command_failed", command=command, error=safe_error(exc))


async def pairing_timer(controller):
    while True:
        await asyncio.sleep(0.5)
        try:
            await controller.reconcile_discovery()
        except Exception as exc:
            error = safe_error(exc)
            if error != controller.discovery_error:
                emit("discovery_update_failed", error=error)
            controller.discovery_error = error


def read_options(path):
    value = json.loads(Path(path).read_text())
    options = {"adapter": "hci0", "press_seconds": 1.5, "battery_percent": 100} | value
    if not isinstance(options["press_seconds"], (int, float)) or not 0.5 <= options["press_seconds"] <= 5:
        raise ValueError("press_seconds must be between 0.5 and 5.")
    if type(options["battery_percent"]) is not int or not 0 <= options["battery_percent"] <= 100:
        raise ValueError("battery_percent must be between 0 and 100.")
    return options


async def run():
    from bluez import BlueZ

    os.umask(0o077)
    options = read_options(os.getenv("ONEBUTTON_OPTIONS", "/data/options.json"))
    directory = Path(os.getenv("ONEBUTTON_DATA", "/data/button"))
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Prevent two copies from racing controller commands or sharing a counter.
    process_lock = (directory / "process.lock").open("a")
    fcntl.flock(process_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    bluez, hci, store, runner = BlueZ(options["adapter"]), None, None, None
    tasks = []
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    try:
        await bluez.connect()
        store = Store(directory, bluez.serial)
        hci = HCI(int(options["adapter"][3:]))
        hci.open()
        radio = Radio(hci, bluez.serial, bluez.address_type, options["press_seconds"])
        await radio.initialize()
        controller = Controller(bluez, store, radio, options)
        await bluez.publish(controller)
        runner = web.AppRunner(web_app(controller), access_log=None, shutdown_timeout=8)
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", 8789).start()
        tasks = [asyncio.create_task(stdin_commands(controller)),
                 asyncio.create_task(pairing_timer(controller))]
        emit("ready", **controller.status())
        disconnected = asyncio.create_task(bluez.bus.wait_for_disconnect())
        stopped = asyncio.create_task(stop.wait())
        try:
            await asyncio.wait((disconnected, stopped), return_when=asyncio.FIRST_COMPLETED)
        finally:
            disconnected.cancel()
            stopped.cancel()
        if disconnected.done() and not disconnected.cancelled():
            raise RuntimeError("The system D-Bus connection closed. Restart the add-on.")
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        try:
            if runner:
                await runner.cleanup()
        finally:
            try:
                if hci:
                    try:
                        if 'radio' in locals():
                            await radio.stop()
                    finally:
                        hci.close()
            finally:
                try:
                    await bluez.close()
                finally:
                    if store:
                        store.close()
                    process_lock.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    # dbus-next otherwise logs application exceptions and arguments from calls.
    logging.getLogger("dbus_next").setLevel(logging.CRITICAL)
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
    except Exception as error:
        emit("startup_or_runtime_failed", error=safe_error(error))
        sys.exit(1)
