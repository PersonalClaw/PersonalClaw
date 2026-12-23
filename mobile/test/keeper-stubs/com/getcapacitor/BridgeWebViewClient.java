package com.getcapacitor;

import android.graphics.Bitmap;
import android.net.Uri;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import java.io.ByteArrayInputStream;
import java.util.Collections;

/**
 * Test-only: Capacitor 8.6's BridgeWebViewClient as far as navigation goes: a load the page starts
 * goes to the bridge's launchIntent, and a request for the app's own host is served from the app.
 */
public class BridgeWebViewClient extends WebViewClient {

    private final Bridge bridge;

    public BridgeWebViewClient(Bridge bridge) {
        this.bridge = bridge;
    }

    @Override
    public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
        Uri app = Uri.parse(bridge.getAppUrl());
        if (app.getHost().equals(request.getUrl().getHost())) {
            return new WebResourceResponse("text/html", "utf-8", 200, "OK", Collections.emptyMap(), new ByteArrayInputStream(new byte[0]));
        }
        return null;
    }

    @Override
    public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
        Uri url = request.getUrl();
        return bridge.launchIntent(url);
    }

    @Override
    public void onPageStarted(WebView view, String url, Bitmap favicon) {
        super.onPageStarted(view, url, favicon);
    }
}
