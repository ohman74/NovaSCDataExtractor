"""Parse the loot-generation graph out of the converted Game2.xml.

Loot never names an item. Every pool is expressed as a *tag query*, so which
item can drop where has to be computed rather than looked up. This module
extracts the records that make up that graph; `loot_match` evaluates it.

Two generations coexist in the datacore and both are live:

  V3  LootTableV3Record -> LootArchetypeV3 entries with tag selectors.
      Event/faction gating happens outside the archetype, in the
      `poolFilter` on the container's lootConstraints.

  V2  LootTable -> WeightedLootArchetype -> LootArchetype, where the
      archetype itself carries `excludedTags` and each primary entry carries
      `tag` + `additionalTags`. V2 uses no pool filters at all, so a
      `poolFilter=` sweep misses this half of the graph entirely.

Both are reached the same way: a SubHarvestableMultiConfigRecord ("slot
preset") maps container tags to a LootConfig, and placed containers in the
socpaks point at a preset by GUID (see socpak_parser.build_socpak_loot_index).

Record counts on LIVE 4.9.188.23497, as a smoke-test baseline:
  PoolFilterRecord 15, LootArchetype 230, LootArchetypeV3Record 34,
  LootTable 155, LootTableV3Record 59, SubHarvestableMultiConfigRecord 103,
  SubHarvestableConfigRecord (shared sub-configs) and HarvestablePreset 571.
"""

import json
import os
import time
import xml.etree.ElementTree as ET

# Top-level record types this pass keeps. Anything else is discarded as soon
# as its end event fires, which is what keeps a 1.9 GB parse in bounds.
_RECORD_TYPES = frozenset({
    "PoolFilterRecord",
    "LootArchetype",
    "LootArchetypeV3Record",
    "LootTable",
    "LootTableV3Record",
    "SubHarvestableMultiConfigRecord",
    "SubHarvestableConfigRecord",
    "HarvestablePreset",
    "LootV3SecondaryChoicesSingleLayerRecord",
    # Entity records are scanned for the handful of NPCs and creatures that
    # carry their own LootConfig (lootable corpses), and for the default
    # loadout every actor spawns wearing (see npc_loadouts).
    "EntityClassDefinition",
    # NPC loadout bundles. An actor's default loadout points at one or more
    # assortments; each assortment rolls one option per named group.
    "SLoadoutAssortment",
    "LoadoutKit",
    # Mission locations: their standing population and module spawns name
    # NPCs by character tags, which is how an actor is tied to a place.
    "MissionLocationTemplate",
    # Missions and contracts request NPCs and crewed ships the same way, but
    # pick their location at runtime; they are reported as "which mission".
    "MissionBrokerEntry",
    "ContractGenerator",
    "ContractTemplate",
    # Ship crews: a crewed ship entity points at a manifest naming actors.
    "CrewManifest",
})

_CACHE_NAME = "parsed_loot.json"
# Bumped whenever the cached shape changes, so an old cache is reparsed
# instead of silently lacking the new sections.
_CACHE_SCHEMA = 4


def _refs(elem, *names):
    """Collect `<Reference value="GUID"/>` children under the named subpaths."""
    out = []
    for name in names:
        for sub in elem.iter(name):
            for ref in sub.findall("Reference"):
                v = ref.get("value", "")
                if v:
                    out.append(v)
    return out


def _tag_filter(elem):
    """Return (positive, negative) tag GUIDs for a selector-ish element."""
    pos, neg = [], []
    for block in elem.iter("positiveTags"):
        pos += [r.get("value", "") for r in block.findall("Reference") if r.get("value")]
    for block in elem.iter("negativeTags"):
        neg += [r.get("value", "") for r in block.findall("Reference") if r.get("value")]
    return pos, neg


