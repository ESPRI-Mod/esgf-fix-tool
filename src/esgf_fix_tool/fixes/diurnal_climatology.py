"""Monthly diurnal climatologies: daily XIOS cycles to one 288-point time axis.

The approved source has one daily record and 24 hourly slots, but XIOS wrote
hourly ticks into the daily time coordinate. Recover dates only from a complete
calendar-year filename range and validate that exact source signature first.
Scientific arrays are streamed by the shared writer, never buffered in preview.
"""

import re
from datetime import timedelta
from pathlib import Path

import cftime
import netCDF4
import numpy as np

from ..data_integrity import _slices
from ..progress import io_progress
from . import fix

SUFFIX = "tclmdc-u-hxy-u"
METHODS = "time: mean within days time: mean over days time: mean over years"
RANGE = re.compile(r"_(\d{12})-(\d{12})\.nc$")
TIME_BOUNDS = {"time_bounds", "time_bnds", "climatology_bnds"}
CLIMATOLOGY_BOUNDS = "climatology_bnds"


def _path(ds):
    return Path(ds._source.filepath() if hasattr(ds, "_source") else ds.filepath())


def _scope(ds):
    suffix = getattr(ds, "branding_suffix", "")
    branded = getattr(ds, "branded_variable", "")
    if suffix != SUFFIX or getattr(ds, "frequency", "") != "1hr":
        raise ValueError("Only tclmdc-u-hxy-u at frequency 1hr is approved")
    if branded and branded != f"{ds.variable_id}_{SUFFIX}":
        raise ValueError("Conflicting branded_variable for diurnal climatology")


def _numeric(variable):
    a = np.ma.asarray(variable[:], dtype="f8")
    if np.ma.getmaskarray(a).any() or not np.isfinite(a).all():
        raise ValueError(f"Missing/non-finite climatology coordinate {variable.name}")
    return np.asarray(a)


def _dates(ds, path=None):
    """Recover whole calendar years from the unchanged file's endpoint dates."""
    match = RANGE.search(Path(path or _path(ds)).name)
    if match is None:
        raise ValueError("Diurnal climatology requires YYYYMMDDhhmm filename dates")
    t = ds["time"]
    units, calendar = t.units, getattr(t, "calendar", "standard")
    if not units.startswith("days since "):
        raise ValueError(
            "The reviewed daily-cycle XIOS signature requires days since a valid origin"
        )
    first, last = [
        cftime.datetime.strptime(s, "%Y%m%d%H%M", calendar=calendar)
        for s in match.groups()
    ]
    if (
        (first.month, first.day, first.hour, first.minute) != (1, 1, 0, 30)
        or last.month != 12
        or last.hour != 23
        or last.minute != 30
        or last.year < first.year
    ):
        raise ValueError(
            "Expected complete January-to-December hourly-midpoint filename range"
        )
    start = cftime.datetime(first.year, 1, 1, calendar=calendar)
    stop = cftime.datetime(last.year + 1, 1, 1, calendar=calendar)
    if last + timedelta(minutes=30) != stop:
        raise ValueError("Filename does not end on the last day of the calendar year")
    dates = [start + timedelta(days=i) for i in range((stop - start).days)]

    # A representative mid-month date retains the month/hour interpretation.
    # The climatological envelope spans the first and last contributing slots;
    # its arithmetic midpoint is not a representative date for even year counts.
    year = (first.year + last.year) // 2
    times, bounds, months = [], [], []
    for month in range(1, 13):
        indices = np.array([i for i, d in enumerate(dates) if d.month == month])
        months.append(indices)
        lo, hi = dates[int(indices[0])], dates[int(indices[-1])]
        for hour in range(24):
            representative = cftime.datetime(
                year, month, 15, hour, 30, calendar=calendar
            )
            times.append(float(cftime.date2num(representative, units, calendar)))
            bounds.append(
                cftime.date2num(
                    [lo + timedelta(hours=hour), hi + timedelta(hours=hour + 1)],
                    units,
                    calendar,
                )
            )
    return dates, months, np.asarray(times), np.asarray(bounds)


