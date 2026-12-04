"""Rename already reduced diurnal bounds without rewriting or recomputing any data."""

import json

import netCDF4
import numpy as np
import pytest

from esgf_fix_tool.apply import apply_plan
from esgf_fix_tool.batch_write import Batch
from esgf_fix_tool.classify import classify
from esgf_fix_tool.cli.catalogues import default_rule_paths
from esgf_fix_tool.fixes.diurnal_climatology import METHODS, _dates
from esgf_fix_tool.plan import FixPlan
from esgf_fix_tool.report import Finding, QAReport
from esgf_fix_tool.ruleset import RuleSet

PRODUCTS = ["rlut", "rlutcs", "rsdt", "rsut", "rsutcs"]


def reduced(path, var, fmt="NETCDF4", alias="time_bnds"):
    with netCDF4.Dataset(path, "w", format=fmt) as ds:
        ds.setncatts(dict(variable_id=var, branded_variable=f"{var}_tclmdc-u-hxy-u",
                         branding_suffix="tclmdc-u-hxy-u", temporal_label="tclmdc", frequency="1hr"))
        ds.createDimension("time", None)
        ds.createDimension("lat", 2)
        ds.createDimension("lon", 3)
        ds.createDimension("bnds", 2)
        t = ds.createVariable("time", "f8", ("time",))
        t.setncatts(dict(units="days since 1979-01-01", calendar="proleptic_gregorian",
                        long_name="Diurnal Mean", axis="T", standard_name="time", climatology=alias))
        _, _, times, pairs = _dates(ds)
        times[0] += 1e-10  # Retain exact supplied values, not just recomputed equivalents.
        pairs[0, 0] += 1e-10
        t[:] = times
        ds.createVariable(alias, "f8", ("time", "bnds"))[:] = pairs
        options = dict(zlib=True, complevel=2) if fmt.startswith("NETCDF4") else {}
        for name in (var, "support"):
            v = ds.createVariable(name, "f4", ("time", "lat", "lon"), fill_value=1e20, **options)
            data = np.arange(288 * 6, dtype="f4").reshape(288, 2, 3)
            data[0, 0, 0] = 1e20
            data[1, 0, 0] = np.nan
            v[:] = data
            v.cell_methods = "area: mean " + METHODS
        ds.createVariable("lat", "f8", ("lat",))[:] = [-45, 45]
        ds.createVariable("lon", "f8", ("lon",))[:] = [60, 180, 300]
    return snapshot(path)


def snapshot(path):
    with netCDF4.Dataset(path) as ds:
        ds.set_auto_maskandscale(False)
        return {name: (v[:].tobytes(), v.dimensions, v.dtype, v.filters(), v.chunking()) for name, v in ds.variables.items()}


def plan(path, var, alias="time_bnds", drs=False):
    dataset = (f"CMIP7.CMIP.IPSL.MODEL.amip.r1i1p1f1.glb.1hr.{var}.tclmdc-u-hxy-u.g111.v20261204" if drs else
               f"CMIP7.ATM.{var}.tclmdc-u-hxy-u.1hr.glb.g111.MODEL.amip.r1i1p1f1")
    f = Finding(2, "[CMIP7] [COORD009] Coordinate bounds naming recommendations",
                f"'time' climatology='{alias}'; the configured recommended climatology bounds name is 'climatology_bnds'.", dataset, str(path))
    result = classify(QAReport(None, {}, [f]), RuleSet.load(*default_rule_paths()))
    assert result.items[0].match.rule.id == "C066"
    return FixPlan.from_classification(result)


@pytest.mark.parametrize("var", PRODUCTS)
@pytest.mark.parametrize("fmt", ["NETCDF4", "NETCDF4_CLASSIC", "NETCDF3_64BIT_OFFSET"])
@pytest.mark.parametrize("alias", ["time_bnds", "time_bounds"])
def test_renaming_only_preserves_every_raw_array(tmp_path, monkeypatch, var, fmt, alias):
    path = tmp_path / f"{var}_tclmdc-u-hxy-u_1hr_glb_g111_MODEL_amip_r1i1p1f1_197901010030-198312312330.nc"
    before = reduced(path, var, fmt, alias)
    q = plan(path, var, alias)
    original, inode = path.read_bytes(), path.stat().st_ino

    def no_rewrite(*args):
        raise AssertionError("Existing climatology data must not be rewritten or averaged again")

    monkeypatch.setattr(Batch, "write", no_rewrite)
    assert apply_plan(q, tmp_path / "dry", dry_run=True)["changed"] == 1
    assert path.read_bytes() == original
    assert apply_plan(q, tmp_path / "log")["changed"] == 1
    assert path.stat().st_ino == inode
    after = snapshot(path)
    assert set(after) == (set(before) - {alias}) | {"climatology_bnds"}
    for name, values in before.items():
        assert after["climatology_bnds" if name == alias else name] == values
    with netCDF4.Dataset(path) as ds:
        assert ds["time"].climatology == "climatology_bnds" and "bounds" not in ds["time"].ncattrs()
    assert json.loads((tmp_path / "log").read_text())["rewrite_count"] == 0
    final = path.read_bytes()
    assert apply_plan(q, tmp_path / "again")["changed"] == 0 and path.read_bytes() == final


def test_five_products_and_nine_periods_can_be_migrated_together(tmp_path):
    files, originals = {}, {}
    for var in PRODUCTS:
        for i in range(9):
            first = 1979 + i * 5
            path = tmp_path / f"{var}_tclmdc-u-hxy-u_1hr_glb_g111_MODEL_amip_r1i1p1f1_{first}01010030-{first + 4}12312330.nc"
            originals[path] = reduced(path, var)
            files.update(plan(path, var, drs=True).files)
    assert len(files) == 45
    q = FixPlan("test", "qa", files)
    assert apply_plan(q, tmp_path / "log", workers=4)["changed"] == 45
    for path, before in originals.items():
        after = snapshot(path)
        for name, values in before.items():
            assert after["climatology_bnds" if name == "time_bnds" else name] == values
    assert all(row["rewrite_count"] == 0 for row in map(json.loads, (tmp_path / "log").read_text().splitlines()))


def test_bounds_name_collision_keeps_the_source_unchanged(tmp_path):
    path = tmp_path / "rlut_tclmdc-u-hxy-u_1hr_glb_g111_MODEL_amip_r1i1p1f1_197901010030-198312312330.nc"
    reduced(path, "rlut")
    with netCDF4.Dataset(path, "a") as ds:
        ds.createVariable("climatology_bnds", "f8", ("time", "bnds"))[:] = ds["time_bnds"][:]
    before = path.read_bytes()
    with pytest.raises(ValueError, match="Conflicting climatology_bnds"):
        apply_plan(plan(path, "rlut"), tmp_path / "log")
    assert path.read_bytes() == before
