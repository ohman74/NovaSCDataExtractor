# Loot model: how "where can I loot X" is derived

Measured against LIVE `4.9.188.23497`.

Loot generation never names an item. Every pool is a **tag query**, so
reachability has to be computed. This document records the chain, the
semantics questions that had to be settled before the model could be trusted,
and the evidence for each answer.

Code: `nova/loot_parser.py` (extract), `nova/loot_match.py` (evaluate),
`nova/builders/loot.py` (emit), `nova/loot_query.py` (look up).

## The chain

```
item entityTagGuids
   |  matched by tag selectors
LootArchetype (V2)  /  LootArchetypeV3 (V3)
   |  weighted into
LootTable (V2)      /  LootTableV3Record (V3)
   |  referenced by a named config in
SubHarvestableMultiConfigRecord     "slot preset", 103 records, 45 in use
   |  bound by multiConfigRef in *.entxml
socpak                              304 of 9,614 place a loot container
   |  module -> set -> system container
PU/system/<system>/<body>.socpak
```

Two generations run side by side and both are live. V3 gates event and faction
content with a `poolFilter` on the container's `lootConstraints`. V2 has no
pool filters at all and gates with per-archetype `excludedTags`, so a
`poolFilter=` sweep silently misses half the graph.

## Settled semantics

### 1. Tag matching is descendant-inclusive

A selector asking for `Weapon > FPS > Attachment` matches an item carrying only
the child `... > Attachment > Barrel`. Three independent arguments:

- Six items in the entire game carry that parent tag directly (the GRIN
  multitools); 174 carry a descendant. Exact matching would make every
  attachment archetype yield multitools only.
- `LootArchetype_Container_Small_Weapons_*` lists the parent tag in
  `excludedTags` to keep attachments out of weapon containers. Under exact
  matching that exclusion would do nothing.
- Selectors routinely pair a parent positive with a child negative
  (`+Attachment`, `-Attachment > Magazine`). The pairing is only meaningful
  when the positive already covers the child.

### 2. `positiveTags` is AND, not any-of

Every multi-tag selector in the game is a semantic conjunction: "Optic + S1",
"Pistol + Magazine", "Healing + InjectionPen", "Heavy + Backpack". The decisive
counter-test: `LootArchetype_Ammo_Pistol_Common` requires Magazine + Pistol +
Common and yields the 17 common pistol magazines it is named after. Under
any-of it would yield 4,015 unrelated items.

A handful of entries evaluate to nothing under AND. Those are simply dead
entries, and the data has several independently of this question, e.g.
`LootArchetypes_Large_Armour_Legendary_Orbageddon` asking for Antium + Pistol,
and "S2 Underbarrel attachments", for which no item exists.

### 3a. The event gate is designed but not enforced

CIG's description on the `LootGeneration > Event` tag states the intent
verbatim:

> Tag for events or other special situations which need to protect items
> against appearing in generic loot so they only appear in specifically tagged
> loot boxes

The model below implements exactly that. **Observed play contradicts it.**
Confirmed on build 4.9.188.23497, the same build this data comes from: a
Torrent Compensator (StormBreaker-tagged) looted loose from a container in a
Stanton drug lab, and video evidence of a Quell Suppressor 1
(Orbageddon-tagged) likewise. Drug labs run `V3SlotPreset_Loot_Military`,
whose 97 configs all use `V3PoolFilter_Generic`, which by the data cannot
admit an event-tagged item.

Everything else was ruled out before reaching this conclusion: the installed
build matches the cache, placed containers carry no per-instance pool filter
override, the preset has no config shape the parser skips, making negative
tags exact-match breaks the faction gate (1092 faction items carry only
descendant tags), and SpawnWith is not the path because the item was looted
loose rather than mounted on a weapon.

So the divergence is in the engine, not the data. `loot_locations.json`
therefore carries both answers: `sourceSet` is reachability by design, and
`observedSourceSet` (present when `eventGated` is true) is what the pools
match when the event gate is ignored. The second one is what players see.
289 items carry the distinction.

### 3. Pool filters are a sequence, and Additive bypasses Cumulative

`PoolFilterInstance` comes in two modes. Cumulative instances restrict the pool
and must all pass. Additive instances union items back in on their own. The
resulting rule is `all(cumulative) or any(additive)`.

This single mechanism is the whole event system. `V3PoolFilter_Generic` =
NoFactions + NoSpecialEvents, both Cumulative, and it is used by 1,240 of the
1,252 container configs that carry a filter. `V3PoolFilter_NoSpecialEvents`
negates the entire `LootGeneration > Event` branch, so event-tagged items are
invisible to ordinary loot. A location-specific filter then adds exactly one
event branch back:

