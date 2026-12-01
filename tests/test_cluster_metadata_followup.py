"""Existing metadata recipes cover the latest CM7 report without science edits."""

import netCDF4
import numpy as np
import pytest

from esgf_fix_tool.apply import apply_plan
from esgf_fix_tool.batch_write import Batch
from esgf_fix_tool.cli.catalogues import default_rule_paths
from esgf_fix_tool.plan import FixPlan, Step
from esgf_fix_tool.report import Finding
from esgf_fix_tool.ruleset import RuleSet


def match(check, message, var="rivi"):
    ds = f"CMIP7.SRF.{var}.tavg-u-hxy-lnd.day.glb.g131.IPSL-CM7A.1pctCO2.r1i1p1f1"
    return RuleSet.load(*default_rule_paths()).match(
        Finding(2, check, message, ds, "/copy.nc")
    )


@pytest.mark.parametrize(
    "var,value",
    [
        ("rivi", "water_flux_to_downstream"),
        ("rivo", "water_flux_from_upstream"),
        (
            "areacellr",
            "Cell areas for any grid used to report river model variables (may be the same as for atmospheric variables). These cell areas should be defined to enable exact calculation of area integrals (e.g., of vertical fluxes of energy at the surface and top of the atmosphere).",
        ),
    ],
)
def test_missing_comment_uses_cv_even_without_matching_description(
    tmp_path, monkeypatch, var, value
):
    c = f"[CMIP7] [ATTR004] Variable '{var}' attribute 'comment' registry expected-term check"
    message = f"No variable '{var}' attribute 'comment' is defined, so none of the registered values {[value]!r} is included."
    m = match(c, message, var)
    assert m.rule.id == "C002c"
    p = tmp_path / "data.nc"
    with netCDF4.Dataset(p, "w") as ds:
        ds.createDimension("x", 2)
        v = ds.createVariable(var, "f4", ("x",), zlib=True, complevel=2)
        v[:] = [1, 2]
        v.description = "Keep this original scientific description"

    def refuse(*args):
        raise AssertionError("Comment addition must be in place")

    monkeypatch.setattr(Batch, "write", refuse)
    q = FixPlan(
        "t",
        "r",
        {str(p): [Step(m.rule.id, m.rule.fix, m.rule.resolve_params(m.groups))]},
    )
    assert apply_plan(q, tmp_path / "log")["changed"] == 1
    with netCDF4.Dataset(p) as ds:
        assert (
            ds[var].comment == value
            and ds[var].description == "Keep this original scientific description"
        )
        np.testing.assert_array_equal(ds[var][:], [1, 2])
        assert ds[var].filters()["complevel"] == 2
    assert apply_plan(q, tmp_path / "again")["changed"] == 0
    with netCDF4.Dataset(p, "a") as ds:
        ds[var].comment = "A newer nonempty comment"
    assert apply_plan(q, tmp_path / "stale")["changed"] == 0


@pytest.mark.parametrize(
    "values", ["['first', 'second']", "[]", "['{A}']", "__import__('os').getcwd()"]
)
def test_ambiguous_comments_refused_without_changes(tmp_path, values):
    p = tmp_path / "data.nc"
    with netCDF4.Dataset(p, "w") as ds:
        ds.createVariable("rivi", "f4")[...] = 1
    before = p.read_bytes()
    q = FixPlan(
        "t",
        "r",
        {
            str(p): [
                Step(
                    "C002c",
                    "fix_registry_comment",
                    {"var": "rivi", "expected_values": values},
                )
            ]
        },
    )
    with pytest.raises((ValueError, SyntaxError)):
        apply_plan(q, tmp_path / "log")
    assert p.read_bytes() == before


def test_absent_cv_cell_measure_drops_only_matching_attribute(tmp_path, monkeypatch):
    m = match(
        "[CMIP7] [ATTR004] Variable 'areacella' attribute 'cell_measures' registry expected-term check",
        "Variable 'areacella' attribute 'cell_measures' is defined as 'area: area', but the selected CV entry does not define a value for 'cell_measures'.",
        "areacella",
    )
    assert m.rule.id == "C083c"
    p = tmp_path / "area.nc"
    with netCDF4.Dataset(p, "w") as ds:
        ds.createDimension("x", 2)
        for name in ("areacella", "area"):
            ds.createVariable(name, "f4", ("x",))[:] = [10, 20]
        ds["areacella"].cell_measures = "area: area"

    def refuse(*args):
        raise AssertionError("Attribute deletion must be in place")

    monkeypatch.setattr(Batch, "write", refuse)
    q = FixPlan(
        "t",
        "r",
        {str(p): [Step(m.rule.id, m.rule.fix, m.rule.resolve_params(m.groups))]},
    )
    assert apply_plan(q, tmp_path / "log")["changed"] == 1
    with netCDF4.Dataset(p) as ds:
        assert "cell_measures" not in ds["areacella"].ncattrs()
        np.testing.assert_array_equal(ds["area"][:], [10, 20])
    assert apply_plan(q, tmp_path / "again")["changed"] == 0
    with netCDF4.Dataset(p, "a") as ds:
        ds["areacella"].cell_measures = "area: newer_area"
    assert apply_plan(q, tmp_path / "stale")["changed"] == 0


