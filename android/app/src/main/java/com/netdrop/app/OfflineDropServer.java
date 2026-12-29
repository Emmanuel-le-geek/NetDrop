package com.netdrop.app;

import java.io.BufferedInputStream;
import java.io.BufferedOutputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.NetworkInterface;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Enumeration;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Serveur HTTP local 100 % hors-ligne (zéro dépendance externe) pour le transfert
 * direct iPhone (Safari) <-> Android en streaming par blocs de 256 Ko.
 */
public class OfflineDropServer {
    public static final int DEFAULT_PORT = 8787;
    public static final int CHUNK_SIZE = 256 * 1024;
    private static final String TOKEN_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";

    public static class SharedFileInfo {
        public final String id;
        public final String name;
        public final long size;
        public final String mime;

        public SharedFileInfo(String id, String name, long size, String mime) {
            this.id = id;
            this.name = name;
            this.size = Math.max(0L, size);
            this.mime = (mime == null || mime.trim().isEmpty()) ? "application/octet-stream" : mime.trim();
        }
    }

    public interface UploadSink {
        void write(byte[] buffer, int offset, int length) throws IOException;
        String commit() throws IOException;
        void abort();
    }

    public interface Delegate {
        List<SharedFileInfo> listSharedFiles();
        SharedFileInfo getSharedFile(String id);
        InputStream openSharedFile(String id) throws IOException;
        UploadSink createUploadSink(String fileName, String mimeType, long expectedSize) throws IOException;
        void onUploadProgress(String transferId, String fileName, long receivedBytes, long totalBytes, double speedMbps);
        void onUploadComplete(String transferId, String fileName, long totalBytes, String savedPath);
        void onUploadCancelled(String transferId, String fileName, String reason);
    }

    private final Delegate delegate;
    private final SecureRandom random = new SecureRandom();
    private final AtomicBoolean running = new AtomicBoolean(false);
    private volatile ServerSocket serverSocket;
    private volatile ExecutorService executor;
    private volatile String sessionToken = "";
    private volatile int boundPort = 0;

    public OfflineDropServer(Delegate delegate) {
        this.delegate = delegate;
    }

    public boolean isRunning() {
        return running.get() && serverSocket != null && !serverSocket.isClosed();
    }

    public String getToken() {
        return sessionToken;
    }

    public int getPort() {
        return boundPort;
    }

    public synchronized int start(int preferredPort) throws IOException {
        if (isRunning()) {
            return boundPort;
        }
        sessionToken = generateToken(8);
        ServerSocket sock = new ServerSocket();
        sock.setReuseAddress(true);
        try {
            sock.bind(new InetSocketAddress("0.0.0.0", preferredPort > 0 ? preferredPort : DEFAULT_PORT), 32);
        } catch (IOException busy) {
            sock.close();
            sock = new ServerSocket();
            sock.setReuseAddress(true);
            sock.bind(new InetSocketAddress("0.0.0.0", 0), 32);
        }
        serverSocket = sock;
        boundPort = sock.getLocalPort();
        running.set(true);
        executor = Executors.newCachedThreadPool();

        final ServerSocket acceptSock = sock;
        executor.execute(() -> {
            while (running.get() && !acceptSock.isClosed()) {
                try {
                    Socket client = acceptSock.accept();
                    ExecutorService pool = executor;
                    if (pool != null && running.get()) {
                        pool.execute(() -> handleClient(client));
                    } else {
                        safeClose(client);
                    }
                } catch (IOException ignored) {
                    break;
                }
            }
        });
        return boundPort;
    }

    public synchronized void stop() {
        running.set(false);
        ServerSocket sock = serverSocket;
        serverSocket = null;
        if (sock != null) {
            try {
                sock.close();
            } catch (IOException ignored) {
            }
        }
        ExecutorService pool = executor;
        executor = null;
        if (pool != null) {
            pool.shutdownNow();
        }
        boundPort = 0;
    }

