# Star Citizen Item Data Sources Reference

This document catalogs the exact source of every field in the `stdItem` output format, tracing from the Game2.xml (DataForge) XML structure through the parser layers to the final builder output.

## Overview

The data extraction pipeline follows this flow:

1. **DataForge (Game2.xml)** → EntityClassDefinition records with Components and AttachDef
2. **dataforge_parser.py** → stream parses XML, extracts components and item definitions
3. **stditem.py** → builds stdItem JSON with full component data and cross-references
4. **builders/ships.py** → ship-level aggregation of components

---

## CryXML-binary files (require conversion)

Many `.xml` files extracted from `Data.p4k` are **CryXML binary format**, not text XML — they have `.xml` extension but start with the magic bytes `CryXmlB`. These must be converted to readable text via `unforge.exe` before any XML parser can read them. `unforge.exe` is bundled at `tools/unforge.exe` and operates in-place on the file.

### Detection
A file is CryXML-binary if its first 8 bytes start with `b"CryXml"`. Text XML files start with `b"<"`. The converter at `nova/converter.py::convert_entities` inspects the file header and re-runs `unforge` on any .xml with the binary signature — even ones previously cached.

### Known directories containing CryXML-binary .xml files
These are listed in `nova/extractor.py::CRYXML_BINARY_DIRS` and scanned automatically during Stage 3 (`scan_cryxml_binaries`):

| Path (under `cache/Data/`) | Purpose |
|---|---|
| `Libs/Foundry/Records/entities/spaceships/` | Ship entity definitions (ports, vehicle params, components) |
| `Libs/Foundry/Records/entities/groundvehicles/` | Ground-vehicle entity definitions |
| `Scripts/Entities/Vehicles/Implementations/Xml/` | Vehicle implementation XMLs (hull mass, structural HP tree, thruster HP, port definitions) |
| `Scripts/Loadouts/` | External loadout files referenced by `SItemPortLoadoutXMLParams.loadoutPath` |

If a new source dir of CryXML-binary files is added later, append it to `CRYXML_BINARY_DIRS` — the scan-and-convert step will pick them up on the next run. Don't try to parse a binary .xml directly; always run the conversion first.

### Pipeline sequencing
The flow is:

1. **Stage 1 — Extract**: `unp4k.exe` unpacks `Data.p4k` into `cache/`. Files land as-is (some text, some CryXML-binary).
2. **Stage 2 — DCB convert**: `Game2.dcb` → `Game2.xml` (via `unforge`). Two output formats are handled transparently by `nova/converter.convert_game_dcb`: legacy single-XML emit (unforge ≤ v4.0.82), and v4.0.83+'s per-record-file emit under `Libs/Foundry/Records/<category>/<name>.xml` — the latter is assembled into a single `<DataForge>...</DataForge>` envelope with malformed records skipped (CIG ships at least one — `TagDatabase.TagDatabase.xml` — with unbalanced tags).
3. **Stage 3 — Entity collection + CryXML scan**: `get_entity_files` collects the curated ship/ground entity lists, then `scan_cryxml_binaries` walks `CRYXML_BINARY_DIRS` and adds anything else whose header shows it's still binary.
4. **Stage 4 — Convert CryXML to text**: all collected paths go through `convert_entities`, which `unforge`s each binary file in place.
5. **Stage 5+**: parsers/builders consume now-readable text XML.

The conversion is idempotent — running the pipeline again after a fresh extract won't re-convert already-text files (the magic-byte check gates the conversion).

---

## Top-Level Item Fields

### ClassName
- **Target**: `stdItem.ClassName`
- **Source**: `EntityClassDefinition.tag` (after "." split)
- **Parser**: `dataforge_parser._parse_entity_record()` line 363
- **Builder**: `stditem.build_std_item()` line 253
- **Transformation**: Direct from parsed record

### Name
- **Target**: `stdItem.Name`
- **Source**: `EntityClassDefinition/Components/SItemDefinition/Localization@Name`
- **Parser**: `dataforge_parser._parse_attach_def()` line 527
- **Builder**: `stditem._resolve_item_name()` line 603-611
- **Transformation**: Resolved via `ctx.resolve_name()`, falls back to ClassName if unresolved or placeholder

### Description
- **Target**: `stdItem.Description`
- **Source**: `EntityClassDefinition/Components/SItemDefinition/Localization@Description`
- **Parser**: `dataforge_parser._parse_attach_def()` line 529
- **Builder**: `stditem.build_std_item()` line 250, 262-268
- **Transformation**: Via `_clean_description()` (line 614-635), removes metadata prefix and normalizes newlines; excluded if unresolved @-key or empty

### Classification
- **Target**: `stdItem.Classification`
- **Source**: `EntityClassDefinition/Components/SItemDefinition@Type`, `@SubType`, plus `__path` context
- **Parser**: `dataforge_parser._parse_attach_def()` line 514-519
- **Builder**: `stditem._build_classification()` line 646-668
- **Transformation**: Prefix is "FPS" if "fps" in path (excluding "_fps_balance") or "personal" in type; otherwise "Ship". Appends Type/SubType parts, removes UNDEFINED suffix.

### Type (full_type)
- **Target**: `stdItem.Type`
- **Source**: `EntityClassDefinition/Components/SItemDefinition@Type.SubType` (joined with ".")
- **Parser**: `dataforge_parser._parse_attach_def()` line 514-519
- **Builder**: `stditem.build_std_item()` line 245-248
- **Transformation**: `"{Type}.{SubType}"` if SubType exists, else just Type; preserves ".UNDEFINED" suffix

### Size
- **Target**: `stdItem.Size`
- **Source**: `EntityClassDefinition/Components/SItemDefinition@Size`
- **Parser**: `dataforge_parser._parse_attach_def()` line 515, `safe_int()`
- **Builder**: `stditem.build_std_item()` line 254
- **Transformation**: Integer, direct assignment

### Grade
- **Target**: `stdItem.Grade`
- **Source**: `EntityClassDefinition/Components/SItemDefinition@Grade`
- **Parser**: `dataforge_parser._parse_attach_def()` line 516, `safe_int()`
- **Builder**: `stditem.build_std_item()` line 255
- **Transformation**: Integer, direct assignment

### Class
- **Target**: `stdItem.Class`
- **Source**: Conditional logic based on description presence and type patterns; manufacturer code via SCItemManufacturer record
- **Parser**: Multiple: `_parse_attach_def()` (line 514-529), `stream_parse_dataforge()` (line 126-136 for manufacturers)
- **Builder**: `stditem.build_std_item()` line 337-396
- **Transformation**: Complex rule set:
  - Types in `_TYPES_NEVER_CLASS` → omit Class
  - Armor.Medium → only if ClassName in `_ARMOR_MEDIUM_WITH_CLASS`
  - MissileLauncher.MissileRack → omit if in `_MISSILERACK_WITHOUT_CLASS`
  - Turret.GunTurret → omit if in `_TURRETS_WITHOUT_CLASS`
  - For components (Shield, Cooler, etc.), set to manufacturer class via `MANUFACTURER_CLASS` dict (line 222-237)
  - Default: Class = "" if description is real localization key, else omit

### Manufacturer
- **Target**: `stdItem.Manufacturer`
- **Source**: `EntityClassDefinition/Components/SItemDefinition@Manufacturer` (GUID) → cross-reference `SCItemManufacturer` record
- **Parser**: `dataforge_parser._parse_attach_def()` line 521-523, `stream_parse_dataforge()` line 126-136
- **Builder**: `stditem.build_std_item()` line 332-335, via `ctx.get_manufacturer()`
- **Transformation**: GUID lookup returns manufacturer name; omits if GUID is null/zero GUID

### Tags
- **Target**: `stdItem.Tags`
- **Source**: `EntityClassDefinition/Components/SItemDefinition@Tags` (space-separated string)
- **Parser**: `dataforge_parser._parse_attach_def()` line 517
- **Builder**: `stditem.build_std_item()` line 269-271
- **Transformation**: Split on whitespace, filter empty strings; omit if empty list

### RequiredTags
- **Target**: `stdItem.RequiredTags`
- **Source**: `EntityClassDefinition/Components/SItemDefinition@RequiredTags` (space-separated string)
- **Parser**: `dataforge_parser._parse_attach_def()` line 518
- **Builder**: `stditem.build_std_item()` line 274-276
- **Transformation**: Split on whitespace; omit if empty

### Mass
- **Target**: `stdItem.Mass`
- **Source**: `EntityClassDefinition/Components/SEntityPhysicsControllerParams/PhysType/SEntityRigidPhysicsControllerParams@Mass`
- **Parser**: `dataforge_parser._parse_entity_record()` line 449-458
- **Builder**: `stditem.build_std_item()` line 285-325
- **Transformation**: Float value from `safe_float()`; omit for types in `_TYPES_NO_MASS`, base types in `_BASE_TYPES_NO_MASS`, or specific conditions (volume==1 placeholders, ship-integrated modules). Forced inclusion for items in `_MASS_FORCE_INCLUDE`.

### Volume
- **Target**: `stdItem.Volume`
- **Source**: `EntityClassDefinition/Components/SItemDefinition/.../SMicroCargoUnit@microSCU`
- **Parser**: `dataforge_parser._parse_attach_def()` line 532-534
- **Builder**: `stditem.build_std_item()` line 327-329
- **Transformation**: Integer from inventory occupancy; omit if zero/missing

---

## Durability Block

### Durability.Health
- **Target**: `stdItem.Durability.Health`
- **Source**: `EntityClassDefinition/Components/SHealthComponentParams@Health`
- **Parser**: `dataforge_parser._parse_health_params()` line 565-582
- **Builder**: `stditem._build_durability()` line 671-725, line 674
- **Transformation**: Direct float value from `safe_float()`

### Durability.DamageMultipliers
- **Target**: `stdItem.Durability.DamageMultipliers`
- **Source**: `EntityClassDefinition/Components/SHealthComponentParams/DamageResistance/{Physical|Energy|Distortion|Thermal|Biochemical|Stun}Resistance@Multiplier`
- **Parser**: `dataforge_parser._parse_health_params()` line 572-580
- **Builder**: `stditem._build_durability()` line 694-703
- **Transformation**: Capitalized damage type keys with float values; omit if zero or missing

### Durability.Distortion
- **Target**: `stdItem.Durability.Distortion`
- **Source**: `EntityClassDefinition/Components/SDistortionParams@{Maximum, DecayDelay, DecayRate, RecoveryRatio}`
- **Parser**: Generic component capture via `_elem_to_dict()` line 499, stored as `SDistortionParams`
- **Builder**: `stditem._build_durability()` line 678-692
- **Transformation**: Object with MaximumDamage, DecayDelay, DecayRate (rounded to 7 decimals), RecoveryTime (calculated as DecayDelay + effective_damage / DecayRate)

### Durability.Lifetime
- **Target**: `stdItem.Durability.Lifetime`
- **Source**: `EntityClassDefinition/Components/SDegradationParams/accumulators/SWearAccumulatorParams@MaxLifetimeHours`
- **Parser**: Generic component capture line 499; extracted in stditem line 416-424
- **Builder**: `stditem.build_std_item()` line 416-431, `stditem._build_durability()` line 675-676
- **Transformation**: Float hours from accumulated wear params; only included if degradation present

### Durability.Misfire
- **Target**: `stdItem.Durability.Misfire`
- **Source**: `EntityClassDefinition/Components/EntityComponentMisfireParams/misfires/SHostExplosionEffect@{explosionChance, explosionCountdown, healthCancelRatio}`
- **Parser**: Generic component capture line 499
- **Builder**: `stditem.build_std_item()` line 402-414, `stditem._build_durability()` line 705-713
- **Transformation**: Explosion sub-object with Chance, Countdown, HealthCancelRatio (floats)

### Durability.SelfRepair
- **Target**: `stdItem.Durability.SelfRepair`
- **Source**: `EntityClassDefinition/Components/ItemResourceComponentParams/selfRepair@{maxRepairCount, timeToRepair, healthRatio}`
- **Parser**: Generic component capture line 499
- **Builder**: `stditem._build_durability()` line 716-723
- **Transformation**: Object with MaxRepair, TimeToRepair, HealthRatio (floats)

---

## HeatController Block

### HeatController.EnableHeat
- **Target**: `stdItem.HeatController.EnableHeat`
- **Source**: `EntityClassDefinition/Components/SEntityPhysicsControllerParams/temperature@enable` (or SAttachableComponentParams derived heat, 0/1 string)
- **Parser**: `dataforge_parser._parse_entity_record()` line 461-495
- **Builder**: `stditem.build_std_item()` line 441-446, `stditem._build_heat_controller_from_hc()` line 904-936
- **Transformation**: Boolean from safe_bool(); default False

### HeatController.InitialTemperature
- **Target**: `stdItem.HeatController.InitialTemperature`
- **Source**: `EntityClassDefinition/Components/SEntityPhysicsControllerParams/temperature@initialTemperature`
- **Parser**: `dataforge_parser._parse_entity_record()` line 465
- **Builder**: `stditem._build_heat_controller_from_hc()` line 908
- **Transformation**: Float; default -1

### HeatController.MinOperatingTemperature
- **Target**: `stdItem.HeatController.MinOperatingTemperature`
- **Source**: `EntityClassDefinition/Components/SEntityPhysicsControllerParams/temperature/itemResourceParams@minOperatingTemperature`
- **Parser**: `dataforge_parser._parse_entity_record()` line 485
- **Builder**: `stditem._build_heat_controller_from_hc()` line 910
- **Transformation**: Float; default 0

