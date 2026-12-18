package android.webkit;

import android.net.Uri;

/** Test-only: the parts of a request the keeper and Capacitor read. */
public interface WebResourceRequest {

    Uri getUrl();

    boolean isForMainFrame();

    boolean isRedirect();

    String getMethod();
}