    public static String generateToken(int length) {
        SecureRandom sr = new SecureRandom();
        StringBuilder sb = new StringBuilder(length);
        for (int i = 0; i < length; i++) {
            sb.append(TOKEN_ALPHABET.charAt(sr.nextInt(TOKEN_ALPHABET.length())));
        }
        return sb.toString();
    }

    public static String detectBestLocalIp() {
        String bestIp = "";
        int bestScore = -1;
        try {
            Enumeration<NetworkInterface> ifaces = NetworkInterface.getNetworkInterfaces();
            if (ifaces == null) return "";
            while (ifaces.hasMoreElements()) {
                NetworkInterface nif = ifaces.nextElement();
                if (nif == null || !nif.isUp() || nif.isLoopback()) continue;
                String name = nif.getName() == null ? "" : nif.getName().toLowerCase(Locale.ROOT);
                // Ignorer strictement les interfaces mobiles / VPN / virtuelles
                if (name.startsWith("rmnet") || name.startsWith("ccmni") || name.startsWith("pdp")
                        || name.startsWith("tun") || name.startsWith("ppp") || name.startsWith("dummy")
                        || name.startsWith("lo")) {
                    continue;
                }
                for (InetAddress addr : Collections.list(nif.getInetAddresses())) {
                    if (!(addr instanceof Inet4Address) || addr.isLoopbackAddress() || addr.isLinkLocalAddress()) {
                        continue;
                    }
                    String ip = addr.getHostAddress();
                    if (ip == null || ip.startsWith("127.") || ip.startsWith("169.254.")) continue;

                    int score = scoreCandidate(name, ip);
                    if (score > bestScore) {
                        bestScore = score;
                        bestIp = ip;
                    }
                }
            }
        } catch (Exception ignored) {
        }
        return bestIp;
    }

    static int scoreCandidate(String ifaceName, String ip) {
        String name = ifaceName == null ? "" : ifaceName.toLowerCase(Locale.ROOT);
        int score = 10;
        if (name.startsWith("ap") || name.startsWith("wlan1") || name.startsWith("swlan") || name.contains("softap")) {
            score = 100;
        } else if (ip.startsWith("192.168.43.") || ip.startsWith("192.168.137.")) {
            score = 95;
        } else if (name.startsWith("wlan0") || name.startsWith("wlan")) {
            score = 70;
        } else if (name.startsWith("eth")) {
            score = 50;
        }
        if (ip.startsWith("192.168.")) score += 5;
        else if (ip.startsWith("10.")) score += 3;
        else if (isPrivate172(ip)) score += 2;
        return score;
    }

    private static boolean isPrivate172(String ip) {
        if (!ip.startsWith("172.")) return false;
        String[] parts = ip.split("\\.");
        if (parts.length < 2) return false;
        try {
            int second = Integer.parseInt(parts[1]);
            return second >= 16 && second <= 31;
        } catch (NumberFormatException e) {
            return false;
        }
    }

