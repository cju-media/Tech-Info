#!/usr/bin/env python3
"""One-off (12/27/26): build title graphics options from an OW that isn't posted in cju-media/OW yet.

Runs main's auto_build.py with the held PDF added to the OW listing. HELD_OW_URL is where to
download it, HELD_OW_NAME its name, HELD_OW_SHA its git blob sha: the same sha it will have in
cju-media/OW, so posting it later doesn't build these again."""
import os
import sys

sys.path.insert(0, os.path.join(os.environ.get("GITHUB_WORKSPACE") or os.getcwd(), "fccla"))
import auto_build  # noqa: E402

listed, read = auto_build.list_ows, auto_build.gemini_fields


def list_ows():
    held = {"name": os.environ["HELD_OW_NAME"], "sha": os.environ["HELD_OW_SHA"],
            "download_url": os.environ["HELD_OW_URL"]}
    return [o for o in listed() if o["name"] != held["name"]] + [held]


def gemini_fields(page1, full):
    """This OW has no Sermon row. If Gemini names nobody either, use who leads the Reflection."""
    fields, note = read(page1, full)
    fields = dict(fields or {})
    if not fields.get("preacher"):
        fields["preacher"] = "Rev. Michael Lehman"
    return fields, note


auto_build.list_ows, auto_build.gemini_fields = list_ows, gemini_fields
auto_build.main()
