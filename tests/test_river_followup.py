"""Exercise the reported river corrections together, through the real catalogue."""

import json

import netCDF4
import numpy as np
import pytest
from test_grid_label_transaction import make as make_grid
from test_missing_ice_passages import make as make_passages

from esgf_fix_tool.apply import apply_plan
from esgf_fix_tool.batch_write import Batch
from esgf_fix_tool.classify import classify
from esgf_fix_tool.cli.catalogues import default_rule_paths
from esgf_fix_tool.plan import FixPlan
from esgf_fix_tool.report import Finding, QAReport
from esgf_fix_tool.ruleset import RuleSet

COMMENTS = {
    "areacellr": "Cell areas for any grid used to report river model variables (may be the same as for atmospheric variables). These cell areas should be defined to enable exact calculation of area integrals (e.g., of vertical fluxes of energy at the surface and top of the atmosphere).",
    "rivi": "water_flux_to_downstream",
    "rivo": "water_flux_from_upstream",
}


def plan(path, dataset, messages):
    findings = [Finding(3, check, message, dataset, str(path)) for check, message in messages]
    result = classify(QAReport(None, {}, findings), RuleSet.load(*default_rule_paths()))
    assert all(item.outcome.value == "fix" for item in result.items)
    return FixPlan.from_classification(result)


