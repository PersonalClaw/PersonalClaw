package dev.personalclaw.companion;

import android.app.AlertDialog;
import android.content.Intent;
import android.webkit.WebView;
import androidx.appcompat.app.AppCompatActivity;
import androidx.webkit.WebViewFeature;
import com.getcapacitor.Bridge;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Map;

/**
 * Test-only: runs the real keeper (OwnerGatewayPlugin) in a bridge and WebView made of test stubs
 * (test/keeper-stubs), one tab-separated command a line, one answer a line, for
 * ownerGatewayKeeper.test.mjs:
 * <ul>
 *   <li>{@code app <appUrl> <list>}: a new app, its navigation list comma-separated, on its own page;</li>
 *   <li>{@code keep <origin>}: the origin a confirm kept before;</li>
 *   <li>{@code link|post|load <url> [<code url>...]}: a load the page starts (a GET), a form post, or
 *       one from native code, redirected along the hops given;</li>
 *   <li>{@code back}, {@code forward}, {@code reload};</li>
 *   <li>{@code saved}, {@code confirm <origin> <word|last>}, {@code press yes|no}, {@code cancel}:
 *       the shell's calls and the owner's answer, with each call's answer when it has one;</li>
 *   <li>{@code confirms}: every confirm's answer so far, and whether a dialog shows;
 *       {@code client}: the WebView's client;</li>
 *   <li>{@code webview old}: a WebView without the web message listener; {@code bridge legacy}: a
 *       config that asks for Capacitor's legacy bridge;</li>
 *   <li>{@code rules <rule,...>}: the WebView origin rules Capacitor hands the WebView, in place of
 *       the ones it made;</li>
 *   <li>{@code at <url>}: the page showing, with no client call, as a page the keeper never saw, or a
 *       load not started yet;</li>
 *   <li>{@code push <url>}: the page's {@code history.pushState} to it, with what the keeper posts left
 *       waiting;</li>
 *   <li>{@code frame <url>}: a request a frame or the page makes for it, answered {@code sent},
 *       {@code refused} or {@code app}; {@code begin <url>}: the first request of a load the page
 *       asked for, sent before the new page starts, answered the same way;</li>
 *   <li>{@code framelink <url> [<code url>...]}: a frame of the page navigates to it, redirected
 *       along the hops given, asked of the client as {@link WebView#frameLink} says;</li>
 *   <li>{@code restart}: the app started again, a new WebView, bridge and keeper over the same stored
 *       preferences.</li>
 * </ul>
 * After a load the answer is {@code showing=<url> | sent=... | shown=... | finished=... | browser=... |
 * said=... | behind=<n>}, each list since the last answer, and how many entries Back can go to.
 */
public final class OwnerGatewayKeeperProbe {

    private AppCompatActivity activity;
    private String appUrl;
    private String[] list;
    private Bridge bridge;
    private WebView view;
    private OwnerGatewayPlugin keeper;
    private String word;
    private PluginCall asking;
    private final List<PluginCall> confirms = new ArrayList<>();
    private int sentSeen;
    private int shownSeen;
    private int finishedSeen;
    private int startedSeen;
    private int saidSeen;

    public static void main(String[] args) throws Exception {
        OwnerGatewayKeeperProbe probe = new OwnerGatewayKeeperProbe();
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        StringBuilder out = new StringBuilder();
        for (String line; (line = in.readLine()) != null; ) {
            if (line.isEmpty()) continue;
            out.append(probe.run(line.split("\t"))).append('\n');
        }
        System.out.print(out);
    }

