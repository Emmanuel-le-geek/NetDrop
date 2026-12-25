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

import com.getcapacitor.JSArray;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

import org.json.JSONArray;
import org.json.JSONObject;

import java.net.URLEncoder;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.regex.Pattern;

/**
 * Plugin Capacitor natif : navigateur web intégré NetDrop pour Android.
 *
 * - WebView native persistante (historique SharedPreferences + CookieManager avec flush).
 * - Interception des flux vidéo via shouldInterceptRequest (.m3u8 master priorisé, .mpd, .mp4, .webm)
 *   + détection JS <video> et bouton flottant unique « ⬇ Télécharger ».
 * - Barre de navigation compacte (Précédent, Suivant, Actualiser, Accueil, URL/recherche, Télécharger, Fermer)
 *   sans débordement horizontal.
 */
@CapacitorPlugin(name = "NetDropBrowser")
public class NetDropBrowserPlugin extends Plugin {
    private static final String PREFS_NAME = "netdrop_browser_prefs";
    private static final String KEY_HISTORY = "history_json";
    private static final int MAX_HISTORY = 40;

    private static final Pattern MEDIA_URL_RE = Pattern.compile(
        "(?:\\.m3u8(?:\\?|$|#)|\\.mpd(?:\\?|$|#)|/master\\.m3u8|/index[^/?#]*\\.m3u8|/playlist\\.m3u8|\\.(?:mp4|webm|mov)(?:\\?|$|#))",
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

    private static final String INJECT_JS =
        "(function(){"
        + "if(window.__ndMobBrowserInstalled)return;window.__ndMobBrowserInstalled=true;"
        + "var BID='netdrop-mob-float-btn',dismissed=false,lastHref=location.href;"
        + "var MRE=/(?:\\.m3u8(?:\\?|$|#)|\\.mpd(?:\\?|$|#)|\\/master\\.m3u8|\\/index[^/?#]*\\.m3u8|\\.(?:mp4|webm|mov)(?:\\?|$|#))/i;"
        + "var IRE=/(?:\\.ts(?:\\?|$|#)|\\.m4s(?:\\?|$|#)|\\/init\\.mp4|googlevideo\\.com\\/videoplayback|doubleclick\\.net|googlesyndication|\\/ads\\/)/i;"
        + "function rep(u,m){try{if(!u||typeof u!=='string'||!/^https?:\\/\\//i.test(u)||IRE.test(u)||!MRE.test(u))return;"
        + "if(window.NetDropNative&&NetDropNative.reportStream)NetDropNative.reportStream(u,document.title||'',location.href,!!m);}catch(e){}}"
        + "try{var of=window.fetch;if(of){window.fetch=function(inp){var u=typeof inp==='string'?inp:(inp&&inp.url||'');if(u)rep(u,false);"
        + "var p=of.apply(this,arguments);if(u&&/\\.m3u8(?:[?#]|$)/i.test(u)){p.then(function(r){try{r.clone().text().then(function(t){if(/#EXT-X-STREAM-INF/i.test(t))rep(u,true);}).catch(function(){});}catch(e){}}).catch(function(){});}return p;};}}catch(e){}"
        + "try{var oo=XMLHttpRequest.prototype.open,os=XMLHttpRequest.prototype.send;"
        + "XMLHttpRequest.prototype.open=function(m,u){this.__ndU=typeof u==='string'?u:'';if(this.__ndU)rep(this.__ndU,false);return oo.apply(this,arguments);};"
        + "XMLHttpRequest.prototype.send=function(){var s=this;if(s.__ndU&&/\\.m3u8(?:[?#]|$)/i.test(s.__ndU)){s.addEventListener('load',function(){try{if((s.responseType===''||s.responseType==='text')&&/#EXT-X-STREAM-INF/i.test(s.responseText||''))rep(s.__ndU,true);}catch(e){}});}return os.apply(this,arguments);};}catch(e){}"
        + "function isVidHost(){var h=(location.hostname||'').replace(/^www\\./i,'').toLowerCase();return /(?:youtube\\.com|youtu\\.be|tiktok\\.com|facebook\\.com|fb\\.watch|instagram\\.com|vimeo\\.com|twitter\\.com|x\\.com|twitch\\.tv|dailymotion\\.com)$/.test(h);}"
        + "function findVid(){var vs=document.querySelectorAll('video'),best=null,ba=0;for(var i=0;i<vs.length;i++){var v=vs[i],sc=v.currentSrc||v.src||'';if(sc&&/^https?:\\/\\//i.test(sc))rep(sc,false);var r=v.getBoundingClientRect();if(r.width>=160&&r.height>=90){var a=r.width*r.height;if(a>ba){ba=a;best=v;}}}return best;}"
        + "function rm(){var ns=document.querySelectorAll('#'+BID);for(var i=0;i<ns.length;i++)ns[i].remove();}"
        + "function ensure(){if(location.href!==lastHref){lastHref=location.href;dismissed=false;}if(dismissed){rm();return;}"
        + "var v=findVid(),yt=/(?:youtube\\.com\\/watch|youtube\\.com\\/shorts|youtu\\.be\\/)/i.test(location.href);"
        + "if(!v&&!(yt&&isVidHost())){rm();return;}"
        + "var ex=document.querySelectorAll('#'+BID);if(ex.length>1){for(var k=1;k<ex.length;k++)ex[k].remove();}"
        + "var root=document.getElementById(BID);if(!root){root=document.createElement('div');root.id=BID;"
        + "root.style.cssText='position:fixed;right:12px;bottom:18px;z-index:2147483647;display:inline-flex;align-items:center;gap:6px;padding:9px 12px;border-radius:999px;background:rgba(15,23,42,0.95);border:1.5px solid #22c55e;box-shadow:0 8px 24px rgba(0,0,0,0.5);color:#f8fafc;font:700 13px sans-serif;';"
        + "var a=document.createElement('span');a.textContent='⬇ Télécharger';a.onclick=function(ev){ev.preventDefault();ev.stopPropagation();"
        + "var ds=(v&&(v.currentSrc||v.src)&&/^https?:\\/\\//i.test(v.currentSrc||v.src))?(v.currentSrc||v.src):'';"
        + "if(window.NetDropNative&&NetDropNative.requestDownload)NetDropNative.requestDownload(ds||location.href,document.title||'',location.href);};"
        + "var x=document.createElement('span');x.textContent='×';x.style.cssText='padding:0 4px;color:#94a3b8;font-size:17px;';x.onclick=function(ev){ev.preventDefault();ev.stopPropagation();dismissed=true;rm();};"
        + "root.appendChild(a);root.appendChild(x);(document.body||document.documentElement).appendChild(root);}}"
        + "setInterval(ensure,1300);try{new MutationObserver(ensure).observe(document.documentElement,{childList:true,subtree:true});}catch(e){}setTimeout(ensure,450);"
        + "})();";

    private static final class StreamEntry {
        final String url;
        final String kind;
        final boolean isMaster;
        final int score;
        final String referer;
        final String userAgent;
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

    private Dialog browserDialog;
    private WebView webView;
    private EditText urlEdit;
    private TextView streamBadge;
    private ProgressBar loadProgress;
    private volatile String currentPageUrl = "https://www.google.com";
    private volatile String currentPageTitle = "";
    private volatile String defaultUserAgent = "";
    private final ConcurrentHashMap<String, StreamEntry> detectedStreams = new ConcurrentHashMap<>();

    private int dp(int value) {
        return Math.round(TypedValue.applyDimension(
            TypedValue.COMPLEX_UNIT_DIP,
            value,
            getContext().getResources().getDisplayMetrics()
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
        if (url == null || url.isEmpty()) {
            return false;
        }
        try {
            String host = Uri.parse(url).getHost();
            if (host == null) {
                return false;
            }
            host = host.toLowerCase(Locale.ROOT);
            if (host.startsWith("www.")) {
                host = host.substring(4);
            }
            return VIDEO_HOST_RE.matcher(host).find();
        } catch (Exception e) {
            return false;
        }
    }

    private static String detectKind(String url) {
        String low = url == null ? "" : url.toLowerCase(Locale.ROOT);
        if (low.contains(".m3u8")) {
            return "hls";
        }
        if (low.contains(".mpd")) {
            return "dash";
        }
        if (low.contains(".mp4") || low.contains(".webm") || low.contains(".mov")) {
            return "direct";
        }
        return "";
    }

    private static int scoreStream(String url, String kind, boolean isMaster) {
        String low = url == null ? "" : url.toLowerCase(Locale.ROOT);
        if ("hls".equals(kind)) {
            if (isMaster || MASTER_RE.matcher(low).find()) {
                return 110;
            }
            if (low.contains("/index") || low.contains("chunklist")) {
                return 100;
            }
            return 90;
        }
        if ("dash".equals(kind)) {
            return 85;
        }
        if ("direct".equals(kind)) {
            return 70;
        }
        return 0;
    }

    private void recordStream(String url, String referer, String userAgent, boolean isMaster) {
        if (url == null || url.trim().isEmpty()) {
            return;
        }
        String clean = url.trim();
        if (!clean.regionMatches(true, 0, "http://", 0, 7) && !clean.regionMatches(true, 0, "https://", 0, 8)) {
            return;
        }
        if (IGNORE_RE.matcher(clean).find() || !MEDIA_URL_RE.matcher(clean).find()) {
            return;
        }
        String kind = detectKind(clean);
        if (kind.isEmpty()) {
            return;
        }
        StreamEntry prev = detectedStreams.get(clean);
        boolean effMaster = isMaster || (prev != null && prev.isMaster) || ("hls".equals(kind) && MASTER_RE.matcher(clean).find());
        int score = Math.max(prev != null ? prev.score : 0, scoreStream(clean, kind, effMaster));
        String effRef = !TextUtils.isEmpty(referer) ? referer : (prev != null && !TextUtils.isEmpty(prev.referer) ? prev.referer : currentPageUrl);
        String effUa = !TextUtils.isEmpty(userAgent) ? userAgent : (prev != null && !TextUtils.isEmpty(prev.userAgent) ? prev.userAgent : defaultUserAgent);
        detectedStreams.put(clean, new StreamEntry(clean, kind, effMaster, score, effRef, effUa, System.currentTimeMillis()));

        Activity act = getActivity();
        if (act != null && streamBadge != null) {
            final String badgeText = effMaster ? "● Master HLS" : ("● " + kind.toUpperCase(Locale.ROOT));
            act.runOnUiThread(() -> {
                if (streamBadge != null) {
                    streamBadge.setText(badgeText);
                    streamBadge.setVisibility(View.VISIBLE);
                }
            });
        }
    }

    private StreamEntry getBestStream() {
        StreamEntry best = null;
        for (StreamEntry e : detectedStreams.values()) {
            if (best == null || e.score > best.score || (e.score == best.score && e.timestamp > best.timestamp)) {
                best = e;
            }
        }
        return best;
    }

    private StreamEntry getBestMasterHls() {
        StreamEntry master = null;
        for (StreamEntry e : detectedStreams.values()) {
            if (!"hls".equals(e.kind)) {
                continue;
            }
            if (e.isMaster || MASTER_RE.matcher(e.url).find()) {
                if (master == null || e.timestamp >= master.timestamp) {
                    master = e;
                }
            }
        }
        return master;
    }

    private void saveHistoryEntry(String url, String title) {
        if (url == null || url.trim().isEmpty()) {
            return;
        }
        String cleanUrl = url.trim();
        if (!cleanUrl.startsWith("http://") && !cleanUrl.startsWith("https://")) {
            return;
        }
        String cleanTitle = title == null || title.trim().isEmpty() ? cleanUrl : title.trim();
        try {
            SharedPreferences prefs = getContext().getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);
            String raw = prefs.getString(KEY_HISTORY, "[]");
            JSONArray oldArr = new JSONArray(raw);
            JSONArray newArr = new JSONArray();
            JSONObject entry = new JSONObject();
            entry.put("url", cleanUrl);
            entry.put("title", cleanTitle);
            entry.put("ts", System.currentTimeMillis());
            newArr.put(entry);
            for (int i = 0; i < oldArr.length() && newArr.length() < MAX_HISTORY; i++) {
                JSONObject o = oldArr.optJSONObject(i);
                if (o == null) {
                    continue;
                }
                if (cleanUrl.equals(o.optString("url"))) {
                    continue;
                }
                newArr.put(o);
            }
            prefs.edit().putString(KEY_HISTORY, newArr.toString()).apply();
        } catch (Exception ignored) {
        }
    }

    private void emitDownload(String explicitUrl, String explicitTitle, String explicitPageUrl) {
        String pageUrl = !TextUtils.isEmpty(explicitPageUrl) ? explicitPageUrl : currentPageUrl;
        String title = !TextUtils.isEmpty(explicitTitle) ? explicitTitle : currentPageTitle;
        boolean knownPlatform = isKnownVideoHost(pageUrl) || isKnownVideoHost(explicitUrl);
        StreamEntry best = knownPlatform ? null : getBestStream();
        StreamEntry master = knownPlatform ? null : getBestMasterHls();

        String targetUrl;
        String masterUrl = "";
        String mediaUrl = "";
        String referer = pageUrl;
        String ua = defaultUserAgent;
        if (best != null) {
            StreamEntry primary = master != null ? master : best;
            targetUrl = primary.url;
            masterUrl = master != null ? master.url : "";
            mediaUrl = best.url;
            if (!TextUtils.isEmpty(primary.referer)) {
                referer = primary.referer;
            }
            if (!TextUtils.isEmpty(primary.userAgent)) {
                ua = primary.userAgent;
            }
        } else {
            targetUrl = !TextUtils.isEmpty(explicitUrl) ? explicitUrl : pageUrl;
        }

        String cookie = "";
        try {
            CookieManager cm = CookieManager.getInstance();
            cm.flush();
            String c1 = cm.getCookie(targetUrl);
            String c2 = cm.getCookie(pageUrl);
            cookie = !TextUtils.isEmpty(c1) ? c1 : (c2 != null ? c2 : "");
        } catch (Exception ignored) {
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
        if (act != null) {
            act.runOnUiThread(this::closeDialogInternal);
        }
    }

    private void closeDialogInternal() {
        try {
            CookieManager.getInstance().flush();
        } catch (Exception ignored) {
        }
        if (browserDialog != null && browserDialog.isShowing()) {
            try {
                browserDialog.dismiss();
            } catch (Exception ignored) {
            }
        }
    }

    private Button makeNavButton(String text, int bgColor, int textColor, int widthDp) {
        Button b = new Button(getContext());
        b.setText(text);
        b.setAllCaps(false);
        b.setTextColor(textColor);
        b.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        b.setBackground(roundedBg(bgColor, Color.parseColor("#263653"), 8));
        b.setPadding(dp(4), 0, dp(4), 0);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(dp(widthDp), dp(36));
        lp.rightMargin = dp(4);
        b.setLayoutParams(lp);
        return b;
    }

    @SuppressLint({"SetJavaScriptEnabled", "AddJavascriptInterface"})
    private void buildAndShowDialog(String startUrl) {
        Activity act = getActivity();
        if (act == null || act.isFinishing()) {
            return;
        }
        if (browserDialog != null && browserDialog.isShowing()) {
            String norm = normalizeInput(startUrl);
            detectedStreams.clear();
            currentPageUrl = norm;
            if (urlEdit != null) {
                urlEdit.setText(norm);
            }
            if (streamBadge != null) {
                streamBadge.setVisibility(View.GONE);
            }
            if (webView != null) {
                webView.loadUrl(norm);
            }
            return;
        }

        browserDialog = new Dialog(act, android.R.style.Theme_Black_NoTitleBar_Fullscreen);
        browserDialog.requestWindowFeature(Window.FEATURE_NO_TITLE);
        Window win = browserDialog.getWindow();
        if (win != null) {
            win.setLayout(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT);
            win.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE);
            win.setStatusBarColor(Color.parseColor("#0b1220"));
            win.setNavigationBarColor(Color.parseColor("#0b1220"));
        }

        LinearLayout root = new LinearLayout(act);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(Color.parseColor("#0b1220"));
        root.setLayoutParams(new ViewGroup.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.MATCH_PARENT
        ));

        // Barre d'outils supérieure (compacte, zéro débordement horizontal)
        LinearLayout toolbar = new LinearLayout(act);
        toolbar.setOrientation(LinearLayout.HORIZONTAL);
        toolbar.setGravity(Gravity.CENTER_VERTICAL);
        toolbar.setBackgroundColor(Color.parseColor("#111a2e"));
        toolbar.setPadding(dp(6), dp(6), dp(6), dp(6));

        Button btnBack = makeNavButton("←", Color.parseColor("#1c2b45"), Color.parseColor("#f8fafc"), 34);
        Button btnFwd = makeNavButton("→", Color.parseColor("#1c2b45"), Color.parseColor("#f8fafc"), 34);
        Button btnReload = makeNavButton("⟳", Color.parseColor("#1c2b45"), Color.parseColor("#f8fafc"), 34);
        Button btnHome = makeNavButton("⌂", Color.parseColor("#1c2b45"), Color.parseColor("#f8fafc"), 34);

        urlEdit = new EditText(act);
        urlEdit.setSingleLine(true);
        urlEdit.setImeOptions(EditorInfo.IME_ACTION_GO);
        urlEdit.setHint("URL ou recherche…");
        urlEdit.setHintTextColor(Color.parseColor("#64748b"));
        urlEdit.setTextColor(Color.parseColor("#f8fafc"));
        urlEdit.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        urlEdit.setBackground(roundedBg(Color.parseColor("#0b1220"), Color.parseColor("#263653"), 8));
        urlEdit.setPadding(dp(8), 0, dp(8), 0);
        LinearLayout.LayoutParams editLp = new LinearLayout.LayoutParams(0, dp(36), 1.0f);
        editLp.rightMargin = dp(4);
        urlEdit.setLayoutParams(editLp);

        Button btnDownload = makeNavButton("⬇", Color.parseColor("#22c55e"), Color.parseColor("#052e16"), 38);
        Button btnClose = makeNavButton("✕", Color.parseColor("#7f1d1d"), Color.parseColor("#f8fafc"), 34);
        ((LinearLayout.LayoutParams) btnClose.getLayoutParams()).rightMargin = 0;

        toolbar.addView(btnBack);
        toolbar.addView(btnFwd);
        toolbar.addView(btnReload);
        toolbar.addView(btnHome);
        toolbar.addView(urlEdit);
        toolbar.addView(btnDownload);
        toolbar.addView(btnClose);
        root.addView(toolbar);

        // Barre de raccourcis rapides + badge flux détecté
        HorizontalScrollView scScroll = new HorizontalScrollView(act);
        scScroll.setHorizontalScrollBarEnabled(false);
        scScroll.setBackgroundColor(Color.parseColor("#111a2e"));
        LinearLayout scRow = new LinearLayout(act);
        scRow.setOrientation(LinearLayout.HORIZONTAL);
        scRow.setGravity(Gravity.CENTER_VERTICAL);
        scRow.setPadding(dp(8), 0, dp(8), dp(6));

        String[][] shortcuts = new String[][]{
            {"▶ YouTube", "https://www.youtube.com"},
            {"f Facebook", "https://www.facebook.com"},
            {"♪ TikTok", "https://www.tiktok.com"},
            {"G Google", "https://www.google.com"}
        };
        for (String[] sc : shortcuts) {
            TextView chip = new TextView(act);
            chip.setText(sc[0]);
            chip.setTextColor(Color.parseColor("#f8fafc"));
            chip.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
            chip.setBackground(roundedBg(Color.parseColor("#162238"), Color.parseColor("#263653"), 14));
            chip.setPadding(dp(10), dp(4), dp(10), dp(4));
            LinearLayout.LayoutParams clp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
            );
            clp.rightMargin = dp(6);
            chip.setLayoutParams(clp);
            final String target = sc[1];
            chip.setOnClickListener(v -> {
                detectedStreams.clear();
                if (streamBadge != null) {
                    streamBadge.setVisibility(View.GONE);
                }
                if (webView != null) {
                    webView.loadUrl(target);
                }
            });
            scRow.addView(chip);
        }

        streamBadge = new TextView(act);
        streamBadge.setTextColor(Color.parseColor("#22c55e"));
        streamBadge.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        streamBadge.setPadding(dp(8), dp(4), dp(8), dp(4));
        streamBadge.setVisibility(View.GONE);
        scRow.addView(streamBadge);
        scScroll.addView(scRow);
        root.addView(scScroll);

        // Barre de progression fine
        loadProgress = new ProgressBar(act, null, android.R.attr.progressBarStyleHorizontal);
        loadProgress.setMax(100);
        loadProgress.setLayoutParams(new LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            dp(3)
        ));
        root.addView(loadProgress);

        // WebView native persistante
        FrameLayout webWrap = new FrameLayout(act);
        webWrap.setLayoutParams(new LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            0,
            1.0f
        ));
        webView = new WebView(act);
        WebSettings ws = webView.getSettings();
        ws.setJavaScriptEnabled(true);
        ws.setDomStorageEnabled(true);
        ws.setDatabaseEnabled(true);
        ws.setMediaPlaybackRequiresUserGesture(false);
        ws.setLoadWithOverviewMode(true);
        ws.setUseWideViewPort(true);
        ws.setSupportZoom(true);
        ws.setBuiltInZoomControls(true);
        ws.setDisplayZoomControls(false);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
            ws.setMixedContentMode(WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE);
        }
        defaultUserAgent = ws.getUserAgentString();

        CookieManager cm = CookieManager.getInstance();
        cm.setAcceptCookie(true);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
            cm.setAcceptThirdPartyCookies(webView, true);
        }

        webView.addJavascriptInterface(new Object() {
            @JavascriptInterface
            public void reportStream(String url, String title, String pageUrl, boolean isMaster) {
                if (!TextUtils.isEmpty(title)) {
                    currentPageTitle = title.trim();
                }
                recordStream(url, pageUrl, defaultUserAgent, isMaster);
            }

            @JavascriptInterface
            public void requestDownload(String url, String title, String pageUrl) {
                emitDownload(url, title, pageUrl);
            }
        }, "NetDropNative");

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onProgressChanged(WebView view, int newProgress) {
                if (loadProgress != null) {
                    loadProgress.setProgress(newProgress);
                    loadProgress.setVisibility(newProgress >= 100 ? View.GONE : View.VISIBLE);
                }
            }

            @Override
            public void onReceivedTitle(WebView view, String title) {
                if (!TextUtils.isEmpty(title)) {
                    currentPageTitle = title.trim();
                    saveHistoryEntry(currentPageUrl, currentPageTitle);
                }
            }
        });

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
                try {
                    if (request != null && request.getUrl() != null) {
                        String u = request.getUrl().toString();
                        Map<String, String> hdrs = request.getRequestHeaders();
                        String ref = "";
                        String ua = defaultUserAgent;
                        if (hdrs != null) {
                            for (Map.Entry<String, String> e : hdrs.entrySet()) {
                                String k = e.getKey() == null ? "" : e.getKey().toLowerCase(Locale.ROOT);
                                if ("referer".equals(k)) {
                                    ref = e.getValue();
                                } else if ("user-agent".equals(k) && !TextUtils.isEmpty(e.getValue())) {
                                    ua = e.getValue();
                                }
                            }
                        }
                        recordStream(u, ref, ua, false);
                    }
                } catch (Exception ignored) {
                }
                return super.shouldInterceptRequest(view, request);
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                super.onPageFinished(view, url);
                if (!TextUtils.isEmpty(url) && !url.equals(currentPageUrl)) {
                    detectedStreams.clear();
                    if (streamBadge != null) {
                        streamBadge.setVisibility(View.GONE);
                    }
                }
                currentPageUrl = url == null ? "" : url;
                if (urlEdit != null && !TextUtils.isEmpty(currentPageUrl)) {
                    urlEdit.setText(currentPageUrl);
                }
                String t = view.getTitle();
                if (!TextUtils.isEmpty(t)) {
                    currentPageTitle = t.trim();
                }
                saveHistoryEntry(currentPageUrl, currentPageTitle);
                try {
                    CookieManager.getInstance().flush();
                } catch (Exception ignored) {
                }
                view.evaluateJavascript(INJECT_JS, null);
            }
        });

        webWrap.addView(webView, new FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.MATCH_PARENT
        ));
        root.addView(webWrap);

        // Actions barre d'outils
        btnBack.setOnClickListener(v -> {
            if (webView != null && webView.canGoBack()) {
                webView.goBack();
            }
        });
        btnFwd.setOnClickListener(v -> {
            if (webView != null && webView.canGoForward()) {
                webView.goForward();
            }
        });
        btnReload.setOnClickListener(v -> {
            if (webView != null) {
                webView.reload();
            }
        });
        btnHome.setOnClickListener(v -> {
            detectedStreams.clear();
            if (streamBadge != null) {
                streamBadge.setVisibility(View.GONE);
            }
            if (webView != null) {
                webView.loadUrl("https://www.google.com");
            }
        });
        btnDownload.setOnClickListener(v -> emitDownload(currentPageUrl, currentPageTitle, currentPageUrl));
        btnClose.setOnClickListener(v -> closeDialogInternal());

        urlEdit.setOnEditorActionListener((v, actionId, event) -> {
            if (actionId == EditorInfo.IME_ACTION_GO || actionId == EditorInfo.IME_ACTION_SEARCH
                || (event != null && event.getKeyCode() == KeyEvent.KEYCODE_ENTER)) {
                String target = normalizeInput(urlEdit.getText().toString());
                detectedStreams.clear();
                if (streamBadge != null) {
                    streamBadge.setVisibility(View.GONE);
                }
                if (webView != null) {
                    webView.loadUrl(target);
                }
                return true;
            }
            return false;
        });

        browserDialog.setOnKeyListener((d, keyCode, event) -> {
            if (keyCode == KeyEvent.KEYCODE_BACK && event.getAction() == KeyEvent.ACTION_UP) {
                if (webView != null && webView.canGoBack()) {
                    webView.goBack();
                    return true;
                }
                closeDialogInternal();
                return true;
            }
            return false;
        });

        browserDialog.setContentView(root);
        browserDialog.show();

        String normStart = normalizeInput(startUrl);
        detectedStreams.clear();
        currentPageUrl = normStart;
        urlEdit.setText(normStart);
        webView.loadUrl(normStart);
    }

    @PluginMethod
    public void open(PluginCall call) {
        String url = call.getString("url", "https://www.google.com");
        Activity act = getActivity();
        if (act == null) {
            call.reject("Activité Android indisponible.");
            return;
        }
        act.runOnUiThread(() -> {
            buildAndShowDialog(url);
            JSObject res = new JSObject();
            res.put("ok", true);
            call.resolve(res);
        });
    }

    @PluginMethod
    public void close(PluginCall call) {
        Activity act = getActivity();
        if (act != null) {
            act.runOnUiThread(this::closeDialogInternal);
        }
        JSObject res = new JSObject();
        res.put("ok", true);
        call.resolve(res);
    }

    @PluginMethod
    public void getHistory(PluginCall call) {
        JSArray out = new JSArray();
        try {
            SharedPreferences prefs = getContext().getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);
            JSONArray arr = new JSONArray(prefs.getString(KEY_HISTORY, "[]"));
            for (int i = 0; i < arr.length(); i++) {
                JSONObject o = arr.optJSONObject(i);
                if (o == null) {
                    continue;
                }
                JSObject item = new JSObject();
                item.put("url", o.optString("url"));
                item.put("title", o.optString("title"));
                item.put("ts", o.optLong("ts"));
                out.put(item);
            }
        } catch (Exception ignored) {
        }
        JSObject res = new JSObject();
        res.put("items", out);
        call.resolve(res);
    }

    @PluginMethod
    public void clearHistory(PluginCall call) {
        SharedPreferences prefs = getContext().getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);
        prefs.edit().remove(KEY_HISTORY).apply();
        JSObject res = new JSObject();
        res.put("ok", true);
        call.resolve(res);
    }
}
