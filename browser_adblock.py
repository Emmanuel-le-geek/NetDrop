"""Module AdBlock, anti-pop-up & persistance (favoris / historique) pour le navigateur intégré NetDrop."""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Optional

# Domaines publicitaires, pop-unders et traqueurs courants
ADBLOCK_DOMAINS: tuple[str, ...] = (
    "doubleclick.net",
    "googlesyndication.com",
    "googleadservices.com",
    "googletagservices.com",
    "googletagmanager.com",
    "google-analytics.com",
    "popads.net",
    "popcash.net",
    "exoclick.com",
    "exosrv.com",
    "realsrv.com",
    "propellerads.com",
    "propellerclick.com",
    "adsterra.com",
    "highcpmgate.com",
    "highperformanceformat.com",
    "profitablegatecpm.com",
    "topcreativeformat.com",
    "juicyads.com",
    "trafficjunky.net",
    "clickadu.com",
    "hilltopads.net",
    "hilltopads.com",
    "admaven.com",
    "ad-maven.com",
    "mgid.com",
    "taboola.com",
    "outbrain.com",
    "revcontent.com",
    "adnxs.com",
    "criteo.com",
    "criteo.net",
    "pubmatic.com",
    "rubiconproject.com",
    "openx.net",
    "smartadserver.com",
    "adform.net",
    "amazon-adsystem.com",
    "scorecardresearch.com",
    "quantserve.com",
    "monetag.com",
    "alwingulla.com",
    "onclickalgo.com",
    "pushame.com",
    "adf.ly",
    "ouo.io",
    "shrinkme.io",
    "tsyndicate.com",
    "magsrv.com",
    "pemsrv.com",
    "syndication.realsrv.com",
    "a.realsrv.com",
    "plausible-ads.com",
    "bidgear.com",
    "adskeeper.com",
    "adtrue.com",
    "trafficstars.com",
    "adnium.com",
    "zeroredirect.com",
    "onclickads.net",
    "onclkds.com",
    "deloplen.com",
    "inpagepush.com",
    "notifpush.com",
    "betterads.org",
    "ads-twitter.com",
)

AD_PATH_RE = re.compile(
    r"(?:/popunder|/popup\.js|/pop\.js|/adserver|/pagead/|/ptracking|/api/stats/ads|/ads/pop|/vast\.xml|/vpaid|/preroll-ad|"
    r"/adservice|/ad_iframe|/bannerad|/clickunder|/inpage-push)",
    re.IGNORECASE,
)

POPUP_QUERY_RE = re.compile(
    r"(?:^|[?&])(?:zoneid|clickid|popunder|aff_id|banner_id|pubid|campaignid|subid1|click_id)=",
    re.IGNORECASE,
)

LEGIT_VIDEO_EXT_RE = re.compile(
    r"\.(?:m3u8|mpd|ts|m4s|mp4|webm|mov|m4a|aac)(?:[?#]|$)",
    re.IGNORECASE,
)

LEGIT_IMAGE_EXT_RE = re.compile(
    r"\.(?:jpg|jpeg|png|webp|avif|gif|ico|bmp|svg)(?:[?#]|$)",
    re.IGNORECASE,
)

YOUTUBE_THUMB_PATH_RE = re.compile(r"/vi(?:_webp)?/[^/]+/", re.IGNORECASE)

BLOCKED_EXTERNAL_SCHEMES: tuple[str, ...] = (
    "intent:",
    "market:",
    "chrome:",
    "microsoft-edge:",
    "ms-windows-store:",
)

DEFAULT_BOOKMARKS: list[dict[str, str]] = [
    {"title": "YouTube", "url": "https://www.youtube.com"},
    {"title": "Facebook", "url": "https://www.facebook.com"},
    {"title": "TikTok", "url": "https://www.tiktok.com"},
    {"title": "Google", "url": "https://www.google.com"},
    {"title": "Anime-Sama", "url": "https://anime-sama.tv"},
]


def _extract_host(url: str) -> str:
    if not url:
        return ""
    try:
        host = (urllib.parse.urlparse(url).hostname or "").strip().lower()
        if host.startswith("www."):
            host = host[4:]
        return host
    except Exception:
        return ""


def _host_matches_domain(host: str, domain: str) -> bool:
    h = host.lower().strip(".")
    d = domain.lower().strip(".")
    return h == d or h.endswith("." + d)


CHALLENGE_WHITELIST_DOMAINS: tuple[str, ...] = (
    "challenges.cloudflare.com",
    "recaptcha.net",
    "hcaptcha.com",
    "newassets.hcaptcha.com",
    "js.stripe.com",
    "arkoselabs.com",
    "funcaptcha.com",
)

BUILTIN_SAFE_WHITELIST_DOMAINS: tuple[str, ...] = (
    "web.whatsapp.com",
    "whatsapp.com",
    "whatsapp.net",
)

WHATSAPP_APP_DOMAINS: tuple[str, ...] = (
    "web.whatsapp.com",
    "whatsapp.com",
    "whatsapp.net",
)

WHATSAPP_META_CDN_DOMAINS: tuple[str, ...] = (
    "fbcdn.net",
    "cdninstagram.com",
)

YOUTUBE_MEDIA_SAFE_DOMAINS: tuple[str, ...] = (
    "ytimg.com",
    "ggpht.com",
    "googlevideo.com",
    "googleusercontent.com",
)


def is_youtube_media_safe_url(url: str) -> bool:
    """Autorise toujours les flux vidéo, miniatures, avatars et API lecteur youtubei de YouTube."""
    cleaned = INVISIBLE_URL_CHARS_RE.sub("", str(url or "")).strip()
    if not cleaned:
        return False
    try:
        parsed = urllib.parse.urlparse(cleaned)
    except Exception:
        return False
    host = (parsed.hostname or "").strip().lower().strip(".")
    if not host:
        return False
    if any(host == d or host.endswith("." + d) for d in YOUTUBE_MEDIA_SAFE_DOMAINS):
        return True
    norm = host[4:] if host.startswith("www.") else host
    if norm in ("youtube.com", "m.youtube.com", "music.youtube.com"):
        path = (parsed.path or "").lower()
        if path.startswith(("/youtubei/", "/s/player/", "/api/stats/")) and not path.startswith("/api/stats/ads"):
            return True
    return False

INVISIBLE_URL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f\u200b-\u200d\ufeff]")


def _host_matches_any(host: str, domains: tuple[str, ...]) -> bool:
    h = (host or "").strip().lower().strip(".")
    if not h:
        return False
    return any(h == d or h.endswith("." + d) for d in domains)


def _extract_url_host_any_scheme(url: str) -> str:
    cleaned = INVISIBLE_URL_CHARS_RE.sub("", str(url or "")).strip()
    if not cleaned:
        return ""
    try:
        parsed = urllib.parse.urlparse(cleaned)
    except Exception:
        return ""
    if parsed.scheme.lower() not in ("http", "https", "ws", "wss"):
        return ""
    return (parsed.hostname or "").strip().lower().strip(".")


