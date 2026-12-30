package com.netdrop.app;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.AlertDialog;
import android.app.Dialog;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.ActivityNotFoundException;
import android.content.BroadcastReceiver;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.media.MediaScannerConnection;
import android.net.Uri;
import android.os.Build;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.os.Message;
import android.provider.MediaStore;
import android.provider.Settings;
import android.text.TextUtils;
import android.util.Base64;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.view.WindowManager;
import android.view.inputmethod.EditorInfo;
import android.webkit.CookieManager;
import android.webkit.DownloadListener;
import android.webkit.JavascriptInterface;
import android.webkit.MimeTypeMap;
import android.webkit.SafeBrowsingResponse;
import android.webkit.URLUtil;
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

import androidx.core.app.NotificationCompat;
import androidx.core.content.ContextCompat;
import androidx.core.content.FileProvider;

import com.getcapacitor.JSArray;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedOutputStream;
import java.io.ByteArrayInputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLDecoder;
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
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.regex.Matcher;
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
    private static final String DOWNLOAD_NOTIF_CHANNEL_ID = "netdrop_browser_downloads";
    private static final int MAX_HISTORY = 100;
    private static final int MAX_FILENAME_STEM_CHARS = 90;
    private static final int MAX_HTTP_REDIRECTS = 10;
    private static final long DOWNLOAD_DEDUP_MS = 1500L;
    private static final long TOAST_AUTO_HIDE_MS = 8000L;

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

    private static final String[] POPUP_AD_DOMAINS = new String[]{
        "1xbet.", "1xbit.", "betwinner.", "melbet.", "1win.", "linebet.", "mostbet.",
        "paripesa.", "22bet.", "megapari.", "premierbet.", "bc.game", "stake.",
        "wpadmngr.com", "acscdn.com", "dtscout.com", "pushame.com", "pushwelcome.com",
        "notifpush.com", "retagapp.com", "dolohen.com", "effectivegatecpm.com",
        "highrevenuegate.com", "toprevenuegate.com", "betteradsystem.com", "adspyglass.com",
        "trafficforce.com", "popunderjs.com", "onclickmax.com", "onclickperformance.com",
        "clksite.com", "clkrev.com", "adsco.re", "voluumtrk.com", "bemobtracks.com",
        "redirectvoluum.com", "trackvoluum.com", "go.xlirdr.com", "go.rmhfrtnd.com",
        "preferencenotification.com", "myavlive.com", "stripchat.com", "chaturbate.com",
        "bongacams.com", "livejasmin.com"
    };

    private static final Pattern DOWNLOAD_FILE_EXT_RE = Pattern.compile(
        "\\.(?:apk|xapk|apkm|mp3|m4a|wav|flac|ogg|opus|mp4|mkv|webm|mov|zip|rar|7z|tar|gz|pdf|docx?|xlsx?|pptx?|txt|csv|epub|iso|exe|msi|dmg|png|jpe?g|webp|gif)(?:[?#]|$)",
        Pattern.CASE_INSENSITIVE
    );
    private static final Pattern POPUP_REDIRECT_PATH_RE = Pattern.compile(
        "/(?:afu\\.php|click\\.php|out\\.php|go\\.php|pop\\.php|redirect(?:\\.php|\\?)|jump)",
        Pattern.CASE_INSENSITIVE
    );
    private static final Pattern CD_FILENAME_STAR_RE = Pattern.compile(
        "filename\\*\\s*=\\s*(?:UTF-8|utf-8)''([^;]+)",
        Pattern.CASE_INSENSITIVE
    );
    private static final Pattern CD_FILENAME_RE = Pattern.compile(
        "filename\\s*=\\s*(?:\"([^\"]+)\"|([^;\\s]+))",
        Pattern.CASE_INSENSITIVE
    );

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
        "(?:^|[?&])(?:zoneid|clickid|popunder|aff_id|banner_id|pubid|click_id|subid|btag|adid|campaign_id|ymid)=",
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
        + "var AD_RE=/(?:doubleclick\\.net|googlesyndication|popads\\.net|popcash\\.net|exoclick\\.com|exosrv\\.com|propellerads\\.com|adsterra\\.com|highcpmgate\\.com|clickadu\\.com|hilltopads|ad-?maven\\.com|monetag\\.com|tsyndicate\\.com|magsrv\\.com|adf\\.ly|ouo\\.io|1xbet\\.|1xbit\\.|betwinner\\.|melbet\\.|1win\\.|linebet\\.|mostbet\\.|paripesa\\.|22bet\\.|megapari\\.|premierbet\\.|bc\\.game|stake\\.|wpadmngr\\.com|acscdn\\.com|effectivegatecpm\\.com|highrevenuegate\\.com|toprevenuegate\\.com|betteradsystem\\.com|adspyglass\\.com|onclickmax\\.com|clksite\\.com|clkrev\\.com|adsco\\.re|voluumtrk\\.com|bemobtracks\\.com|dtscout\\.com|pushame\\.com|notifpush\\.com|retagapp\\.com|dolohen\\.com|stripchat\\.com|chaturbate\\.com|bongacams\\.com|livejasmin\\.com)/i;"
        + "var Q_RE=/(?:[?&])(?:zoneid|clickid|popunder|aff_id|banner_id|pubid|subid|btag|adid|campaign_id|ymid)=/i;"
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
        final AtomicInteger adsBlocked = new AtomicInteger(0);
        final AtomicInteger trackersBlocked = new AtomicInteger(0);
        final AtomicInteger threatsBlocked = new AtomicInteger(0);
        volatile long lastAppFallbackMs = 0L;
        final ConcurrentHashMap<String, StreamEntry> streams = new ConcurrentHashMap<>();

        BrowserTab(int id, boolean isPrivate, String startUrl) {
            this.id = id;
            this.isPrivate = isPrivate;
            this.url = startUrl;
            this.title = isPrivate ? "Privé" : "Nouvel onglet";
        }
    }

    private static final class BrowserDownloadItem {
        final String id;
        final String url;
        volatile String fileName;
        volatile String mimeType;
        volatile String status = "downloading";
        volatile long downloaded = 0L;
        volatile long total = 0L;
        volatile int pct = 0;
        volatile double speedMbps = 0.0;
        volatile String savedPath = "";
        volatile String contentUri = "";
        volatile String sourceDomain = "";
        volatile boolean isAndroidApp = false;
        volatile String error = "";
        volatile String referer = "";
        volatile String userAgent = "";
        volatile String cookie = "";
        volatile String contentDisposition = "";
        volatile String etag = "";
        volatile String lastModified = "";
        volatile boolean acceptsRanges = true;
        volatile boolean isHttp = false;
        volatile boolean rangeFallback = false;
        volatile String notice = "";
        volatile File partFile;
        volatile File metaFile;
        final long createdAt;
        final AtomicBoolean cancelled = new AtomicBoolean(false);
        final AtomicBoolean paused = new AtomicBoolean(false);
        final AtomicBoolean running = new AtomicBoolean(false);
        volatile HttpURLConnection activeConn;
        volatile Thread workerThread;
        final int notifId;

        BrowserDownloadItem(String id, String url, String fileName, String mimeType, long total, int notifId) {
            this.id = id;
            this.url = url;
            this.fileName = fileName;
            this.mimeType = mimeType;
            this.total = Math.max(0L, total);
            this.createdAt = System.currentTimeMillis();
            this.notifId = notifId;
        }
    }

    private static final class DownloadTarget {
        final OutputStream stream;
        final Uri mediaUri;
        final File fallbackFile;
        final String savedPath;
        final boolean isMediaStore;

        DownloadTarget(OutputStream stream, Uri mediaUri, File fallbackFile, String savedPath, boolean isMediaStore) {
            this.stream = stream;
            this.mediaUri = mediaUri;
            this.fallbackFile = fallbackFile;
            this.savedPath = savedPath;
            this.isMediaStore = isMediaStore;
        }
    }

    private static final class BlobDownloadSession {
        final BrowserDownloadItem item;
        final DownloadTarget target;
        final long startedAt;
        volatile long lastEmitMs = 0L;

        BlobDownloadSession(BrowserDownloadItem item, DownloadTarget target) {
            this.item = item;
            this.target = target;
            this.startedAt = System.currentTimeMillis();
        }
    }

    private LinearLayout browserOverlay;
    private FrameLayout webContainer;
    private LinearLayout tabStripRow;
    private LinearLayout downloadToastBar;
    private TextView downloadToastText;
    private Button downloadToastOpenBtn;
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
    private SecurityShield securityShield;

    private final ExecutorService browserDownloadExecutor = Executors.newFixedThreadPool(3);
    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private final ConcurrentHashMap<String, BrowserDownloadItem> browserDownloads = new ConcurrentHashMap<>();
    private final List<String> browserDownloadOrder = Collections.synchronizedList(new ArrayList<>());
    private final ConcurrentHashMap<String, BlobDownloadSession> activeBlobSessions = new ConcurrentHashMap<>();
    private final AtomicInteger nextNotifId = new AtomicInteger(4200);
    private volatile int unreadCompletedDownloads = 0;
    private volatile String lastDownloadTriggerUrl = "";
    private volatile long lastDownloadTriggerMs = 0L;
    private volatile BrowserDownloadItem lastCompletedToastItem = null;
    private final Runnable hideDownloadToastTask = () -> {
        if (downloadToastBar != null) {
            downloadToastBar.setVisibility(View.GONE);
        }
    };

    private static final String ACTION_CANCEL_BROWSER_DOWNLOAD = "com.netdrop.app.ACTION_CANCEL_BROWSER_DOWNLOAD";
    private static final String ACTION_PAUSE_BROWSER_DOWNLOAD = "com.netdrop.app.ACTION_PAUSE_BROWSER_DOWNLOAD";
    private static final String ACTION_RESUME_BROWSER_DOWNLOAD = "com.netdrop.app.ACTION_RESUME_BROWSER_DOWNLOAD";
    private BroadcastReceiver cancelDownloadReceiver;

    private File getBrowserPartsDir() {
        File dir = new File(getContext().getFilesDir(), "nd_browser_parts");
        if (!dir.exists()) {
            //noinspection ResultOfMethodCallIgnored
            dir.mkdirs();
        }
        return dir;
    }

    private void saveBrowserDownloadMeta(BrowserDownloadItem item) {
        if (item == null || item.metaFile == null) return;
        try {
            JSONObject obj = new JSONObject();
            obj.put("id", item.id);
            obj.put("url", item.url);
            obj.put("fileName", item.fileName);
            obj.put("mimeType", item.mimeType);
            obj.put("status", item.status);
            obj.put("total", item.total);
            obj.put("downloaded", item.downloaded);
            obj.put("pct", item.pct);
            obj.put("referer", item.referer);
            obj.put("userAgent", item.userAgent);
            obj.put("cookie", item.cookie);
            obj.put("contentDisposition", item.contentDisposition);
            obj.put("etag", item.etag);
            obj.put("lastModified", item.lastModified);
            obj.put("acceptsRanges", item.acceptsRanges);
            obj.put("sourceDomain", item.sourceDomain);
            obj.put("isAndroidApp", item.isAndroidApp);
            obj.put("partPath", item.partFile != null ? item.partFile.getAbsolutePath() : "");
            try (FileOutputStream fos = new FileOutputStream(item.metaFile)) {
                fos.write(obj.toString().getBytes(StandardCharsets.UTF_8));
                fos.flush();
            }
        } catch (Exception ignored) {
        }
    }

    private void deleteBrowserPartFiles(BrowserDownloadItem item) {
        if (item == null) return;
        try {
            if (item.partFile != null && item.partFile.exists()) {
                //noinspection ResultOfMethodCallIgnored
                item.partFile.delete();
            }
        } catch (Exception ignored) {}
        try {
            if (item.metaFile != null && item.metaFile.exists()) {
                //noinspection ResultOfMethodCallIgnored
                item.metaFile.delete();
            }
        } catch (Exception ignored) {}
    }

    private void restorePersistedBrowserDownloads() {
        try {
            File dir = getBrowserPartsDir();
            File[] files = dir.listFiles();
            if (files == null) return;
            for (File f : files) {
                if (!f.isFile() || !f.getName().endsWith(".meta.json")) continue;
                try (FileInputStream fis = new FileInputStream(f)) {
                    byte[] raw = new byte[(int) Math.min(64 * 1024, f.length())];
                    int n = fis.read(raw);
                    if (n <= 0) continue;
                    JSONObject obj = new JSONObject(new String(raw, 0, n, StandardCharsets.UTF_8));
                    String id = obj.optString("id", "").trim();
                    if (id.isEmpty() || browserDownloads.containsKey(id)) continue;
                    String partPath = obj.optString("partPath", "");
                    File pf = !TextUtils.isEmpty(partPath) ? new File(partPath) : new File(dir, sanitizeFileName(id) + ".part");
                    if (!pf.exists()) {
                        //noinspection ResultOfMethodCallIgnored
                        f.delete();
                        continue;
                    }
                    String url = obj.optString("url", "");
                    String fn = obj.optString("fileName", "fichier");
                    String mt = obj.optString("mimeType", "application/octet-stream");
                    long tot = obj.optLong("total", 0L);
                    BrowserDownloadItem item = new BrowserDownloadItem(id, url, fn, mt, tot, nextNotifId.incrementAndGet());
                    item.isHttp = true;
                    item.referer = obj.optString("referer", "");
                    item.userAgent = obj.optString("userAgent", "");
                    item.cookie = obj.optString("cookie", "");
                    item.contentDisposition = obj.optString("contentDisposition", "");
                    item.etag = obj.optString("etag", "");
                    item.lastModified = obj.optString("lastModified", "");
                    item.acceptsRanges = obj.optBoolean("acceptsRanges", true);
                    item.sourceDomain = obj.optString("sourceDomain", "");
                    item.isAndroidApp = obj.optBoolean("isAndroidApp", false);
                    item.partFile = pf;
                    item.metaFile = f;
                    item.downloaded = pf.length();
                    item.pct = tot > 0 ? (int) Math.min(99, Math.round((item.downloaded * 100.0) / tot)) : obj.optInt("pct", 0);
                    item.status = "paused";
                    item.paused.set(true);
                    browserDownloads.put(id, item);
                    browserDownloadOrder.add(id);
                } catch (Exception ignored) {
                }
            }
        } catch (Exception ignored) {
        }
    }

    @Override
    public void load() {
        super.load();
        filterEngine = NetDropFilterEngine.getInstance(getContext());
        securityShield = new SecurityShield(getContext());
        securityShield.refreshAsync();
        restorePersistedBrowserDownloads();
        if (cancelDownloadReceiver == null) {
            cancelDownloadReceiver = new BroadcastReceiver() {
                @Override
                public void onReceive(Context context, Intent intent) {
                    if (intent == null || intent.getAction() == null) return;
                    String action = intent.getAction();
                    String did = intent.getStringExtra("downloadId");
                    if (TextUtils.isEmpty(did)) return;
                    if (ACTION_CANCEL_BROWSER_DOWNLOAD.equals(action)) {
                        cancelBrowserDownloadInternal(did);
                    } else if (ACTION_PAUSE_BROWSER_DOWNLOAD.equals(action)) {
                        pauseBrowserDownloadInternal(did);
                    } else if (ACTION_RESUME_BROWSER_DOWNLOAD.equals(action)) {
                        resumeBrowserDownloadInternal(did);
                    }
                }
            };
            try {
                IntentFilter filter = new IntentFilter();
                filter.addAction(ACTION_CANCEL_BROWSER_DOWNLOAD);
                filter.addAction(ACTION_PAUSE_BROWSER_DOWNLOAD);
                filter.addAction(ACTION_RESUME_BROWSER_DOWNLOAD);
                ContextCompat.registerReceiver(
                    getContext(),
                    cancelDownloadReceiver,
                    filter,
                    ContextCompat.RECEIVER_NOT_EXPORTED
                );
            } catch (Exception ignored) {
            }
        }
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

    private static String cleanChromeAndroidUserAgent(String rawUa) {
        if (rawUa == null) return "";
        String ua = rawUa.replaceAll(";\\s*wv\\b", "");
        ua = ua.replaceAll("\\bVersion/\\d+(?:\\.\\d+)*\\s*", "");
        ua = ua.replaceAll("\\s{2,}", " ").trim();
        return ua;
    }

    private static boolean isTikTokOrSafeMediaHost(String url) {
        String host = extractHost(url);
        if (host.isEmpty()) return false;
        String[] safeHosts = new String[]{
            "tiktok.com", "tiktokcdn.com", "tiktokcdn-us.com", "tiktokcdn-eu.com",
            "tiktokv.com", "ttwstatic.com", "byteoversea.com", "ibytedtos.com"
        };
        for (String sh : safeHosts) {
            if (host.equals(sh) || host.endsWith("." + sh)) return true;
        }
        return false;
    }

    private static boolean shouldAllowThirdPartyCookiesForUrl(String url) {
        if (isTikTokOrSafeMediaHost(url)) return true;
        String host = extractHost(url);
        if (host.isEmpty()) return false;
        String[] cookieHosts = new String[]{
            "whatsapp.com", "whatsapp.net", "youtube.com", "youtu.be"
        };
        for (String ch : cookieHosts) {
            if (host.equals(ch) || host.endsWith("." + ch)) return true;
        }
        return false;
    }

    private static String normalizeUrlForLoopCheck(String url) {
        if (url == null) return "";
        String s = url.trim();
        int hashIdx = s.indexOf('#');
        if (hashIdx >= 0) s = s.substring(0, hashIdx);
        while (s.endsWith("/")) s = s.substring(0, s.length() - 1);
        return s.toLowerCase(Locale.ROOT);
    }

    private static boolean shouldLoadAppSchemeFallback(String currentUrl, String fallbackUrl, long lastFallbackMs, long nowMs) {
        if (isTikTokOrSafeMediaHost(currentUrl)) {
            return false;
        }
        if (fallbackUrl == null || fallbackUrl.isEmpty()) {
            return false;
        }
        String low = fallbackUrl.trim().toLowerCase(Locale.ROOT);
        if (!low.startsWith("http://") && !low.startsWith("https://")) {
            return false;
        }
        if (normalizeUrlForLoopCheck(currentUrl).equals(normalizeUrlForLoopCheck(fallbackUrl))) {
            return false;
        }
        if (lastFallbackMs > 0L && (nowMs - lastFallbackMs) < 3000L) {
            return false;
        }
        return true;
    }

    private static String resolveAppSchemeFallback(String url) {
        if (url == null) return "";
        String raw = url.trim();
        String low = raw.toLowerCase(Locale.ROOT);
        if (low.isEmpty() || low.startsWith("http://") || low.startsWith("https://")
            || low.startsWith("about:") || low.startsWith("javascript:")
            || low.startsWith("data:") || low.startsWith("blob:")
            || low.startsWith("netdrop-security://")) {
            return null; // Schéma géré normalement
        }
        // Extraire S.browser_fallback_url=...; (intent://)
        int fbIdx = low.indexOf("s.browser_fallback_url=");
        if (fbIdx >= 0) {
            int valStart = fbIdx + "s.browser_fallback_url=".length();
            int valEnd = raw.indexOf(';', valStart);
            String enc = valEnd >= 0 ? raw.substring(valStart, valEnd) : raw.substring(valStart);
            try {
                String dec = URLDecoder.decode(enc, StandardCharsets.UTF_8.name());
                if (dec.startsWith("http://") || dec.startsWith("https://")) {
                    return dec;
                }
            } catch (Exception ignored) {
            }
        }
        // Extraire params_url=... (snssdk*://, tiktok://, musically://)
        try {
            Uri uri = Uri.parse(raw);
            String paramsUrl = uri.getQueryParameter("params_url");
            if (!TextUtils.isEmpty(paramsUrl)) {
                String dec = URLDecoder.decode(paramsUrl, StandardCharsets.UTF_8.name());
                if (dec.startsWith("http://") || dec.startsWith("https://")) {
                    return dec;
                }
            }
            String fallbackParam = uri.getQueryParameter("browser_fallback_url");
            if (!TextUtils.isEmpty(fallbackParam)) {
                String dec = URLDecoder.decode(fallbackParam, StandardCharsets.UTF_8.name());
                if (dec.startsWith("http://") || dec.startsWith("https://")) {
                    return dec;
                }
            }
        } catch (Exception ignored) {
        }
        return ""; // Bloquer silencieusement sans quitter la WebView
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

    private static boolean isPopupAdDomain(String url) {
        String host = extractHost(url);
        if (host.isEmpty()) {
            return false;
        }
        String hostDot = host + ".";
        for (String pat : POPUP_AD_DOMAINS) {
            if (pat.endsWith(".")) {
                if (host.startsWith(pat) || host.contains("." + pat)) {
                    return true;
                }
            } else if (host.equals(pat) || host.endsWith("." + pat) || hostDot.startsWith(pat + ".")) {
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
        return isPopupAdDomain(url);
    }

    private boolean isAdUrl(String reqUrl, String pageUrl) {
        if (!adblockEnabled || reqUrl == null || reqUrl.isEmpty()) {
            return false;
        }
        if (isWhitelisted(pageUrl) || isTikTokOrSafeMediaHost(reqUrl) || isTikTokOrSafeMediaHost(pageUrl)) {
            return false;
        }
        if (isAdDomain(reqUrl)) {
            return true;
        }
        if (filterEngine != null && filterEngine.shouldBlock(reqUrl, pageUrl)) {
            return true;
        }
        if (LEGIT_VIDEO_RE.matcher(reqUrl).find() || DOWNLOAD_FILE_EXT_RE.matcher(reqUrl).find()) {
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
        if (isTikTokOrSafeMediaHost(low)) {
            return false;
        }
        if (isAdDomain(low) || isPopupAdDomain(low) || isAdUrl(low, pageUrl)) {
            return true;
        }
        boolean isLegitDownload = LEGIT_VIDEO_RE.matcher(low).find() || DOWNLOAD_FILE_EXT_RE.matcher(low).find();
        if (isLegitDownload) {
            return false;
        }
        if (POPUP_QUERY_RE.matcher(low).find()) {
            return true;
        }
        if (POPUP_REDIRECT_PATH_RE.matcher(low).find()) {
            String srcHost = extractHost(pageUrl);
            String dstHost = extractHost(low);
            if (!dstHost.isEmpty() && !dstHost.equals(srcHost)) {
                return true;
            }
        }
        return false;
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

    private int getActiveBrowserDownloadsCount() {
        int active = 0;
        for (BrowserDownloadItem it : browserDownloads.values()) {
            if (it != null && "downloading".equals(it.status)) {
                active += 1;
            }
        }
        return active;
    }

    private void updateDownloadButtonState(BrowserTab tab) {
        if (btnDownload == null) return;
        int activeCount = getActiveBrowserDownloadsCount();
        int unreadCount = unreadCompletedDownloads;
        boolean videoDetected = tab != null && (
            getBestStream(tab) != null || tab.hasActiveVideo || isVideoWatchUrl(tab.url)
        );
        btnDownload.setEnabled(true);
        btnDownload.setAlpha(1.0f);
        if (activeCount > 0) {
            btnDownload.setText("↓" + activeCount);
            btnDownload.setTextColor(Color.WHITE);
            btnDownload.setBackground(roundedBg(Color.parseColor("#3B82F6"), Color.parseColor("#60A5FA"), 8));
        } else if (unreadCount > 0) {
            btnDownload.setText("↓" + unreadCount);
            btnDownload.setTextColor(Color.WHITE);
            btnDownload.setBackground(roundedBg(Color.parseColor("#10B981"), Color.parseColor("#34D399"), 8));
        } else if (videoDetected) {
            btnDownload.setText("↓");
            btnDownload.setTextColor(Color.WHITE);
            btnDownload.setBackground(roundedBg(Color.parseColor("#059669"), Color.parseColor("#34D399"), 8));
        } else {
            btnDownload.setText("↓");
            btnDownload.setTextColor(Color.parseColor("#E2E8F0"));
            btnDownload.setBackground(roundedBg(Color.parseColor("#1E293B"), Color.parseColor("#334155"), 8));
        }
        boolean highlighted = activeCount > 0 || unreadCount > 0 || videoDetected;
        if (highlighted && !lastDownloadBtnActive) {
            btnDownload.animate().scaleX(1.09f).scaleY(1.09f).setDuration(140)
                .withEndAction(() -> btnDownload.animate().scaleX(1.0f).scaleY(1.0f).setDuration(140).start())
                .start();
        }
        lastDownloadBtnActive = highlighted;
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
            btnShield.setText("OFF");
            btnShield.setBackground(roundedBg(Color.parseColor("#1c2b45"), Color.parseColor("#475569"), 8));
        } else if (isWhitelisted(curUrl)) {
            btnShield.setText("PAUSE");
            btnShield.setBackground(roundedBg(Color.parseColor("#78350f"), Color.parseColor("#f59e0b"), 8));
        } else {
            btnShield.setText(cnt > 0 ? ("ON " + cnt) : "ON");
            btnShield.setBackground(roundedBg(Color.parseColor("#14532d"), Color.parseColor("#22c55e"), 8));
        }
    }

    private void showShieldSummarySheet(Activity act) {
        if (act == null) return;
        final BrowserTab tab = activeTab;
        final String curUrl = tab != null ? tab.url : "";
        final String host = extractHost(curUrl);
        final int ads = tab != null ? tab.adsBlocked.get() : 0;
        final int trk = tab != null ? tab.trackersBlocked.get() : 0;
        final int thr = tab != null ? tab.threatsBlocked.get() : 0;
        final boolean siteWl = !host.isEmpty() && adblockWhitelist.contains(host);

        StringBuilder msg = new StringBuilder();
        msg.append("Pubs bloquées : ").append(ads).append("\n");
        msg.append("Traqueurs bloqués : ").append(trk).append("\n");
        msg.append("Menaces bloquées : ").append(thr).append("\n\n");
        msg.append("Protection Safe Browsing : Active");
        if (!host.isEmpty()) {
            msg.append("\nSite actuel : ").append(host);
            if (siteWl) msg.append(" (désactivé)");
        }

        AlertDialog.Builder builder = new AlertDialog.Builder(act, android.R.style.Theme_DeviceDefault_Dialog_Alert);
        builder.setTitle("Bouclier NetDrop");
        builder.setMessage(msg.toString());
        if (!host.isEmpty()) {
            builder.setPositiveButton(siteWl ? "Activer pour ce site" : "Désactiver pour ce site", (d, w) -> {
                if (adblockWhitelist.contains(host)) {
                    adblockWhitelist.remove(host);
                    Toast.makeText(act, "Bouclier réactivé sur " + host, Toast.LENGTH_SHORT).show();
                } else {
                    adblockWhitelist.add(host);
                    Toast.makeText(act, "Bouclier désactivé sur " + host, Toast.LENGTH_SHORT).show();
                }
                saveAdblockPrefs();
                applyShieldStateToAllTabs();
                refreshShieldUi();
            });
        }
        builder.setNeutralButton(adblockEnabled ? "Désactiver globalement" : "Activer globalement", (d, w) -> {
            adblockEnabled = !adblockEnabled;
            saveAdblockPrefs();
            applyShieldStateToAllTabs();
            refreshShieldUi();
            Toast.makeText(act, adblockEnabled ? "Bouclier activé" : "Bouclier désactivé", Toast.LENGTH_SHORT).show();
        });
        builder.setNegativeButton("Fermer", null);
        builder.show();
    }

    private void applyShieldStateToAllTabs() {
        CookieManager cm = CookieManager.getInstance();
        for (BrowserTab t : tabs) {
            if (t.webView != null) {
                boolean adOn = adblockEnabled && !isWhitelisted(t.url);
                t.webView.evaluateJavascript("if(window.__ndSetAdblock)window.__ndSetAdblock(" + adOn + ");", null);
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
                    cm.setAcceptThirdPartyCookies(t.webView, !t.isPrivate && (!adOn || shouldAllowThirdPartyCookiesForUrl(t.url)));
                }
            }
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
        ws.setAllowFileAccessFromFileURLs(false);
        ws.setAllowUniversalAccessFromFileURLs(false);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            ws.setSafeBrowsingEnabled(true);
        }
        String cleanedUa = cleanChromeAndroidUserAgent(ws.getUserAgentString());
        if (!TextUtils.isEmpty(cleanedUa)) {
            ws.setUserAgentString(cleanedUa);
            defaultUserAgent = cleanedUa;
        } else {
            defaultUserAgent = ws.getUserAgentString();
        }

        CookieManager cm = CookieManager.getInstance();
        cm.setAcceptCookie(!isPrivate);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
            cm.setAcceptThirdPartyCookies(wv, !isPrivate && (!adblockEnabled || shouldAllowThirdPartyCookiesForUrl(norm)));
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

            @JavascriptInterface
            public void beginBlobDownload(String downloadId, String fileName, String mimeType, long totalSize) {
                handleBeginBlobDownload(downloadId, fileName, mimeType, totalSize);
            }

            @JavascriptInterface
            public boolean appendBlobChunk(String downloadId, String base64Chunk) {
                return handleAppendBlobChunk(downloadId, base64Chunk);
            }

            @JavascriptInterface
            public void finishBlobDownload(String downloadId) {
                handleFinishBlobDownload(downloadId);
            }

            @JavascriptInterface
            public void failBlobDownload(String downloadId, String errorMessage) {
                handleFailBlobDownload(downloadId, errorMessage);
            }
        }, "NetDropNative");

        wv.setDownloadListener(new DownloadListener() {
            @Override
            public void onDownloadStart(String dlUrl, String userAgent, String contentDisposition, String mimeType, long contentLength) {
                handleWebViewDownload(tab, dlUrl, userAgent, contentDisposition, mimeType, contentLength);
            }
        });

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
                tmp.setDownloadListener((dlUrl, userAgent, contentDisposition, mimeType, contentLength) -> {
                    handleWebViewDownload(tab, dlUrl, userAgent, contentDisposition, mimeType, contentLength);
                    try { tmp.destroy(); } catch (Exception ignored) {}
                });
                tmp.setWebViewClient(new WebViewClient() {
                    @Override
                    public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest req) {
                        String u = req != null && req.getUrl() != null ? req.getUrl().toString() : "";
                        String appFallback = resolveAppSchemeFallback(u);
                        if (appFallback != null) {
                            long nowMs = System.currentTimeMillis();
                            if (shouldLoadAppSchemeFallback(tab.url, appFallback, tab.lastAppFallbackMs, nowMs)) {
                                tab.lastAppFallbackMs = nowMs;
                                handlePopupUrl(tab, appFallback);
                            }
                            try { v.destroy(); } catch (Exception ignored) {}
                            return true;
                        }
                        handlePopupUrl(tab, u);
                        try { v.destroy(); } catch (Exception ignored) {}
                        return true;
                    }

                    @Override
                    public boolean shouldOverrideUrlLoading(WebView v, String u) {
                        String appFallback = resolveAppSchemeFallback(u);
                        if (appFallback != null) {
                            long nowMs = System.currentTimeMillis();
                            if (shouldLoadAppSchemeFallback(tab.url, appFallback, tab.lastAppFallbackMs, nowMs)) {
                                tab.lastAppFallbackMs = nowMs;
                                handlePopupUrl(tab, appFallback);
                            }
                            try { v.destroy(); } catch (Exception ignored) {}
                            return true;
                        }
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
            public void onSafeBrowsingHit(WebView view, WebResourceRequest request, int threatType, SafeBrowsingResponse callback) {
                tab.threatsBlocked.incrementAndGet();
                bumpBlocked(tab);
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O_MR1 && callback != null) {
                    callback.showInterstitial(true);
                } else {
                    super.onSafeBrowsingHit(view, request, threatType, callback);
                }
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                String u = request != null && request.getUrl() != null ? request.getUrl().toString() : "";
                if (u.startsWith("netdrop-security://back")) {
                    if (view.canGoBack()) view.goBack();
                    else view.loadUrl("https://www.google.com");
                    return true;
                }
                if (u.startsWith("netdrop-security://proceed")) {
                    try {
                        Uri pUri = Uri.parse(u);
                        String target = pUri.getQueryParameter("url");
                        if (!TextUtils.isEmpty(target) && (target.startsWith("http://") || target.startsWith("https://"))) {
                            if (securityShield != null) securityShield.allowHostForSession(target);
                            view.loadUrl(target);
                        }
                    } catch (Exception ignored) {}
                    return true;
                }
                String appFallback = resolveAppSchemeFallback(u);
                if (appFallback != null) {
                    long nowMs = System.currentTimeMillis();
                    String curTabUrl = !TextUtils.isEmpty(view.getUrl()) ? view.getUrl() : tab.url;
                    if (shouldLoadAppSchemeFallback(curTabUrl, appFallback, tab.lastAppFallbackMs, nowMs)) {
                        tab.lastAppFallbackMs = nowMs;
                        view.loadUrl(appFallback);
                    }
                    return true;
                }
                if (isBlockedScheme(u) || isAdUrl(u, tab.url)) {
                    tab.adsBlocked.incrementAndGet();
                    bumpBlocked(tab);
                    return true;
                }
                if (securityShield != null && (u.startsWith("http://") || u.startsWith("https://"))) {
                    if (securityShield.isThreatUrl(u)) {
                        tab.threatsBlocked.incrementAndGet();
                        bumpBlocked(tab);
                        view.loadDataWithBaseURL(
                            "https://netdrop.blocked/",
                            SecurityShield.buildThreatWarningHtml(u, SecurityShield.extractHost(u)),
                            "text/html", "UTF-8", null
                        );
                        return true;
                    }
                    if (adblockEnabled && !isWhitelisted(u) && !SecurityShield.isSafeWhitelistedHost(u) && !isTikTokOrSafeMediaHost(u)) {
                        String cleaned = SecurityShield.stripTrackingParams(u);
                        if (!cleaned.equals(u)) {
                            tab.trackersBlocked.incrementAndGet();
                            bumpBlocked(tab);
                            view.loadUrl(cleaned);
                            return true;
                        }
                    }
                }
                String srcHost = extractHost(tab.url);
                String dstHost = extractHost(u);
                if (!dstHost.isEmpty() && !dstHost.equals(srcHost) && isPopupAdDomain(u)) {
                    tab.adsBlocked.incrementAndGet();
                    bumpBlocked(tab);
                    return true;
                }
                // Laisser la WebView suivre les redirections HTTP/HTTPS pour déclencher DownloadListener
                return false;
            }

            @Override
            public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
                try {
                    if (request != null && request.getUrl() != null) {
                        String u = request.getUrl().toString();
                        if (adblockEnabled && !isWhitelisted(tab.url)) {
                            if (isAdUrl(u, tab.url)) {
                                tab.adsBlocked.incrementAndGet();
                                bumpBlocked(tab);
                                return new WebResourceResponse(
                                    "text/plain", "utf-8", 403, "Blocked",
                                    Collections.emptyMap(),
                                    new ByteArrayInputStream(new byte[0])
                                );
                            }
                            if (securityShield != null && securityShield.isTrackerUrl(u, tab.url)) {
                                tab.trackersBlocked.incrementAndGet();
                                bumpBlocked(tab);
                                return new WebResourceResponse(
                                    "text/plain", "utf-8", 403, "Blocked",
                                    Collections.emptyMap(),
                                    new ByteArrayInputStream(new byte[0])
                                );
                            }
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
                tab.adsBlocked.set(0);
                tab.trackersBlocked.set(0);
                tab.threatsBlocked.set(0);
                tab.streams.clear();
                tab.url = url == null ? "" : url;
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
                    boolean adOn = adblockEnabled && !isWhitelisted(tab.url);
                    CookieManager.getInstance().setAcceptThirdPartyCookies(view, !tab.isPrivate && (!adOn || shouldAllowThirdPartyCookiesForUrl(tab.url)));
                }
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
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
                    CookieManager.getInstance().setAcceptThirdPartyCookies(view, !tab.isPrivate && (!adOn || shouldAllowThirdPartyCookiesForUrl(tab.url)));
                }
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
        if (url != null && DOWNLOAD_FILE_EXT_RE.matcher(url).find() && !isKnownVideoHost(url)) {
            handleWebViewDownload(sourceTab, url, defaultUserAgent, "", "", -1L);
            return;
        }
        createTab(url, sourceTab.isPrivate, true);
    }

    private static String normalizeMimeType(String mimeType, String fileName) {
        String clean = mimeType == null ? "" : mimeType.trim();
        if (clean.contains(";")) {
            clean = clean.substring(0, clean.indexOf(';')).trim();
        }
        if (clean.isEmpty() || "application/octet-stream".equalsIgnoreCase(clean)) {
            String guessed = guessMimeFromFileName(fileName);
            if (!TextUtils.isEmpty(guessed)) {
                return guessed;
            }
        }
        return TextUtils.isEmpty(clean) ? "application/octet-stream" : clean.toLowerCase(Locale.ROOT);
    }

    private static String guessMimeFromFileName(String fileName) {
        if (TextUtils.isEmpty(fileName)) return "application/octet-stream";
        String low = fileName.trim().toLowerCase(Locale.ROOT);
        if (low.endsWith(".apk")) return "application/vnd.android.package-archive";
        if (low.endsWith(".xapk") || low.endsWith(".apkm") || low.endsWith(".zip")) return "application/zip";
        if (low.endsWith(".rar")) return "application/vnd.rar";
        if (low.endsWith(".7z")) return "application/x-7z-compressed";
        if (low.endsWith(".pdf")) return "application/pdf";
        if (low.endsWith(".mp3")) return "audio/mpeg";
        if (low.endsWith(".m4a")) return "audio/mp4";
        if (low.endsWith(".wav")) return "audio/wav";
        if (low.endsWith(".flac")) return "audio/flac";
        if (low.endsWith(".ogg") || low.endsWith(".opus")) return "audio/ogg";
        if (low.endsWith(".mp4") || low.endsWith(".m4v")) return "video/mp4";
        if (low.endsWith(".webm")) return "video/webm";
        if (low.endsWith(".mkv")) return "video/x-matroska";
        if (low.endsWith(".mov")) return "video/quicktime";
        if (low.endsWith(".png")) return "image/png";
        if (low.endsWith(".jpg") || low.endsWith(".jpeg")) return "image/jpeg";
        if (low.endsWith(".webp")) return "image/webp";
        if (low.endsWith(".gif")) return "image/gif";
        if (low.endsWith(".docx")) return "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
        if (low.endsWith(".doc")) return "application/msword";
        if (low.endsWith(".xlsx")) return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
        if (low.endsWith(".xls")) return "application/vnd.ms-excel";
        if (low.endsWith(".pptx")) return "application/vnd.openxmlformats-officedocument.presentationml.presentation";
        if (low.endsWith(".txt")) return "text/plain";
        if (low.endsWith(".csv")) return "text/csv";
        if (low.endsWith(".epub")) return "application/epub+zip";
        int dot = low.lastIndexOf('.');
        if (dot >= 0 && dot < low.length() - 1) {
            String ext = low.substring(dot + 1);
            String m = MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext);
            if (!TextUtils.isEmpty(m)) return m;
        }
        return "application/octet-stream";
    }

    private static String extensionForMime(String mimeType) {
        if (TextUtils.isEmpty(mimeType)) return "";
        String m = mimeType.trim().toLowerCase(Locale.ROOT);
        if (m.contains(";")) m = m.substring(0, m.indexOf(';')).trim();
        if ("application/vnd.android.package-archive".equals(m)) return ".apk";
        if ("application/zip".equals(m)) return ".zip";
        if ("application/vnd.rar".equals(m) || "application/x-rar-compressed".equals(m)) return ".rar";
        if ("application/x-7z-compressed".equals(m)) return ".7z";
        if ("application/pdf".equals(m)) return ".pdf";
        if ("audio/mpeg".equals(m) || "audio/mp3".equals(m)) return ".mp3";
        if ("audio/mp4".equals(m)) return ".m4a";
        if ("video/mp4".equals(m)) return ".mp4";
        if ("video/webm".equals(m)) return ".webm";
        if ("image/png".equals(m)) return ".png";
        if ("image/jpeg".equals(m)) return ".jpg";
        if ("image/webp".equals(m)) return ".webp";
        if ("image/gif".equals(m)) return ".gif";
        if ("application/vnd.openxmlformats-officedocument.wordprocessingml.document".equals(m)) return ".docx";
        String ext = MimeTypeMap.getSingleton().getExtensionFromMimeType(m);
        return TextUtils.isEmpty(ext) ? "" : ("." + ext.toLowerCase(Locale.ROOT));
    }

    private static String sanitizeFileName(String raw) {
        if (raw == null || raw.trim().isEmpty()) {
            return "fichier_netdrop";
        }
        String trimmed = raw.trim();
        String stem = trimmed;
        String ext = "";
        int lastDot = trimmed.lastIndexOf('.');
        if (lastDot > 0 && lastDot < trimmed.length() - 1) {
            String candExt = trimmed.substring(lastDot + 1).trim();
            if (candExt.length() <= 10 && candExt.matches("[A-Za-z0-9]+")) {
                stem = trimmed.substring(0, lastDot);
                ext = "." + candExt.toLowerCase(Locale.ROOT);
            }
        }
        String cleaned = stem
            .replace("..", "_")
            .replaceAll("[|\\\\/:*?\"<>\\u00b7\\r\\n\\t\\p{Cntrl}]+", "_")
            .replaceAll("\\s+", " ")
            .replaceAll("_+", "_")
            .replaceAll("^[._\\s]+|[._\\s]+$", "")
            .trim();
        if (cleaned.length() > MAX_FILENAME_STEM_CHARS) {
            cleaned = cleaned.substring(0, MAX_FILENAME_STEM_CHARS)
                .replaceAll("[._\\s]+$", "")
                .trim();
        }
        if (cleaned.isEmpty()) {
            cleaned = "fichier_netdrop";
        }
        return cleaned + ext;
    }

    private static String guessCleanFileName(String url, String contentDisposition, String mimeType) {
        String candidate = "";
        if (!TextUtils.isEmpty(contentDisposition)) {
            Matcher mStar = CD_FILENAME_STAR_RE.matcher(contentDisposition);
            if (mStar.find()) {
                try {
                    candidate = URLDecoder.decode(mStar.group(1).trim(), "UTF-8");
                } catch (Exception ignored) {
                    candidate = mStar.group(1).trim();
                }
            }
            if (TextUtils.isEmpty(candidate)) {
                Matcher mStd = CD_FILENAME_RE.matcher(contentDisposition);
                if (mStd.find()) {
                    String g = mStd.group(1) != null ? mStd.group(1) : mStd.group(2);
                    if (g != null) {
                        candidate = g.trim();
                    }
                }
            }
        }
        if (TextUtils.isEmpty(candidate)) {
            String effMime = TextUtils.isEmpty(mimeType) ? null : mimeType.trim();
            try {
                candidate = URLUtil.guessFileName(url, contentDisposition, effMime);
            } catch (Exception ignored) {
                candidate = "fichier_netdrop";
            }
        }
        String clean = sanitizeFileName(candidate);
        if (clean.toLowerCase(Locale.ROOT).endsWith(".bin")) {
            String urlExt = "";
            if (!TextUtils.isEmpty(url)) {
                String pathPart = url.split("[?#]")[0].toLowerCase(Locale.ROOT);
                Matcher extM = DOWNLOAD_FILE_EXT_RE.matcher(pathPart);
                if (extM.find()) {
                    urlExt = extM.group(0).replaceAll("[?#]$", "").toLowerCase(Locale.ROOT);
                }
            }
            String betterExt = !TextUtils.isEmpty(urlExt) ? urlExt : extensionForMime(mimeType);
            if (!TextUtils.isEmpty(betterExt) && !".bin".equals(betterExt)) {
                clean = clean.substring(0, clean.length() - 4) + betterExt;
            }
        }
        if (!clean.contains(".")) {
            String ext = extensionForMime(mimeType);
            if (!TextUtils.isEmpty(ext)) {
                clean = clean + ext;
            }
        }
        return clean;
    }

    private static String getCookieForUrl(String url, String fallbackUrl) {
        try {
            CookieManager cm = CookieManager.getInstance();
            String c = !TextUtils.isEmpty(url) ? cm.getCookie(url) : null;
            if (!TextUtils.isEmpty(c)) return c;
            if (!TextUtils.isEmpty(fallbackUrl)) {
                String c2 = cm.getCookie(fallbackUrl);
                if (!TextUtils.isEmpty(c2)) return c2;
            }
        } catch (Exception ignored) {
        }
        return "";
    }

    private BrowserDownloadItem registerDownloadItem(String url, String fileName, String mimeType, long total) {
        String id = "bdl-" + UUID.randomUUID().toString();
        BrowserDownloadItem item = new BrowserDownloadItem(id, url, fileName, mimeType, total, nextNotifId.incrementAndGet());
        browserDownloads.put(id, item);
        browserDownloadOrder.add(id);
        return item;
    }

    private JSObject toDownloadJsObject(BrowserDownloadItem item) {
        JSObject o = new JSObject();
        o.put("id", item.id);
        o.put("url", item.url);
        o.put("fileName", item.fileName);
        o.put("mimeType", item.mimeType);
        o.put("status", item.status);
        o.put("downloaded", item.downloaded);
        o.put("total", item.total);
        o.put("pct", item.pct);
        o.put("speedMbps", item.speedMbps);
        o.put("savedPath", item.savedPath);
        o.put("contentUri", item.contentUri);
        o.put("sourceDomain", item.sourceDomain);
        o.put("isAndroidApp", item.isAndroidApp);
        o.put("acceptsRanges", item.acceptsRanges);
        o.put("rangeFallback", item.rangeFallback);
        o.put("notice", item.notice);
        o.put("error", item.error);
        o.put("createdAt", item.createdAt);
        return o;
    }

    private void emitBrowserDownloadEvent(BrowserDownloadItem item) {
        notifyListeners("browserFileDownloadEvent", toDownloadJsObject(item));
        mainHandler.post(() -> updateDownloadButtonState(activeTab));
    }

    private void ensureDownloadNotificationChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return;
        try {
            NotificationManager nm = (NotificationManager) getContext().getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm == null) return;
            NotificationChannel ch = new NotificationChannel(
                DOWNLOAD_NOTIF_CHANNEL_ID,
                "Téléchargements du navigateur",
                NotificationManager.IMPORTANCE_LOW
            );
            ch.setDescription("Progression des téléchargements lancés depuis le navigateur NetDrop");
            nm.createNotificationChannel(ch);
        } catch (Exception ignored) {
        }
    }

    private boolean canPostNotifications() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            return ContextCompat.checkSelfPermission(getContext(), Manifest.permission.POST_NOTIFICATIONS)
                == PackageManager.PERMISSION_GRANTED;
        }
        return true;
    }

    private void updateDownloadNotification(BrowserDownloadItem item, boolean finished, boolean failed) {
        if (!canPostNotifications()) return;
        try {
            ensureDownloadNotificationChannel();
            NotificationManager nm = (NotificationManager) getContext().getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm == null) return;
            NotificationCompat.Builder b = new NotificationCompat.Builder(getContext(), DOWNLOAD_NOTIF_CHANNEL_ID)
                .setSmallIcon(finished ? android.R.drawable.stat_sys_download_done : android.R.drawable.stat_sys_download)
                .setContentTitle(finished ? ("Téléchargé : " + item.fileName) : (failed ? ("Échec : " + item.fileName) : item.fileName))
                .setOnlyAlertOnce(true)
                .setAutoCancel(finished || failed);
            if (finished) {
                b.setContentText("Appuyez pour ouvrir").setOngoing(false).setProgress(0, 0, false);
                Intent openIntent = buildOpenFileIntent(item.contentUri, item.savedPath, item.mimeType, item.fileName);
                if (openIntent != null) {
                    int flags = PendingIntent.FLAG_UPDATE_CURRENT;
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                        flags |= PendingIntent.FLAG_IMMUTABLE;
                    }
                    PendingIntent pi = PendingIntent.getActivity(getContext(), item.notifId, openIntent, flags);
                    b.setContentIntent(pi);
                }
            } else if (failed) {
                b.setContentText(TextUtils.isEmpty(item.error) ? "Téléchargement interrompu" : item.error)
                    .setOngoing(false).setProgress(0, 0, false);
            } else if ("paused".equals(item.status)) {
                String pTxt = item.total > 0 ? ("En pause • " + item.pct + " % • 0 Ko/s") : "En pause • 0 Ko/s";
                b.setContentText(pTxt).setOngoing(false).setProgress(100, item.pct, item.total <= 0);
                int cFlags = PendingIntent.FLAG_UPDATE_CURRENT;
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                    cFlags |= PendingIntent.FLAG_IMMUTABLE;
                }
                Intent resumeIntent = new Intent(ACTION_RESUME_BROWSER_DOWNLOAD);
                resumeIntent.setPackage(getContext().getPackageName());
                resumeIntent.putExtra("downloadId", item.id);
                PendingIntent resumePi = PendingIntent.getBroadcast(getContext(), item.notifId + 20000, resumeIntent, cFlags);
                b.addAction(new NotificationCompat.Action(android.R.drawable.ic_media_play, "Reprendre", resumePi));

                Intent cancelIntent = new Intent(ACTION_CANCEL_BROWSER_DOWNLOAD);
                cancelIntent.setPackage(getContext().getPackageName());
                cancelIntent.putExtra("downloadId", item.id);
                PendingIntent cancelPi = PendingIntent.getBroadcast(getContext(), item.notifId + 10000, cancelIntent, cFlags);
                b.addAction(new NotificationCompat.Action(android.R.drawable.ic_menu_close_clear_cancel, "Annuler", cancelPi));
            } else {
                String txt = item.total > 0 ? (item.pct + " %") : "Téléchargement…";
                b.setContentText(txt).setOngoing(true).setProgress(100, item.pct, item.total <= 0);
                int cFlags = PendingIntent.FLAG_UPDATE_CURRENT;
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                    cFlags |= PendingIntent.FLAG_IMMUTABLE;
                }
                if (item.isHttp && item.acceptsRanges) {
                    Intent pauseIntent = new Intent(ACTION_PAUSE_BROWSER_DOWNLOAD);
                    pauseIntent.setPackage(getContext().getPackageName());
                    pauseIntent.putExtra("downloadId", item.id);
                    PendingIntent pausePi = PendingIntent.getBroadcast(getContext(), item.notifId + 20000, pauseIntent, cFlags);
                    b.addAction(new NotificationCompat.Action(android.R.drawable.ic_media_pause, "Pause", pausePi));
                }
                Intent cancelIntent = new Intent(ACTION_CANCEL_BROWSER_DOWNLOAD);
                cancelIntent.setPackage(getContext().getPackageName());
                cancelIntent.putExtra("downloadId", item.id);
                PendingIntent cancelPi = PendingIntent.getBroadcast(getContext(), item.notifId + 10000, cancelIntent, cFlags);
                b.addAction(new NotificationCompat.Action(android.R.drawable.ic_menu_close_clear_cancel, "Annuler", cancelPi));
            }
            nm.notify(item.notifId, b.build());
        } catch (Exception ignored) {
        }
    }

    private void cancelDownloadNotification(BrowserDownloadItem item) {
        try {
            NotificationManager nm = (NotificationManager) getContext().getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm != null) nm.cancel(item.notifId);
        } catch (Exception ignored) {
        }
    }

    private DownloadTarget openDownloadStorageTarget(String fileName, String mimeType) throws Exception {
        String safeName = sanitizeFileName(fileName);
        String effMime = normalizeMimeType(mimeType, safeName);
        ContentResolver resolver = getContext().getContentResolver();
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            Uri dlCol = MediaStore.Downloads.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY);
            Uri uri = insertDownloadMediaStore(resolver, dlCol, safeName, effMime, Environment.DIRECTORY_DOWNLOADS + "/NetDrop");
            String savedPath = "Downloads/NetDrop/" + safeName;
            if (uri == null) {
                uri = insertDownloadMediaStore(resolver, dlCol, safeName, effMime, Environment.DIRECTORY_DOWNLOADS);
                savedPath = "Downloads/" + safeName;
            }
            if (uri == null) {
                throw new Exception("Impossible de créer le fichier dans Downloads/NetDrop.");
            }
            OutputStream raw = resolver.openOutputStream(uri, "w");
            if (raw == null) {
                try { resolver.delete(uri, null, null); } catch (Exception ignored) {}
                throw new Exception("Flux MediaStore indisponible.");
            }
            return new DownloadTarget(new BufferedOutputStream(raw, 64 * 1024), uri, null, savedPath, true);
        }
        File dir = new File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), "NetDrop");
        if (!dir.exists() && !dir.mkdirs()) {
            dir = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS);
            if (!dir.exists() && !dir.mkdirs()) {
                throw new Exception("Impossible d'accéder au dossier Téléchargements.");
            }
        }
        File target = makeUniqueFile(dir, safeName);
        return new DownloadTarget(new BufferedOutputStream(new FileOutputStream(target), 64 * 1024), null, target, target.getAbsolutePath(), false);
    }

    private static Uri insertDownloadMediaStore(ContentResolver resolver, Uri collection, String fileName, String mimeType, String relPath) {
        try {
            ContentValues cv = new ContentValues();
            cv.put(MediaStore.MediaColumns.DISPLAY_NAME, fileName);
            cv.put(MediaStore.MediaColumns.MIME_TYPE, mimeType);
            cv.put(MediaStore.MediaColumns.RELATIVE_PATH, relPath);
            cv.put(MediaStore.MediaColumns.IS_PENDING, 1);
            return resolver.insert(collection, cv);
        } catch (Exception ignored) {
            return null;
        }
    }

    private static File makeUniqueFile(File dir, String fileName) {
        File candidate = new File(dir, fileName);
        if (!candidate.exists()) return candidate;
        int dot = fileName.lastIndexOf('.');
        String stem = dot > 0 ? fileName.substring(0, dot) : fileName;
        String ext = dot > 0 ? fileName.substring(dot) : "";
        int counter = 1;
        while (candidate.exists()) {
            candidate = new File(dir, stem + " (" + counter + ")" + ext);
            counter++;
        }
        return candidate;
    }

    private void finalizeDownloadStorageTarget(DownloadTarget target, String mimeType) {
        if (target == null) return;
        ContentResolver resolver = getContext().getContentResolver();
        if (target.isMediaStore && target.mediaUri != null) {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                try {
                    ContentValues cv = new ContentValues();
                    cv.put(MediaStore.MediaColumns.IS_PENDING, 0);
                    resolver.update(target.mediaUri, cv, null, null);
                } catch (Exception ignored) {
                }
            }
            try (Cursor c = resolver.query(target.mediaUri, new String[]{MediaStore.MediaColumns.DATA}, null, null, null)) {
                if (c != null && c.moveToFirst()) {
                    int idx = c.getColumnIndex(MediaStore.MediaColumns.DATA);
                    if (idx >= 0) {
                        String absPath = c.getString(idx);
                        if (!TextUtils.isEmpty(absPath)) {
                            MediaScannerConnection.scanFile(getContext(), new String[]{absPath}, new String[]{mimeType}, null);
                        }
                    }
                }
            } catch (Exception ignored) {
            }
        } else if (target.fallbackFile != null && target.fallbackFile.exists()) {
            MediaScannerConnection.scanFile(getContext(), new String[]{target.fallbackFile.getAbsolutePath()}, new String[]{mimeType}, null);
        }
    }

    private void cleanupFailedDownloadTarget(DownloadTarget target) {
        if (target == null) return;
        try {
            if (target.stream != null) target.stream.close();
        } catch (Exception ignored) {}
        if (target.isMediaStore && target.mediaUri != null) {
            try { getContext().getContentResolver().delete(target.mediaUri, null, null); } catch (Exception ignored) {}
        }
        if (target.fallbackFile != null && target.fallbackFile.exists()) {
            //noinspection ResultOfMethodCallIgnored
            target.fallbackFile.delete();
        }
    }

    private void markDownloadCompleted(BrowserDownloadItem item, DownloadTarget target) {
        if (item.cancelled.get()) {
            cleanupFailedDownloadTarget(target);
            item.status = "cancelled";
            item.error = "Téléchargement annulé.";
            cancelDownloadNotification(item);
            emitBrowserDownloadEvent(item);
            return;
        }
        finalizeDownloadStorageTarget(target, item.mimeType);
        item.savedPath = target.savedPath;
        item.contentUri = target.mediaUri != null ? target.mediaUri.toString() : "";
        item.status = "completed";
        item.pct = 100;
        unreadCompletedDownloads += 1;
        updateDownloadNotification(item, true, false);
        emitBrowserDownloadEvent(item);
        showInBrowserDownloadCompletedToast(item);
    }

    private void showInBrowserDownloadCompletedToast(BrowserDownloadItem item) {
        mainHandler.post(() -> {
            lastCompletedToastItem = item;
            if (browserOverlay != null && browserOverlay.getVisibility() == View.VISIBLE
                && downloadToastBar != null && downloadToastText != null) {
                String prefix = item.isAndroidApp ? "Application Android téléchargée : " : "Téléchargé : ";
                downloadToastText.setText(prefix + item.fileName);
                downloadToastBar.setVisibility(View.VISIBLE);
                downloadToastBar.bringToFront();
                mainHandler.removeCallbacks(hideDownloadToastTask);
                mainHandler.postDelayed(hideDownloadToastTask, TOAST_AUTO_HIDE_MS);
            } else {
                Toast.makeText(getContext(), "Téléchargé : " + item.fileName, Toast.LENGTH_LONG).show();
            }
        });
    }

    private void handleWebViewDownload(BrowserTab tab, String url, String userAgent, String contentDisposition, String mimeType, long contentLength) {
        if (TextUtils.isEmpty(url)) return;
        String cleanUrl = url.trim();
        long now = System.currentTimeMillis();
        if (cleanUrl.equals(lastDownloadTriggerUrl) && (now - lastDownloadTriggerMs) < DOWNLOAD_DEDUP_MS) {
            return;
        }
        lastDownloadTriggerUrl = cleanUrl;
        lastDownloadTriggerMs = now;

        String referer = (tab != null && tab.webView != null && !TextUtils.isEmpty(tab.webView.getUrl()))
            ? tab.webView.getUrl()
            : (tab != null ? tab.url : "");
        String ua = !TextUtils.isEmpty(userAgent) ? userAgent : defaultUserAgent;
        String cookie = getCookieForUrl(cleanUrl, referer);
        String fileName = guessCleanFileName(cleanUrl, contentDisposition, mimeType);
        String effMime = normalizeMimeType(mimeType, fileName);

        String low = cleanUrl.toLowerCase(Locale.ROOT);
        if (securityShield != null && (low.startsWith("http://") || low.startsWith("https://")) && securityShield.isThreatUrl(cleanUrl)) {
            if (tab != null) {
                tab.threatsBlocked.incrementAndGet();
                bumpBlocked(tab);
            }
            mainHandler.post(() -> {
                Activity a = getActivity();
                if (a != null) {
                    new AlertDialog.Builder(a, android.R.style.Theme_DeviceDefault_Dialog_Alert)
                        .setTitle("Bouclier NetDrop")
                        .setMessage("Téléchargement bloqué : source signalée comme dangereuse")
                        .setPositiveButton("OK", null)
                        .show();
                } else {
                    Toast.makeText(getContext(), "Téléchargement bloqué : source signalée comme dangereuse", Toast.LENGTH_LONG).show();
                }
            });
            return;
        }
        String srcDomain = extractHost(cleanUrl);
        if (TextUtils.isEmpty(srcDomain) && !TextUtils.isEmpty(referer)) {
            srcDomain = extractHost(referer);
        }
        if (low.startsWith("blob:")) {
            startBlobDownload(tab, cleanUrl, fileName, effMime, contentLength);
        } else if (low.startsWith("data:")) {
            startDataUriDownload(cleanUrl, fileName, effMime);
        } else if (low.startsWith("http://") || low.startsWith("https://")) {
            startNativeHttpDownload(cleanUrl, referer, ua, cookie, contentDisposition, fileName, effMime, contentLength, srcDomain);
        } else {
            mainHandler.post(() -> Toast.makeText(getContext(), "Type de lien non pris en charge pour le téléchargement.", Toast.LENGTH_SHORT).show());
        }
    }

    private HttpURLConnection openHttpWithRedirects(String startUrl, String referer, String userAgent, String initialCookie) throws Exception {
        return openHttpWithRedirects(startUrl, referer, userAgent, initialCookie, null);
    }

    private HttpURLConnection openHttpWithRedirects(String startUrl, String referer, String userAgent, String initialCookie, BrowserDownloadItem item) throws Exception {
        return openHttpWithRedirects(startUrl, referer, userAgent, initialCookie, item, 0L, "");
    }

    private HttpURLConnection openHttpWithRedirects(String startUrl, String referer, String userAgent, String initialCookie, BrowserDownloadItem item, long rangeStart, String ifRange) throws Exception {
        String currentUrl = startUrl;
        String currentReferer = referer;
        for (int hop = 0; hop <= MAX_HTTP_REDIRECTS; hop++) {
            if (item != null && item.cancelled.get()) {
                throw new Exception("CANCELLED");
            }
            if (item != null && item.paused.get()) {
                throw new Exception("PAUSED");
            }
            URL u = new URL(currentUrl);
            HttpURLConnection conn = (HttpURLConnection) u.openConnection();
            conn.setInstanceFollowRedirects(false);
            conn.setConnectTimeout(20000);
            conn.setReadTimeout(30000);
            conn.setRequestProperty("Accept", "*/*");
            if (rangeStart > 0L) {
                conn.setRequestProperty("Range", "bytes=" + rangeStart + "-");
                if (!TextUtils.isEmpty(ifRange)) {
                    conn.setRequestProperty("If-Range", ifRange);
                }
            }
            if (!TextUtils.isEmpty(userAgent)) {
                conn.setRequestProperty("User-Agent", userAgent);
            }
            if (!TextUtils.isEmpty(currentReferer)) {
                conn.setRequestProperty("Referer", currentReferer);
            }
            String hopCookie = getCookieForUrl(currentUrl, currentReferer);
            String effCookie = !TextUtils.isEmpty(hopCookie) ? hopCookie : initialCookie;
            if (!TextUtils.isEmpty(effCookie)) {
                conn.setRequestProperty("Cookie", effCookie);
            }
            if (item != null) {
                item.activeConn = conn;
                if (item.cancelled.get()) {
                    conn.disconnect();
                    throw new Exception("CANCELLED");
                }
                if (item.paused.get()) {
                    conn.disconnect();
                    throw new Exception("PAUSED");
                }
            }
            int code = conn.getResponseCode();
            if (code == HttpURLConnection.HTTP_MOVED_PERM
                || code == HttpURLConnection.HTTP_MOVED_TEMP
                || code == HttpURLConnection.HTTP_SEE_OTHER
                || code == 307 || code == 308) {
                String loc = conn.getHeaderField("Location");
                conn.disconnect();
                if (TextUtils.isEmpty(loc)) {
                    throw new Exception("Redirection HTTP invalide (" + code + ").");
                }
                URL next = new URL(u, loc);
                currentReferer = currentUrl;
                currentUrl = next.toString();
                continue;
            }
            return conn;
        }
        throw new Exception("Trop de redirections HTTP.");
    }

    private static long parseContentRangeStart(String contentRange) {
        if (TextUtils.isEmpty(contentRange)) return -1L;
        Matcher m = Pattern.compile("bytes\\s+(\\d+)-(\\d+|\\*)/(\\d+|\\*)", Pattern.CASE_INSENSITIVE).matcher(contentRange.trim());
        if (!m.find()) return -1L;
        try { return Long.parseLong(m.group(1)); } catch (Exception ignored) { return -1L; }
    }

    private static long parseContentRangeTotal(String contentRange) {
        if (TextUtils.isEmpty(contentRange)) return -1L;
        Matcher m = Pattern.compile("bytes\\s+(?:\\d+-\\d+|\\*)/(\\d+)", Pattern.CASE_INSENSITIVE).matcher(contentRange.trim());
        if (!m.find()) return -1L;
        try { return Long.parseLong(m.group(1)); } catch (Exception ignored) { return -1L; }
    }

    private void startNativeHttpDownload(String url, String referer, String userAgent, String cookie,
                                         String initialCd, String initialName, String initialMime, long initialLen,
                                         String sourceDomain) {
        BrowserDownloadItem item = registerDownloadItem(url, initialName, initialMime, initialLen);
        item.isHttp = true;
        item.acceptsRanges = true;
        item.referer = referer != null ? referer : "";
        item.userAgent = userAgent != null ? userAgent : "";
        item.cookie = cookie != null ? cookie : "";
        item.contentDisposition = initialCd != null ? initialCd : "";
        item.sourceDomain = sourceDomain != null ? sourceDomain : "";
        File partsDir = getBrowserPartsDir();
        String safeId = sanitizeFileName(item.id);
        item.partFile = new File(partsDir, safeId + ".part");
        item.metaFile = new File(partsDir, safeId + ".meta.json");
        String fnLow = (initialName == null ? "" : initialName.toLowerCase(Locale.ROOT));
        item.isAndroidApp = fnLow.endsWith(".apk") || fnLow.endsWith(".xapk")
            || "application/vnd.android.package-archive".equals(initialMime);
        saveBrowserDownloadMeta(item);
        emitBrowserDownloadEvent(item);
        mainHandler.post(() -> Toast.makeText(getContext(), "Téléchargement lancé : " + item.fileName, Toast.LENGTH_SHORT).show());
        updateDownloadNotification(item, false, false);
        runNativeHttpDownload(item);
    }

    private void runNativeHttpDownload(BrowserDownloadItem item) {
        if (item == null || item.cancelled.get()) return;
        if (!item.running.compareAndSet(false, true)) return;
        item.paused.set(false);
        item.status = "downloading";
        item.rangeFallback = false;
        item.notice = "";
        item.error = "";

        browserDownloadExecutor.execute(() -> {
            item.workerThread = Thread.currentThread();
            HttpURLConnection conn = null;
            OutputStream partOs = null;
            DownloadTarget target = null;
            try {
                if (item.cancelled.get()) throw new Exception("CANCELLED");
                if (item.paused.get()) throw new Exception("PAUSED");

                if (item.partFile == null) {
                    File partsDir = getBrowserPartsDir();
                    String safeId = sanitizeFileName(item.id);
                    item.partFile = new File(partsDir, safeId + ".part");
                    item.metaFile = new File(partsDir, safeId + ".meta.json");
                }

                long existingBytes = item.partFile.isFile() ? item.partFile.length() : 0L;
                String ifRange = !TextUtils.isEmpty(item.etag) ? item.etag : item.lastModified;
                boolean retried416 = false;
                int code = -1;
                boolean appendMode = false;

                while (true) {
                    conn = openHttpWithRedirects(item.url, item.referer, item.userAgent, item.cookie, item, existingBytes, ifRange);
                    item.activeConn = conn;
                    if (item.cancelled.get()) throw new Exception("CANCELLED");
                    if (item.paused.get()) throw new Exception("PAUSED");
                    code = conn.getResponseCode();
                    if (code == 416 && existingBytes > 0L && !retried416) {
                        long rangeTotal = parseContentRangeTotal(conn.getHeaderField("Content-Range"));
                        conn.disconnect();
                        if (rangeTotal > 0L && existingBytes == rangeTotal) {
                            item.total = rangeTotal;
                            item.downloaded = existingBytes;
                            code = HttpURLConnection.HTTP_PARTIAL;
                            conn = null;
                            break;
                        }
                        //noinspection ResultOfMethodCallIgnored
                        item.partFile.delete();
                        existingBytes = 0L;
                        retried416 = true;
                        continue;
                    }
                    break;
                }

                if (conn != null) {
                    if (code == HttpURLConnection.HTTP_PARTIAL) {
                        long crStart = parseContentRangeStart(conn.getHeaderField("Content-Range"));
                        long crTotal = parseContentRangeTotal(conn.getHeaderField("Content-Range"));
                        if (existingBytes > 0L && crStart >= 0L && crStart != existingBytes) {
                            // Décalage serveur : redémarrage propre sans corruption
                            appendMode = false;
                            existingBytes = 0L;
                            item.downloaded = 0L;
                            item.pct = 0;
                            item.acceptsRanges = false;
                            item.rangeFallback = true;
                            item.notice = "Reprise non supportée par ce serveur — redémarrage à 0 %";
                        } else {
                            appendMode = existingBytes > 0L;
                            item.downloaded = existingBytes;
                            item.acceptsRanges = true;
                            if (crTotal > 0L) item.total = crTotal;
                        }
                    } else if (code == HttpURLConnection.HTTP_OK) {
                        String acceptRanges = conn.getHeaderField("Accept-Ranges");
                        if ("none".equalsIgnoreCase(acceptRanges != null ? acceptRanges.trim() : "")) {
                            item.acceptsRanges = false;
                        } else {
                            item.acceptsRanges = true;
                        }
                        if (existingBytes > 0L) {
                            // Serveur a renvoyé 200 OK au lieu de 206 : on tronque et redémarre proprement à 0 %
                            item.acceptsRanges = false;
                            item.rangeFallback = true;
                            item.notice = "Reprise non supportée par ce serveur — redémarrage à 0 %";
                            item.downloaded = 0L;
                            item.pct = 0;
                            existingBytes = 0L;
                            appendMode = false;
                        }
                        long contentLen = conn.getContentLengthLong();
                        if (contentLen > 0L) item.total = contentLen;
                    } else {
                        throw new Exception("Erreur HTTP " + code);
                    }

                    String etag = conn.getHeaderField("ETag");
                    String lm = conn.getHeaderField("Last-Modified");
                    if (!TextUtils.isEmpty(etag)) item.etag = etag.trim();
                    if (!TextUtils.isEmpty(lm)) item.lastModified = lm.trim();

                    String finalUrl = conn.getURL() != null ? conn.getURL().toString() : item.url;
                    String cd = conn.getHeaderField("Content-Disposition");
                    if (TextUtils.isEmpty(cd)) cd = item.contentDisposition;
                    String ct = conn.getContentType();
                    String refinedName = guessCleanFileName(finalUrl, cd, !TextUtils.isEmpty(ct) ? ct : item.mimeType);
                    if (!TextUtils.isEmpty(refinedName)) item.fileName = refinedName;
                    item.mimeType = normalizeMimeType(!TextUtils.isEmpty(ct) ? ct : item.mimeType, item.fileName);

                    saveBrowserDownloadMeta(item);
                    emitBrowserDownloadEvent(item);
                    updateDownloadNotification(item, false, false);

                    partOs = new BufferedOutputStream(new FileOutputStream(item.partFile, appendMode), 64 * 1024);
                    long sessionStartBytes = item.downloaded;
                    long startedAt = System.currentTimeMillis();
                    long lastEmit = 0L;
                    byte[] buf = new byte[64 * 1024];
                    try (InputStream is = conn.getInputStream()) {
                        int n;
                        while ((n = is.read(buf)) != -1) {
                            if (item.cancelled.get()) throw new Exception("CANCELLED");
                            if (item.paused.get()) throw new Exception("PAUSED");
                            partOs.write(buf, 0, n);
                            item.downloaded += n;
                            long now = System.currentTimeMillis();
                            if (now - lastEmit >= 250) {
                                lastEmit = now;
                                double elapsed = Math.max(0.001, (now - startedAt) / 1000.0);
                                long delta = Math.max(0L, item.downloaded - sessionStartBytes);
                                item.speedMbps = (delta / (1024.0 * 1024.0)) / elapsed;
                                item.pct = item.total > 0 ? (int) Math.min(99, Math.round((item.downloaded * 100.0) / item.total)) : 0;
                                emitBrowserDownloadEvent(item);
                                updateDownloadNotification(item, false, false);
                            }
                        }
                    }
                    partOs.flush();
                    partOs.close();
                    partOs = null;
                }

                if (item.cancelled.get()) throw new Exception("CANCELLED");
                if (item.paused.get()) throw new Exception("PAUSED");

                target = openDownloadStorageTarget(item.fileName, item.mimeType);
                try (InputStream fis = new FileInputStream(item.partFile)) {
                    byte[] cbuf = new byte[64 * 1024];
                    int m;
                    while ((m = fis.read(cbuf)) != -1) {
                        if (item.cancelled.get()) throw new Exception("CANCELLED");
                        target.stream.write(cbuf, 0, m);
                    }
                }
                target.stream.flush();
                target.stream.close();
                if (item.cancelled.get()) throw new Exception("CANCELLED");
                markDownloadCompleted(item, target);
                target = null;
                deleteBrowserPartFiles(item);
            } catch (Exception exc) {
                if (partOs != null) {
                    try { partOs.flush(); } catch (Exception ignored) {}
                    try { partOs.close(); } catch (Exception ignored) {}
                }
                if (target != null) {
                    cleanupFailedDownloadTarget(target);
                }
                String msg = exc.getMessage() != null ? exc.getMessage() : "Erreur réseau";
                if ("CANCELLED".equals(msg) || item.cancelled.get()) {
                    deleteBrowserPartFiles(item);
                    item.speedMbps = 0.0;
                    item.status = "cancelled";
                    item.error = "Téléchargement annulé.";
                    cancelDownloadNotification(item);
                } else if ("PAUSED".equals(msg) || item.paused.get()) {
                    if (item.partFile != null && item.partFile.isFile()) {
                        item.downloaded = item.partFile.length();
                    }
                    if (item.total > 0L) {
                        item.pct = (int) Math.min(99, Math.round((item.downloaded * 100.0) / item.total));
                    }
                    item.speedMbps = 0.0;
                    item.status = "paused";
                    saveBrowserDownloadMeta(item);
                    updateDownloadNotification(item, false, false);
                } else {
                    item.speedMbps = 0.0;
                    item.status = "failed";
                    item.error = msg;
                    saveBrowserDownloadMeta(item);
                    updateDownloadNotification(item, false, true);
                }
                emitBrowserDownloadEvent(item);
            } finally {
                item.activeConn = null;
                item.workerThread = null;
                item.running.set(false);
                if (conn != null) {
                    try { conn.disconnect(); } catch (Exception ignored) {}
                }
            }
        });
    }

    private void startDataUriDownload(String dataUrl, String fileName, String mimeType) {
        BrowserDownloadItem item = registerDownloadItem(dataUrl, fileName, mimeType, 0L);
        emitBrowserDownloadEvent(item);
        mainHandler.post(() -> Toast.makeText(getContext(), "Téléchargement lancé : " + item.fileName, Toast.LENGTH_SHORT).show());
        browserDownloadExecutor.execute(() -> {
            DownloadTarget target = null;
            try {
                int commaIdx = dataUrl.indexOf(',');
                if (commaIdx < 0) throw new Exception("URI data: invalide.");
                String meta = dataUrl.substring(5, commaIdx);
                String payload = dataUrl.substring(commaIdx + 1);
                boolean isBase64 = meta.toLowerCase(Locale.ROOT).contains(";base64");
                String metaMime = meta.split(";")[0].trim();
                if (!TextUtils.isEmpty(metaMime)) {
                    item.mimeType = normalizeMimeType(metaMime, item.fileName);
                    if (!item.fileName.contains(".")) {
                        String ext = extensionForMime(item.mimeType);
                        if (!TextUtils.isEmpty(ext)) item.fileName = item.fileName + ext;
                    }
                }
                byte[] bytes = isBase64
                    ? Base64.decode(payload, Base64.DEFAULT)
                    : URLDecoder.decode(payload, "UTF-8").getBytes(StandardCharsets.UTF_8);
                item.total = bytes.length;
                target = openDownloadStorageTarget(item.fileName, item.mimeType);
                target.stream.write(bytes);
                target.stream.flush();
                target.stream.close();
                if (item.cancelled.get()) {
                    throw new Exception("CANCELLED");
                }
                item.downloaded = bytes.length;
                markDownloadCompleted(item, target);
                target = null;
            } catch (Exception exc) {
                if (target != null) cleanupFailedDownloadTarget(target);
                if (item.cancelled.get() || "CANCELLED".equals(exc.getMessage())) {
                    item.status = "cancelled";
                    item.error = "Téléchargement annulé.";
                    cancelDownloadNotification(item);
                } else {
                    item.status = "failed";
                    item.error = exc.getMessage() != null ? exc.getMessage() : "Erreur data:";
                    updateDownloadNotification(item, false, true);
                }
                emitBrowserDownloadEvent(item);
            }
        });
    }

    private void startBlobDownload(BrowserTab tab, String blobUrl, String fileName, String mimeType, long totalLen) {
        if (tab == null || tab.webView == null) {
            mainHandler.post(() -> Toast.makeText(getContext(), "Onglet fermé, téléchargement blob annulé.", Toast.LENGTH_SHORT).show());
            return;
        }
        BrowserDownloadItem item = registerDownloadItem(blobUrl, fileName, mimeType, totalLen);
        emitBrowserDownloadEvent(item);
        mainHandler.post(() -> Toast.makeText(getContext(), "Téléchargement lancé : " + item.fileName, Toast.LENGTH_SHORT).show());
        updateDownloadNotification(item, false, false);

        String js = "(async function(){"
            + "var id=" + JSONObject.quote(item.id) + ";"
            + "var u=" + JSONObject.quote(blobUrl) + ";"
            + "var fn=" + JSONObject.quote(item.fileName) + ";"
            + "var mt=" + JSONObject.quote(item.mimeType) + ";"
            + "try{"
            + "var r=await fetch(u);if(!r.ok)throw new Error('HTTP '+r.status);"
            + "var b=await r.blob();var effMime=b.type||mt||'application/octet-stream';"
            + "window.NetDropNative.beginBlobDownload(id,fn,effMime,b.size||0);"
            + "var off=0,chunk=262144;"
            + "while(off<b.size){"
            + "var slice=b.slice(off,off+chunk);"
            + "var dataUrl=await new Promise(function(res,rej){var fr=new FileReader();fr.onload=function(){res(fr.result||'');};fr.onerror=function(){rej(fr.error||new Error('FileReader'));};fr.readAsDataURL(slice);});"
            + "var idx=dataUrl.indexOf(',');var b64=idx>=0?dataUrl.slice(idx+1):'';"
            + "var ok=window.NetDropNative.appendBlobChunk(id,b64);"
            + "if(!ok)return;"
            + "off+=chunk;}"
            + "window.NetDropNative.finishBlobDownload(id);"
            + "}catch(e){try{window.NetDropNative.failBlobDownload(id,String((e&&e.message)||e||'Erreur blob'));}catch(_e){}}"
            + "})();";
        mainHandler.post(() -> {
            if (tab.webView != null) {
                tab.webView.evaluateJavascript(js, null);
            } else {
                handleFailBlobDownload(item.id, "Onglet indisponible.");
            }
        });
    }

    private void handleBeginBlobDownload(String downloadId, String fileName, String mimeType, long totalSize) {
        BrowserDownloadItem item = browserDownloads.get(downloadId);
        if (item == null || item.cancelled.get()) return;
        try {
            if (!TextUtils.isEmpty(fileName)) item.fileName = sanitizeFileName(fileName);
            item.mimeType = normalizeMimeType(mimeType, item.fileName);
            if (!item.fileName.contains(".")) {
                String ext = extensionForMime(item.mimeType);
                if (!TextUtils.isEmpty(ext)) item.fileName = item.fileName + ext;
            }
            if (totalSize > 0) item.total = totalSize;
            DownloadTarget target = openDownloadStorageTarget(item.fileName, item.mimeType);
            activeBlobSessions.put(downloadId, new BlobDownloadSession(item, target));
            emitBrowserDownloadEvent(item);
        } catch (Exception exc) {
            handleFailBlobDownload(downloadId, exc.getMessage());
        }
    }

    private boolean handleAppendBlobChunk(String downloadId, String base64Chunk) {
        BlobDownloadSession session = activeBlobSessions.get(downloadId);
        if (session == null || session.item.cancelled.get()) {
            if (session != null) {
                activeBlobSessions.remove(downloadId);
                cleanupFailedDownloadTarget(session.target);
                session.item.status = "cancelled";
                cancelDownloadNotification(session.item);
                emitBrowserDownloadEvent(session.item);
            }
            return false;
        }
        try {
            if (!TextUtils.isEmpty(base64Chunk)) {
                byte[] data = Base64.decode(base64Chunk, Base64.DEFAULT);
                session.target.stream.write(data);
                session.item.downloaded += data.length;
                long now = System.currentTimeMillis();
                if (now - session.lastEmitMs >= 250) {
                    session.lastEmitMs = now;
                    double elapsed = Math.max(0.001, (now - session.startedAt) / 1000.0);
                    session.item.speedMbps = (session.item.downloaded / (1024.0 * 1024.0)) / elapsed;
                    session.item.pct = session.item.total > 0
                        ? (int) Math.min(99, Math.round((session.item.downloaded * 100.0) / session.item.total))
                        : 0;
                    emitBrowserDownloadEvent(session.item);
                    updateDownloadNotification(session.item, false, false);
                }
            }
            return true;
        } catch (Exception exc) {
            handleFailBlobDownload(downloadId, exc.getMessage());
            return false;
        }
    }

    private void handleFinishBlobDownload(String downloadId) {
        BlobDownloadSession session = activeBlobSessions.remove(downloadId);
        if (session == null) return;
        try {
            if (session.item.cancelled.get()) {
                cleanupFailedDownloadTarget(session.target);
                session.item.status = "cancelled";
                cancelDownloadNotification(session.item);
                emitBrowserDownloadEvent(session.item);
                return;
            }
            session.target.stream.flush();
            session.target.stream.close();
            markDownloadCompleted(session.item, session.target);
        } catch (Exception exc) {
            cleanupFailedDownloadTarget(session.target);
            session.item.status = "failed";
            session.item.error = exc.getMessage() != null ? exc.getMessage() : "Erreur finalisation blob";
            updateDownloadNotification(session.item, false, true);
            emitBrowserDownloadEvent(session.item);
        }
    }

    private void handleFailBlobDownload(String downloadId, String errorMessage) {
        BlobDownloadSession session = activeBlobSessions.remove(downloadId);
        if (session != null) {
            cleanupFailedDownloadTarget(session.target);
        }
        BrowserDownloadItem item = browserDownloads.get(downloadId);
        if (item == null) return;
        if (item.cancelled.get()) {
            item.status = "cancelled";
            cancelDownloadNotification(item);
        } else {
            item.status = "failed";
            item.error = TextUtils.isEmpty(errorMessage) ? "Erreur blob:" : errorMessage;
            updateDownloadNotification(item, false, true);
        }
        emitBrowserDownloadEvent(item);
    }

    private Intent buildOpenFileIntent(String contentUriStr, String savedPath, String mimeType, String fileName) {
        try {
            String effMime = normalizeMimeType(mimeType, !TextUtils.isEmpty(fileName) ? fileName : savedPath);
            Uri uri = null;
            if (!TextUtils.isEmpty(contentUriStr)) {
                uri = Uri.parse(contentUriStr);
            } else if (!TextUtils.isEmpty(savedPath)) {
                File f = new File(savedPath);
                if (f.exists()) {
                    uri = FileProvider.getUriForFile(getContext(), getContext().getPackageName() + ".fileprovider", f);
                }
            }
            if (uri == null) return null;
            Intent intent = new Intent(Intent.ACTION_VIEW);
            intent.setDataAndType(uri, effMime);
            intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
            return intent;
        } catch (Exception ignored) {
            return null;
        }
    }

    private Uri copyUriToOpenCache(String contentUriStr, String fileName) {
        try {
            if (TextUtils.isEmpty(contentUriStr)) return null;
            File cacheDir = new File(getContext().getCacheDir(), "open_cache");
            if (!cacheDir.exists() && !cacheDir.mkdirs()) return null;
            File dest = new File(cacheDir, sanitizeFileName(fileName));
            try (InputStream is = getContext().getContentResolver().openInputStream(Uri.parse(contentUriStr));
                 OutputStream os = new BufferedOutputStream(new FileOutputStream(dest), 64 * 1024)) {
                if (is == null) return null;
                byte[] buf = new byte[64 * 1024];
                int n;
                while ((n = is.read(buf)) != -1) {
                    os.write(buf, 0, n);
                }
                os.flush();
            }
            return FileProvider.getUriForFile(getContext(), getContext().getPackageName() + ".fileprovider", dest);
        } catch (Exception ignored) {
            return null;
        }
    }

    private boolean openDownloadedFileInternal(String contentUriStr, String savedPath, String mimeType, String fileName) {
        return openDownloadedFileInternal(contentUriStr, savedPath, mimeType, fileName, "", false);
    }

    private boolean openDownloadedFileInternal(String contentUriStr, String savedPath, String mimeType, String fileName, String sourceDomain, boolean skipApkConfirm) {
        String effName = !TextUtils.isEmpty(fileName) ? fileName : (savedPath != null ? new File(savedPath).getName() : "fichier");
        String effMime = normalizeMimeType(mimeType, effName);
        String fnLow = effName.toLowerCase(Locale.ROOT);
        boolean isApk = "application/vnd.android.package-archive".equals(effMime)
            || fnLow.endsWith(".apk") || fnLow.endsWith(".xapk");
        if (isApk && !skipApkConfirm) {
            Activity act = getActivity();
            if (act != null) {
                final String domLabel = !TextUtils.isEmpty(sourceDomain) ? sourceDomain : "cette source";
                mainHandler.post(() -> new AlertDialog.Builder(act, android.R.style.Theme_DeviceDefault_Dialog_Alert)
                    .setTitle("Application Android")
                    .setMessage("N'installez ce fichier que si vous faites confiance à " + domLabel + ".")
                    .setNegativeButton("Annuler", null)
                    .setPositiveButton("Installer", (d, w) ->
                        openDownloadedFileInternal(contentUriStr, savedPath, mimeType, fileName, sourceDomain, true)
                    )
                    .show());
                return true;
            }
        }
        if (isApk && Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            try {
                if (!getContext().getPackageManager().canRequestPackageInstalls()) {
                    Intent settingsIntent = new Intent(
                        Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:" + getContext().getPackageName())
                    );
                    settingsIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                    getContext().startActivity(settingsIntent);
                    mainHandler.post(() -> Toast.makeText(getContext(), "Autorisez l'installation depuis NetDrop puis appuyez sur Ouvrir.", Toast.LENGTH_LONG).show());
                    return false;
                }
            } catch (Exception ignored) {
            }
        }
        Intent intent = buildOpenFileIntent(contentUriStr, savedPath, effMime, effName);
        if (intent == null) {
            mainHandler.post(() -> Toast.makeText(getContext(), "Fichier introuvable.", Toast.LENGTH_SHORT).show());
            return false;
        }
        try {
            getContext().startActivity(isApk ? intent : Intent.createChooser(intent, "Ouvrir avec"));
            return true;
        } catch (Exception firstErr) {
            Uri fallbackUri = copyUriToOpenCache(contentUriStr, effName);
            if (fallbackUri != null) {
                try {
                    Intent retry = new Intent(Intent.ACTION_VIEW);
                    retry.setDataAndType(fallbackUri, effMime);
                    retry.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
                    getContext().startActivity(isApk ? retry : Intent.createChooser(retry, "Ouvrir avec"));
                    return true;
                } catch (Exception ignored) {
                }
            }
            mainHandler.post(() -> Toast.makeText(getContext(), "Aucune application disponible pour ouvrir ce fichier.", Toast.LENGTH_LONG).show());
            return false;
        }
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
        if (cancelDownloadReceiver != null) {
            try {
                getContext().unregisterReceiver(cancelDownloadReceiver);
            } catch (Exception ignored) {
            }
            cancelDownloadReceiver = null;
        }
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
        btnShield = makeNavButton("ON", Color.parseColor("#14532d"), Color.parseColor("#dcfce7"), 48);
        btnDownload = makeNavButton("↓", Color.parseColor("#1E293B"), Color.parseColor("#E2E8F0"), 40);
        btnDownload.setEnabled(true);
        btnDownload.setAlpha(1.0f);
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

        // Conteneur multi-onglets persistant + toast discret fin de téléchargement avec bouton Ouvrir
        FrameLayout contentFrame = new FrameLayout(act);
        contentFrame.setLayoutParams(new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1.0f));
        webContainer = new FrameLayout(act);
        webContainer.setLayoutParams(new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        contentFrame.addView(webContainer);

        downloadToastBar = new LinearLayout(act);
        downloadToastBar.setOrientation(LinearLayout.HORIZONTAL);
        downloadToastBar.setGravity(Gravity.CENTER_VERTICAL);
        downloadToastBar.setBackground(roundedBg(Color.parseColor("#0F172A"), Color.parseColor("#10B981"), 12));
        downloadToastBar.setPadding(dp(12), dp(8), dp(8), dp(8));
        FrameLayout.LayoutParams toastLp = new FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM
        );
        toastLp.setMargins(dp(10), 0, dp(10), dp(12));
        downloadToastBar.setLayoutParams(toastLp);
        downloadToastBar.setVisibility(View.GONE);

        downloadToastText = new TextView(act);
        downloadToastText.setTextColor(Color.parseColor("#F1F5F9"));
        downloadToastText.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        downloadToastText.setSingleLine(true);
        downloadToastText.setEllipsize(TextUtils.TruncateAt.MIDDLE);
        downloadToastText.setLayoutParams(new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1.0f));

        downloadToastOpenBtn = new Button(act);
        downloadToastOpenBtn.setText("Ouvrir");
        downloadToastOpenBtn.setAllCaps(false);
        downloadToastOpenBtn.setTextColor(Color.WHITE);
        downloadToastOpenBtn.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        downloadToastOpenBtn.setBackground(roundedBg(Color.parseColor("#10B981"), Color.parseColor("#34D399"), 8));
        downloadToastOpenBtn.setPadding(dp(12), 0, dp(12), 0);
        LinearLayout.LayoutParams openLp = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, dp(32));
        openLp.leftMargin = dp(8);
        downloadToastOpenBtn.setLayoutParams(openLp);
        downloadToastOpenBtn.setOnClickListener(v -> {
            downloadToastBar.setVisibility(View.GONE);
            mainHandler.removeCallbacks(hideDownloadToastTask);
            BrowserDownloadItem done = lastCompletedToastItem;
            if (done != null) {
                openDownloadedFileInternal(done.contentUri, done.savedPath, done.mimeType, done.fileName, done.sourceDomain, false);
            }
        });

        TextView toastClose = new TextView(act);
        toastClose.setText("×");
        toastClose.setTextColor(Color.parseColor("#94A3B8"));
        toastClose.setTextSize(TypedValue.COMPLEX_UNIT_SP, 18);
        toastClose.setPadding(dp(10), 0, dp(4), 0);
        toastClose.setOnClickListener(v -> {
            downloadToastBar.setVisibility(View.GONE);
            mainHandler.removeCallbacks(hideDownloadToastTask);
        });

        downloadToastBar.addView(downloadToastText);
        downloadToastBar.addView(downloadToastOpenBtn);
        downloadToastBar.addView(toastClose);
        contentFrame.addView(downloadToastBar);
        root.addView(contentFrame);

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
        btnShield.setOnClickListener(v -> showShieldSummarySheet(act));
        btnShield.setOnLongClickListener(v -> {
            showShieldSummarySheet(act);
            return true;
        });
        btnDownload.setOnClickListener(v -> {
            unreadCompletedDownloads = 0;
            updateDownloadButtonState(activeTab);
            hideBrowserOverlay();
            notifyListeners("browserOpenDownloads", new JSObject());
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
    public void getShieldSummary(PluginCall call) {
        loadPrefs();
        JSObject res = new JSObject();
        res.put("enabled", adblockEnabled);
        res.put("safeBrowsing", true);
        res.put("adsBlocked", activeTab != null ? activeTab.adsBlocked.get() : 0);
        res.put("trackersBlocked", activeTab != null ? activeTab.trackersBlocked.get() : 0);
        res.put("threatsBlocked", activeTab != null ? activeTab.threatsBlocked.get() : 0);
        String curUrl = activeTab != null ? activeTab.url : "";
        res.put("host", extractHost(curUrl));
        res.put("whitelisted", isWhitelisted(curUrl));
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

    private void pauseBrowserDownloadInternal(String downloadId) {
        BrowserDownloadItem item = !TextUtils.isEmpty(downloadId) ? browserDownloads.get(downloadId) : null;
        if (item == null || !item.isHttp) return;
        if (item.cancelled.get() || "completed".equals(item.status) || "cancelled".equals(item.status) || "failed".equals(item.status)) return;
        boolean newlyPaused = item.paused.compareAndSet(false, true);
        item.speedMbps = 0.0;
        item.status = "paused";
        saveBrowserDownloadMeta(item);
        HttpURLConnection connToClose = item.activeConn;
        item.activeConn = null;
        if (connToClose != null) {
            browserDownloadExecutor.execute(() -> {
                try { connToClose.disconnect(); } catch (Exception ignored) {}
            });
        }
        Thread wt = item.workerThread;
        if (wt != null && wt != Thread.currentThread()) {
            try { wt.interrupt(); } catch (Exception ignored) {}
        }
        if (newlyPaused) {
            updateDownloadNotification(item, false, false);
            emitBrowserDownloadEvent(item);
        }
    }

    private void resumeBrowserDownloadInternal(String downloadId) {
        BrowserDownloadItem item = !TextUtils.isEmpty(downloadId) ? browserDownloads.get(downloadId) : null;
        if (item == null || !item.isHttp) return;
        if (item.cancelled.get() || "completed".equals(item.status) || "cancelled".equals(item.status)) return;
        item.paused.set(false);
        item.status = "downloading";
        item.error = "";
        saveBrowserDownloadMeta(item);
        emitBrowserDownloadEvent(item);
        updateDownloadNotification(item, false, false);
        runNativeHttpDownload(item);
    }

    @PluginMethod
    public void pauseBrowserDownload(PluginCall call) {
        String downloadId = call.getString("downloadId", "");
        pauseBrowserDownloadInternal(downloadId);
        call.resolve(new JSObject().put("ok", true));
    }

    @PluginMethod
    public void resumeBrowserDownload(PluginCall call) {
        String downloadId = call.getString("downloadId", "");
        resumeBrowserDownloadInternal(downloadId);
        call.resolve(new JSObject().put("ok", true));
    }

    private void cancelBrowserDownloadInternal(String downloadId) {
        BrowserDownloadItem item = !TextUtils.isEmpty(downloadId) ? browserDownloads.get(downloadId) : null;
        if (item == null) return;
        if ("completed".equals(item.status) || "failed".equals(item.status)) return;
        boolean newlyCancelled = item.cancelled.compareAndSet(false, true);
        item.paused.set(false);
        item.speedMbps = 0.0;
        item.status = "cancelled";
        item.error = "Téléchargement annulé.";
        cancelDownloadNotification(item);
        BlobDownloadSession bs = activeBlobSessions.remove(downloadId);
        if (bs != null) {
            cleanupFailedDownloadTarget(bs.target);
        }
        HttpURLConnection connToClose = item.activeConn;
        item.activeConn = null;
        if (connToClose != null) {
            browserDownloadExecutor.execute(() -> {
                try { connToClose.disconnect(); } catch (Exception ignored) {}
            });
        }
        Thread wt = item.workerThread;
        if (wt != null && wt != Thread.currentThread()) {
            try { wt.interrupt(); } catch (Exception ignored) {}
        }
        deleteBrowserPartFiles(item);
        if (newlyCancelled) {
            emitBrowserDownloadEvent(item);
        }
    }

    @PluginMethod
    public void cancelBrowserDownload(PluginCall call) {
        String downloadId = call.getString("downloadId", "");
        cancelBrowserDownloadInternal(downloadId);
        JSObject res = new JSObject();
        res.put("ok", true);
        call.resolve(res);
    }

    @PluginMethod
    public void openBrowserDownload(PluginCall call) {
        String downloadId = call.getString("downloadId", "");
        String contentUri = call.getString("contentUri", "");
        String savedPath = call.getString("savedPath", "");
        String mimeType = call.getString("mimeType", "");
        String fileName = call.getString("fileName", "");
        String sourceDomain = call.getString("sourceDomain", "");
        if (!TextUtils.isEmpty(downloadId)) {
            BrowserDownloadItem item = browserDownloads.get(downloadId);
            if (item != null) {
                if (TextUtils.isEmpty(contentUri)) contentUri = item.contentUri;
                if (TextUtils.isEmpty(savedPath)) savedPath = item.savedPath;
                if (TextUtils.isEmpty(mimeType)) mimeType = item.mimeType;
                if (TextUtils.isEmpty(fileName)) fileName = item.fileName;
                if (TextUtils.isEmpty(sourceDomain)) sourceDomain = item.sourceDomain;
            }
        }
        boolean opened = openDownloadedFileInternal(contentUri, savedPath, mimeType, fileName, sourceDomain, false);
        JSObject res = new JSObject();
        res.put("ok", opened);
        call.resolve(res);
    }

    @PluginMethod
    public void getBrowserDownloads(PluginCall call) {
        JSArray out = new JSArray();
        synchronized (browserDownloadOrder) {
            for (String id : browserDownloadOrder) {
                BrowserDownloadItem item = browserDownloads.get(id);
                if (item != null) {
                    out.put(toDownloadJsObject(item));
                }
            }
        }
        JSObject res = new JSObject();
        res.put("items", out);
        call.resolve(res);
    }
}
