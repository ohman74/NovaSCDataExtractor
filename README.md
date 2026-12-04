# Nova Star Citizen Data Extractor

A Python tool that reads a local Star Citizen install (`Data.p4k`) and writes JSON datasets for ships and vehicles, ship and FPS equipment, crafting, missions and contracts, reputation, and loot.

**For the field-by-field data-source map** (XML path → parser → builder), see [`DATA_SOURCES.md`](./DATA_SOURCES.md).

## Quick start

```bat
run.bat
```

Or manually:

```bat
py -m pip install -r requirements.txt
py -m nova
```

Output lands in `./output/<channel>/`. With no `--channel` flag, the run extracts Live and then PTU if a sibling PTU install has a newer build. Each channel is also packaged as `output/<channel>.zip`.

## Configuration

Edit `nova_config.json`:

```json
{
  "sc_live_path": "D:/Games/Roberts Space Industries/StarCitizen/Live",
  "tools_dir": "./tools",
  "cache_dir": "./cache",
  "output_dir": "./output"
}
```

The channel name is the basename of the install directory (`Live`, `PTU`, `EPTU`). Cache and output are kept per channel.

## CLI flags

```
py -m nova                              # Extract Live, then PTU if newer; package each channel as <channel>.zip
py -m nova --only contracts factions    # Build only the named datasets
py -m nova --channel PTU                # Pin to one channel (skips PTU auto-detection)
py -m nova --no-package                 # Skip the per-channel .zip step
py -m nova --force                      # Clear cache and re-extract from Data.p4k
py -m nova --config path.json           # Use a different config file
```

Datasets (valid `--only` values): `vehicle_metadata`, `vehicle_stats`, `vehicle_hardpoints`, `vehicle_equipment`, `fps_equipment`, `resources`, `mineables`, `blueprints`, `missions`, `mission_board`, `contracts`, `factions`, `standings`, `reputation_scopes`, `localities`, `tags`, `mission_types`, `scenarios`, `loot_locations`.

## Pipeline

1. **Fetch RSI ship-matrix.** `nova/matrix.py` GETs the public `https://robertsspaceindustries.com/ship-matrix/index` once at the start and caches it to `cache/rsi_flight_ready.json`. The matrix is channel-agnostic, so Live and PTU runs share the file. On network failure the existing cache is used; with neither, the build continues without matrix tags.
2. **Extract.** `unp4k` unpacks `Data.p4k` into `./cache/<channel>/`.
3. **Convert DCB.** `Game2.dcb` → per-record XML files under `Libs/Foundry/Records/`. The converter assembles them into `Game2.xml` for the streaming parser (1.9 GB on Live 4.10, 6.9 GB on PTU 5.0). Both the legacy single-XML output and the v4.0.83+ folder layout are supported. Record files over 256 MB are validated and copied in chunks.
4. **Collect entity files and scan for CryXML binaries.** Curated ship and ground-vehicle entity lists plus an automatic scan of known CryXML-binary directories (see the note below).
5. **Convert CryXML → text XML.** Every collected binary file is run through `unforge.exe`. A magic-byte header check skips files that are already text.
6. **Stream-parse `Game2.xml`.** A single `ET.iterparse` pass collects items, vehicles, GUIDs, manufacturers, ammo, inventory containers, gimbal and IFCS modifiers, crafting blueprints and blueprint pools, GPP records, recoil configs and misfire defs, faction reputation, standings, reputation scopes, localities, contract and scenario rewards, mission types, contract templates and mission scenarios.
7. **Parse the tag database.** `nova/tag_db_parser.py` reads `TagDatabase` into a GUID → tag map used by mission, contract and loot filters.
8. **Parse the loot graph.** `nova/loot_parser.py` makes a second pass over `Game2.xml` for loot tables, presets, containers and NPC loadout records.
9. **Parse per-vehicle entity XML.** Extracts `weaponPoolSize`, `shieldMaxItemCount` and `inclusionMode` per ship.
10. **Parse vehicle implementation XMLs.** Extracts ports, structural parts (mass, damage, vital flag) and `<Modifications>` blocks. `get_vehicle_impl_data` resolves a variant through the `patchFile` named on the base impl's `<Modification>` element and then applies that modification's own elements, to ports and to structural parts alike.
11. **Classify cosmetic ship variants.** `nova/cosmetic_classifier.py` groups ships by `vehicleDefinition` and identifies cosmetic-only siblings; writes `cache/<channel>/cosmetic_variants.json`.
12. **Walk ship-interior socpaks.** `nova/socpak_parser.py` follows each ship entity's `SVehicleObjectContainerParams.fileName` references into `.socpak` archives and counts `PersonalStorage_*` placements, for crew lockers that the loadout port chain does not reach.
13. **Build datasets.** Nineteen builders, registered in `BUILDERS` in `nova/__main__.py`, each receive the shared `BuildContext`. Small record families (mission broker entries, contract generators and templates, reputation, factions, star map) are read straight from the per-record files rather than through the stream parser.
14. **Write JSON** to `./output/<channel>/`, plus `output/<channel>.zip` unless `--no-package`.

