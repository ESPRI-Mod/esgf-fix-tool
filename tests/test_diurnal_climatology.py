"""Numerical daily/hourly reduction, calendars, failure atomicity and QA routing."""

import json
from datetime import timedelta

import cftime
import netCDF4
import numpy as np
import pytest

from esgf_fix_tool.apply import apply_plan
from esgf_fix_tool.classify import classify
from esgf_fix_tool.cli.catalogues import default_rule_paths
from esgf_fix_tool.fixes import REGISTRY, FixFunction
from esgf_fix_tool.plan import FixPlan, Step
from esgf_fix_tool.report import Finding, QAReport
from esgf_fix_tool.ruleset import RuleSet


def fixture(
    tmp_path,
    calendar="proleptic_gregorian",
    years=5,
    fixed=False,
    var="rlut",
    bounds="time_bounds",
    fmt="NETCDF4",
):
    first = cftime.datetime(1979, 1, 1, calendar=calendar)
    stop = cftime.datetime(1979 + years, 1, 1, calendar=calendar)
    dates = [first + timedelta(days=i) for i in range((stop - first).days)]
    end = dates[-1].strftime("%Y%m%d")
    name = f"{var}_tclmdc-u-hxy-u_1hr_glb_g111_MODEL_amip_r1i1p1f1_197901010030-{end}2330.nc"
    path = tmp_path / name
    units = "days since 1979-01-01 00:00:00"
    broken = np.array(
        [
            netCDF4.date2num(
                cftime.datetime(d.year, 1, 1, calendar=calendar), units, calendar
            )
            + ((d - cftime.datetime(d.year, 1, 1, calendar=calendar)).days + 0.5) / 24
            for d in dates
        ]
    )
    # Distinct daily/hourly values ensure averaging cannot be replaced by a reshape.
    values = (
        np.arange(len(dates), dtype="f4")[:, None, None, None]
        + np.arange(24, dtype="f4")[None, :, None, None] / 32
    )
    values = np.broadcast_to(values, (len(dates), 24, 2, 3)).copy()
    values[..., 1, 2] = 1e20
    values[0, 0, 0, 1] = 1e20
    with netCDF4.Dataset(path, "w", format=fmt) as ds:
        ds.variable_id = var
        ds.branded_variable = f"{var}_tclmdc-u-hxy-u"
        ds.branding_suffix = "tclmdc-u-hxy-u"
        ds.temporal_label = "tclmdc"
        ds.frequency = "1hr"
        ds.source_id = "ANY-MODEL"
        ds.experiment_id = "ANY-EXPERIMENT"
        ds.history = "original global history"
        ds.createDimension("time", len(dates) if fixed else None)
        ds.createDimension("time3", 24)
        ds.createDimension("lat", 2)
        ds.createDimension("lon", 3)
        ds.createDimension("bnds", 2)
        t = ds.createVariable("time", "f8", ("time",))
        t.units = units
        t.calendar = calendar
        t.standard_name = "time"
        t.axis = "T"
        t.long_name = "Time axis"
        t.bounds = bounds
        t[:] = broken
        ds.createVariable(bounds, "f8", ("time", "bnds"))[:] = np.column_stack(
            (broken - 1 / 48, broken + 1 / 48)
        )
        h = ds.createVariable("time3", "f8", ("time3",))
        h.units = "days since ?"
        h.axis = "T"
        h[:] = np.arange(24) + 0.5
        ds.createVariable("lat", "f8", ("lat",))[:] = [-45, 45]
        ds.createVariable("lon", "f8", ("lon",))[:] = [60, 180, 300]
        ds.createVariable("area", "f8", ("lat", "lon"))[:] = np.arange(6).reshape(2, 3)
        options = (
            {"zlib": True, "complevel": 2, "chunksizes": (1, 24, 2, 3)}
            if fmt == "NETCDF4"
            else {}
        )
        v = ds.createVariable(
            var,
            "f4",
            ("time", "time3", "lat", "lon"),
            fill_value=np.float32(1e20),
            **options,
        )
        v[:] = values
        v.long_name = "Original scientific long name"
        v.comment = "Original scientific comment"
        v.units = "W m-2"
        v.coordinates = "time3 lat lon"
        v.history = "remove me"
        v.cell_methods = "area: mean time: mean within days time: mean over days"
    return path, dates, values


def plan(path, extra=False, method="rebuild_diurnal_climatology"):
    steps = [Step("C128", method, {})]
    if extra:
        steps += [
            Step("C066", "fix_climatology_reference", {}),
            Step("C001", "drop_var_attr", {"var": "rlut", "attr": "history"}),
        ]
    return FixPlan("test", "source", {str(path): steps})