def is_whatsapp_host_url(url: str) -> bool:
    """Retourne True pour HTTP/HTTPS/WS/WSS sur web.whatsapp.com, *.whatsapp.com et *.whatsapp.net."""
    return _host_matches_any(_extract_url_host_any_scheme(url), WHATSAPP_APP_DOMAINS)


def is_whatsapp_allowed_resource(req_url: str, page_url: str = "", referer: str = "") -> bool:
    """Autorise toutes les ressources WhatsApp Web ainsi que *.fbcdn.net et *.cdninstagram.com depuis l'onglet WhatsApp."""
    req_host = _extract_url_host_any_scheme(req_url)
    if req_host and _host_matches_any(req_host, WHATSAPP_APP_DOMAINS):
        return True
    ctx_is_wa = is_whatsapp_host_url(page_url) or is_whatsapp_host_url(referer)
    if ctx_is_wa:
        if req_host and _host_matches_any(req_host, WHATSAPP_META_CDN_DOMAINS):
            return True
        return True
    return False


def sanitize_bookmark_url(url: str) -> str:
    """Supprime les caractères invisibles/de contrôle et valide le schéma HTTP(S) d'une URL de favori."""
    cleaned = INVISIBLE_URL_CHARS_RE.sub("", str(url or "")).strip()
    if not cleaned:
        return ""
    if any(ch.isspace() for ch in cleaned):
        return ""
    try:
        parsed = urllib.parse.urlparse(cleaned)
    except Exception:
        return ""
    if parsed.scheme.lower() not in ("http", "https"):
        return ""
    host = (parsed.hostname or "").strip()
    if not host or any(ch.isspace() for ch in host):
        return ""
    return cleaned


def is_builtin_safe_url(url: str) -> bool:
    """Retourne True pour les domaines critiques toujours autorisés (HTTP et WebSockets wss://), sans passer le bouclier en Pause."""
    cleaned = INVISIBLE_URL_CHARS_RE.sub("", str(url or "")).strip()
    if not cleaned:
        return False
    try:
        parsed = urllib.parse.urlparse(cleaned)
    except Exception:
        return False
    if parsed.scheme.lower() not in ("http", "https", "ws", "wss"):
        return False
    host = (parsed.hostname or "").strip().lower().strip(".")
    if not host:
        return False
    return any(host == d or host.endswith("." + d) for d in BUILTIN_SAFE_WHITELIST_DOMAINS)

CAPTCHA_CHALLENGE_HOST_RE = re.compile(
    r"(?:^|\.)(?:gstatic\.com|recaptcha\.net|challenges\.cloudflare\.com|hcaptcha\.com|js\.stripe\.com|arkoselabs\.com|funcaptcha\.com)$",
    re.IGNORECASE,
)
CLOUDFLARE_HOST_RE = re.compile(r"(?:^|\.)cloudflare\.com$", re.IGNORECASE)
CLOUDFLARE_CDN_CGI_PATH_RE = re.compile(r"^/cdn-cgi(?:/|$)", re.IGNORECASE)
CLOUDFLARE_SITE_CHALLENGE_PATH_RE = re.compile(r"^/cdn-cgi/(?:challenge-platform|bm)(?:/|$)", re.IGNORECASE)
GOOGLE_HOST_RE = re.compile(r"(?:^|\.)google\.[a-z.]+$", re.IGNORECASE)
GOOGLE_CAPTCHA_PATH_RE = re.compile(r"^/(?:sorry|recaptcha)(?:/|$|\?)", re.IGNORECASE)


def is_captcha_or_challenge_url(url: str) -> bool:
    """Retourne True pour les pages/scripts CAPTCHA et anti-bot (Google /sorry, reCAPTCHA, Cloudflare, hCaptcha, Stripe, Arkose/FunCaptcha)."""
    raw = (url or "").strip()
    if not raw or not re.match(r"^https?://", raw, re.IGNORECASE):
        return False
    try:
        parsed = urllib.parse.urlparse(raw)
        host = (parsed.hostname or "").strip().lower()
        path = parsed.path or ""
        if not host:
            return False
        if CAPTCHA_CHALLENGE_HOST_RE.search(host):
            return True
        if CLOUDFLARE_HOST_RE.search(host) and CLOUDFLARE_CDN_CGI_PATH_RE.search(path):
            return True
        if CLOUDFLARE_SITE_CHALLENGE_PATH_RE.search(path):
            return True
        if GOOGLE_HOST_RE.search(host) and GOOGLE_CAPTCHA_PATH_RE.search(path):
            return True
    except Exception:
        return False
    return False


def get_browser_data_path() -> Path:
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "NetDrop"
    elif sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = (Path(appdata) / "NetDrop") if appdata else (Path.home() / ".netdrop")
    else:
        base = Path.home() / ".netdrop"
    base.mkdir(parents=True, exist_ok=True)
    return base / "browser_data.json"


