#!/usr/bin/env python3
"""Expand Server/data/synth_templates/ai_players_461.json from captured 0x0E3E4612 RemotePlayers."""

from __future__ import annotations

import base64
import json
import os
import re
import sys
import zlib

SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

import primary_codec as pc
import twn_stream

OUT_PATH = os.path.join(SERVER_DIR, "data", "synth_templates", "ai_players_461.json")
CAP_FILES = [
    os.path.join(SERVER_DIR, "world_assets", "adventure2_live_primary.raw"),
    os.path.join(SERVER_DIR, "world_assets", "hub_live_primary.raw"),
    os.path.join(SERVER_DIR, "world_assets", "adventure_primary.raw"),
    os.path.join(SERVER_DIR, "world_assets", "adventure_live_primary.raw"),
]


def _extract_remote_players(raw_path: str) -> list[dict]:
    if not os.path.isfile(raw_path):
        return []
    plains = twn_stream.decrypt_frames(open(raw_path, "rb").read())
    z = zlib.decompressobj(15)
    out: list[dict] = []
    for _fl, fr in plains:
        bf = twn_stream.strip_padding(fr)
        if _fl & 1:
            try:
                bf = z.decompress(bf) if bf else b""
            except Exception:
                break
        for mid, body in twn_stream.parse_messages(bf):
            if mid != 0x0E3E4612 or len(body) < 120:
                continue
            # Scan candidate zlib headers inside TWN field 1
            for zsig in (b"\x78\x01", b"\x78\x9c", b"\x78\xda"):
                pos = 0
                while True:
                    idx = body.find(zsig, pos)
                    if idx < 0:
                        break
                    try:
                        raw = zlib.decompressobj(15).decompress(body[idx:])
                        if len(raw) >= 4000:
                            eb = pc.decode_entity_blob(raw)
                            cids = {c.cid for c in eb.components}
                            if 0 in cids and 23 in cids and 40 in cids:
                                skels = re.findall(rb"([a-z0-9_]+\.skeleton\.gr2)", raw)
                                if skels:
                                    skel = skels[0].decode("ascii", "ignore")
                                    ck = skel.replace(".skeleton.gr2", "")
                                    out.append({
                                        "skeleton": skel,
                                        "class_key": ck,
                                        "orig_eid": int(eb.eid),
                                        "raw_len": len(raw),
                                        "eb_b64": base64.b64encode(raw).decode("ascii"),
                                    })
                                    idx = len(body)
                                    break
                    except Exception:
                        pass
                    pos = idx + 1
                if idx >= len(body):
                    break
    return out


def main() -> None:
    existing = []
    if os.path.isfile(OUT_PATH):
        existing = list(json.load(open(OUT_PATH, "r", encoding="utf-8")).get("templates") or ())
    merged: list[dict] = list(existing)
    seen_eids = {int(t.get("orig_eid", 0)) for t in merged if t.get("orig_eid")}
    seen_sig = {(t.get("class_key"), int(t.get("raw_len", 0))) for t in merged}

    for cap in CAP_FILES:
        for rec in _extract_remote_players(cap):
            eid = int(rec["orig_eid"])
            sig = (rec["class_key"], int(rec["raw_len"]))
            if eid in seen_eids or sig in seen_sig:
                continue
            seen_eids.add(eid)
            seen_sig.add(sig)
            merged.append(rec)
            if len(merged) >= 36:
                break
        if len(merged) >= 36:
            break

    # Guarantee never shrinking below existing baseline
    if len(merged) < len(existing):
        merged = existing

    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump({"templates": merged}, f, indent=2)
    print(f"[harvest_ai_players] saved {len(merged)} templates (was {len(existing)}) -> {OUT_PATH}")


if __name__ == "__main__":
    main()