| Pool filter | Additive branch | Excludes |
|---|---|---|
| `V3PoolFilter_ASDDelving` | ASDDelving | Part2 |
| `V3PoolFilter_ASDDelving_ScienceWing` | ASDDelving | Part1 |
| `V3PoolFilter_DCDelving` | DCDelving | |
| `V3PoolFilter_Orbageddon` | Orbageddon | |
| `V3PoolFilter_RockCracker` | RockCracker | |
| `V3PoolFilter_SOO` | SoO | |
| `V3PoolFilter_StormBreaker_Data` | StormBreaker | StormBreaker > Lab |
| `V3PoolFilter_StormBreaker_Lab` | StormBreaker | StormBreaker > DataCentre |
| `V3PoolFilter_TSG` | TSG | |
| `V3PoolFilter_WelcomeToNyx` | WelcomeToNyx, faction ShatteredBlade | |

### 4. Items can spawn attached to other items

`EntryOptionalData_SpawnWith` / `ArchetypeOptionalDataV3_SpawnWith` attach ammo
and, in nine archetypes, a random attachment to a rolled weapon
(`+Weapon > FPS > Attachment`, `-Magazine`, `-Multitool`). These use
`mode="MostSimilar"`, i.e. a similarity ranking rather than a hard filter, so
they are parsed and stored but not treated as a reachability path. Anything
reachable only through SpawnWith will read as unreachable.

### 5. Actors carry loot too

132 entity records (NPC archetypes, corpses, one Vanduul pilot) hold their own
`LootConfig`. They are emitted in the `actors` section rather than tied to a
socpak, because an NPC's location is a spawn-system question, not a placement.

### 6. NPCs can be stripped of what they spawn wearing

A loot table is only what an NPC carries *on top of* its gear. The gear itself
comes from the actor's default loadout and can be taken off the body, so an
item can be obtainable without appearing in any loot pool. The worked example
is the Outback Molehill Brown set: tagged `LootFaction > Salamanders`, and worn
as a full outfit (`salamander_light_15.xml`) by the light Salamanders snipers
and techies. The loot tables alone never show that.

The chain (`nova/npc_loadouts.py`):

```
actor EntityClassDefinition (has SActorComponentParams)
   SEntityComponentDefaultLoadoutParams/loadout
      Outfit     BaseLoadout always + one of Outfits + InventoryItems
      RandomGen  SLoadoutAssortment refs, one picked
      XML        Scripts/Loadouts/... item tree, nested <Loadout loadout=...>
      Manual     inline item tree
      Record     LoadoutKit
SLoadoutAssortment
   SGroupedLoadouts Group="Outfit" | "PrimaryWeapon" | ...
      Requirement  tag test against the actor
      Loadouts     options, one rolled per group
```

Requirements are evaluated against the actor's own tags, descendant-inclusive
like loot selectors (`PU_sniper_Elite` satisfies `PU_sniper`). That is what
keeps an elite sniper out of the plain sniper's outfits (`LB_Elite` banned)
and in the black-cloak ones (`LB_Elite` required). Tags the engine sets at
spawn time (`ItemPorts > ActorModelTag` for gender, `PopulationManager >
Environment`) can go either way, so they never exclude a group.

Chances are estimates: every roll is treated as uniform over its options,
because the data carries no weights for them, and an item reached by several
paths keeps its highest chance rather than a combined one. Body parts, teeth,
creature collars and the NPC's own mobiGlas are filtered out as not lootable.

### 7. Where an NPC spawns, and which missions spawn it

Four chains put an actor into the world (`nova/npc_locations.py`):

```
1. tag request   MissionLocationTemplate / MissionBrokerEntry /
                 Contract (+ its ContractTemplate)
                    AutoSpawnSettings            standing population ("ambient")
                    SpawnDescription_NPCOption   module spawns ("module")
                       positive/negativeCharacterTags, includeLocationAISpawnTags
                 actor <tags>   AI > Faction > X, AI > Archetype > ...
2. ship crew     SpawnDescription_Ship (ship entity tags)
                    crewed ship  SEntityComponentCrewManifestParams
                       CrewManifest  CrewData entityClassDefinition=<actor>
3. named entity  entityClassDefinition=<actor or crewed ship> in the record
4. placed entity socpak entity  entityclassguid=<actor>
```

Location templates resolve to places: `build_socpak_loot_index` collects
template GUIDs and directly placed actor GUIDs per socpak in the same pass as
loot containers, and `resolve_placements` walks them up to system and body.
Missions and contracts choose their location at runtime from a tag search, so
they are reported as *which mission* instead (`npcMissions`, `missions`).
Contracts marked `notForRelease` are skipped.

The tag match rule is inferred: positive tags must be on the actor or be an
ancestor of one of its tags, negative tags must not be. NPC requests whose
positive set has no faction, mission or subsumption tag (e.g. only
`AI > CombatState > Armed`) are skipped as too generic to place anyone.

Worked examples:

- **Salamanders** resolve to the QV Breaker Station templates
  (`AsteroidClusters_Nyx_Rockcracker*`), placed in the Glaciem Ring and Keeger
  Belt rockcracker segments in Nyx, which matches what players report.
- **890 Jump shipjackers** are chain 4: placed aboard
  `PU/HijackedShips/890j_cover.socpak`, which no system places because the
  server-side hijack mission script spawns it. The script is not in the client
  data, so the socpak is tied to missions whose module lives in a folder of
  the same name (`HijackedShips` to `Missions/PU/Missions/HijackedShip/`),
  giving the NorthRock "Boarding Action In Progress" contract. Links made this
  way carry `inferred: true`. Only the first folder below `PU/` is compared;
  deeper folders (`derelict/.../space/component`) tied common NPCs to hundreds
  of unrelated missions.
