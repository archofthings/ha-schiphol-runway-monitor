"""Self-check for the pure helpers in coordinator.py.

Runs without Home Assistant installed: `python3 tests/test_coordinator.py` (or pytest).
"""
import importlib
import sys
import types
from datetime import datetime, timezone
from pathlib import Path

# Stub the Home Assistant / aiohttp imports; the helpers under test don't use them.
for name in [
    "aiohttp",
    "homeassistant",
    "homeassistant.core",
    "homeassistant.helpers",
    "homeassistant.helpers.aiohttp_client",
    "homeassistant.helpers.storage",
    "homeassistant.helpers.update_coordinator",
]:
    sys.modules.setdefault(name, types.ModuleType(name))
sys.modules["homeassistant.core"].HomeAssistant = object
sys.modules["homeassistant.helpers.aiohttp_client"].async_get_clientsession = None
sys.modules["homeassistant.helpers.storage"].Store = None
_uc = sys.modules["homeassistant.helpers.update_coordinator"]
_uc.DataUpdateCoordinator = type("DUC", (), {"__class_getitem__": classmethod(lambda c, _: c)})
_uc.UpdateFailed = type("UpdateFailed", (Exception,), {})

# Register the package without running its __init__ (which needs the full HA core).
_pkg = types.ModuleType("schiphol_runways")
_pkg.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components" / "schiphol_runways")]
sys.modules["schiphol_runways"] = _pkg
c = importlib.import_module("schiphol_runways.coordinator")


def test_runway_states_including_both():
    r = c._build_runway_states({"landing": ["18C"], "takeoff": ["24"]})
    assert r["18C/36C"]["state"] == c.STATE_INBOUND
    assert r["06/24"]["state"] == c.STATE_OUTBOUND
    r = c._build_runway_states({"landing": ["27"], "takeoff": ["27"]})
    assert r["09/27"]["state"] == c.STATE_BOTH
    assert r["09/27"]["landing_heading"] == "27" and r["09/27"]["takeoff_heading"] == "27"
    assert r["04/22"]["state"] == c.STATE_NOT_IN_USE


def test_casper_active():
    # real answer 2026-12-17: takeoff_1 is a number; must still match runway 24
    periods = [
        {"t_start": 1797408552000, "t_end": 1797414335000, "landing_1": "36R", "takeoff_1": "36L"},
        {"t_start": 1797494638000, "t_end": 1797497374000, "landing_1": "18R",
         "takeoff_1": 24, "takeoff_2": "18L", "landing_2": None},
    ]
    now = datetime.fromtimestamp(1797496000, timezone.utc)
    assert c._casper_active(periods, now) == {"landing": ["18R"], "takeoff": ["24", "18L"]}
    # now past every period -> the latest one, not the first
    later = datetime.fromtimestamp(1797500000, timezone.utc)
    assert c._casper_active(periods[::-1], later)["landing"] == ["18R"]
    assert c._casper_active([{"t_start": 0, "t_end": 1, "takeoff_1": 6}], now)["takeoff"] == ["06"]
    assert c._casper_active([], now) == {"landing": [], "takeoff": []}


def _state(lon, lat, alt, on_ground, track, vrate, speed=None):
    # OpenSky state vector: only the fields classify() reads are filled in
    return [None, None, None, None, None, lon, lat, alt, on_ground, speed, track, vrate, None, alt]


