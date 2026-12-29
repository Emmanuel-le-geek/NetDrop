package com.netdrop.app;

import static org.junit.Assert.assertArrayEquals;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.Random;
import java.util.concurrent.atomic.AtomicBoolean;
import org.junit.Test;

public class OfflineDropServerTest {
    private static String sha256(byte[] data) throws Exception {
        MessageDigest md = MessageDigest.getInstance("SHA-256");
        byte[] digest = md.digest(data);
        StringBuilder sb = new StringBuilder();
        for (byte b : digest) sb.append(String.format("%02x", b));
        return sb.toString();
    }

    @Test
    public void testTokenGateRangeDownloadUploadAndStop() throws Exception {
        byte[] sharedBytes = new byte[600 * 1024];
        new Random(42).nextBytes(sharedBytes);
        OfflineDropServer.SharedFileInfo info = new OfflineDropServer.SharedFileInfo("f1", "video.mp4", sharedBytes.length, "video/mp4");

        ByteArrayOutputStream uploaded = new ByteArrayOutputStream();
        AtomicBoolean aborted = new AtomicBoolean(false);
        AtomicBoolean committed = new AtomicBoolean(false);

        OfflineDropServer srv = new OfflineDropServer(new OfflineDropServer.Delegate() {
            @Override public List<OfflineDropServer.SharedFileInfo> listSharedFiles() { return Collections.singletonList(info); }
            @Override public OfflineDropServer.SharedFileInfo getSharedFile(String id) { return "f1".equals(id) ? info : null; }
            @Override public InputStream openSharedFile(String id) { return new ByteArrayInputStream(sharedBytes); }
            @Override public OfflineDropServer.UploadSink createUploadSink(String fileName, String mimeType, long expectedSize) {
                uploaded.reset();
                aborted.set(false);
                committed.set(false);
                return new OfflineDropServer.UploadSink() {
                    @Override public void write(byte[] b, int o, int l) { uploaded.write(b, o, l); }
                    @Override public String commit() { committed.set(true); return "Downloads/NetDrop/" + fileName; }
                    @Override public void abort() { aborted.set(true); uploaded.reset(); }
                };
            }
            @Override public void onUploadProgress(String t, String f, long r, long tot, double s) {}
            @Override public void onUploadComplete(String t, String f, long tot, String sp) {}
            @Override public void onUploadCancelled(String t, String f, String reason) {}
        });

        int port = srv.start(0);
        String tok = srv.getToken();
        try {
            // 1) Rejet 403 sans jeton
            HttpURLConnection c403 = (HttpURLConnection) new URL("http://127.0.0.1:" + port + "/api/files").openConnection();
            assertEquals(403, c403.getResponseCode());
            c403.disconnect();

            // 2) Range download 206 Partial Content
            HttpURLConnection cRange = (HttpURLConnection) new URL("http://127.0.0.1:" + port + "/api/download/f1?token=" + tok).openConnection();
            cRange.setRequestProperty("Range", "bytes=1024-5119");
            assertEquals(206, cRange.getResponseCode());
            byte[] slice = readAll(cRange.getInputStream());
            assertArrayEquals(Arrays.copyOfRange(sharedBytes, 1024, 5120), slice);
            cRange.disconnect();

            // 3) Upload streamé + SHA-256 exact
            HttpURLConnection cUp = (HttpURLConnection) new URL("http://127.0.0.1:" + port + "/api/upload?token=" + tok + "&name=iphone_test.bin").openConnection();
            cUp.setDoOutput(true);
            cUp.setRequestMethod("POST");
            cUp.setFixedLengthStreamingMode(sharedBytes.length);
            try (OutputStream os = cUp.getOutputStream()) {
                os.write(sharedBytes);
            }
            assertEquals(200, cUp.getResponseCode());
            assertTrue(committed.get());
            assertFalse(aborted.get());
            assertEquals(sha256(sharedBytes), sha256(uploaded.toByteArray()));
            cUp.disconnect();

            // 4) Priorité IP Hotspot > Wi-Fi
            assertTrue(OfflineDropServer.scoreCandidate("ap0", "192.168.43.1") > OfflineDropServer.scoreCandidate("wlan0", "192.168.1.40"));
        } finally {
            srv.stop();
        }
        assertFalse(srv.isRunning());
    }

    private static byte[] readAll(InputStream in) throws IOException {
        ByteArrayOutputStream baos = new ByteArrayOutputStream();
        byte[] buf = new byte[8192];
        int n;
        while ((n = in.read(buf)) != -1) baos.write(buf, 0, n);
        return baos.toByteArray();
    }
}
