package com.netdrop.app;

import android.content.Context;
import android.text.TextUtils;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.BufferedOutputStream;
import java.io.BufferedReader;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.zip.GZIPInputStream;
import java.util.zip.GZIPOutputStream;

/**
 * Moteur de filtrage officiel partagé pour Android WebView (EasyList, EasyPrivacy, Liste FR, uBlock filters & Quick fixes).
 *
 * - Charge instantanément le snapshot compressé embarqué (`assets/filter_lists_snapshot.json.gz`) ou le cache local (`filesDir`).
 * - Index rapide en mémoire (`HashSet<String>` domaines O(labels) + règles de chemin + CSS cosmétique sûr).
 * - Cache strict 7 jours : ne rafraîchit jamais à chaque ouverture d'app ni de page.
 * - Protection absolue des flux vidéo légitimes (.m3u8, .mpd, .ts, .m4s, .mp4, .webm, .mov, .m4a, .aac).
 */
public final class NetDropFilterEngine {
    private static final String SNAPSHOT_FILE = "filter_lists_snapshot.json.gz";
    private static final long REFRESH_INTERVAL_MS = 7L * 24L * 3600L * 1000L;

    private static final String[] FILTER_URLS = new String[]{
        "https://easylist.to/easylist/easylist.txt",
        "https://easylist.to/easylist/easyprivacy.txt",
        "https://raw.githubusercontent.com/easylist/listefr/master/liste_fr.txt",
        "https://raw.githubusercontent.com/uBlockOrigin/uAssets/master/filters/filters.txt",
        "https://raw.githubusercontent.com/uBlockOrigin/uAssets/master/filters/quick-fixes.txt"
    };

    private static final Pattern LEGIT_VIDEO_RE = Pattern.compile(
        "\\.(?:m3u8|mpd|ts|m4s|mp4|webm|mov|m4a|aac)(?:[?#]|$)",
        Pattern.CASE_INSENSITIVE
    );
    private static final Pattern PROTECTED_TOKEN_RE = Pattern.compile(
        "(?:m3u8|mpd|mp4|webm|hls|dash|video|stream|player|control|netdrop|youtube|googlevideo)",
        Pattern.CASE_INSENSITIVE
    );
    private static final Pattern DOMAIN_RULE_RE = Pattern.compile(
        "^(@@)?\\|\\|([a-z0-9][a-z0-9.-]*\\.[a-z]{2,})\\^?(?:\\$([a-z0-9,=~\\-|]+))?$",
        Pattern.CASE_INSENSITIVE
    );
    private static final Pattern SAFE_COSMETIC_RE = Pattern.compile("^([.#][a-zA-Z_][a-zA-Z0-9_-]{2,48})$");
    private static final Pattern FORBIDDEN_COSMETIC_RE = Pattern.compile(
        "(?:video|audio|iframe|html|body|player|control|vjs|plyr|jw-|ytp-|netdrop|modal|dialog|nav|header|footer|btn|button|input|form)",
        Pattern.CASE_INSENSITIVE
    );

    private static volatile NetDropFilterEngine instance;

    private final Context appContext;
    private final ExecutorService executor = Executors.newSingleThreadExecutor();
    private volatile Set<String> blockedDomains = Collections.emptySet();
    private volatile Set<String> exceptionDomains = Collections.emptySet();
    private volatile String[] blockedPathTokens = new String[0];
    private volatile String cosmeticCss = "";
    private volatile long snapshotTimestampMs = 0L;
    private volatile String snapshotVersion = "baseline";
    private volatile boolean refreshRunning = false;

    private NetDropFilterEngine(Context ctx) {
        this.appContext = ctx.getApplicationContext();
        executor.execute(this::loadInitialAndMaybeRefresh);
    }

    public static NetDropFilterEngine getInstance(Context ctx) {
        if (instance == null) {
            synchronized (NetDropFilterEngine.class) {
                if (instance == null) {
                    instance = new NetDropFilterEngine(ctx);
                }
            }
        }
        return instance;
    }

    public int getDomainCount() {
        return blockedDomains.size();
    }

    public String getSnapshotVersion() {
        return snapshotVersion;
    }

    public String getCosmeticCss() {
        return cosmeticCss;
    }

    private File getCacheFile() {
        return new File(appContext.getFilesDir(), SNAPSHOT_FILE);
    }

    private void loadInitialAndMaybeRefresh() {
        JSONObject cached = readGzipJson(getCacheFile());
        JSONObject bundled = readBundledAsset();
        JSONObject chosen = null;
        if (cached != null && bundled != null) {
            chosen = cached.optLong("timestamp", 0L) >= bundled.optLong("timestamp", 0L) ? cached : bundled;
        } else if (cached != null) {
            chosen = cached;
        } else if (bundled != null) {
            chosen = bundled;
        }
        if (chosen != null) {
            applySnapshot(chosen);
        }
        maybeRefreshIfStale();
    }

    private JSONObject readBundledAsset() {
        try (InputStream is = appContext.getAssets().open(SNAPSHOT_FILE)) {
            return readGzipStream(is);
        } catch (Exception ignored) {
            return null;
        }
    }

