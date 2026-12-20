# -*- coding: utf-8 -*-
r"""CLI client for the desktop-panel control endpoint.

Usage:
  python ctl.py --token-file <path> [--port 15173] status
  python ctl.py --token-file <path> [--port 15173] actions
  python ctl.py --token-file <path> [--port 15173] <action> [arg]
  python ctl.py --token-file <path> [--port 15173] --health

The token is read from the file created by the panel (never hard-coded).
Pure stdlib.
"""
import argparse
import json
import os
import sys
import urllib.request
import urllib.error


def call(port, token, path, payload=None):
    url = "http://127.0.0.1:%d%s" % (port, path)
    headers = {"X-Token": token}
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8", "replace"))
        except Exception:
            return {"ok": False, "err": "HTTP %s" % e.code}
    except Exception as e:
        return {"ok": False, "err": str(e)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--token-file", default="run/ui-ctl-token.txt")
    ap.add_argument("--port", type=int, default=15173)
    ap.add_argument("--health", action="store_true", help="liveness check, no token needed")
    ap.add_argument("action", nargs="?")
    ap.add_argument("arg", nargs="?", default="")
    args = ap.parse_args()

    if args.health:
        print(json.dumps(call(args.port, "", "/health"), ensure_ascii=False, indent=1))
        return
    try:
        with open(args.token_file, "r", encoding="utf-8") as f:
            token = f.read().strip()
    except Exception as e:
        print(json.dumps({"ok": False, "err": "token file: %s" % e}, ensure_ascii=False))
        sys.exit(1)
    if not args.action:
        print(json.dumps(call(args.port, token, "/actions"), ensure_ascii=False, indent=1))
        return
    if args.action == "status":
        print(json.dumps(call(args.port, token, "/status"), ensure_ascii=False, indent=1))
        return
    r = call(args.port, token, "/action", {"name": args.action, "arg": args.arg})
    print(json.dumps(r, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