@pytest.mark.parametrize("calendar", ["proleptic_gregorian", "noleap", "360_day"])
@pytest.mark.parametrize("fixed", [False, True])
def test_288_values_equal_day_means_masks_compression_replay(tmp_path, calendar, fixed):
    p, dates, values = fixture(tmp_path, calendar, fixed=fixed)
    before = p.read_bytes()
    q = plan(p, extra=True)
    assert apply_plan(q, tmp_path / "dry", dry_run=True)["changed"] == 1
    assert p.read_bytes() == before
    assert apply_plan(q, tmp_path / "log")["changed"] == 1
    with netCDF4.Dataset(p) as ds:
        assert ds["rlut"].dimensions == ("time", "lat", "lon")
        assert len(ds.dimensions["time"]) == 288
        assert ds.dimensions["time"].isunlimited() is not fixed
        assert "time3" not in ds.variables and "time3" not in ds.dimensions
        assert "time_bounds" not in ds.variables
        assert (
            ds["time"].climatology == "climatology_bnds"
            and "bounds" not in ds["time"].ncattrs()
        )
        assert ds["time"].long_name == "Diurnal Mean"
        assert ds["rlut"].coordinates == "lat lon"
        assert ds["rlut"].comment == "Original scientific comment"
        assert ds.history == "original global history"
        assert "history" not in ds["rlut"].ncattrs()
        assert ds["rlut"].filters()["complevel"] == 2
        assert ds["rlut"].chunking() == [1, 2, 3]
        assert ds["rlut"].cell_methods.endswith("time: mean over years")
        for month in range(1, 13):
            ids = [i for i, d in enumerate(dates) if d.month == month]
            expected = (
                np.ma.masked_equal(values[ids], np.float32(1e20))
                .mean(axis=0, dtype="f8")
                .astype("f4")
            )
            got = ds["rlut"][(month - 1) * 24 : month * 24]
            np.testing.assert_array_equal(
                np.ma.getmaskarray(got), np.ma.getmaskarray(expected)
            )
            np.testing.assert_array_equal(got.compressed(), expected.compressed())
        np.testing.assert_array_equal(ds["area"][:], np.arange(6).reshape(2, 3))
        decoded = netCDF4.num2date(ds["time"][:], ds["time"].units, calendar)
        assert [(t.month, t.hour, t.minute) for t in decoded] == [
            (m, h, 30) for m in range(1, 13) for h in range(24)
        ]
        b = netCDF4.num2date(ds["climatology_bnds"][:], ds["time"].units, calendar)
        assert (b[0, 0].year, b[0, 0].month, b[0, 0].day, b[0, 0].hour) == (
            1979,
            1,
            1,
            0,
        )
        assert (b[23, 1].year, b[23, 1].month, b[23, 1].day, b[23, 1].hour) == (
            1983,
            2,
            1,
            0,
        )
        assert (b[-1, 1].year, b[-1, 1].month, b[-1, 1].day) == (1984, 1, 1)
    entries = [json.loads(line) for line in (tmp_path / "log").read_text().splitlines()]
    assert max(e["rewrite_count"] for e in entries) == 1
    after = p.read_bytes()
    assert apply_plan(q, tmp_path / "again")["changed"] == 0
    assert p.read_bytes() == after


@pytest.mark.parametrize("var", ["rlut", "rlutcs", "rsdt", "rsut", "rsutcs"])
def test_generic_brand_and_c066_delegation(tmp_path, var):
    p, _, _ = fixture(tmp_path, var=var, years=1, bounds="time_bnds")
    apply_plan(plan(p, method="fix_climatology_reference"), tmp_path / "log")
    with netCDF4.Dataset(p) as ds:
        assert ds[var].shape == (288, 2, 3)
        assert ds["time"].long_name == "Diurnal Mean"


@pytest.mark.parametrize("fmt", ["NETCDF4_CLASSIC", "NETCDF3_64BIT_OFFSET"])
def test_other_netcdf_formats(tmp_path, fmt):
    p, _, _ = fixture(tmp_path, years=1, fmt=fmt)
    apply_plan(plan(p), tmp_path / "log")
    with netCDF4.Dataset(p) as ds:
        assert ds.data_model == fmt and ds["rlut"].shape == (288, 2, 3)


@pytest.mark.parametrize("years", [3, 10])
def test_other_full_year_periods_and_bounds_renaming(tmp_path, years):
    p, dates, values = fixture(tmp_path, years=years)
    with netCDF4.Dataset(p, "a") as ds:
        ds.renameDimension("bnds", "axis_nbounds")
    q = plan(p)
    q.files[str(p)].insert(
        0,
        Step(
            "C067",
            "rename_bounds_variable",
            {"coordinate": "time", "source": "time_bounds", "target": "time_bnds"},
        ),
    )
    apply_plan(q, tmp_path / "log")
    with netCDF4.Dataset(p) as ds:
        assert "axis_nbounds" not in ds.dimensions
        assert ds["climatology_bnds"].dimensions == ("time", "bnds")
        ids = [i for i, d in enumerate(dates) if d.month == 2]
        expected = values[ids, 0, 0, 0].mean(dtype="f8").astype("f4")
        assert ds["rlut"][24, 0, 0] == expected


