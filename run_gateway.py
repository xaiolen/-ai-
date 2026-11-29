# -*- coding: utf-8 -*-
"""只启动本地网关：python run_gateway.py"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> int:
    sys.path.insert(0, str(ROOT))
    from xiaoying.config import load_config
    from xiaoying.gateway import GatewayServer

    cfg = load_config()
    cfg.setdefault("gateway", {})["enable"] = True
    srv = GatewayServer(cfg)
    url = srv.start()
    print(f"[gateway] {url}")
    print(f"[gateway] profile={cfg.get('active_profile')} token_file={srv.token_file}")
    print("[gateway] Ctrl+C 停止")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        srv.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
