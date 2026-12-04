"""Resolve what each NPC actor spawns wearing and carrying.

Loot tables only cover what an NPC *drops on top of* its gear. The gear itself
(armour, clothing, weapons, inventory) comes from the actor's default loadout,
and a downed NPC can be stripped of all of it. Without this pass, armour that
only exists on NPC bodies (e.g. a gang's signature outfit) reads as loot-table
filler or not obtainable at all.

The chain, as parsed by `loot_parser`:

  actor EntityClassDefinition
     SEntityComponentDefaultLoadoutParams/loadout
        Outfit      BaseLoadout (always) + one of `Outfits` + InventoryItems
        RandomGen   SLoadoutAssortment refs
        XML         Scripts/Loadouts/... item tree on disk
        Manual      inline item tree
        Record      LoadoutKit record
  SLoadoutAssortment
     SGroupedLoadouts Group="Outfit" | "PrimaryWeapon" | ...
        Requirement  tag test against the actor (LB_Elite, NpcClass, gender)
        Loadouts     options; one is rolled per group

Chances are estimates: every roll is treated as uniform over its options, and
repeated paths to the same item keep the highest chance rather than being
combined. The data carries no weights for these rolls, so a uniform pick is
the honest default, but it has not been checked against observed spawns.
"""

import os
import xml.etree.ElementTree as ET

# Tags the engine fills in at spawn time rather than from the actor record.
# A requirement on one of these can go either way, so it neither excludes nor
# confirms a group: the actor spawns male or female, in a warm or cold place.
_RUNTIME_TAG_PREFIXES = (
    "ItemPorts > ActorModelTag",
    "PopulationManager > Environment",
)

# Guards against a loadout file or assortment that (directly or indirectly)
# references itself.
_MAX_DEPTH = 12


class LoadoutFiles:
    """Case-insensitive access to Data/Scripts/Loadouts item trees.

    Paths in the records mix case freely (`scripts/loadouts/Character/...`
    next to `Scripts/Loadouts/Character/...`), and the cache sits on a case
    sensitive path layer, so look files up by lowercased relative path.
    """

    def __init__(self, data_dir):
        self._index = {}
        self._cache = {}
        root = os.path.join(data_dir, "Scripts", "Loadouts")
        for dp, _dn, files in os.walk(root):
            for f in files:
                if f.lower().endswith(".xml"):
                    full = os.path.join(dp, f)
                    rel = os.path.relpath(full, data_dir).replace(os.sep, "/").lower()
                    self._index[rel] = full

    def __len__(self):
        return len(self._index)

    def items(self, path, depth=0):
        """Class names in the item tree at `path`, following nested files.

        Returns None when the file is missing, so callers can count misses
        instead of mistaking them for empty outfits.
        """
        key = path.replace("\\", "/").lstrip("/").lower()
        if key in self._cache:
            return self._cache[key]
        full = self._index.get(key)
        if full is None:
            return None
        self._cache[key] = []   # cycle guard while resolving
        out = []
        try:
            root = ET.parse(full).getroot()
        except ET.ParseError:
            return out
        for elem in root.iter():
            if elem.tag == "Item":
                name = elem.get("itemName", "")
                if name:
                    out.append(name)
            nested = elem.get("loadout") if elem.tag == "Loadout" and elem is not root else None
            if nested and depth < _MAX_DEPTH:
                out.extend(self.items(nested, depth + 1) or [])
        self._cache[key] = out
        return out


