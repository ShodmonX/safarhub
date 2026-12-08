from __future__ import annotations

import os
import ipaddress

import uvicorn

from .app import create_app


def main():
    trusted = os.environ.get("ADMIN_TRUSTED_PROXY_IPS", "127.0.0.1").strip()
    for entry in trusted.split(","):
        entry = entry.strip()
        try:
            wildcard = entry == "*" or ipaddress.ip_network(entry, strict=False).prefixlen == 0
        except ValueError:
            wildcard = entry == "*"
        if wildcard:
            raise RuntimeError("wildcard proxy trust is not allowed")
    application = create_app()
    uvicorn.run(
        application, host="0.0.0.0", port=int(os.environ.get("ADMIN_PORT", "8088")),
        proxy_headers=os.environ.get("ADMIN_PROXY_HEADERS") == "1",
        forwarded_allow_ips=trusted,
        access_log=False,
    )


if __name__ == "__main__":
    main()
