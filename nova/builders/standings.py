"""standings.json — SReputationStandingParams catalog.

One entry per rank step (Neutral, Friendly, Elite Contractor, …). The
contract entries in missions.json reference these by ClassName via
StandingMinClassName / StandingMaxClassName.

We attach the parent scope's ClassName (FactionReputationScope, etc.)
when we can find the rank in a scope's standingGuids list — useful for
grouping ranks by ladder in the UI.

A standing can belong to several scopes. `ScopeClassName` keeps the single
value older consumers read; `ScopeClassNames` lists every scope, and
reputation_scopes.json holds the ladders themselves.

Extras read from the per-record files (the Game2.xml parser keeps only
name, minReputation and gated):
    DriftReputation / DriftTimeHours  authored reputation drift of the rank
                                      (left out when the amount is zero)
    PerkDescription                   what the rank unlocks, as authored
    RewardBonusFraction               UEC bonus on mission rewards at this rank
"""

from ..record_files import iter_record_roots, records_dir
from ..utils import safe_float


def _loc(ctx, raw):
    if not raw:
        return ""
    if not raw.startswith("@"):
        return raw
    val = ctx.resolve_name(raw)
    if val and not val.startswith("@"):
        return val
    return ""


def _scope_index(ctx):
    """guid → scope_className for every standing referenced by any scope."""
    idx = {}
    for scope in ctx.reputation_scopes.values():
        scope_cn = scope.get("className", "")
        for std_guid in scope.get("standingGuids", []):
            idx[std_guid] = scope_cn
    return idx


def _all_scopes_index(ctx):
    """guid -> sorted [scope_className] for every scope listing the standing."""
    idx = {}
    for scope in ctx.reputation_scopes.values():
        scope_cn = scope.get("className", "")
        for std_guid in scope.get("standingGuids", []):
            if scope_cn and scope_cn not in idx.setdefault(std_guid, []):
                idx[std_guid].append(scope_cn)
    return {g: sorted(v) for g, v in idx.items()}


def _number(raw):
    val = safe_float(raw)
    return int(val) if val == int(val) else val


def _load_extras(ctx):
    """guid -> {driftReputation, driftTimeHours, perkDescription} from
    Records/reputation/standings/**."""
    out = {}
    base = records_dir(ctx, "reputation", "standings")
    for _path, root in iter_record_roots(base, "SReputationStandingParams"):
        guid = root.get("__ref", "")
        if guid:
            out[guid] = {
                "driftReputation": root.get("driftReputation"),
                "driftTimeHours": root.get("driftTimeHours"),
                "perkDescription": root.get("perkDescription", ""),
            }
    return out


def _load_reward_bonuses(ctx):
    """standing guid -> bonusFraction from
    Records/reputation/rewards/missionrewards_bonusuec/**."""
    out = {}
    base = records_dir(ctx, "reputation", "rewards", "missionrewards_bonusuec")
    for _path, root in iter_record_roots(base):
        for node in root.iter("SReputationStandingRewardBonusParams"):
            if node.get("standing"):
                out[node.get("standing")] = safe_float(node.get("bonusFraction", "0"))
    return out


def build_standings(ctx) -> list[dict]:
    scope_idx = _scope_index(ctx)
    all_scopes = _all_scopes_index(ctx)
    extras = _load_extras(ctx)
    bonuses = _load_reward_bonuses(ctx)
    out = []
    for guid, rec in ctx.standings.items():
        entry = {
            "ClassName": rec.get("className", ""),
            "GUID": guid,
            "Name": rec.get("name", ""),
            "DisplayName": _loc(ctx, rec.get("displayName", "")),
            "MinReputation": rec.get("minReputation", 0),
            "Gated": bool(rec.get("gated", False)),
        }
        scope = scope_idx.get(guid)
        if scope:
            entry["ScopeClassName"] = scope
        if guid in all_scopes:
            entry["ScopeClassNames"] = all_scopes[guid]
        extra = extras.get(guid)
        if extra:
            # Authored on every standing; only a non-zero amount drifts.
            drift = _number(extra["driftReputation"] or "0")
            if drift:
                entry["DriftReputation"] = drift
                entry["DriftTimeHours"] = _number(extra["driftTimeHours"] or "0")
            perk = (_loc(ctx, extra["perkDescription"]) or "").strip()
            if perk:
                entry["PerkDescription"] = perk
        bonus = bonuses.get(guid)
        if bonus:
            entry["RewardBonusFraction"] = bonus
        out.append(entry)

    out.sort(key=lambda x: (x.get("ScopeClassName", ""), x["MinReputation"], x["ClassName"]))
    return out
