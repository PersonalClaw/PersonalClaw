package dev.personalclaw.companion;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Bitmap;
import android.net.Uri;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebView;
import android.widget.Toast;
import com.getcapacitor.Bridge;
import com.getcapacitor.BridgeWebViewClient;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import com.getcapacitor.util.HostMask;
import java.io.ByteArrayInputStream;
import java.util.Collections;
import java.util.Locale;
import java.util.UUID;

/**
 * Keeps the owner's one public gateway, and decides, before Capacitor does, which addresses load in
 * the app ({@link OwnerGatewayRules#decide}).
 *
 * <p>Capacitor keeps a navigation inside the app only for the shell's own host or a host on {@code
 * allowNavigation}, which is fixed when the app is built and holds private networks alone ({@code
 * www/shell/network.mjs}); every other host opens in the browser. It compares the host only, so this
 * plugin is asked first about every navigation ({@link #shouldOverrideLoad}) and answers for three
 * kinds:
 * <ul>
 *   <li>a page at one of the paths Capacitor serves from outside the app's files ({@link
 *       OwnerGatewayRules#CAPACITOR_PATHS}), at any host, the shell's included, loads nowhere;</li>
 *   <li>the one public origin the owner confirmed in this app's own dialog ({@link #confirm}) loads
 *       in the app over https at its own port; that host at any other scheme, port or user name
 *       loads nowhere, and the phone says so;</li>
 *   <li>any other address over http opens in the browser: the app loads nothing over http, whatever
 *       Android's cleartext default is and whatever the manifest says.</li>
 * </ul>
 * Android asks about a link and a redirect of a GET only, so every main-frame load is held to the same
 * rule three more times, by the WebView client this plugin puts in Capacitor's place ({@link
 * Keeper}): its request, before it is sent (a form post or a reload included), is answered with an
 * empty refusal; and the page it shows, when it starts and when it enters the history (after any
 * redirect, Back or Forward included), is stopped, and the app goes back to its own page. A
 * redirect's request reaches no client call, so a post that a 307 or 308 sends on to a page the app
 * would not show leaves the phone, body and all, before its page is stopped; and a page is stopped
 * only once it has committed, when its first scripts may have run and its cookies are stored.
 *
 * <p>Capacitor adds its bridge only to the origins on {@code allowNavigation} ({@code
 * scripts/androidOriginRules.mjs}) where the WebView has the web message listener, the legacy bridge
 * is off, and the WebView takes every origin rule. Otherwise it adds the bridge to every page, so then
 * the keeper keeps no public origin ({@link #kept}); nor does it keep one an origin rule reaches. The
 * public page can call no plugin, this one included, and push notifications are off there. A private
 * gateway's pages do have the bridge, and what they can reach through it is narrowed in {@code
 * MainActivity}.
 *
 * <p>A redirect of a page to an address the app does not open, such as a sign-in at another host in
 * front of the gateway, is opened outside the app like a link, and the phone says so: a sign-in there
 * does not sign the app in.
 *
 * <p>Only the shell's own page may ask for the dialog: {@link #saved} hands it a one-time word, given
 * only while the shell is the page showing and dropped as soon as any page starts, and {@link
 * #confirm} shows the dialog only for that word and only over the shell. The dialog is the phone's
 * own, so no page can draw it or answer it; it closes when a page starts, and a yes is checked again
 * when it is pressed. It names the host as the URL parser wrote it ({@code xn--} for a name that is
 * not ASCII), and the origin is checked again, with the pattern {@code network.mjs} checks it with,
 * before it is shown or kept.
 */
@CapacitorPlugin(name = "OwnerGateway")
public class OwnerGatewayPlugin extends Plugin {

    static final String PREFERENCES = "owner_gateway";
    static final String ORIGIN = "origin";
    static final String ASK = "ask";
    static final String KEEPS = "keeps";
    static final String REFUSED = "refused";
    static final String SENT = "sent";
    static final String FROM = "from";

    /** The word the shell's page was given, or null: read and written on the UI thread only. */
    private String ask;

    /** The dialog showing, and the call it answers: UI thread only. */
    private AlertDialog dialog;

    /** The page the app last sent back from, so one refusal is told once: UI thread only. */
    private String refused;

