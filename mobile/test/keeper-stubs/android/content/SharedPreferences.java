package android.content;

import java.util.HashMap;
import java.util.Map;

/** Test-only: the parts of Android's SharedPreferences the keeper uses. */
public interface SharedPreferences {

    String getString(String key, String fallback);

    Editor edit();

    interface Editor {
        Editor putString(String key, String value);

        Editor remove(String key);

        void apply();
    }

    /**
     * Preferences held in memory; an edit lands on apply(), each key as the edit's last put or remove
     * of it left it, as Android's does, a put of null removing the key.
     */
    final class InMemory implements SharedPreferences {

        private final Map<String, String> values = new HashMap<>();

        @Override
        public String getString(String key, String fallback) {
            return values.getOrDefault(key, fallback);
        }

        @Override
        public Editor edit() {
            Map<String, String> pending = new HashMap<>();
            return new Editor() {
                @Override
                public Editor putString(String key, String value) {
                    pending.put(key, value);
                    return this;
                }

                @Override
                public Editor remove(String key) {
                    pending.put(key, null);
                    return this;
                }

                @Override
                public void apply() {
                    for (Map.Entry<String, String> edit : pending.entrySet()) {
                        if (edit.getValue() == null) values.remove(edit.getKey());
                        else values.put(edit.getKey(), edit.getValue());
                    }
                }
            };
        }
    }
}
