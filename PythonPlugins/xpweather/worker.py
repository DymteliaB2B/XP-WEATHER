# -*- coding: utf-8 -*-
"""Thread d'arriere-plan pour les telechargements (aucun appel X-Plane ici)."""
import threading
import traceback

import queue


class Worker(object):
    def __init__(self, log=None):
        self.log = log or (lambda msg: None)
        self._jobs = queue.Queue()
        self._results = queue.Queue()
        self._busy = set()
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, name="XPWeather-worker")
        self._thread.daemon = True
        self._thread.start()

    def submit(self, name, fn, *args):
        """Lance une tache, sauf si une tache du meme nom est deja en cours."""
        with self._lock:
            if name in self._busy:
                return False
            self._busy.add(name)
        self._jobs.put((name, fn, args))
        return True

    def busy(self, name):
        with self._lock:
            return name in self._busy

    def has_pending(self):
        with self._lock:
            return bool(self._busy)

    def poll(self):
        """Resultats termines : liste de (nom, ok, resultat_ou_exception)."""
        out = []
        while True:
            try:
                out.append(self._results.get_nowait())
            except queue.Empty:
                return out

    def stop(self):
        self._jobs.put((None, None, None))

    def _run(self):
        while True:
            name, fn, args = self._jobs.get()
            if name is None:
                return
            try:
                result = (name, True, fn(*args))
            except Exception as e:  # noqa
                if not hasattr(e, "status"):
                    self.log("Erreur dans la tache %s :\n%s" % (name, traceback.format_exc()))
                result = (name, False, e)
            with self._lock:
                self._busy.discard(name)
            self._results.put(result)
