package dev.personalclaw.companion;

import android.os.Bundle;
import com.getcapacitor.BridgeActivity;
import com.getcapacitor.Plugin;
import com.getcapacitor.annotation.CapacitorPlugin;
import java.net.CookieHandler;

/**
 * Capacitor's activity, with the keeper of the owner's public gateway (OwnerGatewayPlugin), and with
 * three of Capacitor's own plugins put out of reach.
 *
 * <p>A page on a private gateway gets Capacitor's bridge, so it can call any plugin the app has.
 * Capacitor adds three the app never uses, each of which would let such a page reach the owner's
 * other gateways: CapacitorCookies reads and sets any site's cookies in the WebView, the public
 * gateway's sign-in cookie among them, and its JavaScript interface does so from every page, the
 * public one included; CapacitorHttp sends requests outside the WebView with those cookies; WebView
 * moves the folder the app's own page is served from. Capacitor registers them before the app's
 * plugins and keeps one plugin per name, so each is registered again here, by its name, as a plugin
 * with no methods, which takes its place. Their {@code load()} has already run by then, so each
 * stand-in also undoes what that added: the JavaScript interface, and the cookie jar native requests
 * would share with the WebView.
 */
public class MainActivity extends BridgeActivity {

    @Override
    public void onCreate(Bundle savedInstanceState) {
        registerPlugin(NoCookies.class);
        registerPlugin(NoNativeHttp.class);
        registerPlugin(NoServerPath.class);
        registerPlugin(OwnerGatewayPlugin.class);
        super.onCreate(savedInstanceState);
    }

    /** In place of Capacitor's CapacitorCookies. */
    @CapacitorPlugin(name = "CapacitorCookies")
    public static class NoCookies extends Plugin {

        @Override
        public void load() {
            bridge.getWebView().removeJavascriptInterface("CapacitorCookiesAndroidInterface");
            CookieHandler.setDefault(null);
        }
    }

    /** In place of Capacitor's CapacitorHttp. */
    @CapacitorPlugin(name = "CapacitorHttp")
    public static class NoNativeHttp extends Plugin {

        @Override
        public void load() {
            bridge.getWebView().removeJavascriptInterface("CapacitorHttpAndroidInterface");
        }
    }

    /** In place of Capacitor's WebView plugin, which only sets where the app's page is served from. */
    @CapacitorPlugin(name = "WebView")
    public static class NoServerPath extends Plugin {}
}