### HeatController.MinCoolingTemperature
- **Target**: `stdItem.HeatController.MinCoolingTemperature`
- **Source**: `EntityClassDefinition/Components/SEntityPhysicsControllerParams/temperature/itemResourceParams@minCoolingTemperature`
- **Parser**: `dataforge_parser._parse_entity_record()` line 486
- **Builder**: `stditem._build_heat_controller_from_hc()` line 911
- **Transformation**: Float; default 300

### HeatController.CoolingEqualization
- **Target**: `stdItem.HeatController.CoolingEqualization`
- **Source**: `EntityClassDefinition/Components/SEntityPhysicsControllerParams/temperature/CoolingEqualizationRateAtTemperatureDifference@{coolingEqualizationRate, temperatureDifference}`
- **Parser**: `dataforge_parser._parse_entity_record()` line 468-473
- **Builder**: `stditem._build_heat_controller_from_hc()` line 913-918
- **Transformation**: Object with EqualizationRate, TemperatureDifference (floats)

### HeatController.Signature
- **Target**: `stdItem.HeatController.Signature`
- **Source**: `EntityClassDefinition/Components/SEntityPhysicsControllerParams/temperature/signatureParams@{enable, minimumTemperatureForIR, temperatureToIR}`
- **Parser**: `dataforge_parser._parse_entity_record()` line 475-481
- **Builder**: `stditem._build_heat_controller_from_hc()` line 920-926
- **Transformation**: Object with EnableSignature (bool), MinTemperatureForIR (float), TemperatureToIR (float), StartIREmission (hardcoded 0.0)

### HeatController.Overheat
- **Target**: `stdItem.HeatController.Overheat`
- **Source**: `EntityClassDefinition/Components/SEntityPhysicsControllerParams/temperature/itemResourceParams@{enableOverheat, overheatTemperature, overheatWarningTemperature, overheatRecoveryTemperature}`
- **Parser**: `dataforge_parser._parse_entity_record()` line 487-492
- **Builder**: `stditem._build_heat_controller_from_hc()` line 928-934
- **Transformation**: Object with EnableOverheat (bool), MaxTemperature, WarningTemperature, RecoveryTemperature (floats)

### HeatController.PoweredAmbientCoolingMultiplier
- **Target**: `stdItem.HeatController.PoweredAmbientCoolingMultiplier`
- **Source**: `EntityClassDefinition/Components/SEntityPhysicsControllerParams/temperature/itemResourceParams@poweredAmbientCoolingMultiplier`
- **Parser**: `dataforge_parser._parse_entity_record()` line 493
- **Builder**: `stditem._build_heat_controller_from_hc()` line 909
- **Transformation**: Float; default 1

---

## ResourceNetwork Block

### ResourceNetwork (array of state objects)
- **Target**: `stdItem.ResourceNetwork`
- **Source**: `EntityClassDefinition/Components/ItemResourceComponentParams/states/ItemResourceState[]/deltas/{Consumption|Generation|Conversion}*`
- **Parser**: Generic component capture line 499
- **Builder**: `stditem.build_std_item()` line 433-438, `stditem._build_resource_network_from_irp()` line 728-819
- **Transformation**: Array of state objects, each with State name, Consumption[], Generation[], Signatures, PowerRanges, Conversion

### ResourceNetwork[].State
- **Target**: `stdItem.ResourceNetwork[].State`
- **Source**: `ItemResourceState@name` (or default "Online")
- **Parser**: Generic capture
- **Builder**: `stditem._build_resource_network_from_irp()` line 753, 814
- **Transformation**: String state name

### ResourceNetwork[].Consumption[]
- **Target**: `stdItem.ResourceNetwork[].Consumption[].Resource`
- **Source**: `ItemResourceComponentParams/states/ItemResourceState/deltas/{*Consumption*}/consumption@resource`
- **Parser**: Generic capture
- **Builder**: `stditem._build_resource_network_from_irp()` line 756-780, `_extract_consumption()` line 847-861
- **Transformation**: Array of consumption objects with Resource (string), UnitPerSec/MicroUnitPerSec/Segment (float), MinConsumptionFraction (float)

### ResourceNetwork[].Generation[]
- **Target**: `stdItem.ResourceNetwork[].Generation[].Resource`
- **Source**: `ItemResourceComponentParams/states/ItemResourceState/deltas/{*Generation*}/generation@resource`
- **Parser**: Generic capture
- **Builder**: `stditem._build_resource_network_from_irp()` line 756-784, `_extract_generation()` line 864-878
- **Transformation**: Array of generation objects with Resource (string), field name (UnitPerSec, etc.), MinConsumptionFraction

### ResourceNetwork[].Signatures
- **Target**: `stdItem.ResourceNetwork[].Signatures`
- **Source**: `ItemResourceState/signatureParams/{EMSignature|IRSignature}@{nominalSignature, decayRate}`
- **Parser**: Generic capture
- **Builder**: `stditem._build_resource_network_from_irp()` line 786-796
- **Transformation**: Object mapping signal type (Electromagnetic/Infrared) to {Nominal, DecayRate} (floats)

### ResourceNetwork[].PowerRanges
- **Target**: `stdItem.ResourceNetwork[].PowerRanges`
- **Source**: `ItemResourceState/powerRanges/{low|medium|high}@{start, modifier, registerRange}`
- **Parser**: Generic capture
- **Builder**: `stditem._build_resource_network_from_irp()` line 798-811
- **Transformation**: Object with low/medium/high keys, each containing Start, Modifier (floats), RegisterRange (bool from "1"/"true")

---

## Weapon Block

### Weapon.Ammunition
- **Target**: `stdItem.Weapon.Ammunition`
- **Source**: Cross-reference AmmoParams record via `SAmmoContainerComponentParams@ammoParamsRecord` GUID
- **Parser**: `dataforge_parser._parse_entity_record()` line 406-411, `_parse_ammo_params()` line 251-357
- **Builder**: `stditem._build_weapon_data()` line 956-1218, line 1108-1160
- **Transformation**: Object with Speed, LifeTime, Range (computed as speed×lifetime), Size, ImpactDamage, DetonationDamage, Penetration, ExplosionRadiusMin/Max, Capacity, DamageDrop (for SalvageHead items with impact damage)

### Weapon.Ammunition.ImpactDamage
- **Target**: `stdItem.Weapon.Ammunition.ImpactDamage`
- **Source**: `AmmoParams/.../BulletProjectileParams/damage/DamageInfo@{DamagePhysical, DamageEnergy, DamageDistortion, DamageThermal, DamageBiochemical, DamageStun}`
- **Parser**: `dataforge_parser._parse_ammo_params()` line 264-281
- **Builder**: `stditem._build_weapon_data()` line 1135-1142
- **Transformation**: Object with capitalized damage types (Physical, Energy, etc.) as keys; only non-zero values included

### Weapon.Ammunition.Penetration
- **Target**: `stdItem.Weapon.Ammunition.Penetration`
- **Source**: `AmmoParams/.../BulletProjectileParams/penetrationParams@{basePenetrationDistance, nearRadius, farRadius}`
- **Parser**: `dataforge_parser._parse_ammo_params()` line 306-312
- **Builder**: `stditem._build_weapon_data()` line 1128-1134
- **Transformation**: Object with BasePenetrationDistance, NearRadius, FarRadius (floats)

### Weapon.Firing[] (firing modes)
- **Target**: `stdItem.Weapon.Firing[]`
- **Source**: `EntityClassDefinition/Components/SCItemWeaponComponentParams/fireActions/{SWeaponActionFire*Params}` and wrapping elements (SWeaponActionSequenceParams, SWeaponActionFireChargedParams)
- **Parser**: `dataforge_parser._parse_weapon_params()` line 639-773
- **Builder**: `stditem._build_weapon_data()` line 963-1106
- **Transformation**: Complex parsing logic:
  - Sequence wrappers: first fire action inside gets fireType="sequence", includes sequenceEntries with timing
  - Charged wrappers: inner fire action with fireType="charged" + charge params
  - Top-level fire actions: single/rapid/burst
  - Beam/tractor/mining: specialized parsing
  - Effective RPM computed for charged/sequence modes based on charge time, cycle time, and entry delays

### Weapon.Firing[].Name
- **Target**: `stdItem.Weapon.Firing[].Name`
- **Source**: `SWeaponActionFire*Params@name`
- **Parser**: `dataforge_parser._parse_fire_action()` line 819-869
- **Builder**: `stditem._build_weapon_data()` line 1035
- **Transformation**: String, direct from action element; overridden for charged modes from wrapper

### Weapon.Firing[].LocalisedName
- **Target**: `stdItem.Weapon.Firing[].LocalisedName`
- **Source**: `SWeaponActionFire*Params@localisedName`
- **Parser**: `dataforge_parser._parse_fire_action()` line 822
- **Builder**: `stditem._build_weapon_data()` line 1031-1033
- **Transformation**: Resolved via `ctx.resolve_name()`, converted to "@LOC_PLACEHOLDER" if resolves to placeholder

### Weapon.Firing[].RoundsPerMinute
- **Target**: `stdItem.Weapon.Firing[].RoundsPerMinute`
- **Source**: `SWeaponActionFire*Params@fireRate` (base RPM)
- **Parser**: `dataforge_parser._parse_fire_action()` line 824
- **Builder**: `stditem._build_weapon_data()` line 979-1022
- **Transformation**: Float RPM; recomputed for charged (based on charge_time + cooldown) and sequence (based on sequence entries with delay units of "Seconds" or "RPM") modes

### Weapon.Firing[].BurstRoundsPerMinute
- **Target**: `stdItem.Weapon.Firing[].BurstRoundsPerMinute`
- **Source**: peak instantaneous fire rate within an `SWeaponActionSequenceParams@mode="Looping"` cycle — the rate *during* the burst, before the long inter-burst pause
- **Parser**: `dataforge_parser._parse_weapon_params()` — captures `SWeaponActionSequenceParams@mode` as `sequenceMode`
- **Builder**: `stditem._build_weapon_data()` line ~1715-1762
- **Transformation**: Float RPM. Only emitted when meaningfully higher than sustained `RoundsPerMinute` (`burst > rpm + max(0.5, rpm × 0.01)`) — i.e. true burst weapons only. Single-shot weapons that use a sequence purely for internal barrel cycling (`mode="Automatically"`, e.g. Leonids) never emit it. Consumers compute burst DPS as `DamagePerShot × BurstRoundsPerMinute / 60`; absent → fall back to `RoundsPerMinute`.

### Weapon.Firing[].FireType
- **Target**: `stdItem.Weapon.Firing[].FireType`
- **Source**: Derived from SWeaponAction* type and wrapper context
- **Parser**: `dataforge_parser._parse_weapon_params()` line 639-773
- **Builder**: `stditem._build_weapon_data()` line 971-978
- **Transformation**: One of: "single", "rapid", "burst", "charged", "sequence", "beam", "tractorbeam", "mining"

### Weapon.Firing[].AmmoPerShot
- **Target**: `stdItem.Weapon.Firing[].AmmoPerShot`
- **Source**: `SProjectileLauncher@ammoCost` (inside SWeaponActionFire*Params)
- **Parser**: `dataforge_parser._parse_fire_action()` line 844-859
- **Builder**: `stditem._build_weapon_data()` line 1039
- **Transformation**: Float; default 0 for beam/tractor, 1 for others

### Weapon.Firing[].PelletsPerShot
- **Target**: `stdItem.Weapon.Firing[].PelletsPerShot`
- **Source**: `SProjectileLauncher@pelletCount`
- **Parser**: `dataforge_parser._parse_fire_action()` line 847
- **Builder**: `stditem._build_weapon_data()` line 1040
- **Transformation**: Float; default 0 for beam/tractor, 1 for others

### Weapon.Firing[].HeatPerShot
- **Target**: `stdItem.Weapon.Firing[].HeatPerShot`
- **Source**: `SWeaponActionFire*Params@heatPerShot`
- **Parser**: `dataforge_parser._parse_fire_action()` line 825
- **Builder**: `stditem._build_weapon_data()` line 1041
- **Transformation**: Float; default 0

### Weapon.Firing[].WearPerShot
- **Target**: `stdItem.Weapon.Firing[].WearPerShot`
- **Source**: `SWeaponActionFire*Params@wearPerShot`
- **Parser**: `dataforge_parser._parse_fire_action()` line 826
- **Builder**: `stditem._build_weapon_data()` line 1042
- **Transformation**: Float; default 0

### Weapon.Firing[].ShotPerAction
- **Target**: `stdItem.Weapon.Firing[].ShotPerAction`
- **Source**: `SWeaponActionFireBurstParams@shotCount`
- **Parser**: `dataforge_parser._parse_fire_action()` line 831-833
- **Builder**: `stditem._build_weapon_data()` line 1044-1046
- **Transformation**: Float shot count; only included if non-zero (burst mode indicator)

### Weapon.Firing[].SpinUpTime / SpinDownTime
- **Target**: `stdItem.Weapon.Firing[].SpinUpTime`
- **Source**: `SWeaponActionFireRapidParams@{spinUpTime, spinDownTime}`
- **Parser**: `dataforge_parser._parse_fire_action()` line 836-841
- **Builder**: `stditem._build_weapon_data()` line 1049-1052
- **Transformation**: Float seconds; only included if present (gatling/rapid fire)