class AdBlocker:
    """Filtre réseau & anti-pop-up alimenté par les vraies listes communautaires (cache 7 jours)."""

    def __init__(self, enabled: bool = True, whitelist: Optional[list[str]] = None) -> None:
        self._lock = threading.Lock()
        self.enabled: bool = bool(enabled)
        self.whitelist: set[str] = {
            h.lower().removeprefix("www.").strip(".")
            for h in (whitelist or [])
            if str(h).strip()
        }
        self._blocked_domains: set[str] = {_extract_host(f"https://{d}") or d.lower() for d in ADBLOCK_DOMAINS}
        self._exception_domains: set[str] = set()
        self._path_tokens: tuple[str, ...] = ()
        self._cosmetic_selectors: tuple[str, ...] = ()
        self.snapshot_version: str = "baseline"
        self.domain_count: int = len(self._blocked_domains)
        self.reload_filter_lists(trigger_refresh=True)

    def reload_filter_lists(self, trigger_refresh: bool = False) -> None:
        try:
            import filter_lists
            snap = filter_lists.load_filter_snapshot()
            merged_domains = {_extract_host(f"https://{d}") or d.lower() for d in ADBLOCK_DOMAINS}
            for d in snap.get("domains") or []:
                norm = str(d).strip().lower().strip(".")
                if norm:
                    merged_domains.add(norm)
            exc_domains = {str(d).strip().lower().strip(".") for d in (snap.get("exceptions") or []) if str(d).strip()}
            exc_domains.update(CHALLENGE_WHITELIST_DOMAINS)
            exc_domains.update(YOUTUBE_MEDIA_SAFE_DOMAINS)
            merged_domains = {
                d for d in merged_domains
                if d not in exc_domains
                and not any(_host_matches_domain(d, wd) for wd in CHALLENGE_WHITELIST_DOMAINS)
                and not any(_host_matches_domain(d, wd) for wd in YOUTUBE_MEDIA_SAFE_DOMAINS)
            }
            path_tokens = tuple(str(t).strip().lower() for t in (snap.get("path_tokens") or []) if str(t).strip())
            cosmetics = tuple(str(s).strip() for s in (snap.get("cosmetic_selectors") or []) if str(s).strip())
            with self._lock:
                self._blocked_domains = merged_domains
                self._exception_domains = exc_domains
                self._path_tokens = path_tokens
                self._cosmetic_selectors = cosmetics
                self.snapshot_version = str(snap.get("version") or "baseline")
                self.domain_count = len(merged_domains)
            if trigger_refresh:
                filter_lists.refresh_filter_snapshot_async(on_done=lambda res: self.reload_filter_lists(trigger_refresh=False) if res.get("updated") else None)
        except Exception:
            with self._lock:
                self.domain_count = len(self._blocked_domains)

    def set_enabled(self, enabled: bool) -> None:
        with self._lock:
            self.enabled = bool(enabled)

    def is_enabled(self) -> bool:
        with self._lock:
            return self.enabled

    def get_whitelist(self) -> list[str]:
        with self._lock:
            return sorted(self.whitelist)

    def is_whitelisted(self, page_url: str) -> bool:
        host = _extract_host(page_url)
        if not host:
            return False
        with self._lock:
            return any(_host_matches_domain(host, d) for d in self.whitelist)

    def toggle_whitelist(self, page_url: str) -> bool:
        """Ajoute/retire le domaine de la liste blanche. Retourne True si maintenant en liste blanche."""
        host = _extract_host(page_url)
        if not host:
            return False
        with self._lock:
            if host in self.whitelist:
                self.whitelist.discard(host)
                return False
            self.whitelist.add(host)
            return True

    def is_ad_domain(self, url: str) -> bool:
        if is_youtube_media_safe_url(url):
            return False
        if is_captcha_or_challenge_url(url) or is_builtin_safe_url(url) or is_whatsapp_host_url(url):
            return False
        host = _extract_host(url)
        if not host:
            return False
        labels = host.split(".")
        with self._lock:
            blocked = self._blocked_domains
            exceptions = self._exception_domains
        for i in range(len(labels) - 1):
            cand = ".".join(labels[i:])
            if cand in exceptions:
                return False
            if cand in blocked:
                return True
        return False

    def is_ad_url(self, req_url: str, page_url: str = "") -> bool:
        """Retourne True si req_url doit être bloqué par AdBlock."""
        url = (req_url or "").strip()
        if not url:
            return False
        if not self.is_enabled():
            return False
        if is_youtube_media_safe_url(url):
            return False
        if is_captcha_or_challenge_url(url) or (page_url and is_captcha_or_challenge_url(page_url)):
            return False
        if is_builtin_safe_url(url) or (page_url and is_builtin_safe_url(page_url)):
            return False
        if is_whatsapp_allowed_resource(url, page_url):
            return False
        if page_url and self.is_whitelisted(page_url):
            return False
        if self.is_ad_domain(url):
            return True
        # Ne jamais bloquer une miniature, une image ou un flux vidéo légitime sur un domaine non publicitaire
        if LEGIT_VIDEO_EXT_RE.search(url) or LEGIT_IMAGE_EXT_RE.search(url) or YOUTUBE_THUMB_PATH_RE.search(url):
            return False
        try:
            parsed_path = (urllib.parse.urlparse(url).path or "").lower()
        except Exception:
            parsed_path = ""
        if not parsed_path:
            return False
        if AD_PATH_RE.search(parsed_path):
            return True
        with self._lock:
            tokens = self._path_tokens
        for tok in tokens:
            if tok.startswith("/") and tok in parsed_path:
                return True
        return False

    def should_block_popup(self, target_url: str, page_url: str = "") -> bool:
        """Détermine si une demande de nouvelle fenêtre/pop-up doit être bloquée silencieusement."""
        url = (target_url or "").strip()
        if not url:
            return True
        low = url.lower()
        if low in ("about:blank", "about:srcdoc") or low.startswith("javascript:"):
            return True
        if any(low.startswith(s) for s in BLOCKED_EXTERNAL_SCHEMES):
            return True
        if not (low.startswith("http://") or low.startswith("https://")):
            return True
        if is_captcha_or_challenge_url(url) or is_builtin_safe_url(url) or is_whatsapp_allowed_resource(url, page_url):
            return False
        if self.is_ad_domain(url):
            return True
        if self.is_ad_url(url, page_url):
            return True
        if POPUP_QUERY_RE.search(url) and not LEGIT_VIDEO_EXT_RE.search(url):
            return True
        return False

    @staticmethod
    def is_blocked_external_scheme(url: str) -> bool:
        low = (url or "").strip().lower()
        return any(low.startswith(s) for s in BLOCKED_EXTERNAL_SCHEMES)

    def get_cosmetic_css(self) -> str:
        with self._lock:
            sels = self._cosmetic_selectors
        if not sels:
            return ""
        return ",".join(sels) + "{display:none!important;visibility:hidden!important;pointer-events:none!important;}"

    @staticmethod
    def build_wk_content_rule_list_json(max_rules: int = 35000) -> str:
        """Génère les règles WKContentRuleList JSON pour macOS WKWebView (baseline + snapshot officiel)."""
        domains_ordered: list[str] = list(ADBLOCK_DOMAINS)
        seen: set[str] = {d.lower() for d in domains_ordered}
        try:
            import filter_lists
            snap = filter_lists.load_filter_snapshot()
            for d in snap.get("domains") or []:
                norm = str(d).strip().lower()
                if norm and norm not in seen:
                    seen.add(norm)
                    domains_ordered.append(norm)
                    if len(domains_ordered) >= max_rules:
                        break
        except Exception:
            pass
        rules: list[dict[str, Any]] = []
        for dom in domains_ordered[:max_rules]:
            if any(_host_matches_domain(dom, wd) for wd in CHALLENGE_WHITELIST_DOMAINS):
                continue
            if any(_host_matches_domain(dom, wd) for wd in YOUTUBE_MEDIA_SAFE_DOMAINS):
                continue
            esc = re.escape(dom)
            rules.append({
                "trigger": {"url-filter": rf"^https?://([a-z0-9-]+\.)*{esc}(/|$|:)"},
                "action": {"type": "block"},
            })
        for wd in CHALLENGE_WHITELIST_DOMAINS + YOUTUBE_MEDIA_SAFE_DOMAINS:
            esc_w = re.escape(wd)
            rules.append({
                "trigger": {"url-filter": rf"^https?://([a-z0-9-]+\.)*{esc_w}(/|$|:)"},
                "action": {"type": "ignore-previous-rules"},
            })
        rules.append({
            "trigger": {"url-filter": r"^https?://([a-z0-9-]+\.)*cloudflare\.com/cdn-cgi/"},
            "action": {"type": "ignore-previous-rules"},
        })
        rules.append({
            "trigger": {"url-filter": r"^https?://([a-z0-9-]+\.)*google\.[a-z.]+/(?:sorry|recaptcha)(?:/|$|\?)"},
            "action": {"type": "ignore-previous-rules"},
        })
        rules.append({
            "trigger": {"url-filter": r"^https?://[^/]+/cdn-cgi/(?:challenge-platform|bm)(?:/|$)"},
            "action": {"type": "ignore-previous-rules"},
        })
        return json.dumps(rules, ensure_ascii=False)