def _spawn_with(entry):
    """Extract SpawnWith riders (ammo/attachments that come with an item).

    Both generations spell this differently but carry the same fields, so we
    normalise. `mode` is usually "MostSimilar", i.e. the engine ranks
    candidates by tag overlap rather than filtering hard; we record it so
    consumers can label these sources as approximate.
    """
    out = []
    for kind in ("EntryOptionalData_SpawnWith", "ArchetypeOptionalDataV3_SpawnWith"):
        for sw in entry.iter(kind):
            pos, neg = _tag_filter(sw)
            rng = sw.find(".//QuantityRange_Linear")
            out.append({
                "name": sw.get("name", ""),
                "mode": sw.get("mode", ""),
                "chance": sw.get("chanceToSpawnWith", ""),
                "min": sw.get("min", rng.get("min", "") if rng is not None else ""),
                "max": sw.get("max", rng.get("max", "") if rng is not None else ""),
                "positiveTags": pos,
                "negativeTags": neg,
            })
    return out


def _parse_pool_filter(elem):
    """PoolFilterRecord -> ordered filter instances.

    A record is either a bare `PoolFilter_Tags` or a `PoolFilter_Sequence` of
    named instances. Modes seen in the data: Cumulative (intersect, i.e.
    restrict the pool) and Additive (union, i.e. re-admit items the cumulative
    filters removed). Event gating is entirely this mechanism: every generic
    container chains NoFactions + NoSpecialEvents cumulatively, and a
    location-specific filter adds back one `LootGeneration > Event > X` branch.
    """
    instances = []
    seq = elem.find(".//PoolFilter_Sequence")
    if seq is not None:
        for inst in seq.iter("PoolFilterInstance"):
            pos, neg = _tag_filter(inst)
            ref = inst.find(".//PoolFilter_RecordRef")
            instances.append({
                "name": inst.get("name", ""),
                "mode": inst.get("mode", ""),
                "positiveTags": pos,
                "negativeTags": neg,
                "filterRecord": ref.get("filterRecord", "") if ref is not None else "",
            })
    else:
        tags = elem.find(".//PoolFilter_Tags")
        if tags is not None:
            pos, neg = _tag_filter(tags)
            instances.append({
                "name": "", "mode": "Cumulative",
                "positiveTags": pos, "negativeTags": neg, "filterRecord": "",
            })
    return {"filters": instances}


def _parse_archetype_v2(elem):
    """LootArchetype (V2).

    `excludedTags` rejects an item outright. Each primary entry then requires
    its `tag` plus every tag in `additionalTags/positiveTags` (verified AND,
    not any-of: e.g. LootArchetype_Ammo_Pistol_Common = Magazine + Pistol +
    Common yields the 17 common pistol magazines, whereas any-of would yield
    4015 unrelated items). Secondary groups carry the rarity weighting.
    """
    excluded = _refs(elem.find("excludedTags"), "tags") if elem.find("excludedTags") is not None else []
    entries = []
    primary = elem.find("primaryOrGroup")
    if primary is not None:
        for e in primary.iter("LootArchetypeEntry_Primary"):
            add = e.find("additionalTags")
            pos, neg = _tag_filter(add) if add is not None else ([], [])
            entries.append({
                "name": e.get("name", ""),
                "weight": e.get("weight", ""),
                "positiveTags": [e.get("tag", "")] + pos,
                "negativeTags": neg,
                "spawnWith": _spawn_with(e),
            })
    secondary = []
    for group in elem.iter("LootArchetypeOrGroup_Secondary"):
        secondary.append({
            "group": group.get("groupName", ""),
            "entries": [{"tag": s.get("tag", ""), "weight": s.get("weight", "")}
                        for s in group.iter("LootArchetypeEntry_Secondary")],
        })
    return {"excludedTags": excluded, "entries": entries, "secondaryGroups": secondary}


def _parse_archetype_v3_body(elem):
    """Entries of a LootArchetypeV3 (either a record or inlined in a table)."""
    entries = []
    for e in elem.iter("LootArchetypeV3Entry"):
        sel = e.find(".//LootArchetypeV3Selector_Tags")
        if sel is None:
            # Non-tag selectors exist (direct record refs); keep the entry so
            # the count stays honest, but mark it unevaluable.
            entries.append({"name": e.get("name", ""), "weight": e.get("weight", ""),
                            "positiveTags": [], "negativeTags": [],
                            "unsupportedSelector": True, "spawnWith": _spawn_with(e)})
            continue
        pos, neg = _tag_filter(sel)
        entries.append({
            "name": e.get("name", ""),
            "weight": e.get("weight", ""),
            "positiveTags": pos,
            "negativeTags": neg,
            "spawnWith": _spawn_with(e),
        })
    return entries


