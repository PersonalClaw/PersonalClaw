package android.webkit;

import android.net.Uri;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Deque;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * Test-only: a WebView that makes, for each kind of main-frame load, the client calls Android's
 * WebView makes, in its order. That order is the premise, and only a phone can prove it:
 * <ul>
 *   <li>a load the page starts (a link, script setting the location) asks shouldOverrideUrlLoading
 *       first, for a GET; a form post is never asked;</li>
 *   <li>the first request of a load goes to shouldInterceptRequest, and is sent only when that
 *       answers null; a redirect's request is not passed to it;</li>
 *   <li>a redirect asks shouldOverrideUrlLoading again while the load is a GET; a 307 or 308 keeps a
 *       post a post, and is not asked; any other redirect makes it a GET;</li>
 *   <li>a load from native code (loadUrl) is not asked; Back and Forward show the page from the
 *       history without a request, as a phone shows a page from a back/forward cache, the case
 *       where the keeper hears of it last; a reload sends its request again;</li>
 *   <li>once a page commits, onPageStarted then doUpdateVisitedHistory are called with its URL;
 *       a page stopped in either call does not finish here. On a phone the calls reach the UI
 *       thread after the page has committed, so its first scripts may have run and the cookies its
 *       response set are stored: this stub's {@code finished} says only that the keeper stopped it.</li>
 * </ul>
 * Calls the client posts run once the load's own calls are done ({@link #drain}).
 */
public class WebView {

    private WebViewClient client;
    private String url;
    private final List<String> history = new ArrayList<>();
    private int at = -1;
    private final Deque<Runnable> posted = new ArrayDeque<>();
    private boolean stopped;

    /** Every request that reached the network, as {@code METHOD url}. */
    public final List<String> sent = new ArrayList<>();

    /** Every page committed, as {@code url body}: its body from the network, the app or a refusal. */
    public final List<String> shown = new ArrayList<>();

    /** Every page that finished loading, its scripts run: one its client did not stop. */
    public final List<String> finished = new ArrayList<>();

    private final Map<String, String> bodies = new HashMap<>();

    public void setWebViewClient(WebViewClient client) {
        this.client = client;
    }

    public WebViewClient getWebViewClient() {
        return client;
    }

    public String getUrl() {
        return url;
    }

    public void stopLoading() {
        stopped = true;
    }

    /** Drops every entry of the history but the page showing. */
    public void clearHistory() {
        if (at < 0) return;
        String now = history.get(at);
        history.clear();
        history.add(now);
        at = 0;
    }

    /** How many entries Back can go to. */
    public int behind() {
        return Math.max(at, 0);
    }

    public boolean post(Runnable action) {
        posted.add(action);
        return true;
    }

    /**
     * Shows {@code page} with no client call: a page the keeper never saw, or the URL of a load that
     * has not started yet, which Android's {@code getUrl} already answers with.
     */
    public void at(String page) {
        url = page;
    }

    /**
     * The page's {@code history.pushState} to {@code page}: a new entry and a new URL, with no request
     * and no {@code onPageStarted}, only {@code doUpdateVisitedHistory}. What the client posts waits
     * for {@link #drain}.
     */
    public void push(String page) {
        url = page;
        while (history.size() > at + 1) history.remove(history.size() - 1);
        history.add(page);
        at = history.size() - 1;
        client.doUpdateVisitedHistory(this, page, false);
    }

    /**
     * A request a frame of the page, or the page itself, makes for {@code target} (a frame, a script,
     * a fetch): asked of {@code shouldInterceptRequest} as no main frame's, and answered {@code sent},
     * {@code refused} or {@code app}.
     */
    public String frame(String target) {
        return asked(target, false);
    }

    /**
     * The first request of a load the page asked for, {@code target}, as Android sends it before the
     * new page commits and before the UI thread is told it started: {@code shouldInterceptRequest}
     * alone, as a main frame's, answered as {@link #frame} is. The page that asked stays showing. A
     * load a service worker answers sends no such request on a phone; leaving {@code begin} out
     * models it.
     */
    public String begin(String target) {
        return asked(target, true);
    }

