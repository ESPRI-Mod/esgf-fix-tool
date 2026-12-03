"""Parent identifiers, ocean bounds aliases and literal CV comment alternatives compose."""

import json
from pathlib import Path

import netCDF4
import numpy as np
import pytest

from esgf_fix_tool.apply import apply_plan
from esgf_fix_tool.batch_write import Batch
from esgf_fix_tool.cli.catalogues import default_rule_paths
from esgf_fix_tool.plan import FixPlan, Step
from esgf_fix_tool.report import Finding
from esgf_fix_tool.ruleset import RuleSet

BOUND_MESSAGE = "The Boundary variables 'olevel_bounds' should not have the attributes: '['units']'"
REFERENCE = json.loads((Path(__file__).parents[1] / "src/esgf_fix_tool/fixes/registry_comment_choices.json").read_text())


def matched_step(check, message, var="tauuo"):
    finding = Finding(3, check, message, f"CMIP7.OCE.{var}.tavg-u-hxy-sea.mon.glb.g168.OTHER_MODEL.esm-piControl.r1i1p1f1", "/copy.nc")
    m = RuleSet.load(*default_rule_paths()).match(finding)
    assert m is not None and m.rule.action.value == "fix"
    return Step(m.rule.id, m.rule.fix, m.rule.resolve_params(m.groups))


def missing_comment_step(var, values):
    return matched_step(
        f"[CMIP7] [ATTR004] Variable '{var}' attribute 'comment' registry expected-term check",
        f"No variable '{var}' attribute 'comment' is defined, so none of the registered values {values!r} is included.", var,
    )


def metadata_file(path, var="tauuo", brand=None):
    with netCDF4.Dataset(path, "w") as ds:
        ds.variable_id = var
        ds.branded_variable = brand or f"{var}_tavg-u-hxy-sea"
        ds.frequency = "mon"
        ds.region = "nh"
        ds.createDimension("time", 2)
        ds.createVariable(var, "f4", ("time",), zlib=True, complevel=2)[:] = [1, 2]
        ds[var].units = "%"
        context = REFERENCE.get("context_choices", {}).get(ds.branded_variable.casefold())
        if context and context["attribute"] == "frequency":
            ds.frequency = next(k for k, text in context["values"].items()
                                if text == REFERENCE["choices"][ds.branded_variable.casefold()])


def forbid_rewrite(*args):
    raise AssertionError("These metadata fixes must update the open file without a rewrite")


@pytest.mark.parametrize("suffix", ["", "-spinup"])
@pytest.mark.parametrize("diagnostic", ["vocabulary", "consistency"])
def test_parent_experiment_variants_are_guarded_direct_updates(tmp_path, monkeypatch, suffix, diagnostic):
    observed, expected = f"esm_piControl{suffix}", f"esm-piControl{suffix}"
    if diagnostic == "vocabulary":
        check = "[CMIP7] [ATTR004] Global attribute 'parent_experiment_id' vocabulary check"
        message = f"'{observed}' not found in collection 'experiment' for NetCDF attribute 'parent_experiment_id'"
    else:
        check = "[CMIP7] [ATTR007c] Consistency: experiment_id vs parent_experiment_id"
        message = f"Inconsistency for 'parent_experiment_id': CV expects one of ['{expected}'], file has '{observed}'."
    step = matched_step(check, message)
    assert step.rule == "C123" and step.params == dict(attr="parent_experiment_id", expected=observed, value=expected)
    path = tmp_path / "data.nc"
    metadata_file(path)
    with netCDF4.Dataset(path, "a") as ds:
        ds.parent_experiment_id = observed
    monkeypatch.setattr(Batch, "write", forbid_rewrite)
    q = FixPlan("t", "r", {str(path): [step]})
    inode = path.stat().st_ino
    assert apply_plan(q, tmp_path / "log")["changed"] == 1
    assert path.stat().st_ino == inode
    with netCDF4.Dataset(path) as ds:
        assert ds.parent_experiment_id == expected
        np.testing.assert_array_equal(ds["tauuo"][:], [1, 2])
    assert apply_plan(q, tmp_path / "again")["changed"] == 0


