"""Host-side I2C device catalog for discovery and identification.

The firmware verifies identities during ``i2c_scan``. This module gives the
host the same knowledge so it can:

  - parse scan results into structured device profiles,
  - rank candidates for an address without claiming an identity,
  - tell the agent exactly which read-only register probe would confirm a part,
  - keep a suggested Arduino library name ready for a registry search.

The table mirrors ``Paroclaw_v2.3ds/SensorCatalog.h``. ``tests/test_discovery.py``
parses the header and fails if the two drift apart.

Rules:
  - Address alone is never an identity.
  - Only documented ID registers are proposed for reads.
  - Parts without a single-register ID stay candidates.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, asdict
from typing import Any

EXACT = "exact"
MASKED = "masked"
CANDIDATE = "candidate"


@dataclass(frozen=True)
class Sensor:
    name: str
    addr_first: int
    addr_last: int
    id_register: int
    id_expected: int
    id_mask: int
    verify: str
    library: str
    note: str

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["addr_range"] = f"0x{self.addr_first:02X}-0x{self.addr_last:02X}"
        data["id_register_hex"] = f"0x{self.id_register:02X}"
        data["id_expected_hex"] = f"0x{self.id_expected:04X}"
        data["id_mask_hex"] = f"0x{self.id_mask:04X}"
        return data


SENSORS: tuple[Sensor, ...] = (
    # --- Verified by a single documented ID register -------------------------
    Sensor("TMP117", 0x48, 0x4B, 0x0F, 0x0117, 0xFFFF, EXACT,
           "Adafruit TMP117", "temperature; ID verified"),
    Sensor("ADS1115", 0x48, 0x4B, 0x01, 0x8583, 0xFFFF, EXACT,
           "Adafruit ADS1X15", "ADC; config register must still be at power-on default"),
    Sensor("MCP9808", 0x18, 0x1F, 0x07, 0x0400, 0xFFFF, EXACT,
           "Adafruit MCP9808 Library", "temperature; device ID verified"),
    Sensor("LIS3DH", 0x18, 0x19, 0x0F, 0x3300, 0xFF00, EXACT,
           "Adafruit LIS3DH", "accelerometer; WHO_AM_I verified"),
    Sensor("HMC5883L", 0x1E, 0x1E, 0x0A, 0x4800, 0xFF00, EXACT,
           "Adafruit HMC5883 Unified", "magnetometer; identification bytes 'H' verified"),
    Sensor("BNO055", 0x28, 0x29, 0x00, 0xA000, 0xFF00, EXACT,
           "Adafruit BNO055", "9-DOF IMU; chip ID verified"),
    Sensor("VL53L0X", 0x29, 0x29, 0xC0, 0xEE00, 0xFF00, EXACT,
           "Adafruit VL53L0X", "time-of-flight distance; model ID verified"),
    Sensor("TCS34725", 0x29, 0x29, 0x12, 0x4400, 0xFF00, EXACT,
           "Adafruit TCS34725", "colour sensor; ID verified"),
    Sensor("TSL2591", 0x29, 0x29, 0x12, 0x5000, 0xFF00, EXACT,
           "Adafruit TSL2591 Library", "lux sensor; ID verified"),
    Sensor("APDS9960", 0x39, 0x39, 0x92, 0xAB00, 0xFF00, EXACT,
           "Adafruit APDS9960 Library", "proximity/gesture/colour; ID verified"),
    Sensor("INA219", 0x40, 0x4F, 0x00, 0x399F, 0xFFFF, EXACT,
           "Adafruit INA219", "power monitor; config register must be at power-on default"),
    Sensor("MPU6050", 0x68, 0x69, 0x75, 0x6800, 0xFF00, EXACT,
           "Adafruit MPU6050", "6-axis IMU; WHO_AM_I verified"),
    Sensor("MPU9250", 0x68, 0x69, 0x75, 0x7100, 0xFF00, EXACT,
           "hideakitai MPU9250", "9-axis IMU; WHO_AM_I verified"),
    Sensor("BME280", 0x76, 0x77, 0xD0, 0x6000, 0xFF00, EXACT,
           "Adafruit BME280 Library", "temperature/humidity/pressure; chip ID verified"),
    Sensor("BMP280", 0x76, 0x77, 0xD0, 0x5800, 0xFF00, EXACT,
           "Adafruit BMP280 Library", "pressure/temperature; chip ID verified"),
    Sensor("BME680", 0x76, 0x77, 0xD0, 0x6100, 0xFF00, EXACT,
           "Adafruit BME680 Library", "gas/temperature/humidity/pressure; chip ID verified"),
    Sensor("BMP388", 0x76, 0x77, 0x00, 0x5000, 0xFF00, EXACT,
           "Adafruit BMP3XX Library", "pressure/temperature; chip ID verified"),
    Sensor("BMP180", 0x77, 0x77, 0xD0, 0x5500, 0xFF00, EXACT,
           "Adafruit BMP085 Library", "pressure/temperature; chip ID verified"),
    Sensor("LPS22HB", 0x5C, 0x5D, 0x0F, 0xB100, 0xFF00, EXACT,
           "Adafruit LPS2X", "pressure; WHO_AM_I verified"),
    Sensor("LPS25HB", 0x5C, 0x5D, 0x0F, 0xBD00, 0xFF00, EXACT,
           "Adafruit LPS2X", "pressure; WHO_AM_I verified"),
    Sensor("MAX30102", 0x57, 0x57, 0xFF, 0x1500, 0xFF00, EXACT,
           "SparkFun MAX3010x Pulse and Proximity Sensor Library",
           "raw optical only; part ID verified"),
    # --- Address candidates only: no single-register identity ----------------
    Sensor("SH1106/SSD1306 OLED", 0x3C, 0x3D, 0x00, 0x0000, 0x0000, CANDIDATE,
           "Adafruit SH110X", "controller not identifiable by address alone"),
    Sensor("SHT31", 0x44, 0x45, 0x00, 0x0000, 0x0000, CANDIDATE,
           "Adafruit SHT31 Library", "ID requires a command sequence"),
    Sensor("SHT4x", 0x44, 0x45, 0x00, 0x0000, 0x0000, CANDIDATE,
           "Adafruit SHT4x", "ID requires a command sequence"),
    Sensor("DS3231", 0x68, 0x68, 0x00, 0x0000, 0x0000, CANDIDATE,
           "RTClib", "RTC; no ID register (MPU6050 is checked first)"),
    Sensor("AHT20", 0x38, 0x38, 0x00, 0x0000, 0x0000, CANDIDATE,
           "Adafruit AHTX0", "status/calibration bits are not a unique ID"),
    Sensor("BH1750", 0x23, 0x23, 0x00, 0x0000, 0x0000, CANDIDATE,
           "BH1750", "no ID register"),
    Sensor("BH1750", 0x5C, 0x5C, 0x00, 0x0000, 0x0000, CANDIDATE,
           "BH1750", "alternate address; no ID register"),
    Sensor("SCD4x", 0x62, 0x62, 0x00, 0x0000, 0x0000, CANDIDATE,
           "Sensirion I2C SCD4x", "CO2; ID requires a command sequence"),
    Sensor("SGP30", 0x58, 0x58, 0x00, 0x0000, 0x0000, CANDIDATE,
           "Adafruit SGP30 Sensor", "VOC/eCO2; ID requires a command sequence"),
    Sensor("Si7021/HTU21D", 0x40, 0x40, 0x00, 0x0000, 0x0000, CANDIDATE,
           "Adafruit Si7021 Library", "ID requires a command sequence"),
)

MAX_READ_BYTES = 2


def parse_address(value: Any) -> int | None:
    """Accept 0x76, "0x76", "76", or 118; return a 7-bit address or None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        address = value
    else:
        text = str(value or "").strip().lower()
        if not text:
            return None
        try:
            address = int(text, 16) if text.startswith("0x") else int(text, 0)
        except ValueError:
            return None
    return address if 0x08 <= address <= 0x77 else None


