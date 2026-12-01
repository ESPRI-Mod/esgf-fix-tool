"""The approved duplicate is retired before target collision checks, then unlinked safely."""

import json

import netCDF4
import numpy as np
import pytest
from typer.testing import CliRunner

from esgf_fix_tool.apply import apply_plan
from esgf_fix_tool.batch_write import Batch
from esgf_fix_tool.cli.main import app
from esgf_fix_tool.deduplicate import deduplicate
from esgf_fix_tool.plan import FixPlan, Step
from esgf_fix_tool.plan_preflight import verify_plan


def product(root, grid, period="185001-185912"):
    path = root / "CMIP7" / "ATM" / f"co2mass_tavg-u-hm-u_mon_glb_{grid}_MODEL_1pctCO2_r1i1p1f1_{period}.nc"
    path.parent.mkdir(parents=True, exist_ok=True)
    with netCDF4.Dataset(path, "w") as ds:
        ds.setncatts(dict(variable_id="co2mass", branded_variable="co2mass_tavg-u-hm-u",
                        frequency="mon", grid_label=grid, region="glb", horizontal_label="hm",
                        source_id="MODEL", experiment_id="1pctCO2", variant_label="r1i1p1f1"))
        ds.createDimension("time", 3)
        ds.createDimension("bnds", 2)
        v = ds.createVariable("time", "f8", ("time",))
        v[:] = [15, 45, 75]
        v.units = "days since 1850-01-01"
        v.calendar = "proleptic_gregorian"
        v.bounds = "time_bounds"
        ds.createVariable("time_bounds", "f8", ("time", "bnds"))[:] = [[0, 30], [30, 60], [60, 90]]
        v = ds.createVariable("co2mass", "f8", ("time",), fill_value=1e20, zlib=True, complevel=2)
        v[:] = [1e15, 1.1e15, 1.2e15]
        v.units = "kg"
        v.standard_name = "atmosphere_mass_of_carbon_dioxide"
    return path


def plan(root, *paths):
    return FixPlan("test", "qa", {str(p): [Step("C091", "set_reduced_grid_label", dict(
        source=p.stem.split("_")[4], horizontal="hm", region="glb", target="g010"))]
        for p in paths}, deduplicate_root=str(root / "CMIP7"))


@pytest.mark.parametrize("workers", [1, 2])
@pytest.mark.parametrize("preflight", [False, True])
def test_apply_keeps_g243_corrects_to_g010_then_deletes_g245(tmp_path, monkeypatch, workers, preflight):
    root = tmp_path / "sim"
    keep, discard = product(root, "g243"), product(root, "g245")
    original = {p: p.read_bytes() for p in (keep, discard)}
    q = plan(root, keep, discard)
    if preflight:
        counts = verify_plan(q)
        assert counts["changed_files"] == 1 and counts["cleanup_files"] == 1
        assert str(discard) not in q.files
    inode = keep.stat().st_ino

    def no_rewrite(*args):
        raise AssertionError("Scalar grid metadata correction and unlink require no rewrite")

    monkeypatch.setattr(Batch, "write", no_rewrite)
    result = apply_plan(q, tmp_path / "dry.jsonl", only_under=root, workers=workers, dry_run=True)
    assert result["co2mass_would_delete"] == 1
    assert all(p.read_bytes() == data for p, data in original.items())
    result = apply_plan(q, tmp_path / "apply.jsonl", only_under=root, workers=workers)
    assert result.get("failed", 0) == 0 and result["co2mass_deleted"] == 1 and result["files"] == 1
    target = keep.with_name(keep.name.replace("_g243_", "_g010_"))
    assert target.stat().st_ino == inode and not keep.exists() and not discard.exists()
    with netCDF4.Dataset(target) as ds:
        assert ds.grid_label == "g010"
        np.testing.assert_array_equal(ds["co2mass"][:], [1e15, 1.1e15, 1.2e15])
        assert ds["co2mass"].filters()["complevel"] == 2
    before = target.read_bytes()
    replay = apply_plan(q, tmp_path / "replay.jsonl", only_under=root, workers=workers)
    assert replay.get("failed", 0) == 0 and replay.get("co2mass_deleted", 0) == 0
    assert target.read_bytes() == before and not discard.exists()
    events = [json.loads(line) for line in (tmp_path / "apply.deduplicate.jsonl").read_text().splitlines()]
    deleted = next(e for e in events if e["status"] == "deleted")
    assert deleted["operation"] == "co2mass-grid-deduplication" and deleted["keep"] == [str(target)]


