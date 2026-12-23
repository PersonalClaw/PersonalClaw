package dev.personalclaw.companion;

import java.net.URI;
import java.net.URISyntaxException;
import java.util.Locale;
import java.util.regex.Pattern;

/**
 * Where the app loads an address, as {@link OwnerGatewayPlugin} decides it: plain Java with no
 * Android in it, so {@code test/ownerGatewayRules.test.mjs} compiles and runs it off the phone,
 * beside Capacitor's own navigation-list matcher, and holds the shell's guesses to it.
 *
 * <p>Capacitor keeps a page in the app when its host is the shell's own or on {@code
 * allowNavigation}, whatever the scheme, and sends every other host to the browser. Before it does,
 * it asks the keeper, which answers first for Capacitor's own paths, then for the owner's one public
 * origin, and then for every address over http.
 */
final class OwnerGatewayRules {

    private OwnerGatewayRules() {}

    /** network.mjs's PUBLIC_NAME: a host name of two or more labels, the last starting with a letter. */
    static final Pattern PUBLIC_NAME = Pattern.compile(
        "^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$"
    );

    /**
     * The paths Capacitor's bridge names as its own ({@code Bridge.CAPACITOR_*_START}), which it serves
     * at a host it serves, the shell's included, from outside the app's files: a content provider, the
     * phone's files, a request it proxies. A page there would get the bridge, and pass for the shell.
     */
    static final String[] CAPACITOR_PATHS = {
        "/_capacitor_file_", "/_capacitor_content_", "/_capacitor_http_interceptor_", "/_capacitor_https_interceptor_"
    };

    /** Where a load goes. */
    enum Load {
        /** Capacitor answers: not a web address, or the shell's own origin. */
        OWN,
        /** Capacitor answers by its navigation list: in the app if the host is on it, else the browser. */
        LIST,
        /** In the app: the owner's kept origin. */
        APP,
        /**
         * Nowhere: one of {@link #CAPACITOR_PATHS} at any host, the kept host at another scheme, port or
         * user name, or an http or https address whose host the parser cannot read. Nothing opens.
         */
        NOWHERE,
        /** The system browser: any other address over http. */
        BROWSER,
    }

    /**
     * {@code raw} as the one https origin the keeper keeps ({@code https://host} or {@code
     * https://host:port}), or null for anything else: another scheme, a user name, a path, a query, a
     * fragment, a host the pattern refuses, or a port out of range. Port 443 is written as none, as a
     * browser writes it, so an origin written with it is not this one.
     */
    static String originOf(String raw) {
        if (raw == null) return null;
        URI uri;
        try {
            uri = new URI(raw);
        } catch (URISyntaxException e) {
            return null;
        }
        if (!"https".equals(uri.getScheme()) || uri.getRawUserInfo() != null) return null;
        String path = uri.getRawPath();
        if ((path != null && !path.isEmpty()) || uri.getRawQuery() != null || uri.getRawFragment() != null) return null;
        String host = uri.getHost();
        if (host == null || !host.equals(host.toLowerCase(Locale.ROOT)) || !PUBLIC_NAME.matcher(host).matches()) return null;
        int port = uri.getPort();
        if (port == 443) port = -1;
        if (port != -1 && (port < 1 || port > 65535)) return null;
        String origin = "https://" + host + (port == -1 ? "" : ":" + port);
        return origin.equals(raw) ? origin : null;
    }

    /**
     * {@code raw} as {@link #originOf} reads it, kept only where none of the WebView's origin {@code
     * rules} ({@code Bridge.getAllowedOriginRules}) would give its pages Capacitor's bridge
     * ({@link #bridged}), or null.
     */
    static String keptOf(String raw, Iterable<String> rules) {
        String origin = originOf(raw);
        if (origin == null) return null;
        return bridged(URI.create(origin).getHost(), rules) ? null : origin;
    }

    /**
     * Whether Capacitor's bridge reaches an https page at {@code host} by the WebView's origin {@code
     * rules}, read as {@link #ruleHost} reads each, a little wider than Chromium does: a rule names its
     * host at any port, and a leading {@code *.} reaches that name and every name under it. A rule that
     * reaches every page reaches this one.
     */
    static boolean bridged(String host, Iterable<String> rules) {
        String h = host.toLowerCase(Locale.ROOT);
        for (String rule : rules) {
            String named = ruleHost(rule);
            if (named == null) return true;
            if (named.isEmpty()) continue;
            String n = named.toLowerCase(Locale.ROOT);
            if (n.startsWith("*.") ? h.equals(n.substring(2)) || h.endsWith(n.substring(1)) : h.equals(n)) return true;
        }
        return false;
    }

    /**
     * Whether any of the origin {@code rules} reaches every page ({@link #ruleHost}): then the keeper
     * keeps nothing.
     */
    static boolean reachesEveryPage(Iterable<String> rules) {
        for (String rule : rules) {
            if (ruleHost(rule) == null) return true;
        }
        return false;
    }

