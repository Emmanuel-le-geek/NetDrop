package com.netdrop.app;

import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.net.Uri;
import android.os.Build;
import android.os.Environment;
import android.provider.MediaStore;
import android.provider.Settings;
import android.util.Base64;
import androidx.core.content.FileProvider;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

@CapacitorPlugin(name = "NetDropStorage")
public class NetDropStoragePlugin extends Plugin {

    private static class OpenHandle {
        final OutputStream stream;
        final Uri mediaUri;
        final File legacyFile;
        final String savedPath;
        final boolean isMediaStore;

        OpenHandle(OutputStream stream, Uri mediaUri, File legacyFile, String savedPath, boolean isMediaStore) {
            this.stream = stream;
            this.mediaUri = mediaUri;
            this.legacyFile = legacyFile;
            this.savedPath = savedPath;
            this.isMediaStore = isMediaStore;
        }
    }

    private final Map<String, OpenHandle> handles = new ConcurrentHashMap<>();
    private final ExecutorService executor = Executors.newSingleThreadExecutor();

    private static String sanitizeName(String raw) {
        if (raw == null || raw.trim().isEmpty()) {
            return "fichier";
        }
        String cleaned = raw.replace("\\", "_").replace("/", "_").replace("..", "_").trim();
        return cleaned.isEmpty() ? "fichier" : cleaned;
    }