    private String asked(String target, boolean mainFrame) {
        WebResourceResponse answer = client.shouldInterceptRequest(this, request(target, "GET", false, mainFrame));
        if (answer == null) {
            sent.add("GET " + target);
            return "sent";
        }
        return answer.status == 403 ? "refused" : "app";
    }

    public void loadUrl(String target) {
        open("GET", target, List.of(), false);
    }

    /**
     * A frame of the page navigates to {@code target}, which redirects along {@code hops} ("302
     * url"): each step is asked of {@code shouldOverrideUrlLoading} as no main frame's, a redirect as
     * a redirect, and one the client takes over ends the frame's load there. The page itself stays
     * showing, with nothing started or entered in its history. This asks about every step, more than
     * a phone does: Android asks about a frame's step only when its scheme is not http, https or
     * about: (Chromium's {@code AwContentBrowserClient::ShouldOverrideUrlLoading}), so a frame's
     * steps to another app are the calls a phone makes.
     */
    public void frameLink(String target, List<String> hops) {
        if (client.shouldOverrideUrlLoading(this, request(target, "GET", false, false))) return;
        for (String hop : hops) {
            if (client.shouldOverrideUrlLoading(this, request(hop.split(" ", 2)[1], "GET", true, false))) return;
        }
    }

    /** The page starts a GET to {@code target}, which redirects along {@code hops} ("302 url"). */
    public void follow(String target, List<String> hops) {
        open("GET", target, hops, true);
    }

    /** The page posts a form to {@code target}, which redirects along {@code hops}. */
    public void submit(String target, List<String> hops) {
        open("POST", target, hops, true);
    }

    public void goBack() {
        if (at > 0) show(history.get(--at), bodies.get(history.get(at)), false, false);
    }

    public void goForward() {
        if (at + 1 < history.size()) show(history.get(++at), bodies.get(history.get(at)), false, false);
    }

    public void reload() {
        if (url == null) return;
        show(url, fetch("GET", url), true, false);
    }

    /** Runs what the client posted, as the UI thread would once the load's calls are done. */
    public void drain() {
        for (int i = 0; !posted.isEmpty(); i++) {
            if (i > 50) throw new IllegalStateException("the client keeps posting loads: a loop");
            posted.poll().run();
        }
    }

    private void open(String method, String target, List<String> hops, boolean fromPage) {
        if (fromPage && method.equals("GET") && client.shouldOverrideUrlLoading(this, request(target, method, false))) {
            return;
        }
        String now = target;
        String body = fetch(method, target);
        if (body.equals("network")) {
            for (String hop : hops) {
                String[] parts = hop.split(" ", 2);
                boolean keepsPost = parts[0].equals("307") || parts[0].equals("308");
                if (!keepsPost) method = "GET";
                if (method.equals("GET") && client.shouldOverrideUrlLoading(this, request(parts[1], method, true))) {
                    return;
                }
                sent.add(method + " " + parts[1]);
                now = parts[1];
            }
        }
        show(now, body, false, true);
    }

    /** Where the first request's body comes from: the client's answer, or the network. */
    private String fetch(String method, String target) {
        WebResourceResponse answer = client.shouldInterceptRequest(this, request(target, method, false));
        if (answer == null) {
            sent.add(method + " " + target);
            return "network";
        }
        return answer.status == 403 ? "refused" : "app";
    }

    private void show(String page, String body, boolean reload, boolean newEntry) {
        url = page;
        bodies.put(page, body);
        shown.add(page + " " + body);
        if (newEntry) {
            while (history.size() > at + 1) history.remove(history.size() - 1);
            history.add(page);
            at = history.size() - 1;
        }
        stopped = false;
        client.onPageStarted(this, page, null);
        client.doUpdateVisitedHistory(this, page, reload);
        if (!stopped) finished.add(page);
    }

    private static WebResourceRequest request(String target, String method, boolean redirect) {
        return request(target, method, redirect, true);
    }

    private static WebResourceRequest request(String target, String method, boolean redirect, boolean mainFrame) {
        Uri parsed = Uri.parse(target);
        return new WebResourceRequest() {
            @Override
            public Uri getUrl() {
                return parsed;
            }

            @Override
            public boolean isForMainFrame() {
                return mainFrame;
            }

            @Override
            public boolean isRedirect() {
                return redirect;
            }

            @Override
            public String getMethod() {
                return method;
            }
        };
    }
}
