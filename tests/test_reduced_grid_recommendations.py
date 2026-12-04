"""Both QA wordings select the same existing reduced-grid recipes and basename updates."""

import json

import netCDF4
import numpy as np
import pytest

from esgf_fix_tool.apply import apply_plan
from esgf_fix_tool.batch_write import Batch
from esgf_fix_tool.classify import classify
from esgf_fix_tool.cli.catalogues import default_rule_paths
from esgf_fix_tool.plan import FixPlan
from esgf_fix_tool.report import Finding, QAReport
from esgf_fix_tool.ruleset import RuleSet

MAPPING = {("hm", "glb"): "g010", ("hm", "nh"): "g011", ("hm", "sh"): "g012", ("ht", "glb"): "g014"}
GLOBAL = ["co2mass", "bigthetao", "masso", "so", "sos", "thetao", "tos", "volo"]
REGIONAL = ["siarea", "siextent", "sisnmass", "sivol"]
TRANSECTS = ["hfacrossline", "mfo", "sfacrossline", "siareaacrossline", "simassacrossline", "sisnmassacrossline"]
ICE = {"siareaacrossline", "simassacrossline", "sisnmassacrossline"}
CASES = [(v, "hm", "glb", "g111" if v == "co2mass" else "g112", "C091") for v in GLOBAL]
CASES += [(v, "hm", region, "g112", "C089" if region == "nh" else "C090") for v in REGIONAL for region in ("nh", "sh")]
CASES += [(v, "ht", "glb", "g112", "C092") for v in TRANSECTS]


def area(var):
    if var == "sisnmass":
        return "si"
    return "u" if var in {"co2mass", *REGIONAL, *ICE} else "sea"


def message(source, horizontal, region, target, modern):
    if modern:
        return (f"The file uses grid_label='{source}' for horizontal_label='{horizontal}' and region='{region}'. "
                "Reusing the parent grid_label is permitted for this reduced output. It is, however, "
                f"recommended to use the registered grid_label='{target}'.")
    return (f"The file uses grid_label='{source}', but for horizontal_label='{horizontal}' and region='{region}' "
            f"it is recommended to use the registered grid_label='{target}'.")


def finding(path, var, horizontal, region, source, modern=True):
    ds = f"CMIP7.{'ATM' if var == 'co2mass' else 'OCE'}.{var}.tavg-u-{horizontal}-{area(var)}.mon.{region}.{source}.MODEL.esm-piControl.r1i1p1f1"
    return Finding(2, "[CMIP7] [COORD011] Registered grid-label recommendation",
                   message(source, horizontal, region, MAPPING[horizontal, region], modern), ds, str(path))


def make(path, var, horizontal, region, source):
    with netCDF4.Dataset(path, "w") as ds:
        ds.setncatts(dict(variable_id=var, branded_variable=f"{var}_tavg-u-{horizontal}-{area(var)}",
                         grid_label=source, horizontal_label=horizontal, region=region, frequency="mon"))
        ds.createDimension("time", 2)
        dims = ("time",)
        if horizontal == "ht":
            count, width = (4, 21) if var in ICE else (16, 255)
            ds.createDimension("line", count)
            ds.createDimension("strlen", width)
            v = ds.createVariable("sector", "S1", ("line", "strlen"))
            v[:] = np.full((count, width), b" ", dtype="S1")
            v.standard_name = "region"
            dims += ("line",)
        v = ds.createVariable(var, "f4", dims, zlib=True, complevel=2)
        v[:] = np.arange(v.size).reshape(v.shape)
    with netCDF4.Dataset(path) as ds:
        return ds[var][:].tobytes(), ds[var].filters(), ds[var].chunking()


@pytest.fixture(scope="module")
def rules():
    return RuleSet.load(*default_rule_paths())


@pytest.mark.parametrize("var,horizontal,region,source,rid", CASES + [
    ("co2mass", "hm", "glb", "g243", "C091"),
    ("co2mass", "hm", "glb", "g245", "C091"),
    ("zostoga", "hm", "glb", "g112", "C094"),
])
@pytest.mark.parametrize("modern", [False, True])
def test_every_audited_product_uses_its_existing_recipe_in_place(tmp_path, monkeypatch, rules, var, horizontal, region, source, rid, modern):
    path = tmp_path / f"{var}_tavg-u-{horizontal}-{area(var)}_mon_{region}_{source}_MODEL_esm-piControl_r1i1p1f1_185001-194912.nc"
    raw, filters, chunks = make(path, var, horizontal, region, source)
    report = QAReport(None, {}, [finding(path, var, horizontal, region, source, modern)])
    result = classify(report, rules)
    assert result.items[0].match.rule.id == rid and result.items[0].outcome.value == "fix"
    q = FixPlan.from_classification(result)
    inode, before = path.stat().st_ino, path.read_bytes()
    target_grid = MAPPING[horizontal, region]
    target = path.with_name(path.name.replace(f"_{source}_", f"_{target_grid}_"))

    def no_rewrite(*args):
        raise AssertionError("Only grid metadata and the basename should change")

    monkeypatch.setattr(Batch, "write", no_rewrite)
    assert apply_plan(q, tmp_path / "dry", dry_run=True)["changed"] == 1
    assert path.read_bytes() == before and not target.exists()
    assert apply_plan(q, tmp_path / "log")["changed"] == 1
    assert not path.exists() and target.stat().st_ino == inode
    with netCDF4.Dataset(target) as ds:
        assert ds.grid_label == target_grid and ds.region == region
        assert ds[var][:].tobytes() == raw
        assert ds[var].filters() == filters and ds[var].chunking() == chunks
    assert json.loads((tmp_path / "log").read_text())["rewrite_count"] == 0
    assert apply_plan(q, tmp_path / "again")["changed"] == 0


@pytest.mark.parametrize("workers", [1, 4])
def test_the_88_file_audit_normalizes_without_collisions(tmp_path, rules, workers):
    findings = []
    for var, horizontal, region, source, _ in CASES:
        for period in ("185001-194912", "195001-204912", "205001-214912", "215001-224912"):
            path = tmp_path / f"{var}_tavg-u-{horizontal}-{area(var)}_mon_{region}_{source}_MODEL_esm-piControl_r1i1p1f1_{period}.nc"
            make(path, var, horizontal, region, source)
            findings.append(finding(path, var, horizontal, region, source))
    q = FixPlan.from_classification(classify(QAReport(None, {}, findings), rules))
    assert len(q.files) == 88
    result = apply_plan(q, tmp_path / "log", only_under=tmp_path, workers=workers)
    assert result["changed"] == 88 and result.get("failed", 0) == 0
    assert all(r["rewrite_count"] == 0 for r in map(json.loads, (tmp_path / "log").read_text().splitlines()))
    assert apply_plan(q, tmp_path / "again", only_under=tmp_path, workers=workers)["changed"] == 0


@pytest.mark.parametrize("var,horizontal", [("msfty", "ht"), ("hfbasin", "ht"), ("unknown", "hm")])
def test_mapping_is_not_applied_blindly_to_other_products(rules, var, horizontal):
    f = Finding(2, "[CMIP7] [COORD011] Registered grid-label recommendation",
                message("g112", horizontal, "glb", MAPPING[horizontal, "glb"], True),
                f"CMIP7.OCE.{var}.tavg-ol-{horizontal}-sea.mon.glb.g112.MODEL.esm-piControl.r1i1p1f1", "/file.nc")
    m = rules.match(f)
    assert m is None or m.rule.fix != "set_reduced_grid_label"