> **Note on CryXML-binary `.xml` files:** Several directories under `cache/<channel>/Data/` contain files with an `.xml` extension that are CryXML binary (magic bytes `CryXmlB`) and must be converted via `unforge.exe` before any XML parser can read them. Known directories (see `nova/extractor.py::CRYXML_BINARY_DIRS`):
> - `Libs/Foundry/Records/entities/spaceships/`
> - `Libs/Foundry/Records/entities/groundvehicles/`
> - `Scripts/Entities/Vehicles/Implementations/Xml/` (hull mass, structural HP, thruster HP, port definitions)
> - `Scripts/Loadouts/` (external loadout files referenced by `SItemPortLoadoutXMLParams.loadoutPath`)
>
> The extractor scans these automatically. If a new binary-XML directory turns up, add it to `CRYXML_BINARY_DIRS`. See `DATA_SOURCES.md` → "CryXML-binary files".

### Run time and memory

Measured on PTU 5.0.203.46557:

- Fresh extraction: about 21 minutes, peak memory about 14 GB.
- Cached rerun (builders only): about 3 minutes, peak memory about 5 GB.

### Oversized contract records

`unforge` inlines `MissionProperty` references inside each other. On SC 5.0 this makes one ContractGenerator record (`FTL_CareerBoard`) unpack to 4.9 GB. Two things keep that manageable:

- The stream parser removes every `MissionProperty` except `MissionLocation_BP` from a ContractGenerator record as soon as it closes.
- The contracts builder stream-parses each generator file on its own: a nested `MissionProperty` is dropped when it closes, a top-level one is replaced by a compact summary, and each contract element is released once read.

## Project layout

```
nova/
├── __main__.py              CLI entry point, orchestration (Live + auto-PTU), BUILDERS registry
├── config.py                Config loader, channel and version detection
├── tool_downloader.py       Fetches unp4k/unforge on first run
├── extractor.py             unp4k + entity-file extraction + CRYXML_BINARY_DIRS scan
├── converter.py             DCB → XML, CryXML → XML, Game2.xml assembly
├── dataforge_parser.py      Single-pass stream parse of Game2.xml
├── record_files.py          Helpers for builders that read per-record XML files directly
├── mission_units.py         Chance and share values of missions and contracts as percentages
├── tag_db_parser.py         TagDatabase → GUID-keyed tag map
├── entity_parser.py         Per-entity XML parsing
├── vehicle_impl_parser.py   Vehicle implementations: ports, structural parts, variants
├── cosmetic_classifier.py   Ship-level cosmetic-variant detection (XML diff over siblings)
├── socpak_parser.py         Ship-interior PersonalStorage walk via .socpak archives
├── loot_parser.py           Loot graph pass over Game2.xml
├── loot_match.py            Evaluates the loot graph: which items drop from which containers
├── npc_loadouts.py          NPC default loadouts → worn and carried gear
├── npc_locations.py         NPC spawn chains → locations, missions and contracts
├── loot_query.py            CLI lookup: where can an item be looted
├── matrix.py                RSI ship-matrix fetcher + matcher (FlightReady / Thumbnail tags)
├── utils.py                 Shared helpers (safe_float, parse_localization, ...)
└── builders/
    ├── slices.py            Projects merged ship+vehicle records into the 5 vehicle/equipment shapes
    ├── stditem.py           Builds the stdItem block for every item record
    ├── ships.py             Ship dataset builder + filter stack
    ├── vehicles.py          Ground-vehicle dataset builder
    ├── ship_equipment.py    Ship/vehicle stdItem records
    ├── fps_weapons.py       FPS weapon stdItem records
    ├── fps_attachments.py   FPS attachment stdItem records
    ├── cosmetic.py          Item-level cosmetic-variant detection (gameplay signature)
    ├── resources.py         resources.json
    ├── mineables.py         mineables.json
    ├── blueprints.py        blueprints.json
    ├── missions.py          missions.json (contracts and scenario tiers that grant blueprints)
    ├── mission_board.py     mission_board.json (MissionBrokerEntry records)
    ├── contracts.py         contracts.json (every ContractGenerator contract)
    ├── factions.py          factions.json
    ├── standings.py         standings.json
    ├── reputation_scopes.py reputation_scopes.json
    ├── localities.py        localities.json
    ├── tags.py              tags.json
    ├── mission_types.py     mission_types.json
    ├── scenarios.py         scenarios.json
    └── loot.py              loot_locations.json
scripts/
└── patch_diff.py            HTML diff report between two output snapshots
docs/                        Design notes (loot model, weapon DPS model, runbooks)
```