def candidates_for(address: int) -> list[Sensor]:
    return [sensor for sensor in SENSORS
            if sensor.addr_first <= address <= sensor.addr_last]


def _matches(sensor: Sensor, raw: int) -> bool:
    if sensor.verify == EXACT:
        return raw == sensor.id_expected
    return (raw & sensor.id_mask) == sensor.id_expected


def identify(address: int, observed: int | None = None,
             register: int | None = None) -> dict[str, Any]:
    """Rank candidates for an address and optionally test an observed ID value.

    ``observed`` is the 16-bit value read from the candidate ID register,
    MSB first, matching ``i2c_read_register`` with length=2.
    """
    sensors = candidates_for(address)
    if not sensors:
        return {
            "ok": True,
            "address": f"0x{address:02X}",
            "status": "unknown",
            "candidates": [],
            "result": (f"No catalog entry covers 0x{address:02X}. Address alone is not an "
                       "identity; this device must be identified by other evidence."),
        }

    verified: list[dict[str, Any]] = []
    possible: list[dict[str, Any]] = []
    for sensor in sensors:
        item = sensor.as_dict()
        if sensor.verify != CANDIDATE and observed is not None:
            if register is None or register == sensor.id_register:
                if _matches(sensor, observed):
                    verified.append(item)
                    continue
        possible.append(item)

    if verified:
        status = "confirmed"
        names = " / ".join(item["name"] for item in verified)
        text = (f"{names} confirmed by ID register {verified[0]['id_register_hex']}="
                f"0x{observed:04X}. Treat this as a verified identity, not a guarantee of "
                "function until a read tool succeeds.")
    elif possible:
        status = "candidate"
        probes = sorted({f"{item['id_register_hex']} (expect {item['id_expected_hex']}, "
                         f"mask {item['id_mask_hex']})"
                         for item in possible if item["verify"] != CANDIDATE})
        probe_text = (" Probe the documented ID register(s): " + "; ".join(probes) + ".") if probes else ""
        text = (f"0x{address:02X} has {len(possible)} possible part(s); address alone is not "
                f"an identity.{probe_text} Candidates: "
                + ", ".join(item["name"] for item in possible))
    else:
        status = "unknown"
        text = (f"0x{address:02X} responded, but no catalog signature matched. Do not claim "
                "an identity; gather other evidence or leave it unknown.")

    return {
        "ok": True,
        "address": f"0x{address:02X}",
        "status": status,
        "observed": f"0x{observed:04X}" if observed is not None else None,
        "candidates": verified or possible,
        "result": text,
    }


