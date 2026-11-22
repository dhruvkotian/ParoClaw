#!/usr/bin/env python3
"""Discovery tests: catalog mirror, identification, device profiles, tool gating."""
from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path

HOST = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="paroclaw-discovery-"))
os.environ["PAROCLAW_WORLD_DB"] = str(TMP / "world.sqlite3")
os.environ["PAROCLAW_EXPERIENCE_DB"] = str(TMP / "experience.sqlite3")
os.environ["PAROCLAW_DB"] = str(TMP / "sessions.sqlite3")
os.environ["PAROCLAW_CAMERA_TOKEN"] = "discovery-token"
os.environ["PAROCLAW_REFLECT"] = "0"
sys.path.insert(0, str(HOST))

import app  # noqa: E402
import device_catalog  # noqa: E402
import world  # noqa: E402

FAILS: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    print(("PASS " if condition else "FAIL ") + name + (f" :: {detail}" if detail and not condition else ""))
    if not condition:
        FAILS.append(name)


def firmware_entries() -> list[tuple] | None:
    header = Path(__file__).resolve().parents[3] / "Paroclaw_v2.3ds" / "SensorCatalog.h"
    if not header.exists():
        return None
    text = header.read_text()
    pattern = re.compile(
        r'\{\s*"([^"]+)",\s*(0x[0-9A-Fa-f]+),\s*(0x[0-9A-Fa-f]+),\s*(0x[0-9A-Fa-f]+),'
        r'\s*(0x[0-9A-Fa-f]+),\s*(0x[0-9A-Fa-f]+),\s*(SENSOR_\w+),\s*"([^"]*)",\s*"([^"]*)"\s*\}'
    )
    verify_map = {"SENSOR_ID_EXACT": "exact", "SENSOR_ID_MASKED": "masked",
                  "SENSOR_CANDIDATE": "candidate"}
    entries = []
    for match in pattern.finditer(text):
        entries.append((match.group(1), int(match.group(2), 16), int(match.group(3), 16),
                        int(match.group(4), 16), int(match.group(5), 16), int(match.group(6), 16),
                        verify_map[match.group(7)], match.group(8), match.group(9)))
    return entries


def test_catalog_mirror() -> None:
    entries = firmware_entries()
    if entries is None:
        print("SKIP firmware catalog header not present beside the host")
        return
    host_entries = [(s.name, s.addr_first, s.addr_last, s.id_register, s.id_expected,
                     s.id_mask, s.verify, s.library, s.note) for s in device_catalog.SENSORS]
    check("catalog mirror count matches firmware", len(entries) == len(host_entries),
          f"firmware={len(entries)} host={len(host_entries)}")
    check("catalog mirror entries match firmware", entries == host_entries)


def test_identify() -> None:
    address = device_catalog.parse_address("0x76")
    check("parse hex address", address == 0x76)
    check("parse decimal address", device_catalog.parse_address(118) == 0x76)
    check("reject reserved address", device_catalog.parse_address(0x02) is None)

    candidates = {sensor.name for sensor in device_catalog.candidates_for(0x76)}
    check("0x76 has pressure-sensor candidates",
          {"BME280", "BMP280", "BME680", "BMP388"}.issubset(candidates))

    bme = device_catalog.identify(0x76, observed=0x6000, register=0xD0)
    check("0x60 confirms BME280", bme["status"] == "confirmed" and
          bme["candidates"][0]["name"] == "BME280")

    bmp = device_catalog.identify(0x76, observed=0x5800, register=0xD0)
    check("0x58 confirms BMP280", bmp["status"] == "confirmed" and
          bmp["candidates"][0]["name"] == "BMP280")

    unknown = device_catalog.identify(0x76, observed=0x1234, register=0xD0)
    check("unmatched ID stays candidate", unknown["status"] == "candidate")
    check("candidate result names the probe register", "0xD0" in unknown["result"])

    empty = device_catalog.identify(0x10)
    check("unregistered address is unknown", empty["status"] == "unknown")
    check("unknown result refuses an identity claim", "not an" in empty["result"].lower())