## Output files

Nineteen JSON datasets in `output/<channel>/`, plus `metadata.json`:

| File | Reference | Content |
|------|-----------|---------|
| `vehicle_metadata.json` | entry_0 | Catalog metadata (scalar Cargo, Type, store/PU placeholders, FlightReady, Thumbnail) |
| `vehicle_stats.json` | entry_1 | Detailed spec (object Cargo, FlightCharacteristics, FuelManagement, FlightReady, ...) |
| `vehicle_hardpoints.json` | entry_2 | PortTags, Hull.Structure with VitalParts, Hardpoints with per-port sizes, `Types`, `Flags` and `RequiredTags` as authored, ore pods as slots, FlightReady |
| `vehicle_equipment.json` | entry_3 | Ship/vehicle equipment stdItem records |
| `fps_equipment.json` | entry_4 | FPS weapons + attachments stdItem records, cosmetic skin variants tagged inline |
| `resources.json` | - | Crafting resources keyed by GUID, referenced from `blueprints.json` slot `Costs[]` |
| `mineables.json` | - | Mining physics per ore/raw material (instability, resistance, optimal window, explosion multiplier, cluster factor) from `MineableElement` records; `ResourceGUID` joins the resource GUID space |
| `blueprints.json` | - | Crafting recipes per target item, with `RewardSources[]` linking to `missions.json`, `DefaultKnown` (starter blueprint) and `Obtainable` |
| `missions.json` | - | Contracts (and synthetic scenario-tier entries) that grant blueprints. References factions/standings/localities/tags by ClassName |
| `mission_board.json` | - | `MissionBrokerEntry` catalog: localized title/description, type, giver, buy-in, instance limits, rewards, deadline, reputation gates and rewards, cooldown and failure flags, unlock chain (`CompletionTags`, `RequiredCompletedMissionTags`, `RequiredMissions`), `PartialRewards`, and the location filters, spawn groups and hauling orders of each entry |
| `contracts.json` | - | Every contract of the ContractGenerator system (career, list, legacy, intro and PVP bounty contracts), resolved through template → handler → contract. See "Reputation and contracts" below |
| `factions.json` | - | FactionReputation catalog: localized DisplayName, HQ/Leadership/Area/Focus, reputation ladders shown, hostile/allied thresholds, linked `Faction` records with `FactionType`, allies and enemies |
| `standings.json` | - | Reputation rank steps with `MinReputation`, the scopes each rank belongs to, drift, perk text and reward bonus |
| `reputation_scopes.json` | - | Reputation ladders: ceiling, initial value, ordered standings, and the factions that show each ladder |
| `localities.json` | - | Region/sub-region records (Nyx, Pyro, Pyro_RegionA, ...) |
| `tags.json` | - | TagDatabase catalog (GUID-keyed object map) |
| `mission_types.json` | - | MissionType catalog (BountyHunter, Collection, Hauling, Mining, ...) |
| `scenarios.json` | - | MissionScenario schedule/gating records (autoCreate, trackProgress, scheduleEnabled) referenced by contract prerequisites |
| `loot_locations.json` | - | Where each lootable item can drop: slot presets resolved to bodies/systems via socpak placements, `reachable` / `blockedBy` per item, plus NPC worn gear (`npcLoadouts`, `wornBy`), NPC spawn locations (`npcLocations`, `locationTemplates`) and the missions that spawn an NPC (`npcMissions`, `missions`). Shops are out of scope. See `docs/loot_model.md` |

