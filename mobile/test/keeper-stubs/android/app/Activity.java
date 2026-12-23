package android.app;

import android.content.Context;
import java.util.ArrayList;
import java.util.List;

/** Test-only: one UI thread, which is the test's own; the dialogs shown, last one on top. */
public class Activity extends Context {

    public final List<AlertDialog> dialogs = new ArrayList<>();

    public void runOnUiThread(Runnable action) {
        action.run();
    }
}
