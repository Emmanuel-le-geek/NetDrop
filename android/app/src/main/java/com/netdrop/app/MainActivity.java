package com.netdrop.app;

import android.content.Intent;
import android.os.Bundle;
import com.getcapacitor.BridgeActivity;

public class MainActivity extends BridgeActivity {
    @Override
    public void onCreate(Bundle savedInstanceState) {
        registerPlugin(NetDropStoragePlugin.class);
        registerPlugin(NetDropBrowserPlugin.class);
        registerPlugin(NetDropGpsPlugin.class);
        super.onCreate(savedInstanceState);
        forwardShareIntent(getIntent());
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        forwardShareIntent(intent);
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
