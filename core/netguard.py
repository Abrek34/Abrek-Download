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
    addresses = _resolve_host(text)
    if not addresses:
        # DNS çözümü başarısızsa hedefin güvenli olduğu kanıtlanamaz;
        # fail-closed davranıp engelliyoruz (DNS rebinding/kesinti senaryosu).
        return True
    for address in addresses:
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


def resolve_safe_addresses(
    host: str,
    *,
    allow_private: bool = False,
) -> list[str]:
    """Hedef ana makineyi çözer ve tüm adreslerin güvenli olduğunu doğrular.

    Dönen liste bağlantı için sabitlenebilecek IP adresleridir. ``allow_private``
    True ise adresler kontrol edilmez; çözüm başarısızsa ana makine adı geri
    döner (çağıran normal soket çözümüne bırakır).
    """
    text = str(host or "").strip().lower().strip("[]").rstrip(".")
    if not text:
        raise BlockedUrlError(t("netguard.blocked_private"))
    if allow_private:
        try:
            ipaddress.ip_address(text)
            return [text]
        except ValueError:
            resolved = _resolve_host(text)
            return resolved or [text]
    if text in _LOCAL_HOSTNAMES or text.endswith(_LOCAL_SUFFIXES):
        raise BlockedUrlError(t("netguard.blocked_private"))
    try:
        ipaddress.ip_address(text)
    except ValueError:
        addresses = _resolve_host(text)
        if not addresses:
            raise BlockedUrlError(t("netguard.blocked_private"))
        if any(_is_blocked_ip(address) for address in addresses):
            raise BlockedUrlError(t("netguard.blocked_private"))
        return addresses
    else:
        if _is_blocked_ip(text):
            raise BlockedUrlError(t("netguard.blocked_private"))
        return [text]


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


def _is_real_response(response: Any) -> bool:
    """``requests.Response`` nesnesi mi? Test sahteleri/ mock'lar değil."""
    try:
        import requests
    except Exception:
        return False
    return isinstance(response, requests.Response)


def _peer_endpoint(response: Any) -> tuple[str, int] | None:
    """Gerçek ``requests`` yanıtının bağlandığı soket peer'ını bulur."""
    try:
        raw = response.raw
    except Exception:
        return None
    candidates: list[Any] = []
    try:
        fp = getattr(raw, "_fp", None)
        inner = getattr(fp, "fp", None)
        candidates.append(getattr(getattr(inner, "raw", None), "_sock", None))
        candidates.append(getattr(getattr(fp, "raw", None), "_sock", None))
        candidates.append(getattr(getattr(raw, "_connection", None), "sock", None))
        original = getattr(raw, "_original_response", None)
        ofp = getattr(original, "fp", None)
        candidates.append(getattr(getattr(ofp, "raw", None), "_sock", None))
    except Exception:
        pass
    for sock in candidates:
        if sock is None:
            continue
        try:
            peer = sock.getpeername()
        except Exception:
            continue
        if isinstance(peer, (tuple, list)) and peer:
            host = str(peer[0]).split("%", 1)[0].strip("[]")
            try:
                port = int(peer[1]) if len(peer) > 1 else 0
            except (TypeError, ValueError):
                port = 0
            if host:
                return host, port
        elif isinstance(peer, str) and peer:
            return peer.split("%", 1)[0], 0
    return None


def _proxy_in_use(session: Any, url: str) -> bool:
    """İstek kullanıcı/sistem proxy'si üzerinden mi gidecek?"""
    try:
        import requests.utils as request_utils
    except Exception:
        return False
    proxies: dict[str, Any] = {}
    try:
        session_proxies = getattr(session, "proxies", None) or {}
        if isinstance(session_proxies, dict):
            proxies.update(session_proxies)
    except Exception:
        pass
    merge = getattr(session, "merge_environment_settings", None)
    if callable(merge):
        try:
            merged = merge(url, {}, None, None, None)
            if isinstance(merged, dict) and isinstance(merged.get("proxies"), dict):
                proxies = dict(merged["proxies"] or {})
        except Exception:
            pass
    try:
        selected = request_utils.select_proxy(url, proxies)
    except Exception:
        selected = ""
    return bool(selected)


def _verify_response_peer(
    session: Any,
    url: str,
    response: Any,
    *,
    allow_private: bool,
) -> None:
    """Gerçek bağlantının peer IP'sini doğrulayarak DNS rebinding'i engeller.

    Sahte/mock yanıtlar ile ``allow_private`` açık istekler atlanır. Gerçek
    ``requests.Response`` yanıtında peer alınamazsa fail-closed davranılır.
    """
    if allow_private or not _is_real_response(response):
        return
    if _proxy_in_use(session, url):
        # Kullanıcının açıkça yapılandırdığı proxy hedef adı kendisi çözer;
        # peer adresi proxy sunucusudur (ör. yerel Tor/Clash ajanı).
        return
    endpoint = _peer_endpoint(response)
    if not endpoint:
        _close_quietly(response)
        raise BlockedUrlError(t("netguard.blocked_private"))
    peer_ip, _port = endpoint
    try:
        address = ipaddress.ip_address(peer_ip.strip().strip("[]"))
    except ValueError:
        _close_quietly(response)
        raise BlockedUrlError(t("netguard.blocked_private"))
    if address.is_multicast or address.is_unspecified or address.is_loopback:
        _close_quietly(response)
        raise BlockedUrlError(t("netguard.blocked_private"))
    if address.is_link_local or address.is_private or address.is_reserved:
        _close_quietly(response)
        raise BlockedUrlError(t("netguard.blocked_private"))
    try:
        blocked = not address.is_global
    except Exception:
        blocked = True
    if blocked:
        _close_quietly(response)
        raise BlockedUrlError(t("netguard.blocked_private"))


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
            # Gerçek yanıtlarda soket peer'ını doğrulayabilmek için her zaman
            # akışlı alırız; çağıran stream istemediyse aşağıda gövdeyi yükleyip
            # bağlantıyı kapatırız.
            kwargs["stream"] = True
        response = requester(current, **kwargs)
        _verify_response_peer(
            session,
            current,
            response,
            allow_private=allow_private,
        )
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
        if method_name == "get" and not stream and _is_real_response(response):
            # open_safe akışlı istedi; çağıran akışsız bekliyorsa gövdeyi
            # yükle ve bağlantıyı havuza/işletim sistemine bırak.
            try:
                response.content  # noqa: B018 - yan etki için yüklenir
            except Exception:
                _close_quietly(response)
                raise
            _close_quietly(response)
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
