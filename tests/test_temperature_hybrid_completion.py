"""User-confirmed temperature semantics and missing edt/evu coordinate metadata."""

import json

import netCDF4
import numpy as np
import pytest
from test_hybrid_centering import interface_file, plan

from esgf_fix_tool.apply import apply_plan
from esgf_fix_tool.batch_write import Batch
from esgf_fix_tool.cli.catalogues import default_rule_paths
from esgf_fix_tool.plan import FixPlan, Step
from esgf_fix_tool.report import Finding
from esgf_fix_tool.ruleset import RuleSet

# Independent, explicit expectations rather than deriving them from the fix's table.
SEMANTICS = [
    ("ta", "air_temperature", "K", "on_scale"),
    ("tas", "air_temperature", "K", "on_scale"),
    ("ts", "surface_temperature", "K", "on_scale"),
    ("tnt", "tendency_of_air_temperature", "K s-1", "difference"),
    ("tnta", "tendency_of_air_temperature_due_to_advection", "K s-1", "difference"),
    ("tntc", "tendency_of_air_temperature_due_to_convection", "K s-1", "difference"),
    ("tntd", "tendency_of_air_temperature_due_to_diffusion", "K s-1", "difference"),
    (
        "tntmp",
        "tendency_of_air_temperature_due_to_model_physics",
        "K s-1",
        "difference",
    ),
    (
        "tntpbl",
        "tendency_of_air_temperature_due_to_boundary_layer_mixing",
        "K s-1",
        "difference",
    ),
    (
        "tntr",
        "tendency_of_air_temperature_due_to_radiative_heating",
        "K s-1",
        "difference",
    ),
    (
        "tntrlcs",
        "tendency_of_air_temperature_due_to_longwave_heating_assuming_clear_sky",
        "K s-1",
        "difference",
    ),
    (
        "tntrscs",
        "tendency_of_air_temperature_due_to_shortwave_heating_assuming_clear_sky",
        "K s-1",
        "difference",
    ),
    (
        "tntscp",
        "tendency_of_air_temperature_due_to_stratiform_cloud_and_precipitation",
        "K s-1",
        "difference",
    ),
    (
        "tntscpbl",
        "tendency_of_air_temperature_due_to_stratiform_cloud_and_precipitation_and_boundary_layer_mixing",
        "K s-1",
        "difference",
    ),
]


@pytest.mark.parametrize("var,standard,units,qualifier", SEMANTICS)
@pytest.mark.parametrize(
    "methods",
    [
        "area: mean time: mean",
        "time: point",
        "area: point time: point",  # the amip subhr site series
        "area:  mean time: mean within years\n time: mean over years",
    ],
)
def test_temperature_table_in_place_and_idempotent(
    tmp_path, monkeypatch, var, standard, units, qualifier, methods
):
    p = tmp_path / f"{var}.nc"
    with netCDF4.Dataset(p, "w") as ds:
        ds.createDimension("time", 2)
        v = ds.createVariable(var, "f4", ("time",), zlib=True, complevel=2)
        v[:] = [1, 2]
        v.units = units
        v.standard_name = standard
        v.cell_methods = methods

    def refuse(*args):
        raise AssertionError("Temperature metadata must not rewrite the file")

    monkeypatch.setattr(Batch, "write", refuse)
    q = FixPlan(
        "test",
        "source",
        {str(p): [Step("C075", "add_temperature_units_metadata", {"var": var})]},
    )
    assert apply_plan(q, tmp_path / "log")["changed"] == 1
    with netCDF4.Dataset(p) as ds:
        v = ds[var]
        assert v.units_metadata == f"temperature: {qualifier}"
        assert (v.units, v.standard_name, v.cell_methods) == (units, standard, methods)
        assert v.filters()["complevel"] == 2
        np.testing.assert_array_equal(v[:], [1, 2])
    before = p.read_bytes()
    assert apply_plan(q, tmp_path / "again")["changed"] == 0
    assert p.read_bytes() == before
    rules = RuleSet.load(*default_rule_paths())
    finding = Finding(
        2,
        "[CF-Conventions] §3.1.2 Temperature units",
        f"Variable {var} has a temperature related standard_name and it is recommended that the units_metadata attribute is present and has one of the values ['temperature: difference', 'temperature: on_scale', 'temperature: unknown']",
        f"CMIP7.ATM.{var}.tavg-al-hxy-u.mon.glb.g111.ANY.MODEL.r1i1p1f1",
        str(p),
    )
    match = rules.match(finding)
    assert match.rule.id == "C075" and match.rule.resolve_params(match.groups) == {
        "var": var
    }