def _parse_table_v2(elem):
    """LootTable (V2) -> weighted archetype references."""
    out = []
    for w in elem.iter("WeightedLootArchetype"):
        c = w.find("numberOfResultsConstraints")
        out.append({
            "archetype": w.get("archetype", ""),
            "weight": w.get("weight", ""),
            "minResults": c.get("minResults", "") if c is not None else "",
            "maxResults": c.get("maxResults", "") if c is not None else "",
        })
    return {"archetypes": out}


def _parse_table_v3(elem):
    """LootTableV3Record -> entries, each an archetype ref or an inline archetype."""
    out = []
    for e in elem.iter("LootTableV3Entry"):
        ref = e.find(".//LootArchetypeV3_RecordRef")
        limit = e.find(".//LootTableOptionalDataV3_ChoiceLimit")
        inline = e.find(".//LootArchetypeV3")
        out.append({
            "name": e.get("name", ""),
            "weight": e.get("weight", ""),
            "archetype": ref.get("lootArchetypeRecord", "") if ref is not None else "",
            "inlineEntries": _parse_archetype_v3_body(inline) if (ref is None and inline is not None) else [],
            "choiceLimit": limit.get("choiceLimit", "") if limit is not None else "",
        })
    return {"entries": out}


def _loot_configs(elem):
    """Every loot config under an element, flattened with its constraints.

    Slot presets spell it `<lootConfig><LootConfig lootTableV3=...>` - an
    unattributed wrapper around the real element - while entity records put the
    attributes straight on a lowercase `<lootConfig lootTableV3=...>` under
    LootGenerationComponentParams. Keying on the attribute rather than the tag
    name catches both and skips the wrapper.
    """
    out = []
    for lc in elem.iter():
        if not (lc.get("lootTable") or lc.get("lootTableV3")):
            continue
        con = lc.find("lootConstraints")
        rng = lc.find(".//fullnessFactorRange")
        out.append({
            "lootTable": lc.get("lootTable", ""),
            "lootTableV3": lc.get("lootTableV3", ""),
            "poolFilter": con.get("poolFilter", "") if con is not None else "",
            "totalResultsLimit": con.get("totalResultsLimit", "") if con is not None else "",
            "chanceToGenerate": con.get("chanceToGenerate", "") if con is not None else "",
            "fullnessMin": rng.get("min", "") if rng is not None else "",
            "fullnessMax": rng.get("max", "") if rng is not None else "",
        })
    return out


def _parse_slot_preset(elem):
    """SubHarvestableMultiConfigRecord -> named configs with their loot configs.

    A config's subConfig is either inline (`SubHarvestableConfigSingleManual`,
    holding LootConfigs directly) or a reference to a shared
    SubHarvestableConfigRecord, which has to be resolved afterwards.
    """
    configs = []
    for cfg in elem.iter("TaggedSubHarvestableConfig"):
        tag_list = cfg.find("tagList")
        configs.append({
            "name": cfg.get("name", ""),
            "tags": _refs(tag_list, "tags") if tag_list is not None else [],
            "subConfigRefs": [r.get("subConfigRef", "") for r in cfg.iter("SubHarvestableConfigSingleRef")
                              if r.get("subConfigRef")],
            "lootConfigs": _loot_configs(cfg),
        })
    return {"configs": configs}


