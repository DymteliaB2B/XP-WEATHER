# -*- coding: utf-8 -*-
"""Source SimBrief : dernier OFP de l'utilisateur (METAR + vents en altitude)."""
import json
import re

from urllib.parse import urlencode

from ..geo import FT_TO_M, clamp
from ..metar import parse_metar
from ..model import ProfileFix, Station, WeatherData, WindProfile
from .net import FetchError, http_get

API_URL = "https://www.simbrief.com/api/xml.fetcher.php"


def build_url(user):
    user = (user or "").strip()
    key = "userid" if user.isdigit() else "username"
    return API_URL + "?" + urlencode({key: user, "json": "v2"})


def fetch_ofp(user, timeout=25.0):
    """Telecharge le dernier OFP (dict JSON). Leve FetchError."""
    if not (user or "").strip():
        raise FetchError("Identifiant SimBrief manquant : renseigne [simbrief] utilisateur dans XPWeather.ini")
    try:
        raw = http_get(build_url(user), headers={"Accept": "application/json"}, timeout=timeout)
    except FetchError as e:
        msg = _error_message(e.body)
        if msg:
            raise FetchError("SimBrief : %s" % _french(msg), status=e.status)
        raise
    try:
        ofp = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        msg = _error_message(raw)
        raise FetchError("SimBrief : %s" % (_french(msg) if msg else "réponse illisible"))
    status = _s((ofp.get("fetch") or {}).get("status") if isinstance(ofp.get("fetch"), dict) else "")
    if status and status.lower() != "success":
        raise FetchError("SimBrief : %s" % _french(status))
    return ofp


def _french(status):
    """Message SimBrief -> explication en francais (le message d'origine est garde)."""
    low = status.lower()
    if "unknown userid" in low or "unknown user" in low:
        return "identifiant inconnu (%s), vérifie [simbrief] utilisateur" % status
    if "no flight plan" in low:
        return "aucun OFP sur ce compte, génère-en un sur simbrief.com"
    return status


def _error_message(body):
    if not body:
        return ""
    try:
        text = body.decode("utf-8", "replace")
    except AttributeError:
        text = str(body)
    try:
        data = json.loads(text)
        status = (data.get("fetch") or {}).get("status")
        if status:
            return str(status)
    except (ValueError, AttributeError):
        pass
    m = re.search(r"<status>(.*?)</status>", text, re.S)
    return m.group(1).strip() if m else ""


# ---------------------------------------------------------------------------
# Lecture de l'OFP (json=v2, et tolerance pour l'ancien json=1)
# ---------------------------------------------------------------------------

def _s(v):
    """Valeur texte ; les champs vides de SimBrief sont parfois {} ou []."""
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, (int, float)):
        return str(v)
    return ""


def _num(v, default=None):
    try:
        return float(_s(v))
    except ValueError:
        return default


def _as_list(v):
    if v is None:
        return []
    if isinstance(v, list):
        return v
    if isinstance(v, dict) and not v:
        return []
    return [v]


def _airports(ofp):
    """[(role, dict aeroport, metar)] : depart, arrivee, degagements."""
    weather = ofp.get("weather") if isinstance(ofp.get("weather"), dict) else {}
    out = []
    orig = ofp.get("origin") if isinstance(ofp.get("origin"), dict) else None
    if orig:
        out.append(("origin", orig, _s(orig.get("metar")) or _s(weather.get("orig_metar"))))
    dest = ofp.get("destination") if isinstance(ofp.get("destination"), dict) else None
    if dest:
        out.append(("destination", dest, _s(dest.get("metar")) or _s(weather.get("dest_metar"))))
    altns = [a for a in _as_list(ofp.get("alternate")) if isinstance(a, dict)]
    altn_metars = _as_list(weather.get("altn_metar"))
    for idx, ap in enumerate(altns):
        metar = _s(ap.get("metar"))
        if not metar and idx < len(altn_metars):
            metar = _s(altn_metars[idx])
        out.append(("alternate", ap, metar))
    return out


def _fixes(ofp):
    nav = ofp.get("navlog")
    if isinstance(nav, dict):
        nav = nav.get("fix")
    return [f for f in _as_list(nav) if isinstance(f, dict)]


def _levels(fix):
    wd = fix.get("wind_data")
    if isinstance(wd, dict):
        wd = wd.get("level")
    levels = []
    for lv in _as_list(wd):
        if not isinstance(lv, dict):
            continue
        alt, d, s = _num(lv.get("altitude")), _num(lv.get("wind_dir")), _num(lv.get("wind_spd"))
        if alt is None or d is None or s is None:
            continue
        levels.append((alt, d % 360.0, max(0.0, s), _num(lv.get("oat"))))
    if not levels:
        alt, d, s = _num(fix.get("altitude_feet")), _num(fix.get("wind_dir")), _num(fix.get("wind_spd"))
        if alt is not None and d is not None and s is not None:
            levels.append((alt, d % 360.0, max(0.0, s), _num(fix.get("oat"))))
    return levels


def parse_ofp(ofp):
    """OFP SimBrief -> WeatherData (stations METAR + profil de vents)."""
    stations, seen = [], set()
    route = []
    for role, ap, metar_txt in _airports(ofp):
        icao = _s(ap.get("icao_code")).upper()
        if role in ("origin", "destination") and icao:
            route.append(icao)
        lat, lon = _num(ap.get("pos_lat")), _num(ap.get("pos_long"))
        if not icao or icao in seen or lat is None or lon is None:
            continue
        metar = parse_metar(metar_txt)
        if metar is None:
            continue
        elev_ft = _num(ap.get("elevation"), 0.0)
        stations.append(Station(icao, lat, lon, elev_ft * FT_TO_M, metar))
        seen.add(icao)

    raw_fixes = []
    max_alt = 0.0
    planned_ft = 0.0
    for fx in _fixes(ofp):
        planned_ft = max(planned_ft, _num(fx.get("altitude_feet"), 0.0) or 0.0)
        lat, lon = _num(fx.get("pos_lat")), _num(fx.get("pos_long"))
        levels = _levels(fx)
        if lat is None or lon is None or not levels:
            continue
        max_alt = max(max_alt, max(l[0] for l in levels))
        shear = _num(fx.get("shear"), 0.0) or 0.0
        raw_fixes.append((_s(fx.get("ident")), lat, lon, levels, shear))
    # Altitudes en pieds (normal) ou en niveaux de vol (au cas ou)
    alt_factor = 100.0 if 0.0 < max_alt <= 700.0 else 1.0
    fixes = []
    for ident, lat, lon, levels, shear in raw_fixes:
        lv = [(alt * alt_factor * FT_TO_M, d, s, oat) for alt, d, s, oat in levels]
        fixes.append(ProfileFix(ident, lat, lon, lv, turb=clamp(shear * 0.4, 0.0, 4.0)))

    label = "-".join(route) if route else "OFP"
    params = ofp.get("params") if isinstance(ofp.get("params"), dict) else {}
    generated = _s(params.get("time_generated"))
    if generated:
        label += " (OFP %sZ)" % generated.replace("T", " ")[:16]
    general = ofp.get("general") if isinstance(ofp.get("general"), dict) else {}
    cruise_ft = _num(general.get("initial_altitude"), 0.0) or planned_ft
    if 0.0 < cruise_ft <= 700.0:
        cruise_ft *= 100.0  # niveau de vol
    cruise_m = cruise_ft * FT_TO_M if cruise_ft > 0.0 else None
    profile = WindProfile(fixes, label=label, cruise_m=cruise_m) if fixes else None
    return WeatherData("simbrief", stations, profile=profile, label=label, route_icaos=route)