@pytest.mark.parametrize("keeper_grid", ["g243", "g010"])
def test_standalone_cleanup_and_no_qa_findings(tmp_path, keeper_grid):
    root = tmp_path / "sim"
    keep, discard = product(root, keeper_grid), product(root, "g245")
    before = keep.read_bytes()
    q = FixPlan("t", "qa", {}, deduplicate_root=str(root / "CMIP7"))
    result = apply_plan(q, tmp_path / "apply", only_under=root)
    assert result["co2mass_deleted"] == 1
    assert keep.read_bytes() == before and not discard.exists()
    assert not deduplicate(root, tmp_path / "again", only_under=root).get("co2mass_deleted", 0)


@pytest.mark.parametrize("difference", ["values", "mask", "time", "units", "identity", "bounds", "symlink", "ambiguous"])
def test_nonmatching_or_ambiguous_pairs_are_never_deleted(tmp_path, difference):
    root = tmp_path / "sim"
    keep, discard = product(root, "g243"), product(root, "g245")
    if difference == "symlink":
        stash = keep.with_suffix(".original")
        keep.rename(stash)
        keep.symlink_to(stash)
    elif difference == "ambiguous":
        product(root, "g010")
    else:
        with netCDF4.Dataset(keep, "a") as ds:
            if difference == "values":
                ds["co2mass"][1] = 9e15
            elif difference == "mask":
                ds["co2mass"][1] = np.ma.masked
            elif difference == "time":
                ds["time"][1] = 46
            elif difference == "units":
                ds["co2mass"].units = "g"
            elif difference == "identity":
                ds.experiment_id = "other"
            elif difference == "bounds":
                ds["time_bounds"][0, 0] = 1
    before = discard.read_bytes(), keep.read_bytes()
    counts = deduplicate(root, tmp_path / "log", only_under=root, emit=lambda text: None)
    assert counts["co2mass_failed"] == 1
    assert (discard.read_bytes(), keep.read_bytes()) == before


def test_different_period_and_missing_peer_are_not_assumed_duplicates(tmp_path):
    root = tmp_path / "sim"
    keep = product(root, "g243", "185001-194912")
    discard = product(root, "g245", "195001-199912")
    before = {p: p.read_bytes() for p in (keep, discard)}
    result = deduplicate(root, tmp_path / "log", only_under=root)
    assert result["co2mass_missing_keeper"] == 1
    assert all(p.read_bytes() == data for p, data in before.items())


def test_failed_keeper_correction_retains_the_original_g245(tmp_path):
    root = tmp_path / "sim"
    keep, discard = product(root, "g243"), product(root, "g245")
    q = plan(root, keep, discard)
    q.files[str(keep)] = [Step("bad", "does_not_exist", {})]
    before = discard.read_bytes()
    result = apply_plan(q, tmp_path / "log", only_under=root, continue_on_error=True)
    assert result["failed"] == 1 and result["co2mass_failed"] == 1
    assert discard.read_bytes() == before and keep.exists()


def test_matching_masked_samples_are_accepted(tmp_path):
    root = tmp_path / "sim"
    keep, discard = product(root, "g243"), product(root, "g245")
    for path in (keep, discard):
        with netCDF4.Dataset(path, "a") as ds:
            ds["co2mass"][1] = np.ma.masked
    result = deduplicate(root, tmp_path / "log", only_under=root)
    assert result["co2mass_deleted"] == 1 and keep.exists() and not discard.exists()


def test_cli_includes_cleanup_without_diagnostic_rule(tmp_path):
    root = tmp_path / "sim"
    keep, discard = product(root, "g243"), product(root, "g245")
    qa = tmp_path / "qa.json"
    qa.write_text(json.dumps(dict(info=dict(parent_dir=str(root / "CMIP7")), fail={}, error={})))
    output = tmp_path / "plan.json"
    runner = CliRunner()
    result = runner.invoke(app, ["plan", str(qa), "-o", str(output)])
    assert result.exit_code == 0, result.output
    result = runner.invoke(app, ["apply", str(output), "--only-under", str(root), "--fixlog", str(tmp_path / "log")])
    assert result.exit_code == 0, result.output
    assert keep.exists() and not discard.exists()
