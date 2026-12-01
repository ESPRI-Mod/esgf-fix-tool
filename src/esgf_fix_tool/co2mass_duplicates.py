"""Keep the approved g243 co2mass series instead of its identical g245 copy."""

import json
from datetime import UTC, datetime
from pathlib import Path

import netCDF4
import numpy as np

from . import __version__
from .deduplicate import IDENTITY, _same_calendar, _signature, _time_steps

BRAND = "co2mass_tavg-u-hm-u"


def _fields(root, path):
    """Only flat ATM products with the exact same filename identity and period."""
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        return None
    if not (parts[:1] == ("ATM",) or parts[:2] == ("CMIP7", "ATM")):
        return None
    fields = path.stem.split("_")
    if (path.suffix != ".nc" or len(fields) != 9
            or fields[:5] != ["co2mass", "tavg-u-hm-u", "mon", "glb", "g245"]):
        return None
    return fields


def _identity(path, root, grid):
    if path.is_symlink() or path.resolve() != path or not path.is_file() or not path.is_relative_to(root):
        raise ValueError("Expected a regular co2mass file inside the simulation; both copies retained")
    with netCDF4.Dataset(path) as ds:
        identity = {attr: getattr(ds, attr, "") for attr in IDENTITY}
        if (not all(identity.values()) or identity["branded_variable"] != BRAND
                or identity["grid_label"] != grid or identity["frequency"] != "mon"
                or identity["region"] != "glb" or getattr(ds, "horizontal_label", "") != "hm"
                or getattr(ds, "variable_id", "") != "co2mass" or "co2mass" not in ds.variables
                or ds["co2mass"].dimensions != ("time",) or not ds["co2mass"].size):
            raise ValueError("Unexpected co2mass identity/geometry; both copies retained")
        prefix = "_".join((BRAND, *(str(identity[a]) for a in
                          ("frequency", "region", "grid_label", "source_id", "experiment_id", "variant_label"))))
        if not path.stem.startswith(prefix + "_"):
            raise ValueError("co2mass metadata and filename disagree; both copies retained")
    return identity


def validate_pair(root, discard, keep):
    """Require exact decoded scientific equality, matching masks and ordered times."""
    root, discard, keep = Path(root).resolve(), Path(discard), Path(keep)
    fields = _fields(root, discard)
    if fields is None or keep.stem.split("_")[4] not in ("g243", "g010"):
        raise ValueError("Unapproved co2mass grid pair; both copies retained")
    fields[4] = keep.stem.split("_")[4]
    if keep != discard.with_name("_".join(fields) + ".nc"):
        raise ValueError("co2mass filename identity/period differs; both copies retained")
    signatures = {p: _signature(p) for p in (discard, keep)}
    a = _identity(discard, root, "g245")
    b = _identity(keep, root, keep.stem.split("_")[4])
    if any(a[k] != b[k] for k in IDENTITY if k != "grid_label"):
        raise ValueError("co2mass product identities differ; both copies retained")
    with netCDF4.Dataset(discard) as src, netCDF4.Dataset(keep) as dst:
        tv, units, calendar = _time_steps(src)
        other, other_units, other_calendar = _time_steps(dst)
        if (units != other_units or not np.array_equal(tv, other)
                or not _same_calendar(calendar, other_calendar, tv, units)):
            raise ValueError("co2mass ordered time axes differ; both copies retained")
        x, y = src["co2mass"], dst["co2mass"]
        if (x.shape != y.shape or not getattr(x, "units", "")
                or x.units != getattr(y, "units", "")):
            raise ValueError("co2mass shapes or scientific units differ; both copies retained")
        # Compare bounded slices, including masks. Different fill encodings are
        # acceptable only where both files mark the sample as missing.
        for start in range(0, len(tv), 65536):
            left = np.ma.asarray(x[start:start + 65536])
            right = np.ma.asarray(y[start:start + 65536])
            mask = np.ma.getmaskarray(left)
            if (not np.array_equal(mask, np.ma.getmaskarray(right))
                    or not np.array_equal(left.data[~mask], right.data[~mask], equal_nan=True)):
                raise ValueError("co2mass scientific values or masks differ; both copies retained")
        # Resolve each time-bounds alias independently (C067 may have renamed
        # only the kept copy), but never discard a different temporal interval.
        bounds = [getattr(ds["time"], "bounds", "") for ds in (src, dst)]
        if bool(bounds[0]) != bool(bounds[1]):
            raise ValueError("co2mass time-bounds coverage differs; both copies retained")
        if bounds[0]:
            if any(name not in ds.variables for ds, name in zip((src, dst), bounds)):
                raise ValueError("co2mass time bounds are missing; both copies retained")
            left, right = (np.ma.asarray(ds[name][:]) for ds, name in zip((src, dst), bounds))
            if (not np.array_equal(np.ma.getmaskarray(left), np.ma.getmaskarray(right))
                    or not np.array_equal(left.compressed(), right.compressed(), equal_nan=True)):
                raise ValueError("co2mass time bounds differ; both copies retained")
    if {p: _signature(p) for p in signatures} != signatures:
        raise ValueError("A co2mass file changed during inspection; both copies retained")
    return signatures


