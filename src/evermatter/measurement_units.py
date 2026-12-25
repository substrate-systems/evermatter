"""Measurement units of Records number fields: a shipped pack that the vault overlay can extend.

A unit is vocabulary data (`measurement-units.yaml`): its exact `symbol`, the `quantity` it measures, and the
`factor` and `offset` that take a value to the quantity's reference unit. Code knows no unit and no quantity: it
compares quantities for equality and does exact rational arithmetic. A number or integer field declares one
canonical `unit`; a write names a value as `{value, unit}` in any unit of the same quantity, and `convert` gives
the number the field stores, rounded once by the one rule in `_round`.
"""

from __future__ import annotations

import difflib
import math
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation, localcontext
from fractions import Fraction
from pathlib import Path

from .vault import kb_root
from .vocabulary import registry

PACK = "measurement-units.yaml"
#: Digits kept below the source's last digit, converted: a conversion cannot know more than its source, but two more
#: keep a round trip through a coarser unit from losing what the source said.
EXTRA_DIGITS = 2
#: The most units an unknown unit's refusal offers as what the writer may have meant.
NEAR_MATCHES = 3
#: What a writer does with a unit that the vocabulary lacks; every refusal of an unknown unit ends with it.
ADD_UNIT = ("send the number alone in a field whose name says what it counts, or add the unit to the vault overlay "
            f"_Schema/{PACK} with its symbol, quantity, factor and offset")


class UnitError(ValueError):
    """A unit that cannot be used here: `code` names why, `candidates` the units a writer may have meant."""

    def __init__(self, code: str, reason: str, candidates: tuple[str, ...] = ()) -> None:
        super().__init__(reason)
        self.code, self.reason, self.candidates = code, reason, candidates


@dataclass(frozen=True, slots=True)
class Unit:
    key: str
    symbol: str
    quantity: str
    factor: Fraction
    offset: Fraction
    label: str
    aliases: tuple[str, ...]
    spellings: tuple[str, ...] = ()

    @property
    def exact(self) -> tuple[str, ...]:
        """What names this unit only as written, case and all: its symbol and its other spellings."""
        return (self.symbol, *self.spellings)


def registry_path(root: Path) -> Path:
    return kb_root(root) / "_Schema" / "measurement-units.yaml"


def _rational(value: object, name: str) -> Fraction:
    if not isinstance(value, str):
        raise registry.RegistryError(f"INVALID_MEASUREMENT_UNIT: {name} is a rational written as text, such as \"1/1000\"")
    try:
        return Fraction(value.strip())
    except (ValueError, ZeroDivisionError):
        raise registry.RegistryError(
            f"INVALID_MEASUREMENT_UNIT: {name} {value!r} is not a rational such as \"1/1000\"") from None


def _short_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value == value.strip() and len(value) <= 16


def _exact(entry: registry.Entry) -> tuple[str, ...]:
    spellings = entry.attributes.get("spellings") or ()
    return (entry.attributes.get("symbol"), *(spellings if isinstance(spellings, list) else ()))


def _folded(names) -> set[str]:
    return {token for token in map(registry.token, names) if token}


def _check(entry: registry.Entry, entries: Mapping[str, registry.Entry]) -> None:
    attributes = entry.attributes
    symbol, quantity, spellings = attributes.get("symbol"), attributes.get("quantity"), attributes.get("spellings", [])
    if not _short_text(symbol):
        raise registry.RegistryError("INVALID_MEASUREMENT_UNIT: symbol is short text without surrounding spaces")
    if not isinstance(spellings, list) or not all(_short_text(spelling) for spelling in spellings):
        raise registry.RegistryError("INVALID_MEASUREMENT_UNIT: spellings is a list of short texts, such as [mL]")
    if not isinstance(quantity, str) or not registry.token(quantity) or len(quantity) > 64:
        raise registry.RegistryError("INVALID_MEASUREMENT_UNIT: quantity names what the unit measures, such as mass")
    if _rational(attributes.get("factor"), "factor") <= 0:
        raise registry.RegistryError("INVALID_MEASUREMENT_UNIT: factor is greater than zero")
    _rational(attributes.get("offset"), "offset")
    # A symbol or spelling matches only exactly, so `mg` and `Mg` are two units. A name matches folded, so no alias
    # may fold onto any symbol or spelling (`mL` as an alias would take `ML`, a megalitre), and no key or label onto
    # another unit's: a case variant of a symbol belongs in `spellings`. The registry checks names against names.
    own, aliases, names = _exact(entry), _folded(entry.aliases), _folded((entry.key, entry.label))
    for key, other in entries.items():
        if key == entry.key:
            continue
        taken = set(own) & set(_exact(other))
        if taken:
            raise registry.RegistryError(
                f"INVALID_MEASUREMENT_UNIT: {sorted(taken)[0]!r} is already a symbol or spelling of {key}")
        if (aliases | names) & _folded(_exact(other)) or _folded(own) & _folded(
                (*other.aliases, other.key, other.label)):
            raise registry.RegistryError(
                f"INVALID_MEASUREMENT_UNIT: {entry.key} has a name that folds onto a symbol or spelling of {key}, or "
                f"the reverse; write a case variant of a symbol in spellings")
    if aliases & _folded(own):
        raise registry.RegistryError(
            f"INVALID_MEASUREMENT_UNIT: an alias of {entry.key} folds onto its own symbol or spelling, so every case "
            "variant of that symbol would match it; write the variant in spellings")