### Weapon.Firing[].FireChargedParameters
- **Target**: `stdItem.Weapon.Firing[].FireChargedParameters`
- **Source**: `SWeaponActionFireChargedParams@{chargeTime, overchargeTime, overchargedTime, cooldownTime, fireAutomaticallyOnFullCharge, fireOnlyOnFullCharge}` + `maxChargeModifier`
- **Parser**: `dataforge_parser._parse_weapon_params()` line 698-712
- **Builder**: `stditem._build_weapon_data()` line 1055-1072
- **Transformation**: Object with ChargeTime, OverchargeTime, OverchargedTime, Cooldown (floats), FireOnFullCharge, FireOnlyOnFullCharge (bools), and optional Modifiers sub-object

### Weapon.Firing[].Spread
- **Target**: `stdItem.Weapon.Firing[].Spread`
- **Source**: `SProjectileLauncher/spreadParams@{min, max, firstAttack, attack, decay}`
- **Parser**: `dataforge_parser._parse_fire_action()` line 851-859
- **Builder**: `stditem._build_weapon_data()` line 1074-1082
- **Transformation**: Object with Min, Max, FirstAttack, PerAttack, Decay (floats)

### Weapon.Firing[].Beam (for beam weapons)
- **Target**: `stdItem.Weapon.Firing[].Beam`
- **Source**: `SWeaponActionFireBeamParams@{hitType, hitRadius, minEnergyDraw, maxEnergyDraw, fullDamageRange, zeroDamageRange, heatPerSecond, wearPerSecond, chargeUpTime, chargeDownTime}`
- **Parser**: `dataforge_parser._parse_beam_action()` line 776-816
- **Builder**: `stditem._build_weapon_data()` line 1091-1102
- **Transformation**: Object with HitType (string), HitRadius, MinEnergyDraw, MaxEnergyDraw, FullDamageRange, ZeroDamageRange, HeatPerSecond, WearPerSecond, ChargeUpTime, ChargeDownTime (floats)

### Weapon.Firing[].DamagePerSecond (for beam weapons)
- **Target**: `stdItem.Weapon.Firing[].DamagePerSecond`
- **Source**: `SWeaponActionFireBeamParams/damagePerSecond/DamageInfo@{DamagePhysical, DamageEnergy, ...}`
- **Parser**: `dataforge_parser._parse_beam_action()` line 801-814
- **Builder**: `stditem._build_weapon_data()` line 1103-1104
- **Transformation**: Object with damage types as keys (capitalized), float values

### Weapon.Consumption
- **Target**: `stdItem.Weapon.Consumption`
- **Source**: `SCItemWeaponComponentParams/connectionParams/SWeaponRegenConsumerParams@{requestedRegenPerSec, regenerationCooldown, regenerationCostPerBullet, requestedAmmoLoad, maxAmmoLoad, maxRegenPerSec}`
- **Parser**: `dataforge_parser._parse_weapon_params()` line 594-604
- **Builder**: `stditem._build_weapon_data()` line 1187-1204
- **Transformation**: Object with RequestedRegenPerSec, Cooldown, CostPerBullet, RequestedAmmoLoad, MaxAmmo, MaxRegenPerSec (floats); only included if any value present

### Weapon.Modifiers
- **Target**: `stdItem.Weapon.Modifiers`
- **Source**: `SCItemWeaponComponentParams@gimbalModeModifierRecord` (GUID) → WeaponGimbalModeModifierDef record
- **Parser**: `dataforge_parser._parse_weapon_params()` line 590-592, `stream_parse_dataforge()` line 209-219
- **Builder**: `stditem._build_weapon_data()` line 1174-1185
- **Transformation**: Object with FireRateMultiplier sub-object (Precision, Target, Gimbal all set to same value from gimbal modifier fireRateMultiplier)

### Weapon.HeatParameters
- **Target**: `stdItem.Weapon.HeatParameters`
- **Source**: `SCItemWeaponComponentParams/connectionParams/SWeaponSimplifiedHeatParams@{minTemperature, overheatTemperature, coolingPerSecond, temperatureAfterOverheatFix, timeTillCoolingStarts, overheatFixTime}`
- **Parser**: `dataforge_parser._parse_weapon_params()` line 612-622
- **Builder**: `stditem._build_weapon_data()` line 1206-1216
- **Transformation**: Object with MinTemp, OverheatTemp, CoolingPerSecond, TimeTillCoolingStarts, OverheatFixTime, TempAfterOverheatFix (floats)

---

## Turret Block

### Turret.yawAxis / pitchAxis
- **Target**: `stdItem.Turret.yawAxis`, `stdItem.Turret.pitchAxis`
- **Source**: `SCItemTurretParams/movementList/SCItemTurretJointMovementParams/{yawAxis|pitchAxis}/SCItemTurretJointMovementAxisParams@{speed, acceleration_timeToFullSpeed, accelerationDecay, angleLimits}`
- **Parser**: Generic component capture line 499
- **Builder**: `stditem._build_turret()` line 1525-1592
- **Transformation**: Object with Speed, TimeToFullSpeed, AccelerationDecay (floats), LowestAngle/HighestAngle (from angleLimits.SCItemTurretStandardAngleLimitParams or defaults -180/180). Pitch inherits angle limits from yaw (ref convention).

### Turret.OnlyUsableInRemoteCamera
- **Target**: `stdItem.Turret.OnlyUsableInRemoteCamera`
- **Source**: `SCItemTurretParams/remoteTurret/SCItemTurretRemoteParams@turretOnlyUsableInRemoteCamera`
- **Parser**: Generic component capture
- **Builder**: `stditem._build_turret()` line 1587-1590
- **Transformation**: Boolean; only included if true

---

## Shield Block

### Shield.Health
- **Target**: `stdItem.Shield.Health`
- **Source**: `SCItemShieldGeneratorParams@MaxShieldHealth`
- **Parser**: `dataforge_parser._parse_shield_params()` line 872-920
- **Builder**: `stditem._build_shield_data()` line 1307-1331
- **Transformation**: Float from safe_float()

### Shield.RegenRate
- **Target**: `stdItem.Shield.RegenRate`
- **Source**: `SCItemShieldGeneratorParams@MaxShieldRegen`
- **Parser**: `dataforge_parser._parse_shield_params()` line 876
- **Builder**: `stditem._build_shield_data()` line 1311
- **Transformation**: Float

### Shield.DownedDelay / DamagedDelay
- **Target**: `stdItem.Shield.DownedDelay`
- **Source**: `SCItemShieldGeneratorParams@{DownedRegenDelay, DamagedRegenDelay}`
- **Parser**: `dataforge_parser._parse_shield_params()` line 877-878
- **Builder**: `stditem._build_shield_data()` line 1312-1313
- **Transformation**: Float seconds

### Shield.ReservePool
- **Target**: `stdItem.Shield.ReservePool`
- **Source**: `SCItemShieldGeneratorParams@{ReservePoolInitialHealthRatio, ReservePoolMaxHealthRatio, ReservePoolRegenRateRatio, ReservePoolDrainRateRatio}`
- **Parser**: `dataforge_parser._parse_shield_params()` line 882-889
- **Builder**: `stditem._build_shield_data()` line 1316-1323
- **Transformation**: Object with InitialHealthRatio, MaxHealthRatio, RegenRateRatio, DrainRateRatio (floats)

### Shield.Resistance / Absorption
- **Target**: `stdItem.Shield.Resistance`
- **Source**: `SCItemShieldGeneratorParams/ShieldResistance/SShieldResistance[] @{Min, Max}` (6 entries ordered by damage type: Physical, Energy, Distortion, Thermal, Biochemical, Stun)
- **Parser**: `dataforge_parser._parse_shield_params()` line 895-905
- **Builder**: `stditem._build_shield_data()` line 1325-1329
- **Transformation**: Object with damage type keys mapping to {Minimum, Maximum} (floats). Absorption follows same structure.

---

## Missile Block

### Missile.Explosion
- **Target**: `stdItem.Missile.Explosion`
- **Source**: `SCItemMissileParams/explosionParams@{minRadius, maxRadius}` + `damage/DamageInfo@{DamagePhysical, DamageEnergy, ...}`
- **Parser**: `dataforge_parser._parse_missile_params()` line 991-1009
- **Builder**: `stditem._build_missile()` line 2234-2296
- **Transformation**: Object with Damage (dict of damage types), MinRadius, MaxRadius, Proximity (floats)

### Missile.TrackingSignal
- **Target**: `stdItem.Missile.TrackingSignal`
- **Source**: `SCItemMissileParams/targetingParams@trackingSignalType`
- **Parser**: `dataforge_parser._parse_missile_params()` line 1023
- **Builder**: `stditem._build_missile()` line 2260-2262
- **Transformation**: String signal type

### Missile.MinTrackingSignal / MinLockRatio / LockRate / LockTime / LockAngle / LockRangeMin/Max
- **Target**: `stdItem.Missile.*`
- **Source**: `SCItemMissileParams/targetingParams@{trackingSignalMin, minRatioForLock, lockIncreaseRate, lockTime, lockingAngle, lockRangeMin, lockRangeMax}`
- **Parser**: `dataforge_parser._parse_missile_params()` line 1020-1030
- **Builder**: `stditem._build_missile()` line 2264-2273
- **Transformation**: Float values from safe_float()

### Missile.Speed / FuelTankSize / MaxLifeTime / MaxDistance
- **Target**: `stdItem.Missile.Speed`
- **Source**: `SCItemMissileParams/GCSParams@{linearSpeed, fuelTankSize, boostPhaseDuration, ...}` (linearSpeed) + `SCItemMissileParams@maxLifetime`
- **Parser**: `dataforge_parser._parse_missile_params()` line 1011-1018, 984
- **Builder**: `stditem._build_missile()` line 2275-2284
- **Transformation**: Speed (float), FuelTankSize (float), MaxLifeTime (float), MaxDistance computed as Speed × MaxLifeTime

### Missile.ArmTime / IgniteTime / BoostPhaseDuration / TerminalPhaseEngagementTime/Angle / SafetyDistance
- **Target**: `stdItem.Missile.ArmTime`
- **Source**: `SCItemMissileParams@{armTime, igniteTime, boostPhaseDuration, terminalPhaseEngagementTime, terminalPhaseEngagementAngle, explosionSafetyDistance}`
- **Parser**: `dataforge_parser._parse_missile_params()` line 985-1018
- **Builder**: `stditem._build_missile()` line 2286-2294
- **Transformation**: Float seconds/angles

---

## Radar Block

### Radar.[IR|EM|CS|DB|RS|ID|Scan1|Scan2]
- **Target**: `stdItem.Radar.IR`, etc.
- **Source**: `SCItemRadarComponentParams/signatureDetection/SCItemRadarSignatureDetection[] @{sensitivity, piercing, permitPassiveDetection, permitActiveDetection}` (array indexed by signal type)
- **Parser**: Generic component capture line 499
- **Builder**: `stditem._build_radar()` line 1861-1921
- **Transformation**: Object with Sensitivity, GroundSensitivity, Piercing (floats), PermitPassiveDetection, PermitActiveDetection (bools). Index mapping: 0=EM, 1=IR, 2=CS, 3=DB, 4=RS, 5=ID, 6=Scan1, 7=Scan2. Output order: IR, EM, CS, DB, RS, ID, Scan1, Scan2.

### Radar.[*].GroundSensitivity
- **Target**: `stdItem.Radar.IR.GroundSensitivity`
- **Source**: `SCItemRadarComponentParams/sensitivityModifiers/SCItemRadarSensitivityModifier@sensitivityAddition` + IR sensitivity
- **Parser**: Generic component capture
- **Builder**: `stditem._build_radar()` line 1880-1916
- **Transformation**: Computed as max(0, IR_sensitivity + ground_add)

---

## QuantumDrive Block

### QuantumDrive.FuelRate
- **Target**: `stdItem.QuantumDrive.FuelRate`
- **Source**: `SCItemQuantumDriveParams@quantumFuelRequirement`
- **Parser**: `dataforge_parser._parse_quantum_drive_params()` line 937
- **Builder**: `stditem._build_quantum_drive()` line 1614-1648
- **Transformation**: Float divided by 1,000,000 (raw data in 1e-6 units)

### QuantumDrive.JumpRange / DisconnectRange / InterdictionEffectTime
- **Target**: `stdItem.QuantumDrive.JumpRange`
- **Source**: `SCItemQuantumDriveParams@{jumpRange, disconnectRange, interdictionEffectTime}`
- **Parser**: `dataforge_parser._parse_quantum_drive_params()` line 938-940, 954-956
- **Builder**: `stditem._build_quantum_drive()` line 1631-1634
- **Transformation**: Float meters/seconds

### QuantumDrive.StandardJump / SplineJump
- **Target**: `stdItem.QuantumDrive.StandardJump`
- **Source**: `SCItemQuantumDriveParams/params` and `splineJumpParams` sub-elements with `@{driveSpeed, cooldownTime, stageOneAccelRate, stageTwoAccelRate, spoolUpTime}`
- **Parser**: `dataforge_parser._parse_quantum_drive_params()` line 944-977
- **Builder**: `stditem._build_quantum_drive()` line 1637-1646
- **Transformation**: Object with Speed, Cooldown, Stage1AccelerationRate, State2AccelerationRate, SpoolUpTime (floats)