def preferred_copy(root, discard):
    """Find g243, or its already-renamed g010 output, without inventing a peer."""
    root, discard = Path(root).resolve(), Path(discard)
    fields = _fields(root, discard)
    if fields is None:
        return None
    candidates = []
    for grid in ("g243", "g010"):
        fields[4] = grid
        path = discard.with_name("_".join(fields) + ".nc")
        if path.exists() or path.is_symlink():
            candidates.append(path)
    if not candidates:
        return None
    if len(candidates) != 1:
        raise ValueError("Ambiguous g243/g010 co2mass keeper; both copies retained")
    keep = candidates[0]
    if discard.exists() or discard.is_symlink():
        validate_pair(root, discard, keep)
    else:
        # Replay must not redirect the discarded file's corrections to the peer.
        _identity(keep, root, keep.stem.split("_")[4])
    return keep


def cleanup(root, log, *, dry_run, only_under, blocked, emit):
    """Revalidate after all workers close; unlink g245 only, never modify the keeper."""
    counts = {}
    for discard in sorted(root.rglob("co2mass_tavg-u-hm-u_mon_glb_g245_*.nc")):
        if _fields(root, discard) is None:
            continue
        for key in ("deleted", "would_delete", "missing_keeper", "failed"):
            counts.setdefault("co2mass_" + key, 0)
        entry = dict(time=datetime.now(UTC).isoformat(), operation="co2mass-grid-deduplication",
                     discard=str(discard), keep=[], dry_run=dry_run, tool_version=__version__)
        try:
            keep = preferred_copy(root, discard)
            if keep is None:
                status = "missing_keeper"
            else:
                entry["keep"] = [str(keep)]
                if any(p.resolve() in blocked for p in (discard, keep)):
                    raise ValueError("A planned co2mass correction failed; both copies retained")
                signatures = validate_pair(root, discard, keep)
                entry["status"] = "validated"
                log.write(json.dumps(entry) + "\n")
                log.flush()
                if {p: _signature(p) for p in signatures} != signatures:
                    raise ValueError("A co2mass file changed before deletion; both copies retained")
                if dry_run:
                    status = "would_delete"
                else:
                    if not discard.resolve().is_relative_to(only_under):
                        raise ValueError("co2mass deletion is outside --only-under")
                    discard.unlink()
                    status = "deleted"
        except Exception as exc:  # noqa: BLE001 -- retain this pair and continue other cleanup
            status = "failed"
            entry["error"] = str(exc)
        entry["status"] = status
        log.write(json.dumps(entry) + "\n")
        log.flush()
        counts["co2mass_" + status] += 1
        emit(f"{status}: {discard.name} [co2mass g245] — keep: g243/g010" +
             (f" — {entry['error']}" if "error" in entry else ""))
    return counts
