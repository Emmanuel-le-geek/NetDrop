"""Navigateur web intégré NetDrop (Windows WebView2 / macOS WKWebView via pywebview).

Architecture sous-processus dédié (`--browser-worker`) :
- Élimine tout conflit de boucle événementielle entre CustomTkinter et WinForms/AppKit.
- Reparente nativement la fenêtre WebView2 dans le cadre CustomTkinter sous Windows.
- Intercepte en priorité les vrais flux vidéo (.m3u8 master avant index, .mpd, .mp4)
  avec leurs en-têtes (Referer, User-Agent) et injecte un bouton flottant unique.
- Persiste le profil & les cookies dans `%APPDATA%\\NetDrop\\browser_profile` (Windows)
  ou `~/Library/Application Support/NetDrop/browser_profile` (macOS) et exporte
  automatiquement `netdrop_cookies.txt` pour `yt-dlp` / `video_downloader.py`.
"""

from __future__ import annotations

import ctypes
import email.utils
from http.cookies import SimpleCookie
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Optional

import customtkinter as ctk
import tkinter as tk

from video_downloader import (
    get_browser_cookies_txt_path,
    get_browser_profile_dir,
    write_netscape_cookies_file,
)

logger = logging.getLogger("netdrop.browser")

# Couleurs alignées sur le thème sombre NetDrop
BG_DARK = "#0b1220"
SURFACE = "#111a2e"
CARD_BG = "#162238"
CARD_ALT = "#1c2b45"
BORDER = "#263653"
ACCENT = "#3b82f6"
ACCENT_HOVER = "#2563eb"
CYAN = "#38bdf8"
GREEN = "#22c55e"
GREEN_HOVER = "#16a34a"
ORANGE = "#f59e0b"
TEXT_PRIMARY = "#f8fafc"
TEXT_SECONDARY = "#94a3b8"

HOME_SHORTCUTS: list[tuple[str, str, str]] = [
    ("YouTube", "https://www.youtube.com", "▶"),
    ("Facebook", "https://www.facebook.com", "f"),
    ("TikTok", "https://www.tiktok.com", "♪"),
    ("Google", "https://www.google.com", "G"),
]

VIDEO_HOST_RE = re.compile(
    r"(?:^|\.)(?:youtube\.com|youtu\.be|tiktok\.com|facebook\.com|fb\.watch|"
    r"instagram\.com|vimeo\.com|twitter\.com|x\.com|twitch\.tv|dailymotion\.com)$",
    re.IGNORECASE,
)

MEDIA_URL_RE = re.compile(
    r"(?:\.m3u8(?:\?|$|#)|\.mpd(?:\?|$|#)|/master\.m3u8|/index[^/?#]*\.m3u8|"
    r"/playlist\.m3u8|\.(?:mp4|webm|mov)(?:\?|$|#))",
    re.IGNORECASE,
)

IGNORE_SEGMENT_RE = re.compile(
    r"(?:\.ts(?:\?|$|#)|\.m4s(?:\?|$|#)|\.m4v(?:\?|$|#)|\.m4a(?:\?|$|#)|"
    r"/init\.mp4|googlevideo\.com/videoplayback|doubleclick\.net|googlesyndication|/ads/)",
    re.IGNORECASE,
)

MEDIA_CONTENT_TYPE_RE = re.compile(
    r"(?:mpegurl|vnd\.apple\.mpegurl|dash\+xml|video/mp4|video/webm)",
    re.IGNORECASE,
)

MASTER_URL_RE = re.compile(r"/(?:master|playlist)\.m3u8", re.IGNORECASE)


def normalize_browser_input(raw: str) -> str:
    """Convertit une saisie barre d'adresse en URL ou recherche Google."""
    text = (raw or "").strip()
    if not text:
        return "https://www.google.com"
    if re.match(r"^(?:https?|file)://", text, re.IGNORECASE):
        return text
    if text.lower().startswith("about:"):
        return text
    if " " not in text and (
        re.match(r"^(?:localhost|127\.0\.0\.1|\d{1,3}(?:\.\d{1,3}){3})(?::\d+)?(?:/.*)?$", text, re.IGNORECASE)
        or ("." in text and re.match(r"^[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?::\d+)?(?:/.*)?$", text))
    ):
        return f"https://{text}"
    return f"https://www.google.com/search?q={urllib.parse.quote_plus(text)}"


def is_known_video_platform(url: str) -> bool:
    if not url:
        return False
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        return bool(VIDEO_HOST_RE.search(host))
    except Exception:
        return False


def build_home_html() -> str:
    """Page d'accueil sombre intégrée (sans dépendance réseau)."""
    cards = []
    for label, url, icon in HOME_SHORTCUTS:
        cards.append(
            f'<a class="card" href="{url}">'
            f'<div class="icon">{icon}</div>'
            f'<div class="label">{label}</div>'
            f'<div class="sub">{urllib.parse.urlparse(url).hostname}</div>'
            f"</a>"
        )
    cards_html = "\n".join(cards)
    return f"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Accueil — Navigateur NetDrop</title>