def _method(text):
    # Retain the observed complete spatial clause; do not guess other statistics.
    pattern = (
        r"(?P<area>area:\s*mean(?:\s+where\s+air)?\s+)?"
        r"time:\s*mean\s+within\s+days\s+time:\s*mean\s+over\s+days"
        r"(?:\s+time:\s*mean\s+over\s+years)?"
    )
    match = re.fullmatch(pattern, text.strip())
    if match is None:
        raise ValueError(f"Unreviewed diurnal climatology cell_methods: {text!r}")
    return (re.sub(r"\s+", " ", match["area"]) if match["area"] else "") + METHODS


def _validate_reduced(ds, times, pairs, *, allow_legacy=False):
    if "time3" in ds.variables or "time3" in ds.dimensions:
        raise ValueError("Reduced diurnal climatology still contains time3")
    t = ds["time"]
    ref = getattr(t, "climatology", "")
    names = TIME_BOUNDS if allow_legacy else {CLIMATOLOGY_BOUNDS}
    if (
        t.dimensions != ("time",)
        or t.shape != (288,)
        or ref not in names
        or "bounds" in t.ncattrs()
        or ref not in ds.variables
    ):
        raise ValueError(
            "Expected one 288-point time axis linked to climatology_bnds by climatology"
        )
    b = ds[ref]
    if b.dimensions != ("time", "bnds") or b.dtype != np.dtype("f8"):
        raise ValueError("Expected double climatology bounds (time,bnds)")
    if not np.allclose(_numeric(t), times, rtol=0, atol=1e-8) or not np.allclose(
        _numeric(b), pairs, rtol=0, atol=1e-8
    ):
        raise ValueError(
            "Existing diurnal climatology dates differ from the approved representation"
        )


def verify(source, output):
    """The grouped writer separately verifies all averaged and preserved arrays."""
    with netCDF4.Dataset(output) as ds:
        _scope(ds)
        _, _, times, pairs = _dates(ds, source)
        _validate_reduced(ds, times, pairs)
        if getattr(ds["time"], "long_name", "") != "Diurnal Mean":
            raise ValueError("Diurnal time long_name must be Diurnal Mean")
        for v in ds.variables.values():
            if (
                "time" in v.dimensions
                and v.name not in ("time", CLIMATOLOGY_BOUNDS)
                and getattr(v, "cell_methods", "")
                != _method(getattr(v, "cell_methods", ""))
            ):
                raise ValueError(f"Incorrect diurnal climatology methods on {v.name}")