`metadata.json` carries `gameVersion` (public patch format `<patch>.<p4_changelist>` such as `5.0.0.13350365`, derived from the RSI launcher log including its rotated file; falls back to the build-manifest `Branch`), `buildBranch`, `buildVersion`, `p4Change`, `buildDate`, `channel`, `extractionTimestamp`, `novaVersion` and per-dataset counts.

### Blueprint → mission drop graph

`blueprints.json`, `missions.json`, `factions.json`, `standings.json`, `localities.json` and `tags.json` form a normalized reference graph; `ClassName` is the join key throughout (GUIDs are exposed but secondary). Two reward mechanisms are surfaced uniformly through `missions.json`:

- **Contract:** `<BlueprintRewards chance="X" blueprintPool="..."><missionResults>...</missionResults></BlueprintRewards>` on a `(Career)Contract`. `RewardSources[].EffectiveChance = chance × (weight_in_pool / sum_weights)`.
- **ScenarioTier:** `STierReward minPoints="X"` on a `ScenarioProgress`. No chance, tier-gated by points. `ClassName` is synthetic: `<ScenarioClassName>.Tier_<minPoints>`.

### Reputation and contracts

The game has two mission systems. `mission_board.json` holds the `MissionBrokerEntry` records; `contracts.json` holds the ContractGenerator contracts, of which `missions.json` is the blueprint-granting subset (same `Id`).

Each `contracts.json` entry is resolved from three layers, later wins: contract template → generator handler (`defaultAvailability`, `contractParams`) → contract. Values are emitted as authored, except chance and share values, which are stated as percentages whichever scale CIG authored them on (`nova/mission_units.py`; the same holds for chance and percent `Properties` in `mission_board.json`). Classification (space or ground, threat level, crew advice) is left to the consumer.

| Group | Fields |
|-------|--------|
| Identity | `Id`, `Kind`, `ClassName`, `GeneratorClassName`, `HandlerKind`, `HandlerDebugName`, `Title`, `Description`, `Contractor`, `TemplateClassName`, `MissionTypeClassName`, `NotForRelease`, `WorkInProgress` |
| Who pays, who may take it | `FactionClassName`, `ReputationScopeClassName`, `StandingMinClassName`, `StandingMaxClassName`, `Prerequisites` (localities, reputation, completed-contract tags, crime stat), `RequiredActiveScenarios`, `Illegal` |
| Reputation | `ReputationResults[]`: per set of mission results (`Success`, `FailedTimeout`, `FailedDeath`, `Aborted`, `Failed`) the faction, scope and resolved `RewardAmount`. `CalculatedReputation` names the target where the amount is computed at runtime. `PartialRewards` gives the payout bands of a partly completed contract |
| Pacing | `Availability` (cooldowns after completing, abandoning and failing, once-only, sharing, fail-on-crime flags), `Generation` (instance limits, respawn time, instance lifetime), `TimeToComplete`, `Deadline`, `BuyIn` |
| Difficulty | `Difficulty`: CIG's profile plus `MechanicalSkill`, `MentalLoad`, `RiskOfLoss` and `GameKnowledge` |
| What happens | `Params` (scalar mission properties such as wave counts and delays), `Locations` (tag terms, distance limits, location class/function/size conditions), `ShipSpawns`, `NpcSpawns`, `EntitySpawns`, `HaulingOrders` (resource, SCU range, largest container), `Modifiers`, `Objectives`, `Results` (items, fixed rewards, completion tags, badge awards) |

Join keys:

- `FactionClassName` → `factions.json`. `FactionType` there (`Lawful`, `Unlawful`, `LawEnforcement`) comes from the linked `Faction` records; the older `Lawful` flag is derived from the class name.
- `ReputationScopeClassName` → `reputation_scopes.json`, which lists the ladder's standings in order. A standing can sit in several scopes; `standings.json` lists them in `ScopeClassNames`.
- `StandingMinClassName` / `StandingMaxClassName` → `standings.json`.
- Tags in spawn groups and location filters are tag names from `tags.json`; a tag missing from the database stays a GUID.

