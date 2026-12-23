package com.getcapacitor;

import android.content.ActivityNotFoundException;
import android.content.Context;
import android.content.Intent;
import android.net.Uri;
import android.webkit.WebView;
import androidx.appcompat.app.AppCompatActivity;
import com.getcapacitor.util.HostMask;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;

/**
 * Test-only: Capacitor 8.6's Bridge as far as navigation goes. It is made as Capacitor's is: its own
 * client first, then each plugin loaded, then the WebView given the client the bridge holds then,
 * and the app's page loaded. launchIntent is Capacitor's, line for line, past its proxy check, and
 * the WebView origin rules are made as Capacitor makes them (ownerGatewayKeeper.test.mjs holds both
 * equal); the probe's {@code rules} replaces them.
 */
public class Bridge {

    private final AppCompatActivity activity;
    private final WebView webView;
    private final String appUrl;
    private final CapConfig config;
    private final HostMask appAllowNavigationMask;
    private final List<Plugin> plugins = new ArrayList<>();
    private final Set<String> allowedOriginRules = new LinkedHashSet<>();
    private BridgeWebViewClient webViewClient;

    public Bridge(AppCompatActivity activity, WebView webView, String appUrl, String[] appAllowNavigationConfig, List<Plugin> loaded) {
        this.activity = activity;
        this.webView = webView;
        this.appUrl = appUrl;
        this.config = new CapConfig(appAllowNavigationConfig);
        this.appAllowNavigationMask = HostMask.Parser.parse(appAllowNavigationConfig);
        Uri app = Uri.parse(appUrl);
        allowedOriginRules.add(app.getScheme() + "://" + app.getAuthority());
        for (String allowNavigation : appAllowNavigationConfig) {
            if (!allowNavigation.startsWith("http")) {
                allowedOriginRules.add("https://" + allowNavigation);
            } else {
                allowedOriginRules.add(allowNavigation);
            }
        }
        this.webViewClient = new BridgeWebViewClient(this);
        for (Plugin plugin : loaded) {
            plugin.bridge = this;
            plugins.add(plugin);
            plugin.load();
        }
        webView.setWebViewClient(this.webViewClient);
        webView.loadUrl(appUrl);
        webView.drain();
    }

    public Context getContext() {
        return activity;
    }

    public AppCompatActivity getActivity() {
        return activity;
    }

    public WebView getWebView() {
        return webView;
    }

    public String getAppUrl() {
        return appUrl;
    }

    public String getLocalUrl() {
        return appUrl;
    }

    public Set<String> getAllowedOriginRules() {
        return allowedOriginRules;
    }

    public CapConfig getConfig() {
        return config;
    }

    public BridgeWebViewClient getWebViewClient() {
        return this.webViewClient;
    }

    public void setWebViewClient(BridgeWebViewClient client) {
        this.webViewClient = client;
        webView.setWebViewClient(client);
    }

    public boolean launchIntent(Uri url) {
        for (Plugin plugin : plugins) {
            if (plugin != null) {
                Boolean shouldOverrideLoad = plugin.shouldOverrideLoad(url);
                if (shouldOverrideLoad != null) {
                    return shouldOverrideLoad;
                }
            }
        }

        if (url.getScheme().equals("data") || url.getScheme().equals("blob")) {
            return false;
        }

        Uri appUri = Uri.parse(appUrl);
        if (
            !(appUri.getHost().equals(url.getHost()) && url.getScheme().equals(appUri.getScheme())) &&
            !appAllowNavigationMask.matches(url.getHost())
        ) {
            try {
                Intent openIntent = new Intent(Intent.ACTION_VIEW, url);
                getContext().startActivity(openIntent);
            } catch (ActivityNotFoundException e) {
                // TODO - trigger an event
            }
            return true;
        }
        return false;
    }
}