SPEC = registry.RegistrySpec(
    name="measurement-units",
    stem="measurement-units",
    overlay=registry_path,
    adapter=registry.FixedPackAdapter(PACK, lambda: SPEC, _check),
    fields=frozenset({"label", "description", "aliases", "status", "attributes"}),
    attributes=frozenset({"symbol", "quantity", "factor", "offset", "spellings"}),
    # Stored values were converted with these, so changing one would silently change what every stored value means.
    immutable=frozenset({"attributes.symbol", "attributes.quantity", "attributes.factor", "attributes.offset"}),
    # Agents meet units through a field's declaration and a refusal's candidates, not through the bootstrap.
    summarize_keys=False,
)


def _unit(entry: registry.Entry) -> Unit:
    attributes = entry.attributes
    return Unit(entry.key, attributes["symbol"], attributes["quantity"], _rational(attributes["factor"], "factor"),
                _rational(attributes["offset"], "offset"), entry.label or entry.key, tuple(entry.aliases),
                tuple(attributes.get("spellings") or ()))


def units(vault_root: Path | None) -> Mapping[str, Unit]:
    """Every active unit by key: the shipped pack and the vault's additions.

    A malformed overlay leaves the pack in force (the registry reports it as a finding), so a write never loses a
    shipped unit because of a vault entry.
    """
    snapshot = registry.load(SPEC, vault_root)
    return {entry.key: _unit(entry) for entry in snapshot.active}


def unit(vault_root: Path | None, key: str) -> Unit | None:
    """The unit with this key, or None."""
    return units(vault_root).get(key)


def shown(vault_root: Path | None, declared: Mapping[str, str]) -> dict[str, dict[str, str]]:
    """The reply members for `declared`, each returned name mapped to the unit key its field declares.

    `units` maps a name to its unit's symbol. A key the vocabulary no longer holds is never shown as a symbol: it
    goes to `unresolved_units`, so a reader sees an unknown unit and not a known one. Each member is left out when
    empty, and the vocabulary is read only when something declares a unit.
    """
    if not declared:
        return {}
    known = units(vault_root)
    symbols = {name: known[key].symbol for name, key in declared.items() if key in known}
    unresolved = {name: key for name, key in declared.items() if key not in known}
    return {**({"units": symbols} if symbols else {}), **({"unresolved_units": unresolved} if unresolved else {})}


def resolve(vault_root: Path | None, named: object) -> Unit:
    """The unit that a writer names: an exact symbol or spelling first, then a key, label or alias after folding.

    A symbol never matches folded: `Mg` is not `mg`, and `K` is not `k`. A name that folds onto two units is
    ambiguous and refused with both, never guessed. An unknown unit is refused with the units whose names are
    spelled closest and with how to add one.
    """
    if not isinstance(named, str) or not named.strip():
        raise UnitError("UNIT_INVALID", "unit is a unit's symbol or name, such as \"g\" or \"gram\"")
    found = units(vault_root)
    text = named.strip()
    exact = [item for item in found.values() if text in item.exact]
    if len(exact) == 1:
        return exact[0]
    wanted = registry.token(text)
    matches = [
        item for item in found.values()
        if wanted and wanted in {registry.token(name) for name in (item.key, item.label, *item.aliases)}
    ]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise UnitError("UNIT_AMBIGUOUS", f"unit {text!r} could mean several units: name one by its symbol",
                        tuple(sorted(item.symbol for item in matches)))
    near = _near(found, text, wanted)
    # Closeness of spelling, not of meaning: the writer picks, so a calorie is never taken for a kilocalorie here.
    meant = f"; the closest known units are {', '.join(f'{item.key} ({item.symbol})' for item in near)}" if near else ""
    raise UnitError("UNIT_UNKNOWN", f"unit {text!r} is not a known unit{meant}; {ADD_UNIT}",
                    tuple(item.symbol for item in near))


