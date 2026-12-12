# -*- coding: utf-8 -*-
"""XP-Weather : meteo SimBrief / IVAO avec transitions douces pour X-Plane 11.

Plugin XPPython3 (v3.1.5 pour X-Plane 11). A copier, avec le dossier
`xpweather`, dans  X-Plane 11/Resources/plugins/PythonPlugins/
"""
import os
import sys
import traceback

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import xp  # noqa: E402  (fourni par XPPython3)

NAME = "XP-Weather"
SIGNATURE = "xppython3.xpweather.smoothwx"
DESCRIPTION = "Meteo SimBrief ou IVAO avec transitions douces (X-Plane 11)"


class PythonInterface(object):
    def __init__(self):
        self.app = None

    def XPluginStart(self):
        try:
            from xpweather.plugin import XPWeatherPlugin
            self.app = XPWeatherPlugin(xp, _HERE)
            self.app.start()
        except Exception:
            self.app = None
            print("XP-Weather : erreur au demarrage\n" + traceback.format_exc())
        return NAME, SIGNATURE, DESCRIPTION

    def XPluginStop(self):
        if self.app is not None:
            try:
                self.app.stop()
            except Exception:
                print("XP-Weather : erreur a l'arret\n" + traceback.format_exc())
            self.app = None

    def XPluginEnable(self):
        if self.app is None:
            return 0
        try:
            self.app.enable()
        except Exception:
            print("XP-Weather : erreur a l'activation\n" + traceback.format_exc())
            return 0
        return 1

    def XPluginDisable(self):
        if self.app is not None:
            try:
                self.app.disable()
            except Exception:
                print("XP-Weather : erreur a la desactivation\n" + traceback.format_exc())

    def XPluginReceiveMessage(self, inFromWho, inMessage, inParam):
        if self.app is not None:
            try:
                self.app.on_message(inMessage, inParam)
            except Exception:
                print("XP-Weather : erreur message\n" + traceback.format_exc())
