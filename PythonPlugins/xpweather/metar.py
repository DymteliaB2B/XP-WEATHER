# -*- coding: utf-8 -*-
"""Parseur METAR (formats OACI et US).

Volontairement tolerant : un METAR mal forme donne un objet partiellement
rempli plutot qu'une exception. Seule la partie "observation" est lue : on
s'arrete a RMK et aux tendances (TEMPO, BECMG, NOSIG).
"""
import re

FT_TO_M = 0.3048
SM_TO_M = 1609.344
MPS_TO_KT = 1.943844
KMH_TO_KT = 0.539957

# Visibilite consideree comme "10 km ou plus" (9999, CAVOK, P6SM, 10SM...)
UNLIMITED_VIS_M = 9999.0

_STATION_RE = re.compile(r"^[A-Z][A-Z0-9]{3}$")
_TIME_RE = re.compile(r"^(\d{2})(\d{2})(\d{2})Z$")
_WIND_RE = re.compile(r"^(\d{3}|VRB|///)(\d{2,3}|//)(?:G(\d{2,3}))?(KT|MPS|KMH)$")
_WIND_VAR_RE = re.compile(r"^(\d{3})V(\d{3})$")
_VIS_M_RE = re.compile(r"^(\d{4})(NDV)?$")
_VIS_DIR_RE = re.compile(r"^(\d{4})(N|NE|E|SE|S|SW|W|NW)$")
_VIS_KM_RE = re.compile(r"^(\d{1,2})KM$")
_VIS_SM_RE = re.compile(r"^([MP])?(\d{1,2})SM$")
_VIS_SM_FRAC_RE = re.compile(r"^([MP])?(\d)/(\d{1,2})SM$")
_INT_RE = re.compile(r"^\d$")
_RVR_RE = re.compile(r"^R\d{2}[LCR]?/")
_CLOUD_RE = re.compile(r"^(FEW|SCT|BKN|OVC)(\d{3}|///)?(CB|TCU|///)?$")
_VV_RE = re.compile(r"^VV(\d{3}|///)$")
_NOCLOUD = ("SKC", "CLR", "NSC", "NCD")
_TEMP_RE = re.compile(r"^(M?\d{1,2})/(M?\d{1,2}|//)?$")
_QNH_RE = re.compile(r"^Q(\d{3,4})$")
_ALT_RE = re.compile(r"^A(\d{4})$")
_WX_RE = re.compile(
    r"^(-|\+|VC)?"
    r"((?:MI|PR|BC|DR|BL|SH|TS|FZ)*)"
    r"((?:DZ|RA|SN|SG|IC|PL|GR|GS|UP|BR|FG|FU|VA|DU|SA|HZ|PY|PO|SQ|FC|SS|DS)*)$"
)
_STOP_TOKENS = ("RMK", "TEMPO", "BECMG", "NOSIG", "TREND", "INTER", "PROB30", "PROB40")


class CloudLayer(object):
    """Couche nuageuse telle que lue dans le METAR (base en pieds sol)."""

    __slots__ = ("cover", "base_ft", "kind")

    def __init__(self, cover, base_ft, kind=None):
        self.cover = cover  # FEW, SCT, BKN, OVC ou VV
        self.base_ft = base_ft
        self.kind = kind  # None, "CB" ou "TCU"

    def __repr__(self):
        return "CloudLayer(%s, %s, %s)" % (self.cover, self.base_ft, self.kind)


class Metar(object):
    """Observation decodee."""

    def __init__(self, raw):
        self.raw = raw
        self.station = None
        self.day = None
        self.hour = None
        self.minute = None
        self.wind_dir = None  # degres vrais, None = VRB ou inconnu
        self.wind_variable = False  # True si VRB
        self.wind_speed_kt = None
        self.gust_kt = None
        self.wind_var_from = None
        self.wind_var_to = None
        self.visibility_m = None
        self.cavok = False
        self.weather = []  # ex. ["-RA", "BR", "VCTS"]
        self.clouds = []  # liste de CloudLayer
        self.no_clouds = False  # SKC/CLR/NSC/NCD/CAVOK
        self.temperature_c = None
        self.dewpoint_c = None
        self.qnh_hpa = None

    @property
    def unlimited_visibility(self):
        return self.cavok or (self.visibility_m is not None and self.visibility_m >= UNLIMITED_VIS_M)

    def __repr__(self):
        return "Metar(%s)" % self.raw