---

## JumpDrive Block

### JumpDrive.AlignmentRate / TuningRate / FuelUsageEfficiencyMultiplier
- **Target**: `stdItem.JumpDrive.AlignmentRate`
- **Source**: `SCItemJumpDriveParams@{alignmentRate, alignmentDecayRate, tuningRate, fuelUsageEfficiencyMultiplier}`
- **Parser**: Generic component capture line 499
- **Builder**: `stditem._build_jump_drive()` line 1924-1940
- **Transformation**: Float values. TuningDecayRate mirrors AlignmentDecayRate (ref convention).

---

## EMP Block

### Emp.ChargeTime / UnleashTime / Damage / MinRadius / MaxRadius / CooldownTime
- **Target**: `stdItem.Emp.ChargeTime`
- **Source**: `SCItemEMPParams@{chargeTime, unleashTime, distortionDamage, minEmpRadius, empRadius, cooldownTime}`
- **Parser**: Generic component capture line 499
- **Builder**: `stditem._build_emp()` line 1943-1952
- **Transformation**: Float values; MaxRadius from empRadius attribute

---

## SelfDestruct Block

### SelfDestruct.Countdown / Damage / MinRadius / MaxRadius
- **Target**: `stdItem.SelfDestruct.Countdown`
- **Source**: `SSCItemSelfDestructComponentParams@{time, damage, minRadius, radius}`
- **Parser**: Generic component capture line 499
- **Builder**: `stditem._build_self_destruct()` line 1955-1962
- **Transformation**: Float values; MaxRadius from radius attribute

---

## QuantumInterdiction Block

### QuantumInterdiction.JammingRange / InterdictionRange / ChargeTime / ActivationTime / DisperseChargeTime / DischargeTime / CooldownTime
- **Target**: `stdItem.QuantumInterdiction.JammingRange`
- **Source**: `SCItemQuantumInterdictionGeneratorParams/jammerSettings/SCItemQuantumJammerParams@jammerRange` + `quantumInterdictionPulseSettings/SCItemQuantumInterdictionPulseParams@{radiusMeters, chargeTimeSecs, activationPhaseDuration_seconds, disperseChargeTimeSeconds, dischargeTimeSecs, cooldownTimeSecs}`
- **Parser**: Generic component capture line 499
- **Builder**: `stditem._build_quantum_interdiction()` line 1965-1983
- **Transformation**: Float values; radiusMeters maps to InterdictionRange

---

## MiningLaser Block

### MiningLaser.ThrottleLerpSpeed / ThrottleMinimum
- **Target**: `stdItem.MiningLaser.ThrottleLerpSpeed`
- **Source**: `SEntityComponentMiningLaserParams@{throttleLerpSpeed, throttleMinimum}`
- **Parser**: Generic component capture line 499
- **Builder**: `stditem._build_mining_laser()` line 1986-1990
- **Transformation**: Float values

### MiningLaser.[ResistanceModifier|LaserInstability|OptimalWindowRateModifier|OptimalChargeWindowModifier|InertMaterialsFilter]
- **Target**: `stdItem.MiningLaser.ResistanceModifier`
- **Source**: `SEntityComponentMiningLaserParams/miningLaserModifiers/{resistanceModifier|laserInstability|...}/FloatModifierMultiplicative@value`
- **Parser**: Generic component capture
- **Builder**: `stditem._build_mining_laser()` line 2000-2014
- **Transformation**: Float values extracted from nested FloatModifierMultiplicative; only included if value present

### MiningLaser.Firing[]
- **Target**: `stdItem.MiningLaser.Firing[]`
- **Source**: `SCItemWeaponComponentParams/fireActions/SWeaponActionFireBeamParams` (mining laser uses beam fire type)
- **Parser**: `dataforge_parser._parse_weapon_params()` line 735-741, `_parse_beam_action()` line 776-816
- **Builder**: `stditem._build_mining_laser()` line 2016-2033
- **Transformation**: Array of firing modes with Mode, FireType="beam", LaserPower, FullDamageDistance, MinDamageDistance (floats)

---

## TractorBeam Block

### TractorBeam.Tractor[]
- **Target**: `stdItem.TractorBeam.Tractor[]`
- **Source**: `SCItemWeaponComponentParams/fireActions/SWeaponActionFireTractorBeamParams@{minForce, maxForce, minDistance, maxDistance, fullStrengthDistance, maxAngle, maxVolume}`
- **Parser**: `dataforge_parser._parse_weapon_params()` line 743-768
- **Builder**: `stditem._build_tractor_beam()` line 2138-2184
- **Transformation**: Array of tractor mode objects with Mode, MinForce, MaxForce, MinDistance, MaxDistance, FullStrengthDistance, MaxAngle, MaxVolume (floats)

### TractorBeam.Towing[]
- **Target**: `stdItem.TractorBeam.Towing[]`
- **Source**: `SWeaponActionFireTractorBeamParams/towingBeamParams/SWeaponActionFireTractorBeamTowingParams@{towingForce, towingMaxAcceleration, towingMaxDistance, quantumTowMassLimit}`
- **Parser**: `dataforge_parser._parse_weapon_params()` line 760-767
- **Builder**: `stditem._build_tractor_beam()` line 2160-2176
- **Transformation**: Array of towing mode objects with TowingForce, TowingMaxAcceleration, TowingMaxDistance, QuantumTowMassLimit (floats); always includes zero-filled towing entry if tractors present but no towing data

---

## Module Block

### Module.Charges
- **Target**: `stdItem.Module.Charges`
- **Source**: `EntityComponentAttachableModifierParams@charges`
- **Parser**: Generic component capture line 499
- **Builder**: `stditem._build_modifier()` line 2038-2136, line 2068
- **Transformation**: Integer charges count

### Module.Modifiers[]
- **Target**: `stdItem.Module.Modifiers[]`
- **Source**: Multiple sources within EntityComponentAttachableModifierParams/modifiers:
  - LaserPowerModifier: `ItemWeaponModifiersParams/weaponModifier/weaponStats@damageMultiplier`
  - Mining modifiers: `ItemMiningModifierParams/MiningLaserModifier` or `ItemMineableRockModifierParams/MiningLaserModifier` with nested FloatModifierMultiplicative values
  - InertMaterialsFilter: `MiningFilterItemModifierParams/filterParams/filterModifier/FloatModifierMultiplicative@value`
- **Parser**: Generic component capture line 499
- **Builder**: `stditem._build_modifier()` line 2070-2134
- **Transformation**: Array of modifier objects, each with one or more modifier fields (LaserPowerModifier, LaserInstability, ResistanceModifier, OptimalChargeWindowSizeModifier, OptimalChargeWindowRateModifier, ShatterDamageModifier, ClusterFactorModifier, CatastrophicChargeWindowRateModifier, InertMaterialsFilter, Duration)

---

## SalvageModifier Block

### SalvageModifier[]
- **Target**: `stdItem.SalvageModifier[]`
- **Source**: `EntityComponentAttachableModifierParams/modifiers/ItemWeaponModifiersParams/weaponModifier/weaponStats/salvageModifier@{salvageSpeedMultiplier, radiusMultiplier, extractionEfficiency}`
- **Parser**: Generic component capture line 499
- **Builder**: `stditem._build_modifier()` line 2055-2065
- **Transformation**: Array with single entry containing SpeedMultiplier, RadiusMultiplier, ExtractionEfficiency (floats)

---

## CounterMeasure Block

### CounterMeasure.[Chaff|Flare]
- **Target**: `stdItem.CounterMeasure.Chaff`
- **Source**: Cross-reference AmmoParams record (via SAmmoContainerComponentParams@ammoParamsRecord) → CounterMeasureChaffParams or CounterMeasureFlareParams @{StartInfrared, EndInfrared, StartElectromagnetic, EndElectromagnetic, StartCrossSection, EndCrossSection, StartDecibel, EndDecibel}
- **Parser**: `dataforge_parser._parse_ammo_params()` line 340-355
- **Builder**: `stditem.build_std_item()` line 511-519
- **Transformation**: Object mapped by type name (Chaff or Flare) with IR start/end, EM start/end, CS start/end, dB start/end values (floats)

---

## Bomb Block

### Bomb.Explosion
- **Target**: `stdItem.Bomb.Explosion`
- **Source**: `SCItemBombParams/ExplosionParams@{DamagePhysical, DamageEnergy, DamageDistortion, maxRadius}` + `projectileProximity`
- **Parser**: Generic component capture line 499
- **Builder**: `stditem._build_bomb()` line 2187-2231
- **Transformation**: Object with Damage (dict of types), Radius, Proximity (floats)

### Bomb.ArmTime / IgniteTime
- **Target**: `stdItem.Bomb.ArmTime`
- **Source**: `SCItemBombParams@{armTime, igniteTime}`
- **Parser**: Generic component capture
- **Builder**: `stditem._build_bomb()` line 2224-2229
- **Transformation**: Float seconds; only included if non-zero

---

## Explosive Block (grenades / triggerable devices)

### Explosive
- **Target**: `stdItem.Explosive`
- **Source**: `EntityComponentTriggerableDevicesParams/triggers/<trigger type>/behavior/STriggerableDevicesBehaviorExplosionParams/explosionParams` (CIG spells the params key both `explosionParams` and `ExplosionParams`; trigger-type keys map to a single dict when the XML has one trigger of that type and to a LIST when it has several — e.g. behr_gren_frag_01 chains an arming timer without behavior and a PreExplosion timer with one)
- **Parser**: Generic component capture
- **Builder**: `stditem._iter_trigger_explosions()` + the Explosive block in `build_std_item`
- **Transformation**: `DetonationDelay` (sum of the Timer-trigger chain durations through the explosion-carrying timer; 0 for impact/trip-carried explosions), `RadiusMin`/`RadiusMax`, `Pressure`, `Damage` (capitalized non-zero damage types). The first explosion behavior wins, preferring Timer-carried ones for REF fuse semantics.
- **Note**: also feeds `Class` derivation for grenades via `_get_grenade_damage_profile` (same walker).

---

## MissilesController Block

### MissilesController.LockAngleAtMin / LockAngleAtMax / MaxArmedMissiles / LaunchCooldownTime
- **Target**: `stdItem.MissilesController.LockAngleAtMin`
- **Source**: `SCItemMissileControllerParams@{lockAngleAtMin, lockAngleAtMax, maxArmedMissiles, launchCooldownTime}`
- **Parser**: Generic component capture line 499
- **Builder**: `stditem._build_missiles_controller()` line 2299-2306
- **Transformation**: Float values from safe_float()

---

## MissileRack Block

### MissileRack.Count / Size
- **Target**: `stdItem.MissileRack.Count`
- **Source**: Port container count + first missile port's maxSize
- **Parser**: `dataforge_parser._parse_port_container()` line 1132-1141, `_parse_item_port()` line 1144-1207
- **Builder**: `stditem._build_missile_rack()` line 1493-1514
- **Transformation**: Count = total number of ports; Size = maxSize of first missile/bomb port (or first port if no missile type found)

---

## Armour Block

### Armour.DamageDeflection
- **Target**: `stdItem.Armour.DamageDeflection`
- **Source**: `SCItemVehicleArmorParams/armorDeflection/deflectionValue/DamageInfo@{DamagePhysical, DamageEnergy, DamageDistortion, DamageThermal, DamageBiochemical, DamageStun}`
- **Parser**: `dataforge_parser._parse_armor_params()` line 1064-1078
- **Builder**: `stditem._build_armour()` line 1441-1454
- **Transformation**: Object with capitalized damage type keys mapping to float values

### Armour.PenetrationReduction / PenetrationAbsorption
- **Target**: `stdItem.Armour.PenetrationReduction`
- **Source**: `SCItemVehicleArmorParams/armorPenetrationResistance@basePenetrationReduction` + `penetrationAbsorptionForType/DamageInfo` for absorption by type
- **Parser**: `dataforge_parser._parse_armor_params()` line 1081-1095
- **Builder**: `stditem._build_armour()` line 1456-1469
- **Transformation**: PenetrationReduction is float; PenetrationAbsorption is object with damage type keys → float values

### Armour.DamageMultipliers
- **Target**: `stdItem.Armour.DamageMultipliers`
- **Source**: `SCItemVehicleArmorParams/damageMultiplier/DamageInfo@{DamagePhysical, ...}` or direct attributes on damageMultiplier element
- **Parser**: `dataforge_parser._parse_armor_params()` line 1039-1051
- **Builder**: `stditem._build_armour()` line 1471-1480
- **Transformation**: Object with capitalized damage type keys mapping to float values; defaults to 1.0 if missing

### Armour.SignalMultipliers
- **Target**: `stdItem.Armour.SignalMultipliers`
- **Source**: `SCItemVehicleArmorParams@{signalElectromagnetic, signalInfrared, signalCrossSection}`
- **Parser**: `dataforge_parser._parse_armor_params()` line 1054-1062
- **Builder**: `stditem._build_armour()` line 1482-1488
- **Transformation**: Object with Electromagnetic, Infrared, CrossSection keys mapping to float values

---

## Clothing Block (character armor / undersuits)

