**English** | [简体中文](03_最新突破_龙坐骑与三星副本与地图生态_202612.md)

# December 2026 Protocol & Gameplay Breakthroughs

> This document summarizes key reverse-engineering and server implementation breakthroughs verified after the November 28, 2026 handoff note (`01_双端协议与服务端架构交接_CN1044_INTL461.md`), all integrated and verified in `server/`:
> 1. Dragon mount rendering protocol & client crash root-cause fixes
> 2. Complete separation between 1★ normal dungeons and 3★ megadungeons (wing mini-boss seal damage reduction & `3/3` perfect-clear rewards)
> 3. Full captured dungeon integration, 16-biome landmark placement & checkerboard terrain removal

---

## 1. Dragon Mount Rendering & Client Crash Root Causes

Relevant modules: `server/world_state.py`, `server/primary_synth.py`

### 1.1 Fixing Invisible Dragon Mount Rendering
Earlier attempts that injected synthetic `SetClientMounted` or duplicate `CID=202` / `CID=66` payloads caused client state-machine conflicts, leaving mounted dragons invisible or glitching. Fixed via three protocol rules:
- **No synthetic `SetClientMounted` / duplicate `CID=202`/`CID=66` injection**: Mount activation follows client-initiated RPCs and clean `0x0C814638` (`ComponentDelta`) sequencing.
- **Separate dismount frame before skill execution**: When casting skills incompatible with mounted state (`primary_synth.py::handle_combat_skill`), `dismount_delta_comps` are emitted as an explicit preceding `0x0C814638` frame so combat animations and mount teardown never collide.
- **Strip mount `CID=738` (`SCID=369`) to `b"\x1e"`**: In `_strip_lp_mount_slot_blob()` (`world_state.py`), any `CID=738` (`SCID=369`) animation/stat payload embedded in a `collections/mount/...` slot blob is truncated cleanly to `b"\x1e"`, matching official live captures and making all dragon models and wing particles render properly.

### 1.2 Three Root Causes of Client Crashes on Dragon Mounts, `SetClass` & CN 1044 Login
Live tests revealed intermittent `Trove.exe` crashes when equipping two-headed dragons, fledgling dragons, switching classes (`SetClass`), or logging into CN `1.0.1044`. Tracing isolated three strict binary-format invariants:

1. **`CID=160` mount abilities MUST be placed into the exact `CID=66` slot declared by their `CID=130`**:
   - `_get_binfab_c130_slot()` and `_extract_mount_ability_slots()` (`world_state.py`) inspect each mount blueprint's `CID=160` ability references (`abilities/...`) and read each ability blueprint's own `CID=130` target slot (`24` = flight/glide, `29` = primary breath/cannon, `35` = secondary/two-headed breath slot).
   - Putting a slot-`35` secondary breath ability (e.g., two-headed dragon secondary cannon) into `CID=66` slot `29` triggers an out-of-bounds/type assertion crash inside the client.
2. **Do not force `friend_cannon` onto fledgling mounts**:
   - Mounts that do not declare a cannon ability inside `CID=160` must strictly receive only the slots returned by `_extract_mount_ability_slots()` without forced `friend_cannon` injection.
3. **All synthesized component/ability UIDs MUST be strictly positive even ZigZag UIDs (`_alloc_even_uid`)**:
   - Certain component UIDs in Trove use ZigZag varint encoding. Previously, forcing `| 1` generated odd unsigned ints that decoded as negative signed ZigZag values, crashing client deserialization during class swaps and login.
   - `build_comp202_and_slot_map()` now enforces `_alloc_even_uid()` (`u = int(candidate) & ~1`, `u > 0`, deduplicated by `u += 2`), audited across all 505 CN `1.0.1044` mounts and 1,209 Intl `1.0.461` mounts.

---

## 2. 1★ Normal Dungeons vs 3★ Megadungeons

Relevant modules: `server/world_terrain.py`, `server/world_state.py`, `server/primary_synth.py`

1. **Strict Tier-1 vs Tier-3 Template & Chest Separation**:
   - `resolve_chest_prefab()` (`world_state.py`) strictly separates `tier >= 3` epic/large chests (and recipe chests `gameplay/chest_quest_recipe_...`) from 1★ small dungeon chests.
2. **Guaranteed Wing Mini-Bosses & Boss Seal Damage Reduction (`3★`)**:
   - Every 3★ dungeon spawns 2 guaranteed wing mini-bosses (`cell_key` containing `dngminiboss`) alongside the main boss.
   - In `apply_mob_damage()` (`world_state.py`), while any wing mini-boss remains alive (`alive_miniboss_count(dungeon_id) > 0`), the 3★ main boss gains seal damage reduction `dr_mult = max(0.40, 1.0 - 0.30 * alive_mb)` (**30%** reduction with 1 alive, **60%** reduction with 2 alive).
   - Defeating a wing mini-boss breaks its seal stack and spawns a local `三星副Boss翼殿宝箱` (`tier=1`, `poi_eid=0`) without prematurely clearing the dungeon POI on the map.
3. **`3/3` Perfect-Clear Reward Scaling (`resolve_mob_kill` / `claim_loot_drop`)**:
   - Upon killing the 3★ main boss:
     - **`3/3` Perfect Clear (`perfect_3star=True`)**: Drops a `3/3` Perfect Megachest granting `1.80x` XP, `equip_count=5` ground 3D gear items with `rarity_boost=1`, **3x Chaos Chest**, **3x Forging Eye**, `cubits=200`, and `6x` Flux/Glim multiplier.
     - **Direct Boss Rush (`perfect_3star=False`)**: Drops a standard 3★ Megachest (`1.45x` XP, `equip_count=4` with `rarity_boost=1`, 2x Chaos Chest, 3x Forging Eye, `cubits=150`).
     - **1★ Dungeon**: Drops a small chest (`equip_count=2`, `rarity_boost=0`, 1x Forging Eye).
   - Dungeon respawns (`TROVE_DUNGEON_RESET_SEC`, default `900s`) reset mini-boss kill sets, boss/wing spawns, and POI completion state cleanly.

---

## 3. Captured Dungeons, 16 Biome Landmarks & Checkerboard Removal

Relevant modules: `server/world_terrain.py`, `server/world_designs.py`, `server/tools/merge_captured_structures.py`

1. **Full Captured World Templates & Micro-Decoration Corpus**:
   - `server/data/world_structures.json.gz` (stored in Git as 15 auto-reassembled chunks `world_structures.json.gz.part00`..`part14`) contains **53** captured dungeons (+ **2** recipe dungeons in `captured_recipe_dungeons.json.gz` = **55** runtime dungeons), **172** `e_*.blueprint` landmarks across **16** biomes (`8`–`16` per biome), 3 hub/spawn structures, and 5 `safe_scnt` entries.
   - `server/data/terrain_corpus.json.gz` provides **119** grounded micro-cell decoration stamps (`24` detail, `24` ruin/rock, `24` crystal, `24` tree, `23` outpost) placed cleanly on dry, obstacle-free surfaces.
   - `DUNGEON_GRID = 128` (`margin = 48`) guarantees zero dungeon overlap and wide walkable surface corridors between dungeons.
2. **Elimination of Checkerboard Ground Tiling Across All 16 Biomes**:
   - Removed parity-based XOR solid-color checkerboard floors in `world_terrain.py` and `world_designs.py`, replacing them with continuous multi-octave `_value_noise2d` surface strata, natural stone variations, and blended biome pathways.