@pytest.mark.parametrize("reverse", [False, True])
def test_river_time_and_bounds_rules_compose(tmp_path, reverse):
    messages = [
        (
            "[CMIP7] [COORD004] Coordinate metadata recommendations",
            "'time' long_name='Time axis'; the recommended value is 'Time Intervals'.",
            "C085",
        ),
        (
            "[CMIP7] [COORD009] Coordinate bounds naming",
            "'lat' bounds='bounds_lat'; the required name is 'lat_bnds'.",
            "C067",
        ),
        (
            "[CMIP7] [COORD009] Coordinate bounds naming",
            "'lon' bounds='bounds_lon'; the required name is 'lon_bnds'.",
            "C067",
        ),
        (
            "[CMIP7] [COORD009] Coordinate bounds naming",
            "'time' bounds='time_bounds'; the required name is 'time_bnds'.",
            "C067",
        ),
        (
            "[CMIP7] [COORD009] Coordinate bounds naming",
            "Bounds variable 'bounds_lat' uses trailing dimension 'nvertex'; the configured required name is 'bnds'.",
            "C068",
        ),
    ]
    steps = []
    for check, message, rid in messages:
        m = match(check, message)
        assert m.rule.id == rid
        steps.append(Step(rid, m.rule.fix, m.rule.resolve_params(m.groups)))
    p = tmp_path / "river.nc"
    with netCDF4.Dataset(p, "w") as ds:
        ds.variable_id = "rivi"
        ds.temporal_label = "tavg"
        for dim, n in [
            ("time", 2),
            ("lat", 3),
            ("lon", 4),
            ("nvertex", 2),
            ("axis_nbounds", 2),
        ]:
            ds.createDimension(dim, n)
        for coord, n in [("lat", 3), ("lon", 4)]:
            v = ds.createVariable(coord, "f8", (coord,))
            v[:] = np.arange(n)
            v.bounds = "bounds_" + coord
            ds.createVariable("bounds_" + coord, "f8", (coord, "nvertex"))[:] = (
                np.column_stack((np.arange(n) - 0.5, np.arange(n) + 0.5))
            )
        t = ds.createVariable("time", "f8", ("time",))
        t[:] = [1, 2]
        t.standard_name = "time"
        t.long_name = "Time axis"
        t.bounds = "time_bounds"
        ds.createVariable("time_bounds", "f8", ("time", "axis_nbounds"))[:] = [
            [0, 1],
            [1, 2],
        ]
        ds.createVariable("rivi", "f4", ("time", "lat", "lon"), zlib=True, complevel=2)[
            :
        ] = np.arange(24).reshape(2, 3, 4)
    q = FixPlan("t", "r", {str(p): list(reversed(steps)) if reverse else steps})
    apply_plan(q, tmp_path / "log")
    with netCDF4.Dataset(p) as ds:
        assert ds["time"].long_name == "Time Intervals"
        for coord in ("lat", "lon", "time"):
            assert ds[coord].bounds == coord + "_bnds"
            assert ds[coord + "_bnds"].dimensions[-1] == "bnds"
        assert not {"axis_nbounds", "nvertex"} & ds.dimensions.keys()
        np.testing.assert_array_equal(ds["rivi"][:], np.arange(24).reshape(2, 3, 4))
        assert ds["rivi"].filters()["complevel"] == 2
    assert apply_plan(q, tmp_path / "again")["changed"] == 0


def test_real_lev_promotion_does_not_change_main_field(tmp_path):
    m = match(
        "[CMIP7] [COORD001] Coordinate identity and structure",
        "'lev' has storage type 'real'; the required storage type is 'double'.",
    )
    assert m.rule.id == "C117"
    p = tmp_path / "lev.nc"
    with netCDF4.Dataset(p, "w") as ds:
        ds.variable_id = "rld"
        ds.createDimension("lev", 3)
        ds.createVariable("lev", "f4", ("lev",))[:] = [0.1, 0.2, 0.3]
        ds.createVariable("rld", "f4", ("lev",))[:] = [1, 2, 3]
    q = FixPlan(
        "t",
        "r",
        {str(p): [Step(m.rule.id, m.rule.fix, m.rule.resolve_params(m.groups))]},
    )
    apply_plan(q, tmp_path / "log")
    with netCDF4.Dataset(p) as ds:
        assert ds["lev"].dtype == np.dtype("f8")
        np.testing.assert_array_equal(
            ds["lev"][:], np.array([0.1, 0.2, 0.3], dtype="f4").astype("f8")
        )
        np.testing.assert_array_equal(ds["rld"][:], [1, 2, 3])
        assert ds["rld"].dtype == np.dtype("f4")
