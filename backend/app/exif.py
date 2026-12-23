"""Read time, GPS and camera model from a photo's EXIF data."""

import math
from dataclasses import dataclass
from datetime import datetime

from PIL import Image

MAKE, MODEL = 0x010F, 0x0110
EXIF_IFD, GPS_IFD = 0x8769, 0x8825
DATETIME_ORIGINAL, DATETIME_DIGITIZED = 0x9003, 0x9004
LAT_REF, LAT, LON_REF, LON = 1, 2, 3, 4


@dataclass(frozen=True)
class PhotoMetadata:
    taken_at: datetime | None = None
    latitude: float | None = None
    longitude: float | None = None
    camera: str | None = None


def read_metadata(image: Image.Image) -> PhotoMetadata:
    exif = image.getexif()
    details = exif.get_ifd(EXIF_IFD)
    latitude, longitude = _coordinates(exif.get_ifd(GPS_IFD))
    return PhotoMetadata(
        taken_at=_datetime(details.get(DATETIME_ORIGINAL))
        or _datetime(details.get(DATETIME_DIGITIZED)),
        latitude=latitude,
        longitude=longitude,
        camera=_camera(_text(exif.get(MAKE)), _text(exif.get(MODEL))),
    )


def _text(value) -> str:
    if isinstance(value, bytes):
        value = value.decode("ascii", errors="ignore")
    return str(value or "").replace("\x00", "").strip()


def _datetime(value) -> datetime | None:
    try:
        return datetime.strptime(_text(value)[:19], "%Y:%m:%d %H:%M:%S")
    except ValueError:  # missing, or "0000:00:00 00:00:00"
        return None


def _camera(make: str, model: str) -> str | None:
    if model.lower().startswith(make.lower()):
        return model or None  # "SIGMA" + "SIGMA DP2" -> "SIGMA DP2"
    return f"{make} {model}".strip()


def _degrees(dms, ref, negative_ref: str) -> float | None:
    try:
        degrees, minutes, seconds = (float(part) for part in dms)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    value = degrees + minutes / 60 + seconds / 3600
    return -value if _text(ref).upper() == negative_ref else value


def _coordinates(gps) -> tuple[float | None, float | None]:
    latitude = _degrees(gps.get(LAT), gps.get(LAT_REF), "S")
    longitude = _degrees(gps.get(LON), gps.get(LON_REF), "W")
    if latitude is None or longitude is None:
        return None, None
    if not (math.isfinite(latitude) and math.isfinite(longitude)):
        return None, None
    if abs(latitude) > 90 or abs(longitude) > 180 or (latitude == 0 and longitude == 0):
        return None, None  # 0,0 is what cameras write without a GPS fix
    return latitude, longitude
