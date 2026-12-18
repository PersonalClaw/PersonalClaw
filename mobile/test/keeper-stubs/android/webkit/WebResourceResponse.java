package android.webkit;

import java.io.InputStream;
import java.util.Map;

/** Test-only: a response a client answers a request with, in place of the network's. */
public class WebResourceResponse {

    public final int status;

    public WebResourceResponse(
        String mimeType, String encoding, int statusCode, String reasonPhrase, Map<String, String> headers, InputStream data
    ) {
        this.status = statusCode;
    }
}