@fix("rebuild_diurnal_climatology", verify_data=True, verify_final=verify)
def rebuild_diurnal_climatology(ds):
    """Prepare metadata and one bounded-memory numerical reduction per file."""
    _scope(ds)
    if getattr(ds, "_diurnal_climatology", None) is not None:
        return False  # Several QA diagnostics can select this same preparation.
    dates, months, times, pairs = _dates(ds)
    t = ds["time"]
    if t.dimensions != ("time",) or t.dtype != np.dtype("f8"):
        raise ValueError("Expected unpacked double time(time)")
    fields, edits = [], []
    reduced = "time3" not in ds.dimensions and t.shape == (288,)
    if reduced:
        _validate_reduced(ds, times, pairs, allow_legacy=True)
    else:
        # Confirm both the 24 hourly bins and the erroneous yearly-reset axis.
        h = ds.variables.get("time3")
        if (
            h is None
            or h.dimensions != ("time3",)
            or h.shape != (24,)
            or any(a in h.ncattrs() for a in ("scale_factor", "add_offset"))
            or not np.allclose(_numeric(h), np.arange(24) + 0.5, rtol=0, atol=1e-8)
            or t.shape != (len(dates),)
        ):
            raise ValueError(
                "Expected daily records and time3=24 hourly centers 0.5..23.5"
            )
        units, calendar = t.units, getattr(t, "calendar", "standard")
        source_times = _numeric(t)
        broken = np.array(
            [
                float(
                    cftime.date2num(
                        cftime.datetime(d.year, 1, 1, calendar=calendar),
                        units,
                        calendar,
                    )
                )
                + ((d - cftime.datetime(d.year, 1, 1, calendar=calendar)).days + 0.5)
                / 24
                for d in dates
            ]
        )
        # The reviewed XIOS bug encodes a day count as hourly ticks; all records
        # must follow that signature. No arbitrary replacement of invalid times.
        if not np.allclose(source_times, broken, rtol=0, atol=1e-6):
            raise ValueError(
                "Source time does not match the reviewed daily-cycle XIOS signature"
            )
        ref = getattr(t, "climatology", "") or getattr(t, "bounds", "")
        if ref not in TIME_BOUNDS or ref not in ds.variables:
            raise ValueError("Missing reviewed source time bounds")
        b = ds[ref]
        if (
            b.shape != (len(dates), 2)
            or b.dimensions[0] != "time"
            or b.dtype != np.dtype("f8")
            or not np.allclose(
                _numeric(b),
                np.column_stack((broken - 1 / 48, broken + 1 / 48)),
                rtol=0,
                atol=1e-6,
            )
        ):
            raise ValueError(
                "Source time bounds do not match the reviewed hourly-tick signature"
            )

    # Validate every affected field before changing even the private metadata.
    for name, v in ds.variables.items():
        if "time" not in v.dimensions and "time3" not in v.dimensions:
            continue
        if name in ("time", "time3", *TIME_BOUNDS):
            continue
        expected = (
            ("time", "lat", "lon") if reduced else ("time", "time3", "lat", "lon")
        )
        if (
            v.dimensions != expected
            or v.dtype.kind != "f"
            or any(
                a in v.ncattrs() for a in ("scale_factor", "add_offset", "_Unsigned")
            )
        ):
            raise ValueError(
                f"Unreviewed daily-cycle field dimensions/dtype/packing: {name}"
            )
        methods = _method(getattr(v, "cell_methods", ""))
        edits.append((v, methods))
        fields.append(name)
    if getattr(ds, "variable_id", "") not in fields:
        raise ValueError("Main variable is not a reviewed diurnal-cycle field")
    if any(a in t.ncattrs() for a in ("scale_factor", "add_offset")):
        raise ValueError("Packed time coordinates are not approved")

    changed = False
    ref = getattr(t, "climatology", "") or getattr(t, "bounds", "")
    if ref != CLIMATOLOGY_BOUNDS:
        if CLIMATOLOGY_BOUNDS in ds.variables:
            raise ValueError("Conflicting climatology_bnds variable")
        # Already reduced files only need this identifier/reference edit. Their
        # dates, intervals and scientific values are not averaged a second time.
        ds.renameVariable(ref, CLIMATOLOGY_BOUNDS)
        from .coordinates import _replace_references

        _replace_references(ds, ref, CLIMATOLOGY_BOUNDS)
        changed = True
    if any(n in ds.variables for n in TIME_BOUNDS - {CLIMATOLOGY_BOUNDS}):
        raise ValueError("Unexpected extra temporal bounds variable")
    if getattr(t, "climatology", "") != CLIMATOLOGY_BOUNDS:
        t.setncattr("climatology", CLIMATOLOGY_BOUNDS)
        changed = True
    if "bounds" in t.ncattrs():
        t.delncattr("bounds")
        changed = True
    if not reduced:
        ds.deleteVariable("time3")
        object.__setattr__(
            ds,
            "_diurnal_climatology",
            dict(months=months, time=times, bounds=pairs, fields=fields),
        )
        changed = True
    for attr, value in (
        ("long_name", "Diurnal Mean"),
        ("axis", "T"),
        ("standard_name", "time"),
    ):
        if getattr(t, attr, "") != value:
            t.setncattr(attr, value)
            changed = True
    for v, methods in edits:
        if getattr(v, "cell_methods", "") != methods:
            v.setncattr("cell_methods", methods)
            changed = True
        if "coordinates" in v.ncattrs():
            old = v.getncattr("coordinates")
            new = " ".join(n for n in old.split() if n not in ("time", "time3"))
            if new != old:
                if new:
                    v.setncattr("coordinates", new)
                else:
                    v.delncattr("coordinates")
                changed = True
    return changed


