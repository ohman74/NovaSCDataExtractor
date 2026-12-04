"""factions.json — FactionReputation catalog.

One entry per FactionReputation record. Carries the localized name plus
the propertiesBB metadata (Headquarters / Leadership / Area / Focus / …)
exposed as flat top-level fields. ClassName is the stable joinkey from
missions.json (FactionClassName).

`Lawful` is derived from the class name and is wrong for several factions
(the Stanton landing-zone corporations among them). The fields below come
from structural data instead:

    PrimaryScopeClassName / ScopeClassNames
        the reputation ladders the faction shows (see reputation_scopes.json)
    HostileAt / AlliedAt
        scope + standing at which the faction turns hostile / allied
    GameFactions
        the `Faction` records (AI allegiance) that point at this reputation
        faction through `factionReputationRef`, each with its `FactionType`
        (Lawful / Unlawful / LawEnforcement), default reaction, policing
        flags and its allied / enemy factions
    FactionType
        set when every linked game faction agrees on it
"""

from ..record_files import (
    class_name_of, iter_record_roots, record_class_name, records_dir, ref_values,
)
from ..utils import safe_bool
from .reputation_scopes import load_contexts, load_faction_reputation_extras


def _loc(ctx, raw):
    """Resolve @LOC keys, return empty string for unresolved/missing."""
    if not raw:
        return ""
    if not raw.startswith("@"):
        return raw
    val = ctx.resolve_name(raw)
    if val and not val.startswith("@"):
        return val
    return ""


def _load_game_factions(ctx):
    """FactionReputation GUID -> [Faction record dict]."""
    base = records_dir(ctx, "factions")
    records = {}
    for _path, root in iter_record_roots(base, "Faction"):
        guid = root.get("__ref", "")
        if guid:
            records[guid] = root
    names = {g: record_class_name(r) for g, r in records.items()}
    rep_of = {g: r.get("factionReputationRef", "") for g, r in records.items()}

    def related(root, list_name):
        entries = []
        for ref in ref_values(root, f"{list_name}/Reference"):
            if ref not in names:
                continue
            entry = {"ClassName": names[ref]}
            rep_cn = class_name_of(ctx.faction_reputation, rep_of.get(ref, ""))
            if rep_cn:
                entry["FactionReputationClassName"] = rep_cn
            entries.append(entry)
        return entries

    out = {}
    for guid, root in records.items():
        rep_guid = rep_of[guid]
        if not rep_guid:
            continue
        entry = {
            "ClassName": names[guid],
            "FactionType": root.get("factionType", ""),
            "DefaultReaction": root.get("defaultReaction", ""),
            "AbleToArrest": safe_bool(root.get("ableToArrest", "0")),
            "PolicesCriminality": safe_bool(root.get("policesCriminality", "0")),
            "PolicesLawfulTrespass": safe_bool(root.get("policesLawfulTrespass", "0")),
            "NoLegalRights": safe_bool(root.get("noLegalRights", "0")),
        }
        allies = related(root, "alliedFactions")
        enemies = related(root, "enemyFactions")
        if allies:
            entry["Allies"] = allies
        if enemies:
            entry["Enemies"] = enemies
        out.setdefault(rep_guid, []).append(entry)
    for entries in out.values():
        entries.sort(key=lambda e: e["ClassName"])
    return out


def _threshold(ctx, params):
    return {
        "ScopeClassName": class_name_of(ctx.reputation_scopes, params["scope"]),
        "StandingClassName": class_name_of(ctx.standings, params["standing"]),
    }


def build_factions(ctx) -> list[dict]:
    contexts = load_contexts(ctx)
    extras = load_faction_reputation_extras(ctx)
    game_factions = _load_game_factions(ctx)
    out = []
    for guid, rec in ctx.faction_reputation.items():
        entry = {
            "ClassName": rec.get("className", ""),
            "GUID": guid,
            "DisplayName": _loc(ctx, rec.get("displayName", "")),
            "IsNPC": bool(rec.get("isNPC", False)),
            "Lawful": bool(rec.get("lawful", False)),
        }
        logo = rec.get("logo", "")
        if logo:
            entry["Logo"] = logo
        # Optional loc fields — emit only when resolved to a non-empty string.
        for raw_key, out_key in (
            ("description",  "Description"),
            ("headquarters", "Headquarters"),
            ("founded",      "Founded"),
            ("leadership",   "Leadership"),
            ("area",         "Area"),
            ("focus",        "Focus"),
        ):
            val = _loc(ctx, rec.get(raw_key, ""))
            if val:
                entry[out_key] = val

        extra = extras.get(guid) or {}
        context = contexts.get(extra.get("context", ""))
        if context:
            primary = class_name_of(ctx.reputation_scopes, context["primary"])
            if primary:
                entry["PrimaryScopeClassName"] = primary
            scopes = [n for n in (class_name_of(ctx.reputation_scopes, g)
                                  for g in context["scopes"]) if n]
            if scopes:
                entry["ScopeClassNames"] = scopes
        if "hostilityParams" in extra:
            entry["HostileAt"] = _threshold(ctx, extra["hostilityParams"])
        if "alliedParams" in extra:
            entry["AlliedAt"] = _threshold(ctx, extra["alliedParams"])
        linked = game_factions.get(guid)
        if linked:
            entry["GameFactions"] = linked
            types = {f["FactionType"] for f in linked if f["FactionType"]}
            if len(types) == 1:
                entry["FactionType"] = types.pop()
        out.append(entry)

    out.sort(key=lambda x: x["ClassName"])
    return out
