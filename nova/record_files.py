"""Helpers for builders that read unforge's per-record XML files directly.

unforge v4.0.83+ writes one XML file per DataForge record under
`<cache>/Data/Libs/Foundry/Records/`. Small record families (mission broker
entries, reputation, factions, contract templates) are cheaper to read from
there than to thread through the Game2.xml stream parser.
"""

import os
import xml.etree.ElementTree as ET


def records_dir(ctx, *parts):
    """Absolute path of a directory under Libs/Foundry/Records."""
    return os.path.join(ctx.cache_dir, "Data", "Libs", "Foundry", "Records", *parts)


def record_class_name(root):
    """`<Type.ClassName ...>` -> `ClassName`."""
    tag = root.tag
    return tag.split(".", 1)[1] if "." in tag else tag


def iter_record_files(base):
    """Yield every .xml path under `base`, in a stable order."""
    if not os.path.isdir(base):
        return
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames.sort()
        for fn in sorted(filenames):
            if fn.endswith(".xml"):
                yield os.path.join(dirpath, fn)


def iter_record_roots(base, record_type=None):
    """Yield (path, root) for every well-formed record file under `base`,
    read whole. Only for record families whose files are small. `record_type`
    filters on the root's `__type` attribute."""
    for path in iter_record_files(base):
        try:
            root = ET.parse(path).getroot()
        except (ET.ParseError, OSError):
            continue
        if record_type and root.get("__type") != record_type:
            continue
        yield path, root


def ref_values(elem, path):
    """`value` of every <Reference> at `path` below `elem` (empty if absent)."""
    if elem is None:
        return []
    return [r.get("value", "") for r in elem.findall(path) if r.get("value")]


def lookup(rec_map, guid):
    """Record for `guid` in a GUID-keyed ctx catalog, trying the lowercase
    form first (the catalogs' usual key casing) and then the raw value."""
    if not guid:
        return None
    return rec_map.get(guid.lower()) or rec_map.get(guid)


def class_name_of(rec_map, guid):
    rec = lookup(rec_map, guid)
    return rec.get("className", "") if rec else ""
