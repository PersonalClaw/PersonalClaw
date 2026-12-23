package androidx.webkit;

/**
 * Test-only: the WebView's features, as androidx.webkit names them. Every feature is there unless
 * the probe takes the web message listener away ({@code webview old}), as an old WebView lacks it.
 */
public class WebViewFeature {

    public static final String WEB_MESSAGE_LISTENER = "WEB_MESSAGE_LISTENER";

    /** Whether this WebView has the web message listener: the probe's {@code webview old} clears it. */
    public static boolean webMessageListener = true;

    private WebViewFeature() {}

    public static boolean isFeatureSupported(String feature) {
        return !WEB_MESSAGE_LISTENER.equals(feature) || webMessageListener;
    }
}
