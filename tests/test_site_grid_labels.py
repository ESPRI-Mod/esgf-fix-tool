"""Site grid labels are metadata edits and compose with existing filename/layout fixes."""

import json

import netCDF4
import numpy as np
import pytest

from esgf_fix_tool.apply import _rename_request, apply_plan
from esgf_fix_tool.batch_write import Batch
from esgf_fix_tool.classify import classify
from esgf_fix_tool.cli.catalogues import default_rule_paths
from esgf_fix_tool.plan import FixPlan, Step
from esgf_fix_tool.report import Finding, QAReport
from esgf_fix_tool.ruleset import RuleSet

PRODUCTS = [('ATM', 'ccb', 'tpt-u-hs-u', 1),
 ('ATM', 'cct', 'tpt-u-hs-u', 1),
 ('ATM', 'ci', 'tpt-u-hs-u', 1),
 ('ATM', 'cl', 'tpt-al-hs-u', 2),
 ('ATM', 'cli', 'tpt-al-hs-u', 2),
 ('ATM', 'clivi', 'tpt-u-hs-u', 1),
 ('ATM', 'clt', 'tpt-u-hs-u', 1),
 ('ATM', 'clw', 'tpt-al-hs-u', 2),
 ('ATM', 'clwvi', 'tpt-u-hs-u', 1),
 ('ATM', 'edt', 'tpt-al-hs-u', 2),
 ('ATM', 'evspsbl', 'tpt-u-hs-u', 1),
 ('ATM', 'evu', 'tpt-al-hs-u', 2),
 ('ATM', 'hfls', 'tpt-u-hs-u', 1),
 ('ATM', 'hfss', 'tpt-u-hs-u', 1),
 ('ATM', 'hur', 'tpt-al-hs-u', 2),
 ('ATM', 'hurs', 'tpt-h2m-hs-u', 1),
 ('ATM', 'hus', 'tpt-al-hs-u', 2),
 ('ATM', 'huss', 'tpt-h2m-hs-u', 1),
 ('ATM', 'mc', 'tpt-alh-hs-u', 2),
 ('ATM', 'pfull', 'tpt-al-hs-u', 2),
 ('ATM', 'phalf', 'tpt-alh-hs-u', 2),
 ('ATM', 'pr', 'tpt-u-hs-u', 1),
 ('ATM', 'prc', 'tpt-u-hs-u', 1),
 ('ATM', 'prsn', 'tpt-u-hs-u', 1),
 ('ATM', 'prw', 'tpt-u-hs-u', 1),
 ('ATM', 'ps', 'tpt-u-hs-u', 1),
 ('ATM', 'psl', 'tpt-u-hs-u', 1),
 ('ATM', 'reffclic', 'tpt-al-hs-ccl', 2),
 ('ATM', 'reffclis', 'tpt-al-hs-scl', 2),
 ('ATM', 'reffclwc', 'tpt-al-hs-ccl', 2),
 ('ATM', 'reffclws', 'tpt-al-hs-scl', 2),
 ('ATM', 'rld', 'tpt-alh-hs-u', 2),
 ('ATM', 'rldcs', 'tpt-alh-hs-u', 2),
 ('ATM', 'rlds', 'tpt-u-hs-u', 1),
 ('ATM', 'rldscs', 'tpt-u-hs-u', 1),
 ('ATM', 'rlu', 'tpt-alh-hs-u', 2),
 ('ATM', 'rlucs', 'tpt-alh-hs-u', 2),
 ('ATM', 'rlus', 'tpt-u-hs-u', 1),
 ('ATM', 'rlut', 'tpt-u-hs-u', 1),
 ('ATM', 'rlutcs', 'tpt-u-hs-u', 1),
 ('ATM', 'rsd', 'tpt-alh-hs-u', 2),
 ('ATM', 'rsdcs', 'tpt-alh-hs-u', 2),
 ('ATM', 'rsds', 'tpt-u-hs-u', 1),
 ('ATM', 'rsdscs', 'tpt-u-hs-u', 1),
 ('ATM', 'rsdt', 'tpt-u-hs-u', 1),
 ('ATM', 'rsu', 'tpt-alh-hs-u', 2),
 ('ATM', 'rsucs', 'tpt-alh-hs-u', 2),
 ('ATM', 'rsus', 'tpt-u-hs-u', 1),
 ('ATM', 'rsuscs', 'tpt-u-hs-u', 1),
 ('ATM', 'rsut', 'tpt-u-hs-u', 1),
 ('ATM', 'rsutcs', 'tpt-u-hs-u', 1),
 ('ATM', 'rtmt', 'tpt-u-hs-u', 1),
 ('ATM', 'sci', 'tpt-u-hs-u', 1),
 ('ATM', 'sfcWind', 'tpt-h10m-hs-u', 1),
 ('ATM', 'ta', 'tpt-al-hs-u', 2),
 ('ATM', 'tas', 'tpt-h2m-hs-u', 1),
 ('ATM', 'tauu', 'tpt-u-hs-u', 1),
 ('ATM', 'tauv', 'tpt-u-hs-u', 1),
 ('ATM', 'tnhus', 'tpt-al-hs-u', 2),
 ('ATM', 'tnhusa', 'tpt-al-hs-u', 2),
 ('ATM', 'tnhusc', 'tpt-al-hs-u', 2),
 ('ATM', 'tnhusd', 'tpt-al-hs-u', 2),
 ('ATM', 'tnhusmp', 'tpt-al-hs-u', 2),
 ('ATM', 'tnhuspbl', 'tpt-al-hs-u', 2),
 ('ATM', 'tnhusscp', 'tpt-al-hs-u', 2),
 ('ATM', 'tnhusscpbl', 'tpt-al-hs-u', 2),
 ('ATM', 'tnt', 'tpt-al-hs-u', 2),
 ('ATM', 'tnta', 'tpt-al-hs-u', 2),
 ('ATM', 'tntc', 'tpt-al-hs-u', 2),
 ('ATM', 'tntd', 'tpt-al-hs-u', 2),
 ('ATM', 'tntmp', 'tpt-al-hs-u', 2),
 ('ATM', 'tntpbl', 'tpt-al-hs-u', 2),
 ('ATM', 'tntr', 'tpt-al-hs-u', 2),
 ('ATM', 'tntrlcs', 'tpt-al-hs-u', 2),
 ('ATM', 'tntrscs', 'tpt-al-hs-u', 2),
 ('ATM', 'tntscp', 'tpt-al-hs-u', 2),
 ('ATM', 'tntscpbl', 'tpt-al-hs-u', 2),
 ('ATM', 'ts', 'tpt-u-hs-u', 1),
 ('ATM', 'ua', 'tpt-al-hs-u', 2),
 ('ATM', 'uas', 'tpt-h10m-hs-u', 1),
 ('ATM', 'va', 'tpt-al-hs-u', 2),
 ('ATM', 'vas', 'tpt-h10m-hs-u', 1),
 ('ATM', 'wap', 'tpt-al-hs-u', 2),
 ('ATM', 'zg', 'tpt-al-hs-u', 2),
 ('SRF', 'evspsbl', 'tpt-u-hs-u', 1)]


