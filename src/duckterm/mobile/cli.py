"""Local owner controls for the invited read-only phone pilot."""

import argparse
import base64
import hashlib
import ipaddress
import json
import platform
import re
import ssl
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from duckterm.helpers import instance
from duckterm.helpers.private_files import private_read, private_write
from duckterm.mobile.grants import Grants


def address(value: str) -> str:
    ip = ipaddress.ip_address(value)
    networks = (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "127.0.0.0/8",
        "fc00::/7",
        "::1/128",
    )
    if not any(ip in ipaddress.ip_network(network) for network in networks):
        raise ValueError("Use this Mac's private network IP or loopback address")
    return str(ip)


def local_name(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.local", value):
        raise ValueError("Ducky needs this Mac's Bonjour .local hostname")
    return value.lower()


def configure(
    directory: Path,
    host: str,
    port: int,
    *,
    replace: bool = False,
    hostname: str | None = None,
    interface: str | None = None,
) -> None:
    host = address(host)
    if hostname is not None:
        hostname = local_name(hostname)
    if interface is not None and not re.fullmatch(r"en[0-9]+", interface):
        raise ValueError("Ducky needs a physical Wi-Fi or Ethernet interface")
    if not 1024 <= port <= 65535:
        raise ValueError("Ducky port must be between 1024 and 65535")
    if (directory / "ducky-cert.pem").exists() and not replace:
        raise ValueError(
            "This host already has a Ducky identity; use enable to resume it, or "
            "setup --replace to change its address/certificate and require phones to pair again"
        )
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    # OpenSSL only creates the local TLS identity. The running server remains
    # Python stdlib; neither generation nor use contacts an external service.
    with tempfile.TemporaryDirectory(dir=directory) as temporary:
        root = Path(temporary)
        config = root / "openssl.cnf"
        names = f"IP:{host}" + (f",DNS:{hostname}" if hostname else "")
        config.write_text(
            "[req]\ndistinguished_name=dn\nx509_extensions=ext\nprompt=no\n"
            f"[dn]\nCN=Ducky\n[ext]\nsubjectAltName={names}\n"
            "basicConstraints=critical,CA:FALSE\n"
            "keyUsage=critical,digitalSignature,keyEncipherment\n"
            "extendedKeyUsage=serverAuth\n"
        )
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-sha256",
                "-nodes",
                "-days",
                "365",
                "-config",
                str(config),
                "-keyout",
                str(root / "key.pem"),
                "-out",
                str(root / "cert.pem"),
            ],
            check=True,
            capture_output=True,
            timeout=30,
        )
        # Generate successfully before invalidating working access. After this
        # point any interrupted replacement stays disabled until retried.
        (directory / "ducky-bridge.json").unlink(missing_ok=True)
        if replace:
            Grants(directory).reset()
        private_write(directory / "ducky-key.pem", (root / "key.pem").read_text())
        private_write(directory / "ducky-cert.pem", (root / "cert.pem").read_text())
    settings: dict[str, Any] = {"version": 1, "address": host, "port": port}
    if hostname:
        settings["hostname"] = hostname
    if interface:
        settings.update(interface=interface, family=ipaddress.ip_address(host).version)
    private_write(directory / "ducky-host.json", json.dumps(settings))
    enable(directory)


def enable(directory: Path) -> None:
    raw = private_read(directory / "ducky-host.json")
    if not raw:
        raise ValueError("Run duckterm ducky setup first")
    config = json.loads(raw)
    address(config["address"])
    if config.get("hostname") is not None:
        local_name(config["hostname"])
    private_write(directory / "ducky-bridge.json", raw)


def invitation_payload(directory: Path) -> dict[str, Any]:
    raw = private_read(directory / "ducky-bridge.json")
    if not raw:
        raise ValueError("Ducky is disabled; enable it before creating an invitation")
    config = json.loads(raw)
    host = local_name(config["hostname"]) if config.get("hostname") else address(config["address"])
    certificate = ssl.PEM_cert_to_DER_cert((directory / "ducky-cert.pem").read_text())
    payload = {
        "version": 1,
        **Grants(directory).invite(),
        "url": f"https://{'[' + host + ']' if ':' in host else host}:{config['port']}",
        "certificate_sha256": hashlib.sha256(certificate).hexdigest(),
    }
    if config.get("tls_name"):
        payload["tls_name"] = address(config["tls_name"])
    return payload


def invitation_link(payload: dict[str, Any]) -> str:
    return "ducky://pair?invite=" + base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":")).encode()
    ).decode().rstrip("=")


def invitation(directory: Path) -> str:
    return invitation_link(invitation_payload(directory))