def test_long_name_on_reduced_file_is_metadata_only(tmp_path):
    p, _, _ = fixture(tmp_path, years=1)
    apply_plan(plan(p), tmp_path / "first")
    with netCDF4.Dataset(p, "a") as ds:
        baseline = ds["rlut"][:].copy()
        ds["time"].long_name = "Time axis"
    assert apply_plan(plan(p), tmp_path / "second")["changed"] == 1
    with netCDF4.Dataset(p) as ds:
        assert ds["time"].long_name == "Diurnal Mean"
        np.testing.assert_array_equal(ds["rlut"][:].filled(0), baseline.filled(0))
    assert all(
        json.loads(line)["rewrite_count"] == 0
        for line in (tmp_path / "second").read_text().splitlines()
    )


@pytest.mark.parametrize(
    "bad",
    [
        "time",
        "hours",
        "count",
        "period",
        "statistic",
        "packing",
        "bounds",
        "frequency",
        "extra_field",
    ],
)
def test_guard_failures_leave_source_untouched(tmp_path, bad):
    p, _, _ = fixture(tmp_path, years=1)
    with netCDF4.Dataset(p, "a") as ds:
        if bad == "time":
            ds["time"][100] += 1
        elif bad == "hours":
            ds["time3"][4] = 99
        elif bad == "count":
            ds["rlut"][365, :, :, :] = 0
        elif bad == "statistic":
            ds["rlut"].cell_methods = "time: maximum within days time: mean over days"
        elif bad == "packing":
            ds["rlut"].scale_factor = 0.1
        elif bad == "bounds":
            ds["time_bounds"][30, 0] += 1
        elif bad == "frequency":
            ds.frequency = "mon"
        elif bad == "extra_field":
            ds.createVariable("ps", "f4", ("time", "lat", "lon"))[:] = 0
    if bad == "period":
        new = p.with_name(p.name.replace("197901010030", "197902010030"))
        p.rename(new)
        p = new
    before = p.read_bytes()
    with pytest.raises(ValueError):
        apply_plan(plan(p), tmp_path / "log")
    assert p.read_bytes() == before


def test_corrupt_averaged_result_never_replaces_source(tmp_path, monkeypatch):
    p, _, _ = fixture(tmp_path, years=1)
    before = p.read_bytes()

    def corrupt(source, output):
        with netCDF4.Dataset(output, "a") as ds:
            ds["rlut"][0, 0, 0] = 99999

    monkeypatch.setitem(
        REGISTRY,
        "corrupt_diurnal",
        FixFunction(
            "corrupt_diurnal", "metadata", lambda ds: True, after_close=corrupt
        ),
    )
    q = plan(p)
    q.files[str(p)].append(Step("test", "corrupt_diurnal", {}))
    with pytest.raises(ValueError, match="Diurnal climatological mean differs"):
        apply_plan(q, tmp_path / "log")
    assert p.read_bytes() == before


def test_current_qa_and_long_name_select_the_same_single_recipe(tmp_path):
    rules = RuleSet.load(*default_rule_paths())
    path = "/tgcc/rlut.nc"
    flat = "CMIP7.ATM.rlut.tclmdc-u-hxy-u.1hr.glb.g111.ANY.MODEL.r1i1p1f1"
    drs = (
        "CMIP7.CMIP.IPSL.MODEL.amip.r1i1p1f1.glb.1hr.rlut.tclmdc-u-hxy-u.g111.v20261130"
    )
    messages = [
        (
            "[CMIP7] [COORD004] Coordinate metadata recommendations",
            "'time' long_name='Time axis'; the recommended value is 'Diurnal Mean'.",
        ),
        (
            "[CF-Conventions] §3.1 Units",
            'units for time3, "days since ?" are not recognized by UDUNITS',
        ),
        (
            "[CMIP7] [COORD008] Coordinate bounds",
            "It is required for climatological time coordinate 'time' to have a climatology attribute naming its climatology bounds variable.",
        ),
    ]
    for dataset in (flat, drs):
        findings = [Finding(3, c, m, dataset, path) for c, m in messages]
        report = QAReport(tmp_path / "qa.json", {}, findings)
        q = FixPlan.from_classification(classify(report, rules, final=False))
        assert q.files[path] == [Step("C128", "rebuild_diurnal_climatology", {})]
    for dataset in (flat.replace("tclmdc", "tclm"), flat.replace("1hr", "mon")):
        match = rules.match(Finding(2, *messages[0], dataset, path))
        assert match is None or match.rule.id != "C128"
