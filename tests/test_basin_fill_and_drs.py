"""CMIP7's integer basin fill and the ice-passage typo work on published DRS files."""

import json

import netCDF4
import numpy as np
import pytest
from test_basin_mask import make
from test_missing_ice_passages import make as make_passages

from esgf_fix_tool.apply import apply_plan
from esgf_fix_tool.batch_write import Batch
from esgf_fix_tool.classify import classify
from esgf_fix_tool.cli.catalogues import default_rule_paths
from esgf_fix_tool.plan import FixPlan
from esgf_fix_tool.report import Finding, QAReport
from esgf_fix_tool.ruleset import RuleSet


@pytest.mark.parametrize("drs", [False, True])
@pytest.mark.parametrize("shape", [(332, 362), (331, 360)])
@pytest.mark.parametrize("fmt", ["NETCDF4", "NETCDF4_CLASSIC", "NETCDF3_64BIT_OFFSET"])
def test_legacy_integer_fill_migrates_in_one_atomic_rewrite(tmp_path, monkeypatch, drs, shape, fmt):
    brand = "basin_ti-u-hxy-u"
    filename = brand + "_fx_glb_g112_MODEL_piControl-spinup_r1i1p1f1.nc"
    directory = (tmp_path / "CMIP7/CMIP/IPSL/MODEL/piControl-spinup/r1i1p1f1/glb/fx/basin/ti-u-hxy-u/g112/v20261117") if drs else tmp_path
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / filename
    values, mask = make(path, fmt=fmt, dtype="i4", shape=shape, fill=np.int32(-2147483647))
    with netCDF4.Dataset(path, "a") as ds:
        ds["basin"].comment = "Preserve the original scientific comment"
        ds["basin"].valid_range = np.array([0, 10], dtype="i4")
    with netCDF4.Dataset(path) as ds:
        coords = {n: v[:].tobytes() for n, v in ds.variables.items() if n != "basin"}
        filters, chunks = ds["basin"].filters(), ds["basin"].chunking()
    dataset = ("CMIP7.CMIP.IPSL.MODEL.piControl-spinup.r1i1p1f1.glb.fx.basin.ti-u-hxy-u.g112.v20261117" if drs else
               "CMIP7.OCE.basin.ti-u-hxy-u.fx.glb.g112.MODEL.piControl-spinup.r1i1p1f1")
    findings = [Finding(3, f"[CMIP7] [ATTR004] Variable 'basin' attribute '{attr}' constant check",
                        "Expected '-999', got '-2147483647'.", dataset, str(path))
                for attr in ("_FillValue", "missing_value")]
    result = classify(QAReport(None, {}, findings), RuleSet.load(*default_rule_paths()))
    assert all(i.match and i.match.rule.id == "C101" and i.outcome.value == "fix" for i in result.items)
    q = FixPlan.from_classification(result)
    assert len(q.files[str(path)]) == 1
    writes = []
    writer = Batch.write
    original = path.read_bytes()

    def record(batch, output):
        assert path.read_bytes() == original
        writes.append(output)
        return writer(batch, output)

    monkeypatch.setattr(Batch, "write", record)
    assert apply_plan(q, tmp_path / "dry", dry_run=True)["changed"] == 1
    assert path.read_bytes() == original and not writes
    assert apply_plan(q, tmp_path / "log")["changed"] == 1 and len(writes) == 1
    with netCDF4.Dataset(path) as ds:
        v = ds["basin"]
        assert v.dtype == np.dtype("i4")
        for attr in ("_FillValue", "missing_value"):
            assert np.asarray(v.getncattr(attr)).dtype == np.dtype("i4")
            assert v.getncattr(attr) == -999
        np.testing.assert_array_equal(np.ma.getmaskarray(v[:]), mask)
        np.testing.assert_array_equal(v[:][~mask], values[~mask])
        assert v.units == "1" and v.comment == "Preserve the original scientific comment"
        np.testing.assert_array_equal(v.valid_range, [0, 10])
        np.testing.assert_array_equal(v.flag_values, np.arange(11, dtype="i4"))
        assert v.filters() == filters and v.chunking() == chunks
        assert all(ds[n][:].tobytes() == raw for n, raw in coords.items())
        v.set_auto_maskandscale(False)
        assert np.all(v[:][mask] == -999) and not np.any(v[:] == -2147483647)
    after = path.read_bytes()
    assert apply_plan(q, tmp_path / "again")["changed"] == 0
    assert path.read_bytes() == after and len(writes) == 1