- **Ship crews** come out as `via: crew:<ship class>`, e.g. the Idris boarding
  crews of the NorthRock group bounties.

Not covered: civilians and city populace (spawned by the population system,
not by records this pass reads), and most lootable corpses, which are neither
requested by tag nor placed by class GUID. Planet outposts are partly placed
procedurally and often resolve only to the system named in the template's
tags (`systems`). Template names can carry runtime placeholders
(`~mission(NearbyLocation)`).

## The `LootGeneration > Event` branch

17 tags, with the number of items carrying each. Sub-branches matter: searching
only the parent GUID undercounts badly, which is how the Storm Breaker set was
initially read as 8 items instead of 50.

| Tag | Items |
|---|---|
| ASDDelving | 7 |
| ASDDelving > Part1 | 34 |
| ASDDelving > Part2 | 21 |
| ContestedZone | 27 |
| DCDelving | 37 |
| GoblinGathering | 4 |
| Orbageddon | 38 |
| RockCracker | 28 |
| SoO | 20 |
| StormBreaker | 8 |
| StormBreaker > DataCentre | 15 |
| StormBreaker > Lab | 27 |
| TSG | 23 |
| TheCollector | 7 |
| WelcomeToNyx | 35 |
| BennyHenge | 0 |

## Output

`output/<channel>/loot_locations.json`, nine sections:

- `presets` - slot preset to physical placements (socpak, body, system)
- `sourceSets` - deduplicated source lists. 3,715 lootable items collapse to
  ~174 distinct sets, which is what keeps the file around 5 MB instead of 83
- `items` - item to `sourceSet` index, plus `reachable` and `blockedBy`, and
  `wornBy` (number of NPC types that spawn wearing or carrying it)
- `actors` - NPC/corpse loot tables
- `npcLoadouts` - actor to the gear it spawns with: `item`, the loadout
  `group` it came from, and the estimated `chance`
- `npcLocations` - actor to where it spawns: location templates
  (`template`, `spawn`: `ambient`, `module`, `crew:<ship>`) and socpaks that
  place it directly (`socpak`, `count`, `places`; empty `places` means
  mission content)
- `locationTemplates` - template to its display `name`, the `places`
  (system, body, instances) it is placed at, and the `systems` its own tags
  name, as a fallback when it has no socpak placement
- `npcMissions` - actor to the missions and contracts that spawn it
  (`mission` key, `via`: `module`, `ambient`, `named`, `crew:<ship>`,
  `placed:<socpak>`; `inferred` when tied by folder name only)
- `missions` - mission GUID or contract id to `kind`, `name`, localised
  `title` and `giver`. Contract ids match `Id` in `missions.json`

Worn gear is kept out of `sourceSets` on purpose. A chance per actor makes
nearly every set unique, which grew the file fivefold when it was inlined.
Items worn by NPCs are swept even without `CanGenerateAsLoot`, and count as
`reachable`.

`reachable` and `blockedBy` are carried explicitly because an empty source list
is otherwise ambiguous between "not loot" and "gated behind something". The
Stoic Suppressor is the worked example: tagged for Storm Breaker, but every
attachment pool at those locations runs the generic filter, so it resolves to
`reachable: false` with the two rejecting filters named.

Query it with:

```
py -m nova.loot_query "Stoic Suppressor"
py -m nova.loot_query arma_barrel_supp_s2_03 --verbose
```

## Known limitations

- **SpawnWith is not a reachability path** (see 4 above).
- **Worn-gear chances assume uniform rolls** (see 6 above), and some
  loadout files referenced by records do not exist in the build (test and
  marketing paths); those are counted and skipped.
- **Body naming is localisation-driven.** A placement resolves to a body by
  walking the system-container path outwards and taking the first segment the
  localisation knows (`Stanton1=Hurston`, `Pyro4=Pyro IV`). Containers with no
  body segment (asteroid rings, Lagrange clouds, `pyro1_ptn`) stay flagged
  `resolved: false` rather than being guessed at.
- **Container counts are per world instance, not per module.** A facility
  module is defined once and instantiated many times: Pyro IV places the Farro
  data-centre module 10 times, Pyro I places the Lazarus research module 6
  times. `resolve_placements` multiplies along the chain, validated against the
  `Outpost_ASD_DF_Pyro4_FarroDataCenter_*` and `..._LazarusComplex_*` mission
  templates, whose counts match exactly. Counting module definitions instead
  understates the world by 8x overall (497 versus 6,779 containers) and
  reorders every location ranking, so it is worth re-checking after a patch.
- **Rarity is a gate, not a probability.** Secondary rarity groups are applied
  as a filter; the emitted weights are not turned into drop chances, because
  container fullness, `chanceToGenerate` and result limits all compound and the
  model has not been validated against observed drop rates.
- **No shop data.** Buying is a separate question with a separate source; see
  `TODO_SHOP_INFORMATION.md`.
