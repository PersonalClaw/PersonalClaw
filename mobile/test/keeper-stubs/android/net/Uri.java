package android.net;

import java.net.URI;

/** Test-only: the parts of Android's Uri the keeper reads, parsed by java.net.URI. */
public final class Uri {

    private final String text;
    private final URI parsed;

    private Uri(String text) {
        this.text = text;
        URI read;
        try {
            read = new URI(text);
        } catch (Exception e) {
            read = null;
        }
        this.parsed = read;
    }

    public static Uri parse(String text) {
        return new Uri(text);
    }

    public String getScheme() {
        return parsed == null ? null : parsed.getScheme();
    }

    public String getHost() {
        return parsed == null ? null : parsed.getHost();
    }

    public int getPort() {
        return parsed == null ? -1 : parsed.getPort();
    }

    public String getUserInfo() {
        return parsed == null ? null : parsed.getRawUserInfo();
    }

    public String getAuthority() {
        return parsed == null ? null : parsed.getRawAuthority();
    }

    public String getPath() {
        return parsed == null ? null : parsed.getPath();
    }

    @Override
    public String toString() {
        return text;
    }
}