class BrowserDataStore:
    """Persistance JSON locale des préférences AdBlock, favoris et historique de navigation."""

    def __init__(self, path: Optional[Path] = None, max_history: int = 300) -> None:
        self._path = Path(path) if path is not None else get_browser_data_path()
        self._max_history = max_history
        self._lock = threading.Lock()
        self._data: dict[str, Any] = {
            "adblock_enabled": True,
            "adblock_whitelist": [],
            "bookmarks": [dict(b) for b in DEFAULT_BOOKMARKS],
            "history": [],
        }
        self.load()

    def load(self) -> None:
        dirty = False
        with self._lock:
            if not self._path.is_file():
                return
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._data["adblock_enabled"] = bool(raw.get("adblock_enabled", True))
                    wl = raw.get("adblock_whitelist")
                    self._data["adblock_whitelist"] = [str(x) for x in wl] if isinstance(wl, list) else []
                    bms = raw.get("bookmarks")
                    if isinstance(bms, list) and bms:
                        cleaned_bms: list[dict[str, str]] = []
                        for b in bms:
                            if not isinstance(b, dict):
                                dirty = True
                                continue
                            raw_u = str(b.get("url") or "")
                            clean_u = sanitize_bookmark_url(raw_u)
                            if not clean_u:
                                dirty = True
                                continue
                            if clean_u != raw_u:
                                dirty = True
                            title_val = INVISIBLE_URL_CHARS_RE.sub("", str(b.get("title") or clean_u)).strip() or clean_u
                            cleaned_bms.append({"title": title_val, "url": clean_u})
                        self._data["bookmarks"] = cleaned_bms
                    hist = raw.get("history")
                    if isinstance(hist, list):
                        self._data["history"] = [
                            {
                                "title": str(h.get("title") or h.get("url")),
                                "url": str(h.get("url")),
                                "ts": float(h.get("ts") or 0.0),
                            }
                            for h in hist
                            if isinstance(h, dict) and h.get("url")
                        ][: self._max_history]
            except Exception:
                pass
        if dirty:
            self.save()

    def save(self) -> None:
        with self._lock:
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self._path.with_name(f"{self._path.name}.tmp")
                tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, self._path)
            except Exception:
                pass

    def get_adblock_enabled(self) -> bool:
        with self._lock:
            return bool(self._data.get("adblock_enabled", True))

    def set_adblock_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._data["adblock_enabled"] = bool(enabled)
        self.save()

    def get_whitelist(self) -> list[str]:
        with self._lock:
            return list(self._data.get("adblock_whitelist") or [])

    def set_whitelist(self, domains: list[str]) -> None:
        with self._lock:
            self._data["adblock_whitelist"] = list(domains)
        self.save()

    def get_bookmarks(self) -> list[dict[str, str]]:
        with self._lock:
            out: list[dict[str, str]] = []
            for b in (self._data.get("bookmarks") or []):
                if not isinstance(b, dict):
                    continue
                clean_u = sanitize_bookmark_url(str(b.get("url") or ""))
                if not clean_u:
                    continue
                out.append({"title": str(b.get("title") or clean_u), "url": clean_u})
            return out

    def is_bookmarked(self, url: str) -> bool:
        clean = sanitize_bookmark_url(url).rstrip("/")
        if not clean:
            return False
        with self._lock:
            return any(sanitize_bookmark_url(str(b.get("url") or "")).rstrip("/") == clean for b in (self._data.get("bookmarks") or []))

    def toggle_bookmark(self, url: str, title: str = "") -> bool:
        """Ajoute ou retire un favori. Retourne True si l'URL est maintenant en favori."""
        clean = sanitize_bookmark_url(url)
        if not clean:
            return False
        norm = clean.rstrip("/")
        clean_title = INVISIBLE_URL_CHARS_RE.sub("", str(title or "")).strip()
        with self._lock:
            bms = list(self._data.get("bookmarks") or [])
            for i, b in enumerate(bms):
                if sanitize_bookmark_url(str(b.get("url") or "")).rstrip("/") == norm:
                    bms.pop(i)
                    self._data["bookmarks"] = bms
                    added = False
                    break
            else:
                bms.append({"title": (clean_title or _extract_host(clean) or clean).strip()[:48], "url": clean})
                self._data["bookmarks"] = bms
                added = True
        self.save()
        return added

    def remove_bookmark(self, url: str) -> None:
        norm = sanitize_bookmark_url(url).rstrip("/")
        if not norm:
            return
        with self._lock:
            self._data["bookmarks"] = [
                b for b in (self._data.get("bookmarks") or [])
                if sanitize_bookmark_url(str(b.get("url") or "")).rstrip("/") != norm
            ]
        self.save()

    def reorder_bookmark(self, from_index: int, to_index: int) -> bool:
        """Déplace un favori de from_index vers to_index et sauvegarde immédiatement."""
        with self._lock:
            bms = list(self._data.get("bookmarks") or [])
            n = len(bms)
            if n < 2:
                return False
            src = int(from_index)
            dst = max(0, min(n - 1, int(to_index)))
            if src < 0 or src >= n or src == dst:
                return False
            item = bms.pop(src)
            bms.insert(dst, item)
            self._data["bookmarks"] = bms
        self.save()
        return True

    def rename_bookmark(self, url: str, new_title: str) -> bool:
        """Renomme un favori existant (URL normalisée) et sauvegarde immédiatement."""
        norm = sanitize_bookmark_url(url).rstrip("/")
        clean_title = INVISIBLE_URL_CHARS_RE.sub("", str(new_title or "")).strip()[:48]
        if not norm or not clean_title:
            return False
        changed = False
        with self._lock:
            bms = list(self._data.get("bookmarks") or [])
            for b in bms:
                if sanitize_bookmark_url(str(b.get("url") or "")).rstrip("/") == norm:
                    if str(b.get("title") or "") != clean_title:
                        b["title"] = clean_title
                        changed = True
                    break
            if changed:
                self._data["bookmarks"] = bms
        if changed:
            self.save()
        return changed

    def get_history(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(h) for h in (self._data.get("history") or [])[:limit]]

    def add_history(self, url: str, title: str = "") -> None:
        clean = (url or "").strip()
        if not clean.startswith(("http://", "https://")):
            return
        with self._lock:
            hist = [h for h in (self._data.get("history") or []) if h.get("url") != clean]
            hist.insert(0, {"url": clean, "title": (title or clean).strip()[:120], "ts": time.time()})
            self._data["history"] = hist[: self._max_history]
        self.save()

    def clear_history(self) -> None:
        with self._lock:
            self._data["history"] = []
        self.save()

    def suggest(self, prefix: str, limit: int = 6) -> list[dict[str, str]]:
        q = (prefix or "").strip().lower()
        if not q:
            return []
        results: list[dict[str, str]] = []
        seen: set[str] = set()
        with self._lock:
            pool = list(self._data.get("bookmarks") or []) + list(self._data.get("history") or [])
        for item in pool:
            u = str(item.get("url") or "")
            t = str(item.get("title") or u)
            if u in seen:
                continue
            if q in u.lower() or q in t.lower():
                seen.add(u)
                results.append({"title": t, "url": u})
                if len(results) >= limit:
                    break
        return results