@pytest.mark.parametrize("var", COMMENTS)
@pytest.mark.parametrize("reverse_steps", [False, True])
def test_all_reported_river_corrections_share_one_rewrite(tmp_path, monkeypatch, var, reverse_steps):
    path = tmp_path / "river.nc"
    lat = np.arange(89.75, -90., -.5, dtype="f4")
    lon = np.arange(-179.75, 180., .5, dtype="f4")
    dims = ("lat", "lon") if var == "areacellr" else ("time", "lat", "lon")
    shape = (360, 720) if var == "areacellr" else (2, 360, 720)
    values = np.arange(np.prod(shape), dtype="f4").reshape(shape)
    values.flat[7] = 1e20
    with netCDF4.Dataset(path, "w") as ds:
        ds.variable_id = var
        ds.grid_label = "g131"
        ds.temporal_label = "ti" if var == "areacellr" else "tavg"
        for name, size in [("time", 2), ("lat", 360), ("lon", 720), ("nvertex", 2)]:
            ds.createDimension(name, size)
        for name, data, units in [("lat", lat, "degrees_north"), ("lon", lon, "degrees_east")]:
            coord = ds.createVariable(name, "f4", (name,))
            coord[:] = data
            coord.standard_name = "latitude" if name == "lat" else "longitude"
            coord.units = units
            coord.bounds = "bounds_" + name
            edges = np.column_stack((data - .25, data + .25))
            if name == "lat":
                edges = edges[:, ::-1]
            ds.createVariable("bounds_" + name, "f4", (name, "nvertex"))[:] = edges
        ds.createVariable("time", "f8", ("time",))[:] = [1, 2]
        ds["time"].long_name = "Time axis"
        ds["time"].standard_name = "time"
        ds.createVariable(var, "f4", dims, zlib=True, complevel=2, fill_value=1e20)[:] = values
        ds[var].history = "none"
    naming = "[CMIP7] [COORD009] Coordinate bounds naming"
    messages = [
        ("[CMIP7] [COORD005] Coordinate monotonicity and stored direction", "'lat' is strictly decreasing; the required stored_direction is strictly increasing."),
        ("[CMIP7] [COORD006] Coordinate valid range", "'lon' contains -179.75 below required valid_min=0.0. The comparison permits numerical tolerance=0.00035999999999999997."),
        ("[CF-Conventions] appendix_a", f'[Appendix A] Attribute "history" should not be present in non-coordinate data (D) variable "{var}". This attribute may only appear in global attributes (G).'),
        (f"[CMIP7] [ATTR004] Variable '{var}' attribute 'comment' registry expected-term check", f"No variable '{var}' attribute 'comment' is defined, so none of the registered values { [COMMENTS[var]]!r} is included."),
    ]
    for name in ("lat", "lon"):
        messages += [
            (naming, f"'{name}' bounds='bounds_{name}'; the required name is '{name}_bnds'."),
            (naming, f"Bounds variable 'bounds_{name}' uses trailing dimension 'nvertex'; the configured required name is 'bnds'."),
            ("[CMIP7] [COORD001] Coordinate identity and structure", f"'{name}' has storage type 'real'; the required storage type is 'double'."),
            ("[CMIP7] [COORD008] Coordinate bounds", f"'bounds_{name}' has storage type 'real'; the required storage type is 'double'."),
        ]
    if var != "areacellr":
        messages.append(("[CMIP7] [COORD004] Coordinate metadata recommendations", "'time' long_name='Time axis'; the recommended value is 'Time Intervals'."))
    brand = "ti-u-hxy-u.fx" if var == "areacellr" else "tavg-u-hxy-lnd.day"
    q = plan(path, f"CMIP7.SRF.{var}.{brand}.glb.g131.IPSL-CM7A.1pctCO2.r1i1p1f1", messages)
    if reverse_steps:
        q.files[str(path)].reverse()
    writes = []
    write = Batch.write

    def record(batch, output):
        writes.append(output)
        return write(batch, output)

    monkeypatch.setattr(Batch, "write", record)
    before = path.read_bytes()
    assert apply_plan(q, tmp_path / "dry", dry_run=True)["changed"] == 1
    assert path.read_bytes() == before and not writes
    assert apply_plan(q, tmp_path / "log")["changed"] == 1
    assert len(writes) == 1
    with netCDF4.Dataset(path) as ds:
        ds.set_auto_maskandscale(False)
        np.testing.assert_array_equal(ds[var][:], np.roll(np.flip(values, axis=dims.index("lat")), 360, axis=dims.index("lon")))
        for name, expected in [("lat", lat[::-1]), ("lon", np.arange(.25, 360., .5))]:
            np.testing.assert_array_equal(ds[name][:], expected)
            assert ds[name].dtype == np.dtype("f8")
            assert ds[name].bounds == name + "_bnds"
            assert ds[name + "_bnds"].dtype == np.dtype("f8")
            assert ds[name + "_bnds"].dimensions == (name, "bnds")
            np.testing.assert_array_equal(ds[name + "_bnds"][:], np.column_stack((expected - .25, expected + .25)))
        assert "nvertex" not in ds.dimensions
        assert not {"bounds_lat", "bounds_lon"} & ds.variables.keys()
        assert ds[var].comment == COMMENTS[var] and "history" not in ds[var].ncattrs()
        assert ds[var].filters()["complevel"] == 2
        if var != "areacellr":
            assert ds["time"].long_name == "Time Intervals"
    after = path.read_bytes()
    assert apply_plan(q, tmp_path / "replay")["changed"] == 0
    assert path.read_bytes() == after and len(writes) == 1