def _temp(text):
    if text is None or text.startswith("//"):
        return None
    if text.startswith("M"):
        return -float(text[1:])
    return float(text)


def parse_metar(text):
    """Decode un METAR. Retourne un Metar, ou None si aucune station n'est lisible."""
    if not text:
        return None
    tokens = [t.strip("=") for t in str(text).replace("\r", " ").replace("\n", " ").split()]
    tokens = [t for t in tokens if t]
    i = 0
    while i < len(tokens) and tokens[i] in ("METAR", "SPECI", "COR", "AUTO"):
        i += 1
    if i >= len(tokens) or not _STATION_RE.match(tokens[i]):
        return None

    m = Metar(" ".join(tokens))
    m.station = tokens[i]
    i += 1
    vis_found = False
    dir_vis = None

    while i < len(tokens):
        tok = tokens[i]
        if tok in _STOP_TOKENS or tok.startswith("PROB"):
            break

        mt = _TIME_RE.match(tok)
        if mt and m.day is None:
            m.day, m.hour, m.minute = int(mt.group(1)), int(mt.group(2)), int(mt.group(3))
            i += 1
            continue

        if tok in ("AUTO", "COR", "NIL", "CCA", "CCB"):
            i += 1
            continue

        mw = _WIND_RE.match(tok)
        if mw:
            d, s, g, unit = mw.groups()
            factor = 1.0 if unit == "KT" else (MPS_TO_KT if unit == "MPS" else KMH_TO_KT)
            if s != "//":
                m.wind_speed_kt = float(s) * factor
            if g:
                m.gust_kt = float(g) * factor
            if d == "VRB":
                m.wind_variable = True
            elif d != "///":
                m.wind_dir = float(d) % 360.0
            i += 1
            continue

        mv = _WIND_VAR_RE.match(tok)
        if mv:
            m.wind_var_from, m.wind_var_to = float(mv.group(1)), float(mv.group(2))
            i += 1
            continue

        if tok == "CAVOK":
            m.cavok = True
            m.no_clouds = True
            m.visibility_m = UNLIMITED_VIS_M
            vis_found = True
            i += 1
            continue

        if not vis_found:
            mvis = _VIS_M_RE.match(tok)
            if mvis:
                m.visibility_m = float(mvis.group(1))
                vis_found = True
                i += 1
                continue
            mkm = _VIS_KM_RE.match(tok)
            if mkm:
                m.visibility_m = min(UNLIMITED_VIS_M, float(mkm.group(1)) * 1000.0)
                vis_found = True
                i += 1
                continue
            # "1 1/2SM" : entier suivi d'une fraction
            if _INT_RE.match(tok) and i + 1 < len(tokens) and _VIS_SM_FRAC_RE.match(tokens[i + 1]):
                mf = _VIS_SM_FRAC_RE.match(tokens[i + 1])
                miles = float(tok) + float(mf.group(2)) / float(mf.group(3))
                m.visibility_m = miles * SM_TO_M
                vis_found = True
                i += 2
                continue
            mf = _VIS_SM_FRAC_RE.match(tok)
            if mf:
                m.visibility_m = float(mf.group(2)) / float(mf.group(3)) * SM_TO_M
                vis_found = True
                i += 1
                continue
            msm = _VIS_SM_RE.match(tok)
            if msm:
                prefix, miles = msm.group(1), float(msm.group(2))
                if prefix == "P" or miles >= 7:
                    m.visibility_m = UNLIMITED_VIS_M
                else:
                    m.visibility_m = miles * SM_TO_M
                vis_found = True
                i += 1
                continue

        mdv = _VIS_DIR_RE.match(tok)
        if mdv:
            dir_vis = float(mdv.group(1))
            i += 1
            continue

        if _RVR_RE.match(tok):
            i += 1
            continue

        mc = _CLOUD_RE.match(tok)
        if mc:
            cover, base, kind = mc.groups()
            if base and base != "///":
                m.clouds.append(CloudLayer(cover, float(base) * 100.0, kind if kind in ("CB", "TCU") else None))
            i += 1
            continue

        mvv = _VV_RE.match(tok)
        if mvv:
            base = mvv.group(1)
            base_ft = 0.0 if base == "///" else float(base) * 100.0
            m.clouds.append(CloudLayer("VV", base_ft, None))
            i += 1
            continue

        if tok in _NOCLOUD:
            m.no_clouds = True
            i += 1
            continue

        mtemp = _TEMP_RE.match(tok)
        if mtemp:
            m.temperature_c = _temp(mtemp.group(1))
            m.dewpoint_c = _temp(mtemp.group(2))
            i += 1
            continue

        mq = _QNH_RE.match(tok)
        if mq:
            val = float(mq.group(1))
            if 850.0 <= val <= 1090.0:
                m.qnh_hpa = val
            i += 1
            continue

        ma = _ALT_RE.match(tok)
        if ma:
            inhg = float(ma.group(1)) / 100.0
            if 25.0 <= inhg <= 32.5:
                m.qnh_hpa = inhg * 33.8639
            i += 1
            continue

        if tok not in ("NSW", "//", "////", "/////", "//////") and not tok.startswith("RE"):
            mwx = _WX_RE.match(tok)
            if mwx and (mwx.group(2) or mwx.group(3)):
                m.weather.append(tok)
        i += 1

    if m.visibility_m is None and dir_vis is not None:
        m.visibility_m = dir_vis
    return m