# Script document-start : anti-pop-up agressif, CSS anti-bannières/overlays transparents & find-in-page
DOCUMENT_START_SHIELD_JS = r"""
(function() {
  if (window.__netdropShieldInstalled) return;
  window.__netdropShieldInstalled = true;
  if (typeof window.__netdropAdblock === "undefined") {
    window.__netdropAdblock = true;
  }

  var AD_HOST_RE = /(?:doubleclick\.net|googlesyndication\.com|googleadservices\.com|popads\.net|popcash\.net|exoclick\.com|exosrv\.com|realsrv\.com|propellerads\.com|propellerclick\.com|adsterra\.com|highcpmgate\.com|highperformanceformat\.com|profitablegatecpm\.com|topcreativeformat\.com|juicyads\.com|trafficjunky\.net|clickadu\.com|hilltopads\.(?:net|com)|ad-?maven\.com|mgid\.com|taboola\.com|outbrain\.com|revcontent\.com|monetag\.com|alwingulla\.com|onclickalgo\.com|tsyndicate\.com|magsrv\.com|pemsrv\.com|adf\.ly|ouo\.io|shrinkme\.io)/i;
  var AD_QUERY_RE = /(?:[?&])(?:zoneid|clickid|popunder|aff_id|banner_id|pubid|click_id)=/i;
  var EXT_SCHEME_RE = /^(?:intent|market|chrome|microsoft-edge|ms-windows-store):/i;
  var CAPTCHA_HOST_RE = /(?:^|\.)(?:gstatic\.com|recaptcha\.net|challenges\.cloudflare\.com|hcaptcha\.com|js\.stripe\.com|arkoselabs\.com|funcaptcha\.com)$/i;

  function isCaptchaPage() {
    try {
      var h = (location.hostname || "").toLowerCase();
      var p = (location.pathname || "").toLowerCase();
      if (CAPTCHA_HOST_RE.test(h)) return true;
      if (/(?:^|\.)cloudflare\.com$/i.test(h) && /^\/cdn-cgi(?:\/|$)/i.test(p)) return true;
      if (/^\/cdn-cgi\/(?:challenge-platform|bm)(?:\/|$)/i.test(p)) return true;
      if (/(?:^|\.)google\.[a-z.]+$/i.test(h) && /^\/(?:sorry|recaptcha)(?:\/|$|\?)/i.test(p)) return true;
    } catch (_e) {}
    return false;
  }

  // Sortie immédiate sur les pages/iframes de vérification (Cloudflare, reCAPTCHA, hCaptcha, Stripe, Arkose/FunCaptcha)
  // afin de préserver toutes les APIs JS natives ([native code]) sans interférence.
  if (isCaptchaPage()) return;

  function isWhatsAppPage() {
    try {
      var h = (location.hostname || "").toLowerCase();
      return /(?:^|\.)whatsapp\.com$/i.test(h);
    } catch (_e) {}
    return false;
  }

  function isYouTubePage() {
    try {
      var h = (location.hostname || "").toLowerCase();
      return /(?:^|\.)(?:youtube\.com|youtu\.be)$/i.test(h);
    } catch (_e) {}
    return false;
  }

  function isMetaAppPage() {
    try {
      var h = (location.hostname || "").toLowerCase();
      return /(?:^|\.)(?:facebook\.com|fb\.com|fb\.watch|messenger\.com|instagram\.com)$/i.test(h);
    } catch (_e) {}
    return false;
  }

  function postShortcutMessage(shortcutKey, shiftFlag) {
    try {
      var payload = JSON.stringify({
        __netdrop: true,
        type: "shortcut",
        key: shortcutKey,
        shift: Boolean(shiftFlag)
      });
      if (window.chrome && window.chrome.webview && typeof window.chrome.webview.postMessage === "function") {
        window.chrome.webview.postMessage(payload);
        return true;
      }
      if (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.netdrop) {
        window.webkit.messageHandlers.netdrop.postMessage({
          __netdrop: true, type: "shortcut", key: shortcutKey, shift: Boolean(shiftFlag)
        });
        return true;
      }
    } catch (_e) {}
    return false;
  }

  function bindGlobalShortcutRelay() {
    window.addEventListener("keydown", function(ev) {
      try {
        var k = (ev.key || "").toLowerCase();
        var shortcutKey = "";
        var shiftFlag = Boolean(ev.shiftKey);
        if (ev.altKey && !ev.ctrlKey && !ev.metaKey) {
          if (k === "arrowleft") shortcutKey = "alt_left";
          else if (k === "arrowright") shortcutKey = "alt_right";
        } else if (ev.ctrlKey && !ev.altKey && !ev.metaKey && k === "f5") {
          shortcutKey = "hard_reload";
        } else if (ev.ctrlKey && shiftFlag && !ev.altKey && !ev.metaKey && k === "r") {
          shortcutKey = "hard_reload";
        } else if (!ev.ctrlKey && !ev.altKey && !ev.metaKey && k === "f5") {
          shortcutKey = "f5";
        } else if (ev.ctrlKey && !ev.altKey && !ev.metaKey) {
          if (k === "t" || k === "w" || k === "l" || k === "r" || (k === "n" && shiftFlag) || (k === "p" && shiftFlag)) {
            shortcutKey = k;
          }
        }
        if (!shortcutKey) return;
        if (postShortcutMessage(shortcutKey, shiftFlag)) {
          ev.preventDefault();
          ev.stopPropagation();
        }
      } catch (_e) {}
    }, true);
  }

  function postNativeMessage(type, extra) {
    try {
      var data = Object.assign({ __netdrop: true, type: type }, extra || {});
      if (window.chrome && window.chrome.webview && typeof window.chrome.webview.postMessage === "function") {
        window.chrome.webview.postMessage(JSON.stringify(data));
        return true;
      }
      if (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.netdrop) {
        window.webkit.messageHandlers.netdrop.postMessage(data);
        return true;
      }
    } catch (_e) {}
    return false;
  }

  function notifyNewTab(u) {
    var clean = String(u || "").trim();
    if (!clean || !/^https?:\/\//i.test(clean)) return;
    try {
      if (postNativeMessage("request_new_tab", { url: clean })) return;
    } catch (_e) {}
    try {
      if (window.pywebview && window.pywebview.api && window.pywebview.api.request_new_tab) {
        window.pywebview.api.request_new_tab(clean);
      }
    } catch (_e) {}
  }

  function bindNewTabLinkListeners() {
    if (window.__ndNewTabLinksBound) return;
    window.__ndNewTabLinksBound = true;
    document.addEventListener("click", function(ev) {
      try {
        if (!(ev.ctrlKey || ev.metaKey) || ev.button !== 0) return;
        var a = ev.target && typeof ev.target.closest === "function" ? ev.target.closest("a[href]") : null;
        if (!a || !a.href) return;
        var href = String(a.href);
        if (/^https?:\/\//i.test(href)) {
          ev.preventDefault();
          ev.stopPropagation();
          notifyNewTab(href);
        }
      } catch (_e) {}
    }, true);
    document.addEventListener("auxclick", function(ev) {
      try {
        if (ev.button !== 1) return;
        var a = ev.target && typeof ev.target.closest === "function" ? ev.target.closest("a[href]") : null;
        if (!a || !a.href) return;
        var href = String(a.href);
        if (/^https?:\/\//i.test(href)) {
          ev.preventDefault();
          ev.stopPropagation();
          notifyNewTab(href);
        }
      } catch (_e) {}
    }, true);
  }

  // Sur WhatsApp Web : zéro CSS injecté, zéro surcharge window.open, zéro mode sombre forcé.
  // On conserve uniquement le relais des raccourcis clavier, la détection de blocage #initial_startup
  // et l'ouverture Ctrl+Clic / clic molette des liens externes dans un nouvel onglet.
  if (isWhatsAppPage()) {
    bindGlobalShortcutRelay();
    bindNewTabLinkListeners();
    try {
      if (window === window.top) {
        var waStuckSent = false;
        var waHealthySent = false;
        function isWaUiMounted() {
          try {
            return Boolean(document.querySelector('#pane-side, #side, [data-testid="qrcode"], canvas[aria-label], [data-ref]'));
          } catch (_e) {
            return false;
          }
        }
        function isWaStartupVisible() {
          try {
            var el = document.getElementById("initial_startup");
            if (!el) return false;
            var cs = window.getComputedStyle(el);
            return cs.display !== "none" && cs.visibility !== "hidden" && cs.opacity !== "0";
          } catch (_e) {
            return false;
          }
        }
        function checkWaHealth() {
          if (isWaUiMounted() && document.styleSheets && document.styleSheets.length > 0 && !isWaStartupVisible()) {
            if (!waHealthySent) {
              waHealthySent = true;
              postNativeMessage("page_healthy", { url: location.href });
            }
            return true;
          }
          return false;
        }
        setTimeout(function() {
          if (checkWaHealth()) return;
          var noStyles = !document.styleSheets || document.styleSheets.length === 0;
          if (!waStuckSent && (isWaStartupVisible() || noStyles)) {
            waStuckSent = true;
            postNativeMessage("page_stuck_detected", {
              url: location.href,
              reason: noStyles ? "missing_stylesheets" : "initial_startup_timeout"
            });
          }
          var tries = 0;
          var poll = setInterval(function() {
            tries += 1;
            if (checkWaHealth() || tries >= 15) {
              clearInterval(poll);
            }
          }, 2000);
        }, 10000);
      }
    } catch (_e) {}
    return;
  }

  function isAdPopupUrl(u) {
    if (!u || typeof u !== "string") return true;
    var s = u.trim();
    if (!s || s === "about:blank" || /^javascript:/i.test(s)) return true;
    if (EXT_SCHEME_RE.test(s)) return true;
    if (AD_HOST_RE.test(s) || AD_QUERY_RE.test(s)) return true;
    return false;
  }

  function notifyBlocked(u) {
    try {
      if (window.pywebview && window.pywebview.api && window.pywebview.api.report_ad_blocked) {
        window.pywebview.api.report_ad_blocked(String(u || "popup"));
      }
    } catch (_e) {}
  }

  // Neutraliser window.open : bloque les pubs/pop-unders et ouvre les liens légitimes dans un onglet interne
  // (préservé nativement sur les apps Meta pour ne pas perturber leurs popups/connexions)
  if (!isMetaAppPage()) {
    try {
      var _origOpen = window.open;
      Object.defineProperty(window, "open", {
        configurable: true,
        writable: true,
        value: function(url) {
          var u = url ? String(url) : "";
          if (EXT_SCHEME_RE.test(u)) {
            notifyBlocked(u);
            return null;
          }
          if (window.__netdropAdblock && isAdPopupUrl(u)) {
            notifyBlocked(u);
            return null;
          }
          if (u && /^https?:\/\//i.test(u)) {
            notifyNewTab(u);
            return null;
          }
          return _origOpen ? null : null;
        }
      });
    } catch (_e) {}
  }

  // CSS anti-bannières pub & neutralisation des overlays transparents clickjacking
  var STYLE_ID = "netdrop-adblock-css";
  function applyAdblockCss() {
    try {
      var existing = document.getElementById(STYLE_ID);
      if (!window.__netdropAdblock || isCaptchaPage()) {
        if (existing) existing.remove();
        return;
      }
      if (existing) return;
      var st = document.createElement("style");
      st.id = STYLE_ID;
      var rules = [
        "ins.adsbygoogle, [id^='google_ads_'], [id*='popunder'], [class*='popunder'],",
        ".ad-banner, .adsbox, .exo-ad, [data-zone-id],",
        "iframe[src*='doubleclick.net'], iframe[src*='googlesyndication'], iframe[src*='exoclick'],",
        "iframe[src*='adsterra'], iframe[src*='popads'], iframe[src*='propellerads'],",
        "a[href*='popads.net'], a[href*='exoclick.com'], a[href*='adsterra.com'], a[href*='clickadu.com'] {",
        "  display: none !important; visibility: hidden !important; pointer-events: none !important;",
        "}",
        "div[data-nd-overlay='1'], a[data-nd-overlay='1'] {",
        "  pointer-events: none !important; display: none !important;",
        "}"
      ];
      if (!isYouTubePage()) {
        rules.unshift(".ad-container, .ad-overlay { display: none !important; visibility: hidden !important; pointer-events: none !important; }");
      }
      st.textContent = rules.join("\n");
      (document.head || document.documentElement).appendChild(st);
    } catch (_e) {}
  }

  // Protège strictement les lecteurs vidéo et leurs contrôles (1er clic Lecture/Pause toujours libre)
  var PLAYER_SELECTOR = "video,audio,button,input,select,label,canvas,.vjs-control-bar,.vjs-big-play-button,.video-js,.plyr,.plyr__controls,.jwplayer,.jw-controls,.jw-overlay,.shaka-controls-container,.html5-video-player,.ytp-chrome-bottom,[class*='player'],[class*='control'],[role='button'],[role='slider'],#netdrop-inapp-float-btn";
  var EXPLICIT_AD_ATTR_RE = /(?:popunder|clickunder|ad-overlay|exo-ad|adsterra|propeller|exoclick)/i;

  function isProtectedPlayerTarget(el) {
    try {
      if (!el || el.nodeType !== 1) return false;
      var tag = (el.tagName || "").toUpperCase();
      if (tag === "VIDEO" || tag === "AUDIO" || tag === "BUTTON" || tag === "INPUT" || tag === "SELECT" || tag === "LABEL" || tag === "CANVAS") {
        return true;
      }
      if (el.id && el.id.indexOf("netdrop") >= 0) return true;
      if (typeof el.closest === "function" && el.closest(PLAYER_SELECTOR)) {
        return true;
      }
    } catch (_e) {}
    return false;
  }

  function isExplicitAdOverlayEl(el, videoHost) {
    try {
      if (!el || el.nodeType !== 1) return false;
      var tag = (el.tagName || "").toUpperCase();
      if (tag === "A") {
        var href = String(el.getAttribute("href") || el.href || "");
        if (!href) return false;
        if (EXT_SCHEME_RE.test(href) || AD_HOST_RE.test(href) || AD_QUERY_RE.test(href)) {
          return true;
        }
        if ((el.getAttribute("target") || "").toLowerCase() === "_blank" && /^https?:\/\//i.test(href)) {
          try {
            var ah = new URL(href).hostname.replace(/^www\./i, "").toLowerCase();
            if (videoHost && ah && ah !== videoHost) return true;
          } catch (_e) {}
        }
        return false;
      }
      var marker = String(el.id || "") + " " + String(el.className || "");
      if (EXPLICIT_AD_ATTR_RE.test(marker)) return true;
      if (el.hasAttribute && (el.hasAttribute("data-zone-id") || el.hasAttribute("data-ad") || el.hasAttribute("data-popunder"))) {
        return true;
      }
    } catch (_e) {}
    return false;
  }

  // Détecte et neutralise UNIQUEMENT les vrais overlays publicitaires (jamais les <div> transparents des lecteurs vidéo)
  function neutralizeVideoOverlays() {
    if (!window.__netdropAdblock || isCaptchaPage() || isMetaAppPage()) return;
    try {
      var curHost = (location.hostname || "").replace(/^www\./i, "").toLowerCase();
      var vids = document.querySelectorAll("video");
      for (var i = 0; i < vids.length; i++) {
        var v = vids[i];
        var vr = v.getBoundingClientRect();
        if (vr.width < 150 || vr.height < 90) continue;
        var cx = vr.left + vr.width / 2;
        var cy = vr.top + vr.height / 2;
        var topEl = document.elementFromPoint(cx, cy);
        if (!topEl || topEl === v || topEl.contains(v)) continue;
        if (topEl.id && topEl.id.indexOf("netdrop") >= 0) continue;
        // Ne jamais masquer un élément du lecteur ou sans marqueur pub explicite
        if (isExplicitAdOverlayEl(topEl, curHost) && !topEl.querySelector("video, button, input")) {
          var er = topEl.getBoundingClientRect();
          if (er.width >= vr.width * 0.4 && er.height >= vr.height * 0.4) {
            topEl.setAttribute("data-nd-overlay", "1");
            topEl.style.setProperty("pointer-events", "none", "important");
            topEl.style.setProperty("display", "none", "important");
            notifyBlocked("video-overlay");
          }
          continue;
        }
        if (isProtectedPlayerTarget(topEl)) continue;
      }
    } catch (_e) {}
  }

  window.__netdropSetAdblock = function(flag) {
    window.__netdropAdblock = Boolean(flag);
    applyAdblockCss();
  };

  window.__netdropFind = function(query, backwards) {
    try {
      if (!query) return false;
      if (typeof window.find === "function") {
        return Boolean(window.find(String(query), false, Boolean(backwards), true, false, false, false));
      }
    } catch (_e) {}
    return false;
  };

  // Bloquer les clics sur liens externes / pubs / target=_blank agressifs
  // sans jamais intercepter les clics sur <video> ou les contrôles du lecteur
  document.addEventListener("click", function(ev) {
    try {
      var rawTarget = ev.target;
      var anchor = rawTarget;
      while (anchor && anchor.tagName !== "A") anchor = anchor.parentElement;
      if (anchor && anchor.href) {
        var href = String(anchor.href);
        if (EXT_SCHEME_RE.test(href)) {
          ev.preventDefault(); ev.stopPropagation();
          notifyBlocked(href);
          return;
        }
        if (window.__netdropAdblock && (AD_HOST_RE.test(href) || AD_QUERY_RE.test(href))) {
          ev.preventDefault(); ev.stopPropagation();
          notifyBlocked(href);
          return;
        }
        if (isProtectedPlayerTarget(rawTarget)) {
          return;
        }
        if (anchor.target === "_blank" && /^https?:\/\//i.test(href)) {
          ev.preventDefault(); ev.stopPropagation();
          notifyNewTab(href);
        }
        return;
      }
      if (isProtectedPlayerTarget(rawTarget)) {
        return;
      }
    } catch (_e) {}
  }, true);

  // Verrouillage permanent de la page (indépendant d'AdBlock) :
  // empêche le déplacement, l'édition accidentelle et les bandes noires latérales
  var PAGE_LOCK_STYLE_ID = "netdrop-page-lock-css";
  function applyPageLock() {
    try {
      document.designMode = "off";
      if (document.documentElement && document.documentElement.contentEditable === "true") {
        document.documentElement.contentEditable = "false";
      }
      if (document.body && document.body.contentEditable === "true") {
        document.body.contentEditable = "false";
      }
    } catch (_e) {}
    try {
      if (!document.getElementById(PAGE_LOCK_STYLE_ID)) {
        var lockSt = document.createElement("style");
        lockSt.id = PAGE_LOCK_STYLE_ID;
        if (isYouTubePage() || isMetaAppPage()) {
          // Préserver IntersectionObserver, modals et lazy-load natif sur YouTube et les apps Meta
          lockSt.textContent = [
            "html, body {",
            "  overscroll-behavior-x: none !important;",
            "  box-sizing: border-box !important;",
            "}",
            "iframe, video {",
            "  max-width: 100% !important;",
            "}"
          ].join("\n");
        } else {
          lockSt.textContent = [
            "html, body {",
            "  overscroll-behavior-x: none !important;",
            "  overflow-x: clip !important;",
            "  max-width: 100vw !important;",
            "  box-sizing: border-box !important;",
            "}",
            "iframe, video {",
            "  max-width: 100% !important;",
            "}"
          ].join("\n");
        }
        (document.head || document.documentElement).appendChild(lockSt);
      }
    } catch (_e) {}
  }

  // Empêcher le glisser-déposer accidentel sur <iframe>, <video>, lecteurs & bouton flottant
  // (sans jamais bloquer les clics simples Lecture/Pause ni les barres de progression)
  document.addEventListener("dragstart", function(ev) {
    try {
      var t = ev.target;
      if (!t || t.nodeType !== 1) return;
      var tag = (t.tagName || "").toUpperCase();
      if (tag === "IFRAME" || tag === "VIDEO" || (t.id && t.id.indexOf("netdrop") >= 0) ||
          (typeof t.closest === "function" && t.closest("video,iframe,.video-js,.jwplayer,.plyr,#netdrop-inapp-float-btn"))) {
        ev.preventDefault();
      }
    } catch (_e) {}
  }, true);

  // Bloquer l'auto-scroll pan au bouton central de la souris (hors liens)
  document.addEventListener("mousedown", function(ev) {
    try {
      if (ev.button === 1) {
        var a = ev.target && typeof ev.target.closest === "function" ? ev.target.closest("a[href]") : null;
        if (!a) ev.preventDefault();
      }
    } catch (_e) {}
  }, true);

  // Bloquer le zoom involontaire Ctrl+molette qui décale la vue
  window.addEventListener("wheel", function(ev) {
    if (ev.ctrlKey) {
      ev.preventDefault();
    }
  }, { passive: false });

  // Relayer les raccourcis navigateur (Ctrl+T, Ctrl+Shift+T, Ctrl+Shift+N, Ctrl+W, Ctrl+L, Ctrl+R, Ctrl+Shift+R, F5, Ctrl+F5, Alt+Left/Right) vers l'hôte NetDrop
  bindGlobalShortcutRelay();
  bindNewTabLinkListeners();

  // Gestion douce des pubs pré-roll YouTube (zéro interception fetch/XHR, zéro suppression #movie_player)
  var _ytAdPrevMuted = null;
  function handleYouTubeAdIfShowing() {
    if (!isYouTubePage()) return;
    try {
      var player = document.querySelector("#movie_player");
      if (!player) return;
      var adActive = player.classList.contains("ad-showing") || player.classList.contains("ad-interrupting");
      var v = player.querySelector("video");
      if (!window.__netdropAdblock) {
        if (_ytAdPrevMuted !== null && v) {
          v.muted = _ytAdPrevMuted;
          _ytAdPrevMuted = null;
        }
        return;
      }
      if (adActive) {
        if (v) {
          if (_ytAdPrevMuted === null) _ytAdPrevMuted = Boolean(v.muted);
          if (!v.muted) v.muted = true;
        }
        var skipBtn = player.querySelector(".ytp-ad-skip-button, .ytp-ad-skip-button-modern, .ytp-skip-ad-button");
        if (skipBtn && typeof skipBtn.click === "function") {
          skipBtn.click();
        } else if (v && isFinite(v.duration) && v.duration > 0 && v.currentTime < v.duration - 0.1) {
          v.currentTime = v.duration;
        }
      } else if (_ytAdPrevMuted !== null) {
        if (v) v.muted = _ytAdPrevMuted;
        _ytAdPrevMuted = null;
      }
    } catch (_e) {}
  }

  function kickstartYouTubeSpaPlayback() {
    if (!isYouTubePage()) return;
    try {
      var p = (location.pathname || "").toLowerCase();
      if (!/^\/(?:watch|shorts)(?:\/|$)/.test(p)) return;
      var player = document.querySelector("#movie_player");
      if (!player) return;
      if (player.classList.contains("ad-showing") || player.classList.contains("ad-interrupting")) return;
      var v = player.querySelector("video");
      if (v && v.paused && v.currentTime === 0 && v.readyState >= 2) {
        var res = v.play();
        if (res && typeof res.catch === "function") {
          res.catch(function() {});
        }
      }
    } catch (_e) {}
  }

  // Reprise automatique des miniatures YouTube bloquées ou vides au premier chargement (sans modifier sqp/rs)
  var _ytThumbWakeCount = 0;
  var _ytThumbScrollTimer = null;
  var _YT_THUMB_SELECTOR = "ytd-thumbnail img, yt-thumbnail-view-model img, ytm-shorts-lockup-view-model img, img.yt-core-image, img.ytCoreImageHost";

  function _wakeYouTubeLazyObserver() {
    if (_ytThumbWakeCount >= 2) return;
    _ytThumbWakeCount += 1;
    try {
      window.dispatchEvent(new Event("scroll"));
    } catch (_e) {}
  }

  function recoverYouTubeThumbnails() {
    if (!isYouTubePage() || document.hidden) return;
    try {
      var imgs = document.querySelectorAll(_YT_THUMB_SELECTOR);
      var vh = window.innerHeight || document.documentElement.clientHeight || 900;
      var now = Date.now();
      var needsWake = false;
      for (var i = 0; i < imgs.length; i++) {
        var img = imgs[i];
        if (!img || !img.getBoundingClientRect) continue;
        var rect = img.getBoundingClientRect();
        if (rect.width < 60 || rect.height < 40) continue;
        if (rect.top >= vh + 350 || rect.bottom <= -200) continue;
        var origSrc = img.getAttribute("src") || "";
        if (!origSrc) {
          needsWake = true;
          continue;
        }
        if (!/^https?:\/\//i.test(origSrc)) continue;
        if (img.complete && img.naturalWidth > 0) continue;
        var retries = parseInt(img.dataset.ndThumbRetry || "0", 10) || 0;
        if (retries >= 2) continue;
        var firstSeen = parseInt(img.dataset.ndThumbSeen || "0", 10) || 0;
        var broken = img.complete && img.naturalWidth === 0;
        if (!broken) {
          if (!firstSeen) {
            img.dataset.ndThumbSeen = String(now);
            continue;
          }
          if ((now - firstSeen) < 2200) continue;
        }
        img.dataset.ndThumbRetry = String(retries + 1);
        img.dataset.ndThumbSeen = String(now);
        try {
          img.loading = "eager";
        } catch (_e) {}
        (function(targetImg, keptSrc) {
          try {
            targetImg.removeAttribute("src");
          } catch (_e) {}
          var reapply = function() {
            try {
              if (!targetImg.getAttribute("src")) {
                targetImg.setAttribute("src", keptSrc);
                targetImg.dataset.ndThumbSeen = String(Date.now());
              }
            } catch (_e) {}
          };
          if (typeof window.requestAnimationFrame === "function") {
            window.requestAnimationFrame(reapply);
          } else {
            setTimeout(reapply, 16);
          }
        })(img, origSrc);
      }
      if (needsWake) {
        _wakeYouTubeLazyObserver();
      }
    } catch (_e) {}
  }

  function _scheduleYouTubeThumbRecoveryBurst() {
    setTimeout(recoverYouTubeThumbnails, 1200);
    setTimeout(recoverYouTubeThumbnails, 2800);
    setTimeout(recoverYouTubeThumbnails, 5000);
    setTimeout(recoverYouTubeThumbnails, 8000);
  }

  if (isYouTubePage()) {
    window.addEventListener("yt-navigate-finish", function() {
      _ytThumbWakeCount = 0;
      setTimeout(kickstartYouTubeSpaPlayback, 350);
      setTimeout(kickstartYouTubeSpaPlayback, 900);
      _scheduleYouTubeThumbRecoveryBurst();
    });
    window.addEventListener("load", function() {
      recoverYouTubeThumbnails();
      _scheduleYouTubeThumbRecoveryBurst();
    });
    window.addEventListener("scroll", function() {
      if (_ytThumbScrollTimer) clearTimeout(_ytThumbScrollTimer);
      _ytThumbScrollTimer = setTimeout(recoverYouTubeThumbnails, 500);
    }, { passive: true });
    setInterval(handleYouTubeAdIfShowing, 450);
    setInterval(recoverYouTubeThumbnails, 2500);
    _scheduleYouTubeThumbRecoveryBurst();
  }

  applyPageLock();
  applyAdblockCss();
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function() {
      applyPageLock();
      applyAdblockCss();
      neutralizeVideoOverlays();
      handleYouTubeAdIfShowing();
      recoverYouTubeThumbnails();
    });
  } else {
    neutralizeVideoOverlays();
    handleYouTubeAdIfShowing();
    recoverYouTubeThumbnails();
  }
  setInterval(neutralizeVideoOverlays, 1500);
})();
"""
