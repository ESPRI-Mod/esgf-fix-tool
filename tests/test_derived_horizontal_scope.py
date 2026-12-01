"""Derived products keep ordinary axes despite using a parent grid label."""

import netCDF4
import numpy as np
import pytest

from esgf_fix_tool.apply import apply_plan
from esgf_fix_tool.batch_write import Batch
from esgf_fix_tool.classify import classify
from esgf_fix_tool.cli.catalogues import default_rule_paths
from esgf_fix_tool.fixes.horizontal import icosahedral_grid
from esgf_fix_tool.plan import FixPlan, Step
from esgf_fix_tool.plan_preflight import verify_plan
from esgf_fix_tool.report import Finding, QAReport
from esgf_fix_tool.ruleset import RuleSet


def dataset(label, drs=False):
    brand = f"tavg-p39-{label}-air"
    return (
        f"CMIP7.CMIP.IPSL.MODEL.1pctCO2.r1i1p1f1.glb.mon.ta.{brand}.g245.v20261130"
        if drs
        else f"CMIP7.ATM.ta.{brand}.mon.glb.g245.MODEL.1pctCO2.r1i1p1f1"
    )


@pytest.mark.parametrize("label", ["hy", "hm", "hs", "ht", "hyb", "hxy"])
@pytest.mark.parametrize("drs", [False, True])
def test_horizontal_rename_rules_select_hxy_only(label, drs):
    rules = RuleSet.load(*default_rule_paths())
    for role, short, rid in (("latitude", "lat", "C071"), ("longitude", "lon", "C072")):
        finding = Finding(
            3,
            "[CMIP7] [COORD011] Horizontal grid coordinates",
            f"{role.title()} grid variable '{short}' was identified by standard_name='{role}', but its required variable name is '{role}'.",
            dataset(label, drs),
            "/copy.nc",
        )
        m = rules.match(finding)
        if label == "hxy":
            assert m is not None and m.rule.id == rid
        else:
            assert m is None or m.rule.fix != "rename_horizontal_coordinate"


def fixture(path, grid):
    with netCDF4.Dataset(path, "w") as ds:
        ds.grid_label = grid
        ds.horizontal_label = "hy"
        ds.variable_id = "ta"
        ds.createDimension("time", 2)
        ds.createDimension("plev", 2)
        ds.createDimension("lat", 3)
        ds.createDimension("axis_nbounds", 2)
        lat = ds.createVariable("lat", "f8", ("lat",))
        lat[:] = [-60, 0, 60]
        lat.standard_name = "latitude"
        lat.units = "degrees_north"
        lat.bounds = "lat_bounds"
        ds.createVariable("lat_bounds", "f8", ("lat", "axis_nbounds"))[:] = [
            [-90, -30],
            [-30, 30],
            [30, 90],
        ]
        ds.createVariable("plev", "f8", ("plev",))[:] = [90000, 50000]
        ds.createVariable("time", "f8", ("time",))[:] = [15.5, 45]
        ds["time"].bounds = "time_bounds"
        ds.createVariable("time_bounds", "f8", ("time", "axis_nbounds"))[:] = [
            [0, 31],
            [31, 59],
        ]
        v = ds.createVariable(
            "ta", "f4", ("time", "plev", "lat"), zlib=True, complevel=2
        )
        v[:] = np.arange(12).reshape(2, 2, 3)
        v.units = "K"
        v.standard_name = "air_temperature"
        v.cell_methods = "longitude: time: mean where air"


@pytest.mark.parametrize("grid", ["g243", "g245"])
def test_hy_bounds_and_independent_metadata_remain_applicable(
    tmp_path, monkeypatch, grid
):
    path = tmp_path / "ta.nc"
    fixture(path, grid)
    with netCDF4.Dataset(path) as ds:
        assert not icosahedral_grid(ds)
        science = ds["ta"][:].copy()
        lat = ds["lat"][:].copy()
        plev = ds["plev"][:].copy()
    checks = [
        (
            "[CMIP7] [COORD009] Coordinate bounds naming",
            "'lat' bounds='lat_bounds'; the required name is 'lat_bnds'.",
        ),
        (
            "[CMIP7] [COORD009] Coordinate bounds naming",
            "'time' bounds='time_bounds'; the required name is 'time_bnds'.",
        ),
        (
            "[CF-Conventions] §3.1.2 Temperature units",
            "Variable ta has a temperature related standard_name and it is recommended that the units_metadata attribute is present and has one of the values ['temperature: difference', 'temperature: on_scale', 'temperature: unknown']",
        ),
    ]
    report = QAReport(
        tmp_path / "qa.json",
        {},
        [Finding(3, c, m, dataset("hy"), str(path)) for c, m in checks],
    )
    q = FixPlan.from_classification(
        classify(report, RuleSet.load(*default_rule_paths()))
    )
    assert not any(s.fix == "rename_horizontal_coordinate" for s in q.files[str(path)])
    assert {s.rule for s in q.files[str(path)]} == {"C067", "C075"}

    def refuse(*args):
        raise AssertionError(
            "Bounds and temperature attributes do not require a full rewrite"
        )

    monkeypatch.setattr(Batch, "write", refuse)
    before = path.read_bytes()
    counts = verify_plan(q)
    assert counts["changed_files"] == 1 and counts["unverified_files"] == 0
    assert path.read_bytes() == before
    assert apply_plan(q, tmp_path / "dry", dry_run=True)["changed"] == 1
    assert path.read_bytes() == before
    assert apply_plan(q, tmp_path / "log")["changed"] == 1
    with netCDF4.Dataset(path) as ds:
        assert ds["ta"].dimensions == ("time", "plev", "lat")
        assert ds["lat"].bounds == "lat_bnds" and ds["time"].bounds == "time_bnds"
        assert ds["lat_bnds"].dimensions == ("lat", "bnds")
        assert "axis_nbounds" not in ds.dimensions and "cell" not in ds.dimensions
        assert "latitude" not in ds.variables and "lon" not in ds.variables
        assert (
            ds.grid_label == grid and ds["ta"].units_metadata == "temperature: on_scale"
        )
        np.testing.assert_array_equal(ds["ta"][:], science)
        np.testing.assert_array_equal(ds["lat"][:], lat)
        np.testing.assert_array_equal(ds["plev"][:], plev)
        assert ds["ta"].filters()["complevel"] == 2
    assert apply_plan(q, tmp_path / "again")["changed"] == 0


def test_stale_explicit_polygon_rename_still_refuses_hy(tmp_path):
    p = tmp_path / "ta.nc"
    fixture(p, "g245")
    before = p.read_bytes()
    q = FixPlan(
        "test",
        "qa",
        {str(p): [Step("C071", "rename_horizontal_coordinate", {"role": "latitude"})]},
    )
    with pytest.raises(ValueError, match="require an hxy product"):
        apply_plan(q, tmp_path / "log")
    assert p.read_bytes() == before
