"""Build loot_locations.json - where in the universe an item can be looted.

Purchasing is deliberately out of scope; shop availability comes from the UEX
pipeline (see TODO_SHOP_INFORMATION.md) and is a separate join key.

The file has three sections so it stays navigable and doesn't blow up
combinatorially. A common attachment matches ~250 container configs and a
preset is placed in many socpaks, so writing the full cross product per item
would multiply into hundreds of thousands of rows:

  presets   slot preset -> where it is physically placed (socpak, body, system)
  items     item -> which presets/configs can roll it, grouped per preset
  actors    NPC/corpse loot tables -> items, for lootable bodies

An item's answer is `items[uuid].sources` joined against `presets`. `reachable`
and `blockedBy` are carried explicitly: an empty source list is otherwise
ambiguous between "not loot" and "gated behind something", and the difference
matters - see the Stoic Suppressor case, which is tagged for the Storm Breaker
locations but which no attachment pool there re-admits.
"""

import collections
import os
import re

from ..loot_match import TagIndex, LootModel
from ..npc_loadouts import LoadoutFiles, NpcLoadouts
from ..npc_locations import SpawnResolver, system_tags, template_name
from ..socpak_parser import build_socpak_loot_index, resolve_placements
from ..utils import resolve_name

# `LootGeneration > CanGenerateAsLoot` - the flag CIG sets on anything the
# loot generator is allowed to produce. Used to bound the item sweep.
_CAN_LOOT_PATH = "LootGeneration > CanGenerateAsLoot"
_LOOT_TAG_PREFIX = "LootGeneration"
_EVENT_PATH = "LootGeneration > Event"

# Placement containers are `pu/system/<system>/...`, but the depth varies: a
# body sits directly under the system (`pyro/pyro4.socpak`) while placed
# instances nest below it with a GUID suffix
# (`stanton/stanton1/ugf/sand_drug_001_{...}.socpak`).
_SYSTEM_SOCPAK_RE = re.compile(r"^pu/system/([a-z0-9_]+)/(.+)\.socpak$")
_INSTANCE_SUFFIX_RE = re.compile(r"_\{[0-9a-f-]+\}$")


def _body_name(body_key, translations):
    """Resolve a system-container path segment to its in-game name.

    CIG keys bodies directly: `Pyro1=Pyro I`, `Pyro4=Pyro IV`,
    `Stanton1=Hurston`. Returns None when the segment isn't a known body, so
    the caller can try the next one up the path.
    """
    for candidate in (body_key.capitalize(), body_key.title(), body_key):
        got = translations.get(candidate)
        if got:
            return got
    return None


def _location(system_socpak, translations):
    """Map a system-container path to (system, body).

    Walks from the most specific path segment outwards and takes the first one
    the localisation knows as a body. That turns
    `pu/system/stanton/stanton1/ugf/sand_drug_001_{guid}.socpak` into Hurston,
    while leaving genuinely body-less containers (asteroid rings, Lagrange
    clouds) flagged unresolved instead of mislabelled.
    """
    m = _SYSTEM_SOCPAK_RE.match(system_socpak)
    if not m:
        return {"system": "", "body": "", "container": system_socpak, "resolved": False}
    system, rest = m.group(1), m.group(2).split("/")
    candidates = [_INSTANCE_SUFFIX_RE.sub("", rest[-1])] + list(reversed(rest[:-1]))
    for candidate in candidates:
        name = _body_name(candidate, translations)
        if name:
            return {"system": system.capitalize(), "body": name,
                    "container": system_socpak, "resolved": True}
    return {"system": system.capitalize(), "body": candidates[0],
            "container": system_socpak, "resolved": False}


# Item types an NPC wears that are part of its body rather than gear: these
# are never lootable, and listing them would bury the real answers.
_BODY_TYPE_PREFIXES = ("Char_Body", "Char_Head", "Char_Hair", "Char_Lens",
                       "Char_Skin", "Char_Flair",
                       # Teeth and creature collars sit on this accessory port
                       "Char_Accessory_Head",
                       # The NPC's own mobiGlas is not something you can take
                       "MobiGlas")
_BODY_TYPES = {("Display", "Personal")}