def test_old_missing_value_samples_are_recoded_without_recreating_correct_fill(tmp_path, monkeypatch):
    from esgf_fix_tool.plan import Step

    path = tmp_path / "data.nc"
    values, mask = make(path, dtype="i4", fill=np.int32(-999))
    with netCDF4.Dataset(path, "a") as ds:
        ds["basin"].missing_value = np.int32(-2147483647)
        ds["basin"].set_auto_maskandscale(False)
        ds["basin"][0, 0] = -2147483647
    inode = path.stat().st_ino

    def forbid(*args):
        raise AssertionError("An unchanged _FillValue allows direct sample/attribute updates")

    monkeypatch.setattr(Batch, "write", forbid)
    q = FixPlan("t", "qa", {str(path): [Step("C101", "convert_basin_region_mask", {})]})
    assert apply_plan(q, tmp_path / "log")["changed"] == 1 and path.stat().st_ino == inode
    with netCDF4.Dataset(path) as ds:
        np.testing.assert_array_equal(np.ma.getmaskarray(ds["basin"][:]), mask)
        np.testing.assert_array_equal(ds["basin"][:][~mask], values[~mask])
        assert ds["basin"]._FillValue == ds["basin"].missing_value == -999
    assert apply_plan(q, tmp_path / "again")["changed"] == 0


@pytest.mark.parametrize("dataset", [
    "CMIP7.OCE.hfbasin.tavg-u-hyb-sea.mon.glb.g112.MODEL.exp.r1i1p1f1",
    "CMIP7.CMIP.IPSL.MODEL.exp.r1i1p1f1.glb.mon.hfbasin.tavg-u-hyb-sea.g112.v20261117",
    "CMIP7.OCE.basin.tavg-u-hxy-u.mon.glb.g112.MODEL.exp.r1i1p1f1",
])
def test_other_products_and_basin_axes_do_not_select_mask_fill_recipe(dataset):
    f = Finding(3, "[CMIP7] [ATTR004] Variable 'basin' attribute '_FillValue' constant check",
                "Expected '-999', got '-2147483647'.", dataset, "/file.nc")
    m = RuleSet.load(*default_rule_paths()).match(f)
    assert m is None or m.rule.fix != "convert_basin_region_mask"


@pytest.mark.parametrize("var", ["siareaacrossline", "simassacrossline", "sisnmassacrossline"])
def test_existing_sector_fix_applies_to_the_reported_drs_datasets(tmp_path, monkeypatch, var):
    directory = tmp_path / f"CMIP7/CMIP/IPSL/IPSL-CM6-ESMCO2/piControl-spinup/r1i1p1f1/glb/mon/{var}/tavg-u-ht-u/g014/v20261117"
    directory.mkdir(parents=True)
    path = directory / f"{var}_tavg-u-ht-u_mon_glb_g014_IPSL-CM6-ESMCO2_piControl-spinup_r1i1p1f1_185001-186912.nc"
    raw, filters, chunks = make_passages(path, var, "NETCDF4")
    labels = ["fram_strait", "canadian_archipelego", "barents_opening", "bering_strait"]
    with netCDF4.Dataset(path, "a") as ds:
        ds.grid_label = "g014"
        ds.createDimension("strlen", 21)
        v = ds.createVariable("sector", "S1", ("line", "strlen"))
        data = np.full((4, 21), b" ", dtype="S1")
        for row, label in zip(data, labels):
            row[:len(label)] = np.frombuffer(label.encode(), dtype="S1")
        v[:] = data
        v.standard_name = "region"
        v.long_name = "ocean passage"
        ds[var].coordinates = "sector"
    dataset = f"CMIP7.CMIP.IPSL.IPSL-CM6-ESMCO2.piControl-spinup.r1i1p1f1.glb.mon.{var}.tavg-u-ht-u.g014.v20261117"
    finding = Finding(3, "[CMIP7] [COORD007] Requested coordinate values",
                      f"'sector' is missing requested label(s) ['canadian_archipelago']; found {labels!r}. Additional labels and any label order are allowed.", dataset, str(path))
    result = classify(QAReport(None, {}, [finding]), RuleSet.load(*default_rule_paths()))
    assert result.items[0].match.rule.id == "C105"
    q = FixPlan.from_classification(result)

    def forbid(*args):
        raise AssertionError("Fixing an existing label must not rewrite the science field")

    monkeypatch.setattr(Batch, "write", forbid)
    inode = path.stat().st_ino
    assert apply_plan(q, tmp_path / "log")["changed"] == 1 and path.stat().st_ino == inode
    with netCDF4.Dataset(path) as ds:
        ds.set_auto_maskandscale(False)
        ds.set_auto_chartostring(False)
        actual = [r.tobytes().decode().rstrip() for r in ds["sector"][:]]
        assert actual == ["fram_strait", "canadian_archipelago", "barents_opening", "bering_strait"]
        assert ds[var][:].tobytes() == raw
        assert ds[var].filters() == filters and ds[var].chunking() == chunks
    assert json.loads((tmp_path / "log").read_text())["rewrite_count"] == 0
    assert apply_plan(q, tmp_path / "again")["changed"] == 0
