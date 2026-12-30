package com.netdrop.app;

import android.Manifest;
import android.app.Activity;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.media.MediaExtractor;
import android.media.MediaFormat;
import android.media.MediaScannerConnection;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.Uri;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.os.Environment;
import android.provider.MediaStore;
import android.provider.Settings;
import android.util.Base64;
import android.util.Log;
import android.view.WindowManager;
import androidx.core.app.NotificationCompat;
import androidx.core.content.ContextCompat;
import androidx.core.content.FileProvider;
import com.getcapacitor.JSArray;
import com.getcapacitor.JSObject;
import com.getcapacitor.PermissionState;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import com.getcapacitor.annotation.Permission;
import com.getcapacitor.annotation.PermissionCallback;
import com.yausername.ffmpeg.FFmpeg;
import com.yausername.youtubedl_android.YoutubeDL;
import com.yausername.youtubedl_android.YoutubeDLException;
import com.yausername.youtubedl_android.YoutubeDLRequest;
import com.yausername.youtubedl_android.YoutubeDLResponse;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.TreeMap;
import kotlin.Unit;
import kotlin.jvm.functions.Function3;
import java.io.BufferedOutputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.RandomAccessFile;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.HttpURLConnection;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InterfaceAddress;
import java.net.NetworkInterface;
import java.net.SocketTimeoutException;
import java.net.URL;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Collections;
import java.util.Enumeration;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import org.json.JSONArray;
import org.json.JSONObject;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

@CapacitorPlugin(
    name = "NetDropStorage",
    permissions = {
        @Permission(alias = "mediaVideo", strings = { Manifest.permission.READ_MEDIA_VIDEO }),
        @Permission(alias = "mediaImages", strings = { Manifest.permission.READ_MEDIA_IMAGES }),
        @Permission(alias = "mediaAudio", strings = { Manifest.permission.READ_MEDIA_AUDIO }),
        @Permission(alias = "legacyStorage", strings = {
            Manifest.permission.WRITE_EXTERNAL_STORAGE,
            Manifest.permission.READ_EXTERNAL_STORAGE
        })
    }
)
public class NetDropStoragePlugin extends Plugin {

    private static class OpenHandle {
        final OutputStream stream;
        final Uri mediaUri;
        final File file;
        final String savedPath;
        final String storageTier;
        final boolean isMediaStore;

        OpenHandle(OutputStream stream, Uri mediaUri, File file, String savedPath, String storageTier, boolean isMediaStore) {
            this.stream = stream;
            this.mediaUri = mediaUri;
            this.file = file;
            this.savedPath = savedPath;
            this.storageTier = storageTier;
            this.isMediaStore = isMediaStore;
        }
    }

    private static class DirectDownloadState {
        final String downloadId;
        final String url;
        final String referer;
        final String userAgent;
        final String cookie;
        final String quality;
        final boolean isPlatform;
        volatile String fileName = "Téléchargement";
        volatile String mimeType = "application/octet-stream";
        volatile long total = 0L;
        volatile long downloaded = 0L;
        volatile int pct = 0;
        volatile int fragCurrent = 0;
        volatile int fragTotal = 0;
        volatile String etag = "";
        volatile String lastModified = "";
        volatile boolean acceptsRanges = true;
        volatile boolean rangeFallback = false;
        volatile String notice = "";
        volatile File partFile;
        volatile File metaFile;
        volatile File stagingDir;
        final AtomicBoolean paused = new AtomicBoolean(false);
        final AtomicBoolean cancelled = new AtomicBoolean(false);
        final AtomicBoolean running = new AtomicBoolean(false);
        volatile Thread workerThread;

        DirectDownloadState(String downloadId, String url, String referer, String userAgent, String cookie, String quality, boolean isPlatform) {
            this.downloadId = downloadId;
            this.url = url;
            this.referer = referer != null ? referer : "";
            this.userAgent = userAgent != null ? userAgent : "";
            this.cookie = cookie != null ? cookie : "";
            this.quality = quality != null ? quality : "best";
            this.isPlatform = isPlatform;
        }
    }

    private final Map<String, OpenHandle> handles = new ConcurrentHashMap<>();
    private final Map<String, DirectDownloadState> directDownloads = new ConcurrentHashMap<>();
    private final Map<String, AtomicBoolean> directDownloadCancels = new ConcurrentHashMap<>();
    private final Map<String, HttpURLConnection> directDownloadConns = new ConcurrentHashMap<>();
    private final Map<String, Integer> directDownloadNotifIds = new ConcurrentHashMap<>();
    private final java.util.concurrent.atomic.AtomicInteger directNotifSeq = new java.util.concurrent.atomic.AtomicInteger(62000);
    private BroadcastReceiver cancelDirectDownloadReceiver;
    private static final String DIRECT_DOWNLOAD_NOTIF_CHANNEL_ID = "netdrop_direct_downloads";
    private static final String ACTION_CANCEL_DIRECT_DOWNLOAD = "com.netdrop.app.ACTION_CANCEL_DIRECT_DOWNLOAD";
    private static final String ACTION_PAUSE_DIRECT_DOWNLOAD = "com.netdrop.app.ACTION_PAUSE_DIRECT_DOWNLOAD";
    private static final String ACTION_RESUME_DIRECT_DOWNLOAD = "com.netdrop.app.ACTION_RESUME_DIRECT_DOWNLOAD";
    private final ExecutorService executor = Executors.newSingleThreadExecutor();
    private final ExecutorService downloadExecutor = Executors.newCachedThreadPool();
    private final Object ytDlLock = new Object();
    private volatile boolean ytDlInitialized = false;
    private static final String TAG = "NetDropStorage";
    private static final String IDENTITY_FILENAME = "netdrop_identity.json";
    private static final String FORMAT_SORT_UNIVERSAL = "vcodec:h264,acodec:aac,ext:mp4";
    private static final String CODEC_PRINT_PREFIX = "NETDROP_CODEC:";
    private static final Pattern URL_PATTERN = Pattern.compile("https?://\\S+", Pattern.CASE_INSENSITIVE);
    private static final Pattern YTDLP_SIZE_PATTERN = Pattern.compile("of\\s+(~?\\s*)([0-9]+(?:\\.[0-9]+)?)\\s*(KiB|MiB|GiB|KB|MB|GB|B)", Pattern.CASE_INSENSITIVE);
    private static final Pattern YTDLP_SPEED_PATTERN = Pattern.compile("at\\s+([0-9]+(?:\\.[0-9]+)?)\\s*(KiB|MiB|GiB|KB|MB|GB|B)/s", Pattern.CASE_INSENSITIVE);
    private static final Pattern YTDLP_FRAG_PATTERN = Pattern.compile("\\(frag\\s+([0-9]+)\\s*/\\s*([0-9]+)\\)", Pattern.CASE_INSENSITIVE);
    private static final Pattern HEIGHT_OPT_PATTERN = Pattern.compile("^(\\d{3,4})p$", Pattern.CASE_INSENSITIVE);
    private static final Pattern M3U8_RES_PATTERN = Pattern.compile("RESOLUTION\\s*=\\s*(\\d+)x(\\d+)", Pattern.CASE_INSENSITIVE);
    private static final Pattern M3U8_AVG_BW_PATTERN = Pattern.compile("AVERAGE-BANDWIDTH\\s*=\\s*(\\d+)", Pattern.CASE_INSENSITIVE);
    private static final Pattern M3U8_BW_PATTERN = Pattern.compile("(?:^|[,:\\s])BANDWIDTH\\s*=\\s*(\\d+)", Pattern.CASE_INSENSITIVE);
    private static final Pattern M3U8_EXTINF_PATTERN = Pattern.compile("#EXTINF:([0-9]+(?:\\.[0-9]+)?)", Pattern.CASE_INSENSITIVE);
    private static final Pattern DIRECT_MEDIA_PATH_PATTERN = Pattern.compile("\\.(?:mp4|mov|webm|m4v|mkv|mp3|m4a|wav|ogg|flac)(?:[?#]|$)", Pattern.CASE_INSENSITIVE);

    private static String formatSizeFr(long bytes) {
        if (bytes <= 0) return "";
        if (bytes < 1024L * 1024L) {
            return String.format(java.util.Locale.FRANCE, "~ %.0f Ko", bytes / 1024.0);
        }
        if (bytes < 1024L * 1024L * 1024L) {
            return String.format(java.util.Locale.FRANCE, "~ %.0f Mo", bytes / (1024.0 * 1024.0));
        }
        return String.format(java.util.Locale.FRANCE, "~ %.2f Go", bytes / (1024.0 * 1024.0 * 1024.0));
    }

    private static String fetchHttpText(String targetUrl, String referer, String ua, String cookie, int timeoutMs) {
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(targetUrl).openConnection();
            conn.setRequestMethod("GET");
            conn.setConnectTimeout(timeoutMs);
            conn.setReadTimeout(timeoutMs);
            conn.setInstanceFollowRedirects(true);
            if (referer != null && !referer.trim().isEmpty()) conn.setRequestProperty("Referer", referer.trim());
            if (ua != null && !ua.trim().isEmpty()) conn.setRequestProperty("User-Agent", ua.trim());
            if (cookie != null && !cookie.trim().isEmpty()) conn.setRequestProperty("Cookie", cookie.trim());
            int code = conn.getResponseCode();
            if (code < 200 || code >= 300) return "";
            try (BufferedReader br = new BufferedReader(new InputStreamReader(conn.getInputStream(), StandardCharsets.UTF_8))) {
                StringBuilder sb = new StringBuilder();
                String line;
                int total = 0;
                while ((line = br.readLine()) != null && total < 512 * 1024) {
                    sb.append(line).append('\n');
                    total += line.length();
                }
                return sb.toString();
            }
        } catch (Exception ignored) {
            return "";
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    private static long fetchHeadContentLength(String targetUrl, String referer, String ua, String cookie, int timeoutMs) {
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(targetUrl).openConnection();
            conn.setRequestMethod("HEAD");
            conn.setConnectTimeout(timeoutMs);
            conn.setReadTimeout(timeoutMs);
            conn.setInstanceFollowRedirects(true);
            if (referer != null && !referer.trim().isEmpty()) conn.setRequestProperty("Referer", referer.trim());
            if (ua != null && !ua.trim().isEmpty()) conn.setRequestProperty("User-Agent", ua.trim());
            if (cookie != null && !cookie.trim().isEmpty()) conn.setRequestProperty("Cookie", cookie.trim());
            int code = conn.getResponseCode();
            if (code >= 200 && code < 400) {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
                    return Math.max(0L, conn.getContentLengthLong());
                }
                return Math.max(0L, conn.getContentLength());
            }
        } catch (Exception ignored) {
        } finally {
            if (conn != null) conn.disconnect();
        }
        return 0L;
    }

    private static double computeM3u8Duration(String mediaPlaylist) {
        double sum = 0.0;
        if (mediaPlaylist == null || mediaPlaylist.isEmpty()) return 0.0;
        Matcher m = M3U8_EXTINF_PATTERN.matcher(mediaPlaylist);
        while (m.find()) {
            try {
                sum += Double.parseDouble(m.group(1));
            } catch (Exception ignored) {}
        }
        return sum;
    }

    private static List<String> extractM3u8Segments(String mediaPlaylist, String baseUrl) {
        List<String> segs = new ArrayList<>();
        if (mediaPlaylist == null || mediaPlaylist.isEmpty()) return segs;
        for (String rawLine : mediaPlaylist.split("\\r?\\n")) {
            String ln = rawLine.trim();
            if (ln.isEmpty() || ln.startsWith("#")) continue;
            try {
                segs.add(new URL(new URL(baseUrl), ln).toString());
            } catch (Exception ignored) {
                if (ln.startsWith("http")) segs.add(ln);
            }
        }
        return segs;
    }

    private static JSObject makeQualityOption(String id, String label, int height, long sizeBytes, String streamUrl, boolean isAudio) {
        JSObject o = new JSObject();
        o.put("id", id);
        o.put("label", label);
        o.put("height", height);
        o.put("sizeBytes", Math.max(0L, sizeBytes));
        o.put("sizeText", formatSizeFr(sizeBytes));
        o.put("streamUrl", streamUrl == null ? "" : streamUrl);
        o.put("isAudio", isAudio);
        return o;
    }

    @PluginMethod
    public void analyzeMediaUrl(PluginCall call) {
        String rawUrl = call.getString("url", "");
        String rawMaster = call.getString("masterUrl", "");
        String rawTitle = call.getString("title", "");
        String referer = call.getString("referer", "");
        String ua = call.getString("userAgent", "");
        String cookie = call.getString("cookie", "");

        final String url = rawUrl == null ? "" : rawUrl.trim();
        final String masterHint = rawMaster == null ? "" : rawMaster.trim();
        if (url.isEmpty() && masterHint.isEmpty()) {
            call.reject("URL manquante.");
            return;
        }

        downloadExecutor.execute(() -> {
            String primaryUrl = !masterHint.isEmpty() ? masterHint : url;
            String title = rawTitle == null ? "" : rawTitle.trim();
            double durationSec = 0.0;
            JSArray options = new JSArray();
            String lower = primaryUrl.toLowerCase(java.util.Locale.ROOT);

            try {
                if (lower.contains(".m3u8")) {
                    String playlistUrl = primaryUrl;
                    String text = fetchHttpText(playlistUrl, referer, ua, cookie, 4000);
                    // Si ce n'est pas un master.m3u8, tenter de remonter vers master.m3u8 au même chemin parent
                    if ((text.isEmpty() || !text.contains("#EXT-X-STREAM-INF"))
                            && lower.matches(".*(?:/index[^/?#]*|/chunklist[^/?#]*)\\.m3u8.*")) {
                        try {
                            int qIdx = playlistUrl.indexOf('?');
                            String query = qIdx >= 0 ? playlistUrl.substring(qIdx) : "";
                            String noQ = qIdx >= 0 ? playlistUrl.substring(0, qIdx) : playlistUrl;
                            int slash = noQ.lastIndexOf('/');
                            if (slash > 8) {
                                String candMaster = noQ.substring(0, slash + 1) + "master.m3u8" + query;
                                String candText = fetchHttpText(candMaster, referer, ua, cookie, 2500);
                                if (candText.contains("#EXT-X-STREAM-INF")) {
                                    playlistUrl = candMaster;
                                    text = candText;
                                }
                            }
                        } catch (Exception ignored) {}
                    }

                    if (text.contains("#EXT-X-STREAM-INF")) {
                        String[] lines = text.split("\\r?\\n");
                        TreeMap<Integer, long[]> byHeight = new TreeMap<>(Comparator.reverseOrder());
                        TreeMap<Integer, String> urlByHeight = new TreeMap<>(Comparator.reverseOrder());
                        String firstSubUrl = "";
                        for (int i = 0; i < lines.length; i++) {
                            String ln = lines[i].trim();
                            if (!ln.startsWith("#EXT-X-STREAM-INF")) continue;
                            int h = 0;
                            long bw = 0L;
                            Matcher mr = M3U8_RES_PATTERN.matcher(ln);
                            if (mr.find()) {
                                try { h = Integer.parseInt(mr.group(2)); } catch (Exception ignored) {}
                            }
                            Matcher mab = M3U8_AVG_BW_PATTERN.matcher(ln);
                            if (mab.find()) {
                                try { bw = Long.parseLong(mab.group(1)); } catch (Exception ignored) {}
                            } else {
                                Matcher mb = M3U8_BW_PATTERN.matcher(ln);
                                if (mb.find()) {
                                    try { bw = Long.parseLong(mb.group(1)); } catch (Exception ignored) {}
                                }
                            }
                            String subUrl = "";
                            for (int j = i + 1; j < lines.length; j++) {
                                String nxt = lines[j].trim();
                                if (nxt.isEmpty()) continue;
                                if (nxt.startsWith("#")) break;
                                try {
                                    subUrl = new URL(new URL(playlistUrl), nxt).toString();
                                } catch (Exception ignored) {
                                    subUrl = nxt;
                                }
                                break;
                            }
                            if (subUrl.isEmpty()) continue;
                            if (firstSubUrl.isEmpty()) firstSubUrl = subUrl;
                            if (h <= 0) h = 720;
                            long[] prev = byHeight.get(h);
                            if (prev == null || bw > prev[0]) {
                                byHeight.put(h, new long[]{bw});
                                urlByHeight.put(h, subUrl);
                            }
                        }
                        if (!firstSubUrl.isEmpty()) {
                            String subTxt = fetchHttpText(firstSubUrl, referer, ua, cookie, 3500);
                            durationSec = computeM3u8Duration(subTxt);
                        }
                        for (Map.Entry<Integer, long[]> e : byHeight.entrySet()) {
                            int h = e.getKey();
                            long bw = e.getValue()[0];
                            long estBytes = (bw > 0 && durationSec > 0) ? Math.round((bw / 8.0) * durationSec) : 0L;
                            String label = h + "p MP4 (H.264)";
                            options.put(makeQualityOption(h + "p", label, h, estBytes, urlByHeight.get(h), false));
                        }
                    } else if (!text.isEmpty()) {
                        durationSec = computeM3u8Duration(text);
                        List<String> segs = extractM3u8Segments(text, playlistUrl);
                        long estBytes = 0L;
                        if (!segs.isEmpty()) {
                            int[] idxs = new int[]{
                                Math.max(0, (int) Math.floor(segs.size() * 0.15)),
                                Math.max(0, (int) Math.floor(segs.size() * 0.50)),
                                Math.max(0, (int) Math.floor(segs.size() * 0.85))
                            };
                            long sumSample = 0L;
                            int cntSample = 0;
                            for (int idx : idxs) {
                                if (idx >= segs.size()) continue;
                                long cl = fetchHeadContentLength(segs.get(idx), referer, ua, cookie, 2200);
                                if (cl > 0) {
                                    sumSample += cl;
                                    cntSample++;
                                }
                            }
                            if (cntSample > 0) {
                                estBytes = Math.round(((double) sumSample / cntSample) * segs.size());
                            }
                        }
                        int detH = 0;
                        Matcher mh = Pattern.compile("(?:^|[^0-9])(2160|1440|1080|720|480|360)p?(?:[^0-9]|$)", Pattern.CASE_INSENSITIVE).matcher(playlistUrl);
                        if (mh.find()) {
                            try { detH = Integer.parseInt(mh.group(1)); } catch (Exception ignored) {}
                        }
                        String label = detH > 0 ? (detH + "p MP4 (H.264)") : "Meilleure qualité MP4 (H.264)";
                        String oid = detH > 0 ? (detH + "p") : "best";
                        options.put(makeQualityOption(oid, label, detH, estBytes, playlistUrl, false));
                    }
                    long estAudio = durationSec > 0 ? Math.round((320_000.0 / 8.0) * durationSec) : 0L;
                    if (options.length() > 0) {
                        options.put(makeQualityOption("mp3", "Audio MP3 (320 kbps)", 0, estAudio, primaryUrl, true));
                    }
                } else if (DIRECT_MEDIA_PATH_PATTERN.matcher(lower).find()) {
                    long cl = fetchHeadContentLength(primaryUrl, referer, ua, cookie, 3500);
                    options.put(makeQualityOption("best", "Qualité originale (MP4)", 0, cl, primaryUrl, false));
                    if (!lower.matches(".*\\.(?:mp3|m4a|wav|ogg|flac)(?:[?#]|$).*")) {
                        options.put(makeQualityOption("mp3", "Audio MP3 (320 kbps)", 0, 0L, primaryUrl, true));
                    }
                } else {
                    ensureYoutubeDlInit();
                    String[] ytProfiles = isYoutubeUrlString(primaryUrl)
                        ? new String[]{"default,web_embedded,-tv_downgraded", "web_safari,web_embedded,-tv_downgraded", "android_vr"}
                        : new String[]{""};
                    String jsonStr = "";
                    for (String prof : ytProfiles) {
                        try {
                            YoutubeDLRequest req = new YoutubeDLRequest(primaryUrl);
                            req.addOption("--dump-single-json");
                            req.addOption("--no-playlist");
                            req.addOption("--skip-download");
                            req.addOption("--no-warnings");
                            if (!prof.isEmpty()) req.addOption("--extractor-args", "youtube:player_client=" + prof);
                            if (referer != null && !referer.trim().isEmpty()) req.addOption("--referer", referer.trim());
                            if (ua != null && !ua.trim().isEmpty()) req.addOption("--user-agent", ua.trim());
                            if (cookie != null && !cookie.trim().isEmpty()) req.addOption("--add-header", "Cookie:" + cookie.trim());
                            YoutubeDLResponse resp = YoutubeDL.getInstance().execute(req);
                            if (resp != null && resp.getOut() != null && resp.getOut().trim().startsWith("{")) {
                                jsonStr = resp.getOut().trim();
                                break;
                            }
                        } catch (Exception ignored) {
                        }
                    }
                    if (!jsonStr.isEmpty()) {
                        JSONObject info = new JSONObject(jsonStr);
                        if (title.isEmpty()) title = info.optString("title", "");
                        durationSec = info.optDouble("duration", 0.0);
                        JSONArray formats = info.optJSONArray("formats");
                        TreeMap<Integer, Long> sizeByH = new TreeMap<>(Comparator.reverseOrder());
                        long bestAudioBytes = 0L;
                        if (formats != null) {
                            for (int i = 0; i < formats.length(); i++) {
                                JSONObject f = formats.optJSONObject(i);
                                if (f == null) continue;
                                String vcodec = f.optString("vcodec", "none");
                                String acodec = f.optString("acodec", "none");
                                int h = f.optInt("height", 0);
                                long sz = f.optLong("filesize", 0L);
                                if (sz <= 0) sz = f.optLong("filesize_approx", 0L);
                                if (sz <= 0 && durationSec > 0) {
                                    double tbr = f.optDouble("tbr", 0.0);
                                    if (tbr > 0) sz = Math.round(((tbr * 1000.0) / 8.0) * durationSec);
                                }
                                if ("none".equals(vcodec) && !"none".equals(acodec)) {
                                    if (sz > bestAudioBytes) bestAudioBytes = sz;
                                    continue;
                                }
                                if (h >= 144 && !"none".equals(vcodec)) {
                                    Long prev = sizeByH.get(h);
                                    boolean isH264 = vcodec.startsWith("avc1") || vcodec.startsWith("h264");
                                    if (prev == null || (isH264 && sz > 0) || (sz > prev && prev == 0)) {
                                        sizeByH.put(h, sz);
                                    }
                                }
                            }
                        }
                        int[] stdHeights = new int[]{2160, 1440, 1080, 720, 480, 360, 240};
                        for (int sh : stdHeights) {
                            if (sizeByH.containsKey(sh)) {
                                long vidBytes = sizeByH.get(sh);
                                long tot = vidBytes > 0 ? vidBytes + (bestAudioBytes > 0 && vidBytes < 1_800_000_000L ? bestAudioBytes / 3 : 0L) : 0L;
                                options.put(makeQualityOption(sh + "p", sh + "p MP4 (H.264)", sh, tot, primaryUrl, false));
                            }
                        }
                        if (options.length() == 0 && !sizeByH.isEmpty()) {
                            int topH = sizeByH.firstKey();
                            options.put(makeQualityOption(topH + "p", topH + "p MP4 (H.264)", topH, sizeByH.get(topH), primaryUrl, false));
                        }
                        long estMp3 = durationSec > 0 ? Math.round((320_000.0 / 8.0) * durationSec) : bestAudioBytes;
                        options.put(makeQualityOption("mp3", "Audio MP3 (320 kbps)", 0, estMp3, primaryUrl, true));
                    }
                }
            } catch (Exception ignored) {
            }

            if (options.length() == 0) {
                options.put(makeQualityOption("best", "Meilleure qualité MP4 (H.264)", 0, 0L, primaryUrl, false));
                options.put(makeQualityOption("720p", "720p MP4 (H.264)", 720, 0L, primaryUrl, false));
                options.put(makeQualityOption("480p", "480p MP4 (H.264)", 480, 0L, primaryUrl, false));
                options.put(makeQualityOption("mp3", "Audio MP3 (320 kbps)", 0, 0L, primaryUrl, true));
            }

            JSObject res = new JSObject();
            res.put("ok", true);
            res.put("url", primaryUrl);
            res.put("title", title);
            res.put("duration", Math.max(0.0, durationSec));
            res.put("options", options);
            call.resolve(res);
        });
    }

    private static long toBytes(String numStr, String unit) {
        try {
            double v = Double.parseDouble(numStr);
            String u = unit == null ? "B" : unit.toLowerCase(java.util.Locale.ROOT);
            if (u.equals("kib")) return Math.round(v * 1024.0);
            if (u.equals("mib")) return Math.round(v * 1024.0 * 1024.0);
            if (u.equals("gib")) return Math.round(v * 1024.0 * 1024.0 * 1024.0);
            if (u.equals("kb")) return Math.round(v * 1000.0);
            if (u.equals("mb")) return Math.round(v * 1000.0 * 1000.0);
            if (u.equals("gb")) return Math.round(v * 1000.0 * 1000.0 * 1000.0);
            return Math.round(v);
        } catch (Exception ignored) {
            return 0L;
        }
    }
    private static volatile String pendingSharedUrl = null;
    private static final List<JSObject> pendingSharedFiles = Collections.synchronizedList(new ArrayList<>());
    private static volatile NetDropStoragePlugin activeInstance = null;
    private ConnectivityManager connectivityManager = null;
    private ConnectivityManager.NetworkCallback networkCallback = null;
    private volatile long lastNetworkNotifyMs = 0L;

    private void registerNetworkCallback() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.N) return;
        try {
            connectivityManager = (ConnectivityManager) getContext().getSystemService(Context.CONNECTIVITY_SERVICE);
            if (connectivityManager == null || networkCallback != null) return;
            networkCallback = new ConnectivityManager.NetworkCallback() {
                private void emitNet(Network network, boolean online) {
                    long now = System.currentTimeMillis();
                    if (online && (now - lastNetworkNotifyMs) < 800L) return;
                    lastNetworkNotifyMs = now;
                    String netType = "unknown";
                    try {
                        if (network != null && connectivityManager != null) {
                            NetworkCapabilities caps = connectivityManager.getNetworkCapabilities(network);
                            if (caps != null) {
                                if (caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)) netType = "wifi";
                                else if (caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR)) netType = "cellular";
                                else if (caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)) netType = "ethernet";
                            }
                        }
                    } catch (Exception ignored) {}
                    JSObject payload = new JSObject();
                    payload.put("online", online);
                    payload.put("type", netType);
                    try {
                        notifyListeners("networkChanged", payload, true);
                    } catch (Exception ignored) {}
                }

                @Override
                public void onAvailable(Network network) {
                    emitNet(network, true);
                }

                @Override
                public void onCapabilitiesChanged(Network network, NetworkCapabilities caps) {
                    if (caps != null && caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)) {
                        emitNet(network, true);
                    }
                }

                @Override
                public void onLost(Network network) {
                    emitNet(network, false);
                }
            };
            connectivityManager.registerDefaultNetworkCallback(networkCallback);
        } catch (Exception ignored) {
        }
    }

    private void unregisterNetworkCallback() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N && connectivityManager != null && networkCallback != null) {
            try {
                connectivityManager.unregisterNetworkCallback(networkCallback);
            } catch (Exception ignored) {}
        }
        networkCallback = null;
    }

    @Override
    public void load() {
        super.load();
        activeInstance = this;
        registerNetworkCallback();
        if (cancelDirectDownloadReceiver == null) {
            cancelDirectDownloadReceiver = new BroadcastReceiver() {
                @Override
                public void onReceive(Context context, Intent intent) {
                    if (intent == null || intent.getAction() == null) return;
                    String action = intent.getAction();
                    String did = intent.getStringExtra("downloadId");
                    if (did == null || did.isEmpty()) return;
                    if (ACTION_CANCEL_DIRECT_DOWNLOAD.equals(action)) {
                        cancelDirectDownloadInternal(did);
                    } else if (ACTION_PAUSE_DIRECT_DOWNLOAD.equals(action)) {
                        pauseDirectDownloadInternal(did);
                    } else if (ACTION_RESUME_DIRECT_DOWNLOAD.equals(action)) {
                        DirectDownloadState st = directDownloads.get(did);
                        if (st != null && st.isPlatform) {
                            runPlatformDownload(st, null, true);
                        } else if (st != null) {
                            runDirectHttpDownload(st, null, true);
                        }
                    }
                }
            };
            try {
                IntentFilter filter = new IntentFilter();
                filter.addAction(ACTION_CANCEL_DIRECT_DOWNLOAD);
                filter.addAction(ACTION_PAUSE_DIRECT_DOWNLOAD);
                filter.addAction(ACTION_RESUME_DIRECT_DOWNLOAD);
                ContextCompat.registerReceiver(
                    getContext(),
                    cancelDirectDownloadReceiver,
                    filter,
                    ContextCompat.RECEIVER_NOT_EXPORTED
                );
            } catch (Exception ignored) {
            }
        }
    }

    @Override
    protected void handleOnDestroy() {
        if (cancelDirectDownloadReceiver != null) {
            try {
                getContext().unregisterReceiver(cancelDirectDownloadReceiver);
            } catch (Exception ignored) {
            }
            cancelDirectDownloadReceiver = null;
        }
        unregisterNetworkCallback();
        if (activeInstance == this) {
            activeInstance = null;
        }
        super.handleOnDestroy();
    }

    public static String extractFirstUrl(String rawText) {
        if (rawText == null) {
            return "";
        }
        Matcher m = URL_PATTERN.matcher(rawText.trim());
        if (m.find()) {
            String candidate = m.group().trim();
            // Retirer la ponctuation finale fréquente dans les textes partagés
            while (!candidate.isEmpty() && ".,);]\"'".indexOf(candidate.charAt(candidate.length() - 1)) >= 0) {
                candidate = candidate.substring(0, candidate.length() - 1);
            }
            return candidate;
        }
        return "";
    }

    public static void handleSharedIntentText(String rawText) {
        String url = extractFirstUrl(rawText);
        if (url.isEmpty()) {
            return;
        }
        pendingSharedUrl = url;
        NetDropStoragePlugin inst = activeInstance;
        if (inst != null) {
            JSObject data = new JSObject();
            data.put("url", url);
            try {
                inst.notifyListeners("sharedUrlReceived", data, true);
            } catch (Exception ignored) {
            }
        }
    }

    public static void handleSharedIncomingFiles(List<JSObject> files) {
        if (files == null || files.isEmpty()) {
            return;
        }
        JSArray arr = new JSArray();
        synchronized (pendingSharedFiles) {
            for (JSObject obj : files) {
                if (obj != null) {
                    pendingSharedFiles.add(obj);
                    arr.put(obj);
                }
            }
        }
        NetDropStoragePlugin inst = activeInstance;
        if (inst != null && arr.length() > 0) {
            JSObject data = new JSObject();
            data.put("files", arr);
            try {
                inst.notifyListeners("sharedFilesReceived", data, true);
            } catch (Exception ignored) {
            }
        }
    }

    @PluginMethod
    public void consumePendingSharedFiles(PluginCall call) {
        JSArray arr = new JSArray();
        synchronized (pendingSharedFiles) {
            for (JSObject obj : pendingSharedFiles) {
                arr.put(obj);
            }
            pendingSharedFiles.clear();
        }
        JSObject res = new JSObject();
        res.put("files", arr);
        call.resolve(res);
    }

    @PluginMethod
    public void readSharedFileChunk(PluginCall call) {
        String rawPath = call.getString("path", "");
        long offset = Math.max(0L, call.getLong("offset", 0L));
        int requestedLen = Math.max(0, Math.min(1024 * 1024, call.getInt("length", 262144)));
        if (rawPath == null || rawPath.trim().isEmpty()) {
            call.reject("Chemin de fichier partagé manquant.");
            return;
        }
        try {
            File incomingRoot = new File(getContext().getCacheDir(), "shared_incoming").getCanonicalFile();
            File target = new File(rawPath).getCanonicalFile();
            String rootPrefix = incomingRoot.getPath() + File.separator;
            if (!target.getPath().startsWith(rootPrefix) || !target.isFile()) {
                call.reject("Accès fichier partagé refusé.");
                return;
            }
            long fileLen = target.length();
            if (offset >= fileLen || requestedLen == 0) {
                JSObject empty = new JSObject();
                empty.put("base64", "");
                empty.put("bytesRead", 0);
                call.resolve(empty);
                return;
            }
            int toRead = (int) Math.min((long) requestedLen, fileLen - offset);
            byte[] buf = new byte[toRead];
            int totalRead = 0;
            try (RandomAccessFile raf = new RandomAccessFile(target, "r")) {
                raf.seek(offset);
                while (totalRead < toRead) {
                    int n = raf.read(buf, totalRead, toRead - totalRead);
                    if (n < 0) break;
                    totalRead += n;
                }
            }
            String b64 = totalRead == buf.length
                ? Base64.encodeToString(buf, Base64.NO_WRAP)
                : Base64.encodeToString(buf, 0, totalRead, Base64.NO_WRAP);
            JSObject res = new JSObject();
            res.put("base64", b64);
            res.put("bytesRead", totalRead);
            call.resolve(res);
        } catch (Exception exc) {
            call.reject("Lecture du fichier partagé impossible: " + exc.getMessage());
        }
    }

    @PluginMethod
    public void getPendingSharedUrl(PluginCall call) {
        String url = pendingSharedUrl;
        pendingSharedUrl = null;
        JSObject res = new JSObject();
        res.put("url", url != null ? url : "");
        call.resolve(res);
    }

    @PluginMethod
    public void readClipboard(PluginCall call) {
        try {
            ClipboardManager cm = (ClipboardManager) getContext().getSystemService(Context.CLIPBOARD_SERVICE);
            String text = "";
            if (cm != null && cm.hasPrimaryClip()) {
                ClipData clip = cm.getPrimaryClip();
                if (clip != null && clip.getItemCount() > 0) {
                    CharSequence seq = clip.getItemAt(0).coerceToText(getContext());
                    if (seq != null) {
                        text = seq.toString();
                    }
                }
            }
            JSObject res = new JSObject();
            res.put("text", text);
            call.resolve(res);
        } catch (Exception exc) {
            JSObject res = new JSObject();
            res.put("text", "");
            call.resolve(res);
        }
    }

    private static String extractFilenameFromHeaders(String urlStr, HttpURLConnection conn) {
        String cd = conn.getHeaderField("Content-Disposition");
        if (cd != null && !cd.isEmpty()) {
            Matcher mStar = Pattern.compile("filename\\*\\s*=\\s*[^']*'[^']*'([^;\\r\\n]+)", Pattern.CASE_INSENSITIVE).matcher(cd);
            if (mStar.find()) {
                try {
                    return sanitizeName(URLDecoder.decode(mStar.group(1).trim().replace("\"", ""), "UTF-8"));
                } catch (Exception ignored) {
                }
            }
            Matcher mStd = Pattern.compile("filename\\s*=\\s*\"([^\"]+)\"|filename\\s*=\\s*([^;\\r\\n]+)", Pattern.CASE_INSENSITIVE).matcher(cd);
            if (mStd.find()) {
                String raw = mStd.group(1) != null ? mStd.group(1) : mStd.group(2);
                if (raw != null && !raw.trim().isEmpty()) {
                    try {
                        return sanitizeName(URLDecoder.decode(raw.trim(), "UTF-8"));
                    } catch (Exception ignored) {
                        return sanitizeName(raw.trim());
                    }
                }
            }
        }
        try {
            String path = new URL(urlStr).getPath();
            if (path != null && !path.isEmpty()) {
                int slash = path.lastIndexOf('/');
                String base = slash >= 0 ? path.substring(slash + 1) : path;
                if (!base.trim().isEmpty()) {
                    return sanitizeName(URLDecoder.decode(base.trim(), "UTF-8"));
                }
            }
        } catch (Exception ignored) {
        }
        return "telechargement_" + System.currentTimeMillis() + ".mp4";
    }

    private boolean canPostDirectNotifications() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            return ContextCompat.checkSelfPermission(getContext(), Manifest.permission.POST_NOTIFICATIONS)
                == PackageManager.PERMISSION_GRANTED;
        }
        return true;
    }

    private void ensureDirectDownloadNotifChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return;
        try {
            NotificationManager nm = (NotificationManager) getContext().getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm == null) return;
            NotificationChannel ch = new NotificationChannel(
                DIRECT_DOWNLOAD_NOTIF_CHANNEL_ID,
                "Téléchargements NetDrop",
                NotificationManager.IMPORTANCE_LOW
            );
            ch.setDescription("Progression des téléchargements directs et vidéos NetDrop");
            nm.createNotificationChannel(ch);
        } catch (Exception ignored) {
        }
    }

    private int getOrCreateDirectNotifId(String downloadId) {
        Integer existing = directDownloadNotifIds.get(downloadId);
        if (existing != null) return existing;
        int next = directNotifSeq.incrementAndGet();
        directDownloadNotifIds.put(downloadId, next);
        return next;
    }

    private File getDirectPartsDir() {
        File dir = new File(getContext().getFilesDir(), "nd_direct_parts");
        if (!dir.exists()) {
            //noinspection ResultOfMethodCallIgnored
            dir.mkdirs();
        }
        return dir;
    }

    private File getPlatformPartsRootDir() {
        File dir = new File(getContext().getFilesDir(), "nd_ytdlp_parts");
        if (!dir.exists()) {
            //noinspection ResultOfMethodCallIgnored
            dir.mkdirs();
        }
        return dir;
    }

    private void saveDirectDownloadMeta(DirectDownloadState st) {
        if (st == null || st.metaFile == null) return;
        try {
            JSONObject obj = new JSONObject();
            obj.put("downloadId", st.downloadId);
            obj.put("url", st.url);
            obj.put("referer", st.referer);
            obj.put("userAgent", st.userAgent);
            obj.put("cookie", st.cookie);
            obj.put("quality", st.quality);
            obj.put("isPlatform", st.isPlatform);
            obj.put("fileName", st.fileName);
            obj.put("mimeType", st.mimeType);
            obj.put("total", st.total);
            obj.put("downloaded", st.downloaded);
            obj.put("pct", st.pct);
            obj.put("fragCurrent", st.fragCurrent);
            obj.put("fragTotal", st.fragTotal);
            obj.put("etag", st.etag);
            obj.put("lastModified", st.lastModified);
            obj.put("acceptsRanges", st.acceptsRanges);
            obj.put("partPath", st.partFile != null ? st.partFile.getAbsolutePath() : "");
            obj.put("stagingPath", st.stagingDir != null ? st.stagingDir.getAbsolutePath() : "");
            try (FileOutputStream fos = new FileOutputStream(st.metaFile)) {
                fos.write(obj.toString().getBytes(StandardCharsets.UTF_8));
                fos.flush();
            }
        } catch (Exception ignored) {
        }
    }

    private void deleteDirectDownloadFiles(DirectDownloadState st) {
        if (st == null) return;
        try {
            if (st.partFile != null && st.partFile.exists()) {
                //noinspection ResultOfMethodCallIgnored
                st.partFile.delete();
            }
        } catch (Exception ignored) {}
        try {
            if (st.metaFile != null && st.metaFile.exists()) {
                //noinspection ResultOfMethodCallIgnored
                st.metaFile.delete();
            }
        } catch (Exception ignored) {}
        try {
            if (st.stagingDir != null && st.stagingDir.exists()) {
                deleteRecursive(st.stagingDir);
            }
        } catch (Exception ignored) {}
    }

    private void updateDirectDownloadNotification(
        String downloadId,
        String fileName,
        int pct,
        boolean indeterminate,
        boolean finished,
        boolean failed,
        String errorText
    ) {
        updateDirectDownloadNotification(downloadId, fileName, pct, indeterminate, finished, failed, false, errorText);
    }

    private void updateDirectDownloadNotification(
        String downloadId,
        String fileName,
        int pct,
        boolean indeterminate,
        boolean finished,
        boolean failed,
        boolean paused,
        String errorText
    ) {
        if (downloadId == null || downloadId.isEmpty() || !canPostDirectNotifications()) return;
        try {
            ensureDirectDownloadNotifChannel();
            NotificationManager nm = (NotificationManager) getContext().getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm == null) return;
            int notifId = getOrCreateDirectNotifId(downloadId);
            DirectDownloadState st = directDownloads.get(downloadId);
            String title = (fileName != null && !fileName.trim().isEmpty()) ? fileName : (st != null ? st.fileName : "Téléchargement NetDrop");
            NotificationCompat.Builder b = new NotificationCompat.Builder(getContext(), DIRECT_DOWNLOAD_NOTIF_CHANNEL_ID)
                .setSmallIcon(finished ? android.R.drawable.stat_sys_download_done : android.R.drawable.stat_sys_download)
                .setContentTitle(finished ? ("Téléchargé : " + title) : (failed ? ("Échec : " + title) : title))
                .setOnlyAlertOnce(true)
                .setAutoCancel(finished || failed);
            if (finished) {
                b.setContentText("Enregistré dans NetDrop").setOngoing(false).setProgress(0, 0, false);
            } else if (failed) {
                b.setContentText((errorText != null && !errorText.isEmpty()) ? errorText : "Téléchargement interrompu")
                    .setOngoing(false).setProgress(0, 0, false);
            } else if (paused) {
                String pTxt = indeterminate ? "En pause • 0 Ko/s" : ("En pause • " + pct + " % • 0 Ko/s");
                b.setContentText(pTxt).setOngoing(false).setProgress(100, Math.max(0, Math.min(100, pct)), indeterminate);
                int cFlags = PendingIntent.FLAG_UPDATE_CURRENT;
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                    cFlags |= PendingIntent.FLAG_IMMUTABLE;
                }
                Intent resumeIntent = new Intent(ACTION_RESUME_DIRECT_DOWNLOAD);
                resumeIntent.setPackage(getContext().getPackageName());
                resumeIntent.putExtra("downloadId", downloadId);
                PendingIntent resumePi = PendingIntent.getBroadcast(getContext(), notifId + 20000, resumeIntent, cFlags);
                b.addAction(new NotificationCompat.Action(android.R.drawable.ic_media_play, "Reprendre", resumePi));

                Intent cancelIntent = new Intent(ACTION_CANCEL_DIRECT_DOWNLOAD);
                cancelIntent.setPackage(getContext().getPackageName());
                cancelIntent.putExtra("downloadId", downloadId);
                PendingIntent cancelPi = PendingIntent.getBroadcast(getContext(), notifId + 10000, cancelIntent, cFlags);
                b.addAction(new NotificationCompat.Action(android.R.drawable.ic_menu_close_clear_cancel, "Annuler", cancelPi));
            } else {
                String txt = indeterminate ? "Téléchargement…" : (pct + " %");
                b.setContentText(txt).setOngoing(true).setProgress(100, Math.max(0, Math.min(100, pct)), indeterminate);
                int cFlags = PendingIntent.FLAG_UPDATE_CURRENT;
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                    cFlags |= PendingIntent.FLAG_IMMUTABLE;
                }
                if (st == null || st.isPlatform || st.acceptsRanges) {
                    Intent pauseIntent = new Intent(ACTION_PAUSE_DIRECT_DOWNLOAD);
                    pauseIntent.setPackage(getContext().getPackageName());
                    pauseIntent.putExtra("downloadId", downloadId);
                    PendingIntent pausePi = PendingIntent.getBroadcast(getContext(), notifId + 20000, pauseIntent, cFlags);
                    b.addAction(new NotificationCompat.Action(android.R.drawable.ic_media_pause, "Pause", pausePi));
                }
                Intent cancelIntent = new Intent(ACTION_CANCEL_DIRECT_DOWNLOAD);
                cancelIntent.setPackage(getContext().getPackageName());
                cancelIntent.putExtra("downloadId", downloadId);
                PendingIntent cancelPi = PendingIntent.getBroadcast(getContext(), notifId + 10000, cancelIntent, cFlags);
                b.addAction(new NotificationCompat.Action(android.R.drawable.ic_menu_close_clear_cancel, "Annuler", cancelPi));
            }
            nm.notify(notifId, b.build());
        } catch (Exception ignored) {
        }
    }

    private void cancelDirectDownloadNotification(String downloadId) {
        if (downloadId == null || downloadId.isEmpty()) return;
        try {
            Integer notifId = directDownloadNotifIds.remove(downloadId);
            NotificationManager nm = (NotificationManager) getContext().getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm != null && notifId != null) {
                nm.cancel(notifId);
            }
        } catch (Exception ignored) {
        }
    }

    private void pauseDirectDownloadInternal(String downloadId) {
        if (downloadId == null || downloadId.trim().isEmpty()) return;
        DirectDownloadState st = directDownloads.get(downloadId);
        if (st == null || st.cancelled.get()) return;
        boolean newlyPaused = st.paused.compareAndSet(false, true);
        if (st.partFile != null && st.partFile.isFile()) {
            st.downloaded = st.partFile.length();
            if (st.total > 0L) {
                st.pct = (int) Math.min(99, Math.round((st.downloaded * 100.0) / st.total));
            }
        }
        saveDirectDownloadMeta(st);
        HttpURLConnection activeConn = directDownloadConns.remove(downloadId);
        if (activeConn != null) {
            downloadExecutor.execute(() -> {
                try { activeConn.disconnect(); } catch (Exception ignored) {}
            });
        }
        try {
            YoutubeDL.getInstance().destroyProcessById(downloadId);
        } catch (Exception ignored) {
        }
        Thread wt = st.workerThread;
        if (wt != null && wt != Thread.currentThread()) {
            try { wt.interrupt(); } catch (Exception ignored) {}
        }
        if (newlyPaused) {
            updateDirectDownloadNotification(downloadId, st.fileName, st.pct, st.total <= 0, false, false, true, "");
            JSObject ev = new JSObject();
            ev.put("downloadId", downloadId);
            ev.put("fileName", st.fileName);
            ev.put("downloaded", st.downloaded);
            ev.put("total", Math.max(0L, st.total));
            ev.put("pct", st.pct);
            ev.put("speedMbps", 0.0);
            ev.put("acceptsRanges", st.acceptsRanges);
            ev.put("status", "paused");
            if (st.fragTotal > 0) {
                ev.put("fragCurrent", st.fragCurrent);
                ev.put("fragTotal", st.fragTotal);
            }
            notifyListeners("directDownloadProgress", ev);
        }
    }

    private void cancelDirectDownloadInternal(String downloadId) {
        if (downloadId == null || downloadId.trim().isEmpty()) return;
        DirectDownloadState st = directDownloads.remove(downloadId);
        if (st != null) {
            st.paused.set(false);
            st.cancelled.set(true);
            Thread wt = st.workerThread;
            if (wt != null && wt != Thread.currentThread()) {
                try { wt.interrupt(); } catch (Exception ignored) {}
            }
        }
        AtomicBoolean flag = directDownloadCancels.get(downloadId);
        if (flag != null) {
            flag.set(true);
        } else {
            directDownloadCancels.put(downloadId, new AtomicBoolean(true));
        }
        HttpURLConnection activeConn = directDownloadConns.remove(downloadId);
        if (activeConn != null) {
            downloadExecutor.execute(() -> {
                try { activeConn.disconnect(); } catch (Exception ignored) {}
            });
        }
        try {
            YoutubeDL.getInstance().destroyProcessById(downloadId);
        } catch (Exception ignored) {
        }
        if (st != null) {
            deleteDirectDownloadFiles(st);
        } else {
            String safeId = sanitizeName(downloadId);
            try {
                File pf = new File(getDirectPartsDir(), safeId + ".part");
                if (pf.exists()) pf.delete();
                File mf = new File(getDirectPartsDir(), safeId + ".meta.json");
                if (mf.exists()) mf.delete();
                File sd = new File(getPlatformPartsRootDir(), safeId);
                if (sd.exists()) deleteRecursive(sd);
            } catch (Exception ignored) {}
        }
        cancelDirectDownloadNotification(downloadId);
        JSObject ev = new JSObject();
        ev.put("downloadId", downloadId);
        ev.put("status", "cancelled");
        ev.put("statusText", "Téléchargement annulé.");
        notifyListeners("directDownloadProgress", ev);
    }

    @PluginMethod
    public void pauseDirectDownload(PluginCall call) {
        String downloadId = call.getString("downloadId", "");
        pauseDirectDownloadInternal(downloadId);
        call.resolve(new JSObject().put("ok", true));
    }

    @PluginMethod
    public void resumeDirectDownload(PluginCall call) {
        String downloadId = call.getString("downloadId", "");
        DirectDownloadState st = directDownloads.get(downloadId);
        if (st == null) {
            call.reject("Téléchargement introuvable pour la reprise.");
            return;
        }
        if (st.isPlatform) {
            runPlatformDownload(st, call, true);
        } else {
            runDirectHttpDownload(st, call, true);
        }
    }

    @PluginMethod
    public void pausePlatformDownload(PluginCall call) {
        pauseDirectDownload(call);
    }

    @PluginMethod
    public void resumePlatformDownload(PluginCall call) {
        String downloadId = call.getString("downloadId", "");
        DirectDownloadState st = directDownloads.get(downloadId);
        if (st == null) {
            call.reject("Téléchargement vidéo introuvable pour la reprise.");
            return;
        }
        runPlatformDownload(st, call, true);
    }

    @PluginMethod
    public void cancelDirectDownload(PluginCall call) {
        String downloadId = call.getString("downloadId", "");
        cancelDirectDownloadInternal(downloadId);
        call.resolve(new JSObject().put("ok", true));
    }

    @PluginMethod
    public void cancelPlatformDownload(PluginCall call) {
        cancelDirectDownload(call);
    }

    private void ensureYoutubeDlInit() throws YoutubeDLException {
        if (ytDlInitialized) {
            return;
        }
        synchronized (ytDlLock) {
            if (ytDlInitialized) {
                return;
            }
            YoutubeDL.getInstance().init(getContext());
            try {
                FFmpeg.getInstance().init(getContext());
            } catch (Exception ignored) {
            }
            ytDlInitialized = true;
        }
    }

    private static boolean isYoutubeUrlString(String url) {
        String low = url != null ? url.toLowerCase() : "";
        return low.contains("youtube.com") || low.contains("youtu.be") || low.contains("music.youtube.com");
    }

    private static boolean isYoutubeRetryableErr(String err) {
        String low = err != null ? err.toLowerCase() : "";
        return low.contains("the page needs to be reloaded")
            || low.contains("page needs to be reloaded")
            || low.contains("sign in to confirm you're not a bot")
            || low.contains("sign in to confirm you\u2019re not a bot")
            || low.contains("requested format is not available")
            || low.contains("format is not available")
            || low.contains("not a bot");
    }

    private static String buildUniversalFormatSelector(String resH) {
        if (resH != null && !resH.trim().isEmpty()) {
            String h = resH.trim();
            return "bestvideo[vcodec^=avc1][height<=" + h + "]+bestaudio[acodec^=mp4a]"
                + "/best[ext=mp4][vcodec^=avc1][height<=" + h + "]"
                + "/best[vcodec^=avc1]"
                + "/best[vcodec!=av01][vcodec!=vp9][vcodec!^=av01][vcodec!^=vp09][vcodec!^=vp9]"
                + "/bestvideo[vcodec!^=av01][vcodec!^=vp09][vcodec!^=vp9][height<=" + h + "]+bestaudio"
                + "/best";
        }
        return "bestvideo[vcodec^=avc1]+bestaudio[acodec^=mp4a]"
            + "/best[ext=mp4][vcodec^=avc1]"
            + "/best[vcodec^=avc1]"
            + "/best[vcodec!=av01][vcodec!=vp9][vcodec!^=av01][vcodec!^=vp09][vcodec!^=vp9]"
            + "/bestvideo[vcodec!^=av01][vcodec!^=vp09][vcodec!^=vp9]+bestaudio"
            + "/best";
    }

    private static class CodecCheckResult {
        final boolean hasVideo;
        final boolean hasAudio;
        final String videoMime;
        final String audioMime;
        final String vcodecLabel;
        final String acodecLabel;
        final boolean isH264;
        final boolean isAac;
        final boolean needsTranscode;

        CodecCheckResult(
            boolean hasVideo,
            boolean hasAudio,
            String videoMime,
            String audioMime,
            String vcodecLabel,
            String acodecLabel,
            boolean isH264,
            boolean isAac
        ) {
            this.hasVideo = hasVideo;
            this.hasAudio = hasAudio;
            this.videoMime = videoMime;
            this.audioMime = audioMime;
            this.vcodecLabel = vcodecLabel;
            this.acodecLabel = acodecLabel;
            this.isH264 = isH264;
            this.isAac = isAac;
            this.needsTranscode = (hasVideo && !isH264) || (hasAudio && !isAac);
        }
    }

    private static class UniversalVideoResult {
        final File file;
        final String vcodec;
        final String acodec;
        final boolean transcoded;
        final String summary;

        UniversalVideoResult(File file, String vcodec, String acodec, boolean transcoded, String summary) {
            this.file = file;
            this.vcodec = vcodec;
            this.acodec = acodec;
            this.transcoded = transcoded;
            this.summary = summary;
        }
    }

    private static String[] parseYtDlpCodecLine(String outText) {
        String vcodec = "";
        String acodec = "";
        if (outText == null || outText.isEmpty()) {
            return new String[]{vcodec, acodec};
        }
        String[] lines = outText.split("\\r?\\n");
        for (String ln : lines) {
            int idx = ln.indexOf(CODEC_PRINT_PREFIX);
            if (idx >= 0) {
                String payload = ln.substring(idx + CODEC_PRINT_PREFIX.length()).trim();
                String[] parts = payload.split("\\|");
                if (parts.length >= 1) vcodec = parts[0].trim();
                if (parts.length >= 2) acodec = parts[1].trim();
            }
        }
        return new String[]{vcodec, acodec};
    }

    private static boolean isH264Hint(String codec) {
        String low = codec == null ? "" : codec.trim().toLowerCase(java.util.Locale.ROOT);
        return low.startsWith("avc1") || low.startsWith("avc3") || low.startsWith("h264") || low.equals("video/avc");
    }

    private static boolean isAacHint(String codec) {
        String low = codec == null ? "" : codec.trim().toLowerCase(java.util.Locale.ROOT);
        return low.startsWith("mp4a") || low.startsWith("aac") || low.equals("audio/mp4a-latm");
    }

    private static boolean isUnsupportedGalleryVideoHint(String codec) {
        String low = codec == null ? "" : codec.trim().toLowerCase(java.util.Locale.ROOT);
        return low.startsWith("av01") || low.startsWith("av1") || low.startsWith("vp09") || low.startsWith("vp9")
            || low.startsWith("vp08") || low.startsWith("vp8") || low.startsWith("hev1") || low.startsWith("hvc1")
            || low.startsWith("hevc") || low.contains("on2.vp9") || low.contains("video/av01");
    }

    private static CodecCheckResult inspectMediaFile(File file, String ytVcodec, String ytAcodec) {
        boolean hasVideo = false;
        boolean hasAudio = false;
        String videoMime = "";
        String audioMime = "";
        MediaExtractor extractor = new MediaExtractor();
        try {
            extractor.setDataSource(file.getAbsolutePath());
            int count = extractor.getTrackCount();
            for (int i = 0; i < count; i++) {
                MediaFormat fmt = extractor.getTrackFormat(i);
                String mime = fmt.getString(MediaFormat.KEY_MIME);
                if (mime == null) continue;
                String low = mime.toLowerCase(java.util.Locale.ROOT);
                if (low.startsWith("video/") && !hasVideo) {
                    hasVideo = true;
                    videoMime = low;
                } else if (low.startsWith("audio/") && !hasAudio) {
                    hasAudio = true;
                    audioMime = low;
                }
            }
        } catch (Exception exc) {
            Log.w(TAG, "MediaExtractor indisponible pour " + file.getName() + ": " + exc.getMessage());
        } finally {
            try {
                extractor.release();
            } catch (Exception ignored) {
            }
        }

        boolean ytHasV = ytVcodec != null && !ytVcodec.isEmpty() && !"none".equalsIgnoreCase(ytVcodec) && !"NA".equalsIgnoreCase(ytVcodec);
        boolean ytHasA = ytAcodec != null && !ytAcodec.isEmpty() && !"none".equalsIgnoreCase(ytAcodec) && !"NA".equalsIgnoreCase(ytAcodec);
        if (!hasVideo && ytHasV) hasVideo = true;
        if (!hasAudio && ytHasA) hasAudio = true;

        boolean isH264;
        if (!videoMime.isEmpty()) {
            isH264 = "video/avc".equals(videoMime);
        } else if (ytHasV) {
            isH264 = isH264Hint(ytVcodec) && !isUnsupportedGalleryVideoHint(ytVcodec);
        } else {
            isH264 = !hasVideo;
        }
        if (isH264 && ytHasV && isUnsupportedGalleryVideoHint(ytVcodec)) {
            isH264 = false;
        }

        boolean isAac;
        if (!audioMime.isEmpty()) {
            isAac = "audio/mp4a-latm".equals(audioMime) || audioMime.contains("aac");
        } else if (ytHasA) {
            isAac = isAacHint(ytAcodec);
        } else {
            isAac = !hasAudio;
        }

        String vLabel = !videoMime.isEmpty() ? videoMime : (ytHasV ? ytVcodec : "none");
        String aLabel = !audioMime.isEmpty() ? audioMime : (ytHasA ? ytAcodec : "none");
        return new CodecCheckResult(hasVideo, hasAudio, videoMime, audioMime, vLabel, aLabel, isH264, isAac);
    }

    private File findBundledFfmpegExecutable() {
        Context ctx = getContext();
        File[] candidates = new File[]{
            new File(ctx.getNoBackupFilesDir(), "youtubedl-android/packages/ffmpeg/usr/bin/ffmpeg"),
            new File(ctx.getFilesDir(), "youtubedl-android/packages/ffmpeg/usr/bin/ffmpeg"),
            new File(ctx.getApplicationInfo().nativeLibraryDir, "libffmpeg.so")
        };
        for (File cand : candidates) {
            if (cand != null && cand.isFile() && cand.canExecute()) {
                return cand;
            }
        }
        for (File cand : candidates) {
            if (cand != null && cand.isFile()) {
                //noinspection ResultOfMethodCallIgnored
                cand.setExecutable(true);
                return cand;
            }
        }
        return null;
    }

    private String buildFfmpegLdLibraryPath() {
        Context ctx = getContext();
        List<String> dirs = new ArrayList<>();
        File nbLib = new File(ctx.getNoBackupFilesDir(), "youtubedl-android/packages/ffmpeg/usr/lib");
        if (nbLib.isDirectory()) dirs.add(nbLib.getAbsolutePath());
        File fLib = new File(ctx.getFilesDir(), "youtubedl-android/packages/ffmpeg/usr/lib");
        if (fLib.isDirectory()) dirs.add(fLib.getAbsolutePath());
        String nativeDir = ctx.getApplicationInfo().nativeLibraryDir;
        if (nativeDir != null && !nativeDir.isEmpty()) dirs.add(nativeDir);
        String existing = System.getenv("LD_LIBRARY_PATH");
        if (existing != null && !existing.isEmpty()) dirs.add(existing);
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < dirs.size(); i++) {
            if (i > 0) sb.append(':');
            sb.append(dirs.get(i));
        }
        return sb.toString();
    }

    private void emitCodecProgress(String downloadId, String statusText, String codecLog, int pct) {
        JSObject ev = new JSObject();
        ev.put("downloadId", downloadId);
        if (pct > 0) ev.put("pct", pct);
        if (statusText != null && !statusText.isEmpty()) ev.put("statusText", statusText);
        if (codecLog != null && !codecLog.isEmpty()) ev.put("codecLog", codecLog);
        notifyListeners("directDownloadProgress", ev);
    }

    private UniversalVideoResult ensureUniversalMp4(
        File inputFile,
        File stagingDir,
        String ytVcodec,
        String ytAcodec,
        String downloadId,
        AtomicBoolean cancelled
    ) {
        CodecCheckResult check = inspectMediaFile(inputFile, ytVcodec, ytAcodec);
        String detectedMsg = "yt-dlp vcodec=" + (ytVcodec == null || ytVcodec.isEmpty() ? "?" : ytVcodec)
            + " acodec=" + (ytAcodec == null || ytAcodec.isEmpty() ? "?" : ytAcodec)
            + " | réel video=" + check.vcodecLabel + " audio=" + check.acodecLabel;
        Log.i(TAG, detectedMsg);
        emitCodecProgress(downloadId, "", detectedMsg, 0);

        if (!check.hasVideo) {
            return new UniversalVideoResult(inputFile, check.vcodecLabel, check.acodecLabel, false, detectedMsg);
        }

        try {
            ensureYoutubeDlInit();
        } catch (Exception ignored) {
        }
        File ffmpegBin = findBundledFfmpegExecutable();
        if (ffmpegBin == null) {
            String warn = detectedMsg + " | ffmpeg embarqué introuvable (fichier conservé tel quel)";
            Log.w(TAG, warn);
            emitCodecProgress(downloadId, "", warn, 0);
            return new UniversalVideoResult(inputFile, check.vcodecLabel, check.acodecLabel, false, warn);
        }

        String baseName = inputFile.getName();
        int dot = baseName.lastIndexOf('.');
        String stem = dot > 0 ? baseName.substring(0, dot) : baseName;
        File outFile = new File(stagingDir, stem + "_universal.mp4");
        if (outFile.exists()) {
            //noinspection ResultOfMethodCallIgnored
            outFile.delete();
        }

        List<String> cmd = new ArrayList<>();
        cmd.add(ffmpegBin.getAbsolutePath());
        cmd.add("-y");
        cmd.add("-i");
        cmd.add(inputFile.getAbsolutePath());
        if (check.needsTranscode) {
            emitCodecProgress(
                downloadId,
                "Conversion vidéo compatible Galerie (H.264 + AAC)…",
                "Reconversion automatique (" + check.vcodecLabel + "/" + check.acodecLabel + " -> H.264/AAC)",
                99
            );
            cmd.add("-c:v");
            cmd.add("libx264");
            cmd.add("-pix_fmt");
            cmd.add("yuv420p");
            cmd.add("-preset");
            cmd.add("veryfast");
            cmd.add("-crf");
            cmd.add("23");
            cmd.add("-c:a");
            cmd.add("aac");
            cmd.add("-b:a");
            cmd.add("128k");
            cmd.add("-movflags");
            cmd.add("+faststart");
        } else {
            emitCodecProgress(
                downloadId,
                "Optimisation MP4 (+faststart)…",
                "Déjà H.264 + AAC — remux rapide (-c copy -movflags +faststart)",
                99
            );
            cmd.add("-c");
            cmd.add("copy");
            cmd.add("-movflags");
            cmd.add("+faststart");
        }
        cmd.add(outFile.getAbsolutePath());

        Process proc = null;
        StringBuilder tailLog = new StringBuilder();
        try {
            ProcessBuilder pb = new ProcessBuilder(cmd);
            pb.redirectErrorStream(true);
            String ldPath = buildFfmpegLdLibraryPath();
            if (!ldPath.isEmpty()) {
                pb.environment().put("LD_LIBRARY_PATH", ldPath);
            }
            proc = pb.start();
            try (BufferedReader br = new BufferedReader(new InputStreamReader(proc.getInputStream(), StandardCharsets.UTF_8))) {
                String ln;
                while ((ln = br.readLine()) != null) {
                    if (cancelled != null && cancelled.get()) {
                        proc.destroy();
                        break;
                    }
                    if (tailLog.length() > 4000) {
                        tailLog.delete(0, tailLog.length() - 2000);
                    }
                    tailLog.append(ln).append('\n');
                }
            }
            int code = proc.waitFor();
            if (code == 0 && outFile.isFile() && outFile.length() > 0) {
                File renamedTarget = new File(stagingDir, stem + ".mp4");
                if (renamedTarget.exists() && !renamedTarget.equals(outFile)) {
                    //noinspection ResultOfMethodCallIgnored
                    renamedTarget.delete();
                }
                if (inputFile.exists() && !inputFile.equals(outFile)) {
                    //noinspection ResultOfMethodCallIgnored
                    inputFile.delete();
                }
                File finalOut = outFile.renameTo(renamedTarget) ? renamedTarget : outFile;
                String finalV = check.needsTranscode ? "h264 (yuv420p)" : check.vcodecLabel;
                String finalA = check.needsTranscode ? "aac (128k)" : check.acodecLabel;
                String summary = check.needsTranscode
                    ? ("Converti en H.264/AAC (depuis " + check.vcodecLabel + "/" + check.acodecLabel + ")")
                    : ("Remux MP4 faststart (H.264/AAC)");
                Log.i(TAG, summary + " -> " + finalOut.getName());
                emitCodecProgress(downloadId, "", summary, 0);
                return new UniversalVideoResult(finalOut, finalV, finalA, check.needsTranscode, summary);
            }
            Log.w(TAG, "ffmpeg exit=" + code + " | " + tailLog.toString());
            String failMsg = detectedMsg + " | ffmpeg code " + code + " (fichier original conservé)";
            emitCodecProgress(downloadId, "", failMsg, 0);
        } catch (Exception exc) {
            Log.w(TAG, "Erreur ffmpeg: " + exc.getMessage());
            emitCodecProgress(downloadId, "", detectedMsg + " | erreur ffmpeg: " + exc.getMessage(), 0);
        } finally {
            if (proc != null) {
                try { proc.destroy(); } catch (Exception ignored) {}
            }
            if (outFile.exists() && !outFile.equals(inputFile) && outFile.length() == 0) {
                //noinspection ResultOfMethodCallIgnored
                outFile.delete();
            }
        }
        return new UniversalVideoResult(inputFile, check.vcodecLabel, check.acodecLabel, false, detectedMsg);
    }

    private static String guessMimeFromName(String fileName) {
        String low = fileName != null ? fileName.toLowerCase() : "";
        if (low.endsWith(".mp4") || low.endsWith(".m4v")) return "video/mp4";
        if (low.endsWith(".mov")) return "video/quicktime";
        if (low.endsWith(".mkv")) return "video/x-matroska";
        if (low.endsWith(".webm")) return "video/webm";
        if (low.endsWith(".avi")) return "video/x-msvideo";
        if (low.endsWith(".jpg") || low.endsWith(".jpeg")) return "image/jpeg";
        if (low.endsWith(".png")) return "image/png";
        if (low.endsWith(".webp")) return "image/webp";
        if (low.endsWith(".gif")) return "image/gif";
        if (low.endsWith(".bmp")) return "image/bmp";
        if (low.endsWith(".heic")) return "image/heic";
        if (low.endsWith(".mp3")) return "audio/mpeg";
        if (low.endsWith(".m4a")) return "audio/mp4";
        if (low.endsWith(".wav")) return "audio/wav";
        if (low.endsWith(".flac")) return "audio/flac";
        if (low.endsWith(".ogg") || low.endsWith(".opus")) return "audio/ogg";
        if (low.endsWith(".aac")) return "audio/aac";
        if (low.endsWith(".pdf")) return "application/pdf";
        if (low.endsWith(".zip")) return "application/zip";
        return "application/octet-stream";
    }

    private static class MediaTarget {
        final Uri uri;
        final String displayPath;

        MediaTarget(Uri uri, String displayPath) {
            this.uri = uri;
            this.displayPath = displayPath;
        }
    }

    private static boolean isVideoFile(String fileName, String mimeType) {
        String low = fileName != null ? fileName.toLowerCase() : "";
        String mt = mimeType != null ? mimeType.toLowerCase() : "";
        return mt.startsWith("video/")
            || low.endsWith(".mp4") || low.endsWith(".mov") || low.endsWith(".mkv")
            || low.endsWith(".webm") || low.endsWith(".m4v") || low.endsWith(".avi");
    }

    private static boolean isImageFile(String fileName, String mimeType) {
        String low = fileName != null ? fileName.toLowerCase() : "";
        String mt = mimeType != null ? mimeType.toLowerCase() : "";
        return mt.startsWith("image/")
            || low.endsWith(".jpg") || low.endsWith(".jpeg") || low.endsWith(".png")
            || low.endsWith(".webp") || low.endsWith(".gif") || low.endsWith(".heic") || low.endsWith(".bmp");
    }

    private static boolean isAudioFile(String fileName, String mimeType) {
        String low = fileName != null ? fileName.toLowerCase() : "";
        String mt = mimeType != null ? mimeType.toLowerCase() : "";
        return mt.startsWith("audio/")
            || low.endsWith(".mp3") || low.endsWith(".m4a") || low.endsWith(".wav")
            || low.endsWith(".flac") || low.endsWith(".ogg") || low.endsWith(".opus") || low.endsWith(".aac");
    }

    private boolean hasLegacyWritePermission() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            return true;
        }
        return ContextCompat.checkSelfPermission(
            getContext(),
            Manifest.permission.WRITE_EXTERNAL_STORAGE
        ) == PackageManager.PERMISSION_GRANTED;
    }

    private boolean hasMediaReadPermissions() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) {
            return true;
        }
        return getPermissionState("mediaVideo") == PermissionState.GRANTED
            && getPermissionState("mediaImages") == PermissionState.GRANTED
            && getPermissionState("mediaAudio") == PermissionState.GRANTED;
    }

    @PluginMethod
    public void ensureMediaPermissions(PluginCall call) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            if (hasMediaReadPermissions()) {
                call.resolve(new JSObject().put("granted", true));
                return;
            }
            requestPermissionForAliases(new String[]{"mediaVideo", "mediaImages", "mediaAudio"}, call, "mediaPermissionsCallback");
            return;
        }
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) {
            if (hasLegacyWritePermission()) {
                call.resolve(new JSObject().put("granted", true));
                return;
            }
            requestPermissionForAlias("legacyStorage", call, "mediaPermissionsCallback");
            return;
        }
        // API 29-32 : MediaStore autorise l'insertion de nos propres fichiers sans permission runtime
        call.resolve(new JSObject().put("granted", true));
    }

    @PermissionCallback
    private void mediaPermissionsCallback(PluginCall call) {
        if (call == null) {
            return;
        }
        boolean granted = (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU)
            ? hasMediaReadPermissions()
            : hasLegacyWritePermission();
        JSObject res = new JSObject();
        res.put("granted", granted);
        if (!granted) {
            res.put("message", "Permission de stockage/médias refusée. Autorisez l'accès dans les paramètres Android pour enregistrer dans la Galerie.");
        }
        call.resolve(res);
    }

    private Uri getMediaCollectionUri(String fileName, String mimeType) {
        if (isVideoFile(fileName, mimeType)) {
            return Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q
                ? MediaStore.Video.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)
                : MediaStore.Video.Media.EXTERNAL_CONTENT_URI;
        }
        if (isImageFile(fileName, mimeType)) {
            return Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q
                ? MediaStore.Images.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)
                : MediaStore.Images.Media.EXTERNAL_CONTENT_URI;
        }
        if (isAudioFile(fileName, mimeType)) {
            return Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q
                ? MediaStore.Audio.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)
                : MediaStore.Audio.Media.EXTERNAL_CONTENT_URI;
        }
        return Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q
            ? MediaStore.Downloads.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)
            : MediaStore.Downloads.EXTERNAL_CONTENT_URI;
    }

    private MediaTarget insertMediaStoreForFile(ContentResolver resolver, String fileName, String mimeType) {
        return insertMediaStoreForFile(resolver, fileName, mimeType, null);
    }

    private MediaTarget insertMediaStoreForFile(ContentResolver resolver, String fileName, String mimeType, StringBuilder errOut) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) {
            return null;
        }
        String safeName = sanitizeName(fileName);
        String effMime = (mimeType == null || mimeType.trim().isEmpty() || "application/octet-stream".equalsIgnoreCase(mimeType.trim()))
            ? guessMimeFromName(safeName)
            : mimeType.trim();

        Uri collection = getMediaCollectionUri(safeName, effMime);
        String baseDir;
        String relDir;
        String displayPrefix;
        if (isVideoFile(safeName, effMime)) {
            baseDir = Environment.DIRECTORY_MOVIES;
            relDir = baseDir + "/NetDrop";
            displayPrefix = "Movies/NetDrop/";
        } else if (isImageFile(safeName, effMime)) {
            baseDir = Environment.DIRECTORY_PICTURES;
            relDir = baseDir + "/NetDrop";
            displayPrefix = "Pictures/NetDrop/";
        } else if (isAudioFile(safeName, effMime)) {
            baseDir = Environment.DIRECTORY_MUSIC;
            relDir = baseDir + "/NetDrop";
            displayPrefix = "Music/NetDrop/";
        } else {
            baseDir = Environment.DIRECTORY_DOWNLOADS;
            relDir = baseDir + "/NetDrop";
            displayPrefix = "Downloads/NetDrop/";
        }

        Uri uri = tryInsertCollection(resolver, collection, safeName, effMime, relDir, errOut);
        if (uri != null) {
            return new MediaTarget(uri, displayPrefix + safeName);
        }
        // Repli dans la racine publique de la même collection (ex. Movies/)
        Uri rootColUri = tryInsertCollection(resolver, collection, safeName, effMime, baseDir, errOut);
        if (rootColUri != null) {
            return new MediaTarget(rootColUri, baseDir + "/" + safeName);
        }
        // Repli public Downloads/NetDrop puis Downloads/
        Uri dlCollection = MediaStore.Downloads.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY);
        Uri dlUri = tryInsertCollection(resolver, dlCollection, safeName, effMime, Environment.DIRECTORY_DOWNLOADS + "/NetDrop", errOut);
        if (dlUri != null) {
            return new MediaTarget(dlUri, "Downloads/NetDrop/" + safeName);
        }
        Uri rootDlUri = tryInsertCollection(resolver, dlCollection, safeName, effMime, Environment.DIRECTORY_DOWNLOADS, errOut);
        if (rootDlUri != null) {
            return new MediaTarget(rootDlUri, "Downloads/" + safeName);
        }
        return null;
    }

    private Uri tryInsertCollection(ContentResolver resolver, Uri collection, String fileName, String mimeType, String relativePath) {
        return tryInsertCollection(resolver, collection, fileName, mimeType, relativePath, null);
    }

    private Uri tryInsertCollection(ContentResolver resolver, Uri collection, String fileName, String mimeType, String relativePath, StringBuilder errOut) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) {
            return null;
        }
        try {
            ContentValues values = new ContentValues();
            values.put(MediaStore.MediaColumns.DISPLAY_NAME, fileName);
            values.put(MediaStore.MediaColumns.MIME_TYPE, mimeType);
            values.put(MediaStore.MediaColumns.RELATIVE_PATH, relativePath);
            values.put(MediaStore.MediaColumns.IS_PENDING, 1);
            return resolver.insert(collection, values);
        } catch (Exception exc) {
            if (errOut != null && errOut.length() == 0) {
                errOut.append(exc.getMessage() != null ? exc.getMessage() : exc.getClass().getSimpleName());
            }
            return null;
        }
    }

    private void finalizeMediaStore(ContentResolver resolver, Uri uri, String mimeType) {
        finalizeMediaStore(resolver, uri, mimeType, "");
    }

    private void finalizeMediaStore(ContentResolver resolver, Uri uri, String mimeType, String displayPath) {
        if (uri == null) {
            return;
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            try {
                ContentValues cv = new ContentValues();
                cv.put(MediaStore.MediaColumns.IS_PENDING, 0);
                resolver.update(uri, cv, null, null);
            } catch (Exception ignored) {
            }
        }
        String scannedAbs = "";
        try (Cursor c = resolver.query(uri, new String[]{MediaStore.MediaColumns.DATA}, null, null, null)) {
            if (c != null && c.moveToFirst()) {
                int idx = c.getColumnIndex(MediaStore.MediaColumns.DATA);
                if (idx >= 0) {
                    String absPath = c.getString(idx);
                    if (absPath != null && !absPath.trim().isEmpty()) {
                        scannedAbs = absPath;
                        scanFileForGallery(new File(absPath), mimeType);
                    }
                }
            }
        } catch (Exception ignored) {
        }
        if (displayPath != null && !displayPath.trim().isEmpty()) {
            try {
                File pubFile = new File(Environment.getExternalStorageDirectory(), displayPath);
                if (!pubFile.getAbsolutePath().equals(scannedAbs)) {
                    scanFileForGallery(pubFile, mimeType);
                }
            } catch (Exception ignored) {
            }
        }
    }

    private void scanFileForGallery(File file, String mimeType) {
        if (file == null || !file.exists()) {
            return;
        }
        try {
            String[] mimes = (mimeType != null && !mimeType.trim().isEmpty()) ? new String[]{mimeType} : null;
            MediaScannerConnection.scanFile(
                getContext(),
                new String[]{file.getAbsolutePath()},
                mimes,
                null
            );
        } catch (Exception ignored) {
        }
    }

    private File getPublicFallbackDirForFile(String fileName, String mimeType) {
        String envType;
        if (isVideoFile(fileName, mimeType)) {
            envType = Environment.DIRECTORY_MOVIES;
        } else if (isImageFile(fileName, mimeType)) {
            envType = Environment.DIRECTORY_PICTURES;
        } else if (isAudioFile(fileName, mimeType)) {
            envType = Environment.DIRECTORY_MUSIC;
        } else {
            envType = Environment.DIRECTORY_DOWNLOADS;
        }
        File root = Environment.getExternalStoragePublicDirectory(envType);
        return new File(root, "NetDrop");
    }

    private static void deleteRecursive(File target) {
        if (target == null || !target.exists()) {
            return;
        }
        if (target.isDirectory()) {
            File[] children = target.listFiles();
            if (children != null) {
                for (File c : children) {
                    deleteRecursive(c);
                }
            }
        }
        //noinspection ResultOfMethodCallIgnored
        target.delete();
    }

    @PluginMethod
    public void downloadPlatformUrl(PluginCall call) {
        String urlStr = call.getString("url", "");
        String quality = call.getString("quality", "best");
        String downloadId = call.getString("downloadId", UUID.randomUUID().toString());
        String refererHdr = call.getString("referer", "");
        String userAgentHdr = call.getString("userAgent", "");
        String cookieHdr = call.getString("cookie", "");
        if (urlStr == null || urlStr.trim().isEmpty()) {
            call.reject("URL manquante.");
            return;
        }
        final String cleanUrl = urlStr.trim();
        final String effQuality = quality != null ? quality.trim().toLowerCase() : "best";
        DirectDownloadState state = new DirectDownloadState(downloadId, cleanUrl, refererHdr, userAgentHdr, cookieHdr, effQuality, true);
        String safeId = sanitizeName(downloadId);
        state.stagingDir = new File(getPlatformPartsRootDir(), safeId);
        state.metaFile = new File(getDirectPartsDir(), safeId + ".meta.json");
        directDownloads.put(downloadId, state);
        saveDirectDownloadMeta(state);
        runPlatformDownload(state, call, false);
    }

    private void runPlatformDownload(DirectDownloadState state, PluginCall call, boolean isResume) {
        if (state == null || state.cancelled.get()) {
            if (call != null) call.reject("Téléchargement annulé.");
            return;
        }
        if (!state.running.compareAndSet(false, true)) {
            if (call != null) call.resolve(new JSObject().put("ok", false).put("alreadyRunning", true));
            return;
        }
        final String downloadId = state.downloadId;
        final String cleanUrl = state.url;
        final String effQuality = state.quality;
        final String refererHdr = state.referer;
        final String userAgentHdr = state.userAgent;
        final String cookieHdr = state.cookie;
        state.paused.set(false);
        AtomicBoolean cancelled = state.cancelled;
        directDownloadCancels.put(downloadId, cancelled);

        downloadExecutor.execute(() -> {
            state.workerThread = Thread.currentThread();
            File stagingDir = state.stagingDir != null ? state.stagingDir : new File(getPlatformPartsRootDir(), sanitizeName(downloadId));
            state.stagingDir = stagingDir;
            boolean keepStagingOnExit = false;
            try {
                JSObject initEv = new JSObject();
                initEv.put("downloadId", downloadId);
                initEv.put("fileName", isResume ? state.fileName : "Initialisation du moteur vidéo…");
                initEv.put("downloaded", state.downloaded);
                initEv.put("total", state.total);
                initEv.put("pct", isResume ? state.pct : 2);
                initEv.put("speedMbps", 0.0);
                initEv.put("status", "downloading");
                notifyListeners("directDownloadProgress", initEv);
                updateDirectDownloadNotification(downloadId, isResume ? state.fileName : "Téléchargement vidéo", isResume ? state.pct : 0, !isResume, false, false, false, "");

                ensureYoutubeDlInit();
                if (cancelled.get()) {
                    throw new Exception("CANCELLED");
                }
                if (state.paused.get()) {
                    throw new Exception("PAUSED");
                }
                if (!isResume && stagingDir.exists()) {
                    deleteRecursive(stagingDir);
                }
                //noinspection ResultOfMethodCallIgnored
                stagingDir.mkdirs();

                String[] ytProfiles = isYoutubeUrlString(cleanUrl)
                    ? new String[]{
                        "default,web_embedded,-tv_downgraded",
                        "web_safari,web_embedded,-tv_downgraded",
                        "android_vr"
                    }
                    : new String[]{""};

                final long[] lastEmitRef = new long[]{0L};
                Exception lastErr = null;
                boolean succeeded = false;
                String reportedVcodec = "";
                String reportedAcodec = "";

                for (int attempt = 0; attempt < ytProfiles.length; attempt++) {
                    if (cancelled.get()) {
                        throw new Exception("CANCELLED");
                    }
                    if (state.paused.get()) {
                        throw new Exception("PAUSED");
                    }
                    YoutubeDLRequest req = new YoutubeDLRequest(cleanUrl);
                    req.addOption("--no-playlist");
                    req.addOption("--no-mtime");
                    req.addOption("--restrict-filenames");
                    req.addOption("--continue");
                    req.addOption("--part");
                    req.addOption("--concurrent-fragments", "6");
                    req.addOption("--retries", "10");
                    req.addOption("--fragment-retries", "10");
                    req.addOption("--no-simulate");
                    req.addOption("--print", "after_move:" + CODEC_PRINT_PREFIX + "%(vcodec)s|%(acodec)s|%(ext)s");
                    req.addOption("-o", new File(stagingDir, "%(title).80B.%(ext)s").getAbsolutePath());

                    Matcher hm = HEIGHT_OPT_PATTERN.matcher(effQuality);
                    if ("mp3".equals(effQuality)) {
                        req.addOption("-x");
                        req.addOption("--audio-format", "mp3");
                        req.addOption("--audio-quality", "0");
                    } else if (hm.find()) {
                        String resH = hm.group(1);
                        req.addOption("-S", FORMAT_SORT_UNIVERSAL);
                        req.addOption("-f", buildUniversalFormatSelector(resH));
                        req.addOption("--merge-output-format", "mp4");
                    } else {
                        req.addOption("-S", FORMAT_SORT_UNIVERSAL);
                        req.addOption("-f", buildUniversalFormatSelector(null));
                        req.addOption("--merge-output-format", "mp4");
                    }

                    if (!ytProfiles[attempt].isEmpty()) {
                        req.addOption("--extractor-args", "youtube:player_client=" + ytProfiles[attempt]);
                    }
                    if (refererHdr != null && !refererHdr.trim().isEmpty()) {
                        req.addOption("--referer", refererHdr.trim());
                    }
                    if (userAgentHdr != null && !userAgentHdr.trim().isEmpty()) {
                        req.addOption("--user-agent", userAgentHdr.trim());
                    }
                    if (cookieHdr != null && !cookieHdr.trim().isEmpty()) {
                        req.addOption("--add-header", "Cookie:" + cookieHdr.trim());
                    }

                    Function3<Float, Long, String, Unit> cb = (progress, etaInSeconds, line) -> {
                        if (cancelled.get() || state.paused.get()) {
                            return Unit.INSTANCE;
                        }
                        long now = System.currentTimeMillis();
                        if (now - lastEmitRef[0] < 250 && (progress == null || progress < 99.0f)) {
                            return Unit.INSTANCE;
                        }
                        lastEmitRef[0] = now;
                        int pct = progress != null ? Math.max(0, Math.min(99, Math.round(progress))) : 0;
                        long totalBytes = state.total;
                        long downloadedBytes = state.downloaded;
                        double speedMbps = 0.0;
                        int fragCurrent = state.fragCurrent;
                        int fragTotal = state.fragTotal;
                        if (line != null && !line.isEmpty()) {
                            Matcher mf = YTDLP_FRAG_PATTERN.matcher(line);
                            if (mf.find()) {
                                try {
                                    fragCurrent = Integer.parseInt(mf.group(1));
                                    fragTotal = Integer.parseInt(mf.group(2));
                                    if (fragTotal > 0) {
                                        int fragPct = Math.max(0, Math.min(99, Math.round((fragCurrent * 100.0f) / fragTotal)));
                                        pct = Math.max(pct, fragPct);
                                    }
                                } catch (Exception ignored) {}
                            }
                            Matcher ms = YTDLP_SIZE_PATTERN.matcher(line);
                            if (ms.find()) {
                                boolean approx = ms.group(1) != null && ms.group(1).contains("~");
                                long est = toBytes(ms.group(2), ms.group(3));
                                // Ignore les estimations HLS aberrantes sur les tout premiers fragments
                                if (!(approx && fragCurrent > 0 && fragCurrent < 5 && est > 2500L * 1024L * 1024L)) {
                                    totalBytes = est;
                                }
                            }
                            Matcher msp = YTDLP_SPEED_PATTERN.matcher(line);
                            if (msp.find()) {
                                long bps = toBytes(msp.group(1), msp.group(2));
                                speedMbps = bps / (1024.0 * 1024.0);
                            }
                        }
                        pct = Math.max(state.pct, pct);
                        if (totalBytes > 0 && pct > 0) {
                            downloadedBytes = Math.round(totalBytes * (pct / 100.0));
                        }
                        state.pct = pct;
                        state.total = totalBytes;
                        state.downloaded = downloadedBytes;
                        state.fragCurrent = fragCurrent;
                        state.fragTotal = fragTotal;
                        JSObject ev = new JSObject();
                        ev.put("downloadId", downloadId);
                        ev.put("pct", pct);
                        ev.put("downloaded", downloadedBytes);
                        ev.put("total", totalBytes);
                        ev.put("speedMbps", speedMbps);
                        ev.put("eta", etaInSeconds != null ? etaInSeconds : -1L);
                        ev.put("status", "downloading");
                        if (fragTotal > 0) {
                            ev.put("fragCurrent", fragCurrent);
                            ev.put("fragTotal", fragTotal);
                        }
                        notifyListeners("directDownloadProgress", ev);
                        updateDirectDownloadNotification(downloadId, state.fileName, pct, totalBytes <= 0, false, false, false, "");
                        return Unit.INSTANCE;
                    };

                    try {
                        YoutubeDLResponse ytResp = YoutubeDL.getInstance().execute(req, downloadId, cb);
                        String[] parsedC = parseYtDlpCodecLine(ytResp != null ? ytResp.getOut() : "");
                        reportedVcodec = parsedC[0];
                        reportedAcodec = parsedC[1];
                        succeeded = true;
                        break;
                    } catch (Exception exc) {
                        lastErr = exc;
                        if (cancelled.get()) {
                            throw new Exception("CANCELLED");
                        }
                        if (state.paused.get()) {
                            throw new Exception("PAUSED");
                        }
                        String msg = exc.getMessage() != null ? exc.getMessage() : "";
                        // Repli immédiat sans AV1/VP9 si le format demandé est indisponible
                        if ((msg.toLowerCase().contains("requested format is not available")
                                || msg.toLowerCase().contains("format is not available"))
                                && !"mp3".equals(effQuality)) {
                            try {
                                YoutubeDLRequest bestReq = new YoutubeDLRequest(cleanUrl);
                                bestReq.addOption("--no-playlist");
                                bestReq.addOption("--no-mtime");
                                bestReq.addOption("--restrict-filenames");
                                bestReq.addOption("--continue");
                                bestReq.addOption("--part");
                                bestReq.addOption("--concurrent-fragments", "6");
                                bestReq.addOption("--retries", "10");
                                bestReq.addOption("--fragment-retries", "10");
                                bestReq.addOption("--no-simulate");
                                bestReq.addOption("--print", "after_move:" + CODEC_PRINT_PREFIX + "%(vcodec)s|%(acodec)s|%(ext)s");
                                bestReq.addOption("-o", new File(stagingDir, "%(title).80B.%(ext)s").getAbsolutePath());
                                bestReq.addOption("-S", FORMAT_SORT_UNIVERSAL);
                                bestReq.addOption("-f", buildUniversalFormatSelector(null));
                                bestReq.addOption("--merge-output-format", "mp4");
                                if (!ytProfiles[attempt].isEmpty()) {
                                    bestReq.addOption("--extractor-args", "youtube:player_client=" + ytProfiles[attempt]);
                                }
                                if (refererHdr != null && !refererHdr.trim().isEmpty()) {
                                    bestReq.addOption("--referer", refererHdr.trim());
                                }
                                if (userAgentHdr != null && !userAgentHdr.trim().isEmpty()) {
                                    bestReq.addOption("--user-agent", userAgentHdr.trim());
                                }
                                if (cookieHdr != null && !cookieHdr.trim().isEmpty()) {
                                    bestReq.addOption("--add-header", "Cookie:" + cookieHdr.trim());
                                }
                                YoutubeDLResponse bestResp = YoutubeDL.getInstance().execute(bestReq, downloadId, cb);
                                String[] parsedC = parseYtDlpCodecLine(bestResp != null ? bestResp.getOut() : "");
                                reportedVcodec = parsedC[0];
                                reportedAcodec = parsedC[1];
                                succeeded = true;
                                break;
                            } catch (Exception bestExc) {
                                lastErr = bestExc;
                                if (cancelled.get()) {
                                    throw new Exception("CANCELLED");
                                }
                                if (state.paused.get()) {
                                    throw new Exception("PAUSED");
                                }
                                msg = bestExc.getMessage() != null ? bestExc.getMessage() : "";
                            }
                        }
                        if (attempt + 1 < ytProfiles.length && isYoutubeRetryableErr(msg)) {
                            continue;
                        }
                        throw lastErr;
                    }
                }

                if (!succeeded) {
                    throw (lastErr != null ? lastErr : new Exception("Échec du téléchargement."));
                }

                File[] files = stagingDir.listFiles();
                File resultFile = null;
                if (files != null) {
                    for (File f : files) {
                        if (f.isFile() && f.length() > 0 && !f.getName().endsWith(".part") && !f.getName().endsWith(".ytdl")) {
                            if (resultFile == null || f.length() > resultFile.length()) {
                                resultFile = f;
                            }
                        }
                    }
                }
                if (resultFile == null) {
                    throw new Exception("Fichier final introuvable après téléchargement.");
                }
                if (cancelled.get()) {
                    throw new Exception("CANCELLED");
                }
                if (state.paused.get()) {
                    throw new Exception("PAUSED");
                }

                UniversalVideoResult univ = null;
                if (!"mp3".equals(effQuality) && isVideoFile(resultFile.getName(), guessMimeFromName(resultFile.getName()))) {
                    univ = ensureUniversalMp4(resultFile, stagingDir, reportedVcodec, reportedAcodec, downloadId, cancelled);
                    resultFile = univ.file;
                }
                if (cancelled.get()) {
                    throw new Exception("CANCELLED");
                }
                if (state.paused.get()) {
                    throw new Exception("PAUSED");
                }

                String finalName = sanitizeName(resultFile.getName());
                String mimeType = guessMimeFromName(finalName);
                String savedPath = "";
                Uri mediaUri = null;
                ContentResolver resolver = getContext().getContentResolver();
                StringBuilder msError = new StringBuilder();

                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    MediaTarget target = insertMediaStoreForFile(resolver, finalName, mimeType, msError);
                    if (target != null) {
                        Uri candidateUri = target.uri;
                        String candidatePath = target.displayPath;
                        try {
                            copyFileToMediaStoreUri(resolver, resultFile, candidateUri);
                            finalizeMediaStore(resolver, candidateUri, mimeType, candidatePath);
                            mediaUri = candidateUri;
                            savedPath = candidatePath;
                        } catch (Exception msErr) {
                            msError.setLength(0);
                            msError.append(msErr.getMessage() != null ? msErr.getMessage() : msErr.getClass().getSimpleName());
                            try {
                                resolver.delete(candidateUri, null, null);
                            } catch (Exception ignored) {
                            }
                            // Repli MediaStore public vers Downloads/NetDrop uniquement (jamais Android/data)
                            Uri dlCol = MediaStore.Downloads.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY);
                            Uri dlUri = tryInsertCollection(
                                resolver,
                                dlCol,
                                finalName,
                                mimeType,
                                Environment.DIRECTORY_DOWNLOADS + "/NetDrop",
                                msError
                            );
                            if (dlUri != null) {
                                try {
                                    copyFileToMediaStoreUri(resolver, resultFile, dlUri);
                                    String dlPath = "Downloads/NetDrop/" + finalName;
                                    finalizeMediaStore(resolver, dlUri, mimeType, dlPath);
                                    mediaUri = dlUri;
                                    savedPath = dlPath;
                                } catch (Exception dlErr) {
                                    msError.setLength(0);
                                    msError.append(dlErr.getMessage() != null ? dlErr.getMessage() : dlErr.getClass().getSimpleName());
                                    try {
                                        resolver.delete(dlUri, null, null);
                                    } catch (Exception ignored) {
                                    }
                                    mediaUri = null;
                                }
                            }
                        }
                    }
                    if (mediaUri == null) {
                        String detail = msError.length() > 0 ? msError.toString() : "MediaStore inaccessible";
                        throw new Exception(
                            "Impossible d'enregistrer dans la Galerie publique (Movies/NetDrop) : " + detail
                            + ". Vérifiez les autorisations Fichiers/Médias de NetDrop dans les paramètres Android."
                        );
                    }
                } else {
                    if (!hasLegacyWritePermission()) {
                        throw new Exception(
                            "Permission d'écriture stockage refusée. Autorisez « Stockage » dans les paramètres Android pour enregistrer dans la Galerie."
                        );
                    }
                    File pubDir = getPublicFallbackDirForFile(finalName, mimeType);
                    if ((!pubDir.exists() && !pubDir.mkdirs()) || !pubDir.canWrite()) {
                        throw new Exception(
                            "Impossible de créer ou écrire dans le dossier public " + pubDir.getAbsolutePath() + "."
                        );
                    }
                    File destFile = makeUniqueFile(pubDir, finalName);
                    try (InputStream is = new FileInputStream(resultFile);
                         OutputStream os = new FileOutputStream(destFile)) {
                        byte[] buf = new byte[64 * 1024];
                        int n;
                        while ((n = is.read(buf)) != -1) {
                            os.write(buf, 0, n);
                        }
                        os.flush();
                    }
                    scanFileForGallery(destFile, mimeType);
                    savedPath = destFile.getAbsolutePath();
                }

                long fileSize = resultFile.length();
                directDownloads.remove(downloadId);
                deleteDirectDownloadFiles(state);
                JSObject res = new JSObject();
                res.put("ok", true);
                res.put("downloadId", downloadId);
                res.put("fileName", finalName);
                res.put("savedPath", savedPath);
                res.put("contentUri", mediaUri != null ? mediaUri.toString() : "");
                res.put("size", fileSize);
                res.put("mimeType", mimeType);
                if (univ != null) {
                    res.put("vcodec", univ.vcodec);
                    res.put("acodec", univ.acodec);
                    res.put("transcoded", univ.transcoded);
                    res.put("codecSummary", univ.summary);
                }
                if (call != null) call.resolve(res);
                updateDirectDownloadNotification(downloadId, finalName, 100, false, true, false, false, "");
            } catch (Exception exc) {
                String msg = exc.getMessage() != null ? exc.getMessage() : "Erreur";
                if ("CANCELLED".equals(msg) || cancelled.get()) {
                    directDownloads.remove(downloadId);
                    deleteDirectDownloadFiles(state);
                    cancelDirectDownloadNotification(downloadId);
                    if (call != null) call.reject("Téléchargement annulé.");
                } else if ("PAUSED".equals(msg) || state.paused.get()) {
                    keepStagingOnExit = true;
                    saveDirectDownloadMeta(state);
                    updateDirectDownloadNotification(downloadId, state.fileName, state.pct, state.total <= 0, false, false, true, "");
                    if (call != null) {
                        JSObject pRes = new JSObject();
                        pRes.put("ok", false);
                        pRes.put("paused", true);
                        pRes.put("downloadId", downloadId);
                        pRes.put("pct", state.pct);
                        pRes.put("downloaded", state.downloaded);
                        pRes.put("total", state.total);
                        call.resolve(pRes);
                    }
                } else {
                    updateDirectDownloadNotification(downloadId, "", 0, false, false, true, false, msg);
                    if (call != null) call.reject("Échec téléchargement : " + msg, exc);
                }
            } finally {
                state.workerThread = null;
                state.running.set(false);
                directDownloadConns.remove(downloadId);
                if (!keepStagingOnExit) {
                    directDownloadCancels.remove(downloadId);
                    deleteRecursive(stagingDir);
                }
            }
        });
    }

    @PluginMethod
    public void downloadDirectUrl(PluginCall call) {
        String urlStr = call.getString("url", "");
        String downloadId = call.getString("downloadId", UUID.randomUUID().toString());
        String refererHdr = call.getString("referer", "");
        String userAgentHdr = call.getString("userAgent", "");
        String cookieHdr = call.getString("cookie", "");
        if (urlStr == null || urlStr.trim().isEmpty()) {
            call.reject("URL manquante.");
            return;
        }
        DirectDownloadState state = new DirectDownloadState(downloadId, urlStr.trim(), refererHdr, userAgentHdr, cookieHdr, "best", false);
        String safeId = sanitizeName(downloadId);
        state.partFile = new File(getDirectPartsDir(), safeId + ".part");
        state.metaFile = new File(getDirectPartsDir(), safeId + ".meta.json");
        directDownloads.put(downloadId, state);
        saveDirectDownloadMeta(state);
        runDirectHttpDownload(state, call, false);
    }

    private static long parseDirectContentRangeStart(String contentRange) {
        if (contentRange == null || contentRange.trim().isEmpty()) return -1L;
        Matcher m = Pattern.compile("bytes\\s+(\\d+)-(\\d+|\\*)/(\\d+|\\*)", Pattern.CASE_INSENSITIVE).matcher(contentRange.trim());
        if (!m.find()) return -1L;
        try { return Long.parseLong(m.group(1)); } catch (Exception ignored) { return -1L; }
    }

    private static long parseDirectContentRangeTotal(String contentRange) {
        if (contentRange == null || contentRange.trim().isEmpty()) return -1L;
        Matcher m = Pattern.compile("bytes\\s+(?:\\d+-\\d+|\\*)/(\\d+)", Pattern.CASE_INSENSITIVE).matcher(contentRange.trim());
        if (!m.find()) return -1L;
        try { return Long.parseLong(m.group(1)); } catch (Exception ignored) { return -1L; }
    }

    private void runDirectHttpDownload(DirectDownloadState state, PluginCall call, boolean isResume) {
        if (state == null || state.cancelled.get()) {
            if (call != null) call.reject("Téléchargement annulé.");
            return;
        }
        if (!state.running.compareAndSet(false, true)) {
            if (call != null) call.resolve(new JSObject().put("ok", false).put("alreadyRunning", true));
            return;
        }
        final String downloadId = state.downloadId;
        state.paused.set(false);
        state.rangeFallback = false;
        state.notice = "";
        AtomicBoolean cancelled = state.cancelled;
        directDownloadCancels.put(downloadId, cancelled);

        downloadExecutor.execute(() -> {
            state.workerThread = Thread.currentThread();
            HttpURLConnection conn = null;
            OutputStream os = null;
            Uri mediaUri = null;
            File fallbackFile = null;
            File directStageDir = null;
            File stagedFile = null;
            ContentResolver resolver = getContext().getContentResolver();
            boolean isMediaStore = false;
            boolean keepPartOnExit = false;
            String savedPath = "";
            UniversalVideoResult univ = null;
            try {
                if (cancelled.get()) throw new Exception("CANCELLED");
                if (state.paused.get()) throw new Exception("PAUSED");
                if (state.partFile == null) {
                    String safeId = sanitizeName(downloadId);
                    state.partFile = new File(getDirectPartsDir(), safeId + ".part");
                    state.metaFile = new File(getDirectPartsDir(), safeId + ".meta.json");
                }
                if (!isResume && state.partFile.exists()) {
                    //noinspection ResultOfMethodCallIgnored
                    state.partFile.delete();
                }

                long existingBytes = state.partFile.isFile() ? state.partFile.length() : 0L;
                String ifRange = (state.etag != null && !state.etag.isEmpty()) ? state.etag : state.lastModified;
                updateDirectDownloadNotification(downloadId, isResume ? state.fileName : "Téléchargement…", isResume ? state.pct : 0, !isResume, false, false, false, "");

                boolean retried416 = false;
                boolean appendMode = false;
                int code = -1;
                while (true) {
                    conn = openWithRedirects(state.url, 6, state.referer, state.userAgent, state.cookie, downloadId, cancelled, existingBytes, ifRange);
                    directDownloadConns.put(downloadId, conn);
                    if (cancelled.get()) throw new Exception("CANCELLED");
                    if (state.paused.get()) throw new Exception("PAUSED");
                    code = conn.getResponseCode();
                    if (code == 416 && existingBytes > 0L && !retried416) {
                        long rangeTotal = parseDirectContentRangeTotal(conn.getHeaderField("Content-Range"));
                        conn.disconnect();
                        if (rangeTotal > 0L && existingBytes == rangeTotal) {
                            state.total = rangeTotal;
                            state.downloaded = existingBytes;
                            code = HttpURLConnection.HTTP_PARTIAL;
                            conn = null;
                            break;
                        }
                        //noinspection ResultOfMethodCallIgnored
                        state.partFile.delete();
                        existingBytes = 0L;
                        retried416 = true;
                        continue;
                    }
                    break;
                }

                String mimeType = state.mimeType;
                String fileName = state.fileName;
                long total = state.total;
                if (conn != null) {
                    if (code == HttpURLConnection.HTTP_PARTIAL) {
                        long crStart = parseDirectContentRangeStart(conn.getHeaderField("Content-Range"));
                        long crTotal = parseDirectContentRangeTotal(conn.getHeaderField("Content-Range"));
                        if (existingBytes > 0L && crStart >= 0L && crStart != existingBytes) {
                            appendMode = false;
                            existingBytes = 0L;
                            state.downloaded = 0L;
                            state.pct = 0;
                            state.acceptsRanges = false;
                            state.rangeFallback = true;
                            state.notice = "Reprise non supportée par ce serveur — redémarrage à 0 %";
                        } else {
                            appendMode = existingBytes > 0L;
                            state.downloaded = existingBytes;
                            state.acceptsRanges = true;
                            if (crTotal > 0L) total = crTotal;
                        }
                    } else if (code == HttpURLConnection.HTTP_OK) {
                        String ar = conn.getHeaderField("Accept-Ranges");
                        state.acceptsRanges = !("none".equalsIgnoreCase(ar != null ? ar.trim() : ""));
                        if (existingBytes > 0L) {
                            state.acceptsRanges = false;
                            state.rangeFallback = true;
                            state.notice = "Reprise non supportée par ce serveur — redémarrage à 0 %";
                            state.downloaded = 0L;
                            state.pct = 0;
                            existingBytes = 0L;
                            appendMode = false;
                        }
                        long cl = conn.getContentLengthLong();
                        if (cl > 0L) total = cl;
                    } else {
                        throw new Exception("Erreur HTTP " + code);
                    }
                    String etag = conn.getHeaderField("ETag");
                    String lm = conn.getHeaderField("Last-Modified");
                    if (etag != null && !etag.trim().isEmpty()) state.etag = etag.trim();
                    if (lm != null && !lm.trim().isEmpty()) state.lastModified = lm.trim();
                    mimeType = conn.getContentType();
                    if (mimeType == null || mimeType.trim().isEmpty()) {
                        mimeType = "application/octet-stream";
                    } else if (mimeType.contains(";")) {
                        mimeType = mimeType.substring(0, mimeType.indexOf(';')).trim();
                    }
                    fileName = extractFilenameFromHeaders(conn.getURL().toString(), conn);
                    state.fileName = fileName;
                    state.mimeType = mimeType;
                    state.total = total;
                    saveDirectDownloadMeta(state);

                    JSObject startEv = new JSObject();
                    startEv.put("downloadId", downloadId);
                    startEv.put("fileName", fileName);
                    startEv.put("downloaded", state.downloaded);
                    startEv.put("total", Math.max(0L, total));
                    startEv.put("pct", state.pct);
                    startEv.put("speedMbps", 0.0);
                    startEv.put("acceptsRanges", state.acceptsRanges);
                    startEv.put("rangeFallback", state.rangeFallback);
                    startEv.put("status", "downloading");
                    if (!state.notice.isEmpty()) startEv.put("statusText", state.notice);
                    notifyListeners("directDownloadProgress", startEv);

                    boolean isDirectVideo = isVideoFile(fileName, mimeType);
                    os = new BufferedOutputStream(new FileOutputStream(state.partFile, appendMode), 256 * 1024);
                    long downloaded = state.downloaded;
                    long sessionStartBytes = downloaded;
                    long startedAt = System.currentTimeMillis();
                    long lastEmit = 0L;
                    byte[] buf = new byte[64 * 1024];
                    try (InputStream is = conn.getInputStream()) {
                        int n;
                        while ((n = is.read(buf)) != -1) {
                            if (cancelled.get()) throw new Exception("CANCELLED");
                            if (state.paused.get()) throw new Exception("PAUSED");
                            os.write(buf, 0, n);
                            downloaded += n;
                            state.downloaded = downloaded;
                            long now = System.currentTimeMillis();
                            if (now - lastEmit >= 200) {
                                lastEmit = now;
                                double elapsedSec = Math.max(0.001, (now - startedAt) / 1000.0);
                                double speedMbps = (Math.max(0L, downloaded - sessionStartBytes) / (1024.0 * 1024.0)) / elapsedSec;
                                int pct = total > 0 ? (int) Math.min(isDirectVideo ? 98 : 100, Math.round((downloaded * 100.0) / total)) : 0;
                                state.pct = pct;
                                JSObject ev = new JSObject();
                                ev.put("downloadId", downloadId);
                                ev.put("fileName", fileName);
                                ev.put("downloaded", downloaded);
                                ev.put("total", Math.max(0L, total));
                                ev.put("pct", pct);
                                ev.put("speedMbps", speedMbps);
                                ev.put("acceptsRanges", state.acceptsRanges);
                                ev.put("status", "downloading");
                                notifyListeners("directDownloadProgress", ev);
                                updateDirectDownloadNotification(downloadId, fileName, pct, total <= 0, false, false, false, "");
                            }
                        }
                    }
                    os.flush();
                    os.close();
                    os = null;
                }

                if (cancelled.get()) throw new Exception("CANCELLED");
                if (state.paused.get()) throw new Exception("PAUSED");

                long downloaded = state.partFile.length();
                boolean isDirectVideo = isVideoFile(fileName, mimeType);
                if (isDirectVideo) {
                    directStageDir = new File(getContext().getCacheDir(), "nd_direct_" + sanitizeName(downloadId));
                    if (directStageDir.exists()) deleteRecursive(directStageDir);
                    //noinspection ResultOfMethodCallIgnored
                    directStageDir.mkdirs();
                    stagedFile = new File(directStageDir, sanitizeName(fileName));
                    try (InputStream fis = new FileInputStream(state.partFile);
                         OutputStream fos = new BufferedOutputStream(new FileOutputStream(stagedFile), 256 * 1024)) {
                        byte[] cbuf = new byte[64 * 1024];
                        int m;
                        while ((m = fis.read(cbuf)) != -1) {
                            if (cancelled.get()) throw new Exception("CANCELLED");
                            fos.write(cbuf, 0, m);
                        }
                        fos.flush();
                    }
                    univ = ensureUniversalMp4(stagedFile, directStageDir, "", "", downloadId, cancelled);
                    if (cancelled.get()) throw new Exception("CANCELLED");
                    stagedFile = univ.file;
                    fileName = sanitizeName(stagedFile.getName());
                    mimeType = guessMimeFromName(fileName);
                    downloaded = stagedFile.length();
                } else {
                    stagedFile = state.partFile;
                }

                StringBuilder msErr = new StringBuilder();
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    MediaTarget target = insertMediaStoreForFile(resolver, fileName, mimeType, msErr);
                    if (target != null) {
                        mediaUri = target.uri;
                        savedPath = target.displayPath;
                        copyFileToMediaStoreUri(resolver, stagedFile, mediaUri);
                        if (cancelled.get()) throw new Exception("CANCELLED");
                        finalizeMediaStore(resolver, mediaUri, mimeType, savedPath);
                        isMediaStore = true;
                    } else {
                        String detail = msErr.length() > 0 ? msErr.toString() : "MediaStore inaccessible";
                        throw new Exception(
                            "Impossible d'enregistrer dans le stockage public (" + detail
                            + "). Vérifiez les autorisations Fichiers/Médias de NetDrop."
                        );
                    }
                } else {
                    if (!hasLegacyWritePermission()) {
                        throw new Exception(
                            "Permission d'écriture stockage refusée. Autorisez « Stockage » dans les paramètres Android."
                        );
                    }
                    File dir = getPublicFallbackDirForFile(fileName, mimeType);
                    if ((!dir.exists() && !dir.mkdirs()) || !dir.canWrite()) {
                        throw new Exception("Impossible de créer ou écrire dans " + dir.getAbsolutePath());
                    }
                    fallbackFile = makeUniqueFile(dir, fileName);
                    byte[] cbuf = new byte[64 * 1024];
                    try (InputStream fis = new FileInputStream(stagedFile);
                         OutputStream fos = new FileOutputStream(fallbackFile)) {
                        int m;
                        while ((m = fis.read(cbuf)) != -1) {
                            if (cancelled.get()) throw new Exception("CANCELLED");
                            fos.write(cbuf, 0, m);
                        }
                        fos.flush();
                    }
                    scanFileForGallery(fallbackFile, mimeType);
                    savedPath = fallbackFile.getAbsolutePath();
                }

                directDownloads.remove(downloadId);
                deleteDirectDownloadFiles(state);
                JSObject res = new JSObject();
                res.put("ok", true);
                res.put("downloadId", downloadId);
                res.put("fileName", fileName);
                res.put("savedPath", savedPath);
                res.put("contentUri", mediaUri != null ? mediaUri.toString() : "");
                res.put("size", downloaded);
                res.put("mimeType", mimeType);
                if (univ != null) {
                    res.put("vcodec", univ.vcodec);
                    res.put("acodec", univ.acodec);
                    res.put("transcoded", univ.transcoded);
                    res.put("codecSummary", univ.summary);
                }
                if (call != null) call.resolve(res);
                updateDirectDownloadNotification(downloadId, fileName, 100, false, true, false, false, "");
            } catch (Exception exc) {
                if (os != null) {
                    try { os.flush(); } catch (Exception ignored) {}
                    try { os.close(); } catch (Exception ignored) {}
                }
                if (isMediaStore && mediaUri != null) {
                    try { resolver.delete(mediaUri, null, null); } catch (Exception ignored) {}
                }
                if (fallbackFile != null && fallbackFile.exists()) {
                    //noinspection ResultOfMethodCallIgnored
                    fallbackFile.delete();
                }
                String msg = exc.getMessage() != null ? exc.getMessage() : "Erreur de téléchargement";
                if ("CANCELLED".equals(msg) || cancelled.get()) {
                    directDownloads.remove(downloadId);
                    deleteDirectDownloadFiles(state);
                    cancelDirectDownloadNotification(downloadId);
                    if (call != null) call.reject("Téléchargement annulé.");
                } else if ("PAUSED".equals(msg) || state.paused.get()) {
                    keepPartOnExit = true;
                    if (state.partFile != null && state.partFile.isFile()) {
                        state.downloaded = state.partFile.length();
                    }
                    if (state.total > 0L) {
                        state.pct = (int) Math.min(99, Math.round((state.downloaded * 100.0) / state.total));
                    }
                    saveDirectDownloadMeta(state);
                    updateDirectDownloadNotification(downloadId, state.fileName, state.pct, state.total <= 0, false, false, true, "");
                    if (call != null) {
                        JSObject pRes = new JSObject();
                        pRes.put("ok", false);
                        pRes.put("paused", true);
                        pRes.put("downloadId", downloadId);
                        pRes.put("fileName", state.fileName);
                        pRes.put("downloaded", state.downloaded);
                        pRes.put("total", state.total);
                        pRes.put("pct", state.pct);
                        call.resolve(pRes);
                    }
                } else {
                    updateDirectDownloadNotification(downloadId, "", 0, false, false, true, false, msg);
                    if (call != null) call.reject("Échec téléchargement direct : " + msg, exc);
                }
            } finally {
                state.workerThread = null;
                state.running.set(false);
                directDownloadConns.remove(downloadId);
                if (!keepPartOnExit) {
                    directDownloadCancels.remove(downloadId);
                }
                if (directStageDir != null) {
                    deleteRecursive(directStageDir);
                }
                if (conn != null) {
                    try { conn.disconnect(); } catch (Exception ignored) {}
                }
            }
        });
    }

    private static void copyFileToMediaStoreUri(ContentResolver resolver, File src, Uri destUri) throws Exception {
        try (InputStream is = new FileInputStream(src);
             OutputStream os = resolver.openOutputStream(destUri, "w")) {
            if (os == null) {
                throw new Exception("Impossible d'ouvrir le flux MediaStore.");
            }
            byte[] buf = new byte[64 * 1024];
            int n;
            while ((n = is.read(buf)) != -1) {
                os.write(buf, 0, n);
            }
            os.flush();
        }
    }

    private static final int MAX_FILENAME_STEM_CHARS = 80;

    private static String sanitizeName(String raw) {
        if (raw == null || raw.trim().isEmpty()) {
            return "fichier";
        }
        String trimmed = raw.trim();
        String stem = trimmed;
        String ext = "";
        int lastDot = trimmed.lastIndexOf('.');
        if (lastDot > 0 && lastDot < trimmed.length() - 1) {
            String candExt = trimmed.substring(lastDot + 1).trim();
            if (candExt.length() <= 10 && candExt.matches("[A-Za-z0-9]+")) {
                stem = trimmed.substring(0, lastDot);
                ext = "." + candExt.toLowerCase();
            }
        }
        // Remplace les caractères interdits / problématiques sur Android FUSE & MediaStore
        // (|, /, \, :, *, ?, ", <, >, ·, retours ligne, tabulations, caractères de contrôle)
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
            cleaned = ext.matches("\\.(mp4|mov|mkv|webm|m4v|avi|mp3|m4a|wav|flac|ogg|opus|aac)")
                ? "video_netdrop"
                : "fichier";
        }
        return cleaned + ext;
    }

    private static File makeUniqueFile(File dir, String fileName) {
        File candidate = new File(dir, fileName);
        if (!candidate.exists()) {
            return candidate;
        }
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

    private Uri tryInsertMediaStore(ContentResolver resolver, String fileName, String mimeType, String relativePath) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) {
            return null;
        }
        try {
            ContentValues values = new ContentValues();
            values.put(MediaStore.Downloads.DISPLAY_NAME, fileName);
            values.put(MediaStore.Downloads.MIME_TYPE, mimeType);
            values.put(MediaStore.Downloads.RELATIVE_PATH, relativePath);
            values.put(MediaStore.Downloads.IS_PENDING, 1);
            return resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
        } catch (Exception ignored) {
            return null;
        }
    }

    @PluginMethod
    public void setKeepScreenOn(PluginCall call) {
        boolean enabled = Boolean.TRUE.equals(call.getBoolean("enabled", false));
        Activity activity = getActivity();
        if (activity == null) {
            call.resolve();
            return;
        }
        activity.runOnUiThread(() -> {
            try {
                if (enabled) {
                    activity.getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
                } else {
                    activity.getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
                }
            } catch (Exception ignored) {
            }
            call.resolve();
        });
    }

    @PluginMethod
    public void readIdentityFile(PluginCall call) {
        try {
            File f = new File(getContext().getFilesDir(), IDENTITY_FILENAME);
            JSObject res = new JSObject();
            if (!f.exists()) {
                res.put("value", "");
                call.resolve(res);
                return;
            }
            try (FileInputStream fis = new FileInputStream(f);
                 ByteArrayOutputStream bos = new ByteArrayOutputStream()) {
                byte[] buf = new byte[4096];
                int n;
                while ((n = fis.read(buf)) != -1) {
                    bos.write(buf, 0, n);
                }
                res.put("value", bos.toString("UTF-8"));
            }
            call.resolve(res);
        } catch (Exception exc) {
            call.reject("Lecture identité impossible : " + exc.getMessage(), exc);
        }
    }

    @PluginMethod
    public void writeIdentityFile(PluginCall call) {
        String value = call.getString("value", "");
        try {
            File dir = getContext().getFilesDir();
            if (!dir.exists()) {
                //noinspection ResultOfMethodCallIgnored
                dir.mkdirs();
            }
            File tmp = new File(dir, IDENTITY_FILENAME + ".tmp");
            File target = new File(dir, IDENTITY_FILENAME);
            try (FileOutputStream fos = new FileOutputStream(tmp)) {
                fos.write((value != null ? value : "").getBytes(StandardCharsets.UTF_8));
                fos.flush();
            }
            if (!tmp.renameTo(target)) {
                try (FileOutputStream fos = new FileOutputStream(target)) {
                    fos.write((value != null ? value : "").getBytes(StandardCharsets.UTF_8));
                    fos.flush();
                }
                //noinspection ResultOfMethodCallIgnored
                tmp.delete();
            }
            JSObject res = new JSObject();
            res.put("ok", true);
            call.resolve(res);
        } catch (Exception exc) {
            call.reject("Écriture identité impossible : " + exc.getMessage(), exc);
        }
    }

    @PluginMethod
    public void copyToClipboard(PluginCall call) {
        String text = call.getString("text", "");
        try {
            ClipboardManager cm = (ClipboardManager) getContext().getSystemService(Context.CLIPBOARD_SERVICE);
            if (cm == null) {
                call.reject("Presse-papiers Android indisponible.");
                return;
            }
            ClipData clip = ClipData.newPlainText("NetDrop", text != null ? text : "");
            cm.setPrimaryClip(clip);
            JSObject res = new JSObject();
            res.put("ok", true);
            call.resolve(res);
        } catch (Exception exc) {
            call.reject("Erreur copie presse-papiers : " + exc.getMessage(), exc);
        }
    }

    @PluginMethod
    public void openFile(PluginCall call) {
        String fileName = sanitizeName(call.getString("fileName", "fichier"));
        String mimeType = call.getString("mimeType", "application/octet-stream");
        if (mimeType == null || mimeType.trim().isEmpty()) {
            mimeType = "application/octet-stream";
        }

        String handleId = UUID.randomUUID().toString();

        // Android 10+ : écriture stricte dans le stockage public via MediaStore
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            ContentResolver resolver = getContext().getContentResolver();
            StringBuilder msError = new StringBuilder();
            MediaTarget target = insertMediaStoreForFile(resolver, fileName, mimeType, msError);
            if (target != null) {
                Uri uri = target.uri;
                String savedPath = target.displayPath;
                try {
                    OutputStream rawOs = resolver.openOutputStream(uri, "w");
                    if (rawOs != null) {
                        OutputStream os = new BufferedOutputStream(rawOs, 256 * 1024);
                        handles.put(handleId, new OpenHandle(os, uri, null, savedPath, "mediastore", true));
                        JSObject res = new JSObject();
                        res.put("handleId", handleId);
                        res.put("savedPath", savedPath);
                        res.put("contentUri", uri.toString());
                        res.put("storageTier", "mediastore");
                        call.resolve(res);
                        return;
                    }
                    resolver.delete(uri, null, null);
                } catch (Exception exc) {
                    msError.setLength(0);
                    msError.append(exc.getMessage() != null ? exc.getMessage() : exc.getClass().getSimpleName());
                    try {
                        resolver.delete(uri, null, null);
                    } catch (Exception ignored2) {
                    }
                }
            }
            String detail = msError.length() > 0 ? msError.toString() : "MediaStore inaccessible";
            call.reject("Impossible d'écrire dans le stockage public (Galerie/NetDrop) : " + detail);
            return;
        }

        // Android <= 9 : dossiers publics (Movies/Pictures/Music/Downloads/NetDrop)
        try {
            if (!hasLegacyWritePermission()) {
                call.reject("Permission d'écriture stockage refusée. Autorisez « Stockage » dans les paramètres Android.");
                return;
            }
            File netdropDir = getPublicFallbackDirForFile(fileName, mimeType);
            if ((netdropDir.exists() || netdropDir.mkdirs()) && netdropDir.canWrite()) {
                File target = makeUniqueFile(netdropDir, fileName);
                OutputStream os = new BufferedOutputStream(new FileOutputStream(target), 256 * 1024);
                String savedPath = target.getAbsolutePath();
                handles.put(handleId, new OpenHandle(os, null, target, savedPath, "downloads", false));
                JSObject res = new JSObject();
                res.put("handleId", handleId);
                res.put("savedPath", savedPath);
                res.put("contentUri", "");
                res.put("storageTier", "downloads");
                call.resolve(res);
                return;
            }
            call.reject("Impossible de créer ou écrire dans le dossier public " + netdropDir.getAbsolutePath() + ".");
        } catch (Exception exc) {
            call.reject("Erreur d'ouverture stockage public : " + exc.getMessage(), exc);
        }
    }

    @PluginMethod
    public void appendChunk(PluginCall call) {
        String handleId = call.getString("handleId", "");
        String base64 = call.getString("base64", "");
        OpenHandle handle = handles.get(handleId);
        if (handle == null) {
            call.reject("Handle de fichier invalide.");
            return;
        }
        try {
            if (base64 != null && !base64.isEmpty()) {
                byte[] bytes = Base64.decode(base64, Base64.DEFAULT);
                handle.stream.write(bytes);
            }
            call.resolve();
        } catch (Exception exc) {
            call.reject("Erreur d'écriture : " + exc.getMessage(), exc);
        }
    }

    @PluginMethod
    public void closeFile(PluginCall call) {
        String handleId = call.getString("handleId", "");
        boolean abort = Boolean.TRUE.equals(call.getBoolean("abort", false));
        OpenHandle handle = handles.remove(handleId);
        if (handle == null) {
            call.resolve(new JSObject());
            return;
        }
        try {
            try {
                handle.stream.flush();
            } catch (Exception ignored) {
            }
            try {
                handle.stream.close();
            } catch (Exception ignored) {
            }

            if (handle.isMediaStore && handle.mediaUri != null) {
                ContentResolver resolver = getContext().getContentResolver();
                if (abort) {
                    resolver.delete(handle.mediaUri, null, null);
                } else {
                    finalizeMediaStore(resolver, handle.mediaUri, guessMimeFromName(handle.savedPath), handle.savedPath);
                }
            } else if (abort && handle.file != null && handle.file.exists()) {
                //noinspection ResultOfMethodCallIgnored
                handle.file.delete();
            } else if (!abort && handle.file != null && handle.file.exists()) {
                scanFileForGallery(handle.file, guessMimeFromName(handle.file.getName()));
            }

            JSObject res = new JSObject();
            res.put("savedPath", handle.savedPath);
            res.put("contentUri", handle.mediaUri != null ? handle.mediaUri.toString() : "");
            res.put("storageTier", handle.storageTier);
            call.resolve(res);
        } catch (Exception exc) {
            call.reject("Erreur de finalisation : " + exc.getMessage(), exc);
        }
    }

    @PluginMethod
    public void saveToDownloads(PluginCall call) {
        String fileName = sanitizeName(call.getString("fileName", "fichier"));
        String mimeType = call.getString("mimeType", "application/octet-stream");
        String base64 = call.getString("base64", "");
        String contentUriStr = call.getString("contentUri", "");
        String savedPath = call.getString("savedPath", "");
        if (mimeType == null || mimeType.trim().isEmpty()) {
            mimeType = "application/octet-stream";
        }

        try {
            if (base64 != null && !base64.isEmpty()) {
                byte[] bytes = Base64.decode(base64, Base64.DEFAULT);
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    ContentResolver resolver = getContext().getContentResolver();
                    StringBuilder msError = new StringBuilder();
                    MediaTarget target = insertMediaStoreForFile(resolver, fileName, mimeType, msError);
                    if (target != null) {
                        try (OutputStream os = resolver.openOutputStream(target.uri, "w")) {
                            if (os != null) {
                                os.write(bytes);
                                os.flush();
                            } else {
                                throw new Exception("Flux MediaStore null.");
                            }
                        }
                        finalizeMediaStore(resolver, target.uri, mimeType, target.displayPath);
                        JSObject res = new JSObject();
                        res.put("ok", true);
                        res.put("savedPath", target.displayPath);
                        res.put("contentUri", target.uri.toString());
                        call.resolve(res);
                        return;
                    }
                    String detail = msError.length() > 0 ? msError.toString() : "MediaStore inaccessible";
                    call.reject("Impossible d'enregistrer dans le stockage public : " + detail);
                    return;
                }
                if (!hasLegacyWritePermission()) {
                    call.reject("Permission d'écriture stockage refusée. Autorisez « Stockage » dans les paramètres Android.");
                    return;
                }
                File netdropDir = getPublicFallbackDirForFile(fileName, mimeType);
                if ((!netdropDir.exists() && !netdropDir.mkdirs()) || !netdropDir.canWrite()) {
                    call.reject("Impossible de créer ou écrire dans " + netdropDir.getAbsolutePath());
                    return;
                }
                File target = makeUniqueFile(netdropDir, fileName);
                try (OutputStream os = new FileOutputStream(target)) {
                    os.write(bytes);
                    os.flush();
                }
                scanFileForGallery(target, mimeType);
                JSObject res = new JSObject();
                res.put("ok", true);
                res.put("savedPath", target.getAbsolutePath());
                res.put("contentUri", "");
                call.resolve(res);
                return;
            }

            // Déjà écrit dans MediaStore public (Movies/Pictures/Music/Downloads)
            if (contentUriStr != null && !contentUriStr.isEmpty() && savedPath != null
                    && (savedPath.startsWith("Downloads/") || savedPath.startsWith("Movies/")
                        || savedPath.startsWith("Pictures/") || savedPath.startsWith("Music/"))) {
                JSObject res = new JSObject();
                res.put("ok", true);
                res.put("savedPath", savedPath);
                res.put("contentUri", contentUriStr);
                call.resolve(res);
                return;
            }

            // Copier vers MediaStore public sur Android 10+
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q && savedPath != null && !savedPath.isEmpty()) {
                File src = new File(savedPath);
                if (src.exists() && src.isFile()) {
                    ContentResolver resolver = getContext().getContentResolver();
                    MediaTarget target = insertMediaStoreForFile(resolver, fileName, mimeType);
                    if (target != null) {
                        copyFileToMediaStoreUri(resolver, src, target.uri);
                        finalizeMediaStore(resolver, target.uri, mimeType, target.displayPath);
                        JSObject res = new JSObject();
                        res.put("ok", true);
                        res.put("savedPath", target.displayPath);
                        res.put("contentUri", target.uri.toString());
                        call.resolve(res);
                        return;
                    }
                }
            }

            if (savedPath != null && !savedPath.isEmpty()) {
                JSObject res = new JSObject();
                res.put("ok", true);
                res.put("savedPath", savedPath);
                res.put("contentUri", contentUriStr != null ? contentUriStr : "");
                call.resolve(res);
                return;
            }
            call.reject("Fichier introuvable pour l'enregistrement.");
        } catch (Exception exc) {
            call.reject("Erreur enregistrement Téléchargements : " + exc.getMessage(), exc);
        }
    }

    private Uri resolveShareUri(String contentUriStr, String savedPath) {
        if (contentUriStr != null && !contentUriStr.isEmpty()) {
            return Uri.parse(contentUriStr);
        }
        if (savedPath != null && !savedPath.isEmpty()) {
            File f = new File(savedPath);
            if (f.exists()) {
                return FileProvider.getUriForFile(
                    getContext(),
                    getContext().getPackageName() + ".fileprovider",
                    f
                );
            }
        }
        return null;
    }

    @PluginMethod
    public void openSavedFile(PluginCall call) {
        String contentUriStr = call.getString("contentUri", "");
        String savedPath = call.getString("savedPath", "");
        String mimeType = call.getString("mimeType", "*/*");
        if (mimeType == null || mimeType.trim().isEmpty()) {
            mimeType = "*/*";
        }
        String lowerMime = mimeType.trim().toLowerCase(Locale.ROOT);
        String lowerPath = savedPath != null ? savedPath.trim().toLowerCase(Locale.ROOT) : "";
        boolean isApk = "application/vnd.android.package-archive".equals(lowerMime) || lowerPath.endsWith(".apk");
        if (isApk) {
            mimeType = "application/vnd.android.package-archive";
        }
        try {
            Uri uri = resolveShareUri(contentUriStr, savedPath);
            if (uri == null) {
                call.reject("Fichier introuvable.");
                return;
            }
            Intent intent = new Intent(Intent.ACTION_VIEW);
            intent.setDataAndType(uri, mimeType);
            intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
            if (isApk) {
                getContext().startActivity(intent);
            } else {
                getContext().startActivity(Intent.createChooser(intent, "Ouvrir avec"));
            }
            call.resolve();
        } catch (Exception exc) {
            call.reject("Aucune application disponible pour ouvrir ce fichier : " + exc.getMessage(), exc);
        }
    }

    @PluginMethod
    public void shareSavedFile(PluginCall call) {
        String contentUriStr = call.getString("contentUri", "");
        String savedPath = call.getString("savedPath", "");
        String mimeType = call.getString("mimeType", "*/*");
        if (mimeType == null || mimeType.trim().isEmpty()) {
            mimeType = "*/*";
        }
        try {
            Uri uri = resolveShareUri(contentUriStr, savedPath);
            if (uri == null) {
                call.reject("Fichier introuvable.");
                return;
            }
            Intent intent = new Intent(Intent.ACTION_SEND);
            intent.setType(mimeType);
            intent.putExtra(Intent.EXTRA_STREAM, uri);
            intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
            getContext().startActivity(Intent.createChooser(intent, "Partager / Enregistrer"));
            call.resolve();
        } catch (Exception exc) {
            call.reject("Partage impossible : " + exc.getMessage(), exc);
        }
    }

    private HttpURLConnection openWithRedirects(String urlStr, int maxRedirects) throws Exception {
        return openWithRedirects(urlStr, maxRedirects, "", "", "");
    }

    private HttpURLConnection openWithRedirects(
        String urlStr,
        int maxRedirects,
        String refererHdr,
        String userAgentHdr,
        String cookieHdr
    ) throws Exception {
        return openWithRedirects(urlStr, maxRedirects, refererHdr, userAgentHdr, cookieHdr, null, null);
    }

    private HttpURLConnection openWithRedirects(
        String urlStr,
        int maxRedirects,
        String refererHdr,
        String userAgentHdr,
        String cookieHdr,
        String downloadId,
        AtomicBoolean cancelled
    ) throws Exception {
        return openWithRedirects(urlStr, maxRedirects, refererHdr, userAgentHdr, cookieHdr, downloadId, cancelled, 0L, "");
    }

    private HttpURLConnection openWithRedirects(
        String urlStr,
        int maxRedirects,
        String refererHdr,
        String userAgentHdr,
        String cookieHdr,
        String downloadId,
        AtomicBoolean cancelled,
        long rangeStart,
        String ifRange
    ) throws Exception {
        String current = urlStr;
        for (int i = 0; i <= maxRedirects; i++) {
            if (cancelled != null && cancelled.get()) {
                throw new Exception("CANCELLED");
            }
            DirectDownloadState st = downloadId != null ? directDownloads.get(downloadId) : null;
            if (st != null && st.paused.get()) {
                throw new Exception("PAUSED");
            }
            HttpURLConnection conn = (HttpURLConnection) new URL(current).openConnection();
            conn.setInstanceFollowRedirects(false);
            conn.setConnectTimeout(15000);
            conn.setReadTimeout(60000);
            String ua = (userAgentHdr != null && !userAgentHdr.trim().isEmpty()) ? userAgentHdr.trim() : "NetDrop-Android";
            conn.setRequestProperty("User-Agent", ua);
            if (rangeStart > 0L) {
                conn.setRequestProperty("Range", "bytes=" + rangeStart + "-");
                if (ifRange != null && !ifRange.trim().isEmpty()) {
                    conn.setRequestProperty("If-Range", ifRange.trim());
                }
            }
            if (refererHdr != null && !refererHdr.trim().isEmpty()) {
                conn.setRequestProperty("Referer", refererHdr.trim());
            }
            if (cookieHdr != null && !cookieHdr.trim().isEmpty()) {
                conn.setRequestProperty("Cookie", cookieHdr.trim());
            }
            if (downloadId != null) {
                directDownloadConns.put(downloadId, conn);
                if (cancelled != null && cancelled.get()) {
                    conn.disconnect();
                    throw new Exception("CANCELLED");
                }
                if (st != null && st.paused.get()) {
                    conn.disconnect();
                    throw new Exception("PAUSED");
                }
            }
            int code = conn.getResponseCode();
            if (code == HttpURLConnection.HTTP_MOVED_PERM
                || code == HttpURLConnection.HTTP_MOVED_TEMP
                || code == HttpURLConnection.HTTP_SEE_OTHER
                || code == 307
                || code == 308) {
                String loc = conn.getHeaderField("Location");
                conn.disconnect();
                if (loc == null || loc.isEmpty()) {
                    throw new Exception("Redirection HTTP sans destination.");
                }
                current = new URL(new URL(current), loc).toString();
                continue;
            }
            return conn;
        }
        throw new Exception("Trop de redirections HTTP.");
    }

    @PluginMethod
    public void downloadAndInstallApk(PluginCall call) {
        String urlStr = call.getString("url", "");
        long expectedSize = call.getLong("expectedSize", 0L);
        if (urlStr == null || urlStr.trim().isEmpty()) {
            call.reject("URL APK manquante.");
            return;
        }

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            if (!getContext().getPackageManager().canRequestPackageInstalls()) {
                try {
                    Intent settingsIntent = new Intent(
                        Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:" + getContext().getPackageName())
                    );
                    settingsIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                    getContext().startActivity(settingsIntent);
                } catch (Exception ignored) {
                }
                JSObject res = new JSObject();
                res.put("status", "permission_required");
                res.put(
                    "message",
                    "Autorisez l'installation d'applications depuis NetDrop dans les paramètres Android, puis appuyez à nouveau sur Mettre à jour."
                );
                call.resolve(res);
                return;
            }
        }

        executor.execute(() -> {
            File updateDir = new File(getContext().getCacheDir(), "updates");
            if (!updateDir.exists() && !updateDir.mkdirs()) {
                call.reject("Impossible de créer le dossier temporaire de mise à jour.");
                return;
            }
            File partFile = new File(updateDir, "NetDrop.apk.part");
            File apkFile = new File(updateDir, "NetDrop.apk");
            if (partFile.exists()) partFile.delete();
            if (apkFile.exists()) apkFile.delete();

            HttpURLConnection conn = null;
            try {
                conn = openWithRedirects(urlStr.trim(), 5);
                int status = conn.getResponseCode();
                if (status != HttpURLConnection.HTTP_OK) {
                    call.reject("Échec du téléchargement HTTP " + status);
                    return;
                }

                long headerLen = conn.getContentLengthLong();
                long total = expectedSize > 0 ? expectedSize : (headerLen > 0 ? headerLen : 0L);
                long downloaded = 0L;
                int lastPercent = -1;

                try (InputStream is = conn.getInputStream();
                     OutputStream os = new FileOutputStream(partFile)) {
                    byte[] buf = new byte[32768];
                    int n;
                    while ((n = is.read(buf)) != -1) {
                        os.write(buf, 0, n);
                        downloaded += n;
                        int pct = total > 0 ? (int) Math.min(100, (downloaded * 100L) / total) : 0;
                        if (pct != lastPercent) {
                            lastPercent = pct;
                            JSObject ev = new JSObject();
                            ev.put("downloaded", downloaded);
                            ev.put("total", total);
                            ev.put("percent", pct);
                            notifyListeners("apkDownloadProgress", ev);
                        }
                    }
                    os.flush();
                }

                if (downloaded <= 0) {
                    partFile.delete();
                    call.reject("Le fichier APK téléchargé est vide.");
                    return;
                }
                if (expectedSize > 0 && downloaded != expectedSize) {
                    partFile.delete();
                    call.reject("Téléchargement incomplet (" + downloaded + " / " + expectedSize + " o).");
                    return;
                }
                if (headerLen > 0 && downloaded != headerLen) {
                    partFile.delete();
                    call.reject("Téléchargement incomplet (" + downloaded + " / " + headerLen + " o).");
                    return;
                }
                byte[] magic = new byte[2];
                try (FileInputStream fis = new FileInputStream(partFile)) {
                    if (fis.read(magic) != 2 || magic[0] != 0x50 || magic[1] != 0x4B) {
                        partFile.delete();
                        call.reject("Le fichier téléchargé n'est pas un APK Android valide.");
                        return;
                    }
                }

                if (!partFile.renameTo(apkFile)) {
                    call.reject("Impossible de finaliser NetDrop.apk.");
                    return;
                }

                JSObject doneEv = new JSObject();
                doneEv.put("downloaded", downloaded);
                doneEv.put("total", downloaded);
                doneEv.put("percent", 100);
                notifyListeners("apkDownloadProgress", doneEv);

                Uri apkUri = FileProvider.getUriForFile(
                    getContext(),
                    getContext().getPackageName() + ".fileprovider",
                    apkFile
                );
                Intent installIntent = new Intent(Intent.ACTION_VIEW);
                installIntent.setDataAndType(apkUri, "application/vnd.android.package-archive");
                installIntent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
                getContext().startActivity(installIntent);

                JSObject res = new JSObject();
                res.put("status", "installing");
                res.put("path", apkFile.getAbsolutePath());
                call.resolve(res);
            } catch (Exception exc) {
                if (partFile.exists()) partFile.delete();
                call.reject("Erreur mise à jour APK : " + exc.getMessage(), exc);
            } finally {
                if (conn != null) conn.disconnect();
            }
        });
    }

    private static String findLocalIpv4() {
        try {
            Enumeration<NetworkInterface> ifaces = NetworkInterface.getNetworkInterfaces();
            String fallback = "";
            for (NetworkInterface nif : Collections.list(ifaces)) {
                if (!nif.isUp() || nif.isLoopback()) continue;
                for (InetAddress addr : Collections.list(nif.getInetAddresses())) {
                    if (addr instanceof Inet4Address && !addr.isLoopbackAddress() && !addr.isLinkLocalAddress()) {
                        String ip = addr.getHostAddress();
                        if (ip != null && ip.startsWith("192.168.")) return ip;
                        if (fallback.isEmpty() && ip != null) fallback = ip;
                    }
                }
            }
            return fallback;
        } catch (Exception ignored) {
            return "";
        }
    }

    @PluginMethod
    public void getLocalIp(PluginCall call) {
        JSObject res = new JSObject();
        res.put("ip", findLocalIpv4());
        call.resolve(res);
    }

    @PluginMethod
    public void discoverLanPeers(PluginCall call) {
        String deviceId = call.getString("deviceId", "");
        String deviceName = call.getString("deviceName", "Android");
        int discoveryPort = call.getInt("discoveryPort", 47890);
        int timeoutMs = call.getInt("timeoutMs", 1600);

        executor.execute(() -> {
            WifiManager.MulticastLock lock = null;
            DatagramSocket socket = null;
            Map<String, JSONObject> found = new LinkedHashMap<>();
            try {
                try {
                    WifiManager wm = (WifiManager) getContext().getApplicationContext().getSystemService(Context.WIFI_SERVICE);
                    if (wm != null) {
                        lock = wm.createMulticastLock("netdrop-lan-discovery");
                        lock.setReferenceCounted(false);
                        lock.acquire();
                    }
                } catch (Exception ignored) {
                }

                socket = new DatagramSocket();
                socket.setBroadcast(true);
                socket.setSoTimeout(300);

                JSONObject probe = new JSONObject();
                probe.put("proto", "netdrop-lan-v1");
                probe.put("type", "discover");
                probe.put("device_id", deviceId != null ? deviceId : "");
                probe.put("device_name", deviceName != null ? deviceName : "Android");
                probe.put("device_type", "mobile");
                probe.put("http_port", 0);
                byte[] probeBytes = probe.toString().getBytes(StandardCharsets.UTF_8);

                try {
                    socket.send(new DatagramPacket(probeBytes, probeBytes.length, InetAddress.getByName("255.255.255.255"), discoveryPort));
                } catch (Exception ignored) {
                }
                try {
                    Enumeration<NetworkInterface> ifaces = NetworkInterface.getNetworkInterfaces();
                    for (NetworkInterface nif : Collections.list(ifaces)) {
                        if (!nif.isUp() || nif.isLoopback()) continue;
                        for (InterfaceAddress ia : nif.getInterfaceAddresses()) {
                            InetAddress bcast = ia.getBroadcast();
                            if (bcast instanceof Inet4Address) {
                                try {
                                    socket.send(new DatagramPacket(probeBytes, probeBytes.length, bcast, discoveryPort));
                                } catch (Exception ignored) {
                                }
                            }
                        }
                    }
                } catch (Exception ignored) {
                }

                long deadline = System.currentTimeMillis() + Math.max(400, timeoutMs);
                byte[] buf = new byte[4096];
                while (System.currentTimeMillis() < deadline) {
                    DatagramPacket pkt = new DatagramPacket(buf, buf.length);
                    try {
                        socket.receive(pkt);
                    } catch (SocketTimeoutException timeoutExc) {
                        continue;
                    }
                    String text = new String(pkt.getData(), pkt.getOffset(), pkt.getLength(), StandardCharsets.UTF_8);
                    try {
                        JSONObject msg = new JSONObject(text);
                        if (!"netdrop-lan-v1".equals(msg.optString("proto"))) continue;
                        String pid = msg.optString("device_id", "").trim();
                        if (pid.isEmpty() || pid.equals(deviceId)) continue;
                        int httpPort = msg.optInt("http_port", 0);
                        if (httpPort <= 0) continue;
                        JSONObject peer = new JSONObject();
                        peer.put("device_id", pid);
                        peer.put("device_name", msg.optString("device_name", pid));
                        peer.put("device_type", msg.optString("device_type", "pc"));
                        peer.put("ip", pkt.getAddress().getHostAddress());
                        peer.put("http_port", httpPort);
                        found.put(pid, peer);
                    } catch (Exception ignored) {
                    }
                }

                JSONArray arr = new JSONArray();
                for (JSONObject p : found.values()) {
                    arr.put(p);
                }
                JSObject res = new JSObject();
                res.put("peers", arr);
                res.put("localIp", findLocalIpv4());
                call.resolve(res);
            } catch (Exception exc) {
                call.reject("Erreur découverte LAN : " + exc.getMessage(), exc);
            } finally {
                if (socket != null) {
                    try { socket.close(); } catch (Exception ignored) {}
                }
                if (lock != null && lock.isHeld()) {
                    try { lock.release(); } catch (Exception ignored) {}
                }
            }
        });
    }

    @PluginMethod
    public void scanNearbyDevices(PluginCall call) {
        String deviceId = call.getString("deviceId", "");
        String deviceName = call.getString("deviceName", "Android");
        String appVersion = call.getString("appVersion", "");
        int udpPort = call.getInt("udpPort", 47892);
        int timeoutMs = call.getInt("timeoutMs", 1600);

        executor.execute(() -> {
            WifiManager.MulticastLock lock = null;
            DatagramSocket socket = null;
            Map<String, JSONObject> found = new LinkedHashMap<>();
            try {
                try {
                    WifiManager wm = (WifiManager) getContext().getApplicationContext().getSystemService(Context.WIFI_SERVICE);
                    if (wm != null) {
                        lock = wm.createMulticastLock("netdrop-nearby-discovery");
                        lock.setReferenceCounted(false);
                        lock.acquire();
                    }
                } catch (Exception ignored) {
                }

                try {
                    socket = new DatagramSocket(udpPort);
                } catch (Exception bindErr) {
                    socket = new DatagramSocket();
                }
                socket.setReuseAddress(true);
                socket.setBroadcast(true);
                socket.setSoTimeout(300);

                JSONObject pktJson = new JSONObject();
                pktJson.put("app", "netdrop");
                pktJson.put("action", "scan");
                pktJson.put("id", deviceId != null ? deviceId : "");
                pktJson.put("name", deviceName != null ? deviceName : "Android");
                pktJson.put("type", "mobile");
                pktJson.put("version", appVersion != null ? appVersion : "");
                pktJson.put("http_port", 0);
                byte[] payload = pktJson.toString().getBytes(StandardCharsets.UTF_8);

                try {
                    socket.send(new DatagramPacket(payload, payload.length, InetAddress.getByName("255.255.255.255"), udpPort));
                } catch (Exception ignored) {
                }
                try {
                    Enumeration<NetworkInterface> ifaces = NetworkInterface.getNetworkInterfaces();
                    for (NetworkInterface nif : Collections.list(ifaces)) {
                        if (!nif.isUp() || nif.isLoopback()) continue;
                        for (InterfaceAddress ia : nif.getInterfaceAddresses()) {
                            InetAddress bcast = ia.getBroadcast();
                            if (bcast instanceof Inet4Address) {
                                try {
                                    socket.send(new DatagramPacket(payload, payload.length, bcast, udpPort));
                                } catch (Exception ignored) {
                                }
                            }
                        }
                    }
                } catch (Exception ignored) {
                }

                long deadline = System.currentTimeMillis() + Math.max(500, timeoutMs);
                byte[] buf = new byte[4096];
                while (System.currentTimeMillis() < deadline) {
                    DatagramPacket pkt = new DatagramPacket(buf, buf.length);
                    try {
                        socket.receive(pkt);
                    } catch (SocketTimeoutException timeoutExc) {
                        continue;
                    }
                    String text = new String(pkt.getData(), pkt.getOffset(), pkt.getLength(), StandardCharsets.UTF_8);
                    try {
                        JSONObject msg = new JSONObject(text);
                        if (!"netdrop".equals(msg.optString("app"))) continue;
                        String pid = msg.optString("id", "").trim();
                        if (pid.isEmpty() || pid.equals(deviceId)) continue;
                        JSONObject dev = new JSONObject();
                        dev.put("id", pid);
                        dev.put("name", msg.optString("name", pid));
                        dev.put("type", msg.optString("type", "pc"));
                        dev.put("version", msg.optString("version", ""));
                        dev.put("http_port", msg.optInt("http_port", 0));
                        dev.put("ip", pkt.getAddress().getHostAddress());
                        dev.put("source", "udp");
                        found.put(pid, dev);
                    } catch (Exception ignored) {
                    }
                }

                JSONArray arr = new JSONArray();
                for (JSONObject d : found.values()) {
                    arr.put(d);
                }
                JSObject res = new JSObject();
                res.put("devices", arr);
                res.put("localIp", findLocalIpv4());
                call.resolve(res);
            } catch (Exception exc) {
                call.reject("Erreur scan à proximité : " + exc.getMessage(), exc);
            } finally {
                if (socket != null) {
                    try { socket.close(); } catch (Exception ignored) {}
                }
                if (lock != null && lock.isHeld()) {
                    try { lock.release(); } catch (Exception ignored) {}
                }
            }
        });
    }

    @PluginMethod
    public void announceNearby(PluginCall call) {
        String deviceId = call.getString("deviceId", "");
        String deviceName = call.getString("deviceName", "Android");
        String appVersion = call.getString("appVersion", "");
        int udpPort = call.getInt("udpPort", 47892);

        executor.execute(() -> {
            DatagramSocket socket = null;
            try {
                socket = new DatagramSocket();
                socket.setBroadcast(true);
                JSONObject pktJson = new JSONObject();
                pktJson.put("app", "netdrop");
                pktJson.put("action", "announce");
                pktJson.put("id", deviceId != null ? deviceId : "");
                pktJson.put("name", deviceName != null ? deviceName : "Android");
                pktJson.put("type", "mobile");
                pktJson.put("version", appVersion != null ? appVersion : "");
                pktJson.put("http_port", 0);
                byte[] payload = pktJson.toString().getBytes(StandardCharsets.UTF_8);

                try {
                    socket.send(new DatagramPacket(payload, payload.length, InetAddress.getByName("255.255.255.255"), udpPort));
                } catch (Exception ignored) {
                }
                try {
                    Enumeration<NetworkInterface> ifaces = NetworkInterface.getNetworkInterfaces();
                    for (NetworkInterface nif : Collections.list(ifaces)) {
                        if (!nif.isUp() || nif.isLoopback()) continue;
                        for (InterfaceAddress ia : nif.getInterfaceAddresses()) {
                            InetAddress bcast = ia.getBroadcast();
                            if (bcast instanceof Inet4Address) {
                                try {
                                    socket.send(new DatagramPacket(payload, payload.length, bcast, udpPort));
                                } catch (Exception ignored) {
                                }
                            }
                        }
                    }
                } catch (Exception ignored) {
                }
                call.resolve(new JSObject().put("ok", true));
            } catch (Exception exc) {
                call.resolve(new JSObject().put("ok", false));
            } finally {
                if (socket != null) {
                    try { socket.close(); } catch (Exception ignored) {}
                }
            }
        });
    }

    @PluginMethod
    public void getDeviceFingerprint(PluginCall call) {
        try {
            Context ctx = getContext();
            String androidId = "";
            try {
                String rawId = Settings.Secure.getString(ctx.getContentResolver(), Settings.Secure.ANDROID_ID);
                if (rawId != null) {
                    androidId = rawId.trim();
                }
            } catch (Exception ignored) {
            }
            StringBuilder sb = new StringBuilder();
            sb.append("aid=").append(androidId);
            sb.append("|brand=").append(Build.BRAND != null ? Build.BRAND : "");
            sb.append("|mfg=").append(Build.MANUFACTURER != null ? Build.MANUFACTURER : "");
            sb.append("|model=").append(Build.MODEL != null ? Build.MODEL : "");
            sb.append("|board=").append(Build.BOARD != null ? Build.BOARD : "");
            sb.append("|hw=").append(Build.HARDWARE != null ? Build.HARDWARE : "");
            sb.append("|dev=").append(Build.DEVICE != null ? Build.DEVICE : "");

            MessageDigest md = MessageDigest.getInstance("SHA-256");
            byte[] digest = md.digest(sb.toString().getBytes(StandardCharsets.UTF_8));
            StringBuilder hex = new StringBuilder(digest.length * 2);
            for (byte b : digest) {
                hex.append(String.format(Locale.US, "%02x", b & 0xff));
            }
            JSObject out = new JSObject();
            out.put("ok", true);
            out.put("fingerprint", hex.toString());
            call.resolve(out);
        } catch (Exception exc) {
            call.reject("Impossible de calculer l'empreinte de l'appareil.", exc);
        }
    }

    @PluginMethod
    public void openExternalUrl(PluginCall call) {
        String url = call.getString("url", "");
        if (url == null || url.trim().isEmpty()) {
            call.reject("URL manquante.");
            return;
        }
        MainActivity.openExternalUrl(getContext(), url);
        call.resolve(new JSObject().put("ok", true));
    }
}
