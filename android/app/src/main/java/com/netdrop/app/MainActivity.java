package com.netdrop.app;

import android.content.ActivityNotFoundException;
import android.content.Context;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.webkit.WebResourceRequest;
import android.webkit.WebView;
import android.widget.Toast;
import com.getcapacitor.BridgeActivity;
import com.getcapacitor.BridgeWebViewClient;
import java.net.URISyntaxException;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.util.Locale;

public class MainActivity extends BridgeActivity {
    private static final String WHATSAPP_MISSING_MSG = "WhatsApp n'est pas installé sur cet appareil";
    private static final String EMAIL_MISSING_MSG = "Aucune application de messagerie trouvée sur cet appareil";

    @Override
    public void onCreate(Bundle savedInstanceState) {
        registerPlugin(NetDropStoragePlugin.class);
        registerPlugin(NetDropBrowserPlugin.class);
        registerPlugin(NetDropGpsPlugin.class);
        registerPlugin(OfflineDropPlugin.class);
        super.onCreate(savedInstanceState);
        installExternalLinkWebViewClient();
        forwardShareIntent(getIntent());
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        forwardShareIntent(intent);
    }

    private void installExternalLinkWebViewClient() {
        if (this.bridge == null) {
            return;
        }
        this.bridge.setWebViewClient(new BridgeWebViewClient(this.bridge) {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                if (request != null && request.getUrl() != null) {
                    String url = request.getUrl().toString();
                    if (isExternalUrl(url)) {
                        return openExternalUrl(MainActivity.this, url);
                    }
                }
                return super.shouldOverrideUrlLoading(view, request);
            }

            @Override
            @SuppressWarnings("deprecation")
            public boolean shouldOverrideUrlLoading(WebView view, String url) {
                if (isExternalUrl(url)) {
                    return openExternalUrl(MainActivity.this, url);
                }
                return super.shouldOverrideUrlLoading(view, url);
            }
        });
    }

    public static boolean isExternalUrl(String rawUrl) {
        if (rawUrl == null) {
            return false;
        }
        String lower = rawUrl.trim().toLowerCase(Locale.ROOT);
        if (lower.isEmpty()) {
            return false;
        }
        return lower.startsWith("whatsapp://")
            || lower.startsWith("https://wa.me/")
            || lower.startsWith("http://wa.me/")
            || lower.startsWith("https://api.whatsapp.com/")
            || lower.startsWith("http://api.whatsapp.com/")
            || lower.startsWith("tel:")
            || lower.startsWith("mailto:")
            || lower.startsWith("sms:")
            || lower.startsWith("geo:")
            || lower.startsWith("https://www.google.com/maps/")
            || lower.startsWith("https://maps.google.com/")
            || lower.startsWith("intent://");
    }

    public static boolean openExternalUrl(Context context, String rawUrl) {
        if (context == null || rawUrl == null) {
            return true;
        }
        String url = rawUrl.trim();
        if (url.isEmpty()) {
            return true;
        }
        String lower = url.toLowerCase(Locale.ROOT);

        if (lower.startsWith("intent://")) {
            try {
                Intent parsed = Intent.parseUri(url, Intent.URI_INTENT_SCHEME);
                if (parsed != null) {
                    parsed.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                    try {
                        context.startActivity(parsed);
                        return true;
                    } catch (ActivityNotFoundException notFound) {
                        String fallback = parsed.getStringExtra("browser_fallback_url");
                        if (fallback != null && !fallback.trim().isEmpty()) {
                            return openExternalUrl(context, fallback);
                        }
                        showToast(context, WHATSAPP_MISSING_MSG);
                    }
                }
            } catch (URISyntaxException ignored) {
                showToast(context, WHATSAPP_MISSING_MSG);
            }
            return true;
        }

        Intent intent = new Intent(Intent.ACTION_VIEW, Uri.parse(url));
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        try {
            context.startActivity(intent);
        } catch (ActivityNotFoundException notFound) {
            if (lower.startsWith("whatsapp://")) {
                String fallbackUrl = buildWhatsappWebFallback(url);
                if (fallbackUrl != null) {
                    Intent fallbackIntent = new Intent(Intent.ACTION_VIEW, Uri.parse(fallbackUrl));
                    fallbackIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                    try {
                        context.startActivity(fallbackIntent);
                        return true;
                    } catch (ActivityNotFoundException ignored) {
                        showToast(context, WHATSAPP_MISSING_MSG);
                        return true;
                    }
                }
                showToast(context, WHATSAPP_MISSING_MSG);
            } else if (lower.startsWith("https://wa.me/")
                    || lower.startsWith("http://wa.me/")
                    || lower.startsWith("https://api.whatsapp.com/")
                    || lower.startsWith("http://api.whatsapp.com/")) {
                showToast(context, WHATSAPP_MISSING_MSG);
            } else if (lower.startsWith("mailto:")) {
                showToast(context, EMAIL_MISSING_MSG);
            }
        }
        return true;
    }

    private static String buildWhatsappWebFallback(String whatsappSchemeUrl) {
        try {
            Uri uri = Uri.parse(whatsappSchemeUrl);
            String phone = uri.getQueryParameter("phone");
            String text = uri.getQueryParameter("text");
            StringBuilder sb = new StringBuilder("https://api.whatsapp.com/send");
            boolean hasParam = false;
            if (phone != null && !phone.trim().isEmpty()) {
                sb.append("?phone=").append(URLEncoder.encode(phone.trim(), StandardCharsets.UTF_8.name()));
                hasParam = true;
            }
            if (text != null && !text.isEmpty()) {
                sb.append(hasParam ? "&" : "?").append("text=").append(URLEncoder.encode(text, StandardCharsets.UTF_8.name()));
            }
            return sb.toString();
        } catch (Exception ignored) {
            return null;
        }
    }

    private static void showToast(Context context, String message) {
        new Handler(Looper.getMainLooper()).post(() ->
            Toast.makeText(context.getApplicationContext(), message, Toast.LENGTH_LONG).show()
        );
    }

    private void forwardShareIntent(Intent intent) {
        if (intent == null) {
            return;
        }
        String action = intent.getAction();
        String type = intent.getType();
        if (Intent.ACTION_SEND.equals(action) && type != null && type.startsWith("text/")) {
            String sharedText = intent.getStringExtra(Intent.EXTRA_TEXT);
            if (sharedText != null && !sharedText.trim().isEmpty()) {
                NetDropStoragePlugin.handleSharedIntentText(sharedText);
            }
        }
    }
}
