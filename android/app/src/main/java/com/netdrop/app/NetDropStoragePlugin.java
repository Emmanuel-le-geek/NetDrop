package com.netdrop.app;

import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Intent;
import android.net.Uri;
import android.os.Build;
import android.os.Environment;
import android.provider.MediaStore;
import android.util.Base64;
import androidx.core.content.FileProvider;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import java.io.File;
import java.io.FileOutputStream;
import java.io.OutputStream;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;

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
}