Source component: `SCItemClothingParams` on player-equippable Char_Armor / undersuit / helmet items. Emitted as `components["clothing"]` on the parsed record (typed mirror of CIG's raw block).

### Clothing.temperature
- **Target**: `components.clothing.temperature.{min, max}`
- **Source**: `SCItemClothingParams/TemperatureResistance@{MinResistance, MaxResistance}`
- **Parser**: `dataforge_parser` `SCItemClothingParams` branch (in `_parse_entity_record`)
- **Transformation**: floats in °C — the temperature range at which the item provides full thermal protection.

### Clothing.radiation
- **Target**: `components.clothing.radiation.{maxCapacity, dissipationRate}`
- **Source**: `SCItemClothingParams/RadiationResistance@{MaximumRadiationCapacity, RadiationDissipationRate}`
- **Transformation**: floats — REM capacity and REM/s dissipation rate.

### Clothing.flight.gForceResistance
- **Target**: `components.clothing.flight.gForceResistance`
- **Source**: `SCItemClothingParams/Flight@gForceResistance`
- **Transformation**: float, range observed `[-0.5, +1.0]` on PTU 4.8. The catalogue partitions cleanly: undersuits / Sol-III Core are positive (+0.9 / +0.975 / +1.0); normal armor cores, arms, legs, helmets are zero or negative. New on PTU 4.8 — Live does not emit this field yet.

#### Effective in-game formula

Empirically derived from in-game gauge observations (the consumer is in C++ code, not in DataForge — no record references `gForceResistance` as input):

```
effective_resist = min(1.0, Σ gForceResistance over all equipped pieces)
```

Pure additive sum across slots (undersuit + chest core + arms + legs + helmet + backpack), capped at 1.0. **No clamping of individual values to zero** — negative contributions from heavy armor subtract from the total. The display gauge shows `effective_resist × 100%`.

Verified test cases (PTU 4.8):

| Loadout | Σ values | Display |
|---|---|---|
| TCS-4 undersuit (+0.9) + normal light core (−0.125) + heavy helmet (−0.125) | 0.65 | 65% |
| previous + heavy arms (−0.125) + heavy legs (−0.25) | 0.275 | 27.5% |
| TCS-4 (+0.9) + light core (−0.125) + heavy arms + heavy legs (no helmet) | 0.4 | 40% |
| Sol-III Core (+0.975) + TCS-4 (+0.9) + heavy helmet + heavy arms + heavy legs | 1.375 → cap 1.0 | 100% |

Sol-III Core (`nvy_flightsuit_light_core_01_0X_01`) is the *only* core-slot item with positive `gForceResistance` in the catalogue (+0.975); every other core piece is negative. Combined with any positive undersuit, Sol-III provides so much headroom (sum ≥ 1.875 with a +0.9 undersuit) that the 1.0 cap absorbs any realistic negative contributions from other slots — which is why the user-visible 100% display persists regardless of helmet/arms/legs choice.

---

## ShieldEmitter Block

### ShieldEmitter.FaceType / MaxReallocation / ReconfigurationCooldown / MaxElectricalChargeDamageRate
- **Target**: `stdItem.ShieldEmitter.FaceType`
- **Source**: `SCItemShieldEmitterParams@{FaceType, MaxReallocation, ReconfigurationCooldown, MaxElectricalChargeDamageRate}`
- **Parser**: Generic component capture line 499
- **Builder**: `stditem._build_shield_emitter()` line 1595-1611
- **Transformation**: String for FaceType; floats for numeric values. Includes placeholder Curves object (empty dict).

---

## Ifcs Block

### Ifcs.MaxSpeed / SCMSpeed
- **Target**: `stdItem.Ifcs.MaxSpeed`
- **Source**: `IFCSParams@{maxSpeed, scmSpeed}`
- **Parser**: Generic component capture line 499
- **Builder**: `stditem._build_ifcs()` line 1651-1721
- **Transformation**: Float values from safe_float()

### Ifcs.[TorqueImbalanceMultiplier|LiftMultiplier|DragMultiplier|...|ScmMaxDragMultiplier]
- **Target**: `stdItem.Ifcs.TorqueImbalanceMultiplier`
- **Source**: `IFCSParams@{torqueImbalanceMultiplier, liftMultiplier, dragMultiplier, precisionMinDistance, precisionMaxDistance, precisionLandingMultiplier, linearAccelDecay, angularAccelDecay, scmMaxDragMultiplier}`
- **Parser**: Generic component capture
- **Builder**: `stditem._build_ifcs()` line 1660-1671
- **Transformation**: Float values from safe_float()

### Ifcs.MasterModes
- **Target**: `stdItem.Ifcs.MasterModes`
- **Source**: `IFCSParams@{boostSpeedForward, boostSpeedBackward}`
- **Parser**: Generic component capture
- **Builder**: `stditem._build_ifcs()` line 1673-1682
- **Transformation**: Object with BoostSpeedForward, BoostSpeedBackward (floats); only included if any value present

### Ifcs.AngularVelocity
- **Target**: `stdItem.Ifcs.AngularVelocity`
- **Source**: `IFCSParams/maxAngularVelocity@{x, y, z}` (x→Pitch, z→Yaw, y→Roll mapping)
- **Parser**: Generic component capture
- **Builder**: `stditem._build_ifcs()` line 1703-1714
- **Transformation**: Object with Pitch, Yaw, Roll keys mapping to float values

### Ifcs.Gravlev
- **Target**: `stdItem.Ifcs.Gravlev`
- **Source**: `GravlevParams/handling@{turnFriction, selfRightingAccelBoost, hoverMaxSpeed, airControlMultiplier, antiFallMultiplier, lateralStrafeMultiplier}`
- **Parser**: Generic component capture
- **Builder**: `stditem._build_ifcs()` line 1684-1701
- **Transformation**: Object with TurnFriction, SelfRightingAccelBoost, HoverMaxSpeed, AirControlMultiplier, AntiFallMultiplier, LateralStrafeMultiplier (floats); only for hover vehicles

### Ifcs.AfterBurner
- **Target**: `stdItem.Ifcs.AfterBurner`
- **Source**: `IFCSParams/afterburner` with complex sub-structure
- **Parser**: Generic component capture
- **Builder**: `stditem._build_afterburner()` line 1795-1858
- **Transformation**: Complex object with AccelMultiplier* vectors, Capacitor sub-object (Size, Curves, Regen data), etc.

---

## Ports Block (and InstalledItem)

### Ports[]
- **Target**: `stdItem.Ports[]`
- **Source**: `EntityClassDefinition/Components/SItemPortContainerComponentParams/Ports/SItemPortDef[]`
- **Parser**: `dataforge_parser._parse_port_container()` line 1132-1141, `_parse_item_port()` line 1144-1207
- **Builder**: `stditem._build_ports()` line 1349-1438
- **Transformation**: Array of port objects

### Ports[].PortName
- **Target**: `stdItem.Ports[].PortName`
- **Source**: `SItemPortDef@Name` (or @name fallback)
- **Parser**: `dataforge_parser._parse_item_port()` line 1147
- **Builder**: `stditem._build_ports()` line 1361-1362
- **Transformation**: String name

### Ports[].MinSize / MaxSize
- **Target**: `stdItem.Ports[].MinSize`
- **Source**: `SItemPortDef@{MinSize, MaxSize}`
- **Parser**: `dataforge_parser._parse_item_port()` line 1148-1149
- **Builder**: `stditem._build_ports()` line 1364-1365
- **Transformation**: Integer sizes from safe_int()

### Ports[].Types
- **Target**: `stdItem.Ports[].Types`
- **Source**: `SItemPortDef/Types/SItemPortDefTypes/Type@type` + `SubTypes/Enum@value` (sub-types combined as "Type.SubType")
- **Parser**: `dataforge_parser._parse_item_port()` line 1156-1184
- **Builder**: `stditem._build_ports()` line 1367-1368
- **Transformation**: Array of type strings like "Weapon.Gun", "Shield.UNDEFINED"; omits UNDEFINED sub-types except for Bomb type

### Ports[].Loadout
- **Target**: `stdItem.Ports[].Loadout`
- **Source**: `SItemPortDef/SItemPortLoadoutEntryParams@entityClassName` or `@entityClassReference` (or from parent's defaultLoadout by port name)
- **Parser**: `dataforge_parser._parse_item_port()` line 1187-1194
- **Builder**: `stditem._build_ports()` line 1372-1395
- **Transformation**: String class name or GUID reference; resolved via SEntityComponentDefaultLoadoutParams if not in port def

### Ports[].InstalledItem
- **Target**: `stdItem.Ports[].InstalledItem`
- **Source**: Resolved from Loadout class name via ctx.get_item() → recursive stdItem build (nested=True)
- **Parser**: N/A (cross-reference)
- **Builder**: `stditem._build_ports()` line 1388-1401, calls `build_std_item()` recursively with nested=True
- **Transformation**: Full stdItem object for the installed item (excludes Classification, WeaponModifier when nested=True)

### Ports[].Flags / Tags / RequiredTags / PortTags
- **Target**: `stdItem.Ports[].Flags`
- **Source**: `SItemPortDef@{Flags, PortTags, RequiredPortTags}` + parent item tags
- **Parser**: `dataforge_parser._parse_item_port()` line 1150-1151
- **Builder**: `stditem._build_ports()` line 1403-1427
- **Transformation**: Space-separated strings split into arrays; Flags and RequiredTags only included if non-empty

### Ports[].Uneditable
- **Target**: `stdItem.Ports[].Uneditable`
- **Source**: `SItemPortDef@Flags` (contains "$uneditable" or plain "uneditable", but not when flag is capitalized "Uneditable")
- **Parser**: `dataforge_parser._parse_item_port()` line 1152-1153
- **Builder**: `stditem._build_ports()` line 1403-1431
- **Transformation**: Boolean; only included if true

### Ports[].Ports (sub-ports)
- **Target**: `stdItem.Ports[].Ports[]`
- **Source**: Recursive SItemPortDef/Ports sub-elements
- **Parser**: `dataforge_parser._parse_item_port()` line 1196-1205
- **Builder**: `stditem._build_ports()` line 1432-1436
- **Transformation**: Recursive port array with same structure

---

## CargoGrid & CargoContainers Block

### CargoGrid
- **Target**: `stdItem.CargoGrid`
- **Source**: `EntityClassDefinition/Components/SCItemInventoryContainerComponentParams@containerParams` (GUID) → InventoryContainer record with interiorDimensions and capacity, or ResourceContainer/SStandardCargoUnit
- **Parser**: `dataforge_parser._parse_entity_record()` line 581-584, `stream_parse_dataforge()` line 149-207
- **Builder**: `stditem._build_cargo_fields()` line 2309-2404
- **Transformation**: Object with Capacity (float SCU), Width/Height/Depth (computed from interiorDimensions ÷ 1.25, grid slots), MinContainerSize/MaxContainerSize sub-objects. Different rules for ship mining pods (no CargoGrid), ground pods (Width only), and regular containers.

### CargoGrid.MinContainerSize / MaxContainerSize
- **Target**: `stdItem.CargoGrid.MinContainerSize`
- **Source**: `InventoryContainer/minPermittedItemSize` and `maxPermittedItemSize` (x,y,z) from containerParams lookup
- **Parser**: `dataforge_parser.stream_parse_dataforge()` line 196-205
- **Builder**: `stditem._build_cargo_fields()` line 2375-2392
- **Transformation**: Object with Capacity (computed as width × height × depth or 1.0), Width, Height, Depth (floats) computed from dimensions ÷ 1.25

### CargoContainers
- **Target**: `stdItem.CargoContainers`
- **Source**: ResourceContainer capacity (from SStandardCargoUnit or InventoryContainer lookup)
- **Parser**: `dataforge_parser._parse_entity_record()` line 581-584
- **Builder**: `stditem._build_cargo_fields()` line 2323-2340, 2357
- **Transformation**: Object with Capacity (float SCU); always included for ship mining pods even if Capacity=0 (Collapsed)

---

## Top-Level Records (Non-stdItem)

### MineableElement (mineables.json)
- **Target**: `mineables.json[]`
- **Source**: `Libs/Foundry/Records/mining/mineableelements/*.xml` — one self-closing `MineableElement.<ClassName>` record per file with exactly 8 attributes: `resourceType` (GUID, same resource space as crafting costs / commodities), `elementInstability`, `elementResistance`, `elementOptimalWindowMidpoint(+Randomness)`, `elementOptimalWindowThinness`, `elementExplosionMultiplier`, `elementClusterFactor`
- **Parser/Builder**: `builders/mineables.py` (reads the record XMLs directly; not part of the DCB streaming whitelist)
- **Transformation**: Name via `items_commodities_<classname>` localization key (suffix-less key, then title-cased className as fallbacks). Negative Resistance/ExplosionMultiplier values occur in the data and are emitted as-is.

### MissionBrokerEntry (mission_board.json)
- **Target**: `mission_board.json[]`
- **Source**: `Libs/Foundry/Records/missionbroker/**` (subdirs jobboard / pu_missioninvites / pu_missions / testmissions) — the job-board/subsumption mission system, distinct from the ContractGenerator system behind missions.json
- **Parser/Builder**: `builders/mission_board.py` (reads the record XMLs directly). Reputation reward amounts resolve through `Libs/Foundry/Records/reputation/rewards/**` (`SReputationRewardAmount` records, read locally by the same builder)
- **Transformation**: see the module docstring for the field map and the documented omissions (objectiveTokens, missionFlow, partialRewardPayout, non-scalar MissionProperty value types, scheduling knobs)

### SCItemManufacturer

#### Code
- **Target**: `manufacturers[guid].Code`
- **Source**: `SCItemManufacturer@Code`
- **Parser**: `dataforge_parser.stream_parse_dataforge()` line 126-136
- **Transformation**: String code (e.g., "ANVL", "ACOM")

#### Name
- **Target**: `manufacturers[guid].Name`
- **Source**: `SCItemManufacturer/Localization@Name`
- **Parser**: `dataforge_parser.stream_parse_dataforge()` line 131-132
- **Transformation**: Resolved localization name

---

### AmmoParams

#### Speed
- **Target**: `ammo[guid].speed`
- **Source**: `AmmoParams@speed`
- **Parser**: `dataforge_parser._parse_ammo_params()` line 254
- **Transformation**: Float projectile speed (m/s)

#### LifeTime
- **Target**: `ammo[guid].lifetime`
- **Source**: `AmmoParams@lifetime`
- **Parser**: `dataforge_parser._parse_ammo_params()` line 255
- **Transformation**: Float seconds before projectile expires

#### Size
- **Target**: `ammo[guid].size`
- **Source**: `AmmoParams@size`
- **Parser**: `dataforge_parser._parse_ammo_params()` line 256
- **Transformation**: Integer size class

#### Damage (ImpactDamage)
- **Target**: `ammo[guid].damage`
- **Source**: `AmmoParams/.../BulletProjectileParams/damage/DamageInfo@{DamagePhysical, DamageEnergy, ...}`
- **Parser**: `dataforge_parser._parse_ammo_params()` line 264-281
- **Transformation**: Dict with lowercase damage type keys → float values

#### DetonationDamage
- **Target**: `ammo[guid].detonationDamage`
- **Source**: `AmmoParams/.../BulletProjectileParams/detonationParams/DamageInfo@{DamagePhysical, DamageEnergy, DamageDistortion}`
- **Parser**: `dataforge_parser._parse_ammo_params()` line 284-292
- **Transformation**: Dict with damage type keys → float values

#### ExplosionRadius
- **Target**: `ammo[guid].explosionRadiusMin`, `ammo[guid].explosionRadiusMax`
- **Source**: `AmmoParams/.../BulletProjectileParams/detonationParams/ExplosionParams@{minRadius, maxRadius}`
- **Parser**: `dataforge_parser._parse_ammo_params()` line 294-303
- **Transformation**: Float meters; only included if non-zero

#### Penetration
- **Target**: `ammo[guid].penetration`
- **Source**: `AmmoParams/.../BulletProjectileParams/penetrationParams@{basePenetrationDistance, nearRadius, farRadius}`
- **Parser**: `dataforge_parser._parse_ammo_params()` line 306-312
- **Transformation**: Dict with field names as keys → float values

#### DamageDrop
- **Target**: `ammo[guid].damageDrop`
- **Source**: `AmmoParams/.../BulletProjectileParams/BulletDamageDropParams/{damageDropMinDistance, damageDropPerMeter, damageDropMinDamage}` each with nested DamageInfo
- **Parser**: `dataforge_parser._parse_ammo_params()` line 314-333
- **Transformation**: Dict with minDistance, dropPerMeter, minDamage keys, each containing damage type sub-dict

#### MaxPenetrationThickness
- **Target**: `ammo[guid].maxPenetrationThickness`
- **Source**: `AmmoParams/.../BulletProjectileParams/pierceabilityParams@maxPenetrationThickness`
- **Parser**: `dataforge_parser._parse_ammo_params()` line 336-338
- **Transformation**: Float thickness (mm or cm)

#### CounterMeasure
- **Target**: `ammo[guid].counterMeasure`
- **Source**: `AmmoParams/.../CounterMeasureChaffParams or CounterMeasureFlareParams@{StartInfrared, EndInfrared, StartElectromagnetic, EndElectromagnetic, StartCrossSection, EndCrossSection, StartDecibel, EndDecibel}`
- **Parser**: `dataforge_parser._parse_ammo_params()` line 340-355
- **Transformation**: Dict with IR/EM/CS/dB start/end keys → float values; counterMeasureType set to "Chaff" or "Flare"

---

### InventoryContainer

#### Capacity
- **Target**: `inventory[guid].capacity`
- **Source**: `InventoryContainer/{SCentiCargoUnit|SStandardCargoUnit|SMicroCargoUnit}@{centiSCU|standardCargoUnits|microSCU}` (preferred order: centi > standard > micro)
- **Parser**: `dataforge_parser.stream_parse_dataforge()` line 154-168
- **Transformation**: Float SCU with scale applied (0.01 for centi, 1.0 for standard, 1e-6 for micro)

#### interiorDimensions
- **Target**: `inventory[guid].interiorDimensions`
- **Source**: `InventoryContainer/interiorDimensions@{x, y, z}`
- **Parser**: `dataforge_parser.stream_parse_dataforge()` line 171-178
- **Transformation**: Dict with x, y, z keys → float meters

#### minPermittedItemSize / maxPermittedItemSize
- **Target**: `inventory[guid].minPermittedItemSize`
- **Source**: `InventoryContainer/{minPermittedItemSize|maxPermittedItemSize}@{x, y, z}`
- **Parser**: `dataforge_parser.stream_parse_dataforge()` line 196-205
- **Transformation**: Dict with x, y, z keys → float meters; only included if present

---

### WeaponGimbalModeModifierDef

#### fireRateMultiplier
- **Target**: `gimbal_modifiers[guid].fireRateMultiplier`
- **Source**: `WeaponGimbalModeModifierDef/.../SWeaponModifierParams/weaponStats@fireRateMultiplier`
- **Parser**: `dataforge_parser.stream_parse_dataforge()` line 209-219
- **Transformation**: Float multiplier (e.g., 1.5 for 50% increase); only included if != 1.0

---

### SIFCSModifiersLegacy (Blade Modifiers)

These are applied as deltas to IFCS fields for items with "_Blade_HND" or "_Blade_SPD" suffix:

#### Blade_HND (Handling variant)
- **Deltas**: MaxSpeed -25, SCMSpeed -8, BoostSpeedForward -10, BoostSpeedBackward -10, Pitch +1, Yaw +1, Roll +2
- **Source**: Applied in `stditem._apply_blade_modifier()` line 1753-1792
- **Transformation**: Subtracted from base IFCS values when className ends with "_Blade_HND" or "_Flight_Blade_HND"

#### Blade_SPD (Speed variant)
- **Deltas**: MaxSpeed +25, SCMSpeed +8, BoostSpeedForward +10, BoostSpeedBackward +10, Pitch -1, Yaw -1, Roll -2
- **Source**: Applied in `stditem._apply_blade_modifier()` line 1753-1792
- **Transformation**: Added to base IFCS values when className ends with "_Blade_SPD" or "_Flight_Blade_SPD"

---

## Ship-Level Records (from builders/ships.py)

### Ships.FuelManagement
- **Source**: Computed from defaultLoadout fuel tanks and thrusters
- **Builder**: `ships._build_fuel_management()`
- **Extracting**: Fuel tank capacities, intake rates, thruster consumption by class

### Ships.FlightCharacteristics
- **Source**: IFCSParams from flight controller + SCItemThrusterParams from thrusters
- **Builder**: `ships._build_flight_characteristics()` line 460-600+
- **Extracting**: Max speeds, thrust values (Main, Retro, VTOL, Maneuvering), quantum drive spool-up time

### Ships.Armor (ship-level)
- **Source**: Armor item in ship's default loadout
- **Builder**: `ships._build_armor_stats()` line 295-371
- **Extracting**: Health from SHealthComponentParams, DamageMultipliers, DamageDeflection, PenetrationReduction from armor component

### Ships.Hull
- **Source**: Vehicle implementation XML (veh_impl_parser)
- **Builder**: `ships._build_hull_stats()` line 443-457
- **Extracting**: Structural HP for vital parts and ship parts
- **VitalParts rule**: a part counts as vital when its own `<DamageBehaviors>`
  contains `<DamageBehavior class="Group">` pointing at a `DamagesGroup` that
  carries a `<DamageBehavior class="Destroy" />`, at any depth in the part tree.
  The group is matched by that behavior, not by its name (the same files define
  a `DestroyEngine` group that only raises a MovementNotification).
  Parts-only `Modifications/<Variant>.xml` files inherit their `DamagesGroups`
  from the base impl, so group names are resolved through a corpus-wide
  registry built while parsing the base impls.

### Ships.BaseLoadout
- **Source**: Computed from Hardpoints (aggregate installed items by port category)
- **Builder**: `ships._build_base_loadout_summary()` line ~700+
- **Extracting**: Summary of default weapons, shields, coolers, power plants, etc.

---

## Notes on Data Pipeline

1. **Localization Resolution**: All @-prefixed strings (e.g., `@item_NameFoo`) are resolved via `ctx.resolve_name()`, which looks up the key in the global.ini localization file. Unresolved keys are kept as-is or fall back to ClassName/placeholder markers.

2. **GUID Cross-References**: GUIDs (128-bit UUIDs in format `12345678-1234-1234-1234-123456789012`) reference other records:
   - Manufacturer GUID → SCItemManufacturer record (Code + Name)
   - Ammo GUID → AmmoParams record (Speed, Lifetime, Damage, etc.)
   - Container GUID → InventoryContainer record (Capacity, Dimensions)
   - Gimbal modifier GUID → WeaponGimbalModeModifierDef record (fireRateMultiplier)
   - Loadout reference → resolved to ClassName via guid_to_class map

3. **Type System**: Item types follow `Type.SubType` convention (e.g., `Shield.UNDEFINED`, `Weapon.Gun.Laser`). The Type/SubType are used for Classification and Class logic. UNDEFINED sub-types are preserved in Type output but stripped from Classification.

4. **Safe Type Converters**: `safe_float()`, `safe_int()`, `safe_bool()` (utils.py line 45-72) handle missing or malformed values with sensible defaults (0.0, 0, False respectively).

5. **Nested Component Parsing**: Generic `_elem_to_dict()` captures unknown component types for extensibility. Known types (SCItemWeaponComponentParams, SHealthComponentParams, etc.) are parsed explicitly; unknown types fall through to generic dict capture.

6. **Vehicle Implementation Modifications**: The vehicle-impl XMLs (`Scripts/Entities/Vehicles/Implementations/Xml/*.xml`) carry a per-variant `<Modifications>` block at the root. Each `<Modification name="...">` lists `<Elem idRef="..." name="..." value="..." />` overrides that target Parts by their `id` attribute. The vehicle entity's `VehicleComponentParams@modification` selects which block applies (e.g. RSI Zeus uses `Zeus_CL` / `Zeus_MR` / `Zeus_ST` over a shared `RSI_Zeus.xml`; F7C Mk2 uses `F7C_Mk2` over `ANVL_Hornet_F7A.xml`). An `idRef` addresses either an ItemPort or a structural Part, so `vehicle_impl_parser._apply_inline_modification` indexes both and applies each elem where its id actually lives: port elems toggle `skipPart`, rename ports and adjust size, while Part elems override `mass`, `damageMax` or `name`, after which hull mass and `Hull.StructureHealthPoints` are recomputed from the patched part list. Without the port half, variant-only ports (Zeus CL tractor beam, F7C Mk2 Mk2-tag-required ports) wouldn't surface. Without the Part half, 205 `damageMax`, 70 `mass` and 42 `name` overrides across the impls are dropped - the ORIG 350r would report its base's 850/1200 hull instead of the 700/700 its own block sets, and the Vanguard Sentinel would report the patch file's 170685 mass instead of the 225970 its block sets on top.

   A `<Modification>` may also carry `patchFile="Modifications/<Name>"`, which is the explicit link from the variant name to the file that rewrites its part tree; the Elems layer on top of that patched tree. Several variants routinely share one patch file (`F7CM`, `F7CM_Heartseeker`, `CalMason` and `F7CM_SQ42` all patch from `Modifications/ANVL_Hornet_F7CM`), so the file cannot be found by matching the entity class name against the filename - the Heartseeker is an F7C-M with different turrets and paint and must come out with identical stats. `get_vehicle_impl_data` therefore resolves the base impl first, reads `patchFile` off the selected `<Modification>`, and only falls back to a `Modifications/<className>.xml` filename match when the block declares no patch file or the build does not ship the file it names (9 of 44 refs dangle in 1.0.191, mostly SQ42 content).

7. **Ship-level PortTags Source**: For per-ship `PortTags` in `vehicle_hardpoints.json`, the entity XML's `SItemPortContainerComponentParams@PortTags` is authoritative — captured by the dataforge parser as `components.shipPortTags`. The vehicle-impl XML's `<Vehicle@itemPortTags>` is used only as a fallback, since the base impl's value is stale for variants (e.g. F7C Mk2 uses the F7A impl whose `itemPortTags="Anvil Hornet F7A"` doesn't reflect Mk2's actual tag set).

---

## Blueprints & rewards

`blueprints.json` / `missions.json` / `factions.json` / `standings.json` / `localities.json` / `tags.json` form a normalized graph that links every crafting blueprint to the contracts and dynamic-event tiers that can grant it. `ClassName` is the primary joinkey throughout. GUIDs are exposed as a secondary identifier.

### Source records

| Record `__type` | XML location | Cache file | Parser |
|---|---|---|---|
| `BlueprintPoolRecord` | `Records/crafting/blueprintrewards/**` | `parsed_blueprint_pools.json` | `dataforge_parser` `BlueprintPoolRecord` branch |
| `FactionReputation` | `Records/factions/factionreputation/*.xml` | `parsed_faction_reputation.json` | `dataforge_parser` `FactionReputation` branch |
| `SReputationStandingParams` | `Records/reputation/standings/<scope>/*.xml` | `parsed_standings.json` | `dataforge_parser` `SReputationStandingParams` branch |
| `SReputationScopeParams` | `Records/reputation/scopes/*.xml` | `parsed_reputation_scopes.json` | `dataforge_parser` `SReputationScopeParams` branch |
| `MissionLocality` | `Records/missiondata/pu_missionlocality/**` | `parsed_localities.json` | `dataforge_parser` `MissionLocality` branch |
| `ContractGenerator` | `Records/contracts/contractgenerator/**` | `parsed_contract_rewards.json` | `dataforge_parser` `ContractGenerator` branch |
| `ContractTemplate` | `Records/contracts/contracttemplates/*.xml` | `parsed_contract_templates.json` | `dataforge_parser` `ContractTemplate` branch — only the `contractDisplayInfo/ContractDisplayInfo@type` GUID is retained (template → MissionType bridge) |
| `MissionType` | `Records/missiontype/**/*.xml` | `parsed_mission_types.json` | `dataforge_parser` `MissionType` branch |
| `ScenarioProgress` | `Records/contracts/contractscenarios/*.xml` | `parsed_scenario_rewards.json` | `dataforge_parser` `ScenarioProgress` branch |
| Tag tree | `Records/TagDatabase/TagDatabase.TagDatabase.xml` | `parsed_tags.json` | `nova/tag_db_parser.py` (line-based, not ET — file ships with intentionally broken outer XML) |

`Records/crafting/blueprintcategories/blueprintcategorydatabase.xml` exists but its 14 category-GUID references **have no backing record** anywhere in `Records/` — no Category field is emitted as a result.

### `missions.json` fields

| Field | XML path | Notes |
|---|---|---|
| `Kind` | always `"Contract"` or `"ScenarioTier"` | discriminator |
| `ClassName` | `(Career)Contract@debugName` for Kind=Contract; synthetic `<ScenarioClassName>.Tier_<minPoints>` for Kind=ScenarioTier | joinkey to `blueprints.json` `RewardSources[].MissionClassName` |
| `Id` | `(Career)Contract@id` | Contract only |
| `Title` | `(Career)Contract/paramOverrides/stringParamOverrides/ContractStringParam[@param="Title"]/@value` → loc | Contract only |
| `Description` | analog with `param="Description"` | Contract only |
| `WorkInProgress` / `NotForRelease` | `(Career)Contract@workInProgress`/`@notForRelease` | Contract only — filter test/internal flows |
| `MissionTypeClassName` | two-hop join: `(Career)Contract@template` → `ContractTemplate/contractDisplayInfo/ContractDisplayInfo@type` → `MissionType.<X>` tag | Contract only — resolves via `mission_types.json`. ScenarioTier entries leave this empty (dynamic events use their own progression model, not MissionType categorization) |
| `FactionClassName` | follow `ContractGeneratorHandler_*@factionReputation` GUID → `FactionReputation.<X>` tag | resolves via `factions.json` |
| `StandingMinClassName` / `StandingMaxClassName` | follow `(Career)Contract@minStanding`/`@maxStanding` → `SReputationStandingParams.<X>` | resolves via `standings.json` |
| `LocalityClassName` | follow `ContractGeneratorHandler_*/defaultAvailability/prerequisites/ContractPrerequisite_Locality@localityAvailable` → `MissionLocality.<X>` | resolves via `localities.json` |
| `TagFilter.PositiveTags` / `NegativeTags` | `paramOverrides/propertyOverrides/MissionProperty[@missionVariableName="MissionLocation_BP"]/value/MissionPropertyValue_Location/matchConditions/DataSetMatchCondition_TagSearch/tagSearch/TagSearchTerm/{positive,negative}Tags/Reference[*]/@value` | each emits `{GUID, TagName}` — full info via `tags.json` |
| `BlueprintRewards[].PoolClassName` | follow `BlueprintRewards@blueprintPool` GUID → `BlueprintPoolRecord.<X>` | |
| `BlueprintRewards[].PoolChance` | `BlueprintRewards@chance` | Contract only — 0.0..1.0 |
| `BlueprintRewards[].OnMissionResults` | `BlueprintRewards/missionResults/Bool[*]/@value` → enum-mapping (`["Success","FailedTimeout","FailedDeath","Aborted","Failed"]` by index, mapped at `nova/__main__._MISSION_RESULT_NAMES`) | |
| `BlueprintRewards[].TargetClassNames` | for each `BlueprintReward` in the pool, look up the target item ClassName via `bp_guid → target_guid → item ClassName` | used for reverse "what does this mission give?" lookup |
| `ScenarioClassName` | tag-suffix of `ScenarioProgress.<X>` | ScenarioTier only |
| `MinPoints` | `STierReward@minPoints` | ScenarioTier only — points threshold |
| `BadgeToAward` | `STierReward@badgeToAward` | ScenarioTier only |

### `blueprints.json` additions

| Field | Source |
|---|---|
| `TargetDescription` | `EntityClassDefinition/Components/SItemDefinition/Localization@Description` (parsed into `attachDef.description`) |
| `RewardSources[]` | reverse index built in `nova/__main__._build_reward_sources_index` from `parsed_contract_rewards.json` and `parsed_scenario_rewards.json`. Keyed by the *blueprint record's* GUID (`bp["blueprintGuid"]`, set by the parser during the `CraftingBlueprintRecord` parse loop; targets are re-keyed afterwards by `_resolve_crafting_targets`). Each entry is one of:<br>**Contract:** `{Kind, MissionClassName, PoolClassName, EffectiveChance, OnMissionResults}`<br>**ScenarioTier:** `{Kind, MissionClassName, PoolClassName, MinPoints}` |
| `DefaultKnown` | `true` when the blueprint record's GUID is listed in `Records/crafting/globalparams/craftingglobalparams.xml` → `CraftingGlobalParams/defaultBlueprintSelection/DefaultBlueprintSelection_Whitelist/blueprintRecords/Reference[*]@value`: the starter blueprints every player knows. Stored on each blueprint as `defaultKnown` in `parsed_crafting.json` |
| `Obtainable` | `(DefaultKnown or RewardSources non-empty) and the target item exists`. A recipe whose `CraftingProcess_Creation@entityClass` points at no entity in the build (e.g. `BP_CRAFT_COOL_S04_CNOU_Pioneer`, a cooler for an unreleased ship) is never obtainable. Blueprints granted only by systems absent from the game files (server-side events) will read `false` |

`EffectiveChance = PoolChance × (weight_in_pool / sum_weights_in_pool)`. Multiple reward sources for the same blueprint each appear as a separate entry; consumers can sum or take the max as appropriate.

### `factions.json` fields

Source record: `FactionReputation` at `Records/factions/factionreputation/factionreputation_*.xml`.

| Field | XML attribute / path |
|---|---|
| `ClassName` | tag-suffix of `FactionReputation.<X>` |
| `GUID` | `@__ref` |
| `DisplayName` | `@displayName` → loc |
| `Logo` | `@logo` (UI asset path) |
| `IsNPC` | `@isNPC` |
| `Lawful` | `True` iff ClassName contains `_Lawful_` (CIG encodes lawfulness in the name, not as a separate attribute on this record type) |
| `Description` / `Headquarters` / `Founded` / `Leadership` / `Area` / `Focus` | `propertiesBB/SReputationContextBBPropertyParams[@name=entity<Field>]/dynamicProperty/SBBDynamicPropertyLocString@value` → loc |

`Records/factions/faction_*.xml` (type `Faction`) and `Records/factions_legacy/*.xml` (type `Faction_LEGACY`) are **not parsed** — they describe AI combat factions and legacy stub records respectively, not the reputation-system entities referenced by contracts.

### `standings.json` fields

Source: `SReputationStandingParams` at `Records/reputation/standings/<scope>/reputationstanding_*_rank<N>.xml`.

| Field | XML attribute |
|---|---|
| `ClassName` | tag-suffix |
| `GUID` | `@__ref` |
| `Name` | `@name` (debug-style, e.g. `FactionRep_Neutral_Rank0`) |
| `DisplayName` | `@displayName` → loc |
| `MinReputation` | `@minReputation` |
| `Gated` | `@gated` |
| `ScopeClassName` | derived from `SReputationScopeParams`: scope's `standingMap/standings/Reference[*]/@value` is scanned for each standing GUID; the first scope to claim it wins |

### `localities.json` fields

Source: `MissionLocality` at `Records/missiondata/pu_missionlocality/**`.

| Field | XML |
|---|---|
| `ClassName` | tag-suffix (e.g. `Nyx`, `Pyro`, `Pyro_RegionA`) — **CIG does NOT @LOC localize region names**; the class-name suffix is the official label |
| `GUID` | `@__ref` |
| `AvailableLocations` | `availableLocations/Reference[*]/@value` — opaque location GUIDs |

### `mission_types.json` fields

Source: `MissionType` records at `Records/missiontype/**/*.xml` (self-closing single-line records).

| Field | XML attribute |
|---|---|
| `ClassName` | tag-suffix (e.g. `BountyHunter`, `Collection`, `Hauling`, `Mining`) |
| `GUID` | `@__ref` |
| `DisplayName` | `@LocalisedTypeName` → loc (e.g. `@mobiglas_ui_BountyHunter` → "Bounty Hunter") |
| `IconPath` | `@svgIconPath` (UI asset path) — optional |
| `IconName` | `@IconName` (legacy bitmap name) — optional |

### `tags.json` shape

Object map keyed by tag GUID (TagName is NOT unique — same name can appear in multiple tree positions, e.g. `Pyro1` exists 4× across System / Station / LagrangePoints / AISpawn).

```json
{
  "<guid>": {"TagName": "...", "Path": "Top > Mid > Leaf", "Description": "..."}
}
```

Parsed by `nova/tag_db_parser.py` line by line, with the hierarchy taken from element nesting (a `<Record __type="Tag">` line opens a tag, a `</Record>` line closes the innermost open one) and not from indentation, which mixes spaces and tabs in SC 5.0. The parse is line-based because the source file's outer XML is intentionally malformed (CIG ships it with `</TagDatabase.TagDatabase></Record>` on one line with no matching opening `<Record>`). ET.parse fails on it; the line-based parser is robust to this. `Path` is the ` > `-joined ancestor chain for human-readable disambiguation. `Description` is **plain English text** when present (not an `@LOC` key) — this is one of the few exceptions to the project's loc-everywhere rule.

## Contracts & reputation

`contracts.json`, `reputation_scopes.json` and the reputation fields of `factions.json`, `standings.json` and `mission_board.json` are built from unforge's per-record files under `Libs/Foundry/Records/` (helpers in `nova/record_files.py`), not from the `Game2.xml` stream parse. GUIDs are resolved to ClassNames through the catalogs on `BuildContext`.

Times, cooldowns and distances are emitted as authored. Chance and share values are the one conversion: they are stated as percentages (rule below the unit table).

#### Units

The records carry no unit for most of these values. The units below are our own estimates, set from the value ranges and from how the missions behave in game. None of them is stated in the game data, so a consumer should treat them as assumptions.

| Value | Estimated unit | Basis |
|-------|----------------|-------|
| `PersonalCooldownTime`, `AbandonedCooldownTime` and their `Variation` | minutes | The largest values, 2 880 and 10 080, are 48 hours and 7 days |
| `RespawnTime`, `InstanceLifeTime` and their `Variation` | minutes | Same family of fields as the cooldowns |
| `Deadline.CompletionTime` | minutes | Counts from accepting the contract. Group bounties 45, data heists 60, hauling 300–480 |
| `TimeToComplete` | minutes | Read as CIG's estimated duration of the contract, not a timer. Present exactly where a calculated reward is present, and reputation scales with it. The least certain row in this table |
| `MinSpawnDelay` / `MaxSpawnDelay` on NPC spawns | minutes | Only 0 and -1 on contracts; 5 and 10 on the DestroyNarcotics board entries |
| Time-valued mission `Params` (`WaveDelay_BP`, `NextWaveDelay_BP`, `AmbushTime_BP`, `ReinforcementsSpawnDelay_BP`, `PrepareTimer_BP`, `PriorityObjective..Time_BP`) | seconds | Wave and ambush timers inside a mission |
| Distance-valued mission `Params` (`ProximityTrackerDistance_BP`, `ERWave..Distance_BP`, `DistanceFromPosition*_BP`, `ArrivalRange_BP`) | metres | `ProximityTrackerDistance_BP` 20–60 is the range at which the target marker appears. Firm for the ground-combat params, less so for the rest |
| `BuyIn` | aUEC (UEC from 1.0) | Same currency as the rewards |
| `MaxContainerSize` on hauling orders | SCU | -1 means no limit set |
| Chance and share values | percent | Converted by the extractor, see below. -1 means not set |

Units that the source attribute names state themselves, and that are therefore not estimates: `MaxDistanceKm`, `MinDistanceKm`, `TravelRadiusKM`, `DurationSeconds`, `DriftTimeHours`, `MinSCU`, `MaxSCU`.

#### Chance and share values

CIG authors these on two scales, as a fraction (0.25) or as a percentage (25), in places both for one parameter (`AmbushChance_BP` holds 0.05 on some contracts and 15 on others). `nova/mission_units.py` states every one of them as a percentage:

- An Integer property is already a percentage and is left alone. Every Integer chance or percent parameter in the data sits in the 10–100 range.
- A Float value above 0 and up to 1 is a fraction and is multiplied by 100.
- Any other Float value is left alone: above 1 it is already a percentage, 0 is 0 on both scales, and -1 means not set.
- A `Variation` follows the scale of its `Value`.

Converted:

- `contracts.json` `Params` and `mission_board.json` `Properties` of type Float whose variable name contains `chance` or `percent`. The variable name is the only thing in the records that says what such a number measures, so the selection is name-based.
- `contracts.json` `Results[].Chance` (`BlueprintRewards@chance`, a 0..1 fraction in the source).

Not converted:

- `Weight` on options and spawn slots: a relative weight, not a chance.
- `PartialRewards[].CurrencyMultiplier`, `PartialRewards[].Reputation[].Multiplier`, `Results[].RefundMultiplier` and `standings.json` `RewardBonusFraction`: multipliers, as their names say.
- `missions.json` `BlueprintRewards[].PoolChance` and `blueprints.json` `RewardSources[].EffectiveChance`: still 0.0..1.0.

Limits of the rule:

- A Float value of exactly 1 is read as 100 %.
- A Float percentage that is really below 1 % would be read as a fraction. None is known; `RacePlusPercent_*` (1.25–20) is the closest.

### `contracts.json` fields

Builder: `builders/contracts.py`. Sources: `Records/contracts/contractgenerator/**` (`ContractGenerator` → `generators/ContractGeneratorHandler_*` → contract lists) and `Records/contracts/contracttemplates/**` (`ContractTemplate`). One entry per contract. Layers resolve template → handler → contract, later wins.

| Field | Source |
|---|---|
| `Id` | contract `@id` (matches `Id` in `missions.json`) |
| `Kind` | `Career` (`CareerContract`), `Contract`, `Legacy` (`ContractLegacy`), `Intro` (inside `introContracts`), `PvpBounty` (inside `PVPBountyContract`) |
| `ClassName` | contract `@debugName`, else the handler's |
| `GeneratorClassName`, `HandlerKind`, `HandlerDebugName` | generator record tag suffix; handler tag after `ContractGeneratorHandler_`; handler `@debugName` |
| `Title`, `TitleKey`, `Description`, `Contractor` | `stringParamOverrides/ContractStringParam@param` = `Title` / `Description` / `Contractor`, contract over handler; localized. `~mission(...)` tokens are filled at runtime and left as is |
| `NotForRelease`, `WorkInProgress` | contract or handler `@notForRelease` / `@workInProgress` |
| `TemplateClassName`, `TemplateNotForRelease` | contract `@template` → `ContractTemplate` |
| `MissionBrokerEntryGUID` | `ContractLegacy@missionBrokerEntry` (joins `mission_board.json` `GUID`) |
| `MissionTypeClassName` | `@missionTypeOverride` (contract, then handler), else template `ContractDisplayInfo@type` |
| `FactionClassName`, `ReputationScopeClassName` | handler `@factionReputation`, `@reputationScope` |
| `StandingMinClassName`, `StandingMaxClassName` | contract `@minStanding`, `@maxStanding` |
| `BoardAvailability` | `defaultAvailability@missionBoardAvailability` (`None` / `Career` / `Notice`) |
| `LocalGeneratorScope` | `localGeneratorParams/LocalContractGeneratorParams@scope` |
| `RequiredActiveScenarios` | `required_active_scenarios/Reference` → `scenarios.json` |
| `Prerequisites` | handler `defaultAvailability/prerequisites` merged with contract `additionalPrerequisites`: `Localities`, `LocationGUIDs`, `LocationProperties`, `Reputations` (faction, scope, min/max standing, `IncludeWhenSharing`), `CompletedContractTags`, `CrimeStats` |
| `Illegal` | `ContractBoolParam` `Illegal`, else template `ContractDisplayInfo@illegal` |
| `Availability` | `defaultAvailability` attributes, overridden by `boolParamOverrides` / `intParamOverrides` of handler and contract: `OnceOnly`, `AvailableInPrison`, `CanReacceptAfterAbandoning`, `AbandonedCooldownTime(+Variation)`, `CanReacceptAfterFailing`, `HasPersonalCooldown`, `PersonalCooldownTime(+Variation)`, `HideInMobiGlas`, `NotifyOnAvailable`, `MaxPlayersPerInstance`. From the template: `CanBeShared`, `OnlyOwnerCanComplete`, `HasCompleteButton` (`contractClass/ContractClass_Contract/additionalParams`), `FailIfBecameCriminal`, `FailIfSentToPrison`, `FailIfLeavePrison` (`autoFinishSettings`) |
| `Generation` | `generationParams/ContractGenerationParams_Legacy` (`MaxInstances`, `MaxInstancesPerPlayer`, `RespawnTime(+Variation)`) and `contractLifeTime/ContractLifeTime` (`InstanceLifeTime(+Variation)`) |
| `TimeToComplete`, `BuyIn` | `contractResults@timeToComplete`, `@contractBuyInAmount` |
| `Deadline` | template `contractDeadline` attributes |
| `Difficulty` | `contractResults/difficulty/ContractDifficulty`: `@difficultyProfile` → `ProfileClassName`; `@mechanicalSkill`, `@mentalLoad`, `@riskOfLoss`, `@gameKnowledge` → `{Label, Score}` where `Score` is the number the enum label ends in |
| `ReputationResults[]` | `ContractResult_LegacyReputation`: the five `missionResults/Bool` flags decode to `OnMissionResults` (`Success`, `FailedTimeout`, `FailedDeath`, `Aborted`, `Failed`); `contractResultReputationAmounts@factionReputation,@reputationScope,@reward`; `RewardAmount` from the `SReputationRewardAmount` record. Results with the same flags are grouped |
| `CalculatedReputation` | `ContractResult_CalculatedReputation`: target faction and scope only, the amount is computed at runtime |
| `Results[]` | every other `ContractResult_*` (CalculatedReward, Reward, Item, ItemsWeighting, CompletionTags, BadgeAward, JournalEntry, ScenarioProgress, VehicleRental, RefundBuyIn, CompletionBounty, BlueprintRewards) with its own attributes. `Chance` on BlueprintRewards is a percentage |
| `PartialRewards[]` | template `partialRewardPayout/PartialContractRewards/percentageThresholds/PartialContractRewardRange@minPercentage,@maxPercentage,@currencyRewardMultiplier`; `Reputation[]` from `reputationMultipliers/PartialContractRewardRepAdjustment` |
| `Params` | `MissionProperty` values of type Integer / Float / Boolean, keyed by `missionVariableName`. A single fixed option is emitted as the value; several options, or a variation, as `{Options: [{Value, Weight, Variation}]}`. Chance and percent parameters are stated as percentages |
| `Locations[]` | properties of type Location / Locations / ScopedLocation: `TagTerms` (`DataSetMatchCondition_TagSearch` positive and negative tags), `MaxDistanceKm` / `MinDistanceKm` (`ExcludeDistantLocationsDef` / `ExcludeNearbyLocationsDef`), `MinLocations` / `MaxLocations`, `Conditions` (`LocationCondition_*` under the faction, class, function, size, other and relative filters) |
| `ShipSpawns[]`, `NpcSpawns[]`, `EntitySpawns[]` | `MissionPropertyValue_ShipSpawnDescriptions` / `NPCSpawnDescriptions` / `EntitySpawnDescriptions`: groups → slots → weighted options with tags, amounts and, for NPCs, the `autoSpawnSettings` group sizes |
| `HaulingOrders[]` | `MissionPropertyValue_HaulingOrders`, else the orders on the template's `ObjectiveHandler_Hauling`: `ResourceGUID`, `ResourceClassName`, `ResourceName`, `MinSCU`, `MaxSCU`, `MaxContainerSize`, or `EntityClassName` with `MinAmount` / `MaxAmount` |
| `OtherProperties` | property name → type for the types not expanded (`Tags`, `Organization`, `MissionItem`, `AIName`, `AutoSpawns`, `Reward`, `CombinedDataSetEntries`, `TimeTrialRace`) |
| `Modifiers[]` | `MissionModifier_*` from template, handler and contract |
| `Objectives` | template `objectiveTokens`: number of `ObjectiveToken`, and each `ObjectiveHandler_*` type with its `travelRadiusKM` |
| `Plugins[]`, `SubContractCount` | `contractPlugins/*`; number of `subContracts/SubContract` |

Resource names: resource types have no record of their own in the DCB. A commodity entity (`Records/entities/commodities/**`) names the resource through its single `ResourceContainerDefaultCompositionEntry@entry` and carries the display name in `SCItemPurchasableParams@displayName`. The `resources.json` catalog is the fallback.

Location class, function and size conditions stay GUIDs: `Records/missiondata/missionlocation{classes,functions,sizes}.xml` list them, but no record names them.

### `reputation_scopes.json` fields

Builder: `builders/reputation_scopes.py`. Sources: `Records/reputation/scopes/**` (`SReputationScopeParams`), `Records/reputation/contexts/**` (`SReputationContextUI`), `Records/factions/factionreputation/**`.

| Field | Source |
|---|---|
| `ClassName`, `GUID`, `ScopeName` | tag suffix, `@__ref`, `@scopeName` |
| `DisplayName`, `Description` | `@displayName`, `@description` → loc |
| `ReputationCeiling`, `InitialReputation` | `standingMap@reputationCeiling`, `@initialReputation` |
| `Standings[]` | `standingMap/standings/Reference` → `{ClassName, DisplayName, MinReputation, Gated}`, sorted by `MinReputation` |
| `FactionClassNames` | factions whose `FactionReputation@reputationContextPropertiesUI` context lists the scope (`primaryScopeContext@scope` or `scopeContextList/SReputationScopeContextUI@scope`) |
| `PrimaryForFactionClassNames` | factions whose context names the scope as `primaryScopeContext` |

A scope no context lists can still be paid into by a contract; join on `contracts.json` `ReputationResults[].Amounts[].ScopeClassName`.

### Reputation additions to `factions.json`

| Field | Source |
|---|---|
| `PrimaryScopeClassName`, `ScopeClassNames` | the faction's `SReputationContextUI`, as above |
| `HostileAt`, `AlliedAt` | `FactionReputation/hostilityParams@scope,@standing`, `alliedParams@scope,@standing` |
| `GameFactions[]` | `Faction` records in `Records/factions/*.xml` whose `@factionReputationRef` points at this record: `@factionType`, `@defaultReaction`, `@ableToArrest`, `@policesCriminality`, `@policesLawfulTrespass`, `@noLegalRights`, `alliedFactions/Reference`, `enemyFactions/Reference` |
| `FactionType` | set when every linked `Faction` record agrees on `@factionType`. The older `Lawful` flag is derived from the class name |

### Reputation additions to `standings.json`

| Field | Source |
|---|---|
| `ScopeClassNames` | every scope whose `standingMap` lists the standing (`ScopeClassName` keeps one of them) |
| `DriftReputation`, `DriftTimeHours` | `SReputationStandingParams@driftReputation`, `@driftTimeHours`; left out when the amount is zero |
| `PerkDescription` | `@perkDescription` → loc |
| `RewardBonusFraction` | `SReputationStandingRewardBonusParams@bonusFraction` under `Records/reputation/rewards/missionrewards_bonusuec/**` |

### Planner additions to `mission_board.json`

| Field | Source (`MissionBrokerEntry`) |
|---|---|
| `CanReacceptAfterAbandoning`, `AbandonedCooldownTimeVariation`, `CanReacceptAfterFailing`, `HasPersonalCooldown`, `PersonalCooldownTime(+Variation)`, `RespawnTimeVariation`, `OnlyOwnerCanComplete`, `FailIfBecameCriminal`, `FailIfSentToPrison`, `FailIfLeavePrison` | root attributes of the same name. The cooldown values are emitted only when their flag is set |
| `LocalityClassName` | `@localityAvailable` → `localities.json` |
| `LocationName` | `@locationMissionAvailable` → `StarMapObject@name` (`Records/starmap/**`) → loc |
| `CompletionTags` | `completionTags/tags/Reference` → tag names |
| `RequiredCompletedMissionTags[]` | one entry per `requiredCompletedMissionTags/TagSearchTerm` with `PositiveTags` / `NegativeTags` |
| `RequiredMissions[]` | `requiredMissions/Reference` → `{GUID, ClassName}` of another entry |
| `PartialRewards[]` | `partialRewardPayout`, same shape as in `contracts.json` |
| `Locations`, `ShipSpawns`, `NpcSpawns`, `EntitySpawns`, `HaulingOrders` | `properties/MissionProperty` and the orders on `objectiveTokens`, same shape as in `contracts.json` |

---

This reference documents all known field sources as of the current codebase. Developers adding new fields should follow the same pattern: extract from XML component, parse in dataforge_parser or entity_parser, build in the appropriate builder function, and document the source path and transformation logic here.