<style>
  * {{ box-sizing: border-box; }}
  html, body {{
    margin: 0; padding: 0; min-height: 100%;
    background: #0b1220; color: #f8fafc;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  }}
  .wrap {{
    max-width: 760px; margin: 0 auto; padding: 64px 24px 40px;
    text-align: center;
  }}
  h1 {{ margin: 0 0 8px; font-size: 32px; letter-spacing: -0.5px; }}
  .subtitle {{ color: #94a3b8; font-size: 14px; margin-bottom: 28px; }}
  form {{
    display: flex; gap: 10px; max-width: 580px; margin: 0 auto 38px;
  }}
  input {{
    flex: 1; padding: 13px 16px; border-radius: 12px;
    border: 1px solid #263653; background: #111a2e; color: #f8fafc;
    font-size: 14px; outline: none;
  }}
  input:focus {{ border-color: #38bdf8; }}
  button {{
    padding: 0 22px; border: none; border-radius: 12px;
    background: #3b82f6; color: #fff; font-weight: 700; font-size: 14px;
    cursor: pointer;
  }}
  button:hover {{ background: #2563eb; }}
  .grid {{
    display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
    gap: 14px;
  }}
  .card {{
    display: block; text-decoration: none; color: #f8fafc;
    background: #162238; border: 1px solid #263653; border-radius: 14px;
    padding: 22px 14px; transition: transform .12s ease, border-color .12s ease;
  }}
  .card:hover {{ transform: translateY(-2px); border-color: #38bdf8; }}
  .icon {{
    width: 48px; height: 48px; border-radius: 12px; margin: 0 auto 10px;
    display: flex; align-items: center; justify-content: center;
    background: #1c2b45; color: #38bdf8; font-size: 22px; font-weight: 800;
  }}
  .label {{ font-weight: 700; font-size: 15px; }}
  .sub {{ margin-top: 4px; color: #94a3b8; font-size: 11px; }}
  .tip {{
    margin-top: 34px; color: #64748b; font-size: 12px; line-height: 1.5;
  }}
</style>
</head>
<body>
  <div class="wrap">
    <h1>Navigateur NetDrop</h1>
    <div class="subtitle">Détection vidéo automatique (.m3u8, .mpd, .mp4, YouTube, Facebook, TikTok) • Session &amp; cookies dédiés</div>
    <form onsubmit="var q=document.getElementById('q').value.trim(); if(!q) return false; location.href=/^https?:\\/\\//i.test(q)?q:'https://www.google.com/search?q='+encodeURIComponent(q); return false;">
      <input id="q" type="text" placeholder="Rechercher sur Google ou coller une URL…" autofocus />
      <button type="submit">Aller</button>
    </form>
    <div class="grid">{cards_html}</div>
    <div class="tip">
      Un bouton flottant <strong>« ⬇ Télécharger avec NetDrop »</strong> apparaît automatiquement sur les lecteurs vidéo détectés.<br/>
      Vos connexions (ex. YouTube) restent dans votre profil local dédié, sans conflit avec Chrome.
    </div>
  </div>
</body>
</html>
"""


def _detect_stream_kind(url: str, content_type: str = "") -> str:
    low = (url or "").lower()
    ct = (content_type or "").lower()
    if ".m3u8" in low or "mpegurl" in ct:
        return "hls"
    if ".mpd" in low or "dash+xml" in ct:
        return "dash"
    if re.search(r"\.(?:mp4|webm|mov)(?:[?#]|$)", low) or "video/mp4" in ct or "video/webm" in ct:
        return "direct"
    return ""


def _score_stream(url: str, kind: str, is_master: bool = False) -> int:
    low = (url or "").lower()
    if kind == "hls" or ".m3u8" in low:
        if is_master or MASTER_URL_RE.search(low):
            return 110
        if re.search(r"/(?:index[^/?#]*|chunklist[^/?#]*)\.m3u8", low):
            return 100
        return 90
    if kind == "dash" or ".mpd" in low:
        return 85
    if kind == "direct":
        return 70
    return 0


def _clean_page_title(raw_title: str) -> str:
    t = re.sub(r"^\(\d+\)\s*", "", str(raw_title or "").strip()).strip()
    if re.fullmatch(r"(?:embed|player|video|index|master|playlist)", t, re.IGNORECASE):
        return ""
    return t


class StreamTracker:
    """Suit les flux vidéo interceptés pour la page courante (master.m3u8 prioritaire)."""

    def __init__(self, max_entries: int = 30) -> None:
        self._max_entries = max_entries
        self._lock = threading.Lock()
        self._entries: dict[str, dict[str, Any]] = {}
        self.page_url: str = ""
        self.page_title: str = ""

    def reset_for_page(self, page_url: str) -> None:
        with self._lock:
            self._entries.clear()
            self.page_url = str(page_url or "")
            self.page_title = ""

    def set_page_title(self, title: str) -> None:
        clean = _clean_page_title(title)
        if clean:
            with self._lock:
                self.page_title = clean

    def record(
        self,
        url: str,
        content_type: str = "",
        referer: str = "",
        user_agent: str = "",
        is_master: bool = False,
    ) -> Optional[dict[str, Any]]:
        clean_url = str(url or "").strip()
        if not clean_url or not re.match(r"^https?://", clean_url, re.IGNORECASE):
            return None
        if IGNORE_SEGMENT_RE.search(clean_url):
            return None
        if not MEDIA_URL_RE.search(clean_url) and not MEDIA_CONTENT_TYPE_RE.search(content_type or ""):
            return None
        kind = _detect_stream_kind(clean_url, content_type)
        if not kind:
            return None
        with self._lock:
            prev = self._entries.get(clean_url) or {}
            eff_master = bool(is_master or prev.get("is_master") or (kind == "hls" and MASTER_URL_RE.search(clean_url)))
            score = max(int(prev.get("score") or 0), _score_stream(clean_url, kind, eff_master))
            eff_ref = str(referer or prev.get("referer") or self.page_url or "").strip()
            eff_ua = str(user_agent or prev.get("user_agent") or "").strip()
            entry = {
                "url": clean_url,
                "kind": kind,
                "is_master": eff_master,
                "score": score,
                "referer": eff_ref,
                "user_agent": eff_ua,
                "timestamp": time.time(),
            }
            self._entries[clean_url] = entry
            if len(self._entries) > self._max_entries:
                ordered = sorted(
                    self._entries.values(),
                    key=lambda x: (x["score"], x["timestamp"]),
                    reverse=True,
                )[: self._max_entries]
                self._entries = {e["url"]: e for e in ordered}
            return dict(entry)

    def get_best(self) -> Optional[dict[str, Any]]:
        with self._lock:
            if not self._entries:
                return None
            ordered = sorted(
                self._entries.values(),
                key=lambda x: (x["score"], x["timestamp"]),
                reverse=True,
            )
            return dict(ordered[0])

    def get_hls_pair(self) -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]]]:
        with self._lock:
            master: Optional[dict[str, Any]] = None
            media: Optional[dict[str, Any]] = None
            for item in self._entries.values():
                if item["kind"] != "hls":
                    continue
                if item["is_master"] or MASTER_URL_RE.search(item["url"]):
                    if master is None or item["timestamp"] >= master["timestamp"]:
                        master = dict(item)
                else:
                    if media is None or item["timestamp"] >= media["timestamp"]:
                        media = dict(item)
            return master, media

    def resolve_download_payload(
        self,
        explicit_url: str = "",
        explicit_title: str = "",
        explicit_referer: str = "",
    ) -> dict[str, Any]:
        with self._lock:
            page_url = self.page_url
            page_title = self.page_title
        eff_page = explicit_referer or page_url
        eff_title = _clean_page_title(explicit_title) or _clean_page_title(page_title)
        known_platform = is_known_video_platform(eff_page) or is_known_video_platform(explicit_url)

        best = None if known_platform else self.get_best()
        master, media = (None, None) if known_platform else self.get_hls_pair()

        headers: dict[str, str] = {}
        if best:
            primary = master or best
            ref = str(primary.get("referer") or best.get("referer") or eff_page or "").strip()
            ua = str(primary.get("user_agent") or best.get("user_agent") or "").strip()
            if ref:
                headers["Referer"] = ref
            if ua:
                headers["User-Agent"] = ua
            return {
                "url": primary["url"],
                "master_url": master["url"] if master else "",
                "media_url": media["url"] if media else "",
                "title": eff_title,
                "referer": ref,
                "user_agent": ua,
                "page_url": eff_page,
                "http_headers": headers,
                "source": "inapp_browser",
            }

        target_url = str(explicit_url or page_url or "").strip()
        if eff_page:
            headers["Referer"] = eff_page
        return {
            "url": target_url,
            "master_url": "",
            "media_url": "",
            "title": eff_title,
            "referer": eff_page,
            "user_agent": "",
            "page_url": eff_page,
            "http_headers": headers,
            "source": "inapp_browser",
        }


INJECTED_DETECTOR_JS = r"""
(function() {
  if (window.__netdropInAppInstalled) return;
  window.__netdropInAppInstalled = true;

  var BTN_ID = "netdrop-inapp-float-btn";
  var dismissed = false;
  var lastHref = location.href;
  var MEDIA_RE = /(?:\.m3u8(?:\?|$|#)|\.mpd(?:\?|$|#)|\/master\.m3u8|\/index[^/?#]*\.m3u8|\.(?:mp4|webm|mov)(?:\?|$|#))/i;
  var IGNORE_RE = /(?:\.ts(?:\?|$|#)|\.m4s(?:\?|$|#)|\/init\.mp4|googlevideo\.com\/videoplayback|doubleclick\.net|googlesyndication|\/ads\/)/i;
  var detectedUrls = new Set();

  function reportStream(url, isMaster) {
    try {
      if (!url || typeof url !== "string") return;
      if (!/^https?:\/\//i.test(url)) return;
      if (IGNORE_RE.test(url) || !MEDIA_RE.test(url)) return;
      if (detectedUrls.has(url) && !isMaster) return;
      detectedUrls.add(url);
      if (window.pywebview && window.pywebview.api && window.pywebview.api.report_stream) {
        window.pywebview.api.report_stream(url, document.title || "", location.href, Boolean(isMaster));
      }
    } catch (_e) {}
  }

  function sniffTextForMaster(url, text) {
    try {
      if (typeof text === "string" && /#EXT-X-STREAM-INF/i.test(text)) {
        reportStream(url, true);
      }
    } catch (_e) {}
  }

  // Hook fetch
  try {
    var origFetch = window.fetch;
    if (origFetch) {
      window.fetch = function(input, init) {
        var reqUrl = (typeof input === "string") ? input : (input && input.url ? input.url : "");
        if (reqUrl) reportStream(reqUrl, false);
        var p = origFetch.apply(this, arguments);
        if (reqUrl && /\.m3u8(?:[?#]|$)/i.test(reqUrl)) {
          p.then(function(resp) {
            try {
              resp.clone().text().then(function(t) { sniffTextForMaster(reqUrl, t); }).catch(function() {});
            } catch (_e) {}
          }).catch(function() {});
        }
        return p;
      };
    }
  } catch (_e) {}

  // Hook XMLHttpRequest
  try {
    var origOpen = XMLHttpRequest.prototype.open;
    var origSend = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.open = function(method, url) {
      this.__ndUrl = typeof url === "string" ? url : "";
      if (this.__ndUrl) reportStream(this.__ndUrl, false);
      return origOpen.apply(this, arguments);
    };
    XMLHttpRequest.prototype.send = function() {
      var self = this;
      if (self.__ndUrl && /\.m3u8(?:[?#]|$)/i.test(self.__ndUrl)) {
        self.addEventListener("load", function() {
          try {
            if (self.responseType === "" || self.responseType === "text") {
              sniffTextForMaster(self.__ndUrl, self.responseText || "");
            }
          } catch (_e) {}
        });
      }
      return origSend.apply(this, arguments);
    };
  } catch (_e) {}

  function isKnownVideoPage() {
    var h = (location.hostname || "").replace(/^www\./i, "").toLowerCase();
    return /(?:youtube\.com|youtu\.be|tiktok\.com|facebook\.com|fb\.watch|instagram\.com|vimeo\.com|twitter\.com|x\.com|twitch\.tv|dailymotion\.com)$/.test(h);
  }

  function findMainVideo() {
    var vids = document.querySelectorAll("video");
    var best = null;
    var bestArea = 0;
    for (var i = 0; i < vids.length; i++) {
      var v = vids[i];
      var s = v.currentSrc || v.src || "";
      if (s && /^https?:\/\//i.test(s)) reportStream(s, false);
      var r = v.getBoundingClientRect();
      if (r.width >= 200 && r.height >= 120) {
        var area = r.width * r.height;
        if (area > bestArea) { bestArea = area; best = v; }
      }
    }
    return best;
  }

  function removeAllButtons() {
    var nodes = document.querySelectorAll("#" + BTN_ID);
    for (var i = 0; i < nodes.length; i++) {
      if (nodes[i] && nodes[i].parentNode) nodes[i].parentNode.removeChild(nodes[i]);
    }
  }

  function ensureButton() {
    if (location.href !== lastHref) {
      lastHref = location.href;
      dismissed = false;
      detectedUrls.clear();
      try {
        if (window.pywebview && window.pywebview.api && window.pywebview.api.report_page) {
          window.pywebview.api.report_page(location.href, document.title || "");
        }
      } catch (_e) {}
    }
    if (dismissed) { removeAllButtons(); return; }

    var vid = findMainVideo();
    var isYtWatch = /(?:youtube\.com\/watch|youtube\.com\/shorts|youtu\.be\/)/i.test(location.href);
    var shouldShow = Boolean(vid) || (isYtWatch && isKnownVideoPage());
    if (!shouldShow) { removeAllButtons(); return; }

    // Dédoublonnage strict : 1 seul bouton flottant maximum
    var existing = document.querySelectorAll("#" + BTN_ID);
    if (existing.length > 1) {
      for (var k = 1; k < existing.length; k++) existing[k].remove();
    }
    var root = document.getElementById(BTN_ID);
    if (!root) {
      root = document.createElement("div");
      root.id = BTN_ID;
      root.style.cssText = [
        "position:fixed",
        "z-index:2147483647",
        "display:inline-flex",
        "align-items:center",
        "gap:6px",
        "padding:7px 10px 7px 12px",
        "border-radius:999px",
        "background:rgba(15,23,42,0.94)",
        "border:1px solid #38bdf8",
        "box-shadow:0 8px 24px rgba(0,0,0,0.45)",
        "color:#f8fafc",
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif",
        "font-size:12px",
        "font-weight:700",
        "user-select:none",
        "cursor:pointer"
      ].join(";");

      var dlSpan = document.createElement("span");
      dlSpan.textContent = "⬇ Télécharger avec NetDrop";
      dlSpan.style.cssText = "white-space:nowrap;";
      dlSpan.onclick = function(ev) {
        ev.preventDefault();
        ev.stopPropagation();
        var directSrc = (vid && (vid.currentSrc || vid.src) && /^https?:\/\//i.test(vid.currentSrc || vid.src)) ? (vid.currentSrc || vid.src) : "";
        try {
          if (window.pywebview && window.pywebview.api && window.pywebview.api.request_download) {
            window.pywebview.api.request_download(directSrc || location.href, document.title || "", location.href);
          }
        } catch (_e) {}
      };

      var closeBtn = document.createElement("span");
      closeBtn.textContent = "×";
      closeBtn.title = "Masquer";
      closeBtn.style.cssText = "padding:0 4px;color:#94a3b8;font-size:15px;line-height:1;";
      closeBtn.onclick = function(ev) {
        ev.preventDefault();
        ev.stopPropagation();
        dismissed = true;
        removeAllButtons();
      };

      root.appendChild(dlSpan);
      root.appendChild(closeBtn);
      (document.body || document.documentElement).appendChild(root);
    }

    if (vid) {
      var r = vid.getBoundingClientRect();
      var topPx = Math.max(12, Math.min(window.innerHeight - 48, r.top + 12));
      var rightPx = Math.max(12, window.innerWidth - r.right + 12);
      root.style.top = topPx + "px";
      root.style.right = rightPx + "px";
    } else {
      root.style.top = "74px";
      root.style.right = "18px";
    }
  }

  window.addEventListener("yt-navigate-finish", function() { dismissed = false; setTimeout(ensureButton, 300); });
  window.addEventListener("popstate", function() { dismissed = false; setTimeout(ensureButton, 300); });
  window.addEventListener("resize", ensureButton, { passive: true });
  setInterval(ensureButton, 1200);
  try {
    var obs = new MutationObserver(function() { ensureButton(); });
    obs.observe(document.documentElement, { childList: true, subtree: true });
  } catch (_e) {}
  setTimeout(ensureButton, 500);
})();
"""


def _emit_ipc(msg: dict[str, Any]) -> None:
    try:
        sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    except Exception:
        pass


def _parse_worker_args(argv: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "parent_hwnd": 0,
        "width": 1100,
        "height": 680,
        "url": "",
        "self_test": False,
    }
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--parent-hwnd" and i + 1 < len(argv):
            try:
                out["parent_hwnd"] = int(argv[i + 1])
            except ValueError:
                pass
            i += 1
        elif a == "--width" and i + 1 < len(argv):
            try:
                out["width"] = max(200, int(argv[i + 1]))
            except ValueError:
                pass
            i += 1
        elif a == "--height" and i + 1 < len(argv):
            try:
                out["height"] = max(200, int(argv[i + 1]))
            except ValueError:
                pass
            i += 1
        elif a == "--url" and i + 1 < len(argv):
            out["url"] = str(argv[i + 1])
            i += 1
        elif a == "--self-test":
            out["self_test"] = True
        i += 1
    return out


def _win32_reparent_window(child_hwnd: int, parent_hwnd: int, width: int, height: int) -> bool:
    if sys.platform != "win32" or not child_hwnd or not parent_hwnd:
        return False
    try:
        user32 = ctypes.windll.user32
        GWL_STYLE = -16
        WS_CAPTION = 0x00C00000
        WS_THICKFRAME = 0x00040000
        WS_POPUP = 0x80000000
        WS_MINIMIZEBOX = 0x00020000
        WS_MAXIMIZEBOX = 0x00010000
        WS_SYSMENU = 0x00080000
        WS_CHILD = 0x40000000
        WS_VISIBLE = 0x10000000
        WS_CLIPCHILDREN = 0x02000000
        SWP_FRAMECHANGED = 0x0020
        SWP_NOZORDER = 0x0004
        SWP_SHOWWINDOW = 0x0040

        parent_style = user32.GetWindowLongW(parent_hwnd, GWL_STYLE)
        user32.SetWindowLongW(parent_hwnd, GWL_STYLE, parent_style | WS_CLIPCHILDREN)

        style = user32.GetWindowLongW(child_hwnd, GWL_STYLE)
        style &= ~(WS_CAPTION | WS_THICKFRAME | WS_POPUP | WS_MINIMIZEBOX | WS_MAXIMIZEBOX | WS_SYSMENU)
        style |= WS_CHILD | WS_VISIBLE
        user32.SetWindowLongW(child_hwnd, GWL_STYLE, style)
        user32.SetParent(child_hwnd, parent_hwnd)
        user32.SetWindowPos(child_hwnd, 0, 0, 0, int(width), int(height), SWP_NOZORDER | SWP_FRAMECHANGED | SWP_SHOWWINDOW)
        user32.MoveWindow(child_hwnd, 0, 0, int(width), int(height), True)
        return True
    except Exception as exc:
        logger.warning("Reparentage Win32 WebView2 échoué : %s", exc)
        return False


def _win32_resize_child(child_hwnd: int, width: int, height: int) -> None:
    if sys.platform != "win32" or not child_hwnd:
        return
    try:
        ctypes.windll.user32.MoveWindow(child_hwnd, 0, 0, max(100, int(width)), max(100, int(height)), True)
    except Exception:
        pass


def _win32_set_visible(child_hwnd: int, visible: bool) -> None:
    if sys.platform != "win32" or not child_hwnd:
        return
    try:
        SW_SHOW = 5
        SW_HIDE = 0
        ctypes.windll.user32.ShowWindow(child_hwnd, SW_SHOW if visible else SW_HIDE)
    except Exception:
        pass


def _load_existing_netscape_cookies(path: Path) -> dict[tuple[str, str, str], dict[str, Any]]:
    """Charge les cookies Netscape existants pour les cumuler entre domaines."""
    out: dict[tuple[str, str, str], dict[str, Any]] = {}
    if not path.is_file():
        return out
    try:
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            ln = raw.strip()
            if not ln or ln.startswith("#"):
                continue
            parts = raw.split("\t")
            if len(parts) < 7:
                continue
            dom, _sub, pth, sec, exp, name, val = parts[:7]
            if not dom or not name:
                continue
            try:
                exp_i = max(0, int(exp))
            except ValueError:
                exp_i = 0
            out[(dom, pth or "/", name)] = {
                "domain": dom,
                "path": pth or "/",
                "secure": sec.upper() == "TRUE",
                "expires": exp_i,
                "name": name,
                "value": val,
            }
    except Exception:
        pass
    return out


def _export_cookies_via_pywebview(
    window: Any,
    accumulated: dict[tuple[str, str, str], dict[str, Any]],
) -> int:
    """Exporte et cumule les cookies via window.get_cookies() (Windows WebView2 + macOS WKWebView)."""
    added = 0
    try:
        cur_host = ""
        try:
            cur_url = str(window.get_current_url() or "")
            if cur_url.startswith("http"):
                cur_host = str(urllib.parse.urlparse(cur_url).hostname or "")
        except Exception:
            cur_host = ""

        raw_cookies = window.get_cookies() or []
        for c in raw_cookies:
            if isinstance(c, SimpleCookie):
                for k, m in c.items():
                    dom = str(m["domain"] or cur_host or "").strip()
                    name = str(k or "").strip()
                    pth = str(m["path"] or "/").strip() or "/"
                    if not dom or not name:
                        continue
                    exp_ts = 0
                    raw_exp = str(m["expires"] or "").strip()
                    if raw_exp:
                        try:
                            dt = email.utils.parsedate_to_datetime(raw_exp)
                            exp_ts = max(0, int(dt.timestamp()))
                        except Exception:
                            exp_ts = 0
                    accumulated[(dom, pth, name)] = {
                        "domain": dom,
                        "path": pth,
                        "secure": bool(m["secure"]),
                        "expires": exp_ts,
                        "name": name,
                        "value": str(m.value or ""),
                    }
                    added += 1
            elif hasattr(c, "domain") and hasattr(c, "name"):
                dom = str(c.domain or cur_host or "").strip()
                name = str(c.name or "").strip()
                pth = str(getattr(c, "path", "/") or "/").strip() or "/"
                if not dom or not name:
                    continue
                exp_ts = 0
                if getattr(c, "expires", None) is not None:
                    try:
                        exp_ts = max(0, int(c.expires))
                    except Exception:
                        exp_ts = 0
                accumulated[(dom, pth, name)] = {
                    "domain": dom,
                    "path": pth,
                    "secure": bool(getattr(c, "secure", False)),
                    "expires": exp_ts,
                    "name": name,
                    "value": str(getattr(c, "value", "") or ""),
                }
                added += 1
            elif isinstance(c, dict) and c.get("domain") and c.get("name"):
                dom = str(c["domain"]).strip()
                name = str(c["name"]).strip()
                pth = str(c.get("path") or "/").strip() or "/"
                accumulated[(dom, pth, name)] = dict(c)
                added += 1
    except Exception as exc:
        logger.debug("Export cookies pywebview échoué : %s", exc)
    if accumulated:
        path = write_netscape_cookies_file(list(accumulated.values()))
        _emit_ipc({"event": "cookies_exported", "count": len(accumulated), "path": path})
    return len(accumulated)


def run_browser_worker(argv: list[str]) -> int:
    """Point d'entrée du sous-processus WebView dédié (WebView2 / WKWebView)."""
    opts = _parse_worker_args(argv)
    import webview

    profile_dir = get_browser_profile_dir()
    tracker = StreamTracker()
    initial_url = opts["url"].strip()
    start_with_html = not initial_url
    accumulated_cookies = _load_existing_netscape_cookies(get_browser_cookies_txt_path())
    cookie_lock = threading.Lock()
    state: dict[str, Any] = {
        "child_hwnd": 0,
        "reparented": False,
        "last_cookie_export": 0.0,
        "window": None,
    }

    def _export_cookies_all(force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - state["last_cookie_export"]) < 6.0:
            return
        state["last_cookie_export"] = now
        if state["window"] is not None:
            with cookie_lock:
                _export_cookies_via_pywebview(state["window"], accumulated_cookies)

    class _BrowserApi:
        def report_stream(self, url: str, title: str = "", page_url: str = "", is_master: bool = False) -> bool:
            if page_url and not tracker.page_url:
                tracker.page_url = str(page_url)
            if title:
                tracker.set_page_title(title)
            entry = tracker.record(url, referer=page_url or tracker.page_url, is_master=bool(is_master))
            if entry:
                _emit_ipc({"event": "stream_detected", "stream": entry, "title": tracker.page_title})
                return True
            return False

        def report_page(self, page_url: str, title: str = "") -> None:
            if page_url and page_url != tracker.page_url:
                tracker.reset_for_page(page_url)
            if title:
                tracker.set_page_title(title)
            _emit_ipc({"event": "url_changed", "url": str(page_url or ""), "title": tracker.page_title})

        def request_download(self, url: str = "", title: str = "", page_url: str = "") -> bool:
            payload = tracker.resolve_download_payload(
                explicit_url=str(url or ""),
                explicit_title=str(title or ""),
                explicit_referer=str(page_url or ""),
            )
            _emit_ipc({"event": "download_request", "payload": payload})
            threading.Thread(target=lambda: _export_cookies_all(force=True), daemon=True).start()
            return True

    api = _BrowserApi()
    if start_with_html:
        window = webview.create_window(
            "Navigateur NetDrop",
            html=build_home_html(),
            width=opts["width"],
            height=opts["height"],
            frameless=bool(opts["parent_hwnd"]),
            background_color=BG_DARK,
            js_api=api,
            text_select=True,
        )
    else:
        window = webview.create_window(
            "Navigateur NetDrop",
            url=initial_url,
            width=opts["width"],
            height=opts["height"],
            frameless=bool(opts["parent_hwnd"]),
            background_color=BG_DARK,
            js_api=api,
            text_select=True,
        )
    state["window"] = window

    def _on_response_received(response: Any) -> None:
        try:
            uri = str(getattr(response, "url", "") or "")
            status = int(getattr(response, "status_code", 0) or 0)
            if status and (status < 200 or status >= 300):
                return
            hdrs = getattr(response, "headers", {}) or {}
            ct = ""
            if isinstance(hdrs, dict):
                for k, v in hdrs.items():
                    if str(k).lower() == "content-type":
                        ct = str(v or "")
                        break
            entry = tracker.record(uri, content_type=ct, referer=tracker.page_url)
            if entry:
                _emit_ipc({"event": "stream_detected", "stream": entry, "title": tracker.page_title})
        except Exception:
            pass

    def _on_loaded() -> None:
        try:
            cur_url = str(window.get_current_url() or "")
            if cur_url and not cur_url.startswith("data:") and not cur_url.startswith("about:"):
                if cur_url != tracker.page_url:
                    tracker.reset_for_page(cur_url)
            cur_title = ""
            try:
                cur_title = str(window.evaluate_js("document.title") or "")
            except Exception:
                pass
            if cur_title:
                tracker.set_page_title(cur_title)
            try:
                window.evaluate_js(INJECTED_DETECTOR_JS)
            except Exception:
                pass
            _emit_ipc({"event": "url_changed", "url": cur_url, "title": tracker.page_title})
            threading.Thread(target=lambda: _export_cookies_all(force=False), daemon=True).start()
        except Exception:
            pass

    def _setup_win32_hooks() -> None:
        if sys.platform != "win32":
            return
        try:
            from webview.platforms import winforms as wf

            form = wf.BrowserView.instances.get(window.uid)
            if form is None:
                return
            hwnd = int(form.Handle.ToInt64())
            state["child_hwnd"] = hwnd
            if opts["parent_hwnd"]:
                from System import Action  # type: ignore

                def _reparent() -> None:
                    state["reparented"] = _win32_reparent_window(hwnd, opts["parent_hwnd"], opts["width"], opts["height"])

                form.BeginInvoke(Action(_reparent))
        except Exception as exc:
            logger.debug("Reparentage Win32 échoué : %s", exc)

    def _on_shown() -> None:
        _setup_win32_hooks()
        _emit_ipc({"event": "ready", "reparented": state["reparented"], "profile_dir": str(profile_dir)})

    def _cmd_loop() -> None:
        while True:
            line = sys.stdin.readline()
            if not line:
                break
            try:
                cmd = json.loads(line.strip())
            except Exception:
                continue
            action = str(cmd.get("cmd") or "").lower()
            try:
                if action == "navigate":
                    target = normalize_browser_input(str(cmd.get("url") or ""))
                    tracker.reset_for_page(target)
                    window.load_url(target)
                elif action == "home":
                    tracker.reset_for_page("")
                    window.load_html(build_home_html())
                    _emit_ipc({"event": "url_changed", "url": "", "title": "Accueil — Navigateur NetDrop"})
                elif action == "back":
                    window.evaluate_js("history.back()")
                elif action == "forward":
                    window.evaluate_js("history.forward()")
                elif action == "reload":
                    window.evaluate_js("location.reload()")
                elif action == "resize":
                    w = int(cmd.get("width") or 800)
                    h = int(cmd.get("height") or 600)
                    if state["reparented"] and state["child_hwnd"]:
                        _win32_resize_child(state["child_hwnd"], w, h)
                    else:
                        window.resize(max(200, w), max(200, h))
                elif action == "set_visible":
                    vis = bool(cmd.get("visible", True))
                    if state["child_hwnd"]:
                        _win32_set_visible(state["child_hwnd"], vis)
                    elif vis:
                        window.show()
                    else:
                        window.hide()
                elif action == "download_current":
                    cur_url = str(window.get_current_url() or "")
                    cur_title = ""
                    try:
                        cur_title = str(window.evaluate_js("document.title") or "")
                    except Exception:
                        pass
                    payload = tracker.resolve_download_payload(explicit_url=cur_url, explicit_title=cur_title)
                    _emit_ipc({"event": "download_request", "payload": payload})
                    _export_cookies_all(force=True)
                elif action == "export_cookies":
                    _export_cookies_all(force=True)
                elif action == "eval_js":
                    req_id = cmd.get("req_id")
                    js = str(cmd.get("js") or "")
                    res = window.evaluate_js(js)
                    _emit_ipc({"event": "eval_result", "req_id": req_id, "result": res})
                elif action == "quit":
                    _export_cookies_all(force=True)
                    time.sleep(0.15)
                    window.destroy()
                    break
            except Exception as exc:
                _emit_ipc({"event": "error", "message": str(exc)})

    def _run_self_test() -> None:
        results: dict[str, Any] = {"ok": False, "pages": {}, "cookies_path": str(get_browser_cookies_txt_path())}
        try:
            for label, target, host_needle in (
                ("google", "https://www.google.com", "google."),
                ("youtube", "https://www.youtube.com", "youtube."),
            ):
                window.load_url(target)
                title = ""
                html_len = 0
                cur = ""
                for _ in range(50):
                    time.sleep(0.5)
                    try:
                        cur = str(window.get_current_url() or "").lower()
                        if host_needle not in cur:
                            continue
                        title = str(window.evaluate_js("document.title") or "")
                        html_len = int(window.evaluate_js("(document.body && document.body.innerHTML.length) || 0") or 0)
                        if title and html_len > 200:
                            break
                    except Exception:
                        pass
                results["pages"][label] = {"title": title, "html_len": html_len, "url": cur}
                _export_cookies_all(force=True)
            time.sleep(0.3)
            ck_p = get_browser_cookies_txt_path()
            results["cookies_exists"] = ck_p.is_file()
            results["cookies_size"] = ck_p.stat().st_size if ck_p.is_file() else 0
            results["ok"] = (
                all(
                    bool(v.get("title")) and int(v.get("html_len") or 0) > 200
                    for v in results["pages"].values()
                )
                and results["cookies_size"] > 100
            )
        except Exception as exc:
            results["error"] = str(exc)
        _emit_ipc({"event": "self_test_result", "result": results})
        time.sleep(0.2)
        try:
            window.destroy()
        except Exception:
            pass

    window.events.response_received += _on_response_received
    window.events.loaded += _on_loaded
    window.events.shown += _on_shown

    gui_backend = "edgechromium" if sys.platform == "win32" else ("cocoa" if sys.platform == "darwin" else None)
    webview.start(
        func=_run_self_test if opts["self_test"] else _cmd_loop,
        gui=gui_backend,
        private_mode=False,
        storage_path=str(profile_dir),
    )
    return 0


class EmbeddedBrowserFrame(ctk.CTkFrame):
    """Onglet « Navigateur » CustomTkinter embarquant le sous-processus WebView2 / WKWebView."""

    def __init__(
        self,
        master: Any,
        on_download_request: Callable[[dict[str, Any]], None],
    ) -> None:
        super().__init__(master, fg_color=BG_DARK, corner_radius=0)
        self._on_download_request = on_download_request
        self._proc: Optional[subprocess.Popen[str]] = None
        self._reader_thread: Optional[threading.Thread] = None
        self._started = False
        self._destroyed = False
        self._visible = False
        self._detected_stream: Optional[dict[str, Any]] = None
        self._current_url: str = ""
        self._current_title: str = ""
        self._last_resize: tuple[int, int] = (0, 0)

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # Barre de navigation supérieure
        nav = ctk.CTkFrame(self, fg_color=SURFACE, corner_radius=10, border_width=1, border_color=BORDER)
        nav.grid(row=0, column=0, sticky="ew", padx=4, pady=(2, 6))
        nav.grid_columnconfigure(4, weight=1)

        btn_cfg = {
            "width": 34,
            "height": 32,
            "fg_color": CARD_ALT,
            "hover_color": "#25344f",
            "border_width": 1,
            "border_color": BORDER,
            "font": ctk.CTkFont(size=14, weight="bold"),
        }
        ctk.CTkButton(nav, text="←", command=lambda: self._send({"cmd": "back"}), **btn_cfg).grid(
            row=0, column=0, padx=(8, 3), pady=7
        )
        ctk.CTkButton(nav, text="→", command=lambda: self._send({"cmd": "forward"}), **btn_cfg).grid(
            row=0, column=1, padx=3, pady=7
        )
        ctk.CTkButton(nav, text="⟳", command=lambda: self._send({"cmd": "reload"}), **btn_cfg).grid(
            row=0, column=2, padx=3, pady=7
        )
        ctk.CTkButton(nav, text="⌂", command=self.go_home, **btn_cfg).grid(
            row=0, column=3, padx=(3, 8), pady=7
        )

        self.entry_url = ctk.CTkEntry(
            nav,
            height=32,
            fg_color="#0f172a",
            border_color=BORDER,
            text_color=TEXT_PRIMARY,
            placeholder_text="Rechercher sur Google ou saisir une URL (YouTube, Facebook, TikTok…)",
        )
        self.entry_url.grid(row=0, column=4, sticky="ew", padx=(0, 6), pady=7)
        self.entry_url.bind("<Return>", lambda _e: self.navigate(self.entry_url.get()))

        ctk.CTkButton(
            nav,
            text="Aller",
            width=64,
            height=32,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=lambda: self.navigate(self.entry_url.get()),
        ).grid(row=0, column=5, padx=(0, 8), pady=7)

        self.lbl_stream_badge = ctk.CTkLabel(
            nav,
            text="",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=CYAN,
        )
        self.lbl_stream_badge.grid(row=0, column=6, padx=(0, 6), pady=7)

        self.btn_download_video = ctk.CTkButton(
            nav,
            text="⬇  Télécharger cette vidéo",
            height=32,
            fg_color=GREEN,
            hover_color=GREEN_HOVER,
            text_color="#052e16",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._on_download_clicked,
        )
        self.btn_download_video.grid(row=0, column=7, padx=(0, 8), pady=7)

        # Barre de raccourcis rapides
        shortcuts = ctk.CTkFrame(self, fg_color="transparent")
        shortcuts.grid(row=1, column=0, sticky="ew", padx=6, pady=(0, 6))
        for label, url, icon in HOME_SHORTCUTS:
            ctk.CTkButton(
                shortcuts,
                text=f"{icon}  {label}",
                height=26,
                corner_radius=13,
                fg_color=CARD_BG,
                hover_color=CARD_ALT,
                border_width=1,
                border_color=BORDER,
                font=ctk.CTkFont(size=11, weight="bold"),
                command=lambda u=url: self.navigate(u),
            ).pack(side="left", padx=(0, 6))

        self.lbl_profile_info = ctk.CTkLabel(
            shortcuts,
            text="Profil & cookies dédiés actifs",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
        )
        self.lbl_profile_info.pack(side="right", padx=6)

        # Zone hôte native WebView2 (Windows) / placeholder informatif (macOS fenêtre WKWebView)
        self.host_frame = tk.Frame(self, bg=BG_DARK, highlightthickness=0, bd=0)
        self.host_frame.grid(row=2, column=0, sticky="nsew", padx=4, pady=(0, 4))
        self.host_frame.bind("<Configure>", self._on_host_configure)

        self.lbl_placeholder = ctk.CTkLabel(
            self.host_frame,
            text="Chargement du navigateur intégré…",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_SECONDARY,
        )
        self.lbl_placeholder.place(relx=0.5, rely=0.5, anchor="center")

    def ensure_started(self, initial_url: str = "") -> None:
        if self._started or self._destroyed:
            return
        self._started = True
        self.update_idletasks()
        parent_hwnd = 0
        width = max(400, self.host_frame.winfo_width() or 1000)
        height = max(300, self.host_frame.winfo_height() or 600)
        if sys.platform == "win32":
            try:
                parent_hwnd = int(self.host_frame.winfo_id())
            except Exception:
                parent_hwnd = 0

        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--browser-worker"]
        else:
            app_py = str(Path(__file__).resolve().parent / "app.py")
            cmd = [sys.executable, app_py, "--browser-worker"]
        cmd.extend(["--parent-hwnd", str(parent_hwnd), "--width", str(width), "--height", str(height)])
        if initial_url:
            cmd.extend(["--url", initial_url])

        kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.DEVNULL,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

        try:
            self._proc = subprocess.Popen(cmd, **kwargs)
            self._reader_thread = threading.Thread(target=self._read_events_loop, name="NetDropBrowserIPC", daemon=True)
            self._reader_thread.start()
        except Exception as exc:
            logger.error("Impossible de démarrer le navigateur intégré : %s", exc)
            self.lbl_placeholder.configure(
                text=f"Impossible de démarrer le navigateur intégré : {exc}",
                text_color=ORANGE,
            )

    def _send(self, payload: dict[str, Any]) -> None:
        if self._proc is None or self._proc.poll() is not None or self._proc.stdin is None:
            return
        try:
            self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self._proc.stdin.flush()
        except Exception:
            pass

    def _read_events_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        for line in proc.stdout:
            if self._destroyed:
                break
            raw = line.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            try:
                self.after(0, lambda m=msg: self._handle_worker_event(m))
            except Exception:
                break

    def _handle_worker_event(self, msg: dict[str, Any]) -> None:
        if self._destroyed:
            return
        ev = str(msg.get("event") or "")
        if ev == "ready":
            if msg.get("reparented"):
                self.lbl_placeholder.place_forget()
            elif sys.platform == "darwin":
                self.lbl_placeholder.configure(
                    text="Navigateur WKWebView actif dans la fenêtre dédiée NetDrop.",
                    text_color=CYAN,
                )
            else:
                self.lbl_placeholder.configure(
                    text="Navigateur WebView2 ouvert dans la fenêtre dédiée NetDrop.",
                    text_color=CYAN,
                )
            self._on_host_configure(None)
            self._send({"cmd": "set_visible", "visible": self._visible})
        elif ev == "url_changed":
            url = str(msg.get("url") or "")
            title = str(msg.get("title") or "")
            if url != self._current_url:
                self._detected_stream = None
                self.lbl_stream_badge.configure(text="")
            self._current_url = url
            if title:
                self._current_title = title
            if url and not url.startswith("data:") and not url.startswith("about:"):
                self.entry_url.delete(0, tk.END)
                self.entry_url.insert(0, url)
            if is_known_video_platform(url):
                self.lbl_stream_badge.configure(text="● Plateforme vidéo", text_color=CYAN)
        elif ev == "stream_detected":
            stream = msg.get("stream") or {}
            if stream:
                self._detected_stream = stream
                kind = str(stream.get("kind") or "").upper()
                badge = "● Master HLS" if stream.get("is_master") else f"● {kind or 'Vidéo'} détecté"
                self.lbl_stream_badge.configure(text=badge, text_color=GREEN)
        elif ev == "download_request":
            payload = dict(msg.get("payload") or {})
            if payload.get("url") and self._on_download_request is not None:
                self._on_download_request(payload)
        elif ev == "cookies_exported":
            cnt = int(msg.get("count") or 0)
            self.lbl_profile_info.configure(text=f"✓ {cnt} cookies synchronisés (profil dédié)")
        elif ev == "error":
            logger.debug("Browser worker error: %s", msg.get("message"))

    def navigate(self, raw_url: str) -> None:
        target = normalize_browser_input(raw_url)
        self.entry_url.delete(0, tk.END)
        self.entry_url.insert(0, target)
        if not self._started:
            self.ensure_started(initial_url=target)
        else:
            self._send({"cmd": "navigate", "url": target})

    def go_home(self) -> None:
        self.entry_url.delete(0, tk.END)
        self._detected_stream = None
        self.lbl_stream_badge.configure(text="")
        if not self._started:
            self.ensure_started()
        else:
            self._send({"cmd": "home"})

    def set_visible(self, visible: bool) -> None:
        self._visible = bool(visible)
        if visible:
            if not self._started:
                self.after(30, self.ensure_started)
            else:
                self._send({"cmd": "set_visible", "visible": True})
                self._on_host_configure(None)
        elif self._started:
            self._send({"cmd": "set_visible", "visible": False})

    def _on_host_configure(self, _event: Any) -> None:
        if not self._started or self._destroyed:
            return
        w = int(self.host_frame.winfo_width() or 0)
        h = int(self.host_frame.winfo_height() or 0)
        if w < 100 or h < 100:
            return
        if (w, h) != self._last_resize:
            self._last_resize = (w, h)
            self._send({"cmd": "resize", "width": w, "height": h})

    def _on_download_clicked(self) -> None:
        if not self._started:
            url = self.entry_url.get().strip()
            if url:
                self._on_download_request({
                    "url": normalize_browser_input(url),
                    "title": self._current_title,
                    "source": "inapp_browser",
                })
            return
        self._send({"cmd": "download_current"})

    def shutdown(self) -> None:
        if self._destroyed:
            return
        self._destroyed = True
        proc = self._proc
        self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                if proc.stdin is not None:
                    proc.stdin.write('{"cmd":"quit"}\n')
                    proc.stdin.flush()
            except Exception:
                pass
            try:
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass
