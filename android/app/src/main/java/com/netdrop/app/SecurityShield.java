package com.netdrop.app;

import android.content.Context;
import android.net.Uri;
import android.text.TextUtils;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashSet;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Bouclier de sécurité Android pour le navigateur NetDrop :
 * - Liste locale anti-phishing / anti-malware rafraîchie en arrière-plan (cache 24 h).
 * - Blocage des traqueurs tiers essentiels (EasyPrivacy) respectant strictement la liste blanche.
 * - Suppression des paramètres de suivi d'URL (utm_*, fbclid, gclid, yclid, mc_eid...).
 */
public final class SecurityShield {

    private static final long CACHE_TTL_MS = 24L * 60L * 60L * 1000L;
    private static final int MAX_THREAT_DOMAINS = 120000;
    private static final String[] THREAT_LIST_URLS = new String[]{
        "https://phishing.army/download/phishing_army_blocklist.txt",
        "https://urlhaus.abuse.ch/downloads/hostfile/"
    };

    private static final Set<String> SAFE_WHITELIST_DOMAINS = Collections.unmodifiableSet(new HashSet<>(Arrays.asList(
        "challenges.cloudflare.com",
        "recaptcha.net",
        "gstatic.com",
        "hcaptcha.com",
        "newassets.hcaptcha.com",
        "arkoselabs.com",
        "funcaptcha.com",
        "web.whatsapp.com",
        "whatsapp.com",
        "whatsapp.net",
        "fbcdn.net",
        "cdninstagram.com",
        "google.com",
        "youtube.com",
        "googlevideo.com",
        "ytimg.com",
        "tiktok.com",
        "tiktokcdn.com",
        "tiktokcdn-us.com",
        "tiktokcdn-eu.com",
        "tiktokv.com",
        "ttwstatic.com",
        "byteoversea.com",
        "ibytedtos.com",
        "netdrop-signaling.onrender.com"
    )));

    private static final Set<String> TRACKER_DOMAINS = Collections.unmodifiableSet(new HashSet<>(Arrays.asList(
        "google-analytics.com",
        "analytics.google.com",
        "connect.facebook.net",
        "pixel.facebook.com",
        "bat.bing.com",
        "clarity.ms",
        "hotjar.com",
        "fullstory.com",
        "mixpanel.com",
        "segment.io",
        "segment.com",
        "amplitude.com",
        "branch.io",
        "adjust.com",
        "appsflyer.com",
        "doubleverify.com",
        "moatads.com",
        "chartbeat.com",
        "newrelic.com",
        "bam.nr-data.net",
        "omtrdc.net",
        "demdex.net",
        "krxd.net",
        "bluekai.com",
        "rlcdn.com",
        "tapad.com",
        "addthis.com",
        "sharethis.com",
        "mc.yandex.ru",
        "analytics.tiktok.com",
        "sentry.io",
        "mouseflow.com",
        "crazyegg.com",
        "kissmetrics.com",
        "optimizely.com",
        "heapanalytics.com"
    )));

    private static final Set<String> TRACKING_QUERY_PARAMS = Collections.unmodifiableSet(new HashSet<>(Arrays.asList(
        "utm_source", "utm_medium", "utm_campaign", "utm_term",
        "utm_content", "utm_id", "fbclid", "gclid", "yclid",
        "mc_eid", "mc_cid"
    )));

    private final File cacheFile;
    private final Set<String> threatDomains = Collections.newSetFromMap(new ConcurrentHashMap<>());
    private final Set<String> sessionBypassHosts = Collections.newSetFromMap(new ConcurrentHashMap<>());
    private final ExecutorService executor = Executors.newSingleThreadExecutor();
    private volatile boolean refreshing = false;

    public SecurityShield(Context context) {
        File dir = new File(context.getFilesDir(), "security_lists");
        this.cacheFile = new File(dir, "threat_domains.txt");
        loadFromCache();
    }

    public static String extractHost(String urlOrHost) {
        if (urlOrHost == null) return "";
        String raw = urlOrHost.trim();
        if (raw.isEmpty()) return "";
        String host = "";
        try {
            if (raw.contains("://")) {
                Uri uri = Uri.parse(raw);
                host = uri.getHost();
            } else {
                host = raw.split("/")[0].split(":")[0];
            }
        } catch (Exception ignored) {
            return "";
        }
        if (host == null) return "";
        host = host.trim().toLowerCase(Locale.ROOT);
        while (host.endsWith(".")) {
            host = host.substring(0, host.length() - 1);
        }
        if (host.startsWith("www.")) {
            host = host.substring(4);
        }
        return host;
    }

    private static boolean matchesSet(String host, Set<String> set) {
        if (host == null || host.isEmpty()) return false;
        String[] parts = host.split("\\.");
        if (parts.length < 2) return false;
        StringBuilder cand = new StringBuilder();
        for (int i = parts.length - 1; i >= 0; i--) {
            if (cand.length() == 0) cand.append(parts[i]);
            else cand.insert(0, parts[i] + ".");
            if (i < parts.length - 1 && set.contains(cand.toString())) {
                return true;
            }
        }
        return false;
    }

