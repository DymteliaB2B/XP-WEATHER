# -*- coding: utf-8 -*-
"""Pont vers X-Plane (module `xp` de XPPython3).

Tous les appels au SDK sont regroupes ici, avec des replis quand une fonction
n'existe pas sous le nom attendu, pour que le reste du plugin reste testable.
"""
import math

from . import geo
from .clouds import xp_arrays
from .engine import AircraftState

T_INT, T_FLOAT, T_DOUBLE, T_FLOATARR, T_INTARR = 1, 2, 4, 8, 16
REGEN_COMMAND = "sim/operation/regen_weather"


class DataRef(object):
    def __init__(self, xp, name):
        self.xp = xp
        self.name = name
        try:
            self.ref = xp.findDataRef(name)
        except Exception:
            self.ref = None
        self.types = 0
        self.writable = False
        if self.ref is not None:
            try:
                self.types = int(xp.getDataRefTypes(self.ref))
            except Exception:
                self.types = T_FLOAT
            can_write = getattr(xp, "canWriteDataRef", None)
            try:
                self.writable = bool(can_write(self.ref)) if can_write else True
            except Exception:
                self.writable = True

    @property
    def ok(self):
        return self.ref is not None

    def get(self, default=None):
        if self.ref is None:
            return default
        xp, t = self.xp, self.types
        try:
            if t & T_DOUBLE:
                return xp.getDatad(self.ref)
            if t & T_FLOAT:
                return xp.getDataf(self.ref)
            if t & T_INT:
                return xp.getDatai(self.ref)
            if t & (T_FLOATARR | T_INTARR):
                vals = self.get_array(1)
                return vals[0] if vals else default
        except Exception:
            return default
        return default

    def set(self, value):
        if self.ref is None:
            return False
        xp, t = self.xp, self.types
        if t & T_FLOAT:
            xp.setDataf(self.ref, float(value))
        elif t & T_DOUBLE:
            xp.setDatad(self.ref, float(value))
        elif t & T_INT:
            xp.setDatai(self.ref, int(round(value)))
        elif t & (T_FLOATARR | T_INTARR):
            self.set_array([value])
        else:
            return False
        return True

    def get_array(self, n):
        if self.ref is None:
            return None
        xp, t = self.xp, self.types
        vals = []
        if t & T_FLOATARR:
            res = xp.getDatavf(self.ref, vals, 0, n)
        elif t & T_INTARR:
            res = xp.getDatavi(self.ref, vals, 0, n)
        else:
            return None
        if isinstance(res, (list, tuple)):
            return list(res)[:n]
        return vals[:n]

    def set_array(self, values):
        if self.ref is None:
            return False
        xp, t = self.xp, self.types
        if t & T_FLOATARR:
            xp.setDatavf(self.ref, [float(v) for v in values], 0, len(values))
        elif t & T_INTARR:
            xp.setDatavi(self.ref, [int(round(v)) for v in values], 0, len(values))
        else:
            return False
        return True


class LayeredRef(object):
    """Les 3 couches d'un parametre meteo.

    X-Plane 11 publie chaque couche comme un dataref separe
    (sim/weather/cloud_type[0], [1], [2]) ; on accepte aussi un vrai tableau.
    """

    def __init__(self, xp, name, n=3):
        self.name = name
        self.n = n
        self.scalars = [DataRef(xp, "%s[%d]" % (name, i)) for i in range(n)]
        self.array = None
        if all(s.ok for s in self.scalars):
            self.mode = "scalars"
        else:
            arr = DataRef(xp, name)
            if arr.ok and arr.types & (T_FLOATARR | T_INTARR):
                self.array = arr
                self.mode = "array"
            else:
                self.mode = None

    @property
    def ok(self):
        return self.mode is not None

    @property
    def writable(self):
        if self.mode == "scalars":
            return all(s.writable for s in self.scalars)
        if self.mode == "array":
            return self.array.writable
        return False

    def set(self, values):
        if self.mode == "scalars":
            for ref, v in zip(self.scalars, values):
                ref.set(v)
        elif self.mode == "array":
            self.array.set_array(list(values)[:self.n])

    def get(self):
        if self.mode == "scalars":
            return [s.get(0.0) for s in self.scalars]
        if self.mode == "array":
            return self.array.get_array(self.n)
        return None


