package android.content;

import android.net.Uri;
import java.util.ArrayList;
import java.util.List;

/** Test-only: an intent's action, data and categories. */
public class Intent {

    public static final String ACTION_VIEW = "android.intent.action.VIEW";
    public static final String CATEGORY_BROWSABLE = "android.intent.category.BROWSABLE";

    public final String action;
    public final Uri data;
    public final List<String> categories = new ArrayList<>();

    public Intent(String action, Uri data) {
        this.action = action;
        this.data = data;
    }

    public Intent addCategory(String category) {
        categories.add(category);
        return this;
    }
}