def _parse_requirement(elem):
    """SLoadoutRequirement* -> a small boolean tree over tag GUIDs.

    Shapes seen in the data: `SLoadoutRequirementTags` (RequiredTags all
    present, BannedTags all absent), `SLoadoutRequirementOR` over a list of
    requirements, and `SLoadoutRequirementNOT` around one. Anything else is
    kept as `unknown` so the evaluator can treat it as "may pass" rather than
    silently dropping the group.
    """
    if elem is None:
        return None
    if elem.tag == "SLoadoutRequirementTags":
        req = elem.find("RequiredTags")
        ban = elem.find("BannedTags")
        return {"tags": {
            "required": [r.get("value", "") for r in req.findall("Reference")] if req is not None else [],
            "banned": [r.get("value", "") for r in ban.findall("Reference")] if ban is not None else [],
        }}
    if elem.tag == "SLoadoutRequirementOR":
        reqs = elem.find("Requirements")
        return {"or": [_parse_requirement(c) for c in (reqs if reqs is not None else [])]}
    if elem.tag == "SLoadoutRequirementAND":
        reqs = elem.find("Requirements")
        return {"and": [_parse_requirement(c) for c in (reqs if reqs is not None else [])]}
    if elem.tag == "SLoadoutRequirementNOT":
        inv = elem.find("RequirementToInvert")
        child = inv[0] if inv is not None and len(inv) else None
        return {"not": _parse_requirement(child)}
    return {"unknown": elem.tag}


def _parse_loadout_spec(elem):
    """One SItemPortLoadout*Params element -> a resolvable spec.

    xml        path to a Scripts/Loadouts file (an item tree on disk)
    items      inline item tree (Manual), flattened to class names, with any
               nested non-manual loadouts kept in `nested`
    record     a LoadoutKit record GUID
    assortments SLoadoutAssortment GUIDs to roll (RandomGenerated)
    base       an Outfit wrapper; its BaseLoadout children are the real specs
    """
    tag = elem.tag
    if tag == "SItemPortLoadoutXMLParams":
        return {"xml": elem.get("loadoutPath", "")}
    if tag == "SItemPortLoadoutRecordParams":
        return {"record": elem.get("loadoutRecord", "")}
    if tag == "SItemPortLoadoutRandomGeneratedParams":
        refs = elem.find("LoadoutAssortments")
        return {"assortments": [r.get("value", "") for r in refs.findall("Reference")]
                if refs is not None else []}
    if tag == "SItemPortLoadoutOutfitParams":
        # BaseLoadout is always applied (usually the body). `Outfits` holds
        # alternative outfits keyed by context tags, each a list of loadouts
        # worn together. InventoryItems go into the actor's inventory.
        base = elem.find("BaseLoadout")
        outfits = []
        for o in elem.iter("SItemPortLoadoutOutfitTagParams"):
            lo = o.find("Loadouts")
            outfits.append([_parse_loadout_spec(c) for c in (lo if lo is not None else [])])
        inv = [i.get("entityClassName", "") for i in elem.iter("SLoadoutInventoryItem")
               if i.get("entityClassName")]
        return {"base": [_parse_loadout_spec(c) for c in (base if base is not None else [])],
                "outfits": outfits, "inventory": inv}
    if tag == "SItemPortLoadoutManualParams":
        items, nested = [], []
        for entry in elem.iter("SItemPortLoadoutEntryParams"):
            cls = entry.get("entityClassName", "")
            if cls:
                items.append(cls)
            lo = entry.find("loadout")
            if lo is not None:
                for child in lo:
                    # Manual children are already covered by iter() above.
                    if child.tag != "SItemPortLoadoutManualParams":
                        nested.append(_parse_loadout_spec(child))
        return {"items": items, "nested": nested}
    return {"unknown": tag}


def _parse_assortment(elem):
    """SLoadoutAssortment -> its groups, each a requirement plus options."""
    groups = []
    for g in elem.iter("SGroupedLoadouts"):
        req = g.find("Requirement")
        lo = g.find("Loadouts")
        groups.append({
            "group": g.get("Group", ""),
            "requirement": _parse_requirement(req[0]) if req is not None and len(req) else None,
            "options": [_parse_loadout_spec(c) for c in (lo if lo is not None else [])],
        })
    return {"groups": groups}


def _parse_actor_loadout(elem):
    """Default loadout and tag GUIDs of an actor entity, or None if not one."""
    if elem.find(".//SActorComponentParams") is None:
        return None
    lo = elem.find(".//SEntityComponentDefaultLoadoutParams/loadout")
    specs = [_parse_loadout_spec(c) for c in (lo if lo is not None else [])]
    tags = elem.find("tags")
    return {
        "category": elem.get("Category", ""),
        "tags": [r.get("value", "") for r in tags.findall("Reference")] if tags is not None else [],
        "loadout": specs,
    }


