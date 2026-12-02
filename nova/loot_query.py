"""Look up where an item can be looted.

    py -m nova.loot_query "Stoic Suppressor"
    py -m nova.loot_query arma_barrel_supp_s2_03 --channel PTU
    py -m nova.loot_query 4ef9f8dd-6229-4c86-bc8e-025c6cc87c2c --verbose

Reads output/<channel>/loot_locations.json. Shops are not covered here; buying
an item is a separate question with a separate source (UEX).
"""

import argparse
import collections
import json
import os
import sys


def _load(output_dir, channel):
    path = os.path.join(output_dir, channel, "loot_locations.json")
    if not os.path.isfile(path):
        sys.exit(f"No loot data at {path}. Run: py -m nova --only loot_locations")
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _find(data, needle):
    """Match on GUID, exact className, then case-insensitive substring."""
    items = data["items"]
    if needle in items:
        return [(needle, items[needle])]
    low = needle.lower()
    exact = [(g, v) for g, v in items.items() if v["className"].lower() == low]
    if exact:
        return exact
    return [(g, v) for g, v in items.items()
            if low in v["className"].lower() or low in (v["name"] or "").lower()]


def _worn_by(data, class_name):
    """NPC types whose default loadout includes the item, likeliest first."""
    out = []
    for actor, gear in data.get("npcLoadouts", {}).items():
        for g in gear:
            if g["item"] == class_name:
                out.append({"actor": actor, "chance": g["chance"], "group": g["group"]})
    return sorted(out, key=lambda s: (-s["chance"], s["actor"]))


def _actor_places(data, actor):
    """Readable spawn places for an actor, from npcLocations."""
    out = set()
    templates = data.get("locationTemplates", {})
    for hit in data.get("npcLocations", {}).get(actor, []):
        if "socpak" in hit:
            # Placed directly in a layout rather than requested by tag.
            bodies = sorted({f"{p['system']} / {p['body']}" for p in hit["places"]})
            where = ", ".join(bodies) if bodies else "mission content, not placed in the world"
            out.add(f"{hit['socpak']}: {where}")
            continue
        t = templates.get(hit["template"], {})
        label = t.get("name") or hit["template"]
        bodies = sorted({f"{p['system']} / {p['body']}" for p in t.get("places", [])})
        where = ", ".join(bodies) if bodies else (
            ", ".join(t.get("systems", [])) + " (system tag only)" if t.get("systems")
            else "not placed in any system container")
        out.add(f"{label}: {where}")
    return sorted(out)


def _actor_missions(data, actor):
    """Readable missions and contracts that spawn an actor, from npcMissions."""
    out = set()
    missions = data.get("missions", {})
    for hit in data.get("npcMissions", {}).get(actor, []):
        m = missions.get(hit["mission"], {})
        label = m.get("title") or m.get("name") or hit["mission"]
        giver = f" from {m['giver']}" if m.get("giver") else ""
        crew = sorted({v.split(":", 1)[1] for v in hit["via"] if v.startswith("crew:")})
        how = f", crew of {', '.join(crew)}" if crew else ""
        guess = ", inferred from folder name" if hit.get("inferred") else ""
        out.add(f"{label}{giver} [{m.get('kind', '?')} {m.get('name', '')}{how}{guess}]")
    return sorted(out)


def _print_actor_where(data, actor, indent):
    for place in _actor_places(data, actor):
        print(f"{indent}at {place}")
    for mission in _actor_missions(data, actor):
        print(f"{indent}in {mission}")


def _print_where_summary(data, actors, limit=10):
    """Places and missions across a set of NPC types, deduplicated."""
    places = sorted({p for a in actors for p in _actor_places(data, a)})
    missions = sorted({m for a in actors for m in _actor_missions(data, a)})
    if places:
        print(f"\n    They spawn at {len(places)} places:")
        for p in places[:limit]:
            print(f"      {p}")
        if len(places) > limit:
            print(f"      ... and {len(places) - limit} more (-v per NPC)")
    if missions:
        print(f"\n    They are spawned by {len(missions)} missions/contracts:")
        for m in missions[:limit]:
            print(f"      {m}")
        if len(missions) > limit:
            print(f"      ... and {len(missions) - limit} more (-v per NPC)")
    if not places and not missions:
        print("\n    No spawn place or mission found for them in the data.")


