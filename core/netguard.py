"""SSRF koruması: indirme adreslerinin yerel/özel ağlara erişimini denetler.

İnternetten gelen bir bağlantı (ör. tarayıcı eklentisinin yakaladığı veya
sayfadan çıkarılan bir adres) doğrudan ``127.0.0.1``, ``192.168.x.x``,
``169.254.169.254`` gibi adreslere ya da DNS üzerinden bu adreslere çözülen
bir sunucuya yönlendirilebilir. Bu modül, kullanıcı açıkça izin vermedikçe
(``allow_local_network``) bu tür hedefleri engeller.

Kullanıcının bilinçli olarak indirmek istediği NAS/LAN kaynakları için ayar
üzerinden güvenli bir izin kapısı vardır.
"""

from __future__ import annotations

import ipaddress
import socket
from contextlib import contextmanager
from typing import Any
from urllib.parse import urljoin, urlsplit

from .i18n import t

_LOCAL_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "metadata.google.internal",
    "metadata",
}

_LOCAL_SUFFIXES = (
    ".localhost",
    ".local",
    ".localdomain",
    ".internal",
)


class BlockedUrlError(ValueError):
    """Adres güvenlik politikası nedeniyle reddedildi."""

    code = "blocked_url"


_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
DEFAULT_MAX_REDIRECTS = 10


def _is_blocked_ip(value: str) -> bool:
    """IP adresi genel (internet üzerinden erişilebilir) değilse True."""
    try:
        address = ipaddress.ip_address(str(value).strip().strip("[]"))
    except ValueError:
        return False
    if address.is_multicast or address.is_unspecified or address.is_loopback:
        return True
    if address.is_link_local or address.is_private or address.is_reserved:
        return True
    # 100.64.0.0/10 (CGNAT), dokümantasyon ve benchmark blokları vb.
    try:
        return not address.is_global
    except Exception:
        return True


def _resolve_host(host: str) -> list[str]:
    """Sunucu adını IP listesine çevirir; çözülemezse boş liste döner."""
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError, ValueError):
        return []
    addresses: list[str] = []
    for info in infos:
        try:
            address = info[4][0]
        except (IndexError, TypeError):
            continue
        if address and address not in addresses:
            addresses.append(str(address))
    return addresses


def host_blocked(host: str, *, resolve: bool = True) -> bool:
    """Ana makine adı yerel/özel bir hedefe işaret ediyorsa True döner."""
    text = str(host or "").strip().lower().strip("[]").rstrip(".")
    if not text:
        return True
    if text in _LOCAL_HOSTNAMES or text.endswith(_LOCAL_SUFFIXES):
        return True
    # Doğrudan IP adresi (IPv4/IPv6).
    try:
        ipaddress.ip_address(text)
    except ValueError:
        pass
    else:
        return _is_blocked_ip(text)
    if not resolve:
        return False
    for address in _resolve_host(text):
        if _is_blocked_ip(address):
            return True
    return False


def validate_url(
    url: str,
    *,
    allow_private: bool = False,
    resolve: bool = True,
) -> str:
    """İndirme adresini denetler; güvenliyse aynı adresi döner.

    ``allow_private`` True ise (kullanıcı LAN indirmelerine açıkça izin
    verdiyse) yalnızca biçim kontrolü yapılır. Güvenilmeyen adreslerde
    ``BlockedUrlError`` yükseltilir.
    """
    text = str(url or "").strip()
    try:
        parsed = urlsplit(text)
    except ValueError as exc:
        raise BlockedUrlError(t("netguard.invalid_url")) from exc
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise BlockedUrlError(t("netguard.scheme_only"))
    if allow_private:
        return text
    host = parsed.hostname or ""
    if host_blocked(host, resolve=resolve):
        raise BlockedUrlError(t("netguard.blocked_private"))
    return text


def url_allowed(url: str, *, allow_private: bool = False, resolve: bool = True) -> bool:
    try:
        validate_url(url, allow_private=allow_private, resolve=resolve)
    except BlockedUrlError:
        return False
    return True


def _response_status(response: Any) -> int:
    try:
        return int(getattr(response, "status_code", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _header_value(response: Any, name: str) -> str:
    headers = getattr(response, "headers", None) or {}
    getter = getattr(headers, "get", None)
    if callable(getter):
        try:
            value = getter(name)
        except Exception:
            value = None
        if value is not None:
            return str(value)
    try:
        items = headers.items()
    except Exception:
        return ""
    wanted = name.lower()
    for key, value in items:
        try:
            if str(key).lower() == wanted:
                return str(value or "")
        except Exception:
            continue
    return ""


def _close_quietly(response: Any) -> None:
    if response is None:
        return
    try:
        close = getattr(response, "close", None)
        if callable(close):
            close()
    except Exception:
        pass


def open_safe(
    session: Any,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: Any = (10, 25),
    stream: bool = False,
    allow_private: bool = False,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    **request_kwargs: Any,
) -> Any:
    """Hedefi ve her yönlendirmeyi istekten önce doğrulayarak yanıt açar.

    ``requests`` yönlendirmeleri kendi içinde izlediğinde arada kalan özel
    ağ adreslerine istek gönderilebilir. Bu yardımcı ``allow_redirects=False``
    ile ister ve ``Location`` başlığını her adımda ``validate_url`` üzerinden
    (DNS çözümü dahil) doğrulayarak elle izler. Dönen yanıt açıktır; çağıran
    kapatmaktan sorumludur.
    """
    method_name = str(method or "get").strip().lower() or "get"
    if method_name not in {"get", "head"}:
        raise ValueError(t("netguard.unsupported_method", method=method_name))
    requester = getattr(session, method_name)
    current = str(url or "").strip()
    validate_url(current, allow_private=allow_private, resolve=True)
    try:
        hops = max(0, int(max_redirects))
    except (TypeError, ValueError):
        hops = DEFAULT_MAX_REDIRECTS
    visited: set[str] = set()
    for hop in range(hops + 1):
        if current in visited:
            raise BlockedUrlError(t("netguard.redirect_loop"))
        visited.add(current)
        kwargs = dict(request_kwargs)
        kwargs["headers"] = headers
        kwargs["timeout"] = timeout
        kwargs["allow_redirects"] = False
        if method_name == "get":
            kwargs["stream"] = stream
        response = requester(current, **kwargs)
        status = _response_status(response)
        location = _header_value(response, "Location").strip()
        if status in _REDIRECT_STATUSES and location:
            try:
                next_url = urljoin(current, location)
            except ValueError as exc:
                _close_quietly(response)
                raise BlockedUrlError(t("netguard.invalid_redirect")) from exc
            _close_quietly(response)
            if hop >= hops:
                raise BlockedUrlError(t("netguard.too_many_redirects"))
            validate_url(next_url, allow_private=allow_private, resolve=True)
            current = next_url
            continue
        final_url = str(getattr(response, "url", "") or current)
        try:
            validate_url(final_url, allow_private=allow_private, resolve=True)
        except BlockedUrlError:
            _close_quietly(response)
            raise
        return response
    raise BlockedUrlError(t("netguard.too_many_redirects"))


@contextmanager
def safe_get(
    session: Any,
    url: str,
    *,
    allow_private: bool = False,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    **request_kwargs: Any,
):
    """``open_safe`` ile GET yapar ve yanıtı bağlam yöneticisi olarak döner."""
    response = open_safe(
        session,
        "get",
        url,
        allow_private=allow_private,
        max_redirects=max_redirects,
        **request_kwargs,
    )
    try:
        with response as entered:
            yield entered
    except Exception:
        _close_quietly(response)
        raise