@pytest.mark.parametrize("source", ["g243", "g245"])
@pytest.mark.parametrize("sync_only", [False, True])
def test_cm7_co2mass_grid_and_filename_change_together(tmp_path, source, sync_only):
    path = tmp_path / f"co2mass_tavg-u-hm-u_mon_glb_{source}_IPSL-CM7A_1pctCO2_r1i1p1f1_185001-194912.nc"
    make_grid(path, "co2mass", "u", source, "hm", "glb", "g010")
    if sync_only:
        with netCDF4.Dataset(path, "a") as ds:
            ds.grid_label = "g010"
        check = "[CMIP7] [ATTR005] Consistency: Filename vs Global Attributes"
        message = f"Filename component 'grid_label' ('{source}') does not match global attribute ('g010')."
    else:
        check = "[CMIP7] [COORD011] Registered grid-label recommendation"
        message = f"The file uses grid_label='{source}', but for horizontal_label='hm' and region='glb' it is recommended to use the registered grid_label='g010'."
    dataset = f"CMIP7.ATM.co2mass.tavg-u-hm-u.mon.glb.{source}.IPSL-CM7A.1pctCO2.r1i1p1f1"
    q = plan(path, dataset, [(check, message)])
    inode = path.stat().st_ino
    assert apply_plan(q, tmp_path / "log")["changed"] == 1
    target = path.with_name(path.name.replace(f"_{source}_", "_g010_"))
    assert not path.exists() and target.stat().st_ino == inode
    with netCDF4.Dataset(target) as ds:
        assert ds.grid_label == "g010"
        np.testing.assert_array_equal(ds["co2mass"][:], [0, 1])
    assert json.loads((tmp_path / "log").read_text())["rewrite_count"] == 0
    assert apply_plan(q, tmp_path / "again")["changed"] == 0


@pytest.mark.parametrize("var", ["siareaacrossline", "simassacrossline", "sisnmassacrossline"])
def test_legacy_passage_spelling_is_fixed_in_place(tmp_path, monkeypatch, var):
    path = tmp_path / "passage.nc"
    raw, filters, chunks = make_passages(path, var, "NETCDF4")
    old_labels = ["fram_strait", "canadian_archipelego", "barents_opening", "bering_strait"]
    with netCDF4.Dataset(path, "a") as ds:
        ds.grid_label = "g014"
        ds.createDimension("strlen", 21)
        v = ds.createVariable("sector", "S1", ("line", "strlen"))
        data = np.full((4, 21), b" ", dtype="S1")
        for row, label in zip(data, old_labels):
            row[:len(label)] = np.frombuffer(label.encode(), dtype="S1")
        v[:] = data
        v.standard_name = "region"
        v.long_name = "ocean passage"
        ds[var].coordinates = "sector"
    q = plan(path, f"CMIP7.OCE.{var}.tavg-u-ht-u.mon.glb.g014.IPSL-CM7A.1pctCO2.r1i1p1f1", [(
        "[CMIP7] [COORD007] Requested coordinate values",
        f"'sector' is missing requested label(s) ['canadian_archipelago']; found {old_labels!r}. Additional labels and any label order are allowed.",
    )])

    def refuse(*args):
        raise AssertionError("A spelling correction must not rewrite the science field")

    monkeypatch.setattr(Batch, "write", refuse)
    inode = path.stat().st_ino
    assert apply_plan(q, tmp_path / "log")["changed"] == 1
    assert path.stat().st_ino == inode
    with netCDF4.Dataset(path) as ds:
        ds.set_auto_maskandscale(False)
        ds.set_auto_chartostring(False)
        labels = [r.tobytes().decode().rstrip() for r in ds["sector"][:]]
        assert labels == ["fram_strait", "canadian_archipelago", "barents_opening", "bering_strait"]
        assert ds[var][:].tobytes() == raw
        assert ds[var].filters() == filters and ds[var].chunking() == chunks
    assert apply_plan(q, tmp_path / "again")["changed"] == 0


def test_two_co2mass_source_grids_cannot_overwrite_each_other(tmp_path):
    files = {}
    originals = {}
    for source in ("g243", "g245"):
        path = tmp_path / f"co2mass_tavg-u-hm-u_mon_glb_{source}_IPSL-CM7A_1pctCO2_r1i1p1f1_185001-194912.nc"
        step = make_grid(path, "co2mass", "u", source, "hm", "glb", "g010")
        files[str(path)] = [step]
        originals[path] = path.read_bytes()
    q = FixPlan("t", "qa", files)
    with pytest.raises((ValueError, FileExistsError), match="(?i)collision|same|target|destination|overwrite"):
        apply_plan(q, tmp_path / "log")
    assert all(path.read_bytes() == raw for path, raw in originals.items())
    assert not list(tmp_path.glob("*_g010_*.nc"))