    private void handleClient(Socket socket) {
        try {
            socket.setSoTimeout(30000);
            socket.setReceiveBufferSize(CHUNK_SIZE);
            socket.setSendBufferSize(CHUNK_SIZE);
            BufferedInputStream in = new BufferedInputStream(socket.getInputStream(), 65536);
            BufferedOutputStream out = new BufferedOutputStream(socket.getOutputStream(), 65536);

            String requestLine = readLineAscii(in);
            if (requestLine == null || requestLine.isEmpty()) {
                return;
            }
            String[] parts = requestLine.split(" ");
            if (parts.length < 2) {
                sendSimpleResponse(out, 400, "Bad Request", "text/plain; charset=utf-8", "Requête invalide".getBytes(StandardCharsets.UTF_8));
                return;
            }
            String method = parts[0].toUpperCase(Locale.ROOT);
            String rawTarget = parts[1];

            Map<String, String> headers = new HashMap<>();
            String headerLine;
            int headerCount = 0;
            while ((headerLine = readLineAscii(in)) != null && !headerLine.isEmpty() && headerCount < 100) {
                headerCount++;
                int colon = headerLine.indexOf(':');
                if (colon > 0) {
                    headers.put(headerLine.substring(0, colon).trim().toLowerCase(Locale.ROOT), headerLine.substring(colon + 1).trim());
                }
            }

            String path = rawTarget;
            String query = "";
            int qIdx = rawTarget.indexOf('?');
            if (qIdx >= 0) {
                path = rawTarget.substring(0, qIdx);
                query = rawTarget.substring(qIdx + 1);
            }
            Map<String, String> queryParams = parseQuery(query);

            // Sécurité stricte : jeton obligatoire sur TOUS les endpoints (?token=... ou X-NetDrop-Token)
            String providedToken = queryParams.get("token");
            if (providedToken == null || providedToken.isEmpty()) {
                providedToken = headers.get("x-netdrop-token");
            }
            if (sessionToken.isEmpty() || providedToken == null || !constantTimeEquals(sessionToken, providedToken.trim())) {
                sendSimpleResponse(out, 403, "Forbidden", "text/plain; charset=utf-8", "Accès refusé : jeton invalide.".getBytes(StandardCharsets.UTF_8));
                return;
            }

            if ("GET".equals(method) && "/".equals(path)) {
                byte[] htmlBytes = buildOfflineSafariHtml(sessionToken).getBytes(StandardCharsets.UTF_8);
                sendSimpleResponse(out, 200, "OK", "text/html; charset=utf-8", htmlBytes);
                return;
            }

            if ("GET".equals(method) && "/api/files".equals(path)) {
                handleListFiles(out);
                return;
            }

            if (("GET".equals(method) || "HEAD".equals(method)) && path.startsWith("/api/download/")) {
                String fileId = path.substring("/api/download/".length());
                handleDownload(fileId, headers.get("range"), "HEAD".equals(method), out);
                return;
            }

            if ("POST".equals(method) && "/api/upload".equals(path)) {
                String rawName = queryParams.get("name");
                if (rawName == null || rawName.trim().isEmpty()) {
                    rawName = headers.get("x-file-name");
                }
                String safeName = sanitizeFileName(rawName);
                String mime = headers.get("content-type");
                long contentLen = -1L;
                String clStr = headers.get("content-length");
                if (clStr != null && !clStr.isEmpty()) {
                    try {
                        contentLen = Long.parseLong(clStr.trim());
                    } catch (NumberFormatException ignored) {
                    }
                }
                handleUpload(in, out, safeName, mime, contentLen);
                return;
            }

            sendSimpleResponse(out, 404, "Not Found", "text/plain; charset=utf-8", "Introuvable".getBytes(StandardCharsets.UTF_8));
        } catch (Exception ignored) {
        } finally {
            safeClose(socket);
        }
    }

    private void handleListFiles(OutputStream out) throws IOException {
        List<SharedFileInfo> files = delegate.listSharedFiles();
        StringBuilder sb = new StringBuilder();
        sb.append("{\"files\":[");
        if (files != null) {
            boolean first = true;
            for (SharedFileInfo f : files) {
                if (f == null) continue;
                if (!first) sb.append(',');
                first = false;
                sb.append("{\"id\":\"").append(escapeJson(f.id))
                        .append("\",\"name\":\"").append(escapeJson(f.name))
                        .append("\",\"size\":").append(f.size)
                        .append(",\"mime\":\"").append(escapeJson(f.mime))
                        .append("\"}");
            }
        }
        sb.append("]}");
        sendSimpleResponse(out, 200, "OK", "application/json; charset=utf-8", sb.toString().getBytes(StandardCharsets.UTF_8));
    }

