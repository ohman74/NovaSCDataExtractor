"""contracts.json: every contract the ContractGenerator system can offer.

`missions.json` only lists contracts that grant blueprints. This file lists
all of them (CareerContract, Contract, ContractLegacy, intro contracts and
PVP bounty contracts) with what a player needs to plan around: reputation
paid per mission result, rank locks and other prerequisites, cooldowns,
time limit, CIG's difficulty rating, hauling orders, enemy spawn groups and
the location filters a destination is picked from.

Source: `Records/contracts/contractgenerator/**` and
`Records/contracts/contracttemplates/**`, read directly from unforge's
per-record files (same pattern as mission_board.py).

Values come from three layers and are resolved in this order, later wins:

    template  ->  handler (defaultAvailability, contractParams)  ->  contract

Everything is emitted as authored, with one exception: chance and share
values (`Params` that name a chance or a percentage, and `Results[].Chance`)
are stated as percentages whichever scale CIG authored them on. The rule is
in `nova/mission_units.py`. Classification (space/ground, threat class, crew
advice) is left to the consumer.

Memory: SC 5.0's FTL_CareerBoard generator unpacks to 4.9 GB because unforge
inlines MissionProperty references inside each other. Generator files are
therefore stream-parsed: a nested MissionProperty is dropped when it closes,
a top-level one is replaced by a compact summary, and each contract element
is released as soon as it has been read.

Not covered yet:

- SubContract variants (only counted; they carry their own prerequisites
  and property overrides).
- Properties of type CombinedDataSetEntries, AIName, TimeTrialRace,
  AutoSpawns, MissionItem and Organization are reduced to their type.
- `ContractResult_ItemsWeighting` award tables.
- Index references such as `MissionProperty[18D7]` (unforge does not emit
  the table they point into).
"""

import re
import xml.etree.ElementTree as ET

from ..dataforge_parser import _extract_prereqs, _merge_prereqs
from ..mission_units import is_fraction_candidate, option_to_percent, to_percent
from ..record_files import (
    class_name_of, iter_record_files, iter_record_roots, record_class_name,
    records_dir,
)
from ..utils import safe_bool, safe_float, safe_int
from .mission_board import _load_reputation_reward_amounts
from .missions import _decode_results

_NULL_GUID = "00000000-0000-0000-0000-000000000000"
_PROPERTY_TAG = "MissionProperty"
_VALUE_PREFIX = "MissionPropertyValue_"
_HANDLER_PREFIX = "ContractGeneratorHandler_"

# Contract element tag -> Kind, unless the containing list says otherwise.
_CONTRACT_KINDS = {
    "CareerContract": "Career",
    "Contract": "Contract",
    "ContractLegacy": "Legacy",
}
# Handler child that holds the contract list -> Kind override.
_CONTAINER_KINDS = {
    "introContracts": "Intro",
    "PVPBountyContract": "PvpBounty",
}

# Output key -> defaultAvailability attribute. Contracts and handlers
# override these through ContractBoolParam / ContractIntParam whose `param`
# equals the output key.
_AVAILABILITY_BOOLS = {
    "NotifyOnAvailable": "notifyOnAvailable",
    "OnceOnly": "onceOnly",
    "AvailableInPrison": "availableInPrison",
    "CanReacceptAfterAbandoning": "canReacceptAfterAbandoning",
    "CanReacceptAfterFailing": "canReacceptAfterFailing",
    "HasPersonalCooldown": "hasPersonalCooldown",
    "HideInMobiGlas": "hideInMobiGlas",
}
_AVAILABILITY_NUMBERS = {
    "MaxPlayersPerInstance": "maxPlayersPerInstance",
    "AbandonedCooldownTime": "abandonedCooldownTime",
    "AbandonedCooldownTimeVariation": "abandonedCooldownTimeVariation",
    "PersonalCooldownTime": "personalCooldownTime",
    "PersonalCooldownTimeVariation": "personalCooldownTimeVariation",
}
# Output key -> key in the parsed template record (same override mechanism).
_TEMPLATE_BOOLS = (
    "Illegal", "CanBeShared", "OnlyOwnerCanComplete", "HasCompleteButton",
    "FailIfBecameCriminal", "FailIfSentToPrison", "FailIfLeavePrison",
)

_DIFFICULTY_AXES = (
    ("MechanicalSkill", "mechanicalSkill"),
    ("MentalLoad", "mentalLoad"),
    ("RiskOfLoss", "riskOfLoss"),
    ("GameKnowledge", "gameKnowledge"),
)
_TRAILING_SCORE = re.compile(r"_(\d+)$")


# ---------------------------------------------------------------- raw parse

def _walk(elem):
    """Descendants in document order, without entering a nested
    MissionProperty (an inlined reference copy, not part of this value)."""
    for child in elem:
        yield child
        if child.tag != _PROPERTY_TAG:
            yield from _walk(child)


def _refs(parent, name):
    """GUIDs of every <Reference> below the child `name` of `parent`. Tag
    lists are wrapped once (`tags/Reference`) or twice (`tags/tags/Reference`)
    depending on the struct, so this reads at any depth."""
    node = parent.find(name) if parent is not None else None
    if node is None:
        return []
    return [r.get("value") for r in node.iter("Reference") if r.get("value")]


def _number(raw):
    """Numeric attribute as int when integral, else float."""
    val = safe_float(raw)
    return int(val) if val == int(val) else val


def _tag_lists(elem):
    """{child tag: [GUID]} for every direct child that holds references
    (tags, negativeTags, entityTags, markupTags, ...)."""
    out = {}
    for child in elem:
        refs = [r.get("value") for r in child.iter("Reference") if r.get("value")]
        if refs:
            out[child.tag] = refs
    return out


def _match_conditions(value):
    """Location / Locations / MissionItem / Organization values pick from a
    data set through <matchConditions>."""
    out = {"terms": [], "kinds": []}
    conds = value.find("matchConditions")
    if conds is None:
        return out
    for cond in conds:
        kind = cond.tag.replace("DataSetMatchCondition_", "")
        out["kinds"].append(kind)
        if kind == "TagSearch":
            for term in cond.findall("tagSearch/TagSearchTerm"):
                out["terms"].append({
                    "tagType": cond.get("tagType", ""),
                    "pos": _refs(term, "positiveTags"),
                    "neg": _refs(term, "negativeTags"),
                })
        elif kind == "ExcludeDistantLocationsDef":
            # Candidates further away than this are dropped.
            out["maxDistanceKm"] = _number(cond.get("exclusionRangeKm", "0"))
        elif kind == "ExcludeNearbyLocationsDef":
            # Candidates closer than this are dropped.
            out["minDistanceKm"] = _number(cond.get("exclusionRangeKm", "0"))
    return out