    private String run(String[] f) {
        List<String> hops = f.length > 2 ? Arrays.asList(f).subList(2, f.length) : List.of();
        switch (f[0]) {
            case "app":
                activity = new AppCompatActivity();
                appUrl = f[1];
                list = f[2].split(",");
                return start();
            case "restart":
                return start();
            case "keep":
                activity.getSharedPreferences(OwnerGatewayPlugin.PREFERENCES, 0).edit()
                    .putString(OwnerGatewayPlugin.ORIGIN, f[1]).apply();
                return "kept";
            case "link":
                view.follow(f[1], hops);
                return state();
            case "post":
                view.submit(f[1], hops);
                return state();
            case "load":
                view.loadUrl(f[1]);
                return state();
            case "back":
                view.goBack();
                return state();
            case "forward":
                view.goForward();
                return state();
            case "reload":
                view.reload();
                return state();
            case "saved": {
                PluginCall call = new PluginCall(Map.of());
                keeper.saved(call);
                if (call.resolved != null) word = (String) call.resolved.get(OwnerGatewayPlugin.ASK);
                return answer(call);
            }
            case "confirm": {
                String given = f[2].equals("last") ? word : f[2];
                asking = new PluginCall(Map.of(OwnerGatewayPlugin.ORIGIN, f[1], OwnerGatewayPlugin.ASK, given));
                confirms.add(asking);
                keeper.confirm(asking);
                AlertDialog top = top();
                return asking.answers > 0 ? answer(asking) : "dialog " + (top == null ? "none" : top.title);
            }
            case "press":
                top().press(f[1].equals("yes") ? AlertDialog.BUTTON_POSITIVE : AlertDialog.BUTTON_NEGATIVE);
                view.drain();
                return answer(asking) + " | kept=" + kept();
            case "cancel":
                top().cancel();
                return answer(asking) + " | kept=" + kept();
            case "client":
                return view.getWebViewClient().getClass().getName();
            case "webview":
                if (!f[1].equals("old")) throw new IllegalArgumentException("no webview " + f[1]);
                WebViewFeature.webMessageListener = false;
                return "webview old";
            case "bridge":
                if (!f[1].equals("legacy")) throw new IllegalArgumentException("no bridge " + f[1]);
                bridge.getConfig().useLegacyBridge = true;
                return "bridge legacy";
            case "rules":
                bridge.getAllowedOriginRules().clear();
                if (f.length > 1) bridge.getAllowedOriginRules().addAll(Arrays.asList(f[1].split(",", -1)));
                return "rules " + bridge.getAllowedOriginRules();
            case "at":
                view.at(f[1]);
                return "at " + view.getUrl();
            case "push":
                view.push(f[1]);
                return "pushed " + view.getUrl() + " | said=" + String.join(" / ", said());
            case "frame":
                return "frame " + view.frame(f[1]);
            case "framelink":
                view.frameLink(f[1], hops);
                return state();
            case "begin":
                return "begin " + view.begin(f[1]);
            case "confirms": {
                List<String> each = new ArrayList<>();
                for (PluginCall call : confirms) each.add(call.answers == 0 ? "unanswered" : answer(call));
                return String.join(" ; ", each) + " | showing=" + (top() == null ? 0 : 1);
            }
            default:
                throw new IllegalArgumentException("unknown command " + f[0]);
        }
    }

    /** A new WebView, bridge and keeper for the app, its page loaded, over the activity's preferences. */
    private String start() {
        view = new WebView();
        keeper = new OwnerGatewayPlugin();
        List<Plugin> plugins = new ArrayList<>(List.of(keeper, new Plugin()));
        bridge = new Bridge(activity, view, appUrl, list, plugins);
        word = null;
        asking = null;
        confirms.clear();
        sentSeen = 0;
        shownSeen = 0;
        finishedSeen = 0;
        return state();
    }

    /** What the phone said since the last answer. */
    private List<String> said() {
        List<String> told = new ArrayList<>(activity.toasts.subList(saidSeen, activity.toasts.size()));
        saidSeen = activity.toasts.size();
        return told;
    }

    private AlertDialog top() {
        List<AlertDialog> showing = new ArrayList<>();
        for (AlertDialog d : activity.dialogs) if (d.showing) showing.add(d);
        return showing.isEmpty() ? null : showing.get(showing.size() - 1);
    }

    private String kept() {
        return activity.getSharedPreferences(OwnerGatewayPlugin.PREFERENCES, 0).getString(OwnerGatewayPlugin.ORIGIN, "");
    }

    private static String answer(PluginCall call) {
        if (call.answers != 1) return "answered " + call.answers + " times";
        return call.rejected != null ? "rejected " + call.rejected : "resolved " + call.resolved;
    }

    private String state() {
        view.drain();
        List<String> browser = new ArrayList<>();
        for (Intent i : activity.started.subList(startedSeen, activity.started.size())) {
            browser.add(i.data + (i.categories.contains(Intent.CATEGORY_BROWSABLE) ? "" : " (not browsable)"));
        }
        String line = "showing=" + view.getUrl()
            + " | sent=" + String.join(", ", view.sent.subList(sentSeen, view.sent.size()))
            + " | shown=" + String.join(", ", view.shown.subList(shownSeen, view.shown.size()))
            + " | finished=" + String.join(", ", view.finished.subList(finishedSeen, view.finished.size()))
            + " | browser=" + String.join(", ", browser)
            + " | said=" + String.join(" / ", activity.toasts.subList(saidSeen, activity.toasts.size()))
            + " | behind=" + view.behind();
        sentSeen = view.sent.size();
        shownSeen = view.shown.size();
        finishedSeen = view.finished.size();
        startedSeen = activity.started.size();
        saidSeen = activity.toasts.size();
        return line;
    }
}
