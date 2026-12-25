"""One-click desktop launcher for frozen CutLoom builds (no Python install required)."""

from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser

import uvicorn

from cutloom.server import create_app


def _find_free_port(preferred: int = 8765) -> int:
    for port in [preferred, *range(preferred + 1, preferred + 20), 0]:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", port))
                return int(sock.getsockname()[1])
            except OSError:
                continue
    return preferred


def _run_self_test() -> int:
    import cutloom
    from cutloom import embroidery as _emb  # noqa: F401
    from cutloom.cam import cutprep as _cutprep  # noqa: F401
    from cutloom.cam import exporters as _exporters  # noqa: F401
    from fastapi.testclient import TestClient

    app = create_app()
    client = TestClient(app)

    r_root = client.get("/")
    assert r_root.status_code == 200 and "CutLoom" in r_root.text, f"/ failed: {r_root.status_code}"

    r_health = client.get("/api/health")
    assert r_health.status_code == 200, f"/api/health failed: {r_health.status_code}"

    r_demos = client.get("/api/demos")
    demos = r_demos.json()
    assert r_demos.status_code == 200 and isinstance(demos, list) and len(demos) == 4, (
        f"/api/demos failed: {r_demos.status_code}"
    )

    r_pal = client.get("/api/palettes")
    assert r_pal.status_code == 200 and len(r_pal.json()["palettes"]) == 5, (
        f"/api/palettes failed: {r_pal.status_code}"
    )

    r_grad = client.post("/api/demos/gradient_sticker", json={"width_mm": 80})
    assert r_grad.status_code == 200, f"demo run failed: {r_grad.text[:200]}"

    r_emb = client.post(
        "/api/embroidery",
        json={"job_id": r_grad.json()["job_id"], "palette": "none"},
    )
    assert r_emb.status_code == 200 and r_emb.json()["stats"]["stitch_count"] > 0, (
        f"embroidery failed: {r_emb.text[:200]}"
    )

    r_jef = client.get(r_emb.json()["downloads"]["jef"])
    assert r_jef.status_code == 200 and len(r_jef.content) > 0, (
        f"JEF download failed: {r_jef.status_code}"
    )

    print(
        f"CUTLOOM_EXE_SELF_TEST_OK version={cutloom.__version__} "
        f"demos={len(demos)} stitches={r_emb.json()['stats']['stitch_count']}"
    )
    return 0


def _wait_for_health(url: str, timeout_s: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/api/health", timeout=1.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.2)
    return False


def main() -> None:
    parser = argparse.ArgumentParser(description="CutLoom local desktop launcher")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8765")))
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()

    if args.self_test:
        sys.exit(_run_self_test())

    port = _find_free_port(args.port)
    url = f"http://127.0.0.1:{port}"
    app = create_app()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)

    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    ready = _wait_for_health(url)
    print("=" * 56)
    print(f"  CutLoom is running at: {url}")
    print("  Keep this window open while using CutLoom.")
    print("  Press Ctrl+C or close this window to stop.")
    print("=" * 56, flush=True)

    if ready and not args.no_browser:
        webbrowser.open(url)

    try:
        while thread.is_alive():
            thread.join(timeout=0.5)
    except KeyboardInterrupt:
        server.should_exit = True
        thread.join(timeout=5.0)


if __name__ == "__main__":
    main()