    private static JSONObject readGzipJson(File file) {
        if (file == null || !file.isFile() || file.length() <= 0) return null;
        try (InputStream is = new BufferedInputStream(new FileInputStream(file))) {
            return readGzipStream(is);
        } catch (Exception ignored) {
            return null;
        }
    }

    private static JSONObject readGzipStream(InputStream raw) {
        try (GZIPInputStream gis = new GZIPInputStream(raw);
             ByteArrayOutputStream out = new ByteArrayOutputStream()) {
            byte[] buf = new byte[16384];
            int n;
            while ((n = gis.read(buf)) >= 0) {
                out.write(buf, 0, n);
            }
            return new JSONObject(new String(out.toByteArray(), StandardCharsets.UTF_8));
        } catch (Exception ignored) {
            return null;
        }
    }

    private void applySnapshot(JSONObject snap) {
        try {
            JSONArray domArr = snap.optJSONArray("domains");
            Set<String> doms = new HashSet<>(domArr != null ? Math.max(256, domArr.length()) : 16);
            if (domArr != null) {
                for (int i = 0; i < domArr.length(); i++) {
                    String d = domArr.optString(i, "").trim().toLowerCase(Locale.ROOT);
                    if (!d.isEmpty()) doms.add(d);
                }
            }
            JSONArray excArr = snap.optJSONArray("exceptions");
            Set<String> excs = new HashSet<>(excArr != null ? Math.max(32, excArr.length()) : 16);
            if (excArr != null) {
                for (int i = 0; i < excArr.length(); i++) {
                    String d = excArr.optString(i, "").trim().toLowerCase(Locale.ROOT);
                    if (!d.isEmpty()) excs.add(d);
                }
            }
            doms.removeAll(excs);

            JSONArray pathArr = snap.optJSONArray("path_tokens");
            List<String> paths = new ArrayList<>();
            if (pathArr != null) {
                for (int i = 0; i < pathArr.length(); i++) {
                    String tok = pathArr.optString(i, "").trim().toLowerCase(Locale.ROOT);
                    if (!tok.isEmpty() && !PROTECTED_TOKEN_RE.matcher(tok).find()) {
                        paths.add(tok);
                    }
                }
            }

            JSONArray cosArr = snap.optJSONArray("cosmetic_selectors");
            StringBuilder cssSb = new StringBuilder();
            if (cosArr != null && cosArr.length() > 0) {
                int added = 0;
                for (int i = 0; i < cosArr.length() && added < 200; i++) {
                    String sel = cosArr.optString(i, "").trim();
                    if (!sel.isEmpty() && SAFE_COSMETIC_RE.matcher(sel).matches() && !FORBIDDEN_COSMETIC_RE.matcher(sel).find()) {
                        if (added > 0) cssSb.append(',');
                        cssSb.append(sel);
                        added++;
                    }
                }
                if (added > 0) {
                    cssSb.append("{display:none!important;visibility:hidden!important;pointer-events:none!important;}");
                }
            }

            long tsSec = snap.optLong("timestamp", 0L);
            this.snapshotTimestampMs = tsSec > 10_000_000_000L ? tsSec : tsSec * 1000L;
            this.snapshotVersion = snap.optString("version", "baseline");
            this.blockedDomains = Collections.unmodifiableSet(doms);
            this.exceptionDomains = Collections.unmodifiableSet(excs);
            this.blockedPathTokens = paths.toArray(new String[0]);
            this.cosmeticCss = cssSb.toString();
        } catch (Exception ignored) {
        }
    }