def _near(found: Mapping[str, Unit], text: str, wanted: str) -> tuple[Unit, ...]:
    """The units closest to `text`, closest first: a name after folding, a symbol as it is written or in another case.

    A symbol is a short code, so most words would come close to one after folding: `years` means no Yemeni rial (YER).
    """
    if not wanted:
        return ()

    def closeness(item: Unit) -> float:
        names = (difflib.SequenceMatcher(None, wanted, name).ratio()
                 for name in _folded((item.key, item.label, *item.aliases)))
        symbols = (1.0 if registry.token(symbol) == wanted else difflib.SequenceMatcher(None, text, symbol).ratio()
                   for symbol in item.exact)
        return max(*names, *symbols)

    scored = {item.key: closeness(item) for item in found.values()}
    near = sorted((key for key, score in scored.items() if score >= 0.6), key=lambda key: -scored[key])
    return tuple(found[key] for key in near[:NEAR_MATCHES])


def _source_decimal(value: object) -> Decimal:
    """The source value as written: a decimal string keeps its digits, a number reads through its shortest form.

    A float goes through `repr`, which is its shortest round-tripping decimal, never through `Fraction(float)`,
    which would carry the float's binary expansion as if the writer had said it.
    """
    if isinstance(value, bool):
        raise UnitError("UNIT_VALUE_INVALID", "value is a number")
    if isinstance(value, int):
        return _bounded(Decimal(value))
    if isinstance(value, float):
        if not math.isfinite(value):
            raise UnitError("UNIT_VALUE_INVALID", "value is a finite number")
        return _bounded(Decimal(repr(value)))
    if isinstance(value, str):
        try:
            parsed = Decimal(value.strip())
        except InvalidOperation:
            raise UnitError("UNIT_VALUE_INVALID", f"value {value!r} is not a decimal number") from None
        if not parsed.is_finite():
            raise UnitError("UNIT_VALUE_INVALID", "value is a finite number")
        return _bounded(parsed)
    raise UnitError("UNIT_VALUE_INVALID", "value is a number, or a decimal number written as text")


#: Bounds on a source value: past them exact arithmetic and the rounding context stop being cheap and exact. A
#: float's own range sits inside them, so only a decimal string can cross them.
MAX_SOURCE_DIGITS = 34
MAX_SOURCE_EXPONENT = 308


def _bounded(parsed: Decimal) -> Decimal:
    digits = parsed.as_tuple()
    if len(digits.digits) > MAX_SOURCE_DIGITS or abs(parsed.adjusted()) > MAX_SOURCE_EXPONENT or abs(
            digits.exponent) > MAX_SOURCE_EXPONENT + MAX_SOURCE_DIGITS:
        raise UnitError("UNIT_VALUE_INVALID", f"value has at most {MAX_SOURCE_DIGITS} digits and a magnitude "
                                              f"between 1e-{MAX_SOURCE_EXPONENT} and 1e{MAX_SOURCE_EXPONENT}")
    return parsed


def _step(value: Decimal) -> Fraction:
    """The step of the source value's last written digit: 1.713 steps by 0.001, 350 by 1, "1.50" by 0.01."""
    return Fraction(10) ** value.as_tuple().exponent


def _round(exact: Fraction, step: Fraction) -> Decimal:
    """`exact` rounded half-even to two digits below the order of `step`, the source's step in the target unit.

    One rule for every conversion: a value cannot be known finer than its source's last digit, and two more digits
    keep a round trip from losing what the source said. It reads the step, not significant digits, so an offset
    (°C to K) keeps the source's precision: 0 °C steps by 1 K and stores 273.15.
    """
    # The order of magnitude from the digits of the step's numerator and denominator, then exact comparisons: no
    # float, which over- or underflows at the bounds a source value may reach.
    magnitude = len(str(step.numerator)) - len(str(step.denominator))
    while step >= Fraction(10) ** (magnitude + 1):
        magnitude += 1
    while step < Fraction(10) ** magnitude:
        magnitude -= 1
    quantum = Decimal(1).scaleb(magnitude - EXTRA_DIGITS)
    with localcontext() as context:
        context.prec = 2 * (MAX_SOURCE_EXPONENT + MAX_SOURCE_DIGITS) + 20
        quotient = Decimal(exact.numerator) / Decimal(exact.denominator)
        return quotient.quantize(quantum, rounding=ROUND_HALF_EVEN).normalize()


