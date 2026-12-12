# -*- coding: utf-8 -*-
"""Telechargements HTTP (appeles depuis un thread d'arriere-plan, jamais depuis X-Plane)."""
import gzip
import socket
import ssl

from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

USER_AGENT = "XP-Weather/1.0 (X-Plane 11 weather plugin)"


class FetchError(Exception):
    def __init__(self, message, status=None, body=b""):
        Exception.__init__(self, message)
        self.status = status
        self.body = body or b""


def http_get(url, headers=None, timeout=25.0):
    """GET -> bytes. Leve FetchError avec un message lisible en cas de probleme."""
    hdrs = {"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"}
    if headers:
        hdrs.update(headers)
    req = Request(url, headers=hdrs)
    try:
        resp = urlopen(req, timeout=timeout)
        try:
            data = resp.read()
            if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
                data = gzip.decompress(data)
            return data
        finally:
            resp.close()
    except HTTPError as e:
        try:
            body = e.read()
        except Exception:
            body = b""
        raise FetchError("HTTP %d sur %s" % (e.code, _host(url)), status=e.code, body=body)
    except URLError as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, ssl.SSLError) or "CERTIFICATE" in str(reason).upper():
            raise FetchError("Certificat SSL refuse pour %s. Sur Mac, lance 'Install Certificates.command' "
                             "dans le dossier de Python." % _host(url))
        raise FetchError("Connexion impossible a %s : %s" % (_host(url), reason))
    except (socket.timeout, ssl.SSLError, OSError) as e:
        raise FetchError("Echec du telechargement depuis %s : %s" % (_host(url), e))


def _host(url):
    try:
        return url.split("/")[2]
    except IndexError:
        return url