def parse_scan_line(line: str) -> dict[str, Any] | None:
    """Parse one ``- 0x76: ...`` line from the firmware i2c_scan output."""
    match = re.match(r"\s*-\s*0x([0-9A-Fa-f]{2}):\s*(.+?)\s*$", line)
    if not match:
        return None
    address = int(match.group(1), 16)
    detail = match.group(2)

    if "confirmed by ID register" in detail:
        name = re.split(r"\s+confirmed by ID register", detail, maxsplit=1)[0].strip()
        library = ""
        lib = re.search(r"suggested library:\s*([^;(]+)", detail)
        if lib:
            library = lib.group(1).strip()
        status, confidence, provenance = "confirmed", 1.0, "direct"
    elif "candidate only" in detail:
        names = re.findall(r"([A-Za-z0-9][A-Za-z0-9 /_.+-]*?)\s*\[suggested library:", detail)
        name = " or ".join(n.strip() for n in names) or "candidate"
        library = ""
        lib = re.search(r"\[suggested library:\s*([^\]]+)\]", detail)
        if lib:
            library = lib.group(1).strip()
        status, confidence, provenance = "candidate", 0.4, "inferred"
    else:
        name = ""
        library = ""
        status, confidence, provenance = "unknown", 0.2, "inferred"

    return {
        "address": f"0x{address:02X}",
        "bus": "i2c",
        "name": name,
        "status": status,
        "confidence": confidence,
        "provenance": provenance,
        "library": library,
        "evidence": detail,
    }