    private void maybeRefreshIfStale() {
        long now = System.currentTimeMillis();
        if (snapshotTimestampMs > 0L && (now - snapshotTimestampMs) < REFRESH_INTERVAL_MS) {
            return;
        }
        if (refreshRunning) return;
        refreshRunning = true;
        try {
            Set<String> newDomains = new HashSet<>(blockedDomains);
            Set<String> newExceptions = new HashSet<>(exceptionDomains);
            List<String> newPaths = new ArrayList<>();
            Set<String> seenPaths = new HashSet<>();
            List<String> newCosmetics = new ArrayList<>();
            Set<String> seenCosmetics = new HashSet<>();
            int okSources = 0;

            for (String srcUrl : FILTER_URLS) {
                HttpURLConnection conn = null;
                try {
                    conn = (HttpURLConnection) new URL(srcUrl).openConnection();
                    conn.setConnectTimeout(10000);
                    conn.setReadTimeout(15000);
                    conn.setRequestProperty("User-Agent", "NetDrop-FilterEngine/1.0");
                    if (conn.getResponseCode() >= 200 && conn.getResponseCode() < 300) {
                        okSources++;
                        try (BufferedReader br = new BufferedReader(new InputStreamReader(conn.getInputStream(), StandardCharsets.UTF_8))) {
                            String raw;
                            while ((raw = br.readLine()) != null) {
                                String line = raw.trim();
                                if (line.isEmpty() || line.startsWith("!") || line.startsWith("[")) continue;
                                if (line.startsWith("##")) {
                                    String sel = line.substring(2).trim();
                                    String lowSel = sel.toLowerCase(Locale.ROOT);
                                    if (newCosmetics.size() < 200 && !seenCosmetics.contains(sel)
                                            && SAFE_COSMETIC_RE.matcher(sel).matches()
                                            && !FORBIDDEN_COSMETIC_RE.matcher(sel).find()
                                            && (lowSel.contains("ad") || lowSel.contains("banner") || lowSel.contains("sponsor") || lowSel.contains("pop") || lowSel.contains("exo") || lowSel.contains("taboola") || lowSel.contains("outbrain"))) {
                                        seenCosmetics.add(sel);
                                        newCosmetics.add(sel);
                                    }
                                    continue;
                                }
                                if (line.contains("#@#") || line.contains("#?#") || line.contains("##")) continue;
                                Matcher m = DOMAIN_RULE_RE.matcher(line);
                                if (m.matches()) {
                                    boolean exc = m.group(1) != null;
                                    String dom = m.group(2).toLowerCase(Locale.ROOT);
                                    if (dom.startsWith("www.")) dom = dom.substring(4);
                                    String mods = m.group(3);
                                    if (mods != null && (mods.contains("domain=") || mods.contains("redirect") || mods.contains("csp") || mods.contains("badfilter"))) {
                                        continue;
                                    }
                                    if (exc) newExceptions.add(dom);
                                    else newDomains.add(dom);
                                    continue;
                                }
                                if (newPaths.size() < 400 && line.startsWith("/") && !line.startsWith("//")
                                        && !line.contains("$") && !line.contains("*") && !line.contains("^") && !line.contains("|")) {
                                    String tok = line.toLowerCase(Locale.ROOT);
                                    if (tok.length() >= 6 && tok.length() <= 48 && !seenPaths.contains(tok)
                                            && !PROTECTED_TOKEN_RE.matcher(tok).find()
                                            && (tok.contains("ad") || tok.contains("pop") || tok.contains("banner") || tok.contains("track") || tok.contains("vast") || tok.contains("vpaid"))) {
                                        seenPaths.add(tok);
                                        newPaths.add(tok);
                                    }
                                }
                            }
                        }
                    }
                } catch (Exception ignored) {
                } finally {
                    if (conn != null) conn.disconnect();
                }
            }

            if (okSources > 0 && newDomains.size() > 100) {
                newDomains.removeAll(newExceptions);
                JSONObject snap = new JSONObject();
                snap.put("version", String.valueOf(now / 1000L));
                snap.put("timestamp", now / 1000L);
                snap.put("domains", new JSONArray(newDomains));
                snap.put("exceptions", new JSONArray(newExceptions));
                snap.put("path_tokens", new JSONArray(newPaths));
                snap.put("cosmetic_selectors", new JSONArray(newCosmetics));
                writeGzipJson(getCacheFile(), snap);
                applySnapshot(snap);
            }
        } catch (Exception ignored) {
        } finally {
            refreshRunning = false;
        }
    }

    private static void writeGzipJson(File file, JSONObject snap) {
        try {
            File tmp = new File(file.getParentFile(), file.getName() + ".tmp");
            try (GZIPOutputStream gos = new GZIPOutputStream(new BufferedOutputStream(new FileOutputStream(tmp)))) {
                gos.write(snap.toString().getBytes(StandardCharsets.UTF_8));
            }
            //noinspection ResultOfMethodCallIgnored
            tmp.renameTo(file);
        } catch (Exception ignored) {
        }
    }

    private static String extractHost(String url) {
        if (TextUtils.isEmpty(url)) return "";
        try {
            android.net.Uri u = android.net.Uri.parse(url);
            String h = u.getHost();
            if (h == null) return "";
            h = h.trim().toLowerCase(Locale.ROOT);
            if (h.startsWith("www.")) h = h.substring(4);
            return h;
        } catch (Exception ignored) {
            return "";
        }
    }

    public boolean shouldBlock(String reqUrl, String pageUrl) {
        if (TextUtils.isEmpty(reqUrl)) return false;
        String low = reqUrl.trim().toLowerCase(Locale.ROOT);
        if (!low.startsWith("http://") && !low.startsWith("https://")) return false;

        String host = extractHost(reqUrl);
        if (!host.isEmpty()) {
            Set<String> blocked = blockedDomains;
            Set<String> exceptions = exceptionDomains;
            String[] labels = host.split("\\.");
            for (int i = 0; i < labels.length - 1; i++) {
                StringBuilder sb = new StringBuilder();
                for (int j = i; j < labels.length; j++) {
                    if (j > i) sb.append('.');
                    sb.append(labels[j]);
                }
                String cand = sb.toString();
                if (exceptions.contains(cand)) return false;
                if (blocked.contains(cand)) return true;
            }
        }

        // Protection stricte des flux vidéo légitimes contre toute règle de chemin
        if (LEGIT_VIDEO_RE.matcher(low).find()) return false;

        String[] tokens = blockedPathTokens;
        for (String tok : tokens) {
            if (low.contains(tok)) return true;
        }
        return false;
    }
}