    /**
     * The URL of the page that last started or changed its entry in the history, as the WebView client
     * was told it: the page the app shows, where {@link WebView#getUrl} may already answer with a load
     * that has not started. Written on the UI thread, read on any.
     */
    private volatile String committed;

    /**
     * Whether the app is going back to its own page from a refusal, which then clears the history,
     * so Back neither reopens the refused page nor holds the owner in the app. UI thread only.
     */
    private boolean backToApp;

    /**
     * The site of the shell's last connect ({@link #siteOf}), kept with what {@link #stop} and {@link
     * #sent} keep, so the shell's next start can tell it from a connect to a gateway saved since,
     * which made no load. Null until the shell connects. UI thread only.
     */
    private String connecting;

    private SharedPreferences preferences() {
        return getContext().getSharedPreferences(PREFERENCES, Context.MODE_PRIVATE);
    }

    /**
     * The origin kept, or null. Read again on every use, so it is never out of date. Null too where
     * Capacitor would add its bridge to the public page ({@link #bridgeOnTheListOnly}), or where an
     * origin rule reaches the kept host ({@link OwnerGatewayRules#keptOf}).
     */
    private String kept() {
        if (!bridgeOnTheListOnly()) return null;
        return OwnerGatewayRules.keptOf(preferences().getString(ORIGIN, null), bridge.getAllowedOriginRules());
    }

    /**
     * Whether Capacitor adds its bridge to the navigation list's origins only: the WebView has the
     * web message listener, the legacy bridge is off, and no origin rule reaches every page, as {@code
     * *} would, or would be refused, which has Capacitor add the bridge to every page ({@code
     * MessageHandler}). androidx.webkit is Capacitor's own dependency, not on this app's compile path,
     * so it is asked by name; any failure answers no.
     */
    private boolean bridgeOnTheListOnly() {
        if (bridge.getConfig().isUsingLegacyBridge()) return false;
        if (OwnerGatewayRules.reachesEveryPage(bridge.getAllowedOriginRules())) return false;
        try {
            Class<?> feature = Class.forName("androidx.webkit.WebViewFeature");
            Object name = feature.getField("WEB_MESSAGE_LISTENER").get(null);
            return Boolean.TRUE.equals(feature.getMethod("isFeatureSupported", String.class).invoke(null, name));
        } catch (ReflectiveOperationException | RuntimeException e) {
            return false;
        }
    }

    /**
     * What the phone says when the app does not open {@code url}, and how to open it there, only where
     * something can: its https address, for a host the keeper could keep ({@link #keepable}).
     */
    private String refusal(Uri url) {
        String host = url.getHost();
        if (host == null || host.isEmpty()) return "PersonalClaw does not open this address: it cannot read the host name in it.";
        if (OwnerGatewayRules.capacitorPath(url.getPath())) {
            return "PersonalClaw does not open this address: it is one the app uses for its own files.";
        }
        String kept = kept();
        if (decide(url) == OwnerGatewayRules.Load.NOWHERE && kept != null) {
            return "PersonalClaw opens " + host + " only at " + kept + ", the address you confirmed. Enter another "
                + "on the connect page to change it.";
        }
        if (!keepable(host)) return "PersonalClaw does not open " + host + " in the app. Open it in your browser.";
        if ("http".equalsIgnoreCase(url.getScheme())) {
            return "PersonalClaw does not open " + host + " over http. If it has an https address, enter that on the "
                + "connect page to open it in the app.";
        }
        return "PersonalClaw does not open " + host + " in the app. To open your own gateway there, enter its "
            + "https address on the connect page.";
    }

    /** Whether the keeper could keep {@code host} over https, were the owner to confirm it. */
    private boolean keepable(String host) {
        return bridgeOnTheListOnly()
            && OwnerGatewayRules.keptOf("https://" + host.toLowerCase(Locale.ROOT), bridge.getAllowedOriginRules()) != null;
    }

    private OwnerGatewayRules.Load decide(Uri url) {
        Uri app = Uri.parse(bridge.getAppUrl());
        return OwnerGatewayRules.decide(
            url.getScheme(), url.getUserInfo(), url.getHost(), url.getPort(), url.getPath(), app.getScheme(), app.getHost(),
            kept()
        );
    }

    private void say(String text) {
        Toast.makeText(getContext(), text, Toast.LENGTH_LONG).show();
    }