    public static boolean isSafeWhitelistedHost(String urlOrHost) {
        return matchesSet(extractHost(urlOrHost), SAFE_WHITELIST_DOMAINS);
    }

    public boolean isThreatUrl(String url) {
        String host = extractHost(url);
        if (host.isEmpty()) return false;
        if (matchesSet(host, SAFE_WHITELIST_DOMAINS)) return false;
        if (matchesSet(host, sessionBypassHosts) || sessionBypassHosts.contains(host)) return false;
        return matchesSet(host, threatDomains);
    }

    public void allowHostForSession(String urlOrHost) {
        String host = extractHost(urlOrHost);
        if (!host.isEmpty()) {
            sessionBypassHosts.add(host);
        }
    }

    public boolean isTrackerUrl(String reqUrl, String pageUrl) {
        String reqHost = extractHost(reqUrl);
        if (reqHost.isEmpty()) return false;
        if (matchesSet(reqHost, SAFE_WHITELIST_DOMAINS)) return false;
        String pageHost = extractHost(pageUrl);
        if (!pageHost.isEmpty()) {
            if (matchesSet(pageHost, SAFE_WHITELIST_DOMAINS)) return false;
            if (reqHost.equals(pageHost) || reqHost.endsWith("." + pageHost) || pageHost.endsWith("." + reqHost)) {
                return false;
            }
        }
        return matchesSet(reqHost, TRACKER_DOMAINS);
    }

    public static String stripTrackingParams(String url) {
        if (url == null || url.isEmpty() || !url.contains("?")) return url == null ? "" : url;
        if (isSafeWhitelistedHost(url)) return url;
        String low = url.toLowerCase(Locale.ROOT);
        if (!low.startsWith("http://") && !low.startsWith("https://")) return url;
        try {
            int hashIdx = url.indexOf('#');
            String fragment = hashIdx >= 0 ? url.substring(hashIdx) : "";
            String baseAndQuery = hashIdx >= 0 ? url.substring(0, hashIdx) : url;
            int qIdx = baseAndQuery.indexOf('?');
            if (qIdx < 0) return url;
            String base = baseAndQuery.substring(0, qIdx);
            String query = baseAndQuery.substring(qIdx + 1);
            if (query.isEmpty()) return url;

            String[] pairs = query.split("&");
            StringBuilder kept = new StringBuilder();
            boolean changed = false;
            for (String pair : pairs) {
                if (pair.isEmpty()) continue;
                int eq = pair.indexOf('=');
                String key = (eq >= 0 ? pair.substring(0, eq) : pair).trim().toLowerCase(Locale.ROOT);
                if (TRACKING_QUERY_PARAMS.contains(key)) {
                    changed = true;
                } else {
                    if (kept.length() > 0) kept.append('&');
                    kept.append(pair);
                }
            }
            if (!changed) return url;
            if (kept.length() == 0) return base + fragment;
            return base + "?" + kept + fragment;
        } catch (Exception ignored) {
            return url;
        }
    }

    private void loadFromCache() {
        if (!cacheFile.isFile()) return;
        try (BufferedReader br = new BufferedReader(new InputStreamReader(new FileInputStream(cacheFile), StandardCharsets.UTF_8))) {
            String line;
            int count = 0;
            while ((line = br.readLine()) != null && count < MAX_THREAT_DOMAINS) {
                String dom = extractHost(line);
                if (!dom.isEmpty() && dom.contains(".") && !matchesSet(dom, SAFE_WHITELIST_DOMAINS)) {
                    threatDomains.add(dom);
                    count++;
                }
            }
        } catch (Exception ignored) {
        }
    }