# ---------------------------------------------------------------------------
# Interpretation des phenomenes
# ---------------------------------------------------------------------------

_PRECIP_BASE = {
    # phenomene: (faible, modere, fort)
    "DZ": (0.15, 0.25, 0.35),
    "RA": (0.30, 0.55, 0.85),
    "SN": (0.30, 0.55, 0.85),
    "PL": (0.30, 0.50, 0.75),
    "SG": (0.20, 0.30, 0.40),
    "IC": (0.10, 0.15, 0.20),
    "UP": (0.25, 0.45, 0.70),
    "GR": (0.50, 0.70, 0.90),
    "GS": (0.40, 0.60, 0.80),
}


def _split_wx(token):
    m = _WX_RE.match(token)
    if not m:
        return None, "", ""
    return m.group(1), m.group(2) or "", m.group(3) or ""


def _codes(s):
    return [s[k:k + 2] for k in range(0, len(s), 2)]


def precipitation_ratio(metar):
    """Intensite de precipitation 0..1 (pour sim/weather/rain_percent)."""
    best = 0.0
    for tok in metar.weather:
        intensity, desc, phen = _split_wx(tok)
        idx = 0 if intensity == "-" else (2 if intensity == "+" else 1)
        scale = 0.3 if intensity == "VC" else 1.0
        for code in _codes(phen):
            if code in _PRECIP_BASE:
                best = max(best, _PRECIP_BASE[code][idx] * scale)
        if "SH" in _codes(desc) and not phen and intensity == "VC":
            best = max(best, 0.1)
    return min(1.0, best)


def thunderstorm_ratio(metar):
    """Probabilite d'orage 0..1 (pour sim/weather/thunderstorm_percent)."""
    best = 0.0
    for tok in metar.weather:
        intensity, desc, phen = _split_wx(tok)
        if "TS" in _codes(desc):
            if intensity == "VC":
                best = max(best, 0.2)
            elif intensity == "-":
                best = max(best, 0.35)
            elif intensity == "+":
                best = max(best, 0.8)
            else:
                best = max(best, 0.5)
    for c in metar.clouds:
        if c.kind == "CB":
            best = max(best, 0.15)
        elif c.kind == "TCU":
            best = max(best, 0.05)
    return best


def is_freezing_or_snow(metar):
    for tok in metar.weather:
        intensity, desc, phen = _split_wx(tok)
        if intensity == "VC":
            continue
        if "FZ" in _codes(desc):
            return True
        for code in _codes(phen):
            if code in ("SN", "PL", "GR", "GS", "SG", "IC"):
                return True
    return False