    private void openInBrowser(Uri url) {
        Intent intent = new Intent(Intent.ACTION_VIEW, url);
        intent.addCategory(Intent.CATEGORY_BROWSABLE);
        try {
            getContext().startActivity(intent);
        } catch (ActivityNotFoundException e) {
            say("No browser on this phone opens " + url.getHost() + ".");
        }
    }

    @Override
    public Boolean shouldOverrideLoad(Uri url) {
        if (url == null) return null;
        switch (decide(url)) {
            case APP:
                return Boolean.FALSE;
            case NOWHERE:
                say(refusal(url));
                return Boolean.TRUE;
            case BROWSER:
                openInBrowser(url);
                return Boolean.TRUE;
            default:
                return null;
        }
    }

    /**
     * Puts {@link Keeper} in place of Capacitor's WebView client. The bridge loads its plugins, then
     * hands the WebView the client it holds and loads the app's own page, so every load, the first
     * included, goes through the keeper.
     */
    @Override
    public void load() {
        bridge.setWebViewClient(new Keeper(bridge));
    }

    /** Whether {@code url} may show in the app: {@link OwnerGatewayRules#mayStay}. Any thread. */
    private boolean mayStay(Uri url) {
        String host = url.getHost();
        boolean listed = host != null && HostMask.Parser.parse(bridge.getConfig().getAllowNavigation()).matches(host);
        return OwnerGatewayRules.mayStay(decide(url), listed);
    }

    /**
     * Stops {@code url} if it may not show, says so once, and goes back to the app's page, whose
     * entry in the history ({@code inHistory}), and no other page's, then clears the rest of it. A
     * page that may show, other than the shell's own, drops what the shell's next start would be told
     * ({@link #forget}), except while the app is going back from a refusal: the refused page is still
     * live until the app's page commits, and its own next change of address must not drop the stop it
     * caused.
     */
    private void hold(WebView view, String url, boolean inHistory) {
        Uri page = Uri.parse(url);
        if (mayStay(page)) {
            if (!isShellPage(url) && !backToApp) forget();
            if (inHistory && backToApp && isShellPage(url)) {
                backToApp = false;
                refused = null;
                view.clearHistory();
            }
            return;
        }
        view.stopLoading();
        if (url.equals(refused)) return;
        refused = url;
        backToApp = true;
        String host = page.getHost();
        stop(host == null || host.isEmpty() ? "an address it cannot read" : host);
        say(refusal(page));
        view.post(() -> view.loadUrl(bridge.getAppUrl()));
    }

    /**
     * Keeps {@code host}, the host of the page the app last stopped, with the site of the shell's
     * connect before it ({@link #connecting}), for the shell's next {@link #saved}, which tells it
     * once, so the shell does not connect into that page again, even after the app is closed and
     * opened again.
     */
    private void stop(String host) {
        preferences().edit().putString(REFUSED, host).putString(FROM, connecting == null ? "" : connecting).apply();
    }

    /**
     * Keeps where a redirect of the shell's own connect last went outside the app, with that connect's
     * site ({@link #connecting}), for the shell's next {@link #saved}, told once as {@link #stop} is:
     * {@code to} is the host the browser opened, or the scheme, with its colon, of an address for
     * another app.
     */
    private void sent(String to) {
        preferences().edit().putString(SENT, to).putString(FROM, connecting == null ? "" : connecting).apply();
    }

    /**
     * The site of {@code url}: its scheme, host and any port it names, or the empty string where it
     * has no scheme or host. Never its path, query or fragment, which may carry a pairing code. The
     * shell reads it as an origin ({@code boot.mjs}).
     */
    private static String siteOf(Uri url) {
        String scheme = url.getScheme();
        String host = url.getHost();
        if (scheme == null || host == null || host.isEmpty()) return "";
        int port = url.getPort();
        return scheme + "://" + host + (port == -1 ? "" : ":" + port);
    }

    /**
     * Drops what {@link #stop} and {@link #sent} kept, once a page other than the shell's own shows in
     * the app ({@link #hold}) or the shell's own page starts a new connect ({@link
     * Keeper#shouldOverrideUrlLoading}), so the shell's next start is told nothing from before it and
     * connects as usual. UI thread.
     */
    private void forget() {
        SharedPreferences kept = preferences();
        if (kept.getString(REFUSED, null) == null && kept.getString(SENT, null) == null) return;
        kept.edit().remove(REFUSED).remove(SENT).remove(FROM).apply();
    }