    private void handleDownload(String fileId, String rangeHeader, boolean headOnly, OutputStream out) throws IOException {
        SharedFileInfo info = delegate.getSharedFile(fileId);
        if (info == null) {
            sendSimpleResponse(out, 404, "Not Found", "text/plain; charset=utf-8", "Fichier introuvable".getBytes(StandardCharsets.UTF_8));
            return;
        }
        long total = info.size;
        long start = 0L;
        long end = total > 0 ? total - 1 : -1L;
        boolean partial = false;

        if (rangeHeader != null && rangeHeader.toLowerCase(Locale.ROOT).startsWith("bytes=") && total > 0) {
            String spec = rangeHeader.substring(6).trim();
            int comma = spec.indexOf(',');
            if (comma > 0) spec = spec.substring(0, comma).trim();
            int dash = spec.indexOf('-');
            if (dash >= 0) {
                String sPart = spec.substring(0, dash).trim();
                String ePart = spec.substring(dash + 1).trim();
                try {
                    if (!sPart.isEmpty()) {
                        start = Long.parseLong(sPart);
                        end = ePart.isEmpty() ? (total - 1) : Math.min(total - 1, Long.parseLong(ePart));
                    } else if (!ePart.isEmpty()) {
                        long suffix = Long.parseLong(ePart);
                        start = Math.max(0L, total - suffix);
                        end = total - 1;
                    }
                    if (start < 0 || start >= total || start > end) {
                        String hdr = "HTTP/1.1 416 Range Not Satisfiable\r\n"
                                + "Content-Range: bytes */" + total + "\r\n"
                                + "Content-Length: 0\r\n"
                                + "Connection: close\r\n\r\n";
                        out.write(hdr.getBytes(StandardCharsets.US_ASCII));
                        out.flush();
                        return;
                    }
                    partial = true;
                } catch (NumberFormatException ignored) {
                    partial = false;
                    start = 0L;
                    end = total - 1;
                }
            }
        }

        long contentLen = total > 0 ? (end - start + 1) : -1L;
        String dispName = sanitizeFileName(info.name).replace("\"", "_");
        StringBuilder hdr = new StringBuilder();
        hdr.append("HTTP/1.1 ").append(partial ? "206 Partial Content" : "200 OK").append("\r\n");
        hdr.append("Content-Type: ").append(info.mime).append("\r\n");
        hdr.append("Content-Disposition: attachment; filename=\"").append(dispName).append("\"\r\n");
        hdr.append("Accept-Ranges: bytes\r\n");
        hdr.append("Cache-Control: no-store\r\n");
        if (partial) {
            hdr.append("Content-Range: bytes ").append(start).append('-').append(end).append('/').append(total).append("\r\n");
        }
        if (contentLen >= 0) {
            hdr.append("Content-Length: ").append(contentLen).append("\r\n");
        }
        hdr.append("Connection: close\r\n\r\n");
        out.write(hdr.toString().getBytes(StandardCharsets.US_ASCII));
        out.flush();

        if (headOnly) {
            return;
        }

        try (InputStream fis = delegate.openSharedFile(fileId)) {
            if (fis == null) return;
            long toSkip = start;
            while (toSkip > 0) {
                long skipped = fis.skip(toSkip);
                if (skipped <= 0) {
                    if (fis.read() == -1) break;
                    toSkip--;
                } else {
                    toSkip -= skipped;
                }
            }
            byte[] buf = new byte[CHUNK_SIZE];
            long remaining = contentLen;
            while (remaining != 0) {
                int toRead = (remaining < 0) ? buf.length : (int) Math.min(buf.length, remaining);
                int read = fis.read(buf, 0, toRead);
                if (read == -1) break;
                out.write(buf, 0, read);
                if (remaining > 0) remaining -= read;
            }
            out.flush();
        }
    }