Known gaps:

- SubContract variants are counted (`SubContractCount`), not expanded.
- Location class, function and size conditions are GUIDs. The DCB lists them but holds no record that names them.
- Hauling resources are named through the commodity entity that contains them, with `resources.json` as fallback; a resource no commodity entity covers keeps only its GUID.
- Properties of type `CombinedDataSetEntries`, `AIName`, `TimeTrialRace`, `AutoSpawns`, `MissionItem` and `Organization` are reduced to their type under `OtherProperties`.

## Output format

The output format is stable across runs and documented field by field in `DATA_SOURCES.md`. New fields are additive. A few design choices to be aware of:

1. **DPS rounding.** `AMRS_LaserCannon_S4`, `APAR_MassDriver_S2` and `KLWE_MassDriver_S2` each end up ±0.01 off some external sources for one DPS value. Python's `round()` uses banker's rounding; matching the other rounding mode would require IEEE 754 float-aware rounding that breaks other weapons.
2. **FPS catalogue includes cosmetic variants.** `fps_equipment.json` emits all player-equippable FPS items including skin variants (`apar_special_ballistic_01_black02`, etc.). Cosmetic variants are tagged inline with `CosmeticVariantOf: <base_classname>` so consumers can hide, aggregate or expose them. See `nova/builders/cosmetic.py`.
3. **Extended equipment surface.** Additional gameplay fields are surfaced on every ship/FPS item: per-firing-mode `Recoil`, `Crafting`, magazine `Capacity`, `Aim` block, `PowerModes`, `Durability.Wear`, ammunition `Projectile`/`Impulse`/`ArmorPenetration`.

## How the `stdItem` format is built

The builders translate the game's component-based entity data into the flatter `stdItem` format. Key conventions:

### Class presence
1. **`_TYPES_NEVER_CLASS`** (ShieldController, WheeledController, ToolArm, Armor.Light/Heavy, WeaponGun.UNDEFINED, Turret.NoseMounted, Paints.Personal, MiningModifier.UNDEFINED, SalvageFieldEmitter.UNDEFINED, Missile.UNDEFINED/Rocket, Flair_Cockpit.Flair_Hanging) → never.
2. **`name == "@LOC_PLACEHOLDER"`** + type in `_TYPES_PLACEHOLDER_FORCE_CLASS` (WeaponGun.Gun, Radar.MidRangeRadar, Scanner.Scanner, AmmoBox.Magazine) → Class = `"@LOC_PLACEHOLDER"`.
3. **Armor.Medium** → only items in the `_ARMOR_MEDIUM_WITH_CLASS` allowlist (18 specific ship variants).
4. **Specific blocklists**: `_MISSILERACK_WITHOUT_CLASS`, `_PAINTS_WITHOUT_CLASS`, `_TURRETS_WITHOUT_CLASS`, `_CLASS_OMIT_CLASSNAMES` → never.
5. **WeaponDefensive.CountermeasureLauncher** uses the inverted rule (empty desc → Class), except that the `_WEAPONDEFENSIVE_MFR_WITH_CLASS` allowlist (ANVL/CNOU/XNAA/MIS) always includes and `_WEAPONDEFENSIVE_CN_WITHOUT_CLASS` always excludes.
6. **Default:** include Class iff the description is non-empty (not `@LOC_EMPTY`/`@LOC_PLACEHOLDER`/empty).

### Class values
`_class_value()` resolves in this order:

1. `_CLASS_VALUE_OVERRIDES` (ship-integrated components such as `COOL_AEGS_S04_Reclaimer` → `Industrial`).
2. The `Class:` line in the metadata header of the localized description. A manufacturer builds more than one class, so the game text is the primary source. FPS items are excluded here; their class is derived structurally.
3. For component types (Shield/Cooler/PowerPlant/QuantumDrive/Radar/LifeSupportGenerator/JumpDrive/QuantumInterdictionGenerator) with a manufacturer → `MANUFACTURER_CLASS[code]`. LifeSupport: `attachDef.size == 4` → `""`, other sizes → `"Civilian"`.
4. Otherwise `""`.

