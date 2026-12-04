"""Chance and share values of missions and contracts, stated as percentages.

CIG authors these values on two scales: as a fraction (0.25) or as a
percentage (25), in places both for one parameter. The output states every
one of them as a percentage, so a consumer never has to guess the scale.

The rule, per value:

- an Integer property is already a percentage and is left alone (an integer
  cannot hold a fraction, and every Integer chance or percent parameter in
  the data sits in the 10–100 range);
- a Float value above 0 and up to 1 is a fraction and is multiplied by 100;
- any other Float value is left alone: above 1 it is already a percentage,
  0 is 0 on both scales, and a negative value (-1) means "not set".

A Float value of exactly 1 is read as 100 %. A Float percentage that is
really below 1 % cannot be told apart from a fraction; none is known.
"""

import re

# Name-based, as a last resort. A mission parameter is a typed number
# (MissionPropertyValue_Integer / _Float) whose only description is its
# variable name: the records carry no unit, range or semantic field that
# marks a probability. The value type narrows it down (see the module
# docstring) but cannot tell a chance from a distance. Removable if CIG adds
# a unit or a dedicated property type for probabilities.
_PERCENT_NAME = re.compile(r"chance|percent", re.IGNORECASE)

_FRACTION_TYPE = "Float"


def is_fraction_candidate(name, value_type):
    """True for a Float parameter whose variable name says it is a chance
    or a percentage, i.e. one that may be authored as a fraction."""
    return value_type == _FRACTION_TYPE and bool(_PERCENT_NAME.search(name or ""))


def _is_fraction(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value <= 1


def to_percent(value):
    """A fraction (0 < value <= 1) as a percentage; anything else as is."""
    if _is_fraction(value):
        return round(value * 100, 4)
    return value


def option_to_percent(value, variation):
    """One property option as a percentage. The variation is on the same
    scale as its value, so it follows the value; when the value is 0 the
    variation's own size decides."""
    if _is_fraction(value) or (value == 0 and _is_fraction(variation)):
        return to_percent(value), to_percent(variation)
    return value, variation
