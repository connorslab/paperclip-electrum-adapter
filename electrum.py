"""Paperclip Electrum adapter. Run beside your Electrum server."""
import argparse
import asyncio
import json
from pathlib import Path
import re
import ssl
import tomllib

from aiohttp import WSMsgType, web

ORIGIN = re.compile(r"(?:chrome-extension://[a-p]{32}|moz-extension://[0-9a-f-]{36})")
TARGETS = web.AppKey("targets", dict)
COINS = ("btc", "xbt", "ltc")


def endpoint(section, name):
    if not isinstance(section, dict):
        raise ValueError(f"Expected a [{name}] table")
    keys = {"cert", "key"} if name == "listen" else {"tls", "ca"}
    if section.keys() - keys - {"host", "port"}:
        raise ValueError(f"Unknown option in [{name}]")
    host, port = section.get("host"), section.get("port")
    if not isinstance(host, str) or not re.fullmatch(r"[a-zA-Z0-9.:%_-]+", host):
        raise ValueError(f"Use a hostname or IP in [{name}]")
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError(f"Invalid port in [{name}]")
    return host, port


def load_config(path):
    with path.open("rb") as file:
        config = tomllib.load(file)
    if config.keys() - {"listen", *COINS}:
        raise ValueError("Expected only [listen], [btc], [xbt] and [ltc]")
    listen = config.pop("listen", {})
    if not isinstance(listen, dict):
        raise ValueError("Expected a [listen] table")
    host, port = endpoint({"host": "127.0.0.1", "port": 8796, **listen}, "listen")
    listener = None
    if "cert" in listen or "key" in listen:
        if not all(isinstance(listen.get(k), str) and listen[k] for k in ("cert", "key")):
            raise ValueError("Direct WSS requires both cert and key")
        listener = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        listener.load_cert_chain(path.parent / listen["cert"], path.parent / listen["key"],
                                 password=lambda: b"")
    elif host not in ("127.0.0.1", "::1"):
        raise ValueError("Use loopback or configure cert and key for WSS")
    if not config:
        raise ValueError("Enable at least one of [btc], [xbt] or [ltc]")
    targets = {}
    for coin, settings in config.items():
        upstream, upstream_port = endpoint(settings, coin)
        tls = settings.get("tls", True)
        if type(tls) is not bool:
            raise ValueError(f"Use tls = true or false in [{coin}]")
        context = None
        if tls:
            context = ssl.create_default_context()
            if "ca" in settings:
                if not isinstance(settings["ca"], str) or not settings["ca"]:
                    raise ValueError(f"Invalid CA file in [{coin}]")
                context.load_verify_locations(cafile=path.parent / settings["ca"])
        elif upstream not in ("127.0.0.1", "::1") or "ca" in settings:
            raise ValueError(f"Plain TCP requires loopback and no CA in [{coin}]")
        targets[coin] = (upstream, upstream_port, context)
    return host, port, listener, targets


def number(n, low=0, high=2147483647):
    return type(n) is int and low <= n <= high


def digest(s):
    return isinstance(s, str) and re.fullmatch("[0-9a-f]{64}", s)


def allowed(method, args):
    match method, args:
        case ("server.features" | "blockchain.headers.subscribe" | "blockchain.relayfee"), []:
            return True
        case "blockchain.block.header", [h]:
            return number(h)
        case "blockchain.block.headers", [h, count]:
            return number(h) and number(count, 1, 512)
        case ("blockchain.scripthash.subscribe" | "blockchain.scripthash.listunspent" |
              "blockchain.scripthash.get_history" |
              "blockchain.scripthash.get_balance"), [key]:
            return digest(key)
        case "blockchain.transaction.get_merkle", [txid, h]:
            return digest(txid) and number(h, 1)
        case "blockchain.transaction.get", [txid, False]:
            return digest(txid)
        case "blockchain.estimatefee", [n]:
            return number(n, 1, 1008)
        case "blockchain.transaction.broadcast", [raw]:
            return (isinstance(raw, str) and 120 <= len(raw) <= 155648 and
                    len(raw) % 2 == 0 and re.fullmatch("[0-9a-f]+", raw))
    return False


async def forward(ws, writer, coin):
    serial = 0
    headers = 0
    async for frame in ws:
        if frame.type != WSMsgType.TEXT or serial >= 768:
            return
        req = json.loads(frame.data)
        serial += 1
        if not isinstance(req, dict) or not number(req.get("id"), serial, serial):
            return
        method, args = req.get("method"), req.get("params")
        if serial == 1:
            versions = ("1.8", ["1.4", "1.8"]) if coin == "xbt" else ("1.4",)
            if method != "server.version" or not any(args == ["Paperclip", v] for v in versions):
                return
        elif not allowed(method, args):
            return
        if method == "blockchain.block.headers":
            headers += args[1]
            if headers > 90000:
                return
        query = dict(jsonrpc="2.0", id=serial, method=method, params=args)
        writer.write(json.dumps(query, separators=(",", ":")).encode() + b"\n")
        await writer.drain()
        if method == "blockchain.transaction.broadcast":
            # The reply is read by the other task. Never accept a second send.
            await ws.receive()
            return


async def replies(ws, reader):
    remaining = 32 * 1024 * 1024
    while line := await reader.readline():
        remaining -= len(line)
        if remaining < 0 or not line.endswith(b"\n"):
            return
        await ws.send_str(line.decode("utf-8"))


async def socket(request):
    coin = request.match_info["coin"]
    targets = request.app[TARGETS]
    if coin not in targets or request.query_string or not ORIGIN.fullmatch(request.headers.get("Origin", "")):
        raise web.HTTPForbidden()
    ws = web.WebSocketResponse(compress=False, max_msg_size=156000, timeout=2)
    await ws.prepare(request)
    host, port, tls = targets[coin]
    try:
        async with asyncio.timeout(45):
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port, ssl=tls, limit=900000), 6)
            tasks = (asyncio.create_task(forward(ws, writer, coin)),
                     asyncio.create_task(replies(ws, reader)))
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finally:
                writer.close()
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    except (OSError, TimeoutError):
        pass
    finally:
        await ws.close()
    return ws


def make_app(targets):
    app = web.Application()
    app[TARGETS] = targets
    app.router.add_get("/electrum/{coin}", socket)
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    parser.add_argument("--check", action="store_true", help="Validate configuration and exit")
    args = parser.parse_args()
    try:
        host, port, listener, targets = load_config(args.config)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print("Enabled paths:", ", ".join("/electrum/" + c for c in sorted(targets)))
    if not args.check:
        web.run_app(make_app(targets), host=host, port=port, ssl_context=listener,
                    access_log=None, print=None)