def add_parser(sub: Any) -> None:
    parser = sub.add_parser("ducky", help="configure invited read-only phone access")
    commands = parser.add_subparsers(dest="ducky_command", required=True)
    setup = commands.add_parser(
        "setup", help="create a local TLS identity and enable the phone bridge"
    )
    setup.add_argument("--address", required=True, help="this Mac's private network IP")
    setup.add_argument("--port", type=int, default=4430)
    setup.add_argument(
        "--replace",
        action="store_true",
        help="replace the TLS identity/address and revoke all phones and invitations",
    )
    pair = commands.add_parser("pair", help="pair an iPhone with a QR code and explicit approval")
    pair.add_argument("--address", help="choose this Mac's private IP when detection is ambiguous")
    pair.add_argument(
        "--port", type=int, help="phone listener port (reuse the existing port by default)"
    )
    pair.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
    for name in ("enable", "disable", "invite", "devices"):
        commands.add_parser(name)
    # Account sign-in is in development behind the ducky_remote flag.
    signin = commands.add_parser("signin", help=argparse.SUPPRESS)
    signin.add_argument("--name")
    signin.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
    signin.add_argument("--apple", action="store_true", help=argparse.SUPPRESS)
    commands.add_parser("signout", help=argparse.SUPPRESS)
    commands.add_parser("account", help=argparse.SUPPRESS)
    # The Mac app's account screens: phones waiting on this Mac, and one approval.
    commands.add_parser("claims", help=argparse.SUPPRESS).add_argument(
        "--json", action="store_true"
    )
    claim = commands.add_parser("claim", help=argparse.SUPPRESS)
    claim.add_argument("device_id")
    claim.add_argument("--json", action="store_true")
    for name in ("approve", "revoke"):
        commands.add_parser(name).add_argument("device_id")


def account_command(directory: Path, args: argparse.Namespace) -> int:
    from duckterm import editions
    from duckterm.mobile import account, account_stream

    if not editions.configured(prefer_saved=True).includes("ducky_remote"):
        print("duckterm: Ducky accounts are in development (flag ducky_remote)", file=sys.stderr)
        return 1
    name = getattr(args, "name", None) or platform.node().removesuffix(".local") or "Mac"
    if args.ducky_command == "claims":
        return account_stream.claims_json(directory)
    if args.ducky_command == "claim":
        return account_stream.claim_json(directory, args.device_id)
    if args.ducky_command == "signin" and args.json:
        return account_stream.signin_json(directory, name, apple=args.apple)
    if args.ducky_command == "signin" and args.apple:
        import webbrowser

        def say(url: str) -> None:
            print(f"Finish signing in with Apple in your browser: {url}")
            webbrowser.open(url)

        signed_in = account.sign_in_apple(directory, name, say=say)
        print("Signed in with Apple. Phones on this account can now find this Mac.")
        print("Each new phone still needs your approval here.")
    elif args.ducky_command == "signin":
        signed_in = account.sign_in(directory, name)
        print(f"Signed in as {signed_in['login']}. Phones on this account can now find this Mac.")
        print("Each new phone still needs your approval here.")
    elif args.ducky_command == "signout":
        account.sign_out(directory)
        print("Signed out. Phones already allowed keep working until you remove them.")
    else:
        current = account.load(directory)
        print(
            json.dumps(
                (
                    {key: current[key] for key in ("login", "account_id", "device_id", "cloud_url")}
                    if current
                    else None
                ),
                indent=2,
            )
        )
    return 0


def run(args: argparse.Namespace) -> int:
    directory = instance.home()
    grants = Grants(directory)
    try:
        if args.ducky_command == "pair":
            if getattr(args, "json", False):
                from duckterm.mobile.pairing_stream import pair_json

                return pair_json(directory, selected_address=args.address, port=args.port)
            from duckterm.mobile.pairing import pair

            return pair(directory, selected_address=args.address, port=args.port)
        if args.ducky_command in {"signin", "signout", "account", "claims", "claim"}:
            return account_command(directory, args)
        if args.ducky_command == "setup":
            configure(directory, args.address, args.port, replace=args.replace)
            if args.replace:
                print("Ducky identity replaced. Previous phones and invitations are revoked.")
                print("Create a new invitation and pair your iPhone again.")
            else:
                print("Ducky enabled. Its separate TLS listener starts while Duckterm is running.")
        elif args.ducky_command == "enable":
            enable(directory)
            print("Ducky enabled.")
        elif args.ducky_command == "disable":
            (directory / "ducky-bridge.json").unlink(missing_ok=True)
            print("Ducky access disabled.")
        elif args.ducky_command == "invite":
            print(invitation(directory))
            print(
                "Private, single-use invitation; expires in ten minutes. "
                "Review duckterm ducky devices and approve the phone's matching ID.",
                file=sys.stderr,
            )
        elif args.ducky_command == "devices":
            print(json.dumps(grants.devices(), indent=2))
        elif args.ducky_command == "approve":
            # A signed-in phone can ask from anywhere, so allowing one needs the
            # owner at the Mac: the Pair iPhone window asks for Touch ID.
            if any(d["id"] == args.device_id and d.get("account") for d in grants.devices()):
                raise ValueError("Allow phones from your account in DuckTerm's Pair iPhone window")
            grants.approve(args.device_id)
            print("Read-only folder and session status access approved.")
        elif args.ducky_command == "revoke":
            grants.revoke(args.device_id)
            print("Device access revoked.")
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"duckterm: {exc}", file=sys.stderr)
        return 1