SCALARS = {
    "use_real": "sim/weather/use_real_weather_bool",
    "qnh": "sim/weather/barometer_sealevel_inhg",
    "temp": "sim/weather/temperature_sealevel_c",
    "dew": "sim/weather/dewpoi_sealevel_c",
    "vis": "sim/weather/visibility_reported_m",
    "rain": "sim/weather/rain_percent",
    "thunder": "sim/weather/thunderstorm_percent",
    "turbpct": "sim/weather/wind_turbulence_percent",
    "friction": "sim/weather/runway_friction",
}
LAYERED = {
    "wind_alt": "sim/weather/wind_altitude_msl_m",
    "wind_dir": "sim/weather/wind_direction_degt",
    "wind_spd": "sim/weather/wind_speed_kt",
    "shear_dir": "sim/weather/shear_direction_degt",
    "shear_spd": "sim/weather/shear_speed_kt",
    "turb": "sim/weather/turbulence",
    "cloud_type": "sim/weather/cloud_type",
    "cloud_cov": "sim/weather/cloud_coverage",
    "cloud_base": "sim/weather/cloud_base_msl_m",
    "cloud_tops": "sim/weather/cloud_tops_msl_m",
}
AIRCRAFT = {
    "lat": "sim/flightmodel/position/latitude",
    "lon": "sim/flightmodel/position/longitude",
    "elev": "sim/flightmodel/position/elevation",
    "agl": "sim/flightmodel/position/y_agl",
    "onground": "sim/flightmodel/failures/onground_any",
    "paused": "sim/time/paused",
    "replay": "sim/operation/prefs/replay_mode",
}


