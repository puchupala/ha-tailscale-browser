#!/usr/bin/env python3
"""Check the backup_exclude patterns of the app against sample paths (run by backup-excludes.sh).

Uses the rule the Supervisor applies: each pattern is matched with pathlib against the end of the
full path, and an excluded folder is skipped together with everything under it.
"""
import re
import sys
from pathlib import PurePath

CONFIG = sys.argv[1] if len(sys.argv) > 1 else "/config.yaml"
text = open(CONFIG, encoding="utf-8").read()
block = re.search(r"^backup_exclude:\n((?:  - .*\n)+)", text, re.M)
if not block:
    sys.exit("no backup_exclude list found in " + CONFIG)
patterns = [line.strip()[2:].strip().strip('"') for line in block.group(1).splitlines()]
print(f"{len(patterns)} patterns:", ", ".join(patterns))

# Where the Supervisor sees the app's /config folder.
ROOT = PurePath("/data/app_configs/abcd1234_tailscale_browser")


def excluded(rel: str) -> bool:
    """True when the path, or any folder above it inside the app folder, matches a pattern."""
    parts = PurePath(rel).parts
    return any(
        ROOT.joinpath(*parts[:i]).match(pattern)
        for i in range(1, len(parts) + 1)
        for pattern in patterns
    )


MUST_EXCLUDE = [
    "profile/Default/Cache/Cache_Data/f_000001",
    "profile/Default/Code Cache/js/index",
    "profile/Default/GPUCache/data_1",
    "profile/Default/Service Worker/CacheStorage/abc/def/0_0",
    "profile/Default/Service Worker/ScriptCache/index",
    "profile/component_crx_cache/some.crx3",
    "profile/WasmTtsEngine/20260101.1/voices.bin",
    "profile/GPUPersistentCache/GPUCache/data_0",
    "profile/Default/DawnWebGPUCache/data_1",
    "profile/Default/DawnGraphiteCache/data_1",
    "profile/GrShaderCache/data_1",
    "profile/ShaderCache/data_1",
    ".cache/ms-playwright/browsers.json",
    ".XDG/wayland-0",
]
MUST_KEEP = [
    "profile/Default/Cookies",
    "profile/Default/Network/Cookies",
    "profile/Default/Login Data",
    "profile/Default/History",
    "profile/Default/Preferences",
    "profile/Default/Local Storage/leveldb/000003.log",
    "profile/Default/IndexedDB/https_example.com_0.indexeddb.leveldb/000003.log",
    "profile/Default/Service Worker/Database/000003.log",
    "profile/Default/Sessions/Session_1",
    "profile/Default/Extension State/000003.log",
    "profile/Local State",
    ".config/labwc/autostart",
    "ssl/cert.pem",
]

fails = 0
for rel in MUST_EXCLUDE:
    ok = excluded(rel)
    fails += not ok
    print("PASS" if ok else "FAIL", " left out of backups:", rel)
for rel in MUST_KEEP:
    ok = not excluded(rel)
    fails += not ok
    print("PASS" if ok else "FAIL", " kept in backups:    ", rel)

print("ALL BACKUP EXCLUSION CHECKS PASSED" if not fails else f"{fails} check(s) FAILED")
sys.exit(1 if fails else 0)