    private void handleUpload(BufferedInputStream in, OutputStream out, String fileName, String mimeType, long expectedLen) throws IOException {
        if (expectedLen < 0) {
            sendSimpleResponse(out, 411, "Length Required", "application/json; charset=utf-8", "{\"ok\":false,\"error\":\"Content-Length requis\"}".getBytes(StandardCharsets.UTF_8));
            return;
        }
        String tid = "off-" + generateToken(6);
        String effMime = (mimeType == null || mimeType.trim().isEmpty()) ? "application/octet-stream" : mimeType.split(";", 2)[0].trim();
        UploadSink sink = delegate.createUploadSink(fileName, effMime, expectedLen);
        byte[] buf = new byte[CHUNK_SIZE];
        long received = 0L;
        long startedNs = System.nanoTime();
        long lastEmitNs = 0L;
        boolean completed = false;
        try {
            while (received < expectedLen) {
                int want = (int) Math.min(buf.length, expectedLen - received);
                int n = in.read(buf, 0, want);
                if (n == -1) {
                    break;
                }
                sink.write(buf, 0, n);
                received += n;
                long nowNs = System.nanoTime();
                if (nowNs - lastEmitNs >= 180_000_000L || received == expectedLen) {
                    lastEmitNs = nowNs;
                    double elapsedSec = Math.max(0.001, (nowNs - startedNs) / 1_000_000_000.0);
                    double mbps = (received / (1024.0 * 1024.0)) / elapsedSec;
                    delegate.onUploadProgress(tid, fileName, received, expectedLen, mbps);
                }
            }
            if (received == expectedLen) {
                String savedPath = sink.commit();
                completed = true;
                delegate.onUploadComplete(tid, fileName, received, savedPath);
                String okJson = "{\"ok\":true,\"name\":\"" + escapeJson(fileName) + "\",\"size\":" + received + ",\"saved\":\"" + escapeJson(savedPath) + "\"}";
                sendSimpleResponse(out, 200, "OK", "application/json; charset=utf-8", okJson.getBytes(StandardCharsets.UTF_8));
            } else {
                sink.abort();
                delegate.onUploadCancelled(tid, fileName, "Upload interrompu");
                sendSimpleResponse(out, 400, "Bad Request", "application/json; charset=utf-8", "{\"ok\":false,\"error\":\"Transfert interrompu\"}".getBytes(StandardCharsets.UTF_8));
            }
        } catch (IOException ioe) {
            if (!completed) {
                sink.abort();
                delegate.onUploadCancelled(tid, fileName, "Annulé");
            }
            throw ioe;
        }
    }

    private static void sendSimpleResponse(OutputStream out, int code, String reason, String contentType, byte[] body) throws IOException {
        byte[] payload = body == null ? new byte[0] : body;
        String hdr = "HTTP/1.1 " + code + " " + reason + "\r\n"
                + "Content-Type: " + contentType + "\r\n"
                + "Content-Length: " + payload.length + "\r\n"
                + "Cache-Control: no-store\r\n"
                + "Connection: close\r\n\r\n";
        out.write(hdr.getBytes(StandardCharsets.US_ASCII));
        if (payload.length > 0) {
            out.write(payload);
        }
        out.flush();
    }

    private static String readLineAscii(InputStream in) throws IOException {
        ByteArrayOutputStream baos = new ByteArrayOutputStream(128);
        int b;
        boolean gotAny = false;
        while ((b = in.read()) != -1) {
            gotAny = true;
            if (b == '\n') break;
            if (b != '\r') baos.write(b);
            if (baos.size() > 8192) throw new IOException("Line too long");
        }
        if (!gotAny) return null;
        return new String(baos.toByteArray(), StandardCharsets.US_ASCII);
    }

    static Map<String, String> parseQuery(String query) {
        Map<String, String> map = new LinkedHashMap<>();
        if (query == null || query.isEmpty()) return map;
        for (String pair : query.split("&")) {
            int eq = pair.indexOf('=');
            try {
                if (eq > 0) {
                    String k = URLDecoder.decode(pair.substring(0, eq), "UTF-8");
                    String v = URLDecoder.decode(pair.substring(eq + 1), "UTF-8");
                    map.put(k, v);
                } else if (!pair.isEmpty()) {
                    map.put(URLDecoder.decode(pair, "UTF-8"), "");
                }
            } catch (Exception ignored) {
            }
        }
        return map;
    }

