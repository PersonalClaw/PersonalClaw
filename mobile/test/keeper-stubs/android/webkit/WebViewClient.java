package android.webkit;

import android.graphics.Bitmap;

/** Test-only: Android's WebViewClient, whose callbacks do nothing until a subclass says. */
public class WebViewClient {

    public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
        return false;
    }

    public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
        return null;
    }

    public void onPageStarted(WebView view, String url, Bitmap favicon) {}

    public void doUpdateVisitedHistory(WebView view, String url, boolean isReload) {}
}
