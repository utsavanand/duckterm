"""Run the account service: python -m duckterm.cloud.

Configuration comes from the environment so the VM's unit file holds it:
DUCKY_CLOUD_DB, DUCKY_CLOUD_URL (public https origin), GITHUB_CLIENT_ID,
GITHUB_CLIENT_SECRET, DUCKY_CLOUD_CERT and DUCKY_CLOUD_KEY, and optionally
DUCKY_CLOUD_PORT. Push notifications need APNS_KEY_FILE (the .p8 key), APNS_KEY_ID,
APNS_TEAM_ID and APNS_TOPIC (the app's bundle id); without them a Mac's notify
request gets 503. Sign in with Apple needs APPLE_KEY_FILE (a .p8 key with Sign in with
Apple enabled), APPLE_KEY_ID, APPLE_TEAM_ID, APPLE_BUNDLE_ID (the iPhone app) and
APPLE_SERVICES_ID (the Mac's browser sign-in); without them its routes get 503.
DUCKY_CLOUD_PLANS names the paid plans file (duckterm.cloud.plans); without it every
account is free.
DUCKY_CLOUD_PLAINTEXT=1 runs without TLS, for local tests only.
"""

import asyncio
import os
import ssl
from collections.abc import Mapping
from pathlib import Path

from duckterm.cloud.apns import APNs
from duckterm.cloud.apple import Apple
from duckterm.cloud.github import GitHub
from duckterm.cloud.plans import Plans
from duckterm.cloud.service import AccountService, serve
from duckterm.cloud.store import Store


def tls_context(environ: Mapping[str, str]) -> ssl.SSLContext | None:
    if environ.get("DUCKY_CLOUD_PLAINTEXT") == "1":
        return None
    if not environ.get("DUCKY_CLOUD_CERT") or not environ.get("DUCKY_CLOUD_KEY"):
        raise SystemExit(
            "Set DUCKY_CLOUD_CERT and DUCKY_CLOUD_KEY; DUCKY_CLOUD_PLAINTEXT=1 is for local tests"
        )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(environ["DUCKY_CLOUD_CERT"], environ["DUCKY_CLOUD_KEY"])
    return context


async def main() -> None:
    os.umask(0o077)
    context = tls_context(os.environ)
    store = Store(Path(os.environ["DUCKY_CLOUD_DB"]))
    github = GitHub(os.environ["GITHUB_CLIENT_ID"], os.environ["GITHUB_CLIENT_SECRET"])
    apns = (
        APNs(
            Path(os.environ["APNS_KEY_FILE"]),
            os.environ["APNS_KEY_ID"],
            os.environ["APNS_TEAM_ID"],
            os.environ["APNS_TOPIC"],
        )
        if os.environ.get("APNS_KEY_FILE")
        else None
    )
    apple = (
        Apple(
            Path(os.environ["APPLE_KEY_FILE"]),
            os.environ["APPLE_KEY_ID"],
            os.environ["APPLE_TEAM_ID"],
            os.environ["APPLE_BUNDLE_ID"],
            os.environ["APPLE_SERVICES_ID"],
        )
        if os.environ.get("APPLE_KEY_FILE")
        else None
    )
    plans = Plans.load(
        Path(os.environ["DUCKY_CLOUD_PLANS"]) if os.environ.get("DUCKY_CLOUD_PLANS") else None
    )
    service = AccountService(store, github, os.environ["DUCKY_CLOUD_URL"], apns, apple, plans)
    port = int(os.environ.get("DUCKY_CLOUD_PORT", "8443"))
    listener = await serve(service, "0.0.0.0", port, context)  # noqa: S104 - public service
    async with listener:
        await listener.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