def configure(batch, preview):
    state = getattr(preview, "_diurnal_climatology", None)
    batch.diurnal_climatology = state
    batch.diurnal_fields = set()
    if state is None:
        return
    if batch.climatology is not None:
        raise ValueError("Cannot combine monthly and diurnal climatological reductions")
    origin, _, unlimited = batch.dimensions["time"]
    batch.dimensions["time"] = (origin, 288, unlimited)
    batch.dimensions.pop("time3")
    batch.dimensions.setdefault("bnds", (None, 2, False))
    for name, spec in batch.variables.items():
        if name in ("time", CLIMATOLOGY_BOUNDS):
            spec.data = state["time" if name == "time" else "bounds"].astype(spec.dtype)
            if name == CLIMATOLOGY_BOUNDS:
                spec.dimensions = ("time", "bnds")
        elif name in state["fields"]:
            if (
                spec.data is not None
                or spec.origin is None
                or spec.reverse_dims
                or spec.cyclic_shifts
            ):
                raise ValueError(
                    f"Cannot combine diurnal averaging with another data edit on {name}"
                )
            if spec.dimensions != ("time", "time3", "lat", "lon"):
                raise ValueError(f"Conflicting diurnal field layout: {name}")
            spec.dimensions = ("time", "lat", "lon")
            spec.order = (0, 2, 3)
            batch.diurnal_fields.add(name)
        if isinstance(spec.chunks, list) and "time" in spec.dimensions:
            # Keep the original spatial chunks/compression, clipping time chunks
            # when a fixed-size output dimension is shorter than the source.
            spec.chunks = list(spec.chunks)
            spec.chunks[0] = min(spec.chunks[0], 288)


def averages(source, spec, state):
    """Equal weight for every valid daily sample, independently per hourly bin."""
    source.set_auto_maskandscale(True)
    for month, days in enumerate(state["months"]):
        io_progress(
            "Climatologie diurne mensuelle",
            spec.name,
            month,
            12,
            np.dtype(spec.dtype).itemsize,
        )
        # Read all 24 hours of one day together, avoiding 24 small reads per day.
        for tile in _slices(source.shape[2:], 8, budget=1024 * 1024 // 24):
            shape = (24, *(s.stop - s.start for s in tile))
            sums = np.zeros(shape, dtype="f8")
            counts = np.zeros(shape, dtype="i4")
            for day in days:
                values = np.ma.asarray(
                    source[(int(day), slice(None), *tile)], dtype="f8"
                )
                valid = ~np.ma.getmaskarray(values) & np.isfinite(values.filled(np.nan))
                sums += np.where(valid, values.filled(0), 0)
                counts += valid
            missing = (
                spec.fill
                if spec.fill is not False
                else spec.attrs.get("missing_value", (np.nan, None))[0]
            )
            result = np.full(shape, missing, dtype=spec.dtype)
            np.divide(sums, counts, out=result, where=counts > 0, casting="unsafe")
            yield (slice(month * 24, (month + 1) * 24), *tile), result
    io_progress(
        "Climatologie diurne mensuelle",
        spec.name,
        12,
        12,
        np.dtype(spec.dtype).itemsize,
    )