def _scoped_conditions(value):
    """ScopedLocation (SC 5.0) filters candidates by location class,
    function, size, faction hostility and scope."""
    out = []
    for flt in value:
        for cond in [flt] + list(_walk(flt)):
            if not cond.tag.startswith("LocationCondition_"):
                continue
            entry = {
                "filter": flt.tag,
                "type": cond.tag[len("LocationCondition_"):],
            }
            for attr in ("hostility", "scope"):
                if cond.get(attr):
                    entry[attr] = cond.get(attr)
            refs = [cond.get(a) for a in
                    ("locationClass", "locationFunction", "locationSize")
                    if cond.get(a)]
            for name in ("locationClasses", "locationFunctions", "locationSizes"):
                refs.extend(_refs(cond, name))
            if refs:
                entry["refs"] = refs
            locations = cond.find("locations")
            if locations is not None:
                # Inlined copies of other location properties; only the
                # count survives the streaming parse.
                entry["locationCount"] = len(locations)
            out.append(entry)
    return out


def _ship_groups(value):
    groups = []
    for group in value.findall("spawnDescriptions/SpawnDescription_ShipGroup"):
        slots = []
        for slot in group.findall("ships/SpawnDescription_ShipOptions"):
            options = []
            for ship in slot.findall("options/SpawnDescription_Ship"):
                opt = {
                    "concurrentAmount": safe_int(ship.get("concurrentAmount", "1")),
                    "weight": _number(ship.get("weight", "1")),
                }
                opt.update(_tag_lists(ship))
                options.append(opt)
            slots.append(options)
        groups.append({"name": group.get("Name", ""), "slots": slots})
    return groups


def _npc_groups(value):
    groups = []
    for group in value.findall("spawnDescriptions/SpawnDescription_NPC_Group"):
        options = []
        for opt in group.findall("options/SpawnDescription_NPCOption"):
            entry = {
                "priority": safe_int(opt.get("priority", "0")),
                "weight": _number(opt.get("weight", "1")),
            }
            settings = opt.find("autoSpawnSettings")
            if settings is not None:
                for attr in ("minGroupSize", "maxGroupSize",
                             "maxConcurrentSpawns", "maxSpawns"):
                    if settings.get(attr) is not None:
                        entry[attr] = safe_int(settings.get(attr))
                for attr in ("minSpawnDelay", "maxSpawnDelay"):
                    if settings.get(attr) is not None:
                        entry[attr] = _number(settings.get(attr))
                for attr in ("initialActivity", "name"):
                    if settings.get(attr):
                        entry[attr] = settings.get(attr)
                if settings.get("missionAlliedMarker") is not None:
                    entry["allied"] = safe_bool(settings.get("missionAlliedMarker"))
                entry.update(_tag_lists(settings))
            options.append(entry)
        groups.append({"name": group.get("Name", ""), "options": options})
    return groups


def _entity_groups(value):
    groups = []
    for group in value.findall("spawnDescriptions/SpawnDescription_EntityGroup"):
        slots = []
        for slot in group.findall("entities/SpawnDescription_EntityOptions"):
            options = []
            for ent in slot.findall("options/SpawnDescription_Entity"):
                opt = {
                    "amount": safe_int(ent.get("amount", "1")),
                    "weight": _number(ent.get("weight", "1")),
                }
                opt.update(_tag_lists(ent))
                options.append(opt)
            slots.append(options)
        groups.append({"name": group.get("Name", ""), "slots": slots})
    return groups


def _hauling_orders(elem):
    """Every HaulingOrder_* / HaulingOrderContent_* struct below `elem` that
    states what is hauled (resource + SCU, entity class + amount, ...)."""
    orders = []
    for node in _walk(elem):
        tag = node.tag
        if not tag.startswith("HaulingOrder") or not node.attrib:
            continue
        order = {"kind": tag}
        for key, val in node.attrib.items():
            if not key.startswith("_"):
                order[key] = val
        orders.append(order)
    return orders


def summarise_property(mp):
    """Compact, GUID-based summary of one MissionProperty. A property with
    no <value> child is a declaration, not an override, and gets no `type`."""
    summary = {
        "name": mp.get("missionVariableName", ""),
        "token": mp.get("extendedTextToken", ""),
    }
    value_parent = mp.find("value")
    if value_parent is None or len(value_parent) == 0:
        return summary
    value = value_parent[0]
    vtype = value.tag[len(_VALUE_PREFIX):] if value.tag.startswith(_VALUE_PREFIX) else value.tag
    summary["type"] = vtype

    if vtype in ("Integer", "Float", "StringHash"):
        options = []
        for opt in value.findall("options/*"):
            entry = {}
            if vtype != "StringHash" and opt.get("value") is not None:
                entry["value"] = _number(opt.get("value"))
            text_id = opt.get("textId", "")
            if text_id and text_id not in ("@LOC_UNINITIALIZED", "@LOC_EMPTY"):
                entry["textId"] = text_id
            if opt.get("weighting") is not None:
                entry["weight"] = _number(opt.get("weighting"))
            if safe_float(opt.get("variation", "0")):
                entry["variation"] = _number(opt.get("variation"))
            options.append(entry)
        summary["options"] = options
    elif vtype == "Boolean":
        summary["value"] = safe_bool(value.get("value", "0"))
    elif vtype in ("Location", "Locations", "MissionItem", "Organization"):
        summary.update(_match_conditions(value))
        for attr, key in (("minLocationsToFind", "min"), ("maxLocationsToFind", "max"),
                          ("minItemsToFind", "min"), ("maxItemsToFind", "max")):
            if value.get(attr) is not None:
                summary[key] = safe_int(value.get(attr))
    elif vtype == "ScopedLocation":
        summary["conditions"] = _scoped_conditions(value)
    elif vtype == "ShipSpawnDescriptions":
        summary["groups"] = _ship_groups(value)
    elif vtype == "NPCSpawnDescriptions":
        summary["groups"] = _npc_groups(value)
    elif vtype == "EntitySpawnDescriptions":
        summary["groups"] = _entity_groups(value)
    elif vtype == "HaulingOrders":
        summary["orders"] = _hauling_orders(value)
    elif vtype == "Tags":
        summary["tags"] = [r.get("value") for r in value.iter("Reference") if r.get("value")]
    elif vtype == "Reward":
        reward = value.find("rewardDef")
        if reward is not None:
            summary["reward"] = dict(reward.attrib)
    return summary