class XPBridge(object):
    def __init__(self, xp, log=None):
        self.xp = xp
        self.log = log or (lambda msg: None)
        self.w = {}
        self.layers = {}
        self.a = {}
        self._last_friction = None
        self._menus = []
        self._regen_cmd = None  # None = pas encore cherchee, False = introuvable

    # ------------------------------------------------------------------
    # Datarefs
    # ------------------------------------------------------------------
    def init_datarefs(self):
        """Recherche tous les datarefs. Retourne la liste des problemes."""
        problems = []
        xp = self.xp
        for key, name in SCALARS.items():
            self.w[key] = DataRef(xp, name)
            if not self.w[key].ok:
                problems.append("introuvable : %s" % name)
            elif not self.w[key].writable:
                problems.append("non modifiable : %s" % name)
        for key, name in LAYERED.items():
            self.layers[key] = LayeredRef(xp, name)
            if not self.layers[key].ok:
                problems.append("introuvable : %s[0..2]" % name)
            elif not self.layers[key].writable:
                problems.append("non modifiable : %s[0..2]" % name)
        for key, name in AIRCRAFT.items():
            self.a[key] = DataRef(xp, name)
            if not self.a[key].ok and key not in ("replay",):
                problems.append("introuvable : %s" % name)
        modes = sorted(set(l.mode for l in self.layers.values() if l.mode))
        self.log("Datarefs meteo par couche : mode %s" % ", ".join(modes or ["aucun"]))
        return problems

    def read_state(self):
        a = self.a
        lat, lon = a["lat"].get(), a["lon"].get()
        if lat is None or lon is None:
            return None
        elev = a["elev"].get(0.0) or 0.0
        agl = a["agl"].get(0.0) or 0.0
        paused = bool(a["paused"].get(0)) or bool(a["replay"].get(0) if a["replay"].ok else 0)
        return AircraftState(float(lat), float(lon), float(elev), max(0.0, float(agl)),
                             on_ground=bool(a["onground"].get(0)), paused=paused)

    def get_use_real(self):
        v = self.w["use_real"].get(0)
        return int(round(v or 0))

    def set_use_real(self, value):
        self.w["use_real"].set(1 if value else 0)

    def write(self, out, cfg):
        w, l = self.w, self.layers
        w["qnh"].set(out.qnh_inhg)
        w["temp"].set(out.temp_sl_c)
        w["dew"].set(min(out.dew_sl_c, out.temp_sl_c))
        w["vis"].set(out.visibility_m)
        w["rain"].set(out.rain)
        w["thunder"].set(out.thunder)
        w["turbpct"].set(out.turbulence_pct)
        l["wind_alt"].set(out.wind_alt_m)
        l["wind_dir"].set(out.wind_dir)
        l["wind_spd"].set(out.wind_kt)
        l["shear_dir"].set(out.shear_dir)
        l["shear_spd"].set(out.shear_kt)
        l["turb"].set(out.turbulence)
        if out.runway_friction is not None and out.runway_friction != self._last_friction:
            w["friction"].set(out.runway_friction)
            self._last_friction = out.runway_friction

    def write_clouds(self, layers, cfg):
        arr = xp_arrays(layers, cfg)
        l = self.layers
        l["cloud_base"].set(arr["base"])
        l["cloud_tops"].set(arr["tops"])
        l["cloud_type"].set(arr["type"])
        if cfg.write_cloud_coverage:
            l["cloud_cov"].set(arr["coverage"])
        return arr

    def read_clouds(self):
        l = self.layers
        vals = {}
        for key in ("cloud_type", "cloud_cov", "cloud_base", "cloud_tops"):
            v = l[key].get() if key in l else None
            if v is None:
                return None
            vals[key] = [float(x) for x in v]
        return vals

    def read_weather(self):
        """Meteo actuellement appliquee par X-Plane (pour une prise de controle en vol).

        Retourne un dict (valeur None si illisible ou aberrante), ou None.
        """
        w, l = self.w, self.layers

        def sc(key):
            ref = w.get(key)
            if ref is None or not ref.ok:
                return None
            v = ref.get(None)
            try:
                v = float(v)
            except (TypeError, ValueError):
                return None
            return v if math.isfinite(v) else None

        def lay(key):
            ref = l.get(key)
            if ref is None or not ref.ok:
                return None
            v = ref.get()
            try:
                v = [float(x) for x in v]
            except (TypeError, ValueError):
                return None
            return v if len(v) == 3 and all(math.isfinite(x) for x in v) else None

        cur = {}
        q = sc("qnh")
        cur["qnh_hpa"] = q * geo.HPA_PER_INHG if q is not None and 25.0 < q < 33.0 else None
        t = sc("temp")
        cur["temp_sl_c"] = t if t is not None and -80.0 < t < 70.0 else None
        d = sc("dew")
        cur["dew_sl_c"] = d if d is not None and -90.0 < d < 70.0 else None
        v = sc("vis")
        cur["visibility_m"] = v if v is not None and v > 0.0 else None
        for key, name in (("rain", "rain"), ("thunder", "thunder"), ("turbpct", "turbulence_pct")):
            x = sc(key)
            cur[name] = geo.clamp(x, 0.0, 1.0) if x is not None else None
        alts, dirs, spds = lay("wind_alt"), lay("wind_dir"), lay("wind_spd")
        if alts and dirs and spds:
            turb = lay("turb") or [0.0] * 3
            gust = lay("shear_spd") or [0.0] * 3
            var = lay("shear_dir") or [0.0] * 3
            cur["wind_layers"] = [(alts[i], dirs[i], max(0.0, spds[i]), geo.clamp(turb[i], 0.0, 10.0),
                                   max(0.0, gust[i]), geo.clamp(var[i], 0.0, 180.0)) for i in range(3)]
        else:
            cur["wind_layers"] = None
        if all(x is None for x in cur.values()):
            return None
        return cur

    def regen_weather(self):
        """Demande a X-Plane de redessiner la meteo (commande "Regenerate weather").

        X-Plane 11 ne reconstruit pas les nuages affiches quand un plugin
        modifie les datarefs : sans cette commande, le ciel reste inchange.
        Retourne True si la commande a ete envoyee.
        """
        if self._regen_cmd is None:
            find = self._fn("findCommand", "XPLMFindCommand")
            ref = None
            if find is not None:
                try:
                    ref = find(REGEN_COMMAND)
                except Exception:
                    ref = None
            self._regen_cmd = ref if ref else False
            if not ref:
                self.log("Commande %s introuvable : les nuages risquent de ne pas s'afficher" % REGEN_COMMAND)
        if not self._regen_cmd:
            return False
        once = self._fn("commandOnce", "XPLMCommandOnce")
        if once is None:
            return False
        try:
            once(self._regen_cmd)
            return True
        except Exception as e:
            self.log("Echec de %s : %s" % (REGEN_COMMAND, e))
            return False

    def forget_written(self):
        self._last_friction = None

    # ------------------------------------------------------------------
    # Menus
    # ------------------------------------------------------------------
    def create_menu(self, title, handler):
        xp = self.xp
        plugins = xp.findPluginsMenu()
        idx = self._append(plugins, title, 0)
        menu = xp.createMenu(title, plugins, idx, handler, 0)
        self._menus.append((menu, plugins, idx))
        return menu

    def _append(self, menu, name, ref):
        try:
            return self.xp.appendMenuItem(menu, name, ref)
        except TypeError:
            return self.xp.appendMenuItem(menu, name, ref, 1)

    def add_item(self, menu, name, ref):
        return self._append(menu, name, ref)

    def add_separator(self, menu):
        fn = getattr(self.xp, "appendMenuSeparator", None)
        if fn:
            try:
                fn(menu)
            except Exception:
                pass

    def check(self, menu, index, checked):
        xp = self.xp
        state = getattr(xp, "Menu_Checked", 2) if checked else getattr(xp, "Menu_Unchecked", 1)
        try:
            xp.checkMenuItem(menu, index, state)
        except Exception:
            pass

    def rename(self, menu, index, name):
        try:
            self.xp.setMenuItemName(menu, index, name)
        except TypeError:
            try:
                self.xp.setMenuItemName(menu, index, name, 0)
            except Exception:
                pass
        except Exception:
            pass

    def enable_item(self, menu, index, enabled):
        try:
            self.xp.enableMenuItem(menu, index, 1 if enabled else 0)
        except Exception:
            pass

    def destroy_menus(self):
        xp = self.xp
        for menu, parent, idx in reversed(self._menus):
            try:
                xp.destroyMenu(menu)
            except Exception:
                pass
            try:
                xp.removeMenuItem(parent, idx)
            except Exception:
                pass
        self._menus = []

    # ------------------------------------------------------------------
    # Boucle de vol, messages, divers
    # ------------------------------------------------------------------
    def register_loop(self, callback, interval):
        self.xp.registerFlightLoopCallback(callback, interval, 0)

    def unregister_loop(self, callback):
        try:
            self.xp.unregisterFlightLoopCallback(callback, 0)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Base de navigation (aeroports)
    # ------------------------------------------------------------------
    def _fn(self, *names):
        for n in names:
            f = getattr(self.xp, n, None)
            if f is not None:
                return f
        return None

    def _navinfo(self, ref):
        xp = self.xp
        try:
            info = xp.getNavAidInfo(ref)
        except TypeError:
            info = None
        if info is not None and hasattr(info, "navAidID"):
            return (getattr(info, "type", None), info.navAidID, info.latitude, info.longitude, info.height)
        # Ancienne signature : listes de sortie
        t, la, lo, he, fr, hd, ident, name, reg = [], [], [], [], [], [], [], [], []
        xp.getNavAidInfo(ref, t, la, lo, he, fr, hd, ident, name, reg)
        return (t[0] if t else None, ident[0] if ident else "", la[0], lo[0], he[0])

    def iter_airports(self):
        """Generateur : (ident, lat, lon, altitude brute) pour chaque aeroport."""
        xp = self.xp
        first = self._fn("findFirstNavAidOfType", "getFirstNavAidOfType")
        last = self._fn("findLastNavAidOfType", "getLastNavAidOfType")
        nxt = self._fn("getNextNavAid")
        if first is None or nxt is None:
            raise RuntimeError("fonctions de navigation absentes de XPPython3")
        not_found = getattr(xp, "NAV_NOT_FOUND", -1)
        apt_type = getattr(xp, "Nav_Airport", 1)
        ref = first(apt_type)
        end = last(apt_type) if last else None
        count = 0
        while ref is not None and ref != not_found and count < 300000:
            typ, ident, lat, lon, height = self._navinfo(ref)
            if typ is not None and typ != apt_type:
                break
            yield ident, lat, lon, height
            if end is not None and ref == end:
                break
            ref = nxt(ref)
            count += 1
