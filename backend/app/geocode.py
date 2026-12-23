"""Offline reverse geocoding: coordinates never leave this computer."""

import reverse_geocoder


def lookup(latitude: float, longitude: float) -> tuple[str, str]:
    """Return (ISO country code, place name) of the nearest known town."""
    # mode=1 stays in this process; the default starts a worker pool.
    hit = reverse_geocoder.search([(latitude, longitude)], mode=1, verbose=False)[0]
    parts = dict.fromkeys(p for p in (hit["name"], hit["admin1"]) if p)
    return hit["cc"], ", ".join(parts)