def _params(parent, list_name, struct_name, convert):
    """{param: value} for ContractStringParam / BoolParam / IntParam."""
    out = {}
    if parent is None:
        return out
    for node in parent.findall(f"{list_name}/{struct_name}"):
        if node.get("param"):
            out[node.get("param")] = convert(node.get("value", ""))
    return out


def _override_block(block, summaries):
    """`paramOverrides` (contract) and `contractParams` (handler) share one
    shape: mission type, string/bool/int params, property overrides and
    modifiers."""
    if block is None:
        return {"missionType": "", "strings": {}, "bools": {}, "ints": {},
                "props": [], "modifiers": []}
    props = []
    for mp in block.findall(f"propertyOverrides/{_PROPERTY_TAG}"):
        idx = mp.get("_s")
        props.append(summaries[int(idx)] if idx is not None else summarise_property(mp))
    modifiers = [_modifier(m) for m in block.findall("modifierOverrides/*")]
    return {
        "missionType": block.get("missionTypeOverride", ""),
        "strings": _params(block, "stringParamOverrides", "ContractStringParam", str),
        "bools": _params(block, "boolParamOverrides", "ContractBoolParam", safe_bool),
        "ints": _params(block, "intParamOverrides", "ContractIntParam", _number),
        "props": props,
        "modifiers": [m for m in modifiers if m],
    }


def _modifier(node):
    """MissionModifier_* struct. The array sometimes holds unforge's
    'Error reading array property' placeholder instead of a struct."""
    if not node.tag.startswith("MissionModifier_"):
        return None
    out = {"type": node.tag[len("MissionModifier_"):]}
    for key in ("modifierName", "enabled", "itemRecordGUID", "durationSeconds",
                "clearRentalOnFail", "blueprintPool", "clearanceToken"):
        if node.get(key) is not None:
            out[key] = node.get(key)
    return out


def _mask(result):
    return [safe_bool(b.get("value", "0")) for b in result.findall("missionResults/Bool")]


def _results(contract_results):
    """Project `contractResults/contractResults/*`. Reputation results are
    kept apart because they are the reason this file exists."""
    reputation, calculated_rep, other = [], [], []
    if contract_results is None:
        return reputation, calculated_rep, other
    for res in contract_results.findall("contractResults/*"):
        tag = res.tag
        mask = _mask(res)
        if tag == "ContractResult_LegacyReputation":
            amt = res.find("contractResultReputationAmounts")
            if amt is not None:
                reputation.append({
                    "mask": mask,
                    "faction": amt.get("factionReputation", ""),
                    "scope": amt.get("reputationScope", ""),
                    "reward": amt.get("reward", ""),
                })
            continue
        if tag == "ContractResult_CalculatedReputation":
            calculated_rep.append({
                "mask": mask,
                "faction": res.get("factionReputation", ""),
                "scope": res.get("reputationScope", ""),
            })
            continue
        entry = {"type": tag.replace("ContractResult_", ""), "mask": mask}
        if tag == "ContractResult_Reward":
            reward = res.find("contractReward")
            if reward is not None:
                entry["reward"] = dict(reward.attrib)
        elif tag == "ContractResult_Item":
            for key in ("entityClass", "amount", "sendToPlayerHomeLocation",
                        "awardOnlyToMissionOwner"):
                if res.get(key) is not None:
                    entry[key] = res.get(key)
        elif tag == "ContractResult_CompletionTags":
            entry["splitPointsForParty"] = safe_bool(res.get("splitPointsForParty", "0"))
            entry["tags"] = [
                {"tag": t.get("tag", ""), "count": safe_int(t.get("count", "1"))}
                for t in res.findall("completionTags/ContractResult_CompletionTag")
            ]
        elif tag == "ContractResult_BadgeAward":
            entry["badge"] = res.get("badgeToAward", "")
            entry["required"] = [
                {"tag": t.get("requiredTag", ""), "min": safe_int(t.get("minRequired", "0"))}
                for t in res.findall("requiredCompletionTags/MinCompletionTags")
            ]
        elif tag == "ContractResult_ScenarioProgress":
            entry["points"] = _number(res.get("PointsToAward", "0"))
        elif tag == "ContractResult_VehicleRental":
            entry["vehicle"] = res.get("vehicleEntityClass", "")
            entry["durationMinutes"] = _number(res.get("durationMinutes", "0"))
        elif tag == "ContractResult_RefundBuyIn":
            entry["refundMultiplier"] = _number(res.get("refundMultiplier", "1"))
        elif tag == "ContractResult_JournalEntry":
            entry["entries"] = len(res.findall("journalEntriesToAdd/*"))
        elif tag == "BlueprintRewards":
            entry["type"] = "BlueprintRewards"
            entry["chance"] = _number(res.get("chance", "1"))
            entry["pool"] = res.get("blueprintPool", "")
        other.append(entry)
    return reputation, calculated_rep, other


def _contract_raw(elem, kind, summaries):
    results = elem.find("contractResults")
    reputation, calculated_rep, other = _results(results)
    difficulty = results.find("difficulty/ContractDifficulty") if results is not None else None
    generation = elem.find("generationParams/ContractGenerationParams_Legacy")
    lifetime = elem.find("contractLifeTime/ContractLifeTime")
    plugins = []
    for plugin in elem.findall("contractPlugins/*"):
        entry = {"type": plugin.tag}
        for key in ("storylineMission", "availableToAcceptFromContractManager",
                    "splitPointsForParty"):
            if plugin.get(key) is not None:
                entry[key] = safe_bool(plugin.get(key))
        plugins.append(entry)
    return {
        "kind": kind,
        "id": elem.get("id", ""),
        "debugName": elem.get("debugName", ""),
        "notForRelease": safe_bool(elem.get("notForRelease", "0")),
        "workInProgress": safe_bool(elem.get("workInProgress", "0")),
        "template": elem.get("template", ""),
        "minStanding": elem.get("minStanding", ""),
        "maxStanding": elem.get("maxStanding", ""),
        "missionBrokerEntry": elem.get("missionBrokerEntry", ""),
        "overrides": _override_block(elem.find("paramOverrides"), summaries),
        "prereqs": _extract_prereqs(elem.find("additionalPrerequisites")),
        "scenarios": _refs(elem, "required_active_scenarios"),
        "generation": dict(generation.attrib) if generation is not None else {},
        "lifetime": dict(lifetime.attrib) if lifetime is not None else {},
        "buyIn": results.get("contractBuyInAmount") if results is not None else None,
        "timeToComplete": results.get("timeToComplete") if results is not None else None,
        "difficulty": dict(difficulty.attrib) if difficulty is not None else None,
        "reputation": reputation,
        "calculatedReputation": calculated_rep,
        "results": other,
        "plugins": plugins,
        "subContractCount": len(elem.findall("subContracts/SubContract")),
    }