def test_inconsistent_spinup_suffix_is_not_accepted_as_the_reviewed_mapping():
    f = Finding(2, "[CMIP7] [ATTR007c] Consistency: experiment_id vs parent_experiment_id",
                "Inconsistency for 'parent_experiment_id': CV expects one of ['esm-piControl'], file has 'esm_piControl-spinup'.", "dataset", "/data.nc")
    m = RuleSet.load(*default_rule_paths()).match(f)
    assert m is None or m.rule.id != "C123"


@pytest.mark.parametrize("rename_first", [False, True])
def test_ocean_bounds_units_are_removed_before_or_after_c067(tmp_path, monkeypatch, rename_first):
    step = matched_step("[CF-Conventions] §7.1 Cell Boundaries", BOUND_MESSAGE)
    assert step.rule == "C079"
    path = tmp_path / "ocean.nc"
    with netCDF4.Dataset(path, "w") as ds:
        ds.createDimension("lev", 3)
        ds.createDimension("bnds", 2)
        v = ds.createVariable("lev", "f8", ("lev",))
        v[:] = [1, 2, 3]
        v.units, v.bounds = "m", "olevel_bounds"
        b = ds.createVariable("olevel_bounds", "f8", ("lev", "bnds"))
        b[:] = [[.5, 1.5], [1.5, 2.5], [2.5, 3.5]]
        b.units = "m"
    rename = Step("C067", "rename_bounds_variable", dict(coordinate="lev", source="olevel_bounds", target="lev_bnds"))
    steps = [rename, step] if rename_first else [step, rename]
    q = FixPlan("t", "r", {str(path): steps})
    monkeypatch.setattr(Batch, "write", forbid_rewrite)
    inode = path.stat().st_ino
    assert apply_plan(q, tmp_path / "log")["changed"] == 1
    assert path.stat().st_ino == inode
    with netCDF4.Dataset(path) as ds:
        assert ds["lev"].units == "m" and ds["lev"].bounds == "lev_bnds"
        assert "units" not in ds["lev_bnds"].ncattrs()
        np.testing.assert_array_equal(ds["lev_bnds"][:], [[.5, 1.5], [1.5, 2.5], [2.5, 3.5]])
    assert apply_plan(q, tmp_path / "again")["changed"] == 0


@pytest.mark.parametrize("brand,preferred", sorted(REFERENCE["choices"].items()))
@pytest.mark.parametrize("reference_first", [False, True])
def test_each_listed_product_uses_its_own_cv_text_without_scientific_edits(tmp_path, monkeypatch, brand, preferred, reference_first):
    var = brand.split("_", 1)[0]
    values = [preferred, "A different CV product description"]
    if not reference_first:
        values.reverse()
    step = missing_comment_step(var, values)
    assert step.rule == "C002c"
    path = tmp_path / "data.nc"
    metadata_file(path, var, brand)
    with netCDF4.Dataset(path, "a") as ds:
        ds[var].description = "Preserve the producer's original description"
    monkeypatch.setattr(Batch, "write", forbid_rewrite)
    q = FixPlan("t", "r", {str(path): [step]})
    inode = path.stat().st_ino
    assert apply_plan(q, tmp_path / "log")["changed"] == 1
    assert path.stat().st_ino == inode
    with netCDF4.Dataset(path) as ds:
        assert ds[var].comment == preferred
        assert ds[var].description == "Preserve the producer's original description"
        np.testing.assert_array_equal(ds[var][:], [1, 2])
        assert ds[var].filters()["complevel"] == 2
    assert apply_plan(q, tmp_path / "again")["changed"] == 0


def test_existing_accepted_description_resolves_alternatives(tmp_path):
    path = tmp_path / "data.nc"
    metadata_file(path, "other", "other_tavg-u-hxy-u")
    with netCDF4.Dataset(path, "a") as ds:
        ds["other"].description = "The matching scientific wording"
    step = missing_comment_step("other", ["Another product", "The matching scientific wording"])
    q = FixPlan("t", "r", {str(path): [step]})
    assert apply_plan(q, tmp_path / "log")["changed"] == 1
    with netCDF4.Dataset(path) as ds:
        assert ds["other"].comment == ds["other"].description