def create(path, var, brand, *, vertical_order="last", frequency="subhr"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with netCDF4.Dataset(path, "w") as ds:
        ds.setncatts(dict(variable_id=var, branded_variable=f"{var}_{brand}", branding_suffix=brand,
                         horizontal_label="hs", region="glb", frequency=frequency, grid_label="g111"))
        ds.createDimension("time", 3)
        ds.createDimension("site", 4)
        dims = ("time", "site")
        if brand.split("-")[1] in ("al", "alh"):
            ds.createDimension("lev", 2)
            dims = ("time", "site", "lev") if vertical_order == "last" else ("time", "lev", "site")
            ds.createVariable("lev", "f8", ("lev",))[:] = [1, 2]
        ds.createVariable("site", "i4", ("site",))[:] = [1, 2, 3, 4]
        for name in ("lat", "lon"):
            ds.createVariable(name, "f8", ("site",))[:] = [10, 20, 30, 40]
        ds.createVariable("time", "f8", ("time",))[:] = [1, 2, 3]
        v = ds.createVariable(var, "f4", dims, fill_value=1e20, zlib=True, complevel=2)
        data = np.arange(v.size, dtype="f4").reshape(v.shape)
        data.flat[1] = 1e20
        v[:] = data
        v.history = "remove only when selected"
    return snapshot(path)


def snapshot(path):
    with netCDF4.Dataset(path) as ds:
        ds.set_auto_maskandscale(False)
        return {name: (v[:].tobytes(), v.dimensions, v.dtype, v.filters(), v.chunking()) for name, v in ds.variables.items()}


def selected(path, realm, var, brand, *, explicit=False, source="g111", frequency="subhr"):
    if explicit:
        check = "[CMIP7] [ATTR005] Consistency: Filename vs Global Attributes"
        message = f"Filename component 'grid_label' ('{source}') does not match global attribute ('g013')."
    else:
        check = "[CMIP7] [COORD011] Registered grid-label recommendation"
        message = (f"The file uses grid_label='{source}' for horizontal_label='hs' and region='glb'. "
                   "Reusing the parent grid_label is permitted for this reduced output. It is, however, "
                   "recommended to use the registered grid_label='g013'.")
    ds = f"CMIP7.{realm}.{var}.{brand}.{frequency}.glb.{source}.MODEL.any-experiment.r1i1p1f1"
    result = classify(QAReport(None, {}, [Finding(2, check, message, ds, str(path))]), RuleSet.load(*default_rule_paths()))
    assert result.items[0].outcome.value == "fix"
    assert result.items[0].match.rule.id == ("C097" if explicit else "C091")
    return FixPlan.from_classification(result)


@pytest.mark.parametrize("realm,var,brand,count", PRODUCTS)
def test_each_reported_site_product_changes_only_grid_attribute_and_basename(tmp_path, monkeypatch, realm, var, brand, count):
    path = tmp_path / f"{var}_{brand}_subhr_glb_g111_MODEL_any-experiment_r1i1p1f1_197901010030-202201010000.nc"
    before = create(path, var, brand)
    q = selected(path, realm, var, brand)
    inode, raw = path.stat().st_ino, path.read_bytes()

    def refuse(*args):
        raise AssertionError("A grid-label update must not rewrite site data")

    monkeypatch.setattr(Batch, "write", refuse)
    assert apply_plan(q, tmp_path / "dry", dry_run=True)["changed"] == 1
    assert path.read_bytes() == raw
    assert apply_plan(q, tmp_path / "log")["changed"] == 1
    target = path.with_name(path.name.replace("_g111_", "_g013_"))
    assert not path.exists() and target.stat().st_ino == inode
    assert snapshot(target) == before
    with netCDF4.Dataset(target) as ds:
        assert ds.grid_label == "g013"
    assert apply_plan(q, tmp_path / "again")["changed"] == 0


@pytest.mark.parametrize("workers", [1, 4])
def test_131_reported_files_normalize_without_deleting_the_hs_component_copies(tmp_path, workers):
    files = {}
    for realm, var, brand, count in PRODUCTS:
        for i in range(count):
            path = tmp_path / "CMIP7" / realm / f"{var}_{brand}_subhr_glb_g111_MODEL_any-experiment_r1i1p1f1_{1979 + i}01010030-{2004 + i}01010000.nc"
            create(path, var, brand)
            files.update(selected(path, realm, var, brand).files)
    assert len(files) == 131
    q = FixPlan("t", "qa", files, deduplicate_root=str(tmp_path / "CMIP7"))
    result = apply_plan(q, tmp_path / "log", only_under=tmp_path, workers=workers)
    assert result["changed"] == 131 and result.get("failed", 0) == 0
    assert len(list(tmp_path.rglob("*.nc"))) == 131
    assert all(p.name.split("_")[4] == "g013" for p in tmp_path.rglob("*.nc"))
    assert all(r["rewrite_count"] == 0 for r in map(json.loads, (tmp_path / "log").read_text().splitlines()))


@pytest.mark.parametrize("source", ["g111", "g112", "g243", "g245"])
def test_explicit_filename_sync_and_other_site_frequencies_are_supported(tmp_path, source):
    path = tmp_path / f"ta_tpt-al-hs-u_1hr_glb_{source}_MODEL_other_r1i1p1f1_197901010030-202201010000.nc"
    create(path, "ta", "tpt-al-hs-u", frequency="1hr")
    with netCDF4.Dataset(path, "a") as ds:
        ds.grid_label = "g013"
    q = selected(path, "ATM", "ta", "tpt-al-hs-u", explicit=True, source=source, frequency="1hr")
    assert apply_plan(q, tmp_path / "log")["changed"] == 1
    assert path.with_name(path.name.replace(f"_{source}_", "_g013_")).exists()


@pytest.mark.parametrize("layout", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
def test_grid_timestamp_and_optional_layout_fixes_share_one_final_name(tmp_path, layout, reverse):
    path = tmp_path / "cl_tpt-al-hs-u_subhr_glb_g111_MODEL_other_r1i1p1f1_19790101003000-20040101000000.nc"
    before = create(path, "cl", "tpt-al-hs-u", vertical_order="middle")
    q = selected(path, "ATM", "cl", "tpt-al-hs-u")
    q.files[str(path)].append(Step("C127", "trim_filename_seconds", {"source": "19790101003000-20040101000000"}))
    if layout:
        q.files[str(path)].append(Step("C126", "fix_data_layout", dict(var="cl", target_order=["time", "site", "lev"])))
    if reverse:
        q.files[str(path)].reverse()
    original = path.read_bytes()
    apply_plan(q, tmp_path / "dry", dry_run=True)
    assert path.read_bytes() == original
    assert apply_plan(q, tmp_path / "log")["changed"] == 1
    target = tmp_path / "cl_tpt-al-hs-u_subhr_glb_g013_MODEL_other_r1i1p1f1_197901010030-200401010000.nc"
    assert target.exists() and not path.exists()
    with netCDF4.Dataset(target) as ds:
        assert ds.grid_label == "g013"
        ds.set_auto_maskandscale(False)
        raw = np.frombuffer(before["cl"][0], dtype="f4").reshape(3, 2, 4)
        expected = raw.transpose(0, 2, 1) if layout else raw
        np.testing.assert_array_equal(ds["cl"][:], expected)
    record = json.loads((tmp_path / "log").read_text())
    assert record["rewrite_count"] == int(layout)
    assert record["final_file"] == record["drs_rename"]["target"] == str(target)
    assert apply_plan(q, tmp_path / "again")["changed"] == 0


def test_conflicting_time_range_proposals_remain_rejected(tmp_path):
    path = tmp_path / "cl_tpt-al-hs-u_subhr_glb_g111_MODEL_other_r1i1p1f1_197901010030-202201010000.nc"
    steps = [Step("C125", "sync_filename_time_range", dict(source="197901010030-202201010000", target=f"197901010030-{end}01010000")) for end in (2020, 2021)]
    with pytest.raises(ValueError, match="Conflicting filename synchronizations"):
        _rename_request(path, steps)


def test_failed_site_guard_never_renames_a_file_to_g013(tmp_path):
    path = tmp_path / "cl_tpt-al-hs-u_subhr_glb_g111_MODEL_other_r1i1p1f1_19790101003000-20040101000000.nc"
    create(path, "cl", "tpt-al-hs-u")
    with netCDF4.Dataset(path, "a") as ds:
        ds.renameDimension("site", "not_a_site")
    q = selected(path, "ATM", "cl", "tpt-al-hs-u")
    q.files[str(path)] += [Step("C127", "trim_filename_seconds", dict(source="19790101003000-20040101000000")),
                           Step("C001", "drop_variable_histories", {})]
    stats = apply_plan(q, tmp_path / "log", continue_on_error=True)
    assert stats["failed"] == 1 and path.exists()
    with netCDF4.Dataset(path) as ds:
        assert ds.grid_label == "g111" and "history" not in ds["cl"].ncattrs()
    assert not list(tmp_path.glob("*_g013_*.nc"))