    public static String sanitizeFileName(String raw) {
        String s = raw == null ? "" : raw.trim();
        int slash = Math.max(s.lastIndexOf('/'), s.lastIndexOf('\\'));
        if (slash >= 0) s = s.substring(slash + 1);
        s = s.replaceAll("[\\r\\n\\t\\x00-\\x1F<>:\"|?*]", "_").trim();
        if (s.isEmpty() || ".".equals(s) || "..".equals(s)) {
            return "fichier_" + System.currentTimeMillis() + ".bin";
        }
        return s.length() > 140 ? s.substring(s.length() - 140) : s;
    }

    private static boolean constantTimeEquals(String a, String b) {
        if (a == null || b == null || a.length() != b.length()) return false;
        int diff = 0;
        for (int i = 0; i < a.length(); i++) {
            diff |= a.charAt(i) ^ b.charAt(i);
        }
        return diff == 0;
    }

    private static String escapeJson(String s) {
        if (s == null) return "";
        StringBuilder sb = new StringBuilder(s.length() + 8);
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '"': sb.append("\\\""); break;
                case '\\': sb.append("\\\\"); break;
                case '\b': sb.append("\\b"); break;
                case '\f': sb.append("\\f"); break;
                case '\n': sb.append("\\n"); break;
                case '\r': sb.append("\\r"); break;
                case '\t': sb.append("\\t"); break;
                default:
                    if (c < 0x20) sb.append(String.format(Locale.ROOT, "\\u%04x", (int) c));
                    else sb.append(c);
            }
        }
        return sb.toString();
    }

    private static void safeClose(Socket s) {
        if (s != null) {
            try { s.close(); } catch (IOException ignored) {}
        }
    }

    /** Page HTML/CSS/JS 100 % autonome (zéro CDN, zéro police externe) pour Safari iOS hors-ligne. */
    public static String buildOfflineSafariHtml(String token) {
        String safeTok = escapeJson(token);
        return "<!DOCTYPE html>\n"
            + "<html lang=\"fr\">\n"
            + "<head>\n"
            + "<meta charset=\"UTF-8\" />\n"
            + "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no, viewport-fit=cover\" />\n"
            + "<title>NetDrop — Hors-ligne</title>\n"
            + "<style>\n"
            + "  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }\n"
            + "  body { margin:0; background:#0B0F17; color:#F1F5F9; font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif; min-height:100vh; }\n"
            + "  .wrap { max-width:520px; margin:0 auto; padding:18px 16px 32px; display:flex; flex-direction:column; gap:14px; }\n"
            + "  .hdr { display:flex; align-items:center; justify-content:space-between; }\n"
            + "  .brand { font-size:20px; font-weight:700; letter-spacing:-0.02em; }\n"
            + "  .badge { padding:5px 10px; border-radius:999px; font-size:11.5px; font-weight:700; background:rgba(16,185,129,0.14); border:1px solid rgba(16,185,129,0.45); color:#6EE7B7; }\n"
            + "  .card { background:#121826; border:1px solid #1E293B; border-radius:14px; padding:16px; display:flex; flex-direction:column; gap:10px; }\n"
            + "  h2 { margin:0; font-size:15px; font-weight:700; }\n"
            + "  .sub { font-size:12px; color:#94A3B8; }\n"
            + "  .file-row { display:flex; align-items:center; justify-content:space-between; gap:10px; padding:10px 12px; border-radius:10px; background:#182235; border:1px solid #243047; }\n"
            + "  .file-meta { min-width:0; flex:1; }\n"
            + "  .file-name { font-size:13px; font-weight:600; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }\n"
            + "  .btn { display:inline-flex; align-items:center; justify-content:center; border:none; border-radius:10px; padding:8px 13px; font-size:12.5px; font-weight:700; cursor:pointer; text-decoration:none; white-space:nowrap; flex-shrink:0; }\n"
            + "  .btn-primary { background:#3B82F6; color:#FFFFFF; }\n"
            + "  .btn-danger { background:rgba(239,68,68,0.14); border:1px solid rgba(239,68,68,0.5); color:#FCA5A5; }\n"
            + "  .btn-pick { width:100%; min-height:50px; border-radius:12px; font-size:15px; }\n"
            + "  .tx-box { padding:10px 12px; border-radius:10px; background:#182235; border:1px solid #243047; display:flex; flex-direction:column; gap:6px; }\n"
            + "  .tx-top { display:flex; align-items:center; justify-content:space-between; gap:8px; }\n"
            + "  .track { height:7px; background:#0B1220; border-radius:999px; overflow:hidden; }\n"
            + "  .fill { height:100%; width:0%; background:#3B82F6; }\n"
            + "  .fill.done { background:#10B981; }\n"
            + "  .fill.err { background:#EF4444; }\n"
            + "  .empty { text-align:center; font-size:12.5px; color:#94A3B8; padding:8px 0; }\n"
            + "  .sr-only { position:absolute; width:1px; height:1px; overflow:hidden; clip:rect(0,0,0,0); }\n"
            + "</style>\n"
            + "</head>\n"
            + "<body>\n"
            + "<div class=\"wrap\">\n"
            + "  <div class=\"hdr\">\n"
            + "    <div><div class=\"brand\">NetDrop</div><div class=\"sub\">Transfert local sans Internet</div></div>\n"
            + "    <span class=\"badge\">Hors-ligne</span>\n"
            + "  </div>\n"
            + "  <section class=\"card\">\n"
            + "    <h2>Recevoir depuis Android</h2>\n"
            + "    <div id=\"files-list\"><div class=\"empty\">Aucun fichier partagé pour le moment.</div></div>\n"
            + "  </section>\n"
            + "  <section class=\"card\">\n"
            + "    <h2>Envoyer vers Android</h2>\n"
            + "    <label class=\"btn btn-primary btn-pick\" for=\"up-input\">Choisir photos, vidéos ou fichiers</label>\n"
            + "    <input id=\"up-input\" type=\"file\" multiple class=\"sr-only\" />\n"
            + "    <div id=\"up-list\"></div>\n"
            + "  </section>\n"
            + "</div>\n"
            + "<script>\n"
            + "(function () {\n"
            + "  var TOKEN = \"" + safeTok + "\";\n"
            + "  var filesList = document.getElementById('files-list');\n"
            + "  var upInput = document.getElementById('up-input');\n"
            + "  var upList = document.getElementById('up-list');\n"
            + "  function fmt(b) {\n"
            + "    if (!b || b < 1024) return (b || 0) + ' o';\n"
            + "    if (b < 1048576) return (b / 1024).toFixed(1) + ' Ko';\n"
            + "    if (b < 1073741824) return (b / 1048576).toFixed(2) + ' Mo';\n"
            + "    return (b / 1073741824).toFixed(2) + ' Go';\n"
            + "  }\n"
            + "  function esc(s) { return String(s || '').replace(/[&<>\"']/g, function (c) { return ({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'})[c]; }); }\n"
            + "  function refreshFiles() {\n"
            + "    var x = new XMLHttpRequest();\n"
            + "    x.open('GET', '/api/files?token=' + encodeURIComponent(TOKEN), true);\n"
            + "    x.onload = function () {\n"
            + "      if (x.status !== 200) return;\n"
            + "      try {\n"
            + "        var d = JSON.parse(x.responseText);\n"
            + "        var arr = d.files || [];\n"
            + "        if (!arr.length) { filesList.innerHTML = '<div class=\"empty\">Aucun fichier partagé pour le moment.</div>'; return; }\n"
            + "        filesList.innerHTML = '';\n"
            + "        arr.forEach(function (f) {\n"
            + "          var row = document.createElement('div');\n"
            + "          row.className = 'file-row';\n"
            + "          var href = '/api/download/' + encodeURIComponent(f.id) + '?token=' + encodeURIComponent(TOKEN);\n"
            + "          row.innerHTML = '<div class=\"file-meta\"><div class=\"file-name\">' + esc(f.name) + '</div><div class=\"sub\">' + fmt(f.size) + '</div></div><a class=\"btn btn-primary\" href=\"' + href + '\">Télécharger</a>';\n"
            + "          filesList.appendChild(row);\n"
            + "        });\n"
            + "      } catch (_e) {}\n"
            + "    };\n"
            + "    x.send();\n"
            + "  }\n"
            + "  function uploadFile(file) {\n"
            + "    var box = document.createElement('div');\n"
            + "    box.className = 'tx-box';\n"
            + "    box.innerHTML = '<div class=\"tx-top\"><div class=\"file-name\">' + esc(file.name) + '</div><button type=\"button\" class=\"btn btn-danger\">Annuler</button></div><div class=\"track\"><div class=\"fill\"></div></div><div class=\"sub\">Préparation…</div>';\n"
            + "    upList.insertBefore(box, upList.firstChild);\n"
            + "    var btn = box.querySelector('button');\n"
            + "    var fill = box.querySelector('.fill');\n"
            + "    var meta = box.querySelector('.sub');\n"
            + "    var xhr = new XMLHttpRequest();\n"
            + "    var t0 = Date.now();\n"
            + "    var url = '/api/upload?token=' + encodeURIComponent(TOKEN) + '&name=' + encodeURIComponent(file.name);\n"
            + "    xhr.open('POST', url, true);\n"
            + "    xhr.setRequestHeader('Content-Type', file.type || 'application/octet-stream');\n"
            + "    xhr.upload.onprogress = function (ev) {\n"
            + "      if (!ev.lengthComputable) return;\n"
            + "      var pct = Math.min(100, (ev.loaded * 100) / ev.total);\n"
            + "      var sec = Math.max(0.05, (Date.now() - t0) / 1000);\n"
            + "      fill.style.width = pct.toFixed(1) + '%';\n"
            + "      meta.textContent = pct.toFixed(0) + '% • ' + fmt(ev.loaded) + ' / ' + fmt(ev.total) + ' • ' + ((ev.loaded / 1048576) / sec).toFixed(2) + ' Mo/s';\n"
            + "    };\n"
            + "    xhr.onload = function () {\n"
            + "      btn.style.display = 'none';\n"
            + "      if (xhr.status >= 200 && xhr.status < 300) { fill.style.width = '100%'; fill.className = 'fill done'; meta.textContent = 'Envoyé • ' + fmt(file.size); }\n"
            + "      else { fill.className = 'fill err'; meta.textContent = 'Erreur (' + xhr.status + ')'; }\n"
            + "    };\n"
            + "    xhr.onerror = function () { btn.style.display = 'none'; fill.className = 'fill err'; meta.textContent = 'Connexion interrompue'; };\n"
            + "    xhr.onabort = function () { btn.style.display = 'none'; fill.className = 'fill err'; meta.textContent = 'Annulé'; };\n"
            + "    btn.onclick = function () { xhr.abort(); };\n"
            + "    xhr.send(file);\n"
            + "  }\n"
            + "  upInput.addEventListener('change', function () {\n"
            + "    var list = Array.prototype.slice.call(upInput.files || []);\n"
            + "    upInput.value = '';\n"
            + "    list.forEach(uploadFile);\n"
            + "  });\n"
            + "  refreshFiles();\n"
            + "  setInterval(refreshFiles, 2000);\n"
            + "})();\n"
            + "</script>\n"
            + "</body>\n"
            + "</html>";
    }
}