@pytest.mark.parametrize("name", ["edt", "evu"])
def test_centering_adds_standard_name_and_repairs_it_on_replay(tmp_path, name):
    p = tmp_path / f"{name}.nc"
    interface_file(p, name=name)
    apply_plan(plan(p), tmp_path / "first")
    with netCDF4.Dataset(p, "a") as ds:
        assert ds["lev"].standard_name == "atmosphere_hybrid_sigma_pressure_coordinate"
        science = ds[name][:].copy()
        ds["lev"].delncattr("standard_name")
    assert apply_plan(plan(p), tmp_path / "second")["changed"] == 1
    with netCDF4.Dataset(p) as ds:
        assert ds["lev"].standard_name == "atmosphere_hybrid_sigma_pressure_coordinate"
        np.testing.assert_array_equal(ds[name][:].filled(0), science.filled(0))
        assert ds[name].shape[1] == 79
    assert all(
        json.loads(line)["rewrite_count"] == 0
        for line in (tmp_path / "second").read_text().splitlines()
    )


@pytest.mark.parametrize("name", ["edt", "evu"])
@pytest.mark.parametrize("drs", [False, True])
@pytest.mark.parametrize(
    "code,title",
    [
        ("COORD001", "Coordinate identity and structure"),
        ("COORD012", "Parametric vertical coordinate"),
    ],
)
def test_edt_evu_missing_name_matches_flat_and_drs(tmp_path, name, drs, code, title):
    dataset = (
        f"CMIP7.CMIP.IPSL.ANY-MODEL.amip.r1i1p1f1.glb.mon.{name}.tavg-al-hxy-u.g111.v20261130"
        if drs
        else f"CMIP7.ATM.{name}.tavg-al-hxy-u.mon.glb.g111.ANY-MODEL.amip.r1i1p1f1"
    )
    finding = Finding(
        3,
        f"[CMIP7] [{code}] {title}",
        "Coordinate 'alevel' could not be verified. Expected is a generic vertical coordinate with out_name 'lev'. Variable 'lev' has no standard_name, which is required to select a model_level_coordinate.",
        dataset,
        "/copy.nc",
    )
    match = RuleSet.load(*default_rule_paths()).match(finding)
    assert match.rule.id == "C104" and match.rule.fix == "center_hybrid_interfaces"


@pytest.mark.parametrize("name", ["edt", "evu"])
@pytest.mark.parametrize("drs", [False, True])
def test_site_missing_name_uses_metadata_only(tmp_path, monkeypatch, name, drs):
    dataset = (
        f"CMIP7.CMIP.IPSL.MODEL.amip.r1i1p1f1.glb.subhr.{name}.tpt-al-hs-u.g111.v20261130"
        if drs
        else f"CMIP7.ATM.{name}.tpt-al-hs-u.subhr.glb.g111.MODEL.amip.r1i1p1f1"
    )
    finding = Finding(
        3,
        "[CMIP7] [COORD012] Parametric vertical coordinate",
        "Coordinate 'alevel' could not be verified. Expected is a generic vertical coordinate with out_name 'lev'. Variable 'lev' has no standard_name, which is required to select a model_level_coordinate.",
        dataset,
        "/copy.nc",
    )
    match = RuleSet.load(*default_rule_paths()).match(finding)
    assert match.rule.id == "C104s" and match.rule.fix == "set_var_attr_if_matches"
    p = tmp_path / f"{name}.nc"
    with netCDF4.Dataset(p, "w") as ds:
        ds.createDimension("time", 2)
        ds.createDimension("lev", 3)
        ds.createDimension("site", 2)
        ds.createVariable("lev", "f8", ("lev",))[:] = [10, 20, 30]
        ds.createVariable(name, "f4", ("time", "lev", "site"))[:] = np.arange(
            12
        ).reshape(2, 3, 2)

    def refuse(*args):
        raise AssertionError("A site standard_name update must not rewrite science")

    monkeypatch.setattr(Batch, "write", refuse)
    q = FixPlan(
        "t",
        "r",
        {
            str(p): [
                Step(
                    match.rule.id,
                    match.rule.fix,
                    match.rule.resolve_params(match.groups),
                )
            ]
        },
    )
    assert apply_plan(q, tmp_path / "log")["changed"] == 1
    with netCDF4.Dataset(p) as ds:
        assert ds["lev"].standard_name == "atmosphere_hybrid_sigma_pressure_coordinate"
        np.testing.assert_array_equal(ds["lev"][:], [10, 20, 30])
        np.testing.assert_array_equal(ds[name][:], np.arange(12).reshape(2, 3, 2))
    assert apply_plan(q, tmp_path / "again")["changed"] == 0