def _char_tags(settings, name):
    block = settings.find(name)
    if block is None:
        return []
    return [r.get("value", "") for r in block.iter("Reference") if r.get("value")]


def _parse_location_template(elem):
    """MissionLocationTemplate -> tags, name strings and NPC spawn requests.

    Two kinds of spawn request live here. `AutoSpawnSettings` (capitalised)
    is the location's standing population; `SpawnDescription_NPCOption`
    wraps a lowercase `autoSpawnSettings` inside a location module (waves,
    defenders). Both pick actors by character tags. With
    `includeLocationAISpawnTags` set, the template's own `aiSpawnTags` join
    the positive set.
    """
    def refs_under(name):
        block = elem.find(f".//{name}")
        if block is None:
            return []
        return [r.get("value", "") for r in block.iter("Reference") if r.get("value")]

    rec = {
        "generalTags": refs_under("generalTags"),
        "aiSpawnTags": refs_under("aiSpawnTags"),
        "strings": [{"tag": v.get("tag", ""), "string": v.get("string", "")}
                    for v in elem.iter("MissionStringVariant")],
    }
    rec.update(_spawn_requests(elem))
    return rec


def _spawn_requests(elem):
    """Every NPC, ship and direct-entity spawn request under an element.

    spawns    NPCs by character tags. `AutoSpawnSettings` (capitalised) is a
              location's standing population ("ambient");
              `SpawnDescription_NPCOption` wraps a lowercase
              `autoSpawnSettings` in a module, mission or contract ("module").
    ships     ships by entity tags (`SpawnDescription_Ship`). The ship's
              CrewManifest then names the actors aboard.
    entities  entity classes named outright (`entityClassDefinition=`, e.g. a
              NavPointSpawnInformation). Most are props; the caller keeps the
              ones that are actors or crewed ships.
    """
    spawns = []
    for opt in elem.iter("SpawnDescription_NPCOption"):
        s = opt.find("autoSpawnSettings")
        if s is None:
            continue
        spawns.append({
            "kind": "module",
            "name": s.get("name", ""),
            "includeLocationTags": opt.get("includeLocationAISpawnTags") == "1",
            "positive": _char_tags(s, "positiveCharacterTags"),
            "negative": _char_tags(s, "negativeCharacterTags"),
        })
    for s in elem.iter("AutoSpawnSettings"):
        spawns.append({
            "kind": "ambient",
            "name": s.get("name", ""),
            "includeLocationTags": False,
            "positive": _char_tags(s, "positiveCharacterTags"),
            "negative": _char_tags(s, "negativeCharacterTags"),
        })
    ships = []
    for s in elem.iter("SpawnDescription_Ship"):
        pos = s.find("tags")
        neg = s.find("negativeTags")
        positive = [r.get("value", "") for r in pos.iter("Reference")] if pos is not None else []
        if not positive:
            continue
        ships.append({
            "includeLocationTags": s.get("includeLocationAISpawnTags") == "1",
            "positive": positive,
            "negative": [r.get("value", "") for r in neg.iter("Reference")] if neg is not None else [],
        })
    entities = sorted({e.get("entityClassDefinition") for e in elem.iter()
                       if e.get("entityClassDefinition")})
    return {"spawns": spawns, "ships": ships, "entities": entities}


def _parse_mission_entry(elem):
    """MissionBrokerEntry -> display strings plus its spawn requests."""
    rec = {
        "title": elem.get("title", ""),
        "giver": elem.get("missionGiver", ""),
        "module": elem.get("missionModule", ""),
        "notForRelease": elem.get("notForRelease") == "1",
    }
    rec.update(_spawn_requests(elem))
    return rec


def _parse_contract_template(elem):
    """ContractTemplate -> mission modules it runs plus its spawn requests."""
    rec = {
        "modules": sorted({e.get("module") for e in elem.iter() if e.get("module")}),
        "notForRelease": elem.get("notForRelease") == "1",
    }
    rec.update(_spawn_requests(elem))
    return rec


def _string_param(elem, name):
    for p in elem.iter("ContractStringParam"):
        if p.get("param") == name:
            return p.get("value", "")
    return ""