def test_scan_ingestion() -> None:
    world.init()
    text = (
        "I2C scan on SDA=8, SCL=9 (7-bit addresses):\n"
        "- 0x76: BME280 confirmed by ID register 0xD0=0x6000; suggested library: "
        "Adafruit BME280 Library (temperature/humidity/pressure; chip ID verified)\n"
        "- 0x3C: SH1106/SSD1306 OLED [suggested library: Adafruit SH110X] (candidate only; "
        "address alone is not an identity; confirm the controller before trusting readings)\n"
        "- 0x10: unregistered/unknown device; address alone is not an identity\n"
        "Library names are suggestions only.\n"
    )
    world.ingest_tool_result("i2c_scan", {}, {"ok": True, "result": text})

    profiles = {item["address"]: item for item in world.devices()}
    check("confirmed device stored", profiles.get("0x76", {}).get("status") == "confirmed")
    check("confirmed device name", profiles.get("0x76", {}).get("name") == "BME280")
    check("confirmed device library", "BME280" in profiles.get("0x76", {}).get("library", ""))
    check("candidate device stored", profiles.get("0x3C", {}).get("status") == "candidate")
    check("candidate is inferred", profiles.get("0x3C", {}).get("provenance") == "inferred")
    check("unknown device stored", profiles.get("0x10", {}).get("status") == "unknown")

    snapshot = world.snapshot(include_events=False)
    uncertainties = [u["text"] for u in snapshot["uncertainty"]]
    check("unknown address creates uncertainty",
          any("0x10" in item for item in uncertainties))
    check("snapshot includes device profiles", len(snapshot.get("devices") or []) == 3)
    prompt = world.format_for_prompt()
    check("prompt summarizes devices", "devices:" in prompt and "0x76 BME280 (confirmed)" in prompt)

    # A later scan that omits an address marks it absent, not deleted.
    world.ingest_tool_result("i2c_scan", {}, {"ok": True, "result": (
        "I2C scan on SDA=8, SCL=9 (7-bit addresses):\n"
        "- 0x76: BME280 confirmed by ID register 0xD0=0x6000; suggested library: "
        "Adafruit BME280 Library (temperature/humidity/pressure; chip ID verified)\n"
    )})
    profiles = {item["address"]: item for item in world.devices()}
    check("missing device marked absent", profiles.get("0x3C", {}).get("status") == "absent")
    check("present device stays confirmed", profiles.get("0x76", {}).get("status") == "confirmed")


def test_tools() -> None:
    app.init_db()
    inventory = app.call_device_tool("device_inventory", {})
    check("device_inventory returns profiles", inventory.get("ok") is True and
          inventory.get("count", 0) >= 1)

    confirmed = app.call_device_tool("identify_device",
                                     {"address": 0x76, "observed": 0x6000, "register": 0xD0})
    check("identify_device confirms BME280", confirmed.get("status") == "confirmed")
    profile = world.device_profile("0x76")
    check("identify_device updates the profile",
          profile is not None and profile["status"] == "confirmed")

    rejected = app.call_device_tool("i2c_read_register",
                                    {"address": 0x76, "register": 0xD0})
    check("discovery tool gated when firmware does not advertise it",
          rejected.get("ok") is False and "does not advertise" in str(rejected.get("result")))

    world.observe("body.firmware_tools", ["board_status", "i2c_scan", "i2c_read_register"],
                  source="test", confidence=1.0, ttl=600)
    names = {item["function"]["name"] for item in app.available_tools()}
    check("advertised discovery tool becomes available", "i2c_read_register" in names)
    check("unadvertised dump stays hidden", "i2c_dump" not in names)

    reading = {
        "ok": True,
        "result": ("Read-only I2C read: address=0x76, register=0xD0, length=2, "
                   "bytes=0x60 0x00. No register was written."),
    }
    world.ingest_tool_result("i2c_read_register",
                             {"address": 0x76, "register": 0xD0, "length": 2}, reading)
    state = world.snapshot(include_events=False)["state"]
    stored = state.get("body.i2c.0x76.last_read", {}).get("value")
    check("register read stored as an observation",
          isinstance(stored, dict) and stored.get("bytes") == "0x60 0x00")
    check("register read is direct provenance",
          state.get("body.i2c.0x76.last_read", {}).get("provenance") == "direct")
    check("device profile keeps the read evidence",
          "Read-only" in str((world.device_profile("0x76") or {}).get("evidence")))

    world.clear_observation("body.firmware_tools")


def test_identity_is_monotonic() -> None:
    world.init()
    world.upsert_device("0x77", bus="i2c", name="BME280", status="confirmed",
                        confidence=0.99, provenance="direct", library="Adafruit BME280 Library",
                        evidence="ID register 0xD0=0x6000", note="Confirmed by a documented ID register.")
    world.upsert_device("0x77", bus="i2c", name="BME280 / BMP280", status="candidate",
                        confidence=0.4, provenance="inferred",
                        evidence="Address matched multiple catalog candidates.",
                        note="Address alone is not an identity.")
    profile = world.device_profile("0x77") or {}
    check("weak candidate cannot downgrade a confirmation",
          profile.get("status") == "confirmed" and profile.get("identity") == "confirmed")
    check("confirmation keeps its specific name and evidence",
          profile.get("name") == "BME280" and "0x6000" in str(profile.get("evidence")))

    world.upsert_device("0x77", bus="i2c", status="absent",
                        evidence="Did not acknowledge the latest I2C scan.")
    profile = world.device_profile("0x77") or {}
    check("absence changes presence, not identity",
          profile.get("status") == "absent" and profile.get("identity") == "confirmed")
    check("absent profile keeps the confirmed name", profile.get("name") == "BME280")

    world.upsert_device("0x77", bus="i2c", name="BME280 / BMP280", status="candidate",
                        confidence=0.4, provenance="inferred",
                        evidence="Address matched multiple catalog candidates.")
    profile = world.device_profile("0x77") or {}
    check("confirmed identity is restored when the device reappears",
          profile.get("status") == "confirmed" and profile.get("identity") == "confirmed")


def main() -> int:
    test_catalog_mirror()
    test_identify()
    test_scan_ingestion()
    test_tools()
    test_identity_is_monotonic()
    print(f"\n{len(FAILS)} failure(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
