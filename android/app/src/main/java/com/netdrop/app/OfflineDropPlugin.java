package com.netdrop.app;

import android.app.Activity;
import android.content.ClipData;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Intent;
import android.database.Cursor;
import android.net.Uri;
import android.os.Build;
import android.os.Environment;
import android.provider.MediaStore;
import android.provider.OpenableColumns;
import android.provider.Settings;
import androidx.activity.result.ActivityResult;
import com.getcapacitor.JSArray;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.ActivityCallback;
import com.getcapacitor.annotation.CapacitorPlugin;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;

@CapacitorPlugin(name = "OfflineDrop")
public class OfflineDropPlugin extends Plugin {
    private static class SharedEntry {
        final String id;
        final Uri uri;
        final String name;
        final long size;
        final String mime;

        SharedEntry(String id, Uri uri, String name, long size, String mime) {
            this.id = id;
            this.uri = uri;
            this.name = name;
            this.size = size;
            this.mime = mime;
        }
    }

    private final Map<String, SharedEntry> sharedFiles = new ConcurrentHashMap<>();
    private final OfflineDropServer server = new OfflineDropServer(new OfflineDropServer.Delegate() {
        @Override
        public List<OfflineDropServer.SharedFileInfo> listSharedFiles() {
            List<OfflineDropServer.SharedFileInfo> out = new ArrayList<>();
            for (SharedEntry e : sharedFiles.values()) {
                out.add(new OfflineDropServer.SharedFileInfo(e.id, e.name, e.size, e.mime));
            }
            return out;
        }

        @Override
        public OfflineDropServer.SharedFileInfo getSharedFile(String id) {
            SharedEntry e = sharedFiles.get(id);
            if (e == null) return null;
            return new OfflineDropServer.SharedFileInfo(e.id, e.name, e.size, e.mime);
        }

        @Override
        public InputStream openSharedFile(String id) throws IOException {
            SharedEntry e = sharedFiles.get(id);
            if (e == null) return null;
            return getContext().getContentResolver().openInputStream(e.uri);
        }

        @Override
        public OfflineDropServer.UploadSink createUploadSink(String fileName, String mimeType, long expectedSize) throws IOException {
            return createDiskUploadSink(fileName, mimeType);
        }

        @Override
        public void onUploadProgress(String transferId, String fileName, long receivedBytes, long totalBytes, double speedMbps) {
            JSObject ev = new JSObject();
            ev.put("transferId", transferId);
            ev.put("name", fileName);
            ev.put("receivedBytes", receivedBytes);
            ev.put("totalBytes", totalBytes);
            ev.put("speedMbps", speedMbps);
            notifyListeners("uploadProgress", ev);
        }

        @Override
        public void onUploadComplete(String transferId, String fileName, long totalBytes, String savedPath) {
            JSObject ev = new JSObject();
            ev.put("transferId", transferId);
            ev.put("name", fileName);
            ev.put("totalBytes", totalBytes);
            ev.put("savedPath", savedPath);
            notifyListeners("uploadComplete", ev);
        }

        @Override
        public void onUploadCancelled(String transferId, String fileName, String reason) {
            JSObject ev = new JSObject();
            ev.put("transferId", transferId);
            ev.put("name", fileName);
            ev.put("reason", reason);
            notifyListeners("uploadCancelled", ev);
        }
    });

    @PluginMethod
    public void startServer(PluginCall call) {
        int preferredPort = call.getInt("port", OfflineDropServer.DEFAULT_PORT);
        try {
            int port = server.start(preferredPort);
            String ip = OfflineDropServer.detectBestLocalIp();
            String token = server.getToken();
            JSObject ret = new JSObject();
            ret.put("running", true);
            ret.put("ip", ip);
            ret.put("port", port);
            ret.put("token", token);
            ret.put("hasIp", ip != null && !ip.isEmpty());
            ret.put("url", (ip != null && !ip.isEmpty()) ? ("http://" + ip + ":" + port + "/?token=" + token) : "");
            call.resolve(ret);
        } catch (Exception exc) {
            call.reject("Impossible de démarrer le serveur local : " + exc.getMessage());
        }
    }

    @PluginMethod
    public void stopServer(PluginCall call) {
        server.stop();
        notifyListeners("serverStopped", new JSObject());
        JSObject ret = new JSObject();
        ret.put("running", false);
        call.resolve(ret);
    }

    @PluginMethod
    public void refreshIp(PluginCall call) {
        String ip = OfflineDropServer.detectBestLocalIp();
        int port = server.getPort();
        String token = server.getToken();
        JSObject ret = new JSObject();
        ret.put("running", server.isRunning());
        ret.put("ip", ip);
        ret.put("port", port);
        ret.put("token", token);
        ret.put("hasIp", ip != null && !ip.isEmpty());
        ret.put("url", (server.isRunning() && ip != null && !ip.isEmpty()) ? ("http://" + ip + ":" + port + "/?token=" + token) : "");
        call.resolve(ret);
    }

    @PluginMethod
    public void pickFilesToShare(PluginCall call) {
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType("*/*");
        intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
        startActivityForResult(call, intent, "onFilesPicked");
    }

