package com.netdrop.app;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.Dialog;
import android.content.Context;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Message;
import android.text.TextUtils;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.view.WindowManager;
import android.view.inputmethod.EditorInfo;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.HorizontalScrollView;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import com.getcapacitor.JSArray;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayInputStream;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.regex.Pattern;

/**
 * Plugin Capacitor natif : navigateur web intégré complet style Google Chrome pour Android.
 *
 * - Multi-onglets natifs (+, ×, onglets privés 🕵) avec détection vidéo indépendante par onglet.
 * - Blocage total des sorties vers Chrome externe (setSupportMultipleWindows, onCreateWindow,
 *   shouldOverrideUrlLoading) et bloqueur de publicités intégré (Bouclier ON/OFF, compteur, liste blanche).
 * - Favoris, historique persistant, barre de progression fine bleue, cadenas HTTPS et bouton flottant unique.
 */
@CapacitorPlugin(name = "NetDropBrowser")
public class NetDropBrowserPlugin extends Plugin {
    private static final String PREFS_NAME = "netdrop_browser_prefs";
    private static final String KEY_HISTORY = "history_json";
    private static final String KEY_BOOKMARKS = "bookmarks_json";
    private static final String KEY_ADBLOCK_ENABLED = "adblock_enabled";
    private static final String KEY_WHITELIST = "adblock_whitelist_json";
    private static final String KEY_SAVED_TABS = "saved_tabs_json";
    private static final String KEY_ACTIVE_TAB_INDEX = "saved_active_tab_index";
    private static final int MAX_HISTORY = 100;

    private static final String[] ADBLOCK_DOMAINS = new String[]{
        "doubleclick.net", "googlesyndication.com", "googleadservices.com", "googletagmanager.com",
        "google-analytics.com", "popads.net", "popcash.net", "exoclick.com", "exosrv.com",
        "realsrv.com", "propellerads.com", "propellerclick.com", "adsterra.com", "highcpmgate.com",
        "highperformanceformat.com", "profitablegatecpm.com", "topcreativeformat.com", "juicyads.com",
        "trafficjunky.net", "clickadu.com", "hilltopads.net", "hilltopads.com", "admaven.com",
        "ad-maven.com", "mgid.com", "taboola.com", "outbrain.com", "revcontent.com", "adnxs.com",
        "criteo.com", "criteo.net", "pubmatic.com", "rubiconproject.com", "openx.net",
        "smartadserver.com", "adform.net", "amazon-adsystem.com", "monetag.com", "alwingulla.com",
        "onclickalgo.com", "tsyndicate.com", "magsrv.com", "pemsrv.com", "adf.ly", "ouo.io",
        "shrinkme.io", "adskeeper.com", "trafficstars.com", "adnium.com", "deloplen.com"
    };

    private static final String[] BLOCKED_SCHEMES = new String[]{
        "intent:", "market:", "chrome:", "microsoft-edge:", "ms-windows-store:"
    };

    private static final Pattern MEDIA_URL_RE = Pattern.compile(
        "(?:\\.m3u8(?:\\?|$|#)|\\.mpd(?:\\?|$|#)|/master\\.m3u8|/index[^/?#]*\\.m3u8|/playlist\\.m3u8|\\.(?:mp4|webm|mov)(?:\\?|$|#))",
        Pattern.CASE_INSENSITIVE
    );
    private static final Pattern LEGIT_VIDEO_RE = Pattern.compile(
        "\\.(?:m3u8|mpd|ts|m4s|mp4|webm|mov|m4a|aac)(?:[?#]|$)",
        Pattern.CASE_INSENSITIVE
    );
    private static final Pattern AD_PATH_RE = Pattern.compile(
        "(?:/popunder|/popup\\.js|/adserver|/pagead/|/ads/pop|/vast\\.xml|/vpaid|/clickunder)",
        Pattern.CASE_INSENSITIVE
    );
    private static final Pattern POPUP_QUERY_RE = Pattern.compile(
        "(?:^|[?&])(?:zoneid|clickid|popunder|aff_id|banner_id|pubid|click_id)=",
        Pattern.CASE_INSENSITIVE
    );
    private static final Pattern IGNORE_RE = Pattern.compile(
        "(?:\\.ts(?:\\?|$|#)|\\.m4s(?:\\?|$|#)|\\.m4v(?:\\?|$|#)|\\.m4a(?:\\?|$|#)|/init\\.mp4|googlevideo\\.com/videoplayback|doubleclick\\.net|googlesyndication|/ads/)",
        Pattern.CASE_INSENSITIVE
    );
    private static final Pattern MASTER_RE = Pattern.compile("/(?:master|playlist)\\.m3u8", Pattern.CASE_INSENSITIVE);
    private static final Pattern VIDEO_HOST_RE = Pattern.compile(
        "(?:^|\\.)(?:youtube\\.com|youtu\\.be|tiktok\\.com|facebook\\.com|fb\\.watch|instagram\\.com|vimeo\\.com|twitter\\.com|x\\.com|twitch\\.tv|dailymotion\\.com)$",
        Pattern.CASE_INSENSITIVE
    );
    private static final Pattern VIDEO_WATCH_RE = Pattern.compile(
        "(?:youtube\\.com/watch|youtube\\.com/shorts/|youtu\\.be/[^/?#]+|tiktok\\.com/@[^/]+/video/|vimeo\\.com/\\d+|fb\\.watch/|dailymotion\\.com/video/|instagram\\.com/(?:reel|p)/)",
        Pattern.CASE_INSENSITIVE
    );