def _is_gear(meta):
    """True for items a player can take off a downed NPC."""
    attach = meta.get("attachDef") or {}
    item_type = attach.get("type") or ""
    if (item_type, attach.get("subType") or "") in _BODY_TYPES:
        return False
    return bool(item_type) and not item_type.startswith(_BODY_TYPE_PREFIXES)


def _worn_sources(loot, tag_path, item_meta, cache_dir):
    """Resolve every actor's default loadout to lootable gear.

    Returns (worn_by, npc_loadouts): item guid -> number of NPC types that
    wear or carry it, and actor className -> its gear list. The per-actor
    detail lives only in npc_loadouts: interning it into sourceSets would make
    nearly every set unique (a chance per actor) and grow the file fivefold.
    See npc_loadouts for the model and why chances are estimates.
    """
    files = LoadoutFiles(os.path.join(cache_dir, "Data"))
    npc = NpcLoadouts(loot, tag_path, files)
    guid_by_class = {m["className"].lower(): g for g, m in item_meta.items()
                     if m.get("className")}

    worn_by = collections.Counter()
    npc_out = {}
    for actor_guid, actor in sorted(npc.actors().items(), key=lambda kv: kv[1]["className"]):
        gear = []
        for cls, info in npc.resolve(actor_guid).items():
            guid = guid_by_class.get(cls.lower())
            if not guid or not _is_gear(item_meta[guid]):
                continue
            chance = round(info["chance"], 4)
            gear.append({"item": item_meta[guid]["className"], "group": info["group"],
                         "chance": chance})
            worn_by[guid] += 1
        if gear:
            npc_out[actor["className"]] = sorted(gear, key=lambda g: (g["group"], g["item"]))
    print(f"  NPC loadouts: {len(npc_out)}/{len(npc.actors())} actors with gear, "
          f"{len(worn_by)} items worn or carried, {len(files)} loadout files, "
          f"{len(npc.missing_files)} referenced files missing")
    return worn_by, npc_out


def _npc_locations(loot, tag_path, translations, socpak_index):
    """Where each actor spawns, and which missions spawn it.

    Returns (templates_out, npc_locations, missions_out, npc_missions):

      templates_out   location template className -> name, placed bodies and
                      the systems its own tags name
      npc_locations   actor className -> location templates that request it
                      ("template", "spawn": how) and socpaks that place it
                      directly ("socpak", "count", "places")
      missions_out    mission GUID / contract id -> kind, name, title, giver
      npc_missions    actor className -> missions that spawn it ("mission",
                      "via": how, "inferred" when tied by folder name only)

    Templates and missions are stored once and referenced, since a faction's
    actors share most of them. See npc_locations for the four chains and the
    match rule.
    """
    resolver = SpawnResolver(loot, tag_path)
    actor_name = {g: a["className"] for g, a in resolver.actors.items()}
    # Lootable corpses are not actors (no AI), but they are placed in layouts
    # the same way, so chain 4 finds them too.
    corpse_name = {g: e["className"] for g, e in loot.get("entityLoot", {}).items()
                   if g not in actor_name}
    templates = loot.get("locationTemplates", {})

    hosts = collections.defaultdict(dict)          # template guid -> {socpak: n}
    for socpak, found in socpak_index.get("templates", {}).items():
        for guid, n in found.items():
            hosts[guid][socpak] = n
    nodes = list(socpak_index.get("templates", {})) + list(socpak_index.get("entities", {}))
    placed = resolve_placements(socpak_index, nodes=nodes)

    def bodies(socpaks):
        by_body = collections.Counter()
        for socpak, n in socpaks.items():
            for system, mult in placed.get(socpak, {}).items():
                loc = _location(system, translations)
                body = loc["body"] if loc["resolved"] else f"{loc['body']} (unnamed)"
                by_body[(loc["system"], body)] += n * mult
        return [{"system": s, "body": b, "instances": c}
                for (s, b), c in sorted(by_body.items())]

    npc_loc = collections.defaultdict(list)
    used = set()
    for guid, rec in templates.items():
        for actor, how in resolver.resolve(rec, rec.get("aiSpawnTags", [])).items():
            npc_loc[actor_name[actor]].append({"template": rec["className"],
                                               "spawn": sorted(how)})
            used.add(guid)

    # Chain 4: actors placed straight into a socpak layout.
    unplaced_hosts = collections.defaultdict(set)   # actor guid -> mission socpaks
    for socpak, found in socpak_index.get("entities", {}).items():
        where = bodies({socpak: 1})
        for actor, n in found.items():
            name = actor_name.get(actor) or corpse_name.get(actor)
            if not name:
                continue
            npc_loc[name].append({"socpak": socpak, "count": n, "places": where})
            if not where and actor in actor_name:
                unplaced_hosts[actor].add(socpak)

    def text(raw):
        return resolve_name(raw, translations) if raw else ""

    missions_out = {}
    npc_mis = collections.defaultdict(dict)        # actor name -> {id: entry}

    def add(actor, mid, how, inferred=False):
        entry = npc_mis[actor_name[actor]].setdefault(mid, {"mission": mid, "via": set()})
        entry["via"].update(how)
        if inferred:
            entry["inferred"] = True

    def describe_mission(guid, rec):
        missions_out.setdefault(guid, {"kind": "mission", "name": rec["className"],
                                       "title": text(rec["title"]), "giver": text(rec["giver"])})

    def describe_contract(cid, rec):
        missions_out.setdefault(cid, {"kind": "contract", "name": rec["debugName"],
                                      "title": text(rec["title"]), "giver": text(rec["giver"])})

    missions = loot.get("missionEntries", {})
    for guid, rec in missions.items():
        if rec.get("notForRelease"):
            continue
        hits = resolver.resolve(rec)
        if hits:
            describe_mission(guid, rec)
        for actor, how in hits.items():
            add(actor, guid, how)

    contracts = loot.get("contracts", {})
    ctemplates = loot.get("contractTemplates", {})
    contracts_by_template = collections.defaultdict(list)
    for cid, rec in contracts.items():
        if rec.get("notForRelease"):
            continue
        contracts_by_template[rec.get("template", "")].append(cid)
        tmpl = ctemplates.get(rec.get("template", ""), {})
        # A contract runs its template, so the template's requests apply too.
        merged = {key: rec.get(key, []) + tmpl.get(key, [])
                  for key in ("spawns", "ships", "entities")}
        hits = resolver.resolve(merged)
        if hits:
            describe_contract(cid, rec)
        for actor, how in hits.items():
            add(actor, cid, how)

    # Mission content that no system places is spawned by a mission script.
    # The script itself is server-side, so tie the socpak to missions whose
    # module lives in a folder of the same name.
    for actor, socpaks in unplaced_hosts.items():
        for socpak in socpaks:
            how = {f"placed:{socpak}"}
            for tguid, tmpl in ctemplates.items():
                if tmpl.get("notForRelease") or not resolver.folder_matches(socpak, tmpl["modules"]):
                    continue
                for cid in contracts_by_template.get(tguid, []):
                    describe_contract(cid, contracts[cid])
                    add(actor, cid, how, inferred=True)
            for mguid, rec in missions.items():
                if rec.get("notForRelease") or not resolver.folder_matches(socpak, [rec["module"]]):
                    continue
                describe_mission(mguid, rec)
                add(actor, mguid, how, inferred=True)

    templates_out = {}
    for guid in used:
        rec = templates[guid]
        templates_out[rec["className"]] = {
            "name": template_name(rec, tag_path, translations),
            "places": bodies(hosts.get(guid, {})),
            "systems": system_tags(rec, tag_path),
        }
    npc_missions = {
        actor: sorted(({**e, "via": sorted(e["via"])} for e in entries.values()),
                      key=lambda e: (missions_out[e["mission"]]["kind"],
                                     missions_out[e["mission"]]["name"]))
        for actor, entries in sorted(npc_mis.items())
    }
    npc_locations = {a: sorted(v, key=lambda e: (e.get("template", ""), e.get("socpak", "")))
                     for a, v in sorted(npc_loc.items())}
    located = sum(1 for t in templates_out.values() if t["places"] or t["systems"])
    either = set(npc_locations) | set(npc_missions)
    print(f"  NPC locations: {len(npc_locations)} actors tied to {len(templates_out)} location "
          f"templates ({located} placed or system-tagged) or placed directly; "
          f"{len(npc_missions)} actors tied to {len(missions_out)} missions/contracts; "
          f"{len(either)}/{len(actor_name)} actors covered, "
          f"{len(resolver.ships)} crewed ships")
    return dict(sorted(templates_out.items())), npc_locations, missions_out, npc_missions