    @ActivityCallback
    private void onFilesPicked(PluginCall call, ActivityResult result) {
        if (call == null) return;
        if (result.getResultCode() != Activity.RESULT_OK || result.getData() == null) {
            call.resolve(buildSharedFilesResponse());
            return;
        }
        Intent data = result.getData();
        ContentResolver resolver = getContext().getContentResolver();
        List<Uri> picked = new ArrayList<>();
        ClipData clip = data.getClipData();
        if (clip != null) {
            for (int i = 0; i < clip.getItemCount(); i++) {
                Uri u = clip.getItemAt(i).getUri();
                if (u != null) picked.add(u);
            }
        } else if (data.getData() != null) {
            picked.add(data.getData());
        }
        for (Uri uri : picked) {
            try {
                resolver.takePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION);
            } catch (Exception ignored) {
            }
            String name = "fichier.bin";
            long size = 0L;
            String mime = resolver.getType(uri);
            if (mime == null || mime.isEmpty()) mime = "application/octet-stream";
            try (Cursor c = resolver.query(uri, new String[]{OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE}, null, null, null)) {
                if (c != null && c.moveToFirst()) {
                    int ni = c.getColumnIndex(OpenableColumns.DISPLAY_NAME);
                    int si = c.getColumnIndex(OpenableColumns.SIZE);
                    if (ni >= 0 && !c.isNull(ni)) name = c.getString(ni);
                    if (si >= 0 && !c.isNull(si)) size = c.getLong(si);
                }
            } catch (Exception ignored) {
            }
            String id = UUID.randomUUID().toString().replace("-", "").substring(0, 12);
            sharedFiles.put(id, new SharedEntry(id, uri, OfflineDropServer.sanitizeFileName(name), Math.max(0L, size), mime));
        }
        call.resolve(buildSharedFilesResponse());
    }

    @PluginMethod
    public void removeSharedFile(PluginCall call) {
        String id = call.getString("id", "");
        if (id != null && !id.isEmpty()) {
            sharedFiles.remove(id);
        }
        call.resolve(buildSharedFilesResponse());
    }

    @PluginMethod
    public void clearSharedFiles(PluginCall call) {
        sharedFiles.clear();
        call.resolve(buildSharedFilesResponse());
    }

    @PluginMethod
    public void openHotspotSettings(PluginCall call) {
        try {
            Intent tether = new Intent();
            tether.setClassName("com.android.settings", "com.android.settings.TetherSettings");
            tether.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            getContext().startActivity(tether);
        } catch (Exception ignored) {
            try {
                Intent wifi = new Intent(Settings.ACTION_WIRELESS_SETTINGS);
                wifi.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                getContext().startActivity(wifi);
            } catch (Exception ignored2) {
                try {
                    Intent fallback = new Intent(Settings.ACTION_WIFI_SETTINGS);
                    fallback.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                    getContext().startActivity(fallback);
                } catch (Exception ignored3) {
                }
            }
        }
        call.resolve(new JSObject().put("ok", true));
    }

    private JSObject buildSharedFilesResponse() {
        JSArray arr = new JSArray();
        for (SharedEntry e : sharedFiles.values()) {
            JSObject o = new JSObject();
            o.put("id", e.id);
            o.put("name", e.name);
            o.put("size", e.size);
            o.put("mime", e.mime);
            arr.put(o);
        }
        JSObject ret = new JSObject();
        ret.put("files", arr);
        return ret;
    }

    private OfflineDropServer.UploadSink createDiskUploadSink(String fileName, String mimeType) throws IOException {
        final String safeName = OfflineDropServer.sanitizeFileName(fileName);
        final ContentResolver resolver = getContext().getContentResolver();
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            ContentValues values = new ContentValues();
            values.put(MediaStore.MediaColumns.DISPLAY_NAME, safeName);
            values.put(MediaStore.MediaColumns.MIME_TYPE, mimeType);
            values.put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/NetDrop");
            values.put(MediaStore.MediaColumns.IS_PENDING, 1);
            Uri uri = resolver.insert(MediaStore.Downloads.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY), values);
            if (uri != null) {
                OutputStream os = resolver.openOutputStream(uri, "w");
                if (os != null) {
                    return new OfflineDropServer.UploadSink() {
                        @Override
                        public void write(byte[] buffer, int offset, int length) throws IOException {
                            os.write(buffer, offset, length);
                        }

                        @Override
                        public String commit() throws IOException {
                            os.flush();
                            os.close();
                            ContentValues done = new ContentValues();
                            done.put(MediaStore.MediaColumns.IS_PENDING, 0);
                            resolver.update(uri, done, null, null);
                            return "Downloads/NetDrop/" + safeName;
                        }

                        @Override
                        public void abort() {
                            try { os.close(); } catch (IOException ignored) {}
                            try { resolver.delete(uri, null, null); } catch (Exception ignored) {}
                        }
                    };
                }
            }
        }
        File dir = new File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), "NetDrop");
        if (!dir.exists()) {
            //noinspection ResultOfMethodCallIgnored
            dir.mkdirs();
        }
        File target = new File(dir, safeName);
        if (target.exists()) {
            int dot = safeName.lastIndexOf('.');
            String stem = dot > 0 ? safeName.substring(0, dot) : safeName;
            String ext = dot > 0 ? safeName.substring(dot) : "";
            int n = 1;
            while (target.exists()) {
                target = new File(dir, stem + " (" + n + ")" + ext);
                n++;
            }
        }
        final File outFile = target;
        final OutputStream fos = new FileOutputStream(outFile);
        return new OfflineDropServer.UploadSink() {
            @Override
            public void write(byte[] buffer, int offset, int length) throws IOException {
                fos.write(buffer, offset, length);
            }

            @Override
            public String commit() throws IOException {
                fos.flush();
                fos.close();
                return outFile.getAbsolutePath();
            }

            @Override
            public void abort() {
                try { fos.close(); } catch (IOException ignored) {}
                //noinspection ResultOfMethodCallIgnored
                outFile.delete();
            }
        };
    }

    @Override
    protected void handleOnDestroy() {
        server.stop();
        super.handleOnDestroy();
    }
}
