"""reputation_scopes.json: reputation ladders and who uses them.

A scope (SReputationScopeParams) is one ladder: an ordered list of standings
with a reputation ceiling. `standings.json` attaches a single
`ScopeClassName` to each standing, but a standing can sit in several scopes
(the security ladder's top ranks, for example), so ladders are emitted here
from the scope's own `standingMap`, complete and in order.

Which faction shows which ladder comes from
`FactionReputation@reputationContextPropertiesUI` -> SReputationContextUI:
one primary scope plus a list of further scopes.

Sources, read from unforge's per-record files:
    Records/reputation/scopes/**
    Records/reputation/contexts/**
    Records/factions/factionreputation/**
"""

from ..record_files import (
    iter_record_roots, lookup, record_class_name, records_dir, ref_values,
)
from ..utils import safe_float


def _loc(ctx, raw):
    if not raw:
        return ""
    if not raw.startswith("@"):
        return raw
    val = ctx.resolve_name(raw)
    return val if val and not val.startswith("@") else ""


def _int(raw):
    val = safe_float(raw)
    return int(val) if val == int(val) else val


def load_contexts(ctx):
    """SReputationContextUI GUID -> {primary: scope GUID, scopes: [GUID]}.
    `scopes` lists the primary scope first, then the context list in
    authored order, without duplicates."""
    out = {}
    base = records_dir(ctx, "reputation", "contexts")
    for _path, root in iter_record_roots(base, "SReputationContextUI"):
        guid = root.get("__ref", "")
        primary_node = root.find("primaryScopeContext")
        primary = primary_node.get("scope", "") if primary_node is not None else ""
        scopes = [primary] if primary else []
        for node in root.findall("scopeContextList/SReputationScopeContextUI"):
            scope = node.get("scope", "")
            if scope and scope not in scopes:
                scopes.append(scope)
        if guid:
            out[guid] = {"primary": primary, "scopes": scopes}
    return out


def load_faction_reputation_extras(ctx):
    """FactionReputation GUID -> the fields the Game2.xml parser does not
    keep: reputation context, and the scope + standing at which the faction
    turns hostile or allied."""
    out = {}
    base = records_dir(ctx, "factions", "factionreputation")
    for _path, root in iter_record_roots(base, "FactionReputation"):
        guid = root.get("__ref", "")
        if not guid:
            continue
        entry = {
            "className": record_class_name(root),
            "context": root.get("reputationContextPropertiesUI", ""),
        }
        for key in ("hostilityParams", "alliedParams"):
            node = root.find(key)
            if node is not None and node.get("standing"):
                entry[key] = {"scope": node.get("scope", ""),
                              "standing": node.get("standing", "")}
        out[guid] = entry
    return out


def faction_scopes(ctx):
    """FactionReputation GUID -> {primary: scope GUID, scopes: [GUID]}."""
    contexts = load_contexts(ctx)
    out = {}
    for guid, extra in load_faction_reputation_extras(ctx).items():
        context = contexts.get(extra.get("context", ""))
        if context:
            out[guid] = context
    return out


def build_reputation_scopes(ctx) -> list[dict]:
    users, primary_users = {}, {}
    for faction_guid, context in faction_scopes(ctx).items():
        faction = lookup(ctx.faction_reputation, faction_guid) or {}
        faction_cn = faction.get("className", "")
        if not faction_cn:
            continue
        for scope in context["scopes"]:
            users.setdefault(scope, []).append(faction_cn)
        if context["primary"]:
            primary_users.setdefault(context["primary"], []).append(faction_cn)

    out = []
    base = records_dir(ctx, "reputation", "scopes")
    for _path, root in iter_record_roots(base, "SReputationScopeParams"):
        guid = root.get("__ref", "")
        standing_map = root.find("standingMap")
        standings = []
        for std_guid in ref_values(standing_map, "standings/Reference"):
            rec = lookup(ctx.standings, std_guid)
            if not rec:
                continue
            standings.append({
                "ClassName": rec.get("className", ""),
                "DisplayName": _loc(ctx, rec.get("displayName", "")),
                "MinReputation": rec.get("minReputation", 0),
                "Gated": bool(rec.get("gated", False)),
            })
        # Authored order is not always ascending; a ladder is.
        standings.sort(key=lambda s: s["MinReputation"])
        entry = {
            "ClassName": record_class_name(root),
            "GUID": guid,
            "ScopeName": root.get("scopeName", ""),
            "DisplayName": _loc(ctx, root.get("displayName", "")),
        }
        description = _loc(ctx, root.get("description", ""))
        if description:
            entry["Description"] = description
        if standing_map is not None:
            entry["ReputationCeiling"] = _int(standing_map.get("reputationCeiling", "0"))
            entry["InitialReputation"] = _int(standing_map.get("initialReputation", "0"))
        entry["Standings"] = standings
        entry["FactionClassNames"] = sorted(set(users.get(guid, [])))
        entry["PrimaryForFactionClassNames"] = sorted(set(primary_users.get(guid, [])))
        out.append(entry)

    out.sort(key=lambda e: e["ClassName"])
    print(f"  Built {len(out)} reputation scopes "
          f"({sum(1 for e in out if e['FactionClassNames'])} shown by a faction)")
    return out