def _report(data, guid, item, verbose):
    print(f"\n{item['name']}  ({item['className']})")
    print(f"  {guid}")
    for tag in item["lootTags"]:
        print(f"  tag: {tag}")

    observed = item.get("observedSourceSet")
    if not item["reachable"]:
        print(f"  By design: not in any loot pool. {item.get('blockedBy', 'no source found')}")
        if observed is None:
            return
        # The Event tag is documented as keeping items out of generic loot, but
        # observed play shows event-tagged attachments dropping loose from
        # generic containers anyway. Report where they actually turn up.
        print("  Event-gated by design, but observed dropping in generic loot."
              " Showing pools that match when the gate is ignored:")

    sources = data["sourceSets"][observed if not item["reachable"] and observed is not None
                                else item["sourceSet"]]
    presets = data["presets"]

    # Collapse to bodies, since that is the answer to "where in the universe".
    by_body = collections.defaultdict(lambda: {"containers": 0, "presets": set()})
    unplaced = set()
    actors = [s["actor"] for s in sources if s.get("kind") == "actor"]
    worn = _worn_by(data, item["className"]) if item.get("wornBy") else []
    for src in sources:
        if src.get("kind") == "actor":
            continue
        meta = presets.get(src["preset"])
        if not meta or not meta["totalContainers"]:
            unplaced.add(src["preset"])
            continue
        for place in meta["placements"]:
            if not place["locations"]:
                unplaced.add(src["preset"])
                continue
            for loc in place["locations"]:
                # An unresolved body still has a system and a container key;
                # marking it beats hiding it behind a bare "?".
                body = loc["body"] if loc["resolved"] else f"{loc['body']} (unnamed)"
                slot = by_body[(loc["system"] or "?", body)]
                slot["containers"] += loc["containers"]
                slot["presets"].add(src["preset"])

    if by_body:
        ranked = sorted(by_body.items(), key=lambda kv: (-kv[1]["containers"], kv[0]))
        shown = ranked if verbose else ranked[:15]
        print(f"\n  Lootable at {len(ranked)} locations"
              + ("" if len(shown) == len(ranked) else f" (top {len(shown)}, -v for all)") + ":")
        for (system, body), slot in shown:
            print(f"    {system} / {body}: {slot['containers']} containers, "
                  f"{len(slot['presets'])} loot presets")
            if verbose:
                for p in sorted(slot["presets"]):
                    cfgs = next((s["configs"] for s in sources if s.get("preset") == p), [])
                    print(f"      {p}: {', '.join(cfgs[:6])}"
                          + (" ..." if len(cfgs) > 6 else ""))
    if actors:
        print(f"\n  Also in the loot table of {len(actors)} NPC/corpse types:")
        for a in (sorted(actors) if verbose else sorted(actors)[:8]):
            print(f"    {a}")
            if verbose:
                _print_actor_where(data, a, "      ")
        if not verbose and len(actors) > 8:
            print(f"    ... and {len(actors) - 8} more (-v for all)")
        if not verbose:
            _print_where_summary(data, actors)
    if worn:
        # Chances assume each loadout roll is uniform over its options; the
        # data carries no weights, so treat them as estimates.
        print(f"\n  Worn or carried by {len(worn)} NPC types (strip it off the body):")
        for s in (worn if verbose else worn[:8]):
            print(f"    {s['actor']}: ~{s['chance']:.0%} ({s['group'] or 'loadout'})")
            if verbose:
                _print_actor_where(data, s["actor"], "      ")
        if not verbose and len(worn) > 8:
            print(f"    ... and {len(worn) - 8} more (-v for all)")
        if not verbose:
            _print_where_summary(data, [s["actor"] for s in worn])

    if unplaced:
        print(f"\n  Matched but unplaced presets (dev content): {len(unplaced)}")
        if verbose:
            for p in sorted(unplaced):
                print(f"    {p}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Find where an item can be looted.")
    ap.add_argument("query", help="GUID, className, or part of a display name")
    ap.add_argument("--channel", default="LIVE")
    ap.add_argument("--output-dir", default="output")
    ap.add_argument("--verbose", "-v", action="store_true",
                    help="List the loot presets and container configs behind each location")
    ap.add_argument("--limit", type=int, default=10)
    args = ap.parse_args(argv)

    data = _load(args.output_dir, args.channel)
    hits = _find(data, args.query)
    if not hits:
        sys.exit(f"No lootable item matches {args.query!r}")
    if len(hits) > args.limit:
        print(f"{len(hits)} matches, showing {args.limit}. Narrow the query to see the rest.")
        hits = hits[:args.limit]
    for guid, item in sorted(hits, key=lambda kv: kv[1]["className"]):
        _report(data, guid, item, args.verbose)


if __name__ == "__main__":
    main()
