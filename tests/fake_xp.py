# -*- coding: utf-8 -*-
"""Faux module `xp` (XPPython3) pour tester le plugin hors de X-Plane.

Reproduit le sous-ensemble de l'API utilise par le plugin, avec les datarefs
meteo tels que X-Plane 11 les publie (une entree par couche : "...[0]").
"""

T_INT, T_FLOAT, T_DOUBLE, T_FLOATARR, T_INTARR = 1, 2, 4, 8, 16
Menu_NoCheck, Menu_Unchecked, Menu_Checked = 0, 1, 2
Nav_Airport = 1
Nav_NDB = 2
NAV_NOT_FOUND = -1


class _NavInfo(object):
    def __init__(self, typ, ident, lat, lon, height):
        self.type = typ
        self.navAidID = ident
        self.latitude = lat
        self.longitude = lon
        self.height = height
        self.name = ident
        self.frequency = 0
        self.heading = 0.0
        self.reg = 0


class FakeXP(object):
    """Etat simule de X-Plane. Utiliser `install()` pour l'exposer comme module."""

    def __init__(self, airports=None, height_unit="m"):
        self.refs = {}
        self.write_log = []  # (nom, valeur)
        self.menus = {}
        self._next_menu = 100
        self.loops = []
        self.spoken = []
        self.commands_run = []
        self.navaids = []
        self.Menu_Checked = Menu_Checked
        self.Menu_Unchecked = Menu_Unchecked
        self.Nav_Airport = Nav_Airport
        self.NAV_NOT_FOUND = NAV_NOT_FOUND
        self._register_defaults()
        for ident, lat, lon, elev_ft in (airports or []):
            h = elev_ft * 0.3048 if height_unit == "m" else elev_ft
            self.navaids.append(_NavInfo(Nav_Airport, ident, lat, lon, h))
        # un VOR apres les aeroports, pour verifier l'arret du parcours
        self.navaids.append(_NavInfo(Nav_NDB, "XX", 0.0, 0.0, 0.0))

    # -- datarefs -------------------------------------------------------
    def reg(self, name, typ, value, writable=True):
        self.refs[name] = {"type": typ, "value": value, "writable": writable}

    def _register_defaults(self):
        f, i, d = T_FLOAT, T_INT, T_DOUBLE
        self.reg("sim/weather/use_real_weather_bool", i, 1)
        self.reg("sim/weather/barometer_sealevel_inhg", f, 29.92)
        self.reg("sim/weather/temperature_sealevel_c", f, 15.0)
        self.reg("sim/weather/dewpoi_sealevel_c", f, 10.0)
        self.reg("sim/weather/visibility_reported_m", f, 10000.0)
        self.reg("sim/weather/rain_percent", f, 0.0)
        self.reg("sim/weather/thunderstorm_percent", f, 0.0)
        self.reg("sim/weather/wind_turbulence_percent", f, 0.0)
        self.reg("sim/weather/runway_friction", f, 0.0)
        for base, typ in (("wind_altitude_msl_m", f), ("wind_direction_degt", f), ("wind_speed_kt", f),
                          ("shear_direction_degt", f), ("shear_speed_kt", f), ("turbulence", f),
                          ("cloud_type", i), ("cloud_coverage", f), ("cloud_base_msl_m", f),
                          ("cloud_tops_msl_m", f)):
            for k in range(3):
                self.reg("sim/weather/%s[%d]" % (base, k), typ, 0)
        # vent effectif (lecture seule, en m/s) : meme nom de base que les couches !
        self.reg("sim/weather/wind_direction_degt", f, 0.0, writable=False)
        self.reg("sim/weather/wind_speed_kt", f, 0.0, writable=False)
        self.reg("sim/flightmodel/position/latitude", d, 0.0, writable=False)
        self.reg("sim/flightmodel/position/longitude", d, 0.0, writable=False)
        self.reg("sim/flightmodel/position/elevation", d, 0.0, writable=False)
        self.reg("sim/flightmodel/position/y_agl", f, 0.0, writable=False)
        self.reg("sim/flightmodel/failures/onground_any", i, 1, writable=False)
        self.reg("sim/time/paused", i, 0, writable=False)
        self.reg("sim/operation/prefs/replay_mode", i, 0, writable=False)

    def value(self, name):
        return self.refs[name]["value"]

    def layer(self, base):
        return [self.refs["sim/weather/%s[%d]" % (base, k)]["value"] for k in range(3)]

    def set_aircraft(self, lat, lon, alt_m, agl_m, on_ground):
        self.refs["sim/flightmodel/position/latitude"]["value"] = lat
        self.refs["sim/flightmodel/position/longitude"]["value"] = lon
        self.refs["sim/flightmodel/position/elevation"]["value"] = alt_m
        self.refs["sim/flightmodel/position/y_agl"]["value"] = agl_m
        self.refs["sim/flightmodel/failures/onground_any"]["value"] = 1 if on_ground else 0

    def findDataRef(self, name):
        return name if name in self.refs else None

    def getDataRefTypes(self, ref):
        return self.refs[ref]["type"]

    def canWriteDataRef(self, ref):
        return self.refs[ref]["writable"]

    def _set(self, ref, value):
        r = self.refs[ref]
        if not r["writable"]:
            raise AssertionError("ecriture d'un dataref en lecture seule : %s" % ref)
        r["value"] = value
        self.write_log.append((ref, value))

    def getDataf(self, ref):
        assert self.refs[ref]["type"] & T_FLOAT, ref
        return float(self.refs[ref]["value"])

    def getDatai(self, ref):
        assert self.refs[ref]["type"] & T_INT, ref
        return int(self.refs[ref]["value"])

    def getDatad(self, ref):
        assert self.refs[ref]["type"] & T_DOUBLE, ref
        return float(self.refs[ref]["value"])

    def setDataf(self, ref, v):
        assert self.refs[ref]["type"] & T_FLOAT, ref
        assert isinstance(v, float), (ref, v)
        self._set(ref, v)

    def setDatai(self, ref, v):
        assert self.refs[ref]["type"] & T_INT, ref
        assert isinstance(v, int), (ref, v)
        self._set(ref, v)

    def setDatad(self, ref, v):
        assert self.refs[ref]["type"] & T_DOUBLE, ref
        self._set(ref, float(v))

    def getDatavf(self, ref, values, offset=0, count=-1):
        raise AssertionError("pas de tableau en XP11 pour %s" % ref)

    def setDatavf(self, ref, values, offset=0, count=-1):
        raise AssertionError("pas de tableau en XP11 pour %s" % ref)

    getDatavi = getDatavf
    setDatavi = setDatavf

    # -- menus ------------------------------------------------------------
    def findPluginsMenu(self):
        if "plugins" not in self.menus:
            self.menus["plugins"] = {"items": [], "handler": None}
        return "plugins"

    def appendMenuItem(self, menu, name, ref):
        items = self.menus[menu]["items"]
        items.append({"name": name, "ref": ref, "check": Menu_NoCheck, "enabled": True})
        return len(items) - 1

    def appendMenuSeparator(self, menu):
        self.menus[menu]["items"].append({"name": "---", "ref": None, "check": 0, "enabled": False})

    def createMenu(self, name, parent, parent_item, handler, ref):
        self._next_menu += 1
        mid = self._next_menu
        self.menus[mid] = {"items": [], "handler": handler, "name": name}
        return mid

    def checkMenuItem(self, menu, index, check):
        self.menus[menu]["items"][index]["check"] = check

    def setMenuItemName(self, menu, index, name, deprecated=0):
        self.menus[menu]["items"][index]["name"] = name

    def enableMenuItem(self, menu, index, enabled):
        self.menus[menu]["items"][index]["enabled"] = bool(enabled)

    def destroyMenu(self, menu):
        del self.menus[menu]

    def removeMenuItem(self, menu, index):
        self.menus[menu]["items"][index] = None

    def click(self, label_start):
        """Simule un clic sur l'element de menu dont le nom commence par label_start."""
        for mid, menu in self.menus.items():
            if mid == "plugins":
                continue
            for item in menu["items"]:
                if item and item["name"].startswith(label_start):
                    menu["handler"](mid, item["ref"])
                    return True
        raise KeyError(label_start)

    def menu_texts(self):
        out = []
        for mid, menu in self.menus.items():
            if mid != "plugins":
                out.extend(i["name"] for i in menu["items"] if i)
        return out

    # -- boucle de vol, divers --------------------------------------------
    def registerFlightLoopCallback(self, cb, interval, ref):
        self.loops.append(cb)

    def unregisterFlightLoopCallback(self, cb, ref):
        self.loops.remove(cb)

    def findCommand(self, name):
        return ("cmd", name) if name == "sim/operation/regen_weather" else None

    def commandOnce(self, ref):
        self.commands_run.append(ref[1])

    def speakString(self, text):
        self.spoken.append(text)

    # -- base de navigation ------------------------------------------------
    def findFirstNavAidOfType(self, typ):
        for k, n in enumerate(self.navaids):
            if n.type == typ:
                return k
        return NAV_NOT_FOUND

    def findLastNavAidOfType(self, typ):
        last = NAV_NOT_FOUND
        for k, n in enumerate(self.navaids):
            if n.type == typ:
                last = k
        return last

    def getNextNavAid(self, ref):
        return ref + 1 if ref + 1 < len(self.navaids) else NAV_NOT_FOUND

    def getNavAidInfo(self, ref):
        return self.navaids[ref]