### Grade
An item states its grade twice: `AttachDef Grade` (1–4) and a `Grade: X` line in the localized description, which is what the player sees. Where both exist and disagree, the description wins. Items whose description states no grade keep the numeric field.

### Mass exclusions
- Type in `_TYPES_NO_MASS` (FlightController, Armor.*, ShieldController, WheeledController, Turret.PDCTurret, SelfDestruct, UtilityTurret.MannedTurret, SalvageModifier, TurretBase.MannedTurret, Door.UNDEFINED, Flair_Cockpit.Flair_Static, WeaponGun.UNDEFINED, Paints.Personal) → skip.
- Base in `_BASE_TYPES_NO_MASS` (Paints) → skip.
- Volume=1 placeholder for Turret.* / Flair_Cockpit.Flair_Static / ToolArm.UNDEFINED → skip.
- Container.Cargo mining pods (ResourceContainer-only, no inventory) / `attachDef.tags == "TMBL_Cyclone_Module"` / placeholder CargoGrid_Main → skip.
- GroundVehicleMissileLauncher with non-placeholder `displayName` (vehicle-integrated rack) → skip.
- Turret.TopTurret/BottomTurret with `"Remote"` in `attachDef.name` → skip.
- Module.UNDEFINED placeholder-volume → skip.
- Salvage heads (no `SDistortionParams` component) → skip.
- `_MISSILERACK_WITHOUT_MASS` blocklist (2 items).
- `_MASS_FORCE_INCLUDE` allowlist wins (10 items).

