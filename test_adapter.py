"""Exercise the wallet wire format against disposable local Electrum listeners."""
import asyncio
import json
from pathlib import Path
import ssl
from tempfile import TemporaryDirectory
import unittest

from aiohttp import WSServerHandshakeError, WSMsgType
from aiohttp.test_utils import TestClient, TestServer
import trustme

from electrum import load_config, make_app

CHROME = "chrome-extension://" + "a" * 32
FIREFOX = "moz-extension://12345678-abcd-1234-abcd-123456789abc"


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.requests = []

    def config(self, text):
        file = self.root / "config.toml"
        file.write_text(text, encoding="utf8")
        return load_config(file)

    async def upstream(self, name, tls=None):
        async def respond(reader, writer):
            try:
                while line := await reader.readline():
                    q = json.loads(line)
                    self.requests.append((name, q["method"]))
                    answer = {"id": q["id"], "result": [name, q["params"]]}
                    writer.write(json.dumps(answer).encode() + b"\n")
                    await writer.drain()
            finally:
                writer.close()
        server = await asyncio.start_server(respond, "127.0.0.1", 0, ssl=tls)
        self.addAsyncCleanup(server.wait_closed)
        self.addCleanup(server.close)
        return server.sockets[0].getsockname()[1]

    async def start(self, config):
        _, _, tls, targets = self.config(config)
        client = TestClient(TestServer(make_app(targets)))
        self.addAsyncCleanup(client.close)
        await client.server.start_server(ssl=tls)
        return client

    async def exchange(self, ws, coin, version):
        requests = [
            ("server.version", ["Paperclip", version]),
            ("server.features", []),
            ("blockchain.headers.subscribe", []),
            ("blockchain.block.header", [961640]),
            ("blockchain.block.headers", [961640, 512]),
            ("blockchain.scripthash.subscribe", ["ab" * 32]),
            ("blockchain.scripthash.listunspent", ["ab" * 32]),
            ("blockchain.scripthash.get_history", ["ab" * 32]),
            ("blockchain.estimatefee", [6]),
            ("blockchain.relayfee", []),
        ]
        for i, (method, args) in enumerate(requests, 1):
            await ws.send_json({"id": i, "method": method, "params": args})
        for i, (_, args) in enumerate(requests, 1):
            reply = await ws.receive_json(timeout=3)
            self.assertEqual(reply, {"id": i, "result": [coin, args]})
        return len(requests)

    async def test_separate_chains_and_origins(self):
        config = ""
        for coin in ["btc", "xbt", "ltc"]:
            port = await self.upstream(coin)
            config += f'[{coin}]\nhost="127.0.0.1"\nport={port}\ntls=false\n'
        client = await self.start(config)
        for coin, version in [("btc", "1.4"), ("ltc", "1.4"), ("xbt", ["1.4", "1.8"]), ("xbt", "1.8")]:
            for origin in (CHROME, FIREFOX):
                async with client.ws_connect("/electrum/" + coin, origin=origin) as ws:
                    await self.exchange(ws, coin, version)

    async def test_direct_wss_with_verified_tls_upstream(self):
        ca = trustme.CA()
        cert = ca.issue_cert("127.0.0.1")
        ca.cert_pem.write_to_path(self.root / "ca.pem")
        cert.cert_chain_pems[0].write_to_path(self.root / "cert.pem")
        cert.private_key_pem.write_to_path(self.root / "key.pem")
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        cert.configure_cert(tls)
        port = await self.upstream("btc", tls)
        client = await self.start(f"""
[listen]
cert = "cert.pem"
key = "key.pem"
[btc]
host = "127.0.0.1"
port = {port}
ca = "ca.pem"
""")
        self.assertEqual(client.make_url("/").scheme, "https")
        trust = ssl.create_default_context(cafile=str(self.root / "ca.pem"))
        async with client.ws_connect("/electrum/btc", origin=CHROME, ssl=trust) as ws:
            await self.exchange(ws, "btc", "1.4")

    async def test_disabled_routes_and_invalid_origin(self):
        port = await self.upstream("btc")
        client = await self.start(f'[btc]\nhost="127.0.0.1"\nport={port}\ntls=false')
        for path, origin in [("xbt", CHROME), ("btc?test=1", FIREFOX), ("btc", "https://example.org")]:
            with self.assertRaises(WSServerHandshakeError) as error:
                await client.ws_connect("/electrum/" + path, origin=origin)
            self.assertEqual(error.exception.status, 403)
        self.assertFalse(self.requests)

    async def test_simulated_broadcast_forwarded_once(self):
        port = await self.upstream("btc")
        client = await self.start(f'[btc]\nhost="127.0.0.1"\nport={port}\ntls=false')
        async with client.ws_connect("/electrum/btc", origin=FIREFOX) as ws:
            n = await self.exchange(ws, "btc", "1.4")
            method = "blockchain.transaction.broadcast"
            await ws.send_json({"id": n + 1, "method": method, "params": ["00" * 64]})
            self.assertEqual((await ws.receive_json(timeout=3))["id"], n + 1)
            await ws.send_json({"id": n + 2, "method": method, "params": ["00" * 64]})
            self.assertEqual((await ws.receive(timeout=3)).type, WSMsgType.CLOSE)
        self.assertEqual(self.requests.count(("btc", method)), 1)

    def test_bad_settings_stop_startup(self):
        local = '[btc]\nhost="127.0.0.1"\nport=50001\ntls=false'
        for text in ["", "[other]", '[listen]\nhost="0.0.0.0"\n' + local,
                     '[listen]\ncert="no.pem"\n' + local, local.replace("50001", "65536"),
                     local.replace("127.0.0.1", "node.example"), local + "\nunknown=true"]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.config(text)
        self.assertEqual(self.config(local)[:3], ("127.0.0.1", 8796, None))