@pytest.mark.parametrize("failure", ["different_choices", "different_brand", "placeholder", "empty", "malformed"])
def test_unresolved_or_invalid_choices_are_never_guessed(tmp_path, failure):
    path = tmp_path / "data.nc"
    metadata_file(path)
    values = ["Another product", "A contradictory description"]
    if failure == "different_brand":
        values = [REFERENCE["choices"]["tauuo_tavg-u-hxy-sea"], "Other text"]
        with netCDF4.Dataset(path, "a") as ds:
            ds.branded_variable = "tauuo_tavg-u-hxy-is"
    elif failure == "placeholder":
        values = ["{A}", "Other text"]
    elif failure == "empty":
        values = []
    step = missing_comment_step("tauuo", values)
    if failure == "malformed":
        step.params["expected_values"] = "__import__('os').getcwd()"
    before = path.read_bytes()
    with pytest.raises((ValueError, SyntaxError)):
        apply_plan(FixPlan("t", "r", {str(path): [step]}), tmp_path / "log")
    assert path.read_bytes() == before


@pytest.mark.parametrize("var", ["sfcWind", "residualFrac", "treeFrac"])
def test_registry_lookup_handles_the_reported_identifier_case(tmp_path, var):
    brand = var + "_tavg-" + ("h10m" if var == "sfcWind" else "u") + "-hxy-u"
    preferred = REFERENCE["choices"][brand.casefold()]
    path = tmp_path / "data.nc"
    metadata_file(path, var, brand)
    q = FixPlan("t", "r", {str(path): [missing_comment_step(var, ["Other text", preferred])]})
    assert apply_plan(q, tmp_path / "log")["changed"] == 1
    with netCDF4.Dataset(path) as ds:
        assert ds[var].comment == preferred


def test_exact_brand_description_takes_precedence_over_another_accepted_product(tmp_path):
    brand = "chl_tavg-ols-hxy-sea"
    preferred = REFERENCE["choices"][brand]
    other = "A full-depth chlorophyll description"
    path = tmp_path / "data.nc"
    metadata_file(path, "chl", brand)
    with netCDF4.Dataset(path, "a") as ds:
        ds["chl"].description = other
    q = FixPlan("t", "r", {str(path): [missing_comment_step("chl", [other, preferred])]})
    assert apply_plan(q, tmp_path / "log")["changed"] == 1
    with netCDF4.Dataset(path) as ds:
        assert ds["chl"].comment == preferred and ds["chl"].description == other


CONTEXT_CASES = [
    (brand, rule["attribute"], value, text)
    for brand, rule in REFERENCE.get("context_choices", {}).items()
    for value, text in rule["values"].items()
] + [
    (brand, rule["attribute"], "mon", rule["default"])
    for brand, rule in REFERENCE.get("context_choices", {}).items() if "default" in rule
]


@pytest.mark.parametrize("brand,attribute,actual,expected", CONTEXT_CASES)
def test_hemisphere_frequency_and_unit_alternatives_follow_file_metadata(tmp_path, brand, attribute, actual, expected):
    var = brand.split("_", 1)[0]
    path = tmp_path / "data.nc"
    metadata_file(path, var, brand)
    with netCDF4.Dataset(path, "a") as ds:
        owner = ds[var] if attribute.startswith("variable.") else ds
        owner.setncattr(attribute.rsplit(".", 1)[-1], actual)
    values = list(dict.fromkeys([REFERENCE["choices"][brand], expected, "Other CV alternative"]))
    q = FixPlan("t", "r", {str(path): [missing_comment_step(var, values)]})
    assert apply_plan(q, tmp_path / "log")["changed"] == 1
    with netCDF4.Dataset(path) as ds:
        assert ds[var].comment == expected


def test_unknown_hemisphere_is_not_assumed_northern(tmp_path):
    brand = "siarea_tavg-u-hm-u"
    path = tmp_path / "data.nc"
    metadata_file(path, "siarea", brand)
    with netCDF4.Dataset(path, "a") as ds:
        ds.region = "glb"
        ds["siarea"].description = REFERENCE["choices"][brand]
    values = list(REFERENCE["context_choices"][brand]["values"].values())
    before = path.read_bytes()
    with pytest.raises(ValueError, match="no exact description match"):
        apply_plan(FixPlan("t", "r", {str(path): [missing_comment_step("siarea", values)]}), tmp_path / "log")
    assert path.read_bytes() == before