    private static final String INJECT_JS =
        "(function(){"
        + "if(window.__ndMobBrowserInstalled)return;window.__ndMobBrowserInstalled=true;"
        + "if(typeof window.__ndAdblock==='undefined')window.__ndAdblock=true;"
        + "var AD_RE=/(?:doubleclick\\.net|googlesyndication|popads\\.net|popcash\\.net|exoclick\\.com|exosrv\\.com|propellerads\\.com|adsterra\\.com|highcpmgate\\.com|clickadu\\.com|hilltopads|ad-?maven\\.com|monetag\\.com|tsyndicate\\.com|magsrv\\.com|adf\\.ly|ouo\\.io)/i;"
        + "var Q_RE=/(?:[?&])(?:zoneid|clickid|popunder|aff_id|banner_id|pubid)=/i;"
        + "var EXT_RE=/^(?:intent|market|chrome):/i;"
        + "try{Object.defineProperty(window,'open',{configurable:true,writable:true,value:function(u){"
        + "var s=u?String(u):'';if(!s||s==='about:blank'||EXT_RE.test(s)||(window.__ndAdblock&&(AD_RE.test(s)||Q_RE.test(s)))){"
        + "if(window.NetDropNative&&NetDropNative.reportAdBlocked)NetDropNative.reportAdBlocked(s||'popup');return null;}"
        + "if(/^https?:\\/\\//i.test(s)&&window.NetDropNative&&NetDropNative.openNewTab){NetDropNative.openNewTab(s);}return null;}});}catch(e){}"
        + "function applyCss(){var id='nd-ad-css',el=document.getElementById(id);if(!window.__ndAdblock){if(el)el.remove();return;}if(el)return;"
        + "el=document.createElement('style');el.id=id;el.textContent='ins.adsbygoogle,[id*=popunder],[class*=popunder],.ad-overlay,.exo-ad,iframe[src*=doubleclick],iframe[src*=exoclick],iframe[src*=adsterra],iframe[src*=popads],a[href*=popads],a[href*=adsterra]{display:none!important;pointer-events:none!important;}';"
        + "(document.head||document.documentElement).appendChild(el);}window.__ndSetAdblock=function(f){window.__ndAdblock=!!f;applyCss();};applyCss();"
        + "var BID='netdrop-mob-float-btn',dismissed=false,lastHref=location.href;"
        + "var MRE=/(?:\\.m3u8(?:\\?|$|#)|\\.mpd(?:\\?|$|#)|\\/master\\.m3u8|\\/index[^/?#]*\\.m3u8|\\.(?:mp4|webm|mov)(?:\\?|$|#))/i;"
        + "var IRE=/(?:\\.ts(?:\\?|$|#)|\\.m4s(?:\\?|$|#)|\\/init\\.mp4|googlevideo\\.com\\/videoplayback|doubleclick\\.net|googlesyndication|\\/ads\\/)/i;"
        + "function rep(u,m){try{if(!u||typeof u!=='string'||!/^https?:\\/\\//i.test(u)||IRE.test(u)||!MRE.test(u))return;"
        + "if(window.NetDropNative&&NetDropNative.reportStream)NetDropNative.reportStream(u,document.title||'',location.href,!!m);}catch(e){}}"
        + "try{var of=window.fetch;if(of){window.fetch=function(inp){var u=typeof inp==='string'?inp:(inp&&inp.url||'');if(u)rep(u,false);"
        + "var p=of.apply(this,arguments);if(u&&/\\.m3u8(?:[?#]|$)/i.test(u)){p.then(function(r){try{r.clone().text().then(function(t){if(/#EXT-X-STREAM-INF/i.test(t))rep(u,true);}).catch(function(){});}catch(e){}}).catch(function(){});}return p;};}}catch(e){}"
        + "function isVidHost(){var h=(location.hostname||'').replace(/^www\\./i,'').toLowerCase();return /(?:youtube\\.com|youtu\\.be|tiktok\\.com|facebook\\.com|fb\\.watch|instagram\\.com|vimeo\\.com|twitter\\.com|x\\.com|twitch\\.tv|dailymotion\\.com)$/.test(h);}"
        + "var lastHasVid=null;"
        + "function findVid(){var vs=document.querySelectorAll('video'),best=null,ba=0;for(var i=0;i<vs.length;i++){var v=vs[i],sc=v.currentSrc||v.src||'';if(sc&&/^https?:\\/\\//i.test(sc))rep(sc,false);var r=v.getBoundingClientRect();if(r.width>=160&&r.height>=90){var a=r.width*r.height;if(a>ba){ba=a;best=v;}}}return best;}"
        + "function killOverlays(){if(!window.__ndAdblock)return;try{var v=findVid();if(!v)return;var vr=v.getBoundingClientRect();var el=document.elementFromPoint(vr.left+vr.width/2,vr.top+vr.height/2);"
        + "if(!el||el===v||el.contains(v)||(el.id&&el.id.indexOf('netdrop')>=0))return;"
        + "var mk=(el.id||'')+' '+(el.className||'');var isAdTag=/(?:popunder|clickunder|ad-overlay|exo-ad|adsterra|propeller|exoclick)/i.test(mk);"
        + "var isAdLink=(el.tagName==='A'&&el.href&&(AD_RE.test(el.href)||Q_RE.test(el.href)||EXT_RE.test(el.href)));"
        + "if((isAdLink||isAdTag||(el.hasAttribute&&(el.hasAttribute('data-zone-id')||el.hasAttribute('data-ad'))))&&!el.querySelector('video,button,input')){"
        + "el.style.setProperty('pointer-events','none','important');el.style.setProperty('display','none','important');if(window.NetDropNative&&NetDropNative.reportAdBlocked)NetDropNative.reportAdBlocked('overlay');}}catch(e){}}"
        + "function rm(){var el=document.getElementById(BID);if(el)el.style.display='none';}"
        + "function ensure(){if(location.href!==lastHref){lastHref=location.href;dismissed=false;lastHasVid=null;}"
        + "killOverlays();var v=findVid(),yt=/(?:youtube\\.com\\/watch|youtube\\.com\\/shorts|youtu\\.be\\/)/i.test(location.href);"
        + "var hasV=!!v||yt;if(hasV!==lastHasVid){lastHasVid=hasV;try{if(window.NetDropNative&&NetDropNative.reportVideoState)NetDropNative.reportVideoState(hasV);}catch(e){}}"
        + "if(dismissed){rm();return;}if(!hasV){rm();return;}"
        + "var root=document.getElementById(BID);if(!root){root=document.createElement('div');root.id=BID;"
        + "root.style.cssText='position:fixed;right:12px;top:12px;max-width:180px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;box-sizing:border-box;z-index:2147483647;pointer-events:auto;display:inline-flex;align-items:center;gap:6px;padding:7px 12px;border-radius:999px;background:linear-gradient(180deg,rgba(16,185,129,0.96),rgba(5,150,105,0.96));border:1px solid rgba(110,231,183,0.75);box-shadow:0 8px 24px rgba(0,0,0,0.5),0 0 12px rgba(16,185,129,0.35);color:#FFFFFF;font:700 12px sans-serif;';"
        + "var a=document.createElement('span');a.textContent='Télécharger';a.style.cssText='white-space:nowrap;overflow:hidden;text-overflow:ellipsis;';a.onclick=function(ev){ev.preventDefault();ev.stopPropagation();"
        + "var cv=findVid();var ds=(cv&&(cv.currentSrc||cv.src)&&/^https?:\\/\\//i.test(cv.currentSrc||cv.src))?(cv.currentSrc||cv.src):'';"
        + "if(window.NetDropNative&&NetDropNative.requestDownload)NetDropNative.requestDownload(ds||location.href,document.title||'',location.href);};"
        + "var x=document.createElement('span');x.textContent='×';x.style.cssText='padding:0 4px;color:rgba(255,255,255,0.85);font-size:17px;';x.onclick=function(ev){ev.preventDefault();ev.stopPropagation();dismissed=true;rm();};"
        + "root.appendChild(a);root.appendChild(x);(document.body||document.documentElement).appendChild(root);}root.style.display='inline-flex';}"
        + "setInterval(ensure,1500);try{var _moT=null;new MutationObserver(function(){if(_moT)return;_moT=setTimeout(function(){_moT=null;ensure();},250);}).observe(document.documentElement,{childList:true,subtree:true});}catch(e){}setTimeout(ensure,400);"
        + "})();";

    private static final class StreamEntry {
        final String url, kind, referer, userAgent;
        final boolean isMaster;
        final int score;
        final long timestamp;

        StreamEntry(String url, String kind, boolean isMaster, int score, String referer, String userAgent, long timestamp) {
            this.url = url;
            this.kind = kind;
            this.isMaster = isMaster;
            this.score = score;
            this.referer = referer;
            this.userAgent = userAgent;
            this.timestamp = timestamp;
        }
    }

    private static final class BrowserTab {
        final int id;
        final boolean isPrivate;
        WebView webView;
        volatile String url = "https://www.google.com";
        volatile String title = "Nouvel onglet";
        volatile boolean loading = false;
        volatile boolean hasActiveVideo = false;
        final AtomicInteger blockedCount = new AtomicInteger(0);
        final ConcurrentHashMap<String, StreamEntry> streams = new ConcurrentHashMap<>();

        BrowserTab(int id, boolean isPrivate, String startUrl) {
            this.id = id;
            this.isPrivate = isPrivate;
            this.url = startUrl;
            this.title = isPrivate ? "Privé" : "Nouvel onglet";
        }
    }

    private LinearLayout browserOverlay;
    private FrameLayout webContainer;
    private LinearLayout tabStripRow;
    private EditText urlEdit;
    private TextView lockIcon;
    private TextView streamBadge;
    private Button btnReloadStop;
    private Button btnStar;
    private Button btnShield;
    private Button btnDownload;
    private boolean lastDownloadBtnActive = false;
    private ProgressBar loadProgress;
    private final List<BrowserTab> tabs = new ArrayList<>();
    private BrowserTab activeTab;
    private int nextTabId = 1;
    private volatile String defaultUserAgent = "";
    private volatile boolean adblockEnabled = true;
    private final Set<String> adblockWhitelist = Collections.synchronizedSet(new HashSet<>());
    private NetDropFilterEngine filterEngine;