def build_loot_locations(ctx) -> dict:
    """Resolve every lootable item to the container configs that can roll it."""
    loot = ctx.loot
    items_by_class = ctx.items
    tags = ctx.tags
    translations = ctx.translations
    cache_dir = ctx.cache_dir

    tag_index = TagIndex(tags)
    tag_path = {g: (v.get("Path") or "") for g, v in tags.items()}
    can_loot = next((g for g, p in tag_path.items() if p == _CAN_LOOT_PATH), "")
    if not can_loot:
        # Without the flag every item is swept, which multiplies the file
        # with non-loot entries and leaves `lootTags` empty. That has only
        # happened when the tag database was read wrong, so say it loudly.
        print(f"  [WARN] tag '{_CAN_LOOT_PATH}' not found: sweeping every item. "
              "Check tags.json before using loot_locations.json.")

    item_tags, item_meta = {}, {}
    for entry in items_by_class.values():
        guid = entry.get("guid")
        if not guid:
            continue
        item_tags[guid] = set(entry.get("entityTagGuids") or [])
        item_meta[guid] = entry

    model = LootModel(loot, tag_index, item_tags)

    print("  Indexing socpak loot placements...")
    # Actor GUIDs are passed so the same socpak pass finds NPCs placed
    # directly in a layout (see npc_locations, chain 4).
    socpak_index = build_socpak_loot_index(cache_dir,
                                           entity_guids=set(loot.get("actorLoadouts", {}))
                                           | set(loot.get("entityLoot", {})))
    placements = resolve_placements(socpak_index)

    # preset guid -> placements. A preset placed in no system container is
    # unplaced dev content; it is kept with an empty location list so the
    # distinction stays visible instead of looking like a lookup miss.
    preset_placements = collections.defaultdict(list)
    for socpak, info in socpak_index.get("containers", {}).items():
        systems = placements.get(socpak, {})
        for preset_guid, count in info["presets"].items():
            # `count` is per module definition; a module is instantiated
            # `instances` times in a given system, so the containers a player
            # can actually open is the product.
            locations = [dict(_location(system, translations),
                              instances=instances,
                              containers=count * instances)
                         for system, instances in systems.items()]
            preset_placements[preset_guid].append({
                "socpak": socpak,
                "containersPerModule": count,
                "containers": sum(loc["containers"] for loc in locations),
                "locations": locations,
            })

    presets_out = {}
    for guid, rec in loot["slotPresets"].items():
        places = preset_placements.get(guid, [])
        presets_out[rec["className"]] = {
            "guid": guid,
            "totalContainers": sum(p["containers"] for p in places),
            "placements": sorted(places, key=lambda p: p["socpak"]),
        }

    # Only items CIG marked lootable are swept; everything else can only ever
    # come back empty and would bloat the file with negative results.
    print("  Resolving NPC default loadouts...")
    worn_by, npc_loadouts = _worn_sources(loot, tag_path, item_meta, cache_dir)
    print("  Resolving NPC spawn locations...")
    (location_templates, npc_locations,
     missions_out, npc_missions) = _npc_locations(loot, tag_path, translations, socpak_index)

    # Gear an NPC spawns with can be stripped off its body whether or not CIG
    # also flagged the item for container loot, so worn items join the sweep.
    candidates = [g for g, t in item_tags.items()
                  if not can_loot or can_loot in t or g in worn_by]
    print(f"  Resolving loot sources for {len(candidates)} lootable items...")

    def group_sources(raw):
        """Collapse raw sources into per-preset and per-actor groups."""
        by_preset, by_actor = collections.OrderedDict(), collections.OrderedDict()
        for s in raw:
            if s["kind"] != "container":
                slot = by_actor.setdefault(s["actor"], {
                    "kind": "actor", "actor": s["actor"], "lootTables": [],
                })
                if s["lootTable"] not in slot["lootTables"]:
                    slot["lootTables"].append(s["lootTable"])
                continue
            slot = by_preset.setdefault(s["preset"], {
                "preset": s["preset"], "configs": [], "lootTables": [],
                "archetypes": [], "generation": s["generation"],
                "poolFilter": s["poolFilter"],
            })
            for key, value in (("configs", s["config"]), ("lootTables", s["lootTable"]),
                               ("archetypes", s["archetype"])):
                if value and value not in slot[key]:
                    slot[key].append(value)
        out = sorted(by_preset.values(), key=lambda g: g["preset"])
        for g in out:
            for key in ("configs", "lootTables", "archetypes"):
                g[key].sort()
        actors = sorted(by_actor.values(), key=lambda g: g["actor"])
        for g in actors:
            g["lootTables"].sort()
        return out + actors

    items_out = {}
    actors_out = collections.defaultdict(list)
    # Reachability is a property of an item's tags, and tags repeat heavily:
    # 3715 lootable items resolve to ~155 distinct source sets. Storing each
    # set once and referencing it by index keeps the file ~2% of the size it
    # would be inlined, with no loss of detail.
    source_sets = []
    source_set_ids = {}

    def intern_sources(groups):
        signature = repr(groups)
        set_id = source_set_ids.get(signature)
        if set_id is None:
            set_id = len(source_sets)
            source_set_ids[signature] = set_id
            source_sets.append(groups)
        return set_id
    for guid in candidates:
        meta = item_meta[guid]
        sources = model.sources_for(guid)

        for s_ in sources:
            if s_["kind"] != "container":
                actors_out[s_["actor"]].append({
                    "item": meta["className"],
                    "lootTable": s_["lootTable"],
                    "entry": s_["entry"],
                })
        worn = worn_by.get(guid, 0)
        grouped = group_sources(sources)
        # An item is reachable if a placed container can roll it, or if a
        # lootable NPC carries or wears it. Actors have no socpak placement of
        # their own, so they must be counted separately or corpse-only loot
        # reads as unobtainable.
        placed = [g for g in grouped
                  if g.get("kind") == "actor"
                  or presets_out.get(g["preset"], {}).get("totalContainers")]

        set_id = intern_sources(grouped)

        record = {
            "className": meta["className"],
            "name": resolve_name((meta.get("attachDef") or {}).get("name", ""),
                                 translations) or meta["className"],
            "lootTags": sorted(tag_path.get(t, t) for t in item_tags[guid]
                               if tag_path.get(t, "").startswith(_LOOT_TAG_PREFIX)),
            "reachable": bool(placed) or bool(worn),
            "sourceSet": set_id,
        }
        if worn:
            # Count only; which NPCs and how likely is in npcLoadouts.
            record["wornBy"] = worn
        elif not grouped:
            record["blockedBy"] = model.blocked_reason(guid)
        elif not placed:
            record["blockedBy"] = "matching presets are not placed in any system container"

        # Event-gated items are, by CIG's own description of the tag, kept out
        # of generic loot. Observed play contradicts that for at least the
        # barrel attachments, so record the pools the item would reach if the
        # gate were not enforced. That set is what players actually see.
        if any(tag_path.get(t, "").startswith(_EVENT_PATH) for t in item_tags[guid]):
            observed = group_sources(model.sources_for(guid, ignore_event_gate=True))
            if observed != grouped:
                record["eventGated"] = True
                record["observedSourceSet"] = intern_sources(observed)
        items_out[guid] = record

    reachable = sum(1 for v in items_out.values() if v["reachable"])
    print(f"  Loot locations: {reachable}/{len(items_out)} lootable items reachable, "
          f"{len(presets_out)} presets, "
          f"{sum(p['totalContainers'] for p in presets_out.values())} placed containers, "
          f"{len(source_sets)} distinct source sets")

    return {
        "presets": presets_out,
        "sourceSets": source_sets,
        "items": items_out,
        "actors": {k: v for k, v in sorted(actors_out.items())},
        "npcLoadouts": npc_loadouts,
        "npcLocations": npc_locations,
        "locationTemplates": location_templates,
        "npcMissions": npc_missions,
        "missions": dict(sorted(missions_out.items())),
    }
