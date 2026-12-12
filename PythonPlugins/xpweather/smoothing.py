# -*- coding: utf-8 -*-
"""Lissage temporel : chaque parametre rejoint sa cible progressivement.

Combinaison de deux regles :
  * rapprochement exponentiel (constante de temps `tau`, en secondes),
  * vitesse de variation plafonnee (`max_rate`, unites par seconde).
Le resultat ne "saute" jamais, meme si la cible change brutalement
(nouveau METAR, changement de station, nouvel OFP...).
"""
import math


class Smoother(object):
    def __init__(self, tau_s, max_rate=None):
        self.tau = float(tau_s)
        self.max_rate = max_rate
        self.value = None

    def snap(self, target):
        self.value = target
        return target

    def update(self, target, dt):
        if self.value is None or dt <= 0:
            if self.value is None:
                self.value = target
            return self.value
        alpha = 1.0 - math.exp(-dt / max(1e-3, self.tau))
        delta = (target - self.value) * alpha
        if self.max_rate is not None:
            lim = self.max_rate * dt
            if delta > lim:
                delta = lim
            elif delta < -lim:
                delta = -lim
        self.value += delta
        return self.value


class LogSmoother(Smoother):
    """Lissage en echelle logarithmique (visibilite : 800 m -> 1600 m "vaut" 10 -> 20 km)."""

    def snap(self, target):
        Smoother.snap(self, math.log(max(1e-3, target)))
        return target

    def update(self, target, dt):
        return math.exp(Smoother.update(self, math.log(max(1e-3, target)), dt))

    @property
    def current(self):
        return None if self.value is None else math.exp(self.value)


class VectorSmoother(object):
    """Lissage d'un vent sous forme vectorielle (u, v) : pas de probleme 350 -> 010."""

    def __init__(self, tau_s, max_rate=None):
        self.tau = float(tau_s)
        self.max_rate = max_rate
        self.u = None
        self.v = None

    def snap(self, u, v):
        self.u, self.v = u, v
        return u, v

    def update(self, u, v, dt):
        if self.u is None:
            return self.snap(u, v)
        if dt <= 0:
            return self.u, self.v
        alpha = 1.0 - math.exp(-dt / max(1e-3, self.tau))
        du, dv = (u - self.u) * alpha, (v - self.v) * alpha
        if self.max_rate is not None:
            mag = math.hypot(du, dv)
            lim = self.max_rate * dt
            if mag > lim > 0:
                du, dv = du * lim / mag, dv * lim / mag
        self.u += du
        self.v += dv
        return self.u, self.v
