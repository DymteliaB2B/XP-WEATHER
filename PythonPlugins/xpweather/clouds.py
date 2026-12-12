# -*- coding: utf-8 -*-
"""Nuages : conversion METAR -> 3 couches X-Plane 11, et planification des changements.

Dans X-Plane 11, modifier les datarefs de nuages provoque une regeneration
visible des nuages. On ne peut donc pas "glisser" progressivement d'un ciel a
l'autre comme pour le vent ou le QNH. Strategie :
  * une seule station "source" pour les nuages (la plus proche, avec hysteresis),
  * on n'applique un nouveau ciel que si la difference est significative,
  * pas plus d'un changement toutes les N minutes, jamais en finale,
  * les 3 couches sont ecrites ensemble (un seul redessin).
"""
from . import geo

FT = geo.FT_TO_M

# Rang de "couverture" pour comparer deux ciels
CATEGORY = {"clear": 0, "cirrus": 1, "few": 2, "sct": 3, "bkn": 4, "ovc": 5, "stratus": 6}
_METAR_KIND = {"FEW": "few", "SCT": "sct", "BKN": "bkn", "OVC": "ovc", "VV": "stratus"}
_THICKNESS_M = {"few": 600.0, "sct": 800.0, "bkn": 1000.0, "ovc": 1200.0, "stratus": 500.0, "cirrus": 400.0}
_PRIORITY = {"FEW": 1, "SCT": 2, "BKN": 3, "OVC": 4, "VV": 4}


class XPCloud(object):
    """Une couche nuageuse prete a etre ecrite dans X-Plane (altitudes MSL en metres)."""

    __slots__ = ("kind", "base_m", "tops_m", "cb")

    def __init__(self, kind, base_m, tops_m, cb=False):
        self.kind = kind
        self.base_m = float(base_m)
        self.tops_m = float(tops_m)
        self.cb = bool(cb)

    def signature(self):
        return (self.kind, int(round(self.base_m / 30.0)), int(round(self.tops_m / 300.0)), self.cb)

    def describe(self, elev_m=0.0):
        names = {"cirrus": "CI", "few": "FEW", "sct": "SCT", "bkn": "BKN", "ovc": "OVC", "stratus": "ST"}
        txt = "%s%03d" % (names.get(self.kind, self.kind), max(0, int(round((self.base_m - elev_m) / FT / 100.0))))
        return txt + ("CB" if self.cb else "")

    def __repr__(self):
        return "XPCloud(%s %.0f-%.0fm%s)" % (self.kind, self.base_m, self.tops_m, " CB" if self.cb else "")


def _reduce_to_three(items):
    """items : liste de [cover, base_ft, kind] triee par base. Garde les 3 plus utiles."""
    items = list(items)
    while len(items) > 3:
        scores = []
        for idx, (cover, base, kind) in enumerate(items):
            score = _PRIORITY.get(cover, 1) * 10
            if kind:
                score += 25
            if idx == 0:
                score += 15  # la couche la plus basse compte pour le pilote
            score -= idx * 0.1  # a egalite, on retire la plus haute
            scores.append(score)
        items.pop(scores.index(min(scores)))
    return items


def station_layers(station):
    """Couches nuageuses (MSL) d'une station, au plus 3, triees par base."""
    m = station.metar
    elev = station.elev_m
    if not m.clouds:
        return []
    raw = sorted(([c.cover, c.base_ft, c.kind] for c in m.clouds), key=lambda c: c[1])
    merged = []
    for item in raw:
        if merged and abs(item[1] - merged[-1][1]) < 100.0:
            prev = merged[-1]
            if _PRIORITY.get(item[0], 1) > _PRIORITY.get(prev[0], 1):
                prev[0] = item[0]
            prev[2] = prev[2] or item[2]
        else:
            merged.append(item)
    merged = _reduce_to_three(merged)

    layers = []
    for cover, base_ft, kind in merged:
        base_agl = base_ft * FT
        ckind = _METAR_KIND.get(cover, "sct")
        if cover == "VV":
            base_agl = max(base_agl, 30.0)
        elif ckind == "ovc" and base_agl < 300.0:
            ckind = "stratus"
        base = elev + base_agl
        if ckind in ("few", "sct") and base >= 6000.0 and not kind:
            ckind = "cirrus"
        thickness = _THICKNESS_M.get(ckind, 800.0)
        if kind == "CB":
            tops = min(12500.0, base + 8000.0)
        elif kind == "TCU":
            tops = base + 3500.0
        else:
            tops = base + thickness
        layers.append(XPCloud(ckind, base, tops, cb=(kind == "CB")))

    # Pas de chevauchement entre couches
    for i in range(len(layers) - 1):
        lo, hi = layers[i], layers[i + 1]
        if hi.base_m < lo.base_m + 200.0:
            hi.base_m = lo.base_m + 200.0
            hi.tops_m = max(hi.tops_m, hi.base_m + 150.0)
        if lo.tops_m > hi.base_m - 50.0:
            lo.tops_m = max(lo.base_m + 150.0, hi.base_m - 50.0)
    return layers