def _handler_raw(elem, generator_class, summaries):
    availability = elem.find("defaultAvailability")
    local = elem.find("localGeneratorParams/LocalContractGeneratorParams")
    return {
        "generatorClass": generator_class,
        "kind": elem.tag[len(_HANDLER_PREFIX):],
        "debugName": elem.get("debugName", ""),
        "notForRelease": safe_bool(elem.get("notForRelease", "0")),
        "workInProgress": safe_bool(elem.get("workInProgress", "0")),
        "faction": elem.get("factionReputation", ""),
        "scope": elem.get("reputationScope", ""),
        "availability": dict(availability.attrib) if availability is not None else {},
        "prereqs": _extract_prereqs(
            availability.find("prerequisites") if availability is not None else None),
        "overrides": _override_block(elem.find("contractParams"), summaries),
        "scenarios": _refs(elem, "required_active_scenarios"),
        "localScope": local.get("scope", "") if local is not None else "",
    }


def parse_generator_file(path):
    """Stream one ContractGenerator record. Returns [(handler, contract)]
    raw pairs. Peak memory is one contract subtree, not the file."""
    pairs = []
    summaries = []          # summaries[i] belongs to the stub with _s="i"
    stack = []              # open element tags
    property_depth = 0      # open MissionProperty elements
    pending = []            # contracts read inside the open handler
    generator_class = ""
    generator_scenarios = []

    for event, elem in ET.iterparse(path, events=("start", "end")):
        tag = elem.tag
        if event == "start":
            if not stack:
                generator_class = tag.split(".", 1)[1] if "." in tag else tag
            stack.append(tag)
            if tag == _PROPERTY_TAG:
                property_depth += 1
            continue

        stack.pop()
        if tag == _PROPERTY_TAG:
            property_depth -= 1
            if property_depth:
                # Inlined copy inside another property: nothing reads it.
                elem.clear()
            else:
                summary = summarise_property(elem)
                elem.clear()
                elem.set("_s", str(len(summaries)))
                summaries.append(summary)
            continue
        if property_depth:
            continue

        parent = stack[-1] if stack else ""
        if tag in _CONTRACT_KINDS and len(stack) >= 2 \
                and stack[-2].startswith(_HANDLER_PREFIX):
            kind = _CONTAINER_KINDS.get(parent, _CONTRACT_KINDS[tag])
            pending.append(_contract_raw(elem, kind, summaries))
            elem.clear()
        elif tag.startswith(_HANDLER_PREFIX) and parent == "generators":
            handler = _handler_raw(elem, generator_class, summaries)
            pairs.extend((handler, contract) for contract in pending)
            pending = []
            elem.clear()
        elif tag == "required_active_scenarios" and len(stack) == 1:
            # Generator-level gate, applies to every handler in the file.
            generator_scenarios = [
                r.get("value") for r in elem.iter("Reference") if r.get("value")]

    if generator_scenarios:
        for handler, _contract in pairs:
            handler["scenarios"] = generator_scenarios + [
                g for g in handler["scenarios"] if g not in generator_scenarios]
    return pairs


def parse_partial_rewards(root):
    """Payout bands for a partially completed contract (hauling: share of
    the cargo delivered). Reputation multipliers are authored per scope and
    only on some records; what a band without them pays is not in the data."""
    partial = []
    for rng in root.findall(
            "partialRewardPayout/PartialContractRewards/percentageThresholds/"
            "PartialContractRewardRange"):
        partial.append({
            "min": _number(rng.get("minPercentage", "0")),
            "max": _number(rng.get("maxPercentage", "0")),
            "currency": _number(rng.get("currencyRewardMultiplier", "0")),
            "reputation": [
                {"scope": adj.get("reputationScope", ""),
                 "multiplier": _number(adj.get("reputationRewardMultiplier", "0"))}
                for adj in rng.findall(
                    "reputationMultipliers/PartialContractRewardRepAdjustment")
            ],
        })
    return partial


def parse_templates(base):
    """ContractTemplate records by GUID. Files are small (<100 KB)."""
    templates = {}
    for _path, root in iter_record_roots(base, "ContractTemplate"):
        guid = root.get("__ref", "")
        if not guid:
            continue
        display = root.find("contractDisplayInfo/ContractDisplayInfo")
        contract_class = root.find("contractClass/ContractClass_Contract")
        additional = contract_class.find("additionalParams") if contract_class is not None else None
        auto_finish = root.find(".//autoFinishSettings")
        deadline = root.find(".//contractDeadline")

        def attr(node, name):
            return safe_bool(node.get(name, "0")) if node is not None else False

        handlers = {}
        objective_count = 0
        for node in _walk(root):
            if node.tag == "ObjectiveToken":
                objective_count += 1
            elif node.tag.startswith("ObjectiveHandler_"):
                kind = node.tag[len("ObjectiveHandler_"):]
                radius = _number(node.get("travelRadiusKM", "0"))
                handlers[kind] = max(handlers.get(kind, 0), radius)

        tokens = root.find("objectiveTokens")
        templates[guid] = {
            "className": record_class_name(root),
            "notForRelease": safe_bool(root.get("notForRelease", "0")),
            "missionType": display.get("type", "") if display is not None else "",
            "Illegal": attr(display, "illegal"),
            "CanBeShared": attr(additional, "canBeShared"),
            "OnlyOwnerCanComplete": attr(additional, "onlyOwnerCanComplete"),
            "HasCompleteButton": attr(additional, "hasCompleteButton"),
            "FailIfBecameCriminal": attr(auto_finish, "failIfBecameCriminal"),
            "FailIfSentToPrison": attr(auto_finish, "failIfSentToPrison"),
            "FailIfLeavePrison": attr(auto_finish, "failIfLeavePrison"),
            "deadline": dict(deadline.attrib) if deadline is not None else {},
            "partial": parse_partial_rewards(root),
            "props": [summarise_property(mp)
                      for mp in root.findall(f"contractProperties/{_PROPERTY_TAG}")],
            "modifiers": [m for m in (_modifier(n) for n in root.findall("modifiers/*")) if m],
            "objectiveCount": objective_count,
            "objectiveHandlers": handlers,
            # Orders authored on the objective handler itself; property
            # overrides of type HaulingOrders replace them per contract.
            "haulingOrders": _hauling_orders(tokens) if tokens is not None else [],
        }
    return templates