    @Override
    public void load() {
        super.load();
        filterEngine = NetDropFilterEngine.getInstance(getContext());
    }

    private SharedPreferences prefs() {
        return getContext().getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);
    }

    private void loadPrefs() {
        SharedPreferences p = prefs();
        adblockEnabled = p.getBoolean(KEY_ADBLOCK_ENABLED, true);
        adblockWhitelist.clear();
        try {
            JSONArray arr = new JSONArray(p.getString(KEY_WHITELIST, "[]"));
            for (int i = 0; i < arr.length(); i++) {
                String h = arr.optString(i, "").trim().toLowerCase(Locale.ROOT);
                if (!h.isEmpty()) {
                    adblockWhitelist.add(h);
                }
            }
        } catch (Exception ignored) {
        }
    }

    private void saveAdblockPrefs() {
        JSONArray arr = new JSONArray();
        synchronized (adblockWhitelist) {
            for (String h : adblockWhitelist) {
                arr.put(h);
            }
        }
        prefs().edit().putBoolean(KEY_ADBLOCK_ENABLED, adblockEnabled).putString(KEY_WHITELIST, arr.toString()).apply();
    }

    private static String extractHost(String url) {
        if (url == null || url.isEmpty()) {
            return "";
        }
        try {
            String host = Uri.parse(url).getHost();
            if (host == null) {
                return "";
            }
            host = host.toLowerCase(Locale.ROOT);
            return host.startsWith("www.") ? host.substring(4) : host;
        } catch (Exception e) {
            return "";
        }
    }

    private boolean isWhitelisted(String pageUrl) {
        String host = extractHost(pageUrl);
        if (host.isEmpty()) {
            return false;
        }
        synchronized (adblockWhitelist) {
            for (String wl : adblockWhitelist) {
                if (host.equals(wl) || host.endsWith("." + wl)) {
                    return true;
                }
            }
        }
        return false;
    }

    private static boolean isBlockedScheme(String url) {
        if (url == null) {
            return false;
        }
        String low = url.trim().toLowerCase(Locale.ROOT);
        for (String sc : BLOCKED_SCHEMES) {
            if (low.startsWith(sc)) {
                return true;
            }
        }
        return false;
    }

    private static boolean isAdDomain(String url) {
        String host = extractHost(url);
        if (host.isEmpty()) {
            return false;
        }
        for (String dom : ADBLOCK_DOMAINS) {
            if (host.equals(dom) || host.endsWith("." + dom)) {
                return true;
            }
        }
        return false;
    }

    private boolean isAdUrl(String reqUrl, String pageUrl) {
        if (!adblockEnabled || reqUrl == null || reqUrl.isEmpty()) {
            return false;
        }
        if (isWhitelisted(pageUrl)) {
            return false;
        }
        if (isAdDomain(reqUrl)) {
            return true;
        }
        if (filterEngine != null && filterEngine.shouldBlock(reqUrl, pageUrl)) {
            return true;
        }
        if (LEGIT_VIDEO_RE.matcher(reqUrl).find()) {
            return false;
        }
        return AD_PATH_RE.matcher(reqUrl).find();
    }

    private boolean shouldBlockPopup(String targetUrl, String pageUrl) {
        if (targetUrl == null || targetUrl.trim().isEmpty()) {
            return true;
        }
        String low = targetUrl.trim().toLowerCase(Locale.ROOT);
        if ("about:blank".equals(low) || low.startsWith("javascript:") || isBlockedScheme(low)) {
            return true;
        }
        if (!low.startsWith("http://") && !low.startsWith("https://")) {
            return true;
        }
        if (isAdDomain(low) || isAdUrl(low, pageUrl)) {
            return true;
        }
        return POPUP_QUERY_RE.matcher(low).find() && !LEGIT_VIDEO_RE.matcher(low).find();
    }

    private int dp(int value) {
        return Math.round(TypedValue.applyDimension(
            TypedValue.COMPLEX_UNIT_DIP, value, getContext().getResources().getDisplayMetrics()
        ));
    }

    private GradientDrawable roundedBg(int fillColor, int strokeColor, int radiusDp) {
        GradientDrawable d = new GradientDrawable();
        d.setColor(fillColor);
        d.setCornerRadius(dp(radiusDp));
        if (strokeColor != Color.TRANSPARENT) {
            d.setStroke(dp(1), strokeColor);
        }
        return d;
    }

    private static String normalizeInput(String raw) {
        String s = raw == null ? "" : raw.trim();
        if (s.isEmpty()) {
            return "https://www.google.com";
        }
        if (s.regionMatches(true, 0, "http://", 0, 7) || s.regionMatches(true, 0, "https://", 0, 8)) {
            return s;
        }
        if (!s.contains(" ") && s.contains(".")) {
            return "https://" + s;
        }
        try {
            return "https://www.google.com/search?q=" + URLEncoder.encode(s, "UTF-8");
        } catch (Exception e) {
            return "https://www.google.com";
        }
    }

    private static boolean isKnownVideoHost(String url) {
        String host = extractHost(url);
        return !host.isEmpty() && VIDEO_HOST_RE.matcher(host).find();
    }

    private static boolean isVideoWatchUrl(String url) {
        return url != null && !url.isEmpty() && VIDEO_WATCH_RE.matcher(url).find();
    }

    private void updateDownloadButtonState(BrowserTab tab) {
        if (btnDownload == null) return;
        boolean videoDetected = tab != null && (
            getBestStream(tab) != null || tab.hasActiveVideo || isVideoWatchUrl(tab.url)
        );
        if (videoDetected) {
            btnDownload.setEnabled(true);
            btnDownload.setAlpha(1.0f);
            btnDownload.setTextColor(Color.WHITE);
            btnDownload.setBackground(roundedBg(Color.parseColor("#10B981"), Color.parseColor("#34D399"), 8));
            if (!lastDownloadBtnActive) {
                btnDownload.animate().scaleX(1.09f).scaleY(1.09f).setDuration(140)
                    .withEndAction(() -> btnDownload.animate().scaleX(1.0f).scaleY(1.0f).setDuration(140).start())
                    .start();
            }
        } else {
            btnDownload.setEnabled(false);
            btnDownload.setAlpha(0.55f);
            btnDownload.setTextColor(Color.parseColor("#64748B"));
            btnDownload.setBackground(roundedBg(Color.parseColor("#1E293B"), Color.parseColor("#334155"), 8));
        }
        lastDownloadBtnActive = videoDetected;
    }

    private void saveOpenTabsState() {
        try {
            JSONArray arr = new JSONArray();
            int activeIdx = 0;
            for (BrowserTab t : tabs) {
                if (t.isPrivate) continue;
                JSONObject o = new JSONObject();
                o.put("url", t.url == null ? "https://www.google.com" : t.url);
                o.put("title", t.title == null ? "Nouvel onglet" : t.title);
                if (t == activeTab) activeIdx = arr.length();
                arr.put(o);
            }
            prefs().edit()
                .putString(KEY_SAVED_TABS, arr.toString())
                .putInt(KEY_ACTIVE_TAB_INDEX, activeIdx)
                .apply();
        } catch (Exception ignored) {
        }
    }

    private boolean restoreOpenTabsState() {
        try {
            String raw = prefs().getString(KEY_SAVED_TABS, "");
            if (raw.isEmpty()) return false;
            JSONArray arr = new JSONArray(raw);
            if (arr.length() == 0) return false;
            int activeIdx = Math.max(0, Math.min(arr.length() - 1, prefs().getInt(KEY_ACTIVE_TAB_INDEX, 0)));
            for (int i = 0; i < arr.length(); i++) {
                JSONObject o = arr.optJSONObject(i);
                if (o == null) continue;
                String u = o.optString("url", "https://www.google.com");
                String title = o.optString("title", "Nouvel onglet");
                BrowserTab t = createTab(u, false, i == activeIdx);
                if (t != null && !TextUtils.isEmpty(title)) {
                    t.title = title;
                }
            }
            renderTabStrip();
            syncToolbarToActiveTab();
            return !tabs.isEmpty();
        } catch (Exception ignored) {
            return false;
        }
    }

    private static String detectKind(String url) {
        String low = url == null ? "" : url.toLowerCase(Locale.ROOT);
        if (low.contains(".m3u8")) return "hls";
        if (low.contains(".mpd")) return "dash";
        if (low.contains(".mp4") || low.contains(".webm") || low.contains(".mov")) return "direct";
        return "";
    }

    private static int scoreStream(String url, String kind, boolean isMaster) {
        String low = url == null ? "" : url.toLowerCase(Locale.ROOT);
        if ("hls".equals(kind)) {
            if (isMaster || MASTER_RE.matcher(low).find()) return 110;
            if (low.contains("/index") || low.contains("chunklist")) return 100;
            return 90;
        }
        if ("dash".equals(kind)) return 85;
        if ("direct".equals(kind)) return 70;
        return 0;
    }

    private void bumpBlocked(BrowserTab tab) {
        if (tab == null) return;
        tab.blockedCount.incrementAndGet();
        Activity act = getActivity();
        if (act != null && tab == activeTab) {
            act.runOnUiThread(this::refreshShieldUi);
        }
    }

    private void recordStream(BrowserTab tab, String url, String referer, String userAgent, boolean isMaster) {
        if (tab == null || url == null || url.trim().isEmpty()) return;
        String clean = url.trim();
        if (!clean.regionMatches(true, 0, "http://", 0, 7) && !clean.regionMatches(true, 0, "https://", 0, 8)) return;
        if (IGNORE_RE.matcher(clean).find() || !MEDIA_URL_RE.matcher(clean).find()) return;
        String kind = detectKind(clean);
        if (kind.isEmpty()) return;
        StreamEntry prev = tab.streams.get(clean);
        boolean effMaster = isMaster || (prev != null && prev.isMaster) || ("hls".equals(kind) && MASTER_RE.matcher(clean).find());
        int score = Math.max(prev != null ? prev.score : 0, scoreStream(clean, kind, effMaster));
        String effRef = !TextUtils.isEmpty(referer) ? referer : (prev != null ? prev.referer : tab.url);
        String effUa = !TextUtils.isEmpty(userAgent) ? userAgent : (prev != null ? prev.userAgent : defaultUserAgent);
        tab.streams.put(clean, new StreamEntry(clean, kind, effMaster, score, effRef, effUa, System.currentTimeMillis()));
        Activity act = getActivity();
        if (act != null && tab == activeTab) {
            act.runOnUiThread(this::syncToolbarToActiveTab);
        }
    }

    private StreamEntry getBestStream(BrowserTab tab) {
        StreamEntry best = null;
        for (StreamEntry e : tab.streams.values()) {
            if (best == null || e.score > best.score || (e.score == best.score && e.timestamp > best.timestamp)) {
                best = e;
            }
        }
        return best;
    }

    private StreamEntry getBestMasterHls(BrowserTab tab) {
        StreamEntry master = null;
        for (StreamEntry e : tab.streams.values()) {
            if ("hls".equals(e.kind) && (e.isMaster || MASTER_RE.matcher(e.url).find())) {
                if (master == null || e.timestamp >= master.timestamp) master = e;
            }
        }
        return master;
    }

    private void saveHistoryEntry(String url, String title) {
        if (url == null || !url.startsWith("http")) return;
        try {
            JSONArray oldArr = new JSONArray(prefs().getString(KEY_HISTORY, "[]"));
            JSONArray newArr = new JSONArray();
            JSONObject entry = new JSONObject();
            entry.put("url", url);
            entry.put("title", TextUtils.isEmpty(title) ? url : title.trim());
            entry.put("ts", System.currentTimeMillis());
            newArr.put(entry);
            for (int i = 0; i < oldArr.length() && newArr.length() < MAX_HISTORY; i++) {
                JSONObject o = oldArr.optJSONObject(i);
                if (o != null && !url.equals(o.optString("url"))) {
                    newArr.put(o);
                }
            }
            prefs().edit().putString(KEY_HISTORY, newArr.toString()).apply();
        } catch (Exception ignored) {
        }
    }

    private JSONArray loadBookmarksJson() {
        String raw = prefs().getString(KEY_BOOKMARKS, "");
        if (!raw.isEmpty()) {
            try {
                return new JSONArray(raw);
            } catch (Exception ignored) {
            }
        }
        JSONArray defaults = new JSONArray();
        String[][] defs = new String[][]{
            {"YouTube", "https://www.youtube.com"},
            {"Facebook", "https://www.facebook.com"},
            {"TikTok", "https://www.tiktok.com"},
            {"Google", "https://www.google.com"},
            {"Anime-Sama", "https://anime-sama.tv"}
        };
        for (String[] d : defs) {
            try {
                JSONObject o = new JSONObject();
                o.put("title", d[0]);
                o.put("url", d[1]);
                defaults.put(o);
            } catch (Exception ignored) {
            }
        }
        return defaults;
    }

    private boolean isBookmarked(String url) {
        if (TextUtils.isEmpty(url)) return false;
        String norm = url.trim().replaceAll("/+$", "");
        JSONArray arr = loadBookmarksJson();
        for (int i = 0; i < arr.length(); i++) {
            JSONObject o = arr.optJSONObject(i);
            if (o != null && norm.equals(o.optString("url", "").replaceAll("/+$", ""))) {
                return true;
            }
        }
        return false;
    }

    private boolean toggleBookmarkInternal(String url, String title) {
        if (TextUtils.isEmpty(url) || !url.startsWith("http")) return false;
        String norm = url.trim().replaceAll("/+$", "");
        JSONArray arr = loadBookmarksJson();
        JSONArray out = new JSONArray();
        boolean removed = false;
        for (int i = 0; i < arr.length(); i++) {
            JSONObject o = arr.optJSONObject(i);
            if (o == null) continue;
            if (norm.equals(o.optString("url", "").replaceAll("/+$", ""))) {
                removed = true;
            } else {
                out.put(o);
            }
        }
        if (!removed) {
            try {
                JSONObject o = new JSONObject();
                o.put("title", TextUtils.isEmpty(title) ? extractHost(url) : title.trim());
                o.put("url", url.trim());
                out.put(o);
            } catch (Exception ignored) {
            }
        }
        prefs().edit().putString(KEY_BOOKMARKS, out.toString()).apply();
        return !removed;
    }

    private void refreshShieldUi() {
        if (btnShield == null) return;
        int cnt = activeTab != null ? activeTab.blockedCount.get() : 0;
        String curUrl = activeTab != null ? activeTab.url : "";
        if (!adblockEnabled) {
            btnShield.setText("🛡");
            btnShield.setBackground(roundedBg(Color.parseColor("#1c2b45"), Color.parseColor("#475569"), 8));
        } else if (isWhitelisted(curUrl)) {
            btnShield.setText("🛡!");
            btnShield.setBackground(roundedBg(Color.parseColor("#78350f"), Color.parseColor("#f59e0b"), 8));
        } else {
            btnShield.setText(cnt > 0 ? ("🛡" + cnt) : "🛡");
            btnShield.setBackground(roundedBg(Color.parseColor("#14532d"), Color.parseColor("#22c55e"), 8));
        }
    }

    private void syncToolbarToActiveTab() {
        if (activeTab == null) return;
        if (urlEdit != null) {
            urlEdit.setText(activeTab.url);
        }
        if (lockIcon != null) {
            if (activeTab.url.toLowerCase(Locale.ROOT).startsWith("https://")) {
                lockIcon.setText("🔒");
                lockIcon.setTextColor(Color.parseColor("#22c55e"));
            } else if (activeTab.url.toLowerCase(Locale.ROOT).startsWith("http://")) {
                lockIcon.setText("⚠");
                lockIcon.setTextColor(Color.parseColor("#f59e0b"));
            } else {
                lockIcon.setText("•");
                lockIcon.setTextColor(Color.parseColor("#94a3b8"));
            }
        }
        if (btnReloadStop != null) {
            btnReloadStop.setText(activeTab.loading ? "×" : "↻");
        }
        if (btnStar != null) {
            btnStar.setText(isBookmarked(activeTab.url) ? "★" : "☆");
        }
        if (streamBadge != null) {
            StreamEntry best = getBestStream(activeTab);
            if (best != null) {
                streamBadge.setText(best.isMaster ? "● Master HLS" : ("● " + best.kind.toUpperCase(Locale.ROOT)));
                streamBadge.setVisibility(View.VISIBLE);
            } else {
                streamBadge.setVisibility(View.GONE);
            }
        }
        updateDownloadButtonState(activeTab);
        refreshShieldUi();
    }

    private void renderTabStrip() {
        if (tabStripRow == null) return;
        tabStripRow.removeAllViews();
        Activity act = getActivity();
        if (act == null) return;
        for (BrowserTab t : tabs) {
            boolean isAct = (t == activeTab);
            LinearLayout pill = new LinearLayout(act);
            pill.setOrientation(LinearLayout.HORIZONTAL);
            pill.setGravity(Gravity.CENTER_VERTICAL);
            int bg = isAct ? (t.isPrivate ? Color.parseColor("#312e81") : Color.parseColor("#162238")) : Color.parseColor("#0f172a");
            int brd = isAct ? (t.isPrivate ? Color.parseColor("#8b5cf6") : Color.parseColor("#3b82f6")) : Color.parseColor("#263653");
            pill.setBackground(roundedBg(bg, brd, 8));
            pill.setPadding(dp(8), dp(3), dp(4), dp(3));
            LinearLayout.LayoutParams plp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT
            );
            plp.rightMargin = dp(4);
            pill.setLayoutParams(plp);

            TextView titleTv = new TextView(act);
            String label = (t.isPrivate ? "🕵 " : "") + (t.title.length() > 14 ? t.title.substring(0, 14) + "…" : t.title);
            titleTv.setText(label);
            titleTv.setTextColor(isAct ? Color.parseColor("#f8fafc") : Color.parseColor("#94a3b8"));
            titleTv.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
            titleTv.setOnClickListener(v -> switchToTab(t));

            TextView closeTv = new TextView(act);
            closeTv.setText(" ×");
            closeTv.setTextColor(Color.parseColor("#94a3b8"));
            closeTv.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
            closeTv.setPadding(dp(4), 0, dp(2), 0);
            closeTv.setOnClickListener(v -> closeTab(t));

            pill.addView(titleTv);
            pill.addView(closeTv);
            tabStripRow.addView(pill);
        }

        // Bouton + et 🕵+
        TextView addBtn = new TextView(act);
        addBtn.setText("+");
        addBtn.setTextColor(Color.parseColor("#f8fafc"));
        addBtn.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        addBtn.setBackground(roundedBg(Color.parseColor("#1c2b45"), Color.parseColor("#263653"), 8));
        addBtn.setPadding(dp(9), dp(2), dp(9), dp(2));
        LinearLayout.LayoutParams alp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        alp.rightMargin = dp(4);
        addBtn.setLayoutParams(alp);
        addBtn.setOnClickListener(v -> createTab("https://www.google.com", false, true));
        tabStripRow.addView(addBtn);

        TextView privBtn = new TextView(act);
        privBtn.setText("🕵+");
        privBtn.setTextColor(Color.parseColor("#ddd6fe"));
        privBtn.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        privBtn.setBackground(roundedBg(Color.parseColor("#312e81"), Color.parseColor("#6d28d9"), 8));
        privBtn.setPadding(dp(8), dp(3), dp(8), dp(3));
        privBtn.setOnClickListener(v -> createTab("https://www.google.com", true, true));
        tabStripRow.addView(privBtn);
    }

    @SuppressLint({"SetJavaScriptEnabled", "AddJavascriptInterface"})
    private BrowserTab createTab(String startUrl, boolean isPrivate, boolean activate) {
        Activity act = getActivity();
        String norm = normalizeInput(startUrl);
        BrowserTab tab = new BrowserTab(nextTabId++, isPrivate, norm);
        WebView wv = new WebView(act);
        WebSettings ws = wv.getSettings();
        ws.setJavaScriptEnabled(true);
        ws.setDomStorageEnabled(!isPrivate);
        ws.setDatabaseEnabled(!isPrivate);
        ws.setMediaPlaybackRequiresUserGesture(false);
        ws.setLoadWithOverviewMode(true);
        ws.setUseWideViewPort(true);
        ws.setSupportZoom(true);
        ws.setBuiltInZoomControls(true);
        ws.setDisplayZoomControls(false);
        // Bloquer définitivement l'ouverture forcée de Chrome externe
        ws.setSupportMultipleWindows(true);
        ws.setJavaScriptCanOpenWindowsAutomatically(false);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
            ws.setMixedContentMode(WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE);
        }
        defaultUserAgent = ws.getUserAgentString();

        CookieManager cm = CookieManager.getInstance();
        cm.setAcceptCookie(!isPrivate);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
            cm.setAcceptThirdPartyCookies(wv, !isPrivate);
        }

        wv.addJavascriptInterface(new Object() {
            @JavascriptInterface
            public void reportStream(String url, String title, String pageUrl, boolean isMaster) {
                if (!TextUtils.isEmpty(title)) tab.title = title.trim();
                recordStream(tab, url, pageUrl, defaultUserAgent, isMaster);
            }

            @JavascriptInterface
            public void requestDownload(String url, String title, String pageUrl) {
                emitDownload(tab, url, title, pageUrl);
            }

            @JavascriptInterface
            public void reportAdBlocked(String url) {
                bumpBlocked(tab);
            }

            @JavascriptInterface
            public void reportVideoState(boolean hasVideo) {
                tab.hasActiveVideo = hasVideo;
                Activity a = getActivity();
                if (a != null && tab == activeTab) {
                    a.runOnUiThread(() -> updateDownloadButtonState(tab));
                }
            }

            @JavascriptInterface
            public void openNewTab(String url) {
                if (shouldBlockPopup(url, tab.url)) {
                    bumpBlocked(tab);
                    return;
                }
                if (act != null) {
                    act.runOnUiThread(() -> createTab(url, tab.isPrivate, true));
                }
            }
        }, "NetDropNative");

        wv.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onProgressChanged(WebView view, int newProgress) {
                if (tab == activeTab && loadProgress != null) {
                    loadProgress.setProgress(newProgress);
                    loadProgress.setVisibility(newProgress >= 100 ? View.GONE : View.VISIBLE);
                }
            }

            @Override
            public void onReceivedTitle(WebView view, String title) {
                if (!TextUtils.isEmpty(title)) {
                    tab.title = title.trim();
                    if (!tab.isPrivate) saveHistoryEntry(tab.url, tab.title);
                    if (act != null) act.runOnUiThread(() -> renderTabStrip());
                }
            }

            @Override
            public boolean onCreateWindow(WebView view, boolean isDialog, boolean isUserGesture, Message resultMsg) {
                // Intercepte toute tentative de nouvelle fenêtre / pop-up pub
                if (!isUserGesture) {
                    bumpBlocked(tab);
                    return false;
                }
                WebView tmp = new WebView(act);
                tmp.setWebViewClient(new WebViewClient() {
                    @Override
                    public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest req) {
                        String u = req != null && req.getUrl() != null ? req.getUrl().toString() : "";
                        handlePopupUrl(tab, u);
                        try { v.destroy(); } catch (Exception ignored) {}
                        return true;
                    }

                    @Override
                    public boolean shouldOverrideUrlLoading(WebView v, String u) {
                        handlePopupUrl(tab, u);
                        try { v.destroy(); } catch (Exception ignored) {}
                        return true;
                    }
                });
                WebView.WebViewTransport transport = (WebView.WebViewTransport) resultMsg.obj;
                transport.setWebView(tmp);
                resultMsg.sendToTarget();
                return true;
            }
        });

        wv.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                String u = request != null && request.getUrl() != null ? request.getUrl().toString() : "";
                if (isBlockedScheme(u) || isAdUrl(u, tab.url)) {
                    bumpBlocked(tab);
                    return true;
                }
                return false;
            }

            @Override
            public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
                try {
                    if (request != null && request.getUrl() != null) {
                        String u = request.getUrl().toString();
                        if (isAdUrl(u, tab.url)) {
                            bumpBlocked(tab);
                            return new WebResourceResponse(
                                "text/plain", "utf-8", 403, "Blocked",
                                Collections.emptyMap(),
                                new ByteArrayInputStream(new byte[0])
                            );
                        }
                        Map<String, String> hdrs = request.getRequestHeaders();
                        String ref = "";
                        String ua = defaultUserAgent;
                        if (hdrs != null) {
                            for (Map.Entry<String, String> e : hdrs.entrySet()) {
                                String k = e.getKey() == null ? "" : e.getKey().toLowerCase(Locale.ROOT);
                                if ("referer".equals(k)) ref = e.getValue();
                                else if ("user-agent".equals(k) && !TextUtils.isEmpty(e.getValue())) ua = e.getValue();
                            }
                        }
                        recordStream(tab, u, ref, ua, false);
                    }
                } catch (Exception ignored) {
                }
                return super.shouldInterceptRequest(view, request);
            }

            @Override
            public void onPageStarted(WebView view, String url, android.graphics.Bitmap favicon) {
                super.onPageStarted(view, url, favicon);
                tab.loading = true;
                tab.hasActiveVideo = false;
                tab.blockedCount.set(0);
                tab.streams.clear();
                tab.url = url == null ? "" : url;
                if (tab == activeTab) {
                    syncToolbarToActiveTab();
                }
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                super.onPageFinished(view, url);
                tab.loading = false;
                tab.url = url == null ? "" : url;
                String t = view.getTitle();
                if (!TextUtils.isEmpty(t)) tab.title = t.trim();
                if (!tab.isPrivate) {
                    saveHistoryEntry(tab.url, tab.title);
                    try { CookieManager.getInstance().flush(); } catch (Exception ignored) {}
                }
                boolean adOn = adblockEnabled && !isWhitelisted(tab.url);
                view.evaluateJavascript("window.__ndAdblock=" + adOn + ";" + INJECT_JS, null);
                if (adOn && filterEngine != null) {
                    String extraCss = filterEngine.getCosmeticCss();
                    if (!TextUtils.isEmpty(extraCss)) {
                        String jsCss = "(function(){var id='nd-ubol-cosmetic',el=document.getElementById(id);if(el)return;"
                            + "el=document.createElement('style');el.id=id;el.textContent="
                            + JSONObject.quote(extraCss)
                            + ";(document.head||document.documentElement).appendChild(el);})();";
                        view.evaluateJavascript(jsCss, null);
                    }
                }
                if (tab == activeTab) {
                    syncToolbarToActiveTab();
                }
                renderTabStrip();
            }
        });

        tab.webView = wv;
        tabs.add(tab);
        if (webContainer != null) {
            webContainer.addView(wv, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT
            ));
        }
        if (activate) {
            switchToTab(tab);
        } else {
            wv.setVisibility(View.GONE);
            renderTabStrip();
        }
        wv.loadUrl(norm);
        return tab;
    }

    private void handlePopupUrl(BrowserTab sourceTab, String url) {
        if (shouldBlockPopup(url, sourceTab.url)) {
            bumpBlocked(sourceTab);
            return;
        }
        createTab(url, sourceTab.isPrivate, true);
    }

    private void switchToTab(BrowserTab target) {
        activeTab = target;
        for (BrowserTab t : tabs) {
            if (t.webView != null) {
                t.webView.setVisibility(t == target ? View.VISIBLE : View.GONE);
            }
        }
        renderTabStrip();
        syncToolbarToActiveTab();
    }

    private void closeTab(BrowserTab target) {
        tabs.remove(target);
        if (webContainer != null && target.webView != null) {
            webContainer.removeView(target.webView);
        }
        try {
            if (target.webView != null) target.webView.destroy();
        } catch (Exception ignored) {
        }
        if (tabs.isEmpty()) {
            createTab("https://www.google.com", false, true);
        } else if (activeTab == target) {
            switchToTab(tabs.get(tabs.size() - 1));
        } else {
            renderTabStrip();
        }
    }

    private void emitDownload(BrowserTab tab, String explicitUrl, String explicitTitle, String explicitPageUrl) {
        String pageUrl = !TextUtils.isEmpty(explicitPageUrl) ? explicitPageUrl : tab.url;
        String title = !TextUtils.isEmpty(explicitTitle) ? explicitTitle : tab.title;
        boolean knownPlatform = isKnownVideoHost(pageUrl) || isKnownVideoHost(explicitUrl);
        StreamEntry best = knownPlatform ? null : getBestStream(tab);
        StreamEntry master = knownPlatform ? null : getBestMasterHls(tab);

        String targetUrl, masterUrl = "", mediaUrl = "", referer = pageUrl, ua = defaultUserAgent;
        if (best != null) {
            StreamEntry primary = master != null ? master : best;
            targetUrl = primary.url;
            masterUrl = master != null ? master.url : "";
            mediaUrl = best.url;
            if (!TextUtils.isEmpty(primary.referer)) referer = primary.referer;
            if (!TextUtils.isEmpty(primary.userAgent)) ua = primary.userAgent;
        } else {
            targetUrl = !TextUtils.isEmpty(explicitUrl) ? explicitUrl : pageUrl;
        }

        String cookie = "";
        if (!tab.isPrivate) {
            try {
                CookieManager cm = CookieManager.getInstance();
                cm.flush();
                String c1 = cm.getCookie(targetUrl);
                String c2 = cm.getCookie(pageUrl);
                cookie = !TextUtils.isEmpty(c1) ? c1 : (c2 != null ? c2 : "");
            } catch (Exception ignored) {
            }
        }

        JSObject ev = new JSObject();
        ev.put("url", targetUrl);
        ev.put("masterUrl", masterUrl);
        ev.put("mediaUrl", mediaUrl);
        ev.put("pageUrl", pageUrl);
        ev.put("title", title == null ? "" : title.trim());
        ev.put("referer", referer == null ? "" : referer);
        ev.put("userAgent", ua == null ? "" : ua);
        ev.put("cookie", cookie == null ? "" : cookie);
        notifyListeners("browserDownloadRequested", ev);

        Activity act = getActivity();
        if (act != null) act.runOnUiThread(this::hideBrowserOverlay);
    }

    private void hideBrowserOverlay() {
        try { CookieManager.getInstance().flush(); } catch (Exception ignored) {}
        saveOpenTabsState();
        if (browserOverlay != null) {
            browserOverlay.setVisibility(View.GONE);
        }
    }

    private void closeDialogInternal() {
        hideBrowserOverlay();
    }

    @Override
    protected void handleOnDestroy() {
        saveOpenTabsState();
        for (BrowserTab t : tabs) {
            try {
                if (t.webView != null) t.webView.destroy();
            } catch (Exception ignored) {
            }
        }
        tabs.clear();
        if (browserOverlay != null && browserOverlay.getParent() instanceof ViewGroup) {
            ((ViewGroup) browserOverlay.getParent()).removeView(browserOverlay);
        }
        browserOverlay = null;
        super.handleOnDestroy();
    }

    private Button makeNavButton(String text, int bgColor, int textColor, int widthDp) {
        Button b = new Button(getContext());
        b.setText(text);
        b.setAllCaps(false);
        b.setTextColor(textColor);
        b.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        b.setBackground(roundedBg(bgColor, Color.parseColor("#263653"), 8));
        b.setPadding(dp(2), 0, dp(2), 0);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(dp(widthDp), dp(34));
        lp.rightMargin = dp(3);
        b.setLayoutParams(lp);
        return b;
    }

    private void ensureBrowserOverlayBuilt(Activity act) {
        if (browserOverlay != null) {
            return;
        }
        loadPrefs();

        LinearLayout root = new LinearLayout(act);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(Color.parseColor("#0b1220"));
        root.setClickable(true);
        root.setFocusableInTouchMode(true);
        root.setOnKeyListener((v, keyCode, event) -> {
            if (keyCode == KeyEvent.KEYCODE_BACK && event.getAction() == KeyEvent.ACTION_UP) {
                if (activeTab != null && activeTab.webView != null && activeTab.webView.canGoBack()) {
                    activeTab.webView.goBack();
                    return true;
                }
                hideBrowserOverlay();
                return true;
            }
            return false;
        });

        // Barre d'onglets horizontale
        HorizontalScrollView tabScroll = new HorizontalScrollView(act);
        tabScroll.setHorizontalScrollBarEnabled(false);
        tabScroll.setBackgroundColor(Color.parseColor("#0a101d"));
        tabStripRow = new LinearLayout(act);
        tabStripRow.setOrientation(LinearLayout.HORIZONTAL);
        tabStripRow.setGravity(Gravity.CENTER_VERTICAL);
        tabStripRow.setPadding(dp(6), dp(5), dp(6), dp(4));
        tabScroll.addView(tabStripRow);
        root.addView(tabScroll);

        // Barre d'outils principale
        LinearLayout toolbar = new LinearLayout(act);
        toolbar.setOrientation(LinearLayout.HORIZONTAL);
        toolbar.setGravity(Gravity.CENTER_VERTICAL);
        toolbar.setBackgroundColor(Color.parseColor("#111a2e"));
        toolbar.setPadding(dp(5), dp(4), dp(5), dp(4));

        Button btnBack = makeNavButton("←", Color.parseColor("#1c2b45"), Color.parseColor("#f8fafc"), 30);
        btnReloadStop = makeNavButton("↻", Color.parseColor("#1c2b45"), Color.parseColor("#f8fafc"), 30);

        lockIcon = new TextView(act);
        lockIcon.setText("🔒");
        lockIcon.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        lockIcon.setPadding(dp(2), 0, dp(2), 0);

        urlEdit = new EditText(act);
        urlEdit.setSingleLine(true);
        urlEdit.setImeOptions(EditorInfo.IME_ACTION_GO);
        urlEdit.setHint("URL ou recherche…");
        urlEdit.setHintTextColor(Color.parseColor("#64748b"));
        urlEdit.setTextColor(Color.parseColor("#f8fafc"));
        urlEdit.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        urlEdit.setBackground(roundedBg(Color.parseColor("#0b1220"), Color.parseColor("#263653"), 8));
        urlEdit.setPadding(dp(8), 0, dp(8), 0);
        LinearLayout.LayoutParams editLp = new LinearLayout.LayoutParams(0, dp(34), 1.0f);
        editLp.rightMargin = dp(3);
        urlEdit.setLayoutParams(editLp);

        btnStar = makeNavButton("☆", Color.parseColor("#1c2b45"), Color.parseColor("#f59e0b"), 30);
        btnShield = makeNavButton("🛡", Color.parseColor("#14532d"), Color.parseColor("#dcfce7"), 44);
        btnDownload = makeNavButton("↓", Color.parseColor("#1E293B"), Color.parseColor("#64748B"), 34);
        btnDownload.setEnabled(false);
        btnDownload.setAlpha(0.55f);
        Button btnClose = makeNavButton("✕", Color.parseColor("#7f1d1d"), Color.parseColor("#f8fafc"), 30);
        ((LinearLayout.LayoutParams) btnClose.getLayoutParams()).rightMargin = 0;

        toolbar.addView(btnBack);
        toolbar.addView(btnReloadStop);
        toolbar.addView(lockIcon);
        toolbar.addView(urlEdit);
        toolbar.addView(btnStar);
        toolbar.addView(btnShield);
        toolbar.addView(btnDownload);
        toolbar.addView(btnClose);
        root.addView(toolbar);

        // Barre de progression fine bleue (3dp)
        loadProgress = new ProgressBar(act, null, android.R.attr.progressBarStyleHorizontal);
        loadProgress.setMax(100);
        loadProgress.setLayoutParams(new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(3)));
        root.addView(loadProgress);

        // Barre de raccourcis / favoris + badge flux détecté
        HorizontalScrollView scScroll = new HorizontalScrollView(act);
        scScroll.setHorizontalScrollBarEnabled(false);
        scScroll.setBackgroundColor(Color.parseColor("#111a2e"));
        LinearLayout scRow = new LinearLayout(act);
        scRow.setOrientation(LinearLayout.HORIZONTAL);
        scRow.setGravity(Gravity.CENTER_VERTICAL);
        scRow.setPadding(dp(6), dp(2), dp(6), dp(5));

        JSONArray bms = loadBookmarksJson();
        for (int i = 0; i < bms.length(); i++) {
            JSONObject bm = bms.optJSONObject(i);
            if (bm == null) continue;
            final String target = bm.optString("url", "");
            if (target.isEmpty()) continue;
            TextView chip = new TextView(act);
            chip.setText(bm.optString("title", target));
            chip.setTextColor(Color.parseColor("#f8fafc"));
            chip.setTextSize(TypedValue.COMPLEX_UNIT_SP, 10.5f);
            chip.setBackground(roundedBg(Color.parseColor("#162238"), Color.parseColor("#263653"), 12));
            chip.setPadding(dp(9), dp(3), dp(9), dp(3));
            LinearLayout.LayoutParams clp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            clp.rightMargin = dp(5);
            chip.setLayoutParams(clp);
            chip.setOnClickListener(v -> {
                if (activeTab != null && activeTab.webView != null) {
                    activeTab.webView.loadUrl(target);
                }
            });
            scRow.addView(chip);
        }

        streamBadge = new TextView(act);
        streamBadge.setTextColor(Color.parseColor("#10B981"));
        streamBadge.setTextSize(TypedValue.COMPLEX_UNIT_SP, 10.5f);
        streamBadge.setPadding(dp(6), dp(3), dp(6), dp(3));
        streamBadge.setVisibility(View.GONE);
        scRow.addView(streamBadge);
        scScroll.addView(scRow);
        root.addView(scScroll);

        // Conteneur multi-onglets persistant (ne jamais détruire lors du changement d'onglet)
        webContainer = new FrameLayout(act);
        webContainer.setLayoutParams(new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1.0f));
        root.addView(webContainer);

        btnBack.setOnClickListener(v -> {
            if (activeTab != null && activeTab.webView != null && activeTab.webView.canGoBack()) {
                activeTab.webView.goBack();
            }
        });
        btnReloadStop.setOnClickListener(v -> {
            if (activeTab == null || activeTab.webView == null) return;
            if (activeTab.loading) activeTab.webView.stopLoading();
            else activeTab.webView.reload();
        });
        btnStar.setOnClickListener(v -> {
            if (activeTab == null) return;
            boolean added = toggleBookmarkInternal(activeTab.url, activeTab.title);
            Toast.makeText(act, added ? "Ajouté aux favoris ★" : "Retiré des favoris", Toast.LENGTH_SHORT).show();
            syncToolbarToActiveTab();
        });
        btnShield.setOnClickListener(v -> {
            adblockEnabled = !adblockEnabled;
            saveAdblockPrefs();
            for (BrowserTab t : tabs) {
                if (t.webView != null) {
                    boolean adOn = adblockEnabled && !isWhitelisted(t.url);
                    t.webView.evaluateJavascript("if(window.__ndSetAdblock)window.__ndSetAdblock(" + adOn + ");", null);
                }
            }
            refreshShieldUi();
            Toast.makeText(act, adblockEnabled ? "Bouclier AdBlock activé" : "Bouclier AdBlock désactivé", Toast.LENGTH_SHORT).show();
        });
        btnShield.setOnLongClickListener(v -> {
            if (activeTab == null) return true;
            String host = extractHost(activeTab.url);
            if (host.isEmpty()) return true;
            if (adblockWhitelist.contains(host)) {
                adblockWhitelist.remove(host);
                Toast.makeText(act, "Site retiré de la liste blanche : " + host, Toast.LENGTH_SHORT).show();
            } else {
                adblockWhitelist.add(host);
                Toast.makeText(act, "Pubs autorisées sur : " + host, Toast.LENGTH_SHORT).show();
            }
            saveAdblockPrefs();
            refreshShieldUi();
            return true;
        });
        btnDownload.setOnClickListener(v -> {
            if (activeTab != null) emitDownload(activeTab, activeTab.url, activeTab.title, activeTab.url);
        });
        btnClose.setOnClickListener(v -> hideBrowserOverlay());

        urlEdit.setOnEditorActionListener((v, actionId, event) -> {
            if (actionId == EditorInfo.IME_ACTION_GO || actionId == EditorInfo.IME_ACTION_SEARCH
                || (event != null && event.getKeyCode() == KeyEvent.KEYCODE_ENTER)) {
                if (activeTab != null && activeTab.webView != null) {
                    activeTab.webView.loadUrl(normalizeInput(urlEdit.getText().toString()));
                }
                return true;
            }
            return false;
        });

        ViewGroup contentRoot = act.findViewById(android.R.id.content);
        if (contentRoot != null) {
            browserOverlay = root;
            browserOverlay.setVisibility(View.GONE);
            contentRoot.addView(browserOverlay, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT
            ));
        }
    }

    private void showBrowserOverlay(String startUrl, boolean resumeOnly) {
        Activity act = getActivity();
        if (act == null || act.isFinishing()) return;
        ensureBrowserOverlayBuilt(act);
        if (browserOverlay == null) return;

        browserOverlay.setVisibility(View.VISIBLE);
        browserOverlay.bringToFront();
        browserOverlay.requestFocus();

        if (tabs.isEmpty()) {
            boolean restored = restoreOpenTabsState();
            if (!restored) {
                createTab(TextUtils.isEmpty(startUrl) ? "https://www.google.com" : startUrl, false, true);
            } else if (!resumeOnly && !TextUtils.isEmpty(startUrl)) {
                String norm = normalizeInput(startUrl);
                if (activeTab != null && !norm.equals(activeTab.url)) {
                    createTab(norm, false, true);
                }
            }
        } else if (!resumeOnly && !TextUtils.isEmpty(startUrl)) {
            String norm = normalizeInput(startUrl);
            if (activeTab == null || !norm.equals(activeTab.url)) {
                if (activeTab != null && activeTab.webView != null) {
                    activeTab.webView.loadUrl(norm);
                } else {
                    createTab(norm, false, true);
                }
            }
        }
        renderTabStrip();
        syncToolbarToActiveTab();
    }

    @PluginMethod
    public void open(PluginCall call) {
        boolean resumeOnly = Boolean.TRUE.equals(call.getBoolean("resume", false));
        String url = call.getString("url", "");
        Activity act = getActivity();
        if (act == null) { call.reject("Activité Android indisponible."); return; }
        act.runOnUiThread(() -> {
            showBrowserOverlay(url, resumeOnly);
            JSObject res = new JSObject();
            res.put("ok", true);
            call.resolve(res);
        });
    }

    @PluginMethod
    public void close(PluginCall call) {
        Activity act = getActivity();
        if (act != null) act.runOnUiThread(this::hideBrowserOverlay);
        JSObject res = new JSObject();
        res.put("ok", true);
        call.resolve(res);
    }

    @PluginMethod
    public void getAdBlockState(PluginCall call) {
        loadPrefs();
        JSObject res = new JSObject();
        res.put("enabled", adblockEnabled);
        JSArray wl = new JSArray();
        synchronized (adblockWhitelist) {
            for (String h : adblockWhitelist) wl.put(h);
        }
        res.put("whitelist", wl);
        call.resolve(res);
    }

    @PluginMethod
    public void setAdBlockEnabled(PluginCall call) {
        adblockEnabled = Boolean.TRUE.equals(call.getBoolean("enabled", true));
        saveAdblockPrefs();
        JSObject res = new JSObject();
        res.put("enabled", adblockEnabled);
        call.resolve(res);
    }

    @PluginMethod
    public void toggleWhitelist(PluginCall call) {
        loadPrefs();
        String host = extractHost(call.getString("url", ""));
        boolean added = false;
        if (!host.isEmpty()) {
            if (adblockWhitelist.contains(host)) adblockWhitelist.remove(host);
            else { adblockWhitelist.add(host); added = true; }
            saveAdblockPrefs();
        }
        JSObject res = new JSObject();
        res.put("host", host);
        res.put("whitelisted", added);
        call.resolve(res);
    }

    @PluginMethod
    public void getBookmarks(PluginCall call) {
        JSArray out = new JSArray();
        JSONArray arr = loadBookmarksJson();
        for (int i = 0; i < arr.length(); i++) {
            JSONObject o = arr.optJSONObject(i);
            if (o != null) {
                JSObject item = new JSObject();
                item.put("title", o.optString("title"));
                item.put("url", o.optString("url"));
                out.put(item);
            }
        }
        JSObject res = new JSObject();
        res.put("items", out);
        call.resolve(res);
    }

    @PluginMethod
    public void toggleBookmark(PluginCall call) {
        boolean added = toggleBookmarkInternal(call.getString("url", ""), call.getString("title", ""));
        JSObject res = new JSObject();
        res.put("bookmarked", added);
        call.resolve(res);
    }

    @PluginMethod
    public void getHistory(PluginCall call) {
        JSArray out = new JSArray();
        try {
            JSONArray arr = new JSONArray(prefs().getString(KEY_HISTORY, "[]"));
            for (int i = 0; i < arr.length(); i++) {
                JSONObject o = arr.optJSONObject(i);
                if (o != null) {
                    JSObject item = new JSObject();
                    item.put("url", o.optString("url"));
                    item.put("title", o.optString("title"));
                    item.put("ts", o.optLong("ts"));
                    out.put(item);
                }
            }
        } catch (Exception ignored) {
        }
        JSObject res = new JSObject();
        res.put("items", out);
        call.resolve(res);
    }

    @PluginMethod
    public void clearHistory(PluginCall call) {
        prefs().edit().remove(KEY_HISTORY).apply();
        JSObject res = new JSObject();
        res.put("ok", true);
        call.resolve(res);
    }
}
