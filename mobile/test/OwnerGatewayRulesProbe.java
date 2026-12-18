package dev.personalclaw.companion;

import com.getcapacitor.util.HostMask;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.List;

/**
 * Answers {@code test/ownerGatewayRules.test.mjs}'s questions with the keeper's rules and Capacitor's
 * own navigation-list matcher, one tab-separated line in, one line out:
 * <ul>
 *   <li>{@code origin <raw>}: what {@link OwnerGatewayRules#originOf} keeps, or {@code null};</li>
 *   <li>{@code mask <mask> <host>}: whether Capacitor's {@code HostMask} for {@code mask} matches;</li>
 *   <li>{@code load <url> <app url> <kept or empty> <navigation list, comma-separated>}: the
 *       {@link OwnerGatewayRules#decide} answer, whether the host is on the list, and
 *       {@link OwnerGatewayRules#mayStay};</li>
 *   <li>{@code shell <url> <shell url>}: whether {@link OwnerGatewayRules#isShell} takes the page for
 *       the shell's own;</li>
 *   <li>{@code keep <raw> <origin rules, comma-separated>}: what {@link OwnerGatewayRules#keptOf}
 *       keeps by those rules, or {@code null}.</li>
 * </ul>
 * A test file only: the hook copies nothing from {@code test/}.
 */
public final class OwnerGatewayRulesProbe {

    private OwnerGatewayRulesProbe() {}

    public static void main(String[] args) throws Exception {
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        StringBuilder out = new StringBuilder();
        for (String line = in.readLine(); line != null; line = in.readLine()) {
            String[] f = line.split("\t", -1);
            switch (f[0]) {
                case "origin":
                    out.append(String.valueOf(OwnerGatewayRules.originOf(f[1])));
                    break;
                case "mask":
                    out.append(HostMask.Parser.parse(f[1]).matches(f[2]));
                    break;
                case "load": {
                    URI url = new URI(f[1]);
                    URI app = new URI(f[2]);
                    String kept = f[3].isEmpty() ? null : f[3];
                    OwnerGatewayRules.Load load = OwnerGatewayRules.decide(
                        url.getScheme(), url.getRawUserInfo(), url.getHost(), url.getPort(), url.getPath(),
                        app.getScheme(), app.getHost(), kept
                    );
                    boolean listed = url.getHost() != null && HostMask.Parser.parse(f[4].split(",")).matches(url.getHost());
                    out.append(load).append(' ').append(listed).append(' ').append(OwnerGatewayRules.mayStay(load, listed));
                    break;
                }
                case "shell": {
                    URI page = new URI(f[1]);
                    URI shell = new URI(f[2]);
                    out.append(OwnerGatewayRules.isShell(
                        page.getScheme(), page.getRawAuthority(), page.getPath(), shell.getScheme(), shell.getRawAuthority()
                    ));
                    break;
                }
                case "keep": {
                    List<String> rules = f[2].isEmpty() ? List.of() : Arrays.asList(f[2].split(",", -1));
                    out.append(String.valueOf(OwnerGatewayRules.keptOf(f[1], rules)));
                    break;
                }
                default:
                    throw new IllegalArgumentException("no question " + f[0]);
            }
            out.append('\n');
        }
        System.out.print(out);
    }
}
