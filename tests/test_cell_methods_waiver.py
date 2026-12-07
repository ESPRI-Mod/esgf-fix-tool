"""CF standard-name reductions are waived without hiding unknown coordinate names."""

import json
from pathlib import Path

import pytest
import yaml

from esgf_fix_tool.classify import Decision, Outcome, classify
from esgf_fix_tool.cli.catalogues import default_rule_paths
from esgf_fix_tool.plan import FixPlan
from esgf_fix_tool.report import Finding, QAReport
from esgf_fix_tool.ruleset import RuleSet

CHECK = "[CF-Conventions] §7.3 Cell Methods"


@pytest.fixture(scope="module")
def rules():
    return RuleSet.load(*default_rule_paths())


def message(variable, component):
    return (f"{variable}'s cell_methods name component {component} does not match "
            "a dimension, area or auxiliary coordinate")


@pytest.mark.parametrize("variable,component", [
    ("ch4", "longitude"), ("hfx", "depth"), ("co2mass", "latitude"),
    ("volo", "height"), ("another_variable", "grid_longitude"),
])
@pytest.mark.parametrize("layout", ["work", "version", "files"])
def test_standard_name_reductions_are_waived_across_dataset_layouts(rules, variable, component, layout):
    if layout == "work":
        dataset = f"CMIP7.OCE.{variable}.tavg-u-hm-sea.day.glb.g010.ANOTHER-MODEL.another-experiment.r2i3p4f5"
    else:
        version = "v20261204" if layout == "version" else "files.d20261204"
        dataset = f"CMIP7.CMIP.IPSL.MODEL.piControl-spinup.r1i1p1f1.glb.mon.{variable}.tavg-u-hxy-sea.g112.{version}"
    f = Finding(3, CHECK, message(variable, component), dataset, "/never-open-this-file.nc")
    result = classify(QAReport(None, {}, [f]), rules, final=True)
    (item,) = result.items
    assert item.outcome is Outcome.WAIVED and item.match.rule.id == "C082"
    assert item.match.rule.fix is None and not FixPlan.from_classification(result).files
    assert result.decision() is Decision.CLEAN


@pytest.mark.parametrize("component", ["lat", "lon", "depht", "unknown_axis", "latitude_typo"])
def test_unknown_names_remain_in_review(rules, component):
    f = Finding(3, CHECK, message("ch4", component), "CMIP7.ATM", "/file.nc")
    result = classify(QAReport(None, {}, [f]), rules, final=True)
    (item,) = result.items
    assert item.outcome is Outcome.REVIEW and item.match.rule.id == "S040"
    assert result.decision() is Decision.NEW_RULE


@pytest.mark.parametrize("check,text", [
    (CHECK, "The cell_methods attribute is formatted incorrectly"),
    ("[CMIP7] [ATTR004] Variable 'ch4' attribute 'cell_methods' registry expected-term check", message("ch4", "longitude")),
    (CHECK, "{A}'s cell_methods name component {B} does not match a dimension, area or auxiliary coordinate (46 occurrences, e.g. A='ch4', B='longitude')"),
])
def test_other_diagnostics_and_cluster_examples_are_not_blanket_waived(rules, check, text):
    f = Finding(3, check, text, "CMIP7.ATM", "/file.nc")
    result = classify(QAReport(None, {}, [f]), rules)
    (item,) = result.items
    assert item.outcome is not Outcome.WAIVED


def test_full_report_keeps_waived_diagnostics_out_of_the_fix_plan(tmp_path, rules):
    # The full report preserves each component; a cluster's example cannot prove
    # that every grouped finding uses one of the reviewed standard names.
    raw = {"info": {}, "fail": {"3": {CHECK: {
        message("ch4", "longitude"): {"CMIP7.ATM": ["/not-present/ch4.nc"]},
        message("hfx", "depth"): {"CMIP7.OCE": ["/not-present/hfx.nc"]},
        message("co2mass", "latitude"): {"CMIP7.ATM": ["/not-present/co2mass.nc"]},
    }}}}
    path = tmp_path / "qa_result_full.json"
    path.write_text(json.dumps(raw))
    result = classify(QAReport.load(path), rules, final=True)
    assert len(result.items) == 3
    assert all(i.outcome is Outcome.WAIVED for i in result.items)
    assert not result.blocking() and not FixPlan.from_classification(result).files


def test_c082_remains_a_waiver_without_a_fix_key():
    path = Path(__file__).parents[1] / "src/esgf_fix_tool/rules/qa_metadata.yaml"
    raw = next(r for r in yaml.safe_load(path.read_text()) if r["id"] == "C082")
    assert raw["action"] == "waive" and "fix" not in raw