def test_opensky_classify():
    o = importlib.import_module("schiphol_runways.opensky")
    # real sightings from 2026-12-09: EJU69CR on short final 27, KLM1629 climbing out of 24
    assert o.classify(_state(4.8022, 52.3186, 76.2, False, 267.63, -3.25)) == ("landing", "27")
    assert o.classify(_state(4.7459, 52.2922, 152.4, False, 236.31, 12.03)) == ("takeoff", "24")
    assert o.classify(_state(4.755, 52.3143, None, True, 101.25, None)) is None  # taxiing
    # 5 km north of 18R, heading south, descending -> landing 18R (not 18C, 1.9 km east)
    assert o.classify(_state(4.7124, 52.4077, 300, False, 183, -3.5)) == ("landing", "18R")
    # 3 km out on the 24 final also lies near the 22 centreline: must resolve to 24, not 22
    assert o.classify(_state(4.8189, 52.3190, 160, False, 238, -3.5)) == ("landing", "24")
    # aligned with 22 but far above the glide path (e.g. turning onto another final) -> ignored
    assert o.classify(_state(4.8189, 52.3190, 900, False, 221, -3.5)) is None
    # same spot but cruising level -> ignored
    assert o.classify(_state(4.7124, 52.4077, 300, False, 183, 0)) is None
    # real 2026-12-09: IGO53C lifting off 36L (vrate 0.33, too flat) -> nothing; KLM939 turning
    # 18 deg off the 36L track while still climbing -> still a 36L takeoff
    assert o.classify(_state(4.7102, 52.3438, 45.72, False, 3.21, 0.33)) is None
    assert o.classify(_state(4.7163, 52.4131, 900, False, 21, 15)) == ("takeoff", "36L")
    # climbing over the 18L strip 35 deg off its heading (e.g. a 24 departure turning left):
    # was an 18L takeoff, now takeoffs must be within 15 deg while over the runway
    assert o.classify(_state(4.7760, 52.3000, 80, False, 215, 8)) != ("takeoff", "18L")
    # fast ground run on 36C (VLG7902 rollout, 48 m/s) -> roll; slow -> nothing
    assert o.classify(_state(4.7389, 52.3187, None, True, 2.81, None, 48.36)) == ("roll", "36C")
    assert o.classify(_state(4.7389, 52.3187, None, True, 2.81, None, 15)) is None


def test_opensky_window():
    o = importlib.import_module("schiphol_runways.opensky")
    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    seen = {("landing", "27"): now - o.SEEN_WINDOW * 2, ("takeoff", "24"): now}
    assert o.active_runways(seen, now) == {"landing": [], "takeoff": ["24"]}
    assert ("landing", "27") not in seen
    # takeoffs are kept longer than landings
    seen = {("takeoff", "24"): now - o.SEEN_WINDOW * 1.5}
    assert o.active_runways(seen, now)["takeoff"] == ["24"]
    # a roll counts as takeoff only where nothing lands
    seen = {("landing", "36C"): now, ("roll", "36C"): now, ("roll", "24"): now}
    assert o.active_runways(seen, now) == {"landing": ["36C"], "takeoff": ["24"]}
    # with an account: one poll is not enough, two are; and 10 min expiry for takeoffs too
    seen = {("takeoff", "18L"): now, ("takeoff", "24"): now}
    hits = {("takeoff", "18L"): 1, ("takeoff", "24"): 2}
    assert o.active_runways(seen, now, hits, account=True)["takeoff"] == ["24"]
    seen = {("takeoff", "24"): now - o.ACCOUNT_WINDOW * 1.5}
    hits = {("takeoff", "24"): 5}
    assert o.active_runways(seen, now, hits, account=True)["takeoff"] == []
    assert hits == {}


def test_estimated_peaks():
    # 2 landing runways -> inbound peak; 1 landing + 1 takeoff -> no peak
    peaks = c._estimate_peaks(c._build_runway_states({"landing": ["27", "18R"], "takeoff": ["24"]}))
    assert peaks["peak_state"] == "inbound_peak" and peaks["inbound_peak"] and not peaks["outbound_peak"]
    peaks = c._estimate_peaks(c._build_runway_states({"landing": ["27"], "takeoff": ["24"]}))
    assert peaks["peak_state"] == "no_peak"
    # both ends of one runway are still one runway; "both" counts for each direction
    peaks = c._estimate_peaks(c._build_runway_states({"landing": ["18C", "36C"], "takeoff": ["36C", "24"]}))
    assert peaks["peak_state"] == "outbound_peak"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