    private static File makeUniqueLegacyFile(File dir, String fileName) {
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

        try {
            String handleId = UUID.randomUUID().toString();
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                ContentResolver resolver = getContext().getContentResolver();
                ContentValues values = new ContentValues();
                values.put(MediaStore.Downloads.DISPLAY_NAME, fileName);
                values.put(MediaStore.Downloads.MIME_TYPE, mimeType);
                values.put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/NetDrop");
                values.put(MediaStore.Downloads.IS_PENDING, 1);

                Uri uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
                if (uri == null) {
                    call.reject("Impossible de créer le fichier dans Téléchargements/NetDrop.");
                    return;
                }
                OutputStream os = resolver.openOutputStream(uri, "w");
                if (os == null) {
                    resolver.delete(uri, null, null);
                    call.reject("Impossible d'ouvrir le flux d'écriture MediaStore.");
                    return;
                }
                String savedPath = "Downloads/NetDrop/" + fileName;
                handles.put(handleId, new OpenHandle(os, uri, null, savedPath, true));

                JSObject res = new JSObject();
                res.put("handleId", handleId);
                res.put("savedPath", savedPath);
                res.put("contentUri", uri.toString());
                call.resolve(res);
            } else {
                File dlRoot = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS);
                File netdropDir = new File(dlRoot, "NetDrop");
                if (!netdropDir.exists() && !netdropDir.mkdirs()) {
                    call.reject("Impossible de créer le dossier Téléchargements/NetDrop.");
                    return;
                }
                File target = makeUniqueLegacyFile(netdropDir, fileName);
                OutputStream os = new FileOutputStream(target);
                String savedPath = target.getAbsolutePath();
                handles.put(handleId, new OpenHandle(os, null, target, savedPath, false));

                JSObject res = new JSObject();
                res.put("handleId", handleId);
                res.put("savedPath", savedPath);
                res.put("contentUri", "");
                call.resolve(res);
            }
        } catch (Exception exc) {
            call.reject("Erreur d'ouverture fichier : " + exc.getMessage(), exc);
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
                } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    ContentValues cv = new ContentValues();
                    cv.put(MediaStore.Downloads.IS_PENDING, 0);
                    resolver.update(handle.mediaUri, cv, null, null);
                }
            } else if (abort && handle.legacyFile != null && handle.legacyFile.exists()) {
                //noinspection ResultOfMethodCallIgnored
                handle.legacyFile.delete();
            }

            JSObject res = new JSObject();
            res.put("savedPath", handle.savedPath);
            res.put("contentUri", handle.mediaUri != null ? handle.mediaUri.toString() : "");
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
                    ContentValues values = new ContentValues();
                    values.put(MediaStore.Downloads.DISPLAY_NAME, fileName);
                    values.put(MediaStore.Downloads.MIME_TYPE, mimeType);
                    values.put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/NetDrop");
                    values.put(MediaStore.Downloads.IS_PENDING, 1);

                    Uri uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
                    if (uri == null) {
                        call.reject("Impossible de créer le fichier dans Téléchargements/NetDrop.");
                        return;
                    }
                    try (OutputStream os = resolver.openOutputStream(uri, "w")) {
                        if (os == null) {
                            resolver.delete(uri, null, null);
                            call.reject("Flux d'écriture indisponible.");
                            return;
                        }
                        os.write(bytes);
                        os.flush();
                    }
                    ContentValues cv = new ContentValues();
                    cv.put(MediaStore.Downloads.IS_PENDING, 0);
                    resolver.update(uri, cv, null, null);

                    JSObject res = new JSObject();
                    res.put("ok", true);
                    res.put("savedPath", "Downloads/NetDrop/" + fileName);
                    res.put("contentUri", uri.toString());
                    call.resolve(res);
                    return;
                } else {
                    File dlRoot = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS);
                    File netdropDir = new File(dlRoot, "NetDrop");
                    if (!netdropDir.exists() && !netdropDir.mkdirs()) {
                        call.reject("Impossible de créer Téléchargements/NetDrop.");
                        return;
                    }
                    File target = makeUniqueLegacyFile(netdropDir, fileName);
                    try (OutputStream os = new FileOutputStream(target)) {
                        os.write(bytes);
                        os.flush();
                    }
                    JSObject res = new JSObject();
                    res.put("ok", true);
                    res.put("savedPath", target.getAbsolutePath());
                    res.put("contentUri", "");
                    call.resolve(res);
                    return;
                }
            }

            // Déjà écrit dans Downloads/NetDrop (vérification d'existence / copie si Uri externe)
            if (contentUriStr != null && !contentUriStr.isEmpty()) {
                Uri srcUri = Uri.parse(contentUriStr);
                if (savedPath != null && savedPath.startsWith("Downloads/NetDrop/")) {
                    try (InputStream is = getContext().getContentResolver().openInputStream(srcUri)) {
                        if (is != null) {
                            JSObject res = new JSObject();
                            res.put("ok", true);
                            res.put("savedPath", savedPath);
                            res.put("contentUri", contentUriStr);
                            call.resolve(res);
                            return;
                        }
                    } catch (Exception ignored) {
                    }
                }
                // Si contentUri provient de Documents (repli Capacitor Filesystem), copier vers Downloads/NetDrop
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    ContentResolver resolver = getContext().getContentResolver();
                    try (InputStream is = resolver.openInputStream(srcUri)) {
                        if (is != null) {
                            ContentValues values = new ContentValues();
                            values.put(MediaStore.Downloads.DISPLAY_NAME, fileName);
                            values.put(MediaStore.Downloads.MIME_TYPE, mimeType);
                            values.put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/NetDrop");
                            values.put(MediaStore.Downloads.IS_PENDING, 1);
                            Uri destUri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
                            if (destUri != null) {
                                try (OutputStream os = resolver.openOutputStream(destUri, "w")) {
                                    byte[] buf = new byte[16384];
                                    int n;
                                    while ((n = is.read(buf)) != -1) {
                                        os.write(buf, 0, n);
                                    }
                                    os.flush();
                                }
                                ContentValues cv = new ContentValues();
                                cv.put(MediaStore.Downloads.IS_PENDING, 0);
                                resolver.update(destUri, cv, null, null);
                                JSObject res = new JSObject();
                                res.put("ok", true);
                                res.put("savedPath", "Downloads/NetDrop/" + fileName);
                                res.put("contentUri", destUri.toString());
                                call.resolve(res);
                                return;
                            }
                        }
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

    @PluginMethod
    public void openSavedFile(PluginCall call) {
        String contentUriStr = call.getString("contentUri", "");
        String savedPath = call.getString("savedPath", "");
        String mimeType = call.getString("mimeType", "*/*");
        if (mimeType == null || mimeType.trim().isEmpty()) {
            mimeType = "*/*";
        }
        try {
            Uri uri = null;
            if (contentUriStr != null && !contentUriStr.isEmpty()) {
                uri = Uri.parse(contentUriStr);
            } else if (savedPath != null && !savedPath.isEmpty()) {
                File f = new File(savedPath);
                if (f.exists()) {
                    uri = FileProvider.getUriForFile(
                        getContext(),
                        getContext().getPackageName() + ".fileprovider",
                        f
                    );
                }
            }
            if (uri == null) {
                call.reject("Fichier introuvable.");
                return;
            }
            Intent intent = new Intent(Intent.ACTION_VIEW);
            intent.setDataAndType(uri, mimeType);
            intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
            getContext().startActivity(Intent.createChooser(intent, "Ouvrir avec"));
            call.resolve();
        } catch (Exception exc) {
            call.reject("Aucune application disponible pour ouvrir ce fichier : " + exc.getMessage(), exc);
        }
    }

    private HttpURLConnection openWithRedirects(String urlStr, int maxRedirects) throws Exception {
        String current = urlStr;
        for (int i = 0; i <= maxRedirects; i++) {
            HttpURLConnection conn = (HttpURLConnection) new URL(current).openConnection();
            conn.setInstanceFollowRedirects(false);
            conn.setConnectTimeout(15000);
            conn.setReadTimeout(60000);
            conn.setRequestProperty("User-Agent", "NetDrop-Android");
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

        // Vérifier la permission d'installer des APK inconnus sur Android 8+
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
                // Vérification signature ZIP/APK ('PK')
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
}
