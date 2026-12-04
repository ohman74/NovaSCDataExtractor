"""Tie NPC actors to the places and missions that spawn them.

Four chains put an actor into the world, and this module follows all of them:

  1. Tag requests.  A MissionLocationTemplate, MissionBrokerEntry, contract
     or ContractTemplate asks for NPCs by character tags:
        AutoSpawnSettings              standing population ("ambient")
        SpawnDescription_NPCOption     module spawns: waves, defenders, targets
           positive/negativeCharacterTags, includeLocationAISpawnTags
     and the spawner picks any actor whose tags fit (`AI > Faction > X`,
     `AI > Archetype > ...` on the actor record).
  2. Ship crews.  `SpawnDescription_Ship` asks for a ship by entity tags; a
     crewed ship entity names a CrewManifest, and the manifest names the
     actors aboard by GUID.
  3. Named entities.  A record can name an entity class outright
     (`entityClassDefinition=`, e.g. a NavPointSpawnInformation). When that is
     an actor, or a crewed ship, the actors are known exactly.
  4. Placed entities.  Some NPCs are not requested at all but sit in a socpak
     layout as entities (`entityclassguid`). The 890 Jump shipjackers are the
     worked example: placed aboard `PU/HijackedShips/890j_cover.socpak`, which
     the server-side hijack mission script spawns.

Templates resolve to places through the socpak graph. Missions and contracts
choose their location at runtime from a tag search, so they are reported as
"which mission" rather than "where". Placed entities in a socpak that no
system places (mission content) are tied to missions by folder name, e.g.
`PU/HijackedShips/...` to a template running
`Missions/PU/Missions/HijackedShip/...`; that link is marked as inferred.

The tag match rule is inferred, not documented: every positive tag must be on
the actor or be an ancestor of one of its tags (the descendant-inclusive rule
loot selectors follow), and no negative tag may be. A request whose positive
set names no faction, mission or subsumption tag (e.g. only
`AI > CombatState > Armed`) is skipped as too generic to place anyone.
"""

import collections
import re

# Positive tags specific enough to say which NPC a request wants.
_SPECIFIC_PREFIXES = ("AI > Faction", "Missions", "Subsumption")
_NAME_TAG_PATH = "Missions > Text > Name"
_SYSTEM_TAG_PREFIX = "Missions > LocationType > System > "
# Path segments too generic to tie a socpak to a mission module by name.
_GENERIC_FOLDERS = {"pu", "missions", "mission", "objectcontainers", "data", "libs",
                    "subsumption", "loc", "mod", "modules", "ac", "ea", "system"}


def _expand(paths):
    """A set of tag paths plus every ancestor path."""
    out = set()
    for p in paths:
        if not p:
            continue
        parts = p.split(" > ")
        for i in range(1, len(parts) + 1):
            out.add(" > ".join(parts[:i]))
    return out


def _folders(path):
    """Distinctive folder names of a path, singular and lowercased."""
    out = set()
    for seg in re.split(r"[\\/]", path.lower())[:-1]:
        seg = seg[:-1] if seg.endswith("s") else seg
        if seg and seg not in _GENERIC_FOLDERS:
            out.add(seg)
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


class _TagIndex:
    """Inverted index: tag path -> entity GUIDs carrying it or a descendant."""

    def __init__(self, tagged, tag_paths):
        self._by_path = collections.defaultdict(set)
        for guid, tags in tagged.items():
            for p in _expand(tag_paths.get(t, "") for t in tags):
                self._by_path[p].add(guid)

    def match(self, positive, negative):
        sets = [self._by_path.get(p, set()) for p in positive]
        if not sets:
            return set()
        hit = set.intersection(*sorted(sets, key=len))
        for p in negative:
            hit -= self._by_path.get(p, set())
        return hit


class SpawnResolver:
    """Resolve spawn requests in any record to actor GUIDs, with how."""

    def __init__(self, loot, tag_paths):
        self._tag_paths = tag_paths
        self.actors = loot.get("actorLoadouts", {})
        self._actor_index = _TagIndex({g: a.get("tags", []) for g, a in self.actors.items()},
                                      tag_paths)
        manifests = loot.get("crewManifests", {})
        self.ships = {}
        for guid, ship in loot.get("crewedShips", {}).items():
            crew = [a for a in manifests.get(ship["manifest"], {}).get("actors", [])
                    if a in self.actors]
            if crew:
                self.ships[guid] = {"className": ship["className"], "crew": crew,
                                    "tags": ship.get("tags", [])}
        self._ship_index = _TagIndex({g: s["tags"] for g, s in self.ships.items()}, tag_paths)

    def _paths(self, guids):
        return {self._tag_paths.get(g, "") for g in guids} - {""}

    def resolve(self, rec, location_tags=()):
        """{actor guid: set of "how" labels} for one record's requests.

        `location_tags` are the record's own aiSpawnTags (location templates);
        for missions and contracts the location is chosen at runtime, so a
        request that leans on it keeps only its own tags.
        """
        out = collections.defaultdict(set)
        loc = self._paths(location_tags)
        for s in rec.get("spawns", []):
            pos = self._paths(s["positive"])
            if s["includeLocationTags"]:
                pos |= loc
            if not any(p.startswith(_SPECIFIC_PREFIXES) for p in pos):
                continue
            for actor in self._actor_index.match(pos, self._paths(s["negative"])):
                out[actor].add(s["kind"])
        for s in rec.get("ships", []):
            pos = self._paths(s["positive"])
            if s["includeLocationTags"]:
                pos |= loc
            for ship in self._ship_index.match(pos, self._paths(s["negative"])):
                for actor in self.ships[ship]["crew"]:
                    out[actor].add(f"crew:{self.ships[ship]['className']}")
        for guid in rec.get("entities", []):
            if guid in self.actors:
                out[guid].add("named")
            elif guid in self.ships:
                for actor in self.ships[guid]["crew"]:
                    out[actor].add(f"crew:{self.ships[guid]['className']}")
        return out

    def folder_matches(self, socpak, modules):
        """True when a socpak's content folder names a mission module's folder.

        The content folder is the first one below `PU/` (`HijackedShips` in
        `PU/HijackedShips/890j_cover.socpak`); deeper folders are layout
        detail (`space`, `component`) and match far too much.
        """
        parts = [p for p in socpak.lower().split("/") if p]
        if len(parts) < 3 or parts[0] != "pu":
            return False
        top = _folders(parts[1] + "/x")
        return bool(top) and any(top & _folders(m) for m in modules)