def _stored_float(result: Decimal) -> float:
    """`result` as the float a number field stores, refused when it falls outside a float's normal range."""
    stored = float(result)
    if not math.isfinite(stored) or (result != 0 and abs(stored) < sys.float_info.min):
        raise UnitError("UNIT_VALUE_INVALID", "the converted value falls outside the range a number field holds; "
                                              "write it in a unit closer to the field's")
    return stored


@dataclass(frozen=True, slots=True)
class Conversion:
    """One converted value: what the row stores, and the receipt line that says where it came from."""

    stored: int | float
    source: str
    target: Unit
    from_unit: Unit

    @property
    def note(self) -> str:
        return f"stored {_shown(self.stored)} {self.target.symbol} from {self.source} {self.from_unit.symbol}"


def _shown(number: int | float) -> str:
    return format(Decimal(repr(number)) if isinstance(number, float) else Decimal(number), "f")


def convert(value: object, source: Unit, target: Unit, *, integer: bool = False) -> Conversion:
    """`value` in `source` as a number in `target`, rounded once by `_round`.

    The same unit converts nothing and keeps the value exactly as written. Another quantity is refused.
    """
    if source.quantity != target.quantity:
        raise UnitError(
            "UNIT_QUANTITY_MISMATCH",
            f"{source.symbol} measures {source.quantity}, and this field holds {target.quantity} in {target.symbol}",
        )
    written = _source_decimal(value)
    if source.key == target.key:
        result = written
    else:
        exact = (Fraction(written) * source.factor + source.offset - target.offset) / target.factor
        result = _round(exact, _step(written) * source.factor / target.factor)
    if integer:
        if result != result.to_integral_value():
            raise UnitError("UNIT_FRACTION", f"{written} {source.symbol} is {result} {target.symbol}, "
                                             "which is not a whole number, and this field holds whole numbers")
        stored: int | float = int(result)
    else:
        stored = int(result) if result == result.to_integral_value() and abs(result) < 2**53 else _stored_float(result)
    return Conversion(stored, format(written, "f"), target, source)


def is_measured(value: object) -> bool:
    """Whether `value` has the shape of a measured value, `{value, unit}`: a format check, not a reading of it."""
    return isinstance(value, Mapping) and set(value) == {"value", "unit"}


def any_measured(values: object) -> bool:
    """Whether a row's values hold a measured value at the top level: only then does a write read the manifest."""
    return isinstance(values, Mapping) and any(is_measured(value) for value in values.values())


def convert_values(vault_root: Path | None, fields: Mapping[str, object], values: Mapping[str, object],
                   ) -> tuple[dict[str, object], tuple[str, ...]]:
    """`values` with every measured value of a unit-declaring field converted, and the receipt line of each.

    `fields` is the schema's fields by name (`FieldSpec`). A measured value aimed at a field that declares no unit
    is refused, since the stored number would lose its unit; an object field keeps its value as written. A null
    measured value stores null.
    """
    converted: dict[str, object] = dict(values)
    notes: list[str] = []
    for name, value in values.items():
        spec = fields.get(name)
        if not is_measured(value) or spec is None or getattr(spec, "type", None) not in ("number", "integer"):
            continue
        declared = getattr(spec, "unit", None)
        if declared is None:
            raise UnitError("UNIT_NOT_DECLARED", f"field {name} declares no unit, so it takes a bare number; to keep "
                                                 "this value with its unit, add a new field for it with `new_fields`, "
                                                 "which takes the unit from `{value, unit}`, since a field that holds "
                                                 "values never takes a unit")
        target = unit(vault_root, declared)
        if target is None:
            raise UnitError("UNIT_UNKNOWN", f"field {name} declares unit {declared!r}, which the vocabulary no longer holds")
        if value["value"] is None:
            converted[name] = None
            continue
        try:
            result = convert(value["value"], resolve(vault_root, value["unit"]), target,
                             integer=spec.type == "integer")
        except UnitError as error:
            raise UnitError(error.code, f"field {name} holds {target.quantity} in {target.key} ({target.symbol}): "
                                        f"{error.reason}", error.candidates) from None
        converted[name] = result.stored
        if result.from_unit.key != target.key:
            notes.append(f"{name}: {result.note}")
    return converted, tuple(notes)
