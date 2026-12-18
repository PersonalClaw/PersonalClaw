package android.content;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/** Test-only: a context that keeps its preferences in memory and records each activity started. */
public class Context {

    public static final int MODE_PRIVATE = 0;

    public final List<Intent> started = new ArrayList<>();
    public final List<String> toasts = new ArrayList<>();
    public boolean noBrowser;
    private final Map<String, SharedPreferences> preferences = new HashMap<>();

    public SharedPreferences getSharedPreferences(String name, int mode) {
        return preferences.computeIfAbsent(name, n -> new SharedPreferences.InMemory());
    }

    public void startActivity(Intent intent) {
        if (noBrowser) throw new ActivityNotFoundException();
        started.add(intent);
    }
}