    public void refreshAsync() {
        if (refreshing) return;
        if (cacheFile.isFile() && (System.currentTimeMillis() - cacheFile.lastModified()) < CACHE_TTL_MS && !threatDomains.isEmpty()) {
            return;
        }
        refreshing = true;
        executor.execute(() -> {
            Set<String> collected = new HashSet<>();
            try {
                for (String listUrl : THREAT_LIST_URLS) {
                    if (collected.size() >= MAX_THREAT_DOMAINS) break;
                    HttpURLConnection conn = null;
                    try {
                        conn = (HttpURLConnection) new URL(listUrl).openConnection();
                        conn.setConnectTimeout(8000);
                        conn.setReadTimeout(8000);
                        conn.setRequestProperty("User-Agent", "NetDrop-Android");
                        int code = conn.getResponseCode();
                        if (code >= 200 && code < 300) {
                            try (BufferedReader br = new BufferedReader(new InputStreamReader(conn.getInputStream(), StandardCharsets.UTF_8))) {
                                String line;
                                while ((line = br.readLine()) != null && collected.size() < MAX_THREAT_DOMAINS) {
                                    String s = line.trim();
                                    if (s.isEmpty() || s.startsWith("#") || s.startsWith("!")) continue;
                                    if (s.startsWith("127.0.0.1") || s.startsWith("0.0.0.0")) {
                                        String[] sp = s.split("\\s+");
                                        if (sp.length >= 2) s = sp[1];
                                        else continue;
                                    }
                                    String dom = extractHost(s);
                                    if (!dom.isEmpty() && dom.contains(".") && !dom.contains(" ")
                                        && !"localhost".equals(dom) && !"localhost.localdomain".equals(dom)
                                        && !matchesSet(dom, SAFE_WHITELIST_DOMAINS)) {
                                        collected.add(dom);
                                    }
                                }
                            }
                        }
                    } catch (Exception ignored) {
                    } finally {
                        if (conn != null) conn.disconnect();
                    }
                }
                if (!collected.isEmpty()) {
                    threatDomains.clear();
                    threatDomains.addAll(collected);
                    File parent = cacheFile.getParentFile();
                    if (parent != null && !parent.exists()) {
                        //noinspection ResultOfMethodCallIgnored
                        parent.mkdirs();
                    }
                    File tmp = new File(parent, cacheFile.getName() + ".tmp");
                    try (FileOutputStream fos = new FileOutputStream(tmp)) {
                        for (String dom : collected) {
                            fos.write((dom + "\n").getBytes(StandardCharsets.UTF_8));
                        }
                        fos.flush();
                    }
                    if (!tmp.renameTo(cacheFile)) {
                        //noinspection ResultOfMethodCallIgnored
                        cacheFile.delete();
                        //noinspection ResultOfMethodCallIgnored
                        tmp.renameTo(cacheFile);
                    }
                }
            } catch (Exception ignored) {
            } finally {
                refreshing = false;
            }
        });
    }

    private static String escapeHtml(String s) {
        if (s == null) return "";
        return s.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace("\"", "&quot;")
            .replace("'", "&#39;");
    }

    public static String buildThreatWarningHtml(String blockedUrl, String domain) {
        String safeDom = escapeHtml(TextUtils.isEmpty(domain) ? extractHost(blockedUrl) : domain);
        String safeUrl = escapeHtml(blockedUrl == null ? "" : blockedUrl);
        String encodedProceed = "";
        try {
            encodedProceed = URLEncoder.encode(blockedUrl == null ? "" : blockedUrl, StandardCharsets.UTF_8.name());
        } catch (Exception ignored) {
        }
        return "<!DOCTYPE html><html lang=\"fr\"><head><meta charset=\"utf-8\">"
            + "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            + "<title>Site dangereux bloqué par NetDrop</title>"
            + "<style>"
            + "body{margin:0;font-family:sans-serif;background:#1A0B0E;color:#FEE2E2;display:flex;align-items:center;justify-content:center;min-height:100vh;padding:16px;box-sizing:border-box;}"
            + ".card{max-width:460px;width:100%;background:#2A1015;border:1px solid #991B1B;border-radius:16px;padding:24px;}"
            + ".badge{display:inline-block;padding:4px 10px;border-radius:999px;background:#7F1D1D;color:#FECACA;font-size:11px;font-weight:700;margin-bottom:12px;}"
            + "h1{margin:0 0 10px;font-size:21px;color:#FFFFFF;}"
            + "p{margin:0 0 14px;font-size:14px;line-height:1.5;color:#FECACA;}"
            + ".domain{font-family:monospace;font-size:12px;background:#14080A;border:1px solid #7F1D1D;border-radius:8px;padding:10px;word-break:break-all;color:#FCA5A5;margin-bottom:18px;}"
            + ".btn{display:block;text-align:center;text-decoration:none;background:#DC2626;color:#FFFFFF;font-weight:700;font-size:14px;padding:12px;border-radius:10px;margin-bottom:12px;}"
            + ".bypass{display:block;text-align:center;font-size:12px;color:#FCA5A5;opacity:0.8;text-decoration:underline;}"
            + "</style></head><body><div class=\"card\">"
            + "<div class=\"badge\">Bouclier NetDrop</div>"
            + "<h1>Site dangereux bloqué par NetDrop</h1>"
            + "<p>Ce site a été bloqué car son domaine est signalé pour hameçonnage (phishing) ou contenu malveillant.</p>"
            + "<div class=\"domain\">" + safeDom + "<br><span style=\"opacity:0.65\">" + safeUrl + "</span></div>"
            + "<a class=\"btn\" href=\"netdrop-security://back\">Retour en sécurité</a>"
            + "<a class=\"bypass\" href=\"netdrop-security://proceed?url=" + encodedProceed + "\">Continuer malgré le risque</a>"
            + "</div></body></html>";
    }
}
