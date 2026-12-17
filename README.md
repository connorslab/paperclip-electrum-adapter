# Paperclip Electrum Adapter

Connect [Paperclip DEX Wallet](https://github.com/connorslab/paperclip-dex-wallet#connect-your-own-electrum-server) to your own **BTC, XBT or LTC** Electrum server from Chromium-based browsers or Firefox. Run the adapter on your node. There is no desktop helper.

**Already have a secure WebSocket (WSS) listener?** Use it directly in the wallet. You need this adapter only if your server offers ordinary Electrum TCP or TLS. Adding `wss://` to a TCP or TLS address alone won't work.

```text
DEX Wallet  →  secure WebSocket  →  adapter  →  your Electrum server
```

The adapter translates the connection. Your server must already index the right chain and provide block headers, address history, unspent outputs, transaction data, proofs and fees. Bitcoin Core RPC alone won't work. XBT needs a Bitcoin Blake2b index with extended headers. See the [wallet compatibility table](https://github.com/connorslab/paperclip-dex-wallet/blob/main/server/README.md#compatibility).

## Quick start

You need Python 3.11 or newer, your Electrum server's **host and port**, and a hostname with a certificate trusted by your browser. Keep the service on your LAN or VPN. The adapter checks the extension origin, but it has no user login.

### 1. Install on your node

Run these commands in a shell on the node. On Windows use `py -3` for `python3`, `.venv\Scripts\python.exe` for `.venv/bin/python` and `Copy-Item` for `cp`.

```sh
git clone https://github.com/connorslab/paperclip-electrum-adapter.git
cd paperclip-electrum-adapter
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp config.example.toml config.toml
```

### 2. Choose your coins

Edit [the example configuration](config.example.toml) in your local copy named `config.toml`. Keep only the sections for servers you run. Each coin gets its own path. The browser cannot choose a different upstream.

| Section | Wallet setting | Path |
| --- | --- | --- |
| `[btc]` | Bitcoin | `/electrum/btc` |
| `[xbt]` | Bitcoin Blake2b | `/electrum/xbt` |
| `[ltc]` | Litecoin | `/electrum/ltc` |

For example, if your Bitcoin Electrum server listens on local TCP port 50001, use this section.

```toml
[btc]
host = "127.0.0.1"
port = 50001
tls = false
```

Use the actual Electrum port for each coin. Plain TCP is limited to `127.0.0.1` or `::1`. For a separate machine, use its certificate hostname and Electrum **TLS** port. TLS verification is enabled by default. If you use a private certificate authority, set `ca = "private-ca.pem"` in that coin's section. File paths are relative to the config file.

### 3. Choose how the wallet connects

**Option A · Let the adapter provide WSS.** Replace the existing `[listen]` section. Use your node's LAN or VPN address and the certificate files for its hostname. Restrict access to your private network. The private key here is for the web server. No wallet keys or recovery words are needed.

```toml
[listen]
host = "192.0.2.10"
port = 8796
cert = "fullchain.pem"
key = "privkey.pem"
```

**Option B · Use an existing HTTPS reverse proxy.** Leave the default listener on `127.0.0.1:8796`. Have the proxy on the same node handle TLS and forward WebSocket upgrades. For nginx, put this block inside a private HTTPS server. Keep the path and Origin header intact.

```nginx
location /electrum/ {
    access_log off;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Cookie "";
    proxy_set_header Authorization "";
    proxy_pass http://127.0.0.1:8796;
}
```

### 4. Start the adapter

```sh
.venv/bin/python electrum.py --check
.venv/bin/python electrum.py
```

The first command validates settings and certificate files offline. The second keeps the adapter running in the foreground. Use `--config /path/to/config.toml` for a different file. Restart the adapter after editing settings or renewing certificates.

### 5. Connect the wallet

Open **Connections**, pick **Custom Electrum** for your coin and replace `node.example` with the hostname on your certificate.

| Connection | Example for BTC |
| --- | --- |
| Direct WSS on port 8796 | `wss://node.example:8796/electrum/btc` |
| HTTPS proxy on port 443 | `wss://node.example/electrum/btc` |

Choose **Test**, compare the block height with your synced node and choose **Save connections**. Repeat with the matching path for each enabled coin. Use the full URL so the wallet knows which path to request.

## Troubleshooting

- **Can't connect** — Check your LAN or VPN, certificate trust, hostname and WSS port. The example IP and hostname are placeholders.
- **Wrong chain or missing headers** — Check the coin path and its upstream index. BTC and XBT need separate servers.
- **History, outputs or fees unavailable** — Check that the index is synced and supports the wallet's Electrum methods. A pruned server may lack older transactions or proofs.

## Privacy and testing

The adapter sees script hashes and signed transactions in transit. It disables access logs and does not store a wallet or retry broadcasts. Check your proxy and Electrum server's logging settings separately. The wallet still uses independent public services for swap verification.

Run `.venv/bin/python -m pip install -r requirements-test.txt` and `.venv/bin/python -m unittest -v` to test locally. Tests use disposable certificates, simulated wallet requests and loopback Electrum fixtures. No live wallet or funds are used.
