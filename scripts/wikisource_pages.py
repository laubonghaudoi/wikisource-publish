#!/usr/bin/env python3
"""Move a book already published in the main namespace to Index:/Page: plus transclusion."""
from __future__ import annotations

import argparse
import json
import sys

from mediawiki_client import MediaWikiError
from publisher.models import PublicationError
from publisher import pages_workflow as flow


def parser() -> argparse.ArgumentParser:
    main = argparse.ArgumentParser(description=__doc__)
    subs = main.add_subparsers(dest="command", required=True)
    make = subs.add_parser("prepare", help="Cut, compose and preview without writing to any wiki.")
    make.add_argument("--library", required=True)
    make.add_argument("--record", required=True)
    make.add_argument("--mapping", required=True)
    make.add_argument("--decisions", help="JSON of reviewed choices: 書影、加圖、主頁附圖、空白、頁首、頁碼表、已核.")
    make.add_argument("--previous-text", help="The Markdown that was published, when the library copy has been corrected since.")
    make.add_argument("--account", help="Wiki account that will publish; defaults to the one logged in now.")
    make.add_argument("--watch", action="append", help="Another user whose talk page also stops the run, e.g. the bot's owner.")
    push = subs.add_parser("publish", help="Write one stage of a prepared job.")
    push.add_argument("--stage", choices=("index", "pages", "main"), required=True)
    push.add_argument("--limit", type=int, default=0)
    push.add_argument("--gap", type=float, default=0, help="Seconds between writes; the floor depends on bot rights.")
    for sub in (make, push):
        sub.add_argument("--talk-seen", type=int, action="append", help="Current talk-page revision that a person has read and answered.")
        sub.add_argument("--recreate", action="append", help="Title an administrator has agreed may be created again after deletion.")
        sub.add_argument("--keep", action="append", help="張:修訂號 of someone else's version that a person has read and wants kept.")
        sub.add_argument("--adopt", action="append", help="張:修訂號 of someone else's version that a person has read and that our corrected text replaces.")
    check = subs.add_parser("verify", help="Read the live edition back and compare it.")
    for sub in (make, push, check):
        sub.add_argument("--workdir", required=True)
        sub.add_argument("--credentials", help="Credential file; defaults to the usual account.")
    return main


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        result = getattr(flow, args.command)(args)
    except (PublicationError, MediaWikiError, ValueError) as error:
        print(f"停手：{error}", file=sys.stderr)
        return 1
    shown = {k: v for k, v in result.items() if k not in ("pages", "files", "contents", "page_revisions")}
    print(json.dumps(shown, ensure_ascii=False, indent=1))
    return 1 if result.get("blockers") or result.get("ok") is False else 0


if __name__ == "__main__":
    raise SystemExit(main())