# ------------------------------------------------------------------- output

class _Resolver:
    """GUID -> ClassName / name lookups against the sibling catalogs."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.reward_amounts = _load_reputation_reward_amounts(ctx)
        self._resources = None

    def faction(self, guid):
        return class_name_of(self.ctx.faction_reputation, guid)

    def scope(self, guid):
        return class_name_of(self.ctx.reputation_scopes, guid)

    def standing(self, guid):
        return class_name_of(self.ctx.standings, guid)

    def locality(self, guid):
        return class_name_of(self.ctx.localities, guid)

    def mission_type(self, guid):
        return class_name_of(self.ctx.mission_types, guid)

    def pool(self, guid):
        return class_name_of(self.ctx.blueprint_pools, guid)

    def scenario(self, guid):
        rec = self.ctx.mission_scenarios.get(guid) or self.ctx.mission_scenarios.get(guid.lower())
        if not rec:
            return None
        return {"ClassName": rec.get("className", ""),
                "ScheduleEnabled": bool(rec.get("scheduleEnabled", True))}

    def tag(self, guid):
        """TagName, or the GUID when the tag database has no entry (the
        consumer can still tell two unresolved tags apart)."""
        entry = self.ctx.tags.get(guid) or self.ctx.tags.get(guid.lower()) or {}
        return entry.get("TagName") or guid

    def tags(self, guids):
        return [self.tag(g) for g in guids]

    def entity(self, guid):
        """Entity ClassName for an item / vehicle GUID, else the GUID."""
        if not guid or guid == _NULL_GUID:
            return ""
        return self.ctx.guids.get(guid) or self.ctx.guids.get(guid.lower()) or guid

    def resource(self, guid):
        """{ClassName, Name} of a hauled resource.

        Resource types have no record of their own in the DCB, only
        references. A commodity entity (`entities/commodities/**`) names
        the resource it is made of through its single
        ResourceContainerDefaultCompositionEntry, and carries the shop
        display name. The resources.json catalog (crafting resources) is
        the fallback for anything no commodity entity covers."""
        if self._resources is None:
            self._resources = {}
            try:
                from .resources import build_resources
                for rec in build_resources(self.ctx):
                    key = (rec.get("GUID") or rec.get("Guid") or "").lower()
                    if key and rec.get("Name"):
                        self._resources[key] = {"Name": rec["Name"]}
            except Exception as exc:  # catalog is optional for this file
                print(f"  ! resource catalog unavailable for contracts: {exc}")
            base = records_dir(self.ctx, "entities", "commodities")
            for _path, root in iter_record_roots(base, "EntityClassDefinition"):
                entries = [e.get("entry", "") for e in
                           root.iter("ResourceContainerDefaultCompositionEntry")]
                if len(entries) != 1 or not entries[0]:
                    continue
                found = {"ClassName": record_class_name(root)}
                shop = root.find("Components/SCItemPurchasableParams")
                name = self.text(shop.get("displayName", "")) if shop is not None else ""
                if name:
                    found["Name"] = name
                elif entries[0].lower() in self._resources:
                    found["Name"] = self._resources[entries[0].lower()]["Name"]
                self._resources[entries[0].lower()] = found
        return self._resources.get((guid or "").lower(), {})

    def text(self, key):
        if not key:
            return ""
        if not key.startswith("@"):
            return key
        val = self.ctx.resolve_name(key)
        return val if val and not val.startswith("@") else ""


def _guid(value):
    return "" if not value or value == _NULL_GUID else value


def _property_key(prop):
    return prop.get("name") or prop.get("token") or ""


def _merge_properties(*layers):
    """Later layers override earlier ones by property key. Declarations
    without a value do not override."""
    merged = {}
    for layer in layers:
        for prop in layer:
            key = _property_key(prop)
            if key and "type" in prop:
                merged[key] = prop
    return merged


def _scalar(prop):
    if prop["type"] == "Boolean":
        return prop.get("value", False)
    options = [o for o in prop.get("options", []) if "value" in o]
    if not options:
        return None
    if len(options) == 1 and "variation" not in options[0]:
        return options[0]["value"]
    out = []
    for opt in options:
        entry = {"Value": opt["value"]}
        if "weight" in opt and len(options) > 1:
            entry["Weight"] = opt["weight"]
        if "variation" in opt:
            entry["Variation"] = opt["variation"]
        out.append(entry)
    return {"Options": out}


def _compact(val):
    """Float as int when integral, matching `_number`."""
    return int(val) if isinstance(val, float) and val == int(val) else val


def _percent(value):
    """`_scalar` output of a chance or share parameter, as a percentage."""
    if isinstance(value, dict):
        for opt in value["Options"]:
            val, var = option_to_percent(opt["Value"], opt.get("Variation"))
            opt["Value"] = _compact(val)
            if "Variation" in opt:
                opt["Variation"] = _compact(var)
        return value
    return _compact(to_percent(value))


def _location_out(res, key, prop):
    out = {"Property": key, "Kind": prop["type"]}
    if prop.get("token"):
        out["Token"] = prop["token"]
    if "min" in prop:
        out["MinLocations"] = prop["min"]
    if "max" in prop:
        out["MaxLocations"] = prop["max"]
    terms = []
    for term in prop.get("terms", []):
        entry = {}
        if term["pos"]:
            entry["PositiveTags"] = res.tags(term["pos"])
        if term["neg"]:
            entry["NegativeTags"] = res.tags(term["neg"])
        if entry:
            if term.get("tagType") and term["tagType"] != "General":
                entry["TagType"] = term["tagType"]
            terms.append(entry)
    if terms:
        out["TagTerms"] = terms
    if "maxDistanceKm" in prop:
        out["MaxDistanceKm"] = prop["maxDistanceKm"]
    if "minDistanceKm" in prop:
        out["MinDistanceKm"] = prop["minDistanceKm"]
    conditions = []
    for cond in prop.get("conditions", []):
        entry = {"Filter": cond["filter"], "Type": cond["type"]}
        if cond.get("hostility"):
            entry["Hostility"] = cond["hostility"]
        if cond.get("scope"):
            entry["Scope"] = cond["scope"]
        if cond.get("refs"):
            entry["Values"] = res.tags(cond["refs"])
        if "locationCount" in cond:
            entry["LocationCount"] = cond["locationCount"]
        conditions.append(entry)
    if conditions:
        out["Conditions"] = conditions
    return out


_TAG_LIST_KEYS = {
    "tags": "Tags",
    "negativeTags": "NegativeTags",
    "entityTags": "EntityTags",
    "markupTags": "MarkupTags",
    "positiveCharacterTags": "PositiveCharacterTags",
    "negativeCharacterTags": "NegativeCharacterTags",
    "identifierTags": "IdentifierTags",
}


def _spawn_option(res, opt, scalar_keys):
    out = {}
    for src, dst in scalar_keys:
        if src in opt:
            out[dst] = opt[src]
    for src, dst in _TAG_LIST_KEYS.items():
        if opt.get(src):
            out[dst] = res.tags(opt[src])
    return out


_SHIP_KEYS = (("concurrentAmount", "ConcurrentAmount"), ("weight", "Weight"))
_ENTITY_KEYS = (("amount", "Amount"), ("weight", "Weight"))
_NPC_KEYS = (
    ("priority", "Priority"), ("weight", "Weight"),
    ("minGroupSize", "MinGroupSize"), ("maxGroupSize", "MaxGroupSize"),
    ("maxConcurrentSpawns", "MaxConcurrentSpawns"), ("maxSpawns", "MaxSpawns"),
    ("minSpawnDelay", "MinSpawnDelay"), ("maxSpawnDelay", "MaxSpawnDelay"),
    ("initialActivity", "InitialActivity"), ("allied", "Allied"),
)


def _spawns_out(res, key, prop):
    groups = []
    for group in prop.get("groups", []):
        entry = {"Name": group.get("name", "")}
        if prop["type"] == "NPCSpawnDescriptions":
            entry["Options"] = [_spawn_option(res, o, _NPC_KEYS) for o in group["options"]]
        else:
            keys = _SHIP_KEYS if prop["type"] == "ShipSpawnDescriptions" else _ENTITY_KEYS
            # A slot is one spawn position; its options are weighted
            # alternatives, of which the game picks one.
            entry["Slots"] = [[_spawn_option(res, o, keys) for o in slot]
                              for slot in group["slots"]]
        groups.append(entry)
    return {"Property": key, "Groups": groups}


def _hauling_out(res, orders):
    out = []
    for order in orders:
        entry = {"Kind": order["kind"]}
        if order.get("resource"):
            entry["ResourceGUID"] = order["resource"]
            resource = res.resource(order["resource"])
            if resource.get("ClassName"):
                entry["ResourceClassName"] = resource["ClassName"]
            if resource.get("Name"):
                entry["ResourceName"] = resource["Name"]
        if order.get("entityClass"):
            entry["EntityClassName"] = res.entity(order["entityClass"])
        for src, dst in (("minSCU", "MinSCU"), ("maxSCU", "MaxSCU"),
                         ("maxContainerSize", "MaxContainerSize"),
                         ("minAmount", "MinAmount"), ("maxAmount", "MaxAmount")):
            if order.get(src) is not None:
                entry[dst] = _number(order[src])
        if len(entry) > 1:
            out.append(entry)
    return out


def _prereqs_out(res, prereqs):
    out = {}
    localities = [n for n in (res.locality(g) for g in prereqs["localityGuids"]) if n]
    if localities:
        out["Localities"] = localities
    if prereqs["locationGuids"]:
        out["LocationGUIDs"] = prereqs["locationGuids"]
    if prereqs["locationProperties"]:
        out["LocationProperties"] = [
            {"Property": p.get("propertyVariableName", ""),
             "Token": p.get("propertyExtendedTextToken", ""),
             "Level": p.get("locationLevelType", "")}
            for p in prereqs["locationProperties"]
        ]
    if prereqs["reputations"]:
        out["Reputations"] = [
            {"FactionClassName": res.faction(r.get("factionReputationGuid", "")),
             "ScopeClassName": res.scope(r.get("scopeGuid", "")),
             "MinStandingClassName": res.standing(r.get("minStandingGuid", "")),
             "MaxStandingClassName": res.standing(r.get("maxStandingGuid", "")),
             "Exclude": bool(r.get("exclude", False)),
             "IncludeWhenSharing": bool(r.get("includeWhenSharing", False))}
            for r in prereqs["reputations"]
        ]
    if prereqs["completedContractTags"]:
        out["CompletedContractTags"] = [
            {"Tags": res.tags(b.get("tagGuids", [])),
             "RequiredCount": int(b.get("requiredCount", 0)),
             "ExcludedCount": int(b.get("excludedCount", 0)),
             "IncludeWhenSharing": bool(b.get("includeWhenSharing", False))}
            for b in prereqs["completedContractTags"]
        ]
    if prereqs["crimeStats"]:
        out["CrimeStats"] = [
            {"MinCrimeStat": int(b.get("minCrimeStat", 0)),
             "MaxCrimeStat": int(b.get("maxCrimeStat", 0)),
             "IncludeWhenSharing": bool(b.get("includeWhenSharing", False))}
            for b in prereqs["crimeStats"]
        ]
    return out


def _reputation_out(res, results):
    """Group consecutive results that share a result mask into one block."""
    blocks = []
    for item in results:
        amount = {
            "FactionClassName": res.faction(item["faction"]),
            "ScopeClassName": res.scope(item["scope"]),
        }
        reward = res.reward_amounts.get(item["reward"].lower()) if item.get("reward") else None
        if reward:
            amount["RewardClassName"] = reward["className"]
            amount["RewardAmount"] = reward["amount"]
        elif item.get("reward"):
            amount["RewardGUID"] = item["reward"]
        on = _decode_results(item["mask"])
        if blocks and blocks[-1]["OnMissionResults"] == on:
            blocks[-1]["Amounts"].append(amount)
        else:
            blocks.append({"OnMissionResults": on, "Amounts": [amount]})
    return blocks


def _results_out(res, results):
    out = []
    for item in results:
        entry = {"Type": item["type"], "OnMissionResults": _decode_results(item["mask"])}
        if "reward" in item:
            reward = item["reward"]
            entry["Amount"] = _number(reward.get("reward", "0"))
            entry["Max"] = _number(reward.get("max", "0"))
            entry["PlusBonuses"] = safe_bool(reward.get("plusBonuses", "0"))
            entry["Currency"] = reward.get("currencyType", "")
        if "entityClass" in item:
            entry["EntityClassName"] = res.entity(item["entityClass"])
            entry["Amount"] = _number(item.get("amount", "1"))
            entry["SendToHomeLocation"] = safe_bool(item.get("sendToPlayerHomeLocation", "0"))
            entry["OwnerOnly"] = safe_bool(item.get("awardOnlyToMissionOwner", "0"))
        if "tags" in item:
            entry["SplitPointsForParty"] = item["splitPointsForParty"]
            entry["Tags"] = [{"Tag": res.tag(t["tag"]), "Count": t["count"]}
                             for t in item["tags"]]
        if "badge" in item:
            entry["Badge"] = item["badge"]
            entry["Required"] = [{"Tag": res.tag(t["tag"]), "MinRequired": t["min"]}
                                 for t in item["required"]]
        if "points" in item:
            entry["Points"] = item["points"]
        if "vehicle" in item:
            entry["VehicleClassName"] = res.entity(item["vehicle"])
            entry["DurationMinutes"] = item["durationMinutes"]
        if "refundMultiplier" in item:
            entry["RefundMultiplier"] = item["refundMultiplier"]
        if "entries" in item:
            entry["Entries"] = item["entries"]
        if "pool" in item:
            # `chance` on a blueprint-pool result is a 0..1 fraction.
            entry["Chance"] = _compact(to_percent(item["chance"]))
            entry["PoolClassName"] = res.pool(item["pool"])
        out.append(entry)
    return out


def _difficulty_out(res, difficulty, profiles):
    if not difficulty:
        return None
    out = {}
    for out_key, attr in _DIFFICULTY_AXES:
        label = difficulty.get(attr, "")
        if not label:
            continue
        match = _TRAILING_SCORE.search(label)
        entry = {"Label": label}
        if match:
            # CIG encodes the 1-7 score as the label's trailing number.
            entry["Score"] = int(match.group(1))
        out[out_key] = entry
    profile = profiles.get(difficulty.get("difficultyProfile", ""))
    if profile:
        out["ProfileClassName"] = profile
    return out or None


def _load_difficulty_profiles(ctx):
    return {
        root.get("__ref", ""): record_class_name(root)
        for _path, root in iter_record_roots(
            records_dir(ctx, "contracts", "contractdifficultyprofiles"),
            "ContractDifficultyProfile")
    }


def partial_rewards_out(res, partial):
    out = []
    for band in partial:
        entry = {"MinPercent": band["min"], "MaxPercent": band["max"],
                 "CurrencyMultiplier": band["currency"]}
        if band["reputation"]:
            entry["Reputation"] = [
                {"ScopeClassName": res.scope(r["scope"]), "Multiplier": r["multiplier"]}
                for r in band["reputation"]
            ]
        out.append(entry)
    return out


def mission_property_sections(res, property_nodes, objective_tokens=None):
    """Locations, spawn groups and hauling orders for a flat list of
    MissionProperty elements (mission_board.json, which already emits the
    scalar properties itself). Hauling orders authored on the objective
    handlers under `objective_tokens` are used when no property sets them."""
    props = _merge_properties([summarise_property(mp) for mp in property_nodes])
    fallback = _hauling_orders(objective_tokens) if objective_tokens is not None else []
    return property_sections(res, props, fallback, with_params=False)


def property_sections(res, props, fallback_hauling=(), with_params=True):
    """Project resolved mission properties ({key: summary}) into the output
    sections shared by contracts.json and mission_board.json: Params,
    Locations, ShipSpawns, NpcSpawns, EntitySpawns, HaulingOrders and
    OtherProperties. Empty sections are left out."""
    params, locations, ship_spawns, npc_spawns, entity_spawns = {}, [], [], [], []
    hauling_orders, other_types = [], {}
    for key, prop in props.items():
        ptype = prop["type"]
        if ptype in ("Integer", "Float", "Boolean"):
            value = _scalar(prop)
            if value is not None:
                if is_fraction_candidate(key, ptype):
                    value = _percent(value)
                params[key] = value
        elif ptype in ("Location", "Locations", "ScopedLocation"):
            locations.append(_location_out(res, key, prop))
        elif ptype == "ShipSpawnDescriptions":
            if prop.get("groups"):
                ship_spawns.append(_spawns_out(res, key, prop))
        elif ptype == "NPCSpawnDescriptions":
            if prop.get("groups"):
                npc_spawns.append(_spawns_out(res, key, prop))
        elif ptype == "EntitySpawnDescriptions":
            if prop.get("groups"):
                entity_spawns.append(_spawns_out(res, key, prop))
        elif ptype == "HaulingOrders":
            hauling_orders.extend(prop.get("orders", []))
        elif ptype != "StringHash":
            other_types[key] = ptype
    if not hauling_orders:
        hauling_orders = list(fallback_hauling)

    out = {}
    if params and with_params:
        out["Params"] = params
    if locations:
        out["Locations"] = locations
    if ship_spawns:
        out["ShipSpawns"] = ship_spawns
    if npc_spawns:
        out["NpcSpawns"] = npc_spawns
    if entity_spawns:
        out["EntitySpawns"] = entity_spawns
    hauling = _hauling_out(res, hauling_orders)
    if hauling:
        out["HaulingOrders"] = hauling
    if other_types and with_params:
        out["OtherProperties"] = other_types
    return out


def _build_entry(res, handler, contract, templates, profiles):
    template = templates.get(contract["template"]) or {}
    h_over, c_over = handler["overrides"], contract["overrides"]

    def effective_bool(key, base):
        if key in c_over["bools"]:
            return c_over["bools"][key]
        if key in h_over["bools"]:
            return h_over["bools"][key]
        return base

    def effective_number(key, base):
        if key in c_over["ints"]:
            return c_over["ints"][key]
        if key in h_over["ints"]:
            return h_over["ints"][key]
        return base

    strings = dict(h_over["strings"])
    strings.update(c_over["strings"])
    title_key = strings.get("Title", "")
    mission_type = (_guid(c_over["missionType"]) or _guid(h_over["missionType"])
                    or _guid(template.get("missionType", "")))

    entry = {
        "Id": contract["id"],
        "Kind": contract["kind"],
        "ClassName": contract["debugName"] or handler["debugName"],
        "GeneratorClassName": handler["generatorClass"],
        "HandlerKind": handler["kind"],
        "HandlerDebugName": handler["debugName"],
        "Title": res.text(title_key),
        "Description": res.text(strings.get("Description", "")),
        "NotForRelease": contract["notForRelease"] or handler["notForRelease"],
        "WorkInProgress": contract["workInProgress"] or handler["workInProgress"],
    }
    if title_key.startswith("@"):
        entry["TitleKey"] = title_key
    contractor = res.text(strings.get("Contractor", ""))
    if contractor:
        entry["Contractor"] = contractor
    if template:
        entry["TemplateClassName"] = template["className"]
        if template["notForRelease"]:
            entry["TemplateNotForRelease"] = True
    if contract["missionBrokerEntry"]:
        # Join key to mission_board.json (`GUID`). The board entry holds the
        # mission's own data; do not list the pair twice.
        entry["MissionBrokerEntryGUID"] = contract["missionBrokerEntry"]
    entry["MissionTypeClassName"] = res.mission_type(mission_type)
    entry["FactionClassName"] = res.faction(handler["faction"])
    entry["ReputationScopeClassName"] = res.scope(handler["scope"])
    entry["StandingMinClassName"] = res.standing(contract["minStanding"])
    entry["StandingMaxClassName"] = res.standing(contract["maxStanding"])

    availability_attrs = handler["availability"]
    board = availability_attrs.get("missionBoardAvailability", "")
    if board:
        entry["BoardAvailability"] = board
    if handler["localScope"]:
        entry["LocalGeneratorScope"] = handler["localScope"]

    scenarios = [s for s in (res.scenario(g) for g in
                             handler["scenarios"] + contract["scenarios"]) if s]
    if scenarios:
        entry["RequiredActiveScenarios"] = scenarios

    prereqs = _prereqs_out(res, _merge_prereqs(handler["prereqs"], contract["prereqs"]))
    if prereqs:
        entry["Prerequisites"] = prereqs

    availability = {}
    for key, attr in _AVAILABILITY_BOOLS.items():
        availability[key] = effective_bool(key, safe_bool(availability_attrs.get(attr, "0")))
    for key, attr in _AVAILABILITY_NUMBERS.items():
        availability[key] = effective_number(key, _number(availability_attrs.get(attr, "0")))
    for key in _TEMPLATE_BOOLS:
        availability[key] = effective_bool(key, bool(template.get(key, False)))
    entry["Illegal"] = availability.pop("Illegal")
    entry["Availability"] = availability

    generation = {}
    for src, dst in (("maxInstances", "MaxInstances"),
                     ("maxInstancesPerPlayer", "MaxInstancesPerPlayer"),
                     ("respawnTime", "RespawnTime"),
                     ("respawnTimeVariation", "RespawnTimeVariation")):
        if src in contract["generation"]:
            generation[dst] = _number(contract["generation"][src])
    for src, dst in (("instanceLifeTime", "InstanceLifeTime"),
                     ("instanceLifeTimeVariation", "InstanceLifeTimeVariation")):
        if src in contract["lifetime"]:
            generation[dst] = _number(contract["lifetime"][src])
    if generation:
        entry["Generation"] = generation

    if contract["timeToComplete"] is not None:
        entry["TimeToComplete"] = _number(contract["timeToComplete"])
    if contract["buyIn"] is not None:
        entry["BuyIn"] = _number(contract["buyIn"])
    deadline = template.get("deadline") or {}
    if safe_float(deadline.get("missionCompletionTime", "0")):
        entry["Deadline"] = {
            "CompletionTime": _number(deadline.get("missionCompletionTime", "0")),
            "AutoEnd": safe_bool(deadline.get("missionAutoEnd", "0")),
            "ResultAfterTimerEnd": deadline.get("missionResultAfterTimerEnd", ""),
        }

    difficulty = _difficulty_out(res, contract["difficulty"], profiles)
    if difficulty:
        entry["Difficulty"] = difficulty

    reputation = _reputation_out(res, contract["reputation"])
    if reputation:
        entry["ReputationResults"] = reputation
    if contract["calculatedReputation"]:
        # Amount is computed at runtime; only the target is authored.
        entry["CalculatedReputation"] = [
            {"OnMissionResults": _decode_results(r["mask"]),
             "FactionClassName": res.faction(r["faction"]),
             "ScopeClassName": res.scope(r["scope"])}
            for r in contract["calculatedReputation"]
        ]
    results = _results_out(res, contract["results"])
    if results:
        entry["Results"] = results

    if template.get("partial"):
        entry["PartialRewards"] = partial_rewards_out(res, template["partial"])

    props = _merge_properties(template.get("props", []), h_over["props"], c_over["props"])
    entry.update(property_sections(res, props, template.get("haulingOrders", [])))

    modifiers = []
    for mod in template.get("modifiers", []) + h_over["modifiers"] + c_over["modifiers"]:
        out = {"Type": mod["type"]}
        if mod.get("modifierName"):
            out["Name"] = mod["modifierName"]
        if mod.get("enabled") is not None:
            out["Enabled"] = safe_bool(mod["enabled"])
        if mod.get("itemRecordGUID"):
            out["EntityClassName"] = res.entity(mod["itemRecordGUID"])
        if mod.get("durationSeconds") is not None:
            out["DurationSeconds"] = _number(mod["durationSeconds"])
        if mod.get("blueprintPool"):
            out["PoolClassName"] = res.pool(mod["blueprintPool"])
        modifiers.append(out)
    if modifiers:
        entry["Modifiers"] = modifiers

    if template.get("objectiveCount"):
        entry["Objectives"] = {
            "TokenCount": template["objectiveCount"],
            "Handlers": [{"Type": kind, "TravelRadiusKM": radius}
                         for kind, radius in sorted(template["objectiveHandlers"].items())],
        }
    if contract["plugins"]:
        entry["Plugins"] = [
            {"Type": p["type"], **{k[0].upper() + k[1:]: v for k, v in p.items() if k != "type"}}
            for p in contract["plugins"]
        ]
    if contract["subContractCount"]:
        entry["SubContractCount"] = contract["subContractCount"]
    return entry


def build_contracts(ctx) -> list[dict]:
    generators = records_dir(ctx, "contracts", "contractgenerator")
    templates = parse_templates(records_dir(ctx, "contracts", "contracttemplates"))
    profiles = _load_difficulty_profiles(ctx)
    res = _Resolver(ctx)

    out = []
    files = 0
    for path in iter_record_files(generators):
        try:
            pairs = parse_generator_file(path)
        except ET.ParseError as exc:
            print(f"  ! contract generator parse failed: {path}: {exc}")
            continue
        files += 1
        for handler, contract in pairs:
            out.append(_build_entry(res, handler, contract, templates, profiles))

    out.sort(key=lambda e: (e["GeneratorClassName"], e["HandlerDebugName"],
                            e["ClassName"], e["Id"]))
    released = sum(1 for e in out if not e["NotForRelease"])
    with_rep = sum(1 for e in out if not e["NotForRelease"] and e.get("ReputationResults"))
    print(f"  Built {len(out)} contracts from {files} generator files and "
          f"{len(templates)} templates ({released} released, {with_rep} of them pay reputation)")
    return out
