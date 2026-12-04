"""Only inter-file time-axis gaps of tclm products are waived universally."""

from pathlib import Path

import pytest
import yaml

from esgf_fix_tool.classify import Outcome, classify
from esgf_fix_tool.cli.catalogues import default_rule_paths
from esgf_fix_tool.plan import FixPlan
from esgf_fix_tool.report import Finding, QAReport
from esgf_fix_tool.ruleset import RuleSet

GAP = "Gap in time axis (between files) - previous 1900-12-16 12:00:00 - current 2000-01-16 12:00:00 - delta-t 36190.0 days"


@pytest.fixture(scope="module")
def rules():
    return RuleSet.load(*default_rule_paths())


def dataset(var, brand, frequency, experiment, drs):
    if drs:
        return f"CMIP7.CMIP.IPSL.MODEL.{experiment}.r2i3p4f5.glb.{frequency}.{var}.{brand}.g245.v20261204"
    return f"CMIP7.ATM.{var}.{brand}.{frequency}.glb.g245.MODEL.{experiment}.r2i3p4f5"


@pytest.mark.parametrize("var,brand", [("pfull", "tclm-al-hxy-u"), ("phalf", "tclm-alh-hxy-u"), ("other", "tclm-p19-hxy-air")])
@pytest.mark.parametrize("experiment", ["esm-piControl", "piControl-spinup", "another-experiment"])
@pytest.mark.parametrize("drs", [False, True])
@pytest.mark.parametrize("frequency", ["mon", "day"])
def test_any_model_experiment_and_layout_get_a_waiver_not_a_fix(rules, var, brand, experiment, drs, frequency):
    f = Finding(3, "[Continuity] Time continuity", GAP, dataset(var, brand, frequency, experiment, drs), "/never-open-this-file.nc")
    result = classify(QAReport(None, {}, [f]), rules)
    (item,) = result.items
    assert item.outcome is Outcome.WAIVED and item.match.rule.id == "W003"
    assert item.match.rule.fix is None
    assert not FixPlan.from_classification(result).files


@pytest.mark.parametrize("var,brand", [("pfull", "tclm-al-hxy-u"), ("phalf", "tclm-alh-hxy-u")])
def test_exact_reported_datasets_are_waived(rules, var, brand):
    f = Finding(3, "[Continuity] Time continuity", GAP,
                f"CMIP7.ATM.{var}.{brand}.mon.glb.g111.IPSL-CM6-ESMCO2.esm-piControl.r1i1p1f1", "/file.nc")
    assert rules.match(f).rule.id == "W003"


@pytest.mark.parametrize("brand,frequency", [
    ("tavg-al-hxy-u", "mon"), ("tpt-al-hxy-u", "6hr"),
    ("tclmdc-u-hxy-u", "1hr"), ("tmaxavg-h2m-hxy-u", "mon"),
    ("not-tclm-al-hxy-u", "mon"),
])
@pytest.mark.parametrize("drs", [False, True])
def test_other_temporal_labels_keep_their_inter_file_gaps(rules, brand, frequency, drs):
    f = Finding(3, "[Continuity] Time continuity", GAP,
                dataset("other", brand, frequency, "esm-piControl", drs), "/file.nc")
    result = classify(QAReport(None, {}, [f]), rules)
    (item,) = result.items
    assert item.outcome is Outcome.UPSTREAM and item.match.rule.id == "S031"


@pytest.mark.parametrize("check,message", [
    ("[Continuity] Time continuity", GAP.replace("time axis", "time bounds")),
    ("[Continuity] Time continuity", GAP.replace("between files", "within file")),
    ("[Continuity] Time continuity", "Overlap in time axis (between files)"),
    ("[CMIP7] [TIME001] Check Time Squareness", "12 time values do not match the midpoints of their climatology intervals."),
    ("[CF-Conventions] §4.4 Time Coordinate", GAP),
])
def test_other_diagnostics_of_tclm_products_are_not_waived_by_w003(rules, check, message):
    f = Finding(3, check, message, dataset("pfull", "tclm-al-hxy-u", "mon", "esm-piControl", False), "/file.nc")
    m = rules.match(f)
    assert m is None or m.rule.id != "W003"


def test_rule_has_no_fix_key():
    path = Path(__file__).parents[1] / "src/esgf_fix_tool/rules/waivers.yaml"
    raw = next(r for r in yaml.safe_load(path.read_text()) if r["id"] == "W003")
    assert raw["action"] == "waive" and "fix" not in raw


def test_a_tclm_model_name_does_not_make_an_ordinary_drs_product_climatological(rules):
    ds = "CMIP7.CMIP.IPSL.tclm-MODEL.piControl.r1i1p1f1.glb.mon.ta.tavg-al-hxy-u.g245.v20261204"
    f = Finding(3, "[Continuity] Time continuity", GAP, ds, "/file.nc")
    m = rules.match(f)
    assert m is not None and m.rule.id == "S031"