class NpcLoadouts:
    """Resolve actor -> {item class name: estimated chance}."""

    def __init__(self, loot, tag_paths, files):
        self._assort = loot.get("assortments", {})
        self._kits = loot.get("loadoutKits", {})
        self._actors = loot.get("actorLoadouts", {})
        self._tag_paths = tag_paths
        self._files = files
        self.missing_files = set()

    # -- requirement evaluation ------------------------------------------------

    def _expand(self, tag_guids):
        """Actor tag GUIDs -> their paths plus every ancestor path.

        Requirements name a tag and are met by any descendant, the same rule
        loot selectors follow: an actor tagged `PU_sniper > PU_sniper_Elite`
        satisfies a group asking for `PU_sniper`.
        """
        paths = set()
        for g in tag_guids:
            p = self._tag_paths.get(g)
            if not p:
                continue
            parts = p.split(" > ")
            for i in range(1, len(parts) + 1):
                paths.add(" > ".join(parts[:i]))
        return paths

    def _runtime(self, path):
        return any(path.startswith(p) for p in _RUNTIME_TAG_PREFIXES)

    def _eval(self, req, actor_paths):
        """Three-valued: True, False, or None when it depends on spawn time."""
        if req is None:
            return True
        if "tags" in req:
            result = True
            for g in req["tags"]["required"]:
                p = self._tag_paths.get(g, "")
                if self._runtime(p):
                    result = None
                elif p not in actor_paths:
                    return False
            for g in req["tags"]["banned"]:
                p = self._tag_paths.get(g, "")
                if self._runtime(p):
                    result = None
                elif p in actor_paths:
                    return False
            return result
        if "or" in req:
            vals = [self._eval(r, actor_paths) for r in req["or"]]
            if any(v is True for v in vals):
                return True
            return None if any(v is None for v in vals) else False
        if "and" in req:
            vals = [self._eval(r, actor_paths) for r in req["and"]]
            if any(v is False for v in vals):
                return False
            return True if all(v is True for v in vals) else None
        if "not" in req:
            v = self._eval(req["not"], actor_paths)
            return None if v is None else not v
        return None

    # -- resolution ------------------------------------------------------------

    def _add(self, out, item, chance, group):
        prev = out.get(item)
        if prev is None or chance > prev["chance"]:
            out[item] = {"chance": chance, "group": group}

    def _spec(self, spec, chance, group, actor_paths, out, depth):
        if depth > _MAX_DEPTH or spec is None or chance <= 0:
            return
        if "xml" in spec:
            items = self._files.items(spec["xml"])
            if items is None:
                self.missing_files.add(spec["xml"])
                return
            for it in items:
                self._add(out, it, chance, group)
        elif "items" in spec:
            for it in spec["items"]:
                self._add(out, it, chance, group)
            for sub in spec.get("nested", []):
                self._spec(sub, chance, group, actor_paths, out, depth + 1)
        elif "record" in spec:
            kit = self._kits.get(spec["record"])
            for sub in (kit or {}).get("loadout", []):
                self._spec(sub, chance, group, actor_paths, out, depth + 1)
        elif "assortments" in spec:
            refs = [r for r in spec["assortments"] if r in self._assort]
            # Several assortments on one roll: one is picked.
            for ref in refs:
                self._assortment(ref, chance / len(refs), actor_paths, out, depth + 1)
        elif "base" in spec:
            for sub in spec["base"]:
                self._spec(sub, chance, group, actor_paths, out, depth + 1)
            outfits = spec.get("outfits") or []
            for outfit in outfits:
                for sub in outfit:
                    self._spec(sub, chance / len(outfits), group or "Outfit",
                               actor_paths, out, depth + 1)
            for it in spec.get("inventory", []):
                self._add(out, it, chance, "Inventory")

    def _assortment(self, guid, chance, actor_paths, out, depth):
        rec = self._assort[guid]
        for g in rec["groups"]:
            if self._eval(g["requirement"], actor_paths) is False:
                continue
            options = g["options"]
            for opt in options:
                self._spec(opt, chance / len(options), g["group"], actor_paths, out, depth)

    def resolve(self, actor_guid):
        """{item class: {"chance": float, "group": str}} for one actor."""
        actor = self._actors.get(actor_guid)
        if not actor:
            return {}
        paths = self._expand(actor.get("tags", []))
        out = {}
        for spec in actor.get("loadout", []):
            self._spec(spec, 1.0, "", paths, out, 0)
        return out

    def actors(self):
        return self._actors