def _parse_contract_generator(elem):
    """ContractGenerator -> one entry per Contract / CareerContract.

    A generator holds handlers, each holding many contracts. The contract is
    the unit players see (its `id` is what missions.json lists), and it runs
    a ContractTemplate whose spawn requests apply on top of its own.
    """
    out = []
    handlers = [h for h in elem.iter() if h.tag.startswith("ContractGeneratorHandler")]
    for handler in handlers:
        params = handler.find("contractParams")
        contractor = _string_param(params, "Contractor") if params is not None else ""
        for c in handler.iter():
            if c.tag not in ("Contract", "CareerContract") or not c.get("id"):
                continue
            rec = {
                "id": c.get("id"),
                "debugName": c.get("debugName", ""),
                "notForRelease": c.get("notForRelease") == "1",
                "template": c.get("template", ""),
                "title": _string_param(c, "Title"),
                "giver": _string_param(c, "Contractor") or contractor,
                "handler": handler.get("debugName", ""),
            }
            rec.update(_spawn_requests(c))
            out.append(rec)
    return out


def _parse_crew_manifest(elem):
    """CrewManifest -> the actor entity GUIDs aboard."""
    return [c.get("entityClassDefinition") for c in elem.iter("CrewData")
            if c.get("entityClassDefinition")]


