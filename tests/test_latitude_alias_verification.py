"""Latitude reversal composes with renamed/promoted coordinates and bounds."""

import json

import netCDF4
import numpy as np
import pytest
from test_latitude_order import make

from esgf_fix_tool.apply import apply_plan
from esgf_fix_tool.batch_write import Batch
from esgf_fix_tool.cli.catalogues import default_rule_paths
from esgf_fix_tool.fixes.latitude_order import _verify
from esgf_fix_tool.plan import FixPlan, Step
from esgf_fix_tool.report import Finding
from esgf_fix_tool.ruleset import RuleSet


@pytest.mark.parametrize("name", ["areacellr", "rivi", "rivo"])
@pytest.mark.parametrize("bounds", ["bounds_lat", "lat_bounds"])
@pytest.mark.parametrize("dtype", ["f4", "f8"])
@pytest.mark.parametrize("reverse_first", [False, True])
def test_reverse_rename_precision_and_endpoint_dimension(
    tmp_path, monkeypatch, name, bounds, dtype, reverse_first
):
    p = tmp_path / "river.nc"
    original = make(
        p,
        name,
        "NETCDF4",
        True,
        coordinate_dtype=dtype,
        bounds_name=bounds,
        bounds_dim="nvertex",
    )
    steps = [
        Step(
            "C067",
            "rename_bounds_variable",
            {"coordinate": "lat", "source": bounds, "target": "lat_bnds"},
        ),
        Step("C068", "normalize_bounds_dimension", {}),
        Step("C117", "promote_coordinate_to_double", {"var": "lat"}),
        Step("C117", "promote_coordinate_to_double", {"var": "lat_bnds"}),
    ]
    flip = Step("C118", "reverse_reviewed_latitude", {})
    steps.insert(0 if reverse_first else len(steps), flip)
    q = FixPlan("t", "qa", {str(p): steps})
    writes = []
    writer = Batch.write

    def record(batch, out):
        writes.append(out)
        return writer(batch, out)

    monkeypatch.setattr(Batch, "write", record)
    before = p.read_bytes()
    assert apply_plan(q, tmp_path / "dry", dry_run=True)["changed"] == 1
    assert p.read_bytes() == before
    assert apply_plan(q, tmp_path / "log")["changed"] == 1
    assert len(writes) == 1
    with netCDF4.Dataset(p) as ds:
        ds.set_auto_maskandscale(False)
        assert ds["lat"].bounds == "lat_bnds" and ds["lat_bnds"].dimensions == (
            "lat",
            "bnds",
        )
        assert ds["lat"].dtype == np.dtype("f8") and ds["lat_bnds"].dtype == np.dtype(
            "f8"
        )
        assert bounds not in ds.variables and "nvertex" not in ds.dimensions
        for old, (dims, values, filters, chunks, old_dtype) in original.items():
            new = "lat_bnds" if old == bounds else old
            expected = (
                np.flip(values, axis=dims.index("lat")) if "lat" in dims else values
            )
            if old == bounds:
                expected = np.sort(expected, axis=1)
            if old in ("lat", bounds):
                expected = expected.astype("f8")
            np.testing.assert_array_equal(ds[new][:], expected)
            assert ds[new].filters() == filters
            if old not in ("lat", bounds):
                assert ds[new].dtype == old_dtype
    after = p.read_bytes()
    assert apply_plan(q, tmp_path / "again")["changed"] == 0
    assert p.read_bytes() == after and len(writes) == 1
    assert json.loads((tmp_path / "log").read_text())["rewrite_count"] == 1


@pytest.mark.parametrize("name", ["areacellr", "rivi", "rivo"])
@pytest.mark.parametrize("bound", ["bounds_lat", "lat_bounds", "lat_bnds"])
@pytest.mark.parametrize(
    "phrase",
    [
        "contains bounds pairs that are not strictly increasing",
        "is not strictly increasing between successive cells",
    ],
)
@pytest.mark.parametrize("drs", [False, True])
def test_bounds_order_diagnostic_selects_existing_rule(name, bound, phrase, drs):
    brand = "ti-u-hxy-u" if name == "areacellr" else "tavg-u-hxy-lnd"
    freq = "fx" if name == "areacellr" else "day"
    dataset = (
        f"CMIP7.CMIP.IPSL.MODEL.1pctCO2.r1i1p1f1.glb.{freq}.{name}.{brand}.g131.v20261130"
        if drs
        else f"CMIP7.SRF.{name}.{brand}.{freq}.glb.g131.MODEL.1pctCO2.r1i1p1f1"
    )
    finding = Finding(
        3,
        "[CMIP7] [COORD008] Coordinate bounds",
        f"Bounds variable '{bound}' {phrase}, consistently with the prescribed stored_direction.",
        dataset,
        "/copy.nc",
    )
    rules = RuleSet.load(*default_rule_paths())
    m = rules.match(finding)
    assert m.rule.id == "C118" and m.rule.fix == "reverse_reviewed_latitude"
    other = Finding(
        3, finding.check, finding.message, dataset.replace("g131", "g112"), finding.path
    )
    m = rules.match(other)
    assert m is None or m.rule.fix != "reverse_reviewed_latitude"


def test_alias_aware_verifier_still_rejects_changed_bound_values(tmp_path):
    import shutil

    source = tmp_path / "source.nc"
    make(source, "rivi", "NETCDF4", True, bounds_name="bounds_lat")
    output = tmp_path / "output.nc"
    shutil.copy2(source, output)
    q = FixPlan(
        "t",
        "qa",
        {
            str(output): [
                Step(
                    "C067",
                    "rename_bounds_variable",
                    {"coordinate": "lat", "source": "bounds_lat", "target": "lat_bnds"},
                ),
                Step("C118", "reverse_reviewed_latitude", {}),
            ]
        },
    )
    apply_plan(q, tmp_path / "log")
    _verify(source, output)
    with netCDF4.Dataset(output, "a") as ds:
        ds["lat_bnds"][0, 0] -= 0.01
    with pytest.raises(
        ValueError, match="Unexpected geographic coordinate/bounds changes"
    ):
        _verify(source, output)