def xp_arrays(layers, cfg):
    """Tableaux de 3 valeurs pour cloud_type / cloud_coverage / base / tops."""
    types, covs, bases, tops = [], [], [], []
    last_top = 0.0
    for layer in layers[:3]:
        t, c = cfg.cloud_code(layer.kind)
        types.append(t)
        covs.append(c)
        bases.append(layer.base_m)
        tops.append(layer.tops_m)
        last_top = layer.tops_m
    n = len(types)
    for k in range(3 - n):
        base = last_top + 1000.0 * (k + 1)
        types.append(0)
        covs.append(0.0)
        bases.append(base)
        tops.append(base + 100.0)
    return {"type": types, "coverage": covs, "base": bases, "tops": tops}


def _match(a_layers, b_layers, max_dist_m=600.0):
    """Appariement glouton des couches par altitude de base."""
    pairs, used = [], set()
    for a in a_layers:
        best, best_d = None, None
        for j, b in enumerate(b_layers):
            if j in used:
                continue
            d = abs(a.base_m - b.base_m)
            if d <= max_dist_m and (best_d is None or d < best_d):
                best, best_d = j, d
        if best is not None:
            used.add(best)
            pairs.append((a, b_layers[best]))
        else:
            pairs.append((a, None))
    for j, b in enumerate(b_layers):
        if j not in used:
            pairs.append((None, b))
    return pairs


def significant_change(current, target):
    """Vrai si le nouveau ciel est assez different pour justifier un redessin."""
    if current is None:
        return True
    for a, b in _match(current, target):
        if a is None or b is None:
            layer = a or b
            if CATEGORY.get(layer.kind, 0) >= CATEGORY["sct"] or layer.cb:
                return True
            continue
        if CATEGORY.get(a.kind, 0) != CATEGORY.get(b.kind, 0):
            return True
        if a.cb != b.cb:
            return True
        if abs(a.base_m - b.base_m) > 300.0:
            return True
        if abs(a.tops_m - b.tops_m) > 1500.0:
            return True
    return False


def signature(layers):
    return tuple(l.signature() for l in layers)


class CloudScheduler(object):
    """Decide quand appliquer un nouveau ciel."""

    def __init__(self):
        self.applied = None  # liste de XPCloud actuellement dans X-Plane
        self.last_commit = None
        self.pending_sig = None
        self.pending_since = None
        self.force_next = False
        self.commits = 0
        self.waiting_reason = ""

    def reset(self):
        self.__init__()

    def decide(self, target, now, on_ground, agl_m, min_interval_s, freeze_agl_m, stable_s=20.0):
        """Retourne True s'il faut appliquer `target` maintenant."""
        self.waiting_reason = ""
        if target is None:
            return False
        if self.applied is None:
            return True
        if not significant_change(self.applied, target):
            self.pending_sig = None
            self.pending_since = None
            return False
        sig = signature(target)
        if sig != self.pending_sig:
            self.pending_sig = sig
            self.pending_since = now
        if now - self.pending_since < stable_s:
            self.waiting_reason = "stabilisation"
            return False
        if not self.force_next and self.last_commit is not None and now - self.last_commit < min_interval_s:
            self.waiting_reason = "dans %d min" % max(1, int((min_interval_s - (now - self.last_commit)) / 60.0 + 0.99))
            return False
        if not on_ground and agl_m < freeze_agl_m:
            self.waiting_reason = "gel en finale"
            return False
        return True

    def committed(self, target, now):
        self.applied = list(target)
        self.last_commit = now
        self.pending_sig = None
        self.pending_since = None
        self.force_next = False
        self.commits += 1