### Hardpoints and hull
- **Port definitions are emitted as authored.** Sizes, `Types` and `Flags` come from the port definition (vehicle impl, or the parent item's own port list for mounts promoted from an attached part), not from the installed item. A loadout entry naming a port its parent does not have is dropped.
- **Default items.** A port that the loadout does not mention is filled from its `SItemPortDef` `defaultItem`. An explicit loadout entry for the port, even an empty one, wins.
- **Impl-only ports** are matched against the loadout case-insensitively, so a port spelled differently in loadout and impl is emitted once.
- **Ore pods** (`CargoContainers`) carry the same slot fields as other hardpoints: `PortName`, `MinSize`/`MaxSize`, `Types`, `PortTags`/`RequiredTags`, `Flags`, `Uneditable` and a `BaseLoadout` naming the installed pod.
- **VitalParts.** A structural part is vital when its own `<DamageBehaviors>` hands off to a `DamagesGroup` containing a `class="Destroy"` behavior. The whole part tree is walked. Hull mass and `Hull.StructureHealthPoints` are computed from the part list after variant modifications are applied.

### Key formulas
- **CargoGrid** Width/Depth/Height = `floor(interiorDimensions.{x,y,z} / 1.25)` (SC grid slot = 1.25 m).
- **Ifcs Blade modifier:** applied from the referenced `SIFCSModifiersLegacy` record's `numbers`/`vectors` deltas (cached as `ctx.ifcs_modifiers`).
- **AfterBurner.Capacitor.RegenerationTime** = `round(Size / RegenPerSec, 1)`.
- **Radar GroundSensitivity** = `max(0, IR_sensitivity + ground_add)` applied uniformly to all signals.
- **Radar signal index map**: `0=EM, 1=IR, 2=CS, 3=DB, 4=RS, 5=ID, 6=Scan1, 7=Scan2`.
- **Missile.MaxDistance** = `round(linearSpeed × maxLifetime)`.
- **QuantumDrive.FuelRate** = `raw_quantumFuelRequirement / 1e6`.
- **JumpDrive.TuningDecayRate** = `alignmentDecayRate` (ref convention; raw `tuningDecayRate` differs).
- **Turret pitchAxis** inherits `LowestAngle`/`HighestAngle` from `yawAxis` (speed/decay from pitch's own data).
- **Sequence weapon RPM**: `effective = total_shots × 60 / sum(entry_times)`. The inner `fireRate` is a per-barrel limit, so ship sequence weapons are capped at `n_barrels × fireRate`.
- **Weapon DPS** = `(impact + detonation) × pellets × chargeDmgMult × RPM / 60`. One cadence calculation (`stditem._firing_cadence`) feeds both the stdItem weapon block and the ship DPS rollup. Model and evidence: `docs/weapon_dps_model.md`.
- **VehicleMod mining buffs** (type `UNDEFINED.Gun`): 4-entry zero-filled `RegenBuffModifier` + `SalvageBuffModifier`.

## Cosmetic-variant handling

Two distinct cosmetic systems run during build:

- **Ship-level** (`nova/cosmetic_classifier.py`): XML-diffs ships sharing the same `vehicleDefinition`; cosmetic-only siblings are filtered from emit. Writes `cosmetic_variants.json` to the channel cache for downstream tools.
- **Item-level** (`nova/builders/cosmetic.py`): hashes a "gameplay signature" of each stdItem record (stripping cosmetic shell fields). Variants are tagged with `CosmeticVariantOf: <base>` rather than dropped.

## Tools

Look up where an item can be looted, which NPCs wear it and where they spawn:

```
py -m nova.loot_query "Stoic Suppressor"
py -m nova.loot_query arma_barrel_supp_s2_03 --channel PTU
```

Generate an HTML diff report between two output snapshots (two builds, or Live against PTU):

```
py scripts/patch_diff.py <prev_dir> <new_dir> <out.html>
```

## Caching

Cache files land per channel in `./cache/<channel>/`, plus one shared file at `./cache/`:

- `cache/rsi_flight_ready.json`: RSI ship-matrix snapshot (shared by Live and PTU; refetched at the start of every run)
- `cache/<channel>/Data/`: unpacked game files, per-record XML and the assembled `Game2.xml`
- `cache/<channel>/parsed_*.json`: results of the `Game2.xml` stream parse, one file per record family (`items`, `vehicles`, `guids`, `manufacturers`, `ammo`, `inventory`, `ifcs_modifiers`, `gimbal_modifiers`, `crafting`, `gpp`, `recoil_configs`, `recoil_modifiers`, `weapon_recoil_configs`, `misfire_defs`, `blueprint_pools`, `faction_reputation`, `standings`, `reputation_scopes`, `localities`, `contract_rewards`, `scenario_rewards`, `mission_types`, `contract_templates`, `mission_scenarios`)
- `cache/<channel>/parsed_tags.json`: tag database (rewritten on every run from the unpacked `TagDatabase` record; read back only when that record is missing)
- `cache/<channel>/parsed_loot.json`: loot graph (carries a schema version; an older schema is reparsed)
- `cache/<channel>/parsed_ship_storage.json`: per-ship interior PersonalStorage placement counts
- `cache/<channel>/cosmetic_variants.json`: ship ClassNames flagged by the cosmetic classifier

Which step to repeat after a code change:

- Builder change only: run again as is. The parsed caches are reused and every builder runs.
- Change to `dataforge_parser.py`: delete `cache/<channel>/parsed_*.json` first.
- New game build: the parsed caches are discarded automatically when `Game2.xml` is newer than they are. `--force` wipes the entire channel cache and re-unpacks.

## Development notes

- Classification must be driven by structural fields in the source data, not by `Name`, `ClassName`, `DisplayName` or file path. See `.claude/CLAUDE.md`, and `NAME_FILTERS.md` for the audit of remaining name-based filters.
- Both `fireActions` scope and nested `elem.iter()` matter: the parser restricts fire-action iteration to `<fireActions>` so a reference `SWeaponActionFireSingleParams` inside `<aimAction>` is not double-counted.
- `ET.iterparse` with stream-clear is used for `Game2.xml` to stay within memory. Elements inside recognized record types (AmmoParams, EntityClassDefinition, etc.) are preserved via an `in_record` flag; anything else is cleared immediately.
- CryXML binary entity files are converted to text XML in `extractor.py` before parsing.
- The reference format uses several conventions that are not derivable from raw data (pitchAxis angle-limit inheritance, specific className allow/block lists). These are captured as constants at the top of `builders/stditem.py`.

## License

The source code in this repository is licensed under the
[GNU Affero General Public License v3.0](./LICENSE) (AGPL-3.0). If you modify
it and distribute it or run it as a network service, you must make your
modified source available under the same license.

This license covers the code only. Star Citizen, its game data, and any data
extracted from it (including the `Live.zip` / `output` files) are the property
of Cloud Imperium Games and are not covered by this license. This project is
unofficial and not affiliated with or endorsed by Cloud Imperium Games.