    /**
     * The host an origin rule names for https pages, as Chromium's {@code OriginMatcher} parses a rule
     * ({@code scripts/androidOriginRules.mjs}, {@code androidAccepts}): {@code ""} for a rule of another
     * scheme, and null for {@code *} and for a rule the WebView would refuse, since Capacitor then adds
     * its bridge to every page ({@code MessageHandler}).
     */
    static String ruleHost(String rule) {
        String raw = rule == null ? "" : rule.trim();
        if (raw.equals("*")) return null;
        int at = raw.indexOf("://");
        if (at <= 0) return null;
        String scheme = raw.substring(0, at);
        if (scheme.contains("*")) return null;
        String hostAndPort = raw.substring(at + 3);
        boolean takesHost = scheme.equals("http") || scheme.equals("https");
        if (hostAndPort.isEmpty()) return takesHost ? null : "";
        if (!takesHost) return null;
        String host = hostOfRule(hostAndPort);
        if (host == null || host.contains("/")) return null;
        int wildcards = host.length() - host.replace("*", "").length();
        if (wildcards > 1 || (wildcards == 1 && !host.startsWith("*."))) return null;
        return scheme.equals("https") ? host : "";
    }

    /** The host of a rule's {@code host[:port]} ({@code [v6]} keeps its brackets), or null for one that is malformed. */
    private static String hostOfRule(String hostAndPort) {
        if (hostAndPort.startsWith("[")) {
            int close = hostAndPort.indexOf(']');
            if (close < 0) return null;
            String rest = hostAndPort.substring(close + 1);
            return rest.isEmpty() || rest.matches(":\\d{1,5}") ? hostAndPort.substring(0, close + 1) : null;
        }
        String[] parts = hostAndPort.split(":", -1);
        if (parts.length > 2) return null;
        if (parts.length == 2 && !parts[1].matches("\\d{1,5}")) return null;
        return parts[0].isEmpty() ? null : parts[0];
    }

    /** Whether {@code path} is under one of {@link #CAPACITOR_PATHS}, case aside. */
    static boolean capacitorPath(String path) {
        if (path == null) return false;
        String p = path.toLowerCase(Locale.ROOT);
        for (String start : CAPACITOR_PATHS) {
            if (p.startsWith(start)) return true;
        }
        return false;
    }

    /**
     * Whether a page at {@code scheme://authority/path} is the shell's own, at {@code shellScheme://
     * shellAuthority}: the same scheme and authority, user name and port included, at none of {@link
     * #CAPACITOR_PATHS}.
     */
    static boolean isShell(String scheme, String authority, String path, String shellScheme, String shellAuthority) {
        return scheme != null && scheme.equals(shellScheme) && authority != null && authority.equals(shellAuthority)
            && !capacitorPath(path);
    }

    private static int portOf(String scheme, int port) {
        if (port != -1) return port;
        return "https".equals(scheme) ? 443 : "http".equals(scheme) ? 80 : -1;
    }

    /**
     * Where a load of {@code scheme://userInfo@host:port/path} goes (null parts absent, port -1 when
     * none, the path as decoded). {@code appScheme} and {@code appHost} are the shell's, compared as
     * Capacitor compares them (port aside); {@code kept} is the owner's origin, or null. An http or
     * https address with no host the parser can read is refused, never taken for the shell's own, and
     * so is one at Capacitor's own paths, at any host.
     */
    static Load decide(
        String scheme, String userInfo, String host, int port, String path, String appScheme, String appHost, String kept
    ) {
        if (scheme == null) return Load.OWN;
        String s = scheme.toLowerCase(Locale.ROOT);
        if (!"http".equals(s) && !"https".equals(s)) return Load.OWN;
        if (host == null || host.isEmpty()) return Load.NOWHERE;
        if (capacitorPath(path)) return Load.NOWHERE;
        if (s.equals(appScheme) && host.equalsIgnoreCase(appHost)) return Load.OWN;
        URI owner = kept == null ? null : URI.create(kept);
        if (owner != null && host.equalsIgnoreCase(owner.getHost())) {
            boolean exact = "https".equals(s) && userInfo == null && portOf(s, port) == portOf("https", owner.getPort());
            return exact ? Load.APP : Load.NOWHERE;
        }
        if ("http".equals(s)) return Load.BROWSER;
        return Load.LIST;
    }

    /**
     * Whether a page that started loading without the keeper being asked (a form post, Back or
     * Forward, a reload) may stay in the app: what {@link #decide} and Capacitor would have kept.
     * {@code listed} is whether the host is on Capacitor's navigation list.
     */
    static boolean mayStay(Load load, boolean listed) {
        return load == Load.OWN || load == Load.APP || (load == Load.LIST && listed);
    }
}