    /**
     * Capacitor's WebView client, with every main-frame load held to the keeper's rule: Android asks
     * {@link #shouldOverrideLoad} about links and GET redirects only, not a form post, a reload, Back
     * or Forward, or a redirect of a post. Every request at Capacitor's own paths is refused too,
     * whatever page shows or is coming: neither the shell nor a gateway asks for one.
     */
    private final class Keeper extends BridgeWebViewClient {

        Keeper(Bridge bridge) {
            super(bridge);
        }

        /**
         * A request the app would not let through is never sent, and gets an empty refusal: any
         * request at one of {@link OwnerGatewayRules#CAPACITOR_PATHS}, where Capacitor would answer with
         * the phone's own files at any host it serves, from any page, the shell's own included, so the
         * answer never rests on which page Android has said is showing; and a main-frame one the app
         * would not show. Any thread.
         */
        @Override
        public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
            Uri url = request.getUrl();
            if (OwnerGatewayRules.capacitorPath(url.getPath())) return notSent();
            if (request.isForMainFrame() && !mayStay(url)) return notSent();
            return super.shouldInterceptRequest(view, request);
        }

        /** The empty refusal a request the app does not send gets. */
        private WebResourceResponse notSent() {
            return new WebResourceResponse(
                "text/plain", "utf-8", 403, "Not opened in the app", Collections.emptyMap(),
                new ByteArrayInputStream(new byte[0])
            );
        }

        /** Any page that starts closes the shell's dialog and drops its word, then is held. */
        @Override
        public void onPageStarted(WebView view, String url, Bitmap favicon) {
            ask = null;
            if (dialog != null) dialog.cancel();
            committed = url;
            if (url != null) hold(view, url, false);
            super.onPageStarted(view, url, favicon);
        }

        /** The page as it entered the history, after any redirect or a page's own change of address: held again. */
        @Override
        public void doUpdateVisitedHistory(WebView view, String url, boolean isReload) {
            committed = url;
            if (url != null) hold(view, url, true);
            super.doUpdateVisitedHistory(view, url, isReload);
        }