def parse_loot_records(xml_path, cache_dir=None):
    """Stream Game2.xml once and return the loot graph.

    Cached to `parsed_loot.json`; the cache is invalidated when it predates
    Game2.xml, matching the staleness rule the DataForge parser uses.
    """
    cache_file = os.path.join(cache_dir, _CACHE_NAME) if cache_dir else None
    if cache_file and os.path.isfile(cache_file):
        if os.path.getmtime(cache_file) >= os.path.getmtime(xml_path):
            with open(cache_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            if data.get("schema") == _CACHE_SCHEMA:
                print(f"  Loaded cached loot graph "
                      f"({len(data['slotPresets'])} slot presets, "
                      f"{len(data['tablesV2']) + len(data['tablesV3'])} loot tables)")
                return data
            print("  Cached loot graph has an older schema - reparsing.")
        else:
            print("  Cached loot graph is older than Game2.xml - reparsing.")

    print("  Parsing loot graph...")
    start = time.time()
    out = {
        "schema": _CACHE_SCHEMA,
        "poolFilters": {}, "archetypesV2": {}, "archetypesV3": {},
        "tablesV2": {}, "tablesV3": {}, "slotPresets": {}, "subConfigs": {},
        "harvestablePresets": {}, "secondaryChoices": {}, "entityLoot": {},
        "assortments": {}, "loadoutKits": {}, "actorLoadouts": {},
        "locationTemplates": {}, "missionEntries": {}, "contracts": {},
        "contractTemplates": {}, "crewManifests": {}, "crewedShips": {},
    }
    parsers = {
        "PoolFilterRecord": ("poolFilters", _parse_pool_filter),
        "LootArchetype": ("archetypesV2", _parse_archetype_v2),
        "LootTable": ("tablesV2", _parse_table_v2),
        "LootTableV3Record": ("tablesV3", _parse_table_v3),
        "SubHarvestableMultiConfigRecord": ("slotPresets", _parse_slot_preset),
    }

    depth = 0
    root = None
    record = None   # record type currently being read, or None to skip
    for event, elem in ET.iterparse(xml_path, events=("start", "end")):
        if event == "start":
            depth += 1
            if depth == 1:
                root = elem
            elif depth == 2:
                rtype = elem.tag.split(".", 1)[0]
                record = rtype if rtype in _RECORD_TYPES else None
            continue

        depth -= 1
        if depth != 1:
            continue
        if record is None:
            # Top-level record we don't want. Drop it and detach it from the
            # root, or 1.36M empty shells accumulate over the parse.
            elem.clear()
            if root is not None:
                root.clear()
            continue

        rtype = record
        record = None
        guid = elem.get("__ref", "")
        class_name = elem.tag.split(".", 1)[1] if "." in elem.tag else elem.tag
        if guid:
            if rtype in parsers:
                bucket, fn = parsers[rtype]
                rec = fn(elem)
                rec["className"] = class_name
                out[bucket][guid] = rec
            elif rtype == "LootArchetypeV3Record":
                body = elem.find(".//LootArchetypeV3")
                out["archetypesV3"][guid] = {
                    "className": class_name,
                    "entries": _parse_archetype_v3_body(body) if body is not None else [],
                }
            elif rtype == "SubHarvestableConfigRecord":
                out["subConfigs"][guid] = {"className": class_name,
                                           "lootConfigs": _loot_configs(elem)}
            elif rtype == "HarvestablePreset":
                out["harvestablePresets"][guid] = {"className": class_name,
                                                   "entityClass": elem.get("entityClass", "")}
            elif rtype == "LootV3SecondaryChoicesSingleLayerRecord":
                out["secondaryChoices"][guid] = {
                    "className": class_name,
                    "choices": [{"name": c.get("name", ""), "weight": c.get("weight", ""),
                                 "positiveTags": _tag_filter(c)[0]}
                                for c in elem.iter("LootV3SecondaryChoiceEntry")],
                }
            elif rtype == "EntityClassDefinition":
                configs = _loot_configs(elem)
                if configs:
                    out["entityLoot"][guid] = {"className": class_name, "lootConfigs": configs}
                actor = _parse_actor_loadout(elem)
                if actor is not None:
                    actor["className"] = class_name
                    out["actorLoadouts"][guid] = actor
                crew = elem.find(".//SEntityComponentCrewManifestParams")
                if crew is not None and crew.get("crewManifest"):
                    tags = elem.find("tags")
                    out["crewedShips"][guid] = {
                        "className": class_name,
                        "manifest": crew.get("crewManifest"),
                        "tags": [r.get("value", "") for r in tags.findall("Reference")]
                        if tags is not None else [],
                    }
            elif rtype == "MissionBrokerEntry":
                rec = _parse_mission_entry(elem)
                if rec["spawns"] or rec["ships"] or rec["entities"]:
                    rec["className"] = class_name
                    out["missionEntries"][guid] = rec
            elif rtype == "ContractTemplate":
                rec = _parse_contract_template(elem)
                rec["className"] = class_name
                out["contractTemplates"][guid] = rec
            elif rtype == "ContractGenerator":
                for rec in _parse_contract_generator(elem):
                    rec["generator"] = class_name
                    out["contracts"][rec["id"]] = rec
            elif rtype == "CrewManifest":
                out["crewManifests"][guid] = {"className": class_name,
                                              "actors": _parse_crew_manifest(elem)}
            elif rtype == "SLoadoutAssortment":
                rec = _parse_assortment(elem)
                rec["className"] = class_name
                out["assortments"][guid] = rec
            elif rtype == "MissionLocationTemplate":
                rec = _parse_location_template(elem)
                if rec["spawns"] or rec["ships"]:
                    rec["className"] = class_name
                    out["locationTemplates"][guid] = rec
            elif rtype == "LoadoutKit":
                lo = elem.find("loadout")
                out["loadoutKits"][guid] = {
                    "className": class_name,
                    "loadout": [_parse_loadout_spec(c) for c in (lo if lo is not None else [])],
                }
        elem.clear()
        if root is not None:
            root.clear()

    print(f"  Loot graph: {len(out['poolFilters'])} pool filters, "
          f"{len(out['archetypesV2'])} V2 / {len(out['archetypesV3'])} V3 archetypes, "
          f"{len(out['tablesV2'])} V2 / {len(out['tablesV3'])} V3 tables, "
          f"{len(out['slotPresets'])} slot presets, {len(out['subConfigs'])} sub-configs, "
          f"{len(out['entityLoot'])} entities with loot, "
          f"{len(out['actorLoadouts'])} actors, {len(out['assortments'])} loadout assortments, "
          f"{len(out['locationTemplates'])} location templates, "
          f"{len(out['missionEntries'])} missions, {len(out['contracts'])} contracts, "
          f"{len(out['crewedShips'])} crewed ships ({time.time() - start:.0f}s)")

    if cache_file:
        with open(cache_file, "w", encoding="utf-8") as f:
            json.dump(out, f)
    return out
