"""Tie NPC actors to the places they spawn.

Nothing in the data names an actor by GUID. Places ask for NPCs by character
tags, and the spawner picks any actor whose tags fit:

  socpak entity  SMissionLocationObjectMetadataParams template=<GUID>
     MissionLocationTemplate
        AutoSpawnSettings              standing population
        SpawnDescription_NPCOption     module spawns (waves, defenders)
           positiveCharacterTags / negativeCharacterTags
           includeLocationAISpawnTags  adds the template's aiSpawnTags
  actor EntityClassDefinition <tags>   AI > Faction > X, AI > Archetype > ...

The match rule is inferred, not documented: every positive tag must be on the
actor or be an ancestor of one of its tags (the same descendant-inclusive rule
loot selectors follow), and no negative tag may be. A request whose positive
set names no faction, mission or subsumption tag is too generic to place an
NPC (e.g. only `AI > CombatState > Armed`) and is skipped, because it would
tie every armed actor to every location that uses it.

Only location templates are covered. Missions and contracts also request NPCs,
but they choose their location at runtime from a tag search, so they say what
*could* appear somewhere rather than where an NPC lives. Ship crews and
script-spawned NPCs (e.g. hijack missions) use separate chains and are not
resolved; those actors simply get no locations.
"""

import collections

# Positive tags specific enough to say which NPC a request wants.
_SPECIFIC_PREFIXES = ("AI > Faction", "Missions", "Subsumption")
_NAME_TAG_PATH = "Missions > Text > Name"
_SYSTEM_TAG_PREFIX = "Missions > LocationType > System > "


def _expand(paths):
    """A set of tag paths plus every ancestor path."""
    out = set()
    for p in paths:
        parts = p.split(" > ")
        for i in range(1, len(parts) + 1):
            out.add(" > ".join(parts[:i]))
    return out


def template_name(rec, tag_paths, translations):
    """Display name of a location template, or "" when it carries none."""
    for v in rec.get("strings", []):
        if tag_paths.get(v["tag"]) == _NAME_TAG_PATH and v["string"]:
            key = v["string"].lstrip("@")
            return translations.get(key, "") or translations.get(key.lower(), "")
    return ""


def system_tags(rec, tag_paths):
    """Systems named by the template's own tags, e.g. ["Nyx"]."""
    out = []
    for g in rec.get("generalTags", []):
        p = tag_paths.get(g, "")
        if p.startswith(_SYSTEM_TAG_PREFIX):
            out.append(p[len(_SYSTEM_TAG_PREFIX):])
    return sorted(set(out))


class SpawnIndex:
    """Precomputed spawn requests, matched against actors on demand."""

    def __init__(self, templates, tag_paths):
        self._tag_paths = tag_paths
        self.requests = []      # (template guid, kind, positive paths, negative paths)
        for guid, rec in templates.items():
            loc_tags = [tag_paths.get(t, "") for t in rec.get("aiSpawnTags", [])]
            for s in rec.get("spawns", []):
                pos = {tag_paths.get(t, "") for t in s["positive"]} - {""}
                if s["includeLocationTags"]:
                    pos |= set(loc_tags) - {""}
                if not pos or not any(p.startswith(_SPECIFIC_PREFIXES) for p in pos):
                    continue
                neg = {tag_paths.get(t, "") for t in s["negative"]} - {""}
                self.requests.append((guid, s["kind"], frozenset(pos), frozenset(neg)))

    def match(self, actor_tag_guids):
        """{template guid: set of spawn kinds} for one actor."""
        paths = _expand(self._tag_paths.get(g, "") for g in actor_tag_guids)
        paths.discard("")
        hits = collections.defaultdict(set)
        for guid, kind, pos, neg in self.requests:
            if pos <= paths and not (neg & paths):
                hits[guid].add(kind)
        return hits