        /**
         * A load the shell's own page starts, not a redirect, is a new connect, and drops what an earlier
         * one left for the shell's next start ({@link #forget}), wherever this one goes; its site is what
         * the next record is kept with ({@link #connecting}). The shell's page must be the one showing by
         * both accounts ({@link #fromShell}), so a page that has committed, but whose start Android has
         * not yet reported, is not taken for the shell when its first scripts load another. A redirect of a
         * page that the app opens outside itself, in the browser or in another app, never starts here,
         * so the phone says why: a sign-in at another host, in front of the gateway, cannot sign the app
         * in. Where the redirect was of the shell's own connect, where it went is kept ({@link #sent}),
         * so the shell's next start does not connect into it again. One the app opens nowhere was said
         * already.
         */
        @Override
        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            if (request.isForMainFrame() && !request.isRedirect() && fromShell()) {
                forget();
                connecting = siteOf(request.getUrl());
            }
            boolean elsewhere = super.shouldOverrideUrlLoading(view, request);
            Uri url = request.getUrl();
            if (elsewhere && request.isForMainFrame() && request.isRedirect() && decide(url) != OwnerGatewayRules.Load.NOWHERE) {
                String scheme = url.getScheme() == null ? "" : url.getScheme().toLowerCase(Locale.ROOT);
                String host = "http".equals(scheme) || "https".equals(scheme) ? url.getHost() : null;
                boolean web = host != null && !host.isEmpty();
                if (isShellPage(committed)) sent(web ? host : scheme + ":");
                if (web) {
                    say("A page sent the app to an address at " + host + " that it does not open, so it asked the "
                        + "phone to open it outside the app. A sign-in there does not sign the app in.");
                } else {
                    say("A page sent the app to an address for another app, so it asked the phone to open it "
                        + "outside the app.");
                }
            }
            return elsewhere;
        }
    }

    /**
     * Whether the shell's own page is the one showing: the page that last started or changed its
     * address, and the page the WebView answers with, both ({@link #isShellPage}). UI thread only.
     */
    private boolean fromShell() {
        return isShellPage(committed) && isShellPage(bridge.getWebView().getUrl());
    }

    /** Whether {@code url} is a page of the shell's own ({@link OwnerGatewayRules#isShell}). Any thread. */
    private boolean isShellPage(String url) {
        if (url == null) return false;
        Uri page = Uri.parse(url);
        Uri shell = Uri.parse(bridge.getLocalUrl());
        return OwnerGatewayRules.isShell(page.getScheme(), page.getAuthority(), page.getPath(), shell.getScheme(), shell.getAuthority());
    }

    /**
     * The origin kept, and the shell's word for {@link #confirm}: {@code {ask, from, keeps, origin,
     * refused, sent}}, origin empty when none. {@code keeps} is whether this phone can keep a public
     * origin at all ({@link #bridgeOnTheListOnly}); {@code refused} is the host of the page the app last
     * stopped ({@link #stop}), and {@code sent} where a redirect of the shell's own connect last went
     * outside the app ({@link #sent}), each told once, and dropped once another page shows or the shell
     * connects again ({@link #forget}), or empty; {@code from} is the site of the shell's connect they
     * came after ({@link #connecting}), or empty.
     */
    @PluginMethod
    public void saved(PluginCall call) {
        getActivity().runOnUiThread(() -> {
            if (!fromShell()) {
                call.reject("Only the app's own connect page may ask.");
                return;
            }
            ask = UUID.randomUUID().toString();
            String origin = kept();
            JSObject answer = new JSObject();
            answer.put(ORIGIN, origin == null ? "" : origin);
            answer.put(ASK, ask);
            answer.put(KEEPS, bridgeOnTheListOnly());
            String stopped = preferences().getString(REFUSED, null);
            String went = preferences().getString(SENT, null);
            answer.put(REFUSED, stopped == null ? "" : stopped);
            answer.put(SENT, went == null ? "" : went);
            String from = preferences().getString(FROM, null);
            answer.put(FROM, from == null ? "" : from);
            preferences().edit().remove(REFUSED).remove(SENT).remove(FROM).apply();
            call.resolve(answer);
        });
    }

    /**
     * Asks the owner, in the phone's own dialog, whether to open {@code origin} in the app, and keeps it
     * on a yes, in place of any origin kept before. Answers {@code {confirmed, origin}}: the origin kept,
     * empty on a no.
     */
    @PluginMethod
    public void confirm(PluginCall call) {
        String origin = OwnerGatewayRules.originOf(call.getString(ORIGIN));
        String word = call.getString(ASK);
        if (origin == null) {
            call.reject("Not one exact https origin with a public host name.");
            return;
        }
        Activity activity = getActivity();
        activity.runOnUiThread(() -> {
            if (word == null || !word.equals(ask) || !fromShell()) {
                call.reject("Only the app's own connect page may ask.");
                return;
            }
            if (!bridgeOnTheListOnly()) {
                call.reject("This phone's WebView would give a public page the app's bridge, so the app keeps none.");
                return;
            }
            String host = origin.substring("https://".length());
            if (OwnerGatewayRules.keptOf(origin, bridge.getAllowedOriginRules()) == null) {
                call.reject("Capacitor's bridge would reach " + host + ", so the app does not keep it.");
                return;
            }
            if (dialog != null) dialog.cancel();
            boolean[] done = { false };
            AlertDialog shown = new AlertDialog.Builder(activity)
                .setTitle("Open " + host + " in the app?")
                .setMessage(
                    host + " may be reachable from the internet. The app will open it over https, and no other "
                        + "address like it. Confirm only if it is your own PersonalClaw."
                )
                .setPositiveButton("Open in the app", (d, which) -> {
                    boolean still = word.equals(ask) && fromShell();
                    if (still) preferences().edit().putString(ORIGIN, origin).apply();
                    answer(call, done, still, still ? origin : "");
                })
                .setNegativeButton("Cancel", (d, which) -> answer(call, done, false, ""))
                .setOnCancelListener(d -> answer(call, done, false, ""))
                .create();
            shown.setOnDismissListener(d -> {
                if (dialog == shown) dialog = null;
            });
            dialog = shown;
            shown.show();
        });
    }

    private static void answer(PluginCall call, boolean[] done, boolean confirmed, String origin) {
        if (done[0]) return;
        done[0] = true;
        JSObject answer = new JSObject();
        answer.put("confirmed", confirmed);
        answer.put(ORIGIN, origin);
        call.resolve(answer);
    }
}
